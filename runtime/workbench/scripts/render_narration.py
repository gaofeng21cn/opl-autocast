#!/usr/bin/env python3
"""Single-episode narration, exact segment selection, one registered voice baseline."""

import argparse, concurrent.futures as _cf, hashlib, json, os, re, subprocess, sys, tempfile, wave
from _opl_file_hash import sha256_file
import _opl_audio_codec as _audio_codec
from pathlib import Path
from workbench_config import (
    load_author_profile,
    load_backend_profile,
    select_audio_backend,
)
from media_backend import expand
from audio_baseline import is_audio_container, level_beat, normalize
from narration_splice import join
import one_take_continuity as _otc
from narration_text_guard import validate_narration_beats


VOXCPM_RUNTIME_PROFILE_KEYS = (
    "prompt_only_continuation",
    "auto_lang_continuation",
    "pace_guard",
    "target_voiced_cps",
    "max_cps_drift_ratio",
    "f0_guard",
    "f0_min_median_hz",
    "f0_max_median_hz",
    "f0_max_p98_hz",
    "f0_max_beat_jump_semitones",
    "f0_max_adj_jump_semitones",
    "max_tilt_jump_db",
    "max_timbre_dist",
    "f0_max_retries",
    "cfg_value",
    "inference_timesteps",
    "max_len",
    "trim_preroll_breath",
    "retry_badcase",
    "retry_badcase_max_times",
    "retry_badcase_ratio_threshold",
    "optimize",
    "load_denoiser",
)


def _merge_voxcpm_runtime_profile(base_profile, *layers):
    """Deterministically merge VoxCPM2 runtime_profile keys across backend < author.voice < style_profile < narration_doc."""
    merged = dict(base_profile or {})
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        nested = layer.get("runtime_profile")
        if isinstance(nested, dict):
            for k in VOXCPM_RUNTIME_PROFILE_KEYS:
                if k in nested and nested[k] is not None:
                    merged[k] = nested[k]
        for k in VOXCPM_RUNTIME_PROFILE_KEYS:
            if k in layer and layer[k] is not None:
                merged[k] = layer[k]
    for f_key in (
        "cfg_value",
        "target_voiced_cps",
        "max_cps_drift_ratio",
        "f0_min_median_hz",
        "f0_max_median_hz",
        "f0_max_p98_hz",
        "f0_max_beat_jump_semitones",
        "f0_max_adj_jump_semitones",
        "max_tilt_jump_db",
        "max_timbre_dist",
        "retry_badcase_ratio_threshold",
    ):
        if f_key in merged and merged[f_key] is not None:
            merged[f_key] = float(merged[f_key])
    for i_key in ("inference_timesteps", "max_len", "f0_max_retries", "retry_badcase_max_times"):
        if i_key in merged and merged[i_key] is not None:
            merged[i_key] = int(merged[i_key])
    for b_key in (
        "prompt_only_continuation",
        "auto_lang_continuation",
        "pace_guard",
        "f0_guard",
        "trim_preroll_breath",
        "retry_badcase",
        "optimize",
        "load_denoiser",
    ):
        if b_key in merged and merged[b_key] is not None:
            merged[b_key] = bool(merged[b_key])
    return merged


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


