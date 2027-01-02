#!/usr/bin/env python3
"""Word-boundary prosody guard, Chinese lexical segmentation, and cross-domain polyphone enhancer.

Prevents two classes of Mandarin narration & subtitle defects at both draft-authoring and gate-audit time:
1. Word-splitting (`断词`): mid-word commas (`修建自，己`, `演化的天，文学`, `中，国`) and cross-cue
   subtitle word chops (`欧洲精英发/明出`, `古罗/马人`, `冲水公/厕`).
2. Polyphone misreadings (`多音字`): high-risk historical, archaeological, geographical, general-science,
   and medical heteronyms (`龟兹`, `吐蕃`, `拓片`, `契约`, `档案`, `行会`, `记载`, `模样`, `屏气`, `粘连`, etc.)
   auto-annotated into `tts_text` as `<词|PINYIN>` while keeping editorial `text` and `cues` clean.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

try:
    import jieba  # type: ignore
    HAS_JIEBA = True
except ModuleNotFoundError:
    jieba = None  # type: ignore
    HAS_JIEBA = False

try:
    from pypinyin import Style as _PypinyinStyle, pinyin as _pypinyin_fn  # type: ignore
    HAS_PYPINYIN = True
except ModuleNotFoundError:
    _PypinyinStyle = None  # type: ignore
    _pypinyin_fn = None  # type: ignore
    HAS_PYPINYIN = False

try:
    import pysubs2 as _pysubs2  # type: ignore
    HAS_PYSUBS2 = True
except ModuleNotFoundError:
    _pysubs2 = None  # type: ignore
    HAS_PYSUBS2 = False

_BROKEN_COMMA_LEXICON_PATH = Path(__file__).resolve().parents[1] / "data" / "chinese_prosody_broken_commas.json"
_BROKEN_COMMA_MAP_CACHE: dict[str, str] | None = None
_BROKEN_COMMA_UNION_RX: re.Pattern[str] | None = None


def load_broken_comma_lexicon() -> dict[str, str]:
    """Load 966 declarative Mandarin TTS broken-comma mappings from `data/chinese_prosody_broken_commas.json`."""
    global _BROKEN_COMMA_MAP_CACHE, _BROKEN_COMMA_UNION_RX
    if _BROKEN_COMMA_MAP_CACHE is not None:
        return _BROKEN_COMMA_MAP_CACHE
    mapping: dict[str, str] = {}
    if _BROKEN_COMMA_LEXICON_PATH.is_file():
        try:
            doc = json.loads(_BROKEN_COMMA_LEXICON_PATH.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                raw_map = doc.get("mid_word_broken_comma_map")
                if isinstance(raw_map, dict):
                    mapping = {str(k): str(v) for k, v in raw_map.items() if k}
                elif isinstance(doc.get("rewrites"), list):
                    for item in doc["rewrites"]:
                        if isinstance(item, dict) and item.get("pattern"):
                            mapping[str(item["pattern"])] = str(item.get("replacement") or "")
        except Exception:
            mapping = {}
    _BROKEN_COMMA_MAP_CACHE = mapping
    if mapping:
        ordered = sorted(mapping.keys(), key=len, reverse=True)
        _BROKEN_COMMA_UNION_RX = re.compile("|".join(re.escape(k) for k in ordered))
    else:
        _BROKEN_COMMA_UNION_RX = None
    return mapping


def heal_tts_broken_commas(text: str) -> str:
    """Context-disambiguated O(N) broken-comma healing from `data/chinese_prosody_broken_commas.json`.

    Verifies via `_segment_cjk_run` that merging `A，B -> AB` forms an actual lexical token `AB`
    in surrounding CJK context rather than falsely fusing `...莫来石` + `像交叉...` into `石像`.
    """
    if not text or "，" not in text:
        return text
    mapping = load_broken_comma_lexicon()
    if not mapping or _BROKEN_COMMA_UNION_RX is None:
        return text

    def _replace_if_lexical(m: re.Match[str]) -> str:
        raw = m.group(0)
        merged = mapping.get(raw)
        if not merged or "，" not in raw:
            return raw
        left_part, right_part = raw.split("，", 1)
        s_idx, e_idx = m.start(), m.end()
        # Expand surrounding maximal CJK run on both sides of the match
        l_cur = s_idx
        while l_cur > 0 and "\u4e00" <= text[l_cur - 1] <= "\u9fff":
            l_cur -= 1
        r_cur = e_idx
        while r_cur < len(text) and "\u4e00" <= text[r_cur] <= "\u9fff":
            r_cur += 1
        prefix_cjk = text[l_cur:s_idx]
        suffix_cjk = text[e_idx:r_cur]
        if raw == "好，吃" and prefix_cjk.endswith(("刚刚", "正好", "恰恰", "最", "更", "就")) and suffix_cjk.startswith("得"):
            return raw
        if raw == "写，在" and prefix_cjk.endswith("拼"):
            return raw
        if not prefix_cjk and not suffix_cjk:
            return merged
        combined = prefix_cjk + merged + suffix_cjk
        target_start = len(prefix_cjk)
        target_end = target_start + len(merged)
        comma_offset = target_start + len(left_part)
        pos = 0
        for tok in _segment_cjk_run(combined, set()):
            t_end = pos + len(tok)
            if pos == target_start and t_end == target_end:
                return merged
            # Also allow when `merged` is an exact prefix/suffix inside a longer known compound (e.g. 高，血压 -> 高血压)
            if pos <= target_start and t_end >= target_end and len(merged) >= 3:
                return merged
            # Allow when a segmented lexical token strictly crosses the comma break (e.g. 腰椎，管狭窄症 -> 腰椎管/狭窄/症)
            if pos < comma_offset < t_end and len(tok) >= 2:
                return merged
            pos = t_end
        # Curated multi-character compounds (len >= 4) in the broken-comma lexicon rarely collide across clause boundaries.
        if len(merged) >= 4:
            return merged
        return raw

    return _BROKEN_COMMA_UNION_RX.sub(_replace_if_lexical, text)


def infer_numbered_pinyin(word: str) -> str | None:
    """Infer uppercase numbered Mandarin pinyin (`QIU1 CI2`) via `POLYPHONE_LEXICON` first, then `pypinyin`."""
    clean = (word or "").strip()
    if not clean:
        return None
    if clean in POLYPHONE_LEXICON:
        return POLYPHONE_LEXICON[clean][0]
    if HAS_PYPINYIN and _pypinyin_fn is not None and _PypinyinStyle is not None:
        sylls = _pypinyin_fn(clean, style=_PypinyinStyle.TONE3, heteronym=False, neutral_tone_with_five=True)
        tokens: list[str] = []
        for s_item in sylls:
            if not s_item or not s_item[0]:
                continue
            tok = s_item[0].upper().replace("Ü", "V")
            if tok and not tok[-1].isdigit():
                tok += "5"
            tokens.append(tok)
        return " ".join(tokens) if tokens else None
    return None

ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
QUOTE_OR_BOOK_RE = re.compile(
    r"《[^》]{1,24}》|“[^”，。！？；：]{1,7}”|‘[^’，。！？；：]{1,7}’|「[^」，。！？；：]{1,7}」|『[^』，。！？；：]{1,7}』"
)
from brand_rules import get_brand_honorific_patterns, get_brand_terms
PERSONA_ROLE_COMPOUND_RE = re.compile(r"[\u4e00-\u9fff]{2}中的[\u4e00-\u9fff]{1,3}(?:学家|学者|医生|医师)")
MIDDLE_DOT_CHAR_RE = re.compile(r"·")
REDUPLICATED_IDIOM_RE = re.compile(
    r"([\u4e00-\u9fff])\1(?!\1)([\u4e00-\u9fff])\2"
    r"|一([\u4e00-\u9fff])\3"
    r"|([整一半大小多少不无有自百千万满全同各人手口心头脚冷热忽时亦载边越非善难好真假生死进出起落来去里外上下左右前后高低深浅长短轻重快慢明暗新旧老少破平顺逆独单双再屡步句字年日夜家户村镇城国代辈处遍次场番声层批群条块片根颗滴])"
    r"(?!\4)([^\W\d_的了着过吗呢吧啊呀])\4(?!\4|\5)([^\W\d_的了着过吗呢吧啊呀])"
)

# Expanded Chinese numeral + quantifier / fraction / historical-span compound matcher
NUMERAL_QUANTIFIER_RE = re.compile(
    r"(?:百分之|千分之|万分之|[零一二三四五六七八九十百千万亿两]+分之)[零一二三四五六七八九十百千万亿两]+(?:点[零一二三四五六七八九]+)?"
    r"|[上下近数几整约超多半第]?[零一二三四五六七八九十百千万亿两半]+(?:点[零一二三四五六七八九]+)?(?:多|余|来|几)?"
    r"(?:个|只|件|条|座|块|粒|滴|克|千克|公斤|斤|两|吨|米|厘米|毫米|千米|尺|寸|里|公里|海里|平方公里|平方米|立方米|"
    r"年|万年|千年|百年|余年|多年|天|日|夜|月|个月|岁|代|世|纪|世纪|年代|"
    r"倍|成|次|场|回|番|种|类|层|重|道|把|口|杯|碗|盘|罐|桶|船|艘|辆|匹|头|枚|张|片|卷|册|部|篇|首|句|字|"
    r"人|名|位|户|家|国|城|邦|州|省|处|项|套|批|群|支|队|具|尊|幅|帧|根|颗|朵|株|棵|双|对|副|顶|面|袋|包|"
    r"秒|分钟|小时|周|毫克|毫升|微克|升|度|级|号)(?:以上|以下|以内|以外|左右)?"
)

# Numeric & ratio range compounds (`六到十米`, `从一到十三`, `一比一`, `百分之十五到二十五`)
NUMERIC_RANGE_RE = re.compile(
    r"(?:从)?(?:百分之|千分之|万分之)?[零一二三四五六七八九十百千万亿两半\d]+(?:点[零一二三四五六七八九\d]+)?"
    r"(?:个|只|件|条|座|米|厘米|毫米|千米|公里|年|天|月|岁|倍|成|次|层|道|号|级|度|分|秒|克|毫克|升|毫升|人|万|亿)?"
    r"(?:到|至|比)[零一二三四五六七八九十百千万亿两半\d]+(?:点[零一二三四五六七八九\d]+)?"
    r"(?:个|只|件|条|座|米|厘米|毫米|千米|公里|年|百年|千年|万年|天|日|月|个月|岁|倍|成|次|层|道|号|级|度|分|秒|克|千克|公斤|吨|毫克|毫升|升|人|万|亿)?"
)

# Domain compounds & syntactic verb-preposition / copula clusters guaranteed to stay intact
DOMAIN_COMPOUND_WORDS: tuple[str, ...] = (
    "古罗马", "罗马人", "罗马帝国", "古希腊", "希腊人", "古埃及", "埃及人", "美索不达米亚", "巴比伦",
    "亚述人", "苏美尔", "苏美尔人", "腓尼基", "腓尼基人", "波斯帝国", "拜占庭", "奥斯曼", "亚得里亚海",
    "地中海", "爱琴海", "北大西洋", "大西洋", "太平洋", "印度洋", "红海", "黑海", "波罗的海",
    "尼罗河", "底格里斯河", "幼发拉底河", "两河流域", "丝绸之路", "茶马古道", "香料之路",
    "苏格兰", "苏格兰裔", "英格兰", "爱尔兰", "威尔士", "法兰西", "德意志", "伊比利亚", "斯堪的纳维亚",
    "阿姆斯特丹", "君士坦丁堡", "亚历山大港", "威尼斯", "佛罗伦萨", "庞贝古城", "克诺索斯",
    "里斯本", "特茹河", "庞巴尔", "巴伊萨", "坦博拉", "松巴哇岛", "弗兰肯斯坦", "马仕朗", "徐家汇",
    "人类学", "人类学家", "考古学", "考古学家", "语言学", "语言学家", "黏着语", "孤立语", "屈折语", "天文学", "天文学家",
    "历史学", "历史学家", "民族志", "田野调查", "探险家", "航海家", "银行家", "修道院",
    "委员会", "皇家学会", "博物馆", "大英博物馆", "卢浮宫", "档案馆", "图书馆", "出版社",
    "外国人", "原住民", "游牧民", "定居者", "手工业", "手工业者", "印刷术", "造纸术", "指南针",
    "总工程师", "工程师", "计算员", "飞行员", "林务官", "基层", "密密麻麻", "共振波", "共振", "强烈",
    "气候系统", "系统", "螺旋桨", "天文台", "调查问卷", "世界杯", "晴空塔", "太极拳", "地球仪", "宽体机",
    "冲水公厕", "公共厕所", "公厕", "下水道", "排水沟", "自来水", "抽水马桶", "存水弯",
    "青铜器", "甲骨文", "楔形文字", "象形文字", "泥板文书", "羊皮纸", "莎草纸", "里程碑",
    "碳十四", "放射性", "同位素", "显微镜", "望远镜", "光谱仪", "基因组", "微生物",
    "多学科", "肠镜", "胃肠镜", "免疫组化", "错配修复", "微卫星", "新辅助", "血红蛋白", "前列腺", "内分泌科", "内分泌", "降压药", "肺水肿", "肾上腺素", "动脉瘤", "病死率", "低血糖", "电解质",
    "釉下彩", "釉上彩", "银探针", "探针", "肛腺感染", "肛腺", "肛瘘", "外口", "内口", "麦角", "麦角菌", "麦角中毒",
    "黄曲霉", "黄曲霉毒素", "圣安东尼", "铅糖", "铅白", "坏血病", "胶原蛋白", "柠檬汁", "黑麦",
    "水墙", "老祖宗", "一万多", "一样", "整村整镇", "整村", "整镇", "整冬", "海淘", "老旧",
    "自己拿", "自己用", "也别", "上嘴唇", "下嘴唇", "上门牙", "下门牙", "带壳", "压力传感器",
    "三分之一", "三分之二", "四分之一", "四分之三", "五分之一", "十分之一", "二分之一", "一比一",
    "欧美", "中世纪", "文艺复兴", "工业革命", "启蒙运动", "新石器", "旧石器", "青铜时代", "铁器时代",
    "意为", "称为", "名为", "译为", "定为", "视为", "列为", "分为", "普路同",
    "就在", "正在", "早在", "远在", "嵌在", "沉在", "藏在", "落在", "站在", "坐在", "躺在", "挂在",
    "贴在", "刻在", "写在", "修在", "建在", "设在", "定在", "留在", "困在", "埋在", "悬在", "架在",
    "排在", "聚在", "挤在", "缩在", "趴在", "跪在", "走在", "活在", "生在", "长在", "躲在", "泡在",
    "回到", "走到", "跑到", "看到", "听到", "找到", "遇到", "碰到", "达到", "直到", "感到", "想到",
    "提到", "讲到", "谈到", "轮到", "落到", "升到", "降到", "掉到", "涨到", "传到", "搬到", "送到",
    "来自", "出自", "源自", "源于", "属于", "在于", "死于", "始于", "终于", "至于", "由于", "对于", "关于", "善于", "敢于",
    "恰恰是", "正是", "却是", "才是", "就是", "都是", "也是", "只是", "乃是", "简直是", "根本不是", "绝不是", "并不是", "不只是", "不仅是",
    "那个", "这个", "哪个", "每个", "每一个", "那场", "这场", "那座", "这座", "那颗", "这颗", "那扇", "这扇", "绝不",
    "晨僵", "听视力", "当时", "以及", "其他", "中脉",
)

# High-precision unambiguous Chinese typo & miswritten-character lexicon (`错别字` -> canonical)
KNOWN_TYPO_CORRECTIONS: dict[str, str] = {
    "份量": "分量",
    "阀值": "阈值",
    "脉博": "脉搏",
    "松驰": "松弛",
    "幅射": "辐射",
    "震憾": "震撼",
    "振撼": "震撼",
    "针炙": "针灸",
    "急燥": "急躁",
    "烦燥": "烦躁",
    "腹泄": "腹泻",
    "迫不急待": "迫不及待",
    "按步就班": "按部就班",
    "嘎然而止": "戛然而止",
    "走头无路": "走投无路",
    "再接再励": "再接再厉",
    "一愁莫展": "一筹莫展",
    "穿流不息": "川流不息",
    "名符其实": "名副其实",
    "默守成规": "墨守成规",
    "默守陈规": "墨守成规",
    "世外桃园": "世外桃源",
    "金榜提名": "金榜题名",
    "如火如茶": "如火如荼",
    "相形见拙": "相形见绌",
    "脍灸人口": "脍炙人口",
    "病入膏盲": "病入膏肓",
    "痉孪": "痉挛",
    "炫晕": "眩晕",
    "膨涨": "膨胀",
    "坍踏": "坍塌",
    "倒踏": "倒塌",
    "废虚": "废墟",
    "防碍": "妨碍",
    "凑和": "凑合",
    "报歉": "抱歉",
    "振耳欲聋": "震耳欲聋",
    "共震": "共振",
    "地振": "地震",
}
TYPO_UNION_RE = re.compile(
    "|".join(sorted((re.escape(k) for k in KNOWN_TYPO_CORRECTIONS), key=len, reverse=True))
)

# Fallback core disyllabic/trisyllabic vocabulary when neither jieba nor OS ICU is available
CORE_FALLBACK_WORDS: tuple[str, ...] = (
    "自己", "中国", "上海", "北京", "广州", "学生", "学者", "存在", "方向", "通用", "女性", "男性",
    "青年", "发明", "发现", "统计", "病历", "周围", "性命", "香水", "香料", "如何", "为何", "佛珠",
    "规程", "下班", "上班", "使用", "记录", "记载", "历史", "文化", "文明", "社会", "国家", "城市",
    "帝国", "王朝", "神庙", "祭司", "泥板", "铭文", "契约", "档案", "行会", "行业", "银行", "作坊",
    "当铺", "商队", "贸易", "航线", "海洋", "大陆", "山脉", "河流", "森林", "沙漠", "草原", "岛屿",
    "科学", "技术", "医学", "医院", "医生", "患者", "症状", "治疗", "手术", "感染", "细菌", "病毒",
    "基因", "演化", "进化", "气候", "地震", "火山", "洪水", "海啸", "神话", "传说", "仪式", "禁忌",
)

# Conjunction/adverb second-chars that can legitimately start a new clause after a single-char word,
# EXCEPT when forming genuine lexical conjunctions/nouns listed in LEGIT_FUNCTION_COMPOUNDS.
CLAUSE_HEAD_FUNCTION_CHARS = set("但却而并且或则仍又也都就才便更还再")
LEGIT_FUNCTION_COMPOUNDS = {
    "而且", "并且", "不但", "不仅", "然而", "从而", "进而", "否则", "即便", "哪怕",
    "虽然", "依然", "仍然", "再度", "再次", "从此", "就此", "天才", "人才", "刚才",
    "口才", "秀才", "成就", "迁就", "造就", "将就", "首都", "成都", "京都", "古都",
    "大都", "全都", "生还", "归还", "偿还", "退还", "发还", "返还", "还原", "还有",
    "还要", "还会", "还能", "合并", "吞并", "一并", "兼并", "变更", "更换", "更新",
    "更加", "不便", "方便", "顺便", "轻便", "简便", "随便", "即便", "便秘", "便血",
    "就在", "正在", "早在", "远在", "恰恰", "绝不", "更加",
}

# Natural discourse/clause-head tokens for word-safe clause & subtitle splitting
# (Excludes bare single-char prepositions like `在/到/从/把/用/给` which glue tightly to preceding verbs/adverbs!)
SAFE_BREAK_BEFORE: tuple[str, ...] = (
    "从而", "进而", "于是", "因此", "所以", "而且", "并且", "以及", "同时", "随后", "此后",
    "最终", "终于", "实为", "正是", "恰恰是", "恰是", "却是", "则是", "都是", "也是", "成了",
    "变成", "化作", "化为", "揭开", "证实", "证明", "显示", "发现", "不仅", "不但",
    "反而", "甚至", "尤其", "依然", "仍然", "早已",
    "再度", "再次", "共同", "一起", "一举", "瞬间", "彻底", "重新", "借此", "由此",
    "至此", "从此", "唯有", "只有", "只要", "一旦", "如果", "哪怕", "虽然", "尽管",
    "无论", "不管", "为了", "足以", "能够", "可以", "必须", "不得不",
    "但", "却", "而", "再",
)
SAFE_BREAK_AFTER: tuple[str, ...] = ("后", "时", "里", "中", "外", "前", "间", "内", "下", "上")

# Syntactic enclitic / proclitic regexes preventing grammatical particle chopping (`，的`, `/的`, `最，开阔`, `六/到十`)
ENCLITIC_DE_OK_RE = re.compile(r"^的(?:确|士|卢)")
ENCLITIC_LE_OK_RE = re.compile(r"^了(?:解|不起|结|断|然|却|如指掌|无|得|事)")
ENCLITIC_ZHE_OK_RE = re.compile(r"^着(?:手|陆|重|想|迷|急|落|眼|力|实|火|凉|魔|装|色)")
ENCLITIC_GUO_OK_RE = re.compile(
    r"^过(?:去|来|度|于|多|少|分|程|后|年|冬|节|半|关|河|夜|目|世|失|滤|敏|山|往|早|晚|快|慢|高|低|长|短|重|轻|硬|量|载|剩|期|瘾|错|问|日|不|人|客|路|桥|境|界|堂|场|火|水|电|了|一|两|二|三|四|五|六|七|八|九|十|几|\d|道|劳|激|头|时|站)"
)
ENCLITIC_DEI_OK_RE = re.compile(
    r"^得(?:到|以|知|失|罪|体|当|力|意|救|病|分|主|天|不|益|宠|逞|胜|手|志|道|名|利|靠|看|先|用|去|做|吃|喝|查|防|找|等|问|把|让|请|赶紧|立刻|马上|注意|小心|过敏|感冒|流感|肺炎|癌|心梗|脑梗|痛风|结石|糖尿|高血压|湿疹|鼻炎|哮喘|胃炎|肝炎|肾炎|甲亢|甲减)"
)
DEGREE_PROCLITIC_END_RE = re.compile(r"(?:(?<!之)最|(?<![变修改])更|(?<![北南两终太无登达至电阳阴正负磁栅源])极)$")
BOUND_LOC_VERB_END_RE = re.compile(
    r"(?:嵌|沉|藏|落|站|坐|躺|挂|贴|刻|写|修|建|设|定|留|困|埋|悬|架|排|聚|挤|缩|趴|跪|躲|泡|浸|住|睡)$"
)
PREPOSITION_OR_COVERB_END_RE = re.compile(
    r"(?:(?<![一两二三四五六七八九十百千万半几每这那火门握车扫拖刀手茶壶枪伞])把"
    r"|(?<![棉夹羽绒丝绸毛毯铺盖衣石植])被"
    r"|(?<![名大老猛主少中上准神宿败残勇悍女小])将"
    r"|(?<![方风志意倾导动去双单反内外交横纵逆顺偏航靶变转改换])向"
    r"|(?<![来过以向神独交常日昔])往"
    r"|(?<![随侍仆跟顺服盲依主])从"
    r"|(?:自己|亲手|随手|顺手|徒手|直接|专门|干脆)(?:拿|用))$",
)
BOUND_COMPLEMENT_DE_END_RE = re.compile(r"(?<![获取赢博落购测算录所心难觉懂记认舍顾怪恨巴免省非必值少])[\u4e00-\u9fff]得$")
BOUND_ADVERB_END_RE = re.compile(r"(?:还没|尚未|未曾|从未|偏偏全|全都)$")


# Load single declarative pronunciation SSOT shared with `breeze_homophone_compiler.py` and Rust `opl-preflight`.
_PRON_SSOT_PATH = Path(__file__).with_name("mandarin_pronunciation_ssot.json")
try:
    _PRON_SSOT_DATA: dict[str, Any] = (
        json.loads(_PRON_SSOT_PATH.read_text(encoding="utf-8"))
        if _PRON_SSOT_PATH.is_file()
        else {}
    )
except Exception:  # pragma: no cover
    _PRON_SSOT_DATA = {}

# Cross-domain polyphone lexicon derived from `mandarin_pronunciation_ssot.json`:
# phrase -> (canonical_pinyin, target_polyphone_char, auto_annotate_tier1, note)
POLYPHONE_LEXICON: dict[str, tuple[str, str, bool, str]] = {
    phrase: (
        str(entry["pinyin"]),
        str(entry.get("target_char") or phrase[0]),
        bool(entry.get("auto_annotate", False)),
        str(entry.get("note") or ""),
    )
    for phrase, entry in (_PRON_SSOT_DATA.get("lexicon") or {}).items()
    if isinstance(entry, dict) and entry.get("pinyin")
}

_LEXICON_BLOCK_GUARDS: dict[str, tuple[re.Pattern[str] | None, re.Pattern[str] | None]] = {
    phrase: (
        re.compile(str(entry["block_left_re"])) if entry.get("block_left_re") else None,
        re.compile(str(entry["block_right_re"])) if entry.get("block_right_re") else None,
    )
    for phrase, entry in (_PRON_SSOT_DATA.get("lexicon") or {}).items()
    if isinstance(entry, dict) and (entry.get("block_left_re") or entry.get("block_right_re"))
}

_POLYPHONE_CONTEXT_RULES: list[dict[str, Any]] = [
    {
        "id": str(r["id"]),
        "regex": re.compile(str(r["pattern"])),
        "pinyin": str(r.get("pinyin") or ""),
        "annotate_word": str(r.get("annotate_word") or ""),
        "auto_annotate": bool(r.get("auto_annotate", False)),
        "note": str(r.get("note") or ""),
    }
    for r in (_PRON_SSOT_DATA.get("context_rules") or [])
    if isinstance(r, dict) and r.get("pattern") and r.get("pinyin")
]

# Legacy fallback dictionary retained only if SSOT JSON is absent during partial sync.
if not POLYPHONE_LEXICON:
    POLYPHONE_LEXICON = {
    # --- Historical, Archaeological & Geographical Proper Nouns / Terms ---
    "龟兹": ("QIU1 CI2", "龟", True, "西域古国名读 qiū cí，勿读 guī zī"),
    "吐蕃": ("TU3 BO1", "蕃", True, "唐代藏族政权名读 tǔ bō，勿读 tǔ fān"),
    "大宛": ("DA4 YUAN1", "宛", True, "汉代西域国名读 dà yuān，勿读 dà wǎn"),
    "单于": ("CHAN2 YU2", "单", True, "匈奴君主称号读 chán yú，勿读 dān yú"),
    "可汗": ("KE4 HAN2", "汗", True, "游牧君主称号读 kè hán，勿读 kě hàn"),
    "高句丽": ("GAO1 GOU1 LI2", "句", True, "古政权名读 gāo gōu lí，勿读 gāo jù lì"),
    "阿房宫": ("E1 PANG2 GONG1", "房", True, "秦代宫殿名读 ē páng gōng，勿读 ā fáng gōng"),
    "会稽": ("KUAI4 JI1", "会", True, "古地名读 kuài jī，勿读 huì jī"),
    "番禺": ("PAN1 YU2", "番", True, "广东地名读 pān yú，勿读 fān yú"),
    "秘鲁": ("BI4 LU3", "秘", True, "南美国名读 bì lǔ，勿读 mì lǔ"),
    "秘色": ("BI4 SE4", "秘", True, "越窑秘色瓷读 bì sè，勿读 mì sè"),
    "秘色瓷": ("BI4 SE4 CI2", "秘", True, "越窑秘色瓷读 bì sè cí，勿读 mì sè cí"),
    "罗布泊": ("LUO2 BU4 PO1", "泊", True, "湖泊专名读 luó bù pō，勿读 bó"),
    "湖泊": ("HU2 PO1", "泊", True, "水体名词读 hú pō，勿读 bó"),
    "血泊": ("XUE4 PO1", "泊", True, "血泊读 xuè pō，勿读 bó"),
    "停泊": ("TING2 BO2", "泊", True, "船只停泊读 tíng bó，勿读 pō"),
    "漂泊": ("PIAO1 BO2", "泊", True, "漂泊读 piāo bó，勿读 pō"),
    "拓片": ("TA4 PIAN4", "拓", True, "碑刻传拓品读 tà piàn，勿读 tuò piàn"),
    "拓本": ("TA4 BEN3", "拓", True, "碑帖拓本读 tà běn，勿读 tuò běn"),
    "传拓": ("CHUAN2 TA4", "拓", True, "金石传拓技艺读 chuán tà，勿读 tuò"),
    "商贾": ("SHANG1 GU3", "贾", True, "古代商人称商贾读 shāng gǔ，勿读 jiǎ"),
    "行会": ("HANG2 HUI4", "行", True, "手工业/商业组织读 háng huì，勿读 xíng huì"),
    "行业": ("HANG2 YE4", "行", True, "职业门类读 háng yè，勿读 xíng yè"),
    "银行业": ("YIN2 HANG2 YE4", "行", True, "金融行业读 yín háng yè"),
    "银行家": ("YIN2 HANG2 JIA1", "行", True, "银行家读 yín háng jiā"),
    "银行": ("YIN2 HANG2", "行", True, "银行读 yín háng"),
    "外行": ("WAI4 HANG2", "行", True, "外行读 wài háng"),
    "内行": ("NEI4 HANG2", "行", True, "内行读 nèi háng"),
    "作坊": ("ZUO1 FANG5", "作", True, "手工作坊读阴平轻声 zuō fang，勿读 zuò fāng"),
    "当铺": ("DANG4 PU4", "当", True, "典当铺读去声 dàng pù，勿读 dāng pū"),
    "档案": ("DANG4 AN4", "档", True, "档案读去声 dàng àn，勿读上声 dǎng"),
    "档案馆": ("DANG4 AN4 GUAN3", "档", True, "档案馆读去声 dàng àn guǎn"),
    "地壳": ("DI4 QIAO4", "壳", True, "地质术语地壳读 dì qiào，勿读 ké"),
    "甲壳": ("JIA3 QIAO4", "壳", True, "甲壳读 jiǎ qiào，勿读 ké"),
    "躯壳": ("QU1 QIAO4", "壳", True, "躯壳读 qū qiào，勿读 ké"),
    "星宿": ("XING1 XIU4", "宿", True, "天文星宿读 xīng xiù，勿读 sù"),
    "二十八宿": ("ER4 SHI2 BA1 XIU4", "宿", True, "二十八宿读 èr shí bā xiù，勿读 sù"),
    "角色": ("JUE2 SE4", "角", True, "角色统读 jué sè，勿读 jiǎo sè"),
    "主角": ("ZHU3 JUE2", "角", True, "主角统读 zhǔ jué，勿读 jiǎo"),
    "配角": ("PEI4 JUE2", "角", True, "配角统读 pèi jué，勿读 jiǎo"),
    "角斗": ("JUE2 DOU4", "角", True, "角斗/角斗士读 jué dòu，勿读 jiǎo"),
    "角斗士": ("JUE2 DOU4 SHI4", "角", True, "角斗士读 jué dòu shì"),
    "供给": ("GONG1 JI3", "给", True, "供给读 gōng jǐ，勿读 gòng gěi"),
    "补给": ("BU3 JI3", "给", True, "物资补给读 bǔ jǐ，勿读 gěi"),
    "配给": ("PEI4 JI3", "给", True, "配给制读 pèi jǐ，勿读 gěi"),
    "自给自足": ("ZI4 JI3 ZI4 ZU2", "给", True, "自给自足读 zì jǐ zì zú，勿读 gěi"),
    "给予": ("JI3 YU3", "给", True, "书面语给予读 jǐ yǔ，勿读 gěi"),
    "家畜": ("JIA1 CHU4", "畜", True, "名词家畜读 jiā chù，勿读 xù"),
    "牲畜": ("SHENG1 CHU4", "畜", True, "名词牲畜读 shēng chù，勿读 xù"),
    "畜牧": ("XU4 MU4", "畜", True, "动词性畜牧读 xù mù，勿读 chù"),
    "畜牧业": ("XU4 MU4 YE4", "畜", True, "畜牧业读 xù mù yè"),
    "记载": ("JI4 ZAI3", "载", True, "史籍记载读上声 jì zǎi，勿读去声 zài"),
    "刊载": ("KAN1 ZAI3", "载", True, "报刊刊载读上声 kān zǎi"),
    "连载": ("LIAN2 ZAI3", "载", True, "连载读上声 lián zǎi"),
    "满载": ("MAN3 ZAI4", "载", True, "满载读去声 mǎn zài，勿读 zǎi"),
    "装载": ("ZHUANG1 ZAI4", "载", True, "装载读去声 zhuāng zài"),
    "承载": ("CHENG2 ZAI4", "载", True, "承载读去声 chéng zài"),
    "载体": ("ZAI4 TI3", "载", True, "载体读去声 zài tǐ"),
    "发酵": ("FA1 JIAO4", "酵", True, "发酵统读 fā jiào，勿读 xiào"),
    "契丹": ("QI4 DAN1", "契", True, "契丹读 qì dān，勿读 xiè"),
    "契约": ("QI4 YUE1", "契", True, "契约读去声 qì yuē，勿读 qī"),
    "默契": ("MO4 QI4", "契", True, "默契读去声 mò qì"),
    "殷商": ("YIN1 SHANG1", "殷", True, "朝代名殷商读阴平 yīn shāng"),
    "殷墟": ("YIN1 XU1", "殷", True, "安阳殷墟读阴平 yīn xū"),
    "殷红": ("YAN1 HONG2", "殷", True, "深红色殷红读 yān hóng，勿读 yīn"),
    "朝鲜": ("CHAO2 XIAN3", "鲜", True, "朝鲜读 cháo xiǎn，勿读阴平 xiān"),
    "鲜为人知": ("XIAN3 WEI2 REN2 ZHI1", "鲜", True, "少有人知读上声 xiǎn，勿读阴平 xiān"),
    "屡见不鲜": ("LV3 JIAN4 BU4 XIAN1", "鲜", True, "屡见不鲜读阴平 xiān"),
    "参差": ("CEN1 CI1", "参", True, "参差不齐读 cēn cī，勿读 cān chā"),
    "参差不齐": ("CEN1 CI1 BU4 QI2", "参", True, "参差不齐读 cēn cī bù qí"),
    "人参": ("REN2 SHEN1", "参", True, "人参读 rén shēn"),
    "海参": ("HAI3 SHEN1", "参", True, "海参读 hǎi shēn"),
    "模样": ("MU2 YANG4", "模", True, "模样读阳平 mú yàng，勿读 mó"),
    "模具": ("MU2 JU4", "模", True, "模具读阳平 mú jù，勿读 mó"),
    "模板": ("MU2 BAN3", "模", True, "模板读阳平 mú bǎn，勿读 mó"),
    "字模": ("ZI4 MU2", "模", True, "活字字模读 zì mú"),
    "勉强": ("MIAN3 QIANG3", "强", True, "勉强读上声 miǎn qiǎng"),
    "强迫": ("QIANG3 PO4", "强", True, "强迫统读上声 qiǎng pò，勿读阳平 qiáng"),
    "强制": ("QIANG2 ZHI4", "强", False, "强制读阳平 qiáng zhì"),
    "倔强": ("JUE2 JIANG4", "强", True, "倔强读 jué jiàng，勿读 qiáng"),
    "着陆": ("ZHUO2 LU4", "着", True, "着陆读 zhuó lù，勿读 zháo"),
    "着手": ("ZHUO2 SHOU3", "着", True, "着手读 zhuó shǒu，勿读 zháo"),
    "着重": ("ZHUO2 ZHONG4", "着", True, "着重读 zhuó zhòng，勿读 zháo"),
    "执着": ("ZHI2 ZHUO2", "着", True, "执着读 zhí zhuó"),
    "沉着": ("CHEN2 ZHUO2", "着", True, "沉着冷静读 chén zhuó"),
    "黏着语": ("NIAN2 ZHUO2 YU3", "着", True, "语言学术语黏着语读 nián zhuó yǔ，勿读轻声 zhe"),
    "黏着": ("NIAN2 ZHUO2", "着", True, "黏着读 nián zhuó，勿读轻声 zhe"),
    "附着": ("FU4 ZHUO2", "着", True, "附着读 fù zhuó，勿读轻声 zhe"),
    "炮制": ("PAO2 ZHI4", "炮", True, "中药炮制/如法炮制读阳平 páo zhì，勿读 pào"),
    "如法炮制": ("RU2 FA3 PAO2 ZHI4", "炮", True, "如法炮制读阳平 páo"),
    "曝光": ("BAO4 GUANG1", "曝", True, "曝光读 bào guāng，勿读 pù"),
    "症结": ("ZHENG1 JIE2", "症", True, "症结读阴平 zhēng jié，勿读去声 zhèng"),
    "炽热": ("CHI4 RE4", "炽", True, "炽热读 chì rè，勿读 zhì"),
    "驯化": ("XUN4 HUA4", "驯", True, "动植物驯化统读去声 xùn huà，勿读阳平 xún"),
    "驯服": ("XUN4 FU2", "驯", True, "驯服统读去声 xùn fú，勿读阳平 xún"),
    "剥削": ("BO1 XUE1", "削", True, "剥削读 bō xuē，勿读 xiāo"),
    "削减": ("XUE1 JIAN3", "削", True, "削减读 xuē jiǎn，勿读 xiāo"),
    "瘦削": ("SHOU4 XUE1", "削", True, "瘦削读 shòu xuē，勿读 xiāo"),
    "埋怨": ("MAN2 YUAN4", "埋", True, "埋怨读 mán yuàn，勿读 mái"),
    "关卡": ("GUAN1 QIA3", "卡", True, "关卡读 guān qiǎ，勿读 kǎ"),
    "单薄": ("DAN1 BO2", "薄", True, "单薄读 dān bó，勿读 báo"),
    "刻薄": ("KE4 BO2", "薄", True, "刻薄读 kè bó"),
    "重创": ("ZHONG4 CHUANG1", "创", True, "遭受重创读 zhòng chuāng，勿读 chuàng"),
    "创伤": ("CHUANG1 SHANG1", "创", True, "创伤读阴平 chuāng shāng，勿读 chuàng"),
    "创面": ("CHUANG1 MIAN4", "创", True, "创面读阴平 chuāng miàn，勿读 chuàng"),
    "微创": ("WEI1 CHUANG1", "创", True, "微创读阴平 wēi chuāng，勿读 chuàng"),
    "冠冕": ("GUAN1 MIAN3", "冠", True, "礼冠冠冕读阴平 guān miǎn，勿读 guàn"),
    "王冠": ("WANG2 GUAN1", "冠", True, "王冠读阴平 wáng guān，勿读 guàn"),
    "皇冠": ("HUANG2 GUAN1", "冠", True, "皇冠读阴平 huáng guān，勿读 guàn"),
    "夺冠": ("DUO2 GUAN4", "冠", True, "夺冠读去声 duó guàn"),
    "冠军": ("GUAN4 JUN1", "冠", True, "冠军读去声 guàn jūn"),
    "度量衡": ("DU4 LIANG4 HENG2", "量", True, "度量衡中量指容量器具读去声 dù liàng héng"),
    "丈量": ("ZHANG4 LIANG2", "量", True, "丈量读阳平 zhàng liáng"),
    "测量": ("CE4 LIANG2", "量", True, "测量读阳平 cè liáng"),
    "估量": ("GU1 LIANG2", "量", True, "估量读阳平 gū liáng"),
    "剂量": ("JI4 LIANG4", "量", False, "剂量读去声 jì liàng"),
    "尽量": ("JIN3 LIANG4", "尽", True, "尽量读上声 jǐn liàng"),
    "尽管": ("JIN3 GUAN3", "尽", False, "尽管读上声 jǐn guǎn"),
    "处决": ("CHU3 JUE2", "处", True, "处决读上声 chǔ jué，勿读 chù"),
    "处罚": ("CHU3 FA2", "处", True, "处罚读上声 chǔ fá，勿读 chù"),
    "处理": ("CHU3 LI3", "处", False, "处理读上声 chǔ lǐ"),
    "处置": ("CHU3 ZHI4", "处", True, "处置读上声 chǔ zhì"),
    "处方": ("CHU3 FANG1", "处", True, "处方读上声 chǔ fāng"),
    "处方药": ("CHU3 FANG1 YAO4", "处", True, "处方药读上声 chǔ fāng yào"),
    "屏息": ("BING3 XI1", "屏", True, "屏息读上声 bǐng xī，勿读 píng"),
    "屏气": ("BING3 QI4", "屏", True, "屏气读上声 bǐng qì，勿读 píng"),
    "屏住呼吸": ("BING3 ZHU4 HU1 XI1", "屏", True, "屏住呼吸读上声 bǐng"),
    "刹那": ("CHA4 NA4", "刹", True, "刹那读 chà nà，勿读 shā"),
    "禅宗": ("CHAN2 ZONG1", "禅", True, "禅宗读阳平 chán zōng，勿读 shàn"),
    "封禅": ("FENG1 SHAN4", "禅", True, "帝王泰山封禅读 fēng shàn，勿读 chán"),
    "禅让": ("SHAN4 RANG4", "禅", True, "禅让读 shàn ràng，勿读 chán"),
    "校勘": ("JIAO4 KAN1", "校", True, "古籍校勘读 jiào kān，勿读 xiào"),
    "校对": ("JIAO4 DUI4", "校", True, "校对读 jiào duì，勿读 xiào"),
    "拓荒": ("TUO4 HUANG1", "拓", False, "开拓荒地读 tuò huāng"),
    "开拓": ("KAI1 TUO4", "拓", False, "开拓读 kāi tuò"),

    # --- Clinical & General Biology / Medical Polyphones (1:1 synced with med-autocast) ---
    "粘连": ("ZHAN1 LIAN2", "粘", True, "医学粘连读阴平 zhān lián，勿读 nián"),
    "黏膜": ("NIAN2 MO2", "黏", False, "黏膜读阳平 nián mó"),
    "便秘": ("BIAN4 BI4", "秘", True, "便秘统读 biàn bì，勿读 mì"),
    "大腹便便": ("DA4 FU4 PIAN2 PIAN2", "便", True, "大腹便便读 pián pián"),
    "冠状动脉": ("GUAN1 ZHUANG4 DONG4 MAI4", "冠", True, "冠状动脉读阴平 guān"),
    "冠脉": ("GUAN1 MAI4", "冠", True, "冠脉读阴平 guān mài"),
    "冠心病": ("GUAN1 XIN1 BING4", "冠", True, "冠心病读阴平 guān xīn bìng"),
    "肺栓塞": ("FEI4 SHUAN1 SE4", "塞", True, "肺栓塞读去声 sè，勿读 sāi"),
    "栓塞": ("SHUAN1 SE4", "塞", True, "栓塞读去声 sè，勿读 sāi"),
    "梗塞": ("GENG3 SE4", "塞", True, "梗塞读去声 sè，勿读 sāi"),
    "鼻塞": ("BI2 SE4", "塞", True, "医学鼻塞读去声 bí sè"),
    "非甾体": ("FEI1 ZAI1 TI3", "甾", True, "非甾体读阴平 fēi zāi tǐ"),
    "甾体": ("ZAI1 TI3", "甾", True, "甾体读阴平 zāi tǐ"),
    "细菌": ("XI4 JUN1", "菌", True, "细菌读阴平 xì jūn，勿读 jùn"),
    "真菌": ("ZHEN1 JUN1", "菌", True, "真菌读阴平 zhēn jūn，勿读 jùn"),
    "耐药菌": ("NAI4 YAO4 JUN1", "菌", True, "耐药菌读阴平 jūn"),
    "链球菌": ("LIAN4 QIU2 JUN1", "菌", True, "链球菌读阴平 jūn"),
    "菌群": ("JUN1 QUN2", "菌", True, "菌群读阴平 jūn qún"),
    "抗菌": ("KANG4 JUN1", "菌", True, "抗菌读阴平 kàng jūn"),
    "埃希菌": ("AI1 XI1 JUN1", "菌", True, "埃希菌读阴平 jūn"),
    "乳酸杆菌": ("RU3 SUAN1 GAN3 JUN1", "菌", True, "乳酸杆菌读 gǎn jūn"),
    "破伤风杆菌": ("PO4 SHANG1 FENG1 GAN3 JUN1", "菌", True, "破伤风杆菌读 gǎn jūn"),
    "幽门螺杆菌": ("YOU1 MEN2 LUO2 GAN3 JUN1", "菌", True, "幽门螺杆菌读 gǎn jūn"),
    "致病菌": ("ZHI4 BING4 JUN1", "菌", True, "致病菌读阴平 jūn"),
    "杂菌": ("ZA2 JUN1", "菌", True, "杂菌读阴平 jūn"),
    "无菌": ("WU2 JUN1", "菌", True, "无菌读阴平 jūn"),
    "菌尿": ("JUN1 NIAO4", "菌", True, "菌尿读阴平 jūn niào"),
    "益生菌": ("YI4 SHENG1 JUN1", "菌", True, "益生菌读阴平 jūn"),
    "菌斑": ("JUN1 BAN1", "菌", True, "牙菌斑读阴平 jūn bān"),
    "铋剂": ("BI4 JI4", "铋", True, "铋剂读去声 bì jì"),
    "咯血": ("KA3 XUE4", "咯", True, "咯血读 kǎ，严禁读 luò"),
    "抽血": ("CHOU1 XUE4", "血", False, "抽血读 chōu xuè"),
    "血钠": ("XUE4 NA4", "血", False, "血钠读 xuè nà"),
    "血压": ("XUE4 YA1", "血", False, "血压读 xuè yā"),
    "高血压": ("GAO1 XUE4 YA1", "血", False, "高血压读 gāo xuè yā"),
    "血常规": ("XUE4 CHANG2 GUI1", "血", False, "血常规读 xuè cháng guī"),
    "血糖": ("XUE4 TANG2", "血", False, "血糖读 xuè táng"),
    "血脂": ("XUE4 ZHI1", "血", False, "血脂读 xuè zhī"),
    "贫血": ("PIN2 XUE4", "血", False, "贫血读 pín xuè"),
    "出血": ("CHU1 XUE4", "血", False, "出血读 chū xuè"),
    "止血": ("ZHI3 XUE4", "血", False, "止血读 zhǐ xuè"),
    "带血": ("DAI4 XUE4", "血", False, "带血读 dài xuè"),
    "便血": ("BIAN4 XUE4", "血", False, "便血审音统读 biàn xuè"),
    "血管": ("XUE4 GUAN3", "血", False, "血管读 xuè guǎn"),
    "血栓": ("XUE4 SHUAN1", "血", False, "血栓读 xuè shuān"),
    "尿潴留": ("NIAO4 ZHU1 LIU2", "潴", True, "尿潴留读 niào zhū liú，勿读 chǔ"),
    "会阴": ("HUI4 YIN1", "会", True, "解剖词会阴读 huì yīn"),
    "枸橼酸": ("JU3 YUAN2 SUAN1", "枸", True, "枸橼酸读 jǔ yuán suān，勿读 gǒu"),
    "焯水": ("CHAO1 SHUI3", "焯", True, "焯水读阴平 chāo shuǐ，严禁读 zhuó"),
    "焯烫": ("CHAO1 TANG4", "焯", True, "焯烫读阴平 chāo tàng，严禁读 zhuó"),
    "踝泵": ("HUAI2 BENG4", "踝", True, "踝泵读阳平 huái bèng，勿读 guǒ"),
    "踝关节": ("HUAI2 GUAN1 JIE2", "踝", True, "踝关节读阳平 huái"),
    "腘窝": ("GUO2 WO1", "腘", True, "腘窝读阳平 guó wō，勿读 guō"),
    "椎间盘": ("ZHUI1 JIAN1 PAN2", "椎", True, "椎间盘读阴平 zhuī，勿读 chuí"),
    "颈椎": ("JING3 ZHUI1", "椎", True, "颈椎读阴平 zhuī"),
    "腰椎": ("YAO1 ZHUI1", "椎", True, "腰椎读阴平 zhuī"),
    "髓核": ("SUI3 HE2", "髓", False, "髓核读 suǐ hé"),
    "纤维环": ("XIAN1 WEI2 HUAN2", "纤", True, "纤维环读阴平 xiān，勿读 qiàn"),
    "半月板": ("BAN4 YUE4 BAN3", "板", False, "半月板读 bàn yuè bǎn"),
    "交锁": ("JIAO1 SUO3", "锁", False, "交锁读 jiāo suǒ"),
    "弹响": ("TAN2 XIANG3", "弹", True, "关节弹响读阳平 tán xiǎng，勿读 dàn"),
    "正骨": ("ZHENG4 GU3", "骨", False, "正骨读 zhèng gǔ"),
    "骨盆": ("GU3 PEN2", "骨", False, "骨盆读上声 gǔ pén"),
    "骨松": ("GU3 SONG1", "骨", False, "骨松读上声 gǔ sōng"),
    "骨质": ("GU3 ZHI4", "骨", False, "骨质读上声 gǔ zhì"),
    "骨骼": ("GU3 GE2", "骨", False, "骨骼读上声 gǔ gé"),
    "耻骨": ("CHI3 GU3", "骨", False, "耻骨读上声 chǐ gǔ"),
    "伪影": ("WEI3 YING3", "伪", True, "影像伪影统读上声 wěi yǐng，勿读 wèi"),
    "造影剂": ("ZAO4 YING3 JI4", "造", False, "造影剂读 zào yǐng jì"),
    "蛛网膜": ("ZHU1 WANG3 MO2", "蛛", False, "蛛网膜读 zhū wǎng mó"),
    "腔隙": ("QIANG1 XI4", "隙", True, "腔隙读去声 qiāng xì"),
    "子囊": ("ZI3 NANG2", "囊", False, "子囊读 zǐ náng"),
    "脑萎缩": ("NAO3 WEI3 SUO1", "萎", True, "萎缩读上声 wěi suō，勿读 wēi"),
    "泌乳素": ("MI4 RU3 SU4", "泌", True, "分泌/泌乳素读去声 mì，勿读 bì"),
    "分泌": ("FEN1 MI4", "泌", False, "分泌读去声 fēn mì"),
    "泌尿": ("MI4 NIAO4", "泌", False, "泌尿读去声 mì niào"),
    "妊娠": ("REN4 SHEN1", "娠", True, "妊娠读 rèn shēn，勿读 chén"),
    "痤疮": ("CUO2 CHUANG1", "痤", True, "痤疮读 cuó chuāng"),
    "瘙痒": ("SAO4 YANG3", "瘙", True, "瘙痒读去声 sào yǎng，勿读 sāo"),
    "龋齿": ("QU3 CHI3", "龋", True, "龋齿读上声 qǔ chǐ，勿读 yǔ"),
    "睑板腺": ("JIAN3 BAN3 XIAN4", "睑", True, "睑板腺读上声 jiǎn，勿读 liǎn"),
    "潜伏": ("QIAN2 FU2", "潜", True, "潜伏读阳平 qián fú，勿读 qiǎn"),
    "潜伏期": ("QIAN2 FU2 QI1", "潜", True, "潜伏期读阳平 qián fú qī"),
    "假性": ("JIA3 XING4", "假", True, "假性读上声 jiǎ xìng"),
    "代偿": ("DAI4 CHANG2", "偿", True, "代偿读阳平 dài cháng"),
    "转氨酶": ("ZHUAN3 AN1 MEI2", "转", True, "转氨酶读上声 zhuǎn，勿读 zhuàn"),
    "重影": ("CHONG2 YING3", "重", True, "视物重影读阳平 chóng yǐng"),
    "重建": ("CHONG2 JIAN4", "重", False, "重建读阳平 chóng jiàn"),
    "重度": ("ZHONG4 DU4", "重", False, "重度读去声 zhòng dù"),
    "加重": ("JIA1 ZHONG4", "重", False, "加重读去声 jiā zhòng"),
    "长期": ("CHANG2 QI1", "长", False, "长期读阳平 cháng qī"),
    "生长": ("SHENG1 ZHANG3", "长", False, "生长读上声 shēng zhǎng"),
    "调节": ("TIAO2 JIE2", "调", False, "调节读阳平 tiáo jié"),
    "调整": ("TIAO2 ZHENG3", "调", False, "调整读阳平 tiáo zhěng"),
    "调理": ("TIAO2 LI3", "调", False, "调理读阳平 tiáo lǐ"),
    "调药": ("TIAO2 YAO4", "调", True, "调药读阳平 tiáo yào"),
    "双相": ("SHUANG1 XIANG4", "相", False, "双相读去声 shuāng xiàng"),
    "恶心": ("E3 XIN1", "恶", True, "症状恶心读上声 ě xīn，勿读 è"),
    "眩晕": ("XUAN4 YUN1", "晕", True, "医学眩晕统读阴平 xuàn yūn"),
    "晕厥": ("YUN1 JUE2", "晕", True, "晕厥读阴平 yūn jué"),
    "咽炎": ("YAN1 YAN2", "咽", True, "咽喉/咽炎读阴平 yān yán"),
    "吞咽": ("TUN1 YAN4", "咽", True, "动作吞咽读去声 tūn yàn"),
    "咽痛": ("YAN1 TONG4", "咽", True, "咽痛读阴平 yān tòng"),
    "动脉": ("DONG4 MAI4", "脉", False, "动脉读 dòng mài"),
    "静脉": ("JING4 MAI4", "脉", False, "静脉读 jìng mài"),
    "脉搏": ("MAI4 BO2", "脉", False, "脉搏读 mài bó"),
    "适应": ("SHI4 YING4", "应", False, "适应读去声 shì yìng"),
    "反应": ("FAN3 YING4", "应", False, "反应读去声 fǎn yìng"),
    "应立即": ("YING1 LI4 JI2", "应", False, "应当立即读阴平 yīng"),
    "禁忌": ("JIN4 JI4", "禁", False, "禁忌读去声 jìn jì"),
    "多年间": ("DUO1 NIAN2 JIAN1", "间", False, "多年间读阴平 jiān"),
    "心率": ("XIN1 LV4", "率", False, "心率读 lǜ"),
    "发生率": ("FA1 SHENG1 LV4", "率", False, "发生率读 lǜ"),
    "综合征": ("ZONG1 HE2 ZHENG1", "征", False, "综合征读阴平 zhēng"),
    }

# Accidental duplicate word stutters (e.g. `全身全身`, `甲胎蛋白甲胎蛋白`, `所谓所谓`, `到两升到两升半`).
_DUPLICATE_STUTTER_RE = re.compile(r"([\u4e00-\u9fff]{2,6})\1")
_LEGIT_DUPLICATE_WORDS: frozenset[str] = frozenset({
    "研究", "考虑", "商量", "打听", "观察", "比较", "活动", "放松", "休息", "整理", "收拾", "检查",
    "运动", "锻炼", "讨论", "学习", "体验", "感受", "尝试", "了解", "打扫", "清理", "练习", "沟通",
    "交流", "互相", "彼此", "仔细", "认真", "慢慢", "轻轻", "悄悄", "稳稳", "踏实", "清楚", "明白",
    "干净", "整齐", "漂亮", "舒服", "开心", "高兴", "热闹", "暖和", "凉快", "痛快", "利索", "稳当",
    "妥当", "简单", "容易", "平常", "普通", "平时", "日常", "稍微", "略微", "干嘛", "咕噜", "啪嗒",
    "咔嚓", "嘀嗒", "哗啦", "隆隆", "呼呼", "吱嘎", "嗡嗡", "扑通", "轰隆", "卡拉", "二十", "一百",
    "看看", "想想", "走走", "听听", "说说", "问问", "试试", "比比", "动动", "歇歇", "转转", "搓搓",
    "揉揉", "按按", "敲敲", "拍拍", "洗洗", "刷刷", "漱漱", "吃吃", "喝喝", "睡睡", "坐坐", "站站",
    "是不是", "要不要", "通不通", "行不行", "好不好", "对不对", "能不能", "会不会", "长不长", "干不干",
    "重不重", "切不切", "看一看", "笑一笑", "试一试", "想一想", "说一说", "走一走", "动一动", "查一查",
    "问一问", "听一听", "测一测", "量一量", "数一数", "晃一晃", "捏一捏", "按一按", "揉一揉", "摸一摸",
    "呼哧", "吭哧", "咕咚", "咕嘟", "滴答", "扑棱", "吧唧", "嘎吱", "咯吱",
    "成批", "成堆", "成串", "成片", "成排", "成群",
    "整箱", "整车", "整排", "整片", "整套",
    "大把", "大口", "大片", "大块",
    "死沉", "惨白", "雪白", "漆黑", "冰凉", "火热", "滚烫", "透亮", "碧绿", "金黄",
    "走动", "琢磨", "歇息",
})
_LEGIT_DUPLICATE_ALLOW_FULL: tuple[str, ...] = (
    "是不是不", "要不要不", "通不通不", "看一看一", "笑一笑一", "二十二十", "卡拉卡拉",
    "走着走着", "吃着走着", "吃着吃着", "玩着玩着", "打着打着", "抄着抄着", "说着说着",
    "想着想着", "看着看着", "听着听着", "走着", "吃着", "玩着", "打着", "抄着",
    "干嘛干嘛", "咕噜咕噜", "啪嗒啪嗒",
)


def _is_legit_duplicate_stutter(dup_match: str, unit: str) -> bool:
    if unit in _LEGIT_DUPLICATE_WORDS:
        return True
    if unit[0] in ("一", "越") or len(set(unit)) == 1:
        return True
    if len(unit) == 2 and unit[1] in ("着", "了", "过", "看", "听", "说", "笑", "走", "跑"):
        return True
    if len(unit) == 3 and unit[1] in ("不", "没", "一"):
        return True
    if len(unit) == 4 and unit[0] == unit[2] and unit[1] == unit[3]:
        return True
    if dup_match in _LEGIT_DUPLICATE_ALLOW_FULL or any(dup_match.startswith(p) for p in _LEGIT_DUPLICATE_ALLOW_FULL):
        return True
    if unit.startswith(("是", "要", "通", "看", "笑", "试", "想", "说", "走", "动", "查", "问")) and len(unit) == 2 and unit[0] == unit[1]:
        return True
    # Natural spoken 4-char repeating Chinese years (e.g. `二零二零`, `一九一九`, `一八一八`)
    if len(unit) == 2 and re.fullmatch(r"[零〇一二三四五六七八九]{2}", unit):
        return True
    # Natural `X到X半` / `X到X多` numeral-unit ranges (e.g. `到两升到两升半`)
    if re.fullmatch(r"到[零一二三四五六七八九十百千万亿两半\d]+[\u4e00-\u9fff]{1,2}", unit):
        return True
    # Natural conversational `V着V着`
    if re.fullmatch(r"[\u4e00-\u9fff]着[\u4e00-\u9fff]着", dup_match):
        return True
    # Natural `X不X不` / `X一X一` overlapping phrasing
    if len(unit) == 2 and unit[1] in ("不", "没", "一", "下"):
        return True
    # Natural `成X成X` emphatic quantifier reduplications (`成吨成吨`, `成批成批`, `成千成千`)
    if len(unit) == 2 and unit[0] == "成":
        return True
    return False


def detect_duplicate_word_stutters(text: str) -> list[dict[str, str]]:
    """Detect accidental duplicated CJK word stutters like `全身全身`, `甲胎蛋白甲胎蛋白`, `所谓所谓`, `到两升到两升半`."""
    plain = strip_annotations(text or "")
    if not plain:
        return []
    hits: list[dict[str, str]] = []
    for m in _DUPLICATE_STUTTER_RE.finditer(plain):
        unit = m.group(1)
        full = m.group(0)
        if _is_legit_duplicate_stutter(full, unit):
            continue
        if (
            unit in {"头对", "手把", "面对", "背靠", "心贴", "肩并", "点对", "一对", "心连", "门对", "眼对", "口对"}
            and bool(plain[m.end() : m.end() + 1])
        ):
            continue
        if unit == "防晒" and plain[m.end() : m.end() + 1] in "黑伤斑老皱红":
            continue
        # Special guard for `到两升到两升` style repeated numeral+unit spans
        ctx = plain[max(0, m.start() - 6) : min(len(plain), m.end() + 6)].replace("\n", " ")
        hits.append({"word": unit, "matched": full, "snippet": ctx})
    return hits


def heal_duplicate_word_stutters(text: str) -> tuple[str, int]:
    """Collapse accidental duplicated CJK word stutters (`全身全身` -> `全身`) while preserving tags & legit reduplications."""
    if not text or not _DUPLICATE_STUTTER_RE.search(text):
        return text, 0
    count = 0

    def _repl(m: re.Match[str]) -> str:
        nonlocal count
        unit = m.group(1)
        full = m.group(0)
        if _is_legit_duplicate_stutter(full, unit):
            return full
        count += 1
        return unit

    out = _DUPLICATE_STUTTER_RE.sub(_repl, text)
    return out, count

# Context-dependent homographs (included in review indices, never blindly auto-replaced)
CONTEXT_HOMOGRAPH_NOTES: dict[str, tuple[str, str]] = {
    "还": ("按语境区分 HAI2（仍然/另外）与 HUAN2（归还/生还）", "还"),
    "同行": ("按语境区分 TONG2 HANG2（同业者）与 TONG2 XING2（结伴而行）", "行"),
}

AUTO_ANNOTATE_POLYPHONES: dict[str, str] = {
    phrase: py for phrase, (py, _tchar, auto_flag, _note) in POLYPHONE_LEXICON.items() if auto_flag
}
AUTO_ANNOTATE_SORTED: list[tuple[str, str]] = sorted(
    AUTO_ANNOTATE_POLYPHONES.items(), key=lambda kv: (-len(kv[0]), kv[0])
)

_TOKENIZER = None
def _get_jieba_tokenizer():
    global _TOKENIZER
    if jieba is None:
        return None
    if _TOKENIZER is None:
        tok = jieba.Tokenizer()
        tok.initialize()
        for w in DOMAIN_COMPOUND_WORDS:
            if CJK_RUN_RE.fullmatch(w):
                tok.add_word(w, freq=200_000)
        for w in POLYPHONE_LEXICON:
            if len(w) >= 2:
                tok.add_word(w, freq=200_000)
        for w in KNOWN_TYPO_CORRECTIONS.values():
            if len(w) >= 2:
                tok.add_word(w, freq=200_000)
        _TOKENIZER = tok
    return _TOKENIZER


_FALLBACK_WORD_SET: set[str] | None = None
_FALLBACK_MAX_LEN: int = 6


def _fallback_segment_cjk_run(run: str, extra_set: set[str]) -> list[str]:
    global _FALLBACK_WORD_SET, _FALLBACK_MAX_LEN
    if _FALLBACK_WORD_SET is None:
        _FALLBACK_WORD_SET = (
            {w for w in DOMAIN_COMPOUND_WORDS if CJK_RUN_RE.fullmatch(w)}
            | set(CORE_FALLBACK_WORDS)
            | {w for w in POLYPHONE_LEXICON if len(w) >= 2}
            | {w for w in KNOWN_TYPO_CORRECTIONS.values() if len(w) >= 2}
        )
        _FALLBACK_MAX_LEN = max((len(w) for w in _FALLBACK_WORD_SET), default=6)
    vocab = _FALLBACK_WORD_SET | extra_set
    max_w = max(_FALLBACK_MAX_LEN, max((len(w) for w in extra_set), default=2))
    tokens: list[str] = []
    i = 0
    n = len(run)
    while i < n:
        matched = None
        for ln in range(min(max_w, n - i), 1, -1):
            cand = run[i : i + ln]
            if cand in vocab:
                matched = cand
                break
        if matched:
            tokens.append(matched)
            i += len(matched)
        else:
            tokens.append(run[i])
            i += 1
    return tokens


def _segment_cjk_run(run: str, extra_cjk_set: set[str]) -> list[str]:
    """3-Tier zero-degradation Mandarin lexical segmenter: `jieba` -> domain dictionary longest-match fallback."""
    tok = _get_jieba_tokenizer()
    if tok is not None:
        if not extra_cjk_set:
            return list(tok.cut(run, HMM=False))
        max_e = max((len(w) for w in extra_cjk_set), default=2)
        out: list[str] = []
        buf_start = 0
        i = 0
        n = len(run)
        while i < n:
            hit = None
            for ln in range(min(max_e, n - i), 1, -1):
                cand = run[i : i + ln]
                if cand in extra_cjk_set:
                    hit = cand
                    break
            if hit:
                if i > buf_start:
                    out.extend(tok.cut(run[buf_start:i], HMM=False))
                out.append(hit)
                i += len(hit)
                buf_start = i
            else:
                i += 1
        if buf_start < n:
            out.extend(tok.cut(run[buf_start:], HMM=False))
        return out

    return _fallback_segment_cjk_run(run, extra_cjk_set)


def word_boundary_offsets(text: str, protected_terms: list[str] | None = None) -> set[int]:
    """Return safe inter-word character offsets in `text` (backed by 3-tier `jieba` / OS ICU / domain lexicon)."""
    spans = iter_protected_word_spans(text, protected_terms)
    return {pos for pos in range(1, len(text)) if not _inside_any_span(pos, spans)}


def strip_annotations(text: str) -> str:
    return ANNOTATION_RE.sub(lambda m: m.group(1), text)


def display_char_units(line: str) -> float:
    total = 0.0
    for ch in line.strip():
        total += 0.55 if ord(ch) < 128 else 1.0
    return round(total, 2)


def cjk_count(text: str) -> int:
    return len(CJK_CHAR_RE.findall(text))


def detect_common_typos(text: str) -> list[dict[str, str]]:
    """Detect unambiguous miswritten Chinese words (`错别字`, e.g. `份量`->`分量`, `阀值`->`阈值`, `脉博`->`脉搏`)."""
    plain = strip_annotations(text or "")
    if not plain:
        return []
    hits: list[dict[str, str]] = []
    for m in TYPO_UNION_RE.finditer(plain):
        wrong = m.group(0)
        right = KNOWN_TYPO_CORRECTIONS[wrong]
        ctx = plain[max(0, m.start() - 6) : min(len(plain), m.end() + 6)].replace("\n", " ")
        hits.append({
            "wrong": wrong,
            "expected": right,
            "snippet": ctx,
        })
    return hits


def heal_common_typos(text: str) -> tuple[str, int]:
    """Replace unambiguous Chinese typos (`KNOWN_TYPO_CORRECTIONS`) outside `<词|PINYIN>` tags."""
    if not text or not TYPO_UNION_RE.search(strip_annotations(text)):
        return text, 0
    fixes = 0

    def _sub_chunk(chunk: str) -> str:
        nonlocal fixes

        def _rep(m: re.Match[str]) -> str:
            nonlocal fixes
            fixes += 1
            return KNOWN_TYPO_CORRECTIONS[m.group(0)]

        return TYPO_UNION_RE.sub(_rep, chunk)

    out_parts: list[str] = []
    last = 0
    for m_ann in ANNOTATION_RE.finditer(text):
        if m_ann.start() > last:
            out_parts.append(_sub_chunk(text[last : m_ann.start()]))
        w, py = m_ann.group(1), m_ann.group(2)
        w_fixed = _sub_chunk(w)
        out_parts.append(f"<{w_fixed}|{py}>")
        last = m_ann.end()
    if last < len(text):
        out_parts.append(_sub_chunk(text[last:]))
    return "".join(out_parts), fixes


def starts_with_bare_enclitic(right_str: str) -> str | None:
    """Return offending grammatical enclitic label when `right_str` begins with a detached Mandarin enclitic."""
    r = (right_str or "").lstrip()
    if not r:
        return None
    ch = r[0]
    if ch == "的" and not ENCLITIC_DE_OK_RE.match(r):
        return "的"
    if ch == "了" and not ENCLITIC_LE_OK_RE.match(r):
        return "了"
    if ch == "着" and not ENCLITIC_ZHE_OK_RE.match(r):
        return "着"
    if ch == "过" and not ENCLITIC_GUO_OK_RE.match(r):
        return "过"
    if ch == "得" and not ENCLITIC_DEI_OK_RE.match(r):
        return "得"
    if ch in "们吗呢吧啊呀嘛":
        # Cantonese demonstrative `呢` (`呢类`, `呢两年`, `呢个`, `呢间`, `呢套`, `呢种`, `呢位`, `呢排`, `呢班`, `呢啲`)
        if ch == "呢" and re.match(r"^呢(?:类|两|个|间|套|种|位|排|班|啲|次|期|阵|边|度|样|句|件|条|本|幅|张|张|块|晚|日|年|月)", r):
            return None
        return ch
    return None


def ends_with_dangling_proclitic(left_str: str, right_str: str, *, is_comma_boundary: bool = False) -> str | None:
    """Return offending proclitic/compound label when `left_str` leaves a bound modifier/verb/numeral dangling."""
    l = (left_str or "").rstrip()
    r = (right_str or "").lstrip()
    if not l or not r or not CJK_CHAR_RE.match(r[0]):
        return None
    m_deg = DEGREE_PROCLITIC_END_RE.search(l)
    if m_deg:
        return m_deg.group(0) + r[:1]
    if l.endswith("恰恰") and r.startswith("是"):
        return "恰恰是"
    m_loc = BOUND_LOC_VERB_END_RE.search(l)
    if m_loc and r.startswith("在"):
        # Exclude ordinal stop noun `第01站` and noun `拼写` before locative clause `在...`
        if not re.search(r"(?:第[一二两三四五六七八九十百\d]+站|拼写)$", l):
            return m_loc.group(0) + "在"
    if re.search(r"(?:百分之|千分之|万分之)$", l) and re.match(
        r"^[零一二三四五六七八九十百千万亿两半\d]", r
    ):
        return l[-3:] + r[:1]
    if re.search(r"[零一二三四五六七八九十百千万两]点$", l) and re.match(
        r"^[零一二三四五六七八九\d]", r
    ):
        return l[-2:] + r[:1]
    if re.search(r"[零一二三四五六七八九十百千万亿两半]$", l) and re.match(
        r"^(?:到|至|比)[零一二三四五六七八九十百千万亿两半\d]", r
    ):
        return l[-1:] + r[:2]
    m_prep = PREPOSITION_OR_COVERB_END_RE.search(l)
    if m_prep:
        return m_prep.group(0) + r[:1]
    m_comp = BOUND_COMPLEMENT_DE_END_RE.search(l)
    if m_comp:
        if not (l.endswith("得") and r.startswith(("唯独", "唯有", "只有", "只是", "却是", "倒是", "反而"))):
            return m_comp.group(0) + r[:1]
    m_adv = BOUND_ADVERB_END_RE.search(l)
    if m_adv:
        return m_adv.group(0) + r[:1]
    if re.search(r"(?<![存还健不留实自外内现潜无处好重仍尚皆俱全永常])在$", l):
        return l[-1:] + r[:1]
    if re.search(r"(?<![一不再])再$", l):
        return "再" + r[:1]
    if is_comma_boundary:
        if l.endswith("以及"):
            return "以及"
        if re.search(r"(?<![普涉触波危提顾企追累推惠遍殃谈论不所可埃来赶难易远近莫未能犹既])及$", l):
            return "及"
        if re.search(r"(?<![温暖平缓柔中饱共总亲附应掺搀搅讲求议太祥调融协随])和$", l):
            return "和"
        if re.search(r"(?<![参给赋赠授施寄相赐])与$", l):
            return "与"
        if l.endswith("也") and re.match(r"^(?:被|把|将)", r):
            return "也" + r[:1]
        if CJK_CHAR_RE.match(l[-1]) and re.match(
            r"^(?:回[一两二三四五六七八九十半几][只个件套批把口条张块粒颗盏支台匹艘辆封份幅双对顶面袋包杯碗罐桶]|[出入进起][一两二三四五六七八九十百千万半几])",
            r,
        ):
            return l[-1:] + r[:2]
        if l.endswith("做了") and not l.endswith("照做了") and re.match(r"^(?:全身|全面|全套|一[次场个套番项])", r):
            return "做了" + r[:2]
    return None


def iter_protected_word_spans(
    plain_text: str,
    protected_terms: list[str] | None = None,
    *,
    include_clitics: bool = True,
) -> list[tuple[int, int, str]]:
    """Return merged lexical & structural multi-character spans `(start, end, surface)` over `plain_text`.

    Uses 3-tier segmentation (`jieba` HMM=False -> domain dictionary longest-match fallback) over
    each maximal CJK run, overlaid with book titles/quotes, middle-dot foreign names, numeral+quantifiers,
    numeric ranges, domain compounds, and (when `include_clitics=True`) syntactic enclitic/proclitic attachments.
    """
    if not plain_text:
        return []

    spans: list[tuple[int, int, str]] = []
    extra_terms = [t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2]
    extra_cjk_set = {t for t in extra_terms if CJK_RUN_RE.fullmatch(t)}

    # 1. Structural spans: book titles / short quotes, configured brand honorifics, reduplicated idioms, numeral+quantifiers, & numeric ranges
    for pat in (QUOTE_OR_BOOK_RE, *get_brand_honorific_patterns(), PERSONA_ROLE_COMPOUND_RE, REDUPLICATED_IDIOM_RE, NUMERAL_QUANTIFIER_RE, NUMERIC_RANGE_RE):
        for m in pat.finditer(plain_text):
            if m.end() - m.start() >= 2:
                spans.append((m.start(), m.end(), m.group(0)))

    # 2. Explicit protected terms & built-in domain compounds
    for term in (*extra_terms, *DOMAIN_COMPOUND_WORDS):
        if len(term) < 2 or term not in plain_text:
            continue
        start = 0
        while True:
            idx = plain_text.find(term, start)
            if idx < 0:
                break
            spans.append((idx, idx + len(term), term))
            start = idx + 1

    # 3. 3-tier dictionary word segmentation across each contiguous CJK run
    cjk_word_tokens: list[tuple[int, int, str]] = []
    for m_run in CJK_RUN_RE.finditer(plain_text):
        run_str = m_run.group(0)
        base = m_run.start()
        words = _segment_cjk_run(run_str, extra_cjk_set)
        cursor = base
        for w in words:
            w_len = len(w)
            cjk_word_tokens.append((cursor, cursor + w_len, w))
            if w_len >= 2:
                if not (
                    w_len == 2
                    and w[1] in CLAUSE_HEAD_FUNCTION_CHARS
                    and w not in LEGIT_FUNCTION_COMPOUNDS
                ):
                    spans.append((cursor, cursor + w_len, w))
            cursor += w_len

    # 4. Syntactic clitic cohesion: bind detached enclitics (`的/了/着/过/得/们/吗/呢`) to left host
    # and degree proclitics (`最/更/极`) to right adjective/verb
    if include_clitics:
        for idx_t, (st, en, w) in enumerate(cjk_word_tokens):
            if idx_t > 0:
                p_st, p_en, _pw = cjk_word_tokens[idx_t - 1]
                if p_en == st and starts_with_bare_enclitic(plain_text[st:]) is not None:
                    spans.append((max(p_st, st - 2), st + 1, plain_text[max(p_st, st - 2) : st + 1]))
            if idx_t + 1 < len(cjk_word_tokens):
                n_st, n_en, _nw = cjk_word_tokens[idx_t + 1]
                if en == n_st and ends_with_dangling_proclitic(plain_text[:en], plain_text[n_st:]) is not None:
                    r_bound = min(n_en, n_st + 2)
                    spans.append((max(st, en - 1), r_bound, plain_text[max(st, en - 1) : r_bound]))

    # 5. Protect middle-dot transliterated name joints (`路易·巴斯德`, `纳因·辛格`) via adjacent token spans
    by_end = {en: (st, en, w) for st, en, w in cjk_word_tokens}
    by_start = {st: (st, en, w) for st, en, w in cjk_word_tokens}
    for m_dot in MIDDLE_DOT_CHAR_RE.finditer(plain_text):
        d_pos = m_dot.start()
        l_tok = by_end.get(d_pos)
        r_tok = by_start.get(d_pos + 1)
        if l_tok and r_tok:
            cur_st = l_tok[0]
            absorbed = len(l_tok[2])
            while absorbed < 3:
                prev_tok = by_end.get(cur_st)
                if prev_tok and len(prev_tok[2]) == 1 and prev_tok[2] not in "的了在和与或向从把被到由为是":
                    cur_st = prev_tok[0]
                    absorbed += 1
                else:
                    break
            r_en = r_tok[1]
            absorbed_r = len(r_tok[2])
            while absorbed_r < 3:
                nxt_tok = by_start.get(r_en)
                if (
                    nxt_tok
                    and len(nxt_tok[2]) == 1
                    and nxt_tok[2] not in "的了在和与或向从把被到由为是零一二三四五六七八九十百千万亿两"
                ):
                    r_en = nxt_tok[1]
                    absorbed_r += 1
                else:
                    break
            spans.append((cur_st, r_en, plain_text[cur_st:r_en]))

    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    return spans


def _boundary_leaves_dangling_chars(
    left_str: str,
    right_str: str,
    word: str,
    explicit_set: set[str],
    protected_terms: list[str] | None,
    *,
    span_start: int | None = None,
    span_end: int | None = None,
    cut_offset: int | None = None,
    unsplit_spans: list[tuple[int, int, str]] | None = None,
) -> bool:
    """Distinguish true word splits (`自|己`, `发|明`, `公|厕`, `不存|在`, `方|向`) from cross-clause overlaps (`契约|一三五一年`, `铜唱片|刻满`).

    Critically evaluates side sub-spans with `include_clitics=False` so synthetic clitic cohesion on `right_str`
    (such as `在...`, `向...`, `学得`) never suppresses a genuine lexical word split (`存在`, `方向`, `上学`).
    """
    if word in explicit_set or PERSONA_ROLE_COMPOUND_RE.fullmatch(word):
        return True
    left_tail_m = re.search(r"[\u4e00-\u9fff]{1,12}$", left_str)
    right_head_m = re.match(r"[\u4e00-\u9fff]{1,12}", right_str)
    left_k = (cut_offset - span_start) if (cut_offset is not None and span_start is not None) else None
    right_k = (span_end - cut_offset) if (cut_offset is not None and span_end is not None) else None
    l_has_boundary_span = False
    if left_tail_m:
        l_sub = left_tail_m.group(0)
        l_spans = iter_protected_word_spans(l_sub, protected_terms, include_clitics=False)
        if left_k is not None:
            l_boundary = len(l_sub) - left_k
            if any(st < l_boundary < en for st, en, _ in l_spans):
                return False
        if len(word) == 2 and any(en == len(l_sub) and (en - st) >= 2 for st, en, _ in l_spans):
            l_has_boundary_span = True
            return False
    if right_head_m:
        r_sub = right_head_m.group(0)
        r_spans = iter_protected_word_spans(r_sub, protected_terms, include_clitics=False)
        if right_k is not None:
            crossing_r = [(st, en) for st, en, _ in r_spans if st < right_k < en]
            if crossing_r:
                # Shifted-comma guard (`消，失血块`): if left char dangles alone (`len(word)==2, left_k==1`)
                # and the crossing right span splits a >=2-char lexical span starting at `span_end` in unsplit text,
                # treat the comma as a genuine mid-word split rather than suppressing it.
                is_shifted_comma = False
                if (
                    len(word) == 2
                    and left_k == 1
                    and right_k == 1
                    and not l_has_boundary_span
                    and unsplit_spans
                    and span_end is not None
                    and cut_offset is not None
                ):
                    for _, r_en in crossing_r:
                        r_end_abs = cut_offset + r_en
                        if any(u_st >= span_end and u_st < r_end_abs < u_en for u_st, u_en, _ in unsplit_spans):
                            is_shifted_comma = True
                            break
                if not is_shifted_comma:
                    return False
            elif len(word) == 2 and any(st == 0 and (en - st) >= 2 for st, en, _ in r_spans):
                return False
        elif len(word) == 2 and any(st == 0 and (en - st) >= 2 for st, en, _ in r_spans):
            return False
    if word == "高新" and re.search(r"越[\u4e00-\u9fff]越高$", left_str):
        return False
    return True


def detect_mid_word_punctuation_splits(
    text: str,
    protected_terms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Detect commas (`，`) inserted inside multi-char words, clitic bindings (`最庄严，的`), or em-dashes (`—，—`)."""
    plain = strip_annotations(text or "")
    if "，" not in plain:
        return []

    explicit_set = (
        set(DOMAIN_COMPOUND_WORDS)
        | set(POLYPHONE_LEXICON.keys())
        | {t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2}
    )
    violations: list[dict[str, Any]] = []

    for m_em in re.finditer(r"—+，—+|，——+|——+，", plain):
        ctx = plain[max(0, m_em.start() - 5) : min(len(plain), m_em.end() + 5)]
        violations.append({
            "word": "——",
            "kind": "emdash_comma_collision",
            "snippet": ctx,
            "comma_index_in_sentence": 0,
        })

    for sent in re.split(r"[。！？；：、\n]+|——+", plain):
        if "，" not in sent:
            continue
        parts = sent.split("，")
        if len(parts) < 2:
            continue
        unsplit = "".join(parts)
        if cjk_count(unsplit) < 2:
            continue
        spans = iter_protected_word_spans(unsplit, protected_terms)
        offset = 0
        for idx in range(len(parts) - 1):
            left_p = parts[idx]
            right_p = parts[idx + 1]
            offset += len(left_p)
            if not (left_p and right_p and CJK_CHAR_RE.match(left_p[-1]) and CJK_CHAR_RE.match(right_p[0])):
                continue
            enc = starts_with_bare_enclitic(right_p)
            if enc is not None:
                violations.append({
                    "word": f"{left_p[-1:]}{enc}",
                    "kind": "enclitic_comma_split",
                    "snippet": f"{left_p[-6:]}，{right_p[:6]}",
                    "comma_index_in_sentence": idx,
                })
                continue
            proc = ends_with_dangling_proclitic(left_p, right_p, is_comma_boundary=True)
            if proc is not None:
                violations.append({
                    "word": proc,
                    "kind": "proclitic_comma_split",
                    "snippet": f"{left_p[-6:]}，{right_p[:6]}",
                    "comma_index_in_sentence": idx,
                })
                continue
            hit_word: str | None = None
            for st, en, surface in spans:
                if st < offset < en:
                    if _boundary_leaves_dangling_chars(
                        unsplit[:offset],
                        unsplit[offset:],
                        surface,
                        explicit_set,
                        protected_terms,
                        span_start=st,
                        span_end=en,
                        cut_offset=offset,
                        unsplit_spans=spans,
                    ):
                        hit_word = surface
                        break
            if hit_word and not _is_ghost_cross_comma_merge(hit_word, left_p, right_p, explicit_set):
                # Skip legitimate book-title commas enclosed directly within `《...》` (e.g. `《我们，领航者》`)
                open_bm = left_p.rfind("《")
                close_bm_l = left_p.rfind("》")
                close_bm_r = right_p.find("》")
                open_bm_r = right_p.find("《")
                in_book_title = (
                    open_bm > close_bm_l
                    and close_bm_r != -1
                    and (open_bm_r == -1 or close_bm_r < open_bm_r)
                )
                if in_book_title:
                    continue
                ctx_left = left_p[-6:]
                ctx_right = right_p[:6]
                violations.append({
                    "word": hit_word,
                    "kind": "mid_word_comma_split",
                    "snippet": f"{ctx_left}，{ctx_right}",
                    "comma_index_in_sentence": idx,
                })
                continue
            phrase_hit = detect_mid_phrase_comma_split(left_p, right_p)
            if phrase_hit is not None:
                violations.append({
                    "word": phrase_hit,
                    "kind": "mid_phrase_comma_split",
                    "snippet": f"{left_p[-6:]}，{right_p[:6]}",
                    "comma_index_in_sentence": idx,
                })
    return violations


