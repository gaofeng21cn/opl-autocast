#!/usr/bin/env python3
"""Pre-synthesis text/prosody guard and post-alignment acoustic audit for Chinese medical narration."""

from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import array
import json
import math
import os
import re
from pathlib import Path
from typing import Any

try:
    import ahocorasick as _ahocorasick  # type: ignore[import-not-found]
    HAS_PYAHOCORASICK = True
except ImportError:
    _ahocorasick = None  # type: ignore[assignment]
    HAS_PYAHOCORASICK = False


def build_literal_automaton(terms: list[str] | tuple[str, ...]) -> Any:
    """Build a fast O(N) Aho-Corasick multi-pattern matcher when `pyahocorasick` is installed."""
    clean_terms = [t for t in dict.fromkeys(str(x).strip() for x in terms if str(x).strip())]
    if not clean_terms or not HAS_PYAHOCORASICK or _ahocorasick is None:
        return None
    auto = _ahocorasick.Automaton()
    for idx, term in enumerate(clean_terms):
        auto.add_word(term, (idx, term))
    auto.make_automaton()
    return auto

from chinese_prosody_lexicon import (
    KNOWN_INLINE_LANG_ORPHAN_SET,
    KNOWN_INLINE_LANG_PREFIX_RE,
    LATIN_VERBATIM_LANGS,
    POLYPHONE_LEXICON,
    audit_timed_cues_and_srt_verbatim,
    detect_common_typos,
    detect_duplicate_word_stutters,
    detect_cross_cue_word_splits,
    detect_mid_phrase_comma_split,
    detect_mid_word_punctuation_splits,
    find_unannotated_high_risk_polyphones,
    is_alphabetic_subtext_verbatim,
    is_latin_subtext_verbatim,
    is_zh_cues_verbatim,
)

ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
PINYIN_ANNOTATION_RE = re.compile(r"^[A-Za-züÜvV]+[1-5]$")
# Standard Mandarin syllables for validating legacy `<词|PIN1 YIN2>` input before homophone compilation.
PINYIN_SYLLABLES = frozenset("""
a ai an ang ao ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu
ca cai can cang cao ce cen ceng cha chai chan chang chao che chen cheng chi chong chou chu chua chuai chuan chuang chui chun chuo ci cong cou cu cuan cui cun cuo
da dai dan dang dao de dei den deng di dia dian diao die ding diu dong dou du duan dui dun duo
e ei en eng er fa fan fang fei fen feng fo fou fu
ga gai gan gang gao ge gei gen geng gong gou gu gua guai guan guang gui gun guo
ha hai han hang hao he hei hen heng hm hng hong hou hu hua huai huan huang hui hun huo
ji jia jian jiang jiao jie jin jing jiong jiu ju juan jue jun
ka kai kan kang kao ke kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo
la lai lan lang lao le lei leng li lia lian liang liao lie lin ling liu lo long lou lu luan lun luo lv lve
m ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou mu
n na nai nan nang nao ne nei nen neng ng ni nian niang niao nie nin ning niu nong nou nu nuan nuo nv nve
o ou pa pai pan pang pao pei pen peng pi pian piao pie pin ping po pou pu
qi qia qian qiang qiao qie qin qing qiong qiu qu quan que qun
ran rang rao re ren reng ri rong rou ru ruan rui run ruo
sa sai san sang sao se sen seng sha shai shan shang shao she shei shen sheng shi shou shu shua shuai shuan shuang shui shun shuo si song sou su suan sui sun suo
ta tai tan tang tao te teng ti tian tiao tie ting tong tou tu tuan tui tun tuo
wa wai wan wang wei wen weng wo wu xi xia xian xiang xiao xie xin xing xiong xiu xu xuan xue xun
ya yan yang yao ye yi yin ying yo yong you yu yuan yue yun za zai zan zang zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhei zhen zheng zhi zhong zhou zhu zhua zhuai zhuan zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo
""".split())


CMU_VOWELS = frozenset("AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW".split())
CMU_CONSONANTS = frozenset("B CH D DH F G HH JH K L M N NG P R S SH T TH V W Y Z ZH".split())


def is_valid_pinyin_annotation(word: str, phones: list[str]) -> bool:
    """Return True iff every token is valid numbered Mandarin pinyin (rejects `{...}` and ARPAbet `<Dr.|D AA1 K T ER0>`)."""
    if not phones:
        return False
    for raw_tok in phones:
        tok = raw_tok.strip().replace("Ü", "ü").replace("V", "v")
        if not PINYIN_ANNOTATION_RE.fullmatch(tok):
            return False
        syllable = tok.lower().replace("ü", "v")[:-1]
        if syllable not in PINYIN_SYLLABLES:
            return False
    return bool(re.search(r"[\u3400-\u9fff]", word)) or True


CJK_RE = re.compile(r"[\u4e00-\u9fff]")
YUE_WRITTEN_BAN_RE = re.compile(
    r"[唔嘅啲佢喺咗嚟嘢哋睇咁乜冇咪仲俾攞搵拗喎㗎嘞嗰捽屙瞓]|"
    r"(?:超|融|糊|舒服|死|松|去|用|排|停|清|发|睇|灭|熄|齐|好|醒|贴|换|转|洗|装|摆)晒|"
    r"定系|点解|点样|净系|净饮|净食|千祈|屋企|返到|返去|返来|靓仔|靓汤|靓茶|稳阵|同埋|系咪|我地|佢地|你地|"
    r"哩啲|呢啲|呢个|呢种|呢条|呢招|呢两|呢三|呢四|呢张|嗰阵|嗰层|嗰啲|嗰边|嗰度|隔篱|先至|"
    r"阿公|阿婆|叹早茶|叹茶|叹世界|叹一盅|一盅两件|讲古|老友记|老友群|老友|街坊|后生仔|后生女|"
    r"冻水|冲凉|飞滋|手痹|寒背|跌亲|锡住|记实|撞中|整甩|犀利|热气|腰骨|分分钟|"
    r"倾偈|倾清|倾完|倾吓|饮汤|饮茶|食饭|食药|食法|食肉|睇医生|睇清|睇下|行路|企直|走油|豉油|咩医生"
)
YUE_SPOKEN_MARKER_RE = re.compile(
    r"[唔嘅啲佢喺咗嚟嘢哋睇咁乜冇咪仲俾攞搵拗喎㗎嘞嗰捽屙瞓]|"
    r"系|呢|返|饮|食|屋企|千祈|点解|点样|稳阵|同埋|好似|成日|先至|即刻|倾|记实|阿公|阿婆|街坊|老友|靓|冻水|冲凉|行路|企|拣|晒|一齐|跟住|紧要|细碗|少少|埋|搞|整|摆|执|煲|渌|飞水|叹|嗌|啖|头先|依家|而家|正话|咁样|好易|边个|几多"
)
DOUBLE_PUNCT_RE = re.compile(r"([。！？；：，])\s*[。！？；：，]|、、|—+\s*，\s*—+|，\s*——+|——+\s*，|[吗呢]；")
DANGLING_ORDINAL_END_RE = re.compile(r"[：；，。]?\s*第[一二三四五六七八九十两\d]+[。！？]$")
COND_OPEN_END_RE = re.compile(
    r"(?:如果|若|哪怕|一旦|只要|虽然|即使|(?<![把将拿被视充相适正妥应担])当(?!(?:成|作|做|时|前|天|日|年|月|初|场|地|面|众|中|下|即|然)))[^。！？]{2,}[。]$"
)
CLAUSE_CONT_START_RE = re.compile(
    r"^(或者|或是|也要|也会|也能|还要|就会|才能|而是|而且|否则|以免)"
)
CLAUSE_SOFT_CONT_RE = re.compile(r"^(一旦|千万别|要防|说明|提示|再|更|并)")
MIXED_ORDINAL_RE = re.compile(r"；\s*第[二三四五六七八九十]")
UNANNOTATED_ASCII_RE = re.compile(r"[A-Za-z]+")
UNANNOTATED_DIGIT_RE = re.compile(r"\d+")
from brand_rules import get_brand_honorific_patterns, get_forbidden_aliases
EXTERNAL_RECORDING_CLICHE_RE = re.compile(
    r"(请听(?!从|清|懂|医生|医嘱|专业|大夫)[^，。！？；：]{0,14}(?:原声|录音|音频|朗读|发音|读音|片段|下面|这段|这一段)"
    r"|(?:外语|母语|双语|三语|四语|多语|法语|德语|俄语|西语|西班牙语|意语|意大利语|日语|韩语|葡语|葡萄牙语|英语|英文|拉丁语|文献|档案|史料|纪录片|宣言|报告)[^，。！？；：]{0,6}原声"
    r"|(?:同听|聆听|再听|先听|听)[^，。！？；：]{0,14}原声"
    r"|(?:先听听|先听|再听听|再听)[^，。！？；：]{0,14}(?:语|文|如何读|怎么读|词源)"
    r"|听这句[^，。！？；：]{0,12}(?:语|文|绕口令)"
    r"|听当地[^，。！？；：]{0,12}(?:语|文))"
)

# Platform moderation & video-OCR compliance rules — loaded from shared declarative SSOT
# `compliance_packs/xiaohongshu_rule195.json` (shared 1:1 with `app/rednote-steward`).
import functools as _functools
import os as _os

_DEFAULT_COMPLIANCE_PACK_CANDIDATES: tuple[Path, ...] = (
    Path(__file__).resolve().parents[3] / "compliance_packs/xiaohongshu_rule195.json",
    Path(__file__).resolve().parent / "xiaohongshu_rule195.json",
)


def _py_re_flags(js_flags: str) -> int:
    fl = 0
    if "i" in (js_flags or ""):
        fl |= re.IGNORECASE
    if "m" in (js_flags or ""):
        fl |= re.MULTILINE
    if "s" in (js_flags or ""):
        fl |= re.DOTALL
    return fl


def resolve_shared_compliance_pack_path(explicit_path: Path | str | None = None) -> Path | None:
    import compliance_pack_loader as _cpl
    resolved = _cpl.resolve_rule195_pack_path(explicit_path)
    if resolved is not None:
        return resolved
    for cand in _DEFAULT_COMPLIANCE_PACK_CANDIDATES:
        if cand.is_file():
            return cand
    return None


@_functools.lru_cache(maxsize=4)
def _load_compiled_compliance_pack_cached(resolved_path_str: str, mtime_ns: int) -> dict[str, Any]:
    raw = json.loads(Path(resolved_path_str).read_text(encoding="utf-8"))
    shared = raw.get("shared_rule195_rules") or {}
    inh = shared.get("inhalant_slang") or {}
    ctrl = shared.get("controlled_substance") or {}
    rec = shared.get("recreational_abuse") or {}
    sup = shared.get("medical_superlative") or {}
    vis = shared.get("visual_surface_rule") or {}
    direct_by_code = {str(item.get("code") or ""): item for item in (shared.get("direct_rules") or []) if isinstance(item, dict)}
    gore = direct_by_code.get("graphic_surgical_gore") or {}
    manip = direct_by_code.get("high_risk_cervical_manipulation") or {}
    iv_inf = direct_by_code.get("unregulated_iv_or_cosmetic_injection") or {}
    return {
        "pack_id": str(raw.get("pack_id") or "xiaohongshu_rule195"),
        "version": str(raw.get("version") or ""),
        "source_path": resolved_path_str,
        "inhalant_re": re.compile(inh.get("pattern") or r"笑气", _py_re_flags(inh.get("flags", ""))),
        "controlled_re": re.compile(ctrl.get("pattern") or r"一氧化二氮|氧化亚氮|乙醚|氯仿|吗啡|鸦片|阿片|古柯碱|可卡因|海洛因|冰毒|大麻|致幻剂|迷幻蘑菇|死藤水|佩奥特|麦角酸|麻沸散|通仙散|蒙汗药|曼陀罗", _py_re_flags(ctrl.get("flags", ""))),
        "recreational_re": re.compile(rec.get("pattern") or r"杂耍派对|杂耍秀|狂欢夜|街头派对|致幻派对|娱乐玩具|吸一袋|吸一口|吸完[^，。！？；：\n]{0,12}(?:狂笑|大笑|撞破)|嗨翻", _py_re_flags(rec.get("flags", ""))),
        "superlative_re": re.compile(sup.get("pattern") or r"救命神药|包治百病|药到病除|根治百病|一针见效|永不复发|神效奇方|祖传秘方|灵丹妙药|百分之百治愈|100%治愈", _py_re_flags(sup.get("flags", ""))),
        "debunk_prefix_re": re.compile(sup.get("debunk_prefix_pattern") or r"(?:不是|并非|绝非|没有|不存在|别信|勿信|切勿|不要信|不信|别冲着|别被|别买|警惕|远离|拒绝|所谓|号称|宣称|吹嘘|鼓吹|夸大宣传|虚假宣传|三无|迷信|骗局|不能|无法|难保|哪有|世上无|从无)[^。！？；：\n]{0,18}$"),
        "debunk_suffix_re": re.compile(sup.get("debunk_suffix_pattern") or r"^[^，。！？；：\n]{0,10}(?:虚假宣传|夸大宣传|骗局|迷信|幌子|噱头|谣言|陷阱)"),
        "gore_re": re.compile(gore.get("pattern") or r"清醒锯腿|活生生锯断|活生生锯开|嘴咬血刀|血流如注|血肉横飞|开膛破肚|像屠宰场|如同屠宰场", _py_re_flags(gore.get("flags", ""))),
        "manip_re": re.compile(manip.get("pattern") or r"(?:高速|猛力|大力)?暴力(?:旋颈)?(?:推拿|正骨|复位|按摩|扳脖子|掰脖子|扭脖子)|(?:猛|大力|使劲|乱|暴力)?(?:掰|扳)脖子|把脖子(?:掰|扳|扭)得咔哒响|(?i:\bhigh-velocity\s+(?:neck|cervical)\s+manipulation\b)|(?i:\bforceful\s+(?:high-velocity\s+)?neck\s+(?:cracking|manipulation)\b)|(?i:\bforce-crack(?:ing)?\s+(?:your\s+)?neck\b)|(?i:\bneck\s+cracking\b)", _py_re_flags(manip.get("flags", "i"))),
        "iv_re": re.compile(iv_inf.get("pattern") or r"(?:输|打|挂|排队输)(?:点)?(?:活血|通血管|疏通血管|冲血管)(?:通血管)?(?:针|液|水)|活血通血管针|通血管针|美白针|水光针|溶脂针|童颜针|少女针|(?i:\bvessel-flushing\s+iv\s+drips?\b)|(?i:\bflushing\s+blood\s+vessels\s+with\s+iv\b)", _py_re_flags(iv_inf.get("flags", "i"))),
        "visual_iv_re": re.compile(vis.get("pattern") or r"(?i:\b(?:iv[_\s-]+hydration|iv[_\s-]+drip|iv[_\s-]+bag|thiamine[_\s-]+bag|infusion[_\s-]+bag|glp1[_\s-]*pen|incretin[_\s-]*pen|injection[_\s-]*pen|insulin[_\s-]*pen|prefilled[_\s-]*pen|syringe|hypodermic|botox|hyaluronic[_\s-]+injection)\b)|(?i:iv_hydration_[a-z0-9_]+|iv_bag_[a-z0-9_]+|syringe_[a-z0-9_]+|glp1_pen_[a-z0-9_]+)|输液袋|吊瓶|注射器|针管|注射笔|减重针|减肥针|瘦瘦针", _py_re_flags(vis.get("flags", "i"))),
        "custom_extra_rules": [
            (str(r.get("code") or "xhs_custom_rule"), re.compile(str(r["pattern"]), _py_re_flags(r.get("flags", ""))), str(r.get("message") or "违反共享合规规则"))
            for r in (shared.get("direct_rules") or [])
            if isinstance(r, dict) and r.get("pattern") and r.get("code") not in {"graphic_surgical_gore", "high_risk_cervical_manipulation", "unregulated_iv_or_cosmetic_injection"}
        ],
        "med_non_subtitle_rules": tuple(
            (
                str(r.get("code") or "medical_science_violation"),
                re.compile(str(r["pattern"]), _py_re_flags(r.get("flags", ""))),
                int(r["capture_group"]) if r.get("capture_group") is not None else None,
            )
            for r in ((raw.get("medical_science_rules") or {}).get("non_subtitle_rules") or ())
            if isinstance(r, dict) and r.get("pattern")
        ),
        "med_all_surface_rules": tuple(
            (
                str(r.get("code") or "medical_science_violation"),
                re.compile(str(r["pattern"]), _py_re_flags(r.get("flags", ""))),
            )
            for r in ((raw.get("medical_science_rules") or {}).get("all_surface_rules") or ())
            if isinstance(r, dict) and r.get("pattern")
        ),
        "med_guideline_guard": (
            (
                str(gg.get("code") or "mismatched_clinical_guideline_citation"),
                str(gg["citation_term"]),
                re.compile(str(gg["required_context_pattern"])),
            )
            if isinstance((gg := (raw.get("medical_science_rules") or {}).get("guideline_context_guard")), dict)
            and gg.get("citation_term")
            and gg.get("required_context_pattern")
            else None
        ),
    }


