#!/usr/bin/env python3
"""Join original takes without cutting quiet consonants or relabeling sample rates.

An energy threshold is a locator for review, not proof of silence. The default
preserves every decoded source sample. An explicitly requested silence trim only
removes near-digital silence, and retains a guard at each edge.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import array
import json
import math
import wave
from pathlib import Path


def read_pcm(path: Path, rate: int):
    # Decode each source at its declared sample rate before resampling.
    # Writing their raw samples under a 24000 Hz header changes pitch and timing.
    payload = _v4_chk_out([
        "ffmpeg", "-v", "error", "-i", str(path), "-ar", str(rate),
        "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "-"], stderr=_V4_PIPE)
    samples = array.array("h")
    samples.frombytes(payload)
    return samples


def envelope(samples, rate: int, window_ms: int = 10):
    window = max(1, int(rate * window_ms / 1000))
    out = []
    for start in range(0, len(samples), window):
        chunk = samples[start:start + window]
        if not chunk:
            break
        out.append(math.sqrt(sum(x * x for x in chunk) / len(chunk)))
    return out


def _tail_index(env, threshold):
    for offset, value in enumerate(reversed(env)):
        if value > threshold:
            return offset
    return None


def leading_activity_frames(samples, rate: int, *, threshold_ratio: float = 0.012,
                             window_ms: int = 5, consecutive_windows: int = 3) -> int:
    """Locate the first stable speech activity without deleting any samples.

    Uses a low threshold (`0.012`, min `6.0` LSB) so soft onset consonants and glides
    (e.g. `w`/`v`/`k`/`r`) are never mistaken for silence and eaten out of sentence pauses.
    """
    env = envelope(samples, rate, window_ms)
    if not env:
        return 0
    peak = max(env)
    if peak <= 0:
        return 0
    threshold = max(6.0, peak * threshold_ratio)
    run = max(1, int(consecutive_windows))
    for index in range(max(0, len(env) - run + 1)):
        if all(value > threshold for value in env[index:index + run]):
            return index * max(1, int(rate * window_ms / 1000))
    return 0


def trailing_silence_frames(samples, rate: int, *, threshold_ratio: float = 0.012,
                            window_ms: int = 5, consecutive_windows: int = 3) -> int:
    """Locate trailing silence after the last stable speech activity without cutting samples."""
    env = envelope(samples, rate, window_ms)
    if not env:
        return 0
    peak = max(env)
    if peak <= 0:
        return 0
    threshold = max(6.0, peak * threshold_ratio)
    run = max(1, int(consecutive_windows))
    step = max(1, int(rate * window_ms / 1000))
    for index in range(len(env) - run, -1, -1):
        if all(value > threshold for value in env[index:index + run]):
            active_end = min(len(samples), (index + run) * step)
            return max(0, len(samples) - active_end)
    return 0


def effective_gap_frames(
    gap_frames: int,
    next_activity_frames: int,
    prev_trailing_silence_frames: int = 0,
    *,
    allow_negative_overlap: bool = False,
    max_overlap_frames: int = 0,
    rate: int = 48000,
) -> int:
    """Return frame delta to advance after a complete take before placing the next take.

    Both the previous take's trailing silence and the next take's leading
    pre-roll are preserved bit-for-bit. Subtracting both keeps the *audible*
    pause near ``gap_frames`` without creating doubled dead-air pauses or
    cutting any source samples. Together with the lowered `0.012` energy
    threshold in `leading_activity_frames` / `trailing_silence_frames`, soft
    consonant onsets are never mistaken for silence.
    """
    _ = rate
    raw_delta = int(gap_frames) - int(next_activity_frames) - int(prev_trailing_silence_frames)
    if not allow_negative_overlap:
        return max(0, raw_delta)
    floor_delta = -int(next_activity_frames) - int(prev_trailing_silence_frames) - max(0, int(max_overlap_frames))
    return max(floor_delta, raw_delta)


def trim_bounds(samples, rate: int, *, head_keep_ms: int = 120, tail_keep_ms: int = 180,
                threshold_ratio: float = 0.0, window_ms: int = 5,
                trim_silence: bool = False):
    """Return a lossless range by default; optionally trim only digital silence.

