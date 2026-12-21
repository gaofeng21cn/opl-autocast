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
from pathlib import Path
from typing import Any

try:
    import jieba  # type: ignore
except ModuleNotFoundError:
    jieba = None  # type: ignore

ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
QUOTE_OR_BOOK_RE = re.compile(r"《[^》]{1,20}》|“[^”]{1,18}”|‘[^’]{1,18}’|「[^」]{1,18}」|『[^』]{1,18}』")
DR_MIE_HONORIFIC_RE = re.compile(r"(?i)Dr\.?\s*咩")
MIDDLE_DOT_CHAR_RE = re.compile(r"·")

# Expanded Chinese numeral + quantifier / fraction / historical-span compound matcher
NUMERAL_QUANTIFIER_RE = re.compile(
    r"(?:百分之|千分之|万分之|[零一二三四五六七八九十百千万亿两]+分之)[零一二三四五六七八九十百千万亿两]+(?:点[零一二三四五六七八九]+)?"
    r"|[上下近数几整约超多半第]?[零一二三四五六七八九十百千万亿两半]+(?:点[零一二三四五六七八九]+)?(?:多|余|来|几)?"
    r"(?:个|只|件|条|座|块|粒|滴|克|千克|公斤|斤|两|吨|米|厘米|毫米|千米|尺|寸|里|公里|海里|平方公里|平方米|立方米|"
    r"年|万年|千年|百年|余年|多年|天|日|夜|月|个月|岁|代|世|纪|世纪|年代|"
    r"倍|成|次|场|回|番|种|类|层|重|道|把|口|杯|碗|盘|罐|桶|船|艘|辆|匹|头|枚|张|片|卷|册|部|篇|首|句|字|"
    r"人|名|位|户|家|国|城|邦|州|省|处|项|套|批|群|支|队|具|尊|幅|帧|根|颗|朵|株|棵|双|对|副|顶|面|袋|包|"
    r"秒|分钟|小时|周|毫克|毫升|微克|升|度|级)"
)

# Domain compounds guaranteed to stay intact as single lexical tokens even without external terms files
DOMAIN_COMPOUND_WORDS: tuple[str, ...] = (
    "旅行中的人类学家", "Dr.咩",
    "古罗马", "罗马人", "罗马帝国", "古希腊", "希腊人", "古埃及", "埃及人", "美索不达米亚", "巴比伦",
    "亚述人", "苏美尔", "苏美尔人", "腓尼基", "腓尼基人", "波斯帝国", "拜占庭", "奥斯曼", "亚得里亚海",
    "地中海", "爱琴海", "北大西洋", "大西洋", "太平洋", "印度洋", "红海", "黑海", "波罗的海",
    "尼罗河", "底格里斯河", "幼发拉底河", "两河流域", "丝绸之路", "茶马古道", "香料之路",
    "苏格兰", "苏格兰裔", "英格兰", "爱尔兰", "威尔士", "法兰西", "德意志", "伊比利亚", "斯堪的纳维亚",
    "阿姆斯特丹", "君士坦丁堡", "亚历山大港", "威尼斯", "佛罗伦萨", "庞贝古城", "克诺索斯",
    "人类学", "人类学家", "考古学", "考古学家", "语言学", "语言学家", "黏着语", "孤立语", "屈折语", "天文学", "天文学家",
    "历史学", "历史学家", "民族志", "田野调查", "探险家", "航海家", "银行家", "修道院",
    "委员会", "皇家学会", "博物馆", "大英博物馆", "卢浮宫", "档案馆", "图书馆",
    "外国人", "原住民", "游牧民", "定居者", "手工业", "手工业者", "印刷术", "造纸术", "指南针",
    "冲水公厕", "公共厕所", "公厕", "下水道", "排水沟", "自来水", "抽水马桶", "存水弯",
    "青铜器", "甲骨文", "楔形文字", "象形文字", "泥板文书", "羊皮纸", "莎草纸", "里程碑",
    "碳十四", "放射性", "同位素", "显微镜", "望远镜", "光谱仪", "基因组", "微生物",
    "三分之一", "三分之二", "四分之一", "四分之三", "五分之一", "十分之一", "二分之一",
    "欧美", "中世纪", "文艺复兴", "工业革命", "启蒙运动", "新石器", "旧石器", "青铜时代", "铁器时代",
    "意为", "称为", "名为", "译为", "定为", "视为", "列为", "分为", "普路同",
    "晨僵", "听视力", "当时", "以及", "其他",
)

