#!/usr/bin/env python3
"""Pre-synthesis text/prosody guard and post-alignment acoustic audit for Chinese narration."""
from __future__ import annotations

import argparse, array, functools as _ft, json, math, os, re, shutil, subprocess
from pathlib import Path
from typing import Any

from brand_rules import get_brand_honorific_patterns, get_forbidden_aliases
from chinese_prosody_lexicon import (
    KNOWN_INLINE_LANG_ORPHAN_SET, KNOWN_INLINE_LANG_PREFIX_RE, LATIN_VERBATIM_LANGS, POLYPHONE_LEXICON,
    audit_timed_cues_and_srt_verbatim, detect_common_typos, detect_cross_cue_word_splits,
    detect_duplicate_word_stutters, detect_mid_phrase_comma_split, detect_mid_word_punctuation_splits,
    find_unannotated_high_risk_polyphones, is_alphabetic_subtext_verbatim, is_latin_subtext_verbatim, is_zh_cues_verbatim,
)
from workbench_core.native_exec import PIPE_SENTINEL as _V4_PIPE, check_output_compat as _v4_chk_out
from workbench_core.node_config import get_setting as _v4_cfg_get

try:
    import ahocorasick as _ahocorasick  # type: ignore[import-not-found]
    HAS_PYAHOCORASICK = True
except ImportError:
    _ahocorasick, HAS_PYAHOCORASICK = None, False


def build_literal_automaton(terms: list[str] | tuple[str, ...]) -> Any:
    """Build an O(N) Aho-Corasick matcher when `pyahocorasick` is installed."""
    clean = [t for t in dict.fromkeys(str(x).strip() for x in terms if str(x).strip())]
    if not clean or not HAS_PYAHOCORASICK or _ahocorasick is None:
        return None
    auto = _ahocorasick.Automaton()
    for idx, term in enumerate(clean):
        auto.add_word(term, (idx, term))
    auto.make_automaton()
    return auto


ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
PINYIN_ANNOTATION_RE = re.compile(r"^[A-Za-züÜvV]+[1-5]$")
PINYIN_SYLLABLES = frozenset((
    "a ai an ang ao ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu ca cai can cang cao ce cen ceng cha chai chan chang chao che chen cheng chi chong chou chu chua chuai chuan chuang chui chun chuo ci cong cou cu cuan cui cun cuo "
    "da dai dan dang dao de dei den deng di dia dian diao die ding diu dong dou du duan dui dun duo e ei en eng er fa fan fang fei fen feng fo fou fu ga gai gan gang gao ge gei gen geng gong gou gu gua guai guan guang gui gun guo ha hai han hang hao he hei hen heng hm hng hong hou hu hua huai huan huang hui hun huo "
    "ji jia jian jiang jiao jie jin jing jiong jiu ju juan jue jun ka kai kan kang kao ke kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo la lai lan lang lao le lei leng li lia lian liang liao lie lin ling liu lo long lou lu luan lun luo lv lve m ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou mu "
    "n na nai nan nang nao ne nei nen neng ng ni nian niang niao nie nin ning niu nong nou nu nuan nuo nv nve o ou pa pai pan pang pao pei pen peng pi pian piao pie pin ping po pou pu qi qia qian qiang qiao qie qin qing qiong qiu qu quan que qun ran rang rao re ren reng ri rong rou ru ruan rui run ruo "
    "sa sai san sang sao se sen seng sha shai shan shang shao she shei shen sheng shi shou shu shua shuai shuan shuang shui shun shuo si song sou su suan sui sun suo ta tai tan tang tao te teng ti tian tiao tie ting tong tou tu tuan tui tun tuo wa wai wan wang wei wen weng wo wu xi xia xian xiang xiao xie xin xing xiong xiu xu xuan xue xun "
    "ya yan yang yao ye yi yin ying yo yong you yu yuan yue yun za zai zan zang zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhei zhen zheng zhi zhong zhou zhu zhua zhuai zhuan zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo"
).split())

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
YUE_WRITTEN_BAN_RE = re.compile(
    r"[唔嘅啲佢喺咗嚟嘢哋睇咁乜冇咪仲俾攞搵拗喎㗎嘞嗰捽屙瞓]|(?:超|融|糊|舒服|死|松|去|用|排|停|清|发|睇|灭|熄|齐|好|醒|贴|换|转|洗|装|摆)晒|"
    r"定系|点解|点样|净系|净饮|净食|千祈|屋企|返到|返去|返来|靓仔|靓汤|靓茶|稳阵|同埋|系咪|我地|佢地|你地|哩啲|呢啲|呢个|呢种|呢条|呢招|呢两|呢三|呢四|呢张|嗰阵|嗰层|嗰啲|嗰边|嗰度|隔篱|先至|"
    r"阿公|阿婆|叹早茶|叹茶|叹世界|叹一盅|一盅两件|讲古|老友记|老友群|老友|街坊|后生仔|后生女|冻水|冲凉|飞滋|手痹|寒背|跌亲|锡住|记实|撞中|整甩|犀利|热气|腰骨|分分钟|"
    r"倾偈|倾清|倾完|倾吓|饮汤|饮茶|食饭|食药|食法|食肉|睇医生|睇清|睇下|行路|企直|走油|豉油|咩医生"
)
YUE_SPOKEN_MARKER_RE = re.compile(
    r"[唔嘅啲佢喺咗嚟嘢哋睇咁乜冇咪仲俾攞搵拗喎㗎嘞嗰捽屙瞓]|系|呢|返|饮|食|屋企|千祈|点解|点样|稳阵|同埋|好似|成日|先至|即刻|倾|记实|阿公|阿婆|街坊|老友|靓|冻水|冲凉|行路|企|拣|晒|一齐|跟住|紧要|细碗|少少|埋|搞|整|摆|执|煲|渌|飞水|叹|嗌|啖|头先|依家|而家|正话|咁样|好易|边个|几多"
)
DOUBLE_PUNCT_RE = re.compile(r"([。！？；：，])\s*[。！？；：，]|、、|—+\s*，\s*—+|，\s*——+|——+\s*，|[吗呢]；")
DANGLING_ORDINAL_END_RE = re.compile(r"[：；，。]?\s*第[一二三四五六七八九十两\d]+[。！？]$")
COND_OPEN_END_RE = re.compile(r"(?:如果|若|哪怕|一旦|只要|虽然|即使|(?<![把将拿被视充相适正妥应担])当(?!(?:成|作|做|时|前|天|日|年|月|初|场|地|面|众|中|下|即|然)))[^。！？]{2,}[。]$")
CLAUSE_CONT_START_RE = re.compile(r"^(或者|或是|也要|也会|也能|还要|就会|才能|而是|而且|否则|以免)")
CLAUSE_SOFT_CONT_RE = re.compile(r"^(一旦|千万别|要防|说明|提示|再|更|并)")
MIXED_ORDINAL_RE = re.compile(r"；\s*第[二三四五六七八九十]")
UNANNOTATED_ASCII_RE, UNANNOTATED_DIGIT_RE = re.compile(r"[A-Za-z]+"), re.compile(r"\d+")
EXTERNAL_RECORDING_CLICHE_RE = re.compile(
    r"(请听(?!从|清|懂|医生|医嘱|专业|大夫)[^，。！？；：]{0,14}(?:原声|录音|音频|朗读|发音|读音|片段|下面|这段|这一段)|"
    r"(?:外语|母语|双语|三语|四语|多语|法语|德语|俄语|西语|西班牙语|意语|意大利语|日语|韩语|葡语|葡萄牙语|英语|英文|拉丁语|文献|档案|史料|纪录片|宣言|报告)[^，。！？；：]{0,6}原声|"
    r"(?:同听|聆听|再听|先听|听)[^，。！？；：]{0,14}原声|(?:先听听|先听|再听听|再听)[^，。！？；：]{0,14}(?:语|文|如何读|怎么读|词源)|听这句[^，。！？；：]{0,12}(?:语|文|绕口令)|听当地[^，。！？；：]{0,12}(?:语|文))"
)
_VISUAL_SURFACE_HINT_RE = re.compile(r"(?i:(?:^|/)(?:src|storyboard|asset_manifest|stage_tag|episodeshots|shots)\b|\.(?:ts|tsx)$)")
_SPLIT_COMPARE_CALL_RE = re.compile(r"drawSplitWorldTornCompare\s*\(\s*c\s*,\s*\{([^}]*)\}\s*\)", re.DOTALL)
_HAZARD_ASSET_RE = re.compile(r"(?i:(?:warning|hazard|danger|dissection|stroke|bleed|hemorrhage|thrombus|clot|embol|rupture|tear|trap|myth|poison|toxin|infection|necrosis|fracture|iv_|syringe|injection))")
_DEFAULT_PACK_CANDIDATES = (Path(__file__).resolve().parents[3] / "compliance_packs/xiaohongshu_rule195.json", Path(__file__).resolve().parent / "xiaohongshu_rule195.json")
_PREFLIGHT_STDIN_CACHE: dict[str, bool] = {}

