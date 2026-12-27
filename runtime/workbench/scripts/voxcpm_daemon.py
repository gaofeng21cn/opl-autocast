#!/usr/bin/env python3
"""Persistent lazy-loading VoxCPM2 HTTP daemon with multi-worker CUDA/MPS isolation,
self-describing runtime manifest SHA-256 verification, isolated non-blocking `/healthz`
lightweight thread, controlled LAN/Tailscale IP guard, and auto VRAM/MPS yield.

Design invariants:
- The FastAPI parent process holds ZERO GPU/MPS model memory.
- Up to `--workers N` isolated `voxcpm_worker.py --daemon-worker` subprocesses spawn lazily on demand,
  each owning its own compiled graphs and 8-entry `prompt_cache` LRU (0.00s reference reload).
- `/healthz` is isolated onto a dedicated lightweight background refresh thread (`voxcpm-healthz-light`)
  with ZERO shared lock with inference or model loading, and served directly at the raw ASGI top layer
  in `< 1ms` without touching FastAPI's worker threadpool or spawning `nvidia-smi` on the request path.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures as _cf
import hashlib
import io
import ipaddress
import json
import os
import pathlib
import queue
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
import uvicorn

try:
    import pynvml as _pynvml  # type: ignore[import-not-found]
    HAS_PYNVML = True
except Exception:
    _pynvml = None  # type: ignore[assignment]
    HAS_PYNVML = False
_NVML_INITIALIZED = False

try:
    from packaging.version import InvalidVersion as _InvalidVersion, Version as _PkgVersion  # type: ignore[import-not-found]
    HAS_PACKAGING = True
except Exception:
    _InvalidVersion = ValueError  # type: ignore[assignment,misc]
    _PkgVersion = None  # type: ignore[assignment]
    HAS_PACKAGING = False

try:
    import _opl_audio_codec as _audio_codec  # type: ignore
except Exception:
    _audio_codec = None  # type: ignore

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import tts_backends as _tts_backends  # noqa: E402

WORKER_RUNTIME_FILES: tuple[str, ...] = (
    "voxcpm_worker.py",
    "voxcpm_daemon.py",
    "tts_backends.py",
    "_opl_audio_codec.py",
    "one_take_continuity.py",
    "chinese_prosody_lexicon.py",
    "narration_text_guard.py",
    "voice_noise_guard.py",
    "brand_rules.py",
    "brand_pronunciation_gate.py",
)

_TAILSCALE_NET = ipaddress.IPv4Network((bytes([100, 64, 0, 0]), 10))


def is_trusted_lan_client_ip(host_str: str | None) -> bool:
    if not host_str:
        return True
    if host_str in ("testclient", "localhost"):
        return True
    try:
        addr = ipaddress.ip_address(host_str.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback or addr.is_private or addr.is_link_local:
        return True
    if isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_NET:
        return True
    return False


def _encode_wav_to_flac_bytes(wav_path: pathlib.Path) -> bytes:
    if _audio_codec is not None:
        return _audio_codec.wav_file_to_flac_bytes(wav_path)
    import soundfile as sf  # type: ignore

    data, sr = sf.read(str(wav_path), dtype="int16")
    buf = io.BytesIO()
    sf.write(buf, data, sr, format="FLAC", subtype="PCM_16")
    return buf.getvalue()


APP = FastAPI(title="opl-voxcpm-daemon", version="1.7.0")
_GPU_TELEMETRY_LOCK = threading.Lock()
_GPU_TELEMETRY_CACHE: dict[str, Any] = {"ts": 0.0, "owned": frozenset(), "data": None}
_HOST_VITALS_LOCK = threading.Lock()
_HOST_VITALS_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_MANIFEST_LOCK = threading.Lock()
_MANIFEST_CACHE: dict[str, Any] = {"sig": None, "files": {}, "anchors": {}, "digest": ""}
_SUB_ENGINES_LOCK = threading.Lock()
_SUB_ENGINES_CACHE: dict[str, tuple[int, int, dict[str, str]]] = {}


def parse_semver_tuple(raw: Any) -> tuple[int, int, int]:
    text = str(raw or "0.0.0").strip()
    if HAS_PACKAGING and _PkgVersion is not None and text:
        try:
            rel = _PkgVersion(text.lstrip("vV")).release
            return (
                int(rel[0]) if len(rel) > 0 else 0,
                int(rel[1]) if len(rel) > 1 else 0,
                int(rel[2]) if len(rel) > 2 else 0,
            )
        except _InvalidVersion:
            pass
    import re as _re

    nums = [int(x) for x in _re.findall(r"\d+", text)[:3]]
    return (
        nums[0] if len(nums) > 0 else 0,
        nums[1] if len(nums) > 1 else 0,
        nums[2] if len(nums) > 2 else 0,
    )


def _load_worker_sub_engines(runtime_root: pathlib.Path) -> dict[str, str]:
    env_p = os.environ.get("OPL_WORKER_SUB_ENGINES_PATH", "").strip()
    cands = [
        *([pathlib.Path(env_p).expanduser()] if env_p else []),
        runtime_root / "worker_sub_engines.json",
        SCRIPT_DIR.parent / "worker_sub_engines.json",
    ]
    target = next((p for p in cands if p.is_file()), None)
    if target is None:
        return {}
    try:
        st = target.stat()
    except OSError:
        return {}
    ck = str(target.resolve())
    with _SUB_ENGINES_LOCK:
        hit = _SUB_ENGINES_CACHE.get(ck)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return dict(hit[2])
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    src = doc.get("sub_engines") if isinstance(doc, dict) and isinstance(doc.get("sub_engines"), dict) else doc
    if not isinstance(src, dict):
        return {}
    out = {
        str(k).strip(): str(v).strip()
        for k, v in src.items()
        if str(k).strip() not in ("", "schema", "production_edition", "updated_at") and isinstance(v, str) and v.strip()
    }
    with _SUB_ENGINES_LOCK:
        _SUB_ENGINES_CACHE[ck] = (st.st_mtime_ns, st.st_size, dict(out))
    return out


def check_version_fencing(have: dict[str, str], required: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(required, dict) or not required:
        return []
    lagging: list[dict[str, Any]] = []
    for raw_k, raw_req in required.items():
        eng = str(raw_k or "").strip()
        req_v = str(raw_req or "").strip()
        if not eng or not req_v:
            continue
        have_v = have.get(eng)
        if have_v is None and ":" in eng:
            have_v = have.get(eng.split(":", 1)[0])
        if not have_v or parse_semver_tuple(have_v) < parse_semver_tuple(req_v):
            lagging.append({"engine": eng, "required": req_v, "worker": have_v})
    return lagging


def _is_wsl2_dxg() -> bool:
    if pathlib.Path("/dev/dxg").exists():
        return True
    try:
        return "microsoft" in os.uname().release.lower()
    except AttributeError:
        return False


def _normalize_venv_py(path_val: pathlib.Path | None) -> pathlib.Path | None:
    """Keep venv symlink path intact via abspath so Python resolves pyvenv.cfg/site-packages properly."""
    if path_val is None:
        return None
    return pathlib.Path(os.path.abspath(str(path_val.expanduser())))


def _detect_default_device() -> str:
    if sys.platform == "darwin":
        return "mps"
    return "cuda"


def _compute_runtime_manifest(
    runtime_root: pathlib.Path,
) -> tuple[dict[str, str | None], dict[str, str], str]:
    script_dir = pathlib.Path(__file__).resolve().parent
    sig_items: list[tuple[str, int, int]] = []
    resolved_paths: dict[str, pathlib.Path | None] = {}
    for fname in WORKER_RUNTIME_FILES:
        cand = runtime_root / fname
        if not cand.is_file():
            alt = script_dir / fname
            cand = alt if alt.is_file() else cand
        if cand.is_file():
            st = cand.stat()
            sig_items.append((fname, int(st.st_size), int(st.st_mtime_ns)))
            resolved_paths[fname] = cand
        else:
            sig_items.append((fname, -1, -1))
            resolved_paths[fname] = None

    anchor_paths: list[pathlib.Path] = []
    if runtime_root.is_dir():
        for wp in sorted(runtime_root.glob("*.wav")):
            if wp.is_file():
                wst = wp.stat()
                sig_items.append((f"wav:{wp.name}", int(wst.st_size), int(wst.st_mtime_ns)))
                anchor_paths.append(wp)

    sig = tuple(sig_items)
    with _MANIFEST_LOCK:
        if _MANIFEST_CACHE.get("sig") == sig and _MANIFEST_CACHE.get("digest"):
            return (
                dict(_MANIFEST_CACHE["files"]),
                dict(_MANIFEST_CACHE["anchors"]),
                str(_MANIFEST_CACHE["digest"]),
            )

    files_sha: dict[str, str | None] = {}
    agg = hashlib.sha256()
    for fname in WORKER_RUNTIME_FILES:
        fp = resolved_paths[fname]
        if fp is not None and fp.is_file():
            h = hashlib.sha256(fp.read_bytes()).hexdigest()
            files_sha[fname] = h
            agg.update(f"{fname}:{h}\n".encode("utf-8"))
        else:
            files_sha[fname] = None
            agg.update(f"{fname}:MISSING\n".encode("utf-8"))

    anchors_sha: dict[str, str] = {}
    for wp in anchor_paths:
        ah = hashlib.sha256(wp.read_bytes()).hexdigest()
        anchors_sha[wp.name] = ah
        agg.update(f"anchor:{wp.name}:{ah}\n".encode("utf-8"))

    manifest_sha = agg.hexdigest()
    with _MANIFEST_LOCK:
        _MANIFEST_CACHE["sig"] = sig
        _MANIFEST_CACHE["files"] = dict(files_sha)
        _MANIFEST_CACHE["anchors"] = dict(anchors_sha)
        _MANIFEST_CACHE["digest"] = manifest_sha
    return files_sha, anchors_sha, manifest_sha


def _query_host_vitals(*, min_interval_sec: float = 20.0) -> dict[str, Any]:
    now_m = time.monotonic()
    with _HOST_VITALS_LOCK:
        cached = _HOST_VITALS_CACHE.get("data")
        if isinstance(cached, dict) and (now_m - float(_HOST_VITALS_CACHE.get("ts") or 0.0)) < min_interval_sec:
            return dict(cached)

    load1 = 0.0
    try:
        load1 = round(float(os.getloadavg()[0]), 2)
    except Exception:
        load1 = 0.0

    mem_used_gib = 0.0
    mem_total_gib = 0.0
    if sys.platform == "darwin":
        try:
            tot_b = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip())
            mem_total_gib = round(tot_b / (1024**3), 1)
            vm_out = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=2)
            page_sz = 16384
            for ln in vm_out.splitlines():
                if "page size of" in ln:
                    toks = [t for t in ln.split() if t.isdigit()]
                    if toks:
                        page_sz = int(toks[0])
            pages: dict[str, int] = {}
            for ln in vm_out.splitlines():
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    v_clean = v.strip().rstrip(".")
                    if v_clean.isdigit():
                        pages[k.strip()] = int(v_clean)
            used_pages = (
                pages.get("Pages active", 0)
                + pages.get("Pages wired down", 0)
                + pages.get("Pages occupied by compressor", 0)
            )
            mem_used_gib = round((used_pages * page_sz) / (1024**3), 1)
        except Exception:
            pass
    else:
        try:
            mi: dict[str, int] = {}
            for ln in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    num = v.strip().split()[0]
                    if num.isdigit():
                        mi[k.strip()] = int(num)
            tot_kb = mi.get("MemTotal", 0)
            avail_kb = mi.get("MemAvailable", 0)
            if tot_kb > 0:
                mem_total_gib = round(tot_kb / (1024 * 1024), 1)
                mem_used_gib = round(max(0, tot_kb - avail_kb) / (1024 * 1024), 1)
        except Exception:
            pass

    games: list[str] = []
    win_idle_sec = 99999
    if _is_wsl2_dxg():
        tl_bin = pathlib.Path("/mnt/c/Windows/System32/tasklist.exe")
        if tl_bin.is_file():
            try:
                tl = subprocess.run([str(tl_bin), "/NH"], capture_output=True, text=True, timeout=3, check=False)
                low = tl.stdout.lower()
                for g in (
                    "playnite.fullscreenapp.exe",
                    "cyberpunk2077.exe",
                    "b1-win64-shipping.exe",
                    "eldenring.exe",
                    "baldur.exe",
                    "cs2.exe",
                    "dota2.exe",
                    "starfield.exe",
                    "helldivers2.exe",
                    "monsterhunter",
                ):
                    if g in low:
                        games.append(g)
            except Exception:
                pass

    out = {
        "cpu_load1": load1,
        "mem_used_gib": mem_used_gib,
        "mem_total_gib": mem_total_gib,
        "games": games,
        "win_idle_sec": 0 if games else win_idle_sec,
    }
    with _HOST_VITALS_LOCK:
        _HOST_VITALS_CACHE["ts"] = time.monotonic()
        _HOST_VITALS_CACHE["data"] = dict(out)
    return out


def _expand_owned_with_descendants(owned_pids: set[int]) -> set[int]:
    """Include child GPU engine processes (e.g. `nanovllm_voxcpm` spawned worker) in `owned_pids`."""
    if not owned_pids:
        return set()
    expanded = set(owned_pids)
    proc_dir = pathlib.Path("/proc")
    if proc_dir.is_dir():
        children_by_ppid: dict[int, list[int]] = {}
        try:
            for entry in os.scandir(proc_dir):
                if not entry.name.isdigit():
                    continue
                pid_i = int(entry.name)
                try:
                    stat_txt = (proc_dir / entry.name / "stat").read_text(encoding="utf-8", errors="ignore")
                    rparen = stat_txt.rfind(")")
                    if rparen > 0:
                        fields = stat_txt[rparen + 2 :].split()
                        if len(fields) >= 2 and fields[1].isdigit():
                            children_by_ppid.setdefault(int(fields[1]), []).append(pid_i)
                except OSError:
                    continue
            frontier = list(owned_pids)
            while frontier:
                cur = frontier.pop()
                for ch in children_by_ppid.get(cur, ()):
                    if ch not in expanded:
                        expanded.add(ch)
                        frontier.append(ch)
        except OSError:
            pass
    return expanded


def _query_gpu_telemetry(device: str, owned_pids: set[int], *, min_interval_sec: float = 25.0) -> dict[str, Any]:
    if device == "mps":
        vitals = _query_host_vitals(min_interval_sec=min_interval_sec)
        tot_mib = int(round(float(vitals.get("mem_total_gib") or 64.0) * 1024))
        used_mib = int(round(float(vitals.get("mem_used_gib") or 0.0) * 1024))
        chip_name = "Apple Silicon MPS"
        try:
            chip_name = subprocess.check_output(
                ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=2
            ).strip() + " MPS"
        except Exception:
            pass
        return {
            "gpu_name": chip_name,
            "temp_c": 0,
            "gpu_util_pct": 0,
            "total_vram_mib": tot_mib,
            "used_vram_mib": used_mib,
            "worker_vram_mib": 4800 * len(owned_pids),
            "foreign_vram_mib": 0,
        }

    now_m = time.monotonic()
    owned_tree = _expand_owned_with_descendants(owned_pids)
    owned_key = frozenset(owned_tree)
    with _GPU_TELEMETRY_LOCK:
        cached = _GPU_TELEMETRY_CACHE.get("data")
        age = now_m - float(_GPU_TELEMETRY_CACHE.get("ts") or 0.0)
        eff_ttl = min_interval_sec if owned_tree else max(min_interval_sec, 45.0)
        if isinstance(cached, dict) and age < eff_ttl and _GPU_TELEMETRY_CACHE.get("owned") == owned_key:
            return dict(cached)
    info: dict[str, Any] = {
        "gpu_name": None,
        "temp_c": 0,
        "gpu_util_pct": 0,
        "total_vram_mib": 0,
        "used_vram_mib": 0,
        "worker_vram_mib": 0,
        "foreign_vram_mib": 0,
    }
    global _NVML_INITIALIZED
    if HAS_PYNVML and _pynvml is not None and not _is_wsl2_dxg() and os.environ.get("OPL_DISABLE_PYNVML") != "1":
        try:
            if not _NVML_INITIALIZED:
                _pynvml.nvmlInit()
                _NVML_INITIALIZED = True
            handle = _pynvml.nvmlDeviceGetHandleByIndex(0)
            g_name = _pynvml.nvmlDeviceGetName(handle)
            info["gpu_name"] = g_name.decode("utf-8", errors="replace") if isinstance(g_name, bytes) else str(g_name)
            info["temp_c"] = int(_pynvml.nvmlDeviceGetTemperature(handle, _pynvml.NVML_TEMPERATURE_GPU))
            mem_info = _pynvml.nvmlDeviceGetMemoryInfo(handle)
            info["total_vram_mib"] = int(mem_info.total // (1024 * 1024))
            info["used_vram_mib"] = int(mem_info.used // (1024 * 1024))
            try:
                util = _pynvml.nvmlDeviceGetUtilizationRates(handle)
                info["gpu_util_pct"] = int(util.gpu)
            except Exception:
                pass
            worker_mib = 0
            foreign_mib = 0
            try:
                procs = _pynvml.nvmlDeviceGetComputeRunningProcesses(handle) or []
                for pr in procs:
                    pmem = int((getattr(pr, "usedGpuMemory", 0) or 0) // (1024 * 1024))
                    if int(pr.pid) in owned_tree:
                        worker_mib += pmem
                    else:
                        foreign_mib += pmem
                info["worker_vram_mib"] = worker_mib
                info["foreign_vram_mib"] = foreign_mib
            except Exception:
                info["foreign_vram_mib"] = max(0, info["used_vram_mib"] - info["worker_vram_mib"])
            with _GPU_TELEMETRY_LOCK:
                _GPU_TELEMETRY_CACHE["ts"] = time.monotonic()
                _GPU_TELEMETRY_CACHE["owned"] = owned_key
                _GPU_TELEMETRY_CACHE["data"] = dict(info)
            return info
        except Exception:
            pass
    try:
        r = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,temperature.gpu,memory.used,memory.total,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            parts = [p.strip() for p in r.stdout.splitlines()[0].split(",")]
            info["gpu_name"] = parts[0]
            if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit():
                info["temp_c"] = int(float(parts[1]))
            if len(parts) > 2 and parts[2].replace(".", "", 1).isdigit():
                info["used_vram_mib"] = int(float(parts[2]))
            if len(parts) > 3 and parts[3].replace(".", "", 1).isdigit():
                info["total_vram_mib"] = int(float(parts[3]))
            if len(parts) > 4 and parts[4].replace(".", "", 1).isdigit():
                info["gpu_util_pct"] = int(float(parts[4]))
    except Exception:
        return info

    try:
        ra = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        worker_mib = 0
        foreign_mib = 0
        if ra.returncode == 0:
            for ln in ra.stdout.splitlines():
                cols = [c.strip() for c in ln.split(",")]
                if len(cols) < 2 or not cols[0].isdigit():
                    continue
                pid = int(cols[0])
                mem = int(float(cols[1])) if cols[1].replace(".", "", 1).isdigit() else 0
                if pid in owned_tree:
                    worker_mib += mem
                else:
                    foreign_mib += mem
        info["worker_vram_mib"] = worker_mib
        info["foreign_vram_mib"] = foreign_mib
    except Exception:
        info["foreign_vram_mib"] = max(0, info["used_vram_mib"] - info["worker_vram_mib"])
    with _GPU_TELEMETRY_LOCK:
        _GPU_TELEMETRY_CACHE["ts"] = time.monotonic()
        _GPU_TELEMETRY_CACHE["owned"] = owned_key
        _GPU_TELEMETRY_CACHE["data"] = dict(info)
    return info


class WorkerSlot:
    """Single persistent `voxcpm_worker.py --daemon-worker` subprocess supporting async `req_id` stream multiplexing."""

    def __init__(
        self,
        slot_id: int,
        proc: subprocess.Popen[str],
        manifest_sha256: str = "",
        *,
        max_streams: int = 1,
    ) -> None:
        self.slot_id = slot_id
        self.proc = proc
        self.manifest_sha256 = manifest_sha256
        self.max_streams = max(1, int(max_streams))
        self.inflight = 0
        self.draining = False
        self.initializing = False
        self.last_used = time.monotonic()
        self.ready_info: dict[str, Any] = {}
        self.io_lock = threading.Lock()
        self._router_lock = threading.Lock()
        self._pending: dict[str, queue.Queue[dict[str, Any] | BaseException]] = {}
        self._reader_started = False
        self._reader_thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        return self.inflight > 0

    @busy.setter
    def busy(self, val: bool) -> None:
        if val:
            if self.inflight <= 0:
                self.inflight = 1
        else:
            self.inflight = 0

    @property
    def pid(self) -> int:
        return int(self.proc.pid)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def start_stdout_router(self) -> None:
        with self._router_lock:
            if self._reader_started:
                return
            self._reader_started = True
            self._reader_thread = threading.Thread(
                target=self._stdout_router_loop,
                name=f"voxcpm-slot-{self.slot_id}-router",
                daemon=True,
            )
            self._reader_thread.start()

    def _stdout_router_loop(self) -> None:
        stdout = self.proc.stdout
        if stdout is None:
            return
        while True:
            try:
                line = stdout.readline()
            except Exception as exc:
                self._fail_all_pending(RuntimeError(f"worker slot {self.slot_id} stdout read error: {exc!r}"))
                return
            if not line:
                self._fail_all_pending(RuntimeError(f"worker slot {self.slot_id} EOF"))
                return
            raw = line.strip()
            if not raw:
                continue
            try:
                doc = json.loads(raw)
            except Exception as exc:
                print(f"[voxcpm-daemon slot-{self.slot_id}] bad worker JSON frame: {exc!r}", flush=True)
                continue
            rid = str(doc.get("req_id") or "")
            wait_q: queue.Queue[dict[str, Any] | BaseException] | None = None
            with self._router_lock:
                if rid and rid in self._pending:
                    wait_q = self._pending.pop(rid)
                elif not rid and len(self._pending) == 1:
                    # Backwards-compatible routing for legacy single-stream test mocks omitting `req_id`.
                    _sole_k, wait_q = next(iter(self._pending.items()))
                    self._pending.pop(_sole_k, None)
            if wait_q is not None:
                wait_q.put(doc)

    def _fail_all_pending(self, err: BaseException) -> None:
        with self._router_lock:
            waiters = list(self._pending.values())
            self._pending.clear()
        for wq in waiters:
            try:
                wq.put_nowait(err)
            except queue.Full:
                pass

    def send_and_recv(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        if not self.alive() or self.proc.stdin is None or self.proc.stdout is None:
            raise RuntimeError(f"worker slot {self.slot_id} dead")
        self.start_stdout_router()
        req_id = str(payload.get("req_id") or uuid.uuid4().hex[:12])
        wire_payload = dict(payload)
        wire_payload["req_id"] = req_id
        res_q: queue.Queue[dict[str, Any] | BaseException] = queue.Queue(maxsize=1)
        with self._router_lock:
            self._pending[req_id] = res_q
        try:
            encoded = json.dumps(wire_payload, ensure_ascii=False) + "\n"
            with self.io_lock:
                if not self.alive() or self.proc.stdin is None:
                    raise RuntimeError(f"worker slot {self.slot_id} dead")
                self.proc.stdin.write(encoded)
                self.proc.stdin.flush()
            try:
                res = res_q.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError(f"worker slot {self.slot_id} timed out after {timeout:.0f}s") from exc
            if isinstance(res, BaseException):
                raise res
            return res
        finally:
            with self._router_lock:
                self._pending.pop(req_id, None)

    def terminate(self, grace_sec: float = 2.5) -> None:
        if not self.alive():
            return
        try:
            with self.io_lock:
                if self.proc.stdin and not self.proc.stdin.closed:
                    self.proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                    self.proc.stdin.flush()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=grace_sec)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=2.0)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=2.0)
        except Exception:
            pass


def _resolve_configured_inference_timesteps(device: str, effective_backend: str) -> int:
    """Resolve effective VoxCPM2 diffusion steps (CUDA defaults to 25, MPS defaults to 10)."""
    default_steps = 25 if str(device or "").startswith("cuda") else 10
    if effective_backend == "nano_vllm":
        raw = os.environ.get("OPL_NANOVLLM_INFERENCE_TIMESTEPS", "").strip()
        if raw:
            try:
                val = int(raw)
                if val > 0:
                    return val
            except ValueError:
                pass
    return default_steps


def _resolve_auto_streams_per_worker(
    device: str,
    effective_backend: str,
    *,
    total_vram_mib: int | None = None,
    gpu_name: str | None = None,
) -> int:
    if not (device.startswith("cuda") and effective_backend in ("nano_vllm", "vllm_omni", "openai_compat")):
        return 1
    vram_mib = total_vram_mib
    eff_gpu_name = str(gpu_name or "")
    if vram_mib is None or (gpu_name is None and total_vram_mib is None):
        try:
            tel = _query_gpu_telemetry(device, set(), min_interval_sec=60.0) or {}
            if vram_mib is None:
                vram_mib = int(tel.get("total_vram_mib") or 0)
            if not eff_gpu_name:
                eff_gpu_name = str(tel.get("gpu_name") or "")
        except Exception:
            if vram_mib is None:
                vram_mib = 0
    if int(vram_mib) >= 20480:
        g_low = eff_gpu_name.lower()
        if "4090" in g_low or "5090" in g_low or int(vram_mib) >= 30000:
            raw_4090 = os.environ.get("OPL_VOXCPM_4090_AUTO_STREAMS", "4").strip()
            try:
                return max(1, int(raw_4090 or "4"))
            except ValueError:
                return 4
        return 3
    return 2


class WorkerPool:
    def __init__(
        self,
        *,
        runtime_root: pathlib.Path,
        model_root: pathlib.Path,
        worker_py: pathlib.Path | None = None,
        venv_py: pathlib.Path | None = None,
        device: str = "cuda",
        requested_backend: str = "auto",
        max_workers: int,
        streams_per_worker: int = 0,
        optimize: bool,
        nice_increment: int = 0,
        idle_unload_sec: float,
        max_temp_c: int,
        soft_throttle_temp_c: int = 79,
        soft_resume_temp_c: int = 74,
        yield_foreign_vram_mib: int,
        reject_foreign_vram_mib: int,
        runs_ttl_hours: float = 24.0,
        runs_max_gib: float = 4.0,
        healthz_refresh_sec: float = 3.0,
    ) -> None:
        self.runtime_root = runtime_root
        self.model_root = model_root
        default_worker = runtime_root / "voxcpm_worker.py"
        if not default_worker.is_file():
            default_worker = pathlib.Path(__file__).resolve().with_name("voxcpm_worker.py")
        self.worker_py = worker_py or default_worker
        default_py = runtime_root / ".venv/bin/python"
        self.venv_py = venv_py or (default_py if default_py.is_file() else pathlib.Path(sys.executable))
        self.device = device
        self.tts_probe = _tts_backends.probe_tts_backends(self.venv_py)
        self.requested_backend, self.effective_backend, self.backend_fallback_reason = (
            _tts_backends.resolve_effective_tts_backend(requested_backend, device=self.device, probe=self.tts_probe)
        )
        self.max_workers = max(1, int(max_workers))
        auto_streams = _resolve_auto_streams_per_worker(self.device, self.effective_backend)
        self.streams_per_worker = max(1, int(streams_per_worker)) if int(streams_per_worker) > 0 else auto_streams
        self.optimize = False if device == "mps" else bool(optimize)
        self.configured_inference_timesteps = _resolve_configured_inference_timesteps(
            self.device, self.effective_backend
        )
        self._worker_inference_timesteps: int | None = None
        self.nice_increment = int(nice_increment)
        self.idle_unload_sec = float(idle_unload_sec)
        self.max_temp_c = int(max_temp_c)
        self.soft_throttle_temp_c = int(soft_throttle_temp_c)
        self.soft_resume_temp_c = min(int(soft_resume_temp_c), self.soft_throttle_temp_c - 1)
        self._thermal_throttled = False
        self.yield_foreign_vram_mib = int(yield_foreign_vram_mib)
        self.reject_foreign_vram_mib = int(reject_foreign_vram_mib)
        self.runs_ttl_hours = float(runs_ttl_hours)
        self.runs_max_gib = float(runs_max_gib)
        self.healthz_refresh_sec = max(0.5, float(healthz_refresh_sec))

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._slots: list[WorkerSlot] = []
        self._next_slot_id = 0
        self._hot_reloads = 0
        self._last_activity = time.monotonic()
        self._active_run_dirs: dict[str, int] = {}
        self._last_gc_at = 0.0
        self._last_gc_report: dict[str, Any] = {"reclaimed_mib": 0.0, "removed_dirs": 0}
        self._stop = threading.Event()

        # Lock-free atomic state tuple:
        # (workers_loaded, workers_busy, streams_busy, streams_max, worker_pids_tuple, last_activity_mono)
        # Read directly by `/healthz` with ZERO shared lock with `_lock` or `WorkerSlot.io_lock`.
        init_smax = self.max_workers * self.effective_streams_per_worker()
        self._atomic_slot_state: tuple[int, int, int, int, tuple[int, ...], float] = (
            0,
            0,
            0,
            init_smax,
            (),
            self._last_activity,
        )
        self._cached_telemetry_base: dict[str, Any] = self._sample_telemetry_unlocked(())

        self._healthz_thread = threading.Thread(
            target=self._healthz_light_loop,
            name="voxcpm-healthz-light",
            daemon=True,
        )
        self._watchdog = threading.Thread(target=self._watchdog_loop, name="voxcpm-watchdog", daemon=True)
        self._healthz_thread.start()
        self._watchdog.start()

    def effective_streams_per_worker(self) -> int:
        return 1 if self._thermal_throttled else self.streams_per_worker

    def update_thermal_throttle(self, temp_c: int) -> bool:
        """Dynamic `79°C -> 74°C` hysteresis stepping dual-stream concurrency down `2 -> 1` before `82°C` hard cutoff."""
        if not self.device.startswith("cuda") or self.streams_per_worker <= 1:
            return False
        changed = False
        if not self._thermal_throttled and temp_c >= self.soft_throttle_temp_c:
            self._thermal_throttled = True
            changed = True
            print(
                f"[voxcpm-daemon thermal] GPU temp {temp_c}C >= {self.soft_throttle_temp_c}C; "
                f"soft-throttling streams {self.streams_per_worker} -> 1",
                flush=True,
            )
        elif self._thermal_throttled and temp_c > 0 and temp_c <= self.soft_resume_temp_c:
            self._thermal_throttled = False
            changed = True
            print(
                f"[voxcpm-daemon thermal] GPU temp {temp_c}C <= {self.soft_resume_temp_c}C; "
                f"resuming multi-stream concurrency ({self.streams_per_worker})",
                flush=True,
            )
        if changed:
            with self._cond:
                self._publish_atomic_slot_state_locked()
                self._cond.notify_all()
        return self._thermal_throttled

    def _publish_atomic_slot_state_locked(self) -> None:
        alive_slots = [s for s in self._slots if s.alive()]
        loaded = len(alive_slots)
        workers_busy = sum(1 for s in alive_slots if s.inflight > 0)
        streams_busy = sum(s.inflight for s in alive_slots)
        per_slot_cap = self.effective_streams_per_worker()
        non_draining = [s for s in alive_slots if not s.draining]
        streams_max = (
            sum(min(per_slot_cap, s.max_streams) for s in non_draining)
            + max(0, self.max_workers - len(non_draining)) * per_slot_cap
        )
        pids = tuple(sorted(s.pid for s in alive_slots))
        self._atomic_slot_state = (loaded, workers_busy, streams_busy, max(1, streams_max), pids, self._last_activity)

    def _sample_telemetry_unlocked(self, owned_pids: tuple[int, ...]) -> dict[str, Any]:
        gpu = _query_gpu_telemetry(self.device, set(owned_pids))
        if self.device.startswith("cuda"):
            self.update_thermal_throttle(int(gpu.get("temp_c") or 0))
        vitals = _query_host_vitals()
        files_sha, anchors_sha, manifest_sha = _compute_runtime_manifest(self.runtime_root)
        return {
            "ok": True,
            "version": "1.7.0",
            "host": socket.gethostname(),
            "device": self.device,
            "runtime_root": str(self.runtime_root),
            "sub_engines": (sub_eng := _load_worker_sub_engines(self.runtime_root)),
            "owned_sub_engines": ({"voice_engine": sub_eng["voice_engine"]} if "voice_engine" in sub_eng else {}),
            "subprocess_mode": True,
            "hot_reload_protocol": "manifest_pgid_respawn_v1",
            "capabilities": {
                "version_fencing": True,
                "manifest_hot_reload": True,
                "short_lived_subprocess": True,
                "single_process_multi_stream": self.streams_per_worker > 1,
                "thermal_soft_throttle": self.device.startswith("cuda") and self.streams_per_worker > 1,
            },
            "tts_backend": self.effective_backend,
            "requested_tts_backend": self.requested_backend,
            "inference_timesteps": self.configured_inference_timesteps,
            "inference_timesteps_source": "daemon_config",
            "backend_fallback_reason": self.backend_fallback_reason,
            "available_tts_backends": self.tts_probe.get("available_backends", []),
            "tts_capabilities": self.tts_probe.get("capabilities", {}),
            "workers_max": self.max_workers,
            "streams_per_worker": self.streams_per_worker,
            "soft_throttle_temp_c": self.soft_throttle_temp_c,
            "soft_resume_temp_c": self.soft_resume_temp_c,
            "optimize": self.optimize,
            "idle_unload_sec": self.idle_unload_sec,
            "formats": ["json", "tar", "tar-flac"],
            "healthz_isolated_thread": True,
            "runtime_manifest_sha256": manifest_sha,
            "runtime_files_sha256": files_sha,
            "anchors_sha256": anchors_sha,
            "runs_gc": {
                "ttl_hours": self.runs_ttl_hours,
                "max_gib": self.runs_max_gib,
                **self._last_gc_report,
            },
            **vitals,
            **gpu,
        }

    def _healthz_light_loop(self) -> None:
        while not self._stop.wait(self.healthz_refresh_sec):
            try:
                _loaded, _wbusy, _sbusy, _smax, pids, _last_act = self._atomic_slot_state
                self._cached_telemetry_base = self._sample_telemetry_unlocked(pids)
            except Exception as exc:
                print(f"[voxcpm-daemon healthz-light] warn: {exc!r}", flush=True)

    def health_snapshot_nonblocking(self) -> dict[str, Any]:
        """Zero-lock O(1) healthz snapshot combining live atomic slot counters with background telemetry."""
        loaded, w_busy, s_busy, s_max, pids, last_act = self._atomic_slot_state
        idle_s = max(0.0, time.monotonic() - last_act)
        snap = dict(self._cached_telemetry_base)
        sub_eng = _load_worker_sub_engines(self.runtime_root)
        snap["runtime_root"] = str(self.runtime_root)
        snap["sub_engines"] = sub_eng
        snap["owned_sub_engines"] = {"voice_engine": sub_eng["voice_engine"]} if "voice_engine" in sub_eng else {}
        snap["hot_reloads"] = self._hot_reloads
        snap["workers_loaded"] = loaded
        snap["workers_busy"] = w_busy
        snap["streams_per_worker"] = self.streams_per_worker
        snap["effective_streams_per_worker"] = self.effective_streams_per_worker()
        snap["streams_max"] = s_max
        snap["streams_busy"] = s_busy
        if loaded > 0 and self._worker_inference_timesteps is not None:
            snap["inference_timesteps"] = int(self._worker_inference_timesteps)
            snap["inference_timesteps_source"] = "worker_ready"
        else:
            snap["inference_timesteps"] = int(self.configured_inference_timesteps)
            snap["inference_timesteps_source"] = "daemon_config"
        snap["thermal_throttled"] = self._thermal_throttled
        snap["worker_pids"] = list(pids)
        snap["idle_seconds"] = round(idle_s, 1)
        return snap

    def health_snapshot(self) -> dict[str, Any]:
        return self.health_snapshot_nonblocking()

    def mark_run_dirs_active(self, dirs: set[str]) -> None:
        if not dirs:
            return
        with self._lock:
            for d in dirs:
                self._active_run_dirs[d] = self._active_run_dirs.get(d, 0) + 1

    def unmark_run_dirs_active(self, dirs: set[str]) -> None:
        if not dirs:
            return
        with self._lock:
            for d in dirs:
                cnt = self._active_run_dirs.get(d, 0) - 1
                if cnt <= 0:
                    self._active_run_dirs.pop(d, None)
                else:
                    self._active_run_dirs[d] = cnt

    def gc_runs_dir(self, *, grace_sec: float = 1800.0) -> dict[str, Any]:
        runs_root = self.runtime_root / "runs"
        if not runs_root.is_dir():
            report = {"ok": True, "removed_dirs": 0, "reclaimed_mib": 0.0, "remaining_mib": 0.0}
            self._last_gc_report = report
            return report
        now_ts = time.time()
        ttl_sec = max(0.0, self.runs_ttl_hours * 3600.0)
        cap_bytes = max(0, int(self.runs_max_gib * (1024**3)))
        target_bytes = int(cap_bytes * 0.80)
        with self._lock:
            active_names = {pathlib.Path(d).name for d in self._active_run_dirs}
        entries: list[tuple[pathlib.Path, int, float, bool]] = []
        for child in runs_root.iterdir():
            if not child.is_dir() or child.is_symlink():
                continue
            newest_mtime = 0.0
            total_sz = 0
            try:
                newest_mtime = child.stat().st_mtime
                for root_s, _dirs, files in os.walk(child):
                    for fn in files:
                        fp = os.path.join(root_s, fn)
                        try:
                            st = os.stat(fp)
                            total_sz += st.st_size
                            if st.st_mtime > newest_mtime:
                                newest_mtime = st.st_mtime
                        except OSError:
                            continue
            except OSError:
                continue
            protected = (child.name in active_names) or ((now_ts - newest_mtime) < grace_sec)
            entries.append((child, total_sz, newest_mtime, protected))

        removed = 0
        reclaimed = 0
        kept: list[tuple[pathlib.Path, int, float, bool]] = []
        for child, sz, mt, protected in entries:
            if not protected and ttl_sec > 0 and (now_ts - mt) >= ttl_sec:
                try:
                    shutil.rmtree(child)
                    removed += 1
                    reclaimed += sz
                    continue
                except OSError:
                    pass
            kept.append((child, sz, mt, protected))

        remaining = sum(sz for _, sz, _, _ in kept)
        if cap_bytes > 0 and remaining > cap_bytes:
            kept.sort(key=lambda item: item[2])
            for child, sz, _mt, protected in kept:
                if remaining <= target_bytes:
                    break
                if protected:
                    continue
                try:
                    shutil.rmtree(child)
                    removed += 1
                    reclaimed += sz
                    remaining = max(0, remaining - sz)
                except OSError:
                    pass

        report = {
            "ok": True,
            "removed_dirs": removed,
            "reclaimed_mib": round(reclaimed / (1024**2), 2),
            "remaining_mib": round(remaining / (1024**2), 2),
            "ttl_hours": self.runs_ttl_hours,
            "max_gib": self.runs_max_gib,
        }
        self._last_gc_report = report
        return report

    def _owned_pids_locked(self) -> set[int]:
        return {s.pid for s in self._slots if s.alive()}

    def _prune_dead_locked(self) -> None:
        self._slots = [s for s in self._slots if s.alive()]
        self._publish_atomic_slot_state_locked()

    def _spawn_worker_locked(self, manifest_sha256: str = "") -> WorkerSlot:
        env = dict(os.environ)
        if self.device == "cuda":
            cache_dir = pathlib.Path(env.get("TORCHINDUCTOR_CACHE_DIR") or (pathlib.Path.home() / ".cache/opl_voxcpm_inductor"))
            cache_dir.mkdir(parents=True, exist_ok=True)
            env.setdefault("TORCHINDUCTOR_FX_GRAPH_CACHE", "1")
            env.setdefault("TORCHINDUCTOR_AUTOGRAD_CACHE", "1")
            env.setdefault("TORCHINDUCTOR_CACHE_DIR", str(cache_dir))
            env.setdefault("TRITON_DEFAULT_FP_FUSION", "1")
            env.setdefault("TORCHINDUCTOR_COMPILE_THREADS", "1")
            if _is_wsl2_dxg():
                env.setdefault("TORCHINDUCTOR_CUDAGRAPHS", "0")
        else:
            env.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
        script_dir = str(self.worker_py.resolve().parent)
        existing_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{script_dir}:{existing_py}" if existing_py else script_dir
        env.setdefault("OMP_NUM_THREADS", "4")
        env.setdefault("MKL_NUM_THREADS", "4")
        env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
        env.setdefault("PYTHONUNBUFFERED", "1")
        env["OPL_VOXCPM_STREAMS_PER_WORKER"] = str(self.streams_per_worker)

        slot_id = self._next_slot_id
        self._next_slot_id += 1
        base_cmd = [
            str(self.venv_py),
            "-u",
            str(self.worker_py),
            "--daemon-worker",
            "--model-root",
            str(self.model_root),
            "--device",
            self.device,
            "--backend",
            self.effective_backend,
            "--optimize",
            "1" if self.optimize else "0",
            "--max-streams",
            str(self.streams_per_worker),
        ]
        cmd = ["/usr/bin/nice", "-n", str(self.nice_increment), *base_cmd] if self.nice_increment > 0 and pathlib.Path("/usr/bin/nice").is_file() else base_cmd
        log_path = pathlib.Path(f"/tmp/opl-voxcpm-worker-{self.device}-{slot_id}.log")
        log_fh = open(log_path, "ab", buffering=0)
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            cmd,
            cwd=str(self.runtime_root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log_fh,
            text=True,
            encoding="utf-8",
            env=env,
            start_new_session=True,
            bufsize=1,
        )
        log_fh.close()
        return WorkerSlot(
            slot_id,
            proc,
            manifest_sha256=manifest_sha256,
            max_streams=self.streams_per_worker,
        )

    def _wait_ready(self, slot: WorkerSlot, timeout: float = 180.0) -> None:
        res_q: queue.Queue[str | None] = queue.Queue(maxsize=1)

        def _read_first() -> None:
            try:
                res_q.put(slot.proc.stdout.readline())  # type: ignore[union-attr]
            except Exception:
                res_q.put(None)

        th = threading.Thread(target=_read_first, daemon=True)
        th.start()
        try:
            line = res_q.get(timeout=timeout)
        except queue.Empty as exc:
            slot.terminate(grace_sec=1.0)
            raise RuntimeError(f"voxcpm worker slot {slot.slot_id} init timed out after {timeout:.0f}s") from exc
        if not line:
            slot.terminate(grace_sec=1.0)
            raise RuntimeError(f"voxcpm worker slot {slot.slot_id} exited before ready")
        doc = json.loads(line)
        if doc.get("event") != "ready":
            slot.terminate(grace_sec=1.0)
            raise RuntimeError(f"voxcpm worker slot {slot.slot_id} unexpected init frame: {doc}")
        slot.ready_info = doc
        if doc.get("inference_timesteps"):
            try:
                val = int(doc["inference_timesteps"])
                if val > 0:
                    self._worker_inference_timesteps = val
            except (TypeError, ValueError):
                pass
        if doc.get("max_streams") is not None:
            slot.max_streams = max(1, min(self.streams_per_worker, int(doc["max_streams"])))
        slot.start_stdout_router()

    def acquire_slot(self, wait_timeout: float = 3600.0) -> tuple[WorkerSlot, bool]:
        """Acquire a stream lease on a manifest-verified worker (multiplexing up to `effective_streams_per_worker`)."""
        deadline = time.monotonic() + wait_timeout
        live_manifest_sha = _compute_runtime_manifest(self.runtime_root)[2]
        spawn_slot: WorkerSlot | None = None
        stale_to_reap: list[WorkerSlot] = []
        chosen_existing: WorkerSlot | None = None
        with self._cond:
            while True:
                self._prune_dead_locked()
                fresh_slots: list[WorkerSlot] = []
                for s in self._slots:
                    is_stale = bool(s.manifest_sha256 and s.manifest_sha256 != live_manifest_sha)
                    if is_stale:
                        if s.inflight == 0 and not s.initializing:
                            stale_to_reap.append(s)
                            self._hot_reloads += 1
                            continue
                        # Graceful drain: allow in-flight sibling stream(s) to finish without accepting new requests.
                        s.draining = True
                    fresh_slots.append(s)
                if stale_to_reap:
                    self._slots = fresh_slots
                    self._publish_atomic_slot_state_locked()

                per_worker_cap = self.effective_streams_per_worker()
                candidates = [
                    s
                    for s in self._slots
                    if not s.initializing and not s.draining and s.inflight < min(per_worker_cap, s.max_streams)
                ]
                if candidates:
                    candidates.sort(key=lambda s: (s.inflight / max(1, min(per_worker_cap, s.max_streams)), s.slot_id))
                    chosen_existing = candidates[0]
                    chosen_existing.inflight += 1
                    if not chosen_existing.manifest_sha256:
                        chosen_existing.manifest_sha256 = live_manifest_sha
                    self._last_activity = time.monotonic()
                    self._publish_atomic_slot_state_locked()
                    break

                if len(self._slots) < self.max_workers:
                    spawn_slot = self._spawn_worker_locked(manifest_sha256=live_manifest_sha)
                    spawn_slot.initializing = True
                    spawn_slot.inflight = 1
                    self._slots.append(spawn_slot)
                    self._last_activity = time.monotonic()
                    self._publish_atomic_slot_state_locked()
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("All VoxCPM2 daemon worker streams busy until timeout")
                self._cond.wait(timeout=min(1.0, rem))

        for stale_s in stale_to_reap:
            stale_s.terminate(grace_sec=1.0)
        if chosen_existing is not None:
            return chosen_existing, False

        assert spawn_slot is not None
        try:
            self._wait_ready(spawn_slot)
            with self._cond:
                spawn_slot.initializing = False
                self._publish_atomic_slot_state_locked()
                self._cond.notify_all()
            return spawn_slot, True
        except Exception:
            with self._cond:
                self._slots = [s for s in self._slots if s is not spawn_slot]
                self._publish_atomic_slot_state_locked()
                self._cond.notify_all()
            raise

    def release_slot(self, slot: WorkerSlot, *, failed: bool = False, ephemeral: bool = False) -> None:
        live_manifest_sha = _compute_runtime_manifest(self.runtime_root)[2]
        stale_manifest = bool(slot.manifest_sha256 and slot.manifest_sha256 != live_manifest_sha)
        to_terminate: WorkerSlot | None = None
        with self._cond:
            slot.inflight = max(0, slot.inflight - 1)
            slot.last_used = time.monotonic()
            if stale_manifest or ephemeral or failed:
                slot.draining = True
            if failed or not slot.alive():
                self._slots = [s for s in self._slots if s is not slot]
                to_terminate = slot
            elif slot.draining and slot.inflight == 0:
                if stale_manifest:
                    self._hot_reloads += 1
                self._slots = [s for s in self._slots if s is not slot]
                to_terminate = slot
            self._last_activity = time.monotonic()
            self._publish_atomic_slot_state_locked()
            self._cond.notify_all()
        if to_terminate is not None:
            to_terminate.terminate(grace_sec=1.0)

    def unload(self, *, force: bool = False) -> dict[str, Any]:
        to_kill: list[WorkerSlot] = []
        with self._cond:
            self._prune_dead_locked()
            keep: list[WorkerSlot] = []
            for s in self._slots:
                if force or (s.inflight == 0 and not s.initializing):
                    to_kill.append(s)
                else:
                    s.draining = True
                    keep.append(s)
            self._slots = keep
            self._publish_atomic_slot_state_locked()
            self._cond.notify_all()
        for s in to_kill:
            s.terminate()
        return {"unloaded": len(to_kill), "killed_pids": [s.pid for s in to_kill], "remaining": len(self._slots)}

    def _watchdog_loop(self) -> None:
        start_mono = time.monotonic()
        while not self._stop.wait(15.0):
            try:
                now_mono = time.monotonic()
                if (self._last_gc_at == 0.0 and (now_mono - start_mono) >= 30.0) or (now_mono - self._last_gc_at) >= 600.0:
                    self._last_gc_at = now_mono
                    rep = self.gc_runs_dir()
                    if rep.get("removed_dirs"):
                        print(f"[voxcpm-daemon gc] removed={rep['removed_dirs']} reclaimed={rep['reclaimed_mib']} MiB", flush=True)
                with self._lock:
                    self._prune_dead_locked()
                    if not self._slots:
                        continue
                    owned = self._owned_pids_locked()
                    any_busy = any(s.inflight > 0 or s.initializing for s in self._slots)
                    idle_s = now_mono - self._last_activity
                if self.device == "cuda":
                    gpu = _query_gpu_telemetry(self.device, owned)
                    self.update_thermal_throttle(int(gpu.get("temp_c") or 0))
                else:
                    gpu = {}
                if any_busy:
                    continue
                if idle_s >= self.idle_unload_sec:
                    print(f"[voxcpm-daemon watchdog] idle {idle_s:.0f}s >= {self.idle_unload_sec:.0f}s; unloading weights", flush=True)
                    self.unload(force=False)
                    continue
                if self.device == "cuda":
                    if int(gpu.get("foreign_vram_mib") or 0) > self.yield_foreign_vram_mib:
                        print(f"[voxcpm-daemon watchdog] foreign VRAM {gpu['foreign_vram_mib']} MiB > {self.yield_foreign_vram_mib}; yielding GPU", flush=True)
                        self.unload(force=False)
                        continue
                    if int(gpu.get("temp_c") or 0) >= self.max_temp_c:
                        print(f"[voxcpm-daemon watchdog] GPU temp {gpu['temp_c']}C >= {self.max_temp_c}C; cooling unload", flush=True)
                        self.unload(force=False)
            except Exception as exc:
                print(f"[voxcpm-daemon watchdog] warn: {exc!r}", flush=True)

    def shutdown(self) -> None:
        self._stop.set()
        self.unload(force=True)


POOL: WorkerPool | None = None
LAN_ONLY: bool = os.environ.get("OPL_VOXCPM_LAN_ONLY", "1").strip() != "0"


@APP.get("/healthz")
async def healthz() -> JSONResponse:
    assert POOL is not None
    return JSONResponse(POOL.health_snapshot_nonblocking())


@APP.post("/unload")
def unload_endpoint(force: int = Query(default=0)) -> JSONResponse:
    assert POOL is not None
    res = POOL.unload(force=bool(force))
    return JSONResponse({"ok": True, **res})


@APP.post("/gc-runs")
def gc_runs_endpoint(grace_sec: float = Query(default=1800.0)) -> JSONResponse:
    assert POOL is not None
    return JSONResponse(POOL.gc_runs_dir(grace_sec=max(0.0, grace_sec)))


@APP.post("/synthesize-shard")
async def synthesize_shard(
    request: Request,
    format: str = Query(default="json"),
    queue_wait_sec: float = Query(default=0.0),
) -> Response:
    assert POOL is not None
    job = await request.json()
    if not isinstance(job, dict) or not job.get("beats"):
        raise HTTPException(status_code=400, detail="missing beats")
    return await asyncio.to_thread(_synthesize_shard_sync, job, format, queue_wait_sec)


def _synthesize_shard_sync(job: dict[str, Any], format: str, queue_wait_sec: float = 0.0) -> Response:
    assert POOL is not None

    req_sub = job.get("required_sub_engines")
    if isinstance(req_sub, dict) and req_sub:
        have_sub = _load_worker_sub_engines(POOL.runtime_root)
        lagging = check_version_fencing(have_sub, req_sub)
        if lagging:
            raise HTTPException(
                status_code=409,
                detail={
                    "ok": False,
                    "error": "version_fenced",
                    "lagging": lagging,
                    "worker_sub_engines": have_sub,
                },
            )

    snap = POOL.health_snapshot_nonblocking()
    if POOL.device == "cuda":
        if int(snap.get("temp_c") or 0) >= POOL.max_temp_c:
            raise HTTPException(status_code=503, detail=f"gpu_temp_high({snap['temp_c']}C)")
        if int(snap.get("foreign_vram_mib") or 0) > POOL.reject_foreign_vram_mib:
            raise HTTPException(status_code=503, detail=f"foreign_vram_busy({snap['foreign_vram_mib']}MiB)")

    job["device"] = POOL.device
    job["runtime_root"] = str(POOL.runtime_root)
    job["model_root"] = str(POOL.model_root)
    for w_field in ("reference", "prompt_wav_path"):
        raw_p = str(job.get(w_field) or "").strip()
        if raw_p and not pathlib.Path(raw_p).is_file():
            alt_p = POOL.runtime_root / pathlib.Path(raw_p).name
            if alt_p.is_file():
                job[w_field] = str(alt_p)

    rt_prof = dict(job.get("runtime_profile") or {})
    rt_prof["optimize"] = POOL.optimize
    rt_prof.setdefault("tts_backend", POOL.effective_backend)
    job["runtime_profile"] = rt_prof

    active_dirs: set[str] = set()
    patched_beats: list[dict[str, Any]] = []
    for beat in job.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        b_copy = dict(beat)
        out_raw = str(b_copy.get("output") or "").strip()
        if out_raw:
            out_p = pathlib.Path(out_raw)
            if not str(out_p).startswith(str(POOL.runtime_root)):
                wave_name = out_p.parent.name or "default_run"
                out_p = POOL.runtime_root / "runs" / wave_name / out_p.name
                b_copy["output"] = str(out_p)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            active_dirs.add(str(out_p.parent))
        patched_beats.append(b_copy)
    job["beats"] = patched_beats
    POOL.mark_run_dirs_active(active_dirs)

    try:
        eff_wait = float(queue_wait_sec) if float(queue_wait_sec) > 0.0 else 3600.0
        slot, spawned = POOL.acquire_slot(wait_timeout=eff_wait)
    except TimeoutError as exc:
        POOL.unmark_run_dirs_active(active_dirs)
        raise HTTPException(status_code=503, detail="daemon_streams_busy") from exc
    failed = False
    t0 = time.perf_counter()
    try:
        req_id = uuid.uuid4().hex[:12]
        resp = slot.send_and_recv({"cmd": "synthesize", "req_id": req_id, "job": job}, timeout=3600.0)
        receipt = resp.get("receipt") or {"ok": False, "error": f"bad_worker_resp:{resp}"}
        if not receipt.get("ok"):
            print(
                f"[voxcpm-daemon] synthesize failed: {receipt.get('error')} | tb={str(receipt.get('traceback') or '')[-400:]}",
                flush=True,
            )
            raise HTTPException(status_code=500, detail=str(receipt.get("error") or "synthesis_failed"))
        receipt["worker_slot"] = slot.slot_id
        receipt["worker_pid"] = slot.pid
        receipt["worker_manifest_sha256"] = slot.manifest_sha256
        receipt["worker_spawned"] = spawned
        receipt["device"] = POOL.device
        receipt["tts_backend"] = POOL.effective_backend
        receipt["requested_tts_backend"] = POOL.requested_backend
        if receipt.get("inference_timesteps") is None:
            receipt["inference_timesteps"] = int(
                slot.ready_info.get("inference_timesteps") or POOL.configured_inference_timesteps
            )
        if POOL.backend_fallback_reason:
            receipt["backend_fallback_reason"] = POOL.backend_fallback_reason
        receipt["wall_seconds"] = round(time.perf_counter() - t0, 3)

        fmt_low = format.lower().strip()
        if fmt_low in ("tar", "tar-flac"):
            out_paths = [pathlib.Path(p) for p in (receipt.get("outputs") or []) if pathlib.Path(p).is_file()]
            raw_wav_bytes = sum(fp.stat().st_size for fp in out_paths)
            buf = io.BytesIO()
            audio_codec = "wav"
            if fmt_low == "tar-flac":
                def _enc_one(fp: pathlib.Path) -> tuple[str, bytes, bool]:
                    try:
                        return f"{fp.stem}.flac", _encode_wav_to_flac_bytes(fp), True
                    except Exception:
                        return fp.name, fp.read_bytes(), False

                with _cf.ThreadPoolExecutor(max_workers=min(4, max(1, len(out_paths)))) as enc_pool:
                    encoded_items = list(enc_pool.map(_enc_one, out_paths))
                if encoded_items and all(ok_flac for _, _, ok_flac in encoded_items):
                    audio_codec = "flac"
                with tarfile.open(fileobj=buf, mode="w") as tf:
                    for arc_name, payload_bytes, _ in encoded_items:
                        info = tarfile.TarInfo(name=arc_name)
                        info.size = len(payload_bytes)
                        info.mtime = int(time.time())
                        tf.addfile(info, io.BytesIO(payload_bytes))
            else:
                with tarfile.open(fileobj=buf, mode="w") as tf:
                    for fp in out_paths:
                        tf.add(fp, arcname=fp.name)
            wire_bytes = buf.getvalue()
            compact_receipt = {k: v for k, v in receipt.items() if k not in ("outputs", "beats")}
            compact_receipt["audio_codec"] = audio_codec
            compact_receipt["raw_wav_bytes"] = raw_wav_bytes
            compact_receipt["wire_bytes"] = len(wire_bytes)
            hdr_val = urllib.parse.quote(json.dumps(compact_receipt, ensure_ascii=False))
            return Response(
                content=wire_bytes,
                media_type="application/x-tar",
                headers={"X-Opl-Voxcpm-Receipt": hdr_val},
            )
        return JSONResponse(receipt)
    except HTTPException:
        raise
    except Exception as exc:
        failed = True
        raise HTTPException(status_code=500, detail=repr(exc)) from exc
    finally:
        POOL.unmark_run_dirs_active(active_dirs)
        ephem = bool(job.get("ephemeral_subprocess") or os.environ.get("OPL_VOXCPM_EPHEMERAL_SUBPROCESS") == "1")
        POOL.release_slot(slot, failed=failed, ephemeral=ephem)


class _IsolatedHealthzAndLanGuardASGI:
    """Raw ASGI top-layer interceptor enforcing controlled LAN/Tailscale IP allowlist
    and answering `GET /healthz` directly from lock-free atomic snapshot without entering
    FastAPI routing or anyio worker threadpools."""

    def __init__(self, inner_app: Any) -> None:
        self.inner_app = inner_app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            client = scope.get("client")
            client_host = client[0] if isinstance(client, (tuple, list)) and client else None
            if LAN_ONLY and not is_trusted_lan_client_ip(client_host):
                body = b'{"ok":false,"error":"forbidden_ip"}\n'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(body)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return

            if scope.get("path") == "/healthz" and scope.get("method") in ("GET", "HEAD") and POOL is not None:
                payload_bytes = json.dumps(POOL.health_snapshot_nonblocking(), ensure_ascii=False).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 200,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"cache-control", b"no-store"),
                            (b"content-length", str(len(payload_bytes)).encode("ascii")),
                        ],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": b"" if scope.get("method") == "HEAD" else payload_bytes,
                    }
                )
                return
        await self.inner_app(scope, receive, send)


ASGI_APP = _IsolatedHealthzAndLanGuardASGI(APP)


def main() -> None:
    global POOL, LAN_ONLY
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=18940)
    ap.add_argument("--device", choices=("auto", "cuda", "mps"), default=os.environ.get("OPL_VOXCPM_DEVICE", "auto"))
    ap.add_argument("--backend", choices=_tts_backends.VALID_TTS_BACKENDS, default=os.environ.get("OPL_TTS_BACKEND", "auto"))
    ap.add_argument("--runtime-root", type=pathlib.Path, default=pathlib.Path.home() / "ai/voxcpm-remote")
    ap.add_argument("--model-root", type=pathlib.Path, default=None)
    ap.add_argument("--worker-py", type=pathlib.Path, default=None)
    ap.add_argument("--venv-py", type=pathlib.Path, default=None)
    default_w = "1" if (_is_wsl2_dxg() or sys.platform == "darwin") else "2"
    default_opt = "0" if sys.platform == "darwin" else "1"
    ap.add_argument("--workers", type=int, default=int(os.environ.get("OPL_VOXCPM_WORKERS", default_w)))
    ap.add_argument(
        "--streams-per-worker",
        type=int,
        default=int(os.environ.get("OPL_VOXCPM_STREAMS_PER_WORKER", "0")),
        help="Concurrent synthesis streams multiplexed per worker subprocess (0 = auto: 3 on >=20GiB CUDA nano_vllm, 2 on smaller CUDA nano_vllm, 1 on MPS/legacy)",
    )
    ap.add_argument("--optimize", type=int, default=int(os.environ.get("OPL_VOXCPM_OPTIMIZE", default_opt)))
    ap.add_argument("--nice", type=int, default=int(os.environ.get("OPL_VOXCPM_NICE", "10" if sys.platform == "darwin" else "0")))
    ap.add_argument("--idle-unload-sec", type=float, default=float(os.environ.get("OPL_VOXCPM_IDLE_UNLOAD_SEC", "600" if sys.platform == "darwin" else "180")))
    ap.add_argument("--max-temp-c", type=int, default=82)
    ap.add_argument(
        "--soft-throttle-temp-c",
        type=int,
        default=int(os.environ.get("OPL_VOXCPM_SOFT_THROTTLE_TEMP_C", "79")),
    )
    ap.add_argument(
        "--soft-resume-temp-c",
        type=int,
        default=int(os.environ.get("OPL_VOXCPM_SOFT_RESUME_TEMP_C", "74")),
    )
    ap.add_argument("--yield-foreign-vram-mib", type=int, default=4096)
    ap.add_argument("--reject-foreign-vram-mib", type=int, default=6144)
    ap.add_argument("--runs-ttl-hours", type=float, default=float(os.environ.get("OPL_VOXCPM_RUNS_TTL_HOURS", "24")))
    ap.add_argument("--runs-max-gib", type=float, default=float(os.environ.get("OPL_VOXCPM_RUNS_MAX_GIB", "4.0")))
    ap.add_argument("--allow-public-bind", action="store_true", help="Disable LAN/Tailscale source IP allowlist")
    args = ap.parse_args()

    if args.allow_public_bind:
        LAN_ONLY = False

    eff_device = _detect_default_device() if args.device == "auto" else args.device
    eff_workers = args.workers
    eff_opt = False if eff_device == "mps" else bool(args.optimize)
    if _is_wsl2_dxg() and eff_device == "cuda":
        if eff_workers > 1 and os.environ.get("OPL_VOXCPM_ALLOW_MULTI_WORKER_WSL", "0").strip() != "1":
            print(f"[voxcpm-daemon] WSL2 /dev/dxg detected: clamping workers {eff_workers} -> 1 to prevent WDDM FECS multi-context deadlock", flush=True)
            eff_workers = 1

    rt_root = args.runtime_root.expanduser().resolve()
    m_root = (args.model_root.expanduser().resolve() if args.model_root else (rt_root / "models/VoxCPM2"))
    POOL = WorkerPool(
        runtime_root=rt_root,
        model_root=m_root,
        worker_py=(args.worker_py.expanduser().resolve() if args.worker_py else None),
        venv_py=_normalize_venv_py(args.venv_py),
        device=eff_device,
        requested_backend=args.backend,
        max_workers=eff_workers,
        streams_per_worker=args.streams_per_worker,
        optimize=eff_opt,
        nice_increment=args.nice,
        idle_unload_sec=args.idle_unload_sec,
        max_temp_c=args.max_temp_c,
        soft_throttle_temp_c=args.soft_throttle_temp_c,
        soft_resume_temp_c=args.soft_resume_temp_c,
        yield_foreign_vram_mib=args.yield_foreign_vram_mib,
        reject_foreign_vram_mib=args.reject_foreign_vram_mib,
        runs_ttl_hours=args.runs_ttl_hours,
        runs_max_gib=args.runs_max_gib,
    )

    def _on_term(signum: int, _frame: Any) -> None:
        if POOL is not None:
            POOL.shutdown()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)

    try:
        uvicorn.run(ASGI_APP, host=args.host, port=args.port, log_level="warning")
    finally:
        if POOL is not None:
            POOL.shutdown()


if __name__ == "__main__":
    main()