Relative peak thresholds can mistake a quiet first word for silence. A request
for trimming does not permit a louder threshold than -72 dBFS (8 PCM LSB RMS).
    """
    if not trim_silence:
        return 0, len(samples)
    env = envelope(samples, rate, window_ms)
    if not env:
        return 0, len(samples)
    peak = max(env)
    if peak <= 0:
        return 0, len(samples)
    threshold = min(8.0, peak * threshold_ratio) if threshold_ratio > 0 else 8.0
    first = None
    for index, value in enumerate(env):
        if value > threshold:
            first = index
            break
    if first is None:
        return 0, len(samples)
    tail = _tail_index(env, threshold)
    last = len(env) - 1 - tail if tail is not None else len(env) - 1
    step = int(rate * window_ms / 1000)
    start = max(0, first * step - int(rate * head_keep_ms / 1000))
    end = min(len(samples), (last + 1) * step + int(rate * tail_keep_ms / 1000))
    return start, end


def speech_report(path: Path, rate: int = 24000, samples=None):
    samples = read_pcm(path, rate) if samples is None else samples
    start, end = trim_bounds(samples, rate)
    env = envelope(samples, rate)
    peak = max(env) if env else 0
    head_silence = 0.0
    if peak > 0:
        for value in env[:400]:
            if value <= peak * 0.05:
                head_silence += 0.01
            else:
                break
    return {
        "file": path.name,
        "duration": round(len(samples) / rate, 3),
        "head_silence": round(head_silence, 3),
        "trim_start": round(start / rate, 3),
        "trim_end": round(end / rate, 3),
        "speech_duration": round((end - start) / rate, 3),
        "source_sample_rate": _source_rate(path),
        "decoded_sample_rate": rate,
        "decoded_source_frames": len(samples),
        "preserved_frames": end - start,
        "trim_policy": "preserve_all_source_samples",
        "head_silence_note": "relative-energy activity locator; does not prove missing words",
        "leading_activity_seconds": round(leading_activity_frames(samples, rate) / rate, 3),
    }


def _source_rate(path):
    result = json.loads(_v4_chk_out([
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
        "stream=sample_rate", "-of", "json", str(path)], text=True))
    return int(result["streams"][0]["sample_rate"])


def join(takes, out_path: Path, rate: int = 24000, gap_ms: int = 260,
         lead_ms: int = 320, tail_ms: int = 420, total_seconds: float | None = None,
         gap_before_ms_list: list[int | None] | None = None):
    """Concatenate correctly decoded takes, preserving the complete voice.

    `gap_ms` is the default audible pause between complete source takes; optional
    `gap_before_ms_list` overrides individual turn transitions (supporting long
    storyteller suspense pauses e.g. 600ms, tight crosstalk snaps e.g. 80ms, and
    J-cut micro-overlaps down to -180ms with additive sample mixing so zero source
    samples are truncated).
    """
    takes = list(takes)
    if takes and gap_before_ms_list is None:
        try:
            import opl_audio_dsp_rs as _dsp_rs  # type: ignore[import-not-found]
            if hasattr(_dsp_rs, "splice_wavs_rs"):
                return _dsp_rs.splice_wavs_rs(
                    [str(p) for p in takes],
                    str(out_path),
                    int(rate),
                    int(gap_ms),
                    int(lead_ms),
                    int(tail_ms),
                    None if total_seconds is None else float(total_seconds),
                    None,
                )
        except Exception:
            pass
    elif takes and gap_before_ms_list is not None:
        try:
            import opl_audio_dsp_rs as _dsp_rs  # type: ignore[import-not-found]
            if hasattr(_dsp_rs, "splice_wavs_rs"):
                clamped_list = [
                    None if g is None else max(-180, min(3000, int(g)))
                    for g in gap_before_ms_list
                ]
                return _dsp_rs.splice_wavs_rs(
                    [str(p) for p in takes],
                    str(out_path),
                    int(rate),
                    int(gap_ms),
                    int(lead_ms),
                    int(tail_ms),
                    None if total_seconds is None else float(total_seconds),
                    clamped_list,
                )
        except Exception:
            pass
    chunks = []
    reports = []
    payloads = []
    for path in takes:
        samples = read_pcm(path, rate)
        if not samples:
            raise ValueError(f"旁白声段解码为空，未输出拼接音轨: {path}")
        start, end = trim_bounds(samples, rate)
        payloads.append((
            samples,
            start,
            end,
            leading_activity_frames(samples, rate),
            trailing_silence_frames(samples, rate),
        ))

    speech_total = sum((end - start) for _, start, end, _, _ in payloads) / rate
    if total_seconds is not None and gap_before_ms_list is None:
        overhead = lead_ms / 1000.0 + tail_ms / 1000.0
        available = total_seconds - speech_total - overhead
        count = max(1, len(takes) - 1)
        # A short old runtime cannot authorize cutting or speeding speech. In
        # that case extend the narration and let the caller retime the picture.
        gap_ms = max(0, int(available / count * 1000))

    # Placement is an integer PCM frame address. Floating second cursors plus
    # int(seconds * rate) can move later takes one sample earlier than their
    # receipt, and can silently drop one sample from the final tail.
    lead_frames = round(lead_ms * rate / 1000)
    default_gap_frames = round(gap_ms * rate / 1000)
    tail_frames = round(tail_ms * rate / 1000)
    max_jcut_overlap_frames = round(0.180 * rate)
    min_turn_advance_frames = round(0.320 * rate)
    cursor_frames = lead_frames
    max_end_frame = lead_frames
    for i, (path, (samples, start, end, activity, tail_sil)) in enumerate(zip(takes, payloads)):
        payload = samples[start:end]
        chunks.append((cursor_frames, payload))
        end_frame = cursor_frames + len(payload)
        if end_frame > max_end_frame:
            max_end_frame = end_frame
        eff_gap_frames = (cursor_frames - (chunks[-2][0] + len(chunks[-2][1]))) if i else None
        prev_tail_frames = payloads[i - 1][4] if i else 0
        audible_gap_s = (
            round((prev_tail_frames + eff_gap_frames + activity) / rate, 3)
            if eff_gap_frames is not None
            else None
        )
        req_gap_ms = (
            gap_before_ms_list[i]
            if (gap_before_ms_list is not None and i < len(gap_before_ms_list) and gap_before_ms_list[i] is not None)
            else (gap_ms if i else None)
        )
        reports.append({**speech_report(path, rate, samples),
                        "placed_start_frame": cursor_frames,
                        "placed_end_frame": end_frame,
                        "leading_activity_frames": activity,
                        "trailing_silence_frames": tail_sil,
                        "trailing_silence_seconds": round(tail_sil / rate, 3),
                        "requested_gap_before_ms": req_gap_ms,
                        "effective_gap_before_frames": eff_gap_frames,
                        "audible_gap_before_seconds": audible_gap_s,
                        "placed_at": round(cursor_frames / rate, 6),
                        "placed_end": round(end_frame / rate, 6)})
        prev_start_frame = cursor_frames
        cursor_frames = end_frame
        if i < len(takes) - 1:
            next_activity = payloads[i + 1][3]
            custom_next_ms = (
                gap_before_ms_list[i + 1]
                if (gap_before_ms_list is not None and (i + 1) < len(gap_before_ms_list))
                else None
            )
            if custom_next_ms is not None:
                clamped_ms = max(-180, min(3000, int(custom_next_ms)))
                step_gap_frames = round(clamped_ms * rate / 1000)
                delta = effective_gap_frames(
                    step_gap_frames,
                    next_activity,
                    tail_sil,
                    allow_negative_overlap=(clamped_ms < 160),
                    max_overlap_frames=max_jcut_overlap_frames,
                    rate=rate,
                )
                cursor_frames = max(prev_start_frame + min_turn_advance_frames, end_frame + delta)
            else:
                cursor_frames += effective_gap_frames(default_gap_frames, next_activity, tail_sil, rate=rate)
    total = max(cursor_frames, max_end_frame) + tail_frames
    if total_seconds is not None:
        total = max(total, round(total_seconds * rate))
    buffer = array.array("h", [0]) * total
    highest_written = 0
    for offset, payload in chunks:
        plen = len(payload)
        if offset >= highest_written:
            buffer[offset:offset + plen] = payload
        else:
            ov_end = min(highest_written, offset + plen)
            ov_len = ov_end - offset
            for k in range(ov_len):
                mixed = int(buffer[offset + k]) + int(payload[k])
                buffer[offset + k] = 32767 if mixed > 32767 else (-32768 if mixed < -32768 else mixed)
            if ov_len < plen:
                buffer[ov_end:offset + plen] = payload[ov_len:]
        if offset + plen > highest_written:
            highest_written = offset + plen
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(buffer.tobytes())
    return reports


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--takes", nargs="+", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--gap-ms", type=int, default=260)
    parser.add_argument("--lead-ms", type=int, default=320)
    args = parser.parse_args()
    reports = join(args.takes, args.out, gap_ms=args.gap_ms, lead_ms=args.lead_ms)
    for row in reports:
        print("%-16s speech=%5.2fs head_silence=%5.2fs placed=%6.2f-%6.2f" % (
            row["file"][:16], row["speech_duration"], row["head_silence"],
            row["placed_at"], row["placed_end"]))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({"schema": "narration_splice/v2",
                                          "gap_ms": args.gap_ms, "takes": reports},
                                         ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
