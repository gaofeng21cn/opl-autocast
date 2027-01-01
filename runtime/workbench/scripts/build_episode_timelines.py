#!/usr/bin/env python3
"""Build reviewed subtitles and beat-aligned production plans for the series."""

import argparse
from copy import deepcopy
import difflib
import json
import re
from pathlib import Path

import yaml

from workbench_config import load_author_profile, load_backend_profile, production_root_for, series_paths, select_audio_backend


EPISODE_RE = re.compile(r"^(\d{2})_(.+)$")
LINE_END_PUNCTUATION_RE = re.compile(r"[，。；：、！？,.!?;:]+$")
LINE_START_PUNCTUATION_RE = re.compile(r"^[，。；：、！？,.!?;:]+")
ALIGNMENT_IGNORED_RE = re.compile(r"[\s，。；：、！？,.!?;:、“”‘’（）()《》<>\-�]+")
MAX_LINE_CHARS = 20
MAX_CAPTION_CHARS = 30
DEFAULT_PROTECTED_TERMS: tuple[str, ...] = (
    "骨盆韧带", "耻骨联合", "盆底肌", "骨盆", "盆底", "耻骨", "松弛素", "分娩",
    "免疫球蛋白", "抗组胺药", "肾上腺素", "处方药", "保健品", "抗生素", "维生素",
    "甘油三酯", "胡萝卜素", "不耐受", "肝损伤", "胆固醇", "糖尿病", "高血压",
    "生物反馈", "电刺激", "康复科", "青霉素", "荨麻疹", "支气管", "吸入药", "吸入激素",
    "耐药菌", "骨头汤", "优甲乐", "黄疸", "风团", "湿疹", "皮肤", "点刺", "乳糖",
    "钙片", "鱼油", "他汀", "华法林", "结石", "铁剂", "防晒", "草酸", "补剂",
    "肌肉", "神经", "韧带", "收缩", "训练", "漏尿", "推按", "闭合", "头孢", "皮试",
    "抽血", "出血", "血管", "血栓", "血压", "血糖", "血脂", "心梗", "房颤", "哮喘",
    "气道", "炎症", "过敏", "休克", "门诊", "复诊", "急诊", "医院", "医生", "药师",
    "指南", "体检", "检查", "报告", "方案", "剂量", "副作用", "停药", "加量", "复查",
    "就医", "骨松", "骨质", "骨骼", "才是", "不是", "还是", "也是", "就是", "都是",
    "只是", "而是", "而且", "并且", "或者", "因为", "所以", "如果", "但是", "虽然",
    "不过", "其实", "反而", "尤其", "甚至", "同时", "以后", "之后", "之前", "时候",
    "不能", "不要", "可以", "应该", "必须", "容易", "需要", "建议", "记得", "牢记",
    "立刻", "每天", "平时",
)
PROTECTED_TERMS: set[str] = set(DEFAULT_PROTECTED_TERMS)
HANGING_LINE_END = set("的了和与或在把让是并仍需会可不更也就从向对为由及这那一才得被给别没很最")
HANGING_LINE_START = set("的了着过吗呢啊呀而且以及")
CONNECTOR_STARTS = (
    "但是", "但", "所以", "因此", "因为", "如果", "同时", "或者", "而是", "也不能",
    "并不", "并且", "需要", "不能", "不是", "还要", "也会", "也可能", "尤其", "反过来",
)
HANGING_LINE_STARTS = ("作为", "以及", "的获益", "的信息")


def visible_length(text: str) -> int:
    return len(re.sub(r"\s+", "", LINE_END_PUNCTUATION_RE.sub("", text)))


def strip_visual_line_punctuation(text: str) -> str:
    """A visual line break already carries the pause, so line-end marks are redundant."""
    return LINE_END_PUNCTUATION_RE.sub("", text.strip())


def alignment_text(text: str) -> str:
    return ALIGNMENT_IGNORED_RE.sub("", text).upper()


def caption_display_text(text: str) -> str:
    """Compact display whitespace while preserving English/numeric word spaces."""
    def space(match):
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        return " " if (before and after and before.isascii() and after.isascii()
                        and (before.isalnum() or before == ".") and after.isalnum()) else ""
    return re.sub(r"\s+", space, text).strip()


