#!/usr/bin/env python3
"""Unified TTS Engine Plugin Registry for `tts_daemon.py` (`:18940`).

Provides a single scheduler control plane with isolated, full-blooded engine worker plugins
(each running in its own `.venv` to prevent torch/transformers/nanovllm dependency clashes,
mutually exclusive in GPU VRAM, loaded lazily on demand and auto-unloaded when idle).
Never calls `Path.resolve()` on `.venv/bin/python` symlinks (`os.path.abspath` only).
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class EnginePluginSpec:
    plugin_id: str
    worker_script_name: str
    supports_multi_worker: bool = False
    audition_only: bool = False
    aliases: tuple[str, ...] = ()


@dataclass
class ResolvedPluginRuntime:
    plugin_id: str
    variant: str
    venv_py: Path
    worker_py: Path
    model_root: Path | None
    extra_args: tuple[str, ...] = ()
    env_overrides: dict[str, str] = field(default_factory=dict)
    supports_multi_worker: bool = False


ENGINE_PLUGINS: dict[str, EnginePluginSpec] = {
    "breeze_tts_2": EnginePluginSpec(
        plugin_id="breeze_tts_2",
        worker_script_name="tts_worker.py",
        supports_multi_worker=True,
        aliases=("", "auto", "breeze", "breeze-tts-2"),
    ),
    "voxcpm_2": EnginePluginSpec(
        plugin_id="voxcpm_2",
        worker_script_name="voxcpm_plugin_worker.py",
        supports_multi_worker=False,
        aliases=("voxcpm2", "voxcpm"),
    ),
    "chatterbox": EnginePluginSpec(
        plugin_id="chatterbox",
        worker_script_name="chatterbox_plugin_worker.py",
        supports_multi_worker=False,
        aliases=("chatterbox_mtl", "chatterbox-multilingual"),
    ),
}

_ALIAS_MAP: dict[str, str] = {
    spec.plugin_id: spec.plugin_id for spec in ENGINE_PLUGINS.values()
}
for _spec in ENGINE_PLUGINS.values():
    for _al in _spec.aliases:
        _ALIAS_MAP[_al] = _spec.plugin_id


def canonicalize_plugin_id(raw: str | None) -> str:
    """Normalize any engine alias into a canonical plugin id (defaults to `breeze_tts_2`)."""
    val = str(raw or "").strip().lower()
    if val in _ALIAS_MAP:
        return _ALIAS_MAP[val]
    return "breeze_tts_2"


def _is_immutable_code_mode() -> bool:
    for key in ("OPL_TTS_CONTAINERIZED", "OPL_TTS_IMMUTABLE_CODE"):
        if os.environ.get(key, "0").strip().lower() in ("1", "true", "yes", "on"):
            return True
    return False


def _build_plugin_pythonpath(runtime_root: Path) -> str:
    ordered = (SCRIPT_DIR, runtime_root) if _is_immutable_code_mode() else (runtime_root, SCRIPT_DIR)
    parts: list[str] = [str(p) for p in ordered]
    existing = os.environ.get("PYTHONPATH", "").strip()
    if existing:
        parts.append(existing)
    return os.pathsep.join(dict.fromkeys(p for p in parts if p))


def _find_script(runtime_root: Path, filename: str) -> Path | None:
    cands = (SCRIPT_DIR / filename, runtime_root / filename) if _is_immutable_code_mode() else (runtime_root / filename, SCRIPT_DIR / filename)
    for cand in cands:
        if cand.is_file():
            return cand
    return None


def _candidate_voxcpm_roots() -> list[Path]:
    env_root = _v4_cfg_get('voxcpm_root', "").strip()
    out: list[Path] = []
    if env_root:
        out.append(Path(env_root).expanduser())
    home = Path.home()
    out.extend([
        home / "ai/opl-models/voxcpm2",
        home / "ai/voxcpm-remote",
        home / "ai/voxcpm-remote.retired-20261227",
        home / "ai/voxcpm-test",
    ])
    return out


def _candidate_chatterbox_venvs() -> list[Path]:
    env_venv = _v4_cfg_get('chatterbox_venv', "").strip()
    out: list[Path] = []
    if env_venv:
        out.append(Path(env_venv).expanduser())
    home = Path.home()
    out.extend([
        home / "ai/breeze-polyglot-eval/.venv-chatterbox",
        home / "ai/breeze-tts-prod/.venv-chatterbox",
    ])
    return out


def _candidate_chatterbox_cache_dirs() -> list[Path]:
    env_cache = _v4_cfg_get('chatterbox_cache', "").strip()
    out: list[Path] = []
    if env_cache:
        out.append(Path(env_cache).expanduser())
    hf_home = Path(os.environ.get("HF_HOME", str(Path.home() / ".cache/huggingface"))).expanduser()
    out.append(hf_home / "hub/models--ResembleAI--chatterbox")
    out.append(Path.home() / ".cache/huggingface/hub/models--ResembleAI--chatterbox")
    return out


def resolve_plugin_runtime(
    plugin_id: str,
    *,
    runtime_root: Path,
    device: str = "cuda",
    breeze_model_root: Path | None = None,
    breeze_worker_py: Path | None = None,
    breeze_venv_py: Path | None = None,
    max_batch_size: int = 24,
) -> ResolvedPluginRuntime | None:
    """Resolve executable venv, worker script, model root, CLI args, and env for a plugin."""
    cid = canonicalize_plugin_id(plugin_id)
    immutable = _is_immutable_code_mode()
    plugin_pypath = _build_plugin_pythonpath(runtime_root)

    if cid == "breeze_tts_2":
        if immutable and (SCRIPT_DIR / "tts_worker.py").is_file():
            w_py: Path | None = SCRIPT_DIR / "tts_worker.py"
        else:
            w_py = breeze_worker_py if (breeze_worker_py and breeze_worker_py.is_file()) else _find_script(runtime_root, "tts_worker.py")
        v_py = Path(os.path.abspath(str(breeze_venv_py))) if breeze_venv_py else Path(os.path.abspath(str(runtime_root / ".venv/bin/python")))
        m_root = breeze_model_root or (runtime_root / "checkpoints/Breeze-TTS-2")
        if w_py is None or not v_py.is_file():
            return None
        return ResolvedPluginRuntime(
            plugin_id="breeze_tts_2",
            variant="breeze_tts_2",
            venv_py=v_py,
            worker_py=w_py,
            model_root=m_root,
            extra_args=("--max-batch-size", str(max_batch_size)),
            env_overrides={"PYTHONPATH": plugin_pypath} if immutable else {},
            supports_multi_worker=True,
        )

    if cid == "voxcpm_2":
        w_py = _find_script(runtime_root, "voxcpm_plugin_worker.py")
        if w_py is None:
            return None
        disable_nano = _v4_cfg_get('voxcpm_disable_nanovllm', "0").strip().lower() in ("1", "true", "yes", "on")
        steps = int(_v4_cfg_get('voxcpm_inference_timesteps', "25") or 25)
        max_streams = int(_v4_cfg_get('voxcpm_streams_per_worker', "2") or 2)
        env_model_dir = _v4_cfg_get('voxcpm_model_dir', "").strip()
        env_nano_py = _v4_cfg_get('voxcpm_nanovllm_python', "").strip()
        env_legacy_py = _v4_cfg_get('voxcpm_legacy_python', "").strip()

        if env_model_dir:
            m_override = Path(env_model_dir).expanduser()
            if m_override.is_dir():
                if (not disable_nano) and device.startswith("cuda") and env_nano_py:
                    nano_ov = Path(os.path.abspath(os.path.expanduser(env_nano_py)))
                    if nano_ov.is_file():
                        return ResolvedPluginRuntime(
                            plugin_id="voxcpm_2",
                            variant="nano_vllm",
                            venv_py=nano_ov,
                            worker_py=w_py,
                            model_root=m_override,
                            extra_args=(
                                "--backend", "nano_vllm",
                                "--inference-timesteps", str(steps),
                                "--max-streams", str(max_streams),
                            ),
                            env_overrides={
                                "PYTHONPATH": plugin_pypath,
                                "OPL_VOXCPM_ROOT": str(m_override.parent.parent if m_override.parent.name == "models" else m_override.parent),
                                "OPL_NANOVLLM_INFERENCE_TIMESTEPS": str(steps),
                            },
                            supports_multi_worker=False,
                        )
                if env_legacy_py:
                    pt_ov = Path(os.path.abspath(os.path.expanduser(env_legacy_py)))
                    if pt_ov.is_file():
                        return ResolvedPluginRuntime(
                            plugin_id="voxcpm_2",
                            variant="pytorch_legacy",
                            venv_py=pt_ov,
                            worker_py=w_py,
                            model_root=m_override,
                            extra_args=(
                                "--backend", "pytorch_legacy",
                                "--inference-timesteps", str(steps),
                                "--max-streams", "1",
                            ),
                            env_overrides={
                                "PYTHONPATH": plugin_pypath,
                                "OPL_VOXCPM_ROOT": str(m_override.parent.parent if m_override.parent.name == "models" else m_override.parent),
                            },
                            supports_multi_worker=False,
                        )

        for root in _candidate_voxcpm_roots():
            m_root = Path(env_model_dir).expanduser() if env_model_dir else (
                (root / "VoxCPM2") if (root / "VoxCPM2").is_dir() else (root / "models/VoxCPM2")
            )
            if not m_root.is_dir():
                continue
            nano_py = Path(os.path.abspath(os.path.expanduser(env_nano_py))) if env_nano_py else Path(os.path.abspath(str(root / ".venv-nanovllm/bin/python")))
            pt_py = Path(os.path.abspath(os.path.expanduser(env_legacy_py))) if env_legacy_py else Path(os.path.abspath(str(root / ".venv/bin/python")))
            if (not disable_nano) and device.startswith("cuda") and nano_py.is_file():
                return ResolvedPluginRuntime(
                    plugin_id="voxcpm_2",
                    variant="nano_vllm",
                    venv_py=nano_py,
                    worker_py=w_py,
                    model_root=m_root,
                    extra_args=(
                        "--backend", "nano_vllm",
                        "--inference-timesteps", str(steps),
                        "--max-streams", str(max_streams),
                    ),
                    env_overrides={
                        "PYTHONPATH": plugin_pypath,
                        "OPL_VOXCPM_ROOT": str(root),
                        "OPL_NANOVLLM_INFERENCE_TIMESTEPS": str(steps),
                    },
                    supports_multi_worker=False,
                )
            if pt_py.is_file():
                return ResolvedPluginRuntime(
                    plugin_id="voxcpm_2",
                    variant="pytorch_legacy",
                    venv_py=pt_py,
                    worker_py=w_py,
                    model_root=m_root,
                    extra_args=(
                        "--backend", "pytorch_legacy",
                        "--inference-timesteps", str(steps),
                        "--max-streams", "1",
                    ),
                    env_overrides={
                        "PYTHONPATH": plugin_pypath,
                        "OPL_VOXCPM_ROOT": str(root),
                    },
                    supports_multi_worker=False,
                )
        return None

    if cid == "chatterbox":
        w_py = _find_script(runtime_root, "chatterbox_plugin_worker.py")
        if w_py is None:
            return None
        cache_dir = next((d for d in _candidate_chatterbox_cache_dirs() if d.is_dir() and (d / "snapshots").is_dir()), None)
        if cache_dir is None:
            return None
        for venv_dir in _candidate_chatterbox_venvs():
            v_py = Path(os.path.abspath(str(venv_dir / "bin/python")))
            if v_py.is_file():
                return ResolvedPluginRuntime(
                    plugin_id="chatterbox",
                    variant="chatterbox_mtl",
                    venv_py=v_py,
                    worker_py=w_py,
                    model_root=cache_dir,
                    extra_args=(),
                    env_overrides={
                        "PYTHONPATH": plugin_pypath,
                        "HF_HUB_OFFLINE": "1",
                        "TRANSFORMERS_OFFLINE": "1",
                    },
                    supports_multi_worker=False,
                )
        return None

    return None


def _infer_host_gender(author_voice: dict[str, Any] | None, style_profile: dict[str, Any] | None = None) -> str:
    for src in (style_profile or {}, author_voice or {}):
        raw_g = str(src.get("gender") or "").strip().lower()
        if raw_g in ("female", "woman", "f"):
            return "female"
        if raw_g in ("male", "man", "m"):
            return "male"
    text_probe = " ".join(
        str((src or {}).get("direction") or "") + " " + str((src or {}).get("instruction") or "")
        for src in (style_profile, author_voice)
    ).lower()
    if any(tok in text_probe for tok in ("female", "woman", "mezzo", "soprano", "女医生", "女声", "女性")):
        return "female"
    return "male"


def _is_forbidden_synthetic_anchor_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return any(tok in low for tok in ("_guide", "primer", "anchor_v", "cantonese_anchor"))


def resolve_unified_language_route(
    target_lang: str | None,
    *,
    author_voice: dict[str, Any],
    style_profile: dict[str, Any] | None = None,
    author_assets_dir: Path | None = None,
    allow_refonly_fallback: bool = False,
) -> dict[str, Any]:
    """Host-agnostic authoritative 4-route multilingual TTS policy (2026-12-28).

    Routes ANY host (Dr. Mie, Traveling Anthropologist, or future zero-boilerplate hosts):
      - `zh` / `cmn`  -> `breeze_tts_2` (1st-gen studio-dry Mandarin anchor & brand pair)
      - `en`          -> `breeze_tts_2` (`cross_lingual_edit`, `cfg=4.0`, gender-matched native English instruction)
      - `yue`         -> `voxcpm_2` (`nano_vllm`, 25 steps, `cfg=1.82`, Dual-Slot Separation:
                          Slot 1 = warmest 1st-gen human storyteller anchor,
                          Slot 2 = auto-discovered `yue_prosody_primer_*_warm_v*.wav` + `.txt` sidecar)
      - `ja/fr/es/ar` & 30+ others -> `breeze_tts_2` host envelope delegating beats to `polyglot_seedvc`
                                      (`Edge-TTS >= 7.4.3` + `Seed-VC DiT` 48 kHz timbre transfer)
    """
    raw_lang = str(target_lang or "zh").strip().lower().replace("_", "-")
    prim = "zh" if raw_lang in ("", "cmn") else ("yue" if raw_lang in ("yue", "zh-yue", "cantonese") else raw_lang.split("-", 1)[0])
    gender = _infer_host_gender(author_voice, style_profile)
    base_ref = str((style_profile or {}).get("reference_audio") or author_voice.get("reference_audio") or "").strip()

    if prim == "zh":
        return {"route": "zh_mandarin_breeze", "tts_backend": "breeze_tts_2", "gender": gender}

    if prim == "en":
        default_en_ins = (
            "Warm, articulate female physician narrator, fluent natural native English pronunciation, crisp mezzo-soprano"
            if gender == "female"
            else "Warm, articulate male documentary host, fluent natural native English pronunciation, crisp baritone"
        )
        return {
            "route": "en_breeze_xling",
            "tts_backend": "breeze_tts_2",
            "synthesis_mode": "cross_lingual_edit",
            "guidance_scale": 4.0,
            "instruction": default_en_ins,
            "gender": gender,
            "gap_seconds": 0.30,
        }

    if prim == "yue":
        slot1_ref = base_ref
        if author_assets_dir and author_assets_dir.is_dir():
            # Prefer host's warmest 1st-gen studio-dry storyteller anchor for Cantonese chest resonance
            story_cands = [
                p for p in sorted(author_assets_dir.glob("breeze_*_01_storyteller*.wav"))
                if p.is_file() and not _is_forbidden_synthetic_anchor_name(p.name)
            ]
            if story_cands:
                slot1_ref = str(story_cands[0])
        primer_wav = ""
        primer_txt = ""
        if author_assets_dir and author_assets_dir.is_dir():
            primer_cands = sorted(author_assets_dir.glob("yue_prosody_primer_*_warm_v*.wav"))
            if primer_cands:
                pw = primer_cands[-1]
                sidecar = pw.with_suffix(".txt")
                if sidecar.is_file():
                    pt_val = sidecar.read_text(encoding="utf-8").strip()
                    if pt_val:
                        primer_wav = str(pw)
                        primer_txt = pt_val
        if primer_wav and primer_txt:
            return {
                "route": "yue_voxcpm2_dual_slot_warm",
                "tts_backend": "voxcpm_2",
                "reference_audio": slot1_ref,
                "prompt_wav_path": primer_wav,
                "prompt_text": primer_txt,
                "disable_direction_prefix": True,
                "rolling_beat_continuation": True,
                "auto_lang_continuation": True,
                "inference_timesteps": 25,
                "cfg_value": 1.82,
                "best_of_n": 1,
                "gap_seconds": 0.34,
                "gender": gender,
            }
        if not allow_refonly_fallback and os.environ.get("OPL_ALLOW_YUE_REFONLY_FALLBACK", "0").strip() != "1":
            raise FileNotFoundError(
                f"粤语双槽语音缺少 Slot 2 韵律引子 yue_prosody_primer_*_warm_v*.wav 或 .txt sidecar（dir={author_assets_dir}）；"
                "严禁静默回落单槽普通话锚点。如需引导期初始化兜底，请显式设置 OPL_ALLOW_YUE_REFONLY_FALLBACK=1"
            )
        fallback_dir = (
            "沉稳温润的中低音广州女医生，地道广州白话，温和笃定慢声细语，胸腔共鸣厚实，自然口语聊天"
            if gender == "female"
            else "沉稳温厚的广州男声讲地道粤语，低沉有磁性的纪录片说书男中音，胸腔共鸣厚实，语速平缓自然，似真人面对面倾计"
        )
        return {
            "route": "yue_voxcpm2_refonly_warm_fallback",
            "tts_backend": "voxcpm_2",
            "reference_audio": slot1_ref,
            "prompt_wav_path": "",
            "prompt_text": "",
            "direction": fallback_dir,
            "disable_direction_prefix": False,
            "rolling_beat_continuation": True,
            "auto_lang_continuation": True,
            "inference_timesteps": 25,
            "cfg_value": 1.82,
            "best_of_n": 1,
            "gap_seconds": 0.34,
            "gender": gender,
        }

    return {
        "route": "polyglot_seedvc_48k",
        "tts_backend": "breeze_tts_2",
        "delegated_plugin": "polyglot_seedvc",
        "gender": gender,
        "gap_seconds": 0.30,
    }


def probe_plugins_readiness(
    runtime_root: Path,
    *,
    device: str = "cuda",
    breeze_model_root: Path | None = None,
    breeze_worker_py: Path | None = None,
    breeze_venv_py: Path | None = None,
    polyglot_ready: bool = False,
) -> dict[str, dict[str, Any]]:
    """Return non-blocking readiness descriptors for every registered engine plugin."""
    out: dict[str, dict[str, Any]] = {}
    for pid in ("breeze_tts_2", "voxcpm_2", "chatterbox"):
        spec = resolve_plugin_runtime(
            pid,
            runtime_root=runtime_root,
            device=device,
            breeze_model_root=breeze_model_root,
            breeze_worker_py=breeze_worker_py,
            breeze_venv_py=breeze_venv_py,
        )
        out[pid] = {
            "ready": spec is not None,
            "variant": spec.variant if spec else None,
            "supports_multi_worker": bool(spec.supports_multi_worker) if spec else False,
            "worker_py": spec.worker_py.name if spec else ENGINE_PLUGINS[pid].worker_script_name,
            **({"experimental": True} if pid == "chatterbox" else {}),
        }
    out["polyglot_seedvc"] = {
        "ready": bool(polyglot_ready),
        "variant": "edge_seedvc_dit" if polyglot_ready else None,
        "supports_multi_worker": False,
        "audition_only": False,
    }
    return out
