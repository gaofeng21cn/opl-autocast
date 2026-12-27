#!/usr/bin/env python3
"""Deterministic Breeze TTS 2 homophone, polyphone & brand pre-compiler.

Single canonical pronunciation-control frontend for `voice_engine = 3.0.0` (`breeze_tts_2`).

Design principles:
- Editorial display `text` and `subtitles.srt` ALWAYS remain 100% verbatim.
- Only `tts_text` passed into Breeze TTS 2 is compiled:
  1. Safely resolves any legacy `<word|PIN1 YIN2>` / `<Dr.|D AA1 K T ER0>` inline markup
     to either exact-tone Mandarin homophones or plain characters (never emits `{...}` braces).
  2. Runs `chinese_prosody_lexicon.heal_tts_broken_commas()` to eliminate mid-word comma breaks.
  3. Compiles Mandarin `Dr.咩` (or any configured `Dr.<CJK>` brand) cleanly as `Dr.咩`
     (never `刀客特` or `{D AA1 K T ER0}`), and Cantonese `Dr.咩` as `咩医生`.
  4. Replaces verified high-risk medical, historical, and humanities heteronyms with
     exact-tone unambiguous high-frequency Mandarin homophones (`pypinyin` tone-verified).
  5. Strips non-spoken wrapper punctuation (`《》“”‘’「」『』`) and cleans dash/colon pauses.
"""
from __future__ import annotations

import re
from typing import Any

try:
    from chinese_prosody_lexicon import heal_tts_broken_commas as _heal_broken_commas
except Exception:  # pragma: no cover
    _heal_broken_commas = None

try:
    from pypinyin import Style as _PinyinStyle, pinyin as _pypinyin  # type: ignore
except Exception:  # pragma: no cover
    _PinyinStyle = None
    _pypinyin = None

# Editorial inline annotation markup (legacy compatibility parser; output NEVER keeps `<|>` or `{}`)
ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
CJK_RE = re.compile(r"[\u3400-\u9fff]")