def _jieba_word_boundaries(text: str) -> set[int] | None:
    try:
        import chinese_prosody_lexicon as _cpl

        return _cpl.word_boundary_offsets(text, list(PROTECTED_TERMS))
    except Exception:
        pass
    try:
        import jieba  # type: ignore
    except ImportError:
        return None
    bounds: set[int] = set()
    pos = 0
    for token in jieba.cut(text, HMM=True):
        pos += len(token)
        if 0 < pos < len(text):
            bounds.add(pos)
    return bounds


def splits_protected_term(text: str, position: int) -> bool:
    for match in re.finditer(r"[A-Za-z]+(?:-\d+)?|[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:-(?:\d+(?:\.\d+)?|\.\d+))?", text):
        if match.start() < position < match.end():
            return True
    for term in sorted(PROTECTED_TERMS, key=len, reverse=True):
        cursor = text.find(term)
        while cursor >= 0:
            if cursor < position < cursor + len(term):
                return True
            cursor = text.find(term, cursor + 1)
    return False


def choose_break(text: str, minimum: int, maximum: int, target: float) -> int:
    candidates = []
    upper = min(maximum, len(text) - minimum)
    word_bounds = _jieba_word_boundaries(text)
    for allow_protected in (False, True):
        candidates = []
        for position in range(minimum, upper + 1):
            if not allow_protected and splits_protected_term(text, position):
                continue
            previous = text[position - 1]
            following = text[position]
            score = -abs(position - target) * 2
            if previous in "，；：、？！":
                score += 90
            elif word_bounds is not None:
                if position in word_bounds:
                    score += 35
                else:
                    score -= 60
            if any(text.startswith(connector, position) for connector in CONNECTOR_STARTS):
                score += 32
            if previous in HANGING_LINE_END and not (previous == "的" and following.isascii() and following.isalpha()):
                score -= 75 if previous in "的得地把被让给才不" else 48
            if following in HANGING_LINE_START or following in "，。；：、？！":
                score -= 55
            if any(text.startswith(fragment, position) for fragment in HANGING_LINE_STARTS):
                score -= 60
            candidates.append((score, position))
        if candidates:
            break
    if not candidates:
        raise ValueError(f"No natural subtitle boundary for: {text!r}")
    return max(candidates)[1]


def split_units(text: str, max_chars: int = MAX_CAPTION_CHARS) -> list[str]:
    text = caption_display_text(text)
    sentences = re.findall(r"[^。！？；]+[。！？；]?", text)
    units: list[str] = []
    for sentence in sentences:
        if visible_length(sentence) <= max_chars:
            units.append(sentence)
            continue
        pieces = [piece for piece in re.split(r"(?<=[，；：])", sentence) if piece]
        current = ""
        for piece in pieces:
            if current and visible_length(current + piece) > max_chars:
                units.append(current)
                current = piece
            else:
                current += piece
        if current:
            units.append(current)

    normalized: list[str] = []
    for unit in units:
        remaining = unit
        while visible_length(remaining) > max_chars:
            split_at = choose_break(remaining, 8, max_chars, max_chars)
            normalized.append(remaining[:split_at])
            remaining = remaining[split_at:]
        if remaining:
            normalized.append(remaining)
    return normalized


def wrap_caption(text: str, line_limit: int = MAX_LINE_CHARS) -> str:
    text = caption_display_text(text)
    if visible_length(text) <= line_limit:
        return strip_visual_line_punctuation(text)

    midpoint = len(text) / 2
    valid = [
        position for position in range(4, len(text) - 5)
        if visible_length(text[:position]) <= line_limit
        and visible_length(text[position:]) <= line_limit
    ]
    if not valid:
        raise ValueError(f"Caption cannot fit two lines: {text!r}")
    split_at = choose_break(text, min(valid), max(valid), midpoint)
    first = strip_visual_line_punctuation(text[:split_at])
    second = LINE_START_PUNCTUATION_RE.sub("", text[split_at:].strip())
    second = strip_visual_line_punctuation(second)
    return f"{first}\n{second}"