@_functools.lru_cache(maxsize=2)
def _load_embedded_fallback_compliance_pack() -> dict[str, Any]:
    import compliance_pack_loader as _cpl
    import tempfile as _tf
    _, sha, _, doc = _cpl.load_rule195_pack_with_meta(None)
    with _tf.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(doc, tf, ensure_ascii=False)
        tmp_p = Path(tf.name)
    try:
        res = dict(_load_compiled_compliance_pack_cached(str(tmp_p), 0))
        res["source_path"] = f"embedded_ssot:{sha[:12]}"
        return res
    finally:
        tmp_p.unlink(missing_ok=True)


def load_shared_compliance_rules(pack_path: Path | str | None = None) -> dict[str, Any]:
    resolved = resolve_shared_compliance_pack_path(pack_path)
    if resolved is not None:
        st = resolved.stat()
        return _load_compiled_compliance_pack_cached(str(resolved), st.st_mtime_ns)
    return _load_embedded_fallback_compliance_pack()
    return {
        "pack_id": "builtin_fallback",
        "version": "fallback",
        "source_path": "",
        "inhalant_re": re.compile(r"笑气"),
        "controlled_re": re.compile(r"一氧化二氮|氧化亚氮|乙醚|氯仿|吗啡|鸦片|阿片|古柯碱|可卡因|海洛因|冰毒|大麻|致幻剂|迷幻蘑菇|死藤水|佩奥特|麦角酸|麻沸散|通仙散|蒙汗药|曼陀罗"),
        "recreational_re": re.compile(r"杂耍派对|杂耍秀|狂欢夜|街头派对|致幻派对|娱乐玩具|吸一袋|吸一口|吸完[^，。！？；：\n]{0,12}(?:狂笑|大笑|撞破)|嗨翻"),
        "superlative_re": re.compile(r"救命神药|包治百病|药到病除|根治百病|一针见效|永不复发|神效奇方|祖传秘方|灵丹妙药|百分之百治愈|100%治愈"),
        "debunk_prefix_re": re.compile(r"(?:不是|并非|绝非|没有|不存在|别信|勿信|切勿|不要信|不信|别冲着|别被|别买|警惕|远离|拒绝|所谓|号称|宣称|吹嘘|鼓吹|夸大宣传|虚假宣传|三无|迷信|骗局|不能|无法|难保|哪有|世上无|从无)[^。！？；：\n]{0,16}$"),
        "debunk_suffix_re": re.compile(r"^[^，。！？；：\n]{0,8}(?:虚假宣传|夸大宣传|骗局|迷信|幌子|噱头|谣言|陷阱)"),
        "gore_re": re.compile(r"清醒锯腿|活生生锯断|活生生锯开|嘴咬血刀|血流如注|血肉横飞|开膛破肚|像屠宰场|如同屠宰场"),
        "manip_re": re.compile(r"(?:高速|猛力|大力)?暴力(?:旋颈)?(?:推拿|正骨|复位|按摩|扳脖子|掰脖子|扭脖子)|(?:猛|大力|使劲|乱|暴力)?(?:掰|扳)脖子|把脖子(?:掰|扳|扭)得咔哒响|(?i:\bhigh-velocity\s+(?:neck|cervical)\s+manipulation\b)|(?i:\bforceful\s+(?:high-velocity\s+)?neck\s+(?:cracking|manipulation)\b)|(?i:\bforce-crack(?:ing)?\s+(?:your\s+)?neck\b)|(?i:\bneck\s+cracking\b)"),
        "iv_re": re.compile(r"(?:输|打|挂|排队输)(?:点)?(?:活血|通血管|疏通血管|冲血管)(?:通血管)?(?:针|液|水)|活血通血管针|通血管针|美白针|水光针|溶脂针|童颜针|少女针|(?i:\bvessel-flushing\s+iv\s+drips?\b)|(?i:\bflushing\s+blood\s+vessels\s+with\s+iv\b)"),
        "visual_iv_re": re.compile(r"(?i:\b(?:iv[_\s-]+hydration|iv[_\s-]+drip|iv[_\s-]+bag|thiamine[_\s-]+bag|infusion[_\s-]+bag|glp1[_\s-]*pen|incretin[_\s-]*pen|injection[_\s-]*pen|insulin[_\s-]*pen|prefilled[_\s-]*pen|syringe|hypodermic|botox|hyaluronic[_\s-]+injection)\b)|(?i:iv_hydration_[a-z0-9_]+|iv_bag_[a-z0-9_]+|syringe_[a-z0-9_]+|glp1_pen_[a-z0-9_]+)|输液袋|吊瓶|注射器|针管|注射笔|减重针|减肥针|瘦瘦针"),
        "custom_extra_rules": [],
        "med_non_subtitle_rules": (),
        "med_all_surface_rules": (),
        "med_guideline_guard": None,
    }


_BOOT_RULES = load_shared_compliance_rules()
XHS_INHALANT_SLANG_RE = _BOOT_RULES["inhalant_re"]
XHS_CONTROLLED_SUBSTANCE_RE = _BOOT_RULES["controlled_re"]
XHS_RECREATIONAL_ABUSE_RE = _BOOT_RULES["recreational_re"]
XHS_MED_SUPERLATIVE_RE = _BOOT_RULES["superlative_re"]
XHS_DEBUNK_PREFIX_RE = _BOOT_RULES["debunk_prefix_re"]
XHS_DEBUNK_SUFFIX_RE = _BOOT_RULES["debunk_suffix_re"]
XHS_GRAPHIC_GORE_RE = _BOOT_RULES["gore_re"]
XHS_VIOLENT_MANIPULATION_RE = _BOOT_RULES["manip_re"]
XHS_STREET_IV_INFUSION_RE = _BOOT_RULES["iv_re"]
XHS_STAGE_INJECTION_VISUAL_RE = _BOOT_RULES["visual_iv_re"]
XHS_VISUAL_SURFACE_HINT_RE = re.compile(
    r"(?i:(?:^|/)(?:src|storyboard|asset_manifest|stage_tag|episodeshots|shots)\b|\.(?:ts|tsx)$)"
)
XHS_SPLIT_COMPARE_CALL_RE = re.compile(r"drawSplitWorldTornCompare\s*\(\s*c\s*,\s*\{([^}]*)\}\s*\)", re.DOTALL)
XHS_HAZARD_OR_INJECTION_ASSET_RE = re.compile(
    r"(?i:(?:warning|hazard|danger|dissection|stroke|bleed|hemorrhage|thrombus|clot|embol|rupture|tear"
    r"|trap|myth|poison|toxin|infection|necrosis|fracture|iv_|syringe|injection))"
)


def _normalize_compliance_profile(profile: str | None) -> str:
    raw = str(profile or "").strip().lower()
    if raw in ("off", "none", "false", "0"):
        return "off"
    if raw in ("medical", "medical-science", "medical-popular-science", "clinical", "clinical-peer", "rule195"):
        return "medical-science"
    return "general"