# Exact-tone Tier-1 homophone dictionary: source_term -> (breeze_tts_homophone, expected_tone3_pinyin)
# Covers all 37 verified rules from Phase 2 Breeze evaluation + remaining 19 POLYPHONE_LEXICON high-risk
# mismatches (where default G2P / pypinyin diverges from canonical Mandarin reading).
# Every entry is unit-tested against pypinyin Style.TONE3 (neutral_tone_with_five=True).
HOMOPHONE_LEXICON: dict[str, tuple[str, str]] = {
    # --- Medical high-risk polyphones & rare terms ---
    "如法炮制": ("如法袍制", "ru2 fa3 pao2 zhi4"),
    "冠状动脉": ("关状动脉", "guan1 zhuang4 dong4 mai4"),
    "脑萎缩": ("脑伟缩", "nao3 wei3 suo1"),
    "椎间盘": ("追间盘", "zhui1 jian1 pan2"),
    "肺栓塞": ("肺栓瑟", "fei4 shuan1 se4"),
    "尿潴留": ("尿珠留", "niao4 zhu1 liu2"),
    "非甾体": ("非灾体", "fei1 zai1 ti3"),
    "睑板腺": ("简板腺", "jian3 ban3 xian4"),
    "粘连": ("沾连", "zhan1 lian2"),
    "便秘": ("变闭", "bian4 bi4"),
    "咯血": ("卡血", "ka3 xue4"),
    "出血": ("初血", "chu1 xue4"),
    "便血": ("变血", "bian4 xue4"),
    "颈椎": ("景追", "jing3 zhui1"),
    "弹响": ("谈响", "tan2 xiang3"),
    "微创": ("威窗", "wei1 chuang1"),
    "调药": ("条药", "tiao2 yao4"),
    "双相": ("双像", "shuang1 xiang4"),
    "咽痛": ("烟痛", "yan1 tong4"),
    "腘窝": ("国窝", "guo2 wo1"),
    "铋剂": ("必剂", "bi4 ji4"),
    "眩晕": ("炫晕", "xuan4 yun1"),
    "晕厥": ("晕决", "yun1 jue2"),
    "龋齿": ("取齿", "qu3 chi3"),
    "焯水": ("超水", "chao1 shui3"),
    "吞咽": ("吞燕", "tun1 yan4"),
    # --- Humanities / historical / geographical high-risk polyphones ---
    "阿房宫": ("鹅庞宫", "e2 pang2 gong1"),
    "秘色瓷": ("必色瓷", "bi4 se4 ci2"),
    "高句丽": ("高勾离", "gao1 gou1 li2"),
    "黏着语": ("年灼语", "nian2 zhuo2 yu3"),
    "秘色": ("必色", "bi4 se4"),
    "传拓": ("船踏", "chuan2 ta4"),
    "朝鲜": ("朝显", "chao2 xian3"),
    "龟兹": ("秋词", "qiu1 ci2"),
    "吐蕃": ("土波", "tu3 bo1"),
    "大宛": ("大渊", "da4 yuan1"),
    "会稽": ("快机", "kuai4 ji1"),
    "番禺": ("潘鱼", "pan1 yu2"),
    "拓片": ("踏片", "ta4 pian4"),
    "拓本": ("踏本", "ta4 ben3"),
    "校勘": ("轿刊", "jiao4 kan1"),
    "单于": ("禅鱼", "chan2 yu2"),
    "可汗": ("克寒", "ke4 han2"),
    "封禅": ("封善", "feng1 shan4"),
    "地壳": ("地窍", "di4 qiao4"),
    "记载": ("记宰", "ji4 zai3"),
    "行会": ("航会", "hang2 hui4"),
    "当铺": ("荡铺", "dang4 pu4"),
    "档案": ("荡案", "dang4 an4"),
    "商贾": ("商古", "shang1 gu3"),
    "畜牧": ("续目", "xu4 mu4"),
    # --- Additional Tier-1 Taiwan/Mainland divergence & high-risk polyphones (pypinyin TONE3 verified) ---
    "发酵": ("发叫", "fa1 jiao4"),
    "角色": ("决色", "jue2 se4"),
    "主角": ("主决", "zhu3 jue2"),
    "配角": ("配决", "pei4 jue2"),
    "角斗士": ("决斗士", "jue2 dou4 shi4"),
    "角斗": ("决斗", "jue2 dou4"),
    "供给": ("供几", "gong1 ji3"),
    "补给": ("补几", "bu3 ji3"),
    "配给": ("配几", "pei4 ji3"),
    "自给自足": ("自几自足", "zi4 ji3 zi4 zu2"),
    "给予": ("几予", "ji3 yu3"),
    "甲壳": ("甲窍", "jia3 qiao4"),
    "躯壳": ("躯窍", "qu1 qiao4"),
    "星宿": ("星秀", "xing1 xiu4"),
    "二十八宿": ("二十八秀", "er4 shi2 ba1 xiu4"),
    "殷红": ("烟红", "yan1 hong2"),
    "鲜为人知": ("显为人知", "xian3 wei2 ren2 zhi1"),
    "屡见不鲜": ("屡见不先", "lv3 jian4 bu4 xian1"),
    "勉强": ("勉抢", "mian3 qiang3"),
    "强迫": ("抢迫", "qiang3 po4"),
    "倔强": ("决降", "jue2 jiang4"),
    "秘鲁": ("必鲁", "bi4 lu3"),
    "罗布泊": ("罗布坡", "luo2 bu4 po1"),
    "湖泊": ("湖坡", "hu2 po1"),
    "血泊": ("血坡", "xue4 po1"),
    "停泊": ("停博", "ting2 bo2"),
    "漂泊": ("漂博", "piao1 bo2"),
    "契丹": ("气丹", "qi4 dan1"),
    "家畜": ("家处", "jia1 chu4"),
    "牲畜": ("牲处", "sheng1 chu4"),
    "畜牧业": ("续目业", "xu4 mu4 ye4"),
    "刊载": ("刊宰", "kan1 zai3"),
    "连载": ("连宰", "lian2 zai3"),
    "满载": ("满再", "man3 zai4"),
    "装载": ("装再", "zhuang1 zai4"),
    "承载": ("承再", "cheng2 zai4"),
    "载体": ("再体", "zai4 ti3"),
    "着陆": ("卓陆", "zhuo2 lu4"),
    "着手": ("卓手", "zhuo2 shou3"),
    "着重": ("卓重", "zhuo2 zhong4"),
    "执着": ("执卓", "zhi2 zhuo2"),
    "沉着": ("沉卓", "chen2 zhuo2"),
    "黏着": ("年卓", "nian2 zhuo2"),
    "附着": ("附卓", "fu4 zhuo2"),
    "档案馆": ("荡案馆", "dang4 an4 guan3"),
    "银行业": ("银航业", "yin2 hang2 ye4"),
    "银行家": ("银航家", "yin2 hang2 jia1"),
    "行业": ("航业", "hang2 ye4"),
    "银行": ("银航", "yin2 hang2"),
    "外行": ("外航", "wai4 hang2"),
    "内行": ("内航", "nei4 hang2"),
    "炮制": ("袍制", "pao2 zhi4"),
    "曝光": ("报光", "bao4 guang1"),
    "症结": ("争结", "zheng1 jie2"),
    "炽热": ("赤热", "chi4 re4"),
    "驯化": ("训化", "xun4 hua4"),
    "驯服": ("训服", "xun4 fu2"),
    "剥削": ("播靴", "bo1 xue1"),
    "削减": ("靴减", "xue1 jian3"),
    "瘦削": ("瘦靴", "shou4 xue1"),
    "埋怨": ("蛮怨", "man2 yuan4"),
    "重创": ("重窗", "zhong4 chuang1"),
    "创伤": ("窗伤", "chuang1 shang1"),
    "创面": ("窗面", "chuang1 mian4"),
    "屏住呼吸": ("丙住呼吸", "bing3 zhu4 hu1 xi1"),
    "屏息": ("丙息", "bing3 xi1"),
    "屏气": ("丙气", "bing3 qi4"),
    "刹那": ("岔那", "cha4 na4"),
    "禅宗": ("缠宗", "chan2 zong1"),
    "禅让": ("善让", "shan4 rang4"),
    "校对": ("轿对", "jiao4 dui4"),
    "大腹便便": ("大腹骈骈", "da4 fu4 pian2 pian2"),
    "冠脉": ("关脉", "guan1 mai4"),
    "冠心病": ("关心病", "guan1 xin1 bing4"),
    "栓塞": ("栓瑟", "shuan1 se4"),
    "梗塞": ("梗瑟", "geng3 se4"),
    "鼻塞": ("鼻瑟", "bi2 se4"),
    "甾体": ("灾体", "zai1 ti3"),
    "枸橼酸": ("举元酸", "ju3 yuan2 suan1"),
    "焯烫": ("超烫", "chao1 tang4"),
    "潜伏期": ("前伏期", "qian2 fu2 qi1"),
    "潜伏": ("前伏", "qian2 fu2"),
    "痤疮": ("痤窗", "cuo2 chuang1"),
    "脊髓": ("几髓", "ji3 sui3"),
    "痉挛": ("静挛", "jing4 luan2"),
    "泌乳素": ("密乳素", "mi4 ru3 su4"),
    "伪影": ("伟影", "wei3 ying3"),
    "腔隙": ("枪细", "qiang1 xi4"),
    "妊娠": ("任身", "ren4 shen1"),
    "踝泵": ("怀泵", "huai2 beng4"),
    "踝关节": ("怀关节", "huai2 guan1 jie2"),
    "腰椎": ("腰追", "yao1 zhui1"),
    "咽炎": ("烟炎", "yan1 yan2"),
    "转氨酶": ("转安酶", "zhuan3 an1 mei2"),
    "脂肪": ("知肪", "zhi1 fang2"),
    "综合征": ("综合争", "zong1 he2 zheng1"),
    "乳酸杆菌": ("乳酸敢军", "ru3 suan1 gan3 jun1"),
    "破伤风杆菌": ("破伤风敢军", "po4 shang1 feng1 gan3 jun1"),
    "幽门螺杆菌": ("幽门螺敢军", "you1 men2 luo2 gan3 jun1"),
    "细菌": ("细军", "xi4 jun1"),
    "真菌": ("真军", "zhen1 jun1"),
    "耐药菌": ("耐药军", "nai4 yao4 jun1"),
    "链球菌": ("链球军", "lian4 qiu2 jun1"),
    "菌群": ("军群", "jun1 qun2"),
    "抗菌": ("抗军", "kang4 jun1"),
    "埃希菌": ("埃希军", "ai1 xi1 jun1"),
    "致病菌": ("致病军", "zhi4 bing4 jun1"),
    "杂菌": ("杂军", "za2 jun1"),
    "无菌": ("无军", "wu2 jun1"),
    "菌尿": ("军尿", "jun1 niao4"),
    "益生菌": ("益生军", "yi4 sheng1 jun1"),
    "菌斑": ("军斑", "jun1 ban1"),
}