ANNOTATION = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
VOXCPM_PINYIN = re.compile(r"^[a-zA-ZüÜvV]+[1-5]$")
# Standard Mandarin syllables, independent of the retired model's vocabulary.
PINYIN_SYLLABLES = set("""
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
CMU_VOWELS = set("AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW".split())
CMU_CONSONANTS = set("B CH D DH F G HH JH K L M N NG P R S SH T TH V W Y Z ZH".split())


def validate_annotations(value):
    # Empty or unfinished editorial controls must never become literal speech.
    remainder = ANNOTATION.sub("", value)
    if re.search(r"<[^<>]*\||\|[^<>]*>", remainder):
        raise ValueError("配音注音标记缺失文字、读音或闭合符号")


def tts_text(beat):
    """Keep editorial text separate from backend-specific pronunciation input."""
    value = beat.get("tts_text", beat["text"])
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"声段 {beat['id']} 的配音专用文本为空")
    validate_annotations(value)
    if ANNOTATION.sub(lambda m: m[1], value) != beat["text"]:
        raise ValueError(f"声段 {beat['id']} 的注音还原后与正文不同；请保留同一正文")
    return value


def narration_signature(beats):
    return [(b["id"], b["text"], tts_text(b)) for b in beats]


def audio_rejected(meta):
    # Pending review is consumable; an explicit rejection is not a valid take.
    for field in ("pronunciation_review", "full_listening", "tone_consistency"):
        review = meta.get(field)
        status = review.get("status") if isinstance(review, dict) else review
        if status in ("rejected", "failed"):
            return True
    return False


def pronunciation_controls(value):
    """Return explicit pronunciation intent without allowing a backend to read markup."""
    return [
        {"text": match.group(1), "pronunciation": match.group(2)}
        for match in ANNOTATION.finditer(value)
    ]


def _voxcpm_pinyin_token(token, word):
    """Normalize one annotated syllable to VoxCPM's native brace syntax.

    VoxCPM's public demo documents lowercase numbered pinyin inside braces,
    for example ``{ni3}{hao3}``. The backend expects standard ``u`` after
    ``j/q/x`` (``xue4``), while ``v`` remains the ASCII spelling of ``ü`` in
    ``lü4``/``nü3``.
    """
    value = token.strip().replace("Ü", "ü").replace("V", "v")
    if not VOXCPM_PINYIN.fullmatch(value):
        raise ValueError(
            f"VoxCPM 原生拼音控制格式无效 {token!r}（{word}）；"
            "请使用带 1-5 声调的拼音，例如 HAI2"
        )
    value = value.lower().replace("ü", "v")
    if value[:-1] not in PINYIN_SYLLABLES:
        raise ValueError(f"VoxCPM 原生拼音音节无效 {token!r}（{word}）")
    return value


def voxcpm_text(value):
    """Convert editorial ``<词|拼音>`` annotations to native VoxCPM input.

    The Chinese word is intentionally replaced by one brace-wrapped syllable
    per requested phone.  This is the syntax used by the upstream VoxCPM
    demo; the editorial annotation and the generated model input are kept
    separate in the receipt so subtitles remain the approved Chinese text.
    """
    def replace(match):
        word, phones = match.groups()
        tokens = phones.split()
        if not tokens:
            raise ValueError(f"VoxCPM 原生拼音控制缺少读音（{word}）")
        # Numbers and units may also carry an explicit Mandarin reading, while
        # the editorial text retains the original digits (e.g. <5mg|WU3 HAO2 KE4>).
        numbered = all(VOXCPM_PINYIN.fullmatch(token) for token in tokens)
        if re.search(r"[\u3400-\u9fff]", word) or (
            numbered
            and all(
                token.lower().replace("ü", "v")[:-1] in PINYIN_SYLLABLES
                for token in tokens
            )
        ):
            return "".join(f"{{{_voxcpm_pinyin_token(token, word)}}}" for token in tokens)
        raise ValueError(
            f"VoxCPM2 原生花括号 {{...}} 仅支持中文带调拼音（如 <茶|CHA2>、<5mg|WU3 HAO2 KE4>），"
            f"不支持英文 CMU 音素 {phones!r}（{word}）；外语词汇请直接书写原语种拼写或使用 segments 分语种合成"
        )

    validate_annotations(value)
    converted = ANNOTATION.sub(replace, value)
    # Declarative brand pronunciation overrides from OPL_BRAND_RULES_JSON (empty by default).
    from brand_rules import apply_tts_brand_pronunciations
    converted = apply_tts_brand_pronunciations(converted)
    # Preserve Latin contractions/elisions (don’t -> don't, l’osteria -> l'osteria) before stripping wrappers
    converted = re.sub(r"(?<=[A-Za-zÀ-ÖØ-öø-ÿ])[’‘](?=[A-Za-zÀ-ÖØ-öø-ÿ])", "'", converted)
    # Strip non-spoken orthographic quote/book-title wrappers so VoxCPM2 never stalls on 《...》 or “...”
    converted = re.sub(r"[《》“”‘’「」『』]", "", converted)
    if re.search(r"[\u3400-\u9fff]", converted):
        # Clean malformed dash-comma collisions & accidental detached-enclitic commas before synthesis
        converted = re.sub(r"—+\s*，\s*—+", "——", converted)
        converted = re.sub(r"([吗呢])；", r"\1？", converted)
        converted = re.sub(r"，\s*(?=的(?!(?:确|士|卢))|[了着](?!(?:解|不起|结|断|然|却|手|陆|重|想|迷|急|落|眼|力|实))|[吗呢吧啊呀嘛])", "", converted)
        # Normalize em-dashes and mid-sentence colons to natural comma breath pauses in CJK model_text
        converted = re.sub(r"—+|：", "，", converted)
        converted = re.sub(r"，{2,}", "，", converted)
        converted = re.sub(r"，([。！？；])", r"\1", converted)
    else:
        converted = re.sub(r"\s*—+\s*", ", ", converted)
        converted = re.sub(r",\s*,+", ", ", converted)
    return converted


def prepare_model_text(value, definition, model_root=None):
    """Resolve model input while keeping the original annotated text in the receipt.

    VoxCPM2's upstream demo documents native phoneme input as numbered pinyin
    inside braces (``{ni3}{hao3}``).  Editorial annotations stay in ``tts_text``;
    only the backend-specific ``model_text`` is converted to that syntax.
    """
    if definition == "voxcpm_2":
        return voxcpm_text(value)
    validate_annotations(value)
    if ANNOTATION.search(value):
        raise ValueError("当前后端不支持此原生发音控制；请使用 VoxCPM2，不会静默去掉注音")
    return value


def resolve_voice_style_profile(author, style_id=None):
    """Resolve optional style-specific voice overrides without altering legacy callers."""
    if not style_id:
        return None
    voice = author.get("voice", {}) if isinstance(author, dict) else {}
    profiles = voice.get("style_profiles", {})
    if isinstance(profiles, dict) and isinstance(profiles.get(style_id), dict):
        return profiles[style_id]
    return None


def prompt_matches_language(prompt_text_val, target_lang, profile_lang="zh"):
    """Return True when `prompt_text_val` script/language matches `target_lang` (preventing cross-lingual or Mandarin-into-Cantonese prosody bleed while preserving target-language anchors such as `voice_anchor_en_v1.wav` or `voice_anchor_yue_v1.wav`)."""
    pt = str(prompt_text_val or "").strip()
    if not pt:
        return False
    t_raw = str(target_lang or "zh").strip().lower()
    p_raw = str(profile_lang or "zh").strip().lower()
    t_prim = t_raw.split("-")[0]
    p_prim = p_raw.split("-")[0]
    is_t_yue = t_prim in ("yue", "cantonese") or t_raw == "zh-yue"
    is_p_yue = p_prim in ("yue", "cantonese") or p_raw == "zh-yue"
    if is_t_yue or is_p_yue:
        return is_t_yue and is_p_yue and bool(re.search(r"[\u3400-\u9fff]", pt))
    if re.search(r"[\u3400-\u9fff]", pt):
        return t_prim in ("zh", "cmn")
    if p_prim in ("zh", "cmn"):
        p_prim = "en"
    return t_prim == p_prim


def split_zh_natural_sentences(text, tts_text_val, min_total_cjk=44):
    """Split a long monolingual Chinese beat into natural sentence units strictly on `[。！？]` (never commas or inside quotes).

    Returns a list of `(plain_sentence, tts_sentence)` tuples if the beat splits cleanly into >=2 sentences
    (each <= 11.5s sweet spot for VoxCPM2 dual-anchor rolling continuation), otherwise returns `None`.
    """
    plain = (text or "").strip()
    tts_s = (tts_text_val or plain).strip()
    if len(re.findall(r"[\u4e00-\u9fff]", plain)) < min_total_cjk:
        return None

    def _split_top_level(src):
        out = []
        buf = []
        depth = 0
        open_q = set("“‘「『《（(")
        close_q = set("”’」』》）)")
        for i, ch in enumerate(src):
            buf.append(ch)
            if ch in open_q:
                depth += 1
            elif ch in close_q and depth > 0:
                depth -= 1
                if depth == 0 and len(buf) >= 2 and buf[-2] in "。！？":
                    piece = "".join(buf).strip()
                    if piece:
                        out.append(piece)
                    buf = []
            elif ch in "。！？" and depth == 0:
                if i + 1 < len(src) and src[i + 1] in close_q:
                    continue
                piece = "".join(buf).strip()
                if piece:
                    out.append(piece)
                buf = []
        tail = "".join(buf).strip()
        if tail:
            if out and len(re.findall(r"[\u4e00-\u9fff]", tail)) < 6:
                out[-1] = out[-1] + tail
            else:
                out.append(tail)
        return out

    p_sents = _split_top_level(plain)
    if len(p_sents) < 2:
        return None
    t_sents = _split_top_level(tts_s)
    if len(t_sents) != len(p_sents):
        return None
    # Verify plain stripping matches 1:1 on each sentence
    for ps, ts in zip(p_sents, t_sents):
        ts_plain = re.sub(r"<([^<>|]+)\|[^<>|]+>", r"\1", ts)
        if re.sub(r"\s+", "", ts_plain) != re.sub(r"\s+", "", ps):
            return None
    return list(zip(p_sents, t_sents))


def synthesize(
    root,
    narration,
    output,
    series=None,
    selected=None,
    force=False,
    direction_override=None,
    reference_override=None,
    language_override=None,
    author_profile_override=None,
    gap_seconds=None,
    prompt_text_override=None,
    prompt_wav_override=None,
    skip_text_guard=False,
    style_id=None,
    rolling_continuation=None,
):
    root = Path(root).resolve()
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    narration_doc = json.loads(Path(narration).read_text())
    rows = narration_doc["beats"]
    ids = [b["id"] for b in rows]
    if (
        not rows
        or len(ids) != len(set(ids))
        or any(
            not str(b.get("text", "")).strip() and not b.get("segments")
            for b in rows
        )
    ):
        raise ValueError("旁白声段缺失、重复或为空")
    for b in rows:
        if isinstance(b.get("segments"), list) and b["segments"]:
            if not str(b.get("text", "")).strip():
                b["text"] = " ".join(str(s.get("text", "")).strip() for s in b["segments"] if str(s.get("text", "")).strip())
            if "tts_text" not in b:
                b["tts_text"] = b["text"]
    if selected and set(selected) - set(ids):
        raise ValueError("指定声段不存在")
    profile, author = load_author_profile(
        root=root,
        series_id=series,
        profile_path=author_profile_override,
    )
    _, backends = load_backend_profile(root=root)
    backend = select_audio_backend(author, backends)
    spec = expand(backends["audio"][backend])
    voice = author.get("voice", {})
    effective_style_id = style_id or narration_doc.get("voice_style_id") or narration_doc.get("style_id")
    style_profile = resolve_voice_style_profile(author, effective_style_id)
    effective_gap = (
        float(gap_seconds)
        if gap_seconds is not None
        else float(narration_doc["gap_seconds"])
        if "gap_seconds" in narration_doc
        else float(style_profile["gap_seconds"])
        if style_profile and "gap_seconds" in style_profile
        else 0.26
    )

    def locate(v):
        return str((root / Path(v).expanduser()).resolve())

    doc_direction = narration_doc.get("direction")
    doc_language = narration_doc.get("language")
    settings = {
        "backend": backend,
        "definition": spec["definition"],
        "direction": (
            direction_override
            or doc_direction
            or (style_profile.get("direction") if style_profile else None)
            or voice.get("direction", "平静、自然、清晰")
        ),
        "language": language_override or doc_language or (style_profile.get("language") if style_profile else None) or voice.get("language", "zh"),
        "seed": 1601,
    }
    if style_profile and style_profile.get("baseline_id"):
        settings["baseline_id"] = style_profile["baseline_id"]
    elif voice.get("baseline_id"):
        settings["baseline_id"] = voice["baseline_id"]
    if spec["definition"] == "voxcpm_2":
        runtime = Path(locate(spec["root"]))
        model = Path(locate(spec["model_root"]))
        rt_profile = _merge_voxcpm_runtime_profile(
            spec.get("runtime_profile", {}),
            voice,
            style_profile,
            narration_doc.get("runtime_profile") if isinstance(narration_doc.get("runtime_profile"), dict) else None,
        )
        pitch_shift_ratio = (
            float(style_profile.get("pitch_shift_ratio", 1.0))
            if style_profile
            else float(voice.get("pitch_shift_ratio", 1.0))
        )
        if abs(pitch_shift_ratio - 1.0) > 1e-4:
            if not 0.5 <= pitch_shift_ratio <= 2.0:
                raise ValueError(f"pitch_shift_ratio 超出安全范围 [0.5, 2.0]: {pitch_shift_ratio}")
            settings["pitch_shift_ratio"] = pitch_shift_ratio
        explicit_prompt_text = (
            prompt_text_override is not None or "prompt_text" in narration_doc
        )
        prompt_text_val = (
            prompt_text_override
            if prompt_text_override is not None
            else narration_doc.get("prompt_text")
            if "prompt_text" in narration_doc
            else (
                style_profile.get("prompt_text")
                if style_profile and "prompt_text" in style_profile
                else voice.get("prompt_text")
            )
        )
        style_lang = (style_profile.get("language") if style_profile else None) or voice.get("language", "zh")
        if (
            not explicit_prompt_text
            and prompt_text_val
            and not prompt_matches_language(prompt_text_val, settings.get("language", "zh"), style_lang)
        ):
            # Cross-lingual continuation guard: clear mismatched prompt_text (e.g. Mandarin prompt
            # on an English track without an English anchor), while preserving matching target-language
            # prompt anchors (e.g. English voice_anchor_en_v1.wav on `papercut_theatre_en`).
            prompt_text_val = ""
            rt_profile["prompt_only_continuation"] = False
            rt_profile["pace_guard"] = False
        prompt_wav_val = (
            prompt_wav_override
            or narration_doc.get("prompt_wav_path")
            or (style_profile.get("prompt_wav_path") if style_profile else None)
            or voice.get("prompt_wav_path")
        )
        ref_val = (
            reference_override
            or (style_profile.get("reference_audio") if style_profile else None)
            or voice["reference_audio"]
        )
        if not (prompt_text_val and str(prompt_text_val).strip()):
            rt_profile["prompt_only_continuation"] = False
        settings.update(
            reference=locate(ref_val),
            model_root=str(model),
            runtime_root=str(runtime),
            device=spec.get("device", "mps" if sys.platform == "darwin" else "cpu"),
            runtime_profile=rt_profile,
            pronunciation_control="voxcpm_native_pinyin_braces_with_required_listening",
        )
        if prompt_text_val and str(prompt_text_val).strip():
            p_wav = locate(prompt_wav_val) if prompt_wav_val else settings["reference"]
            settings["prompt_text"] = str(prompt_text_val).strip()
            settings["prompt_wav_path"] = p_wav
            settings["prompt_wav_sha256"] = sha256_file(Path(p_wav))
        settings["reference_sha256"] = sha256_file(Path(settings["reference"]))
        settings["model_config_sha256"] = sha256_file(model / "config.json")
        settings["worker_sha256"] = sha256_file(Path(__file__).with_name("voxcpm_worker.py"))
        settings["model_files"] = {
            name: {"size": (model / name).stat().st_size, "mtime_ns": (model / name).stat().st_mtime_ns}
            for name in ("model.safetensors", "audiovae.pth") if (model / name).is_file()
        }
        settings["runtime_metadata"] = {
            str(p.relative_to(runtime)): sha256_file(p)
            for p in sorted(runtime.glob(".venv/lib/python*/site-packages/voxcpm-*.dist-info/METADATA"))
        }
        if settings["runtime_profile"].get("normalize", False):
            raise ValueError("VoxCPM2 使用审定配音输入，必须 normalize=false，避免破坏原生音素")
        python = os.path.abspath(os.path.expanduser(spec.get("python", str(runtime / ".venv/bin/python"))))
    elif spec["definition"] == "edge_tts":
        settings.update(
            voice=spec.get("voice", "zh-CN-XiaoyiNeural"),
            rate=voice.get("rate", "-8%"),
            pitch=voice.get("pitch", "+0Hz"),
        )
        python = sys.executable
    else:
        raise ValueError("当前统一旁白入口仅支持已登记的 VoxCPM2 或 Edge；不会静默回退")
    norm_enabled = bool((settings.get("runtime_profile") or {}).get("normalize", False))
    text_guard = validate_narration_beats(
        rows, normalize=norm_enabled, language=str(settings.get("language", "zh"))
    )
    if text_guard["errors"] and not skip_text_guard:
        details = "; ".join(f"{e.get('beat')}: [{e['code']}] {e['message']}" for e in text_guard["errors"][:5])
        raise ValueError(f"旁白配音前置断句/文本门禁未通过（可用 narration_text_guard.py 检查）: {details}")

    prim_lang = str(settings.get("language") or "zh").strip().lower().split("-")[0]
    has_multilingual_segments = any(
        isinstance(b.get("segments"), list) and b.get("segments")
        for b in rows
    )
    if rolling_continuation is not None:
        eff_rolling = bool(rolling_continuation)
    elif "rolling_beat_continuation" in narration_doc:
        eff_rolling = bool(narration_doc["rolling_beat_continuation"])
    elif "rolling_beat_continuation" in (settings.get("runtime_profile") or {}):
        eff_rolling = bool((settings.get("runtime_profile") or {})["rolling_beat_continuation"])
    else:
        # voice_engine 2.7.0 default: enable dual-anchor rolling prosody continuation for monolingual Chinese.
        eff_rolling = (prim_lang in ("zh", "cmn")) and (not has_multilingual_segments)
    if eff_rolling:
        rt_p = dict(settings.get("runtime_profile") or {})
        rt_p["rolling_beat_continuation"] = True
        settings["runtime_profile"] = rt_p

    effective_rows = []
    for b in rows:
        if eff_rolling and not b.get("segments") and prim_lang in ("zh", "cmn") and str(b.get("lang") or prim_lang).strip().lower().split("-")[0] in ("zh", "cmn"):
            sent_pairs = split_zh_natural_sentences(str(b.get("text") or ""), tts_text(b))
            if sent_pairs:
                b_copy = dict(b)
                b_copy["intra_gap_seconds"] = float(b.get("intra_gap_seconds", 0.16))
                b_copy["segments"] = [
                    {"id": f"s{si + 1}", "text": ps, "tts_text": ts, "lang": prim_lang}
                    for si, (ps, ts) in enumerate(sent_pairs)
                ]
                effective_rows.append(b_copy)
                continue
        effective_rows.append(b)
    rows = effective_rows

    jobs = []
    records = []
    composite_plans = {}
    for b in rows:
        segs = b.get("segments")
        if isinstance(segs, list) and segs:
            sub_entries = []
            all_controls = []
            for s_idx, seg in enumerate(segs):
                seg_obj = {
                    "id": f"{b['id']}_{seg.get('id') or f's{s_idx + 1}'}",
                    "text": str(seg["text"]).strip(),
                    "tts_text": str(seg.get("tts_text", seg["text"])).strip(),
                }
                s_spoken = tts_text(seg_obj)
                s_actual = prepare_model_text(s_spoken, spec["definition"], locals().get("model"))
                s_controls = pronunciation_controls(s_spoken)
                all_controls.extend(s_controls)
                s_dir = str(seg.get("direction") or b.get("direction") or settings["direction"]).strip()
                s_lang = str(seg.get("lang") or b.get("lang") or settings["language"]).strip()
                s_clear_mismatched_prompt = (
                    bool(settings.get("prompt_text"))
                    and not prompt_matches_language(
                        settings.get("prompt_text"), s_lang, settings.get("language", "zh")
                    )
                )
                s_eff_settings = {**settings, "direction": s_dir, "language": s_lang}
                s_rt_override = None
                if isinstance(b.get("runtime_profile"), dict) or isinstance(seg.get("runtime_profile"), dict):
                    s_eff_rt = _merge_voxcpm_runtime_profile(
                        settings.get("runtime_profile", {}),
                        b.get("runtime_profile") if isinstance(b.get("runtime_profile"), dict) else None,
                        seg.get("runtime_profile") if isinstance(seg.get("runtime_profile"), dict) else None,
                    )
                    s_eff_settings["runtime_profile"] = s_eff_rt
                    s_rt_override = s_eff_rt
                if s_clear_mismatched_prompt:
                    s_eff_settings = {
                        k: v
                        for k, v in s_eff_settings.items()
                        if k not in ("prompt_text", "prompt_wav_path", "prompt_wav_sha256")
                    }
                    if isinstance(s_eff_settings.get("runtime_profile"), dict):
                        s_eff_rt = {
                            **s_eff_settings["runtime_profile"],
                            "pace_guard": False,
                            "prompt_only_continuation": False,
                        }
                        s_eff_settings["runtime_profile"] = s_eff_rt
                        s_rt_override = s_eff_rt
                s_cache_in = {"text": seg_obj["text"], "settings": s_eff_settings}
                if s_spoken != seg_obj["text"]:
                    s_cache_in["tts_text"] = s_spoken
                if s_actual != s_spoken:
                    s_cache_in["model_text"] = s_actual
                if s_controls:
                    s_cache_in["pronunciation_controls"] = s_controls
                s_key = digest(s_cache_in)
                s_target = output / "segments" / f"{s_key}.wav"
                s_receipt = s_target.with_suffix(".json")
                s_valid = s_target.is_file() and s_receipt.is_file()
                if s_valid:
                    meta = json.loads(s_receipt.read_text())
                    s_valid = (
                        meta.get("sha256") == sha256_file(s_target)
                        and meta.get("tts_text", meta.get("text")) == s_spoken
                        and meta.get("model_text", meta.get("tts_text", meta.get("text"))) == s_actual
                        and not audio_rejected(meta)
                    )
                if not s_valid or (force and (not selected or b["id"] in selected)):
                    s_target.parent.mkdir(exist_ok=True)
                    cas_hit = None
                    if not force:
                        cas_hit = _audio_codec.voice_cas_lookup(
                            s_key,
                            s_target,
                            expected_tts_text=s_spoken,
                            expected_model_text=s_actual,
                        )
                    if cas_hit is not None:
                        save(s_target.with_suffix(".json"), cas_hit)
                        s_valid = True
                    else:
                        job_row = {
                            **seg_obj,
                            "direction": s_dir,
                            "lang": s_lang,
                            "model_text": s_actual,
                            "output": str(s_target),
                            "key": s_key,
                        }
                        if s_clear_mismatched_prompt:
                            job_row["prompt_text"] = ""
                        if s_rt_override is not None:
                            job_row["runtime_profile"] = s_rt_override
                        jobs.append(job_row)
                sub_entries.append({
                    **seg,
                    "sub_id": seg_obj["id"],
                    "lang": s_lang,
                    "direction": s_dir,
                    "text": seg_obj["text"],
                    "tts_text": s_spoken,
                    "model_text": s_actual,
                    "audio": str(s_target),
                    "cache_key": s_key,
                })
            intra_gap_s = float(b.get("intra_gap_seconds", 0.14))
            comp_key = digest({
                "kind": "composite_beat/v1",
                "intra_gap_seconds": intra_gap_s,
                "subs": [e["cache_key"] for e in sub_entries],
            })
            target = output / "segments" / f"{comp_key}.wav"
            composite_plans[b["id"]] = {
                "target": target,
                "key": comp_key,
                "intra_gap_seconds": intra_gap_s,
                "subs": sub_entries,
            }
            records.append({
                **b,
                "tts_text": " ".join(e["tts_text"] for e in sub_entries),
                "model_text": " / ".join(e["model_text"] for e in sub_entries),
                "audio": str(target),
                "cache_key": comp_key,
                "pronunciation_controls": all_controls,
                "control_status": "manual_review_required" if all_controls else "none",
            })
            continue

        spoken = tts_text(b)
        actual = prepare_model_text(spoken, spec["definition"], locals().get("model"))
        controls = pronunciation_controls(spoken)
        b_dir = str(b.get("direction") or settings["direction"]).strip()
        eff_settings = {**settings, "direction": b_dir} if b_dir != settings["direction"] else settings
        b_rt_override = None
        if isinstance(b.get("runtime_profile"), dict):
            b_rt_override = _merge_voxcpm_runtime_profile(settings.get("runtime_profile", {}), b["runtime_profile"])
            eff_settings = {**eff_settings, "runtime_profile": b_rt_override}
        cache_input = {"text": b["text"], "settings": eff_settings}
        if spoken != b["text"]:
            cache_input["tts_text"] = spoken
        if actual != spoken:
            cache_input["model_text"] = actual
        if controls:
            cache_input["pronunciation_controls"] = controls
        key = digest(cache_input)
        target = output / "segments" / f"{key}.wav"
        receipt = target.with_suffix(".json")
        valid = target.is_file() and receipt.is_file()
        if valid:
            meta = json.loads(receipt.read_text())
            valid = (
                meta.get("sha256") == sha256_file(target)
                and meta.get("tts_text", meta.get("text")) == spoken
                and meta.get("model_text", meta.get("tts_text", meta.get("text"))) == actual
                and not audio_rejected(meta)
            )
        if selected and b["id"] not in selected and not valid:
            raise ValueError(
                f"未选择的声段 {b['id']} 没有与当前文本和声线匹配的缓存；请先完整配音"
            )
        if not valid or (force and (not selected or b["id"] in selected)):
            target.parent.mkdir(exist_ok=True)
            cas_hit = None
            if not force:
                cas_hit = _audio_codec.voice_cas_lookup(
                    key,
                    target,
                    expected_tts_text=spoken,
                    expected_model_text=actual,
                )
            if cas_hit is not None:
                save(target.with_suffix(".json"), cas_hit)
                valid = True
            else:
                job_item = {**b, "direction": b_dir, "model_text": actual, "output": str(target), "key": key}
                if b_rt_override is not None:
                    job_item["runtime_profile"] = b_rt_override
                jobs.append(job_item)
        records.append({
            **b,
            "model_text": actual,
            "audio": str(target),
            "cache_key": key,
            "pronunciation_controls": controls,
            "control_status": "manual_review_required" if controls else "none",
        })
    # Multiple episodes in one series may intentionally share a short spoken
    # line.  Their cache key is therefore identical; generate that waveform
    # once and let every record reference the same verified take.  Without this
    # dedupe, two staging entries tried to move the same temporary file and the
    # second move failed after the first one had already succeeded.
    jobs = list({b["key"]: b for b in jobs}.values())
    if jobs:
        # Synthesize into a private staging directory; failed retries preserve successful takes.
        staging = tempfile.TemporaryDirectory(prefix="mac-takes-", dir=output)
        try:
            originals = {b["key"]: Path(b["output"]) for b in jobs}
            for b in jobs:
                b["output"] = str(Path(staging.name) / (b["key"] + ".wav"))
            if spec["definition"] == "voxcpm_2":
                used_local_daemon = False
                if os.environ.get("OPL_DISABLE_LOCAL_VOXCPM_DAEMON", "0").strip() != "1":
                    import http.client as _hclient
                    import shutil as _shutil
                    _lconn = None
                    try:
                        _lport = int(os.environ.get("OPL_LOCAL_VOXCPM_PORT", "18940") or "18940")
                        _lconn = _hclient.HTTPConnection("127.0.0.1", _lport, timeout=3.0)
                        _lconn.request("GET", "/healthz")
                        _lresp = _lconn.getresponse()
                        _lh = json.loads(_lresp.read().decode("utf-8")) if _lresp.status == 200 else {}
                        _lconn.close()
                        _lconn = None
                        if _lh.get("ok"):
                            _body = json.dumps({**settings, "beats": jobs}, ensure_ascii=False).encode("utf-8")
                            _lconn = _hclient.HTTPConnection("127.0.0.1", _lport, timeout=3600.0)
                            _lconn.request(
                                "POST",
                                "/synthesize-shard?format=json",
                                body=_body,
                                headers={"Content-Type": "application/json", "Content-Length": str(len(_body))},
                            )
                            _sresp = _lconn.getresponse()
                            _sraw = _sresp.read()
                            if _sresp.status == 200:
                                _sdoc = json.loads(_sraw.decode("utf-8"))
                                if _sdoc.get("ok"):
                                    _out_by_name = {
                                        Path(_op).name: Path(_op)
                                        for _op in (_sdoc.get("outputs") or [])
                                        if isinstance(_op, str) and _op.strip()
                                    }
                                    _rt_runs = (
                                        Path(str(_lh.get("runtime_root"))).expanduser() / "runs"
                                        if _lh.get("runtime_root")
                                        else None
                                    )
                                    for _jb in jobs:
                                        _dst_p = Path(_jb["output"])
                                        if _dst_p.is_file():
                                            continue
                                        _src_p = _out_by_name.get(_dst_p.name)
                                        if (_src_p is None or not _src_p.is_file()) and _rt_runs is not None:
                                            _cand_p = _rt_runs / _dst_p.parent.name / _dst_p.name
                                            if _cand_p.is_file():
                                                _src_p = _cand_p
                                        if _src_p is not None and _src_p.is_file():
                                            _dst_p.parent.mkdir(parents=True, exist_ok=True)
                                            _tmp_p = _dst_p.with_suffix(".wav.tmp")
                                            _shutil.copy2(_src_p, _tmp_p)
                                            _tmp_p.replace(_dst_p)
                                            try:
                                                _src_p.unlink()
                                            except OSError:
                                                pass
                                    if all(Path(b["output"]).is_file() for b in jobs):
                                        used_local_daemon = True
                    except Exception:
                        used_local_daemon = False
                    finally:
                        if _lconn is not None:
                            try:
                                _lconn.close()
                            except Exception:
                                pass
                if not used_local_daemon:
                    with tempfile.TemporaryDirectory(prefix="mac-narration-") as tmp:
                        job = Path(tmp) / "job.json"
                        save(job, {**settings, "beats": jobs})
                        subprocess.run(
                            [python, str(Path(__file__).with_name("voxcpm_worker.py")), "--job", str(job)],
                            cwd=settings["runtime_root"],
                            check=True,
                        )
            else:
                import asyncio
                from render_edge_tts import synthesize as edge

                for b in jobs:
                    raw = Path(b["output"]).with_suffix(".mp3")
                    asyncio.run(
                        edge(
                            b["text"],
                            settings["voice"],
                            raw,
                            settings["rate"],
                            settings["pitch"],
                            "+0%",
                        )
                    )
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-y",
                            "-v",
                            "error",
                            "-i",
                            str(raw),
                            "-ar",
                            "24000",
                            "-ac",
                            "1",
                            b["output"],
                        ],
                        check=True,
                    )
            for b in jobs:
                out_p = Path(b["output"])
                wav_ok = False
                if out_p.suffix.lower() == ".wav" and out_p.is_file() and out_p.stat().st_size >= 64:
                    try:
                        with wave.open(str(out_p), "rb") as wf:
                            if wf.getnchannels() >= 1 and wf.getframerate() > 0 and wf.getnframes() > 0:
                                wav_ok = True
                    except (wave.Error, OSError, EOFError):
                        wav_ok = False
                if not wav_ok:
                    subprocess.run(
                        ["ffmpeg", "-v", "error", "-i", b["output"], "-f", "null", "-"],
                        check=True,
                    )
            for b in jobs:
                candidate = Path(b["output"])
                target = originals[b["key"]]
                if target.exists():
                    history = (
                        output
                        / "takes"
                        / sha256_file(target)
                    )
                    history.mkdir(parents=True, exist_ok=True)
                    import shutil

                    shutil.copy2(target, history / "audio.wav")
                    if target.with_suffix(".json").exists():
                        shutil.copy2(
                            target.with_suffix(".json"), history / "receipt.json"
                        )
                candidate.replace(target)
                receipt_doc = {
                    "cache_key": b["key"],
                    "sha256": sha256_file(target),
                    "text": b["text"],
                    "tts_text": tts_text(b),
                    "model_text": b["model_text"],
                    "pronunciation_review": {
                        "status": "pending",
                        "required": bool(pronunciation_controls(tts_text(b))),
                        "controls": pronunciation_controls(tts_text(b)),
                        "method": "manual_full_listening",
                    },
                    "pronunciation_controls": pronunciation_controls(tts_text(b)),
                    "control_status": (
                        "manual_review_required" if pronunciation_controls(tts_text(b))
                        else "none"
                    ),
                    "baseline": settings,
                    "full_listening": "pending",
                }
                save(target.with_suffix(".json"), receipt_doc)
                _audio_codec.voice_cas_store(b["key"], target, receipt_doc)
        finally:
            staging.cleanup()
    # Keep the tested splice implementation as the single source of truth.
    # A second inline implementation had drifted from narration_splice.join;
    # fixes made there therefore did not necessarily reach fresh synthesis.
    rate = 24000
    if composite_plans:
        with tempfile.TemporaryDirectory(prefix="mac-comp-", dir=output) as ctmp:
            ctmp_dir = Path(ctmp)
            for bid, plan in composite_plans.items():
                c_target = Path(plan["target"])
                c_receipt = c_target.with_suffix(".json")
                sub_paths = []
                for s_idx, sub in enumerate(plan["subs"]):
                    sp = Path(sub["audio"])
                    if not sp.is_file():
                        raise ValueError(f"子声段 {sub['sub_id']} 音频不存在: {sp}")
                    if is_audio_container(sp):
                        lv = ctmp_dir / f"{bid}_{s_idx:02d}_lv.wav"
                        info = level_beat(sp, lv)
                        sub_paths.append(lv if info.get("leveled") else sp)
                    else:
                        sub_paths.append(sp)
                c_staged = ctmp_dir / f"{bid}_comp.wav"
                sub_rep = join(
                    sub_paths,
                    c_staged,
                    rate=rate,
                    gap_ms=round(float(plan["intra_gap_seconds"]) * 1000),
                    lead_ms=40,
                    tail_ms=60,
                )
                c_target.parent.mkdir(parents=True, exist_ok=True)
                c_staged.replace(c_target)
                rel_timings = []
                for sub, s_row in zip(plan["subs"], sub_rep):
                    rel_timings.append({
                        "sub_id": sub["sub_id"],
                        "lang": sub["lang"],
                        "lang_badge": sub.get("lang_badge"),
                        "text": sub["text"],
                        "subtext": sub.get("subtext"),
                        "caption_text": sub.get("caption_text"),
                        "bilingual_cues": sub.get("bilingual_cues"),
                        "rel_start": s_row["placed_at"],
                        "rel_end": s_row["placed_end"],
                    })
                plan["rel_timings"] = rel_timings
                rec = next(r for r in records if r["id"] == bid)
                save(
                    c_receipt,
                    {
                        "cache_key": plan["key"],
                        "sha256": sha256_file(c_target),
                        "text": rec["text"],
                        "tts_text": rec["tts_text"],
                        "model_text": rec["model_text"],
                        "rel_timings": rel_timings,
                        "pronunciation_review": {
                            "status": "pending",
                            "required": bool(rec["pronunciation_controls"]),
                            "controls": rec["pronunciation_controls"],
                            "method": "manual_full_listening",
                        },
                        "pronunciation_controls": rec["pronunciation_controls"],
                        "control_status": rec["control_status"],
                        "baseline": settings,
                        "full_listening": "pending",
                    },
                )
    if not 0 <= effective_gap <= 3:
        raise ValueError("声段停顿须在 0 到 3 秒之间")
    source_paths = [Path(b["audio"]) for b in records]
    for b, path in zip(records, source_paths):
        if not path.is_file():
            raise ValueError(f"声段 {b['id']} 音频不存在，未替换当前整轨: {path}")
    with tempfile.TemporaryDirectory(prefix="mac-track-", dir=output) as tmp:
        tmp_dir = Path(tmp)
        join_paths = []
        level_infos = []

        def _level_one(item_pair: tuple[int, Path]) -> tuple[int, Path, dict]:
            idx_i, p_i = item_pair
            if is_audio_container(p_i):
                leveled_wav = tmp_dir / f"leveled_{idx_i:03d}.wav"
                info_i = level_beat(p_i, leveled_wav)
                return idx_i, (leveled_wav if info_i.get("leveled") else p_i), info_i
            return idx_i, p_i, {"leveled": False, "reason": "non_audio_header", "gain_db": 0.0}

        otc_telemetry = None
        use_otc = bool(narration_doc.get("one_take_continuity", True)) and len(source_paths) >= 3 and all(is_audio_container(sp) for sp in source_paths)
        if use_otc:
            distinct_spks = {str(b.get("speaker") or "default") for b in records}
            default_spk_cps = narration_doc.get("target_voiced_cps_by_speaker")
            if not default_spk_cps and len(distinct_spks) == 1:
                only_spk = next(iter(distinct_spks))
                rt_cps = (settings.get("runtime_profile") or {}).get("target_voiced_cps")
                if rt_cps:
                    default_spk_cps = {only_spk: float(rt_cps)}
            otc_specs = [
                {
                    "id": str(b["id"]),
                    "speaker": str(b.get("speaker") or "default"),
                    "text": str(b.get("text") or ""),
                    "wav_path": sp,
                    "skip_pace": bool(b["id"] in composite_plans or b.get("skip_pace_equalization")),
                }
                for b, sp in zip(records, source_paths)
            ]
            otc_out = _otc.equalize_episode_takes(
                otc_specs,
                tmp_dir / "otc",
                target_voiced_cps_by_speaker=default_spk_cps,
                dual_speaker_harmonize=bool(narration_doc.get("dual_ip") or len(distinct_spks) >= 2),
            )
            join_paths = list(otc_out["wav_paths"])
            level_infos = [{"leveled": True, "method": "one_take_continuity", "gain_db": 0.0} for _ in join_paths]
            otc_telemetry = otc_out["telemetry"]
        elif len(source_paths) <= 2:
            for pair in enumerate(source_paths):
                _, jp, li = _level_one(pair)
                join_paths.append(jp)
                level_infos.append(li)
        else:
            with _cf.ThreadPoolExecutor(max_workers=min(8, len(source_paths))) as lvl_pool:
                ordered = sorted(lvl_pool.map(_level_one, enumerate(source_paths)), key=lambda r: r[0])
            for _, jp, li in ordered:
                join_paths.append(jp)
                level_infos.append(li)
        raw = tmp_dir / "narration.wav"
        per_beat_gaps = [
            int(b["pause_before_ms"]) if b.get("pause_before_ms") is not None else None
            for b in records
        ]
        has_custom_gaps = any(g is not None for g in per_beat_gaps)
        splice_report = join(
            join_paths,
            raw,
            rate=rate,
            gap_ms=round(effective_gap * 1000),
            lead_ms=320,
            tail_ms=700,
            gap_before_ms_list=per_beat_gaps if has_custom_gaps else None,
        )
        for b, row, orig_path, lvl in zip(records, splice_report, source_paths, level_infos):
            b["start"] = row["placed_at"]
            b["end"] = row["placed_end"]
            b["trimmed_head_seconds"] = row["trim_start"]
            b["trimmed_tail_seconds"] = round(row["duration"] - row["trim_end"], 3)
            b["source_sample_rate"] = row["source_sample_rate"]
            b["source_sha256"] = sha256_file(orig_path)
            if b["id"] in composite_plans:
                b["segment_timings"] = [
                    {
                        **rt,
                        "start": round(float(row["placed_at"]) + float(rt["rel_start"]), 6),
                        "end": round(min(float(row["placed_end"]), float(row["placed_at"]) + float(rt["rel_end"])), 6),
                    }
                    for rt in composite_plans[b["id"]].get("rel_timings", [])
                ]
            row["id"] = b["id"]
            row["file"] = orig_path.name
            row["source_sha256"] = b["source_sha256"]
            row["loudness_gain_db"] = lvl.get("gain_db", 0.0)
            row["decoded_sample_rate"] = rate
            row["preserved_frames"] = row["placed_end_frame"] - row["placed_start_frame"]
        with wave.open(str(raw), "rb") as w:
            if w.getnchannels() != 1 or w.getframerate() != rate:
                raise ValueError("旁白拼接输出不是 24 kHz 单声道 PCM")
            raw_duration = w.getnframes() / w.getframerate()
        normalized = tmp_dir / "narration-normalized.wav"
        normalize(raw, normalized)
        if use_otc and bool(narration_doc.get("shared_stage_acoustics", True)):
            stage_norm = tmp_dir / "narration-stage.wav"
            stage_info = _otc.apply_shared_stage_acoustics(normalized, stage_norm)
            normalize(stage_norm, normalized)
            if otc_telemetry is not None:
                otc_telemetry["shared_stage_acoustics"] = stage_info
        with wave.open(str(normalized), "rb") as w:
            actual_duration = w.getnframes() / w.getframerate()
        if abs(actual_duration - raw_duration) > 1 / rate:
            raise ValueError("归一化改变音轨时长，未替换当前整轨")
        raw.replace(output / "narration.wav")
        normalized.replace(output / "narration-normalized.wav")
    normalized = output / "narration-normalized.wav"
    generated_job_keys = {j["key"] for j in jobs}
    generated_beat_ids = [
        b["id"]
        for b in records
        if b["cache_key"] in generated_job_keys
        or (
            b["id"] in composite_plans
            and any(s["cache_key"] in generated_job_keys for s in composite_plans[b["id"]]["subs"])
        )
    ]
    result = {
        "source": str(Path(narration).resolve()),
        "author_profile": str(profile),
        "backend": backend,
        "voice_engine": "2.7.0",
        "voice_rolling_continuation_v27": eff_rolling,
        "baseline": settings,
        "duration": round(actual_duration, 6),
        "audio": str(normalized),
        "beats": records,
        "generated": generated_beat_ids,
        "reused": [b["id"] for b in records if b["id"] not in generated_beat_ids],
        "text_guard": text_guard,
        "full_listening": "pending",
        "tone_consistency": "pending",
    }
    if otc_telemetry is not None:
        result["one_take_continuity"] = otc_telemetry
    result["splice"] = {
        "schema": "narration_splice/v2",
        "policy": "resample_correctly_preserve_all_source_samples",
        "per_beat_loudness_leveled": any(i.get("leveled") for i in level_infos),
        "gap_seconds": round(effective_gap, 6),
        "lead_seconds": 0.32,
        "tail_seconds": 0.7,
        "takes": splice_report,
        "raw_sha256": sha256_file(output / "narration.wav"),
        "normalized_sha256": sha256_file(normalized),
        "review": "拼接处应可听到完整首字；实际听辨仍待审",
    }
    save(output / "narration_beats.json", result)
    save(output / "pronunciation-review.json", {
        "schema": "narration_pronunciation_review/v1",
        "source": result["source"],
        "voice": str(normalized),
        "voice_sha256": sha256_file(normalized),
        "status": "pending",
        "method": "先审听各声段原音，再复核最终混音；注音输入与ASR同字转写均不证明实际读音",
        "beats": [{
            "id": b["id"], "text": b["text"], "tts_text": b.get("tts_text", b["text"]),
            "model_text": b["model_text"],
            "audio": b["audio"],
            "sha256": sha256_file(Path(b["audio"])),
            "start": b["start"], "end": b["end"],
            "requested_pronunciations": b.get("pronunciation_controls", []),
            "control_status": b.get("control_status", "none"),
            "review": json.loads(Path(b["audio"]).with_suffix(".json").read_text()).get(
                "pronunciation_review", {"status": "pending"}
            ),
        } for b in records],
    })
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--workspace",
        type=Path,
        default=Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", ".")),
    )
    p.add_argument("--narration", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--series")
    p.add_argument("--beat", action="append")
    p.add_argument("--force", action="store_true")
    p.add_argument("--skip-text-guard", action="store_true")
    p.add_argument("--style-id")
    p.add_argument("--rolling-continuation", action="store_true", help="Force-enable dual-anchor rolling prosody continuation across natural Chinese sentences (default ON for zh in voice_engine 2.7.0)")
    p.add_argument("--no-rolling-continuation", action="store_true", help="Disable dual-anchor rolling prosody continuation")
    a = p.parse_args()
    rc_opt = False if a.no_rolling_continuation else (True if a.rolling_continuation else None)
    r = synthesize(
        a.workspace,
        a.narration,
        a.output,
        a.series,
        a.beat,
        a.force,
        skip_text_guard=a.skip_text_guard,
        style_id=a.style_id,
        rolling_continuation=rc_opt,
    )
    print(
        json.dumps(
            {k: r[k] for k in ["backend", "duration", "generated", "reused", "audio"]},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
