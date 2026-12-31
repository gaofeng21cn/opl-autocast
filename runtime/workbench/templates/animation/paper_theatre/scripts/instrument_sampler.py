#!/usr/bin/env python3
"""Offline event-score instrument sampler & physical-modeling fallback (original OPL implementation).

Architectural pattern inspired by `lemomo-ai/lemo-opuscar` `core/audio/INSTRUMENTS.md` (MIT):
1. Accepts structured score events `(time_sec, instrument, pitch, duration_sec, velocity, pan[, gain])`
   or equivalent dict entries.
2. Dual-mode Fail-Open:
   - If a local CC0 sample library index (`index.json` + lossless `.wav`/`.flac` files, e.g.
     Versilian VCSL / VSCO 2 CE / FreePats) exists via `sample_root`, `OPL_INSTRUMENT_SAMPLES_DIR`,
     or `~/.opl/audio/instruments/index.json`, plays pitched/resampled real instrument samples.
   - Otherwise seamlessly falls back to clean offline physical modeling (Karplus-Strong plucked
     strings, harmonic mallet resonators, warm filtered string pad, and acoustic percussion).
"""

from __future__ import annotations
import os as _v4_os, pathlib as _v4_pl, sys as _v4_sys
_v4_wb_cands = []
if _v4_os.environ.get('OPL_CODE_ROOT'):
    _v4_wb_cands.append(_v4_pl.Path(_v4_os.environ['OPL_CODE_ROOT']) / 'autocast' / 'runtime' / 'workbench' / 'scripts')
if _v4_os.environ.get('OPL_AUTOCAST_REPO_ROOT'):
    _v4_wb_cands.append(_v4_pl.Path(_v4_os.environ['OPL_AUTOCAST_REPO_ROOT']) / 'runtime' / 'workbench' / 'scripts')
_v4_wb_cands.append(_v4_pl.Path.home() / '.local' / 'share' / 'opl' / 'current' / 'autocast' / 'runtime' / 'workbench' / 'scripts')
for _a in _v4_pl.Path(__file__).resolve().parents:
    _v4_wb_cands.extend((_a / 'workbench' / 'scripts', _a / 'runtime' / 'workbench' / 'scripts', _a / 'opl-autocast' / 'runtime' / 'workbench' / 'scripts', _a))
for _c in _v4_wb_cands:
    if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
        _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import json
import math
import os
import re
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from scipy.signal import lfilter, resample_poly
import soundfile as sf

DEFAULT_SAMPLE_RATE = 48000
NOTE_RE = re.compile(r"^\s*([A-Ga-g])([#b]?)(-?\d)\s*$")
SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
DEFAULT_USER_SAMPLES_DIR = Path.home() / ".opl" / "audio" / "instruments"


def note_to_midi(pitch: str | int | float) -> float:
    """Convert pitch name like `'D4'`, `'F#3'`, `'Bb4'` or numeric MIDI value to float MIDI."""
    if isinstance(pitch, (int, float)):
        return float(pitch)
    m = NOTE_RE.match(str(pitch or ""))
    if not m:
        raise ValueError(f"Invalid musical pitch: {pitch!r}")
    letter, accidental, octave_str = m.groups()
    semi = SEMITONES[letter.upper()]
    if accidental == "#":
        semi += 1
    elif accidental == "b":
        semi -= 1
    return float((int(octave_str) + 1) * 12 + semi)


def midi_to_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((float(midi) - 69.0) / 12.0))


