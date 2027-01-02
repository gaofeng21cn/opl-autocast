#!/usr/bin/env python3
"""Build reviewed subtitles and beat-aligned production plans for the series."""
import argparse, difflib, json, os, re, tempfile
from copy import deepcopy
from pathlib import Path
import yaml
from workbench_config import load_author_profile, load_backend_profile, production_root_for, series_paths, select_audio_backend


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)

EPISODE_RE = re.compile(r"^(\d{2})_(.+)$")
LINE_END_PUNCTUATION_RE = re.compile(r"[，。；：、！？,.!?;:]+$")
LINE_START_PUNCTUATION_RE = re.compile(r"^[，。；：、！？,.!?;:]+")
ALIGNMENT_IGNORED_RE = re.compile(r"[\s，。；：、！？,.!?;:、“”‘’（）()《》<>\-]+")
MAX_LINE_CHARS, MAX_CAPTION_CHARS = 20, 30
DEFAULT_PROTECTED_TERMS: tuple[str, ...] = (
    "骨盆韧带", "耻骨联合", "盆底肌", "骨盆", "盆底", "耻骨", "松弛素", "分娩", "免疫球蛋白", "抗组胺药", "肾上腺素", "处方药", "保健品", "抗生素", "维生素",
    "甘油三酯", "胡萝卜素", "不耐受", "肝损伤", "胆固醇", "糖尿病", "高血压", "生物反馈", "电刺激", "康复科", "青霉素", "荨麻疹", "支气管", "吸入药", "吸入激素",
    "耐药菌", "骨头汤", "优甲乐", "黄疸", "风团", "湿疹", "皮肤", "点刺", "乳糖", "钙片", "鱼油", "他汀", "华法林", "结石", "铁剂", "防晒", "草酸", "补剂",
    "肌肉", "神经", "韧带", "收缩", "训练", "漏尿", "推按", "闭合", "头孢", "皮试", "抽血", "出血", "血管", "血栓", "血压", "血糖", "血脂", "心梗", "房颤", "哮喘",
    "气道", "炎症", "过敏", "休克", "门诊", "复诊", "急诊", "医院", "医生", "药师", "指南", "体检", "检查", "报告", "方案", "剂量", "副作用", "停药", "加量", "复查",
    "就医", "骨松", "骨质", "骨骼", "才是", "不是", "还是", "也是", "就是", "都是", "只是", "而是", "而且", "并且", "或者", "因为", "所以", "如果", "但是", "虽然",
    "不过", "其实", "反而", "尤其", "甚至", "同时", "以后", "之后", "之前", "时候", "不能", "不要", "可以", "应该", "必须", "容易", "需要", "建议", "记得", "牢记", "立刻", "每天", "平时",
)
PROTECTED_TERMS: set[str] = set(DEFAULT_PROTECTED_TERMS)
HANGING_LINE_END = set("的了和与或在把让是并仍需会可不更也就从向对为由及这那一才得被给别没很最")
HANGING_LINE_START = set("的了着过吗呢啊呀而且以及")
CONNECTOR_STARTS = ("但是", "但", "所以", "因此", "因为", "如果", "同时", "或者", "而是", "也不能", "并不", "并且", "需要", "不能", "不是", "还要", "也会", "也可能", "尤其", "反过来")
HANGING_LINE_STARTS = ("作为", "以及", "的获益", "的信息")

visible_length = lambda text: len(re.sub(r"\s+", "", LINE_END_PUNCTUATION_RE.sub("", text)))
strip_visual_line_punctuation = lambda text: LINE_END_PUNCTUATION_RE.sub("", text.strip())
alignment_text = lambda text: ALIGNMENT_IGNORED_RE.sub("", text).upper()


def caption_display_text(text: str) -> str:
    def sp(m):
        b, a = (text[m.start() - 1] if m.start() else ""), (text[m.end()] if m.end() < len(text) else "")
        return " " if (b and a and b.isascii() and a.isascii() and (b.isalnum() or b == ".") and a.isalnum()) else ""
    return re.sub(r"\s+", sp, text).strip()


def _jieba_word_boundaries(text: str) -> set[int] | None:
    try:
        import chinese_prosody_lexicon as _cpl
        return _cpl.word_boundary_offsets(text, list(PROTECTED_TERMS))
    except Exception: pass
    try: import jieba  # type: ignore
    except ImportError: return None
    bounds, pos = set(), 0
    for tok in jieba.cut(text, HMM=True):
        pos += len(tok)
        if 0 < pos < len(text): bounds.add(pos)
    return bounds


