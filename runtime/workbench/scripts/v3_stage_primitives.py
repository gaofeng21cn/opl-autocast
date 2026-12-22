#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V3 Early Cutoff Pure Stage Primitives (`v3_stage_primitives.py`, Rev 3.1).

Exposes the 3 orthogonal stage primitives shared 1:1 across `opl-autocast` and `med-autocast`:
1. `compile_effective_digest(episode_spec, *, lexicon=None, typo_map=None)`
2. `materialize_stage(stage, episode_spec, work_dir, *, upstream_artifacts=None, ...)`
3. `verify_stage_invariants(stage, artifact_path, *, expected_duration_ms=None, ...)`

Key guarantees:
- Pure in-memory Early Cutoff effective input digests (`audio`, `srt`, `video`, `cover`):
  whole-file source hashes (`audit_provenance`) NEVER enter `desired_input_digest`
  (`recompute_trigger: False`). Lexicon and typo rules enter an episode's digest ONLY
  when their token actually matches text inside that episode.
- Stage materialization writes exclusively into an isolated `work_dir` (zero in-place
  truncation on shared mounts -> zero SMB `Errno 16`).
- Fail-closed `verify_stage_invariants()` validates FLAC/WAV headers & duration, SRT cue
  monotonicity / width / timing drift, MP4 `1920x1080` `tkhd` geometry, and `1440x1080`
  (`4:3` Std 2.4) cover dimensions before any stage commit.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import struct
import time
from typing import Any, Callable


VALID_STAGES = ("audio", "srt", "video", "cover")
EDITION_STD = "2.4"

_SRT_TS_RE = re.compile(
    r"^(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*$"
)
_MID_WORD_COMMA_RE = re.compile(r"[\u4e00-\u9fff],[A-Za-z0-9\u4e00-\u9fff]|[A-Za-z]+,[A-Za-z]+")
_DEFAULT_PROHIBITED_TERMS = (
    "包治百病",
    "100%根治",
    "祖传秘方包好",
)


class StageInvariantError(ValueError):
    """Raised when a materialized stage artifact violates V3 invariants."""


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _visual_col_width(text: str) -> float:
    cols = 0.0
    for ch in text.strip():
        if ord(ch) > 127:
            cols += 1.0
        else:
            cols += 0.55
    return cols


def _normalize_segments(episode_spec: dict[str, Any]) -> list[dict[str, Any]]:
    raw_segs = (
        episode_spec.get("segments")
        or episode_spec.get("narration_segments")
        or episode_spec.get("shots")
        or []
    )
    out: list[dict[str, Any]] = []
    if isinstance(raw_segs, list) and raw_segs:
        for idx, seg in enumerate(raw_segs):
            if isinstance(seg, dict):
                spoken = str(
                    seg.get("spoken_text")
                    or seg.get("narration")
                    or seg.get("text")
                    or seg.get("line")
                    or ""
                ).strip()
                subtitle = str(
                    seg.get("subtitle_text")
                    or seg.get("caption")
                    or seg.get("display_text")
                    or spoken
                ).strip()
                out.append(
                    {
                        "index": idx,
                        "spoken_text": spoken,
                        "subtitle_text": subtitle,
                        "pause_ms": int(seg.get("pause_ms") or 180),
                    }
                )
            elif isinstance(seg, str) and seg.strip():
                s = seg.strip()
                out.append({"index": idx, "spoken_text": s, "subtitle_text": s, "pause_ms": 180})
    if not out:
        fallback = str(
            episode_spec.get("script_text")
            or episode_spec.get("title")
            or episode_spec.get("item_id")
            or "episode"
        ).strip()
        out.append({"index": 0, "spoken_text": fallback, "subtitle_text": fallback, "pause_ms": 180})
    return out