def timestamp(seconds: float) -> str:
    milliseconds = round(max(0.0, seconds) * 1000)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{milliseconds:03d}"


def asr_character_times(beat_alignment: dict) -> tuple[str, list[tuple[float, float]]]:
    characters = []
    times = []
    for segment in beat_alignment.get("segments", []):
        for word in segment.get("words", []):
            normalized = alignment_text(word.get("word", ""))
            if not normalized:
                continue
            start = float(word["start"])
            end = float(word["end"])
            duration = max(0.001, end - start)
            for index, character in enumerate(normalized):
                characters.append(character)
                times.append(
                    (
                        start + duration * index / len(normalized),
                        start + duration * (index + 1) / len(normalized),
                    )
                )
    return "".join(characters), times


def align_approved_characters(approved: str, beat_alignment: dict, beat_duration: float) -> tuple[list[tuple[float, float]], float]:
    target = alignment_text(approved)
    observed, observed_times = asr_character_times(beat_alignment)
    if not target or not observed or not observed_times:
        raise ValueError("Whisper alignment contains no usable word timestamps")

    matcher = difflib.SequenceMatcher(None, target, observed, autojunk=False)
    mapped: list[tuple[float, float] | None] = [None] * len(target)
    matched = 0
    for target_start, observed_start, size in matcher.get_matching_blocks():
        for offset in range(size):
            mapped[target_start + offset] = observed_times[observed_start + offset]
            matched += 1

    anchors = [index for index, value in enumerate(mapped) if value is not None]
    if not anchors:
        raise ValueError("Approved narration has no acoustic anchors in Whisper output")
    for index, value in enumerate(mapped):
        if value is not None:
            continue
        previous = max((anchor for anchor in anchors if anchor < index), default=None)
        following = min((anchor for anchor in anchors if anchor > index), default=None)
        if previous is None:
            right = mapped[following][0]
            start = right * index / max(1, following)
            end = right * (index + 1) / max(1, following)
        elif following is None:
            left = mapped[previous][1]
            remaining = len(target) - previous - 1
            start = left + (beat_duration - left) * (index - previous - 1) / max(1, remaining)
            end = left + (beat_duration - left) * (index - previous) / max(1, remaining)
        else:
            left = mapped[previous][1]
            right = mapped[following][0]
            span = following - previous
            start = left + (right - left) * (index - previous - 1) / span
            end = left + (right - left) * (index - previous) / span
        mapped[index] = (max(0.0, start), min(beat_duration, max(start + 0.001, end)))
    return [value for value in mapped if value is not None], matched / len(target)


def source_local_alignment(alignment: dict, beat_alignment: dict) -> dict:
    """Use declared coordinates only; never infer a legacy origin from values."""
    coordinates = beat_alignment.get("timing_coordinates", alignment.get("timing_coordinates"))
    if coordinates == "source_local_seconds":
        offset = 0.0
    elif coordinates == "timeline_global_seconds":
        if "source_to_timeline_offset_seconds" not in beat_alignment:
            raise ValueError("global_alignment_requires_source_to_timeline_offset_seconds")
        offset = float(beat_alignment["source_to_timeline_offset_seconds"])
    else:
        raise ValueError("alignment_coordinates_undeclared_or_unsupported")
    local = deepcopy(beat_alignment)
    for segment in local.get("segments", []):
        for timed in [segment, *segment.get("words", [])]:
            timed["start"] = float(timed["start"]) - offset
            timed["end"] = float(timed["end"]) - offset
    local["timing_coordinates"] = "source_local_seconds"
    return local


