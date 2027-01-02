#!/usr/bin/env python3
"""Word-boundary prosody guard, Chinese lexical segmentation, and cross-domain polyphone enhancer."""
from __future__ import annotations

import argparse, copy, json, os, re, unicodedata
from pathlib import Path
from typing import Any

from brand_rules import get_brand_honorific_patterns

try:
    import jieba  # type: ignore
    HAS_JIEBA = True
except ModuleNotFoundError:
    jieba, HAS_JIEBA = None, False
try:
    from pypinyin import Style as _PypinyinStyle, pinyin as _pypinyin_fn  # type: ignore
    HAS_PYPINYIN = True
except ModuleNotFoundError:
    _PypinyinStyle, _pypinyin_fn, HAS_PYPINYIN = None, None, False
try:
    import pysubs2 as _pysubs2  # type: ignore
    HAS_PYSUBS2 = True
except ModuleNotFoundError:
    _pysubs2, HAS_PYSUBS2 = None, False

_BROKEN_COMMA_LEXICON_PATH = Path(__file__).resolve().parents[1] / "data/chinese_prosody_broken_commas.json"
_BROKEN_COMMA_MAP_CACHE: dict[str, str] | None = None
_BROKEN_COMMA_UNION_RX: re.Pattern[str] | None = None

ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
CJK_CHAR_RE, CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]"), re.compile(r"[\u4e00-\u9fff]+")
QUOTE_OR_BOOK_RE = re.compile(r"《[^》]{1,24}》|“[^”，。！？；：]{1,7}”|‘[^’，。！？；：]{1,7}’|「[^」，。！？；：]{1,7}」|『[^』，。！？；：]{1,7}』")
PERSONA_ROLE_COMPOUND_RE = re.compile(r"[\u4e00-\u9fff]{2}中的[\u4e00-\u9fff]{1,3}(?:学家|学者|医生|医师)")
MIDDLE_DOT_CHAR_RE = re.compile(r"·")
REDUPLICATED_IDIOM_RE = re.compile(
    r"([\u4e00-\u9fff])\1(?!\1)([\u4e00-\u9fff])\2|一([\u4e00-\u9fff])\3|"
    r"([整一半大小多少不无有自百千万满全同各人手口心头脚冷热忽时亦载边越非善难好真假生死进出起落来去里外上下左右前后高低深浅长短轻重快慢明暗新旧老少破平顺逆独单双再屡步句字年日夜家户村镇城国代辈处遍次场番声层批群条块片根颗滴])"
    r"(?!\4)([^\W\d_的了着过吗呢吧啊呀])\4(?!\4|\5)([^\W\d_的了着过吗呢吧啊呀])"
)
_UNITS = r"个|只|件|条|座|块|粒|滴|克|千克|公斤|斤|两|吨|米|厘米|毫米|千米|尺|寸|里|公里|海里|平方公里|平方米|立方米|年|万年|千年|百年|余年|多年|天|日|夜|月|个月|岁|代|世|纪|世纪|年代|倍|成|次|场|回|番|种|类|层|重|道|把|口|杯|碗|盘|罐|桶|船|艘|辆|匹|头|枚|张|片|卷|册|部|篇|首|句|字|人|名|位|户|家|国|城|邦|州|省|处|项|套|批|群|支|队|具|尊|幅|帧|根|颗|朵|株|棵|双|对|副|顶|面|袋|包|秒|分钟|小时|周|毫克|毫升|微克|升|度|级|号"
_CN_NUM = r"[零一二三四五六七八九十百千万亿两]"
NUMERAL_QUANTIFIER_RE = re.compile(rf"(?:百分之|千分之|万分之|{_CN_NUM}+分之){_CN_NUM}+(?:点[零一二三四五六七八九]+)?|[上下近数几整约超多半第]?[零一二三四五六七八九十百千万亿两半]+(?:点[零一二三四五六七八九]+)?(?:多|余|来|几)?(?:{_UNITS})(?:以上|以下|以内|以外|左右)?")
NUMERIC_RANGE_RE = re.compile(r"(?:从)?(?:百分之|千分之|万分之)?[零一二三四五六七八九十百千万亿两半\d]+(?:点[零一二三四五六七八九\d]+)?(?:个|只|件|条|座|米|厘米|毫米|千米|公里|年|天|月|岁|倍|成|次|层|道|号|级|度|分|秒|克|毫克|升|毫升|人|万|亿)?(?:到|至|比)[零一二三四五六七八九十百千万亿两半\d]+(?:点[零一二三四五六七八九\d]+)?(?:个|只|件|条|座|米|厘米|毫米|千米|公里|年|百年|千年|万年|天|日|月|个月|岁|倍|成|次|层|道|号|级|度|分|秒|克|千克|公斤|吨|毫克|毫升|升|人|万|亿)?")

DOMAIN_COMPOUND_WORDS: tuple[str, ...] = tuple((
    "古罗马 罗马人 罗马帝国 古希腊 希腊人 古埃及 埃及人 美索不达米亚 巴比伦 亚述人 苏美尔 苏美尔人 腓尼基 腓尼基人 波斯帝国 拜占庭 奥斯曼 亚得里亚海 地中海 爱琴海 北大西洋 大西洋 太平洋 印度洋 红海 黑海 波罗的海 "
    "尼罗河 底格里斯河 幼发拉底河 两河流域 丝绸之路 茶马古道 香料之路 苏格兰 苏格兰裔 英格兰 爱尔兰 威尔士 法兰西 德意志 伊比利亚 斯堪的纳维亚 阿姆斯特丹 君士坦丁堡 亚历山大港 威尼斯 佛罗伦萨 庞贝古城 克诺索斯 "
    "里斯本 特茹河 庞巴尔 巴伊萨 坦博拉 松巴哇岛 弗兰肯斯坦 马仕朗 徐家汇 人类学 人类学家 考古学 考古学家 语言学 语言学家 黏着语 孤立语 屈折语 天文学 天文学家 历史学 历史学家 民族志 田野调查 探险家 航海家 银行家 修道院 "
    "委员会 皇家学会 博物馆 大英博物馆 卢浮宫 档案馆 图书馆 出版社 外国人 原住民 游牧民 定居者 手工业 手工业者 印刷术 造纸术 指南针 总工程师 工程师 计算员 飞行员 林务官 基层 密密麻麻 共振波 共振 强烈 "
    "气候系统 系统 螺旋桨 天文台 调查问卷 世界杯 晴空塔 太极拳 地球仪 宽体机 冲水公厕 公共厕所 公厕 下水道 排水沟 自来水 抽水马桶 存水弯 青铜器 甲骨文 楔形文字 象形文字 泥板文书 羊皮纸 莎草纸 里程碑 "
    "碳十四 放射性 同位素 显微镜 望远镜 光谱仪 基因组 微生物 多学科 肠镜 胃肠镜 免疫组化 错配修复 微卫星 新辅助 血红蛋白 前列腺 内分泌科 内分泌 降压药 肺水肿 肾上腺素 动脉瘤 病死率 低血糖 电解质 "
    "釉下彩 釉上彩 银探针 探针 肛腺感染 肛腺 肛瘘 外口 内口 麦角 麦角菌 麦角中毒 黄曲霉 黄曲霉毒素 圣安东尼 铅糖 铅白 坏血病 胶原蛋白 柠檬汁 黑麦 水墙 老祖宗 一万多 一样 整村整镇 整村 整镇 整冬 海淘 老旧 "
    "自己拿 自己用 也别 上嘴唇 下嘴唇 上门牙 下门牙 带壳 压力传感器 三分之一 三分之二 四分之一 四分之三 五分之一 十分之一 二分之一 一比一 欧美 中世纪 文艺复兴 工业革命 启蒙运动 新石器 旧石器 青铜时代 铁器时代 "
    "意为 称为 名为 译为 定为 视为 列为 分为 普路同 就在 正在 早在 远在 嵌在 沉在 藏在 落在 站在 坐在 躺在 挂在 贴在 刻在 写在 修在 建在 设在 定在 留在 困在 埋在 悬在 架在 排在 聚在 挤在 缩在 趴在 跪在 走在 活在 生在 长在 躲在 泡在 "
    "回到 走到 跑到 看到 听到 找到 遇到 碰到 达到 直到 感到 想到 提到 讲到 谈到 轮到 落到 升到 降到 掉到 涨到 传到 搬到 送到 来自 出自 源自 源于 属于 在于 死于 始于 终于 至于 由于 对于 关于 善于 敢于 "
    "恰恰是 正是 却是 才是 就是 都是 也是 只是 乃是 简直是 根本不是 绝不是 并不是 不只是 不仅是 那个 这个 哪个 每个 每一个 那场 这场 那座 这座 那颗 这颗 那扇 这扇 绝不 晨僵 听视力 当时 以及 其他 中脉"
).split())
KNOWN_TYPO_CORRECTIONS: dict[str, str] = {
    "份量": "分量", "阀值": "阈值", "脉博": "脉搏", "松驰": "松弛", "幅射": "辐射", "震憾": "震撼", "振撼": "震撼", "针炙": "针灸",
    "急燥": "急躁", "烦燥": "烦躁", "腹泄": "腹泻", "迫不急待": "迫不及待", "按步就班": "按部就班", "嘎然而止": "戛然而止", "走头无路": "走投无路",
    "再接再励": "再接再厉", "一愁莫展": "一筹莫展", "穿流不息": "川流不息", "名符其实": "名副其实", "默守成规": "墨守成规", "默守陈规": "墨守成规",
    "世外桃园": "世外桃源", "金榜提名": "金榜题名", "如火如茶": "如火如荼", "相形见拙": "相形见绌", "脍灸人口": "脍炙人口", "病入膏盲": "病入膏肓",
    "痉孪": "痉挛", "炫晕": "眩晕", "膨涨": "膨胀", "坍踏": "坍塌", "倒踏": "倒塌", "废虚": "废墟", "防碍": "妨碍", "凑和": "凑合",
    "报歉": "抱歉", "振耳欲聋": "震耳欲聋", "共震": "共振", "地振": "地震",
}
TYPO_UNION_RE = re.compile("|".join(sorted((re.escape(k) for k in KNOWN_TYPO_CORRECTIONS), key=len, reverse=True)))
CORE_FALLBACK_WORDS: tuple[str, ...] = tuple("自己 中国 上海 北京 广州 学生 学者 存在 方向 通用 女性 男性 青年 发明 发现 统计 病历 周围 性命 香水 香料 如何 为何 佛珠 规程 下班 上班 使用 记录 记载 历史 文化 文明 社会 国家 城市 帝国 王朝 神庙 祭司 泥板 铭文 契约 档案 行会 行业 银行 作坊 当铺 商队 贸易 航线 海洋 大陆 山脉 河流 森林 沙漠 草原 岛屿 科学 技术 医学 医院 医生 患者 症状 治疗 手术 感染 细菌 病毒 基因 演化 进化 气候 地震 火山 洪水 海啸 神话 传说 仪式 禁忌".split())
CLAUSE_HEAD_FUNCTION_CHARS = set("但却而并且或则仍又也都就才便更还再")
LEGIT_FUNCTION_COMPOUNDS = set("而且 并且 不但 不仅 然而 从而 进而 否则 即便 哪怕 虽然 依然 仍然 再度 再次 从此 就此 天才 人才 刚才 口才 秀才 成就 迁就 造就 将就 首都 成都 京都 古都 大都 全都 生还 归还 偿还 退还 发还 返还 还原 还有 还要 还会 还能 合并 吞并 一并 兼并 变更 更换 更新 更加 不便 方便 顺便 轻便 简便 随便 即便 便秘 便血 就在 正在 早在 远在 恰恰 绝不".split())
SAFE_BREAK_BEFORE: tuple[str, ...] = tuple("从而 进而 于是 因此 所以 而且 并且 以及 同时 随后 此后 最终 终于 实为 正是 恰恰是 恰是 却是 则是 都是 也是 成了 变成 化作 化为 揭开 证实 证明 显示 发现 不仅 不但 反而 甚至 尤其 依然 仍然 早已 再度 再次 共同 一起 一举 瞬间 彻底 重新 借此 由此 至此 从此 唯有 只有 只要 一旦 如果 哪怕 虽然 尽管 无论 不管 为了 足以 能够 可以 必须 不得不 但 却 而 再".split())
SAFE_BREAK_AFTER: tuple[str, ...] = tuple("后 时 里 中 外 前 间 内 下 上".split())
ENCLITIC_DE_OK_RE = re.compile(r"^的(?:确|士|卢)")
ENCLITIC_LE_OK_RE = re.compile(r"^了(?:解|不起|结|断|然|却|如指掌|无|得|事)")
ENCLITIC_ZHE_OK_RE = re.compile(r"^着(?:手|陆|重|想|迷|急|落|眼|力|实|火|凉|魔|装|色)")
ENCLITIC_GUO_OK_RE = re.compile(r"^过(?:去|来|度|于|多|少|分|程|后|年|冬|节|半|关|河|夜|目|世|失|滤|敏|山|往|早|晚|快|慢|高|低|长|短|重|轻|硬|量|载|剩|期|瘾|错|问|日|不|人|客|路|桥|境|界|堂|场|火|水|电|了|一|两|二|三|四|五|六|七|八|九|十|几|\d|道|劳|激|头|时|站)")
ENCLITIC_DEI_OK_RE = re.compile(r"^得(?:到|以|知|失|罪|体|当|力|意|救|病|分|主|天|不|益|宠|逞|胜|手|志|道|名|利|靠|看|先|用|去|做|吃|喝|查|防|找|等|问|把|让|请|赶紧|立刻|马上|注意|小心|过敏|感冒|流感|肺炎|癌|心梗|脑梗|痛风|结石|糖尿|高血压|湿疹|鼻炎|哮喘|胃炎|肝炎|肾炎|甲亢|甲减)")
DEGREE_PROCLITIC_END_RE = re.compile(r"(?:(?<!之)最|(?<![变修改])更|(?<![北南两终太无登达至电阳阴正负磁栅源])极)$")
BOUND_LOC_VERB_END_RE = re.compile(r"(?:嵌|沉|藏|落|站|坐|躺|挂|贴|刻|写|修|建|设|定|留|困|埋|悬|架|排|聚|挤|缩|趴|跪|躲|泡|浸|住|睡)$")
PREPOSITION_OR_COVERB_END_RE = re.compile(r"(?:(?<![一两二三四五六七八九十百千万半几每这那火门握车扫拖刀手茶壶枪伞])把|(?<![棉夹羽绒丝绸毛毯铺盖衣石植])被|(?<![名大老猛主少中上准神宿败残勇悍女小])将|(?<![方风志意倾导动去双单反内外交横纵逆顺偏航靶变转改换])向|(?<![来过以向神独交常日昔])往|(?<![随侍仆跟顺服盲依主])从|(?:自己|亲手|随手|顺手|徒手|直接|专门|干脆)(?:拿|用))$")
BOUND_COMPLEMENT_DE_END_RE = re.compile(r"(?<![获取赢博落购测算录所心难觉懂记认舍顾怪恨巴免省非必值少])[\u4e00-\u9fff]得$")
BOUND_ADVERB_END_RE = re.compile(r"(?:还没|尚未|未曾|从未|偏偏全|全都)$")
CONTEXT_HOMOGRAPH_NOTES: dict[str, tuple[str, str]] = {"还": ("按语境区分 HAI2（仍然/另外）与 HUAN2（归还/生还）", "还"), "同行": ("按语境区分 TONG2 HANG2（同业者）与 TONG2 XING2（结伴而行）", "行")}

def _resolve_pron_ssot_path() -> Path:
    local, canonical = Path(__file__).with_name("mandarin_pronunciation_ssot.json"), Path(__file__).resolve().parents[4] / "opl-content-matrix/crates/opl-preflight/data/mandarin_pronunciation_ssot.json"
    return canonical if canonical.is_file() else local

try:
    _PRON_SSOT_DATA: dict[str, Any] = json.loads(_resolve_pron_ssot_path().read_text(encoding="utf-8")) if _resolve_pron_ssot_path().is_file() else {}
except Exception:
    _PRON_SSOT_DATA = {}
POLYPHONE_LEXICON: dict[str, tuple[str, str, bool, str]] = {p: (str(e["pinyin"]), str(e.get("target_char") or p[0]), bool(e.get("auto_annotate", False)), str(e.get("note") or "")) for p, e in (_PRON_SSOT_DATA.get("lexicon") or {}).items() if isinstance(e, dict) and e.get("pinyin")}
_LEXICON_BLOCK_GUARDS: dict[str, tuple[re.Pattern[str] | None, re.Pattern[str] | None]] = {p: (re.compile(str(e["block_left_re"])) if e.get("block_left_re") else None, re.compile(str(e["block_right_re"])) if e.get("block_right_re") else None) for p, e in (_PRON_SSOT_DATA.get("lexicon") or {}).items() if isinstance(e, dict) and (e.get("block_left_re") or e.get("block_right_re"))}
_POLYPHONE_CONTEXT_RULES: list[dict[str, Any]] = [{"id": str(r["id"]), "regex": re.compile(str(r["pattern"])), "pinyin": str(r.get("pinyin") or ""), "annotate_word": str(r.get("annotate_word") or ""), "auto_annotate": bool(r.get("auto_annotate", False)), "note": str(r.get("note") or "")} for r in (_PRON_SSOT_DATA.get("context_rules") or []) if isinstance(r, dict) and r.get("pattern") and r.get("pinyin")]
AUTO_ANNOTATE_POLYPHONES: dict[str, str] = {p: py for p, (py, _, af, _) in POLYPHONE_LEXICON.items() if af}
AUTO_ANNOTATE_SORTED: list[tuple[str, str]] = sorted(AUTO_ANNOTATE_POLYPHONES.items(), key=lambda kv: (-len(kv[0]), kv[0]))

_DUPLICATE_STUTTER_RE = re.compile(r"([\u4e00-\u9fff]{2,6})\1")
_LEGIT_DUPLICATE_WORDS = frozenset("研究 考虑 商量 打听 观察 比较 活动 放松 休息 整理 收拾 检查 运动 锻炼 讨论 学习 体验 感受 尝试 了解 打扫 清理 练习 沟通 交流 互相 彼此 仔细 认真 慢慢 轻轻 悄悄 稳稳 踏实 清楚 明白 干净 整齐 漂亮 舒服 开心 高兴 热闹 暖和 凉快 痛快 利索 稳当 妥当 简单 容易 平常 普通 平时 日常 稍微 略微 干嘛 咕噜 啪嗒 咔嚓 嘀嗒 哗啦 隆隆 呼呼 吱嘎 嗡嗡 扑通 轰隆 卡拉 二十 一百 看看 想想 走走 听听 说说 问问 试试 比比 动动 歇歇 转转 搓搓 揉揉 按按 敲敲 拍拍 洗洗 刷刷 漱漱 吃吃 喝喝 睡睡 坐坐 站站 是不是 要不要 通不通 行不行 好不好 对不对 能不能 会不会 长不长 干不干 重不重 切不切 看一看 笑一笑 试一试 想一想 说一说 走一走 动一动 查一查 问一问 听一听 测一测 量一量 数一数 晃一晃 捏一捏 按一按 揉一揉 摸一摸 呼哧 吭哧 咕咚 咕嘟 滴答 扑棱 吧唧 嘎吱 咯吱 成批 成堆 成串 成片 成排 成群 整箱 整车 整排 整片 整套 大把 大口 大片 大块 死沉 惨白 雪白 漆黑 冰凉 火热 滚烫 透亮 碧绿 金黄 走动 琢磨 歇息".split())
_LEGIT_DUPLICATE_ALLOW_FULL = tuple("是不是不 要不要不 通不通不 看一看一 笑一笑一 二十二十 卡拉卡拉 走着走着 吃着走着 吃着吃着 玩着玩着 打着打着 抄着抄着 说着说着 想着想着 看着看着 听着听着 走着 吃着 玩着 打着 抄着 干嘛干嘛 咕噜咕噜 啪嗒啪嗒".split())

