#!/usr/bin/env python3
"""Inspect and select local/remote media backends without mutating credentials."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - doctor reports the missing dependency
    yaml = None

from workbench_config import load_backend_profile, load_author_profile, select_audio_backend


ROOT = Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", Path(__file__).resolve().parents[1])).resolve()
WORKBENCH = ROOT / "workbench.yaml"


def expand(value: Any) -> Any:
    if isinstance(value, str):
        # Support shell-style \${NAME:-default} in the checked-in config while
        # keeping secrets in the environment.
        def replace_default(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            return os.environ.get(name, default)

        value = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*):-([^}]*)\}", replace_default, value)
        return os.path.expandvars(os.path.expanduser(value))
    if isinstance(value, dict):
        return {key: expand(item) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item) for item in value]
    return value


def load_config(path: Path | None = None) -> dict[str, Any]:
    if yaml is None:
        raise RuntimeError("PyYAML is required; install it with `python3 -m pip install pyyaml`.")
    _, config = load_backend_profile(profile_path=path, root=ROOT)
    return expand(config)


def torch_devices() -> dict[str, Any]:
    result: dict[str, Any] = {"installed": False, "cuda": False, "mps": False}
    try:
        import torch

        result["installed"] = True
        result["torch"] = torch.__version__
        result["cuda"] = bool(torch.cuda.is_available())
        result["mps"] = bool(torch.backends.mps.is_available())
    except Exception as exc:  # noqa: BLE001 - doctor must remain usable
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


try:
    import httpx as _httpx  # type: ignore[import-not-found]
    HAS_HTTPX = True
except Exception:
    _httpx = None  # type: ignore[assignment]
    HAS_HTTPX = False

try:
    from tenacity import Retrying as _Retrying, stop_after_attempt as _stop_after_attempt, wait_fixed as _wait_fixed  # type: ignore[import-not-found]
    HAS_TENACITY = True
except Exception:
    _Retrying = _stop_after_attempt = _wait_fixed = None  # type: ignore[assignment]
    HAS_TENACITY = False


def endpoint_status(endpoint: str) -> dict[str, Any]:
    if not endpoint:
        return {"state": "not_configured"}
    target_url = endpoint.rstrip("/") + "/system_stats"

    def _probe_once() -> dict[str, Any]:
        if HAS_HTTPX and _httpx is not None:
            resp = _httpx.get(target_url, timeout=3.0, trust_env=False)
            return {"state": "reachable", "http_status": int(resp.status_code)}
        import urllib.request
        with urllib.request.urlopen(target_url, timeout=3) as response:
            return {"state": "reachable", "http_status": response.status}

    try:
        if HAS_TENACITY and _Retrying is not None:
            for attempt in _Retrying(stop=_stop_after_attempt(2), wait=_wait_fixed(0.15), reraise=True):
                with attempt:
                    return _probe_once()
        return _probe_once()
    except Exception as exc:  # noqa: BLE001 - network is optional for local doctor
        return {"state": "unreachable", "error": f"{type(exc).__name__}: {exc}"}


def python_probe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"state": "missing", "path": str(path)}
    try:
        completed = subprocess.run(
            [
                str(path),
                "-c",
                (
                    "import torch; "
                    "print(torch.__version__); "
                    "print('cuda=' + str(bool(torch.cuda.is_available()))); "
                    "print('mps=' + str(bool(torch.backends.mps.is_available())))"
                ),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        lines = completed.stdout.strip().splitlines()
        return {
            "state": "ready",
            "path": str(path),
            "torch": lines[0] if lines else None,
            "cuda": any(line == "cuda=True" for line in lines),
            "mps": any(line == "mps=True" for line in lines),
        }
    except Exception as exc:  # noqa: BLE001 - doctor is diagnostic
        return {"state": "error", "path": str(path), "error": f"{type(exc).__name__}: {exc}"}


def ssh_path_status(host: str, path: str) -> dict[str, Any]:
    if not host:
        return {"state": "not_configured"}
    if shutil.which("ssh") is None:
        return {"state": "unavailable", "error": "ssh was not found"}
    remote_command = (
        f"if test -d {shlex.quote(path)}; "
        "then printf path_ready; else printf path_missing; fi"
    )
    try:
        completed = subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=3",
                host,
                remote_command,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=8,
        )
        return {
            "state": "reachable",
            "host": host,
            "path": path,
            "path_exists": completed.stdout == "path_ready",
        }
    except Exception as exc:  # noqa: BLE001 - remote availability is optional
        return {"state": "unreachable", "host": host, "error": f"{type(exc).__name__}: {exc}"}


def check_backend(name: str, spec: dict[str, Any], kind: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "label": spec.get("label"),
        "mode": spec.get("mode"),
        "capability": spec.get("capability"),
        "selection": spec.get("selection"),
        "default": spec.get("default"),
        "role": spec.get("role"),
        "device": spec.get("device"),
        "workflow": spec.get("workflow"),
        "setup_note": spec.get("setup_note"),
        "runtime_profile": spec.get("runtime_profile"),
        "checks": [],
    }
    if spec.get("kind") == "voxcpm":
        root = Path(spec["root"])
        result["root"] = str(root)
        result["root_exists"] = root.exists()
        result["runtime"] = python_probe(root / ".venv" / "bin" / "python")
    if spec.get("kind") == "voxcpm":
        model_root = Path(spec["model_root"])
        result["model_root"] = str(model_root)
        result["model_exists"] = model_root.exists()
        result["model_files"] = {
            name: (model_root / name).is_file()
            for name in ("config.json", "model.safetensors", "audiovae.pth")
        }
        result["python"] = str(spec.get("python") or (Path(spec["root"]) / ".venv/bin/python"))
        probe = Path(result["python"])
        result["voxcpm_package"] = "ready" if probe.is_file() else "missing"
        if probe.is_file():
            try:
                completed = subprocess.run([str(probe), "-c", "import voxcpm; print('ready')"], check=True, capture_output=True, text=True, timeout=10)
                result["voxcpm_package"] = completed.stdout.strip() or "ready"
            except Exception as exc:  # noqa: BLE001 - doctor remains diagnostic
                result["voxcpm_package"] = {"state": "error", "error": f"{type(exc).__name__}: {exc}"}
    if spec.get("kind", "").startswith("comfyui"):
        result["endpoint"] = spec.get("endpoint")
        result["endpoint_status"] = endpoint_status(spec.get("endpoint", ""))
    return result


def doctor(config: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "torch": torch_devices(),
        "tools": {name: shutil.which(name) for name in ("ffmpeg", "ffprobe", "ssh", "uv", "git")},
        "video": [],
        "audio": [],
        "policy": config.get("policy", {}),
    }
    for name, spec in config.get("video", {}).items():
        data["video"].append(check_backend(name, spec, "video"))
    for name, spec in config.get("audio", {}).items():
        data["audio"].append(check_backend(name, spec, "audio"))
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("list", "doctor", "resolve"), nargs="?", default="doctor")
    parser.add_argument(
        "--profile",
        "--config",
        dest="profile",
        type=Path,
        help="Backend deployment profile; defaults to workbench.yaml active_profiles.media_backends",
    )
    parser.add_argument("--media", choices=("video", "audio"), default="video")
    parser.add_argument("--backend")
    parser.add_argument("--series", help="按目标系列的作者档案选择声音基线")
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args()
    config = load_config(args.profile)
    if args.command == "list":
        output = {
            "profile_id": config.get("profile_id"),
            "video": config.get("video", {}),
            "audio": config.get("audio", {}),
            "policy": config.get("policy", {}),
        }
    elif args.command == "doctor":
        output = doctor(config)
    else:
        if args.media == "audio":
            _, author = load_author_profile(series_id=args.series)
            backend = select_audio_backend(author, config, args.backend)
        else:
            backend = args.backend or config.get("policy", {}).get("default_video")
        choices = config.get(args.media, {})
        if backend not in choices:
            raise SystemExit(
                f"Unknown {args.media} backend {backend!r}; choose: {', '.join(choices)}"
            )
        output = {
            "profile_id": config.get("profile_id"),
            "media": args.media,
            "backend": backend,
            "spec": choices[backend],
        }
    print(json.dumps(output, ensure_ascii=False, indent=2 if args.pretty else None))


if __name__ == "__main__":
    main()