def build_cues(manifest: dict, alignment: dict | None = None) -> list[dict]:
    cues = []
    alignment_beats = {beat["id"]: beat for beat in alignment.get("beats", [])} if alignment else {}
    for beat in manifest["beats"]:
        custom_raw = (
            beat.get("cues_spec")
            if isinstance(beat.get("cues_spec"), list) and beat.get("cues_spec")
            else (beat.get("cues") if isinstance(beat.get("cues"), list) and beat.get("cues") else None)
        )
        using_custom_cues = False
        if custom_raw:
            extracted_units = [
                str(item.get("text") if isinstance(item, dict) else item).strip()
                for item in custom_raw
            ]
            units = [u for u in extracted_units if u]
            using_custom_cues = bool(units)
        if not using_custom_cues:
            units = split_units(beat["text"])
        unit_lengths = [len(alignment_text(unit)) for unit in units]
        if any(length == 0 for length in unit_lengths):
            raise ValueError(f"Empty subtitle unit in {beat['id']}")
        beat_start = float(beat["start"])
        beat_duration = float(beat["end"]) - beat_start
        char_times = None
        match_ratio = None
        timing_note = None
        cues_match_spoken = (not using_custom_cues) or (
            alignment_text("".join(units)) == alignment_text(beat["text"])
        )
        if cues_match_spoken and beat["id"] in alignment_beats:
            try:
                local_alignment = source_local_alignment(alignment, alignment_beats[beat["id"]])
                if (beat.get("source_sha256") and local_alignment.get("source_sha256")
                        and beat["source_sha256"] != local_alignment["source_sha256"]):
                    raise ValueError("alignment_source_sha256_mismatch")
                trim = float(beat.get("trimmed_head_seconds", 0.0))
                for segment in local_alignment.get("segments", []):
                    for timed in [segment, *segment.get("words", [])]:
                        timed["start"] = max(0.0, float(timed["start"]) - trim)
                        timed["end"] = max(timed["start"], float(timed["end"]) - trim)
                char_times, match_ratio = align_approved_characters(
                    beat["text"], local_alignment, beat_duration
                )
            except (ValueError, KeyError, TypeError) as error:
                # Keep the complete editorial proposal available when timing
                # evidence is incomplete; do not guess an origin or ASR words.
                timing_note = str(error)
        elif using_custom_cues and not cues_match_spoken:
            timing_note = "cues_spec_editorial_ratio"
        cursor_chars = 0
        for unit, unit_length in zip(units, unit_lengths):
            if char_times:
                start = beat_start + char_times[cursor_chars][0]
                end = beat_start + char_times[cursor_chars + unit_length - 1][1]
            else:
                start = beat_start + beat_duration * cursor_chars / sum(unit_lengths)
                end = beat_start + beat_duration * (cursor_chars + unit_length) / sum(unit_lengths)
            cues.append(
                {
                    "start": round(start, 6),
                    "end": round(end, 6),
                    "text": wrap_caption(unit),
                    "beat_id": beat["id"],
                    "timing_source": (
                        "whisper_word_alignment"
                        if char_times
                        else ("cues_spec_ratio" if using_custom_cues and not cues_match_spoken else "character_ratio_fallback")
                    ),
                    "alignment_match_ratio": round(match_ratio, 4) if match_ratio is not None else None,
                    "timing_note": timing_note,
                }
            )
            cursor_chars += unit_length
    return cues