# Fallback core disyllabic/trisyllabic vocabulary when jieba is unavailable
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
}

# Natural phrase-break tokens for word-safe clause & subtitle splitting
SAFE_BREAK_BEFORE: tuple[str, ...] = (
    "从而", "进而", "于是", "因此", "所以", "而且", "并且", "以及", "同时", "随后", "此后",
    "最终", "终于", "实为", "正是", "恰是", "却是", "则是", "都是", "也是", "成了",
    "变成", "化作", "化为", "揭开", "证实", "证明", "显示", "发现", "不仅", "不但",
    "反而", "甚至", "尤其", "专门", "直接", "竟然", "居然", "依然", "仍然", "早已",
    "再度", "再次", "共同", "一起", "一举", "瞬间", "彻底", "重新", "借此", "由此",
    "至此", "从此", "唯有", "只有", "只要", "一旦", "如果", "哪怕", "虽然", "尽管",
    "无论", "不管", "为了", "足以", "能够", "可以", "必须", "不得不",
    "但", "却", "而", "把", "被", "将", "向", "往", "从", "在", "到", "给", "用", "靠", "凭", "沿",
)
SAFE_BREAK_AFTER: tuple[str, ...] = ("后", "时", "里", "中", "外", "前", "间", "内", "下", "上")