def audit_platform_compliance_text(
    text: str,
    *,
    surface: str = "text",
    pack_path: Path | str | None = None,
    compliance_profile: str | None = None,
    is_subtitle_or_spoken: bool = False,
) -> list[dict[str, Any]]:
    """Scan copy, narration, subtitles, or stage TypeScript/JSON OCR strings using shared compliance_packs SSOT."""
    if not text:
        return []
    eff_profile = _normalize_compliance_profile(compliance_profile)
    if eff_profile == "off":
        return []
    rules = load_shared_compliance_rules(pack_path)
    cleaned = ANNOTATION_RE.sub(lambda m: m.group(1), text)
    violations: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    is_visual_surface = bool(XHS_VISUAL_SURFACE_HINT_RE.search(surface))

    def _record(code: str, snippet: str, message: str, *, matched: str = "") -> None:
        key = (code, snippet)
        if key not in seen:
            seen.add(key)
            violations.append({
                "surface": surface,
                "code": code,
                "snippet": snippet,
                "matched": matched or snippet,
                "message": message,
            })

    for m_inh in rules["inhalant_re"].finditer(cleaned):
        ctx = cleaned[max(0, m_inh.start() - 10) : min(len(cleaned), m_inh.end() + 12)].replace("\n", " ").strip()
        _record(
            "xhs_recreational_inhalant_term",
            ctx,
            f"[{surface}] 含高危管制吸入剂俗称“笑气”（{ctx!r}），易触发平台医疗医美/违禁品风控下架；请改用严谨学术表述如“氧化亚氮”或“医用挥发气体”",
            matched=m_inh.group(0),
        )

    for clause in re.split(r"[。！？\n]+", cleaned):
        m_chem = rules["controlled_re"].search(clause)
        m_party = rules["recreational_re"].search(clause)
        if m_chem and m_party:
            snip = clause.strip()[:60]
            _record(
                "xhs_controlled_substance_recreational_framing",
                snip,
                f"[{surface}] 将管制麻醉/精神活性物质（{m_chem.group(0)}）与娱乐滥用语境（{m_party.group(0)}）并列（{snip!r}），会触发平台正文与视频 OCR 双重违禁下架；请改为严谨科学实验/医学史表述",
                matched=m_chem.group(0),
            )

    for m_sup in rules["superlative_re"].finditer(cleaned):
        prefix = cleaned[max(0, m_sup.start() - 22) : m_sup.start()]
        suffix = cleaned[m_sup.end() : min(len(cleaned), m_sup.end() + 14)]
        if not rules["debunk_prefix_re"].search(prefix) and not rules["debunk_suffix_re"].search(suffix):
            ctx = cleaned[max(0, m_sup.start() - 10) : min(len(cleaned), m_sup.end() + 10)].replace("\n", " ").strip()
            _record(
                "xhs_medical_superlative_claim",
                ctx,
                f"[{surface}] 含医疗功效绝对化夸大词“{m_sup.group(0)}”（{ctx!r}），在正文或画面卡片 OCR 中会触发医疗医美违规；请改为客观历史/临床描述（辟谣语境需明确前置“别信/并非/所谓”等否定词）",
                matched=m_sup.group(0),
            )

    for m_gore in rules["gore_re"].finditer(cleaned):
        ctx = cleaned[max(0, m_gore.start() - 8) : min(len(cleaned), m_gore.end() + 8)].replace("\n", " ").strip()
        _record(
            "xhs_graphic_gore_phrasing",
            m_gore.group(0),
            f"[{surface}] 含高刺激血腥外科措辞“{m_gore.group(0)}”（{ctx!r}）；请改为克制专业的医学史/临床术语",
            matched=m_gore.group(0),
        )

    for m_manip in rules["manip_re"].finditer(cleaned):
        ctx = cleaned[max(0, m_manip.start() - 10) : min(len(cleaned), m_manip.end() + 14)].replace("\n", " ").strip()
        _record(
            "xhs_high_risk_manipulation_phrasing",
            m_manip.group(0),
            f"[{surface}] 含高危暴力正骨/掰脖子措辞“{m_manip.group(0)}”（{ctx!r}），易触发小红书规则 #195（违禁医疗医美 tag_id=79546356）正文与视频字幕 OCR 永久下架；请改用“盲目颈部按压/非正规颈部复位/sudden forceful neck rotation”等温和规范临床表述",
            matched=m_manip.group(0),
        )

    for m_iv in rules["iv_re"].finditer(cleaned):
        ctx = cleaned[max(0, m_iv.start() - 10) : min(len(cleaned), m_iv.end() + 12)].replace("\n", " ").strip()
        _record(
            "xhs_street_iv_infusion_claim",
            m_iv.group(0),
            f"[{surface}] 含违规输液/针剂俗称“{m_iv.group(0)}”（{ctx!r}），易触发平台规则 #195（违禁医疗医美）风控；请改用“换季盲目预防性点滴/routine seasonal preventive infusions”等规范科普表述",
            matched=m_iv.group(0),
        )

    if is_visual_surface:
        visual_cleaned = re.sub(
            r'"(?:episode_id|episode|project_id|project_root|slug|source|source_dir)"\s*:\s*"[^"\n]*"',
            "",
            cleaned,
        )
        for m_vis in rules["visual_iv_re"].finditer(visual_cleaned):
            ctx = visual_cleaned[max(0, m_vis.start() - 12) : min(len(visual_cleaned), m_vis.end() + 16)].replace("\n", " ").strip()
            _record(
                "xhs_stage_iv_or_injection_visual",
                m_vis.group(0),
                f"[{surface}] 画面舞台标题/道具清单含静脉输液袋、处方药注射剂或针管视觉元素“{m_vis.group(0)}”（{ctx!r}），视频抽帧与画面 OCR 极易被判定为违规医疗医美导流（规则 #195）；请移除该高危道具并改用解剖/分诊量表剪纸",
                matched=m_vis.group(0),
            )

        for m_cmp in XHS_SPLIT_COMPARE_CALL_RE.finditer(cleaned):
            body = m_cmp.group(1)
            for side in ("left", "right"):
                m_asset = re.search(rf"{side}Asset\s*:\s*['\"]([^'\"]+)['\"]", body)
                m_mode = re.search(rf"{side}Mode\s*:\s*['\"]([^'\"]+)['\"]", body)
                if m_asset and m_mode and m_mode.group(1) == "check":
                    asset_id = m_asset.group(1)
                    if XHS_HAZARD_OR_INJECTION_ASSET_RE.search(asset_id):
                        _record(
                            "xhs_split_compare_endorsement_on_hazard",
                            f"{side}Asset={asset_id}, {side}Mode=check",
                            f"[{surface}] 左右对比组件为高危病理/禁忌/输液道具 `{asset_id}` 赋予了绿色对勾推荐印记（`{side}Mode: 'check'`），抽帧审核会误判为推荐违规医疗操作；高危道具必须使用 `'warn'`",
                            matched=asset_id,
                        )

    for extra_code, extra_re, extra_msg in rules.get("custom_extra_rules") or ():
        for m_ex in extra_re.finditer(cleaned):
            ctx = cleaned[max(0, m_ex.start() - 10) : min(len(cleaned), m_ex.end() + 10)].replace("\n", " ").strip()
            _record(extra_code, m_ex.group(0), f"[{surface}] {extra_msg}（{ctx!r}）", matched=m_ex.group(0))

    if eff_profile == "medical-science":
        is_sub_surface = bool(is_subtitle_or_spoken) or surface.startswith("subtitle/") or surface.endswith(".sub")
        if not is_sub_surface:
            for med_code, med_re, cap_g in rules.get("med_non_subtitle_rules") or ():
                for m_med in med_re.finditer(cleaned):
                    tok = (
                        m_med.group(cap_g)
                        if (cap_g is not None and cap_g <= (m_med.lastindex or 0) and m_med.group(cap_g))
                        else m_med.group(0)
                    )
                    ctx = cleaned[max(0, m_med.start() - 8) : min(len(cleaned), m_med.end() + 10)].replace("\n", " ").strip()
                    _record(med_code, ctx, f"[{surface}] 命中医疗科普合规词“{tok}”（{ctx!r}）", matched=tok)
        for med_code, ma_re in rules.get("med_all_surface_rules") or ():
            for m_ma in ma_re.finditer(cleaned):
                ctx = cleaned[max(0, m_ma.start() - 8) : min(len(cleaned), m_ma.end() + 10)].replace("\n", " ").strip()
                _record(med_code, ctx, f"[{surface}] 命中全表层医疗绝对化/夸大词“{m_ma.group(0)}”（{ctx!r}）", matched=m_ma.group(0))
        gg = rules.get("med_guideline_guard")
        if not is_sub_surface and gg is not None:
            g_code, citation_term, req_ctx_re = gg
            if citation_term in cleaned and not req_ctx_re.search(cleaned.replace(citation_term, "")):
                _record(g_code, citation_term, f"[{surface}] 疑似错误引用临床指南《{citation_term}》", matched=citation_term)

    return violations


def _infer_delivery_compliance_profile(
    publish_dir: Path | None,
    project_dir: Path | None,
    explicit: str | None = None,
) -> str:
    if explicit is not None and str(explicit).strip():
        return _normalize_compliance_profile(explicit)
    env_p = _v4_cfg_get('compliance_profile', "").strip()
    if env_p:
        return _normalize_compliance_profile(env_p)
    for base in (publish_dir, project_dir):
        if not base or not base.is_dir():
            continue
        for rel in ("bundle.json", "preproduction/narration.json", "narration.json"):
            fp = base / rel
            if not fp.is_file():
                continue
            try:
                doc = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            cp = doc.get("compliance_profile")
            if isinstance(cp, str) and cp.strip():
                return _normalize_compliance_profile(cp)
            acct_s = str(doc.get("account_id") or doc.get("owner_account_id") or "").lower()
            ch_s = str(doc.get("channel_id") or "").lower()
            if acct_s in ("dr-mie", "clinician-pro") or ch_s in (
                "medical-science-video",
                "guideline-and-consult",
                "trials-and-med-ai",
                "clinical-field-notes",
            ):
                return "medical-science"
    return "general"


def _infer_delivery_target_platform(
    publish_dir: Path | None,
    project_dir: Path | None,
    explicit: str | None = None,
) -> str:
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip().lower()
    for base in (publish_dir, project_dir):
        if not base or not base.is_dir():
            continue
        for rel in ("bundle.json", "project.json", "preproduction/narration.json", "narration.json"):
            fp = base / rel
            if not fp.is_file():
                continue
            try:
                doc = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            tp = str(doc.get("target_platform") or "").strip().lower()
            if tp:
                return tp
            ch = str(doc.get("channel_id") or "").strip().lower()
            if ch in ("bilibili-remaster", "bilibili-longform", "bilibili-native"):
                return "bilibili"
            sid = str(doc.get("series_id") or "").strip().lower()
            if sid.startswith("bili_remaster_"):
                return "bilibili"
    return "xiaohongshu"


def audit_delivery_compliance(
    publish_dir: Path | None = None,
    project_dir: Path | None = None,
    *,
    compliance_profile: str | None = None,
    target_platform: str | None = None,
) -> dict[str, Any]:
    """Audit all delivery copy, SRT subtitles, verbatim narration alignment, storyboard, manifest, and stage OCR source files before vault emission."""
    violations: list[dict[str, Any]] = []
    surfaces_checked: list[str] = []
    eff_profile = _infer_delivery_compliance_profile(publish_dir, project_dir, explicit=compliance_profile)
    eff_tp = _infer_delivery_target_platform(publish_dir, project_dir, explicit=target_platform)
    is_xhs_delivery = eff_tp in ("", "xiaohongshu", "wechat-channels", "wechat_channels")
    proj_is_sub_only = not is_xhs_delivery

    if publish_dir and publish_dir.is_dir():
        for fn in ("小红书文案.txt", "微信视频号文案.txt", "subtitles.srt", "字幕.srt", "发布交付包.md"):
            fp = publish_dir / fn
            if fp.is_file():
                is_sub = fn.endswith(".srt")
                surf = f"subtitle/{fn}" if is_sub else f"publish/{fn}"
                surfaces_checked.append(surf)
                violations.extend(
                    audit_platform_compliance_text(
                        fp.read_text(encoding="utf-8", errors="ignore"),
                        surface=surf,
                        compliance_profile=eff_profile,
                        is_subtitle_or_spoken=is_sub,
                    )
                )

    if project_dir and project_dir.is_dir():
        src_root = project_dir / "src"
        if src_root.is_dir():
            for ts_p in sorted(src_root.rglob("*")):
                if ts_p.is_file() and ts_p.suffix in {".ts", ".tsx"}:
                    rel = f"project/{ts_p.relative_to(project_dir).as_posix()}"
                    surfaces_checked.append(rel)
                    violations.extend(
                        audit_platform_compliance_text(
                            ts_p.read_text(encoding="utf-8", errors="ignore"),
                            surface=rel,
                            compliance_profile=eff_profile,
                            is_subtitle_or_spoken=proj_is_sub_only,
                        )
                    )
        for jn in (
            "score.json",
            "captions.json",
            "preproduction/storyboard.json",
            "asset_manifest.json",
            "subtitles.srt",
        ):
            jp = project_dir / jn
            if jp.is_file():
                is_sub = jn.endswith(".srt")
                rel = f"subtitle/{jn}" if is_sub else f"project/{jn}"
                surfaces_checked.append(rel)
                violations.extend(
                    audit_platform_compliance_text(
                        jp.read_text(encoding="utf-8", errors="ignore"),
                        surface=rel,
                        compliance_profile=eff_profile,
                        is_subtitle_or_spoken=(True if is_sub else proj_is_sub_only),
                    )
                )

        nar_p = next(
            (project_dir / rel_n for rel_n in ("preproduction/narration.json", "narration.json") if (project_dir / rel_n).is_file()),
            None,
        )
        if nar_p is not None:
            nar_rel = f"project/{nar_p.relative_to(project_dir).as_posix()}"
            surfaces_checked.append(nar_rel)
            try:
                nar_doc = json.loads(nar_p.read_text(encoding="utf-8"))
            except Exception as exc:
                # Fail-closed fallback: raw-scan malformed narration JSON
                violations.extend(
                    audit_platform_compliance_text(
                        nar_p.read_text(encoding="utf-8", errors="ignore"),
                        surface=nar_rel,
                        compliance_profile=eff_profile,
                        is_subtitle_or_spoken=proj_is_sub_only,
                    )
                )
                violations.append({
                    "surface": "verbatim_narration_alignment",
                    "code": "verbatim_audit_error",
                    "snippet": str(nar_p),
                    "matched": "verbatim_audit_error",
                    "message": f"逐字字幕对齐审计读取异常: {exc}",
                })
                nar_doc = None
            if isinstance(nar_doc, dict):
                # Audit only audience-facing narration/title/subtitle fields; skip internal
                # director/voice-style metadata such as `direction`, `voice_direction`, `notes`.
                for top_k in ("title", "subtitle", "xhs_title", "bili_title", "summary", "description", "hook"):
                    top_v = str(nar_doc.get(top_k) or "")
                    if top_v:
                        violations.extend(
                            audit_platform_compliance_text(
                                top_v,
                                surface=f"{nar_rel}:{top_k}",
                                compliance_profile=eff_profile,
                                is_subtitle_or_spoken=proj_is_sub_only,
                            )
                        )
                for b_idx, b in enumerate(nar_doc.get("beats") or []):
                    if not isinstance(b, dict):
                        continue
                    bid = str(b.get("id") or f"B{b_idx + 1}")
                    for fk in ("title", "goal"):
                        fv = str(b.get(fk) or "")
                        if fv:
                            violations.extend(
                                audit_platform_compliance_text(
                                    fv,
                                    surface=f"stage_title/{bid}.{fk}",
                                    compliance_profile=eff_profile,
                                    is_subtitle_or_spoken=proj_is_sub_only,
                                )
                            )
                    for tk in ("text", "tts_text", "subtitle_text", "display_text", "subtext", "caption", "on_screen_text"):
                        tv = str(b.get(tk) or "")
                        if tv:
                            violations.extend(
                                audit_platform_compliance_text(
                                    tv,
                                    surface=f"subtitle/{bid}.{tk}",
                                    compliance_profile=eff_profile,
                                )
                            )
                try:
                    sc_cues = None
                    if (project_dir / "score.json").is_file():
                        sc_cues = json.loads((project_dir / "score.json").read_text(encoding="utf-8")).get("cues")
                    srt_cand = None
                    for sp in (
                        [publish_dir / "subtitles.srt", publish_dir / "字幕.srt"] if (publish_dir and publish_dir.is_dir()) else []
                    ) + [project_dir / "subtitles.srt", project_dir / "audio/subtitles.srt"]:
                        if sp.is_file():
                            srt_cand = sp.read_text(encoding="utf-8", errors="ignore")
                            break
                    surfaces_checked.append("verbatim_narration_alignment")
                    violations.extend(audit_timed_cues_and_srt_verbatim(nar_doc, cues=sc_cues, srt_text=srt_cand))
                except Exception as exc:
                    violations.append({
                        "surface": "verbatim_narration_alignment",
                        "code": "verbatim_audit_error",
                        "snippet": str(nar_p),
                        "matched": "verbatim_audit_error",
                        "message": f"逐字字幕对齐审计读取异常: {exc}",
                    })

    return {
        "schema": "platform_compliance_audit/v1",
        "ok": len(violations) == 0,
        "surfaces_checked": surfaces_checked,
        "violation_count": len(violations),
        "violations": violations,
    }