def _source_has_hard_stop_between(source_plain: str, left_cue: str, right_cue: str) -> bool:
    """Return True only when `source_plain` has a non-comma hard sentence/clause stop (`。！？；：、—…`) between cues."""
    if not source_plain:
        return False
    lt = re.sub(r"[\s，。！？；：、“”‘’《》（）—…]+$", "", left_cue)[-4:]
    rh = re.sub(r"^[\s，。！？；：、“”‘’《》（）—…]+", "", right_cue)[:4]
    if len(lt) < 2 or len(rh) < 2:
        return False
    pat = re.escape(lt) + r"[。！？；：、—…\s]+" + re.escape(rh)
    return bool(re.search(pat, source_plain))


def _source_has_any_punct_between(source_plain: str, left_stub: str, right_head: str) -> bool:
    """Return True if `source_plain` has any punctuation/pause between `left_stub` and `right_head`."""
    if not source_plain:
        return False
    lt = re.sub(r"[\s，。！？；：、“”‘’《》（）—…]+$", "", left_stub)[-4:]
    rh = re.sub(r"^[\s，。！？；：、“”‘’《》（）—…]+", "", right_head)[:4]
    if not lt or not rh:
        return True
    if (lt + rh) in source_plain:
        return False
    pat = re.escape(lt) + r"[，。！？；：、—…\s]+" + re.escape(rh)
    return bool(re.search(pat, source_plain))