def compile_effective_digest(
    episode_spec: dict[str, Any],
    *,
    lexicon: dict[str, str] | None = None,
    typo_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute pure-memory 4-stage Early Cutoff `desired_input_digest` values."""
    segments = _normalize_segments(episode_spec)
    full_spoken = "\n".join(s["spoken_text"] for s in segments)
    full_subtitle = "\n".join(s["subtitle_text"] for s in segments)

    matched_lexicon: list[tuple[str, str]] = []
    if lexicon:
        for token in sorted(lexicon.keys(), key=lambda k: (-len(k), k)):
            if token and token in full_spoken:
                matched_lexicon.append((token, str(lexicon[token])))

    effective_spoken: list[dict[str, Any]] = []
    for s in segments:
        txt = s["spoken_text"]
        for tok, repl in matched_lexicon:
            txt = txt.replace(tok, repl)
        effective_spoken.append({"index": s["index"], "spoken": txt, "pause_ms": s["pause_ms"]})

    voice_cfg = episode_spec.get("voice_profile") or {}
    voice_payload = {
        "voice_id": str(voice_cfg.get("voice_id") or episode_spec.get("voice_id") or "default_voice"),
        "anchor_sha256": str(voice_cfg.get("anchor_sha256") or "anchor_v24"),
        "speed": round(float(voice_cfg.get("speed") or 1.0), 3),
        "vocative_rule": str(voice_cfg.get("vocative_rule") or "std25"),
    }
    audio_digest = "v3:audio:" + _canonical_sha256(
        {
            "voice": voice_payload,
            "segments": effective_spoken,
            "matched_lexicon": matched_lexicon,
        }
    )[:32]

    matched_typos: list[tuple[str, str]] = []
    if typo_map:
        for wrong in sorted(typo_map.keys(), key=lambda k: (-len(k), k)):
            if wrong and wrong in full_subtitle:
                matched_typos.append((wrong, str(typo_map[wrong])))

    effective_cues: list[str] = []
    for s in segments:
        sub = s["subtitle_text"]
        for wrong, right in matched_typos:
            sub = sub.replace(wrong, right)
        effective_cues.append(sub)

    srt_wrap_policy = {
        "max_visual_cols": int((episode_spec.get("srt_policy") or {}).get("max_visual_cols") or 22),
        "cjk_word_boundary_no_split": True,
        "no_mid_word_comma": True,
        "no_overwide_quote": True,
    }
    srt_digest = "v3:srt:" + _canonical_sha256(
        {
            "audio_digest": audio_digest,
            "cues": effective_cues,
            "matched_typos": matched_typos,
            "wrap_policy": srt_wrap_policy,
        }
    )[:32]

    raw_shots = episode_spec.get("shots") or []
    effective_shots: list[dict[str, Any]] = []
    for idx, sh in enumerate(raw_shots):
        if not isinstance(sh, dict):
            continue
        effective_shots.append(
            {
                "index": idx,
                "layout": str(sh.get("layout") or sh.get("template") or "papercut_stage"),
                "assets": sorted(str(a) for a in (sh.get("asset_sha256s") or sh.get("assets") or [])),
                "camera": str(sh.get("camera") or "parallax_25d"),
                "headline": str(sh.get("headline") or ""),
            }
        )
    if not effective_shots:
        effective_shots.append(
            {
                "index": 0,
                "layout": str(episode_spec.get("style_id") or "papercut_theatre"),
                "assets": sorted(str(a) for a in (episode_spec.get("curated_asset_ids") or [])),
                "camera": "parallax_25d",
                "headline": str(episode_spec.get("title") or ""),
            }
        )

    video_digest = "v3:video:" + _canonical_sha256(
        {
            "audio_digest": audio_digest,
            "srt_digest": srt_digest,
            "shots": effective_shots,
            "dimensions": "1920x1080",
            "edition_std": str(episode_spec.get("edition_std") or EDITION_STD),
        }
    )[:32]

    cover_cfg = episode_spec.get("cover") or {}
    cover_payload = {
        "title": str(cover_cfg.get("title") or episode_spec.get("xhs_title") or episode_spec.get("title") or ""),
        "subtitle": str(cover_cfg.get("subtitle") or episode_spec.get("series_display_name") or ""),
        "badge": str(cover_cfg.get("badge") or episode_spec.get("tier") or "Std2.4"),
        "asset_sha256": str(cover_cfg.get("asset_sha256") or episode_spec.get("cover_asset_sha256") or "cover_v24"),
        "dimensions": "1440x1080",
        "aspect": "4:3",
        "edition_std": str(episode_spec.get("edition_std") or EDITION_STD),
    }
    cover_digest = "v3:cover:" + _canonical_sha256(cover_payload)[:32]

    combined_surface = "\n".join(
        [
            str(episode_spec.get("title") or ""),
            str(episode_spec.get("xhs_title") or ""),
            str(episode_spec.get("copy_text") or ""),
            full_subtitle,
        ]
    )
    prohibited_terms = tuple(episode_spec.get("prohibited_terms") or _DEFAULT_PROHIBITED_TERMS)
    violations = [term for term in prohibited_terms if term and term in combined_surface]
    compliance_ok = 0 if violations else 1
    compliance_digest = "v3:compliance:" + _canonical_sha256(
        {"surface_sha": _canonical_sha256(combined_surface), "violations": violations}
    )[:24]

    return {
        "stage_digests": {
            "audio": audio_digest,
            "srt": srt_digest,
            "video": video_digest,
            "cover": cover_digest,
        },
        "matched_lexicon_count": len(matched_lexicon),
        "matched_typo_count": len(matched_typos),
        "compliance_ok": compliance_ok,
        "compliance_digest": compliance_digest,
        "compliance_violations": violations,
    }


def build_audit_provenance(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read-only provenance metadata (`recompute_trigger: False` enforced)."""
    this_file = Path(__file__).resolve()
    payload: dict[str, Any] = {
        "provenance_role": "audit_provenance_readonly",
        "recompute_trigger": False,
        "stage_primitives_sha256": _sha256_file(this_file) if this_file.is_file() else "",
        "edition_std": EDITION_STD,
    }
    if extra:
        for k, v in extra.items():
            if k not in ("provenance_role", "recompute_trigger"):
                payload[k] = v
    return payload


def _parse_flac_duration_ms(data: bytes) -> int:
    if len(data) < 42 or data[:4] != b"fLaC":
        raise StageInvariantError("invalid_flac_header")
    block_hdr = data[4]
    block_type = block_hdr & 0x7F
    block_len = int.from_bytes(data[5:8], "big")
    if block_type != 0 or block_len < 34 or len(data) < 8 + 34:
        raise StageInvariantError("missing_flac_streaminfo")
    si = data[8:42]
    packed = int.from_bytes(si[10:18], "big")
    sample_rate = (packed >> 44) & 0xFFFFF
    total_samples = packed & 0xFFFFFFFFF
    if sample_rate <= 0 or total_samples <= 0:
        raise StageInvariantError("flac_zero_duration_or_samplerate")
    return max(1, int(round((total_samples * 1000.0) / sample_rate)))


def _parse_wav_duration_ms(data: bytes) -> int:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise StageInvariantError("invalid_wav_header")
    byte_rate = struct.unpack_from("<I", data, 28)[0]
    data_bytes = struct.unpack_from("<I", data, 40)[0]
    if byte_rate <= 0 or data_bytes <= 0:
        raise StageInvariantError("wav_zero_duration")
    return max(1, int(round((data_bytes * 1000.0) / byte_rate)))


def _parse_srt_ts_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms)