LATIN_VERBATIM_LANGS: frozenset[str] = frozenset("en en-us en-gb fr fr-fr de de-de es es-es it it-it pt pt-br pt-pt nl id ms tl sv no nb nn da pl tr ro cs hu fi et lv lt sw vi la eu ca gl af is cy sjn qya ga mt sq hr sl".split())
_NON_LATIN_FOREIGN_SCRIPT_RE = re.compile(r"[\u0370-\u03ff\u0400-\u04ff\u0590-\u06ff\u0900-\u0dff\u0e00-\u109f\u10a0-\u10ff\u1200-\u137f\u3040-\u30ff\uac00-\ud7af]")
_SPECIAL_LATIN_FOLD_MAP = str.maketrans({"ß": "ss", "ẞ": "ss", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe", "ø": "o", "Ø": "o", "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "ħ": "h", "Ħ": "h", "þ": "th", "Þ": "th", "ð": "d", "Ð": "d", "ı": "i", "İ": "i"})
LANGUAGE_BADGE_REGISTRY: dict[str, tuple[str, str, str]] = {
    "ar": ("阿拉伯语", "العربية", "AR"), "cy": ("威尔士语", "Cymraeg", "CY"), "da": ("丹麦语", "Dansk", "DA"),
    "de": ("德语", "Deutsch", "DE"), "de-de": ("德语", "Deutsch", "DE"), "el": ("希腊语", "Ελληνικά", "EL"), "grc": ("古希腊语", "Ἑλληνική", "GRC"),
    "en": ("英语", "English", "EN"), "en-us": ("英语", "English", "EN"), "en-gb": ("英语", "English", "EN"), "es": ("西班牙语", "Español", "ES"), "es-es": ("西班牙语", "Español", "ES"),
    "fi": ("芬兰语", "Suomi", "FI"), "fr": ("法语", "Français", "FR"), "fr-fr": ("法语", "Français", "FR"), "he": ("希伯来语", "עברית", "HE"), "hi": ("印地语", "हिन्दी", "HI"),
    "id": ("印尼语", "Bahasa Indonesia", "ID"), "it": ("意大利语", "Italiano", "IT"), "it-it": ("意大利语", "Italiano", "IT"), "ja": ("日语", "日本語", "JA"),
    "km": ("高棉语", "ភាសាខ្មែរ", "KM"), "ko": ("韩语", "한국어", "KO"), "lo": ("老挝语", "ພາສາລາວ", "LO"), "ms": ("马来语", "Bahasa Melayu", "MS"), "my": ("缅甸语", "မြန်မာ", "MY"),
    "nl": ("荷兰语", "Nederlands", "NL"), "no": ("挪威语", "Norsk", "NO"), "nb": ("挪威语", "Norsk", "NO"), "nn": ("挪威语", "Norsk", "NO"), "pl": ("波兰语", "Polski", "PL"),
    "pt": ("葡萄牙语", "Português", "PT"), "pt-pt": ("葡萄牙语", "Português", "PT"), "pt-br": ("葡萄牙语", "Português", "PT"), "ru": ("俄语", "Русский", "RU"),
    "sv": ("瑞典语", "Svenska", "SV"), "sw": ("斯瓦希里语", "Kiswahili", "SW"), "th": ("泰语", "ไทย", "TH"), "tl": ("他加禄语", "Tagalog", "TL"), "fil": ("他加禄语", "Tagalog", "TL"),
    "tr": ("土耳其语", "Türkçe", "TR"), "vi": ("越南语", "Tiếng Việt", "VI"), "yue": ("粤语", "粵語", "YUE"), "zh-yue": ("粤语", "粵語", "YUE"), "cantonese": ("粤语", "粵語", "YUE"),
    "la": ("拉丁语", "Latina", "LA"), "sa": ("梵语", "संस्कृतम्", "SA"), "fa": ("波斯语", "فارسی", "FA"), "sjn": ("辛达语", "Sindarin", "SJN"), "qya": ("昆雅语", "Quenya", "QYA"),
}
KNOWN_INLINE_LANG_PREFIX_NAMES: tuple[str, ...] = tuple(sorted(set("阿拉伯语 丹麦语 德语 希腊语 现代希腊语 古希腊语 英语 英文 西班牙语 西语 芬兰语 法语 法文 希伯来语 印地语 印尼语 印度尼西亚语 意大利语 意语 日语 日文 高棉语 韩语 韩文 朝鲜语 老挝语 马来语 缅甸语 缅语 荷兰语 挪威语 波兰语 葡萄牙语 葡语 俄语 俄文 瑞典语 斯瓦希里语 泰语 泰文 他加禄语 塔加洛语 土耳其语 越南语 拉丁语 梵语 波斯语 粤语 威尔士语 辛达语 昆雅语 精灵语".split()), key=lambda s: (-len(s), s)))
KNOWN_INLINE_LANG_ORPHAN_SET: frozenset[str] = frozenset(KNOWN_INLINE_LANG_PREFIX_NAMES)
KNOWN_INLINE_LANG_PREFIX_RE = re.compile(r"^(?:" + "|".join(re.escape(n) for n in KNOWN_INLINE_LANG_PREFIX_NAMES) + r")\s*[：:]\s*")

def strip_annotations(text: str) -> str:
    return ANNOTATION_RE.sub(lambda m: m.group(1), text)

def display_char_units(line: str) -> float:
    return round(sum(0.55 if ord(ch) < 128 else 1.0 for ch in line.strip()), 2)

def cjk_count(text: str) -> int:
    return len(CJK_CHAR_RE.findall(text))