WRONG_PINYIN_RULES: list[tuple[str, str, str]] = [
    ("血", "XUE3", "「血」医学复合词应标 XUE4，XUE3 为错调"), ("菌", "JUN4", "「菌」在细菌/耐药菌/头孢菌素等词中应读 JUN1"),
    ("甾", "ZAI3", "「甾」在非甾体中应读 ZAI1"), ("甾", "ZAI4", "「甾」在非甾体中应读 ZAI1"),
    ("创", "CHUANG4", "「创」在创伤/创面/微创中应读 CHUANG1"), ("泌", "BI4", "「泌」在分泌/泌尿中应读 MI4"),
    ("秘", "MI4", "「秘」在便秘中应读 BIAN4 BI4"), ("骨", "GU1", "「骨」在骨盆/骨松/骨质/耻骨中应读 GU3"),
    ("冠", "GUAN4", "「冠」在冠脉/冠心病中应读 GUAN1"), ("屏", "PING2", "「屏」在屏气/屏住呼吸中应读 BING3"),
    ("粘", "NIAN2", "「粘」在粘连中应读 ZHAN1"), ("焯", "ZHUO2", "「焯」在焯水/焯烫中应读 CHAO1"),
]
_DE_COMMA_AFTER_RE = re.compile(r"^(因为|所以|而且|并且|但是|但|可|不过|而是|反而|否则|如果|若|虽|哪怕|只要|除非|同时|尤其|甚至|于是|因此|或者|以及|不仅|不但|虽然|尽管|只是|就是|也是|都是|才是|多是|多半|多为|多数|往往|通常|一般|其实|最好|顺手|干脆|直接|尽量|务必|千万|请|别|不要|不用|不必|不能|不可|需要|应该|应当|必须|可以|可能|还会|还要|还有|还能|还需|还可|仍|才|就|都|也|不拿|而不|从而|结果|偏偏|居然|竟然|等[\u4e00-\u9fff]*后|要先|要防|这|那|它|你|我|他|是)")
_DE_COMMA_PRED_RE = re.compile(r"(是肯定的|是一样的|是对的|是错的|是真的|是假的|正常的|常见的|安全的|必要的|病毒性的|细菌性的|怎样长的|怎样的)$")
_DI_NOUN_RE = re.compile(r"(?:飞地|土地|天地|极地|高地|低地|洼地|盆地|腹地|阵地|基地|圣地|原地|湿地|产地|境地|余地|实地|平地|草地|林地|绿地|谷地|营地|墓地|宝地|要地|故地|绝地|禁地|战地|耕地|沙地|盐碱地|殖民地|发源地|栖息地|目的地|根据地|聚集地|集散地|自留地|之地|领地|属地|租地|荒地|寒地|冻地|雪地|冰地|田地|园地|工地|驻地|福地|胜地|险地|危地|死地|异地|外地|内地|本地|当地|各地|多地|遍地|满地|落地|入地|就地|随地|在地|倒地|扫地|着地|占地)[。]$")
_DI_ADV_RE = re.compile(r"(?:慢慢|轻轻|悄悄|默默|稳稳|缓缓|紧紧|深深|狠狠|渐渐|用力|使劲|拼命|认真|仔细|安静|小心)地[。]$")
_DE_COMPLETE_RE = re.compile(r"(?:是|由|从|在|靠|用|所|用来|拿来|为了|属于|造成|引起|导致|决定|带来|产生|形成|有关|无关|常见|正常|必要|安全|可以|能够|应该)[^。！？]{0,60}的[。]$")
_DE_RESULT_RE = re.compile(r"(?:出来|下来|上去|下去|过来|过去|起来|进来|进去|回来|回去|而成|而来|而生|做好|做到|写成|写下|留下|带走|带来|造成|引起|解码|拼凑|打造|建造|发现|发明|形成|产生|决定|证明)的[。]$")
_URL_TOKENS, _REF_PREFIX_RE = ("ht" + "tp://", "ht" + "tps://", "www.", "doi.org/"), re.compile(r"^\[(\d+)\]")
_MED_ACCOUNTS = frozenset({"dr-mie", "clinician-pro", "dr_mie"})
_MED_CHANNELS = frozenset({"medical-science-video", "guideline-and-consult", "trials-and-med-ai", "clinical-field-notes"})
_ERR_CTX = lambda s, a, b, l=10, r=12: s[max(0, a - l):min(len(s), b + r)].replace("\n", " ").strip()


def is_valid_pinyin_annotation(word: str, phones: list[str]) -> bool:
    return bool(phones) and all(
        PINYIN_ANNOTATION_RE.fullmatch(t := r.strip().replace("Ü", "ü").replace("V", "v")) and t.lower().replace("ü", "v")[:-1] in PINYIN_SYLLABLES
        for r in phones
    )


def _py_re_flags(fl: str) -> int:
    s = fl or ""
    return (re.I if "i" in s else 0) | (re.M if "m" in s else 0) | (re.S if "s" in s else 0)


def _probe_opl_preflight_bin() -> str | None:
    for c in (os.environ.get("OPL_PREFLIGHT_BIN"), str(Path.home() / ".local/share/opl/current/bin/opl-preflight"), shutil.which("opl-preflight")):
        if c and Path(c).is_file() and os.access(c, os.X_OK) and _PREFLIGHT_STDIN_CACHE.get(str(c)) is not False:
            return str(c)
    return None


_RUST_CODE_TO_XHS: dict[str, str] = {
    "rule195_recreational_inhalant_slang": "xhs_recreational_inhalant_term",
    "rule195_controlled_substance_recreational": "xhs_controlled_substance_recreational_framing",
    "rule195_unnegated_medical_superlative": "xhs_medical_superlative_claim",
    "rule195_graphic_surgical_gore": "xhs_graphic_gore_phrasing",
    "rule195_high_risk_cervical_manipulation": "xhs_high_risk_manipulation_phrasing",
    "rule195_unregulated_iv_or_cosmetic_injection": "xhs_street_iv_infusion_claim",
}
_BACKTICK_TOK_RE = re.compile(r"`([^`]+)`")


def _map_preflight_code(code: str) -> str:
    return _RUST_CODE_TO_XHS.get(code) or (code[8:] if code.startswith("rule195_") else code)