def detect_cross_cue_word_splits(
    cues: list[str],
    protected_terms: list[str] | None = None,
    *,
    source_text: str | None = None,
) -> list[dict[str, Any]]:
    """Detect words, clitic attachments, numeric ranges, or mid-cue comma stubs broken across cues/lines."""
    cleaned_cues = [strip_annotations(str(c or "")).strip() for c in cues if str(c or "").strip()]
    if not cleaned_cues:
        return []

    explicit_set = (
        set(DOMAIN_COMPOUND_WORDS)
        | set(POLYPHONE_LEXICON.keys())
        | {t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2}
    )
    source_plain = strip_annotations(source_text) if source_text else ""
    violations: list[dict[str, Any]] = []

    # 1. Intra-cue line wrap splits (`\n` inside a non-bilingual Chinese cue)
    for c_idx, cue in enumerate(cleaned_cues):
        if cue.startswith("——"):
            violations.append({
                "kind": "leading_emdash_orphan_cue",
                "cue_index": c_idx,
                "word": "——",
                "snippet": cue[:10],
            })
        if "\n" not in cue:
            continue
        lines = [ln.strip() for ln in cue.splitlines() if ln.strip()]
        if len(lines) == 2 and cjk_count(lines[0]) > 0 and cjk_count(lines[1]) == 0:
            continue  # Two-tier bilingual block
        for l_i in range(len(lines) - 1):
            la, lb = lines[l_i], lines[l_i + 1]
            if not (la and lb and (CJK_CHAR_RE.match(la[-1]) or la.lower().endswith(("dr", "dr."))) and CJK_CHAR_RE.match(lb[0])):
                continue
            if _source_has_hard_stop_between(source_plain, la, lb):
                continue
            enc = starts_with_bare_enclitic(lb)
            if enc is not None:
                violations.append({
                    "kind": "intra_cue_word_split",
                    "cue_index": c_idx,
                    "word": f"{la[-1:]}{enc}",
                    "snippet": f"{la[-6:]}/{lb[:6]}",
                })
                continue
            proc = ends_with_dangling_proclitic(la, lb)
            if proc is not None:
                violations.append({
                    "kind": "intra_cue_word_split",
                    "cue_index": c_idx,
                    "word": proc,
                    "snippet": f"{la[-6:]}/{lb[:6]}",
                })
                continue
            joined = la + lb
            cut = len(la)
            for st, en, surface in iter_protected_word_spans(joined, protected_terms):
                if st < cut < en and _boundary_leaves_dangling_chars(
                    la, lb, surface, explicit_set, protected_terms, span_start=st, span_end=en, cut_offset=cut
                ):
                    violations.append({
                        "kind": "intra_cue_word_split",
                        "cue_index": c_idx,
                        "word": surface,
                        "snippet": f"{la[-6:]}/{lb[:6]}",
                    })
                    break

    # 2. Cross-cue boundary splits across consecutive primary Chinese lines
    primary_lines: list[tuple[int, str]] = []
    for c_idx, cue in enumerate(cleaned_cues):
        lines = [ln.strip() for ln in cue.splitlines() if ln.strip()]
        top = lines[0] if lines else ""
        if cjk_count(top) > 0:
            primary_lines.append((c_idx, top))

    for idx in range(len(primary_lines) - 1):
        i_a, la = primary_lines[idx]
        i_b, lb = primary_lines[idx + 1]
        if i_b != i_a + 1:
            continue
        la_clean = re.sub(r"——+$", "", la).rstrip()
        lb_clean = re.sub(r"^——+", "", lb).lstrip()
        if not (
            la_clean
            and lb_clean
            and (CJK_CHAR_RE.match(la_clean[-1]) or la_clean.lower().endswith(("dr", "dr.")))
            and CJK_CHAR_RE.match(lb_clean[0])
        ):
            continue
        if la_clean == lb_clean:
            continue
        if _source_has_hard_stop_between(source_plain, la_clean, lb_clean):
            continue

        # 2a. Mid-cue comma/colon stub (`...退去，几百年沉` / `在河底...` -> audio breath & subtitle cut out of phase)
        m_stub = re.search(r"[，：；]([\u4e00-\u9fff]{1,4})$", la_clean)
        if m_stub:
            stub_txt = m_stub.group(1)
            is_stub_split = (
                (bool(source_plain) and not _source_has_any_punct_between(source_plain, stub_txt, lb_clean))
                or (
                    not source_plain
                    and (
                        len(stub_txt) <= 2
                        or starts_with_bare_enclitic(lb_clean) is not None
                        or ends_with_dangling_proclitic(stub_txt, lb_clean) is not None
                    )
                )
            )
            if is_stub_split:
                violations.append({
                    "kind": "mid_cue_comma_stub",
                    "cue_pair": [i_a, i_b],
                    "word": stub_txt + lb_clean[:2],
                    "snippet": f"{la_clean[-7:]}/{lb_clean[:6]}",
                })
                continue

        joined = la_clean + lb_clean
        cut = len(la_clean)
        hit_persona = next(
            (surface for st, en, surface in iter_protected_word_spans(joined, protected_terms)
             if st < cut < en and PERSONA_ROLE_COMPOUND_RE.fullmatch(surface)),
            None,
        )
        if hit_persona:
            violations.append({
                "kind": "cross_cue_word_split",
                "cue_pair": [i_a, i_b],
                "word": hit_persona,
                "snippet": f"{la_clean[-6:]}/{lb_clean[:6]}",
            })
            continue

        # 2b. Detached grammatical enclitic at start of next cue (`...最庄严` / `的诸圣节...`)
        enc = starts_with_bare_enclitic(lb_clean)
        if enc is not None and not _source_has_any_punct_between(source_plain, la_clean, lb_clean):
            violations.append({
                "kind": "cross_cue_word_split",
                "cue_pair": [i_a, i_b],
                "word": f"{la_clean[-1:]}{enc}",
                "snippet": f"{la_clean[-6:]}/{lb_clean[:6]}",
            })
            continue

        # 2c. Dangling proclitic / bound verb-prep / numeric range at end of cue (`...最` / `开阔`, `高达六` / `到十米`, `嵌` / `在`)
        proc = ends_with_dangling_proclitic(la_clean, lb_clean)
        if proc is not None and not _source_has_any_punct_between(source_plain, la_clean, lb_clean):
            violations.append({
                "kind": "cross_cue_word_split",
                "cue_pair": [i_a, i_b],
                "word": proc,
                "snippet": f"{la_clean[-6:]}/{lb_clean[:6]}",
            })
            continue

        joined = la_clean + lb_clean
        cut = len(la_clean)
        for st, en, surface in iter_protected_word_spans(joined, protected_terms):
            if st < cut < en and _boundary_leaves_dangling_chars(
                la_clean, lb_clean, surface, explicit_set, protected_terms, span_start=st, span_end=en, cut_offset=cut
            ):
                violations.append({
                    "kind": "cross_cue_word_split",
                    "cue_pair": [i_a, i_b],
                    "word": surface,
                    "snippet": f"{la_clean[-6:]}/{lb_clean[:6]}",
                })
                break

    return violations