def splits_protected_term(text: str, pos: int) -> bool:
    if any(m.start() < pos < m.end() for m in re.finditer(r"[A-Za-z]+(?:-\d+)?|[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:-(?:\d+(?:\.\d+)?|\.\d+))?", text)):
        return True
    for term in sorted(PROTECTED_TERMS, key=len, reverse=True):
        cur = text.find(term)
        while cur >= 0:
            if cur < pos < cur + len(term): return True
            cur = text.find(term, cur + 1)
    return False


def choose_break(text: str, minimum: int, maximum: int, target: float) -> int:
    wb, upper = _jieba_word_boundaries(text), min(maximum, len(text) - minimum)
    for allow_prot in (False, True):
        cands = []
        for pos in range(minimum, upper + 1):
            if not allow_prot and splits_protected_term(text, pos): continue
            prev, foll, sc = text[pos - 1], text[pos], -abs(pos - target) * 2
            if prev in "，；：、？！": sc += 90
            elif wb is not None: sc += 35 if pos in wb else -60
            if any(text.startswith(c, pos) for c in CONNECTOR_STARTS): sc += 32
            if prev in HANGING_LINE_END and not (prev == "的" and foll.isascii() and foll.isalpha()): sc -= 75 if prev in "的得地把被让给才不" else 48
            if foll in HANGING_LINE_START or foll in "，。；：、？！": sc -= 55
            if any(text.startswith(f, pos) for f in HANGING_LINE_STARTS): sc -= 60
            cands.append((sc, pos))
        if cands: return max(cands)[1]
    raise ValueError(f"No natural subtitle boundary for: {text!r}")


def split_units(text: str, max_chars: int = MAX_CAPTION_CHARS) -> list[str]:
    units: list[str] = []
    for sent in re.findall(r"[^。！？；]+[。！？；]?", caption_display_text(text)):
        if visible_length(sent) <= max_chars: units.append(sent); continue
        cur = ""
        for piece in (p for p in re.split(r"(?<=[，；：])", sent) if p):
            if cur and visible_length(cur + piece) > max_chars: units.append(cur); cur = piece
            else: cur += piece
        if cur: units.append(cur)
    out: list[str] = []
    for rem in units:
        while visible_length(rem) > max_chars:
            at = choose_break(rem, 8, max_chars, max_chars); out.append(rem[:at]); rem = rem[at:]
        if rem: out.append(rem)
    return out


def wrap_caption(text: str, line_limit: int = MAX_LINE_CHARS) -> str:
    text = caption_display_text(text)
    if visible_length(text) <= line_limit: return strip_visual_line_punctuation(text)
    valid = [p for p in range(4, len(text) - 5) if visible_length(text[:p]) <= line_limit and visible_length(text[p:]) <= line_limit]
    if not valid: raise ValueError(f"Caption cannot fit two lines: {text!r}")
    at = choose_break(text, min(valid), max(valid), len(text) / 2)
    return f"{strip_visual_line_punctuation(text[:at])}\n{strip_visual_line_punctuation(LINE_START_PUNCTUATION_RE.sub('', text[at:].strip()))}"


def timestamp(seconds: float) -> str:
    ms = round(max(0.0, seconds) * 1000)
    h, rem = divmod(ms, 3_600_000); m, rem = divmod(rem, 60_000); s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def asr_character_times(beat_alignment: dict) -> tuple[str, list[tuple[float, float]]]:
    chars, times = [], []
    for seg in beat_alignment.get("segments", []):
        for w in seg.get("words", []):
            if not (norm := alignment_text(w.get("word", ""))): continue
            st, en = float(w["start"]), float(w["end"]); dur = max(0.001, en - st)
            for i, ch in enumerate(norm):
                chars.append(ch); times.append((st + dur * i / len(norm), st + dur * (i + 1) / len(norm)))
    return "".join(chars), times