def _delegate_opl_preflight_text(text: str, *, surface: str, compliance_profile: str, is_subtitle_or_spoken: bool, pack_path: Path | str | None) -> list[dict[str, Any]] | None:
    if pack_path is not None:
        return None
    bin_path = _probe_opl_preflight_bin()
    if not bin_path or _PREFLIGHT_STDIN_CACHE.get(bin_path) is False:
        return None
    cmd = [bin_path, "--check-text-stdin"]
    payload = {"items": [{"episode_key": "", "surface": surface, "text": text, "profile": compliance_profile, "is_subtitle": bool(is_subtitle_or_spoken)}]}
    try:
        proc = subprocess.run(cmd, input=json.dumps(payload, ensure_ascii=False), text=True, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        _PREFLIGHT_STDIN_CACHE[bin_path] = False; return None
    if proc.returncode not in (0, 2):
        if "unexpected argument" in (proc.stderr or ""):
            _PREFLIGHT_STDIN_CACHE[bin_path] = False
        return None
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        _PREFLIGHT_STDIN_CACHE[bin_path] = False; return None
    if not isinstance(data, dict) or not isinstance(data.get("errors"), list):
        _PREFLIGHT_STDIN_CACHE[bin_path] = False; return None
    _PREFLIGHT_STDIN_CACHE[bin_path] = True
    out: list[dict[str, Any]] = []
    for err in data["errors"]:
        if not isinstance(err, dict):
            continue
        msg = str(err.get("message") or "")
        toks = _BACKTICK_TOK_RE.findall(msg)
        matched = toks[-1] if toks else msg[:48]
        out.append({"surface": surface, "code": _map_preflight_code(str(err.get("code") or "")), "snippet": matched, "matched": matched, "message": msg})
    return out


def resolve_shared_compliance_pack_path(explicit_path: Path | str | None = None) -> Path | None:
    import compliance_pack_loader as _cpl
    resolved = _cpl.resolve_rule195_pack_path(explicit_path)
    return resolved if resolved is not None else next((c for c in _DEFAULT_PACK_CANDIDATES if c.is_file()), None)


def _compile_pack_dict(raw: dict[str, Any], source_path: str) -> dict[str, Any]:
    sh, med = raw.get("shared_rule195_rules") or {}, raw.get("medical_science_rules") or {}
    direct = {str(x.get("code") or ""): x for x in (sh.get("direct_rules") or []) if isinstance(x, dict)}
    rx = lambda node, dp, dfl="": re.compile(str((node or {}).get("pattern") or dp), _py_re_flags(str((node or {}).get("flags", dfl))))
    sup, gg = sh.get("medical_superlative") or {}, med.get("guideline_context_guard")
    return {
        "pack_id": str(raw.get("pack_id") or "xiaohongshu_rule195"), "version": str(raw.get("version") or ""), "source_path": source_path,
        "inhalant_re": rx(sh.get("inhalant_slang"), r"笑气"),
        "controlled_re": rx(sh.get("controlled_substance"), r"一氧化二氮|氧化亚氮|乙醚|氯仿|吗啡|鸦片|阿片|古柯碱|可卡因|海洛因|冰毒|大麻|致幻剂|迷幻蘑菇|死藤水|佩奥特|麦角酸|麻沸散|通仙散|蒙汗药|曼陀罗"),
        "recreational_re": rx(sh.get("recreational_abuse"), r"杂耍派对|杂耍秀|狂欢夜|街头派对|致幻派对|娱乐玩具|吸一袋|吸一口|吸完[^，。！？；：\n]{0,12}(?:狂笑|大笑|撞破)|嗨翻"),
        "superlative_re": rx(sup, r"救命神药|包治百病|药到病除|根治百病|一针见效|永不复发|神效奇方|祖传秘方|灵丹妙药|百分之百治愈|100%治愈"),
        "debunk_prefix_re": re.compile(sup.get("debunk_prefix_pattern") or r"(?:不是|并非|绝非|没有|不存在|别信|勿信|切勿|不要信|不信|别冲着|别被|别买|警惕|远离|拒绝|所谓|号称|宣称|吹嘘|鼓吹|夸大宣传|虚假宣传|三无|迷信|骗局|不能|无法|难保|哪有|世上无|从无)[^。！？；：\n]{0,18}$"),
        "debunk_suffix_re": re.compile(sup.get("debunk_suffix_pattern") or r"^[^，。！？；：\n]{0,10}(?:虚假宣传|夸大宣传|骗局|迷信|幌子|噱头|谣言|陷阱)"),
        "gore_re": rx(direct.get("graphic_surgical_gore"), r"清醒锯腿|活生生锯断|活生生锯开|嘴咬血刀|血流如注|血肉横飞|开膛破肚|像屠宰场|如同屠宰场"),
        "manip_re": rx(direct.get("high_risk_cervical_manipulation"), r"(?:高速|猛力|大力)?暴力(?:旋颈)?(?:推拿|正骨|复位|按摩|扳脖子|掰脖子|扭脖子)|(?:猛|大力|使劲|乱|暴力)?(?:掰|扳)脖子|把脖子(?:掰|扳|扭)得咔哒响|(?i:\bhigh-velocity\s+(?:neck|cervical)\s+manipulation\b)|(?i:\bforceful\s+(?:high-velocity\s+)?neck\s+(?:cracking|manipulation)\b)|(?i:\bneck\s+cracking\b)", "i"),
        "iv_re": rx(direct.get("unregulated_iv_or_cosmetic_injection"), r"(?:输|打|挂|排队输)(?:点)?(?:活血|通血管|疏通血管|冲血管)(?:通血管)?(?:针|液|水)|活血通血管针|通血管针|美白针|水光针|溶脂针|童颜针|少女针|(?i:\bvessel-flushing\s+iv\s+drips?\b)", "i"),
        "visual_iv_re": rx(sh.get("visual_surface_rule"), r"(?i:\b(?:iv[_\s-]+hydration|iv[_\s-]+drip|iv[_\s-]+bag|thiamine[_\s-]+bag|infusion[_\s-]+bag|glp1[_\s-]*pen|incretin[_\s-]*pen|injection[_\s-]*pen|insulin[_\s-]*pen|prefilled[_\s-]*pen|syringe|hypodermic|botox|hyaluronic[_\s-]+injection)\b)|输液袋|吊瓶|注射器|针管|注射笔|减重针|减肥针|瘦瘦针", "i"),
        "custom_extra_rules": [(str(r.get("code") or "xhs_custom_rule"), re.compile(str(r["pattern"]), _py_re_flags(r.get("flags", ""))), str(r.get("message") or "违反共享合规规则")) for r in (sh.get("direct_rules") or []) if isinstance(r, dict) and r.get("pattern") and r.get("code") not in {"graphic_surgical_gore", "high_risk_cervical_manipulation", "unregulated_iv_or_cosmetic_injection"}],
        "med_non_subtitle_rules": tuple((str(r.get("code") or "medical_science_violation"), re.compile(str(r["pattern"]), _py_re_flags(r.get("flags", ""))), int(r["capture_group"]) if r.get("capture_group") is not None else None) for r in (med.get("non_subtitle_rules") or ()) if isinstance(r, dict) and r.get("pattern")),
        "med_all_surface_rules": tuple((str(r.get("code") or "medical_science_violation"), re.compile(str(r["pattern"]), _py_re_flags(r.get("flags", "")))) for r in (med.get("all_surface_rules") or ()) if isinstance(r, dict) and r.get("pattern")),
        "med_guideline_guard": (str(gg.get("code") or "mismatched_clinical_guideline_citation"), str(gg["citation_term"]), re.compile(str(gg["required_context_pattern"]))) if isinstance(gg, dict) and gg.get("citation_term") and gg.get("required_context_pattern") else None,
    }


@_ft.lru_cache(maxsize=4)
def _load_compiled_compliance_pack_cached(path_str: str, mtime_ns: int) -> dict[str, Any]:
    return _compile_pack_dict(json.loads(Path(path_str).read_text(encoding="utf-8")), path_str)


@_ft.lru_cache(maxsize=2)
def _load_embedded_fallback_compliance_pack() -> dict[str, Any]:
    import compliance_pack_loader as _cpl
    _, sha, _, doc = _cpl.load_rule195_pack_with_meta(None)
    return _compile_pack_dict(doc, f"embedded_ssot:{sha[:12]}")


def load_shared_compliance_rules(pack_path: Path | str | None = None) -> dict[str, Any]:
    resolved = resolve_shared_compliance_pack_path(pack_path)
    return _load_compiled_compliance_pack_cached(str(resolved), resolved.stat().st_mtime_ns) if resolved is not None else _load_embedded_fallback_compliance_pack()


_BOOT_RULES = load_shared_compliance_rules()
XHS_VIOLENT_MANIPULATION_RE, XHS_STREET_IV_INFUSION_RE = _BOOT_RULES["manip_re"], _BOOT_RULES["iv_re"]


def _normalize_compliance_profile(profile: str | None) -> str:
    raw = str(profile or "").strip().lower()
    if raw in ("off", "none", "false", "0"):
        return "off"
    return "medical-science" if raw in ("medical", "medical-science", "medical-popular-science", "clinical", "clinical-peer", "rule195") else "general"


def audit_platform_compliance_text(text: str, *, surface: str = "text", pack_path: Path | str | None = None, compliance_profile: str | None = None, is_subtitle_or_spoken: bool = False) -> list[dict[str, Any]]:
    """Scan text against Rule195/compliance pack via `opl-preflight --check-text-stdin` or JSON rule fallback."""
    if not text or (eff := _normalize_compliance_profile(compliance_profile)) == "off":
        return []
    is_sub = bool(is_subtitle_or_spoken) or surface.startswith("subtitle/") or surface.endswith(".sub")
    if (delegated := _delegate_opl_preflight_text(text, surface=surface, compliance_profile=eff, is_subtitle_or_spoken=is_sub, pack_path=pack_path)) is not None:
        if _VISUAL_SURFACE_HINT_RE.search(surface) or (eff == "medical-science" and not is_sub):
            rules, cleaned = load_shared_compliance_rules(pack_path), ANNOTATION_RE.sub(lambda m: m.group(1), text)
            if _VISUAL_SURFACE_HINT_RE.search(surface):
                vc = re.sub(r'"(?:episode_id|episode|project_id|project_root|slug|source|source_dir)"\s*:\s*"[^"\n]*"', "", cleaned)
                for m in rules["visual_iv_re"].finditer(vc):
                    delegated.append({"surface": surface, "code": "xhs_stage_iv_or_injection_visual", "snippet": m.group(0), "matched": m.group(0), "message": f"[{surface}] 画面含输液袋/注射笔/针管视觉元素“{m.group(0)}”"})
                for mc in _SPLIT_COMPARE_CALL_RE.finditer(cleaned):
                    for side in ("left", "right"):
                        ma, mm = re.search(rf"{side}Asset\s*:\s*['\"]([^'\"]+)['\"]", mc.group(1)), re.search(rf"{side}Mode\s*:\s*['\"]([^'\"]+)['\"]", mc.group(1))
                        if ma and mm and mm.group(1) == "check" and _HAZARD_ASSET_RE.search(ma.group(1)):
                            delegated.append({"surface": surface, "code": "xhs_split_compare_endorsement_on_hazard", "snippet": f"{side}Asset={ma.group(1)}, {side}Mode=check", "matched": ma.group(1), "message": f"[{surface}] 高危道具 `{ma.group(1)}` 误用绿色 check 印记，须改为 warn"})
            if eff == "medical-science" and not is_sub and (gg := rules.get("med_guideline_guard")) is not None and gg[1] in cleaned and not gg[2].search(cleaned.replace(gg[1], "")):
                delegated.append({"surface": surface, "code": gg[0], "snippet": gg[1], "matched": gg[1], "message": f"[{surface}] 疑似错误引用临床指南《{gg[1]}》"})
        return delegated
    rules, cleaned = load_shared_compliance_rules(pack_path), ANNOTATION_RE.sub(lambda m: m.group(1), text)
    violations, seen = [], set()

    def _rec(code: str, sn: str, msg: str, matched: str = "") -> None:
        if (code, sn) not in seen:
            seen.add((code, sn)); violations.append({"surface": surface, "code": code, "snippet": sn, "matched": matched or sn, "message": msg})

    for m in rules["inhalant_re"].finditer(cleaned):
        c = _ERR_CTX(cleaned, m.start(), m.end()); _rec("xhs_recreational_inhalant_term", c, f"[{surface}] 含高危管制吸入剂俗称“笑气”（{c!r}）；请改用严谨学术表述", m.group(0))
    for cl in re.split(r"[。！？\n]+", cleaned):
        if (mc := rules["controlled_re"].search(cl)) and (mp := rules["recreational_re"].search(cl)):
            _rec("xhs_controlled_substance_recreational_framing", cl.strip()[:60], f"[{surface}] 将管制物质（{mc.group(0)}）与娱乐滥用语境（{mp.group(0)}）并列", mc.group(0))
    for m in rules["superlative_re"].finditer(cleaned):
        if not rules["debunk_prefix_re"].search(cleaned[max(0, m.start() - 22):m.start()]) and not rules["debunk_suffix_re"].search(cleaned[m.end():m.end() + 14]):
            c = _ERR_CTX(cleaned, m.start(), m.end(), 10, 10); _rec("xhs_medical_superlative_claim", c, f"[{surface}] 含医疗功效绝对化夸大词“{m.group(0)}”（{c!r}）", m.group(0))
    for key, code, label in (("gore_re", "xhs_graphic_gore_phrasing", "高刺激血腥外科措辞"), ("manip_re", "xhs_high_risk_manipulation_phrasing", "高危暴力正骨/掰脖子措辞"), ("iv_re", "xhs_street_iv_infusion_claim", "违规输液/针剂俗称")):
        for m in rules[key].finditer(cleaned):
            _rec(code, m.group(0), f"[{surface}] 含{label}“{m.group(0)}”", m.group(0))
    if _VISUAL_SURFACE_HINT_RE.search(surface):
        vc = re.sub(r'"(?:episode_id|episode|project_id|project_root|slug|source|source_dir)"\s*:\s*"[^"\n]*"', "", cleaned)
        for m in rules["visual_iv_re"].finditer(vc):
            _rec("xhs_stage_iv_or_injection_visual", m.group(0), f"[{surface}] 画面含输液袋/注射笔/针管视觉元素“{m.group(0)}”", m.group(0))
        for mc in _SPLIT_COMPARE_CALL_RE.finditer(cleaned):
            for side in ("left", "right"):
                ma, mm = re.search(rf"{side}Asset\s*:\s*['\"]([^'\"]+)['\"]", mc.group(1)), re.search(rf"{side}Mode\s*:\s*['\"]([^'\"]+)['\"]", mc.group(1))
                if ma and mm and mm.group(1) == "check" and _HAZARD_ASSET_RE.search(ma.group(1)):
                    _rec("xhs_split_compare_endorsement_on_hazard", f"{side}Asset={ma.group(1)}, {side}Mode=check", f"[{surface}] 高危道具 `{ma.group(1)}` 误用绿色 check 印记，须改为 warn", ma.group(1))
    for code, rx, msg in rules.get("custom_extra_rules") or ():
        for m in rx.finditer(cleaned):
            _rec(code, m.group(0), f"[{surface}] {msg}（{_ERR_CTX(cleaned, m.start(), m.end(), 10, 10)!r}）", m.group(0))
    if eff == "medical-science":
        is_sub = bool(is_subtitle_or_spoken) or surface.startswith("subtitle/") or surface.endswith(".sub")
        if not is_sub:
            for code, rx, cap in rules.get("med_non_subtitle_rules") or ():
                for m in rx.finditer(cleaned):
                    tok = m.group(cap) if (cap is not None and cap <= (m.lastindex or 0) and m.group(cap)) else m.group(0)
                    c = _ERR_CTX(cleaned, m.start(), m.end(), 8, 10); _rec(code, c, f"[{surface}] 命中医疗科普合规词“{tok}”（{c!r}）", tok)
        for code, rx in rules.get("med_all_surface_rules") or ():
            for m in rx.finditer(cleaned):
                c = _ERR_CTX(cleaned, m.start(), m.end(), 8, 10); _rec(code, c, f"[{surface}] 命中全表层医疗绝对化/夸大词“{m.group(0)}”（{c!r}）", m.group(0))
        if not is_sub and (gg := rules.get("med_guideline_guard")) is not None and gg[1] in cleaned and not gg[2].search(cleaned.replace(gg[1], "")):
            _rec(gg[0], gg[1], f"[{surface}] 疑似错误引用临床指南《{gg[1]}》", gg[1])
    return violations


def _read_first_meta(bases: tuple[Path | None, ...], rels: tuple[str, ...]) -> list[dict[str, Any]]:
    docs = []
    for base in (b for b in bases if b and b.is_dir()):
        for rel in rels:
            if (fp := base / rel).is_file():
                try:
                    if isinstance(d := json.loads(fp.read_text(encoding="utf-8")), dict):
                        docs.append(d)
                except (OSError, ValueError):
                    pass
    return docs


def _infer_delivery_compliance_profile(publish_dir: Path | None, project_dir: Path | None, explicit: str | None = None) -> str:
    if explicit and str(explicit).strip():
        return _normalize_compliance_profile(explicit)
    if (env_p := _v4_cfg_get("compliance_profile", "").strip()):
        return _normalize_compliance_profile(env_p)
    for d in _read_first_meta((publish_dir, project_dir), ("bundle.json", "preproduction/narration.json", "narration.json")):
        if isinstance(d.get("compliance_profile"), str) and d["compliance_profile"].strip():
            return _normalize_compliance_profile(d["compliance_profile"])
        if str(d.get("account_id") or d.get("owner_account_id") or "").lower() in _MED_ACCOUNTS or str(d.get("channel_id") or "").lower() in _MED_CHANNELS:
            return "medical-science"
    return "general"


def _infer_delivery_target_platform(publish_dir: Path | None, project_dir: Path | None, explicit: str | None = None) -> str:
    if explicit and str(explicit).strip():
        return str(explicit).strip().lower()
    for d in _read_first_meta((publish_dir, project_dir), ("bundle.json", "project.json", "preproduction/narration.json", "narration.json")):
        if (tp := str(d.get("target_platform") or "").strip().lower()):
            return tp
        if str(d.get("channel_id") or "").lower() in ("bilibili-remaster", "bilibili-longform", "bilibili-native") or str(d.get("series_id") or "").lower().startswith("bili_remaster_"):
            return "bilibili"
    return "xiaohongshu"


def audit_delivery_compliance(publish_dir: Path | None = None, project_dir: Path | None = None, *, compliance_profile: str | None = None, target_platform: str | None = None) -> dict[str, Any]:
    """Audit delivery copy, SRT subtitles, verbatim alignment, storyboard, manifest, and stage OCR sources."""
    violations, checked = [], []
    prof = _infer_delivery_compliance_profile(publish_dir, project_dir, explicit=compliance_profile)
    proj_sub_only = _infer_delivery_target_platform(publish_dir, project_dir, explicit=target_platform) not in ("", "xiaohongshu", "wechat-channels", "wechat_channels")
    _scan = lambda fp, surf, is_sub: (checked.append(surf), violations.extend(audit_platform_compliance_text(fp.read_text(encoding="utf-8", errors="ignore"), surface=surf, compliance_profile=prof, is_subtitle_or_spoken=is_sub)))
    if publish_dir and publish_dir.is_dir():
        for fn in ("小红书文案.txt", "微信视频号文案.txt", "subtitles.srt", "字幕.srt", "发布交付包.md"):
            if (publish_dir / fn).is_file():
                _scan(publish_dir / fn, f"{'subtitle' if fn.endswith('.srt') else 'publish'}/{fn}", fn.endswith(".srt"))
    if project_dir and project_dir.is_dir():
        if (project_dir / "src").is_dir():
            for ts_p in sorted((project_dir / "src").rglob("*")):
                if ts_p.is_file() and ts_p.suffix in {".ts", ".tsx"}:
                    _scan(ts_p, f"project/{ts_p.relative_to(project_dir).as_posix()}", proj_sub_only)
        for jn in ("score.json", "captions.json", "preproduction/storyboard.json", "asset_manifest.json", "subtitles.srt"):
            if (project_dir / jn).is_file():
                _scan(project_dir / jn, f"{'subtitle' if jn.endswith('.srt') else 'project'}/{jn}", True if jn.endswith(".srt") else proj_sub_only)
        if (nar_p := next((project_dir / r for r in ("preproduction/narration.json", "narration.json") if (project_dir / r).is_file()), None)) is not None:
            nar_rel = f"project/{nar_p.relative_to(project_dir).as_posix()}"
            checked.append(nar_rel)
            try:
                nar_doc = json.loads(nar_p.read_text(encoding="utf-8"))
            except Exception as exc:
                violations.extend(audit_platform_compliance_text(nar_p.read_text(encoding="utf-8", errors="ignore"), surface=nar_rel, compliance_profile=prof, is_subtitle_or_spoken=proj_sub_only))
                violations.append({"surface": "verbatim_narration_alignment", "code": "verbatim_audit_error", "snippet": str(nar_p), "matched": "verbatim_audit_error", "message": f"逐字字幕对齐审计读取异常: {exc}"})
                nar_doc = None
            if isinstance(nar_doc, dict):
                for tk in ("title", "subtitle", "xhs_title", "bili_title", "summary", "description", "hook"):
                    if str(nar_doc.get(tk) or ""):
                        violations.extend(audit_platform_compliance_text(str(nar_doc[tk]), surface=f"{nar_rel}:{tk}", compliance_profile=prof, is_subtitle_or_spoken=proj_sub_only))
                for bi, b in enumerate(nar_doc.get("beats") or []):
                    if isinstance(b, dict):
                        bid = str(b.get("id") or f"B{bi + 1}")
                        for fk in ("title", "goal"):
                            if str(b.get(fk) or ""):
                                violations.extend(audit_platform_compliance_text(str(b[fk]), surface=f"stage_title/{bid}.{fk}", compliance_profile=prof, is_subtitle_or_spoken=proj_sub_only))
                        for fk in ("text", "tts_text", "subtitle_text", "display_text", "subtext", "caption", "on_screen_text"):
                            if str(b.get(fk) or ""):
                                violations.extend(audit_platform_compliance_text(str(b[fk]), surface=f"subtitle/{bid}.{fk}", compliance_profile=prof))
                try:
                    sc_cues = json.loads((project_dir / "score.json").read_text(encoding="utf-8")).get("cues") if (project_dir / "score.json").is_file() else None
                    srt_txt = next((sp.read_text(encoding="utf-8", errors="ignore") for sp in ([publish_dir / "subtitles.srt", publish_dir / "字幕.srt"] if publish_dir and publish_dir.is_dir() else []) + [project_dir / "subtitles.srt", project_dir / "audio/subtitles.srt"] if sp.is_file()), None)
                    checked.append("verbatim_narration_alignment"); violations.extend(audit_timed_cues_and_srt_verbatim(nar_doc, cues=sc_cues, srt_text=srt_txt))
                except Exception as exc:
                    violations.append({"surface": "verbatim_narration_alignment", "code": "verbatim_audit_error", "snippet": str(nar_p), "matched": "verbatim_audit_error", "message": f"逐字字幕对齐审计读取异常: {exc}"})
    return {"schema": "platform_compliance_audit/v1", "ok": not violations, "surfaces_checked": checked, "violation_count": len(violations), "violations": violations}


def _is_allowed_de_comma(prev_clause: str, after: str) -> bool:
    return (not after or not CJK_RE.match(after[0]) or bool(_DE_COMMA_AFTER_RE.match(after) or _DE_COMMA_PRED_RE.search(prev_clause.strip()))
            or bool(re.search(r"有[^，。！？；：]{1,16}$", prev_clause.strip()) and after.lstrip().startswith(("有", "也有", "还有", "却", "全", "都"))))


def _measure_pcm_f0(samples: array.array, rate: int) -> dict[str, Any]:
    if len(samples) < max(64, int(rate * 0.08)):
        return {"voiced_frames": 0, "f0_med_hz": None, "f0_p98_hz": None}
    import numpy as np, tts_worker as _tw
    out = _tw.measure_waveform_f0(np.asarray(samples, dtype=np.float32) / 32768.0, int(rate))
    return {"voiced_frames": int(out.get("voiced_frames") or 0), "f0_med_hz": out.get("f0_med"), "f0_p98_hz": out.get("f0_p98")}


zh_len = lambda text: len(CJK_RE.findall(text))
strip_annotations = lambda text: ANNOTATION_RE.sub(lambda m: m.group(1), text)
mask_annotated_spans = lambda text: ANNOTATION_RE.sub(" ", text)


def _extract_unannotated_plain_streams(tts: str) -> tuple[str, str]:
    plain_c, ann, last = [], [], 0
    for m in ANNOTATION_RE.finditer(tts):
        if m.start() > last:
            c = tts[last:m.start()]; plain_c.extend(c); ann.extend([False] * len(c))
        plain_c.extend(m.group(1)); ann.extend([True] * len(m.group(1))); last = m.end()
    if last < len(tts):
        t = tts[last:]; plain_c.extend(t); ann.extend([False] * len(t))
    plain = "".join(plain_c)
    exempt = [False] * len(plain)
    for pat in get_brand_honorific_patterns():
        for m in pat.finditer(plain):
            for i in range(m.start(), m.end()):
                exempt[i] = True
    masked = "".join(" " if (ann[i] or exempt[i]) else ch for i, ch in enumerate(plain))
    return masked, masked


def _is_isolated_de_fragment(raw_text: str) -> bool:
    stripped = (raw_text or "").strip()
    if not stripped.endswith(("的。", "地。")):
        return False
    last_sent = [s.strip() for s in re.split(r"(?<=[。！？；\n])", stripped) if s.strip()][-1]
    if last_sent.endswith("地。"):
        if _DI_ADV_RE.search(last_sent):
            return True
        if _DI_NOUN_RE.search(last_sent) or zh_len(last_sent) > 18:
            return False
        try:
            import jieba  # type: ignore
            toks = [t for t in jieba.cut(last_sent[:-1], HMM=False) if t.strip() and zh_len(t) > 0]
            if toks and len(toks[-1]) >= 2 and toks[-1].endswith("地"):
                return False
        except Exception:
            pass
        return True
    return not (_DE_COMPLETE_RE.search(last_sent) or _DE_RESULT_RE.search(last_sent)) and zh_len(last_sent) <= 18


def _validate_foreign_unit(bid: str, raw_text: str, tts: str, *, normalize: bool, errors: list[dict[str, Any]], warnings: list[dict[str, Any]]) -> None:
    if not raw_text:
        errors.append({"beat": bid, "code": "empty_text", "message": f"{bid} 旁白正文为空"}); return
    if strip_annotations(tts) != raw_text:
        errors.append({"beat": bid, "code": "tts_text_mismatch", "snippet": tts[:60], "message": f"{bid} tts_text 去注音后与 text 不一致"})
    for m in ANNOTATION_RE.finditer(tts):
        if not is_valid_pinyin_annotation(m.group(1), m.group(2).upper().split()):
            errors.append({"beat": bid, "code": "non_pinyin_phoneme_annotation", "snippet": m.group(0), "message": f"{bid} 注音 {m.group(0)} 含非法注音标记"})
    if m_dp := re.search(r"([,;:.!?])\s*[,;:]|\.\.(?!\.)", raw_text):
        errors.append({"beat": bid, "code": "double_punctuation", "snippet": m_dp.group(0), "message": f"{bid} 存在重复标点 {m_dp.group(0)!r}"})
    if not normalize and (bad_d := UNANNOTATED_DIGIT_RE.findall(mask_annotated_spans(tts))):
        errors.append({"beat": bid, "code": "unannotated_ascii_or_digit_no_norm", "digits": bad_d, "ascii": [], "message": f"{bid} 在 normalize=false 下存在未展开数字 {bad_d}"})
    for cl in (c.strip() for c in re.split(r"[,.;:!?]|—+", raw_text) if c.strip()):
        if (wc := len(cl.split())) > 38:
            errors.append({"beat": bid, "code": "extreme_overlong_clause", "word_count": wc, "snippet": cl[:80], "message": f"{bid} 外语分句达 {wc} 词（>38 词）"})
        elif wc > 28:
            warnings.append({"beat": bid, "code": "overlong_clause", "word_count": wc, "snippet": cl[:80], "message": f"{bid} 外语分句达 {wc} 词（建议 <=28 词）"})


def _check_meta_texts(bid: str, texts: list[str], *, compliance_profile: str | None, errors: list[dict[str, Any]], check_cliche_from: int = 0) -> None:
    for txt in texts:
        errors.extend({"beat": bid, **e} for e in audit_platform_compliance_text(txt, surface=f"{bid}.meta", compliance_profile=compliance_profile, is_subtitle_or_spoken=True))
        errors.extend({"beat": bid, "code": "common_typo_detected", "wrong": t["wrong"], "expected": t["expected"], "snippet": t["snippet"], "message": f"{bid} 含错别字“{t['wrong']}”，应为“{t['expected']}”"} for t in detect_common_typos(txt)[:2])
        for fb in get_forbidden_aliases():
            if fb["regex"].search(txt) and not any(e.get("beat") == bid and e.get("code") == fb["code"] for e in errors):
                errors.append({"beat": bid, "code": fb["code"], "snippet": txt[:48], "message": fb["message"] or f"{bid} 含禁用称谓，请使用“{fb['canonical']}”"})
    if (m := next((EXTERNAL_RECORDING_CLICHE_RE.search(t) for t in texts[check_cliche_from:] if EXTERNAL_RECORDING_CLICHE_RE.search(t)), None)):
        errors.append({"beat": bid, "code": "external_recording_framing", "snippet": m.group(0), "message": f"{bid} 字幕含第三方录音报幕措辞 {m.group(0)!r}"})


def _cue_list_texts(node: dict[str, Any], include_meta: bool = False) -> list[str]:
    out = [str(node.get("title") or ""), str(node.get("goal") or "")] if include_meta else []
    out.append(str(node.get("caption_text") or ""))
    out.extend(str(x) for x in (node.get("cues") or []))
    for k, flds in (("bilingual_cues", ("text",)), ("cues_spec", ("text", "subtext"))):
        out.extend(str(x.get(f) or "") for x in (node.get(k) or []) if isinstance(x, dict) for f in flds)
    return out


def validate_narration_beats(beats: list[dict[str, Any]], *, normalize: bool = False, language: str = "zh", protected_terms: list[str] | None = None, compliance_profile: str | None = None) -> dict[str, Any]:
    """Validate narration beats for broken splits, punctuation, compliance, and polyphone defects."""
    errors, warnings, zh_counts, clause_lengths = [], [], [], []
    if not isinstance(beats, list) or not beats:
        return {"errors": [{"beat": None, "code": "empty_beats", "message": "旁白声段列表为空"}], "warnings": [], "stats": {"beats": 0, "avg_zh": 0.0}}
    def_lang = (language or "zh").strip().lower()
    is_def_yue = def_lang in ("yue", "zh-yue", "cantonese")
    allow_latin = def_lang not in ("zh", "zh-cn", "cmn") and not is_def_yue

    for idx, beat in enumerate(beats):
        bid, b_ml = str(beat.get("id") or f"B{idx + 1:02d}"), str(beat.get("lang") or def_lang).strip().lower()
        if is_def_yue or b_ml in ("yue", "zh-yue", "cantonese"):
            for tk in ("title", "goal"):
                if (tv := str(beat.get(tk) or "").strip()) and (hits := sorted(set(YUE_WRITTEN_BAN_RE.findall(tv)))):
                    errors.append({"beat": bid, "code": "yue_colloquial_in_onscreen_title", "snippet": tv[:72], "message": f"{bid} 粤语集屏上 {tk} 混入粤语口语词: {hits}"})
        _check_meta_texts(bid, _cue_list_texts(beat, include_meta=True), compliance_profile=compliance_profile, errors=errors, check_cliche_from=2)
        if isinstance(segs := beat.get("segments"), list) and segs:
            sz_tot = 0
            for si, seg in enumerate(segs):
                sid, slang = f"{bid}.{seg.get('id') or f's{si + 1}'}", str(seg.get("lang") or beat.get("lang") or def_lang).strip().lower()
                s_yue = slang in ("yue", "zh-yue", "cantonese") or (is_def_yue and slang == def_lang)
                s_raw, s_tts = str(seg.get("text") or "").strip(), str(seg.get("tts_text", seg.get("text") or "")).strip()
                _check_meta_texts(sid, _cue_list_texts(seg), compliance_profile=compliance_profile, errors=errors)
                if not slang.startswith("zh") and not s_yue:
                    for pc in [str(seg.get("caption_text") or "").strip(), *(str(x.get("text") or "").strip() for k in ("bilingual_cues", "cues_spec") for x in (seg.get(k) or []) if isinstance(x, dict))]:
                        if pc and (KNOWN_INLINE_LANG_PREFIX_RE.match(pc) or pc.rstrip("：:") in KNOWN_INLINE_LANG_ORPHAN_SET):
                            warnings.append({"beat": sid, "code": "inline_language_prefix_in_caption", "snippet": pc[:48], "message": f"{sid} 外语字幕行首含冗余语种前缀 {pc[:24]!r}"}); break
                    errors.extend({"beat": sid, **e} for e in audit_platform_compliance_text(s_raw, surface=sid, compliance_profile=compliance_profile, is_subtitle_or_spoken=True))
                    for fb in get_forbidden_aliases():
                        if (fb["regex"].search(s_raw) or fb["regex"].search(s_tts)) and not any(e.get("beat") == sid and e.get("code") == fb["code"] for e in errors):
                            errors.append({"beat": sid, "code": fb["code"], "snippet": s_raw[:48], "message": fb["message"] or f"{sid} 含禁用称谓"})
                    _validate_foreign_unit(sid, s_raw, s_tts, normalize=normalize, errors=errors, warnings=warnings)
                    if not (beat.get("allow_non_verbatim_cues") or seg.get("allow_non_verbatim_cues") or s_yue) and (slang in LATIN_VERBATIM_LANGS or zh_len(s_raw) == 0):
                        subs = [str(x.get("subtext") or "") for k in ("bilingual_cues", "cues_spec") for x in (seg.get(k) or []) if isinstance(x, dict)] or ([str(seg["subtext"])] if seg.get("subtext") else [])
                        if subs and not is_alphabetic_subtext_verbatim(s_raw, subs, lang=slang):
                            errors.append({"beat": sid, "code": "subtext_not_verbatim_with_text", "snippet": " ".join(subs)[:72], "message": f"{sid} 外语副字幕 subtext 与 text 非逐字一致"})
                else:
                    sub_u: dict[str, Any] = {"id": sid, "text": s_raw, "tts_text": s_tts}
                    if beat.get("allow_non_verbatim_cues") or seg.get("allow_non_verbatim_cues") or s_yue:
                        sub_u["allow_non_verbatim_cues"] = True
                    if isinstance(seg.get("cues"), list):
                        sub_u["cues"] = seg["cues"]
                    elif seg.get("caption_text") and not seg.get("subtext"):
                        sub_u["caption_text"] = seg["caption_text"]
                    srep = validate_narration_beats([sub_u], normalize=normalize, language="yue" if s_yue else "zh", protected_terms=protected_terms, compliance_profile=compliance_profile)
                    errors.extend(srep["errors"]); warnings.extend(w for w in srep["warnings"] if w.get("code") != "fragmented_short_beat"); sz_tot += zh_len(s_raw)
            if sz_tot > 0:
                zh_counts.append(sz_tot)
            continue

        b_yue = b_ml in ("yue", "zh-yue", "cantonese") or (is_def_yue and b_ml == def_lang)
        raw_text, tts = str(beat.get("text") or "").strip(), str(beat.get("tts_text", beat.get("text") or "")).strip()
        if not raw_text:
            errors.append({"beat": bid, "code": "empty_text", "message": f"{bid} 旁白正文为空"}); continue
        errors.extend({"beat": bid, **e} for e in audit_platform_compliance_text(raw_text, surface=bid, compliance_profile=compliance_profile, is_subtitle_or_spoken=True))
        errors.extend({"beat": bid, "code": "common_typo_detected", "wrong": t["wrong"], "expected": t["expected"], "snippet": t["snippet"], "message": f"{bid} 旁白含错别字“{t['wrong']}”，应为“{t['expected']}”"} for t in detect_common_typos(raw_text)[:3])
        if not b_yue:
            errors.extend({"beat": bid, "code": "duplicate_word_stutter", "word": s["word"], "snippet": s["snippet"], "message": f"{bid} 旁白含疑似叠词错漏“{s['matched']}”"} for s in detect_duplicate_word_stutters(raw_text)[:3])
        errors.extend({"beat": bid, "code": fb["code"], "snippet": raw_text[:48], "message": fb["message"] or f"{bid} 含禁用称谓"} for fb in get_forbidden_aliases() if fb["regex"].search(raw_text) or fb["regex"].search(tts))
        if m := EXTERNAL_RECORDING_CLICHE_RE.search(raw_text):
            errors.append({"beat": bid, "code": "external_recording_framing", "snippet": m.group(0), "message": f"{bid} 旁白含第三方录音报幕措辞 {m.group(0)!r}"})
        if not b_ml.startswith("zh") and not b_yue and zh_len(raw_text) == 0:
            _validate_foreign_unit(bid, raw_text, tts, normalize=normalize, errors=errors, warnings=warnings)
            if not beat.get("allow_non_verbatim_cues"):
                bs = next(([str(x.get("subtext") or "") for x in beat[k] if isinstance(x, dict)] for k in ("cues_spec", "bilingual_cues") if isinstance(beat.get(k), list) and beat[k]), [])
                if bs and not is_latin_subtext_verbatim(raw_text, bs):
                    errors.append({"beat": bid, "code": "subtext_not_verbatim_with_text", "snippet": " ".join(bs)[:72], "message": f"{bid} 外语副字幕 subtext 与 text 非逐字一致"})
            continue

        zh_counts.append(zlen := zh_len(raw_text))
        if m := DOUBLE_PUNCT_RE.search(raw_text):
            errors.append({"beat": bid, "code": "double_punctuation", "snippet": m.group(0), "message": f"{bid} 存在重复或畸形标点 {m.group(0)!r}"})
        if (m := DANGLING_ORDINAL_END_RE.search(raw_text)) and not re.search(r"(永远|排|拿|得|占|列|居|稳居|位居)第[一二三四五六七八九十两\d]+[。！？]$", raw_text):
            errors.append({"beat": bid, "code": "dangling_ordinal_end", "snippet": m.group(0), "message": f"{bid} 句尾残留悬空序号 {m.group(0)!r}"})
        if strip_annotations(tts) != raw_text:
            errors.append({"beat": bid, "code": "tts_text_mismatch", "snippet": tts[:60], "message": f"{bid} tts_text 去注音后与 text 不一致"})
        for m in re.finditer(r"([^，。；：！？]*)的，", raw_text):
            if not _is_allowed_de_comma(m.group(1), raw_text[m.end():].lstrip()):
                errors.append({"beat": bid, "code": "bad_modifier_comma", "snippet": raw_text[max(0, m.start()):m.end() + 8], "message": f"{bid} 在修饰语“的”后硬切逗号"}); break
        if not b_yue:
            errors.extend({"beat": bid, "code": "mid_word_comma_split", "word": w["word"], "snippet": w["snippet"], "message": f"{bid} 词内误插逗号劈裂“{w['word']}”"} for w in detect_mid_word_punctuation_splits(raw_text, protected_terms)[:3])
        else:
            if zh_len(tts) >= 18 and not YUE_SPOKEN_MARKER_RE.search(tts):
                warnings.append({"beat": bid, "code": "yue_spoken_too_mandarin", "snippet": tts[:72], "message": f"{bid} 粤语口播缺乏明显粤语口语标记"})
            cs_list = beat.get("cues_spec") if isinstance(beat.get("cues_spec"), list) and beat.get("cues_spec") else beat.get("cues")
            if not isinstance(cs_list, list) or not cs_list:
                if _v4_cfg_get("allow_legacy_yue_no_cues_spec", "0") != "1":
                    errors.append({"beat": bid, "code": "yue_mandarin_cues_spec_required", "message": f"{bid} 粤语集须提供普通话书面字幕 cues_spec/cues"})
            elif hits := sorted(set(YUE_WRITTEN_BAN_RE.findall(" ".join(str(x.get("text") if isinstance(x, dict) else x) for x in cs_list)))):
                errors.append({"beat": bid, "code": "yue_colloquial_in_mandarin_cues", "snippet": str(hits)[:72], "message": f"{bid} 粤语集普通话字幕混入粤语口语字: {hits}"})
        if isinstance(beat.get("cues"), list) and beat["cues"]:
            cs = [str(c) for c in beat["cues"]]
            if not b_yue and not beat.get("allow_non_verbatim_cues") and not is_zh_cues_verbatim(raw_text, cs):
                errors.append({"beat": bid, "code": "cues_not_verbatim_with_text", "snippet": " / ".join(cs)[:72], "message": f"{bid} 中文字幕 cues 与 text 非逐字一致"})
            errors.extend({"beat": bid, "code": "cross_cue_word_split", "word": h["word"], "snippet": h["snippet"], "message": f"{bid} 字幕跨行劈裂“{h['word']}”"} for h in detect_cross_cue_word_splits(cs, protected_terms, source_text=raw_text)[:3])
        elif not b_yue and not beat.get("allow_non_verbatim_cues") and beat.get("caption_text") and not beat.get("subtext") and not is_zh_cues_verbatim(raw_text, str(beat["caption_text"])):
            errors.append({"beat": bid, "code": "cues_not_verbatim_with_text", "snippet": str(beat["caption_text"])[:72], "message": f"{bid} caption_text 与 text 非逐字一致"})

        for m in ANNOTATION_RE.finditer(tts):
            word, phones = m.group(1), m.group(2).upper().split()
            if not is_valid_pinyin_annotation(word, phones):
                errors.append({"beat": bid, "code": "non_pinyin_phoneme_annotation", "snippet": m.group(0), "message": f"{bid} 注音 {m.group(0)} 含非法音素"}); continue
            lctx, matched = strip_annotations(tts[max(0, m.start() - 3):min(len(tts), m.end() + 5)]), False
            for ch, bad_py, hint in WRONG_PINYIN_RULES:
                if ch in word and bad_py in phones:
                    wl = word + lctx
                    if ((bad_py == "GU1" and any(o in wl for o in ("骨朵", "骨碌"))) or (bad_py == "MI4" and "便秘" not in wl) or (bad_py == "JUN4" and any(o in wl for o in ("菌子", "菌菇", "香菌")))
                        or (bad_py == "GUAN4" and any(o in wl for o in ("冠军", "夺冠", "桂冠"))) or (bad_py == "NIAN2" and "粘连" not in wl)
                        or (bad_py == "CHUANG4" and any(o in wl for o in ("创世", "创造", "创立", "创作", "创新", "创业", "首创", "开创", "原创", "独创")))
                        or (bad_py == "PING2" and (any(o in word for o in ("屏幕", "屏障", "屏蔽", "屏风")) or not any(k in wl for k in ("屏气", "屏住", "屏息"))))):
                        continue
                    errors.append({"beat": bid, "code": "wrong_pinyin_tone", "snippet": m.group(0), "message": f"{bid} 注音声调错误 {m.group(0)}：{hint}"}); matched = True; break
            if not matched and word in POLYPHONE_LEXICON:
                exp_py, _, _, note = POLYPHONE_LEXICON[word]
                if len(phones) == len(exp_py.split()) and phones != exp_py.upper().split():
                    errors.append({"beat": bid, "code": "wrong_pinyin_tone", "snippet": m.group(0), "message": f"{bid} 多音字注音 {m.group(0)} 与 <{word}|{exp_py}> 冲突：{note}"})

        if not b_yue:
            warnings.extend({"beat": bid, "code": "unannotated_high_risk_polyphone", "phrase": ph["phrase"], "expected_pinyin": ph["expected_pinyin"], "suggestion": ph["suggestion"], "snippet": ph["phrase"], "message": f"{bid} 含高危多音字“{ph['phrase']}”未注音，建议 {ph['suggestion']}"} for ph in find_unannotated_high_risk_polyphones(tts))
            if "<" in tts and "|" in tts:
                try:
                    import breeze_homophone_compiler as _bhc
                    errors.extend({"beat": bid, "code": "silent_polyphone_annotation_drop", "snippet": f"<{ua.get('word')}|{ua.get('pinyin')}>", "message": f"{bid} 注音 <{ua.get('word')}|{ua.get('pinyin')}> 未被 Breeze 编译器覆盖"} for ua in _bhc.compile_for_breeze(tts, lang="zh").get("uncompiled_annotations") or [])
                except Exception:
                    pass
        if not normalize and zlen > 0:
            ds, as_ = _extract_unannotated_plain_streams(tts)
            bd, ba = UNANNOTATED_DIGIT_RE.findall(ds), ([] if allow_latin else UNANNOTATED_ASCII_RE.findall(as_))
            if bd or ba:
                errors.append({"beat": bid, "code": "unannotated_ascii_or_digit_no_norm", "digits": bd, "ascii": ba, "message": f"{bid} 在 normalize=false 下存在未转写数字/英文 {bd + ba}"})
        if idx < len(beats) - 1 and not isinstance(beats[idx + 1].get("segments"), list):
            nb = beats[idx + 1]; nid, nt = str(nb.get("id") or f"B{idx + 2:02d}"), str(nb.get("text") or "").strip(); nz = zh_len(nt)
            hc = bool(CLAUSE_CONT_START_RE.match(nt))
            if hc or (COND_OPEN_END_RE.search(raw_text) and zlen < 35 and (hc or CLAUSE_SOFT_CONT_RE.match(nt) or "，" not in raw_text or nz <= 18)) or _is_isolated_de_fragment(raw_text) or (re.search(r"^(只有|除了|包括)[^，。！？]{2,14}[。]$", raw_text) and nz <= 32):
                errors.append({"beat": f"{bid}->{nid}", "code": "broken_mid_sentence_split", "snippet": f"{raw_text} /// {nt}", "message": f"{bid} 与 {nid} 存在半句强拆或条件从句切断"})
        long_hit = False
        for cl in (c.strip() for c in re.split(r"[，。！？；：]|—+", raw_text) if c.strip()):
            clause_lengths.append(cz := zh_len(cl))
            if cz > 42 and not long_hit:
                errors.append({"beat": bid, "code": "extreme_overlong_clause", "zh_len": cz, "snippet": cl, "message": f"{bid} 含 {cz} 字超长无标点句（>42 字）"}); long_hit = True
            if cz > 34:
                warnings.append({"beat": bid, "code": "overlong_clause", "zh_len": cz, "snippet": cl, "message": f"{bid} 含 {cz} 字较长无标点分句（建议 <=34 字）"})
        if m := re.search(r"(?:^|[，。！？；：])[^，。！？；：]{0,12}(一[件针朵只颗根条匹袋双顶面株棵]|长达|干脆|用水)，", raw_text):
            errors.append({"beat": bid, "code": "mechanical_mid_phrase_comma", "snippet": m.group(0), "message": f"{bid} 存在数量词或副词后硬切逗号 {m.group(0)!r}"})
        elif not b_yue and "，" in raw_text:
            for sent in re.split(r"[。！？；：、\n]+|——+", raw_text):
                ps = sent.split("，") if "，" in sent else []
                if (ph := next((x for x in (detect_mid_phrase_comma_split(ps[i], ps[i + 1]) for i in range(max(0, len(ps) - 1))) if x is not None), None)) is not None:
                    errors.append({"beat": bid, "code": "mechanical_mid_phrase_comma", "snippet": ph, "message": f"{bid} 存在短语内部机械断词逗号 {ph!r}"}); break
        if len(beats) >= 3 and 0 < zlen < 15:
            warnings.append({"beat": bid, "code": "fragmented_short_beat", "zh_len": zlen, "snippet": raw_text, "message": f"{bid} 仅 {zlen} 汉字，属于短碎补丁声段"})
        if MIXED_ORDINAL_RE.search(raw_text):
            warnings.append({"beat": bid, "code": "mixed_ordinal_item", "snippet": raw_text, "message": f"{bid} 单段分号黏连多个序号"})

    avg_zh = round(sum(zh_counts) / max(1, len(zh_counts)), 2) if zh_counts else 0.0
    if zh_counts and len(beats) >= 8 and avg_zh < 24.0:
        warnings.append({"beat": "episode", "code": "over_fragmented_episode", "avg_zh": avg_zh, "beats": len(beats), "message": f"整集 {len(beats)} 段且平均 {avg_zh} 字/段，存在过度切碎风险"})
    return {"schema": "narration_text_guard/v1", "errors": errors, "warnings": warnings, "stats": {"beats": len(beats), "avg_zh": avg_zh, "max_clause_zh": max(clause_lengths) if clause_lengths else 0, "error_count": len(errors), "warning_count": len(warnings)}}


def _read_pcm_ffmpeg(path: Path, rate: int = 24000) -> array.array:
    s = array.array("h"); s.frombytes(_v4_chk_out(["ffmpeg", "-v", "error", "-i", str(path), "-ar", str(rate), "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "-"], stderr=_V4_PIPE)); return s


def _measure_pcm_spectral_tilt_db(samples: array.array, rate: int) -> float | None:
    if len(samples) < int(rate * 0.15):
        return None
    import numpy as np, tts_worker as _tw
    return _tw.measure_waveform_acoustics(np.asarray(samples, dtype=np.float32) / 32768.0, int(rate)).get("spectral_tilt_db")


def _active_rms_db(seg: array.array, win: int) -> tuple[list[float], float, float]:
    env = [math.sqrt(sum(x * x for x in seg[i:i + win]) / win) for i in range(0, len(seg) - win + 1, win)]
    thr = max(30.0, (max(env) if env else 0.0) * 0.035)
    head, tail = next((i for i, v in enumerate(env) if v > thr), len(env)), next((i for i, v in enumerate(reversed(env)) if v > thr), len(env))
    act = [v for v in env[head:max(head, len(env) - tail)] if v > thr]
    return env, thr, round(20.0 * math.log10(max(1.0, sum(act) / max(1, len(act))) / 32768.0), 2)


def audit_narration_acoustics(receipt_path: Path, alignment_path: Path | None = None, wav_path: Path | None = None) -> dict[str, Any]:
    """Audit synthesized narration beats for hallucinated tails, pauses, pitch, loudness, and tilt jumps."""
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    beats, proj_dir = receipt.get("beats", []), receipt_path.parent.parent
    alignment_path = alignment_path or (c if (c := receipt_path.parent / "alignment/alignment.json").is_file() else None)
    if wav_path is None:
        raw_audio = Path(str(receipt.get("audio") or ""))
        raw_audio = raw_audio if raw_audio.is_absolute() else proj_dir / raw_audio
        wav_path = raw_audio if raw_audio.is_file() else next((receipt_path.parent / n for n in ("narration-normalized.wav", "narration.wav") if (receipt_path.parent / n).is_file()), None)
    flags, beat_metrics, inter_gaps = [], [], []
    if alignment_path and alignment_path.is_file():
        al_map = {str(b["id"]): b for b in json.loads(alignment_path.read_text(encoding="utf-8")).get("beats", [])}
        for b in beats:
            words = [w for seg in (al_map.get(str(b["id"])) or {}).get("segments", []) for w in seg.get("words", [])]
            for wi in range(1, len(words)):
                gap, pw, nw = float(words[wi]["start"]) - float(words[wi - 1]["end"]), str(words[wi - 1].get("word", "")).strip(), str(words[wi].get("word", "")).strip()
                if gap >= 0.70 and wi >= len(words) - 3:
                    flags.append({"beat": b["id"], "code": "tail_hallucination_gap", "gap_seconds": round(gap, 3), "tail_words": "".join(str(x.get("word", "")) for x in words[wi:])})
                elif gap >= 0.48 and not pw.endswith(("。", "！", "？", "，", "；", "：", ",", ".", "!", "?")):
                    flags.append({"beat": b["id"], "code": "unexpected_internal_pause", "gap_seconds": round(gap, 3), "context": f"{pw} [PAUSE {gap:.2f}s] {nw}"})
    if wav_path and wav_path.is_file():
        rate, win = 24000, 240
        samples, prev_tail_s, prev_end_s = _read_pcm_ffmpeg(wav_path, rate), None, None
        for b in beats:
            seg = samples[max(0, int(round(float(b["start"]) * rate))):min(len(samples), int(round(float(b["end"]) * rate)))]
            if len(seg) < win * 3:
                continue
            env, thr, rms_db = _active_rms_db(seg, win)
            hs, ts = round(next((i for i, v in enumerate(env) if v > thr), len(env)) * 0.01, 3), round(next((i for i, v in enumerate(reversed(env)) if v > thr), len(env)) * 0.01, 3)
            dur, zlen, f0 = len(seg) / rate, zh_len(str(b.get("text", ""))), _measure_pcm_f0(seg, rate)
            fm, fp = f0["f0_med_hz"], f0["f0_p98_hz"]
            if (fp is not None and fp >= 305.0) or (fm is not None and fm >= 245.0):
                flags.append({"beat": b["id"], "code": "pitch_spike_outlier", "f0_med_hz": fm, "f0_p98_hz": fp})
            beat_metrics.append({"id": b["id"], "zh": zlen, "dur": round(dur, 3), "head_sil_s": hs, "tail_sil_s": ts, "speech_rate_zh_per_s": round(zlen / max(0.05, dur - hs - ts), 3), "rms_db": rms_db, "f0_med_hz": fm, "f0_p98_hz": fp, "spectral_tilt_db": _measure_pcm_spectral_tilt_db(seg, rate)})
            if prev_tail_s is not None and prev_end_s is not None:
                inter_gaps.append(rg := round(prev_tail_s + max(0.0, float(b["start"]) - prev_end_s) + hs, 3))
                if rg < 0.18 or rg > 0.65:
                    flags.append({"beat": f"->{b['id']}", "code": "inter_beat_pause_outlier", "audible_gap_s": rg})
            prev_tail_s, prev_end_s = ts, float(b["end"])
        def_lang, units = str((receipt.get("baseline") or {}).get("language") or "zh").split("-")[0].lower(), []
        for b in beats:
            sts = b.get("segment_timings")
            if isinstance(sts, list) and len(sts) >= 2:
                for sr in sts:
                    us = samples[max(0, int(round(float(sr["start"]) * rate))):min(len(samples), int(round(float(sr["end"]) * rate)))]
                    if len(us) >= win * 8:
                        units.append({"id": str(sr.get("sub_id") or b["id"]), "lang": str(sr.get("lang") or def_lang).split("-")[0].lower(), "f0_med_hz": _measure_pcm_f0(us, rate)["f0_med_hz"], "rms_db": _active_rms_db(us, win)[2], "spectral_tilt_db": _measure_pcm_spectral_tilt_db(us, rate)})
            elif bm := next((m for m in beat_metrics if m["id"] == b["id"]), None):
                units.append({"id": str(b["id"]), "lang": str(b.get("lang") or def_lang).split("-")[0].lower(), "f0_med_hz": bm["f0_med_hz"], "rms_db": bm["rms_db"], "spectral_tilt_db": bm.get("spectral_tilt_db")})
        for ui in range(1, len(units)):
            ua, ub = units[ui - 1], units[ui]
            lbl, same = f"{ua['id']}->{ub['id']}", ua["lang"] == ub["lang"]
            if same and ua["f0_med_hz"] and ub["f0_med_hz"] and (st := round(abs(12.0 * math.log2(float(ub["f0_med_hz"]) / float(ua["f0_med_hz"]))), 2)) > 2.8 and abs(float(ub["f0_med_hz"]) - float(ua["f0_med_hz"])) >= 18.0:
                flags.append({"beat": lbl, "code": "adjacent_beat_pitch_jump", "f0_prev_hz": float(ua["f0_med_hz"]), "f0_curr_hz": float(ub["f0_med_hz"]), "jump_semitones": st})
            if same and ua["spectral_tilt_db"] is not None and ub["spectral_tilt_db"] is not None and (dt := round(abs(float(ub["spectral_tilt_db"]) - float(ua["spectral_tilt_db"])), 2)) > 4.5:
                flags.append({"beat": lbl, "code": "adjacent_beat_timbre_jump", "tilt_prev_db": ua["spectral_tilt_db"], "tilt_curr_db": ub["spectral_tilt_db"], "delta_tilt_db": dt})
            if (dr := round(abs(float(ub["rms_db"]) - float(ua["rms_db"])), 2)) > 2.6:
                flags.append({"beat": lbl, "code": "adjacent_beat_loudness_jump", "rms_prev_db": ua["rms_db"], "rms_curr_db": ub["rms_db"], "delta_rms_db": dr})

    summary: dict[str, Any] = {"beats_measured": len(beat_metrics), "flag_count": len(flags), "avg_audible_gap_s": round(sum(inter_gaps) / len(inter_gaps), 3) if inter_gaps else None, "max_audible_gap_s": max(inter_gaps) if inter_gaps else None, "min_audible_gap_s": min(inter_gaps) if inter_gaps else None}
    if beat_metrics:
        rates, rms_v = [m["speech_rate_zh_per_s"] for m in beat_metrics if m["zh"] >= 8], [m["rms_db"] for m in beat_metrics]
        if rates:
            mr = sum(rates) / len(rates)
            summary["rate_span_zh_per_s"], summary["rate_cv"] = round(max(rates) - min(rates), 3), round(math.sqrt(sum((x - mr) ** 2 for x in rates) / len(rates)) / max(0.01, mr), 3)
            if len(beat_metrics) >= 3 and len(rates) >= 2 and (summary["rate_span_zh_per_s"] > 1.25 or summary["rate_cv"] > 0.10):
                flags.append({"beat": "episode", "code": "speech_rate_outlier", "rate_span_zh_per_s": summary["rate_span_zh_per_s"], "rate_cv": summary["rate_cv"]})
        if rms_v:
            summary["rms_span_db"] = round(max(rms_v) - min(rms_v), 2)
            if len(beat_metrics) >= 3 and len(rms_v) >= 2 and summary["rms_span_db"] > 3.2:
                flags.append({"beat": "episode", "code": "beat_loudness_outlier", "rms_span_db": summary["rms_span_db"]})
        f0m, f0p = [float(m["f0_med_hz"]) for m in beat_metrics if m.get("f0_med_hz")], [float(m["f0_p98_hz"]) for m in beat_metrics if m.get("f0_p98_hz")]
        if f0m:
            summary["f0_med_span_hz"] = round(max(f0m) - min(f0m), 1)
            if len(f0m) >= 2 and min(f0m) > 0 and (jst := round(12.0 * math.log2(max(f0m) / min(f0m)), 2)) > 4.0 and summary["f0_med_span_hz"] > 45.0:
                flags.append({"beat": "episode", "code": "beat_pitch_jump_outlier", "f0_med_span_hz": summary["f0_med_span_hz"], "pitch_span_semitones": jst})
        if f0p:
            summary["f0_p98_max_hz"] = max(f0p)
    summary["flag_count"] = len(flags)
    return {"schema": "narration_acoustic_audit/v1", "receipt": str(receipt_path), "status": "needs_audio_review" if flags else "passed", "summary": summary, "flags": flags, "beats": beat_metrics, "note": "Structural & acoustic locator only; human listening stays authoritative."}


def validate_narration_evidence_contract(doc: dict[str, Any], *, require_evidence: bool = False) -> dict[str, list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    if not isinstance(doc, dict):
        return {"errors": errors, "warnings": []}
    policy = "required" if require_evidence else str(doc.get("evidence_policy") or "optional").strip().lower()
    refs, beats, valid_idx, ev_n = doc.get("references") if isinstance(doc.get("references"), list) else [], doc.get("beats") if isinstance(doc.get("beats"), list) else [], set(), 0
    for ri, item in enumerate(refs, 1):
        valid_idx.add(int(item.get("index") or ri) if isinstance(item, dict) else ri)
        fields = [("citation", str(item.get("citation") or "").strip()), ("detail", str(item.get("detail") or "").strip()), ("short", str(item.get("short") or "").strip())] if isinstance(item, dict) else [("citation", str(item or "").strip())]
        if not fields[0][1]:
            errors.append({"beat": f"references[{ri}]", "code": "empty_reference_citation", "message": f"references[{ri}] 缺少 citation"})
        for fn, fv in fields:
            if fv:
                if any(t in fv.lower() for t in _URL_TOKENS):
                    errors.append({"beat": f"references[{ri}]", "code": "reference_contains_external_url", "snippet": fv[:64], "message": f"references[{ri}].{fn} 含外部链接"})
                errors.extend({"beat": f"references[{ri}]", **e} for e in audit_platform_compliance_text(fv, surface=f"references[{ri}].{fn}"))
    for bi, beat in enumerate(beats):
        if isinstance(beat, dict) and (ev := str(beat.get("evidence_ref") or beat.get("evidenceRef") or "").strip()):
            ev_n += 1; bid = str(beat.get("id") or f"B{bi + 1:02d}")
            if (cols := sum(1.0 if ord(c) > 127 else 0.55 for c in ev)) > 46.0:
                errors.append({"beat": bid, "code": "evidence_ref_micro_pill_overlong", "snippet": ev, "message": f"{bid}.evidence_ref 宽度 {cols:.1f} 列超 46.0 上限"})
            if any(t in ev.lower() for t in _URL_TOKENS):
                errors.append({"beat": bid, "code": "evidence_ref_contains_external_url", "snippet": ev, "message": f"{bid}.evidence_ref 含外部链接"})
            errors.extend({"beat": bid, **e} for e in audit_platform_compliance_text(ev, surface=f"{bid}.evidence_ref"))
            if valid_idx and (m := _REF_PREFIX_RE.match(ev)) and int(m.group(1)) not in valid_idx:
                errors.append({"beat": bid, "code": "evidence_ref_index_out_of_range", "snippet": ev, "message": f"{bid}.evidence_ref 引用序号 [{m.group(1)}] 未声明"})
    if policy == "required":
        if len(refs) < 2:
            errors.append({"beat": "episode", "code": "missing_required_references", "message": f"evidence_policy=required 至少须声明 2 条文献（当前 {len(refs)} 条）"})
        if ev_n < (1 if len(beats) <= 2 else 2):
            errors.append({"beat": "episode", "code": "missing_required_beat_evidence_ref", "message": f"evidence_policy=required 挂载 evidence_ref 声段不足（当前 {ev_n} 段）"})
    return {"errors": errors, "warnings": []}


def audit_narration_file(narration_path: Path, *, normalize: bool = False, language: str = "", require_evidence: bool = False, strict_warnings: bool = False) -> tuple[dict[str, Any], bool]:
    doc = json.loads(narration_path.read_text(encoding="utf-8"))
    lang = language or doc.get("language", "zh")
    prof = str(doc.get("compliance_profile") or "").strip() or ("medical-science" if (str(doc.get("account_id") or "").strip() in _MED_ACCOUNTS or str(doc.get("author_id") or "").strip() in _MED_ACCOUNTS or str(doc.get("domain_pack") or "").strip().lower() == "medical") else "")
    report = validate_narration_beats(doc.get("beats", []), normalize=normalize, language=lang, compliance_profile=prof or None)
    ev = validate_narration_evidence_contract(doc, require_evidence=bool(require_evidence))
    report["errors"].extend(ev["errors"]); report["warnings"].extend(ev["warnings"])
    for tf in ("title", "title_zh"):
        if et := str(doc.get(tf) or ""):
            report["errors"].extend({"beat": "episode", **e} for e in audit_platform_compliance_text(et, surface=f"episode.{tf}", compliance_profile=prof or None))
            if str(lang).strip().lower() in ("yue", "zh-yue", "cantonese") and (hits := sorted(set(YUE_WRITTEN_BAN_RE.findall(et)))):
                report["errors"].append({"beat": "episode", "code": "yue_colloquial_in_onscreen_title", "snippet": et[:72], "message": f"episode.{tf} 粤语集标题混入粤语口语词: {hits}"})
    report["stats"]["error_count"], report["stats"]["warning_count"] = len(report["errors"]), len(report["warnings"])
    return report, bool(report["errors"]) or (strict_warnings and bool(report["warnings"]))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--narration", type=Path); mode.add_argument("--audit-project", type=Path); mode.add_argument("--audit-compliance", action="store_true")
    for fl in ("--publish-dir", "--project-dir", "--output"):
        ap.add_argument(fl, type=Path)
    for fl in ("--normalize", "--require-evidence", "--strict-warnings"):
        ap.add_argument(fl, action="store_true")
    ap.add_argument("--language")
    args = ap.parse_args()
    if args.narration:
        report, failed = audit_narration_file(args.narration, normalize=args.normalize, language=args.language or "", require_evidence=bool(args.require_evidence), strict_warnings=bool(args.strict_warnings))
    elif args.audit_compliance:
        if not args.publish_dir and not args.project_dir:
            ap.error("--audit-compliance requires --publish-dir and/or --project-dir")
        report = audit_delivery_compliance(publish_dir=args.publish_dir.resolve() if args.publish_dir else None, project_dir=args.project_dir.resolve() if args.project_dir else None)
        failed = not report["ok"]
    else:
        report, failed = audit_narration_acoustics(args.audit_project.resolve() / "audio/narration_beats.json"), False
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True); args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