def _inside_any_span(pos: int, spans: list[tuple[int, int, str]]) -> bool:
    for st, en, _ in spans:
        if st < pos < en:
            return True
    return False


def _has_unbalanced_pairs(text: str) -> bool:
    for o_ch, c_ch in (("《", "》"), ("“", "”"), ("‘", "’"), ("（", "）"), ("(", ")"), ("「", "」")):
        if text.count(o_ch) != text.count(c_ch):
            return True
    return False


def _is_safe_de_comma(left: str, right: str) -> bool:
    if not left.endswith("的"):
        return True
    if re.search(
        r"(是肯定的|是一样的|是对的|是错的|是真的|是假的|正常的|常见的|安全的|必要的|病毒性的|细菌性的|怎样长的|怎样的)$",
        left.strip(),
    ):
        return True
    if re.search(r"有[^，。！？；：]{1,16}的$", left.strip()) and right.lstrip().startswith(("有", "也有", "还有", "却", "全", "都")):
        return True
    if re.match(
        r"^(因为|所以|而且|并且|但是|但|可|不过|而是|反而|否则|如果|若|虽|哪怕|只要|除非|"
        r"同时|尤其|甚至|于是|因此|或者|以及|不仅|不但|虽然|尽管|只是|就是|也是|都是|才是|"
        r"多是|往往|通常|一般|其实|最好|干脆|直接|尽量|务必|千万|请|别|不要|不用|不必|不能|"
        r"需要|应该|应当|必须|可以|可能|还会|还要|还有|还能|仍|才|就|都|也|从而|结果|偏偏|居然|竟然|等[\u4e00-\u9fff]*后|要先|要防|这|那|它|你|我|他|是)",
        right.lstrip(),
    ):
        return True
    return False


_GHOST_CROSS_COMMA_WORDS = frozenset({
    "里加", "三一", "石像", "翼飞", "上吊", "后以后", "后以后每", "好心", "管用", "平反",
    "是日", "汁熬", "旁听", "根大", "一六个", "白一", "里约", "尽先", "内保", "影人",
    "吃请", "好吃", "数半年", "月老", "宝三", "事先", "乐调", "下冲", "后身体", "钻钻",
    "拖带着", "三十六十", "人才", "后跟", "一刀切", "表记", "袋装", "时量",
    "正常人", "上将", "水边", "后头", "上十年", "六万人", "家帮", "抬肩", "冷温水", "高下", "第二半夜",
    "十九九七百二十四", "百分之十到二十千万", "一百二千万", "里雾里总",
})


def _is_ghost_cross_comma_merge(hit_word: str, left: str, right: str, explicit_set: set[str]) -> bool:
    """Suppress verified false-positive generic-tokenizer cross-clause merges."""
    l = (left or "").strip()
    r = (right or "").strip()
    # Even explicit `X为` compounds (`名为`/`分为`/`称为`) MUST NOT swallow `为什么`/`为何`/`为了`.
    if hit_word.endswith("为") and len(hit_word) == 2 and r.startswith(
        ("为什么", "为何", "为了", "为人", "为难", "为期", "为数", "为主", "为止", "为准", "为生", "为重", "为由", "为辅", "为限", "为伴", "为荣")
    ):
        return True
    # Explicit 2-char lexical words that collide across legit clause boundaries (`水源，自制`, `第01站，在`, `拼写，在`).
    if (
        (hit_word == "源自" and l.endswith("水源") and r.startswith("自制"))
        or (hit_word == "站在" and re.search(r"第[一二两三四五六七八九十百\d]+站$", l) and r.startswith("在"))
        or (hit_word == "写在" and l.endswith("拼写") and r.startswith("在"))
    ):
        return True
    if hit_word in explicit_set:
        return False
    if r.startswith(("反而", "反倒", "用来", "用于", "却是", "则是", "仍是", "也是", "都是", "只是", "就是", "千万", "才能", "一查")):
        return True
    if l and r and l[-1] == r[0]:
        return True
    # Two distinct 2-char lexical tokens accidentally matching `AXAY` (`不同，不可`, `起来，起飞`, `一粒，一日`).
    if (
        len(hit_word) == 4
        and hit_word[0] == hit_word[2]
        and l.endswith(hit_word[:2])
        and r.startswith(hit_word[2:])
    ):
        lt_toks = _segment_cjk_run(hit_word[:2], set())
        rt_toks = _segment_cjk_run(hit_word[2:], set())
        if (
            (lt_toks == [hit_word[:2]] or bool(NUMERAL_QUANTIFIER_RE.fullmatch(hit_word[:2])))
            and (rt_toks == [hit_word[2:]] or bool(NUMERAL_QUANTIFIER_RE.fullmatch(hit_word[2:])))
        ):
            return True
    # Ordinal marker followed by temporal/list head (`第二，半夜醒来`).
    if re.search(r"第[一二两三四五六七八九十百\d]+$", l) and re.match(
        r"^(?:半夜|晚上|早上|上午|下午|中午|清晨|凌晨|傍晚|深夜|夜间|白天|周|月|年|天|次|阶段|步|条|项|层|种|类|个)", r
    ):
        return True
    # Numeral-percentage tail + `万人`/`千人` (`两成六，万人三期`).
    if re.search(r"成[一二两三四五六七八九]$", l) and re.match(r"^[百千万亿]人", r):
        return True
    if re.match(r"^上[一二两三四五六七八九十百千万\d]+(?:年|个月|天|周|岁|次|倍)$", hit_word) and l.endswith("上"):
        return True
    # Temporal `时，` + new clause verb (`时报`, `时分`, `时点`, `时会`)
    if l.endswith("时") and hit_word in {"时报", "时分", "时点", "时会"} and r.startswith(("报信", "分到", "点杯", "打开", "会")):
        return True
    # Locative/positional tail + quantifier or independent subject/verb (`后下，两条`, `岛上，一种`, `很高，能一边`, `水源，自制`, `刚刚好，吃得`, `太累，倒贴`, `偷了个懒，定下`, `半尺远，非得`, `不赌船，只雇`, `万千百十两，把`, `高清视频，信号`, `哈雷，全天下`)
    if (
        (l.endswith(("后下", "往下", "朝下")) and r.startswith(("一条", "两条", "三条", "几条", "一个", "两个")))
        or (l.endswith("上") and r.startswith(("一种", "一个", "一条", "一项", "一部", "一场")))
        or (l.endswith("高") and r.startswith("能") and hit_word == "高能")
        or (l.endswith("源") and r.startswith("自制"))
        or (l.endswith("好") and r.startswith("吃得"))
        or (l.endswith("累") and r.startswith("倒贴"))
        or (l.endswith("懒") and r.startswith("定下"))
        or (l.endswith("远") and r.startswith("非得"))
        or (l.endswith("船") and r.startswith("只雇"))
        or (l.endswith("两") and r.startswith("把"))
        or (l.endswith("视频") and r.startswith("信号"))
        or (hit_word.endswith("全") and r.startswith("全天下"))
    ):
        return True
    if hit_word in _GHOST_CROSS_COMMA_WORDS:
        if hit_word == "后头":
            return l.endswith("后") and r.startswith("头")
        if hit_word == "家帮":
            return l.endswith("家") and r.startswith("帮")
        if hit_word == "抬肩":
            return l.endswith("抬") and r.startswith("肩")
        if hit_word == "冷温水":
            return l.endswith("冷") and r.startswith("温水")
        if hit_word == "高下":
            return l.endswith("高") and r.startswith(("下一步", "下步", "下次", "下周", "下月", "下季", "下回"))
        if hit_word == "正常人":
            return l.endswith("正常") and bool(
                re.match(
                    r"^人(?:就|也|会|能|才|便|却|倒|还|更|不|没|都|只|真|自然|反而|反倒|心里|精神|身体|整个|立马|立刻|马上|瞬间|明显)",
                    r,
                )
            )
        if hit_word == "上将":
            return (
                l.endswith("上")
                and not l.endswith(("海军上", "陆军上", "空军上", "三星上", "四星上", "五星上", "晋升上"))
                and r.startswith("将")
                and not bool(re.match(r"^将(?:军|领|官|衔)", r))
                and len(r) >= 3
            )
        if hit_word == "水边":
            return bool(re.match(r"^边[\u4e00-\u9fff]边", r))
        if hit_word == "上吊":
            return r.startswith("吊起")
        if hit_word == "石像":
            return r.startswith("像") and len(l) >= 3
        if hit_word == "三一":
            return r.startswith("一直")
        if hit_word == "好心":
            return r.startswith(("心血", "心脏", "心理", "心情"))
        if hit_word == "管用":
            return r.startswith(("用来", "用于"))
        if hit_word == "平反":
            return r.startswith(("反而", "反倒"))
        if hit_word == "旁听":
            return l.endswith("旁") and r.startswith("听")
        if hit_word == "一刀切":
            return r.startswith("切掉")
        if hit_word == "人才":
            return l.endswith("的人") and r.startswith("才能")
        return True
    if l.endswith("里") and r.startswith(("加", "约")):
        return True
    if l.endswith("后") and r.startswith(("以后", "身体", "跟")):
        return True
    if l.endswith("上") and r.startswith("吊起"):
        return True
    if l.endswith("时") and r.startswith("量"):
        return True
    if hit_word == "后以后" or (r.startswith("以后每") and l.endswith("后")):
        return True
    if hit_word.endswith(("千万", "总")) and r.startswith(("千万", "总担心")):
        return True
    return False


_MID_PHRASE_SAFE_RIGHT_START_RE = re.compile(
    r"^(?:只把|只是|只有|却|但|但是|可是|而|而且|并且|并|就|才|让|使|使得|令|条件|结果|你会|你就|你能|你要|你得|你却|你只|你别|便|于是|否则|不然|然后|接着|再|还(?!剩|有|留|藏|积)|也|都|谁知|没想到|甚至|反倒|反而)"
)
_MID_PHRASE_VERB_END_RE = re.compile(
    r"(?:点|洗|喝|吃|拿|买|给|看|用|带|开|做|(?<![爆触引散出开挥频高多突发复原继首早晚])发|打|加|配|煮|泡|贴|戴|查|测|写|记|读|说|讲|挖开|搭起|筑起|不用|不看|管发|带动|触发|换上|端起|放下|拿出|掏出|递给|塞进|涂上|抹上|剪掉|砍掉|倒入|倒进|洒上)$"
)
_MID_PHRASE_QUANT_RIGHT_RE = re.compile(
    r"^(?:[杯个次张片袋瓶盒碗颗粒滴管勺口顿双只条根套份幅件针朵支台座道处](?=[\u4e00-\u9fff]|$)|[一二两三四五六七八九十半几]{1,3}[杯个次张片袋瓶盒碗颗粒滴管勺口顿把双只条根套份幅件针朵支台座道处米尺寸斤两克度分秒时天周月年页项条种样])"
)
_MID_PHRASE_DIRECT_OBJ_RE = re.compile(
    r"^(?:台风|温水|热水|冷水|凉水|沸水|开水|盐水|糖水|茶水|奶茶|鲜奶茶|绿茶|红茶|咖啡|药|饭|面|菜|粥|汤|蛋|奶|肉|鱼|果|水)"
)
_MID_PHRASE_MOD_VERB_LEFT_RE = re.compile(
    r"(?:还会|也能|就能|才能|只能|就会|才会|只会|总能|总会|不要|不能|不会|没法|无法|立刻|马上|直接|彻底|悄悄|偏偏|居然|竟然|专门|顺手|顺便|已经|正在|曾经|一直|始终|永远|连续|持续|反复|轻轻|慢慢|缓缓|渐渐|逐渐|恰恰|恰好|正好|刚好|仍能|仍然|依然|必须|务必|尽量|统统|几乎|简直|都不|全都|全靠|不曾|从未|从来|不再|别再|千万别|一定别|完全|普遍|共同|暗中|公然|强行|重新|亲自)$"
)
_MID_PHRASE_MOD_VERB_RIGHT_RE = re.compile(
    r"^(?:让|把|将|被|给|向|往|从|在|对|和|由|靠|用|以|化作|改写|跟着|扎进|直接|触发|导致|引起|诱发|变成|成为|产生|出现|带来|造成|破坏|伤害|影响|降低|升高|减少|增加|阻断|抑制|激活|保护|修复|改善|缓解|控制|维持|保持|决定|改变|推动|带动|拉高|压低|砍掉|排掉|居住|定居|生活|迁徙|散布|分布|流传|保留|保存|使用|采用|抽|测|查|吃|喝|睡|走|跑|看|做|写|记|贴|涂|服|停|换|戒|补|加|减|不许|不清|不褪色|不得|不(?!然|过|仅|但|只|管|论)|别|先|再|立刻|马上|严格|进入|移动|呼吸|翻转|拉长|偷懒|亮明|超过|缓缓|剧烈|一刀切|只拍|瞎去|避开|重点|同时|信|是|有|都|能|会|几|两|三|四|五|六|七|八|九|十|一两)"
)
_MID_PHRASE_PAIRS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (
        re.compile(r"(?:核心|基础|静息|深层|表层|局部|全身|平均|正常|理想)$"),
        re.compile(r"^(?:体温|心率|血压|血糖|血脂|代谢|睡眠|呼吸|脉搏|血氧)"),
    ),
    (
        re.compile(r"(?:恒温|低温|高温|冷水|热水|温水|浓|淡)$"),
        re.compile(r"^(?:水浴|茶底|咖啡|奶茶|绿茶|红茶|盐水|糖水|毛巾|湿敷)"),
    ),
    (
        re.compile(r"(?:血里|体内|脑里|心里|眼里|嘴里|胃里|肝里|肾里|血管里|细胞里|神经里|骨头里|皮肤里)$"),
        re.compile(r"^(?:还剩|还有|还留|还藏|还积|正|在|就|才|已)"),
    ),
    (
        re.compile(r"(?:看一眼|扫一眼|查一下|测一下)$"),
        re.compile(r"^(?:采血时间|检查单|报告单|配料表|说明书|血压|血糖|体温|脉搏)"),
    ),
    (
        re.compile(r"(?:原住|土著|游牧|农耕|定居|山地|深山|边疆)$"),
        re.compile(r"^(?:氏族|部落|部族|先民|民族|族群|居民)"),
    ),
    (
        re.compile(r"(?:直奔|奔向|奔赴|赶往|赶赴|前往|送往|转往|急送|直送|送进|送入|冲进|赶到|送到)$"),
        re.compile(r"^(?:急诊|门诊|医院|诊所|病房|手术室|抢救室|观察室|产房|重症|监护|药店|卫生院|社区|发热门诊|急诊室|急诊科|心内科|神经内科|骨科|消化科|儿科|妇科|产科|口腔科|眼科|耳鼻喉|皮肤科|肿瘤科|检验科|影像科|体检中心|现场|科室)"),
    ),
    (
        re.compile(r"撒了$"),
        re.compile(r"^把[\u4e00-\u9fff]{2,}"),
    ),
    (
        re.compile(r"拿着$"),
        re.compile(r"^(?:钱|票|单子|报告|卡|书|药|筷子|水杯|手机|钥匙)"),
    ),
    (
        re.compile(r"、大$"),
        re.compile(r"^汗"),
    ),
    (
        re.compile(r"(?:一[位名个群批]|这位|那位)[^，。！？；：]{1,12}$"),
        re.compile(r"^(?:政治家|历史学家|人类学家|考古学家|天文学家|科学家|哲学家|神学家|思想家|民俗学家|语言学家|医学家|航海家|探险家|银行家)"),
    ),
)
_MID_PHRASE_ASPECT_VERB_LE_RE = re.compile(
    r"(?:披上|穿上|戴上|换上|涂上|抹上|贴上|挂上|套上|盖上|搭起|筑起|挖开|拿出|掏出|端起|放下|塞进|倒入|倒进|立下|写下|留下|埋下|造出|逼出|吞下|喝下|吃下|买下|拍下|记下|攒下|省下)了$"
)
_MID_PHRASE_NUM_QUANT_STRICT_RE = re.compile(
    r"^[一二两三四五六七八九十半几]{1,2}[件个座只条把双顶套身张片块粒颗滴杯碗盒瓶袋份幅道处层批群支队具尊根朵株棵口名位项种样][\u4e00-\u9fff]"
)
_MID_PHRASE_PUSHED_ONTO_RE = re.compile(r"(?:推上了|送上了|坐上了|站上了|走上了|踏上了|登上了)$")
_MID_PHRASE_REL_CLAUSE_VERB_RE = re.compile(
    r"(?:一[头只位名个群批套段篇部场桩次种]|这段|那段|这套|那套|这位|那位|这头|那头)[^，。！？；：]{0,8}"
    r"(?:偷袭|袭击|讨伐|斩杀|击败|打败|推翻|颠覆|还原|揭开|揭露|改写|抹黑|妖魔化|镇压|征服|统领|率领|执掌|垄断|掌控|守护|保卫|拯救|摧毁|毁灭)$"
)
_MID_PHRASE_TITLE_NAME_LEFT_RE = re.compile(
    r"(?:学家|学者|教授|博士|医师|医生|作家|画家|画师|名将|将军|天皇|大名|武士|首相|大臣|神官|僧侣|大师)[\u4e00-\u9fff]{2}$"
)
_MID_PHRASE_TITLE_NAME_RIGHT_RE = re.compile(
    r"^[\u4e00-\u9fff]{2}(?:踏勘|发现|指出|提出|记载|考证|研究|统计|走遍|翻开|写下|留下|率领|统领|讨伐|斩杀)"
)


_MID_PHRASE_QUAN_EXCLUDE_RE = re.compile(
    r"(?:安全|完全|不全|健全|保全|周全|齐全|成全|两全|十全|大全|瓦全|顾全|万全|双全|求全|拍全|看全|看得全|收全|集全|找全|记全|补全|长全)$"
)
_MID_PHRASE_QUAN_RIGHT_RE = re.compile(
    r"^(?:靠|凭|由|用|是|都|把|被|在|不|没|归|给|看|听|吃|喝|干|做|包|卖|买|押|压|砸|投|花|烧|写|记|画|造|修|建|打|切|掏|阴|阳|绿|红)"
)
_MID_PHRASE_DOU_EXCLUDE_RE = re.compile(
    r"(?:首都|成都|大都|古都|京都|国都|帝都|迁都|建都|定都|陪都|故都|旧都|新都|东都|西都|南都|北都|中都|上都|元大都|盐都|花都|雾都|魔都|商都)$"
)
_MID_PHRASE_DOU_RIGHT_RE = re.compile(
    r"^(?:不|没|别|要|得|能|会|在|把|将|被|有|是|靠|用|按|向|往|从|给|让|叫|成|变|化|走|跑|飞|吃|喝|看|听|说|写|做|打|带|拿|买|换|改|发|生|死|活|爱|怕|信|懂|知|想|愿|敢|肯|必须|可以|各自)"
)
_MID_PHRASE_BU_EXCLUDE_RE = re.compile(
    r"(?:要|莫|岂|好|行|对|成|中|是|难|安|冷|热|干|湿|甜|酸|咸|辣|苦|痛|疼)不$"
)
_MID_PHRASE_BU_BAD_RIGHT_RE = re.compile(r"^(?:然|过|你|我|他|她|它|这|那|咱们|大家|否则)")
_MID_PHRASE_MEI_EXCLUDE_RE = re.compile(r"(?:沉|淹|埋|吞|出|隐|覆|搓|回|好|完|了|掉)没$")
_MID_PHRASE_MEI_RIGHT_RE = re.compile(
    r"^(?:赌|吃|喝|买|卖|看|听|说|做|打|写|记|去|来|走|跑|睡|醒|见|找|死|病|变|超|事|有|法|用|准|错|够|完|人|钱|必要|办法|关系|问题|咬)"
)
_MID_PHRASE_CENG_RIGHT_RE = re.compile(
    r"^(?:把|将|被|给|在|向|往|从|打|说|写|去|来|做|看|听|用|有|是|经|亲|多|一|为|让|带|拿|买|卖|死|活|想|问|提|派|救|杀|建|造|画|吃|喝|到|住|坐|跑|走)"
)
_MID_PHRASE_AN_EXCLUDE_RE = re.compile(
    r"(?:往下|往上|向[下上]|轻|重|点|长|短|一|不|揉|推|拒|压|捏|拍|按|手|指|别|乱|瞎)按$"
)
_MID_PHRASE_AN_RIGHT_RE = re.compile(
    r"^(?:完全|广岛|证据|出生|医嘱|标准|规定|规则|比例|重量|剂量|年龄|时间|顺序|步骤|流程|方案|指南|要求|习惯|常理|规律|概率|人数|页码|年份|月份|日期|级别|分级|类型|症状|指标|部位|颜色|大小|长度|高度|宽度|速度|周期|批次|类别|科室|地区|国家|民族|语言|姓氏|字母|数字|量|照)"
)
_MID_PHRASE_GAI_EXCLUDE_RE = re.compile(
    r"(?:修改|更改|篡改|整改|悔改|批改|删改|涂改|劳改|医改|教改|房改|土改|不改|未改|难改)$"
)
_MID_PHRASE_HUI_EXCLUDE_RE = re.compile(
    r"(?:待会|一会|那会|多会|早会|晚会|开会|聚会|约会|舞会|机会|社会|学会|误会|体会|协会|教会|国会|商会|工会|公会|都会|展会|年会|峰会|大会|小会|例会|散会|休会|参会|赴会|与会|盛会|庆会|庙会|茶会|酒会|宴会|法会|联会|总会|分会|支会|全会|两会|融会|领会|理会|附会|议会|省会|笔会|诗会|画会|歌会|球会|棋会|帮会|拜会|照会|行会|灯会|花会|班会|院会|团会|部会|委会|员会|事会|农会|书会|堂会|财会|相会|再会|重会|会会)$"
)
_MID_PHRASE_HUI_RIGHT_RE = re.compile(
    r"^(?:把|将|被|让|使|给|导致|引起|诱发|造成|增加|降低|减少|破坏|伤害|影响|变成|成为|出现|带来|直接|触发|加重|加速|拖延|放大|引发|拉高|压低)"
)
_MID_PHRASE_NENG_EXCLUDE_RE = re.compile(
    r"(?:可能|本能|才能|只能|功能|技能|潜能|效能|性能|智能|万能|失能|体能|动能|势能|热能|电能|光能|核能|产能|耗能|节能|低能|高能|全能|无能|不能|还能|也能|就能|都能|总能)$"
)


def detect_mid_phrase_comma_split(left: str, right: str) -> str | None:
    """Detect high-precision mechanical commas inserted inside tight verb-object, aux-verb, or modifier-noun phrases."""
    l = (left or "").strip()
    r = (right or "").strip()
    if not l or not r:
        return None
    if not (CJK_CHAR_RE.match(l[-1]) and CJK_CHAR_RE.match(r[0])):
        return None
    # 0. Orphan 1-char CJK syllable severed right before `、` or clause stop (`虎皮，裤、`, `软，帽、`, `迷，糊、`, `妖，化`)
    if (len(r) == 1 or (len(r) >= 2 and r[1] == "、")) and len(l) >= 1:
        r_ch = r[0]
        is_truncated_frag = (len(r) == 1 and (l.endswith(("吗", "呢", "吧", "啊", "呀", "么")) or r_ch in "看先用查做说讲记读听吃喝买拿带走问选"))
        if (
            not is_truncated_frag
            and r_ch not in "吗呢吧啊呀哦噢嗯哼唉呸咦嘿哈哟呐哩嘛罢啦呗"
            and not re.search(
                r"(?:第[一二三四五六七八九十]|其[一二三四]|方法|如下|包括|例如|比如|洋葱|大蒜|生姜|辣椒)$",
                l,
            )
        ):
            return f"{l[-2:]}，{r_ch}"
    # Special case before generic `都` discourse guard: `全，都是` / `几乎，都有`
    if l.endswith("全") and not _MID_PHRASE_QUAN_EXCLUDE_RE.search(l):
        qm = _MID_PHRASE_QUAN_RIGHT_RE.match(r)
        if qm:
            return f"全，{qm.group(0)}"
    if l.endswith("几乎") and r.startswith("都"):
        return "几乎，都"
    # Guard genuine discourse pauses / continuations (e.g., `全留给自己吃，只把剔干净的`, `释放，条件是`, `就刚刚好，吃得太饱`).
    if _MID_PHRASE_SAFE_RIGHT_START_RE.match(r) or l.endswith("刚刚好"):
        return None
    # 1. Fixed tight modifier-head / locative-state pairs
    for l_re, r_re in _MID_PHRASE_PAIRS:
        lm = l_re.search(l)
        rm = r_re.match(r)
        if lm and rm:
            return f"{lm.group(0)[-4:]}，{rm.group(0)[:4]}"
    # 2. Modal / adverb + verb (`就能，直接改写` / `还能，在热带` / `还会，让` / `普遍，居住` / `会，把`)
    mm_l = _MID_PHRASE_MOD_VERB_LEFT_RE.search(l)
    if mm_l:
        mm_r = _MID_PHRASE_MOD_VERB_RIGHT_RE.match(r)
        if mm_r:
            return f"{mm_l.group(0)}，{mm_r.group(0)}"
    if l.endswith("会"):
        hm_r = _MID_PHRASE_HUI_RIGHT_RE.match(r)
        if hm_r and not l.endswith(("待会", "一会", "那会")):
            # Prefer jieba token boundary so `气体会` (`气体`+`会`) is caught without matching substring `体会`.
            l_tail_m = re.search(r"[\u4e00-\u9fff]{1,6}$", l)
            if _get_jieba_tokenizer() is not None and l_tail_m:
                l_toks = _segment_cjk_run(l_tail_m.group(0), set())
                if l_toks and l_toks[-1] == "会":
                    return f"会，{hm_r.group(0)}"
            elif not _MID_PHRASE_HUI_EXCLUDE_RE.search(l):
                return f"会，{hm_r.group(0)}"
    if l.endswith("能") and re.match(r"^(?:把|将|被|让)", r):
        l_tail_m = re.search(r"[\u4e00-\u9fff]{1,6}$", l)
        if _get_jieba_tokenizer() is not None and l_tail_m:
            l_toks = _segment_cjk_run(l_tail_m.group(0), set())
            if l_toks and l_toks[-1] == "能":
                return f"能，{r[:1]}"
        elif not _MID_PHRASE_NENG_EXCLUDE_RE.search(l):
            return f"能，{r[:1]}"
    if (
        l.endswith("还")
        and not l.endswith(
            (
                "不还", "没还", "未还", "拒还", "拖还", "补还", "少还", "多还", "早还", "晚还", "先还",
                "归还", "偿还", "退还", "发还", "返还", "生还", "奉还", "清还", "交还", "借还", "倒还",
            )
        )
    ):
        hai_r = re.match(
            r"^(?:会|能|要|得|把|将|被|让|使|在|有|没|不|更|可以|可能|需要|必须|应该|容易|一直|正在|继续|反复)",
            r,
        )
        if hai_r:
            l_tail_m = re.search(r"[\u4e00-\u9fff]{1,6}$", l)
            l_toks = _segment_cjk_run(l_tail_m.group(0), set()) if l_tail_m else ["还"]
            if l_toks and l_toks[-1] == "还":
                return f"还，{hai_r.group(0)}"
    # 3. Single-char independent function words / adverbs / prepositions (`都，要` / `都不，信` / `没，赌完` / `曾，打过` / `按，完全相同` / `改，信`)
    if l.endswith("都") and not _MID_PHRASE_DOU_EXCLUDE_RE.search(l):
        dm = _MID_PHRASE_DOU_RIGHT_RE.match(r)
        if dm:
            return f"都，{dm.group(0)}"
    if l.endswith("不") and len(l) >= 2 and not _MID_PHRASE_BU_EXCLUDE_RE.search(l) and not _MID_PHRASE_BU_BAD_RIGHT_RE.match(r):
        return f"{l[-2:]}，{r[:2]}"
    if l.endswith("没") and not _MID_PHRASE_MEI_EXCLUDE_RE.search(l):
        mm = _MID_PHRASE_MEI_RIGHT_RE.match(r)
        if mm:
            return f"没，{mm.group(0)}"
    if l.endswith("曾"):
        cm = _MID_PHRASE_CENG_RIGHT_RE.match(r)
        if cm:
            return f"曾，{cm.group(0)}"
    if l.endswith("按") and not _MID_PHRASE_AN_EXCLUDE_RE.search(l):
        am = _MID_PHRASE_AN_RIGHT_RE.match(r)
        if am:
            return f"按，{am.group(0)}"
    if (
        l.endswith("改")
        and len(l) >= 2
        and not _MID_PHRASE_GAI_EXCLUDE_RE.search(l)
        and re.match(r"^(?:信|穿|用|吃|喝|称|叫|名|姓|宗|行|嫁|道|走|乘|坐|住|睡|烧|服|涂|贴|打|做|写|读|讲|说|选|拜|奉|祀|葬)", r)
    ):
        return f"改，{r[:1]}"
    # 4. Verb + classifier/numeral/direct object (`点，杯` / `挖开，一座` / `披上了，一件` / `推上了，率领`)
    am_le = _MID_PHRASE_ASPECT_VERB_LE_RE.search(l)
    if am_le and _MID_PHRASE_NUM_QUANT_STRICT_RE.match(r):
        return f"{am_le.group(0)}，{r[:2]}"
    pm_on = _MID_PHRASE_PUSHED_ONTO_RE.search(l)
    if pm_on and re.match(r"^(?:率领|统领|执掌|统治|审判|断头|最高|终极|历史|世界)", r):
        return f"{pm_on.group(0)}，{r[:2]}"
    # 5. Severed relative clause `一头/这段...V，[Obj]的[Head]` or `[Subj]，[V]的[Head]` (`吐白丝偷袭，名将源赖光的` / `桃太郎，讨伐的红脸恶鬼`)
    rm_rel = _MID_PHRASE_REL_CLAUSE_VERB_RE.search(l)
    if rm_rel and not r.startswith(("了", "着", "过")) and re.match(r"^[\u4e00-\u9fff]{2,14}的[\u4e00-\u9fff]", r):
        return f"{rm_rel.group(0)[-2:]}，{r[:2]}"
    if (
        2 <= len(l) <= 14
        and not l.endswith(("的", "了", "着", "过", "是", "有"))
        and re.match(
            r"^(?:讨伐|斩杀|描绘|记载|供奉|歌颂|崇拜|封印|镇压|率领|统领|建造|留下|写下)的[\u4e00-\u9fff]{2}",
            r,
        )
    ):
        return f"{l[-2:]}，{r[:3]}"
    # 6. Severed 2+2 full name after profession/title (`民俗学家若尾，五雄踏勘...`)
    if _MID_PHRASE_TITLE_NAME_LEFT_RE.search(l) and _MID_PHRASE_TITLE_NAME_RIGHT_RE.match(r):
        return f"{l[-2:]}，{r[:2]}"
    vm = _MID_PHRASE_VERB_END_RE.search(l)
    if vm:
        is_time_dian = vm.group(0) == "点" and bool(re.search(r"[一二两三四五六七八九十半几整零\d]点$", l))
        is_title_once = bool(re.match(r"^一次(?:讲清|打通|说清|说完|看懂|搞定|搞懂|理清|摸清|学会|解决|读懂|记牢|查清)", r))
        is_adverbial_zhi = bool(re.match(r"^只(?:要|有|是|能|会|剩|需|看|在|靠|管|不过)", r))
        qm = None if (is_adverbial_zhi or is_time_dian or is_title_once) else _MID_PHRASE_QUANT_RIGHT_RE.match(r)
        if qm:
            return f"{vm.group(0)}，{qm.group(0)}"
        if len(vm.group(0)) >= 2 or vm.group(0) in ("点", "洗", "喝", "吃", "泡", "煮", "贴", "戴", "查", "测"):
            dm = None if is_adverbial_zhi else _MID_PHRASE_DIRECT_OBJ_RE.match(r)
            if dm and not (vm.group(0) == "看" and r.startswith("水")):
                return f"{vm.group(0)}，{dm.group(0)}"
    return None