def align_approved_characters(approved: str, beat_alignment: dict, beat_duration: float) -> tuple[list[tuple[float, float]], float]:
    target, (obs, obs_t) = alignment_text(approved), asr_character_times(beat_alignment)
    if not target or not obs or not obs_t: raise ValueError("Whisper alignment contains no usable word timestamps")
    mapped: list[tuple[float, float] | None] = [None] * len(target); matched = 0
    for ts, os_, sz in difflib.SequenceMatcher(None, target, obs, autojunk=False).get_matching_blocks():
        for off in range(sz): mapped[ts + off] = obs_t[os_ + off]; matched += 1
    anchors = [i for i, v in enumerate(mapped) if v is not None]
    if not anchors: raise ValueError("Approved narration has no acoustic anchors in Whisper output")
    for i, v in enumerate(mapped):
        if v is not None: continue
        prev, foll = max((a for a in anchors if a < i), default=None), min((a for a in anchors if a > i), default=None)
        if prev is None: r = mapped[foll][0]; st, en = r * i / max(1, foll), r * (i + 1) / max(1, foll)
        elif foll is None: l, rem = mapped[prev][1], max(1, len(target) - prev - 1); st, en = l + (beat_duration - l) * (i - prev - 1) / rem, l + (beat_duration - l) * (i - prev) / rem
        else: l, r, sp = mapped[prev][1], mapped[foll][0], foll - prev; st, en = l + (r - l) * (i - prev - 1) / sp, l + (r - l) * (i - prev) / sp
        mapped[i] = (max(0.0, st), min(beat_duration, max(st + 0.001, en)))
    return [v for v in mapped if v is not None], matched / len(target)


def source_local_alignment(alignment: dict, beat_alignment: dict) -> dict:
    coords = beat_alignment.get("timing_coordinates", alignment.get("timing_coordinates"))
    if coords == "source_local_seconds": off = 0.0
    elif coords == "timeline_global_seconds":
        if "source_to_timeline_offset_seconds" not in beat_alignment: raise ValueError("global_alignment_requires_source_to_timeline_offset_seconds")
        off = float(beat_alignment["source_to_timeline_offset_seconds"])
    else: raise ValueError("alignment_coordinates_undeclared_or_unsupported")
    local = deepcopy(beat_alignment)
    for seg in local.get("segments", []):
        for td in [seg, *seg.get("words", [])]: td["start"], td["end"] = float(td["start"]) - off, float(td["end"]) - off
    local["timing_coordinates"] = "source_local_seconds"
    return local


def build_cues(manifest: dict, alignment: dict | None = None) -> list[dict]:
    cues, align_map = [], ({b["id"]: b for b in alignment.get("beats", [])} if alignment else {})
    for beat in manifest["beats"]:
        custom = (beat.get("cues_spec") if isinstance(beat.get("cues_spec"), list) and beat.get("cues_spec") else (beat.get("cues") if isinstance(beat.get("cues"), list) and beat.get("cues") else None))
        units = [u for u in (str(i.get("text") if isinstance(i, dict) else i).strip() for i in (custom or [])) if u]
        use_custom = bool(units)
        if not use_custom: units = split_units(beat["text"])
        lens = [len(alignment_text(u)) for u in units]
        if any(n == 0 for n in lens): raise ValueError(f"Empty subtitle unit in {beat['id']}")
        b0, dur, char_t, ratio, note = float(beat["start"]), float(beat["end"]) - float(beat["start"]), None, None, None
        matches_spoken = (not use_custom) or (alignment_text("".join(units)) == alignment_text(beat["text"]))
        if matches_spoken and beat["id"] in align_map:
            try:
                loc = source_local_alignment(alignment, align_map[beat["id"]])
                if beat.get("source_sha256") and loc.get("source_sha256") and beat["source_sha256"] != loc["source_sha256"]: raise ValueError("alignment_source_sha256_mismatch")
                trim = float(beat.get("trimmed_head_seconds", 0.0))
                for seg in loc.get("segments", []):
                    for td in [seg, *seg.get("words", [])]: td["start"] = max(0.0, float(td["start"]) - trim); td["end"] = max(td["start"], float(td["end"]) - trim)
                char_t, ratio = align_approved_characters(beat["text"], loc, dur)
            except (ValueError, KeyError, TypeError) as err: note = str(err)
        elif use_custom and not matches_spoken: note = "cues_spec_editorial_ratio"
        cur, tot = 0, sum(lens)
        for u, n in zip(units, lens):
            st, en = (b0 + char_t[cur][0], b0 + char_t[cur + n - 1][1]) if char_t else (b0 + dur * cur / tot, b0 + dur * (cur + n) / tot)
            cues.append({"start": round(st, 6), "end": round(en, 6), "text": wrap_caption(u), "beat_id": beat["id"], "timing_source": "whisper_word_alignment" if char_t else ("cues_spec_ratio" if use_custom and not matches_spoken else "character_ratio_fallback"), "alignment_match_ratio": round(ratio, 4) if ratio is not None else None, "timing_note": note})
            cur += n
    return cues