# Cross-domain polyphone lexicon:
# phrase -> (canonical_voxcpm_pinyin, target_polyphone_char, auto_annotate_tier1, note)
# Every Tier-1 (`auto_annotate=True`) entry has a single unambiguous standard Putonghua reading
# verified against 《现代汉语词典》（第7版）and VoxCPM2 native `{pinyin}` syllable inventory.
POLYPHONE_LEXICON: dict[str, tuple[str, str, bool, str]] = {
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
_FALLBACK_WORD_SET: set[str] | None = None
_FALLBACK_MAX_LEN: int = 8


def _get_jieba_tokenizer():
    global _TOKENIZER
    if jieba is None:
        return None
    if _TOKENIZER is None:
        tok = jieba.Tokenizer()
        tok.initialize()
        for w in DOMAIN_COMPOUND_WORDS:
            tok.add_word(w, freq=200_000)
        for w in POLYPHONE_LEXICON:
            if len(w) >= 2:
                tok.add_word(w, freq=200_000)
        _TOKENIZER = tok
    return _TOKENIZER


def _fallback_segment_cjk_run(run: str, extra_set: set[str]) -> list[str]:
    global _FALLBACK_WORD_SET, _FALLBACK_MAX_LEN
    if _FALLBACK_WORD_SET is None:
        _FALLBACK_WORD_SET = (
            set(DOMAIN_COMPOUND_WORDS)
            | set(CORE_FALLBACK_WORDS)
            | {w for w in POLYPHONE_LEXICON if len(w) >= 2}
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


def strip_annotations(text: str) -> str:
    return ANNOTATION_RE.sub(lambda m: m.group(1), text)


def display_char_units(line: str) -> float:
    total = 0.0
    for ch in line.strip():
        total += 0.55 if ord(ch) < 128 else 1.0
    return round(total, 2)


def cjk_count(text: str) -> int:
    return len(CJK_CHAR_RE.findall(text))


def iter_protected_word_spans(
    plain_text: str,
    protected_terms: list[str] | None = None,
) -> list[tuple[int, int, str]]:
    """Return merged lexical & structural multi-character spans `(start, end, surface)` over `plain_text`.

    Uses `jieba.cut(..., HMM=False)` over each maximal CJK run (preventing HMM from inventing spurious
    out-of-vocabulary bigrams across clause edges) overlaid with book titles/quotes, middle-dot foreign
    names, numeral+quantifier compounds, domain terms, and caller-supplied `protected_terms`.
    """
    if not plain_text:
        return []

    spans: list[tuple[int, int, str]] = []
    extra_terms = [t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2]
    extra_cjk_set = {t for t in extra_terms if CJK_RUN_RE.fullmatch(t)}

    # 1. Structural spans: book titles / short quotes, Dr.咩 honorific, & numeral+quantifiers
    for pat in (QUOTE_OR_BOOK_RE, DR_MIE_HONORIFIC_RE, NUMERAL_QUANTIFIER_RE):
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

    # 3. Dictionary word segmentation across each contiguous CJK run (`HMM=False`)
    tok = _get_jieba_tokenizer()
    cjk_word_tokens: list[tuple[int, int, str]] = []
    for m_run in CJK_RUN_RE.finditer(plain_text):
        run_str = m_run.group(0)
        base = m_run.start()
        if tok is not None:
            words = list(tok.cut(run_str, HMM=False))
        else:
            words = _fallback_segment_cjk_run(run_str, extra_cjk_set)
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

    # 4. Protect middle-dot transliterated name joints (`路易·巴斯德`, `纳因·辛格`) via adjacent token spans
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
) -> bool:
    """Distinguish true word splits (`自|己`, `发|明`, `公|厕`, `古罗|马`) from cross-clause overlaps (`契约|一三五一年`, `铜唱片|刻满`)."""
    if word in explicit_set:
        return True
    left_tail_m = re.search(r"[\u4e00-\u9fff]{1,12}$", left_str)
    right_head_m = re.match(r"[\u4e00-\u9fff]{1,12}", right_str)
    left_k = (cut_offset - span_start) if (cut_offset is not None and span_start is not None) else None
    right_k = (span_end - cut_offset) if (cut_offset is not None and span_end is not None) else None
    if left_tail_m:
        l_sub = left_tail_m.group(0)
        l_spans = iter_protected_word_spans(l_sub, protected_terms)
        if left_k is not None:
            l_boundary = len(l_sub) - left_k
            if any(st < l_boundary < en for st, en, _ in l_spans):
                return False
        if len(word) == 2 and any(en == len(l_sub) and (en - st) >= 2 for st, en, _ in l_spans):
            return False
    if right_head_m:
        r_sub = right_head_m.group(0)
        r_spans = iter_protected_word_spans(r_sub, protected_terms)
        if right_k is not None:
            if any(st < right_k < en for st, en, _ in r_spans):
                return False
        if len(word) == 2 and any(st == 0 and (en - st) >= 2 for st, en, _ in r_spans):
            return False
    if word == "高新" and re.search(r"越[\u4e00-\u9fff]越高$", left_str):
        return False
    return True


def detect_mid_word_punctuation_splits(
    text: str,
    protected_terms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Detect commas (`，`) accidentally inserted inside multi-character Chinese words (e.g. `修建自，己`)."""
    plain = strip_annotations(text or "")
    if "，" not in plain:
        return []

    explicit_set = set(DOMAIN_COMPOUND_WORDS) | set(POLYPHONE_LEXICON.keys()) | {
        t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2
    }
    violations: list[dict[str, Any]] = []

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
                    ):
                        hit_word = surface
                        break
            if hit_word:
                ctx_left = left_p[-6:]
                ctx_right = right_p[:6]
                violations.append({
                    "word": hit_word,
                    "snippet": f"{ctx_left}，{ctx_right}",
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


def detect_cross_cue_word_splits(
    cues: list[str],
    protected_terms: list[str] | None = None,
    *,
    source_text: str | None = None,
) -> list[dict[str, Any]]:
    """Detect multi-character Chinese words broken across adjacent subtitle cues or intra-cue line wraps."""
    cleaned_cues = [strip_annotations(str(c or "")).strip() for c in cues if str(c or "").strip()]
    if not cleaned_cues:
        return []

    explicit_set = set(DOMAIN_COMPOUND_WORDS) | set(POLYPHONE_LEXICON.keys()) | {
        t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2
    }
    source_plain = strip_annotations(source_text) if source_text else ""
    violations: list[dict[str, Any]] = []

    # 1. Intra-cue line wrap splits (`\n` inside a non-bilingual Chinese cue)
    for c_idx, cue in enumerate(cleaned_cues):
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
        if not (la and lb and (CJK_CHAR_RE.match(la[-1]) or la.lower().endswith(("dr", "dr."))) and CJK_CHAR_RE.match(lb[0])):
            continue
        if _source_has_hard_stop_between(source_plain, la, lb):
            continue
        joined = la + lb
        cut = len(la)
        for st, en, surface in iter_protected_word_spans(joined, protected_terms):
            if st < cut < en and _boundary_leaves_dangling_chars(
                la, lb, surface, explicit_set, protected_terms, span_start=st, span_end=en, cut_offset=cut
            ):
                violations.append({
                    "kind": "cross_cue_word_split",
                    "cue_pair": [i_a, i_b],
                    "word": surface,
                    "snippet": f"{la[-6:]}/{lb[:6]}",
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
    if re.match(
        r"^(因为|所以|而且|并且|但是|但|可|不过|而是|反而|否则|如果|若|虽|哪怕|只要|除非|"
        r"同时|尤其|甚至|于是|因此|或者|以及|不仅|不但|虽然|尽管|只是|就是|也是|都是|才是|"
        r"多是|往往|通常|一般|其实|最好|干脆|直接|尽量|务必|千万|请|别|不要|不用|不必|不能|"
        r"需要|应该|应当|必须|可以|可能|还会|还要|还有|还能|仍|才|就|都|也|从而|等[\u4e00-\u9fff]*后|要先|要防|这|那|它|你|我|他|是)",
        right.lstrip(),
    ):
        return True
    return False


def _creates_mechanical_mid_phrase_comma(left: str) -> bool:
    return bool(re.search(r"(一[件针朵只颗根条匹袋双顶面株棵]|长达|干脆|用水)$", left))


def split_zh_clause_word_safe(
    clause: str,
    protected_terms: list[str] | None = None,
    *,
    max_cjk: int = 19,
) -> str:
    """Split an overlong unpunctuated Chinese clause (`> max_cjk`) ONLY at true inter-word boundaries."""
    if cjk_count(clause) <= max_cjk:
        return clause

    spans = iter_protected_word_spans(clause, protected_terms)
    n = len(clause)
    mid = n / 2.0
    best_pos = -1
    best_score = -1e9

    for pos in range(3, n - 3):
        if _inside_any_span(pos, spans):
            continue
        left = clause[:pos]
        right = clause[pos:]
        lc = cjk_count(left)
        rc = cjk_count(right)
        if lc < 4 or rc < 4:
            continue
        if left[-1] in "，。！？；：“《（" or right[0] in "，。！？；：、”》）":
            continue
        if left.endswith("以及"):
            continue
        if _has_unbalanced_pairs(left) or _has_unbalanced_pairs(right):
            continue
        if not _is_safe_de_comma(left, right):
            continue
        if _creates_mechanical_mid_phrase_comma(left):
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
        if left[-1] in SAFE_BREAK_AFTER and not left.endswith("的"):
            score += 12.0
        if left[-1] == "了" and not right.startswith("解"):
            score += 12.0
        if left[-1] == "、":
            score += 16.0
        if score > best_score:
            best_score = score
            best_pos = pos

    if best_pos < 0:
        return clause

    left_out = split_zh_clause_word_safe(clause[:best_pos].rstrip("、"), protected_terms, max_cjk=max_cjk)
    right_out = split_zh_clause_word_safe(clause[best_pos:].lstrip("、"), protected_terms, max_cjk=max_cjk)
    return f"{left_out}，{right_out}"


def heal_zh_spoken_text(
    text: str,
    protected_terms: list[str] | None = None,
    *,
    max_cjk: int = 19,
) -> str:
    """Remove mid-word commas (`自，己` -> `自己`) and re-split any resulting >max_cjk clause at word boundaries."""
    plain = strip_annotations(text or "").strip()
    if not plain or cjk_count(plain) == 0:
        return plain

    explicit_set = set(DOMAIN_COMPOUND_WORDS) | set(POLYPHONE_LEXICON.keys()) | {
        t.strip() for t in (protected_terms or []) if t and len(t.strip()) >= 2
    }

    # Split preserving delimiters `([。！？；：\n]+|——+)`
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
                if cur_left and nxt_p and CJK_CHAR_RE.match(cur_left[-1]) and CJK_CHAR_RE.match(nxt_p[0]):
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
                        ):
                            is_mid_word = True
                            break
                # Also heal disallowed `的，` or mechanical mid-phrase commas
                if not is_mid_word and cur_left.endswith("的") and not _is_safe_de_comma(cur_left, nxt_p):
                    is_mid_word = True
                if not is_mid_word and _creates_mechanical_mid_phrase_comma(cur_left):
                    is_mid_word = True

                if is_mid_word:
                    merged_parts[-1] = cur_left + nxt_p
                else:
                    merged_parts.append(nxt_p)
            healed_clauses = [
                split_zh_clause_word_safe(cl, protected_terms, max_cjk=max_cjk) for cl in merged_parts if cl
            ]
            rebuilt.append("，".join(healed_clauses))
        else:
            rebuilt.append(split_zh_clause_word_safe(tok, protected_terms, max_cjk=max_cjk))

    res = "".join(rebuilt)
    res = re.sub(r"([，。！？；：])\s*[，。！？；：]+", r"\1", res)
    return res


def split_zh_cues_word_safe(
    line: str,
    protected_terms: list[str] | None = None,
    *,
    max_units: float = 20.8,
) -> list[str]:
    """Split a Chinese subtitle cue into `<= max_units` lines strictly at punctuation or word boundaries."""
    line = line.strip().strip("，；： ")
    if not line:
        return []
    if display_char_units(line) <= max_units:
        return [line]

    # 1. Prefer splitting at existing internal punctuation (`，`, `；`, `：`, `——`, `。`, `？`, `！`)
    best_punct_pair: tuple[str, str] | None = None
    best_punct_dist = 1e9
    mid = len(line) / 2.0
    for m in re.finditer(r"[，；：。！？]|——+", line):
        a = line[: m.start()].strip(" ，；：")
        b = line[m.end() :].strip(" ，；：")
        if len(a) < 3 or len(b) < 3:
            continue
        if _has_unbalanced_pairs(a) or _has_unbalanced_pairs(b):
            continue
        if detect_cross_cue_word_splits([a, b], protected_terms):
            continue
        dist = abs(m.start() - mid)
        if dist < best_punct_dist:
            best_punct_dist = dist
            best_punct_pair = (a, b)

    if best_punct_pair is not None:
        a, b = best_punct_pair
        return (
            split_zh_cues_word_safe(a, protected_terms, max_units=max_units)
            + split_zh_cues_word_safe(b, protected_terms, max_units=max_units)
        )

    # 2. Split at highest-scoring inter-word lexical boundary
    spans = iter_protected_word_spans(line, protected_terms)
    n = len(line)
    best_pos = -1
    best_score = -1e9
    for pos in range(3, n - 3):
        if _inside_any_span(pos, spans):
            continue
        a = line[:pos].strip(" ，、")
        b = line[pos:].strip(" ，、")
        if len(a) < 3 or len(b) < 3:
            continue
        if _has_unbalanced_pairs(a) or _has_unbalanced_pairs(b):
            continue
        if a[-1] in "《“‘（([" or b[0] in "》”’），。！？、：；,.!?;:])]":
            continue
        if detect_cross_cue_word_splits([a, b], protected_terms):
            continue

        score = -abs(pos - mid) * 1.2
        if display_char_units(a) <= max_units:
            score += 26.0
        if display_char_units(b) <= max_units:
            score += 26.0
        for tok in SAFE_BREAK_BEFORE:
            if b.startswith(tok):
                score += 16.0 if len(tok) >= 2 else 10.0
                break
        if a[-1] in ("的", "了", *SAFE_BREAK_AFTER):
            score += 10.0
        if score > best_score:
            best_score = score
            best_pos = pos

    if best_pos > 0:
        a = line[:best_pos].strip(" ，、")
        b = line[best_pos:].strip(" ，、")
        return (
            split_zh_cues_word_safe(a, protected_terms, max_units=max_units)
            + split_zh_cues_word_safe(b, protected_terms, max_units=max_units)
        )

    return [line]


def heal_zh_cues_list(
    cues: list[str],
    protected_terms: list[str] | None = None,
    *,
    source_text: str | None = None,
    min_cues: int = 1,
    max_units: float = 20.8,
) -> list[str]:
    """Repair cross-cue word splits and line-length overflows in a Chinese cue list."""
    cleaned = [str(c).strip() for c in cues if str(c).strip()]
    if not cleaned:
        return cleaned

    has_splits = bool(detect_cross_cue_word_splits(cleaned, protected_terms, source_text=source_text))
    has_overflow = any(display_char_units(c) > max_units + 0.5 for c in cleaned)
    if not has_splits and not has_overflow and len(cleaned) >= min_cues:
        return cleaned

    # If `source_text` has identical CJK character sequence to `cleaned`, rebuild cues directly from healed `source_text`
    if source_text:
        src_cjk = "".join(CJK_CHAR_RE.findall(strip_annotations(source_text)))
        cue_cjk = "".join(CJK_CHAR_RE.findall("".join(cleaned)))
        if src_cjk and src_cjk == cue_cjk:
            target_max = max_units
            rebuilt = split_zh_cues_word_safe(strip_annotations(source_text).rstrip("。"), protected_terms, max_units=target_max)
            if len(rebuilt) < min_cues and len(rebuilt) == 1:
                half_u = max(9.5, display_char_units(rebuilt[0]) * 0.58)
                rebuilt = split_zh_cues_word_safe(rebuilt[0], protected_terms, max_units=half_u)
            if rebuilt and not detect_cross_cue_word_splits(rebuilt, protected_terms, source_text=source_text):
                return rebuilt

    # Otherwise merge only adjacent cue pairs that split a lexical word, then re-split word-safely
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

    covered = list(annotated_mask)
    hits: list[dict[str, str]] = []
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

    pieces: list[tuple[bool, str]] = []
    last = 0
    for m in ANNOTATION_RE.finditer(tts_text):
        if m.start() > last:
            pieces.append((False, tts_text[last : m.start()]))
        pieces.append((True, m.group(0)))
        last = m.end()
    if last < len(tts_text):
        pieces.append((False, tts_text[last:]))

    injected_total = 0

    def _inject_plain(chunk: str) -> str:
        nonlocal injected_total
        if not chunk or cjk_count(chunk) == 0:
            return chunk
        spans_to_apply: list[tuple[int, int, str, str]] = []
        taken = [False] * len(chunk)
        for phrase, py in AUTO_ANNOTATE_SORTED:
            if phrase not in chunk:
                continue
            start = 0
            while True:
                idx = chunk.find(phrase, start)
                if idx < 0:
                    break
                end = idx + len(phrase)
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

    rebuilt = "".join(seg if is_ann else _inject_plain(seg) for is_ann, seg in pieces)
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
    if len(words) < 4:
        return en, en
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


def _polish_bilingual_segment_captions(
    seg: dict[str, Any],
    protected_terms: list[str] | None = None,
    *,
    bi_primary_max_units: float = 35.2,
    bi_secondary_max_units: float = 53.0,
) -> bool:
    """Heal mid-word commas and auto-split overlong bilingual caption lines inside `seg['bilingual_cues']` or `caption_text`/`subtext`."""
    changed = False
    if isinstance(seg.get("bilingual_cues"), list) and seg["bilingual_cues"]:
        fake_timed: list[dict[str, Any]] = []
        for i, bc in enumerate(seg["bilingual_cues"]):
            if not isinstance(bc, dict):
                continue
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
        if cleaned_bcs != seg["bilingual_cues"]:
            seg["bilingual_cues"] = cleaned_bcs
            changed = True
        return changed

    if seg.get("caption_text") and seg.get("subtext"):
        raw_zh = str(seg["caption_text"]).strip()
        raw_sub = str(seg["subtext"]).strip()
        healed_zh = heal_zh_spoken_text(raw_zh, protected_terms, max_cjk=34) if cjk_count(raw_zh) > 0 else raw_zh
        if healed_zh != raw_zh:
            seg["caption_text"] = healed_zh
            changed = True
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
) -> tuple[dict[str, Any], dict[str, int]]:
    """First-draft enhancer: heal mid-word commas, fix cross-cue splits, wrap bilingual cues, and inject Tier-1 `<词|PINYIN>` in `tts_text`."""
    out = copy.deepcopy(doc)
    default_lang = str(out.get("language") or "zh").strip().lower()
    stats = {
        "healed_text_units": 0,
        "healed_cue_lists": 0,
        "polyphones_injected": 0,
    }

    for beat in out.get("beats") or []:
        segs = beat.get("segments")
        if isinstance(segs, list) and segs:
            for seg in segs:
                s_lang = str(seg.get("lang") or beat.get("lang") or default_lang).strip().lower()
                s_raw = str(seg.get("text") or "").strip()
                s_tts = str(seg.get("tts_text", s_raw)).strip()
                if s_lang.startswith("zh") or cjk_count(s_raw) > 0:
                    healed_text = heal_zh_spoken_text(s_raw, protected_terms)
                    if healed_text != s_raw:
                        stats["healed_text_units"] += 1
                    new_tts = _reconcile_tts_with_healed_text(s_raw, s_tts, healed_text)
                    if auto_polyphones:
                        new_tts, n_inj = annotate_unambiguous_polyphones(new_tts)
                        stats["polyphones_injected"] += n_inj
                    seg["text"] = healed_text
                    seg["tts_text"] = new_tts
                    if isinstance(seg.get("cues"), list) and seg["cues"]:
                        old_cues = list(seg["cues"])
                        new_cues = heal_zh_cues_list(
                            old_cues,
                            protected_terms,
                            source_text=healed_text,
                            min_cues=len(old_cues),
                        )
                        if new_cues != old_cues:
                            seg["cues"] = new_cues
                            stats["healed_cue_lists"] += 1
                else:
                    if _polish_bilingual_segment_captions(seg, protected_terms):
                        stats["healed_cue_lists"] += 1
            # Keep parent beat `text` / `tts_text` synchronized with segments
            beat["text"] = " ".join(str(s.get("text", "")).strip() for s in segs if str(s.get("text", "")).strip())
            beat["tts_text"] = " ".join(
                str(s.get("tts_text", s.get("text", ""))).strip()
                for s in segs
                if str(s.get("text", "")).strip()
            )
            continue

        b_lang = str(beat.get("lang") or default_lang).strip().lower()
        b_raw = str(beat.get("text") or "").strip()
        b_tts = str(beat.get("tts_text", b_raw)).strip()
        if b_lang.startswith("zh") or cjk_count(b_raw) > 0:
            healed_text = heal_zh_spoken_text(b_raw, protected_terms)
            if healed_text != b_raw:
                stats["healed_text_units"] += 1
            new_tts = _reconcile_tts_with_healed_text(b_raw, b_tts, healed_text)
            if auto_polyphones:
                new_tts, n_inj = annotate_unambiguous_polyphones(new_tts)
                stats["polyphones_injected"] += n_inj
            beat["text"] = healed_text
            beat["tts_text"] = new_tts
            if isinstance(beat.get("cues"), list) and beat["cues"]:
                old_cues = list(beat["cues"])
                new_cues = heal_zh_cues_list(
                    old_cues,
                    protected_terms,
                    source_text=healed_text,
                    min_cues=len(old_cues),
                )
                if new_cues != old_cues:
                    beat["cues"] = new_cues
                    stats["healed_cue_lists"] += 1

    return out, stats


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
    )
    dst = args.narration.resolve() if args.in_place else (args.output.resolve() if args.output else None)
    if dst is not None:
        _atomic_write_json(dst, polished)
    print(json.dumps({"ok": True, "narration": str(args.narration), "written_to": str(dst) if dst else None, **stats}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