def load_broken_comma_lexicon() -> dict[str, str]:
    global _BROKEN_COMMA_MAP_CACHE, _BROKEN_COMMA_UNION_RX
    if _BROKEN_COMMA_MAP_CACHE is not None:
        return _BROKEN_COMMA_MAP_CACHE
    mapping: dict[str, str] = {}
    if _BROKEN_COMMA_LEXICON_PATH.is_file():
        try:
            doc = json.loads(_BROKEN_COMMA_LEXICON_PATH.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                if isinstance(doc.get("mid_word_broken_comma_map"), dict):
                    mapping = {str(k): str(v) for k, v in doc["mid_word_broken_comma_map"].items() if k}
                elif isinstance(doc.get("rewrites"), list):
                    mapping = {str(i["pattern"]): str(i.get("replacement") or "") for i in doc["rewrites"] if isinstance(i, dict) and i.get("pattern")}
        except Exception:
            mapping = {}
    _BROKEN_COMMA_MAP_CACHE = mapping
    _BROKEN_COMMA_UNION_RX = re.compile("|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True))) if mapping else None
    return mapping

def heal_tts_broken_commas(text: str) -> str:
    if not text or "，" not in text:
        return text
    mapping = load_broken_comma_lexicon()
    if not mapping or _BROKEN_COMMA_UNION_RX is None:
        return text
    def _rep(m: re.Match[str]) -> str:
        raw = m.group(0); merged = mapping.get(raw)
        if not merged or "，" not in raw:
            return raw
        left_p = raw.split("，", 1)[0]
        l_cur, r_cur = m.start(), m.end()
        while l_cur > 0 and "\u4e00" <= text[l_cur - 1] <= "\u9fff": l_cur -= 1
        while r_cur < len(text) and "\u4e00" <= text[r_cur] <= "\u9fff": r_cur += 1
        pre, suf = text[l_cur:m.start()], text[m.end():r_cur]
        if (raw == "好，吃" and pre.endswith(("刚刚", "正好", "恰恰", "最", "更", "就")) and suf.startswith("得")) or (raw == "写，在" and pre.endswith("拼")):
            return raw
        if not pre and not suf:
            return merged
        ts, te, co, pos = len(pre), len(pre) + len(merged), len(pre) + len(left_p), 0
        for tok in _segment_cjk_run(pre + merged + suf, set()):
            te_k = pos + len(tok)
            if (pos == ts and te_k == te) or (pos <= ts and te_k >= te and len(merged) >= 3) or (pos < co < te_k and len(tok) >= 2):
                return merged
            pos = te_k
        return merged if len(merged) >= 4 else raw
    return _BROKEN_COMMA_UNION_RX.sub(_rep, text)

def infer_numbered_pinyin(word: str) -> str | None:
    clean = (word or "").strip()
    if not clean: return None
    if clean in POLYPHONE_LEXICON: return POLYPHONE_LEXICON[clean][0]
    if HAS_PYPINYIN and _pypinyin_fn is not None and _PypinyinStyle is not None:
        toks = [((s[0].upper().replace("Ü", "V")) + ("" if s[0][-1].isdigit() else "5")) for s in _pypinyin_fn(clean, style=_PypinyinStyle.TONE3, heteronym=False, neutral_tone_with_five=True) if s and s[0]]
        return " ".join(toks) if toks else None
    return None

def _is_legit_duplicate_stutter(dup_match: str, unit: str) -> bool:
    if unit in _LEGIT_DUPLICATE_WORDS or unit[0] in ("一", "越") or len(set(unit)) == 1: return True
    if (len(unit) == 2 and (unit[1] in "着了过看听说笑走跑不没一下" or unit[0] == "成" or re.fullmatch(r"[零〇一二三四五六七八九]{2}", unit))) or (len(unit) == 3 and unit[1] in "不没一") or (len(unit) == 4 and unit[:2] == unit[2:]):
        return True
    return dup_match in _LEGIT_DUPLICATE_ALLOW_FULL or any(dup_match.startswith(p) for p in _LEGIT_DUPLICATE_ALLOW_FULL) or bool(re.fullmatch(r"到[零一二三四五六七八九十百千万亿两半\d]+[\u4e00-\u9fff]{1,2}", unit)) or bool(re.fullmatch(r"[\u4e00-\u9fff]着[\u4e00-\u9fff]着", dup_match))

def detect_duplicate_word_stutters(text: str) -> list[dict[str, str]]:
    plain = strip_annotations(text or "")
    out: list[dict[str, str]] = []
    for m in _DUPLICATE_STUTTER_RE.finditer(plain):
        u, f = m.group(1), m.group(0)
        if _is_legit_duplicate_stutter(f, u) or (u in {"头对", "手把", "面对", "背靠", "心贴", "肩并", "点对", "一对", "心连", "门对", "眼对", "口对"} and bool(plain[m.end():m.end() + 1])) or (u == "防晒" and plain[m.end():m.end() + 1] in "黑伤斑老皱红"):
            continue
        out.append({"word": u, "matched": f, "snippet": plain[max(0, m.start() - 6):min(len(plain), m.end() + 6)].replace("\n", " ")})
    return out

def heal_duplicate_word_stutters(text: str) -> tuple[str, int]:
    if not text or not _DUPLICATE_STUTTER_RE.search(text): return text, 0
    n = 0
    def _r(m: re.Match[str]) -> str:
        nonlocal n
        if _is_legit_duplicate_stutter(m.group(0), m.group(1)): return m.group(0)
        n += 1; return m.group(1)
    return _DUPLICATE_STUTTER_RE.sub(_r, text), n

_TOKENIZER, _FALLBACK_WORD_SET, _FALLBACK_MAX_LEN = None, None, 6
def _get_jieba_tokenizer():
    global _TOKENIZER
    if jieba is None: return None
    if _TOKENIZER is None:
        tok = jieba.Tokenizer(); tok.initialize()
        for w in (*DOMAIN_COMPOUND_WORDS, *POLYPHONE_LEXICON, *KNOWN_TYPO_CORRECTIONS.values()):
            if len(w) >= 2 and CJK_RUN_RE.fullmatch(w): tok.add_word(w, freq=200_000)
        _TOKENIZER = tok
    return _TOKENIZER

def _fallback_segment_cjk_run(run: str, extra_set: set[str]) -> list[str]:
    global _FALLBACK_WORD_SET, _FALLBACK_MAX_LEN
    if _FALLBACK_WORD_SET is None:
        _FALLBACK_WORD_SET = {w for w in DOMAIN_COMPOUND_WORDS if CJK_RUN_RE.fullmatch(w)} | set(CORE_FALLBACK_WORDS) | {w for w in (*POLYPHONE_LEXICON, *KNOWN_TYPO_CORRECTIONS.values()) if len(w) >= 2}
        _FALLBACK_MAX_LEN = max((len(w) for w in _FALLBACK_WORD_SET), default=6)
    vocab, max_w, tokens, i, n = _FALLBACK_WORD_SET | extra_set, max(_FALLBACK_MAX_LEN, max((len(w) for w in extra_set), default=2)), [], 0, len(run)
    while i < n:
        hit = next((run[i:i + ln] for ln in range(min(max_w, n - i), 1, -1) if run[i:i + ln] in vocab), None)
        tokens.append(hit or run[i]); i += len(hit) if hit else 1
    return tokens

def _segment_cjk_run(run: str, extra_cjk_set: set[str]) -> list[str]:
    tok = _get_jieba_tokenizer()
    if tok is None: return _fallback_segment_cjk_run(run, extra_cjk_set)
    if not extra_cjk_set: return list(tok.cut(run, HMM=False))
    max_e, out, buf, i, n = max((len(w) for w in extra_cjk_set), default=2), [], 0, 0, len(run)
    while i < n:
        hit = next((run[i:i + ln] for ln in range(min(max_e, n - i), 1, -1) if run[i:i + ln] in extra_cjk_set), None)
        if hit:
            if i > buf: out.extend(tok.cut(run[buf:i], HMM=False))
            out.append(hit); i += len(hit); buf = i
        else:
            i += 1
    if buf < n: out.extend(tok.cut(run[buf:], HMM=False))
    return out

def _inside_any_span(pos: int, spans: list[tuple[int, int, str]]) -> bool:
    return any(st < pos < en for st, en, _ in spans)

def _has_unbalanced_pairs(text: str) -> bool:
    return any(text.count(o) != text.count(c) for o, c in (("《", "》"), ("“", "”"), ("‘", "’"), ("（", "）"), ("(", ")"), ("「", "」")))

def word_boundary_offsets(text: str, protected_terms: list[str] | None = None) -> set[int]:
    spans = iter_protected_word_spans(text, protected_terms)
    return {pos for pos in range(1, len(text)) if not _inside_any_span(pos, spans)}

def detect_common_typos(text: str) -> list[dict[str, str]]:
    plain = strip_annotations(text or "")
    return [{"wrong": m.group(0), "expected": KNOWN_TYPO_CORRECTIONS[m.group(0)], "snippet": plain[max(0, m.start() - 6):min(len(plain), m.end() + 6)].replace("\n", " ")} for m in TYPO_UNION_RE.finditer(plain)] if plain else []

def heal_common_typos(text: str) -> tuple[str, int]:
    if not text or not TYPO_UNION_RE.search(strip_annotations(text)): return text, 0
    fixes = 0
    def _rep(m: re.Match[str]) -> str:
        nonlocal fixes; fixes += 1; return KNOWN_TYPO_CORRECTIONS[m.group(0)]
    out, last = [], 0
    for ma in ANNOTATION_RE.finditer(text):
        if ma.start() > last: out.append(TYPO_UNION_RE.sub(_rep, text[last:ma.start()]))
        out.append(f"<{TYPO_UNION_RE.sub(_rep, ma.group(1))}|{ma.group(2)}>"); last = ma.end()
    if last < len(text): out.append(TYPO_UNION_RE.sub(_rep, text[last:]))
    return "".join(out), fixes

_ENCLITIC_NE_DEMO_RE = re.compile(r"^呢(?:类|两|个|间|套|种|位|排|班|啲|次|期|阵|边|度|样|句|件|条|本|幅|张|块|晚|日|年|月)")
_PROCLITIC_LOC_EXC_RE = re.compile(r"(?:第[一二两三四五六七八九十百\d]+站|拼写)$")
_PROCLITIC_PCT_L_RE = re.compile(r"(?:百分之|千分之|万分之)$")
_PROCLITIC_NUM_R_RE = re.compile(r"^[零一二三四五六七八九十百千万亿两半\d]")
_PROCLITIC_PT_L_RE = re.compile(r"[零一二三四五六七八九十百千万两]点$")
_PROCLITIC_DEC_R_RE = re.compile(r"^[零一二三四五六七八九\d]")
_PROCLITIC_NUM_L_RE = re.compile(r"[零一二三四五六七八九十百千万亿两半]$")
_PROCLITIC_RANGE_R_RE = re.compile(r"^(?:到|至|比)[零一二三四五六七八九十百千万亿两半\d]")
_PROCLITIC_ZAI_L_RE = re.compile(r"(?<![存还健不留实自外内现潜无处好重仍尚皆俱全永常])在$")
_PROCLITIC_ZAI2_L_RE = re.compile(r"(?<![一不再])再$")
_PROCLITIC_COMMA_CONJ_RES = (
    (re.compile(r"(?<![普涉触波危提顾企追累推惠遍殃谈论不所可埃来赶难易远近莫未能犹既])及$"), "及"),
    (re.compile(r"(?<![温暖平缓柔中饱共总亲附应掺搀搅讲求议太祥调融协随])和$"), "和"),
    (re.compile(r"(?<![参给赋赠授施寄相赐])与$"), "与"),
)
_PROCLITIC_YE_R_RE = re.compile(r"^(?:被|把|将)")
_PROCLITIC_CLF_R_RE = re.compile(r"^(?:回[一两二三四五六七八九十半几][只个件套批把口条张块粒颗盏支台匹艘辆封份幅双对顶面袋包杯碗罐桶]|[出入进起][一两二三四五六七八九十百千万半几])")
_PROCLITIC_ZUOLE_R_RE = re.compile(r"^(?:全身|全面|全套|一[次场个套番项])")
_PROCLITIC_FAST_LAST = frozenset(
    "最更极恰嵌沉藏落站坐躺挂贴刻写修建设定留困埋悬架排聚挤缩趴跪躲泡浸住睡"
    "之点零一二三四五六七八九十百千万亿两半把被将向往从拿用得没未曾全在再"
)
_TAIL_CJK12_RE = re.compile(r"[\u4e00-\u9fff]{1,12}$")
_HEAD_CJK12_RE = re.compile(r"[\u4e00-\u9fff]{1,12}")
_BASE_EXPLICIT_TERMS: frozenset[str] = frozenset(DOMAIN_COMPOUND_WORDS) | frozenset(POLYPHONE_LEXICON.keys())

def starts_with_bare_enclitic(right_str: str) -> str | None:
    r = (right_str or "").lstrip()
    if not r: return None
    ch = r[0]
    checks = {"的": ENCLITIC_DE_OK_RE, "了": ENCLITIC_LE_OK_RE, "着": ENCLITIC_ZHE_OK_RE, "过": ENCLITIC_GUO_OK_RE, "得": ENCLITIC_DEI_OK_RE}
    if ch in checks: return None if checks[ch].match(r) else ch
    if ch in "们吗呢吧啊呀嘛":
        if ch == "呢" and _ENCLITIC_NE_DEMO_RE.match(r): return None
        return ch
    return None

def ends_with_dangling_proclitic(left_str: str, right_str: str, *, is_comma_boundary: bool = False) -> str | None:
    l, r = (left_str or "").rstrip(), (right_str or "").lstrip()
    if not l or not r or not ("\u4e00" <= r[0] <= "\u9fff"): return None
    last_ch = l[-1]
    if last_ch in _PROCLITIC_FAST_LAST:
        if last_ch in "最更极" and (m := DEGREE_PROCLITIC_END_RE.search(l)): return m.group(0) + r[:1]
        if last_ch == "恰" and l.endswith("恰恰") and r.startswith("是"): return "恰恰是"
        if r[0] == "在" and (m := BOUND_LOC_VERB_END_RE.search(l)) and not _PROCLITIC_LOC_EXC_RE.search(l): return m.group(0) + "在"
        if last_ch == "之" and _PROCLITIC_PCT_L_RE.search(l) and _PROCLITIC_NUM_R_RE.match(r): return l[-3:] + r[:1]
        if last_ch == "点" and _PROCLITIC_PT_L_RE.search(l) and _PROCLITIC_DEC_R_RE.match(r): return l[-2:] + r[:1]
        if _PROCLITIC_NUM_L_RE.search(l) and _PROCLITIC_RANGE_R_RE.match(r): return l[-1:] + r[:2]
        if last_ch in "把被将向往从拿用" and (m := PREPOSITION_OR_COVERB_END_RE.search(l)): return m.group(0) + r[:1]
        if last_ch == "得" and (m := BOUND_COMPLEMENT_DE_END_RE.search(l)) and not r.startswith(("唯独", "唯有", "只有", "只是", "却是", "倒是", "反而")): return m.group(0) + r[:1]
        if last_ch in "没未曾全" and (m := BOUND_ADVERB_END_RE.search(l)): return m.group(0) + r[:1]
        if last_ch == "在" and _PROCLITIC_ZAI_L_RE.search(l): return l[-1:] + r[:1]
        if last_ch == "再" and _PROCLITIC_ZAI2_L_RE.search(l): return "再" + r[:1]
    if is_comma_boundary:
        if l.endswith("以及"): return "以及"
        if last_ch in "及和与":
            for rx, lbl in _PROCLITIC_COMMA_CONJ_RES:
                if last_ch == lbl and rx.search(l): return lbl
        if last_ch == "也" and _PROCLITIC_YE_R_RE.match(r): return "也" + r[:1]
        if ("\u4e00" <= last_ch <= "\u9fff") and _PROCLITIC_CLF_R_RE.match(r): return last_ch + r[:2]
        if last_ch == "了" and l.endswith("做了") and not l.endswith("照做了") and _PROCLITIC_ZUOLE_R_RE.match(r): return "做了" + r[:2]
    return None

def iter_protected_word_spans(plain_text: str, protected_terms: list[str] | None = None, *, include_clitics: bool = True) -> list[tuple[int, int, str]]:
    if not plain_text: return []
    spans: list[tuple[int, int, str]] = []
    extra = [t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2]
    extra_cjk = {t for t in extra if CJK_RUN_RE.fullmatch(t)}
    for pat in (QUOTE_OR_BOOK_RE, *get_brand_honorific_patterns(), PERSONA_ROLE_COMPOUND_RE, REDUPLICATED_IDIOM_RE, NUMERAL_QUANTIFIER_RE, NUMERIC_RANGE_RE):
        spans.extend((m.start(), m.end(), m.group(0)) for m in pat.finditer(plain_text) if m.end() - m.start() >= 2)
    for term in (*extra, *DOMAIN_COMPOUND_WORDS):
        if len(term) >= 2 and term in plain_text:
            st = 0
            while (idx := plain_text.find(term, st)) >= 0:
                spans.append((idx, idx + len(term), term)); st = idx + 1
    toks: list[tuple[int, int, str]] = []
    for mr in CJK_RUN_RE.finditer(plain_text):
        cur = mr.start()
        for w in _segment_cjk_run(mr.group(0), extra_cjk):
            wl = len(w); toks.append((cur, cur + wl, w))
            if wl >= 2 and not (wl == 2 and w[1] in CLAUSE_HEAD_FUNCTION_CHARS and w not in LEGIT_FUNCTION_COMPOUNDS):
                spans.append((cur, cur + wl, w))
            cur += wl
    if include_clitics:
        for i, (st, en, _) in enumerate(toks):
            if i > 0 and toks[i - 1][1] == st and starts_with_bare_enclitic(plain_text[st:]) is not None:
                lo = max(toks[i - 1][0], st - 2); spans.append((lo, st + 1, plain_text[lo:st + 1]))
            if i + 1 < len(toks) and en == toks[i + 1][0] and ends_with_dangling_proclitic(plain_text[:en], plain_text[en:]) is not None:
                lo, hi = max(st, en - 1), min(toks[i + 1][1], en + 2); spans.append((lo, hi, plain_text[lo:hi]))
    by_end, by_start = {e: (s, e, w) for s, e, w in toks}, {s: (s, e, w) for s, e, w in toks}
    stop_ch = "的了在和与或向从把被到由为是"
    for md in MIDDLE_DOT_CHAR_RE.finditer(plain_text):
        lt, rt = by_end.get(md.start()), by_start.get(md.start() + 1)
        if not (lt and rt): continue
        cs, re_e, al, ar = lt[0], rt[1], len(lt[2]), len(rt[2])
        while al < 3 and (pt := by_end.get(cs)) and len(pt[2]) == 1 and pt[2] not in stop_ch: cs = pt[0]; al += 1
        while ar < 3 and (nt := by_start.get(re_e)) and len(nt[2]) == 1 and nt[2] not in stop_ch + "零一二三四五六七八九十百千万亿两": re_e = nt[1]; ar += 1
        spans.append((cs, re_e, plain_text[cs:re_e]))
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    return spans

def _boundary_leaves_dangling_chars(left_str: str, right_str: str, word: str, explicit_set: set[str] | frozenset[str], protected_terms: list[str] | None, *, span_start: int | None = None, span_end: int | None = None, cut_offset: int | None = None, unsplit_spans: list[tuple[int, int, str]] | None = None) -> bool:
    if word in explicit_set or PERSONA_ROLE_COMPOUND_RE.fullmatch(word): return True
    lm, rm = _TAIL_CJK12_RE.search(left_str), _HEAD_CJK12_RE.match(right_str)
    lk = (cut_offset - span_start) if (cut_offset is not None and span_start is not None) else None
    rk = (span_end - cut_offset) if (cut_offset is not None and span_end is not None) else None
    if lm:
        ls = lm.group(0); l_sp = iter_protected_word_spans(ls, protected_terms, include_clitics=False)
        if (lk is not None and any(s < len(ls) - lk < e for s, e, _ in l_sp)) or (len(word) == 2 and any(e == len(ls) and e - s >= 2 for s, e, _ in l_sp)):
            return False
    if rm:
        rs = rm.group(0); r_sp = iter_protected_word_spans(rs, protected_terms, include_clitics=False)
        if rk is not None:
            cross_r = [(s, e) for s, e, _ in r_sp if s < rk < e]
            if cross_r:
                shifted = len(word) == 2 and lk == 1 and rk == 1 and unsplit_spans and span_end is not None and cut_offset is not None and any(us >= span_end and us < cut_offset + re_e < ue for _, re_e in cross_r for us, ue, _ in unsplit_spans)
                if not shifted: return False
            elif len(word) == 2 and any(s == 0 and e - s >= 2 for s, e, _ in r_sp): return False
        elif len(word) == 2 and any(s == 0 and e - s >= 2 for s, e, _ in r_sp): return False
    return not (word == "高新" and re.search(r"越[\u4e00-\u9fff]越高$", left_str))

_GHOST_CROSS_COMMA_WORDS = frozenset("里加 三一 石像 翼飞 上吊 后以后 后以后每 好心 管用 平反 是日 汁熬 旁听 根大 一六个 白一 里约 尽先 内保 影人 吃请 好吃 数半年 月老 宝三 事先 乐调 下冲 后身体 钻钻 拖带着 三十六十 人才 后跟 一刀切 表记 袋装 时量 正常人 上将 水边 后头 上十年 六万人 家帮 抬肩 冷温水 高下 第二半夜 十九九七百二十四 百分之十到二十千万 一百二千万 里雾里总".split())

def _is_ghost_cross_comma_merge(hit_word: str, left: str, right: str, explicit_set: set[str]) -> bool:
    l, r = (left or "").strip(), (right or "").strip()
    if hit_word.endswith("为") and len(hit_word) == 2 and r.startswith(("为什么", "为何", "为了", "为人", "为难", "为期", "为数", "为主", "为止", "为准", "为生", "为重", "为由", "为辅", "为限", "为伴", "为荣")): return True
    if (hit_word == "源自" and l.endswith("水源") and r.startswith("自制")) or (hit_word == "站在" and re.search(r"第[一二两三四五六七八九十百\d]+站$", l) and r.startswith("在")) or (hit_word == "写在" and l.endswith("拼写") and r.startswith("在")): return True
    if hit_word in explicit_set: return False
    if r.startswith(("反而", "反倒", "用来", "用于", "却是", "则是", "仍是", "也是", "都是", "只是", "就是", "千万", "才能", "一查")) or (l and r and l[-1] == r[0]): return True
    if len(hit_word) == 4 and hit_word[0] == hit_word[2] and l.endswith(hit_word[:2]) and r.startswith(hit_word[2:]):
        if (_segment_cjk_run(hit_word[:2], set()) == [hit_word[:2]] or NUMERAL_QUANTIFIER_RE.fullmatch(hit_word[:2])) and (_segment_cjk_run(hit_word[2:], set()) == [hit_word[2:]] or NUMERAL_QUANTIFIER_RE.fullmatch(hit_word[2:])):
            return True
    if (re.search(r"第[一二两三四五六七八九十百\d]+$", l) and re.match(r"^(?:半夜|晚上|早上|上午|下午|中午|清晨|凌晨|傍晚|深夜|夜间|白天|周|月|年|天|次|阶段|步|条|项|层|种|类|个)", r)) or (re.search(r"成[一二两三四五六七八九]$", l) and re.match(r"^[百千万亿]人", r)) or (re.match(r"^上[一二两三四五六七八九十百千万\d]+(?:年|个月|天|周|岁|次|倍)$", hit_word) and l.endswith("上")) or (l.endswith("时") and hit_word in {"时报", "时分", "时点", "时会"} and r.startswith(("报信", "分到", "点杯", "打开", "会"))):
        return True
    if (l.endswith(("后下", "往下", "朝下")) and r.startswith(("一条", "两条", "三条", "几条", "一个", "两个"))) or (l.endswith("上") and r.startswith(("一种", "一个", "一条", "一项", "一部", "一场"))) or (l.endswith("高") and r.startswith("能") and hit_word == "高能") or (l.endswith("源") and r.startswith("自制")) or (l.endswith("好") and r.startswith("吃得")) or (l.endswith("累") and r.startswith("倒贴")) or (l.endswith("懒") and r.startswith("定下")) or (l.endswith("远") and r.startswith("非得")) or (l.endswith("船") and r.startswith("只雇")) or (l.endswith("两") and r.startswith("把")) or (l.endswith("视频") and r.startswith("信号")) or (hit_word.endswith("全") and r.startswith("全天下")):
        return True
    if hit_word in _GHOST_CROSS_COMMA_WORDS:
        guards = {
            "后头": l.endswith("后") and r.startswith("头"), "家帮": l.endswith("家") and r.startswith("帮"), "抬肩": l.endswith("抬") and r.startswith("肩"), "冷温水": l.endswith("冷") and r.startswith("温水"),
            "高下": l.endswith("高") and r.startswith(("下一步", "下步", "下次", "下周", "下月", "下季", "下回")),
            "正常人": l.endswith("正常") and bool(re.match(r"^人(?:就|也|会|能|才|便|却|倒|还|更|不|没|都|只|真|自然|反而|反倒|心里|精神|身体|整个|立马|立刻|马上|瞬间|明显)", r)),
            "上将": l.endswith("上") and not l.endswith(("海军上", "陆军上", "空军上", "三星上", "四星上", "五星上", "晋升上")) and r.startswith("将") and not bool(re.match(r"^将(?:军|领|官|衔)", r)) and len(r) >= 3,
            "水边": bool(re.match(r"^边[\u4e00-\u9fff]边", r)), "上吊": r.startswith("吊起"), "石像": r.startswith("像") and len(l) >= 3, "三一": r.startswith("一直"),
            "好心": r.startswith(("心血", "心脏", "心理", "心情")), "管用": r.startswith(("用来", "用于")), "平反": r.startswith(("反而", "反倒")),
            "旁听": l.endswith("旁") and r.startswith("听"), "一刀切": r.startswith("切掉"), "人才": l.endswith("的人") and r.startswith("才能"),
        }
        return guards[hit_word] if hit_word in guards else True
    return (l.endswith("里") and r.startswith(("加", "约"))) or (l.endswith("后") and r.startswith(("以后", "身体", "跟"))) or (l.endswith("上") and r.startswith("吊起")) or (l.endswith("时") and r.startswith("量")) or hit_word == "后以后" or (r.startswith("以后每") and l.endswith("后")) or (hit_word.endswith(("千万", "总")) and r.startswith(("千万", "总担心")))

_MP_SAFE_R = re.compile(r"^(?:只把|只是|只有|却|但|但是|可是|而|而且|并且|并|就|才|让|使|使得|令|条件|结果|你会|你就|你能|你要|你得|你却|你只|你别|便|于是|否则|不然|然后|接着|再|还(?!剩|有|留|藏|积)|也|都|谁知|没想到|甚至|反倒|反而)")
_MP_VERB_L = re.compile(r"(?:点|洗|喝|吃|拿|买|给|看|用|带|开|做|(?<![爆触引散出开挥频高多突发复原继首早晚])发|打|加|配|煮|泡|贴|戴|查|测|写|记|读|说|讲|挖开|搭起|筑起|不用|不看|管发|带动|触发|换上|端起|放下|拿出|掏出|递给|塞进|涂上|抹上|剪掉|砍掉|倒入|倒进|洒上)$")
_MP_QUANT_R = re.compile(r"^(?:[杯个次张片袋瓶盒碗颗粒滴管勺口顿双只条根套份幅件针朵支台座道处](?=[\u4e00-\u9fff]|$)|[一二两三四五六七八九十半几]{1,3}[杯个次张片袋瓶盒碗颗粒滴管勺口顿把双只条根套份幅件针朵支台座道处米尺寸斤两克度分秒时天周月年页项条种样])")
_MP_OBJ_R = re.compile(r"^(?:台风|温水|热水|冷水|凉水|沸水|开水|盐水|糖水|茶水|奶茶|鲜奶茶|绿茶|红茶|咖啡|药|饭|面|菜|粥|汤|蛋|奶|肉|鱼|果|水)")
_MP_MOD_L = re.compile(r"(?:还会|也能|就能|才能|只能|就会|才会|只会|总能|总会|不要|不能|不会|没法|无法|立刻|马上|直接|彻底|悄悄|偏偏|居然|竟然|专门|顺手|顺便|已经|正在|曾经|一直|始终|永远|连续|持续|反复|轻轻|慢慢|缓缓|渐渐|逐渐|恰恰|恰好|正好|刚好|仍能|仍然|依然|必须|务必|尽量|统统|几乎|简直|都不|全都|全靠|不曾|从未|从来|不再|别再|千万别|一定别|完全|普遍|共同|暗中|公然|强行|重新|亲自)$")
_MP_MOD_R = re.compile(r"^(?:让|把|将|被|给|向|往|从|在|对|和|由|靠|用|以|化作|改写|跟着|扎进|直接|触发|导致|引起|诱发|变成|成为|产生|出现|带来|造成|破坏|伤害|影响|降低|升高|减少|增加|阻断|抑制|激活|保护|修复|改善|缓解|控制|维持|保持|决定|改变|推动|带动|拉高|压低|砍掉|排掉|居住|定居|生活|迁徙|散布|分布|流传|保留|保存|使用|采用|抽|测|查|吃|喝|睡|走|跑|看|做|写|记|贴|涂|服|停|换|戒|补|加|减|不许|不清|不褪色|不得|不(?!然|过|仅|但|只|管|论)|别|先|再|立刻|马上|严格|进入|移动|呼吸|翻转|拉长|偷懒|亮明|超过|缓缓|剧烈|一刀切|只拍|瞎去|避开|重点|同时|信|是|有|都|能|会|几|两|三|四|五|六|七|八|九|十|一两)")
_MP_PAIRS = tuple((re.compile(a), re.compile(b)) for a, b in (
    (r"(?:核心|基础|静息|深层|表层|局部|全身|平均|正常|理想)$", r"^(?:体温|心率|血压|血糖|血脂|代谢|睡眠|呼吸|脉搏|血氧)"),
    (r"(?:恒温|低温|高温|冷水|热水|温水|浓|淡)$", r"^(?:水浴|茶底|咖啡|奶茶|绿茶|红茶|盐水|糖水|毛巾|湿敷)"),
    (r"(?:血里|体内|脑里|心里|眼里|嘴里|胃里|肝里|肾里|血管里|细胞里|神经里|骨头里|皮肤里)$", r"^(?:还剩|还有|还留|还藏|还积|正|在|就|才|已)"),
    (r"(?:看一眼|扫一眼|查一下|测一下)$", r"^(?:采血时间|检查单|报告单|配料表|说明书|血压|血糖|体温|脉搏)"),
    (r"(?:原住|土著|游牧|农耕|定居|山地|深山|边疆)$", r"^(?:氏族|部落|部族|先民|民族|族群|居民)"),
    (r"(?:直奔|奔向|奔赴|赶往|赶赴|前往|送往|转往|急送|直送|送进|送入|冲进|赶到|送到)$", r"^(?:急诊|门诊|医院|诊所|病房|手术室|抢救室|观察室|产房|重症|监护|药店|卫生院|社区|发热门诊|急诊室|急诊科|心内科|神经内科|骨科|消化科|儿科|妇科|产科|口腔科|眼科|耳鼻喉|皮肤科|肿瘤科|检验科|影像科|体检中心|现场|科室)"),
    (r"撒了$", r"^把[\u4e00-\u9fff]{2,}"), (r"拿着$", r"^(?:钱|票|单子|报告|卡|书|药|筷子|水杯|手机|钥匙)"), (r"、大$", r"^汗"),
    (r"(?:一[位名个群批]|这位|那位)[^，。！？；：]{1,12}$", r"^(?:政治家|历史学家|人类学家|考古学家|天文学家|科学家|哲学家|神学家|思想家|民俗学家|语言学家|医学家|航海家|探险家|银行家)"),
))
_MP_ASPECT_LE_L = re.compile(r"(?:披上|穿上|戴上|换上|涂上|抹上|贴上|挂上|套上|盖上|搭起|筑起|挖开|拿出|掏出|端起|放下|塞进|倒入|倒进|立下|写下|留下|埋下|造出|逼出|吞下|喝下|吃下|买下|拍下|记下|攒下|省下)了$")
_MP_NUM_Q_R = re.compile(r"^[一二两三四五六七八九十半几]{1,2}[件个座只条把双顶套身张片块粒颗滴杯碗盒瓶袋份幅道处层批群支队具尊根朵株棵口名位项种样][\u4e00-\u9fff]")
_MP_PUSH_L = re.compile(r"(?:推上了|送上了|坐上了|站上了|走上了|踏上了|登上了)$")
_MP_REL_L = re.compile(r"(?:一[头只位名个群批套段篇部场桩次种]|这段|那段|这套|那套|这位|那位|这头|那头)[^，。！？；：]{0,8}(?:偷袭|袭击|讨伐|斩杀|击败|打败|推翻|颠覆|还原|揭开|揭露|改写|抹黑|妖魔化|镇压|征服|统领|率领|执掌|垄断|掌控|守护|保卫|拯救|摧毁|毁灭)$")
_MP_TITLE_L = re.compile(r"(?:学家|学者|教授|博士|医师|医生|作家|画家|画师|名将|将军|天皇|大名|武士|首相|大臣|神官|僧侣|大师)[\u4e00-\u9fff]{2}$")
_MP_TITLE_R = re.compile(r"^[\u4e00-\u9fff]{2}(?:踏勘|发现|指出|提出|记载|考证|研究|统计|走遍|翻开|写下|留下|率领|统领|讨伐|斩杀)")
_MP_QUAN_EX = re.compile(r"(?:安全|完全|不全|健全|保全|周全|齐全|成全|两全|十全|大全|瓦全|顾全|万全|双全|求全|拍全|看全|看得全|收全|集全|找全|记全|补全|长全)$")
_MP_QUAN_R = re.compile(r"^(?:靠|凭|由|用|是|都|把|被|在|不|没|归|给|看|听|吃|喝|干|做|包|卖|买|押|压|砸|投|花|烧|写|记|画|造|修|建|打|切|掏|阴|阳|绿|红)")
_MP_DOU_EX = re.compile(r"(?:首都|成都|大都|古都|京都|国都|帝都|迁都|建都|定都|陪都|故都|旧都|新都|东都|西都|南都|北都|中都|上都|元大都|盐都|花都|雾都|魔都|商都)$")
_MP_DOU_R = re.compile(r"^(?:不|没|别|要|得|能|会|在|把|将|被|有|是|靠|用|按|向|往|从|给|让|叫|成|变|化|走|跑|飞|吃|喝|看|听|说|写|做|打|带|拿|买|换|改|发|生|死|活|爱|怕|信|懂|知|想|愿|敢|肯|必须|可以|各自)")
_MP_BU_EX = re.compile(r"(?:要|莫|岂|好|行|对|成|中|是|难|安|冷|热|干|湿|甜|酸|咸|辣|苦|痛|疼)不$")
_MP_BU_BAD_R = re.compile(r"^(?:然|过|你|我|他|她|它|这|那|咱们|大家|否则)")
_MP_MEI_EX = re.compile(r"(?:沉|淹|埋|吞|出|隐|覆|搓|回|好|完|了|掉)没$")
_MP_MEI_R = re.compile(r"^(?:赌|吃|喝|买|卖|看|听|说|做|打|写|记|去|来|走|跑|睡|醒|见|找|死|病|变|超|事|有|法|用|准|错|够|完|人|钱|必要|办法|关系|问题|咬)")
_MP_CENG_R = re.compile(r"^(?:把|将|被|给|在|向|往|从|打|说|写|去|来|做|看|听|用|有|是|经|亲|多|一|为|让|带|拿|买|卖|死|活|想|问|提|派|救|杀|建|造|画|吃|喝|到|住|坐|跑|走)")
_MP_AN_EX = re.compile(r"(?:往下|往上|向[下上]|轻|重|点|长|短|一|不|揉|推|拒|压|捏|拍|按|手|指|别|乱|瞎)按$")
_MP_AN_R = re.compile(r"^(?:完全|广岛|证据|出生|医嘱|标准|规定|规则|比例|重量|剂量|年龄|时间|顺序|步骤|流程|方案|指南|要求|习惯|常理|规律|概率|人数|页码|年份|月份|日期|级别|分级|类型|症状|指标|部位|颜色|大小|长度|高度|宽度|速度|周期|批次|类别|科室|地区|国家|民族|语言|姓氏|字母|数字|量|照)")
_MP_GAI_EX = re.compile(r"(?:修改|更改|篡改|整改|悔改|批改|删改|涂改|劳改|医改|教改|房改|土改|不改|未改|难改)$")
_MP_HUI_EX = re.compile(r"(?:待会|一会|那会|多会|早会|晚会|开会|聚会|约会|舞会|机会|社会|学会|误会|体会|协会|教会|国会|商会|工会|公会|都会|展会|年会|峰会|大会|小会|例会|散会|休会|参会|赴会|与会|盛会|庆会|庙会|茶会|酒会|宴会|法会|联会|总会|分会|支会|全会|两会|融会|领会|理会|附会|议会|省会|笔会|诗会|画会|歌会|球会|棋会|帮会|拜会|照会|行会|灯会|花会|班会|院会|团会|部会|委会|员会|事会|农会|书会|堂会|财会|相会|再会|重会|会会)$")
_MP_HUI_R = re.compile(r"^(?:把|将|被|让|使|给|导致|引起|诱发|造成|增加|降低|减少|破坏|伤害|影响|变成|成为|出现|带来|直接|触发|加重|加速|拖延|放大|引发|拉高|压低)")
_MP_NENG_EX = re.compile(r"(?:可能|本能|才能|只能|功能|技能|潜能|效能|性能|智能|万能|失能|体能|动能|势能|热能|电能|光能|核能|产能|耗能|节能|低能|高能|全能|无能|不能|还能|也能|就能|都能|总能)$")

def _is_standalone_last_char(l: str, ch: str, exclude_rx: re.Pattern[str]) -> bool:
    if not l.endswith(ch): return False
    lm = re.search(r"[\u4e00-\u9fff]{1,6}$", l)
    if _get_jieba_tokenizer() is not None and lm:
        toks = _segment_cjk_run(lm.group(0), set())
        return bool(toks and toks[-1] == ch)
    return not exclude_rx.search(l)

def detect_mid_phrase_comma_split(left: str, right: str) -> str | None:
    l, r = (left or "").strip(), (right or "").strip()
    if not l or not r or not (CJK_CHAR_RE.match(l[-1]) and CJK_CHAR_RE.match(r[0])): return None
    if (len(r) == 1 or (len(r) >= 2 and r[1] == "、")) and r[0] not in "吗呢吧啊呀哦噢嗯哼唉呸咦嘿哈哟呐哩嘛罢啦呗" and not (len(r) == 1 and (l.endswith(("吗", "呢", "吧", "啊", "呀", "么")) or r[0] in "看先用查做说讲记读听吃喝买拿带走问选")) and not re.search(r"(?:第[一二三四五六七八九十]|其[一二三四]|方法|如下|包括|例如|比如|洋葱|大蒜|生姜|辣椒)$", l):
        return f"{l[-2:]}，{r[0]}"
    if l.endswith("全") and not _MP_QUAN_EX.search(l) and (qm := _MP_QUAN_R.match(r)): return f"全，{qm.group(0)}"
    if l.endswith("几乎") and r.startswith("都"): return "几乎，都"
    if _MP_SAFE_R.match(r) or l.endswith("刚刚好"): return None
    for lr, rr in _MP_PAIRS:
        if (lm := lr.search(l)) and (rm := rr.match(r)): return f"{lm.group(0)[-4:]}，{rm.group(0)[:4]}"
    if (ml := _MP_MOD_L.search(l)) and (mr := _MP_MOD_R.match(r)): return f"{ml.group(0)}，{mr.group(0)}"
    if (hm := _MP_HUI_R.match(r)) and not l.endswith(("待会", "一会", "那会")) and _is_standalone_last_char(l, "会", _MP_HUI_EX): return f"会，{hm.group(0)}"
    if re.match(r"^(?:把|将|被|让)", r) and _is_standalone_last_char(l, "能", _MP_NENG_EX): return f"能，{r[:1]}"
    if l.endswith("还") and not l.endswith(("不还", "没还", "未还", "拒还", "拖还", "补还", "少还", "多还", "早还", "晚还", "先还", "归还", "偿还", "退还", "发还", "返还", "生还", "奉还", "清还", "交还", "借还", "倒还")) and (hr := re.match(r"^(?:会|能|要|得|把|将|被|让|使|在|有|没|不|更|可以|可能|需要|必须|应该|容易|一直|正在|继续|反复)", r)):
        lm = re.search(r"[\u4e00-\u9fff]{1,6}$", l); toks = _segment_cjk_run(lm.group(0), set()) if lm else ["还"]
        if toks and toks[-1] == "还": return f"还，{hr.group(0)}"
    if l.endswith("都") and not _MP_DOU_EX.search(l) and (dm := _MP_DOU_R.match(r)): return f"都，{dm.group(0)}"
    if l.endswith("不") and len(l) >= 2 and not _MP_BU_EX.search(l) and not _MP_BU_BAD_R.match(r): return f"{l[-2:]}，{r[:2]}"
    if l.endswith("没") and not _MP_MEI_EX.search(l) and (mm := _MP_MEI_R.match(r)): return f"没，{mm.group(0)}"
    if l.endswith("曾") and (cm := _MP_CENG_R.match(r)): return f"曾，{cm.group(0)}"
    if l.endswith("按") and not _MP_AN_EX.search(l) and (am := _MP_AN_R.match(r)): return f"按，{am.group(0)}"
    if l.endswith("改") and len(l) >= 2 and not _MP_GAI_EX.search(l) and re.match(r"^(?:信|穿|用|吃|喝|称|叫|名|姓|宗|行|嫁|道|走|乘|坐|住|睡|烧|服|涂|贴|打|做|写|读|讲|说|选|拜|奉|祀|葬)", r): return f"改，{r[:1]}"
    if (al := _MP_ASPECT_LE_L.search(l)) and _MP_NUM_Q_R.match(r): return f"{al.group(0)}，{r[:2]}"
    if (po := _MP_PUSH_L.search(l)) and re.match(r"^(?:率领|统领|执掌|统治|审判|断头|最高|终极|历史|世界)", r): return f"{po.group(0)}，{r[:2]}"
    if (rl := _MP_REL_L.search(l)) and not r.startswith(("了", "着", "过")) and re.match(r"^[\u4e00-\u9fff]{2,14}的[\u4e00-\u9fff]", r): return f"{rl.group(0)[-2:]}，{r[:2]}"
    if 2 <= len(l) <= 14 and not l.endswith(("的", "了", "着", "过", "是", "有")) and re.match(r"^(?:讨伐|斩杀|描绘|记载|供奉|歌颂|崇拜|封印|镇压|率领|统领|建造|留下|写下)的[\u4e00-\u9fff]{2}", r): return f"{l[-2:]}，{r[:3]}"
    if _MP_TITLE_L.search(l) and _MP_TITLE_R.match(r): return f"{l[-2:]}，{r[:2]}"
    if vm := _MP_VERB_L.search(l):
        skip_q = bool(re.match(r"^只(?:要|有|是|能|会|剩|需|看|在|靠|管|不过)", r)) or (vm.group(0) == "点" and bool(re.search(r"[一二两三四五六七八九十半几整零\d]点$", l))) or bool(re.match(r"^一次(?:讲清|打通|说清|说完|看懂|搞定|搞懂|理清|摸清|学会|解决|读懂|记牢|查清)", r))
        if not skip_q and (qm := _MP_QUANT_R.match(r)): return f"{vm.group(0)}，{qm.group(0)}"
        if (len(vm.group(0)) >= 2 or vm.group(0) in "点洗喝吃泡煮贴戴查测") and not re.match(r"^只(?:要|有|是|能|会|剩|需|看|在|靠|管|不过)", r) and (dm := _MP_OBJ_R.match(r)) and not (vm.group(0) == "看" and r.startswith("水")): return f"{vm.group(0)}，{dm.group(0)}"
    return None

def _in_book_title_comma(left: str, right: str) -> bool:
    ob, cb_l, cb_r, ob_r = left.rfind("《"), left.rfind("》"), right.find("》"), right.find("《")
    return ob > cb_l and cb_r != -1 and (ob_r == -1 or cb_r < ob_r)

def _explicit_term_set(protected_terms: list[str] | None) -> set[str] | frozenset[str]:
    if not protected_terms:
        return _BASE_EXPLICIT_TERMS
    return _BASE_EXPLICIT_TERMS | {t.strip() for t in protected_terms if t and len(t.strip()) >= 2}

def detect_mid_word_punctuation_splits(text: str, protected_terms: list[str] | None = None) -> list[dict[str, Any]]:
    plain = strip_annotations(text or "")
    if "，" not in plain: return []
    explicit, viols = _explicit_term_set(protected_terms), []
    for m in re.finditer(r"—+，—+|，——+|——+，", plain):
        viols.append({"word": "——", "kind": "emdash_comma_collision", "snippet": plain[max(0, m.start() - 5):min(len(plain), m.end() + 5)], "comma_index_in_sentence": 0})
    for sent in re.split(r"[。！？；：、\n]+|——+", plain):
        parts = sent.split("，") if "，" in sent else []
        if len(parts) < 2 or cjk_count("".join(parts)) < 2: continue
        unsplit = "".join(parts); spans, off = iter_protected_word_spans(unsplit, protected_terms), 0
        for idx in range(len(parts) - 1):
            lp, rp = parts[idx], parts[idx + 1]; off += len(lp)
            if not (lp and rp and CJK_CHAR_RE.match(lp[-1]) and CJK_CHAR_RE.match(rp[0])): continue
            snip = f"{lp[-6:]}，{rp[:6]}"
            if enc := starts_with_bare_enclitic(rp): viols.append({"word": f"{lp[-1:]}{enc}", "kind": "enclitic_comma_split", "snippet": snip, "comma_index_in_sentence": idx}); continue
            if proc := ends_with_dangling_proclitic(lp, rp, is_comma_boundary=True): viols.append({"word": proc, "kind": "proclitic_comma_split", "snippet": snip, "comma_index_in_sentence": idx}); continue
            hw = next((sf for s, e, sf in spans if s < off < e and _boundary_leaves_dangling_chars(unsplit[:off], unsplit[off:], sf, explicit, protected_terms, span_start=s, span_end=e, cut_offset=off, unsplit_spans=spans)), None)
            if hw and not _is_ghost_cross_comma_merge(hw, lp, rp, explicit):
                if not _in_book_title_comma(lp, rp): viols.append({"word": hw, "kind": "mid_word_comma_split", "snippet": snip, "comma_index_in_sentence": idx})
                continue
            if ph := detect_mid_phrase_comma_split(lp, rp): viols.append({"word": ph, "kind": "mid_phrase_comma_split", "snippet": snip, "comma_index_in_sentence": idx})
    return viols

def _source_has_stop(source_plain: str, left: str, right: str, stop_rx: str) -> bool:
    if not source_plain: return False
    lt = re.sub(r"[\s，。！？；：、“”‘’《》（）—…]+$", "", left)[-4:]
    rh = re.sub(r"^[\s，。！？；：、“”‘’《》（）—…]+", "", right)[:4]
    if not lt or not rh: return stop_rx != r"[。！？；：、—…\s]+"
    if stop_rx == r"[。！？；：、—…\s]+" and (len(lt) < 2 or len(rh) < 2): return False
    if stop_rx != r"[。！？；：、—…\s]+" and (lt + rh) in source_plain: return False
    return bool(re.search(re.escape(lt) + stop_rx + re.escape(rh), source_plain))

def detect_cross_cue_word_splits(cues: list[str], protected_terms: list[str] | None = None, *, source_text: str | None = None) -> list[dict[str, Any]]:
    cleaned = [strip_annotations(str(c or "")).strip() for c in cues if str(c or "").strip()]
    if not cleaned: return []
    explicit, src_p, viols = _explicit_term_set(protected_terms), strip_annotations(source_text) if source_text else "", []
    _hard = lambda a, b: _source_has_stop(src_p, a, b, r"[。！？；：、—…\s]+")
    _any = lambda a, b: _source_has_stop(src_p, a, b, r"[，。！？；：、—…\s]+")
    _cjk_join = lambda a, b: bool(a and b and (CJK_CHAR_RE.match(a[-1]) or a.lower().endswith(("dr", "dr."))) and CJK_CHAR_RE.match(b[0]))
    def _first_split(a: str, b: str, *, allow_persona_first: bool = False) -> str | None:
        if allow_persona_first and (hp := next((sf for s, e, sf in iter_protected_word_spans(a + b, protected_terms) if s < len(a) < e and PERSONA_ROLE_COMPOUND_RE.fullmatch(sf)), None)):
            return hp
        if (enc := starts_with_bare_enclitic(b)) and (not allow_persona_first or not _any(a, b)): return f"{a[-1:]}{enc}"
        if (proc := ends_with_dangling_proclitic(a, b)) and (not allow_persona_first or not _any(a, b)): return proc
        return next((sf for s, e, sf in iter_protected_word_spans(a + b, protected_terms) if s < len(a) < e and _boundary_leaves_dangling_chars(a, b, sf, explicit, protected_terms, span_start=s, span_end=e, cut_offset=len(a))), None)

    for ci, cue in enumerate(cleaned):
        if cue.startswith("——"): viols.append({"kind": "leading_emdash_orphan_cue", "cue_index": ci, "word": "——", "snippet": cue[:10]})
        lines = [ln.strip() for ln in cue.splitlines() if ln.strip()]
        if len(lines) < 2 or (len(lines) == 2 and cjk_count(lines[0]) > 0 and cjk_count(lines[1]) == 0): continue
        for li in range(len(lines) - 1):
            la, lb = lines[li], lines[li + 1]
            if _cjk_join(la, lb) and not _hard(la, lb) and (hit := _first_split(la, lb)):
                viols.append({"kind": "intra_cue_word_split", "cue_index": ci, "word": hit, "snippet": f"{la[-6:]}/{lb[:6]}"})
    prim = [(ci, cue.splitlines()[0].strip()) for ci, cue in enumerate(cleaned) if cue.splitlines() and cjk_count(cue.splitlines()[0]) > 0]
    for idx in range(len(prim) - 1):
        ia, la = prim[idx]; ib, lb = prim[idx + 1]
        la_c, lb_c = re.sub(r"——+$", "", la).rstrip(), re.sub(r"^——+", "", lb).lstrip()
        if ib != ia + 1 or la_c == lb_c or not _cjk_join(la_c, lb_c) or _hard(la_c, lb_c): continue
        if (ms := re.search(r"[，：；]([\u4e00-\u9fff]{1,4})$", la_c)) and ((src_p and not _any(ms.group(1), lb_c)) or (not src_p and (len(ms.group(1)) <= 2 or starts_with_bare_enclitic(lb_c) or ends_with_dangling_proclitic(ms.group(1), lb_c)))):
            viols.append({"kind": "mid_cue_comma_stub", "cue_pair": [ia, ib], "word": ms.group(1) + lb_c[:2], "snippet": f"{la_c[-7:]}/{lb_c[:6]}"}); continue
        if hit := _first_split(la_c, lb_c, allow_persona_first=True):
            viols.append({"kind": "cross_cue_word_split", "cue_pair": [ia, ib], "word": hit, "snippet": f"{la_c[-6:]}/{lb_c[:6]}"})
    return viols

def _is_safe_de_comma(left: str, right: str) -> bool:
    if not left.endswith("的"): return True
    l, r = left.strip(), right.lstrip()
    return bool(re.search(r"(是肯定的|是一样的|是对的|是错的|是真的|是假的|正常的|常见的|安全的|必要的|病毒性的|细菌性的|怎样长的|怎样的)$", l) or (re.search(r"有[^，。！？；：]{1,16}的$", l) and r.startswith(("有", "也有", "还有", "却", "全", "都"))) or re.match(r"^(因为|所以|而且|并且|但是|但|可|不过|而是|反而|否则|如果|若|虽|哪怕|只要|除非|同时|尤其|甚至|于是|因此|或者|以及|不仅|不但|虽然|尽管|只是|就是|也是|都是|才是|多是|往往|通常|一般|其实|最好|干脆|直接|尽量|务必|千万|请|别|不要|不用|不必|不能|需要|应该|应当|必须|可以|可能|还会|还要|还有|还能|仍|才|就|都|也|从而|结果|偏偏|居然|竟然|等[\u4e00-\u9fff]*后|要先|要防|这|那|它|你|我|他|是)", r))

def _creates_mechanical_mid_phrase_comma(left: str, right: str = "") -> bool:
    l = left.strip()
    return bool(re.search(r"(一[件针朵只颗根条匹袋双顶面株棵座支台套份幅扇道处]|长达|干脆|用水)$", l) or starts_with_bare_enclitic(right) or ends_with_dangling_proclitic(l, right, is_comma_boundary=True) or re.search(r"(?:竟然|居然|突然|简直|偏偏|直接|专门|根本不是|并不是|绝不是|全是|诱发|学会|看着|看到|望着|听着|逼出了|造出了|写出了|干了|搭起一座|谁敢偷学就)$", l) or (right and detect_mid_phrase_comma_split(l, right) is not None))

def split_zh_clause_word_safe(clause: str, protected_terms: list[str] | None = None, *, max_cjk: int = 24) -> str:
    if cjk_count(clause) <= max_cjk or (_get_jieba_tokenizer() is None and cjk_count(clause) <= 26): return clause
    spans, n, mid, best_p, best_s = iter_protected_word_spans(clause, protected_terms), len(clause), len(clause) / 2.0, -1, -1e9
    for pos in range(4, n - 4):
        if _inside_any_span(pos, spans): continue
        l, r = clause[:pos], clause[pos:]
        lc, rc = cjk_count(l), cjk_count(r)
        if lc < 5 or rc < 5 or l[-1] in "，。！？；：“《（—" or r[0] in "，。！？；：、”》）—" or l.endswith(("以及", "与", "和", "及")) or _has_unbalanced_pairs(l) or _has_unbalanced_pairs(r) or not _is_safe_de_comma(l, r) or _creates_mechanical_mid_phrase_comma(l, r):
            continue
        sc = -abs(pos - mid) * 1.15 + (28.0 if lc <= max_cjk else 0.0) + (28.0 if rc <= max_cjk else 0.0) + (34.0 if l[-1] == "、" else 0.0)
        sc += next((18.0 if len(t) >= 2 else 11.0 for t in SAFE_BREAK_BEFORE if r.startswith(t)), 0.0)
        if l[-1] in SAFE_BREAK_AFTER and not l.endswith("的") and starts_with_bare_enclitic(r) is None: sc += 12.0
        if l[-1] == "了" and starts_with_bare_enclitic(r) is None and not r.startswith("解"): sc += 10.0
        if sc > best_s: best_s, best_p = sc, pos
    return clause if best_p < 0 else f"{split_zh_clause_word_safe(clause[:best_p].rstrip('、'), protected_terms, max_cjk=max_cjk)}，{split_zh_clause_word_safe(clause[best_p:].lstrip('、'), protected_terms, max_cjk=max_cjk)}"

def normalize_zh_punctuation_anomalies(text: str) -> str:
    if not text: return text
    for pat, rep in ((r"—+\s*，\s*—+", "——"), (r"[，；]\s*(——+)", r"\1"), (r"(——+)\s*[，；]", r"\1"), (r"([吗呢])；", r"\1？"), (r"的；\s*(?=(?:恰恰是|正是|却是|就是|才是))", "的，")):
        text = re.sub(pat, rep, text)
    return text

_URL_MASK_RE = re.compile(r"https?://\S+")
_LATEX_AUDIT_RE = re.compile(r"\$[^$\n]*(?:\^\{[^}]+\}|\\times)[^$\n]*\$|[A-Za-z0-9.]+\^\{[^}]+\}")
_DOUBLE_PUNCT_AUDIT_RE = re.compile(r"，{2,}|。{2,}|、{2,}|；{2,}|：{2,}|？{2,}|！{2,}|[，、][。！？；：]|[。！？；：][，、；：]+|[？！]。|。[？！]|—+，—+|，——+|——+，")

def _normalize_latex_exponents(text: str) -> str:
    if not text or ("^" not in text and "\\times" not in text): return text
    for pat, fn in (
        (r"\$\s*(\d+(?:\.\d+)?)\s*\\times\s*(\d+(?:\.\d+)?)\s*\^\s*\{\s*(-?)(\d+)\s*\}\s*\$", lambda m: f"{m.group(1)}×{m.group(2)}的{'负' if m.group(3) else ''}{m.group(4)}次方"),
        (r"\$\s*(\d+(?:\.\d+)?)\s*\\times\s*(\d+(?:\.\d+)?)\s*\$", lambda m: f"{m.group(1)}×{m.group(2)}"),
        (r"\$\s*(\d+(?:\.\d+)?)\s*\^\s*\{\s*(-?)(\d+)\s*\}\s*\$", lambda m: f"{m.group(1)}的{'负' if m.group(2) else ''}{m.group(3)}次方"),
        (r"(\d+(?:\.\d+)?)\s*\^\s*\{\s*(-?)(\d+)\s*\}", lambda m: f"{m.group(1)}的{'负' if m.group(2) else ''}{m.group(3)}次方"),
    ):
        text = re.sub(pat, fn, text)
    return text

def _collapse_double_punctuation(text: str) -> str:
    if not text: return text
    for pat, rep in ((r"([，。、；：？！])\1+", r"\1"), (r"[，、]([。！？；：])", r"\1"), (r"([。！？；：])[，、；：]+", r"\1"), (r"([？！])。", r"\1"), (r"。([？！])", r"\1")):
        text = re.sub(pat, rep, text)
    return text

def heal_zh_spoken_text(text: str, protected_terms: list[str] | None = None, *, max_cjk: int = 38, insert_commas: bool = False, allow_long_clause_split: bool = True) -> str:
    plain = heal_tts_broken_commas(normalize_zh_punctuation_anomalies(strip_annotations(text or "").strip()))
    if not plain or cjk_count(plain) == 0: return plain
    explicit, rebuilt = _explicit_term_set(protected_terms), []
    for tok in re.split(r"([。！？；：\n]+|——+)", plain):
        if not tok or re.fullmatch(r"[。！？；：\n]+|——+", tok): rebuilt.append(tok); continue
        if "，" in tok:
            parts = tok.split("，"); unsplit = "".join(parts); spans = iter_protected_word_spans(unsplit, protected_terms); merged, off = [parts[0]], 0
            for idx in range(len(parts) - 1):
                off += len(parts[idx]); nxt_p, cur_l = parts[idx + 1], merged[-1]
                mid_w = False
                if not _in_book_title_comma(cur_l, nxt_p):
                    if cur_l and nxt_p and CJK_CHAR_RE.match(cur_l[-1]) and CJK_CHAR_RE.match(nxt_p[0]):
                        mid_w = any(s < off < e and _boundary_leaves_dangling_chars(unsplit[:off], unsplit[off:], sf, explicit, protected_terms, span_start=s, span_end=e, cut_offset=off, unsplit_spans=spans) and not _is_ghost_cross_comma_merge(sf, cur_l, nxt_p, explicit) for s, e, sf in spans)
                    mid_w = mid_w or (cur_l.endswith("的") and not _is_safe_de_comma(cur_l, nxt_p)) or _creates_mechanical_mid_phrase_comma(cur_l, nxt_p)
                if mid_w: merged[-1] = cur_l + nxt_p
                else: merged.append(nxt_p)
            healed = [split_zh_clause_word_safe(cl, protected_terms, max_cjk=max_cjk) if insert_commas else (split_zh_clause_word_safe(cl, protected_terms, max_cjk=min(max_cjk, 38)) if allow_long_clause_split and cjk_count(cl) > 42 else cl) for cl in merged if cl]
            rebuilt.append("，".join(healed))
        else:
            rebuilt.append(split_zh_clause_word_safe(tok, protected_terms, max_cjk=max_cjk) if insert_commas else (split_zh_clause_word_safe(tok, protected_terms, max_cjk=min(max_cjk, 38)) if allow_long_clause_split and cjk_count(tok) > 42 else tok))
    return _collapse_double_punctuation(re.sub(r"([，。！？；：])\s+([，。！？；：])", r"\1\2", "".join(rebuilt)))

def _restore_inline_annotations(old_annotated: str, healed_plain: str) -> str:
    if not ANNOTATION_RE.search(old_annotated): return healed_plain
    if strip_annotations(old_annotated) == healed_plain: return old_annotated
    res, cur = healed_plain, 0
    for m in ANNOTATION_RE.finditer(old_annotated):
        pos = res.find(m.group(1), cur)
        if pos < 0: return old_annotated
        res = res[:pos] + m.group(0) + res[pos + len(m.group(1)):]; cur = pos + len(m.group(0))
    return res if strip_annotations(res) == healed_plain else old_annotated

def heal_copy_text_safe(text: str, protected_terms: list[str] | None = None) -> str:
    if not text: return text
    out = []
    for raw_ln in text.splitlines(keepends=True):
        nl = "\r\n" if raw_ln.endswith("\r\n") else ("\n" if raw_ln.endswith("\n") else "")
        body = raw_ln[:-len(nl)] if nl else raw_ln
        if not body.strip(): out.append(raw_ln); continue
        lws, tws = body[:len(body) - len(body.lstrip(" \t"))], body[len(body.rstrip(" \t")):]
        core = body[len(lws):len(body) - len(tws) if tws else len(body)]
        urls: list[str] = []
        cm = _normalize_latex_exponents(_URL_MASK_RE.sub(lambda m: (urls.append(m.group(0)) or f"__OPLURL{len(urls) - 1}__"), core))
        has_ann = bool(ANNOTATION_RE.search(cm)); plain_in = strip_annotations(cm) if has_ann else cm
        hp = heal_zh_spoken_text(plain_in, protected_terms, insert_commas=False, allow_long_clause_split=False) if cjk_count(plain_in) > 0 else _collapse_double_punctuation(normalize_zh_punctuation_anomalies(plain_in))
        co = _restore_inline_annotations(cm, hp) if has_ann else hp
        for idx, u in enumerate(urls): co = co.replace(f"__OPLURL{idx}__", u)
        out.append(f"{lws}{co}{tws}{nl}")
    return "".join(out)

def audit_copy_text_defects(text: str, protected_terms: list[str] | None = None) -> list[dict[str, Any]]:
    if not text: return []
    defects: list[dict[str, Any]] = []
    for ln_no, raw_ln in enumerate(text.splitlines(), 1):
        line = _URL_MASK_RE.sub("", raw_ln).strip()
        if not line: continue
        defects.extend({**v, "line": ln_no} for v in detect_mid_word_punctuation_splits(line, protected_terms))
        for rx, kind, skip_em in ((re.compile(r"、大，汗"), "mid_phrase_comma_split", False), (_LATEX_AUDIT_RE, "latex_exponent", False), (_DOUBLE_PUNCT_AUDIT_RE, "double_punctuation", True)):
            for m in rx.finditer(line):
                if not (skip_em and "—" in m.group(0)): defects.append({"kind": kind, "word": m.group(0), "snippet": line[max(0, m.start() - 6):min(len(line), m.end() + 6)], "line": ln_no})
        defects.extend({**x, "kind": "duplicate_word_stutter", "line": ln_no} for x in detect_duplicate_word_stutters(line))
        defects.extend({**x, "kind": "common_typo", "line": ln_no} for x in detect_common_typos(line))
    return defects

def _split_single_unpunctuated_cue(clause: str, protected_terms: list[str] | None, max_units: float) -> list[str]:
    clause = clause.strip().strip("，；： ")
    if not clause: return []
    if display_char_units(clause) <= max_units: return [clause]
    spans, n, mid, bp, bs = iter_protected_word_spans(clause, protected_terms), len(clause), len(clause) / 2.0, -1, -1e9
    for pos in range(3, n - 3):
        if _inside_any_span(pos, spans): continue
        a, b = clause[:pos].strip(" ，、"), clause[pos:].strip(" ，、")
        if len(a) < 3 or len(b) < 3 or _has_unbalanced_pairs(a) or _has_unbalanced_pairs(b) or a[-1] in "《“‘（([—" or b[0] in "》”’），。！？、：；,.!?;:])]—" or starts_with_bare_enclitic(b) or ends_with_dangling_proclitic(a, b) or a.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET or b.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET or detect_cross_cue_word_splits([a, b], protected_terms, source_text=clause):
            continue
        sc = -abs(pos - mid) * 1.2 + (26.0 if display_char_units(a) <= max_units else 0.0) + (26.0 if display_char_units(b) <= max_units else 0.0) + (8.0 if cjk_count(a) >= 5 and cjk_count(b) >= 5 else 0.0) + next((16.0 if len(t) >= 2 else 10.0 for t in SAFE_BREAK_BEFORE if b.startswith(t)), 0.0) + (10.0 if a[-1] in ("的", "了", *SAFE_BREAK_AFTER) and starts_with_bare_enclitic(b) is None else 0.0)
        if sc > bs: bs, bp = sc, pos
    return [clause] if bp <= 0 else _split_single_unpunctuated_cue(clause[:bp], protected_terms, max_units) + _split_single_unpunctuated_cue(clause[bp:], protected_terms, max_units)

def _unwrap_outer_pair(text: str, pairs: tuple[tuple[str, str], ...], min_len: int = 3, strip_stop: bool = False) -> str:
    s = (text or "").strip()
    if len(s) < min_len: return s
    for o, c in pairs:
        if s[0] == o and s[-1] == c:
            if o == c:
                if s.count(o) != 2: continue
            else:
                d = 0
                if any((d := d + (1 if ch == o else (-1 if ch == c else 0))) == 0 and i < len(s) - 1 for i, ch in enumerate(s)) or d != 0: continue
            inner = s[1:-1].strip()
            if strip_stop and inner.endswith("。"): inner = inner[:-1].strip()
            if inner: return inner
    return s

def _split_embedded_overlong_parens(line: str, max_units: float) -> list[str] | None:
    if len(line) < 6 or display_char_units(line) <= max_units: return None
    pairs, i, n = {"（": "）", "(": ")"}, 0, len(line)
    while i < n:
        if line[i] in pairs:
            o, c, d, j = line[i], pairs[line[i]], 1, i + 1
            while j < n and d > 0: d += (1 if line[j] == o else (-1 if line[j] == c else 0)); j += 1
            if d == 0:
                inner = line[i + 1:j - 1].strip()
                if inner and (display_char_units(inner) > max_units or any(p in inner for p in "，。！？；：")):
                    parts = [p for p in (line[:i].strip(" ，；：、"), line[i:j].strip(), line[j:].strip(" ，；：、。！？")) if p]
                    if len(parts) >= 2 and all(not _has_unbalanced_pairs(p) for p in parts): return parts
                i = j; continue
        i += 1
    return None

def split_zh_cues_word_safe(line: str, protected_terms: list[str] | None = None, *, max_units: float = 20.8) -> list[str]:
    line = re.sub(r"^——+\s*", "", normalize_zh_punctuation_anomalies(line.strip()).strip("，；： "))
    if not line: return []
    if display_char_units(line) <= max_units and "——" not in line: return [line]
    unw = _unwrap_outer_pair(line, (("（", "）"), ("(", ")")))
    if unw != line: return split_zh_cues_word_safe(unw, protected_terms, max_units=max_units)
    for parts in (_split_embedded_overlong_parens(line, max_units), [p.strip(" ，；：") for p in re.split(r"[。！？；：]+|——+", line) if p.strip(" ，；：")]):
        if parts and len(parts) >= 2 and all(not _has_unbalanced_pairs(p) for p in parts):
            return [x for p in parts for x in split_zh_cues_word_safe(p, protected_terms, max_units=max_units)]
    if "，" in line:
        merged: list[str] = []
        for rc in (c.strip() for c in line.split("，") if c.strip()):
            if merged and (_has_unbalanced_pairs(merged[-1]) or detect_cross_cue_word_splits([merged[-1], rc], protected_terms)): merged[-1] = f"{merged[-1]}，{rc}"
            else: merged.append(rc)
        if len(merged) >= 2:
            exp = [(pc, len(pcs) == 1) for mc in merged for pcs in [_split_single_unpunctuated_cue(mc, protected_terms, max_units)] for pc in pcs]
            packed, i = [], 0
            while i < len(exp):
                ct, cw = exp[i]
                if cw and i + 1 < len(exp) and exp[i + 1][1] and (cjk_count(ct) <= 5 or cjk_count(exp[i + 1][0]) <= 5) and display_char_units(f"{ct}，{exp[i + 1][0]}") <= max_units:
                    packed.append(f"{ct}，{exp[i + 1][0]}"); i += 2; continue
                packed.append(ct); i += 1
            return packed
    return _split_single_unpunctuated_cue(line, protected_terms, max_units)

def resolve_language_badge(seg_lang: str, doc_default_lang: str = "zh") -> str:
    s, d = (seg_lang or "").strip().lower(), (doc_default_lang or "zh").strip().lower()
    if not s or (s.startswith("zh") and s != "zh-yue") or (d in ("en", "en-us", "en-gb") and s in ("en", "en-us", "en-gb")) or (d in ("yue", "zh-yue", "cantonese") and s in ("yue", "zh-yue", "cantonese")):
        return ""
    ent = LANGUAGE_BADGE_REGISTRY.get(s) or LANGUAGE_BADGE_REGISTRY.get(s.split("-")[0])
    return f"{ent[0]} · {ent[1]}" if ent else ""

def _is_chinese_or_yue_unit(lang_code: str, raw_text: str = "", *, has_explicit_unit_lang: bool = False) -> bool:
    prim = (lang_code or "").strip().lower().split("-")[0]
    if prim in ("zh", "cmn", "yue", "cantonese"): return True
    if has_explicit_unit_lang and prim: return False
    return not bool(re.search(r"[\u3040-\u30ff\uac00-\ud7af]", raw_text or "")) and cjk_count(raw_text or "") > 0

def unwrap_full_sentence_outer_quotes(text: str) -> str:
    return _unwrap_outer_pair(text, (("“", "”"), ('"', '"')), min_len=5, strip_stop=True)

def strip_inline_language_prefix(text: str, *, unwrap_outer_quotes: bool = True) -> str:
    s = (text or "").strip()
    if not s: return s
    st = KNOWN_INLINE_LANG_PREFIX_RE.sub("", s).strip()
    return (unwrap_full_sentence_outer_quotes(st) if unwrap_outer_quotes else st) or s

def fold_zh_verbatim_key(text: str) -> str:
    return re.sub(r"[\s，。！？；：、“”‘’「」『』《》（）()\[\]【】—…·,.!?;:'\"\-]+", "", strip_annotations(text or "")).lower()

def is_zh_cues_verbatim(spoken_text: str, cues_or_caption: list[str] | str) -> bool:
    return fold_zh_verbatim_key(spoken_text) == fold_zh_verbatim_key("".join(str(x) for x in cues_or_caption) if isinstance(cues_or_caption, list) else str(cues_or_caption or ""))

def fold_latin_tokens(text: str, *, strip_trailing_citation: bool = False) -> str:
    s = strip_annotations(text or "").strip()
    if strip_trailing_citation: s = re.sub(r"\s*\([^()\n]{1,50}\)\s*[.!?…]*$", "", s)
    s = "".join(ch for ch in unicodedata.normalize("NFKD", s.translate(_SPECIAL_LATIN_FOLD_MAP)) if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", s.lower())

def is_latin_subtext_verbatim(spoken_text: str, subtexts: list[str] | str) -> bool:
    sp = strip_annotations(spoken_text or "").strip()
    if not sp or _NON_LATIN_FOREIGN_SCRIPT_RE.search(sp) or cjk_count(sp) > 0 or not re.search(r"[A-Za-z]", sp): return True
    joined = " ".join(str(x).strip() for x in subtexts if str(x).strip()) if isinstance(subtexts, list) else str(subtexts or "").strip()
    f_sp = fold_latin_tokens(sp)
    return not f_sp or f_sp == fold_latin_tokens(joined) or ("(" not in sp and f_sp == fold_latin_tokens(joined, strip_trailing_citation=True))

def is_alphabetic_subtext_verbatim(spoken_text: str, subtexts: list[str] | str, *, lang: str = "") -> bool:
    sp = strip_annotations(spoken_text or "").strip()
    if not sp or cjk_count(sp) > 0: return True
    if not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", sp): return is_latin_subtext_verbatim(spoken_text, subtexts)
    joined = " ".join(str(x).strip() for x in subtexts if str(x).strip()) if isinstance(subtexts, list) else str(subtexts or "").strip()
    if not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", joined): return True
    _f = lambda s, sc=False: "".join(ch for ch in unicodedata.normalize("NFKC", (re.sub(r"\s*\([^()\n]{1,50}\)\s*[.!?…]*$", "", strip_annotations(s).strip()) if sc else strip_annotations(s).strip()).lower()) if ch.isalnum())
    f_sp = _f(sp)
    return not f_sp or f_sp == _f(joined) or ("(" not in sp and f_sp == _f(joined, True))

def _split_quote_aware_zh_sentences(line: str) -> list[str]:
    parts, buf, opens, n, i = [], [], {"“": "”", "‘": "’", "《": "》", "「": "」", "『": "』", "（": "）", "(": ")"}, len(line), 0
    closers, stk = set(opens.values()), []
    while i < n:
        ch = line[i]
        if ch in opens: stk.append(opens[ch])
        elif ch in closers and stk and stk[-1] == ch: stk.pop()
        if not stk and ch in "。！？；：":
            while i + 1 < n and line[i + 1] in "。！？；：”’」』》）)":
                i += 1
                if line[i] in "”’」』》）)": buf.append(line[i])
            if seg := "".join(buf).strip(" ，；："): parts.append(seg)
            buf = []
        elif not stk and line[i:i + 2] == "——":
            while i + 1 < n and line[i + 1] == "—": i += 1
            if seg := "".join(buf).strip(" ，；：—"): parts.append(seg)
            buf = []
        else: buf.append(ch)
        i += 1
    if tail := "".join(buf).strip(" ，；："): parts.append(tail)
    return parts

def heal_zh_cues_list(cues: list[str], protected_terms: list[str] | None = None, *, source_text: str | None = None, min_cues: int = 1, max_units: float = 20.8, enforce_verbatim: bool = True) -> list[str]:
    cleaned = [y for c in cues if (y := re.sub(r"^——+\s*", "", str(c).strip()))]
    if not cleaned and not (source_text and enforce_verbatim): return cleaned
    verb_ok = is_zh_cues_verbatim(source_text, cleaned) if (source_text and enforce_verbatim) else True
    if verb_ok and cleaned and not detect_cross_cue_word_splits(cleaned, protected_terms, source_text=source_text) and all(display_char_units(c) <= max_units + 0.5 for c in cleaned) and not any(str(c).strip().startswith("——") for c in cues if str(c).strip()) and len(cleaned) >= min_cues:
        return cleaned
    if source_text:
        src_p = re.sub(r"[。]+(?=[”’」』]?$)", "", strip_annotations(source_text).strip())
        if (src_cjk := "".join(CJK_CHAR_RE.findall(src_p))) and (src_cjk == "".join(CJK_CHAR_RE.findall("".join(cleaned))) or enforce_verbatim):
            eu, qs = min(max_units, 20.4) if not verb_ok else max_units, _split_quote_aware_zh_sentences(src_p)
            rebuilt = [x for q in qs for x in split_zh_cues_word_safe(q, protected_terms, max_units=eu)] if (len(qs) >= 2 and all(not _has_unbalanced_pairs(p) for p in qs)) else split_zh_cues_word_safe(src_p.rstrip("。"), protected_terms, max_units=eu)
            if len(rebuilt) == 1 and len(rebuilt) < min_cues: rebuilt = split_zh_cues_word_safe(rebuilt[0], protected_terms, max_units=max(9.5, display_char_units(rebuilt[0]) * 0.58))
            if rebuilt and (enforce_verbatim or not detect_cross_cue_word_splits(rebuilt, protected_terms, source_text=source_text)):
                return [y for x in rebuilt for y in split_zh_cues_word_safe(x, protected_terms, max_units=min(max_units, 20.2))] if any(display_char_units(x) > max_units + 0.5 for x in rebuilt) else rebuilt
    if not cleaned: return cleaned
    merged = [cleaned[0]]
    for nxt in cleaned[1:]:
        if detect_cross_cue_word_splits([merged[-1], nxt], protected_terms, source_text=source_text): merged[-1] += nxt
        else: merged.append(nxt)
    final = [x for it in merged for x in split_zh_cues_word_safe(it, protected_terms, max_units=max_units)]
    return split_zh_cues_word_safe(final[0], protected_terms, max_units=max(9.5, display_char_units(final[0]) * 0.58)) if len(final) == 1 and len(final) < min_cues else final

_POLY_BOUND_TOK = None
_ASPECT_ZHE = frozenset({"着重", "着手", "着陆"})
_ZHUO_ZHONG_BLK = re.compile(r"^(?:力|达|量|物|压|甲|心|担|任|伤|病|罪|锤|拳|炮|装|型|度|大|要|点|症|灾|金|礼|荷|负|创|复|建|新|叠|塑|组|演|逢|现|返|启|申|温|播|影|的)")
_ZHUO_SHOU_BLK = frozenset("机里中心背掌腕指臂脚推电套帕杖环表链")
_POLY_BOUND_WORDS = tuple("重达 重甲 重荷 重负 重锤 重拳 重炮 重装 重罪 重担 重任 重感冒 手推车 大宛 良马 体重 头围 提供 神秘 色彩 强调 手机 手指 重力 陆上 宿命 看着 盯着 捧着 顺着 抬着 顶着 封存着 户外 野外 城内 行走 行动 下咽 长没长 长不长 干不干 结不结实 有益菌群 脚踝泵 踝泵 菌群".split())

def _tokenize_for_polyphone_boundary(plain: str) -> list[tuple[str, int, int]]:
    global _POLY_BOUND_TOK
    if jieba is None or not plain: return []
    if _POLY_BOUND_TOK is None:
        tok = jieba.Tokenizer(); tok.initialize()
        if hasattr(tok, "del_word"): tok.del_word("宛良马")
        for w in _POLY_BOUND_WORDS: tok.add_word(w, freq=5000)
        _POLY_BOUND_TOK = tok
    return list(_POLY_BOUND_TOK.tokenize(plain, HMM=False))

def _is_polyphone_cross_boundary(plain: str, idx: int, end: int, phrase: str, toks: list[tuple[str, int, int]]) -> bool:
    if (g := _LEXICON_BLOCK_GUARDS.get(phrase)) and ((g[0] and g[0].search(plain[:idx])) or (g[1] and g[1].match(plain[end:]))): return True
    if any((s < idx < e < end) or (idx < s < end < e) for _, s, e in toks): return True
    if phrase in _ASPECT_ZHE and (idx > 0 and plain[idx - 1:idx] in "抬顶举看盯捧顺推背扛抱拿握摸贴按沿踩踏伏趴靠" or (phrase == "着重" and _ZHUO_ZHONG_BLK.match(plain[end:])) or (phrase == "着手" and plain[end:end + 1] in _ZHUO_SHOU_BLK)): return True
    return phrase == "供给" and idx > 0 and plain[idx - 1:idx] == "提"

def _flatten_annotations(tts_text: str) -> tuple[str, list[tuple[bool, str, int, int, int, str, str]]]:
    segs, parts, plen, last = [], [], 0, 0
    for m in ANNOTATION_RE.finditer(tts_text):
        if m.start() > last:
            s = tts_text[last:m.start()]; segs.append((False, s, m.start() - len(s), m.start(), plen, "", "")); parts.append(s); plen += len(s)
        w = m.group(1); segs.append((True, m.group(0), m.start(), m.end(), plen, w, m.group(2))); parts.append(w); plen += len(w); last = m.end()
    if last < len(tts_text):
        s = tts_text[last:]; segs.append((False, s, last, len(tts_text), plen, "", "")); parts.append(s)
    return "".join(parts), segs

def strip_boundary_corrupted_polyphone_annotations(tts_text: str) -> tuple[str, int]:
    if not tts_text or "<" not in tts_text or cjk_count(tts_text) == 0: return tts_text, 0
    plain, segs = _flatten_annotations(tts_text)
    toks, out, n = _tokenize_for_polyphone_boundary(plain), [], 0
    for is_ann, raw, _, _, pst, w, py in segs:
        if is_ann and AUTO_ANNOTATE_POLYPHONES.get(w) == py and _is_polyphone_cross_boundary(plain, pst, pst + len(w), w, toks): out.append(w); n += 1
        else: out.append(raw)
    return ("".join(out), n) if n else (tts_text, 0)

def find_unannotated_high_risk_polyphones(tts_text: str) -> list[dict[str, str]]:
    if not tts_text or cjk_count(tts_text) == 0: return []
    plain, segs = _flatten_annotations(tts_text)
    covered, toks, hits = [False] * len(plain), _tokenize_for_polyphone_boundary(plain), []
    for is_ann, _, _, _, pst, w, _ in segs:
        if is_ann:
            for k in range(pst, pst + len(w)): covered[k] = True
    for rule in _POLYPHONE_CONTEXT_RULES:
        if not rule["auto_annotate"]: continue
        for m in rule["regex"].finditer(plain):
            if m.start() < m.end() and not any(covered[m.start():m.end()]):
                hits.append({"phrase": m.group(0), "expected_pinyin": rule["pinyin"], "suggestion": f"<{m.group(0)}|{rule['pinyin']}>", "note": rule["note"]})
                for k in range(m.start(), m.end()): covered[k] = True
    for phrase, py in AUTO_ANNOTATE_SORTED:
        if phrase not in plain: continue
        t_rel, note, st = phrase.index(POLYPHONE_LEXICON[phrase][1]), POLYPHONE_LEXICON[phrase][3], 0
        while (idx := plain.find(phrase, st)) >= 0:
            en = idx + len(phrase)
            if _is_polyphone_cross_boundary(plain, idx, en, phrase, toks): st = idx + 1; continue
            if not covered[idx + t_rel]:
                hits.append({"phrase": phrase, "expected_pinyin": py, "suggestion": f"<{phrase}|{py}>", "note": note})
                for k in range(idx, en): covered[k] = True
            st = en
    return hits

def annotate_unambiguous_polyphones(tts_text: str) -> tuple[str, int]:
    if not tts_text or cjk_count(tts_text) == 0: return tts_text, 0
    plain, segs = _flatten_annotations(tts_text)
    toks, total = _tokenize_for_polyphone_boundary(plain), 0
    ctx_matches = [
        (m.start(), m.end(), m.group(0), rule["pinyin"])
        for rule in _POLYPHONE_CONTEXT_RULES
        if rule["auto_annotate"]
        for m in rule["regex"].finditer(plain)
        if m.start() < m.end()
    ]
    def _inj(chunk: str, off: int) -> str:
        nonlocal total
        if not chunk or cjk_count(chunk) == 0: return chunk
        apps, taken = [], [False] * len(chunk)
        for ms, me, mtxt, mpy in ctx_matches:
            if ms >= off and me <= off + len(chunk):
                ls, le = ms - off, me - off
                if not any(taken[ls:le]):
                    apps.append((ls, le, mtxt, mpy))
                    for k in range(ls, le): taken[k] = True
        for phrase, py in AUTO_ANNOTATE_SORTED:
            if phrase not in chunk: continue
            st = 0
            while (idx := chunk.find(phrase, st)) >= 0:
                en = idx + len(phrase)
                if _is_polyphone_cross_boundary(plain, off + idx, off + en, phrase, toks): st = idx + 1; continue
                if not any(taken[idx:en]):
                    apps.append((idx, en, phrase, py))
                    for k in range(idx, en): taken[k] = True
                st = en
        if not apps: return chunk
        apps.sort(key=lambda x: x[0]); out, cur = [], 0
        for ls, le, ph, py in apps: out.extend((chunk[cur:ls], f"<{ph}|{py}>")); total += 1; cur = le
        out.append(chunk[cur:]); return "".join(out)
    return "".join(raw if is_ann else _inj(raw, pst) for is_ann, raw, _, _, pst, _, _ in segs), total

def _reconcile_tts_with_healed_text(old_text: str, old_tts: str, new_text: str) -> str:
    if old_tts == old_text or not ANNOTATION_RE.search(old_tts): return new_text
    if strip_annotations(old_tts) == new_text: return old_tts
    res = new_text
    for m in ANNOTATION_RE.finditer(old_tts):
        w, tag = m.group(1), m.group(0)
        if w in res and tag not in res: res = res.replace(w, tag, 1)
    return res if strip_annotations(res) == new_text else new_text

def split_latin_subtext_two(en_text: str) -> tuple[str, str]:
    en = re.sub(r"\s+", " ", (en_text or "").strip()); ws = en.split(" ")
    if len(ws) <= 2: return (en, en) if len(ws) <= 1 else (ws[0], ws[1])
    if len(ws) == 3:
        a1, b1, a2, b2 = f"{ws[0]} {ws[1]}", ws[2], ws[0], f"{ws[1]} {ws[2]}"
        return (a1, b1) if abs(display_char_units(a1) - display_char_units(b1)) <= abs(display_char_units(a2) - display_char_units(b2)) else (a2, b2)
    mid, best_c, best_s = len(en) / 2.0, None, -1e9
    for rx, base in ((r"(?:—|--|[,;:]\s+|\s+-\s+)", 25.0), (r"\s+(?:while|and|but|where|which|that|as|from|into|to|for|with|creating|giving|turning)\s+", 15.0)):
        if base == 15.0 and best_c is not None and max(display_char_units(best_c[0]), display_char_units(best_c[1])) <= 53.0: continue
        for m in re.finditer(rx, en, re.I):
            cut = m.end() if base == 25.0 else m.start()
            l, r = en[:cut].strip(), en[cut:].strip()
            if len(l.split()) >= 2 and len(r.split()) >= 2:
                sc = base - abs(m.start() - mid) * 0.9 + (40.0 if display_char_units(l) <= 53.0 and display_char_units(r) <= 53.0 else 0.0)
                if sc > best_s: best_s, best_c = sc, (l, r)
    if best_c: return best_c
    k = min(range(2, len(ws) - 1), key=lambda i: abs(display_char_units(" ".join(ws[:i])) - display_char_units(" ".join(ws[i:]))))
    return " ".join(ws[:k]), " ".join(ws[k:])

def _split_zh_bilingual_top_two(zh_text: str, protected_terms: list[str] | None, max_u: float = 35.2) -> tuple[str, str]:
    zh = zh_text.strip().rstrip("。"); u = display_char_units(zh)
    parts = split_zh_cues_word_safe(zh, protected_terms, max_units=max(8.0, min(max_u - 0.4, u * 0.56)))
    if len(parts) < 2: parts = split_zh_cues_word_safe(zh, protected_terms, max_units=max(6.5, u * 0.48))
    if len(parts) < 2: return zh, zh
    best_k, best_g = 1, 1e9
    for k in range(1, len(parts)):
        a, b = "，".join(parts[:k]), "，".join(parts[k:])
        if detect_cross_cue_word_splits([a, b], protected_terms): continue
        ua, ub = display_char_units(a), display_char_units(b)
        if (g := (40.0 if ua > max_u else 0.0) + (40.0 if ub > max_u else 0.0) + abs(ua - ub)) < best_g: best_g, best_k = g, k
    return "，".join(parts[:best_k]), "，".join(parts[best_k:])

def normalize_timed_cues_within_limits(cues: list[dict[str, Any]], protected_terms: list[str] | None = None, *, mono_max_units: float = 20.8, bi_primary_max_units: float = 35.2, bi_secondary_max_units: float = 53.0) -> list[dict[str, Any]]:
    out = [dict(c) for c in cues]
    for _ in range(6):
        changed, nxt = False, []
        for c in out:
            zh_t, sub_t = str(c.get("text") or "").strip(), str(c.get("subtext") or "").strip()
            t0 = float(c.get("start", 0.0)); t1 = float(c.get("end", t0 + 1.5)); dur = max(0.20, t1 - t0)
            if sub_t and cjk_count(zh_t) > 0 and cjk_count(sub_t) == 0:
                if (display_char_units(zh_t) > bi_primary_max_units or display_char_units(sub_t) > bi_secondary_max_units) and dur >= 0.32:
                    za, zb = _split_zh_bilingual_top_two(zh_t, protected_terms, max_u=bi_primary_max_units)
                    ea, eb = split_latin_subtext_two(sub_t)
                    if (za != zh_t or ea != sub_t) and za and zb and ea and eb:
                        wa, wb = max(1.0, display_char_units(za) + display_char_units(ea) * 0.65), max(1.0, display_char_units(zb) + display_char_units(eb) * 0.65)
                        tm = min(round(t1 - 0.12, 3), max(round(t0 + 0.12, 3), round(t0 + dur * (wa / (wa + wb)), 3)))
                        nxt.extend(({**c, "start": round(t0, 3), "end": tm, "text": za, "subtext": ea}, {**c, "start": tm, "end": round(t1, 3), "text": zb, "subtext": eb})); changed = True; continue
            elif display_char_units(zh_t) > mono_max_units and dur >= 0.28 and cjk_count(zh_t) > 0:
                parts = split_zh_cues_word_safe(zh_t.rstrip("。"), protected_terms, max_units=mono_max_units - 0.4)
                if len(parts) >= 2:
                    ws = [max(1.0, display_char_units(p)) for p in parts]; wsum, acc = sum(ws), 0.0
                    for i, (ps, wp) in enumerate(zip(parts, ws)):
                        cs = round(t0 + dur * (acc / wsum), 3); acc += wp
                        nxt.append({**c, "start": cs, "end": round(t1, 3) if i == len(parts) - 1 else round(max(cs + 0.10, t0 + dur * (acc / wsum)), 3), "text": ps})
                    changed = True; continue
            nxt.append(c)
        out = nxt
        if not changed: break
    return out

_LATIN_WEAK_TAILS = frozenset("the a an of to in on at by for with from into its his her their our your my this that these those no not dr. st. mr. ms. no. c. ca. vs. vs le la les un une de du des au aux et ou der die das ein eine und im von zu mit el los las del al en con por para".split())
_LATIN_HEADS = frozenset("and but while where which that yet so for or as when until before after because although though whereas from into with by to across through under over between creating giving turning making leaving proving alerting allowing revealing forcing transforming carrying linking".split())

def split_latin_verbatim_chunks(spoken_latin: str, target_weights: list[float] | None = None, *, max_units: float = 51.5) -> list[str]:
    clean = re.sub(r"\s+", " ", strip_annotations(spoken_latin or "").strip())
    if not clean: return []
    words: list[str] = []
    for wr in clean.split(" "):
        if "—" in wr and len(wr) > 3 and not wr.startswith("—") and not wr.endswith("—"):
            sp = wr.split("—"); words.extend([*(x + "—" for x in sp[:-1]), *([sp[-1]] if sp[-1] else [])])
        else: words.append(wr)
    n, tot_u = len(words), display_char_units(" ".join(words))
    ws = [max(1.0, float(w)) for w in target_weights] if target_weights else [1.0] * max(1, int((tot_u + max_units - 2.0) // max(12.0, max_units - 2.5)))
    k = max(1, min(len(ws), n))
    if k == 1: return [" ".join(words)]
    wsum, pref = sum(ws), [0.0]
    for i, w in enumerate(words): pref.append(pref[-1] + display_char_units(w) + (0.55 if i > 0 else 0.0))
    tp, neg = max(1.0, pref[n]), -1e12
    dp, par = [[neg] * (n + 1) for _ in range(k + 1)], [[0] * (n + 1) for _ in range(k + 1)]; dp[0][0] = 0.0
    def _bonus(cut: int) -> float:
        if cut <= 0 or cut >= n: return 0.0
        pw, nw = words[cut - 1], words[cut]; pl, nl = pw.lower().strip("(\"'["), nw.lower().strip("(\"'[")
        return (34.0 if pw.endswith((".", "!", "?", ";", ":", "—", '."', '!"', '?"')) else (24.0 if pw.endswith((",", "--", ',"', "),")) else (14.0 if nl in _LATIN_HEADS else 0.0))) - (85.0 if pl in _LATIN_WEAK_TAILS else 0.0)
    cum = 0.0
    for c in range(1, k + 1):
        cum += ws[c - 1]; t_cum, t_seg = tp * (cum / wsum), tp * (ws[c - 1] / wsum)
        for i in range(c, n - (k - c) + 1):
            bb, pp, bs, bp = (_bonus(i) if c < k else 0.0), (-0.95 * abs(pref[i] - t_cum) if c < k else 0.0), neg, c - 1
            for p in range(c - 1, i):
                if dp[c - 1][p] <= neg * 0.5: continue
                su = display_char_units(" ".join(words[p:i])); ov = max(0.0, su - max_units)
                sc = dp[c - 1][p] + bb + pp + ((-130.0 - 4.5 * ov * ov) if ov > 0 else 0.0) + (-35.0 if (i - p == 1 and su < 5.0 and n >= k * 2) else 0.0) - 0.45 * abs(su - t_seg)
                if sc > bs: bs, bp = sc, p
            dp[c][i], par[c][i] = bs, bp
    cuts, cur = [n], n
    for c in range(k, 0, -1): cur = par[c][cur]; cuts.append(cur)
    cuts.reverse()
    return [" ".join(words[cuts[i]:cuts[i + 1]]) for i in range(k)]

def build_verbatim_bilingual_cues(spoken_latin: str, existing_cues: list[dict[str, Any]] | None = None, protected_terms: list[str] | None = None, *, caption_text: str = "", old_subtext: str = "", bi_primary_max_units: float = 35.0, bi_secondary_max_units: float = 51.5, preserve_trailing_citation: bool = True) -> list[dict[str, Any]]:
    sp = re.sub(r"\s+", " ", strip_annotations(spoken_latin or "").strip())
    items = [dict(x) for x in existing_cues if isinstance(x, dict) and str(x.get("text") or "").strip()] if isinstance(existing_cues, list) and existing_cues else ([{"text": caption_text.strip(), "subtext": old_subtext.strip()}] if caption_text.strip() else [])
    if not items: return [{"text": "", "subtext": ch} for ch in split_latin_verbatim_chunks(sp, None, max_units=bi_secondary_max_units)]
    mc = re.search(r"(\s*\([^()\n]{2,42}\))\s*$", str(items[-1].get("subtext") or old_subtext or "").strip()) if (preserve_trailing_citation and "(" not in sp) else None
    cit = mc.group(1) if mc else ""
    zh_l = [heal_zh_spoken_text(str(it.get("text") or "").strip(), protected_terms, max_cjk=34) if cjk_count(str(it.get("text") or "")) > 0 else str(it.get("text") or "").strip() for it in items]
    ws = [max(4.0, float(len(str(it.get("weight_en") or "").strip())) if str(it.get("weight_en") or "").strip() else max(6.0, display_char_units(zl) * 1.85)) for it, zl in zip(items, zh_l)]
    en_s = split_latin_verbatim_chunks(sp, ws, max_units=bi_secondary_max_units)
    while len(zh_l) > len(en_s) and len(zh_l) >= 2: zh_l = [*zh_l[:-2], f"{zh_l[-2]}，{zh_l[-1]}"]
    if cit and en_s and display_char_units(en_s[-1] + cit) <= bi_secondary_max_units: en_s[-1] += cit
    normed = normalize_timed_cues_within_limits([{"start": float(i * 4), "end": float((i + 1) * 4), "text": z, "subtext": e} for i, (z, e) in enumerate(zip(zh_l, en_s))], protected_terms, bi_primary_max_units=bi_primary_max_units, bi_secondary_max_units=bi_secondary_max_units)
    return [{"text": str(it["text"]).strip(), "subtext": str(it.get("subtext") or "").strip()} for it in normed]

def _polish_bilingual_segment_captions(seg: dict[str, Any], protected_terms: list[str] | None = None, *, spoken_text: str | None = None, lang: str = "", doc_default_lang: str = "zh", enforce_verbatim: bool = True, bi_primary_max_units: float = 35.0, bi_secondary_max_units: float = 51.5) -> bool:
    changed, eff_sp = False, strip_annotations(str(spoken_text if spoken_text is not None else (seg.get("text") or ""))).strip()
    slang = (lang or str(seg.get("lang") or "")).strip().lower()
    has_cg = bool(re.search(r"[\u0370-\u03ff\u0400-\u04ff]", eff_sp))
    pure_lat = bool(eff_sp) and cjk_count(eff_sp) == 0 and not _NON_LATIN_FOREIGN_SCRIPT_RE.search(eff_sp) and not has_cg and bool(re.search(r"[A-Za-z]", eff_sp))
    chk_verb = enforce_verbatim and not seg.get("allow_non_verbatim_cues") and bool(eff_sp) and cjk_count(eff_sp) == 0 and (((slang in LATIN_VERBATIM_LANGS or not _NON_LATIN_FOREIGN_SCRIPT_RE.search(eff_sp)) and bool(re.search(r"[A-Za-z]", eff_sp))) or has_cg)
    _sv = lambda c: is_alphabetic_subtext_verbatim(eff_sp, c, lang=slang) if has_cg else is_latin_subtext_verbatim(eff_sp, c)
    norm_sp = re.sub(r"\s+", " ", eff_sp)
    badge = resolve_language_badge(slang, doc_default_lang)
    if badge and seg.get("lang_badge") != badge: seg["lang_badge"] = badge; changed = True
    elif not badge and "lang_badge" in seg: seg.pop("lang_badge", None); changed = True
    if isinstance(seg.get("caption_text"), str) and seg["caption_text"].strip() and (cc := strip_inline_language_prefix(seg["caption_text"], unwrap_outer_quotes=True)) != seg["caption_text"]: seg["caption_text"] = cc; changed = True
    if pure_lat and isinstance(seg.get("subtext"), str) and seg["subtext"].strip() and "(" not in seg["subtext"] and _sv(seg["subtext"]) and seg["subtext"].strip() != norm_sp: seg["subtext"] = norm_sp; changed = True
    bi_key = "bilingual_cues" if isinstance(seg.get("bilingual_cues"), list) and seg["bilingual_cues"] else ("cues_spec" if isinstance(seg.get("cues_spec"), list) and seg["cues_spec"] else None)
    if bi_key:
        orig, cur = seg[bi_key], [dict(bc) for bc in seg[bi_key] if isinstance(bc, dict)]
        if len(cur) >= 2 and str(cur[0].get("text") or "").strip().rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET:
            rem_zh = "，".join(strip_inline_language_prefix(str(bc.get("text") or ""), unwrap_outer_quotes=True).rstrip("。") for bc in cur[1:] if str(bc.get("text") or "").strip()).strip()
            jsub = re.sub(r"\s+", " ", " ".join(str(bc.get("subtext") or "").strip() for bc in cur if str(bc.get("subtext") or "").strip())).strip()
            cur = build_verbatim_bilingual_cues(eff_sp, None, protected_terms, caption_text=rem_zh, old_subtext=jsub, bi_primary_max_units=bi_primary_max_units, bi_secondary_max_units=bi_secondary_max_units) if (pure_lat and (chk_verb or _sv(jsub))) else [{"text": str(it["text"]).strip(), "subtext": str(it.get("subtext") or "").strip()} for it in normalize_timed_cues_within_limits([{"start": 0.0, "end": 8.0, "text": rem_zh, "subtext": jsub}], protected_terms, bi_primary_max_units=bi_primary_max_units, bi_secondary_max_units=bi_secondary_max_units)]
            changed = True
        for bc in cur:
            rt = str(bc.get("text") or "").strip(); ct = strip_inline_language_prefix(rt, unwrap_outer_quotes=True)
            if ct != rt: bc["text"] = ct; changed = True
        if len(cur) >= 2 and all("“" not in str(m.get("text") or "") and "”" not in str(m.get("text") or "") for m in cur[1:-1]):
            tf, tl = str(cur[0].get("text") or "").strip(), str(cur[-1].get("text") or "").strip()
            if tf.startswith("“") and "”" not in tf and tl.endswith("”") and "“" not in tl: cur[0]["text"], cur[-1]["text"], changed = tf[1:].lstrip(), tl[:-1].rstrip().rstrip("。"), True
        subs = [str(bc.get("subtext") or "").strip() for bc in cur]
        jcur = re.sub(r"\s*\([^()\n]{2,42}\)\s*$", "", " ".join(s for s in subs if s)) if "(" not in norm_sp else " ".join(s for s in subs if s)
        if (chk_verb and not _sv(subs)) or (pure_lat and _sv(subs) and jcur != norm_sp):
            reb = build_verbatim_bilingual_cues(eff_sp, cur, protected_terms, bi_primary_max_units=bi_primary_max_units, bi_secondary_max_units=bi_secondary_max_units)
            if reb != orig: seg[bi_key] = reb; return True
        ft = []
        for i, bc in enumerate(cur):
            rz = str(bc.get("text") or "").strip(); hz = heal_zh_spoken_text(rz, protected_terms, max_cjk=34) if cjk_count(rz) > 0 else rz
            if hz != rz: changed = True
            ft.append({**bc, "start": float(i * 4), "end": float((i + 1) * 4), "text": hz, "subtext": str(bc.get("subtext") or "").strip()})
        cleaned = [{k: v for k, v in it.items() if k not in ("start", "end")} for it in normalize_timed_cues_within_limits(ft, protected_terms, bi_primary_max_units=bi_primary_max_units, bi_secondary_max_units=bi_secondary_max_units)]
        if cleaned != orig: seg[bi_key] = cleaned; changed = True
        return changed
    if seg.get("caption_text") and seg.get("subtext"):
        rz, rs = strip_inline_language_prefix(str(seg["caption_text"]), unwrap_outer_quotes=True), str(seg["subtext"]).strip()
        hz = heal_zh_spoken_text(rz, protected_terms, max_cjk=34) if cjk_count(rz) > 0 else rz
        if hz != seg["caption_text"]: seg["caption_text"] = hz; changed = True
        rs_nc = re.sub(r"\s*\([^()\n]{2,42}\)\s*$", "", rs) if "(" not in norm_sp else rs
        if (chk_verb and not _sv(rs)) or (pure_lat and _sv(rs) and rs_nc != norm_sp):
            reb = build_verbatim_bilingual_cues(eff_sp, None, protected_terms, caption_text=hz, old_subtext=rs, bi_primary_max_units=bi_primary_max_units, bi_secondary_max_units=bi_secondary_max_units)
            if len(reb) == 1: seg["caption_text"], seg["subtext"] = reb[0]["text"], reb[0]["subtext"]
            else: seg["bilingual_cues"] = reb
            return True
        if display_char_units(hz) > bi_primary_max_units or display_char_units(rs) > bi_secondary_max_units:
            normed = normalize_timed_cues_within_limits([{"start": 0.0, "end": 8.0, "text": hz, "subtext": rs}], protected_terms, bi_primary_max_units=bi_primary_max_units, bi_secondary_max_units=bi_secondary_max_units)
            if len(normed) >= 2: seg["bilingual_cues"] = [{"text": it["text"], "subtext": it["subtext"]} for it in normed]; changed = True
    return changed

def _polish_zh_unit(unit: dict[str, Any], raw: str, tts: str, is_yue: bool, allow_nv: bool, protected_terms: list[str] | None, *, auto_poly: bool, auto_typos: bool, enforce_verb: bool, preserve: bool, stats: dict[str, int]) -> None:
    orig = str(unit.get("text") or "").strip()
    if preserve:
        healed = orig
    else:
        if auto_typos: raw, n_s = heal_duplicate_word_stutters(raw); tts, _ = heal_duplicate_word_stutters(tts); stats["stutters_fixed"] += n_s
        healed = heal_zh_spoken_text(raw, protected_terms, insert_commas=False)
        if healed != orig: stats["healed_text_units"] += 1
        ntts = _reconcile_tts_with_healed_text(raw, tts, healed)
        if auto_poly and not is_yue:
            ntts, ns = strip_boundary_corrupted_polyphone_annotations(ntts); stats["polyphones_stripped"] += ns
            ntts, ni = annotate_unambiguous_polyphones(ntts); stats["polyphones_injected"] += ni
        unit["text"], unit["tts_text"] = healed, ntts
    if isinstance(unit.get("cues"), list) and unit["cues"]:
        old_c = [str(x) for x in unit["cues"]]
        new_c = heal_zh_cues_list([heal_common_typos(c)[0] if auto_typos else c for c in old_c], protected_terms, source_text=healed, min_cues=min(2, len(old_c)), enforce_verbatim=enforce_verb and not allow_nv)
        if new_c != old_c: unit["cues"] = new_c; stats["healed_cue_lists"] += 1
    elif enforce_verb and not allow_nv and isinstance(unit.get("caption_text"), str) and unit["caption_text"].strip() and not unit.get("subtext") and not is_zh_cues_verbatim(healed, unit["caption_text"]):
        reb = heal_zh_cues_list([unit["caption_text"]], protected_terms, source_text=healed, min_cues=1, enforce_verbatim=True)
        unit["cues"], unit["caption_text"] = reb, "，".join(reb); stats["healed_cue_lists"] += 1

def polish_narration_doc(doc: dict[str, Any], protected_terms: list[str] | None = None, *, auto_polyphones: bool = True, auto_typos: bool = True, enforce_verbatim: bool = True, preserve_spoken_text: bool = False) -> tuple[dict[str, Any], dict[str, int]]:
    out = copy.deepcopy(doc); def_lang = str(out.get("language") or "zh").strip().lower(); def_yue = def_lang in ("yue", "zh-yue", "cantonese")
    if preserve_spoken_text: auto_polyphones = auto_typos = False
    stats = {"healed_text_units": 0, "healed_cue_lists": 0, "polyphones_stripped": 0, "polyphones_injected": 0, "typos_fixed": 0, "stutters_fixed": 0}
    def _fix_f(obj: dict[str, Any], *keys: str) -> None:
        if not auto_typos: return
        for k in keys:
            if isinstance(obj.get(k), str) and obj[k]: obj[k], nf = heal_common_typos(obj[k]); stats["typos_fixed"] += nf
    _fix_f(out, "title", "title_zh")
    for beat in out.get("beats") or []:
        b_nv = bool(out.get("allow_non_verbatim_cues")) or bool(beat.get("allow_non_verbatim_cues"))
        _fix_f(beat, "title", "goal", "caption_text")
        if isinstance(beat.get("segments"), list) and beat["segments"]:
            for seg in beat["segments"]:
                sl = str(seg.get("lang") or beat.get("lang") or def_lang).strip().lower()
                s_yue = sl in ("yue", "zh-yue", "cantonese") or (def_yue and sl == def_lang)
                sr, st = str(seg.get("text") or "").strip(), str(seg.get("tts_text", seg.get("text") or "")).strip()
                if auto_typos:
                    sr, nr = heal_common_typos(sr); st, _ = heal_common_typos(st); stats["typos_fixed"] += nr
                    _fix_f(seg, "caption_text")
                    for bc in (seg.get("bilingual_cues") or []):
                        if isinstance(bc, dict): _fix_f(bc, "text")
                if _is_chinese_or_yue_unit(sl, sr, has_explicit_unit_lang=bool(seg.get("lang"))):
                    _polish_zh_unit(seg, sr, st, s_yue, b_nv or bool(seg.get("allow_non_verbatim_cues")) or s_yue, protected_terms, auto_poly=auto_polyphones, auto_typos=auto_typos, enforce_verb=enforce_verbatim, preserve=preserve_spoken_text, stats=stats)
                elif _polish_bilingual_segment_captions(seg, protected_terms, spoken_text=sr, lang=sl, doc_default_lang=def_lang, enforce_verbatim=enforce_verbatim and not (b_nv or bool(seg.get("allow_non_verbatim_cues")) or s_yue)):
                    stats["healed_cue_lists"] += 1
            if not preserve_spoken_text:
                beat["text"] = " ".join(str(s.get("text", "")).strip() for s in beat["segments"] if str(s.get("text", "")).strip())
                beat["tts_text"] = " ".join(str(s.get("tts_text", s.get("text", ""))).strip() for s in beat["segments"] if str(s.get("text", "")).strip())
            continue
        bl = str(beat.get("lang") or def_lang).strip().lower(); b_yue = bl in ("yue", "zh-yue", "cantonese") or (def_yue and bl == def_lang)
        br, bt = str(beat.get("text") or "").strip(), str(beat.get("tts_text", beat.get("text") or "")).strip()
        if auto_typos:
            br, nr = heal_common_typos(br); bt, _ = heal_common_typos(bt); stats["typos_fixed"] += nr
            for sk in ("cues_spec", "bilingual_cues"):
                for it in (beat.get(sk) or []):
                    if isinstance(it, dict): _fix_f(it, "text")
        if _is_chinese_or_yue_unit(bl, br, has_explicit_unit_lang=bool(beat.get("lang") or out.get("language"))):
            _polish_zh_unit(beat, br, bt, b_yue, b_nv or b_yue, protected_terms, auto_poly=auto_polyphones, auto_typos=auto_typos, enforce_verb=enforce_verbatim, preserve=preserve_spoken_text, stats=stats)
        else:
            for sk in ("cues_spec", "bilingual_cues"):
                if isinstance(beat.get(sk), list) and beat[sk]:
                    tmp = {"text": br, "lang": bl, "bilingual_cues": copy.deepcopy(beat[sk]), **({"allow_non_verbatim_cues": True} if (b_nv or b_yue) else {})}
                    if _polish_bilingual_segment_captions(tmp, protected_terms, spoken_text=br, lang=bl, doc_default_lang=def_lang, enforce_verbatim=enforce_verbatim and not (b_nv or b_yue)):
                        beat[sk] = tmp["bilingual_cues"]
                        if tmp.get("lang_badge"): beat["lang_badge"] = tmp["lang_badge"]
                        stats["healed_cue_lists"] += 1
    return out, stats

def format_bilingual_srt(cues: list[dict[str, Any]]) -> str:
    def _ts(sec: float) -> str:
        ms_t = max(0, int(round(float(sec) * 1000.0))); h, r = divmod(ms_t, 3_600_000); m, r = divmod(r, 60_000); s, ms = divmod(r, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    blocks, prev = [], 0.0
    for i, c in enumerate(cues, 1):
        st = max(prev, float(c.get("start", 0.0))); en = max(st + 0.08, float(c.get("end", st + 1.0))); prev = en
        top, sub = str(c.get("text") or "").strip(), str(c.get("subtext") or "").strip()
        text_block = f"{top}\n{sub}" if (top and sub) else (top or sub or "·")
        blocks.append(f"{i}\n{_ts(st)} --> {_ts(en)}\n{text_block}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""

def _parse_srt_blocks_for_audit(srt_text: str) -> list[dict[str, str]]:
    if HAS_PYSUBS2 and _pysubs2 is not None and (srt_text or "").strip():
        try:
            out = [{"text": lns[0], "subtext": " ".join(lns[1:]) if len(lns) >= 2 else ""} for ev in _pysubs2.SSAFile.from_string(srt_text, format_="srt") if (lns := [x.strip() for x in ev.plaintext.splitlines() if x.strip()])]
            if out: return out
        except Exception:
            pass
    out = []
    for blk in re.split(r"\r?\n\s*\r?\n", (srt_text or "").strip()):
        lns = [x.strip() for x in blk.strip().splitlines() if x.strip()]
        ti = (1 if "-->" in lns[1] else (0 if "-->" in lns[0] else -1)) if len(lns) >= 3 else -1
        if ti >= 0 and ti + 1 < len(lns):
            pl = lns[ti + 1:]; out.append({"text": pl[0] if len(pl) >= 2 else " ".join(pl), "subtext": " ".join(pl[1:]) if len(pl) >= 2 else ""})
    return out

def _collect_spoken_units(nar_doc: dict[str, Any]) -> tuple[list[str], list[tuple[str, str, str]]]:
    def_lang = str(nar_doc.get("language") or "zh").strip().lower()
    zh_p, for_p = [], []
    for bi, beat in enumerate(nar_doc.get("beats") or []):
        if not isinstance(beat, dict) or beat.get("allow_non_verbatim_cues"): continue
        bid = str(beat.get("id") or f"B{bi + 1:02d}")
        units = [(f"{bid}.{s.get('id') or f's{si + 1}'}", s, bool(s.get("lang"))) for si, s in enumerate(beat["segments"]) if isinstance(s, dict)] if isinstance(beat.get("segments"), list) and beat["segments"] else [(bid, beat, bool(beat.get("lang") or nar_doc.get("language")))]
        for uid, u, has_l in units:
            if u.get("allow_non_verbatim_cues"): continue
            ul = str(u.get("lang") or beat.get("lang") or def_lang).strip().lower()
            if ul in ("yue", "zh-yue", "cantonese") or not (ut := strip_annotations(str(u.get("text") or "")).strip()): continue
            if _is_chinese_or_yue_unit(ul, ut, has_explicit_unit_lang=has_l): zh_p.append(ut)
            elif re.search(r"[\u0370-\u03ff\u0400-\u04ff]", ut) or ((ul in LATIN_VERBATIM_LANGS or not _NON_LATIN_FOREIGN_SCRIPT_RE.search(ut)) and re.search(r"[A-Za-z]", ut)):
                for_p.append((uid, ul, ut))
    return zh_p, for_p

def audit_timed_cues_and_srt_verbatim(nar_doc: dict[str, Any], *, cues: list[dict[str, Any]] | None = None, srt_text: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(nar_doc, dict) or not isinstance(nar_doc.get("beats"), list) or not nar_doc["beats"] or nar_doc.get("allow_non_verbatim_cues") or str(nar_doc.get("language") or "zh").strip().lower() in ("yue", "zh-yue", "cantonese"):
        return []
    zh_p, for_p = _collect_spoken_units(nar_doc)
    def _chk(label: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items: return []
        errs, m_zh, b_sub, m_for, a_mono, ord_l = [], [], [], [], [], []
        for it in items:
            tm, ts = str(it.get("text") or "").strip(), str(it.get("subtext") or "").strip()
            if ts: b_sub.append(ts); ord_l.append(ts)
            elif tm: a_mono.append(tm); ord_l.append(tm); (m_zh if cjk_count(tm) > 0 else m_for).append(tm)
        if zh_p:
            fz = "".join(zh_p)
            if not (is_zh_cues_verbatim(fz, m_zh) or is_zh_cues_verbatim(fz, a_mono) or (not for_p and bool(b_sub) and is_zh_cues_verbatim(fz, ord_l))):
                errs.append({"surface": label, "code": "compiled_zh_cues_not_verbatim", "snippet": "".join(m_zh)[:80], "matched": "non_verbatim_zh_cues", "message": f"[{label}] 编译后的中文字幕与 narration.json 非 100% 逐字一致"})
        if for_p:
            fls = b_sub or m_for; jf = " ".join(fls)
            if not zh_p and all(not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", sp) for _, _, sp in for_p):
                if not is_latin_subtext_verbatim(" ".join(sp for _, _, sp in for_p), fls):
                    errs.append({"surface": label, "code": "compiled_foreign_subtext_not_verbatim", "snippet": jf[:90], "matched": "non_verbatim_foreign_subtext", "message": f"[{label}] 编译后的外语字幕与 narration.json 非 100% 逐词一致"})
            else:
                nlat, nalp = fold_latin_tokens(jf), "".join(c for c in unicodedata.normalize("NFKC", jf.lower()) if c.isalnum())
                for uid, ul, usp in for_p:
                    is_cg = bool(re.search(r"[\u0370-\u03ff\u0400-\u04ff]", usp))
                    if is_cg and not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", jf): continue
                    fu = ("".join(c for c in unicodedata.normalize("NFKC", usp.lower()) if c.isalnum()) if is_cg else fold_latin_tokens(usp))
                    if fu and fu not in (nalp if is_cg else nlat):
                        errs.append({"surface": label, "code": "compiled_foreign_subtext_not_verbatim", "snippet": f"{uid}: {usp[:64]}", "matched": uid, "message": f"[{label}] {uid} ({ul}) 外语副字幕与配音正文非逐词一致"}); break
        return errs
    return ([*_chk("score.json#cues", cues)] if cues is not None else []) + ([*_chk("subtitles.srt", _parse_srt_blocks_for_audit(srt_text))] if srt_text and srt_text.strip() else [])

def has_code_switched_foreign_segments(nar_doc: dict[str, Any]) -> bool:
    if not isinstance(nar_doc, dict): return False
    dl = str(nar_doc.get("language") or "zh").strip().lower() or "zh"
    return any(isinstance(u, dict) and resolve_language_badge(str(u.get("lang") or b.get("lang") or dl).strip().lower(), dl) for b in (nar_doc.get("beats") or []) if isinstance(b, dict) for u in (b["segments"] if isinstance(b.get("segments"), list) and b["segments"] else [b]))

def audit_subtitle_typography_v2(nar_doc: dict[str, Any], *, cues: list[dict[str, Any]] | None = None, srt_text: str | None = None, bundle_doc: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if not isinstance(nar_doc, dict) or not isinstance(nar_doc.get("beats"), list) or not nar_doc["beats"]: return []
    dl, has_for = str(nar_doc.get("language") or "zh").strip().lower() or "zh", has_code_switched_foreign_segments(nar_doc)
    req_d = [(f"{b.get('id') or f'B{bi + 1:02d}'}.s{ui + 1}", tc) for bi, b in enumerate(nar_doc["beats"]) if isinstance(b, dict) and not b.get("allow_non_verbatim_cues") for ui, u in enumerate(b["segments"] if isinstance(b.get("segments"), list) and b["segments"] else [b]) if isinstance(u, dict) and not u.get("allow_non_verbatim_cues") and resolve_language_badge(str(u.get("lang") or b.get("lang") or dl).strip().lower(), dl) and (ut := re.sub(r"\s+", " ", strip_annotations(str(u.get("text") or "")).strip())) and cjk_count(ut) == 0 and not _NON_LATIN_FOREIGN_SCRIPT_RE.search(ut) and not re.search(r"[\u0370-\u03ff\u0400-\u04ff]", ut) and re.search(r"[A-Za-z]", ut) for tok in ut.split(" ") if (tc := tok.strip(".,!?;:\"'()[]")) and any(ord(c) > 127 and c.isalpha() and not ("\u4e00" <= c <= "\u9fff") for c in tc)]
    def _aud(label: str, items: list[dict[str, Any]], chk_badge: bool) -> list[dict[str, Any]]:
        if not items: return []
        errs = []
        for i, it in enumerate(items):
            if (tm := str(it.get("text") or "").strip()) and KNOWN_INLINE_LANG_PREFIX_RE.match(tm):
                errs.append({"surface": label, "code": "legacy_inline_language_prefix", "snippet": tm[:80], "matched": f"cue_{i + 1}", "message": f"[{label}] 残留旧版行内“xxx语：”前缀"}); break
        for i, it in enumerate(items):
            tm, ts = str(it.get("text") or "").strip(), str(it.get("subtext") or "").strip()
            if tm and not ts and tm.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET:
                errs.append({"surface": label, "code": "orphan_language_name_cue", "snippet": tm, "matched": f"cue_{i + 1}", "message": f"[{label}] 存在孤立语种名称单字卡“{tm}”"}); break
        if req_d:
            js = " ".join(f"{str(it.get('text') or '').strip()} {str(it.get('subtext') or '').strip()}" for it in items)
            if miss := next(((u, t) for u, t in req_d if t not in js), None):
                errs.append({"surface": label, "code": "stripped_native_diacritics", "snippet": f"{miss[0]}: {miss[1]}", "matched": miss[1], "message": f"[{label}] 外语变音符“{miss[1]}”被剥离"})
        if chk_badge and has_for and (bi := [it for it in items if str(it.get("subtext") or "").strip()]) and not any(str(it.get("langBadge") or "").strip() for it in bi):
            errs.append({"surface": label, "code": "missing_cue_lang_badge", "snippet": str(bi[0].get("subtext") or "")[:64], "matched": "langBadge", "message": f"[{label}] 双语卡缺少 Cue.langBadge"})
        return errs
    viols = ([*_aud("score.json#cues", cues, True)] if cues is not None else []) + ([*_aud("subtitles.srt", _parse_srt_blocks_for_audit(srt_text), False)] if srt_text and srt_text.strip() else [])
    if isinstance(bundle_doc, dict) and has_for:
        ver = str(((bundle_doc.get("sub_engines") or {}).get("subtitle_engine")) or ((bundle_doc.get("edition_axes") or {}).get("subtitle_typography")) or "")
        if not (bool(bundle_doc.get("subtitle_micro_badge_v2")) or ver.startswith("2.6")):
            viols.append({"surface": "bundle.json", "code": "missing_rendered_micro_badge_v2", "snippet": "subtitle_micro_badge_v2=false", "matched": "subtitle_engine<2.6.0", "message": "[bundle.json] 尚未烧录 Micro-Badge v2"})
    return viols

def _extract_unit_cue_specs(unit: dict[str, Any], default_lang: str, protected_terms: list[str] | None = None, *, doc_default_lang: str | None = None) -> list[dict[str, str]]:
    ul, dl = str(unit.get("lang") or default_lang).strip().lower(), (doc_default_lang or default_lang or "zh").strip().lower()
    badge, ev_ref, raw = str(unit.get("lang_badge") or resolve_language_badge(ul, dl)).strip(), str(unit.get("evidence_ref") or unit.get("evidenceRef") or "").strip(), strip_annotations(str(unit.get("text") or "")).strip()
    def _dec(tv: str, sv: str) -> dict[str, str]:
        return {"text": tv, "subtext": sv, **({"lang": ul} if ul and not ul.startswith("zh") else {}), **({"langBadge": badge} if badge and sv else {}), **({"evidenceRef": ev_ref} if ev_ref else {})}
    for bk in ("bilingual_cues", "cues_spec"):
        if isinstance(unit.get(bk), list) and unit[bk]:
            return [_dec(str(bc.get("text") or "").strip(), str(bc.get("subtext") or "").strip()) for bc in unit[bk] if isinstance(bc, dict) and (str(bc.get("text") or "").strip() or str(bc.get("subtext") or "").strip())]
    if unit.get("caption_text") and unit.get("subtext"): return [_dec(str(unit["caption_text"]).strip(), str(unit["subtext"]).strip())]
    if isinstance(unit.get("cues"), list) and unit["cues"]: return [_dec(str(c).strip(), "") for c in unit["cues"] if str(c).strip()]
    return [_dec(ln, "") for ln in (split_zh_cues_word_safe(raw.rstrip("。"), protected_terms, max_units=20.4) if _is_chinese_or_yue_unit(ul, raw, has_explicit_unit_lang=bool(unit.get("lang"))) else split_latin_verbatim_chunks(raw, None, max_units=42.0)) if ln]

def project_verbatim_cues_onto_timings(nar_doc: dict[str, Any], *, existing_cues: list[dict[str, Any]] | None = None, narration_beats_doc: dict[str, Any] | None = None, total_duration: float | None = None, protected_terms: list[str] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    healed, _ = polish_narration_doc(nar_doc, protected_terms=protected_terms, preserve_spoken_text=True, enforce_verbatim=True)
    dl, beats_src = str(healed.get("language") or "zh").strip().lower(), healed.get("beats") or []
    nb_beats, ex_cues = ((narration_beats_doc or {}).get("beats") if isinstance(narration_beats_doc, dict) else None), list(existing_cues or [])
    tot_dur = round(float(total_duration if total_duration is not None else ((narration_beats_doc or {}).get("duration") if isinstance(narration_beats_doc, dict) and narration_beats_doc.get("duration") else (max(float(c.get("end", 0.0)) for c in ex_cues) if ex_cues else max(1.0, len(beats_src) * 6.0)))), 3)
    ex_by_bid: dict[str, list[dict[str, Any]]] = {}
    for c in ex_cues:
        if cbid := str(c.get("beat_id") or "").strip(): ex_by_bid.setdefault(cbid, []).append(c)
    proj: list[dict[str, Any]] = []
    def _emit(specs: list[dict[str, str]], t0: float, t1: float, bid: str, src: str) -> None:
        if not specs: return
        span, ws = max(0.16, t1 - t0), [max(1.0, display_char_units(sp["subtext"] if sp.get("subtext") else sp["text"])) for sp in specs]
        wsum, acc = sum(ws) or 1.0, 0.0
        for i, (sp, w) in enumerate(zip(specs, ws)):
            cs = round(t0 + span * (acc / wsum), 3); acc += w
            ce = round(t1, 3) if i == len(specs) - 1 else round(max(cs + 0.10, t0 + span * (acc / wsum)), 3)
            proj.append({"start": cs, "end": min(tot_dur, max(cs + 0.08, ce)), "text": sp["text"], "beat_id": bid, "timing_source": src, **{k: sp[k] for k in ("subtext", "lang", "langBadge", "evidenceRef") if sp.get(k)}})
    def _emit_segs_prop(segs: list[dict[str, Any]], bl: str, t0: float, t1: float, bid: str, src: str) -> None:
        ws = [max(2.0, display_char_units(strip_annotations(str(s.get("text") or "")))) for s in segs]; wsum, acc, bd = sum(ws) or 1.0, 0.0, max(0.20, t1 - t0)
        for i, (s, w) in enumerate(zip(segs, ws)):
            st0 = t0 + bd * (acc / wsum); acc += w
            _emit(_extract_unit_cue_specs(s, bl, protected_terms, doc_default_lang=dl), st0, t1 if i == len(segs) - 1 else t0 + bd * (acc / wsum), bid, src)
    if isinstance(nb_beats, list) and len(nb_beats) == len(beats_src):
        for bi, (bs, br) in enumerate(zip(beats_src, nb_beats)):
            bid, bl, ss, rs = str(br.get("id") or bs.get("id") or f"B{bi + 1:02d}"), str(bs.get("lang") or dl), bs.get("segments"), br.get("segment_timings")
            if isinstance(ss, list) and ss and isinstance(rs, list) and len(ss) == len(rs):
                for s_src, s_rec in zip(ss, rs): _emit(_extract_unit_cue_specs(s_src, bl, protected_terms, doc_default_lang=dl), float(s_rec["start"]), float(s_rec["end"]), bid, "tts_segment_exact")
            elif isinstance(ss, list) and ss: _emit_segs_prop(ss, bl, float(br["start"]), float(br["end"]), bid, "tts_beat_proportional")
            else: _emit(_extract_unit_cue_specs(bs, dl, protected_terms, doc_default_lang=dl), float(br["start"]), float(br["end"]), bid, "tts_beat_exact")
    elif ex_by_bid and all(str(b.get("id") or f"B{i + 1:02d}") in ex_by_bid for i, b in enumerate(beats_src)):
        for bi, bs in enumerate(beats_src):
            bid, bl = str(bs.get("id") or f"B{bi + 1:02d}"), str(bs.get("lang") or dl)
            old_c, ss = ex_by_bid[bid], bs.get("segments"); bt0, bt1 = float(old_c[0]["start"]), float(old_c[-1]["end"])
            if isinstance(ss, list) and ss:
                s_for = [not _is_chinese_or_yue_unit(str(s.get("lang") or dl), str(s.get("text") or ""), has_explicit_unit_lang=bool(s.get("lang"))) for s in ss]
                runs: list[tuple[bool, float, float]] = []
                for oc in old_c:
                    cf = bool(str(oc.get("subtext") or "").strip()) or cjk_count(str(oc.get("text") or "")) == 0
                    if runs and runs[-1][0] == cf: runs[-1] = (cf, runs[-1][1], float(oc["end"]))
                    else: runs.append((cf, float(oc["start"]), float(oc["end"])))
                if len(runs) == len(ss) and [r[0] for r in runs] == s_for:
                    for s_src, (_, st0, st1) in zip(ss, runs): _emit(_extract_unit_cue_specs(s_src, bl, protected_terms, doc_default_lang=dl), st0, st1, bid, "existing_segment_window")
                else: _emit_segs_prop(ss, bl, bt0, bt1, bid, "existing_beat_window")
            else:
                specs = _extract_unit_cue_specs(bs, dl, protected_terms, doc_default_lang=dl)
                if len(specs) == len(old_c):
                    proj.extend({"start": round(float(oc["start"]), 3), "end": round(float(oc["end"]), 3), "text": sp["text"], "beat_id": bid, "timing_source": str(oc.get("timing_source") or "existing_cue_exact"), **{k: sp[k] for k in ("subtext", "lang", "langBadge", "evidenceRef") if sp.get(k)}} for sp, oc in zip(specs, old_c))
                else: _emit(specs, bt0, bt1, bid, "existing_beat_window")
    else:
        ot0, ot1 = (float(ex_cues[0]["start"]), float(ex_cues[-1]["end"])) if ex_cues else (0.0, tot_dur)
        bws = [max(2.0, display_char_units(strip_annotations(str(b.get("text") or "")))) for b in beats_src]; bsum, bacc, ospan = sum(bws) or 1.0, 0.0, max(0.5, ot1 - ot0)
        for bi, (bs, bw) in enumerate(zip(beats_src, bws)):
            bid, bt0 = str(bs.get("id") or f"B{bi + 1:02d}"), ot0 + ospan * (bacc / bsum); bacc += bw; bt1 = ot1 if bi == len(beats_src) - 1 else ot0 + ospan * (bacc / bsum)
            ss = bs.get("segments")
            specs = [sp for s in ss for sp in _extract_unit_cue_specs(s, str(bs.get("lang") or dl), protected_terms, doc_default_lang=dl)] if isinstance(ss, list) and ss else _extract_unit_cue_specs(bs, dl, protected_terms, doc_default_lang=dl)
            _emit(specs, bt0, bt1, bid, "episode_window_proportional")
    proj = normalize_timed_cues_within_limits(proj, protected_terms, mono_max_units=20.8, bi_primary_max_units=35.0, bi_secondary_max_units=51.5)
    for i in range(1, len(proj)):
        if float(proj[i]["start"]) < float(proj[i - 1]["end"]):
            proj[i - 1]["end"] = max(round(float(proj[i - 1]["start"]) + 0.06, 3), round(float(proj[i]["start"]), 3))
            if float(proj[i]["start"]) < float(proj[i - 1]["end"]): proj[i]["start"] = float(proj[i - 1]["end"]); proj[i]["end"] = max(round(float(proj[i]["start"]) + 0.08, 3), float(proj[i]["end"]))
    if proj and tot_dur > 0: proj[-1]["end"] = round(min(tot_dur, max(float(proj[-1]["start"]) + 0.08, float(proj[-1]["end"]))), 3)
    return healed, proj

def _atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True); tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("wb") as fh: fh.write((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally: tmp.unlink(missing_ok=True)

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--narration", type=Path, required=True); ap.add_argument("--terms", type=Path); ap.add_argument("--term", action="append", default=[])
    ap.add_argument("--in-place", action="store_true"); ap.add_argument("--output", type=Path); ap.add_argument("--no-auto-polyphones", action="store_true"); ap.add_argument("--preserve-spoken-text", action="store_true")
    args = ap.parse_args(); terms = list(args.term)
    if args.terms and args.terms.is_file():
        from zero_split_guard import load_terms
        terms = list(dict.fromkeys([*load_terms(args.terms), *terms]))
    polished, stats = polish_narration_doc(json.loads(args.narration.read_text(encoding="utf-8")), protected_terms=terms, auto_polyphones=not args.no_auto_polyphones, preserve_spoken_text=args.preserve_spoken_text)
    dst = args.narration.resolve() if args.in_place else (args.output.resolve() if args.output else None)
    if dst is not None: _atomic_write_json(dst, polished)
    print(json.dumps({"ok": True, "narration": str(args.narration), "written_to": str(dst) if dst else None, **stats}, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