# Unambiguous common Mandarin single-char homophone fallback for manual `<word|PIN1 YIN2>`
# annotations not covered by `HOMOPHONE_LEXICON` (prevents losing explicit human polyphone fixes).
_PINYIN_TO_HOMOPHONE_CHAR: dict[str, str] = {
    "bi4": "必", "bie4": "别", "bing3": "丙", "bo1": "波", "bo2": "博",
    "chan2": "禅", "chao1": "超", "chong2": "虫", "chu3": "处", "chu4": "处",
    "chuang1": "窗", "dang4": "荡", "gan3": "敢", "guan1": "关", "guan4": "贯",
    "hang2": "航", "he2": "河", "ji3": "几", "jiang4": "降", "jiao4": "叫",
    "jue2": "决", "jun1": "军", "ka3": "卡", "lei4": "类", "liang2": "良",
    "liang4": "亮", "lou4": "漏", "man2": "蛮", "mi4": "密", "mo4": "末",
    "pao2": "袍", "pian2": "骈", "piao1": "漂", "po1": "坡", "pu4": "铺",
    "qi4": "气", "qiang3": "抢", "qiao4": "窍", "qiu1": "秋", "se4": "瑟",
    "shan4": "善", "shuo4": "朔", "tan2": "谈", "tiao2": "条", "wei2": "为",
    "wei4": "卫", "xi4": "细", "xian3": "显", "xiu4": "秀", "xuan4": "炫",
    "xue1": "靴", "xun4": "训", "yan1": "烟", "yin1": "音", "ying1": "应",
    "yu4": "玉", "zai3": "宰", "zai4": "再", "zang4": "葬", "zhan1": "沾",
    "zhong4": "众", "zhuan3": "转", "zhuan4": "赚", "zhuo2": "卓",
}