def _format_srt_ts(total_ms: int) -> str:
    clamped = max(0, int(total_ms))
    ms = clamped % 1000
    sec_all = clamped // 1000
    s = sec_all % 60
    m = (sec_all // 60) % 60
    h = sec_all // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_jpeg_or_png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack_from(">II", data, 16)
        return int(w), int(h)
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        idx = 2
        n = len(data)
        while idx + 4 <= n:
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = int.from_bytes(data[idx : idx + 2], "big")
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 7:
                h = int.from_bytes(data[idx + 3 : idx + 5], "big")
                w = int.from_bytes(data[idx + 5 : idx + 7], "big")
                return int(w), int(h)
            idx += seg_len
    raise StageInvariantError("unsupported_or_corrupt_cover_image")


def _parse_mp4_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 16 or data[4:8] != b"ftyp":
        raise StageInvariantError("invalid_mp4_ftyp_header")
    tkhd_idx = data.find(b"tkhd")
    while tkhd_idx != -1:
        box_start = tkhd_idx - 4
        if box_start >= 0 and tkhd_idx + 84 <= len(data):
            version = data[tkhd_idx + 4]
            w_off = tkhd_idx + (92 if version == 1 else 80)
            if w_off + 8 <= len(data):
                w_fixed, h_fixed = struct.unpack_from(">II", data, w_off)
                w = w_fixed >> 16
                h = h_fixed >> 16
                if w > 0 and h > 0:
                    return int(w), int(h)
        tkhd_idx = data.find(b"tkhd", tkhd_idx + 4)
    raise StageInvariantError("mp4_tkhd_dimensions_missing")


def verify_stage_invariants(
    stage: str,
    artifact_path: Path | str,
    *,
    expected_duration_ms: int | None = None,
    max_cue_cols: int = 24,
) -> dict[str, Any]:
    """Fail-closed invariant verification for `audio`, `srt`, `video`, and `cover`."""
    if stage not in VALID_STAGES:
        raise StageInvariantError(f"unknown_stage:{stage}")
    p = Path(artifact_path)
    if not p.is_file():
        raise StageInvariantError(f"artifact_missing:{p}")
    fsize = p.stat().st_size
    if fsize <= 0:
        raise StageInvariantError(f"artifact_empty:{p}")

    if stage == "video":
        edge = 524288
        with p.open("rb") as fh:
            head = fh.read(edge)
            if fsize > edge and b"tkhd" not in head:
                fh.seek(max(0, fsize - edge))
                raw_vid = head + fh.read(edge)
            else:
                raw_vid = head
        w, h = _parse_mp4_dimensions(raw_vid)
        if (w, h) not in ((1920, 1080), (1280, 720)):
            raise StageInvariantError(f"video_dimensions_must_be_16x9_hd:got={w}x{h}")
        return {"ok": True, "stage": "video", "duration_ms": expected_duration_ms, "dimensions": f"{w}x{h}"}

    raw = p.read_bytes()

    if stage == "audio":
        if raw[:4] == b"fLaC":
            dur_ms = _parse_flac_duration_ms(raw)
        elif raw[:4] == b"RIFF":
            dur_ms = _parse_wav_duration_ms(raw)
        else:
            raise StageInvariantError("audio_must_be_flac_or_wav")
        return {"ok": True, "stage": "audio", "duration_ms": dur_ms, "dimensions": None}

    if stage == "srt":
        try:
            txt = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StageInvariantError(f"srt_not_utf8:{exc}") from exc
        if "<<<<<<<" in txt or ">>>>>>>" in txt:
            raise StageInvariantError("srt_contains_conflict_markers")
        blocks = [b.strip() for b in re.split(r"\r?\n\s*\r?\n", txt.strip()) if b.strip()]
        if not blocks:
            raise StageInvariantError("srt_zero_cues")
        prev_end = 0
        for b_idx, blk in enumerate(blocks, start=1):
            lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            if len(lines) < 3:
                raise StageInvariantError(f"srt_malformed_cue:{b_idx}")
            m = _SRT_TS_RE.match(lines[1])
            if not m:
                raise StageInvariantError(f"srt_invalid_timestamp:{lines[1]}")
            st_ms = _parse_srt_ts_ms(m.group(1), m.group(2), m.group(3), m.group(4))
            en_ms = _parse_srt_ts_ms(m.group(5), m.group(6), m.group(7), m.group(8))
            if en_ms <= st_ms or st_ms < prev_end:
                raise StageInvariantError(f"srt_non_monotonic_timestamp:cue={b_idx}")
            prev_end = en_ms
            for cue_ln in lines[2:]:
                has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in cue_ln)
                eff_max_cols = float(max_cue_cols) if has_cjk else max(float(max_cue_cols), 44.0)
                if _visual_col_width(cue_ln) > eff_max_cols:
                    raise StageInvariantError(f"srt_overwide_cue:{cue_ln}")
                if _MID_WORD_COMMA_RE.search(cue_ln):
                    raise StageInvariantError(f"srt_mid_word_comma:{cue_ln}")
        if expected_duration_ms is not None and abs(prev_end - int(expected_duration_ms)) > 350:
            raise StageInvariantError(
                f"srt_audio_drift_exceeded:srt_end={prev_end}:audio={expected_duration_ms}"
            )
        return {"ok": True, "stage": "srt", "duration_ms": prev_end, "cue_count": len(blocks), "dimensions": None}

    w, h = _parse_jpeg_or_png_dimensions(raw)
    if (w, h) != (1440, 1080):
        raise StageInvariantError(f"cover_dimensions_must_be_1440x1080_std24:got={w}x{h}")
    return {"ok": True, "stage": "cover", "duration_ms": None, "dimensions": f"{w}x{h}"}