def write_srt(cues: list[dict], target: Path) -> None:
    _atomic_write_text(target, "\n".join(f"{i}\n{timestamp(c['start'])} --> {timestamp(c['end'])}\n{c['text']}\n" for i, c in enumerate(cues, 1)))


def validate_cues(cues: list[dict], duration: float) -> None:
    if not cues: raise ValueError("No subtitle cues generated")
    prev = 0.0
    for c in cues:
        if c["start"] < prev - 0.002: raise ValueError(f"Subtitle overlap at {c['start']:.3f}s")
        if c["end"] <= c["start"]: raise ValueError(f"Invalid subtitle range: {c}")
        lines = c["text"].splitlines()
        if len(lines) > 2 or any(visible_length(ln) > MAX_LINE_CHARS for ln in lines): raise ValueError(f"Subtitle layout exceeds limits: {c['text']!r}")
        if any(LINE_END_PUNCTUATION_RE.search(ln) for ln in lines): raise ValueError(f"Visual line has trailing punctuation: {c['text']!r}")
        prev = c["end"]
    if prev > duration + 0.002: raise ValueError(f"Subtitles end at {prev:.3f}s, after audio ends at {duration:.3f}s")


def build_plan(episode_id: str, manifest: dict, cues: list[dict], alignment_used: bool, author: dict, video_backend: str, audio_backend: str, javascript_primary: bool | None = None) -> dict:
    javascript_primary = (video_backend == "js_animation_local") if javascript_primary is None else javascript_primary
    beats = manifest["beats"]
    timeline = [{"segment_id": b["id"], "start": round(float(b["start"]), 6), "end": round(ve := (float(beats[i + 1]["start"]) if i + 1 < len(beats) else float(manifest["duration"])), 6), "source": f"unassigned_{b['id'].lower()}.mp4", "source_start": 0.0, "source_end": round(ve - float(b["start"]), 6), "purpose": b["title"], "shot_type": "director_to_assign", "topic_relation": b["title"], "planning_status": "requires_capability_first_director_cut"} for i, b in enumerate(beats)]
    if not (audio_source := manifest.get("audio_source")):
        if author.get("voice", {}).get("mode") == "edge" or audio_backend == "edge_tts_local":
            raise ValueError("Edge 时间轴需显式提供 manifest.audio_source 或 --audio-source，不能猜测其他后端的文件名")
        audio_source = "audio/local_voice/narration-normalized.wav"
    vf = author["visual_format"]; sid = vf.get("style_id") or "papercut_theatre"; rid = vf.get("renderer") or ("canvas2d" if javascript_primary else "backend_default")
    pref = vf.get("style_profile_ref", "runtime/engines/papercut_theatre/engine.manifest.json")
    plan = {
        "schema": "video_production_plan/v2", "episode_id": episode_id,
        "delivery": {"visual_requirement": vf["requirement"], "visual_style": vf["style"], "visual_style_id": sid, "renderer": rid, "style_profile_ref": pref, "animation_mode": vf["animation_mode"], "author_profile": author["profile_id"], "primary_video_backend": video_backend, "content_accuracy_owner": "reviewed_narration_and_subtitles", "generated_visual_contract": "relevant_noncontradictory_watchable", "visual_manifest": "visual_delivery_manifest.json", "static_animatic_allowed_as_final": False, "minimum_generative_duration_ratio": vf.get("minimum_generative_duration_ratio", 0.5), "maximum_static_duration_ratio": vf.get("maximum_static_duration_ratio", 0.25)},
        "director_contract": {"default_shot_seconds": vf.get("default_shot_seconds", [5, 10]), "simple_single_action_max_seconds": vf.get("simple_single_action_max_seconds", 14), "generative_video_roles": ["presenter", "patient_moment", "caregiver_action", "care_path"], "reviewed_insert_role": "reviewed_visual_insert", "literal_narration_rendering_required": False, "precise_anatomy_required_from_generator": False, "generated_text_allowed": False},
        "format": {"width": vf.get("width", 1280 if javascript_primary else 608), "height": vf.get("height", 720 if javascript_primary else 352), "fps": vf.get("fps", 24), "orientation": "landscape"},
        "audio": {"backend": audio_backend, "source": audio_source, "duration_seconds": round(float(manifest["duration"]), 6), "master_timeline": True},
        "subtitles": {"source": "audio/local_voice/narration.srt", "cue_count": len(cues), "max_lines": 2, "max_characters_per_line": MAX_LINE_CHARS, "visible_line_end_punctuation": "removed", "timing": "whisper_word_alignment" if alignment_used else "character_ratio_fallback", "layout_owner": "narration.srt"},
        "visual_timeline": timeline,
    }
    if javascript_primary:
        plan["delivery"]["minimum_generative_duration_ratio"] = 0.0; plan["director_contract"].pop("generative_video_roles", None)
        plan["animation"] = {"renderer": "javascript", "renderer_id": rid, "style_id": sid, "style_profile_ref": pref, "project_root": "animation", "entry": "index.html", "asset_manifest": "animation/asset_manifest.json", "seek_api": "window.__seek"}
    return plan