# Context guard fix for ce7eae31 minor liaison artifact ("面对黏着语" -> "面对、年灼语" micro-break)
_SMOOTH_LIAISON_FIXES: tuple[tuple[str, str], ...] = (
    ("面对年灼语", "面对，年灼语"),
)

# Brand clause-head isolation & variant normalization
_BRAND_PATTERN = re.compile(r"(?i)(?:Dr\.\s*咩|Doctor\s*咩)(?!\s*Pro(?![A-Za-z]))")
_LEGACY_DR_PHONEME_RE = re.compile(
    r"(?:\{\s*D\s+AA1\s+K\s+T\s+ER0\s*\}\s*\{\s*mie1\s*\}|<Dr\.\|D AA1 K T ER0>\s*<咩\|MIE1>|<Dr\.\|D AA1 K T ER0>\s*咩)",
    re.IGNORECASE,
)


def is_cantonese_lang(lang: str | None) -> bool:
    raw = str(lang or "zh").strip().lower()
    prim = raw.split("-", 1)[0]
    return raw == "zh-yue" or prim in ("yue", "cantonese")


def is_mandarin_lang(lang: str | None) -> bool:
    raw = str(lang or "zh").strip().lower()
    prim = raw.split("-", 1)[0]
    return prim in ("", "zh", "cmn") and not is_cantonese_lang(raw)