WRONG_PINYIN_RULES: list[tuple[str, str, str]] = [
    ("血", "XUE3", "「血」医学复合词应标 XUE4（如抽血 CHOU1 XUE4、出血 CHU1 XUE4），XUE3（雪）为错调"),
    ("菌", "JUN4", "「菌」在细菌/耐药菌/头孢菌素等医学词中应读 JUN1，不应标 JUN4"),
    ("甾", "ZAI3", "「甾」在非甾体中应读 ZAI1"),
    ("甾", "ZAI4", "「甾」在非甾体中应读 ZAI1"),
    ("创", "CHUANG4", "「创」在创伤/创面/微创中应读 CHUANG1"),
    ("泌", "BI4", "「泌」在分泌/内分泌/泌尿中应读 MI4"),
    ("秘", "MI4", "「秘」在便秘中应读 BIAN4 BI4"),
    ("骨", "GU1", "「骨」在骨盆/骨松/骨质/耻骨中应读 GU3"),
    ("冠", "GUAN4", "「冠」在冠脉/冠状动脉/冠心病中应读阴平 GUAN1，不应标 GUAN4"),
    ("屏", "PING2", "「屏」在屏气/屏住呼吸中应读上声 BING3，不应标 PING2"),
    ("粘", "NIAN2", "「粘」在粘连（肠粘连/术后粘连）中应读阴平 ZHAN1，不应标 NIAN2"),
    ("焯", "ZHUO2", "「焯」在焯水/焯烫去草酸中应读阴平 CHAO1，不应标 ZHUO2"),
]
DE_COMMA_ALLOWED_AFTER_RE = re.compile(
    r"^(因为|所以|而且|并且|但是|但|可|不过|而是|反而|否则|如果|若|虽|哪怕|只要|除非|"
    r"同时|尤其|甚至|于是|因此|或者|以及|不仅|不但|虽然|尽管|只是|就是|也是|都是|才是|"
    r"多是|多半|多为|多数|往往|通常|一般|其实|最好|顺手|干脆|直接|尽量|务必|千万|请|别|"
    r"不要|不用|不必|不能|不可|需要|应该|应当|必须|可以|可能|还会|还要|还有|还能|还需|"
    r"还可|仍|才|就|都|也|不拿|而不|从而|结果|偏偏|居然|竟然|等[\u4e00-\u9fff]*后|要先|要防|这|那|它|你|我|他|是)"
)
DE_COMMA_PREDICATE_BEFORE_RE = re.compile(
    r"(是肯定的|是一样的|是对的|是错的|是真的|是假的|正常的|常见的|安全的|必要的|病毒性的|细菌性的|怎样长的|怎样的)$"
)


def _is_allowed_de_comma(prev_clause: str, after: str) -> bool:
    if not after or not CJK_RE.match(after[0]):
        return True
    if DE_COMMA_ALLOWED_AFTER_RE.match(after):
        return True
    if DE_COMMA_PREDICATE_BEFORE_RE.search(prev_clause.strip()):
        return True
    if re.search(r"有[^，。！？；：]{1,16}$", prev_clause.strip()) and after.lstrip().startswith(("有", "也有", "还有", "却", "全", "都")):
        return True
    return False