def _resolve_sample_root(sample_root: Path | str | None) -> Path | None:
    candidates: list[Path] = []
    if sample_root is not None:
        candidates.append(Path(sample_root))
    env_dir = _v4_cfg_get('instrument_samples_dir', "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(DEFAULT_USER_SAMPLES_DIR)
    for c in candidates:
        if (c / "index.json").is_file():
            return c
    return None


def _load_sample_index(root: Path) -> dict[str, Any]:
    try:
        doc = json.loads((root / "index.json").read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def _pitch_shift_resample(data: np.ndarray, src_rate: int, dst_rate: int, ratio: float) -> np.ndarray:
    """Resample `data` from `src_rate` to `dst_rate` while shifting pitch by `ratio` (>1 = higher)."""
    eff_src = max(1, int(round(src_rate * max(0.25, min(4.0, ratio)))))
    g = math.gcd(eff_src, int(dst_rate))
    up, down = int(dst_rate) // g, eff_src // g
    if up == down:
        return data.astype(np.float32, copy=False)
    # Cap huge ratios for fast bounded DSP
    if max(up, down) > 512:
        new_len = max(1, int(round(len(data) * (dst_rate / eff_src))))
        xs_old = np.linspace(0.0, 1.0, len(data), endpoint=False)
        xs_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
        return np.interp(xs_new, xs_old, data).astype(np.float32)
    return resample_poly(data, up, down).astype(np.float32)


def _try_render_from_sample(
    instrument: str,
    target_midi: float,
    duration_sec: float,
    velocity: float,
    rate: int,
    sample_root: Path | None,
    sample_index: dict[str, Any] | None,
) -> np.ndarray | None:
    if not sample_root or not sample_index:
        return None
    inst_map = sample_index.get("instruments") if isinstance(sample_index.get("instruments"), dict) else sample_index
    entries = inst_map.get(instrument)
    if not isinstance(entries, list) or not entries:
        return None

    best: dict[str, Any] | None = None
    best_dist = float("inf")
    for ent in entries:
        if not isinstance(ent, dict) or not ent.get("file"):
            continue
        ent_midi = note_to_midi(ent.get("midi", ent.get("pitch", target_midi)))
        ent_vel = float(ent.get("vel", velocity))
        dist = abs(ent_midi - target_midi) + abs(ent_vel - velocity) * 2.0
        if dist < best_dist:
            best = ent
            best_dist = dist
    if best is None:
        return None

    wav_path = (sample_root / str(best["file"])).resolve()
    try:
        wav_path.relative_to(sample_root.resolve())
    except ValueError:
        return None
    if not wav_path.is_file():
        return None

    raw, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    mono = raw.mean(axis=1)
    onset = max(0, int(round(float(best.get("onset_sec", 0.0)) * sr)))
    if onset < len(mono):
        mono = mono[onset:]
    if len(mono) == 0:
        return None

    ent_midi = note_to_midi(best.get("midi", best.get("pitch", target_midi)))
    ratio = 2.0 ** ((target_midi - ent_midi) / 12.0)
    shifted = _pitch_shift_resample(mono, int(sr), rate, ratio)

    want_len = max(1, int(round(duration_sec * rate)))
    rel_len = min(want_len, max(1, int(round(0.18 * rate))))
    if len(shifted) < want_len:
        pad = np.zeros(want_len - len(shifted), dtype=np.float32)
        shifted = np.concatenate([shifted, pad])
    else:
        shifted = shifted[:want_len].copy()
    fade = np.linspace(1.0, 0.0, rel_len, dtype=np.float32)
    shifted[-rel_len:] *= fade
    norm_peak = float(np.max(np.abs(shifted)))
    if norm_peak > 1e-6:
        shifted = shifted / norm_peak
    gain = float(best.get("gain", 1.0)) * max(0.05, min(1.0, velocity)) * 0.42
    return (shifted * gain).astype(np.float32)


def _karplus_strong(freq_hz: float, duration_sec: float, rate: int, damping: float, seed: int) -> np.ndarray:
    n_samples = max(1, int(round(duration_sec * rate)))
    period = max(2, int(round(rate / max(32.0, freq_hz))))
    rng = np.random.default_rng(seed)
    buf = rng.uniform(-1.0, 1.0, size=period).astype(np.float64)
    # Soften excitation burst for warm acoustic pluck
    buf = lfilter([0.35, 0.35, 0.30], [1.0], buf)
    out = np.zeros(n_samples, dtype=np.float64)
    idx = 0
    for i in range(n_samples):
        nxt = (idx + 1) % period
        val = buf[idx]
        out[i] = val
        buf[idx] = damping * 0.5 * (val + buf[nxt])
        idx = nxt
    t = np.arange(n_samples, dtype=np.float64) / rate
    env = np.minimum(1.0, t / 0.004) * np.exp(-t * 1.1)
    return (out * env).astype(np.float32)


def _synth_mallet(freq_hz: float, duration_sec: float, rate: int, bright: bool) -> np.ndarray:
    n_samples = max(1, int(round(duration_sec * rate)))
    t = np.arange(n_samples, dtype=np.float64) / rate
    attack = np.minimum(1.0, t / 0.003)
    if bright:
        sig = (
            0.70 * np.sin(math.tau * freq_hz * t) * np.exp(-t * 3.8)
            + 0.24 * np.sin(math.tau * (freq_hz * 2.0) * t) * np.exp(-t * 6.5)
            + 0.14 * np.sin(math.tau * (freq_hz * 4.0) * t) * np.exp(-t * 10.5)
        )
    else:
        # Warm marimba overtone profile (1st, 4th woody mode, subtle 10th)
        sig = (
            0.82 * np.sin(math.tau * freq_hz * t) * np.exp(-t * 4.6)
            + 0.20 * np.sin(math.tau * (freq_hz * 3.98) * t) * np.exp(-t * 18.0)
            + 0.08 * np.sin(math.tau * (freq_hz * 9.8) * t) * np.exp(-t * 38.0)
        )
    return (sig * attack).astype(np.float32)


def _synth_warm_pad(freq_hz: float, duration_sec: float, rate: int) -> np.ndarray:
    n_samples = max(1, int(round(duration_sec * rate)))
    t = np.arange(n_samples, dtype=np.float64) / rate
    sig = np.zeros(n_samples, dtype=np.float64)
    # Soft detuned ensemble harmonics with slow bow-like envelope
    for detune in (-0.0035, 0.0, 0.0035):
        f = freq_hz * (1.0 + detune)
        sig += 0.50 * np.sin(math.tau * f * t)
        sig += 0.18 * np.sin(math.tau * (f * 2.0) * t)
        sig += 0.07 * np.sin(math.tau * (f * 3.0) * t)
    sig /= 3.0
    sig = lfilter([0.14], [1.0, -0.86], sig)
    atk_s = min(duration_sec * 0.35, 0.28)
    rel_s = min(duration_sec * 0.40, 0.42)
    atk = np.minimum(1.0, t / max(0.01, atk_s))
    rel = np.minimum(1.0, (duration_sec - t) / max(0.01, rel_s))
    env = np.clip(atk * rel, 0.0, 1.0)
    return (sig * env).astype(np.float32)


def render_note(
    instrument: str,
    pitch: str | int | float,
    duration_sec: float,
    velocity: float = 0.65,
    *,
    rate: int = DEFAULT_SAMPLE_RATE,
    sample_root: Path | str | None = None,
    sample_index: dict[str, Any] | None = None,
    seed: int = 1701,
) -> np.ndarray:
    """Render one pitched musical note (mono float32)."""
    inst = str(instrument or "marimba").strip().lower()
    dur = max(0.04, float(duration_sec))
    vel = max(0.02, min(1.0, float(velocity)))
    midi = note_to_midi(pitch)

    resolved_root = _resolve_sample_root(sample_root)
    idx_doc = sample_index if sample_index is not None else (_load_sample_index(resolved_root) if resolved_root else None)
    sampled = _try_render_from_sample(inst, midi, dur, vel, rate, resolved_root, idx_doc)
    if sampled is not None:
        return sampled

    hz = midi_to_hz(midi)
    if inst in ("pizzicato", "harp", "kalimba", "guqin", "pluck"):
        damping = {"guqin": 0.996, "harp": 0.995, "kalimba": 0.992, "pizzicato": 0.985}.get(inst, 0.992)
        wave = _karplus_strong(hz, dur, rate, damping=damping, seed=seed)
        return (wave * vel * 0.42).astype(np.float32)
    if inst in ("cellos", "cello", "strings", "strings_pad", "pad"):
        wave = _synth_warm_pad(hz, dur, rate)
        return (wave * vel * 0.36).astype(np.float32)
    bright = inst in ("celesta", "glockenspiel", "chime", "bell")
    wave = _synth_mallet(hz, dur, rate, bright=bright)
    return (wave * vel * 0.40).astype(np.float32)


def render_hit(
    instrument: str,
    variant: str = "soft",
    velocity: float = 0.5,
    *,
    rate: int = DEFAULT_SAMPLE_RATE,
    seed: int = 2301,
) -> np.ndarray:
    """Render a short unpitched acoustic hit (mono float32)."""
    inst = str(instrument or "woodblock").strip().lower()
    vel = max(0.02, min(1.0, float(velocity)))
    rng = np.random.default_rng(seed)
    if inst in ("soft_brush", "brush", "shaker"):
        dur = 0.16 if variant == "soft" else 0.24
        n = max(1, int(round(dur * rate)))
        noise = rng.uniform(-1.0, 1.0, size=n)
        band = lfilter([0.22], [1.0, -0.78], noise) - lfilter([0.04], [1.0, -0.96], noise)
        t = np.arange(n, dtype=np.float64) / rate
        env = np.sin(np.pi * t / dur) ** 2
        return (band * env * vel * 0.22).astype(np.float32)
    if inst in ("chime", "triangle"):
        dur = 0.85
        n = max(1, int(round(dur * rate)))
        t = np.arange(n, dtype=np.float64) / rate
        sig = (0.72 * np.sin(math.tau * 1760.0 * t) + 0.28 * np.sin(math.tau * 2642.0 * t)) * np.exp(-t * 4.5)
        return (sig * vel * 0.18).astype(np.float32)
    # Default warm woodblock click
    dur = 0.11
    n = max(1, int(round(dur * rate)))
    t = np.arange(n, dtype=np.float64) / rate
    f0 = 620.0 if variant == "high" else 440.0
    sig = (np.sin(math.tau * f0 * t) + 0.35 * np.sin(math.tau * (f0 * 1.52) * t)) * np.exp(-t * 44.0)
    return (sig * vel * 0.28).astype(np.float32)


def _normalize_event(ev: Any) -> tuple[float, str, Any, float, float, float, float]:
    if isinstance(ev, dict):
        return (
            float(ev.get("time", ev.get("t", 0.0))),
            str(ev.get("instrument", ev.get("inst", "marimba"))),
            ev.get("pitch", "C4"),
            float(ev.get("duration", ev.get("dur", 0.6))),
            float(ev.get("velocity", ev.get("vel", 0.6))),
            float(ev.get("pan", 0.0)),
            float(ev.get("gain", 1.0)),
        )
    if isinstance(ev, (list, tuple)) and len(ev) >= 6:
        gain = float(ev[6]) if len(ev) >= 7 else 1.0
        return (float(ev[0]), str(ev[1]), ev[2], float(ev[3]), float(ev[4]), float(ev[5]), gain)
    raise ValueError(f"Unsupported music score event: {ev!r}")


def _soft_limit_stereo(stereo: np.ndarray, ceiling_db: float = -1.0) -> np.ndarray:
    ceiling = 10.0 ** (ceiling_db / 20.0)
    peak = float(np.max(np.abs(stereo))) if stereo.size else 0.0
    if peak <= ceiling or peak <= 1e-8:
        return stereo.astype(np.float32, copy=False)
    # Smooth tanh soft limiter scaled so ceiling is strictly respected
    return (np.tanh(stereo / max(ceiling, 1e-6)) * ceiling).astype(np.float32)


def render_score(
    events: Iterable[Any],
    duration_sec: float,
    *,
    rate: int = DEFAULT_SAMPLE_RATE,
    sample_root: Path | str | None = None,
) -> np.ndarray:
    """Render an event list to a stereo `float32` array shaped `(frames, 2)`."""
    total_frames = max(1, int(round(max(0.1, float(duration_sec)) * int(rate))))
    mix = np.zeros((total_frames, 2), dtype=np.float64)
    resolved_root = _resolve_sample_root(sample_root)
    idx_doc = _load_sample_index(resolved_root) if resolved_root else None

    for i, raw_ev in enumerate(events or []):
        t_sec, inst, pitch, dur_sec, vel, pan, gain = _normalize_event(raw_ev)
        if inst.lower() in ("woodblock", "soft_brush", "brush", "shaker", "triangle"):
            mono = render_hit(inst, str(pitch or "soft"), vel, rate=rate, seed=2301 + i)
        else:
            mono = render_note(
                inst,
                pitch,
                dur_sec,
                vel,
                rate=rate,
                sample_root=resolved_root,
                sample_index=idx_doc,
                seed=1701 + i,
            )
        start = int(round(t_sec * rate))
        if start >= total_frames or len(mono) == 0:
            continue
        src_start = max(0, -start)
        dst_start = max(0, start)
        dst_end = min(total_frames, start + len(mono))
        if dst_end <= dst_start:
            continue
        seg = mono[src_start : src_start + (dst_end - dst_start)].astype(np.float64) * gain
        p_norm = max(-1.0, min(1.0, pan))
        angle = (p_norm + 1.0) * (math.pi / 4.0)
        mix[dst_start:dst_end, 0] += seg * math.cos(angle)
        mix[dst_start:dst_end, 1] += seg * math.sin(angle)

    return _soft_limit_stereo(mix, ceiling_db=-1.0)


def write_score_wav(
    events: Iterable[Any],
    duration_sec: float,
    output_path: Path | str,
    *,
    rate: int = DEFAULT_SAMPLE_RATE,
    sample_root: Path | str | None = None,
) -> dict[str, Any]:
    """Render and atomically write a stereo 24-bit WAV score file."""
    stereo = render_score(events, duration_sec, rate=rate, sample_root=sample_root)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    sf.write(str(tmp), stereo, rate, subtype="PCM_24", format="WAV")
    os.replace(tmp, out)
    resolved_root = _resolve_sample_root(sample_root)
    peak = float(np.max(np.abs(stereo))) if stereo.size else 0.0
    return {
        "output": str(out),
        "rate": rate,
        "frames": int(stereo.shape[0]),
        "duration_sec": round(stereo.shape[0] / float(rate), 4),
        "peak": round(peak, 4),
        "mode": "cc0_sample_library" if resolved_root else "physical_modeling_fallback",
        "sample_root": str(resolved_root) if resolved_root else None,
    }