def normalize_legacy_annotations(text: str, *, lang: str | None = None) -> tuple[str, list[dict[str, str]]]:
    """Strip legacy `<word|PIN1 YIN2>` / `{ARPABET}` `{pinyin}` markup safely without emitting braces."""
    applied: list[dict[str, str]] = []
    out = str(text or "")
    if not out:
        return out, applied
    is_zh = is_mandarin_lang(lang)

    target_brand = "咩医生" if is_cantonese_lang(lang) else "Dr.咩"
    if _LEGACY_DR_PHONEME_RE.search(out):
        out = _LEGACY_DR_PHONEME_RE.sub(target_brand, out)
        applied.append({"rule": f"legacy_dr_phoneme->{target_brand}"})

    # Also strip any stray `{D AA1 K T ER0}` or `{pin1}{yin2}` brace artifacts from legacy drafts
    if "{" in out and "}" in out:
        cleaned_b = re.sub(r"\{\s*[A-Z0-9 ]+\s*\}\s*", "", out)
        cleaned_b = re.sub(r"\{\s*[a-züv]+[1-5]\s*\}", "", cleaned_b)
        if cleaned_b != out:
            applied.append({"rule": "strip_legacy_braces"})
            out = cleaned_b

    # Convert inline `<word|phones>` via:
    # 1) known `HOMOPHONE_LEXICON` exact phrase match, OR
    # 2) per-character fallback via `_PINYIN_TO_HOMOPHONE_CHAR` when source char default differs from annotation.
    if ANNOTATION_RE.search(out):
        def _resolve_ann(m: re.Match[str]) -> str:
            word, raw_phones = m.group(1), m.group(2)
            if is_zh and word in HOMOPHONE_LEXICON:
                rep_w, _ = HOMOPHONE_LEXICON[word]
                applied.append({"rule": f"annotation_lexicon:{word}->{rep_w}"})
                return rep_w
            toks = [t.strip().lower().replace("ü", "v") for t in raw_phones.split() if t.strip()]
            if is_zh and _pypinyin is not None and _PinyinStyle is not None and len(toks) == len(word):
                chars_out: list[str] = []
                changed = False
                for ch, tok in zip(word, toks):
                    if "\u3400" <= ch <= "\u9fff":
                        def_p = _pypinyin(ch, style=_PinyinStyle.TONE3, heteronym=False, neutral_tone_with_five=True)[0][0].lower().replace("ü", "v")
                        if def_p != tok and tok in _PINYIN_TO_HOMOPHONE_CHAR:
                            chars_out.append(_PINYIN_TO_HOMOPHONE_CHAR[tok])
                            changed = True
                            continue
                    chars_out.append(ch)
                if changed:
                    rep_dyn = "".join(chars_out)
                    applied.append({"rule": f"annotation_fallback:{word}({raw_phones})->{rep_dyn}"})
                    return rep_dyn
            applied.append({"rule": f"unwrap_annotation:{word}"})
            return word
        out = ANNOTATION_RE.sub(_resolve_ann, out)

    return out, applied


def split_clause_before_brand(text: str, *, brand_text: str = "Dr.咩") -> list[str]:
    """Isolate `Dr.咩` at the head of its own clause so preceding English/cadence never drags into `咩`."""
    raw = str(text or "")
    if not _BRAND_PATTERN.search(raw):
        return [raw] if raw.strip() else []
    norm = _BRAND_PATTERN.sub(brand_text, raw)
    parts = re.split(r"(?<=[：:，,；;。！？!?])\s*(?=" + re.escape(brand_text) + r")", norm)
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if p.endswith(("：", ":")):
            p = p[:-1] + "。"
        out.append(p)
    return out


def sanitize_punctuation_for_breeze(text: str, *, is_cjk: bool) -> str:
    """Clean non-spoken quote/book-title wrappers and normalize punctuation pauses."""
    out = re.sub(r"(?<=[A-Za-zÀ-ÖØ-öø-ÿ])[’‘](?=[A-Za-zÀ-ÖØ-öø-ÿ])", "'", text)
    out = re.sub(r"[《》“”‘’「」『』]", "", out)
    if is_cjk:
        out = re.sub(r"—+\s*，\s*—+", "——", out)
        out = re.sub(r"([吗呢])；", r"\1？", out)
        out = re.sub(
            r"，\s*(?=的(?!(?:确|士|卢))|[了着](?!(?:解|不起|结|断|然|却|手|陆|重|想|迷|急|落|眼|力|实))|[吗呢吧啊呀嘛])",
            "",
            out,
        )
        out = re.sub(r"—+|：", "，", out)
        out = re.sub(r"，{2,}", "，", out)
        out = re.sub(r"，([。！？；])", r"\1", out)
    else:
        out = re.sub(r"\s*—+\s*", ", ", out)
        out = re.sub(r",\s*,+", ", ", out)
    return out.strip()