def main() -> None:
    p = argparse.ArgumentParser()
    for fl, kw in (("--production-root", {"type": Path}), ("--episode", {"action": "append"}), ("--series", {}), ("--subtitle-terms", {"type": Path}), ("--author-profile", {"type": Path}), ("--video-backend", {}), ("--audio-backend", {}), ("--audio-source", {}), ("--style-id", {}), ("--renderer", {}), ("--style-profile-ref", {})):
        p.add_argument(fl, **kw)
    args = p.parse_args(); args.production_root = production_root_for(args.series, args.production_root)
    tp = args.subtitle_terms or ((c if (c := series_paths(args.series)["content_root"] / "subtitle_terms.yaml").is_file() else None) if args.series else None)
    if tp:
        terms = yaml.safe_load(tp.read_text(encoding="utf-8"))["protected_terms"]
        if not (isinstance(terms, list) and all(isinstance(t, str) for t in terms)): raise ValueError("protected_terms must be a list of strings")
        PROTECTED_TERMS.update(terms)
    _, author = load_author_profile(profile_path=args.author_profile, series_id=args.series)
    if args.style_id or args.renderer or args.style_profile_ref:
        author = {**author, "visual_format": {**author["visual_format"], **{k: v for k, v in (("style_id", args.style_id), ("renderer", args.renderer), ("style_profile_ref", args.style_profile_ref)) if v}}}
    _, backends = load_backend_profile()
    vb = args.video_backend or backends.get("policy", {}).get("default_video")
    if vb not in backends.get("video", {}): raise SystemExit(f"Unknown video backend: {vb!r}")
    ab = select_audio_backend(author, backends, args.audio_backend)
    if ab not in backends.get("audio", {}): raise SystemExit(f"Unknown default audio backend: {ab!r}")
    selected, results = set(args.episode or []), []
    for ep_dir in sorted(args.production_root.iterdir()):
        if not EPISODE_RE.match(ep_dir.name) or (selected and ep_dir.name not in selected): continue
        if not (mp := ep_dir / "audio/local_voice/narration_beats.json").is_file(): continue
        manifest = json.loads(mp.read_text(encoding="utf-8"))
        if args.audio_source: manifest["audio_source"] = args.audio_source
        ap = ep_dir / "audio/local_voice/whisper-alignment.json"
        alignment = json.loads(ap.read_text(encoding="utf-8")) if ap.is_file() else None
        cues = build_cues(manifest, alignment); validate_cues(cues, float(manifest["duration"]))
        write_srt(cues, ep_dir / "audio/local_voice/narration.srt")
        _atomic_write_text(ep_dir / "production_plan.yaml", yaml.safe_dump(build_plan(ep_dir.name, manifest, cues, alignment is not None, author, vb, ab, backends["video"][vb].get("kind") == "javascript_animation"), allow_unicode=True, sort_keys=False))
        results.append({"episode": ep_dir.name, "duration": manifest["duration"], "cues": len(cues), "timing": "whisper_word_alignment" if alignment else "character_ratio_fallback"})
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
