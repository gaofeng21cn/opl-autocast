#!/usr/bin/env python3
"""Unified TTS Engine Plugin Registry for `tts_daemon.py` (`:18940`).

Provides a single scheduler control plane with isolated, full-blooded engine worker plugins
(each running in its own `.venv` to prevent torch/transformers/nanovllm dependency clashes,
mutually exclusive in GPU VRAM, loaded lazily on demand and auto-unloaded when idle).
Never calls `Path.resolve()` on `.venv/bin/python` symlinks (`os.path.abspath` only).
"""
from __future__ import annotations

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


def _find_script(runtime_root: Path, filename: str) -> Path | None:
    for cand in (runtime_root / filename, SCRIPT_DIR / filename):
        if cand.is_file():
            return cand
    return None


def _candidate_voxcpm_roots() -> list[Path]:
    env_root = os.environ.get("OPL_VOXCPM_ROOT", "").strip()
    out: list[Path] = []
    if env_root:
        out.append(Path(env_root).expanduser())
    home = Path.home()
    out.extend([
        home / "ai/voxcpm-remote.retired-20261227",
        home / "ai/voxcpm-remote",
        home / "ai/voxcpm-test",
    ])
    return out


def _candidate_chatterbox_venvs() -> list[Path]:
    env_venv = os.environ.get("OPL_CHATTERBOX_VENV", "").strip()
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
    env_cache = os.environ.get("OPL_CHATTERBOX_CACHE", "").strip()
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

    if cid == "breeze_tts_2":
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
            env_overrides={},
            supports_multi_worker=True,
        )

    if cid == "voxcpm_2":
        w_py = _find_script(runtime_root, "voxcpm_plugin_worker.py")
        if w_py is None:
            return None
        disable_nano = os.environ.get("OPL_VOXCPM_DISABLE_NANOVLLM", "0").strip().lower() in ("1", "true", "yes", "on")
        steps = int(os.environ.get("OPL_VOXCPM_INFERENCE_TIMESTEPS", "25") or 25)
        max_streams = int(os.environ.get("OPL_VOXCPM_STREAMS_PER_WORKER", "2") or 2)
        for root in _candidate_voxcpm_roots():
            m_root = root / "models/VoxCPM2"
            if not m_root.is_dir():
                continue
            nano_py = Path(os.path.abspath(str(root / ".venv-nanovllm/bin/python")))
            pt_py = Path(os.path.abspath(str(root / ".venv/bin/python")))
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
                        "PYTHONPATH": f"{runtime_root}{os.pathsep}{os.environ.get('PYTHONPATH', '')}".rstrip(os.pathsep),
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
                        "PYTHONPATH": f"{runtime_root}{os.pathsep}{os.environ.get('PYTHONPATH', '')}".rstrip(os.pathsep),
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
                        "PYTHONPATH": f"{runtime_root}{os.pathsep}{os.environ.get('PYTHONPATH', '')}".rstrip(os.pathsep),
                        "HF_HUB_OFFLINE": "1",
                        "TRANSFORMERS_OFFLINE": "1",
                    },
                    supports_multi_worker=False,
                )
        return None

    return None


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