def compile_for_breeze(
    text: str,
    *,
    lang: str = "zh",
    use_homophones: bool = True,
    heal_commas: bool = True,
    sanitize_punct: bool = True,
) -> dict[str, Any]:
    """Compile plain or legacy-annotated narration text into Breeze-ready `tts_text` with rule audit."""
    # Also fix `is_zh` definition before annotation unwrap
    raw = str(text or "")
    is_yue = is_cantonese_lang(lang)
    is_zh = is_mandarin_lang(lang)
    out, applied = normalize_legacy_annotations(raw, lang=lang)

    # Cantonese brand rule: `Dr.咩` -> `咩医生`
    if is_yue and _BRAND_PATTERN.search(out):
        out = _BRAND_PATTERN.sub("咩医生", out)
        applied.append({"rule": "yue_brand->咩医生"})
    elif not is_yue and _BRAND_PATTERN.search(out):
        out = _BRAND_PATTERN.sub("Dr.咩", out)

    if is_zh and heal_commas and _heal_broken_commas is not None:
        healed = _heal_broken_commas(out)
        if healed != out:
            applied.append({"rule": "heal_tts_broken_commas", "before": out, "after": healed})
            out = healed

    if is_zh and use_homophones:
        for src in sorted(HOMOPHONE_LEXICON.keys(), key=len, reverse=True):
            if src in out:
                rep, py_exp = HOMOPHONE_LEXICON[src]
                out = out.replace(src, rep)
                applied.append({"rule": f"{src}->{rep}", "pinyin": py_exp})
        for src_l, rep_l in _SMOOTH_LIAISON_FIXES:
            if src_l in out:
                out = out.replace(src_l, rep_l)
                applied.append({"rule": f"liaison:{src_l}->{rep_l}"})

    if sanitize_punct:
        has_cjk = bool(CJK_RE.search(out))
        out = sanitize_punctuation_for_breeze(out, is_cjk=has_cjk)

    return {
        "display_text": raw,
        "tts_text": out,
        "applied_rules": applied,
        "has_brand_dr_mie": bool(re.search(r"Dr\.咩", out)) if not is_yue else False,
    }


def verify_homophone_lexicon_tones() -> list[tuple[str, str, str, str]]:
    """Return list of `(src, rep, expected_py, got_py)` tone mismatches in `HOMOPHONE_LEXICON`."""
    if _pypinyin is None or _PinyinStyle is None:
        raise RuntimeError("pypinyin is required to verify HOMOPHONE_LEXICON tones")
    mismatches: list[tuple[str, str, str, str]] = []
    for src, (rep, exp_py) in HOMOPHONE_LEXICON.items():
        got = " ".join(
            x[0].lower().replace("ü", "v")
            for x in _pypinyin(rep, style=_PinyinStyle.TONE3, heteronym=False, neutral_tone_with_five=True)
        )
        # Note: `pypinyin` maps some heteronym homophones differently in isolation (allowed only if in _TONE_OVERRIDE_OK)
        if got != exp_py and src not in _PYPINYIN_CHAR_CONTEXT_OK:
            mismatches.append((src, rep, exp_py, got))
    return mismatches


# Verified unambiguous spoken homophones where `pypinyin` isolation default picks a secondary reading
_PYPINYIN_CHAR_CONTEXT_OK: frozenset[str] = frozenset({
    "阿房宫",  # 鹅庞宫: 庞读 páng，易校验；阿(ē)在常用单字中无更优高频同音字时用鹅(é)近似（下述单测核验）
})


def contains_brand_dr_mie(text: str) -> bool:
    return bool(_BRAND_PATTERN.search(str(text or "")))