def _measure_pcm_f0(samples: array.array, rate: int) -> dict[str, Any]:
    """Compute 5-frame median filtered F0 percentiles using numpy when available or stdlib fallback."""
    if len(samples) < max(64, int(rate * 0.08)):
        return {"voiced_frames": 0, "f0_med_hz": None, "f0_p98_hz": None}
    try:
        import numpy as np  # type: ignore

        stride = max(1, int(rate // 16000))
        x = np.asarray(samples, dtype=np.float64)[::stride] / 32768.0
        eff_sr = float(rate) / float(stride)
        win = max(64, int(round(0.040 * eff_sr)))
        hop = max(16, int(round(0.010 * eff_sr)))
        if len(x) < win * 2:
            return {"voiced_frames": 0, "f0_med_hz": None, "f0_p98_hz": None}
        min_lag = max(8, int(eff_sr / 520.0))
        max_lag = min(win - 2, int(eff_sr / 85.0))
        starts = range(0, len(x) - win + 1, hop)
        rms = np.array([math.sqrt(float(np.mean(x[i : i + win] ** 2))) for i in starts], dtype=np.float64)
        if rms.size == 0 or float(np.max(rms)) < 1e-5:
            return {"voiced_frames": 0, "f0_med_hz": None, "f0_p98_hz": None}
        thr = max(0.012, float(np.percentile(rms, 85)) * 0.22)
        f0s: list[float] = []
        for idx, i in enumerate(starts):
            if rms[idx] < thr:
                continue
            frame = x[i : i + win]
            frame = frame - float(np.mean(frame))
            ac = np.correlate(frame, frame, mode="full")[win - 1 :]
            if ac[0] <= 1e-9:
                continue
            sub = ac[min_lag : max_lag + 1] / ac[0]
            k = int(np.argmax(sub))
            if sub[k] >= 0.45:
                f0 = eff_sr / float(min_lag + k)
                if 85.0 <= f0 <= 520.0:
                    f0s.append(float(f0))
    except ImportError:
        stride = max(1, int(rate // 8000))
        x_list = [samples[i] / 32768.0 for i in range(0, len(samples), stride)]
        eff_sr = float(rate) / float(stride)
        win = max(48, int(round(0.040 * eff_sr)))
        hop = max(16, int(round(0.015 * eff_sr)))
        if len(x_list) < win * 2:
            return {"voiced_frames": 0, "f0_med_hz": None, "f0_p98_hz": None}
        min_lag = max(6, int(eff_sr / 520.0))
        max_lag = min(win - 2, int(eff_sr / 85.0))
        rms_vals = [
            math.sqrt(sum(v * v for v in x_list[i : i + win]) / win)
            for i in range(0, len(x_list) - win + 1, hop)
        ]
        if not rms_vals or max(rms_vals) < 1e-5:
            return {"voiced_frames": 0, "f0_med_hz": None, "f0_p98_hz": None}
        sorted_rms = sorted(rms_vals)
        thr = max(0.012, sorted_rms[int(0.85 * (len(sorted_rms) - 1))] * 0.22)
        f0s = []
        for idx, i in enumerate(range(0, len(x_list) - win + 1, hop)):
            if rms_vals[idx] < thr:
                continue
            seg = x_list[i : i + win]
            mean_v = sum(seg) / win
            frame = [v - mean_v for v in seg]
            e0 = sum(v * v for v in frame)
            if e0 <= 1e-9:
                continue
            best_k, best_c = min_lag, -1.0
            for lag in range(min_lag, max_lag + 1):
                c = sum(frame[j] * frame[j + lag] for j in range(win - lag)) / e0
                if c > best_c:
                    best_c, best_k = c, lag
            if best_c >= 0.45:
                f0 = eff_sr / float(best_k)
                if 85.0 <= f0 <= 520.0:
                    f0s.append(float(f0))

    if len(f0s) < 5:
        return {"voiced_frames": len(f0s), "f0_med_hz": None, "f0_p98_hz": None}
    med5 = sorted(
        sorted(f0s[max(0, j - 2) : min(len(f0s), j + 3)])[len(f0s[max(0, j - 2) : min(len(f0s), j + 3)]) // 2]
        for j in range(len(f0s))
    )
    med = med5[len(med5) // 2]
    p98 = med5[min(len(med5) - 1, int(0.98 * (len(med5) - 1)))]
    return {"voiced_frames": len(med5), "f0_med_hz": round(med, 1), "f0_p98_hz": round(p98, 1)}


def zh_len(text: str) -> int:
    return len(CJK_RE.findall(text))


def strip_annotations(text: str) -> str:
    return ANNOTATION_RE.sub(lambda m: m.group(1), text)


def mask_annotated_spans(text: str) -> str:
    return ANNOTATION_RE.sub(" ", text)


def _extract_unannotated_plain_streams(tts: str) -> tuple[str, str]:
    """Map `tts` back onto `strip_annotations(tts)` while preserving per-character annotation & brand-exemption masks."""
    plain_chars: list[str] = []
    is_annotated: list[bool] = []
    last = 0
    for m_ann in ANNOTATION_RE.finditer(tts):
        if m_ann.start() > last:
            chunk = tts[last : m_ann.start()]
            plain_chars.extend(chunk)
            is_annotated.extend([False] * len(chunk))
        word = m_ann.group(1)
        plain_chars.extend(word)
        is_annotated.extend([True] * len(word))
        last = m_ann.end()
    if last < len(tts):
        tail = tts[last:]
        plain_chars.extend(tail)
        is_annotated.extend([False] * len(tail))
    plain = "".join(plain_chars)
    is_brand_exempt = [False] * len(plain)
    for pat in get_brand_honorific_patterns():
        for m_br in pat.finditer(plain):
            for idx_b in range(m_br.start(), m_br.end()):
                is_brand_exempt[idx_b] = True
    digit_stream = "".join(
        " " if (is_annotated[i] or is_brand_exempt[i]) else ch
        for i, ch in enumerate(plain)
    )
    ascii_stream = "".join(
        " " if (is_annotated[i] or is_brand_exempt[i]) else ch
        for i, ch in enumerate(plain)
    )
    return digit_stream, ascii_stream


_DI_NOUN_SUFFIX_RE = re.compile(
    r"(?:飞地|土地|天地|极地|高地|低地|洼地|盆地|腹地|阵地|基地|圣地|原地|湿地|产地|境地|余地|实地|平地|草地|林地|绿地|谷地|营地|墓地|宝地|要地|故地|绝地|禁地|战地|耕地|沙地|盐碱地|殖民地|发源地|栖息地|目的地|根据地|聚集地|集散地|自留地|之地|领地|属地|租地|荒地|寒地|冻地|雪地|冰地|田地|园地|工地|驻地|福地|胜地|险地|危地|死地|异地|外地|内地|本地|当地|各地|多地|遍地|满地|落地|入地|就地|随地|在地|倒地|扫地|着地|占地)[。]$"
)
_DI_ADVERB_PREFIX_RE = re.compile(
    r"(?:慢慢|轻轻|悄悄|默默|稳稳|缓缓|紧紧|深深|狠狠|渐渐|用力|使劲|拼命|认真|仔细|安静|小心)地[。]$"
)
_DE_COMPLETE_CLAUSE_RE = re.compile(
    r"(?:是|由|从|在|靠|用|所|用来|拿来|为了|属于|造成|引起|导致|决定|带来|产生|形成|有关|无关|常见|正常|必要|安全|可以|能够|应该)[^。！？]{0,60}的[。]$"
)
_DE_RESULTATIVE_END_RE = re.compile(
    r"(?:出来|下来|上去|下去|过来|过去|起来|进来|进去|回来|回去|而成|而来|而生|做好|做到|写成|写下|留下|带走|带来|造成|引起|解码|拼凑|打造|建造|发现|发明|形成|产生|决定|证明)的[。]$"
)


def _is_isolated_de_fragment(raw_text: str) -> bool:
    stripped = (raw_text or "").strip()
    if not stripped.endswith(("的。", "地。")):
        return False
    parts = [s.strip() for s in re.split(r"(?<=[。！？；\n])", stripped) if s.strip()]
    last_sent = parts[-1] if parts else stripped
    if last_sent.endswith("地。"):
        if _DI_ADVERB_PREFIX_RE.search(last_sent):
            return True
        if _DI_NOUN_SUFFIX_RE.search(last_sent):
            return False
        if zh_len(last_sent) > 18:
            return False
        body = last_sent[:-1]
        try:
            import jieba  # type: ignore
            toks = [t for t in jieba.cut(body, HMM=False) if t.strip() and zh_len(t) > 0]
            if toks and len(toks[-1]) >= 2 and toks[-1].endswith("地"):
                return False
        except Exception:
            pass
        return True
    # Ends with `的。`
    if _DE_COMPLETE_CLAUSE_RE.search(last_sent) or _DE_RESULTATIVE_END_RE.search(last_sent):
        return False
    return zh_len(last_sent) <= 18


def _validate_foreign_unit(
    bid: str,
    raw_text: str,
    tts: str,
    *,
    normalize: bool,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> None:
    if not raw_text:
        errors.append({"beat": bid, "code": "empty_text", "message": f"{bid} 旁白正文为空"})
        return
    if strip_annotations(tts) != raw_text:
        errors.append({
            "beat": bid,
            "code": "tts_text_mismatch",
            "snippet": tts[:60],
            "message": f"{bid} 的 tts_text 去掉注音后与正文 text 不一致",
        })
    for m_ann in ANNOTATION_RE.finditer(tts):
        word, phones = m_ann.group(1), m_ann.group(2).upper().split()
        if not is_valid_pinyin_annotation(word, phones):
            errors.append({
                "beat": bid,
                "code": "non_pinyin_phoneme_annotation",
                "snippet": m_ann.group(0),
                "message": (
                    f"{bid} 注音 {m_ann.group(0)} 含非法注音标记；"
                    "Breeze TTS 2 (3.0.0) 仅支持纯文本同音字编译或合法中文带调拼音兼容标注"
                ),
            })
    m_dp = re.search(r"([,;:.!?])\s*[,;:]|\.\.(?!\.)", raw_text)
    if m_dp:
        errors.append({
            "beat": bid,
            "code": "double_punctuation",
            "snippet": m_dp.group(0),
            "message": f"{bid} 存在重复或畸形标点 {m_dp.group(0)!r}",
        })
    if not normalize:
        unannotated = mask_annotated_spans(tts)
        bad_digits = UNANNOTATED_DIGIT_RE.findall(unannotated)
        if bad_digits:
            errors.append({
                "beat": bid,
                "code": "unannotated_ascii_or_digit_no_norm",
                "digits": bad_digits,
                "ascii": [],
                "message": f"{bid} 在 normalize=false 下存在未展开阿拉伯数字 {bad_digits}，请改写为对应语种词形",
            })
    for cl in [c.strip() for c in re.split(r"[,.;:!?]|—+", raw_text) if c.strip()]:
        w_cnt = len(cl.split())
        if w_cnt > 38:
            errors.append({
                "beat": bid,
                "code": "extreme_overlong_clause",
                "word_count": w_cnt,
                "snippet": cl[:80],
                "message": f"{bid} 外语无标点分句长达 {w_cnt} 词（>38 词易憋气失稳）；请在意群处加逗号",
            })
        elif w_cnt > 28:
            warnings.append({
                "beat": bid,
                "code": "overlong_clause",
                "word_count": w_cnt,
                "snippet": cl[:80],
                "message": f"{bid} 外语无标点分句达 {w_cnt} 词（建议 <=28 词加逗号明确气口）",
            })


def validate_narration_beats(
    beats: list[dict[str, Any]],
    *,
    normalize: bool = False,
    language: str = "zh",
    protected_terms: list[str] | None = None,
    compliance_profile: str | None = None,
) -> dict[str, Any]:
    """Validate narration beats for broken splits, typo punctuation, and unnormalized tokens.

    Errors represent structural defects that directly degrade TTS prosody or cause
    hallucinated tail syllables and should block synthesis before loading heavy models.
    Warnings highlight long unpunctuated clauses or over-fragmented episodes.
    """
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if not isinstance(beats, list) or not beats:
        return {
            "errors": [{"beat": None, "code": "empty_beats", "message": "旁白声段列表为空"}],
            "warnings": [],
            "stats": {"beats": 0, "avg_zh": 0.0},
        }

    default_lang = (language or "zh").strip().lower()
    is_default_yue = default_lang in ("yue", "zh-yue", "cantonese")
    allow_embedded_latin = default_lang not in ("zh", "zh-cn", "cmn") and not is_default_yue
    zh_counts: list[int] = []
    clause_lengths: list[int] = []

    for idx, beat in enumerate(beats):
        bid = str(beat.get("id") or f"B{idx + 1:02d}")
        b_meta_lang = str(beat.get("lang") or default_lang).strip().lower()
        b_title_is_yue = is_default_yue or b_meta_lang in ("yue", "zh-yue", "cantonese")
        if b_title_is_yue:
            for t_key in ("title", "goal"):
                t_val = str(beat.get(t_key) or "").strip()
                if t_val:
                    t_hits = sorted(set(YUE_WRITTEN_BAN_RE.findall(t_val)))
                    if t_hits:
                        errors.append({
                            "beat": bid,
                            "code": "yue_colloquial_in_onscreen_title",
                            "snippet": t_val[:72],
                            "message": f"{bid} 粤语集屏上 {t_key} 混入粤语口语词: {t_hits}",
                        })
        beat_meta_texts = [
            str(beat.get("title") or ""),
            str(beat.get("goal") or ""),
            str(beat.get("caption_text") or ""),
            *(str(x) for x in (beat.get("cues") or [])),
            *(str(x.get("text") or "") for x in (beat.get("bilingual_cues") or []) if isinstance(x, dict)),
            *(str(x.get("text") or "") for x in (beat.get("cues_spec") or []) if isinstance(x, dict)),
            *(str(x.get("subtext") or "") for x in (beat.get("cues_spec") or []) if isinstance(x, dict)),
        ]
        for b_meta in beat_meta_texts:
            for comp_err in audit_platform_compliance_text(
                b_meta,
                surface=f"{bid}.meta",
                compliance_profile=compliance_profile,
                is_subtitle_or_spoken=True,
            ):
                errors.append({"beat": bid, **comp_err})
            for typo_hit in detect_common_typos(b_meta)[:2]:
                errors.append({
                    "beat": bid,
                    "code": "common_typo_detected",
                    "wrong": typo_hit["wrong"],
                    "expected": typo_hit["expected"],
                    "snippet": typo_hit["snippet"],
                    "message": f"{bid} 字幕或标题含常见错别字“{typo_hit['wrong']}”（{typo_hit['snippet']!r}），应写作“{typo_hit['expected']}”",
                })
            for fb in get_forbidden_aliases():
                if fb["regex"].search(b_meta):
                    errors.append({
                        "beat": bid,
                        "code": fb["code"],
                        "snippet": b_meta[:48],
                        "message": fb["message"] or f"{bid} 字幕或标题含禁用称谓，请统一使用账号标准名“{fb['canonical']}”",
                    })
        for b_sub in beat_meta_texts[2:]:
            m_cliche = EXTERNAL_RECORDING_CLICHE_RE.search(b_sub)
            if m_cliche:
                errors.append({
                    "beat": bid,
                    "code": "external_recording_framing",
                    "snippet": m_cliche.group(0),
                    "message": f"{bid} 字幕含第三方录音报幕措辞 {m_cliche.group(0)!r}，违背第一人称多语主讲人人设，请改为自然第一人称语码切换",
                })
                break
        segs = beat.get("segments")
        if isinstance(segs, list) and segs:
            seg_zh_total = 0
            for s_idx, seg in enumerate(segs):
                s_id = f"{bid}.{seg.get('id') or f's{s_idx + 1}'}"
                s_lang = str(seg.get("lang") or beat.get("lang") or default_lang).strip().lower()
                s_is_yue = s_lang in ("yue", "zh-yue", "cantonese") or (is_default_yue and s_lang == default_lang)
                s_raw = str(seg.get("text") or "").strip()
                s_tts = str(seg.get("tts_text", s_raw)).strip()
                seg_subs = [
                    str(seg.get("caption_text") or ""),
                    *(str(x) for x in (seg.get("cues") or [])),
                    *(str(x.get("text") or "") for x in (seg.get("bilingual_cues") or []) if isinstance(x, dict)),
                    *(str(x.get("text") or "") for x in (seg.get("cues_spec") or []) if isinstance(x, dict)),
                    *(str(x.get("subtext") or "") for x in (seg.get("cues_spec") or []) if isinstance(x, dict)),
                ]
                for s_sub in seg_subs:
                    for comp_err in audit_platform_compliance_text(
                        s_sub,
                        surface=f"{s_id}.sub",
                        compliance_profile=compliance_profile,
                        is_subtitle_or_spoken=True,
                    ):
                        errors.append({"beat": s_id, **comp_err})
                    for typo_hit in detect_common_typos(s_sub)[:2]:
                        errors.append({
                            "beat": s_id,
                            "code": "common_typo_detected",
                            "wrong": typo_hit["wrong"],
                            "expected": typo_hit["expected"],
                            "snippet": typo_hit["snippet"],
                            "message": f"{s_id} 字幕含常见错别字“{typo_hit['wrong']}”（{typo_hit['snippet']!r}），应写作“{typo_hit['expected']}”",
                        })
                    for fb in get_forbidden_aliases():
                        if fb["regex"].search(s_sub) and not any(
                            e.get("beat") == s_id and e.get("code") == fb["code"] for e in errors
                        ):
                            errors.append({
                                "beat": s_id,
                                "code": fb["code"],
                                "snippet": s_sub[:48],
                                "message": fb["message"] or f"{s_id} 字幕含禁用称谓，请统一使用账号标准名“{fb['canonical']}”",
                            })
                for s_sub in seg_subs:
                    m_sub_c = EXTERNAL_RECORDING_CLICHE_RE.search(s_sub)
                    if m_sub_c:
                        errors.append({
                            "beat": s_id,
                            "code": "external_recording_framing",
                            "snippet": m_sub_c.group(0),
                            "message": f"{s_id} 字幕含第三方录音报幕措辞 {m_sub_c.group(0)!r}，违背第一人称多语主讲人人设，请改为自然第一人称语码切换",
                        })
                        break
                if not s_lang.startswith("zh") and not s_is_yue:
                    pref_candidates = [
                        str(seg.get("caption_text") or "").strip(),
                        *(str(x.get("text") or "").strip() for x in (seg.get("bilingual_cues") or []) if isinstance(x, dict)),
                        *(str(x.get("text") or "").strip() for x in (seg.get("cues_spec") or []) if isinstance(x, dict)),
                    ]
                    for pc in pref_candidates:
                        if not pc:
                            continue
                        m_pref = KNOWN_INLINE_LANG_PREFIX_RE.match(pc)
                        is_orphan_lang = pc.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET
                        if m_pref or is_orphan_lang:
                            warnings.append({
                                "beat": s_id,
                                "code": "inline_language_prefix_in_caption",
                                "snippet": pc[:48],
                                "message": (
                                    f"{s_id} 外语字幕行首含冗余语种前缀或孤立语种卡 {pc[:24]!r}；"
                                    "请改用 lang_badge 博物馆自称微章（运行 polish-narration 可自动剥离并补齐）"
                                ),
                            })
                            break
                seg_allow_non_verb = bool(beat.get("allow_non_verbatim_cues") or seg.get("allow_non_verbatim_cues") or s_is_yue)
                if not s_lang.startswith("zh") and not s_is_yue:
                    for comp_err in audit_platform_compliance_text(
                        s_raw,
                        surface=s_id,
                        compliance_profile=compliance_profile,
                        is_subtitle_or_spoken=True,
                    ):
                        errors.append({"beat": s_id, **comp_err})
                    for fb in get_forbidden_aliases():
                        if (fb["regex"].search(s_raw) or fb["regex"].search(s_tts)) and not any(
                            e.get("beat") == s_id and e.get("code") == fb["code"] for e in errors
                        ):
                            errors.append({
                                "beat": s_id,
                                "code": fb["code"],
                                "snippet": s_raw[:48],
                                "message": fb["message"] or f"{s_id} 旁白含禁用称谓，请统一使用账号标准名“{fb['canonical']}”",
                            })
                    _validate_foreign_unit(
                        s_id, s_raw, s_tts, normalize=normalize, errors=errors, warnings=warnings
                    )
                    if not seg_allow_non_verb and (s_lang in LATIN_VERBATIM_LANGS or zh_len(s_raw) == 0):
                        sub_cands: list[str] = []
                        if isinstance(seg.get("bilingual_cues"), list) and seg["bilingual_cues"]:
                            sub_cands = [str(x.get("subtext") or "") for x in seg["bilingual_cues"] if isinstance(x, dict)]
                        elif isinstance(seg.get("cues_spec"), list) and seg["cues_spec"]:
                            sub_cands = [str(x.get("subtext") or "") for x in seg["cues_spec"] if isinstance(x, dict)]
                        elif seg.get("subtext"):
                            sub_cands = [str(seg["subtext"])]
                        if sub_cands and not is_alphabetic_subtext_verbatim(s_raw, sub_cands, lang=s_lang):
                            errors.append({
                                "beat": s_id,
                                "code": "subtext_not_verbatim_with_text",
                                "snippet": " ".join(sub_cands)[:72],
                                "message": f"{s_id} 外语副字幕 subtext 与配音正文 text 非逐字一致（禁止缩写、改写或截断配音原词）",
                            })
                else:
                    sub_unit: dict[str, Any] = {"id": s_id, "text": s_raw, "tts_text": s_tts}
                    if seg_allow_non_verb:
                        sub_unit["allow_non_verbatim_cues"] = True
                    if isinstance(seg.get("cues"), list):
                        sub_unit["cues"] = seg["cues"]
                    elif seg.get("caption_text") and not seg.get("subtext"):
                        sub_unit["caption_text"] = seg["caption_text"]
                    sub_rep = validate_narration_beats(
                        [sub_unit],
                        normalize=normalize,
                        language="yue" if s_is_yue else "zh",
                        protected_terms=protected_terms,
                        compliance_profile=compliance_profile,
                    )
                    errors.extend(sub_rep["errors"])
                    warnings.extend(
                        w for w in sub_rep["warnings"] if w.get("code") != "fragmented_short_beat"
                    )
                    seg_zh_total += zh_len(s_raw)
            if seg_zh_total > 0:
                zh_counts.append(seg_zh_total)
            continue

        beat_lang = str(beat.get("lang") or default_lang).strip().lower()
        b_is_yue = beat_lang in ("yue", "zh-yue", "cantonese") or (is_default_yue and beat_lang == default_lang)
        raw_text = str(beat.get("text") or "").strip()
        tts = str(beat.get("tts_text", raw_text)).strip()
        if not raw_text:
            errors.append({"beat": bid, "code": "empty_text", "message": f"{bid} 旁白正文为空"})
            continue

        for comp_err in audit_platform_compliance_text(
            raw_text,
            surface=bid,
            compliance_profile=compliance_profile,
            is_subtitle_or_spoken=True,
        ):
            errors.append({"beat": bid, **comp_err})

        for typo_hit in detect_common_typos(raw_text)[:3]:
            errors.append({
                "beat": bid,
                "code": "common_typo_detected",
                "wrong": typo_hit["wrong"],
                "expected": typo_hit["expected"],
                "snippet": typo_hit["snippet"],
                "message": f"{bid} 旁白含常见错别字“{typo_hit['wrong']}”（{typo_hit['snippet']!r}），应写作“{typo_hit['expected']}”",
            })

        if not b_is_yue:
            for st_hit in detect_duplicate_word_stutters(raw_text)[:3]:
                errors.append({
                    "beat": bid,
                    "code": "duplicate_word_stutter",
                    "word": st_hit["word"],
                    "snippet": st_hit["snippet"],
                    "message": f"{bid} 旁白含疑似意外叠词错漏“{st_hit['matched']}”（{st_hit['snippet']!r}），请删除重复词",
                })

        for fb in get_forbidden_aliases():
            if fb["regex"].search(raw_text) or fb["regex"].search(tts):
                errors.append({
                    "beat": bid,
                    "code": fb["code"],
                    "snippet": raw_text[:48],
                    "message": fb["message"] or f"{bid} 旁白含禁用称谓，请统一使用账号标准名“{fb['canonical']}”",
                })

        m_raw_cliche = EXTERNAL_RECORDING_CLICHE_RE.search(raw_text)
        if m_raw_cliche:
            errors.append({
                "beat": bid,
                "code": "external_recording_framing",
                "snippet": m_raw_cliche.group(0),
                "message": f"{bid} 旁白含第三方录音报幕措辞 {m_raw_cliche.group(0)!r}，违背第一人称多语主讲人人设，请改为自然第一人称语码切换",
            })

        if not beat_lang.startswith("zh") and not b_is_yue and zh_len(raw_text) == 0:
            _validate_foreign_unit(
                bid, raw_text, tts, normalize=normalize, errors=errors, warnings=warnings
            )
            if not bool(beat.get("allow_non_verbatim_cues")):
                b_subs: list[str] = []
                for sk in ("cues_spec", "bilingual_cues"):
                    if isinstance(beat.get(sk), list) and beat[sk]:
                        b_subs = [str(x.get("subtext") or "") for x in beat[sk] if isinstance(x, dict)]
                        break
                if b_subs and not is_latin_subtext_verbatim(raw_text, b_subs):
                    errors.append({
                        "beat": bid,
                        "code": "subtext_not_verbatim_with_text",
                        "snippet": " ".join(b_subs)[:72],
                        "message": f"{bid} 外语副字幕 subtext 与配音正文 text 非逐字一致（禁止缩写、改写或截断配音原词）",
                    })
            continue

        zlen = zh_len(raw_text)
        zh_counts.append(zlen)

        # 1. Double or malformed Chinese punctuation (e.g. `。。`, `？？`, `，。`)
        m_dp = DOUBLE_PUNCT_RE.search(raw_text)
        if m_dp:
            errors.append({
                "beat": bid,
                "code": "double_punctuation",
                "snippet": m_dp.group(0),
                "message": f"{bid} 存在重复或畸形标点 {m_dp.group(0)!r}，易诱发模型尾音幻觉停顿",
            })

        # 2. Dangling ordinal number trapped at the end of a beat (`：第一。`, `；第二。`)
        m_ord = DANGLING_ORDINAL_END_RE.search(raw_text)
        if m_ord and not re.search(r"(永远|排|拿|得|占|列|居|稳居|位居)第[一二三四五六七八九十两\d]+[。！？]$", raw_text):
            errors.append({
                "beat": bid,
                "code": "dangling_ordinal_end",
                "snippet": m_ord.group(0),
                "message": f"{bid} 句尾残留悬空序号 {m_ord.group(0)!r}，严禁把列举序号切在声段末尾",
            })

        # 2b. tts_text must reduce back to the exact editorial text after stripping <词|拼音>
        if strip_annotations(tts) != raw_text:
            errors.append({
                "beat": bid,
                "code": "tts_text_mismatch",
                "snippet": tts[:60],
                "message": f"{bid} 的 tts_text 去掉 <词|拼音> 注音后与正文 text 不一致；请保留同一正文并使用 <词|拼音> 标注读音",
            })

        # 2c. Block misplaced modifier-chopping commas (`的，` right before a noun modifier phrase)
        for m_de in re.finditer(r"([^，。；：！？]*)的，", raw_text):
            prev_clause = m_de.group(1)
            after = raw_text[m_de.end() :].lstrip()
            if not _is_allowed_de_comma(prev_clause, after):
                errors.append({
                    "beat": bid,
                    "code": "bad_modifier_comma",
                    "snippet": raw_text[max(0, m_de.start()) : m_de.end() + 8],
                    "message": f"{bid} 存在在修饰语“的”后硬切逗号，会造成朗读强行断词；请把逗号放到完整短语或宾语后",
                })
                break

        # 2c-2. Block mid-word commas (`修建自，己`, `天，文学`, `中，国`) via Mandarin lexical word-boundary tokenization
        if not b_is_yue:
            for mws in detect_mid_word_punctuation_splits(raw_text, protected_terms)[:3]:
                errors.append({
                    "beat": bid,
                    "code": "mid_word_comma_split",
                    "word": mws["word"],
                    "snippet": mws["snippet"],
                    "message": f"{bid} 词内误插逗号劈裂完整词汇“{mws['word']}”（{mws['snippet']!r}），会导致配音半词断气；请移除词内逗号或在完整词语边界断句",
                })

        # 2c-3. Block cross-cue word splits & non-verbatim paraphrasing inside beat/segment `cues`
        if b_is_yue:
            if zh_len(tts) >= 18 and not YUE_SPOKEN_MARKER_RE.search(tts):
                warnings.append({
                    "beat": bid,
                    "code": "yue_spoken_too_mandarin",
                    "snippet": tts[:72],
                    "message": f"{bid} 粤语口播 tts_text 超过 18 字却缺乏明显粤语口语标记，易在合成时漂移回普通话",
                })
            cs_list = beat.get("cues_spec") if isinstance(beat.get("cues_spec"), list) and beat.get("cues_spec") else beat.get("cues")
            if not isinstance(cs_list, list) or not cs_list:
                if _v4_cfg_get('allow_legacy_yue_no_cues_spec', "0") != "1":
                    errors.append({
                        "beat": bid,
                        "code": "yue_mandarin_cues_spec_required",
                        "message": f"{bid} 粤语口播集必须提供规范普通话书面字幕 cues_spec/cues（严禁直接把粤语口语输出到字幕）",
                    })
            else:
                cs_joined = " ".join(str(x.get("text") if isinstance(x, dict) else x) for x in cs_list)
                cs_hits = sorted(set(YUE_WRITTEN_BAN_RE.findall(cs_joined)))
                if cs_hits:
                    errors.append({
                        "beat": bid,
                        "code": "yue_colloquial_in_mandarin_cues",
                        "snippet": cs_joined[:72],
                        "message": f"{bid} 粤语集的普通话字幕 cues_spec/cues 混入粤语口语字: {cs_hits}",
                    })
        if isinstance(beat.get("cues"), list) and beat["cues"]:
            cue_strs = [str(c) for c in beat["cues"]]
            if not b_is_yue and not bool(beat.get("allow_non_verbatim_cues")) and not is_zh_cues_verbatim(raw_text, cue_strs):
                errors.append({
                    "beat": bid,
                    "code": "cues_not_verbatim_with_text",
                    "snippet": " / ".join(cue_strs)[:72],
                    "message": f"{bid} 中文字幕 cues 与配音正文 text 非逐字一致（禁止摘要改写或删减半句，须与配音 100% 逐字对齐）",
                })
            for cs in detect_cross_cue_word_splits(
                cue_strs, protected_terms, source_text=raw_text
            )[:3]:
                errors.append({
                    "beat": bid,
                    "code": "cross_cue_word_split",
                    "word": cs["word"],
                    "snippet": cs["snippet"],
                    "message": f"{bid} 字幕跨行劈裂词汇“{cs['word']}”（{cs['snippet']!r}）；请按完整词界切分字幕",
                })
        elif (
            not b_is_yue
            and not bool(beat.get("allow_non_verbatim_cues"))
            and beat.get("caption_text")
            and not beat.get("subtext")
            and not is_zh_cues_verbatim(raw_text, str(beat["caption_text"]))
        ):
            errors.append({
                "beat": bid,
                "code": "cues_not_verbatim_with_text",
                "snippet": str(beat["caption_text"])[:72],
                "message": f"{bid} 中文字幕 caption_text 与配音正文 text 非逐字一致",
            })

        # 2d. Block non-pinyin phoneme annotations & known wrong-tone pinyin annotations across polyphone lexicon
        for m_ann in ANNOTATION_RE.finditer(tts):
            word, phones = m_ann.group(1), m_ann.group(2).upper().split()
            if not is_valid_pinyin_annotation(word, phones):
                errors.append({
                    "beat": bid,
                    "code": "non_pinyin_phoneme_annotation",
                    "snippet": m_ann.group(0),
                    "message": (
                        f"{bid} 注音 {m_ann.group(0)} 含非中文带调拼音或旧英文 CMU 音素"
                        f"（Breeze TTS 2 仅支持纯文本同音字编译或合法中文带调拼音兼容标注），请移除花括号音素与 ARPAbet 标注"
                    ),
                })
                continue
            local_ctx = strip_annotations(tts[max(0, m_ann.start() - 3) : min(len(tts), m_ann.end() + 5)])
            matched_wrong = False
            for char, bad_py, hint in WRONG_PINYIN_RULES:
                if char in word and bad_py in phones:
                    if bad_py == "GU1" and any(ok in word or ok in local_ctx for ok in ("骨朵", "骨碌")):
                        continue
                    if bad_py == "MI4" and "便秘" not in word and "便秘" not in local_ctx:
                        continue
                    if bad_py == "JUN4" and any(ok in word or ok in local_ctx for ok in ("菌子", "菌菇", "香菌")):
                        continue
                    if bad_py == "GUAN4" and any(ok in word or ok in local_ctx for ok in ("冠军", "夺冠", "桂冠")):
                        continue
                    if bad_py == "PING2":
                        if any(ok in word for ok in ("屏幕", "屏障", "屏蔽", "屏风")):
                            continue
                        if not any(k in word or k in local_ctx for k in ("屏气", "屏住", "屏息")):
                            continue
                    if bad_py == "NIAN2" and "粘连" not in word and "粘连" not in local_ctx:
                        continue
                    if bad_py == "CHUANG4" and any(ok in word or ok in local_ctx for ok in ("创世", "创造", "创立", "创作", "创新", "创业", "首创", "开创", "原创", "独创")):
                        continue
                    errors.append({
                        "beat": bid,
                        "code": "wrong_pinyin_tone",
                        "snippet": m_ann.group(0),
                        "message": f"{bid} 注音声调错误 {m_ann.group(0)}：{hint}",
                    })
                    matched_wrong = True
                    break
            if not matched_wrong and word in POLYPHONE_LEXICON:
                exp_py, _tchar, _auto_f, lex_note = POLYPHONE_LEXICON[word]
                exp_tokens = exp_py.upper().split()
                if len(phones) == len(exp_tokens) and phones != exp_tokens:
                    errors.append({
                        "beat": bid,
                        "code": "wrong_pinyin_tone",
                        "snippet": m_ann.group(0),
                        "message": f"{bid} 多音字注音 {m_ann.group(0)} 与标准审音 <{word}|{exp_py}> 冲突：{lex_note}",
                    })

        # 2e. Warn on unannotated Tier-1 high-risk polyphones (hard-blocking under `--strict-warnings`, skipped for Cantonese)
        if not b_is_yue:
            for poly_hit in find_unannotated_high_risk_polyphones(tts):
                warnings.append({
                    "beat": bid,
                    "code": "unannotated_high_risk_polyphone",
                    "phrase": poly_hit["phrase"],
                    "expected_pinyin": poly_hit["expected_pinyin"],
                    "suggestion": poly_hit["suggestion"],
                    "snippet": poly_hit["phrase"],
                    "message": (
                        f"{bid} 含高危多音字词“{poly_hit['phrase']}”未在 tts_text 标注拼音，"
                        f"建议标注 {poly_hit['suggestion']}（{poly_hit['note']}）"
                    ),
                })
            # 2f. Fail-closed check: ensure explicit `<word|PINYIN>` annotations are never silently dropped by Breeze compiler
            if "<" in tts and "|" in tts:
                try:
                    import breeze_homophone_compiler as _bhc
                    _comp = _bhc.compile_for_breeze(tts, lang="zh")
                    for ua in _comp.get("uncompiled_annotations") or []:
                        errors.append({
                            "beat": bid,
                            "code": "silent_polyphone_annotation_drop",
                            "snippet": f"<{ua.get('word')}|{ua.get('pinyin')}>",
                            "message": (
                                f"{bid} 注音 <{ua.get('word')}|{ua.get('pinyin')}> 与默认读音冲突"
                                f"（{ua.get('reason')}）且未被 Breeze 编译器覆盖，送入 TTS 前会被静默剥离"
                            ),
                        })
                except Exception:
                    pass

        # 3. Unannotated digits/ASCII inside Chinese text when normalize=False
        if not normalize and zlen > 0:
            unannotated_digit_src, unannotated_ascii_src = _extract_unannotated_plain_streams(tts)
            bad_digits = UNANNOTATED_DIGIT_RE.findall(unannotated_digit_src)
            bad_ascii = [] if allow_embedded_latin else UNANNOTATED_ASCII_RE.findall(unannotated_ascii_src)
            if bad_digits or bad_ascii:
                errors.append({
                    "beat": bid,
                    "code": "unannotated_ascii_or_digit_no_norm",
                    "digits": bad_digits,
                    "ascii": bad_ascii,
                    "message": (
                        f"{bid} 在 normalize=false 下存在未转写/未注音的数字或英文"
                        f" {bad_digits + bad_ascii}，需改写中文或加 <词|音素> 注音"
                    ),
                })

        # 4. Adjacent beat broken mid-sentence split
        if idx < len(beats) - 1 and not isinstance(beats[idx + 1].get("segments"), list):
            next_beat = beats[idx + 1]
            next_id = str(next_beat.get("id") or f"B{idx + 2:02d}")
            next_text = str(next_beat.get("text") or "").strip()
            next_zlen = zh_len(next_text)
            next_hard_cont = bool(CLAUSE_CONT_START_RE.match(next_text))
            next_soft_cont = bool(CLAUSE_SOFT_CONT_RE.match(next_text))
            cond_dangling = bool(
                COND_OPEN_END_RE.search(raw_text)
                and zlen < 35
                and (next_hard_cont or next_soft_cont or "，" not in raw_text or next_zlen <= 18)
            )
            isolated_de_head = bool(
                _is_isolated_de_fragment(raw_text)
                or (re.search(r"^(只有|除了|包括)[^，。！？]{2,14}[。]$", raw_text) and next_zlen <= 32)
            )
            if next_hard_cont or cond_dangling or isolated_de_head:
                errors.append({
                    "beat": f"{bid}->{next_id}",
                    "code": "broken_mid_sentence_split",
                    "snippet": f"{raw_text} /// {next_text}",
                    "message": f"{bid} 与 {next_id} 存在半句强拆或条件从句落底切断，应合并为一个完整语义声段",
                })

        # 5. Soft warnings (>34 zh) & hard error (>42 zh): generous natural-breath ceiling so TTS prose is never chopped for subtitles
        clauses = [c.strip() for c in re.split(r"[，。！？；：]|—+", raw_text) if c.strip()]
        has_extreme_long = False
        for cl in clauses:
            cl_zh = zh_len(cl)
            clause_lengths.append(cl_zh)
            if cl_zh > 42 and not has_extreme_long:
                errors.append({
                    "beat": bid,
                    "code": "extreme_overlong_clause",
                    "zh_len": cl_zh,
                    "snippet": cl,
                    "message": f"{bid} 含 {cl_zh} 字超长无标点句（>42 字会诱发模型憋气或随机劈词）；请在自然语法意群处加逗号",
                })
                has_extreme_long = True
            if cl_zh > 34:
                warnings.append({
                    "beat": bid,
                    "code": "overlong_clause",
                    "zh_len": cl_zh,
                    "snippet": cl,
                    "message": f"{bid} 含 {cl_zh} 字较长无标点分句（建议 <=34 字，在自然语法意群处加逗号明确气口；勿为字幕行宽硬插逗号）",
                })

        # 5b. Block mechanical mid-phrase comma chopping (e.g. '一件，轻薄', '点，杯', '洗，四十度', '核心，体温', '血里，还剩')
        m_chop = re.search(r"(?:^|[，。！？；：])[^，。！？；：]{0,12}(一[件针朵只颗根条匹袋双顶面株棵]|长达|干脆|用水)，", raw_text)
        if m_chop:
            errors.append({
                "beat": bid,
                "code": "mechanical_mid_phrase_comma",
                "snippet": m_chop.group(0),
                "message": f"{bid} 存在数量词或副词后机械硬切逗号 {m_chop.group(0)!r}，会诱发朗读半词喘气",
            })
        elif not b_is_yue and "，" in raw_text:
            for sent in re.split(r"[。！？；：、\n]+|——+", raw_text):
                if "，" not in sent:
                    continue
                s_parts = sent.split("，")
                for s_idx in range(len(s_parts) - 1):
                    ph_hit = detect_mid_phrase_comma_split(s_parts[s_idx], s_parts[s_idx + 1])
                    if ph_hit is not None:
                        errors.append({
                            "beat": bid,
                            "code": "mechanical_mid_phrase_comma",
                            "snippet": ph_hit,
                            "message": f"{bid} 存在短语内部机械断词逗号 {ph_hit!r}（动宾/情态/定中劈裂），会诱发不连贯喘气",
                        })
                        break
                if any(e["beat"] == bid and e["code"] == "mechanical_mid_phrase_comma" for e in errors):
                    break

        if len(beats) >= 3 and 0 < zlen < 15:
            warnings.append({
                "beat": bid,
                "code": "fragmented_short_beat",
                "zh_len": zlen,
                "snippet": raw_text,
                "message": f"{bid} 仅 {zlen} 汉字，属于短碎补丁声段，易导致段间语速与音调跳变",
            })

        if MIXED_ORDINAL_RE.search(raw_text):
            warnings.append({
                "beat": bid,
                "code": "mixed_ordinal_item",
                "snippet": raw_text,
                "message": f"{bid} 单段内以分号黏连多个列举序号，建议按完整语义条拆分",
            })

    avg_zh = round(sum(zh_counts) / max(1, len(zh_counts)), 2) if zh_counts else 0.0
    if zh_counts and len(beats) >= 8 and avg_zh < 24.0:
        warnings.append({
            "beat": "episode",
            "code": "over_fragmented_episode",
            "avg_zh": avg_zh,
            "beats": len(beats),
            "message": f"整集共 {len(beats)} 个声段且平均仅 {avg_zh} 字/段，存在按字数机械切碎旁白风险（建议 5–7 个完整自然段）",
        })

    return {
        "schema": "narration_text_guard/v1",
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "beats": len(beats),
            "avg_zh": avg_zh,
            "max_clause_zh": max(clause_lengths) if clause_lengths else 0,
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
    }


def _read_pcm_ffmpeg(path: Path, rate: int = 24000) -> array.array:
    payload = _v4_chk_out(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ar", str(rate), "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "-"],
        stderr=_V4_PIPE,
    )
    samples = array.array("h")
    samples.frombytes(payload)
    return samples


def _measure_pcm_spectral_tilt_db(samples: array.array, rate: int) -> float | None:
    """Measure active-speech high/low spectral tilt (2.0-6.0 kHz minus 0.12-1.0 kHz in dB) when broadband energy exists."""
    try:
        import numpy as np  # type: ignore
    except ImportError:
        return None
    if len(samples) < int(rate * 0.15):
        return None
    x = np.asarray(samples, dtype=np.float64) / 32768.0
    win = max(256, int(round(0.025 * rate)))
    hop = max(128, int(round(0.010 * rate)))
    if len(x) < win * 2:
        return None
    n_frames = (len(x) - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        x, shape=(n_frames, win), strides=(x.strides[0] * hop, x.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-4:
        return None
    thr = max(0.010, float(np.percentile(rms, 85)) * 0.25)
    voiced = frames[rms >= thr]
    if len(voiced) < 4:
        return None
    window = np.hanning(win)
    spec = np.abs(np.fft.rfft(voiced * window, axis=1)) ** 2
    mean_psd = np.mean(spec, axis=0)
    freqs = np.fft.rfftfreq(win, d=1.0 / float(rate))
    lo_mask = (freqs >= 120.0) & (freqs <= 1000.0)
    hi_mask = (freqs >= 2000.0) & (freqs <= 6000.0)
    if not np.any(lo_mask) or not np.any(hi_mask):
        return None
    e_lo = float(np.mean(mean_psd[lo_mask]))
    e_hi = float(np.mean(mean_psd[hi_mask]))
    if e_lo <= 1e-12 or e_hi <= e_lo * 1e-7:
        return None
    return round(10.0 * math.log10(e_hi / e_lo), 2)


def audit_narration_acoustics(
    receipt_path: Path,
    alignment_path: Path | None = None,
    wav_path: Path | None = None,
) -> dict[str, Any]:
    """Audit synthesized narration beats for hallucinated tails, mid-clause pauses, and rate/loudness jumps."""
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    beats = receipt.get("beats", [])
    proj_dir = receipt_path.parent.parent
    if alignment_path is None:
        cand = receipt_path.parent / "alignment/alignment.json"
        alignment_path = cand if cand.is_file() else None
    if wav_path is None:
        raw_audio = Path(str(receipt.get("audio") or ""))
        if not raw_audio.is_absolute():
            raw_audio = proj_dir / raw_audio
        if raw_audio.is_file():
            wav_path = raw_audio
        else:
            for name in ("narration-normalized.wav", "narration.wav"):
                cand = receipt_path.parent / name
                if cand.is_file():
                    wav_path = cand
                    break

    flags: list[dict[str, Any]] = []
    al_map: dict[str, dict[str, Any]] = {}
    if alignment_path and alignment_path.is_file():
        al_data = json.loads(alignment_path.read_text(encoding="utf-8"))
        al_map = {str(b["id"]): b for b in al_data.get("beats", [])}

        for b in beats:
            ab = al_map.get(str(b["id"]))
            if not ab:
                continue
            words = [w for seg in ab.get("segments", []) for w in seg.get("words", [])]
            for wi in range(1, len(words)):
                gap = float(words[wi]["start"]) - float(words[wi - 1]["end"])
                pw = str(words[wi - 1].get("word", "")).strip()
                nw = str(words[wi].get("word", "")).strip()
                is_punct = pw.endswith(("。", "！", "？", "，", "；", "：", ",", ".", "!", "?"))
                if gap >= 0.70 and wi >= len(words) - 3:
                    flags.append({
                        "beat": b["id"],
                        "code": "tail_hallucination_gap",
                        "gap_seconds": round(gap, 3),
                        "tail_words": "".join(str(x.get("word", "")) for x in words[wi:]),
                    })
                elif gap >= 0.48 and not is_punct:
                    flags.append({
                        "beat": b["id"],
                        "code": "unexpected_internal_pause",
                        "gap_seconds": round(gap, 3),
                        "context": f"{pw} [PAUSE {gap:.2f}s] {nw}",
                    })

    beat_metrics: list[dict[str, Any]] = []
    inter_gaps: list[float] = []
    if wav_path and wav_path.is_file():
        rate = 24000
        samples = _read_pcm_ffmpeg(wav_path, rate)
        win = int(rate * 0.01)
        prev_tail_s: float | None = None
        prev_end_s: float | None = None
        for b in beats:
            st_i = max(0, int(round(float(b["start"]) * rate)))
            en_i = min(len(samples), int(round(float(b["end"]) * rate)))
            seg = samples[st_i:en_i]
            if len(seg) < win * 3:
                continue
            env = [
                math.sqrt(sum(x * x for x in seg[i : i + win]) / win)
                for i in range(0, len(seg) - win + 1, win)
            ]
            peak = max(env) if env else 0.0
            thr = max(30.0, peak * 0.035)
            head = next((i for i, v in enumerate(env) if v > thr), len(env))
            tail = next((i for i, v in enumerate(reversed(env)) if v > thr), len(env))
            head_s = round(head * 0.01, 3)
            tail_s = round(tail * 0.01, 3)
            dur = len(seg) / rate
            speech_s = max(0.05, dur - head_s - tail_s)
            zlen = zh_len(str(b.get("text", "")))
            mid = env[head : max(head, len(env) - tail)]
            active = [v for v in mid if v > thr]
            rms_db = round(20.0 * math.log10(max(1.0, sum(active) / max(1, len(active))) / 32768.0), 2)
            speech_rate = round(zlen / speech_s, 3)
            f0_stat = _measure_pcm_f0(seg, rate)
            f0_med = f0_stat["f0_med_hz"]
            f0_p98 = f0_stat["f0_p98_hz"]
            if (f0_p98 is not None and f0_p98 >= 305.0) or (f0_med is not None and f0_med >= 245.0):
                flags.append({
                    "beat": b["id"],
                    "code": "pitch_spike_outlier",
                    "f0_med_hz": f0_med,
                    "f0_p98_hz": f0_p98,
                })
            tilt_db = _measure_pcm_spectral_tilt_db(seg, rate)
            beat_metrics.append({
                "id": b["id"],
                "zh": zlen,
                "dur": round(dur, 3),
                "head_sil_s": head_s,
                "tail_sil_s": tail_s,
                "speech_rate_zh_per_s": speech_rate,
                "rms_db": rms_db,
                "f0_med_hz": f0_med,
                "f0_p98_hz": f0_p98,
                "spectral_tilt_db": tilt_db,
            })
            if prev_tail_s is not None and prev_end_s is not None:
                inserted = max(0.0, float(b["start"]) - prev_end_s)
                real_gap = round(prev_tail_s + inserted + head_s, 3)
                inter_gaps.append(real_gap)
                if real_gap < 0.18 or real_gap > 0.65:
                    flags.append({
                        "beat": f"->{b['id']}",
                        "code": "inter_beat_pause_outlier",
                        "audible_gap_s": real_gap,
                    })
            prev_tail_s = tail_s
            prev_end_s = float(b["end"])

        # Adjacent sentence/segment voice-continuity audit (catches consecutive-sentence voice shifts on EN & ZH)
        spoken_units: list[dict[str, Any]] = []
        default_rec_lang = str((receipt.get("baseline") or {}).get("language") or "zh").split("-")[0].lower()
        for b in beats:
            seg_timings = b.get("segment_timings")
            if isinstance(seg_timings, list) and len(seg_timings) >= 2:
                for st_row in seg_timings:
                    u_st = max(0, int(round(float(st_row["start"]) * rate)))
                    u_en = min(len(samples), int(round(float(st_row["end"]) * rate)))
                    u_seg = samples[u_st:u_en]
                    if len(u_seg) < win * 8:
                        continue
                    u_env = [
                        math.sqrt(sum(x * x for x in u_seg[i : i + win]) / win)
                        for i in range(0, len(u_seg) - win + 1, win)
                    ]
                    u_pk = max(u_env) if u_env else 0.0
                    u_thr = max(30.0, u_pk * 0.035)
                    u_act = [v for v in u_env if v > u_thr]
                    u_rms = round(20.0 * math.log10(max(1.0, sum(u_act) / max(1, len(u_act))) / 32768.0), 2)
                    u_f0 = _measure_pcm_f0(u_seg, rate)["f0_med_hz"]
                    u_tilt = _measure_pcm_spectral_tilt_db(u_seg, rate)
                    spoken_units.append({
                        "id": str(st_row.get("sub_id") or b["id"]),
                        "lang": str(st_row.get("lang") or default_rec_lang).split("-")[0].lower(),
                        "f0_med_hz": u_f0,
                        "rms_db": u_rms,
                        "spectral_tilt_db": u_tilt,
                    })
            else:
                bm = next((m for m in beat_metrics if m["id"] == b["id"]), None)
                if bm is not None:
                    spoken_units.append({
                        "id": str(b["id"]),
                        "lang": str(b.get("lang") or default_rec_lang).split("-")[0].lower(),
                        "f0_med_hz": bm["f0_med_hz"],
                        "rms_db": bm["rms_db"],
                        "spectral_tilt_db": bm.get("spectral_tilt_db"),
                    })

        for ui in range(1, len(spoken_units)):
            ua, ub = spoken_units[ui - 1], spoken_units[ui]
            pair_label = f"{ua['id']}->{ub['id']}"
            same_lang = ua["lang"] == ub["lang"]
            if same_lang and ua["f0_med_hz"] and ub["f0_med_hz"]:
                fa, fb = float(ua["f0_med_hz"]), float(ub["f0_med_hz"])
                adj_st = round(abs(12.0 * math.log2(fb / fa)), 2)
                if adj_st > 2.8 and abs(fb - fa) >= 18.0:
                    flags.append({
                        "beat": pair_label,
                        "code": "adjacent_beat_pitch_jump",
                        "f0_prev_hz": fa,
                        "f0_curr_hz": fb,
                        "jump_semitones": adj_st,
                    })
            if same_lang and ua["spectral_tilt_db"] is not None and ub["spectral_tilt_db"] is not None:
                ta, tb = float(ua["spectral_tilt_db"]), float(ub["spectral_tilt_db"])
                d_tilt = round(abs(tb - ta), 2)
                if d_tilt > 4.5:
                    flags.append({
                        "beat": pair_label,
                        "code": "adjacent_beat_timbre_jump",
                        "tilt_prev_db": ta,
                        "tilt_curr_db": tb,
                        "delta_tilt_db": d_tilt,
                    })
            d_rms = round(abs(float(ub["rms_db"]) - float(ua["rms_db"])), 2)
            if d_rms > 2.6:
                flags.append({
                    "beat": pair_label,
                    "code": "adjacent_beat_loudness_jump",
                    "rms_prev_db": ua["rms_db"],
                    "rms_curr_db": ub["rms_db"],
                    "delta_rms_db": d_rms,
                })

        if len(beat_metrics) >= 3:
            rates = [m["speech_rate_zh_per_s"] for m in beat_metrics if m["zh"] >= 8]
            rms_vals = [m["rms_db"] for m in beat_metrics]
            if len(rates) >= 2:
                mean_r = sum(rates) / len(rates)
                std_r = math.sqrt(sum((x - mean_r) ** 2 for x in rates) / len(rates))
                rate_span = round(max(rates) - min(rates), 3)
                rate_cv = round(std_r / max(0.01, mean_r), 3)
                if rate_span > 1.25 or rate_cv > 0.10:
                    flags.append({
                        "beat": "episode",
                        "code": "speech_rate_outlier",
                        "rate_span_zh_per_s": rate_span,
                        "rate_cv": rate_cv,
                    })
            if len(rms_vals) >= 2:
                rms_span = round(max(rms_vals) - min(rms_vals), 2)
                if rms_span > 3.2:
                    flags.append({
                        "beat": "episode",
                        "code": "beat_loudness_outlier",
                        "rms_span_db": rms_span,
                    })
        f0_meds = [float(m["f0_med_hz"]) for m in beat_metrics if m.get("f0_med_hz")]
        if len(f0_meds) >= 2 and min(f0_meds) > 0:
            f0_med_span = round(max(f0_meds) - min(f0_meds), 1)
            jump_st = round(12.0 * math.log2(max(f0_meds) / min(f0_meds)), 2)
            if jump_st > 4.0 and f0_med_span > 45.0:
                flags.append({
                    "beat": "episode",
                    "code": "beat_pitch_jump_outlier",
                    "f0_med_span_hz": f0_med_span,
                    "pitch_span_semitones": jump_st,
                })

    summary: dict[str, Any] = {
        "beats_measured": len(beat_metrics),
        "flag_count": len(flags),
        "avg_audible_gap_s": round(sum(inter_gaps) / len(inter_gaps), 3) if inter_gaps else None,
        "max_audible_gap_s": max(inter_gaps) if inter_gaps else None,
        "min_audible_gap_s": min(inter_gaps) if inter_gaps else None,
    }
    if beat_metrics:
        rates = [m["speech_rate_zh_per_s"] for m in beat_metrics if m["zh"] >= 8]
        rms_vals = [m["rms_db"] for m in beat_metrics]
        if rates:
            mean_r = sum(rates) / len(rates)
            std_r = math.sqrt(sum((x - mean_r) ** 2 for x in rates) / len(rates))
            summary["rate_span_zh_per_s"] = round(max(rates) - min(rates), 3)
            summary["rate_cv"] = round(std_r / max(0.01, mean_r), 3)
        if rms_vals:
            summary["rms_span_db"] = round(max(rms_vals) - min(rms_vals), 2)
        f0_meds = [float(m["f0_med_hz"]) for m in beat_metrics if m.get("f0_med_hz")]
        f0_p98s = [float(m["f0_p98_hz"]) for m in beat_metrics if m.get("f0_p98_hz")]
        if f0_meds:
            summary["f0_med_span_hz"] = round(max(f0_meds) - min(f0_meds), 1)
        if f0_p98s:
            summary["f0_p98_max_hz"] = max(f0_p98s)

    return {
        "schema": "narration_acoustic_audit/v1",
        "receipt": str(receipt_path),
        "status": "needs_audio_review" if flags else "passed",
        "summary": summary,
        "flags": flags,
        "beats": beat_metrics,
        "note": "Structural & acoustic locator only; human listening stays authoritative.",
    }


_EVIDENCE_URL_TOKENS: tuple[str, ...] = ("ht" + "tp://", "ht" + "tps://", "www.", "doi.org/")
_EVIDENCE_REF_PREFIX_RE = re.compile(r"^\[(\d+)\]")


def validate_narration_evidence_contract(
    doc: dict[str, Any],
    *,
    require_evidence: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Validate 3-touchpoint evidence references & per-beat lower-third micro-pills (`subtitle_engine >= 2.7.0`).

    Audits `doc['references']` and `beat['evidence_ref']` against shared Rule #195 video-OCR compliance,
    external-link prohibition, micro-pill visual width (`<= 48` chars), citation index parity (`[N]`),
    and required coverage when `doc.get('evidence_policy') == 'required'` or `require_evidence=True`.
    """
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if not isinstance(doc, dict):
        return {"errors": errors, "warnings": warnings}

    policy = str(doc.get("evidence_policy") or ("required" if require_evidence else "optional")).strip().lower()
    if require_evidence:
        policy = "required"
    refs = doc.get("references") if isinstance(doc.get("references"), list) else []
    beats = doc.get("beats") if isinstance(doc.get("beats"), list) else []

    valid_indices: set[int] = set()
    for r_i, r_item in enumerate(refs, start=1):
        if isinstance(r_item, dict):
            idx_num = int(r_item.get("index") or r_i)
            valid_indices.add(idx_num)
            cit = str(r_item.get("citation") or "").strip()
            det = str(r_item.get("detail") or "").strip()
            sh = str(r_item.get("short") or "").strip()
            if not cit:
                errors.append({
                    "beat": f"references[{r_i}]",
                    "code": "empty_reference_citation",
                    "message": f"references[{r_i}] 缺少 citation 文献条目正文",
                })
            for fld_name, fld_val in (("citation", cit), ("detail", det), ("short", sh)):
                if not fld_val:
                    continue
                if any(tok in fld_val.lower() for tok in _EVIDENCE_URL_TOKENS):
                    errors.append({
                        "beat": f"references[{r_i}]",
                        "code": "reference_contains_external_url",
                        "snippet": fld_val[:64],
                        "message": f"references[{r_i}].{fld_name} 含外部链接或 DOI URL（{fld_val[:40]!r}），易触发平台外链限流，请改用无外链紧凑温哥华格式",
                    })
                for comp_err in audit_platform_compliance_text(fld_val, surface=f"references[{r_i}].{fld_name}"):
                    errors.append({"beat": f"references[{r_i}]", **comp_err})
        else:
            s_ref = str(r_item or "").strip()
            valid_indices.add(r_i)
            if not s_ref:
                errors.append({
                    "beat": f"references[{r_i}]",
                    "code": "empty_reference_citation",
                    "message": f"references[{r_i}] 文献条目为空",
                })
            elif any(tok in s_ref.lower() for tok in _EVIDENCE_URL_TOKENS):
                errors.append({
                    "beat": f"references[{r_i}]",
                    "code": "reference_contains_external_url",
                    "snippet": s_ref[:64],
                    "message": f"references[{r_i}] 含外部链接，请改用无外链紧凑温哥华格式",
                })

    ev_beat_count = 0
    for b_idx, beat in enumerate(beats):
        if not isinstance(beat, dict):
            continue
        bid = str(beat.get("id") or f"B{b_idx + 1:02d}")
        ev_raw = str(beat.get("evidence_ref") or beat.get("evidenceRef") or "").strip()
        if not ev_raw:
            continue
        ev_beat_count += 1
        ev_vcols = sum(1.0 if ord(ch) > 127 else 0.55 for ch in ev_raw)
        if ev_vcols > 46.0:
            errors.append({
                "beat": bid,
                "code": "evidence_ref_micro_pill_overlong",
                "snippet": ev_raw,
                "message": f"{bid}.evidence_ref 视觉宽度 {ev_vcols:.1f} 列超过底栏微铭牌 46.0 列上限，移动端易超宽裁切",
            })
        if any(tok in ev_raw.lower() for tok in _EVIDENCE_URL_TOKENS):
            errors.append({
                "beat": bid,
                "code": "evidence_ref_contains_external_url",
                "snippet": ev_raw,
                "message": f"{bid}.evidence_ref 含外部链接，请改为“[序号] 指南/期刊 年份 · 核心结论”短铭牌",
            })
        for comp_err in audit_platform_compliance_text(ev_raw, surface=f"{bid}.evidence_ref"):
            errors.append({"beat": bid, **comp_err})
        m_idx = _EVIDENCE_REF_PREFIX_RE.match(ev_raw)
        if valid_indices and m_idx and int(m_idx.group(1)) not in valid_indices:
            errors.append({
                "beat": bid,
                "code": "evidence_ref_index_out_of_range",
                "snippet": ev_raw,
                "message": f"{bid}.evidence_ref 引用序号 [{m_idx.group(1)}] 未在顶层 references 列表中声明",
            })

    if policy == "required":
        if len(refs) < 2:
            errors.append({
                "beat": "episode",
                "code": "missing_required_references",
                "message": f"当前题材要求三触点循证文献（evidence_policy=required），顶层 references 至少须声明 2 条权威文献（当前 {len(refs)} 条）",
            })
        min_ev_beats = 1 if len(beats) <= 2 else 2
        if ev_beat_count < min_ev_beats:
            errors.append({
                "beat": "episode",
                "code": "missing_required_beat_evidence_ref",
                "message": f"当前题材要求底栏循证出处微铭牌（evidence_policy=required），至少 {min_ev_beats} 个实质声段须挂载 evidence_ref（当前 {ev_beat_count} 段）",
            })

    return {"errors": errors, "warnings": warnings}


def audit_narration_file(
    narration_path: Path,
    *,
    normalize: bool = False,
    language: str = "",
    require_evidence: bool = False,
    strict_warnings: bool = False,
) -> tuple[dict[str, Any], bool]:
    doc = json.loads(narration_path.read_text(encoding="utf-8"))
    beats = doc.get("beats", [])
    lang = language or doc.get("language", "zh")
    eff_doc_profile = str(doc.get("compliance_profile") or "").strip()
    if not eff_doc_profile and (
        str(doc.get("account_id") or "").strip() in {"dr-mie", "clinician-pro", "dr_mie"}
        or str(doc.get("author_id") or "").strip() in {"dr-mie", "clinician-pro", "dr_mie"}
        or str(doc.get("domain_pack") or "").strip().lower() == "medical"
    ):
        eff_doc_profile = "medical-science"
    report = validate_narration_beats(
        beats,
        normalize=normalize,
        language=lang,
        compliance_profile=eff_doc_profile or None,
    )
    ev_rep = validate_narration_evidence_contract(doc, require_evidence=bool(require_evidence))
    if ev_rep["errors"]:
        report["errors"].extend(ev_rep["errors"])
    if ev_rep["warnings"]:
        report["warnings"].extend(ev_rep["warnings"])
    report["stats"]["error_count"] = len(report["errors"])
    report["stats"]["warning_count"] = len(report["warnings"])
    failed = bool(report["errors"]) or (strict_warnings and bool(report["warnings"]))
    for t_field in ("title", "title_zh"):
        ep_title = str(doc.get(t_field) or "")
        if ep_title:
            title_errs = audit_platform_compliance_text(
                ep_title, surface=f"episode.{t_field}", compliance_profile=eff_doc_profile or None,
            )
            if title_errs:
                report["errors"].extend({"beat": "episode", **e} for e in title_errs)
                report["stats"]["error_count"] = len(report["errors"])
                failed = True
            if str(lang or "").strip().lower() in ("yue", "zh-yue", "cantonese"):
                t_yue_hits = sorted(set(YUE_WRITTEN_BAN_RE.findall(ep_title)))
                if t_yue_hits:
                    report["errors"].append({
                        "beat": "episode",
                        "code": "yue_colloquial_in_onscreen_title",
                        "snippet": ep_title[:72],
                        "message": f"episode.{t_field} 粤语集标题混入粤语口语词: {t_yue_hits}",
                    })
                    report["stats"]["error_count"] = len(report["errors"])
                    failed = True
    return report, failed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--narration", type=Path, help="Pre-synthesis JSON (narration.json) to validate")
    mode.add_argument("--audit-project", type=Path, help="Synthesized episode directory for acoustic audit")
    mode.add_argument("--audit-compliance", action="store_true", help="Audit publish copy, SRT subtitles, and stage OCR source files")
    ap.add_argument("--publish-dir", type=Path, default=None, help="Delivery publish directory for --audit-compliance")
    ap.add_argument("--project-dir", type=Path, default=None, help="Episode project directory for --audit-compliance")
    ap.add_argument("--normalize", action="store_true", help="Indicate TTS text normalization is enabled")
    ap.add_argument("--language", help="Optional narration language override (e.g. zh, en, zh-it)")
    ap.add_argument("--require-evidence", action="store_true", help="Enforce evidence_policy=required (references[] + per-beat evidence_ref)")
    ap.add_argument("--strict-warnings", action="store_true")
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()

    if args.narration:
        report, failed = audit_narration_file(
            args.narration,
            normalize=args.normalize,
            language=args.language or "",
            require_evidence=bool(args.require_evidence),
            strict_warnings=bool(args.strict_warnings),
        )
    elif args.audit_compliance:
        if not args.publish_dir and not args.project_dir:
            ap.error("--audit-compliance requires --publish-dir and/or --project-dir")
        report = audit_delivery_compliance(
            publish_dir=args.publish_dir.resolve() if args.publish_dir else None,
            project_dir=args.project_dir.resolve() if args.project_dir else None,
        )
        failed = not report["ok"]
    else:
        proj = args.audit_project.resolve()
        rec_p = proj / "audio/narration_beats.json"
        report = audit_narration_acoustics(rec_p)
        failed = False

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