def _creates_mechanical_mid_phrase_comma(left: str, right: str = "") -> bool:
    l = left.strip()
    if re.search(r"(一[件针朵只颗根条匹袋双顶面株棵座支台套份幅扇道处]|长达|干脆|用水)$", l):
        return True
    if starts_with_bare_enclitic(right) is not None:
        return True
    if ends_with_dangling_proclitic(l, right, is_comma_boundary=True) is not None:
        return True
    if re.search(
        r"(?:竟然|居然|突然|简直|偏偏|直接|专门|根本不是|并不是|绝不是|全是|诱发|学会|看着|看到|望着|听着|逼出了|造出了|写出了|干了|搭起一座|谁敢偷学就)$",
        l,
    ):
        return True
    if right and detect_mid_phrase_comma_split(l, right) is not None:
        return True
    return False


def split_zh_clause_word_safe(
    clause: str,
    protected_terms: list[str] | None = None,
    *,
    max_cjk: int = 24,
) -> str:
    """Split an overlong unpunctuated Chinese clause (`> max_cjk`) ONLY at true syntactic & inter-word boundaries."""
    if cjk_count(clause) <= max_cjk:
        return clause

    has_full_lexicon = _get_jieba_tokenizer() is not None
    if not has_full_lexicon and cjk_count(clause) <= 26:
        return clause

    spans = iter_protected_word_spans(clause, protected_terms)
    n = len(clause)
    mid = n / 2.0
    best_pos = -1
    best_score = -1e9

    for pos in range(4, n - 4):
        if _inside_any_span(pos, spans):
            continue
        left = clause[:pos]
        right = clause[pos:]
        lc = cjk_count(left)
        rc = cjk_count(right)
        if lc < 5 or rc < 5:
            continue
        if left[-1] in "，。！？；：“《（—" or right[0] in "，。！？；：、”》）—":
            continue
        if left.endswith(("以及", "与", "和", "及")):
            continue
        if _has_unbalanced_pairs(left) or _has_unbalanced_pairs(right):
            continue
        if not _is_safe_de_comma(left, right):
            continue
        if _creates_mechanical_mid_phrase_comma(left, right):
            continue

        score = -abs(pos - mid) * 1.15
        if lc <= max_cjk:
            score += 28.0
        if rc <= max_cjk:
            score += 28.0
        for tok in SAFE_BREAK_BEFORE:
            if right.startswith(tok):
                score += 18.0 if len(tok) >= 2 else 11.0
                break
        if left[-1] in SAFE_BREAK_AFTER and not left.endswith("的") and starts_with_bare_enclitic(right) is None:
            score += 12.0
        if left[-1] == "了" and starts_with_bare_enclitic(right) is None and not right.startswith("解"):
            score += 10.0
        if left[-1] == "、":
            score += 34.0
        if score > best_score:
            best_score = score
            best_pos = pos

    if best_pos < 0:
        return clause

    left_out = split_zh_clause_word_safe(clause[:best_pos].rstrip("、"), protected_terms, max_cjk=max_cjk)
    right_out = split_zh_clause_word_safe(clause[best_pos:].lstrip("、"), protected_terms, max_cjk=max_cjk)
    return f"{left_out}，{right_out}"


def normalize_zh_punctuation_anomalies(text: str) -> str:
    """Normalize malformed punctuation collisions (`—，—`, `，——`, `吗；`, `的；恰恰是`) without altering words."""
    if not text:
        return text
    out = re.sub(r"—+\s*，\s*—+", "——", text)
    out = re.sub(r"[，；]\s*(——+)", r"\1", out)
    out = re.sub(r"(——+)\s*[，；]", r"\1", out)
    out = re.sub(r"([吗呢])；", r"\1？", out)
    out = re.sub(r"的；\s*(?=(?:恰恰是|正是|却是|就是|才是))", "的，", out)
    return out


_URL_MASK_RE = re.compile(r"https?://\S+")
_LATEX_TIMES_SIMPLE_RE = re.compile(
    r"\$\s*(\d+(?:\.\d+)?)\s*\\times\s*(\d+(?:\.\d+)?)\s*\$"
)
_LATEX_TIMES_POW_RE = re.compile(
    r"\$\s*(\d+(?:\.\d+)?)\s*\\times\s*(\d+(?:\.\d+)?)\s*\^\s*\{\s*(-?)(\d+)\s*\}\s*\$"
)
_LATEX_NUM_POW_DOLLAR_RE = re.compile(
    r"\$\s*(\d+(?:\.\d+)?)\s*\^\s*\{\s*(-?)(\d+)\s*\}\s*\$"
)
_LATEX_NUM_POW_BARE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*\^\s*\{\s*(-?)(\d+)\s*\}"
)
_LATEX_AUDIT_RE = re.compile(
    r"\$[^$\n]*(?:\^\{[^}]+\}|\\times)[^$\n]*\$|[A-Za-z0-9.]+\^\{[^}]+\}"
)
_DOUBLE_PUNCT_AUDIT_RE = re.compile(
    r"，{2,}|。{2,}|、{2,}|；{2,}|：{2,}|？{2,}|！{2,}|[，、][。！？；：]|[。！？；：][，、；：]+|[？！]。|。[？！]|—+，—+|，——+|——+，"
)


def _normalize_latex_exponents(text: str) -> str:
    """Convert inline LaTeX powers/products (`10^{170}`, `$3\\times 10^{170}$`, `$19\\times 19$`) into readable text."""
    if not text or ("^" not in text and "\\times" not in text):
        return text
    out = _LATEX_TIMES_POW_RE.sub(
        lambda m: f"{m.group(1)}×{m.group(2)}的{'负' if m.group(3) else ''}{m.group(4)}次方",
        text,
    )
    out = _LATEX_TIMES_SIMPLE_RE.sub(lambda m: f"{m.group(1)}×{m.group(2)}", out)
    out = _LATEX_NUM_POW_DOLLAR_RE.sub(
        lambda m: f"{m.group(1)}的{'负' if m.group(2) else ''}{m.group(3)}次方",
        out,
    )
    out = _LATEX_NUM_POW_BARE_RE.sub(
        lambda m: f"{m.group(1)}的{'负' if m.group(2) else ''}{m.group(3)}次方",
        out,
    )
    return out


def _collapse_double_punctuation(text: str) -> str:
    """Collapse duplicate/colliding CJK punctuation while keeping `……`, `——`, `！？`, `？！` intact."""
    if not text:
        return text
    out = re.sub(r"，{2,}", "，", text)
    out = re.sub(r"。{2,}", "。", out)
    out = re.sub(r"、{2,}", "、", out)
    out = re.sub(r"；{2,}", "；", out)
    out = re.sub(r"：{2,}", "：", out)
    out = re.sub(r"？{2,}", "？", out)
    out = re.sub(r"！{2,}", "！", out)
    out = re.sub(r"[，、]([。！？；：])", r"\1", out)
    out = re.sub(r"([。！？；：])[，、；：]+", r"\1", out)
    out = re.sub(r"([？！])。", r"\1", out)
    out = re.sub(r"。([？！])", r"\1", out)
    return out


def heal_zh_spoken_text(
    text: str,
    protected_terms: list[str] | None = None,
    *,
    max_cjk: int = 38,
    insert_commas: bool = False,
    allow_long_clause_split: bool = True,
) -> str:
    """Remove mid-word/clitic/mid-phrase commas (`里，斯本`->`里斯本`, `点，杯`->`点杯`, `核心，体温`->`核心体温`).

    By default `insert_commas=False` so TTS spoken prose is NEVER chopped with artificial
    subtitle-width commas; subtitle wrapping runs strictly post-TTS via forced alignment.
    Pass `allow_long_clause_split=False` to guarantee zero new commas are ever inserted even above 42 chars.
    """
    plain = heal_tts_broken_commas(normalize_zh_punctuation_anomalies(strip_annotations(text or "").strip()))
    if not plain or cjk_count(plain) == 0:
        return plain

    explicit_set = (
        set(DOMAIN_COMPOUND_WORDS)
        | set(POLYPHONE_LEXICON.keys())
        | {t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2}
    )

    tokens = re.split(r"([。！？；：\n]+|——+)", plain)
    rebuilt: list[str] = []
    for tok in tokens:
        if not tok or re.fullmatch(r"[。！？；：\n]+|——+", tok):
            rebuilt.append(tok)
            continue
        if "，" in tok:
            parts = tok.split("，")
            unsplit = "".join(parts)
            spans = iter_protected_word_spans(unsplit, protected_terms)
            merged_parts: list[str] = [parts[0]]
            offset = 0
            for idx in range(len(parts) - 1):
                offset += len(parts[idx])
                nxt_p = parts[idx + 1]
                cur_left = merged_parts[-1]
                is_mid_word = False
                open_bm = cur_left.rfind("《")
                close_bm_l = cur_left.rfind("》")
                close_bm_r = nxt_p.find("》")
                open_bm_r = nxt_p.find("《")
                in_book_title = (
                    open_bm > close_bm_l
                    and close_bm_r != -1
                    and (open_bm_r == -1 or close_bm_r < open_bm_r)
                )
                if not in_book_title and cur_left and nxt_p and CJK_CHAR_RE.match(cur_left[-1]) and CJK_CHAR_RE.match(nxt_p[0]):
                    for st, en, surface in spans:
                        if st < offset < en and _boundary_leaves_dangling_chars(
                            unsplit[:offset],
                            unsplit[offset:],
                            surface,
                            explicit_set,
                            protected_terms,
                            span_start=st,
                            span_end=en,
                            cut_offset=offset,
                            unsplit_spans=spans,
                        ) and not _is_ghost_cross_comma_merge(surface, cur_left, nxt_p, explicit_set):
                            is_mid_word = True
                            break
                if not in_book_title and not is_mid_word and cur_left.endswith("的") and not _is_safe_de_comma(cur_left, nxt_p):
                    is_mid_word = True
                if not in_book_title and not is_mid_word and _creates_mechanical_mid_phrase_comma(cur_left, nxt_p):
                    is_mid_word = True

                if is_mid_word:
                    merged_parts[-1] = cur_left + nxt_p
                else:
                    merged_parts.append(nxt_p)
            if insert_commas:
                healed_clauses = [
                    split_zh_clause_word_safe(cl, protected_terms, max_cjk=max_cjk) for cl in merged_parts if cl
                ]
            elif allow_long_clause_split:
                healed_clauses = [
                    split_zh_clause_word_safe(cl, protected_terms, max_cjk=min(max_cjk, 38))
                    if cjk_count(cl) > 42
                    else cl
                    for cl in merged_parts
                    if cl
                ]
            else:
                healed_clauses = [cl for cl in merged_parts if cl]
            rebuilt.append("，".join(healed_clauses))
        else:
            if insert_commas:
                rebuilt.append(split_zh_clause_word_safe(tok, protected_terms, max_cjk=max_cjk))
            elif allow_long_clause_split and cjk_count(tok) > 42:
                rebuilt.append(split_zh_clause_word_safe(tok, protected_terms, max_cjk=min(max_cjk, 38)))
            else:
                rebuilt.append(tok)

    res = "".join(rebuilt)
    res = _collapse_double_punctuation(re.sub(r"([，。！？；：])\s+([，。！？；：])", r"\1\2", res))
    return res


def _restore_inline_annotations(old_annotated: str, healed_plain: str) -> str:
    """Re-insert `<word|PINYIN>` tags from `old_annotated` back onto `healed_plain` in order."""
    if not ANNOTATION_RE.search(old_annotated):
        return healed_plain
    if strip_annotations(old_annotated) == healed_plain:
        return old_annotated
    res = healed_plain
    cursor = 0
    for m in ANNOTATION_RE.finditer(old_annotated):
        w = m.group(1)
        tag = m.group(0)
        pos = res.find(w, cursor)
        if pos < 0:
            return old_annotated
        res = res[:pos] + tag + res[pos + len(w) :]
        cursor = pos + len(tag)
    return res if strip_annotations(res) == healed_plain else old_annotated


def heal_copy_text_safe(
    text: str,
    protected_terms: list[str] | None = None,
) -> str:
    """Safely heal editorial/platform copy text without EVER inserting new commas or stripping `<word|PINYIN>` tags.

    - Strictly enforces `insert_commas=False` and `allow_long_clause_split=False`.
    - Preserves inline `<word|PINYIN>` polyphone annotations verbatim.
    - Normalizes inline LaTeX powers/products (`10^{170}` -> `10的170次方`, `$19\\times 19$` -> `19×19`).
    - Collapses duplicate/colliding CJK punctuation while keeping `……`, `——`, `！？`, `？！`, URLs, and line breaks.
    """
    if not text:
        return text
    out_lines: list[str] = []
    for raw_line in text.splitlines(keepends=True):
        nl = ""
        if raw_line.endswith("\r\n"):
            body, nl = raw_line[:-2], "\r\n"
        elif raw_line.endswith("\n"):
            body, nl = raw_line[:-1], "\n"
        else:
            body = raw_line
        if not body.strip():
            out_lines.append(raw_line)
            continue
        lead_ws = body[: len(body) - len(body.lstrip(" \t"))]
        trail_ws = body[len(body.rstrip(" \t")) :]
        core = body[len(lead_ws) : len(body) - len(trail_ws) if trail_ws else len(body)]

        masked_urls: list[str] = []

        def _mask_url(m: re.Match[str]) -> str:
            idx = len(masked_urls)
            masked_urls.append(m.group(0))
            return f"__OPLURL{idx}__"

        core_masked = _URL_MASK_RE.sub(_mask_url, core)
        core_masked = _normalize_latex_exponents(core_masked)
        has_ann = bool(ANNOTATION_RE.search(core_masked))
        plain_in = strip_annotations(core_masked) if has_ann else core_masked
        if cjk_count(plain_in) > 0:
            healed_plain = heal_zh_spoken_text(
                plain_in,
                protected_terms,
                insert_commas=False,
                allow_long_clause_split=False,
            )
        else:
            healed_plain = _collapse_double_punctuation(normalize_zh_punctuation_anomalies(plain_in))
        core_out = _restore_inline_annotations(core_masked, healed_plain) if has_ann else healed_plain

        for idx, url in enumerate(masked_urls):
            core_out = core_out.replace(f"__OPLURL{idx}__", url)
        out_lines.append(f"{lead_ws}{core_out}{trail_ws}{nl}")
    return "".join(out_lines)