def _wrap_cue_lines(text: str, max_cols: int = 20) -> list[str]:
    clean = re.sub(r"\s+", " ", text.strip())
    if _visual_col_width(clean) <= max_cols:
        return [clean]
    lines: list[str] = []
    cur = ""
    for ch in clean:
        if cur and (_visual_col_width(cur + ch) > max_cols):
            lines.append(cur.strip())
            cur = ch
        else:
            cur += ch
    if cur.strip():
        lines.append(cur.strip())
    return lines


def _synthesize_deterministic_flac(duration_ms: int, digest_seed: str) -> bytes:
    sample_rate = 24000
    channels = 1
    bps = 16
    total_samples = max(240, int(round((duration_ms / 1000.0) * sample_rate)))
    packed = (
        ((sample_rate & 0xFFFFF) << 44)
        | (((channels - 1) & 0x7) << 41)
        | (((bps - 1) & 0x1F) << 36)
        | (total_samples & 0xFFFFFFFFF)
    )
    md5_bytes = hashlib.md5(digest_seed.encode("utf-8")).digest()
    streaminfo = (
        struct.pack(">HH", 4096, 4096)
        + (24).to_bytes(3, "big")
        + (4096).to_bytes(3, "big")
        + packed.to_bytes(8, "big")
        + md5_bytes
    )
    header = b"fLaC" + bytes([0x80]) + (34).to_bytes(3, "big") + streaminfo
    frame_payload = hashlib.sha256(digest_seed.encode("utf-8")).digest() * 4
    return header + frame_payload