def write_srt(cues: list[dict], target: Path) -> None:
    lines = []
    for index, cue in enumerate(cues, 1):
        lines.extend(
            [
                str(index),
                f"{timestamp(cue['start'])} --> {timestamp(cue['end'])}",
                cue["text"],
                "",
            ]
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")


def validate_cues(cues: list[dict], duration: float) -> None:
    if not cues:
        raise ValueError("No subtitle cues generated")
    previous_end = 0.0
    for cue in cues:
        if cue["start"] < previous_end - 0.002:
            raise ValueError(f"Subtitle overlap at {cue['start']:.3f}s")
        if cue["end"] <= cue["start"]:
            raise ValueError(f"Invalid subtitle range: {cue}")
        lines = cue["text"].splitlines()
        if len(lines) > 2 or any(visible_length(line) > MAX_LINE_CHARS for line in lines):
            raise ValueError(f"Subtitle layout exceeds limits: {cue['text']!r}")
        if any(LINE_END_PUNCTUATION_RE.search(line) for line in lines):
            raise ValueError(f"Visual line has trailing punctuation: {cue['text']!r}")
        previous_end = cue["end"]
    if previous_end > duration + 0.002:
        raise ValueError(f"Subtitles end at {previous_end:.3f}s, after audio ends at {duration:.3f}s")


def build_plan(
    episode_id: str,
    manifest: dict,
    cues: list[dict],
    alignment_used: bool,
    author: dict,
    video_backend: str,
    audio_backend: str,
    javascript_primary: bool | None = None,
) -> dict:
    if javascript_primary is None:
        javascript_primary = video_backend == "js_animation_local"
    timeline = []
    beats = manifest["beats"]
    for index, beat in enumerate(beats):
        visual_end = float(beats[index + 1]["start"]) if index + 1 < len(beats) else float(manifest["duration"])
        timeline.append(
            {
                "segment_id": beat["id"],
                "start": round(float(beat["start"]), 6),
                "end": round(visual_end, 6),
                "source": f"unassigned_{beat['id'].lower()}.mp4",
                "source_start": 0.0,
                "source_end": round(visual_end - float(beat["start"]), 6),
                "purpose": beat["title"],
                "shot_type": "director_to_assign",
                "topic_relation": beat["title"],
                "planning_status": "requires_capability_first_director_cut",
            }
        )
    audio_source = manifest.get("audio_source")
    if not audio_source:
        if author.get("voice", {}).get("mode") == "edge" or audio_backend == "edge_tts_local":
            raise ValueError("Edge 时间轴需显式提供 manifest.audio_source 或 --audio-source，不能猜测其他后端的文件名")
        audio_source = "audio/local_voice/narration-normalized.wav"
    visual_format = author["visual_format"]
    style_id = visual_format.get("style_id") or "papercut_theatre"
    renderer_id = visual_format.get("renderer") or ("canvas2d" if javascript_primary else "backend_default")
    style_profile_ref = visual_format.get(
        "style_profile_ref", "runtime/engines/papercut_theatre/engine.manifest.json"
    )
    plan = {
        "schema": "video_production_plan/v2",
        "episode_id": episode_id,
        "delivery": {
            "visual_requirement": visual_format["requirement"],
            "visual_style": visual_format["style"],
            "visual_style_id": style_id,
            "renderer": renderer_id,
            "style_profile_ref": style_profile_ref,
            "animation_mode": visual_format["animation_mode"],
            "author_profile": author["profile_id"],
            "primary_video_backend": video_backend,
            "content_accuracy_owner": "reviewed_narration_and_subtitles",
            "generated_visual_contract": "relevant_noncontradictory_watchable",
            "visual_manifest": "visual_delivery_manifest.json",
            "static_animatic_allowed_as_final": False,
            "minimum_generative_duration_ratio": visual_format.get(
                "minimum_generative_duration_ratio", 0.5
            ),
            "maximum_static_duration_ratio": visual_format.get(
                "maximum_static_duration_ratio", 0.25
            ),
        },
        "director_contract": {
            "default_shot_seconds": visual_format.get("default_shot_seconds", [5, 10]),
            "simple_single_action_max_seconds": visual_format.get("simple_single_action_max_seconds", 14),
            "generative_video_roles": ["presenter", "patient_moment", "caregiver_action", "care_path"],
            "reviewed_insert_role": "reviewed_visual_insert",
            "literal_narration_rendering_required": False,
            "precise_anatomy_required_from_generator": False,
            "generated_text_allowed": False,
        },
        "format": {"width": visual_format.get("width", 1280 if javascript_primary else 608), "height": visual_format.get("height", 720 if javascript_primary else 352), "fps": visual_format.get("fps", 24), "orientation": "landscape"},
        "audio": {
            "backend": audio_backend,
            "source": audio_source,
            "duration_seconds": round(float(manifest["duration"]), 6),
            "master_timeline": True,
        },
        "subtitles": {
            "source": "audio/local_voice/narration.srt",
            "cue_count": len(cues),
            "max_lines": 2,
            "max_characters_per_line": MAX_LINE_CHARS,
            "visible_line_end_punctuation": "removed",
            "timing": "whisper_word_alignment" if alignment_used else "character_ratio_fallback",
            "layout_owner": "narration.srt",
        },
        "visual_timeline": timeline,
    }

    if javascript_primary:
        plan["delivery"]["minimum_generative_duration_ratio"] = 0.0
        plan["director_contract"].pop("generative_video_roles", None)
        plan["animation"] = {"renderer": "javascript", "renderer_id": renderer_id,
                             "style_id": style_id, "style_profile_ref": style_profile_ref,
                             "project_root": "animation",
                             "entry": "index.html", "asset_manifest": "animation/asset_manifest.json",
                             "seek_api": "window.__seek"}
    return plan


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--production-root", type=Path)
    parser.add_argument("--episode", action="append", help="Episode directory name; repeat to select multiple")
    parser.add_argument("--series")
    parser.add_argument("--subtitle-terms", type=Path)
    parser.add_argument("--author-profile", type=Path)
    parser.add_argument("--video-backend")
    parser.add_argument("--audio-backend")
    parser.add_argument("--audio-source", help="实际音频路径，相对单集目录；批量时各集采用相同相对路径")
    parser.add_argument("--style-id", help="可选动画风格 ID；缺省读取作者档案")
    parser.add_argument("--renderer", help="可选渲染器 ID；缺省读取作者档案或 papercut_theatre 默认值")
    parser.add_argument("--style-profile-ref", help="可选风格注册表引用")
    args = parser.parse_args()
    args.production_root = production_root_for(args.series, args.production_root)
    terms_path = args.subtitle_terms
    if terms_path is None and args.series:
        candidate = series_paths(args.series)["content_root"] / "subtitle_terms.yaml"
        terms_path = candidate if candidate.is_file() else None
    if terms_path:
        terms = yaml.safe_load(terms_path.read_text(encoding="utf-8"))["protected_terms"]
        if not isinstance(terms, list) or not all(isinstance(term, str) for term in terms):
            raise ValueError("protected_terms must be a list of strings")
        PROTECTED_TERMS.update(terms)

    _, author = load_author_profile(profile_path=args.author_profile, series_id=args.series)
    if args.style_id or args.renderer or args.style_profile_ref:
        author = dict(author)
        author["visual_format"] = dict(author["visual_format"])
        if args.style_id:
            author["visual_format"]["style_id"] = args.style_id
        if args.renderer:
            author["visual_format"]["renderer"] = args.renderer
        if args.style_profile_ref:
            author["visual_format"]["style_profile_ref"] = args.style_profile_ref
    _, backends = load_backend_profile()
    video_backend = args.video_backend or backends.get("policy", {}).get("default_video")
    if video_backend not in backends.get("video", {}):
        raise SystemExit(f"Unknown video backend: {video_backend!r}")
    audio_backend = select_audio_backend(author, backends, args.audio_backend)
    if audio_backend not in backends.get("audio", {}):
        raise SystemExit(f"Unknown default audio backend: {audio_backend!r}")

    selected = set(args.episode or [])
    results = []
    for episode_dir in sorted(args.production_root.iterdir()):
        if not EPISODE_RE.match(episode_dir.name) or (selected and episode_dir.name not in selected):
            continue
        manifest_path = episode_dir / "audio/local_voice/narration_beats.json"
        if not manifest_path.is_file():
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if args.audio_source:
            manifest["audio_source"] = args.audio_source
        alignment_path = episode_dir / "audio/local_voice/whisper-alignment.json"
        alignment = json.loads(alignment_path.read_text(encoding="utf-8")) if alignment_path.is_file() else None
        cues = build_cues(manifest, alignment)
        validate_cues(cues, float(manifest["duration"]))
        srt_path = episode_dir / "audio/local_voice/narration.srt"
        write_srt(cues, srt_path)
        plan = build_plan(
            episode_dir.name,
            manifest,
            cues,
            alignment is not None,
            author,
            video_backend,
            audio_backend,
            backends["video"][video_backend].get("kind") == "javascript_animation",
        )
        (episode_dir / "production_plan.yaml").write_text(
            yaml.safe_dump(plan, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        results.append(
            {
                "episode": episode_dir.name,
                "duration": manifest["duration"],
                "cues": len(cues),
                "timing": "whisper_word_alignment" if alignment else "character_ratio_fallback",
            }
        )
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