def audit_copy_text_defects(
    text: str,
    protected_terms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """High-recall read-only defect audit for editorial/platform copy text.

    Reports mid-word/clitic/mid-phrase commas, emdash-comma collisions, LaTeX exponents,
    double/colliding punctuation, duplicate word stutters, and common unambiguous typos.
    Never flags legitimate medical terms such as `占位`.
    """
    if not text:
        return []
    defects: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = _URL_MASK_RE.sub("", raw_line).strip()
        if not line:
            continue
        for v in detect_mid_word_punctuation_splits(line, protected_terms):
            defects.append({**v, "line": line_no})
        for m in re.finditer(r"、大，汗", line):
            ctx = line[max(0, m.start() - 6) : min(len(line), m.end() + 6)]
            defects.append({
                "kind": "mid_phrase_comma_split",
                "word": "、大，汗",
                "snippet": ctx,
                "line": line_no,
            })
        for m in _LATEX_AUDIT_RE.finditer(line):
            ctx = line[max(0, m.start() - 6) : min(len(line), m.end() + 6)]
            defects.append({
                "kind": "latex_exponent",
                "word": m.group(0),
                "snippet": ctx,
                "line": line_no,
            })
        for m in _DOUBLE_PUNCT_AUDIT_RE.finditer(line):
            ctx = line[max(0, m.start() - 6) : min(len(line), m.end() + 6)]
            # Em-dash collisions already emitted by detect_mid_word_punctuation_splits
            if "—" in m.group(0):
                continue
            defects.append({
                "kind": "double_punctuation",
                "word": m.group(0),
                "snippet": ctx,
                "line": line_no,
            })
        for st in detect_duplicate_word_stutters(line):
            defects.append({**st, "kind": "duplicate_word_stutter", "line": line_no})
        for tp in detect_common_typos(line):
            defects.append({**tp, "kind": "common_typo", "line": line_no})
    return defects


def _split_single_unpunctuated_cue(
    clause: str,
    protected_terms: list[str] | None,
    max_units: float,
) -> list[str]:
    """Split a single punctuation-free Chinese clause into `<= max_units` pieces at clean word/syntactic boundaries."""
    clause = clause.strip().strip("，；： ")
    if not clause:
        return []
    if display_char_units(clause) <= max_units:
        return [clause]

    spans = iter_protected_word_spans(clause, protected_terms)
    n = len(clause)
    mid = n / 2.0
    best_pos = -1
    best_score = -1e9
    for pos in range(3, n - 3):
        if _inside_any_span(pos, spans):
            continue
        a = clause[:pos].strip(" ，、")
        b = clause[pos:].strip(" ，、")
        if len(a) < 3 or len(b) < 3:
            continue
        if _has_unbalanced_pairs(a) or _has_unbalanced_pairs(b):
            continue
        if a[-1] in "《“‘（([—" or b[0] in "》”’），。！？、：；,.!?;:])]—":
            continue
        if starts_with_bare_enclitic(b) is not None or ends_with_dangling_proclitic(a, b) is not None:
            continue
        if a.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET or b.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET:
            continue
        if detect_cross_cue_word_splits([a, b], protected_terms, source_text=clause):
            continue

        score = -abs(pos - mid) * 1.2
        if display_char_units(a) <= max_units:
            score += 26.0
        if display_char_units(b) <= max_units:
            score += 26.0
        if cjk_count(a) >= 5 and cjk_count(b) >= 5:
            score += 8.0
        for tok in SAFE_BREAK_BEFORE:
            if b.startswith(tok):
                score += 16.0 if len(tok) >= 2 else 10.0
                break
        if a[-1] in ("的", "了", *SAFE_BREAK_AFTER) and starts_with_bare_enclitic(b) is None:
            score += 10.0
        if score > best_score:
            best_score = score
            best_pos = pos

    if best_pos > 0:
        a = clause[:best_pos].strip(" ，、")
        b = clause[best_pos:].strip(" ，、")
        return (
            _split_single_unpunctuated_cue(a, protected_terms, max_units)
            + _split_single_unpunctuated_cue(b, protected_terms, max_units)
        )
    return [clause]


def _unwrap_full_sentence_outer_parens(text: str) -> str:
    """Strip outer full-line wrapping parentheses (`（...）` or `(...)`) without touching internal short parens."""
    s = (text or "").strip()
    if len(s) < 3:
        return s
    for o_ch, c_ch in (("（", "）"), ("(", ")")):
        if s[0] == o_ch and s[-1] == c_ch:
            depth = 0
            closed_early = False
            for idx, ch in enumerate(s):
                if ch == o_ch:
                    depth += 1
                elif ch == c_ch:
                    depth -= 1
                    if depth == 0 and idx < len(s) - 1:
                        closed_early = True
                        break
            if not closed_early and depth == 0:
                inner = s[1:-1].strip()
                if inner:
                    return inner
    return s


def _split_embedded_overlong_parens(line: str, max_units: float) -> list[str] | None:
    """Split a top-level parenthetical block out of `line` when its content exceeds `max_units` or holds clause punctuation."""
    n = len(line)
    if n < 6 or display_char_units(line) <= max_units:
        return None
    pairs = {"（": "）", "(": ")"}
    closers = set(pairs.values())
    i = 0
    while i < n:
        ch = line[i]
        if ch in pairs:
            o_ch = ch
            c_ch = pairs[ch]
            depth = 1
            j = i + 1
            while j < n and depth > 0:
                if line[j] == o_ch:
                    depth += 1
                elif line[j] == c_ch:
                    depth -= 1
                j += 1
            if depth == 0:
                block = line[i:j]
                inner = line[i + 1 : j - 1].strip()
                has_clause_punct = any(p in inner for p in "，。！？；：")
                if inner and (display_char_units(inner) > max_units or has_clause_punct):
                    before = line[:i].strip(" ，；：、")
                    after = line[j:].strip(" ，；：、。！？")
                    parts = [p for p in (before, block.strip(), after) if p]
                    if len(parts) >= 2 and all(not _has_unbalanced_pairs(p) for p in parts):
                        return parts
                i = j
                continue
        elif ch in closers:
            i += 1
            continue
        i += 1
    return None


def split_zh_cues_word_safe(
    line: str,
    protected_terms: list[str] | None = None,
    *,
    max_units: float = 20.8,
) -> list[str]:
    """Split Chinese text into `<= max_units` subtitle cues strictly aligned to clause & word boundaries.

    Never produces a mid-cue comma stub (`...退去，几百年沉` / `在河底...`): major clause stops (`。！？；：——`)
    and commas (`，`) always divide clauses first before sub-splitting any overlong single clause.
    """
    line = normalize_zh_punctuation_anomalies(line.strip()).strip("，；： ")
    line = re.sub(r"^——+\s*", "", line)
    if not line:
        return []
    if display_char_units(line) <= max_units and "——" not in line:
        return [line]

    unwrapped_paren = _unwrap_full_sentence_outer_parens(line)
    if unwrapped_paren != line:
        return split_zh_cues_word_safe(unwrapped_paren, protected_terms, max_units=max_units)

    paren_parts = _split_embedded_overlong_parens(line, max_units)
    if paren_parts and len(paren_parts) >= 2:
        out_paren: list[str] = []
        for pp in paren_parts:
            out_paren.extend(split_zh_cues_word_safe(pp, protected_terms, max_units=max_units))
        if out_paren:
            return out_paren

    hard_parts = [p.strip(" ，；：") for p in re.split(r"[。！？；：]+|——+", line) if p.strip(" ，；：")]
    if len(hard_parts) >= 2 and all(not _has_unbalanced_pairs(p) for p in hard_parts):
        out_hard: list[str] = []
        for hp in hard_parts:
            out_hard.extend(split_zh_cues_word_safe(hp, protected_terms, max_units=max_units))
        if out_hard:
            return out_hard

    if "，" in line:
        raw_clauses = [c.strip() for c in line.split("，") if c.strip()]
        merged_clauses: list[str] = []
        for rc in raw_clauses:
            if merged_clauses and (
                _has_unbalanced_pairs(merged_clauses[-1])
                or detect_cross_cue_word_splits([merged_clauses[-1], rc], protected_terms)
            ):
                merged_clauses[-1] = f"{merged_clauses[-1]}，{rc}"
            else:
                merged_clauses.append(rc)
        if len(merged_clauses) >= 2:
            expanded: list[tuple[str, bool]] = []
            for mc in merged_clauses:
                pieces = _split_single_unpunctuated_cue(mc, protected_terms, max_units)
                is_whole = len(pieces) == 1
                for pc in pieces:
                    expanded.append((pc, is_whole))
            packed: list[str] = []
            idx_e = 0
            while idx_e < len(expanded):
                cur_txt, cur_whole = expanded[idx_e]
                if (
                    cur_whole
                    and idx_e + 1 < len(expanded)
                    and expanded[idx_e + 1][1]
                    and (cjk_count(cur_txt) <= 5 or cjk_count(expanded[idx_e + 1][0]) <= 5)
                ):
                    comb = f"{cur_txt}，{expanded[idx_e + 1][0]}"
                    if display_char_units(comb) <= max_units:
                        packed.append(comb)
                        idx_e += 2
                        continue
                packed.append(cur_txt)
                idx_e += 1
            return packed

    return _split_single_unpunctuated_cue(line, protected_terms, max_units)


LATIN_VERBATIM_LANGS: frozenset[str] = frozenset({
    "en", "en-us", "en-gb",
    "fr", "fr-fr", "de", "de-de", "es", "es-es", "it", "it-it",
    "pt", "pt-br", "pt-pt", "nl", "id", "ms", "tl", "sv", "no", "nb", "nn",
    "da", "pl", "tr", "ro", "cs", "hu", "fi", "et", "lv", "lt", "sw", "vi",
    "la", "eu", "ca", "gl", "af", "is", "cy", "sjn", "qya", "ga", "mt", "sq", "hr", "sl",
})
_NON_LATIN_FOREIGN_SCRIPT_RE = re.compile(
    r"[\u0370-\u03ff\u0400-\u04ff\u0590-\u06ff\u0900-\u0dff\u0e00-\u109f\u10a0-\u10ff\u1200-\u137f\u3040-\u30ff\uac00-\ud7af]"
)
_SPECIAL_LATIN_FOLD_MAP = str.maketrans({
    "ß": "ss", "ẞ": "ss",
    "æ": "ae", "Æ": "ae",
    "œ": "oe", "Œ": "oe",
    "ø": "o", "Ø": "o",
    "ł": "l", "Ł": "l",
    "đ": "d", "Đ": "d",
    "ħ": "h", "Ħ": "h",
    "þ": "th", "Þ": "th",
    "ð": "d", "Ð": "d",
    "ı": "i", "İ": "i",
})

# Museum-placard endonym micro-badge registry covering all 30 official VoxCPM2 languages + scholarly aliases:
# lang_code -> (zh_display_name, native_endonym, iso_label)
LANGUAGE_BADGE_REGISTRY: dict[str, tuple[str, str, str]] = {
    "ar": ("阿拉伯语", "العربية", "AR"),
    "cy": ("威尔士语", "Cymraeg", "CY"),
    "da": ("丹麦语", "Dansk", "DA"),
    "de": ("德语", "Deutsch", "DE"),
    "de-de": ("德语", "Deutsch", "DE"),
    "el": ("希腊语", "Ελληνικά", "EL"),
    "grc": ("古希腊语", "Ἑλληνική", "GRC"),
    "en": ("英语", "English", "EN"),
    "en-us": ("英语", "English", "EN"),
    "en-gb": ("英语", "English", "EN"),
    "es": ("西班牙语", "Español", "ES"),
    "es-es": ("西班牙语", "Español", "ES"),
    "fi": ("芬兰语", "Suomi", "FI"),
    "fr": ("法语", "Français", "FR"),
    "fr-fr": ("法语", "Français", "FR"),
    "he": ("希伯来语", "עברית", "HE"),
    "hi": ("印地语", "हिन्दी", "HI"),
    "id": ("印尼语", "Bahasa Indonesia", "ID"),
    "it": ("意大利语", "Italiano", "IT"),
    "it-it": ("意大利语", "Italiano", "IT"),
    "ja": ("日语", "日本語", "JA"),
    "km": ("高棉语", "ភាសាខ្មែរ", "KM"),
    "ko": ("韩语", "한국어", "KO"),
    "lo": ("老挝语", "ພາສາລາວ", "LO"),
    "ms": ("马来语", "Bahasa Melayu", "MS"),
    "my": ("缅甸语", "မြန်မာ", "MY"),
    "nl": ("荷兰语", "Nederlands", "NL"),
    "no": ("挪威语", "Norsk", "NO"),
    "nb": ("挪威语", "Norsk", "NO"),
    "nn": ("挪威语", "Norsk", "NO"),
    "pl": ("波兰语", "Polski", "PL"),
    "pt": ("葡萄牙语", "Português", "PT"),
    "pt-pt": ("葡萄牙语", "Português", "PT"),
    "pt-br": ("葡萄牙语", "Português", "PT"),
    "ru": ("俄语", "Русский", "RU"),
    "sv": ("瑞典语", "Svenska", "SV"),
    "sw": ("斯瓦希里语", "Kiswahili", "SW"),
    "th": ("泰语", "ไทย", "TH"),
    "tl": ("他加禄语", "Tagalog", "TL"),
    "fil": ("他加禄语", "Tagalog", "TL"),
    "tr": ("土耳其语", "Türkçe", "TR"),
    "vi": ("越南语", "Tiếng Việt", "VI"),
    "yue": ("粤语", "粵語", "YUE"),
    "zh-yue": ("粤语", "粵語", "YUE"),
    "cantonese": ("粤语", "粵語", "YUE"),
    "la": ("拉丁语", "Latina", "LA"),
    "sa": ("梵语", "संस्कृतम्", "SA"),
    "fa": ("波斯语", "فارسی", "FA"),
    "sjn": ("辛达语", "Sindarin", "SJN"),
    "qya": ("昆雅语", "Quenya", "QYA"),
}

# Closed whitelist of legacy inline subtitle language prefixes (`"xxx语："` / `"xx文："`),
# avoiding false positives on ordinary nouns such as `"收官寄语："`, `"口哨语"`, `"论文："`, `"馆藏译文："`.
KNOWN_INLINE_LANG_PREFIX_NAMES: tuple[str, ...] = tuple(
    sorted(
        {
            "阿拉伯语", "丹麦语", "德语", "希腊语", "现代希腊语", "古希腊语",
            "英语", "英文", "西班牙语", "西语", "芬兰语", "法语", "法文",
            "希伯来语", "印地语", "印尼语", "印度尼西亚语", "意大利语", "意语",
            "日语", "日文", "高棉语", "韩语", "韩文", "朝鲜语", "老挝语",
            "马来语", "缅甸语", "缅语", "荷兰语", "挪威语", "波兰语",
            "葡萄牙语", "葡语", "俄语", "俄文", "瑞典语", "斯瓦希里语",
            "泰语", "泰文", "他加禄语", "塔加洛语", "土耳其语", "越南语",
            "拉丁语", "梵语", "波斯语", "粤语",
            "威尔士语", "辛达语", "昆雅语", "精灵语",
        },
        key=lambda s: (-len(s), s),
    )
)
KNOWN_INLINE_LANG_ORPHAN_SET: frozenset[str] = frozenset(KNOWN_INLINE_LANG_PREFIX_NAMES)
KNOWN_INLINE_LANG_PREFIX_RE = re.compile(
    r"^(?:" + "|".join(re.escape(name) for name in KNOWN_INLINE_LANG_PREFIX_NAMES) + r")\s*[：:]\s*"
)


def resolve_language_badge(seg_lang: str, doc_default_lang: str = "zh") -> str:
    """Return `"中文名 · Endonym"` badge for code-switched foreign segments in mixed-language episodes, else `""`."""
    s = (seg_lang or "").strip().lower()
    d = (doc_default_lang or "zh").strip().lower()
    if not s or (s.startswith("zh") and s != "zh-yue"):
        return ""
    if d in ("en", "en-us", "en-gb") and s in ("en", "en-us", "en-gb"):
        return ""
    if d in ("yue", "zh-yue", "cantonese") and s in ("yue", "zh-yue", "cantonese"):
        return ""
    entry = LANGUAGE_BADGE_REGISTRY.get(s) or LANGUAGE_BADGE_REGISTRY.get(s.split("-")[0])
    if not entry:
        return ""
    zh_name, endonym, _iso = entry
    return f"{zh_name} · {endonym}"


def _is_chinese_or_yue_unit(lang_code: str, raw_text: str = "", *, has_explicit_unit_lang: bool = False) -> bool:
    """Classify whether a narration beat/segment is Chinese/Cantonese (preventing Japanese Kanji `lang='ja'` misrouting)."""
    l = (lang_code or "").strip().lower()
    prim = l.split("-")[0] if l else ""
    if prim in ("zh", "cmn", "yue", "cantonese"):
        return True
    if has_explicit_unit_lang and prim:
        return False
    if re.search(r"[\u3040-\u30ff\uac00-\ud7af]", raw_text or ""):
        return False
    return cjk_count(raw_text or "") > 0


def unwrap_full_sentence_outer_quotes(text: str) -> str:
    """Unwrap full-line outer wrapping quotes (`“...”` or `"..."`) without touching internal term quotes (`“茶”与“丝”`)."""
    s = (text or "").strip()
    if len(s) < 5:
        return s
    if s[0] == "“" and s[-1] == "”":
        depth = 0
        closed_early = False
        for idx, ch in enumerate(s):
            if ch == "“":
                depth += 1
            elif ch == "”":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    closed_early = True
                    break
        if not closed_early and depth == 0:
            inner = s[1:-1].strip()
            if inner.endswith("。"):
                inner = inner[:-1].strip()
            if inner:
                return inner
    elif s[0] == '"' and s[-1] == '"' and s.count('"') == 2:
        inner = s[1:-1].strip()
        if inner.endswith("。"):
            inner = inner[:-1].strip()
        if inner:
            return inner
    return s


def strip_inline_language_prefix(text: str, *, unwrap_outer_quotes: bool = True) -> str:
    """Remove clunky leading `"xxx语："` prefix and optional full-sentence outer quotes from a subtitle translation line."""
    s = (text or "").strip()
    if not s:
        return s
    stripped = KNOWN_INLINE_LANG_PREFIX_RE.sub("", s).strip()
    if unwrap_outer_quotes:
        stripped = unwrap_full_sentence_outer_quotes(stripped)
    return stripped or s


def fold_zh_verbatim_key(text: str) -> str:
    """Fold Chinese spoken/subtitle text to an order-preserving alphanumeric+CJK key (ignoring punctuation & `<词|拼音>`)."""
    plain = strip_annotations(text or "")
    return re.sub(
        r"[\s，。！？；：、“”‘’「」『』《》（）()\[\]【】—…·,.!?;:'\"\-]+",
        "",
        plain,
    ).lower()


def is_zh_cues_verbatim(spoken_text: str, cues_or_caption: list[str] | str) -> bool:
    """Return True iff Chinese `cues` (or `caption_text`) contain 100% of `spoken_text` characters/words verbatim."""
    joined = (
        "".join(str(x) for x in cues_or_caption)
        if isinstance(cues_or_caption, list)
        else str(cues_or_caption or "")
    )
    return fold_zh_verbatim_key(spoken_text) == fold_zh_verbatim_key(joined)


def fold_latin_tokens(text: str, *, strip_trailing_citation: bool = False) -> str:
    """Fold Latin-script spoken/subtext to a canonical ASCII alphanumeric stream for verbatim comparison."""
    s = strip_annotations(text or "").strip()
    if strip_trailing_citation:
        s = re.sub(r"\s*\([^()\n]{1,50}\)\s*[.!?…]*$", "", s)
    s = s.translate(_SPECIAL_LATIN_FOLD_MAP)
    s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def is_latin_subtext_verbatim(spoken_text: str, subtexts: list[str] | str) -> bool:
    """Return True iff Latin-script `subtext` matches `spoken_text` word-for-word (allowing trailing `(Source)` citation)."""
    plain_sp = strip_annotations(spoken_text or "").strip()
    if not plain_sp or _NON_LATIN_FOREIGN_SCRIPT_RE.search(plain_sp) or cjk_count(plain_sp) > 0:
        return True
    if not re.search(r"[A-Za-z]", plain_sp):
        return True
    joined = (
        " ".join(str(x).strip() for x in subtexts if str(x).strip())
        if isinstance(subtexts, list)
        else str(subtexts or "").strip()
    )
    f_sp = fold_latin_tokens(plain_sp)
    if not f_sp:
        return True
    if f_sp == fold_latin_tokens(joined):
        return True
    if "(" not in plain_sp and f_sp == fold_latin_tokens(joined, strip_trailing_citation=True):
        return True
    return False


def _split_quote_aware_zh_sentences(line: str) -> list[str]:
    """Split Chinese sentences at `[。！？；：]` or `——` only when outside paired quotes/brackets."""
    parts: list[str] = []
    buf: list[str] = []
    q_curly = 0
    q_single = 0
    q_book = 0
    q_cjk_b = 0
    q_paren = 0
    n = len(line)
    i = 0
    while i < n:
        ch = line[i]
        if ch == "“":
            q_curly += 1
        elif ch == "”" and q_curly > 0:
            q_curly -= 1
        elif ch == "‘":
            q_single += 1
        elif ch == "’" and q_single > 0:
            q_single -= 1
        elif ch in "《「『":
            if ch == "《":
                q_book += 1
            else:
                q_cjk_b += 1
        elif ch in "》」』":
            if ch == "》" and q_book > 0:
                q_book -= 1
            elif ch in "」』" and q_cjk_b > 0:
                q_cjk_b -= 1
        elif ch in "（(":
            q_paren += 1
        elif ch in "）)" and q_paren > 0:
            q_paren -= 1

        outside = q_curly == 0 and q_single == 0 and q_book == 0 and q_cjk_b == 0 and q_paren == 0
        if outside and ch in "。！？；：":
            while i + 1 < n and line[i + 1] in "。！？；：”’」』》）)":
                i += 1
                if line[i] in "”’」』》）)":
                    buf.append(line[i])
            seg = "".join(buf).strip(" ，；：")
            if seg:
                parts.append(seg)
            buf = []
        elif outside and line[i : i + 2] == "——":
            while i + 1 < n and line[i + 1] == "—":
                i += 1
            seg = "".join(buf).strip(" ，；：—")
            if seg:
                parts.append(seg)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip(" ，；：")
    if tail:
        parts.append(tail)
    return parts


def heal_zh_cues_list(
    cues: list[str],
    protected_terms: list[str] | None = None,
    *,
    source_text: str | None = None,
    min_cues: int = 1,
    max_units: float = 20.8,
    enforce_verbatim: bool = True,
) -> list[str]:
    """Repair non-verbatim paraphrasing, cross-cue word/clitic splits, mid-cue comma stubs, and line-length overflows."""
    cleaned = [re.sub(r"^——+\s*", "", str(c).strip()) for c in cues if str(c).strip()]
    cleaned = [c for c in cleaned if c]
    if not cleaned and not (source_text and enforce_verbatim):
        return cleaned

    verbatim_ok = True
    if source_text and enforce_verbatim:
        verbatim_ok = is_zh_cues_verbatim(source_text, cleaned)

    has_splits = bool(detect_cross_cue_word_splits(cleaned, protected_terms, source_text=source_text)) if cleaned else False
    has_overflow = any(display_char_units(c) > max_units + 0.5 for c in cleaned)
    has_orphan_dash = any(str(c).strip().startswith("——") for c in cues if str(c).strip())
    if verbatim_ok and cleaned and not has_splits and not has_overflow and not has_orphan_dash and len(cleaned) >= min_cues:
        return cleaned

    if source_text:
        src_plain = re.sub(r"[。]+(?=[”’」』]?$)", "", strip_annotations(source_text).strip())
        src_cjk = "".join(CJK_CHAR_RE.findall(src_plain))
        cue_cjk = "".join(CJK_CHAR_RE.findall("".join(cleaned)))
        if src_cjk and (src_cjk == cue_cjk or enforce_verbatim):
            eff_max_u = min(max_units, 20.4) if not verbatim_ok else max_units
            q_sents = _split_quote_aware_zh_sentences(src_plain)
            if len(q_sents) >= 2 and all(not _has_unbalanced_pairs(p) for p in q_sents):
                rebuilt: list[str] = []
                for qs in q_sents:
                    rebuilt.extend(split_zh_cues_word_safe(qs, protected_terms, max_units=eff_max_u))
            else:
                rebuilt = split_zh_cues_word_safe(src_plain.rstrip("。"), protected_terms, max_units=eff_max_u)
            if len(rebuilt) < min_cues and len(rebuilt) == 1:
                half_u = max(9.5, display_char_units(rebuilt[0]) * 0.58)
                rebuilt = split_zh_cues_word_safe(rebuilt[0], protected_terms, max_units=half_u)
            if rebuilt and (enforce_verbatim or not detect_cross_cue_word_splits(rebuilt, protected_terms, source_text=source_text)):
                if any(display_char_units(x) > max_units + 0.5 for x in rebuilt):
                    rebuilt2: list[str] = []
                    for item_r in rebuilt:
                        rebuilt2.extend(split_zh_cues_word_safe(item_r, protected_terms, max_units=min(max_units, 20.2)))
                    rebuilt = rebuilt2
                return rebuilt

    if not cleaned:
        return cleaned

    merged: list[str] = [cleaned[0]]
    for nxt in cleaned[1:]:
        if detect_cross_cue_word_splits([merged[-1], nxt], protected_terms, source_text=source_text):
            merged[-1] = merged[-1] + nxt
        else:
            merged.append(nxt)

    final_cues: list[str] = []
    for item in merged:
        final_cues.extend(split_zh_cues_word_safe(item, protected_terms, max_units=max_units))

    if len(final_cues) < min_cues and len(final_cues) == 1:
        half_u = max(9.5, display_char_units(final_cues[0]) * 0.58)
        final_cues = split_zh_cues_word_safe(final_cues[0], protected_terms, max_units=half_u)
    return final_cues


_POLYPHONE_BOUNDARY_TOKENIZER = None
_ASPECT_ZHE_POLYPHONES: frozenset[str] = frozenset({"着重", "着手", "着陆"})
_ZHUO_ZHONG_BLOCK_RIGHT_RE = re.compile(
    r"^(?:力|达|量|物|压|甲|心|担|任|伤|病|罪|锤|拳|炮|装|型|度|大|要|点|症|灾|金|礼|荷|负|创|复|建|新|叠|塑|组|演|逢|现|返|启|申|温|播|影|的)"
)
_ZHUO_SHOU_BLOCK_RIGHT_CHARS: frozenset[str] = frozenset("机里中心背掌腕指臂脚推电套帕杖环表链")
_POLYPHONE_BOUNDARY_COMMON_WORDS: tuple[str, ...] = (
    "重达",
    "重甲",
    "重荷",
    "重负",
    "重锤",
    "重拳",
    "重炮",
    "重装",
    "重罪",
    "重担",
    "重任",
    "重感冒",
    "手推车",
    "大宛",
    "良马",
    "体重",
    "头围",
    "提供",
    "神秘",
    "色彩",
    "强调",
    "手机",
    "手指",
    "重力",
    "陆上",
    "宿命",
    "看着",
    "盯着",
    "捧着",
    "顺着",
    "抬着",
    "顶着",
    "封存着",
    "户外",
    "野外",
    "城内",
    "行走",
    "行动",
    "下咽",
    "长没长",
    "长不长",
    "干不干",
    "结不结实",
    "有益菌群",
    "脚踝泵",
    "踝泵",
    "菌群",
)


def _get_polyphone_boundary_tokenizer():
    global _POLYPHONE_BOUNDARY_TOKENIZER
    if jieba is None:
        return None
    if _POLYPHONE_BOUNDARY_TOKENIZER is None:
        tok = jieba.Tokenizer()
        tok.initialize()
        if hasattr(tok, "del_word"):
            tok.del_word("宛良马")
        for w in _POLYPHONE_BOUNDARY_COMMON_WORDS:
            tok.add_word(w, freq=5000)
        _POLYPHONE_BOUNDARY_TOKENIZER = tok
    return _POLYPHONE_BOUNDARY_TOKENIZER


def _tokenize_for_polyphone_boundary(plain: str) -> list[tuple[str, int, int]]:
    btok = _get_polyphone_boundary_tokenizer()
    if btok is None or not plain:
        return []
    return list(btok.tokenize(plain, HMM=False))


def _is_polyphone_cross_boundary(
    plain: str,
    idx: int,
    end: int,
    phrase: str,
    toks: list[tuple[str, int, int]],
) -> bool:
    guards = _LEXICON_BLOCK_GUARDS.get(phrase)
    if guards is not None:
        l_re, r_re = guards
        if l_re is not None and l_re.search(plain[:idx]):
            return True
        if r_re is not None and r_re.match(plain[end:]):
            return True
    for _t, s, e in toks:
        if (s < idx < e < end) or (idx < s < end < e):
            return True
    if phrase in _ASPECT_ZHE_POLYPHONES:
        if idx > 0 and plain[idx - 1 : idx] in "抬顶举看盯捧顺推背扛抱拿握摸贴按沿踩踏伏趴靠":
            return True
        if phrase == "着重" and _ZHUO_ZHONG_BLOCK_RIGHT_RE.match(plain[end:]):
            return True
        if phrase == "着手" and plain[end : end + 1] in _ZHUO_SHOU_BLOCK_RIGHT_CHARS:
            return True
    if phrase == "供给" and idx > 0 and plain[idx - 1 : idx] == "提":
        return True
    return False


def strip_boundary_corrupted_polyphone_annotations(tts_text: str) -> tuple[str, int]:
    """Strip auto-injected `<word|PINYIN>` tags that straddle a lexical boundary."""
    if not tts_text or "<" not in tts_text or cjk_count(tts_text) == 0:
        return tts_text, 0
    plain_parts: list[str] = []
    matches: list[tuple[int, int, int, int, str, str]] = []
    last = 0
    plain_len = 0
    for m in ANNOTATION_RE.finditer(tts_text):
        seg = tts_text[last : m.start()]
        if seg:
            plain_parts.append(seg)
            plain_len += len(seg)
        word = m.group(1)
        py = m.group(2)
        p_start = plain_len
        plain_parts.append(word)
        plain_len += len(word)
        matches.append((m.start(), m.end(), p_start, plain_len, word, py))
        last = m.end()
    if not matches:
        return tts_text, 0
    tail = tts_text[last:]
    if tail:
        plain_parts.append(tail)
    plain = "".join(plain_parts)
    toks = _tokenize_for_polyphone_boundary(plain)
    out: list[str] = []
    cur = 0
    stripped = 0
    for r_start, r_end, p_start, p_end, word, py in matches:
        expected_py = AUTO_ANNOTATE_POLYPHONES.get(word)
        if expected_py and py == expected_py and _is_polyphone_cross_boundary(plain, p_start, p_end, word, toks):
            out.append(tts_text[cur:r_start])
            out.append(word)
            cur = r_end
            stripped += 1
    if not stripped:
        return tts_text, 0
    out.append(tts_text[cur:])
    return "".join(out), stripped


def find_unannotated_high_risk_polyphones(tts_text: str) -> list[dict[str, str]]:
    """Return unannotated occurrences of Tier-1 high-risk polyphones inside `tts_text`."""
    if not tts_text or cjk_count(tts_text) == 0:
        return []
    # Mask already-annotated spans with placeholder `\x00` of equal surface length
    plain_chars: list[str] = []
    annotated_mask: list[bool] = []
    last = 0
    for m in ANNOTATION_RE.finditer(tts_text):
        seg = tts_text[last : m.start()]
        plain_chars.extend(seg)
        annotated_mask.extend([False] * len(seg))
        word = m.group(1)
        plain_chars.extend(word)
        annotated_mask.extend([True] * len(word))
        last = m.end()
    tail = tts_text[last:]
    plain_chars.extend(tail)
    annotated_mask.extend([False] * len(tail))
    plain = "".join(plain_chars)
    toks = _tokenize_for_polyphone_boundary(plain)

    covered = list(annotated_mask)
    hits: list[dict[str, str]] = []
    # 1. Context-disambiguated rules (e.g. 长没长, 长不长, 干不干, 结不结实, 调去年/旧片)
    for rule in _POLYPHONE_CONTEXT_RULES:
        if not rule["auto_annotate"]:
            continue
        for m in rule["regex"].finditer(plain):
            idx, end = m.start(), m.end()
            if idx == end or any(covered[idx:end]):
                continue
            phrase = m.group(0)
            py = rule["pinyin"]
            hits.append({
                "phrase": phrase,
                "expected_pinyin": py,
                "suggestion": f"<{phrase}|{py}>",
                "note": rule["note"],
            })
            for k in range(idx, end):
                covered[k] = True

    # 2. Static Tier-1 lexicon rules (longest first, strict half-overlap boundary guard)
    for phrase, py in AUTO_ANNOTATE_SORTED:
        if phrase not in plain:
            continue
        tchar = POLYPHONE_LEXICON[phrase][1]
        note = POLYPHONE_LEXICON[phrase][3]
        t_rel = phrase.index(tchar)
        start = 0
        while True:
            idx = plain.find(phrase, start)
            if idx < 0:
                break
            end = idx + len(phrase)
            if _is_polyphone_cross_boundary(plain, idx, end, phrase, toks):
                start = idx + 1
                continue
            # Consider covered if the target heteronym character itself is already inside an annotation
            if not covered[idx + t_rel]:
                hits.append({
                    "phrase": phrase,
                    "expected_pinyin": py,
                    "suggestion": f"<{phrase}|{py}>",
                    "note": note,
                })
                for k in range(idx, end):
                    covered[k] = True
            start = end
    return hits


def annotate_unambiguous_polyphones(tts_text: str) -> tuple[str, int]:
    """Auto-inject `<词|PINYIN>` into unannotated segments of `tts_text` while preserving existing annotations."""
    if not tts_text or cjk_count(tts_text) == 0:
        return tts_text, 0

    pieces: list[tuple[bool, str, int]] = []
    plain_parts: list[str] = []
    plain_len = 0
    last = 0
    for m in ANNOTATION_RE.finditer(tts_text):
        if m.start() > last:
            seg = tts_text[last : m.start()]
            pieces.append((False, seg, plain_len))
            plain_parts.append(seg)
            plain_len += len(seg)
        word = m.group(1)
        pieces.append((True, m.group(0), plain_len))
        plain_parts.append(word)
        plain_len += len(word)
        last = m.end()
    if last < len(tts_text):
        seg = tts_text[last:]
        pieces.append((False, seg, plain_len))
        plain_parts.append(seg)
    plain = "".join(plain_parts)
    toks = _tokenize_for_polyphone_boundary(plain)

    injected_total = 0

    def _inject_plain(chunk: str, chunk_offset: int) -> str:
        nonlocal injected_total
        if not chunk or cjk_count(chunk) == 0:
            return chunk
        spans_to_apply: list[tuple[int, int, str, str]] = []
        taken = [False] * len(chunk)
        # 1. Context-disambiguated rules (highest specificity first; evaluated against full `plain`)
        for rule in _POLYPHONE_CONTEXT_RULES:
            if not rule["auto_annotate"]:
                continue
            for m in rule["regex"].finditer(plain):
                p_st, p_en = m.start(), m.end()
                if p_st < chunk_offset or p_en > chunk_offset + len(chunk):
                    continue
                loc_st, loc_en = p_st - chunk_offset, p_en - chunk_offset
                if loc_st == loc_en or any(taken[loc_st:loc_en]):
                    continue
                spans_to_apply.append((loc_st, loc_en, m.group(0), rule["pinyin"]))
                for k in range(loc_st, loc_en):
                    taken[k] = True
        # 2. Static Tier-1 lexicon rules
        for phrase, py in AUTO_ANNOTATE_SORTED:
            if phrase not in chunk:
                continue
            start = 0
            while True:
                idx = chunk.find(phrase, start)
                if idx < 0:
                    break
                end = idx + len(phrase)
                if _is_polyphone_cross_boundary(plain, chunk_offset + idx, chunk_offset + end, phrase, toks):
                    start = idx + 1
                    continue
                if not any(taken[idx:end]):
                    spans_to_apply.append((idx, end, phrase, py))
                    for k in range(idx, end):
                        taken[k] = True
                start = end
        if not spans_to_apply:
            return chunk
        spans_to_apply.sort(key=lambda x: x[0])
        out: list[str] = []
        cur = 0
        for st, en, phrase, py in spans_to_apply:
            out.append(chunk[cur:st])
            out.append(f"<{phrase}|{py}>")
            injected_total += 1
            cur = en
        out.append(chunk[cur:])
        return "".join(out)

    rebuilt = "".join(seg if is_ann else _inject_plain(seg, off) for is_ann, seg, off in pieces)
    return rebuilt, injected_total


def _reconcile_tts_with_healed_text(old_text: str, old_tts: str, new_text: str) -> str:
    """Transfer existing valid `<词|PINYIN>` annotations from `old_tts` onto healed `new_text`."""
    if old_tts == old_text or not ANNOTATION_RE.search(old_tts):
        return new_text
    if strip_annotations(old_tts) == new_text:
        return old_tts
    # Re-apply explicit annotations whose surface word still appears unambiguously in `new_text`
    res = new_text
    for m in ANNOTATION_RE.finditer(old_tts):
        w, py = m.group(1), m.group(2)
        tag = f"<{w}|{py}>"
        if w in res and tag not in res:
            res = res.replace(w, tag, 1)
    return res if strip_annotations(res) == new_text else new_text


def split_latin_subtext_two(en_text: str) -> tuple[str, str]:
    """Split a Latin/foreign secondary subtitle line into two balanced halves at punctuation or word spaces."""
    en = re.sub(r"\s+", " ", (en_text or "").strip())
    words = en.split(" ")
    if len(words) <= 1:
        return en, en
    if len(words) == 2:
        return words[0], words[1]
    if len(words) == 3:
        la1, lb1 = f"{words[0]} {words[1]}", words[2]
        la2, lb2 = words[0], f"{words[1]} {words[2]}"
        if abs(display_char_units(la1) - display_char_units(lb1)) <= abs(display_char_units(la2) - display_char_units(lb2)):
            return la1, lb1
        return la2, lb2
    mid_char = len(en) / 2.0
    best_cut: tuple[str, str] | None = None
    best_score = -1e9

    # 1. Clause punctuation (`—`, `; `, `, `, `: `, ` - `)
    for m in re.finditer(r"(?:—|--|[,;:]\s+|\s+-\s+)", en):
        cut_end = m.end()
        left = en[:cut_end].strip()
        right = en[cut_end:].strip()
        if len(left.split()) >= 2 and len(right.split()) >= 2:
            sc = 25.0 - abs(m.start() - mid_char) * 0.9
            if display_char_units(left) <= 53.0 and display_char_units(right) <= 53.0:
                sc += 40.0
            if sc > best_score:
                best_score = sc
                best_cut = (left, right)

    # 2. Discourse conjunctions (` while `, ` and `, ` but `, ` where `, ` which `, ` giving `, ` creating `)
    if best_cut is None or max(display_char_units(best_cut[0]), display_char_units(best_cut[1])) > 53.0:
        for m in re.finditer(r"\s+(?:while|and|but|where|which|that|as|from|into|to|for|with|creating|giving|turning)\s+", en, flags=re.IGNORECASE):
            pos = m.start()
            left = en[:pos].strip()
            right = en[pos:].strip()
            if len(left.split()) >= 2 and len(right.split()) >= 2:
                sc = 15.0 - abs(pos - mid_char) * 0.9
                if display_char_units(left) <= 53.0 and display_char_units(right) <= 53.0:
                    sc += 40.0
                if sc > best_score:
                    best_score = sc
                    best_cut = (left, right)

    if best_cut is not None:
        return best_cut

    # 3. Balanced word-space midpoint fallback
    best_w = max(1, len(words) // 2)
    best_diff = 1e9
    for k in range(2, len(words) - 1):
        la = " ".join(words[:k])
        lb = " ".join(words[k:])
        diff = abs(display_char_units(la) - display_char_units(lb))
        if diff < best_diff:
            best_diff = diff
            best_w = k
    return " ".join(words[:best_w]), " ".join(words[best_w:])


def _split_zh_bilingual_top_two(zh_text: str, protected_terms: list[str] | None, max_u: float = 35.2) -> tuple[str, str]:
    """Split a primary Chinese line of a two-tier bilingual cue into 2 word-safe halves (`<= max_u` when possible)."""
    zh = zh_text.strip().rstrip("。")
    u_tot = display_char_units(zh)
    half_target = max(8.0, min(max_u - 0.4, u_tot * 0.56))
    parts = split_zh_cues_word_safe(zh, protected_terms, max_units=half_target)
    if len(parts) < 2:
        parts = split_zh_cues_word_safe(zh, protected_terms, max_units=max(6.5, u_tot * 0.48))
    if len(parts) >= 2:
        best_k = 1
        best_gap = 1e9
        for k in range(1, len(parts)):
            a = "，".join(parts[:k])
            b = "，".join(parts[k:])
            if detect_cross_cue_word_splits([a, b], protected_terms):
                continue
            ua, ub = display_char_units(a), display_char_units(b)
            pen = (40.0 if ua > max_u else 0.0) + (40.0 if ub > max_u else 0.0) + abs(ua - ub)
            if pen < best_gap:
                best_gap = pen
                best_k = k
        return "，".join(parts[:best_k]), "，".join(parts[best_k:])
    return zh, zh


def normalize_timed_cues_within_limits(
    cues: list[dict[str, Any]],
    protected_terms: list[str] | None = None,
    *,
    mono_max_units: float = 20.8,
    bi_primary_max_units: float = 35.2,
    bi_secondary_max_units: float = 53.0,
) -> list[dict[str, Any]]:
    """Ensure every timed cue dict satisfies `zero_split_guard.py` single-line (`<=21.5`) or bilingual (`<=36.0/54.0`) limits."""
    out = [dict(c) for c in cues]
    for _pass in range(6):
        changed = False
        nxt_list: list[dict[str, Any]] = []
        for c in out:
            zh_t = str(c.get("text") or "").strip()
            sub_t = str(c.get("subtext") or "").strip()
            t0 = float(c.get("start", 0.0))
            t1 = float(c.get("end", t0 + 1.5))
            dur = max(0.20, t1 - t0)

            if sub_t and cjk_count(zh_t) > 0 and cjk_count(sub_t) == 0:
                u_zh = display_char_units(zh_t)
                u_en = display_char_units(sub_t)
                if (u_zh > bi_primary_max_units or u_en > bi_secondary_max_units) and dur >= 0.32:
                    zh_a, zh_b = _split_zh_bilingual_top_two(zh_t, protected_terms, max_u=bi_primary_max_units)
                    en_a, en_b = split_latin_subtext_two(sub_t)
                    if (zh_a != zh_t or en_a != sub_t) and zh_a and zh_b and en_a and en_b:
                        wa = max(1.0, display_char_units(zh_a) + display_char_units(en_a) * 0.65)
                        wb = max(1.0, display_char_units(zh_b) + display_char_units(en_b) * 0.65)
                        tm = round(t0 + dur * (wa / (wa + wb)), 3)
                        tm = min(round(t1 - 0.12, 3), max(round(t0 + 0.12, 3), tm))
                        nxt_list.append({**c, "start": round(t0, 3), "end": tm, "text": zh_a, "subtext": en_a})
                        nxt_list.append({**c, "start": tm, "end": round(t1, 3), "text": zh_b, "subtext": en_b})
                        changed = True
                        continue
            else:
                u_mono = display_char_units(zh_t)
                if u_mono > mono_max_units and dur >= 0.28 and cjk_count(zh_t) > 0:
                    parts = split_zh_cues_word_safe(zh_t.rstrip("。"), protected_terms, max_units=mono_max_units - 0.4)
                    if len(parts) >= 2:
                        weights = [max(1.0, display_char_units(p)) for p in parts]
                        w_sum = sum(weights)
                        acc = 0.0
                        for idx_p, (p_str, w_p) in enumerate(zip(parts, weights)):
                            cs = round(t0 + dur * (acc / w_sum), 3)
                            acc += w_p
                            ce = round(t1, 3) if idx_p == len(parts) - 1 else round(max(cs + 0.10, t0 + dur * (acc / w_sum)), 3)
                            nxt_list.append({**c, "start": cs, "end": ce, "text": p_str})
                        changed = True
                        continue
            nxt_list.append(c)
        out = nxt_list
        if not changed:
            break
    return out


_LATIN_WEAK_BREAK_TAIL_WORDS: frozenset[str] = frozenset({
    "the", "a", "an", "of", "to", "in", "on", "at", "by", "for", "with", "from", "into",
    "its", "his", "her", "their", "our", "your", "my", "this", "that", "these", "those",
    "no", "not", "dr.", "st.", "mr.", "ms.", "no.", "c.", "ca.", "vs.", "vs",
    "le", "la", "les", "un", "une", "de", "du", "des", "au", "aux", "et", "ou",
    "der", "die", "das", "ein", "eine", "und", "im", "in", "von", "zu", "mit",
    "el", "los", "las", "del", "al", "en", "con", "por", "para",
})
_LATIN_CLAUSE_HEAD_WORDS: frozenset[str] = frozenset({
    "and", "but", "while", "where", "which", "that", "yet", "so", "for", "or", "as",
    "when", "until", "before", "after", "because", "although", "though", "whereas",
    "from", "into", "with", "by", "to", "across", "through", "under", "over", "between",
    "creating", "giving", "turning", "making", "leaving", "proving", "alerting", "allowing",
    "revealing", "forcing", "transforming", "carrying", "linking",
})


def split_latin_verbatim_chunks(
    spoken_latin: str,
    target_weights: list[float] | None = None,
    *,
    max_units: float = 51.5,
) -> list[str]:
    """Partition `spoken_latin` into `K = len(target_weights)` 100% verbatim word-boundary chunks via DP."""
    clean = re.sub(r"\s+", " ", strip_annotations(spoken_latin or "").strip())
    if not clean:
        return []
    words_raw = clean.split(" ")
    words: list[str] = []
    for wr in words_raw:
        if "—" in wr and len(wr) > 3 and not wr.startswith("—") and not wr.endswith("—"):
            sub_p = wr.split("—")
            for si, sp in enumerate(sub_p):
                if si < len(sub_p) - 1:
                    words.append(sp + "—")
                elif sp:
                    words.append(sp)
        else:
            words.append(wr)

    n = len(words)
    tot_u = display_char_units(" ".join(words))
    if not target_weights:
        k = max(1, int((tot_u + max_units - 2.0) // max(12.0, max_units - 2.5)))
        weights = [1.0] * k
    else:
        weights = [max(1.0, float(w)) for w in target_weights]
        k = len(weights)

    k = max(1, min(k, n))
    if k == 1:
        return [" ".join(words)]

    w_sum = sum(weights)
    prefix_u = [0.0] * (n + 1)
    for i, w in enumerate(words):
        prefix_u[i + 1] = prefix_u[i] + display_char_units(w) + (0.55 if i > 0 else 0.0)
    total_pref = max(1.0, prefix_u[n])

    def _slice_units(i: int, j: int) -> float:
        return display_char_units(" ".join(words[i:j]))

    def _break_bonus(cut_idx: int) -> float:
        if cut_idx <= 0 or cut_idx >= n:
            return 0.0
        prev_w = words[cut_idx - 1]
        next_w = words[cut_idx]
        prev_low = prev_w.lower().strip("(\"'[")
        next_low = next_w.lower().strip("(\"'[")
        bonus = 0.0
        if prev_w.endswith((".", "!", "?", ";", ":", "—", '."', '!"', '?"')):
            bonus += 34.0
        elif prev_w.endswith((",", "--", ',"', "),")):
            bonus += 24.0
        elif next_low in _LATIN_CLAUSE_HEAD_WORDS:
            bonus += 14.0
        if prev_low in _LATIN_WEAK_BREAK_TAIL_WORDS:
            bonus -= 85.0
        return bonus

    neg_inf = -1e12
    dp = [[neg_inf] * (n + 1) for _ in range(k + 1)]
    parent = [[0] * (n + 1) for _ in range(k + 1)]
    dp[0][0] = 0.0

    cum_w = 0.0
    for c in range(1, k + 1):
        cum_w += weights[c - 1]
        target_cum_u = total_pref * (cum_w / w_sum)
        target_seg_u = total_pref * (weights[c - 1] / w_sum)
        i_min = c
        i_max = n - (k - c)
        for i in range(i_min, i_max + 1):
            b_bonus = _break_bonus(i) if c < k else 0.0
            pos_pen = -0.95 * abs(prefix_u[i] - target_cum_u) if c < k else 0.0
            best_sc = neg_inf
            best_p = c - 1
            for p in range(c - 1, i):
                if dp[c - 1][p] <= neg_inf * 0.5:
                    continue
                seg_u = _slice_units(p, i)
                over = max(0.0, seg_u - max_units)
                over_pen = (-130.0 - 4.5 * (over ** 2)) if over > 0.0 else 0.0
                short_pen = -35.0 if (i - p == 1 and seg_u < 5.0 and n >= k * 2) else 0.0
                len_pen = -0.45 * abs(seg_u - target_seg_u)
                sc = dp[c - 1][p] + b_bonus + pos_pen + over_pen + short_pen + len_pen
                if sc > best_sc:
                    best_sc = sc
                    best_p = p
            dp[c][i] = best_sc
            parent[c][i] = best_p

    cuts = [n]
    cur = n
    for c in range(k, 0, -1):
        cur = parent[c][cur]
        cuts.append(cur)
    cuts.reverse()
    return [" ".join(words[cuts[idx] : cuts[idx + 1]]) for idx in range(k)]


def build_verbatim_bilingual_cues(
    spoken_latin: str,
    existing_cues: list[dict[str, Any]] | None = None,
    protected_terms: list[str] | None = None,
    *,
    caption_text: str = "",
    old_subtext: str = "",
    bi_primary_max_units: float = 35.0,
    bi_secondary_max_units: float = 51.5,
    preserve_trailing_citation: bool = True,
) -> list[dict[str, Any]]:
    """Construct 100% verbatim two-tier bilingual cue dicts (`[{"text": zh, "subtext": latin}, ...]`) within Std 2.5 widths."""
    plain_sp = re.sub(r"\s+", " ", strip_annotations(spoken_latin or "").strip())
    raw_items: list[dict[str, Any]] = []
    if isinstance(existing_cues, list) and existing_cues:
        raw_items = [dict(x) for x in existing_cues if isinstance(x, dict) and str(x.get("text") or "").strip()]
    elif caption_text.strip():
        raw_items = [{"text": caption_text.strip(), "subtext": old_subtext.strip()}]

    if not raw_items:
        chunks = split_latin_verbatim_chunks(plain_sp, None, max_units=bi_secondary_max_units)
        return [{"text": "", "subtext": ch} for ch in chunks]

    trailing_cit = ""
    if preserve_trailing_citation and "(" not in plain_sp:
        last_old_sub = str(raw_items[-1].get("subtext") or old_subtext or "").strip()
        m_cit = re.search(r"(\s*\([^()\n]{2,42}\))\s*$", last_old_sub)
        if m_cit:
            trailing_cit = m_cit.group(1)

    zh_lines: list[str] = []
    weights: list[float] = []
    for it in raw_items:
        raw_z = str(it.get("text") or "").strip()
        healed_z = heal_zh_spoken_text(raw_z, protected_terms, max_cjk=34) if cjk_count(raw_z) > 0 else raw_z
        zh_lines.append(healed_z)
        w_hint = str(it.get("weight_en") or "").strip()
        weights.append(
            max(4.0, float(len(w_hint)) if w_hint else max(6.0, display_char_units(healed_z) * 1.85))
        )

    en_slices = split_latin_verbatim_chunks(plain_sp, weights, max_units=bi_secondary_max_units)
    while len(zh_lines) > len(en_slices) and len(zh_lines) >= 2:
        merged_tail = f"{zh_lines[-2]}，{zh_lines[-1]}"
        zh_lines = [*zh_lines[:-2], merged_tail]

    if trailing_cit and en_slices:
        if display_char_units(en_slices[-1] + trailing_cit) <= bi_secondary_max_units:
            en_slices[-1] = en_slices[-1] + trailing_cit

    fake_timed = [
        {
            "start": float(i * 4.0),
            "end": float((i + 1) * 4.0),
            "text": zl,
            "subtext": el,
        }
        for i, (zl, el) in enumerate(zip(zh_lines, en_slices))
    ]
    normed = normalize_timed_cues_within_limits(
        fake_timed,
        protected_terms,
        bi_primary_max_units=bi_primary_max_units,
        bi_secondary_max_units=bi_secondary_max_units,
    )
    return [{"text": str(it["text"]).strip(), "subtext": str(it.get("subtext") or "").strip()} for it in normed]


def is_alphabetic_subtext_verbatim(spoken_text: str, subtexts: list[str] | str, *, lang: str = "") -> bool:
    """Check word-for-word verbatim match for Latin/Cyrillic/Greek segments (unless romanized with `·`)."""
    plain_sp = strip_annotations(spoken_text or "").strip()
    if not plain_sp or cjk_count(plain_sp) > 0:
        return True
    if not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", plain_sp):
        return is_latin_subtext_verbatim(spoken_text, subtexts)
    joined = (
        " ".join(str(x).strip() for x in subtexts if str(x).strip())
        if isinstance(subtexts, list)
        else str(subtexts or "").strip()
    )
    if not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", joined):
        return True

    def _fold_alpha(s: str, strip_cit: bool = False) -> str:
        t = strip_annotations(s or "").strip()
        if strip_cit:
            t = re.sub(r"\s*\([^()\n]{1,50}\)\s*[.!?…]*$", "", t)
        return "".join(ch for ch in unicodedata.normalize("NFKC", t.lower()) if ch.isalnum())

    f_sp = _fold_alpha(plain_sp)
    if not f_sp:
        return True
    if f_sp == _fold_alpha(joined):
        return True
    if "(" not in plain_sp and f_sp == _fold_alpha(joined, strip_cit=True):
        return True
    return False


def _polish_bilingual_segment_captions(
    seg: dict[str, Any],
    protected_terms: list[str] | None = None,
    *,
    spoken_text: str | None = None,
    lang: str = "",
    doc_default_lang: str = "zh",
    enforce_verbatim: bool = True,
    bi_primary_max_units: float = 35.0,
    bi_secondary_max_units: float = 51.5,
) -> bool:
    """Enforce 100% verbatim Latin/Cyrillic/Greek `subtext`, strip clunky `"xxx语："` prefixes, heal orphan cues, restore diacritics, and populate `lang_badge`."""
    changed = False
    allow_non_verb = bool(seg.get("allow_non_verbatim_cues"))
    eff_spoken = strip_annotations(str(spoken_text if spoken_text is not None else (seg.get("text") or ""))).strip()
    s_lang_base = (lang or str(seg.get("lang") or "")).strip().lower()
    has_cyr_grk = bool(re.search(r"[\u0370-\u03ff\u0400-\u04ff]", eff_spoken))
    is_pure_latin_spoken = (
        bool(eff_spoken)
        and cjk_count(eff_spoken) == 0
        and not _NON_LATIN_FOREIGN_SCRIPT_RE.search(eff_spoken)
        and not has_cyr_grk
        and bool(re.search(r"[A-Za-z]", eff_spoken))
    )
    check_foreign_verb = (
        enforce_verbatim
        and not allow_non_verb
        and bool(eff_spoken)
        and cjk_count(eff_spoken) == 0
        and (
            (
                (s_lang_base in LATIN_VERBATIM_LANGS or not _NON_LATIN_FOREIGN_SCRIPT_RE.search(eff_spoken))
                and bool(re.search(r"[A-Za-z]", eff_spoken))
            )
            or has_cyr_grk
        )
    )

    badge_val = resolve_language_badge(s_lang_base, doc_default_lang)
    if badge_val:
        if seg.get("lang_badge") != badge_val:
            seg["lang_badge"] = badge_val
            changed = True
    elif "lang_badge" in seg:
        seg.pop("lang_badge", None)
        changed = True

    def _sub_is_verbatim(cands: list[str] | str) -> bool:
        if has_cyr_grk:
            return is_alphabetic_subtext_verbatim(eff_spoken, cands, lang=s_lang_base)
        return is_latin_subtext_verbatim(eff_spoken, cands)

    # Always sanitize `caption_text` (and restore authentic diacritics on `subtext` when Latin verbatim) even if `bilingual_cues` coexists
    if isinstance(seg.get("caption_text"), str) and seg["caption_text"].strip():
        clean_cap = strip_inline_language_prefix(str(seg["caption_text"]), unwrap_outer_quotes=True)
        if clean_cap and clean_cap != seg["caption_text"]:
            seg["caption_text"] = clean_cap
            changed = True
    if is_pure_latin_spoken and isinstance(seg.get("subtext"), str) and seg["subtext"].strip():
        norm_spoken = re.sub(r"\s+", " ", eff_spoken)
        if "(" not in seg["subtext"] and _sub_is_verbatim(seg["subtext"]) and seg["subtext"].strip() != norm_spoken:
            seg["subtext"] = norm_spoken
            changed = True

    bi_key = (
        "bilingual_cues"
        if isinstance(seg.get("bilingual_cues"), list) and seg["bilingual_cues"]
        else ("cues_spec" if isinstance(seg.get("cues_spec"), list) and seg["cues_spec"] else None)
    )

    if bi_key is not None:
        orig_list = seg[bi_key]
        cur_list = [dict(bc) for bc in orig_list if isinstance(bc, dict)]

        # 1. Heal orphan 1-word language-name Cue 1 (`[{"text": "葡萄牙语", ...}, {"text": "“船长……”", ...}]`)
        if (
            len(cur_list) >= 2
            and str(cur_list[0].get("text") or "").strip().rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET
        ):
            rem_zh = "，".join(
                strip_inline_language_prefix(str(bc.get("text") or ""), unwrap_outer_quotes=True).rstrip("。")
                for bc in cur_list[1:]
                if str(bc.get("text") or "").strip()
            ).strip()
            joined_sub = re.sub(
                r"\s+",
                " ",
                " ".join(str(bc.get("subtext") or "").strip() for bc in cur_list if str(bc.get("subtext") or "").strip()),
            ).strip()
            if is_pure_latin_spoken and (check_foreign_verb or _sub_is_verbatim(joined_sub)):
                cur_list = build_verbatim_bilingual_cues(
                    eff_spoken,
                    None,
                    protected_terms,
                    caption_text=rem_zh,
                    old_subtext=joined_sub,
                    bi_primary_max_units=bi_primary_max_units,
                    bi_secondary_max_units=bi_secondary_max_units,
                )
            else:
                normed_orphan = normalize_timed_cues_within_limits(
                    [{"start": 0.0, "end": 8.0, "text": rem_zh, "subtext": joined_sub}],
                    protected_terms,
                    bi_primary_max_units=bi_primary_max_units,
                    bi_secondary_max_units=bi_secondary_max_units,
                )
                cur_list = [
                    {"text": str(it["text"]).strip(), "subtext": str(it.get("subtext") or "").strip()}
                    for it in normed_orphan
                ]
            changed = True

        # 2. Strip any leading `"xxx语："` prefix and full-sentence outer quotes on each cue's Chinese line
        for bc in cur_list:
            raw_t = str(bc.get("text") or "").strip()
            clean_t = strip_inline_language_prefix(raw_t, unwrap_outer_quotes=True)
            if clean_t != raw_t:
                bc["text"] = clean_t
                changed = True

        # 2b. Unwrap full-sentence outer quotes split across the first and last cue (`"“前半句"` + `"后半句。”"`)
        if len(cur_list) >= 2:
            t_first = str(cur_list[0].get("text") or "").strip()
            t_last = str(cur_list[-1].get("text") or "").strip()
            mid_no_quotes = all(
                "“" not in str(m.get("text") or "") and "”" not in str(m.get("text") or "")
                for m in cur_list[1:-1]
            )
            if (
                mid_no_quotes
                and t_first.startswith("“")
                and "”" not in t_first
                and t_last.endswith("”")
                and "“" not in t_last
            ):
                cur_list[0]["text"] = t_first[1:].lstrip()
                cur_list[-1]["text"] = t_last[:-1].rstrip().rstrip("。")
                changed = True

        # 3. Enforce verbatim foreign subtext AND restore authentic Latin diacritics (`capitão`, `¿Cómo está?`)
        cur_subs = [str(bc.get("subtext") or "").strip() for bc in cur_list]
        norm_spoken = re.sub(r"\s+", " ", eff_spoken)
        joined_cur_no_cit = re.sub(r"\s*\([^()\n]{2,42}\)\s*$", "", " ".join(s for s in cur_subs if s)) if "(" not in norm_spoken else " ".join(s for s in cur_subs if s)
        needs_diacritic_restore = (
            is_pure_latin_spoken
            and _sub_is_verbatim(cur_subs)
            and (joined_cur_no_cit != norm_spoken)
        )
        if (check_foreign_verb and not _sub_is_verbatim(cur_subs)) or needs_diacritic_restore:
            rebuilt_bcs = build_verbatim_bilingual_cues(
                eff_spoken,
                cur_list,
                protected_terms,
                bi_primary_max_units=bi_primary_max_units,
                bi_secondary_max_units=bi_secondary_max_units,
            )
            if rebuilt_bcs != orig_list:
                seg[bi_key] = rebuilt_bcs
                return True

        fake_timed: list[dict[str, Any]] = []
        for i, bc in enumerate(cur_list):
            raw_zh = str(bc.get("text") or "").strip()
            healed_zh = heal_zh_spoken_text(raw_zh, protected_terms, max_cjk=34) if cjk_count(raw_zh) > 0 else raw_zh
            if healed_zh != raw_zh:
                changed = True
            fake_timed.append(
                {
                    **bc,
                    "start": float(i * 4.0),
                    "end": float((i + 1) * 4.0),
                    "text": healed_zh,
                    "subtext": str(bc.get("subtext") or "").strip(),
                }
            )
        normed = normalize_timed_cues_within_limits(
            fake_timed,
            protected_terms,
            bi_primary_max_units=bi_primary_max_units,
            bi_secondary_max_units=bi_secondary_max_units,
        )
        cleaned_bcs = [{k: v for k, v in item.items() if k not in ("start", "end")} for item in normed]
        if cleaned_bcs != orig_list:
            seg[bi_key] = cleaned_bcs
            changed = True
        return changed

    if seg.get("caption_text") and seg.get("subtext"):
        raw_zh = strip_inline_language_prefix(str(seg["caption_text"]), unwrap_outer_quotes=True)
        raw_sub = str(seg["subtext"]).strip()
        healed_zh = heal_zh_spoken_text(raw_zh, protected_terms, max_cjk=34) if cjk_count(raw_zh) > 0 else raw_zh
        if healed_zh != seg["caption_text"]:
            seg["caption_text"] = healed_zh
            changed = True
        norm_spoken = re.sub(r"\s+", " ", eff_spoken)
        raw_sub_no_cit = re.sub(r"\s*\([^()\n]{2,42}\)\s*$", "", raw_sub) if "(" not in norm_spoken else raw_sub
        needs_diacritic_single = (
            is_pure_latin_spoken
            and _sub_is_verbatim(raw_sub)
            and (raw_sub_no_cit != norm_spoken)
        )
        if (check_foreign_verb and not _sub_is_verbatim(raw_sub)) or needs_diacritic_single:
            rebuilt_bcs = build_verbatim_bilingual_cues(
                eff_spoken,
                None,
                protected_terms,
                caption_text=healed_zh,
                old_subtext=raw_sub,
                bi_primary_max_units=bi_primary_max_units,
                bi_secondary_max_units=bi_secondary_max_units,
            )
            if len(rebuilt_bcs) == 1:
                seg["caption_text"] = rebuilt_bcs[0]["text"]
                seg["subtext"] = rebuilt_bcs[0]["subtext"]
            else:
                seg["bilingual_cues"] = rebuilt_bcs
            return True
        if display_char_units(healed_zh) > bi_primary_max_units or display_char_units(raw_sub) > bi_secondary_max_units:
            normed = normalize_timed_cues_within_limits(
                [{"start": 0.0, "end": 8.0, "text": healed_zh, "subtext": raw_sub}],
                protected_terms,
                bi_primary_max_units=bi_primary_max_units,
                bi_secondary_max_units=bi_secondary_max_units,
            )
            if len(normed) >= 2:
                seg["bilingual_cues"] = [{"text": it["text"], "subtext": it["subtext"]} for it in normed]
                changed = True
    return changed


def polish_narration_doc(
    doc: dict[str, Any],
    protected_terms: list[str] | None = None,
    *,
    auto_polyphones: bool = True,
    auto_typos: bool = True,
    enforce_verbatim: bool = True,
    preserve_spoken_text: bool = False,
) -> tuple[dict[str, Any], dict[str, int]]:
    """First-draft enhancer: heal typos, mid-word/clitic commas, cross-cue splits, verbatim subtitles, and Tier-1 `<词|PINYIN>`."""
    out = copy.deepcopy(doc)
    default_lang = str(out.get("language") or "zh").strip().lower()
    is_default_yue = default_lang in ("yue", "zh-yue", "cantonese")
    doc_allow_non_verb = bool(out.get("allow_non_verbatim_cues"))
    if preserve_spoken_text:
        auto_polyphones = False
        auto_typos = False
    stats = {
        "healed_text_units": 0,
        "healed_cue_lists": 0,
        "polyphones_stripped": 0,
        "polyphones_injected": 0,
        "typos_fixed": 0,
        "stutters_fixed": 0,
    }

    if auto_typos:
        for top_f in ("title", "title_zh"):
            if isinstance(out.get(top_f), str) and out[top_f]:
                fixed_t, n_tf = heal_common_typos(out[top_f])
                if n_tf:
                    out[top_f] = fixed_t
                    stats["typos_fixed"] += n_tf

    for beat in out.get("beats") or []:
        beat_allow_non_verb = doc_allow_non_verb or bool(beat.get("allow_non_verbatim_cues"))
        if auto_typos:
            for bf in ("title", "goal", "caption_text"):
                if isinstance(beat.get(bf), str) and beat[bf]:
                    fixed_b, n_bf = heal_common_typos(beat[bf])
                    if n_bf:
                        beat[bf] = fixed_b
                        stats["typos_fixed"] += n_bf

        segs = beat.get("segments")
        if isinstance(segs, list) and segs:
            for seg in segs:
                s_lang = str(seg.get("lang") or beat.get("lang") or default_lang).strip().lower()
                s_is_yue = s_lang in ("yue", "zh-yue", "cantonese") or (is_default_yue and s_lang == default_lang)
                seg_allow_non_verb = beat_allow_non_verb or bool(seg.get("allow_non_verbatim_cues")) or s_is_yue
                s_orig = str(seg.get("text") or "").strip()
                s_raw = s_orig
                s_tts = str(seg.get("tts_text", s_raw)).strip()
                if auto_typos:
                    s_raw, n_sr = heal_common_typos(s_raw)
                    s_tts, _ = heal_common_typos(s_tts)
                    stats["typos_fixed"] += n_sr
                    if isinstance(seg.get("caption_text"), str) and seg["caption_text"]:
                        seg["caption_text"], n_sc = heal_common_typos(seg["caption_text"])
                        stats["typos_fixed"] += n_sc
                    if isinstance(seg.get("bilingual_cues"), list):
                        for bc_it in seg["bilingual_cues"]:
                            if isinstance(bc_it, dict) and isinstance(bc_it.get("text"), str) and bc_it["text"]:
                                bc_it["text"], n_bct = heal_common_typos(bc_it["text"])
                                stats["typos_fixed"] += n_bct
                if _is_chinese_or_yue_unit(s_lang, s_raw, has_explicit_unit_lang=bool(seg.get("lang"))):
                    if preserve_spoken_text:
                        healed_text = s_orig
                    else:
                        if auto_typos:
                            s_raw, n_sst = heal_duplicate_word_stutters(s_raw)
                            s_tts, _ = heal_duplicate_word_stutters(s_tts)
                            stats["stutters_fixed"] += n_sst
                        healed_text = heal_zh_spoken_text(s_raw, protected_terms, insert_commas=False)
                        if healed_text != s_orig:
                            stats["healed_text_units"] += 1
                        new_tts = _reconcile_tts_with_healed_text(s_raw, s_tts, healed_text)
                        if auto_polyphones and not s_is_yue:
                            new_tts, n_strip = strip_boundary_corrupted_polyphone_annotations(new_tts)
                            stats["polyphones_stripped"] += n_strip
                            new_tts, n_inj = annotate_unambiguous_polyphones(new_tts)
                            stats["polyphones_injected"] += n_inj
                        seg["text"] = healed_text
                        seg["tts_text"] = new_tts
                    if isinstance(seg.get("cues"), list) and seg["cues"]:
                        old_cues = [str(x) for x in seg["cues"]]
                        cue_in = [heal_common_typos(c)[0] if auto_typos else c for c in old_cues]
                        new_cues = heal_zh_cues_list(
                            cue_in,
                            protected_terms,
                            source_text=healed_text,
                            min_cues=min(2, len(old_cues)),
                            enforce_verbatim=enforce_verbatim and not seg_allow_non_verb,
                        )
                        if new_cues != old_cues:
                            seg["cues"] = new_cues
                            stats["healed_cue_lists"] += 1
                    elif (
                        enforce_verbatim
                        and not seg_allow_non_verb
                        and isinstance(seg.get("caption_text"), str)
                        and seg["caption_text"].strip()
                        and not seg.get("subtext")
                        and not is_zh_cues_verbatim(healed_text, seg["caption_text"])
                    ):
                        rebuilt_zh_cues = heal_zh_cues_list(
                            [seg["caption_text"]],
                            protected_terms,
                            source_text=healed_text,
                            min_cues=1,
                            enforce_verbatim=True,
                        )
                        seg["cues"] = rebuilt_zh_cues
                        seg["caption_text"] = "，".join(rebuilt_zh_cues)
                        stats["healed_cue_lists"] += 1
                else:
                    if _polish_bilingual_segment_captions(
                        seg,
                        protected_terms,
                        spoken_text=s_raw,
                        lang=s_lang,
                        doc_default_lang=default_lang,
                        enforce_verbatim=enforce_verbatim and not seg_allow_non_verb,
                    ):
                        stats["healed_cue_lists"] += 1
            if not preserve_spoken_text:
                beat["text"] = " ".join(str(s.get("text", "")).strip() for s in segs if str(s.get("text", "")).strip())
                beat["tts_text"] = " ".join(
                    str(s.get("tts_text", s.get("text", ""))).strip()
                    for s in segs
                    if str(s.get("text", "")).strip()
                )
            continue

        b_lang = str(beat.get("lang") or default_lang).strip().lower()
        b_is_yue = b_lang in ("yue", "zh-yue", "cantonese") or (is_default_yue and b_lang == default_lang)
        b_allow_non_verb = beat_allow_non_verb or b_is_yue
        b_orig = str(beat.get("text") or "").strip()
        b_raw = b_orig
        b_tts = str(beat.get("tts_text", b_raw)).strip()
        if auto_typos:
            b_raw, n_br = heal_common_typos(b_raw)
            b_tts, _ = heal_common_typos(b_tts)
            stats["typos_fixed"] += n_br
            for spec_key in ("cues_spec", "bilingual_cues"):
                if isinstance(beat.get(spec_key), list):
                    for cs_it in beat[spec_key]:
                        if isinstance(cs_it, dict) and isinstance(cs_it.get("text"), str) and cs_it["text"]:
                            cs_it["text"], n_cst = heal_common_typos(cs_it["text"])
                            stats["typos_fixed"] += n_cst
        if _is_chinese_or_yue_unit(b_lang, b_raw, has_explicit_unit_lang=bool(beat.get("lang") or out.get("language"))):
            if preserve_spoken_text:
                healed_text = b_orig
            else:
                if auto_typos:
                    b_raw, n_bst = heal_duplicate_word_stutters(b_raw)
                    b_tts, _ = heal_duplicate_word_stutters(b_tts)
                    stats["stutters_fixed"] += n_bst
                healed_text = heal_zh_spoken_text(b_raw, protected_terms, insert_commas=False)
                if healed_text != b_orig:
                    stats["healed_text_units"] += 1
                new_tts = _reconcile_tts_with_healed_text(b_raw, b_tts, healed_text)
                if auto_polyphones and not b_is_yue:
                    new_tts, n_strip = strip_boundary_corrupted_polyphone_annotations(new_tts)
                    stats["polyphones_stripped"] += n_strip
                    new_tts, n_inj = annotate_unambiguous_polyphones(new_tts)
                    stats["polyphones_injected"] += n_inj
                beat["text"] = healed_text
                beat["tts_text"] = new_tts
            if isinstance(beat.get("cues"), list) and beat["cues"]:
                old_cues = [str(x) for x in beat["cues"]]
                cue_in = [heal_common_typos(c)[0] if auto_typos else c for c in old_cues]
                new_cues = heal_zh_cues_list(
                    cue_in,
                    protected_terms,
                    source_text=healed_text,
                    min_cues=min(2, len(old_cues)),
                    enforce_verbatim=enforce_verbatim and not b_allow_non_verb,
                )
                if new_cues != old_cues:
                    beat["cues"] = new_cues
                    stats["healed_cue_lists"] += 1
            elif (
                enforce_verbatim
                and not b_allow_non_verb
                and isinstance(beat.get("caption_text"), str)
                and beat["caption_text"].strip()
                and not beat.get("subtext")
                and not is_zh_cues_verbatim(healed_text, beat["caption_text"])
            ):
                rebuilt_b_cues = heal_zh_cues_list(
                    [beat["caption_text"]],
                    protected_terms,
                    source_text=healed_text,
                    min_cues=1,
                    enforce_verbatim=True,
                )
                beat["cues"] = rebuilt_b_cues
                beat["caption_text"] = "，".join(rebuilt_b_cues)
                stats["healed_cue_lists"] += 1
        else:
            for spec_key in ("cues_spec", "bilingual_cues"):
                if isinstance(beat.get(spec_key), list) and beat[spec_key]:
                    temp_seg = {"text": b_raw, "lang": b_lang, "bilingual_cues": copy.deepcopy(beat[spec_key])}
                    if b_allow_non_verb:
                        temp_seg["allow_non_verbatim_cues"] = True
                    if _polish_bilingual_segment_captions(
                        temp_seg,
                        protected_terms,
                        spoken_text=b_raw,
                        lang=b_lang,
                        doc_default_lang=default_lang,
                        enforce_verbatim=enforce_verbatim and not b_allow_non_verb,
                    ):
                        beat[spec_key] = temp_seg["bilingual_cues"]
                        if temp_seg.get("lang_badge"):
                            beat["lang_badge"] = temp_seg["lang_badge"]
                        stats["healed_cue_lists"] += 1

    return out, stats


def format_bilingual_srt(cues: list[dict[str, Any]]) -> str:
    """Format timed cue dicts (`start`, `end`, `text`, optional `subtext`) into canonical UTF-8 SRT."""
    def _ts(sec: float) -> str:
        ms_total = max(0, int(round(float(sec) * 1000.0)))
        h, rem = divmod(ms_total, 3_600_000)
        m, rem = divmod(rem, 60_000)
        s, ms = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    blocks: list[str] = []
    prev_end = 0.0
    for idx, c in enumerate(cues, 1):
        st = max(prev_end, float(c.get("start", 0.0)))
        en = max(st + 0.08, float(c.get("end", st + 1.0)))
        prev_end = en
        top = str(c.get("text") or "").strip()
        sub = str(c.get("subtext") or "").strip()
        body = f"{top}\n{sub}" if (top and sub) else (top or sub or "·")
        blocks.append(f"{idx}\n{_ts(st)} --> {_ts(en)}\n{body}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def _parse_srt_blocks_for_audit(srt_text: str) -> list[dict[str, str]]:
    if HAS_PYSUBS2 and _pysubs2 is not None and (srt_text or "").strip():
        try:
            subs = _pysubs2.SSAFile.from_string(srt_text, format_="srt")
            parsed_out: list[dict[str, str]] = []
            for ev in subs:
                lines = [ln.strip() for ln in ev.plaintext.splitlines() if ln.strip()]
                if not lines:
                    continue
                if len(lines) >= 2:
                    parsed_out.append({"text": lines[0], "subtext": " ".join(lines[1:])})
                else:
                    parsed_out.append({"text": lines[0], "subtext": ""})
            if parsed_out:
                return parsed_out
        except Exception:
            pass
    out: list[dict[str, str]] = []
    for blk in re.split(r"\r?\n\s*\r?\n", (srt_text or "").strip()):
        lines = [ln.strip() for ln in blk.strip().splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        ts_idx = 1 if "-->" in lines[1] else (0 if "-->" in lines[0] else -1)
        if ts_idx < 0 or ts_idx + 1 >= len(lines):
            continue
        payload = lines[ts_idx + 1 :]
        if len(payload) >= 2:
            out.append({"text": payload[0], "subtext": " ".join(payload[1:])})
        else:
            out.append({"text": " ".join(payload), "subtext": ""})
    return out


def audit_timed_cues_and_srt_verbatim(
    nar_doc: dict[str, Any],
    *,
    cues: list[dict[str, Any]] | None = None,
    srt_text: str | None = None,
) -> list[dict[str, Any]]:
    """Fail-closed verbatim audit comparing compiled `score.json['cues']` and `subtitles.srt` against `narration.json` spoken `text`."""
    if not isinstance(nar_doc, dict) or not isinstance(nar_doc.get("beats"), list) or not nar_doc["beats"]:
        return []
    if bool(nar_doc.get("allow_non_verbatim_cues")):
        return []
    default_lang = str(nar_doc.get("language") or "zh").strip().lower()
    if default_lang in ("yue", "zh-yue", "cantonese"):
        return []

    zh_spoken_parts: list[str] = []
    alpha_foreign_parts: list[tuple[str, str, str]] = []

    for b_idx, beat in enumerate(nar_doc.get("beats") or []):
        if not isinstance(beat, dict) or bool(beat.get("allow_non_verbatim_cues")):
            continue
        bid = str(beat.get("id") or f"B{b_idx + 1:02d}")
        segs = beat.get("segments")
        if isinstance(segs, list) and segs:
            for s_idx, seg in enumerate(segs):
                if not isinstance(seg, dict) or bool(seg.get("allow_non_verbatim_cues")):
                    continue
                sid = f"{bid}.{seg.get('id') or f's{s_idx + 1}'}"
                slang = str(seg.get("lang") or beat.get("lang") or default_lang).strip().lower()
                if slang in ("yue", "zh-yue", "cantonese"):
                    continue
                stxt = strip_annotations(str(seg.get("text") or "")).strip()
                if not stxt:
                    continue
                if _is_chinese_or_yue_unit(slang, stxt, has_explicit_unit_lang=bool(seg.get("lang"))):
                    zh_spoken_parts.append(stxt)
                else:
                    has_cyr_grk = bool(re.search(r"[\u0370-\u03ff\u0400-\u04ff]", stxt))
                    has_lat = (slang in LATIN_VERBATIM_LANGS or not _NON_LATIN_FOREIGN_SCRIPT_RE.search(stxt)) and bool(
                        re.search(r"[A-Za-z]", stxt)
                    )
                    if has_lat or has_cyr_grk:
                        alpha_foreign_parts.append((sid, slang, stxt))
        else:
            blang = str(beat.get("lang") or default_lang).strip().lower()
            if blang in ("yue", "zh-yue", "cantonese"):
                continue
            btxt = strip_annotations(str(beat.get("text") or "")).strip()
            if not btxt:
                continue
            if _is_chinese_or_yue_unit(blang, btxt, has_explicit_unit_lang=bool(beat.get("lang") or nar_doc.get("language"))):
                zh_spoken_parts.append(btxt)
            else:
                has_cyr_grk = bool(re.search(r"[\u0370-\u03ff\u0400-\u04ff]", btxt))
                has_lat = (blang in LATIN_VERBATIM_LANGS or not _NON_LATIN_FOREIGN_SCRIPT_RE.search(btxt)) and bool(
                    re.search(r"[A-Za-z]", btxt)
                )
                if has_lat or has_cyr_grk:
                    alpha_foreign_parts.append((bid, blang, btxt))

    def _check_surface(surface_label: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            return []
        errs: list[dict[str, Any]] = []
        mono_zh_lines: list[str] = []
        bi_sub_lines: list[str] = []
        mono_foreign_lines: list[str] = []
        all_mono_lines: list[str] = []
        ordered_spoken_lines: list[str] = []
        for it in items:
            t_main = str(it.get("text") or "").strip()
            t_sub = str(it.get("subtext") or "").strip()
            if t_sub:
                bi_sub_lines.append(t_sub)
                ordered_spoken_lines.append(t_sub)
            elif t_main:
                all_mono_lines.append(t_main)
                ordered_spoken_lines.append(t_main)
                if cjk_count(t_main) > 0:
                    mono_zh_lines.append(t_main)
                else:
                    mono_foreign_lines.append(t_main)

        if zh_spoken_parts:
            full_zh_spoken = "".join(zh_spoken_parts)
            verbatim_ok = (
                is_zh_cues_verbatim(full_zh_spoken, mono_zh_lines)
                or is_zh_cues_verbatim(full_zh_spoken, all_mono_lines)
                or (
                    not alpha_foreign_parts
                    and bool(bi_sub_lines)
                    and is_zh_cues_verbatim(full_zh_spoken, ordered_spoken_lines)
                )
            )
            if not verbatim_ok:
                errs.append({
                    "surface": surface_label,
                    "code": "compiled_zh_cues_not_verbatim",
                    "snippet": "".join(mono_zh_lines)[:80],
                    "matched": "non_verbatim_zh_cues",
                    "message": f"[{surface_label}] 编译后的中文字幕与 narration.json 配音正文非 100% 逐字一致（禁止改写、浓缩或漏句）",
                })

        if alpha_foreign_parts:
            foreign_stream_lines = bi_sub_lines if bi_sub_lines else mono_foreign_lines
            joined_foreign_surface = " ".join(foreign_stream_lines)
            if not zh_spoken_parts and all(
                not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", sp) for _, _, sp in alpha_foreign_parts
            ):
                full_en_spoken = " ".join(sp for _, _, sp in alpha_foreign_parts)
                if not is_latin_subtext_verbatim(full_en_spoken, foreign_stream_lines):
                    errs.append({
                        "surface": surface_label,
                        "code": "compiled_foreign_subtext_not_verbatim",
                        "snippet": joined_foreign_surface[:90],
                        "matched": "non_verbatim_foreign_subtext",
                        "message": f"[{surface_label}] 编译后的外语字幕与 narration.json 外语配音正文非 100% 逐词一致（禁止缩写、省略或截断）",
                    })
            else:
                norm_lat_stream = fold_latin_tokens(joined_foreign_surface)
                norm_alpha_stream = "".join(
                    ch for ch in unicodedata.normalize("NFKC", joined_foreign_surface.lower()) if ch.isalnum()
                )
                for uid, ulang, uspoken in alpha_foreign_parts:
                    if re.search(r"[\u0370-\u03ff\u0400-\u04ff]", uspoken):
                        if not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", joined_foreign_surface):
                            continue
                        f_u = "".join(ch for ch in unicodedata.normalize("NFKC", uspoken.lower()) if ch.isalnum())
                        if f_u and f_u not in norm_alpha_stream:
                            errs.append({
                                "surface": surface_label,
                                "code": "compiled_foreign_subtext_not_verbatim",
                                "snippet": f"{uid}: {uspoken[:64]}",
                                "matched": uid,
                                "message": f"[{surface_label}] {uid} ({ulang}) 外语副字幕与配音正文非逐词一致",
                            })
                            break
                    else:
                        f_u = fold_latin_tokens(uspoken)
                        if f_u and f_u not in norm_lat_stream:
                            errs.append({
                                "surface": surface_label,
                                "code": "compiled_foreign_subtext_not_verbatim",
                                "snippet": f"{uid}: {uspoken[:64]}",
                                "matched": uid,
                                "message": f"[{surface_label}] {uid} ({ulang}) 外语副字幕与配音正文非逐词一致",
                            })
                            break
        return errs

    violations: list[dict[str, Any]] = []
    if cues is not None:
        violations.extend(_check_surface("score.json#cues", cues))
    if srt_text is not None and srt_text.strip():
        violations.extend(_check_surface("subtitles.srt", _parse_srt_blocks_for_audit(srt_text)))
    return violations


def has_code_switched_foreign_segments(nar_doc: dict[str, Any]) -> bool:
    """Return True iff `nar_doc` contains at least one code-switched foreign segment eligible for a `Micro-Badge v2`."""
    if not isinstance(nar_doc, dict):
        return False
    default_lang = str(nar_doc.get("language") or "zh").strip().lower() or "zh"
    for beat in nar_doc.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        segs = beat.get("segments")
        if isinstance(segs, list) and segs:
            for seg in segs:
                if isinstance(seg, dict):
                    sl = str(seg.get("lang") or beat.get("lang") or default_lang).strip().lower()
                    if resolve_language_badge(sl, default_lang):
                        return True
        else:
            bl = str(beat.get("lang") or default_lang).strip().lower()
            if resolve_language_badge(bl, default_lang):
                return True
    return False


def audit_subtitle_typography_v2(
    nar_doc: dict[str, Any],
    *,
    cues: list[dict[str, Any]] | None = None,
    srt_text: str | None = None,
    bundle_doc: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Audit `Std 2.6` (`subtitle_engine >= 2.6.0`) multilingual typography & Micro-Badge v2 compliance:
    1. Zero legacy inline `"xxx语："` prefixes on primary Chinese lines (`legacy_inline_language_prefix`);
    2. Zero orphan 1-word language-name Cue 1 splits (`orphan_language_name_cue`);
    3. Authentic native Latin diacritics preserved vs spoken `narration.json` (`stripped_native_diacritics`);
    4. Code-switched foreign cues carry `Cue.langBadge` (`missing_cue_lang_badge`) and sealed Vault bundles carry
       `subtitle_micro_badge_v2: true` / `subtitle_engine >= 2.6.0` (`missing_rendered_micro_badge_v2`).
    """
    if not isinstance(nar_doc, dict) or not isinstance(nar_doc.get("beats"), list) or not nar_doc["beats"]:
        return []
    default_lang = str(nar_doc.get("language") or "zh").strip().lower() or "zh"
    has_foreign_badge_seg = has_code_switched_foreign_segments(nar_doc)

    required_diacritic_tokens: list[tuple[str, str]] = []
    for b_idx, beat in enumerate(nar_doc.get("beats") or []):
        if not isinstance(beat, dict) or bool(beat.get("allow_non_verbatim_cues")):
            continue
        bid = str(beat.get("id") or f"B{b_idx + 1:02d}")
        units = beat.get("segments") if isinstance(beat.get("segments"), list) and beat["segments"] else [beat]
        for u_idx, unit in enumerate(units):
            if not isinstance(unit, dict) or bool(unit.get("allow_non_verbatim_cues")):
                continue
            ulang = str(unit.get("lang") or beat.get("lang") or default_lang).strip().lower()
            if not resolve_language_badge(ulang, default_lang):
                continue
            utxt = re.sub(r"\s+", " ", strip_annotations(str(unit.get("text") or "")).strip())
            if not utxt or cjk_count(utxt) > 0 or _NON_LATIN_FOREIGN_SCRIPT_RE.search(utxt):
                continue
            if re.search(r"[\u0370-\u03ff\u0400-\u04ff]", utxt) or not re.search(r"[A-Za-z]", utxt):
                continue
            uid = f"{bid}.s{u_idx + 1}"
            for tok in utxt.split(" "):
                tok_clean = tok.strip(".,!?;:\"'()[]")
                if any(ord(ch) > 127 and ch.isalpha() and not ("\u4e00" <= ch <= "\u9fff") for ch in tok_clean):
                    required_diacritic_tokens.append((uid, tok_clean))

    def _audit_items(surface_label: str, items: list[dict[str, Any]], *, check_cue_badge_field: bool) -> list[dict[str, Any]]:
        if not items:
            return []
        errs: list[dict[str, Any]] = []
        for idx_i, it in enumerate(items):
            t_main = str(it.get("text") or "").strip()
            if t_main and KNOWN_INLINE_LANG_PREFIX_RE.match(t_main):
                errs.append({
                    "surface": surface_label,
                    "code": "legacy_inline_language_prefix",
                    "snippet": t_main[:80],
                    "matched": f"cue_{idx_i + 1}",
                    "message": f"[{surface_label}] 残留旧版行内“xxx语：”前缀，需升级为 Micro-Badge v2 原语种微铭牌",
                })
                break
        for idx_i, it in enumerate(items):
            t_main = str(it.get("text") or "").strip()
            t_sub = str(it.get("subtext") or "").strip()
            if t_main and not t_sub and t_main.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET:
                errs.append({
                    "surface": surface_label,
                    "code": "orphan_language_name_cue",
                    "snippet": t_main,
                    "matched": f"cue_{idx_i + 1}",
                    "message": f"[{surface_label}] 存在孤立语种名称单字卡“{t_main}”，需合并并挂载 Micro-Badge v2",
                })
                break
        if required_diacritic_tokens:
            joined_surface = " ".join(
                f"{str(it.get('text') or '').strip()} {str(it.get('subtext') or '').strip()}" for it in items
            )
            for uid, dtok in required_diacritic_tokens:
                if dtok not in joined_surface:
                    errs.append({
                        "surface": surface_label,
                        "code": "stripped_native_diacritics",
                        "snippet": f"{uid}: {dtok}",
                        "matched": dtok,
                        "message": f"[{surface_label}] 外语原声变音符“{dtok}”在字幕中被退化剥离，需按原语种正字法还原",
                    })
                    break
        if check_cue_badge_field and has_foreign_badge_seg:
            bi_items = [it for it in items if str(it.get("subtext") or "").strip()]
            if bi_items and not any(str(it.get("langBadge") or "").strip() for it in bi_items):
                errs.append({
                    "surface": surface_label,
                    "code": "missing_cue_lang_badge",
                    "snippet": str(bi_items[0].get("subtext") or "")[:64],
                    "matched": "langBadge",
                    "message": f"[{surface_label}] 多语混排外语双语卡缺少 Cue.langBadge 微铭牌元数据",
                })
        return errs

    violations: list[dict[str, Any]] = []
    if cues is not None:
        violations.extend(_audit_items("score.json#cues", cues, check_cue_badge_field=True))
    if srt_text is not None and srt_text.strip():
        violations.extend(_audit_items("subtitles.srt", _parse_srt_blocks_for_audit(srt_text), check_cue_badge_field=False))
    if isinstance(bundle_doc, dict) and has_foreign_badge_seg:
        sub_eng_v = str(
            ((bundle_doc.get("sub_engines") or {}).get("subtitle_engine"))
            or ((bundle_doc.get("edition_axes") or {}).get("subtitle_typography"))
            or ""
        )
        stamped_v2 = bool(bundle_doc.get("subtitle_micro_badge_v2")) or sub_eng_v.startswith("2.6")
        if not stamped_v2:
            violations.append({
                "surface": "bundle.json",
                "code": "missing_rendered_micro_badge_v2",
                "snippet": "subtitle_micro_badge_v2=false",
                "matched": "subtitle_engine<2.6.0",
                "message": "[bundle.json] 多语剧集成片尚未渲染烧录 Micro-Badge v2 原语种微铭牌（subtitle_engine < 2.6.0）",
            })
    return violations


def _extract_unit_cue_specs(
    unit: dict[str, Any],
    default_lang: str,
    protected_terms: list[str] | None = None,
    *,
    doc_default_lang: str | None = None,
) -> list[dict[str, str]]:
    """Extract normalized `[{'text': ..., 'subtext': ..., 'lang'?: ..., 'langBadge'?: ...}]` specs for one polished beat or segment."""
    u_lang = str(unit.get("lang") or default_lang).strip().lower()
    eff_doc_lang = (doc_default_lang or default_lang or "zh").strip().lower()
    badge = str(unit.get("lang_badge") or resolve_language_badge(u_lang, eff_doc_lang)).strip()
    ev_ref = str(unit.get("evidence_ref") or unit.get("evidenceRef") or "").strip()
    raw_txt = strip_annotations(str(unit.get("text") or "")).strip()

    def _decorate(text_v: str, sub_v: str) -> dict[str, str]:
        row: dict[str, str] = {"text": text_v, "subtext": sub_v}
        if u_lang and not u_lang.startswith("zh"):
            row["lang"] = u_lang
        if badge and sub_v:
            row["langBadge"] = badge
        if ev_ref:
            row["evidenceRef"] = ev_ref
        return row

    for bk in ("bilingual_cues", "cues_spec"):
        if isinstance(unit.get(bk), list) and unit[bk]:
            return [
                _decorate(
                    str(bc.get("text") or "").strip(),
                    str(bc.get("subtext") or "").strip(),
                )
                for bc in unit[bk]
                if isinstance(bc, dict) and (str(bc.get("text") or "").strip() or str(bc.get("subtext") or "").strip())
            ]
    if unit.get("caption_text") and unit.get("subtext"):
        return [_decorate(str(unit["caption_text"]).strip(), str(unit["subtext"]).strip())]
    if isinstance(unit.get("cues"), list) and unit["cues"]:
        return [_decorate(str(c).strip(), "") for c in unit["cues"] if str(c).strip()]
    if _is_chinese_or_yue_unit(u_lang, raw_txt, has_explicit_unit_lang=bool(unit.get("lang"))):
        lines = split_zh_cues_word_safe(raw_txt.rstrip("。"), protected_terms, max_units=20.4)
        return [_decorate(ln, "") for ln in lines if ln]
    chunks = split_latin_verbatim_chunks(raw_txt, None, max_units=42.0)
    return [_decorate(ch, "") for ch in chunks if ch]


def project_verbatim_cues_onto_timings(
    nar_doc: dict[str, Any],
    *,
    existing_cues: list[dict[str, Any]] | None = None,
    narration_beats_doc: dict[str, Any] | None = None,
    total_duration: float | None = None,
    protected_terms: list[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Heal `nar_doc` (`preserve_spoken_text=True`) and project 100% verbatim cues onto exact `[t0, t1]` windows (`0.000s` drift)."""
    healed_nar, _ = polish_narration_doc(
        nar_doc,
        protected_terms=protected_terms,
        preserve_spoken_text=True,
        enforce_verbatim=True,
    )
    default_lang = str(healed_nar.get("language") or "zh").strip().lower()
    beats_src = healed_nar.get("beats") or []
    nb_beats = (narration_beats_doc or {}).get("beats") if isinstance(narration_beats_doc, dict) else None
    ex_cues = list(existing_cues or [])

    if total_duration is None:
        if isinstance(narration_beats_doc, dict) and narration_beats_doc.get("duration"):
            total_duration = float(narration_beats_doc["duration"])
        elif ex_cues:
            total_duration = max(float(c.get("end", 0.0)) for c in ex_cues)
        else:
            total_duration = max(1.0, len(beats_src) * 6.0)
    tot_dur = round(float(total_duration), 3)

    ex_by_bid: dict[str, list[dict[str, Any]]] = {}
    for c in ex_cues:
        cbid = str(c.get("beat_id") or "").strip()
        if cbid:
            ex_by_bid.setdefault(cbid, []).append(c)

    projected: list[dict[str, Any]] = []

    def _emit_specs_in_window(
        specs: list[dict[str, str]],
        t0: float,
        t1: float,
        bid: str,
        timing_source: str,
    ) -> None:
        if not specs:
            return
        span = max(0.16, t1 - t0)
        weights = [
            max(
                1.0,
                display_char_units(sp["subtext"]) if sp.get("subtext") else display_char_units(sp["text"]),
            )
            for sp in specs
        ]
        w_sum = sum(weights) or 1.0
        acc = 0.0
        for idx_s, (sp, w) in enumerate(zip(specs, weights)):
            cs = round(t0 + span * (acc / w_sum), 3)
            acc += w
            ce = round(t1, 3) if idx_s == len(specs) - 1 else round(max(cs + 0.10, t0 + span * (acc / w_sum)), 3)
            item: dict[str, Any] = {
                "start": cs,
                "end": min(tot_dur, max(cs + 0.08, ce)),
                "text": sp["text"],
                "beat_id": bid,
                "timing_source": timing_source,
            }
            if sp.get("subtext"):
                item["subtext"] = sp["subtext"]
            if sp.get("lang"):
                item["lang"] = sp["lang"]
            if sp.get("langBadge"):
                item["langBadge"] = sp["langBadge"]
            if sp.get("evidenceRef"):
                item["evidenceRef"] = sp["evidenceRef"]
            projected.append(item)

    if isinstance(nb_beats, list) and len(nb_beats) == len(beats_src):
        for b_idx, (b_src, b_rec) in enumerate(zip(beats_src, nb_beats)):
            bid = str(b_rec.get("id") or b_src.get("id") or f"B{b_idx + 1:02d}")
            src_segs = b_src.get("segments")
            rec_segs = b_rec.get("segment_timings")
            if isinstance(src_segs, list) and src_segs and isinstance(rec_segs, list) and len(src_segs) == len(rec_segs):
                for s_src, s_rec in zip(src_segs, rec_segs):
                    specs = _extract_unit_cue_specs(
                        s_src, str(b_src.get("lang") or default_lang), protected_terms, doc_default_lang=default_lang
                    )
                    _emit_specs_in_window(specs, float(s_rec["start"]), float(s_rec["end"]), bid, "tts_segment_exact")
            elif isinstance(src_segs, list) and src_segs:
                bt0, bt1 = float(b_rec["start"]), float(b_rec["end"])
                b_dur = max(0.20, bt1 - bt0)
                seg_specs = [
                    _extract_unit_cue_specs(
                        s, str(b_src.get("lang") or default_lang), protected_terms, doc_default_lang=default_lang
                    )
                    for s in src_segs
                ]
                s_weights = [
                    max(2.0, display_char_units(strip_annotations(str(s.get("text") or ""))))
                    for s in src_segs
                ]
                sw_sum = sum(s_weights) or 1.0
                s_acc = 0.0
                for si, (sp_list, sw) in enumerate(zip(seg_specs, s_weights)):
                    st0 = bt0 + b_dur * (s_acc / sw_sum)
                    s_acc += sw
                    st1 = bt1 if si == len(seg_specs) - 1 else (bt0 + b_dur * (s_acc / sw_sum))
                    _emit_specs_in_window(sp_list, st0, st1, bid, "tts_beat_proportional")
            else:
                specs = _extract_unit_cue_specs(b_src, default_lang, protected_terms, doc_default_lang=default_lang)
                _emit_specs_in_window(specs, float(b_rec["start"]), float(b_rec["end"]), bid, "tts_beat_exact")
    elif ex_by_bid and all(str(b.get("id") or f"B{i + 1:02d}") in ex_by_bid for i, b in enumerate(beats_src)):
        for b_idx, b_src in enumerate(beats_src):
            bid = str(b_src.get("id") or f"B{b_idx + 1:02d}")
            b_old_cues = ex_by_bid[bid]
            bt0 = float(b_old_cues[0]["start"])
            bt1 = float(b_old_cues[-1]["end"])
            src_segs = b_src.get("segments")
            if isinstance(src_segs, list) and src_segs:
                seg_is_foreign = [
                    not _is_chinese_or_yue_unit(
                        str(s.get("lang") or default_lang),
                        str(s.get("text") or ""),
                        has_explicit_unit_lang=bool(s.get("lang")),
                    )
                    for s in src_segs
                ]
                cue_runs: list[tuple[bool, float, float]] = []
                for oc in b_old_cues:
                    c_for = bool(str(oc.get("subtext") or "").strip()) or cjk_count(str(oc.get("text") or "")) == 0
                    if cue_runs and cue_runs[-1][0] == c_for:
                        cue_runs[-1] = (c_for, cue_runs[-1][1], float(oc["end"]))
                    else:
                        cue_runs.append((c_for, float(oc["start"]), float(oc["end"])))
                if len(cue_runs) == len(src_segs) and [r[0] for r in cue_runs] == seg_is_foreign:
                    for s_src, (_cf, st0, st1) in zip(src_segs, cue_runs):
                        specs = _extract_unit_cue_specs(
                            s_src, str(b_src.get("lang") or default_lang), protected_terms, doc_default_lang=default_lang
                        )
                        _emit_specs_in_window(specs, st0, st1, bid, "existing_segment_window")
                    continue
                b_dur = max(0.20, bt1 - bt0)
                seg_specs = [
                    _extract_unit_cue_specs(
                        s, str(b_src.get("lang") or default_lang), protected_terms, doc_default_lang=default_lang
                    )
                    for s in src_segs
                ]
                s_weights = [max(2.0, display_char_units(strip_annotations(str(s.get("text") or "")))) for s in src_segs]
                sw_sum = sum(s_weights) or 1.0
                s_acc = 0.0
                for si, (sp_list, sw) in enumerate(zip(seg_specs, s_weights)):
                    st0 = bt0 + b_dur * (s_acc / sw_sum)
                    s_acc += sw
                    st1 = bt1 if si == len(seg_specs) - 1 else (bt0 + b_dur * (s_acc / sw_sum))
                    _emit_specs_in_window(sp_list, st0, st1, bid, "existing_beat_window")
            else:
                specs = _extract_unit_cue_specs(b_src, default_lang, protected_terms, doc_default_lang=default_lang)
                if len(specs) == len(b_old_cues):
                    for sp, oc in zip(specs, b_old_cues):
                        item = {
                            "start": round(float(oc["start"]), 3),
                            "end": round(float(oc["end"]), 3),
                            "text": sp["text"],
                            "beat_id": bid,
                            "timing_source": str(oc.get("timing_source") or "existing_cue_exact"),
                        }
                        if sp.get("subtext"):
                            item["subtext"] = sp["subtext"]
                        if sp.get("lang"):
                            item["lang"] = sp["lang"]
                        if sp.get("langBadge"):
                            item["langBadge"] = sp["langBadge"]
                        if sp.get("evidenceRef"):
                            item["evidenceRef"] = sp["evidenceRef"]
                        projected.append(item)
                else:
                    _emit_specs_in_window(specs, bt0, bt1, bid, "existing_beat_window")
    else:
        outer_t0 = float(ex_cues[0]["start"]) if ex_cues else 0.0
        outer_t1 = float(ex_cues[-1]["end"]) if ex_cues else tot_dur
        outer_span = max(0.5, outer_t1 - outer_t0)
        b_weights = [
            max(2.0, display_char_units(strip_annotations(str(b.get("text") or ""))))
            for b in beats_src
        ]
        bw_sum = sum(b_weights) or 1.0
        b_acc = 0.0
        for b_idx, (b_src, bw) in enumerate(zip(beats_src, b_weights)):
            bid = str(b_src.get("id") or f"B{b_idx + 1:02d}")
            bt0 = outer_t0 + outer_span * (b_acc / bw_sum)
            b_acc += bw
            bt1 = outer_t1 if b_idx == len(beats_src) - 1 else (outer_t0 + outer_span * (b_acc / bw_sum))
            src_segs = b_src.get("segments")
            if isinstance(src_segs, list) and src_segs:
                all_specs: list[dict[str, str]] = []
                for s_src in src_segs:
                    all_specs.extend(
                        _extract_unit_cue_specs(
                            s_src, str(b_src.get("lang") or default_lang), protected_terms, doc_default_lang=default_lang
                        )
                    )
                _emit_specs_in_window(all_specs, bt0, bt1, bid, "episode_window_proportional")
            else:
                specs = _extract_unit_cue_specs(b_src, default_lang, protected_terms, doc_default_lang=default_lang)
                _emit_specs_in_window(specs, bt0, bt1, bid, "episode_window_proportional")

    projected = normalize_timed_cues_within_limits(
        projected,
        protected_terms,
        mono_max_units=20.8,
        bi_primary_max_units=35.0,
        bi_secondary_max_units=51.5,
    )
    for idx in range(1, len(projected)):
        if float(projected[idx]["start"]) < float(projected[idx - 1]["end"]):
            mid = round(float(projected[idx]["start"]), 3)
            projected[idx - 1]["end"] = max(round(float(projected[idx - 1]["start"]) + 0.06, 3), mid)
            if float(projected[idx]["start"]) < float(projected[idx - 1]["end"]):
                projected[idx]["start"] = float(projected[idx - 1]["end"])
                projected[idx]["end"] = max(round(float(projected[idx]["start"]) + 0.08, 3), float(projected[idx]["end"]))
    if projected and tot_dur > 0:
        projected[-1]["end"] = round(min(tot_dur, max(float(projected[-1]["start"]) + 0.08, float(projected[-1]["end"]))), 3)

    return healed_nar, projected


def _atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--narration", type=Path, required=True, help="Path to narration.json")
    ap.add_argument("--terms", type=Path, default=None, help="Optional subtitle_terms.yaml / JSON")
    ap.add_argument("--term", action="append", default=[], help="Extra protected term")
    ap.add_argument("--in-place", action="store_true", help="Atomically update narration.json in place")
    ap.add_argument("--output", type=Path, default=None, help="Optional output path")
    ap.add_argument("--no-auto-polyphones", action="store_true", help="Disable Tier-1 <word|PINYIN> auto-injection")
    ap.add_argument("--preserve-spoken-text", action="store_true", help="Lock spoken text/tts_text while healing cues/subtext to 100%% verbatim")
    args = ap.parse_args()

    terms: list[str] = list(args.term)
    if args.terms and args.terms.is_file():
        from zero_split_guard import load_terms

        terms = list(dict.fromkeys([*load_terms(args.terms), *terms]))

    doc = json.loads(args.narration.read_text(encoding="utf-8"))
    polished, stats = polish_narration_doc(
        doc,
        protected_terms=terms,
        auto_polyphones=not args.no_auto_polyphones,
        preserve_spoken_text=args.preserve_spoken_text,
    )
    dst = args.narration.resolve() if args.in_place else (args.output.resolve() if args.output else None)
    if dst is not None:
        _atomic_write_json(dst, polished)
    print(json.dumps({"ok": True, "narration": str(args.narration), "written_to": str(dst) if dst else None, **stats}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