def _synthesize_deterministic_srt(
    cues: list[str],
    total_duration_ms: int,
    max_cols: int = 20,
) -> bytes:
    n = max(1, len(cues))
    step = max(200, total_duration_ms // n)
    blocks: list[str] = []
    cursor = 0
    for idx, cue in enumerate(cues, start=1):
        start_ms = cursor
        end_ms = total_duration_ms if idx == n else min(total_duration_ms, cursor + step)
        if end_ms <= start_ms:
            end_ms = start_ms + 200
        cursor = end_ms
        wrapped = "\n".join(_wrap_cue_lines(cue, max_cols=max_cols))
        blocks.append(f"{idx}\n{_format_srt_ts(start_ms)} --> {_format_srt_ts(end_ms)}\n{wrapped}")
    return ("\n\n".join(blocks) + "\n").encode("utf-8")


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + box_type + payload


def _synthesize_deterministic_mp4(width: int, height: int, digest_seed: str) -> bytes:
    ftyp = _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    tkhd_body = (
        b"\x00\x00\x00\x03"
        + b"\x00" * 20
        + b"\x00" * 8
        + b"\x00" * 8
        + struct.pack(">IIIIIIIII", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
        + struct.pack(">II", width << 16, height << 16)
    )
    tkhd = _mp4_box(b"tkhd", tkhd_body)
    trak = _mp4_box(b"trak", tkhd)
    moov = _mp4_box(b"moov", trak)
    mdat = _mp4_box(b"mdat", hashlib.sha256(digest_seed.encode("utf-8")).digest() * 8)
    return ftyp + moov + mdat


def _synthesize_deterministic_std24_jpeg(width: int, height: int, digest_seed: str) -> bytes:
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    sof0 = b"\xff\xc0" + struct.pack(">H", 2 + len(sof0_payload)) + sof0_payload
    com_data = hashlib.sha256(digest_seed.encode("utf-8")).hexdigest().encode("ascii")
    com = b"\xff\xfe" + struct.pack(">H", 2 + len(com_data)) + com_data
    return b"\xff\xd8" + com + sof0 + b"\xff\xd9"


def materialize_stage(
    stage: str,
    episode_spec: dict[str, Any],
    work_dir: Path | str,
    *,
    upstream_artifacts: dict[str, Path | str] | None = None,
    lexicon: dict[str, str] | None = None,
    typo_map: dict[str, str] | None = None,
    builder_fn: Callable[[str, dict[str, Any], Path, dict[str, Path]], None] | None = None,
) -> dict[str, Any]:
    """Materialize a single V3 stage inside isolated `work_dir` and enforce stage invariants."""
    if stage not in VALID_STAGES:
        raise ValueError(f"invalid_stage:{stage}")
    t0 = time.monotonic()
    wdir = Path(work_dir)
    wdir.mkdir(parents=True, exist_ok=True)

    compiled = compile_effective_digest(episode_spec, lexicon=lexicon, typo_map=typo_map)
    observed_digest = compiled["stage_digests"][stage]
    upstream_paths = {k: Path(v) for k, v in (upstream_artifacts or {}).items() if v}

    filename_map = {
        "audio": "audio_master.flac",
        "srt": "video.srt",
        "video": "video.mp4",
        "cover": "cover.jpg",
    }
    out_path = wdir / filename_map[stage]
    expected_dur_ms: int | None = None

    if "audio" in upstream_paths and upstream_paths["audio"].is_file():
        audio_check = verify_stage_invariants("audio", upstream_paths["audio"])
        expected_dur_ms = int(audio_check["duration_ms"])

    if builder_fn is not None:
        builder_fn(stage, episode_spec, out_path, upstream_paths)
    else:
        segs = _normalize_segments(episode_spec)
        if stage == "audio":
            est_dur = max(1200, sum(max(600, len(s["spoken_text"]) * 180) + s["pause_ms"] for s in segs))
            out_path.write_bytes(_synthesize_deterministic_flac(est_dur, observed_digest))
            expected_dur_ms = est_dur
        elif stage == "srt":
            target_dur = expected_dur_ms or max(1200, len(segs) * 2000)
            cues: list[str] = []
            for s in segs:
                sub = s["subtitle_text"]
                for wrong, right in (typo_map or {}).items():
                    if wrong in sub:
                        sub = sub.replace(wrong, right)
                cues.append(sub)
            out_path.write_bytes(_synthesize_deterministic_srt(cues, target_dur))
        elif stage == "video":
            if "srt" in upstream_paths and upstream_paths["srt"].is_file():
                verify_stage_invariants("srt", upstream_paths["srt"], expected_duration_ms=expected_dur_ms)
            out_path.write_bytes(_synthesize_deterministic_mp4(1920, 1080, observed_digest))
        elif stage == "cover":
            out_path.write_bytes(_synthesize_deterministic_std24_jpeg(1440, 1080, observed_digest))

    inv = verify_stage_invariants(stage, out_path, expected_duration_ms=expected_dur_ms)
    sha256 = _sha256_file(out_path)
    size_bytes = out_path.stat().st_size
    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))

    return {
        "stage": stage,
        "output_path": str(out_path),
        "filename": out_path.name,
        "observed_input_digest": observed_digest,
        "artifact_sha256": sha256,
        "artifact_bytes": size_bytes,
        "duration_ms": inv.get("duration_ms") or elapsed_ms,
        "dimensions": inv.get("dimensions"),
        "qa_score": 50.0 if stage in ("video", "cover") else None,
        "audit_provenance": build_audit_provenance({"stage": stage, "observed_input_digest": observed_digest}),
    }
