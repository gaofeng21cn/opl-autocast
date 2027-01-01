#!/usr/bin/env python3
"""Persistent CUDA HTTP daemon for Breeze TTS 2 (`voice_engine = 3.0.0`).

Replaces legacy `voxcpm_daemon.py`. Preserves all backend-agnostic production controls:
- Lock-free `/healthz` reporting `engine="breeze_tts_2"`, `voice_engine="3.0.0"`, `max_batch_size`, `streams_max`.
- `queue_wait_sec` short-wait returning HTTP `503 daemon_streams_busy` for fast cross-GPU failover.
- Zero-compression lossless raw `tar` wire transport on trusted LAN (optional `tar-flac` for WAN).
- Thermal hysteresis soft-throttle (`79°C -> 74°C`) and `82°C` hard cutoff.
- Idle weight unload (`idle_unload_sec`) and runs/ directory TTL + size GC.
- Automatic LAN/Tailscale source-IP allowlist guard (`OPL_TTS_LAN_ONLY=1`).
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import asyncio
import collections
import concurrent.futures as _cf
import hashlib
import hmac
import io
import ipaddress
import json
import os
import pathlib
import queue
import shutil
import signal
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

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import polyglot_seedvc as _polyglot_seedvc  # noqa: E402
import tts_backends as _tts_backends  # noqa: E402
import tts_engine_plugins as _plugins  # noqa: E402

def _resolve_audio_dsp_kernel_tag() -> str:
    if _v4_cfg_get('disable_rust_audio_dsp', "").strip().lower() in ("1", "true", "yes", "on"):
        return "python_fallback"
    try:
        import opl_audio_dsp_rs as _dsp  # type: ignore[import-not-found]
        return f"opl_audio_dsp_rs/{_dsp.kernel_version()}"
    except Exception:
        return "python_fallback"


APP = FastAPI(title="OPL Unified Multi-Plugin TTS Daemon", version="3.1.0")
_MANIFEST_CACHE: dict[str, Any] = {"sig": None, "files": {}, "anchors": {}, "digest": ""}
CONTAINERIZED: bool = _v4_cfg_get('tts_containerized', "0").strip().lower() in ("1", "true", "yes", "on")
IMMUTABLE_CODE: bool = CONTAINERIZED or _v4_cfg_get('tts_immutable_code', "0").strip().lower() in ("1", "true", "yes", "on")
_SYNC_FILES = (
    "tts_worker.py",
    "tts_engine_plugins.py",
    "voxcpm_plugin_worker.py",
    "voxcpm_plugin_backends.py",
    "chatterbox_plugin_worker.py",
    "tts_daemon.py",
    "tts_backends.py",
    "breeze_fast_depth.py",
    "breeze_fast_backbone.py",
    "polyglot_seedvc.py",
    "breeze_homophone_compiler.py",
    "mandarin_pronunciation_ssot.json",
    "brand_rules.py",
    "brand_pronunciation_gate.py",
    "_opl_audio_codec.py",
    "chinese_prosody_lexicon.py",
    "narration_text_guard.py",
    "compliance_pack_loader.py",
    "opl_tts_client.py",
    "one_take_continuity.py",
    "voice_noise_guard.py",
    "conlang_proxies.json",
    "workbench_core/__init__.py",
    "workbench_core/node_config.py",
    "workbench_core/native_exec.py",
)


def is_trusted_lan_client_ip(host_str: str | None) -> bool:
    raw = str(host_str or "").strip()
    if not raw or raw in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(raw)
        if ip.version == 6 and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        cgnat_net = ipaddress.ip_network(".".join(("100", "64", "0", "0")) + "/10")
        return ip.is_loopback or ip.is_private or (ip.version == 4 and ip in cgnat_net)
    except ValueError:
        return False


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_worker_sub_engines(runtime_root: pathlib.Path) -> dict[str, str]:
    cands = (
        (SCRIPT_DIR.parent / "worker_sub_engines.json", runtime_root / "worker_sub_engines.json")
        if IMMUTABLE_CODE
        else (runtime_root / "worker_sub_engines.json", SCRIPT_DIR.parent / "worker_sub_engines.json")
    )
    for cand in cands:
        if cand.is_file():
            try:
                doc = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(doc.get("sub_engines"), dict):
                    return {str(k): str(v) for k, v in doc["sub_engines"].items()}
            except Exception:
                continue
    return {"voice_engine": "3.0.0"}


def _load_daemon_tuning_override(runtime_root: pathlib.Path) -> dict[str, Any]:
    """Read optional forward-compatible `<runtime_root>/daemon_config.json` tuning overrides."""
    cand = runtime_root / "daemon_config.json"
    if not cand.is_file():
        return {}
    try:
        doc = json.loads(cand.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def _parse_semver(raw: Any) -> tuple[int, int, int]:
    parts = [int(p) for p in str(raw or "0").split(".")[:3] if p.isdigit()]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def check_version_fencing(have: dict[str, str], required: dict[str, Any] | None) -> list[dict[str, Any]]:
    lagging: list[dict[str, Any]] = []
    if not isinstance(required, dict):
        return lagging
    for k, req_v in required.items():
        cur_v = have.get(str(k), "0.0.0")
        if _parse_semver(cur_v) < _parse_semver(req_v):
            lagging.append({"engine": str(k), "have": cur_v, "required": str(req_v)})
    return lagging


def _resolve_sync_code_file(runtime_root: pathlib.Path, fn: str) -> pathlib.Path | None:
    cands = (
        (SCRIPT_DIR / fn, SCRIPT_DIR.parent / "data" / fn, runtime_root / fn)
        if IMMUTABLE_CODE
        else (runtime_root / fn, SCRIPT_DIR / fn, SCRIPT_DIR.parent / "data" / fn)
    )
    for cand in cands:
        if cand.is_file():
            return cand
    return None


def _compute_runtime_manifest(runtime_root: pathlib.Path) -> tuple[dict[str, str], dict[str, str], str]:
    sig_items = []
    resolved_code: list[tuple[str, pathlib.Path]] = []
    for fn in _SYNC_FILES:
        fp = _resolve_sync_code_file(runtime_root, fn)
        if fp is not None:
            st = fp.stat()
            sig_items.append((fn, int(st.st_mtime_ns), int(st.st_size)))
            resolved_code.append((fn, fp))
    anc_dir = runtime_root / "anchors"
    if anc_dir.is_dir():
        for fp in sorted(anc_dir.glob("*.wav")):
            st = fp.stat()
            sig_items.append((f"anchors/{fp.name}", int(st.st_mtime_ns), int(st.st_size)))
    sig = tuple(sig_items)
    if _MANIFEST_CACHE["sig"] == sig:
        return _MANIFEST_CACHE["files"], _MANIFEST_CACHE["anchors"], _MANIFEST_CACHE["digest"]
    files_sha = {fn: _sha256_file(fp) for fn, fp in resolved_code}
    anchors_sha = {fp.name: _sha256_file(fp) for fp in sorted(anc_dir.glob("*.wav"))} if anc_dir.is_dir() else {}
    digest = hashlib.sha256(json.dumps({"f": files_sha, "a": anchors_sha}, sort_keys=True).encode()).hexdigest()
    _MANIFEST_CACHE.update({"sig": sig, "files": files_sha, "anchors": anchors_sha, "digest": digest})
    return files_sha, anchors_sha, digest


def _resolve_daemon_device(raw: str | None = None) -> str:
    val = str(raw or "auto").strip().lower()
    if val in ("cuda", "mps", "cpu"):
        return val
    if sys.platform == "darwin":
        import platform as _plat
        if _plat.machine().lower() in ("arm64", "aarch64"):
            return "mps"
    return "cuda"


def _query_mps_telemetry() -> dict[str, Any]:
    try:
        load1 = float(os.getloadavg()[0])
    except Exception:
        load1 = 0.0
    return {
        "gpu_name": "Apple Silicon MPS",
        "used_vram_mib": 0,
        "total_vram_mib": 0,
        "temp_c": 0,
        "foreign_vram_mib": 0,
        "cpu_load1": round(load1, 2),
    }


def _resolve_nvidia_smi() -> str:
    for cand in ("/usr/lib/wsl/lib/nvidia-smi", "/usr/local/bin/nvidia-smi", "/usr/bin/nvidia-smi"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return "nvidia-smi"


def _query_gpu_telemetry(owned_pids: set[int], *, device: str = "cuda") -> dict[str, Any]:
    if str(device).lower() == "mps":
        return _query_mps_telemetry()
    try:
        out = subprocess.check_output(
            [_resolve_nvidia_smi(), "--query-gpu=name,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
            text=True, timeout=3.0,
        ).strip().splitlines()[0]
        parts = [p.strip() for p in out.split(",")]
        name, used_mib, total_mib, temp_c = parts[0], int(float(parts[1])), int(float(parts[2])), int(float(parts[3]))
    except Exception:
        return {"gpu_name": "unknown", "used_vram_mib": 0, "total_vram_mib": 0, "temp_c": 0, "foreign_vram_mib": 0}
    foreign = used_mib if not owned_pids else 0
    return {"gpu_name": name, "used_vram_mib": used_mib, "total_vram_mib": total_mib, "temp_c": temp_c, "foreign_vram_mib": foreign}


class WorkerSlot:
    def __init__(self, slot_id: int, proc: subprocess.Popen[str], manifest_sha256: str) -> None:
        self.slot_id = slot_id
        self.proc = proc
        self.pid = proc.pid
        self.manifest_sha256 = manifest_sha256
        self.io_lock = threading.Lock()
        self.inflight = 0
        self.initializing = False
        self.draining = False
        self.last_used = time.monotonic()
        self.ready_info: dict[str, Any] = {}
        self._pending: dict[str, queue.Queue[dict[str, Any] | BaseException]] = {}
        self._r_lock = threading.Lock()
        self._router: threading.Thread | None = None

    def alive(self) -> bool:
        return self.proc.poll() is None

    def start_router(self) -> None:
        if self._router is not None:
            return

        def _loop() -> None:
            assert self.proc.stdout is not None
            try:
                for line in self.proc.stdout:
                    raw = line.strip()
                    if not raw or not raw.startswith("{"):
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    rid = str(msg.get("req_id") or "")
                    with self._r_lock:
                        q = self._pending.pop(rid, None)
                    if q is not None:
                        q.put_nowait(msg)
            finally:
                with self._r_lock:
                    for q in self._pending.values():
                        try:
                            q.put_nowait(RuntimeError(f"worker slot {self.slot_id} stdout closed"))
                        except queue.Full:
                            pass
                    self._pending.clear()

        self._router = threading.Thread(target=_loop, daemon=True, name=f"breeze-router-{self.slot_id}")
        self._router.start()

    def send_and_recv(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        self.start_router()
        rid = str(payload.get("req_id") or uuid.uuid4().hex[:12])
        wire = {**payload, "req_id": rid}
        res_q: queue.Queue[dict[str, Any] | BaseException] = queue.Queue(maxsize=1)
        with self._r_lock:
            self._pending[rid] = res_q
        try:
            with self.io_lock:
                if not self.alive() or self.proc.stdin is None:
                    raise RuntimeError(f"worker slot {self.slot_id} dead")
                self.proc.stdin.write(json.dumps(wire, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            res = res_q.get(timeout=timeout)
            if isinstance(res, BaseException):
                raise res
            return res
        finally:
            with self._r_lock:
                self._pending.pop(rid, None)

    def terminate(self, grace_sec: float = 2.5) -> None:
        if not self.alive():
            return
        try:
            with self.io_lock:
                if self.proc.stdin and not self.proc.stdin.closed:
                    self.proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                    self.proc.stdin.flush()
            self.proc.wait(timeout=grace_sec)
            return
        except Exception:
            pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(self.proc.pid), sig)
                self.proc.wait(timeout=2.0)
                return
            except Exception:
                continue


class _PendingCoalescedBatch:
    def __init__(
        self,
        compat_key: tuple[Any, ...],
        max_batch_size: int,
        window_sec: float,
        max_wait_sec: float = 120.0,
    ) -> None:
        self.compat_key = compat_key
        self.max_batch_size = max_batch_size
        now = time.monotonic()
        self.deadline = now + window_sec
        self.hard_deadline = now + max(window_sec, float(max_wait_sec))
        self.subjobs: list[dict[str, Any]] = []
        self.total_beats = 0
        self.dispatched = False
        self.done = False
        self.error: BaseException | None = None
        self.receipt_by_subjob: dict[str, dict[str, Any]] = {}


class DynamicBatchCoalescer:
    """Coalesce compatible `breeze_tts_2` subjobs arriving while idle (within `window_ms`) or while the GPU worker is busy."""

    def __init__(self, *, window_ms: float = 80.0, max_coalesce_wait_sec: float = 120.0) -> None:
        self.window_sec = max(0.0, float(window_ms) / 1000.0)
        self.max_coalesce_wait_sec = max(self.window_sec, float(max_coalesce_wait_sec))
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending: dict[tuple[Any, ...], collections.deque[_PendingCoalescedBatch]] = {}

    def notify_worker_idle(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def submit_and_wait(
        self,
        *,
        compat_key: tuple[Any, ...],
        subjob_id: str,
        beats: list[dict[str, Any]],
        base_job: dict[str, Any],
        max_batch_size: int,
        execute_fn: Any,
        is_worker_busy_fn: Any | None = None,
        window_sec_override: float | None = None,
    ) -> dict[str, Any]:
        n_beats = len(beats)
        is_leader = False
        batch: _PendingCoalescedBatch | None = None
        eff_win_sec = self.window_sec if window_sec_override is None else max(0.0, float(window_sec_override))
        with self._cond:
            q = self._pending.setdefault(compat_key, collections.deque())
            for existing in q:
                if not existing.dispatched and (existing.total_beats + n_beats) <= max_batch_size:
                    batch = existing
                    batch.subjobs.append({"subjob_id": subjob_id, "beats": beats, "base_job": base_job})
                    batch.total_beats += n_beats
                    if window_sec_override is not None:
                        batch.deadline = min(batch.deadline, time.monotonic() + eff_win_sec)
                        self._cond.notify_all()
                    if batch.total_beats >= max_batch_size:
                        self._cond.notify_all()
                    break
            if batch is None:
                batch = _PendingCoalescedBatch(
                    compat_key,
                    max_batch_size,
                    eff_win_sec,
                    max_wait_sec=self.max_coalesce_wait_sec,
                )
                batch.subjobs.append({"subjob_id": subjob_id, "beats": beats, "base_job": base_job})
                batch.total_beats = n_beats
                q.append(batch)
                is_leader = True

            if is_leader:
                while batch.total_beats < max_batch_size:
                    now = time.monotonic()
                    gpu_busy = bool(is_worker_busy_fn()) if is_worker_busy_fn is not None else False
                    if not gpu_busy:
                        rem = batch.deadline - now
                        if rem <= 0:
                            break
                        self._cond.wait(timeout=rem)
                    else:
                        rem_max = batch.hard_deadline - now
                        if rem_max <= 0:
                            break
                        self._cond.wait(timeout=min(0.25, rem_max))
                batch.dispatched = True
                cur_q = self._pending.get(compat_key)
                if cur_q is not None:
                    try:
                        cur_q.remove(batch)
                    except ValueError:
                        pass
                    if not cur_q:
                        self._pending.pop(compat_key, None)

        if is_leader:
            try:
                merged_beats: list[dict[str, Any]] = []
                for sj in batch.subjobs:
                    sid = sj["subjob_id"]
                    sj_seed = sj["base_job"].get("seed")
                    for b in sj["beats"]:
                        bc = dict(b)
                        bc["_subjob_id"] = sid
                        bc["_orig_key"] = str(b.get("key") or b.get("id") or "")
                        bc["key"] = f"{sid}__{bc['_orig_key']}"
                        if sj_seed is not None:
                            bc.setdefault("seed", sj_seed)
                        merged_beats.append(bc)
                merged_job = {**batch.subjobs[0]["base_job"], "beats": merged_beats}
                full_receipt = execute_fn(merged_job)
                if not full_receipt.get("ok"):
                    raise RuntimeError(str(full_receipt.get("error") or "synthesis_failed"))
                n_coalesced = len(batch.subjobs)
                raw_beats = list(full_receipt.get("beats") or [])
                raw_outputs = list(full_receipt.get("outputs") or [])
                by_sid_beats: dict[str, list[dict[str, Any]]] = {sj["subjob_id"]: [] for sj in batch.subjobs}
                by_sid_outs: dict[str, list[str]] = {sj["subjob_id"]: [] for sj in batch.subjobs}
                for idx_b, evt in enumerate(raw_beats):
                    sid = str(evt.get("_subjob_id") or "")
                    if not sid:
                        ek = str(evt.get("key") or "")
                        if "__" in ek:
                            sid = ek.split("__", 1)[0]
                    if sid not in by_sid_beats:
                        continue
                    cleaned = {k: v for k, v in evt.items() if k != "_subjob_id"}
                    ckey = str(cleaned.get("key") or "")
                    if ckey.startswith(f"{sid}__"):
                        cleaned["key"] = ckey[len(sid) + 2 :]
                    by_sid_beats[sid].append(cleaned)
                    out_p = str(cleaned.get("output") or (raw_outputs[idx_b] if idx_b < len(raw_outputs) else ""))
                    if out_p:
                        by_sid_outs[sid].append(out_p)
                shared_meta = {
                    k: v
                    for k, v in full_receipt.items()
                    if k not in ("beats", "outputs", "total_audio_seconds", "rescued_beats")
                }
                for sj in batch.subjobs:
                    sid = sj["subjob_id"]
                    s_beats = by_sid_beats[sid]
                    s_outs = by_sid_outs[sid]
                    s_dur = round(sum(float(b.get("duration_seconds") or 0.0) for b in s_beats), 3)
                    s_resc = sum(1 for b in s_beats if b.get("rescued"))
                    batch.receipt_by_subjob[sid] = {
                        **shared_meta,
                        "ok": True,
                        "beats": s_beats,
                        "outputs": s_outs,
                        "total_audio_seconds": s_dur,
                        "rescued_beats": s_resc,
                        "coalesced_subjobs": n_coalesced,
                    }
            except BaseException as exc:
                batch.error = exc
            finally:
                with self._cond:
                    batch.done = True
                    self._cond.notify_all()
        else:
            with self._cond:
                while not batch.done:
                    self._cond.wait(timeout=1.0)

        if batch.error is not None:
            raise batch.error
        return batch.receipt_by_subjob[subjob_id]


class BreezeWorkerPool:
    def __init__(
        self,
        *,
        runtime_root: pathlib.Path,
        model_root: pathlib.Path,
        worker_py: pathlib.Path,
        venv_py: pathlib.Path,
        max_workers: int,
        max_batch_size: int,
        idle_unload_sec: float,
        max_temp_c: int,
        soft_throttle_temp_c: int,
        soft_resume_temp_c: int,
        runs_ttl_hours: float,
        runs_max_gib: float,
        device: str = "auto",
        worker_env_overrides: dict[str, str] | None = None,
        polyglot_slot_id: int = 0,
        pipeline_slots: int | None = None,
        coalesce_window_ms: float | None = None,
        default_backend: str = "breeze_tts_2",
    ) -> None:
        self.runtime_root = runtime_root
        self.model_root = model_root
        self.worker_py = worker_py
        self.venv_py = venv_py
        self.device = _resolve_daemon_device(device)
        self.max_workers = max(1, int(max_workers))
        self.max_batch_size = max(1, int(max_batch_size))
        self.idle_unload_sec = float(idle_unload_sec)
        self.max_temp_c = int(max_temp_c)
        self.soft_throttle_temp_c = int(soft_throttle_temp_c)
        self.soft_resume_temp_c = min(int(soft_resume_temp_c), self.soft_throttle_temp_c - 1)
        self.runs_ttl_hours = float(runs_ttl_hours)
        self.runs_max_gib = float(runs_max_gib)
        self.worker_env_overrides = dict(worker_env_overrides or {})
        self.polyglot_slot_id = max(0, min(self.max_workers - 1, int(polyglot_slot_id)))
        self.default_backend = _plugins.canonicalize_plugin_id(default_backend or "breeze_tts_2")
        self._thermal_throttled = False
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._slots: list[WorkerSlot] = []
        self._next_id = 0
        self._last_activity = time.monotonic()
        self._active_run_dirs: dict[str, int] = {}
        self._stop = threading.Event()
        self._telemetry_cache = _query_gpu_telemetry(set(), device=self.device)
        self._atomic_state: tuple[int, int, int, int] = (0, 0, 0, self.max_workers)
        self._active_backend: str = self.default_backend
        dyn_raw = os.environ.get("OPL_TTS_DYNAMIC_COALESCE")
        if dyn_raw is None:
            dyn_raw = _v4_cfg_get("tts_dynamic_coalesce", "1" if self.device == "cuda" else "0")
        self.dynamic_coalesce_enabled: bool = str(dyn_raw).strip().lower() not in ("0", "false", "no", "off")
        if coalesce_window_ms is not None:
            self.coalesce_window_ms = max(0.0, float(coalesce_window_ms))
        else:
            win_raw = os.environ.get("OPL_TTS_COALESCE_WINDOW_MS")
            if win_raw is None:
                win_raw = _v4_cfg_get("tts_coalesce_window_ms", "200" if self.device == "cuda" else "80")
            self.coalesce_window_ms = max(0.0, float(win_raw or 80.0))
        if pipeline_slots is not None and int(pipeline_slots) > 0:
            raw_ps = int(pipeline_slots)
        else:
            ps_env = os.environ.get("OPL_TTS_PIPELINE_SLOTS")
            if ps_env is not None and str(ps_env).strip().isdigit():
                raw_ps = int(str(ps_env).strip())
            elif self.device == "cuda" and self.dynamic_coalesce_enabled:
                raw_ps = 4 if self.max_batch_size >= 32 else 2
            else:
                raw_ps = 1
        self.pipeline_slots: int = max(1, min(12, raw_ps))
        self.coalescer = DynamicBatchCoalescer(window_ms=self.coalesce_window_ms)
        self._wd = threading.Thread(target=self._watchdog_loop, daemon=True, name="breeze-watchdog")
        self._wd.start()

    def is_backend_busy(self, backend: str) -> bool:
        req_be = _plugins.canonicalize_plugin_id(backend)
        with self._cond:
            alive = [s for s in self._slots if s.alive()]
            if not alive:
                return False
            if any(getattr(s, "backend", "breeze_tts_2") != req_be for s in alive):
                return True
            eff_max = self._effective_max_workers(req_be)
            if len(alive) < eff_max:
                return False
            return all((s.inflight > 0 or s.initializing) for s in alive)

    def _resolve_plugin(self, plugin_id: str) -> _plugins.ResolvedPluginRuntime | None:
        return _plugins.resolve_plugin_runtime(
            plugin_id,
            runtime_root=self.runtime_root,
            device=self.device,
            breeze_model_root=self.model_root,
            breeze_worker_py=self.worker_py,
            breeze_venv_py=self.venv_py,
            max_batch_size=self.max_batch_size,
        )

    def _effective_max_workers(self, backend: str | None = None) -> int:
        if self._thermal_throttled:
            return 1
        eff_be = _plugins.canonicalize_plugin_id(backend or self._active_backend)
        if not _plugins.ENGINE_PLUGINS[eff_be].supports_multi_worker:
            return 1
        return self.max_workers

    def _publish_state_locked(self) -> None:
        alive = [s for s in self._slots if s.alive()]
        self._atomic_state = (
            len(alive),
            sum(1 for s in alive if s.inflight > 0),
            sum(s.inflight for s in alive),
            self._effective_max_workers(),
        )

    def _spawn_locked(
        self,
        manifest_sha256: str,
        *,
        backend: str = "breeze_tts_2",
        forced_slot_id: int | None = None,
    ) -> WorkerSlot:
        used_ids = {s.slot_id for s in self._slots if s.alive()}
        if forced_slot_id is not None and forced_slot_id not in used_ids:
            sid = int(forced_slot_id)
        else:
            free_pool = [i for i in range(self.max_workers) if i not in used_ids]
            sid = free_pool[0] if free_pool else self._next_id
        self._next_id = max(self._next_id, sid + 1)
        req_be = _plugins.canonicalize_plugin_id(backend)
        spec = self._resolve_plugin(req_be)
        if spec is None:
            raise RuntimeError(f"TTS engine plugin runtime not found: {req_be!r}")
        cmd = [
            os.path.abspath(str(spec.venv_py)),
            "-u",
            os.path.abspath(str(spec.worker_py)),
            "--daemon-worker",
            *(("--model-root", str(spec.model_root)) if spec.model_root is not None else ()),
            "--device", self.device,
            *spec.extra_args,
        ]
        child_env = dict(os.environ)
        child_env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        if req_be == "breeze_tts_2":
            for ek, ev in self.worker_env_overrides.items():
                child_env[str(ek)] = str(ev)
        for ek, ev in spec.env_overrides.items():
            child_env[str(ek)] = str(ev)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            text=True,
            bufsize=1,
            env=child_env,
            start_new_session=True,
        )
        slot = WorkerSlot(sid, proc, manifest_sha256)
        slot.backend = req_be  # type: ignore[attr-defined]
        return slot

    def _wait_ready(self, slot: WorkerSlot, timeout: float = 180.0) -> None:
        deadline = time.monotonic() + timeout
        assert slot.proc.stdout is not None
        while time.monotonic() < deadline:
            if not slot.alive():
                raise RuntimeError(f"Breeze worker slot {slot.slot_id} exited during load (rc={slot.proc.returncode})")
            line = slot.proc.stdout.readline()
            if not line:
                time.sleep(0.05)
                continue
            raw = line.strip()
            if not raw.startswith("{"):
                continue
            try:
                evt = json.loads(raw)
            except ValueError:
                continue
            if evt.get("event") == "ready":
                slot.ready_info = evt
                return
        raise TimeoutError(f"Breeze worker slot {slot.slot_id} ready timeout")

    def acquire_slot(
        self,
        wait_timeout: float,
        *,
        backend: str = "breeze_tts_2",
        prefer_slot_id: int | None = None,
    ) -> tuple[WorkerSlot, bool]:
        req_backend = _plugins.canonicalize_plugin_id(backend)
        deadline = time.monotonic() + max(0.05, wait_timeout)
        _, _, live_sha = _compute_runtime_manifest(self.runtime_root)
        stale: list[WorkerSlot] = []
        chosen: WorkerSlot | None = None
        spawned: WorkerSlot | None = None
        swapped_out: list[WorkerSlot] = []
        with self._cond:
            while True:
                self._slots = [s for s in self._slots if s.alive()]
                keep = []
                for s in self._slots:
                    s_be = getattr(s, "backend", "breeze_tts_2")
                    if (s.manifest_sha256 and s.manifest_sha256 != live_sha) or (s_be != req_backend):
                        if s.inflight == 0 and not s.initializing:
                            if s_be != req_backend:
                                swapped_out.append(s)
                            else:
                                stale.append(s)
                            continue
                        s.draining = True
                    keep.append(s)
                self._slots = keep
                self._publish_state_locked()

                # Never co-load different engine plugins simultaneously (mutually exclusive VRAM safety)
                other_busy = any(getattr(s, "backend", "breeze_tts_2") != req_backend for s in self._slots)
                if not other_busy:
                    eff_max = self._effective_max_workers(req_backend)
                    eff_pref = (
                        min(int(prefer_slot_id), eff_max - 1)
                        if (prefer_slot_id is not None and eff_max > 1 and req_backend == "breeze_tts_2")
                        else None
                    )
                    idle_cands = [s for s in self._slots if not s.initializing and not s.draining and s.inflight == 0 and getattr(s, "backend", "breeze_tts_2") == req_backend]
                    if eff_pref is not None:
                        pref_idle = [s for s in idle_cands if s.slot_id == eff_pref]
                        if pref_idle:
                            chosen = pref_idle[0]
                            chosen.inflight = 1
                            self._active_backend = req_backend
                            self._last_activity = time.monotonic()
                            self._publish_state_locked()
                            break
                        pref_exists = any(s.slot_id == eff_pref for s in self._slots)
                        if (not pref_exists) and len(self._slots) < eff_max:
                            if swapped_out:
                                pass
                            else:
                                spawned = self._spawn_locked(live_sha, backend=req_backend, forced_slot_id=eff_pref)
                                spawned.initializing = True
                                spawned.inflight = 1
                                self._active_backend = req_backend
                                self._slots.append(spawned)
                                self._last_activity = time.monotonic()
                                self._publish_state_locked()
                                break
                    else:
                        if idle_cands:
                            chosen = idle_cands[0]
                            chosen.inflight = 1
                            self._active_backend = req_backend
                            self._last_activity = time.monotonic()
                            self._publish_state_locked()
                            break
                        if len(self._slots) < eff_max:
                            if swapped_out:
                                pass
                            else:
                                spawned = self._spawn_locked(live_sha, backend=req_backend)
                                spawned.initializing = True
                                spawned.inflight = 1
                                self._active_backend = req_backend
                                self._slots.append(spawned)
                                self._last_activity = time.monotonic()
                                self._publish_state_locked()
                                break
                if swapped_out:
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("daemon_streams_busy")
                self._cond.wait(timeout=min(0.5, rem))

        for s in stale:
            s.terminate(grace_sec=1.0)
        if swapped_out and chosen is None and spawned is None:
            for s in swapped_out:
                s.terminate(grace_sec=3.0)
            time.sleep(0.6)
            return self.acquire_slot(max(1.0, deadline - time.monotonic()), backend=req_backend, prefer_slot_id=prefer_slot_id)
        if chosen is not None:
            return chosen, False
        assert spawned is not None
        try:
            self._wait_ready(spawned)
            with self._cond:
                spawned.initializing = False
                self._publish_state_locked()
                self._cond.notify_all()
            return spawned, True
        except Exception:
            with self._cond:
                self._slots = [s for s in self._slots if s is not spawned]
                self._publish_state_locked()
                self._cond.notify_all()
            spawned.terminate(grace_sec=1.0)
            raise

    def release_slot(self, slot: WorkerSlot, *, failed: bool = False) -> None:
        _, _, live_sha = _compute_runtime_manifest(self.runtime_root)
        kill_slot = None
        with self._cond:
            slot.inflight = max(0, slot.inflight - 1)
            slot.last_used = time.monotonic()
            if failed or not slot.alive() or (slot.draining and slot.inflight == 0) or (slot.manifest_sha256 != live_sha and slot.inflight == 0):
                self._slots = [s for s in self._slots if s is not slot]
                kill_slot = slot
            self._last_activity = time.monotonic()
            self._publish_state_locked()
            self._cond.notify_all()
        self.coalescer.notify_worker_idle()
        if kill_slot is not None:
            kill_slot.terminate(grace_sec=1.0)

    def unload(self, *, force: bool = False) -> dict[str, Any]:
        to_kill: list[WorkerSlot] = []
        with self._cond:
            keep = []
            for s in self._slots:
                if force or (s.inflight == 0 and not s.initializing):
                    to_kill.append(s)
                else:
                    s.draining = True
                    keep.append(s)
            self._slots = keep
            if not keep:
                self._active_backend = self.default_backend
            self._publish_state_locked()
            self._cond.notify_all()
        for s in to_kill:
            s.terminate()
        return {"unloaded": len(to_kill), "killed_pids": [s.pid for s in to_kill], "remaining": len(self._slots)}

    def gc_runs_dir(self, grace_sec: float = 1800.0) -> dict[str, Any]:
        runs_dir = self.runtime_root / "runs"
        if not runs_dir.is_dir():
            return {"removed_dirs": 0, "reclaimed_mib": 0.0}
        now_t = time.time()
        removed = 0
        reclaimed = 0
        entries = []
        for p in runs_dir.iterdir():
            if not p.is_dir():
                continue
            with self._lock:
                if self._active_run_dirs.get(str(p), 0) > 0:
                    continue
            st = p.stat()
            size_b = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            entries.append((st.st_mtime, size_b, p))
        entries.sort()
        total_b = sum(x[1] for x in entries)
        max_b = int(self.runs_max_gib * (1024 ** 3))
        for mtime, size_b, p in entries:
            age_s = now_t - mtime
            if age_s < grace_sec:
                continue
            if age_s > self.runs_ttl_hours * 3600.0 or total_b > max_b:
                shutil.rmtree(p, ignore_errors=True)
                removed += 1
                reclaimed += size_b
                total_b -= size_b
        return {"removed_dirs": removed, "reclaimed_mib": round(reclaimed / (1024 ** 2), 2)}

    def _watchdog_loop(self) -> None:
        while not self._stop.wait(10.0):
            try:
                with self._lock:
                    owned = {s.pid for s in self._slots if s.alive()}
                    any_busy = any(s.inflight > 0 or s.initializing for s in self._slots)
                    idle_s = time.monotonic() - self._last_activity
                tel = _query_gpu_telemetry(owned, device=self.device)
                self._telemetry_cache = tel
                temp = int(tel.get("temp_c") or 0)
                if self.device != "mps":
                    if not self._thermal_throttled and temp >= self.soft_throttle_temp_c:
                        self._thermal_throttled = True
                    elif self._thermal_throttled and 0 < temp <= self.soft_resume_temp_c:
                        self._thermal_throttled = False
                if not any_busy and owned and (idle_s >= self.idle_unload_sec or (self.device != "mps" and temp >= self.max_temp_c)):
                    self.unload(force=False)
                self.gc_runs_dir()
            except Exception:
                pass

    def health_snapshot_nonblocking(self) -> dict[str, Any]:
        loaded, busy, s_busy, s_max = self._atomic_state
        files_sha, anchors_sha, digest = _compute_runtime_manifest(self.runtime_root)
        tel = dict(self._telemetry_cache)
        poly_ready = _polyglot_seedvc.is_polyglot_runtime_ready(self.runtime_root)
        plug_map = _plugins.probe_plugins_readiness(
            self.runtime_root,
            device=self.device,
            breeze_model_root=self.model_root,
            breeze_worker_py=self.worker_py,
            breeze_venv_py=self.venv_py,
            polyglot_ready=poly_ready,
        )
        host_rt = _v4_cfg_get('tts_host_runtime_dir', "").strip() or str(self.runtime_root)
        return {
            "ok": True,
            "status": "ok",
            "engine": "unified_multi_plugin_tts",
            "tts_backend": self._active_backend,
            "active_backend": self._active_backend,
            "loaded_backend": (self._active_backend if loaded > 0 else None),
            "idle_unload_sec": self.idle_unload_sec,
            "voice_engine": "3.0.0",
            "audio_dsp_kernel": (_resolve_audio_dsp_kernel_tag()),
            "device": self.device,
            "containerized": CONTAINERIZED,
            "immutable_code": IMMUTABLE_CODE,
            "code_root": str(SCRIPT_DIR),
            "runtime_root": str(self.runtime_root),
            "host_runtime_root": host_rt,
            "auth_enabled": bool(_configured_tts_bearer_token()),
            "plugins": plug_map,
            "voxcpm_2_ready": bool(plug_map["voxcpm_2"]["ready"]),
            "voxcpm_2_variant": plug_map["voxcpm_2"]["variant"],
            "chatterbox_ready": bool(plug_map["chatterbox"]["ready"]),
            "polyglot_seedvc_ready": poly_ready,
            "conlang_proxies": _polyglot_seedvc.list_registered_conlang_codes(self.runtime_root),
            "sub_engines": _load_worker_sub_engines(self.runtime_root),
            "workers_loaded": loaded,
            "workers_busy": busy,
            "workers_max": self._effective_max_workers(),
            "streams_busy": s_busy,
            "streams_max": s_max,
            "max_batch_size": self.max_batch_size,
            "pipeline_slots": self.pipeline_slots,
            "dynamic_coalesce": bool(self.dynamic_coalesce_enabled),
            "coalesce_window_ms": self.coalesce_window_ms,
            "polyglot_slot_id": self.polyglot_slot_id,
            "daemon_tuning": {
                **dict(self.worker_env_overrides),
                "OPL_BREEZE_FAST_BACKBONE": os.environ.get("OPL_BREEZE_FAST_BACKBONE", "auto"),
                "OPL_BREEZE_FAST_DEPTH": os.environ.get("OPL_BREEZE_FAST_DEPTH", "auto"),
                "OPL_TTS_DEFAULT_BACKEND": self.default_backend,
            },
            "thermal_throttled": self._thermal_throttled,
            "formats": ["tar", "tar-flac", "json"],
            "runtime_files_sha256": files_sha,
            "anchors_sha256": anchors_sha,
            "runtime_manifest_sha256": digest,
            **tel,
        }

    def shutdown(self) -> None:
        self._stop.set()
        self.unload(force=True)


POOL: BreezeWorkerPool | None = None
LAN_ONLY: bool = _v4_cfg_get('tts_lan_only', "1").strip() != "0"


@APP.post("/unload")
def unload_endpoint(force: int = Query(default=0)) -> JSONResponse:
    assert POOL is not None
    return JSONResponse({"ok": True, **POOL.unload(force=bool(force))})


@APP.post("/gc-runs")
def gc_runs_endpoint(grace_sec: float = Query(default=1800.0)) -> JSONResponse:
    assert POOL is not None
    return JSONResponse(POOL.gc_runs_dir(grace_sec=max(0.0, grace_sec)))


@APP.post("/synthesize-shard")
async def synthesize_shard(
    request: Request,
    format: str = Query(default="tar"),
    queue_wait_sec: float = Query(default=0.0),
    coalesce_window_ms: float | None = Query(default=None),
) -> Response:
    assert POOL is not None
    job = await request.json()
    if not isinstance(job, dict) or not job.get("beats"):
        raise HTTPException(status_code=400, detail="missing beats")
    return await asyncio.to_thread(_synthesize_shard_sync, job, format, queue_wait_sec, coalesce_window_ms)


def _remap_container_anchor_path(raw: str | None, runtime_root: pathlib.Path) -> str | None:
    """Remap missing host-side anchor paths into `<runtime_root>/anchors/<basename>` inside containers."""
    val = str(raw or "").strip()
    if not val:
        return raw
    if pathlib.Path(val).is_file():
        return val
    name = pathlib.Path(val).name
    for cand in (runtime_root / "anchors" / name, runtime_root / name):
        if cand.is_file():
            return str(cand)
    return val


def _remap_obj_anchor_fields(obj: dict[str, Any], runtime_root: pathlib.Path) -> dict[str, Any]:
    out = dict(obj)
    for k in ("reference", "reference_audio", "prompt_wav_path"):
        if k in out and isinstance(out[k], str) and out[k].strip():
            out[k] = _remap_container_anchor_path(out[k], runtime_root)
    if "brand_anchor_pair" in out and isinstance(out["brand_anchor_pair"], list):
        out["brand_anchor_pair"] = [
            _remap_container_anchor_path(p, runtime_root) if isinstance(p, str) else p
            for p in out["brand_anchor_pair"]
        ]
    if isinstance(out.get("settings"), dict):
        out["settings"] = _remap_obj_anchor_fields(out["settings"], runtime_root)
    return out


def _synthesize_shard_sync(
    job: dict[str, Any],
    format: str,
    queue_wait_sec: float,
    coalesce_window_ms: float | None = None,
) -> Response:
    assert POOL is not None
    req_sub = job.get("required_sub_engines")
    if isinstance(req_sub, dict) and req_sub:
        have_sub = _load_worker_sub_engines(POOL.runtime_root)
        lag = check_version_fencing(have_sub, req_sub)
        if lag:
            raise HTTPException(status_code=409, detail={"ok": False, "error": "version_fenced", "lagging": lag})

    snap = POOL.health_snapshot_nonblocking()
    if int(snap.get("temp_c") or 0) >= POOL.max_temp_c:
        raise HTTPException(status_code=503, detail=f"gpu_temp_high({snap['temp_c']}C)")

    run_tag = uuid.uuid4().hex[:10]
    run_dir = POOL.runtime_root / "runs" / run_tag
    run_dir.mkdir(parents=True, exist_ok=True)
    patched_beats = []
    for i, b in enumerate(job.get("beats") or []):
        if not isinstance(b, dict):
            continue
        bc = _remap_obj_anchor_fields(b, POOL.runtime_root)
        key = str(bc.get("key") or bc.get("id") or f"b{i:03d}")
        bc["output"] = str(run_dir / f"{key}.wav")
        patched_beats.append(bc)
    req_backend = _plugins.canonicalize_plugin_id(
        job.get("tts_backend") or (job.get("runtime_profile") or {}).get("tts_backend") or "breeze_tts_2"
    )
    job = _remap_obj_anchor_fields(job, POOL.runtime_root)
    job = {**job, "beats": patched_beats, "runtime_root": str(POOL.runtime_root), "tts_backend": req_backend}
    if req_backend == "breeze_tts_2":
        job["model_root"] = str(POOL.model_root)

    needs_polyglot_slot = (req_backend == "breeze_tts_2") and any(
        _polyglot_seedvc.is_polyglot_seedvc_lang(str(bc.get("lang") or bc.get("language") or job.get("language") or "zh"))
        for bc in patched_beats
    )
    pref_slot = POOL.polyglot_slot_id if needs_polyglot_slot else None
    can_coalesce = (
        POOL.dynamic_coalesce_enabled
        and req_backend == "breeze_tts_2"
        and (not needs_polyglot_slot)
        and 0 < len(patched_beats) < POOL.max_batch_size
        and POOL.coalesce_window_ms > 0.0
    )

    def _run_on_pool(exec_job: dict[str, Any]) -> dict[str, Any]:
        eff_wait = float(queue_wait_sec) if float(queue_wait_sec) > 0.0 else 3600.0
        slot, spawned = POOL.acquire_slot(wait_timeout=eff_wait, backend=req_backend, prefer_slot_id=pref_slot)
        failed_local = False
        try:
            resp = slot.send_and_recv({"cmd": "synthesize", "job": exec_job}, timeout=3600.0)
            rec = resp.get("receipt") or {"ok": False, "error": f"bad_worker_resp:{resp}"}
            if not rec.get("ok"):
                raise HTTPException(status_code=500, detail=str(rec.get("error") or "synthesis_failed"))
            rec.update({"worker_slot": slot.slot_id, "worker_pid": slot.pid, "worker_spawned": spawned})
            return rec
        except HTTPException:
            raise
        except Exception:
            failed_local = True
            raise
        finally:
            POOL.release_slot(slot, failed=failed_local)

    with POOL._lock:
        POOL._active_run_dirs[str(run_dir)] = POOL._active_run_dirs.get(str(run_dir), 0) + 1
    try:
        if can_coalesce:
            rt_p = dict(job.get("runtime_profile") or {})
            primary_ref = str(
                (patched_beats[0].get("ref_audio_path") if patched_beats else "")
                or (patched_beats[0].get("reference") if patched_beats else "")
                or job.get("reference")
                or job.get("reference_audio")
                or ""
            )
            compat_key = (
                req_backend,
                str(job.get("language") or "zh"),
                str(rt_p.get("sampling_preset") or rt_p.get("preset") or ""),
                int(rt_p.get("max_new_tokens") or 1100),
                bool(rt_p.get("strict_repair", False)),
                rt_p.get("best_of_n"),
                rt_p.get("two_turn_best_of_n"),
                rt_p.get("rescue_n"),
                primary_ref,
            )
            win_ov_sec = (max(0.0, float(coalesce_window_ms)) / 1000.0) if coalesce_window_ms is not None else None
            receipt = POOL.coalescer.submit_and_wait(
                compat_key=compat_key,
                subjob_id=run_tag,
                beats=patched_beats,
                base_job=job,
                max_batch_size=POOL.max_batch_size,
                execute_fn=_run_on_pool,
                is_worker_busy_fn=lambda: POOL.is_backend_busy(req_backend),
                window_sec_override=win_ov_sec,
            )
        else:
            receipt = _run_on_pool(job)
            receipt.setdefault("coalesced_subjobs", 1)

        wt = receipt.get("wave_timings") if isinstance(receipt.get("wave_timings"), dict) else {}
        sys.stderr.write(
            f"[tts-batch] backend={req_backend} subjobs={receipt.get('coalesced_subjobs', 1)} "
            f"beats={len(patched_beats)} wave0={wt.get('wave0_s', '-')}s "
            f"rescue={wt.get('rescue_s', '-')}s({wt.get('rescue_beats_n', 0)}) "
            f"pre={wt.get('pre_rescue_s', '-')}s wall={receipt.get('wall_seconds', '-')}s "
            f"rtf={receipt.get('rtf', '-')}\n"
        )
        sys.stderr.flush()

        fmt_low = format.lower().strip()
        if fmt_low in ("tar", "tar-flac"):
            out_paths = [pathlib.Path(p) for p in (receipt.get("outputs") or []) if pathlib.Path(p).is_file()]
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tf:
                for fp in out_paths:
                    tf.add(fp, arcname=fp.name)
            wire = buf.getvalue()
            compact = {k: v for k, v in receipt.items() if k not in ("outputs", "beats")}
            compact["audio_codec"] = "wav"
            compact["wire_bytes"] = len(wire)
            hdr = urllib.parse.quote(json.dumps(compact, ensure_ascii=False))
            return Response(content=wire, media_type="application/x-tar", headers={"X-Opl-Tts-Receipt": hdr})
        return JSONResponse(receipt)
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail="daemon_streams_busy") from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=repr(exc)) from exc
    finally:
        with POOL._lock:
            cnt = POOL._active_run_dirs.get(str(run_dir), 1) - 1
            if cnt <= 0:
                POOL._active_run_dirs.pop(str(run_dir), None)
            else:
                POOL._active_run_dirs[str(run_dir)] = cnt


def _configured_tts_bearer_token() -> str:
    tok = _v4_cfg_get("tts_bearer_token", "").strip()
    if tok:
        return tok
    raw_file = _v4_cfg_get('tts_bearer_token_file', "").strip()
    cands = [pathlib.Path(raw_file).expanduser()] if raw_file else []
    if not CONTAINERIZED:
        cands.append(pathlib.Path.home() / ".config" / "opl" / "tts.token")
    for p in cands:
        try:
            if p.is_file():
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            continue
    return ""


def _verify_asgi_bearer_header(headers: list[tuple[bytes, bytes]], expected_token: str) -> bool:
    if not expected_token:
        return True
    for hk, hv in headers:
        if hk.lower() == b"authorization":
            raw = hv.decode("latin-1", errors="ignore").strip()
            if raw.lower().startswith("bearer "):
                cand = raw[7:].strip()
                return bool(cand) and hmac.compare_digest(cand, expected_token)
    return False


class _HealthzLanGuardASGI:
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            client = scope.get("client")
            chost = client[0] if isinstance(client, (tuple, list)) and client else None
            if LAN_ONLY and not is_trusted_lan_client_ip(chost):
                body = b'{"ok":false,"error":"forbidden_ip"}\n'
                await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
            if scope.get("path") == "/healthz" and scope.get("method") in ("GET", "HEAD") and POOL is not None:
                body = json.dumps(POOL.health_snapshot_nonblocking(), ensure_ascii=False).encode("utf-8")
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"cache-control", b"no-store"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else body})
                return
            expected_tok = _configured_tts_bearer_token()
            if expected_tok and not _verify_asgi_bearer_header(list(scope.get("headers") or ()), expected_tok):
                body = b'{"ok":false,"error":"unauthorized"}\n'
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.inner(scope, receive, send)


ASGI_APP = _HealthzLanGuardASGI(APP)


def main() -> None:
    global POOL, LAN_ONLY
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=18940)
    ap.add_argument("--runtime-root", type=pathlib.Path, default=pathlib.Path.home() / "ai/breeze-tts-prod")
    ap.add_argument("--model-root", type=pathlib.Path, default=None)
    ap.add_argument("--worker-py", type=pathlib.Path, default=None)
    ap.add_argument("--venv-py", type=pathlib.Path, default=None)
    ap.add_argument("--workers", type=int, default=int(_v4_cfg_get('tts_workers', "1")))
    ap.add_argument("--device", choices=("auto", "cuda", "mps"), default=_v4_cfg_get('tts_device', "auto"))
    ap.add_argument("--max-batch-size", type=int, default=int(_v4_cfg_get('breeze_max_batch_size', "24")))
    ap.add_argument("--idle-unload-sec", type=float, default=float(_v4_cfg_get('tts_idle_unload_sec', "600")))
    ap.add_argument("--default-backend", default=os.environ.get("OPL_TTS_DEFAULT_BACKEND", _v4_cfg_get("tts_default_backend", "breeze_tts_2")))
    ap.add_argument("--max-temp-c", type=int, default=82)
    ap.add_argument("--soft-throttle-temp-c", type=int, default=79)
    ap.add_argument("--soft-resume-temp-c", type=int, default=74)
    ap.add_argument("--runs-ttl-hours", type=float, default=24.0)
    ap.add_argument("--runs-max-gib", type=float, default=4.0)
    ap.add_argument("--allow-public-bind", action="store_true")
    args = ap.parse_args()

    if args.allow_public_bind:
        LAN_ONLY = False
    rt = args.runtime_root.expanduser().resolve()
    m_root = (args.model_root.expanduser().resolve() if args.model_root else (rt / "checkpoints/Breeze-TTS-2"))
    if args.worker_py:
        w_py = args.worker_py.expanduser().resolve()
    elif IMMUTABLE_CODE and (SCRIPT_DIR / "tts_worker.py").is_file():
        w_py = SCRIPT_DIR / "tts_worker.py"
    else:
        w_py = rt / "tts_worker.py"
        if not w_py.is_file():
            w_py = SCRIPT_DIR / "tts_worker.py"
    env_breeze_py = _v4_cfg_get('breeze_python', "").strip()
    v_py = (
        args.venv_py
        if args.venv_py
        else (pathlib.Path(env_breeze_py).expanduser() if env_breeze_py else (rt / ".venv/bin/python"))
    )
    v_py = pathlib.Path(os.path.abspath(str(v_py)))

    for cache_env in ("TORCHINDUCTOR_CACHE_DIR", "TRITON_CACHE_DIR"):
        c_dir = os.environ.get(cache_env, "").strip()
        if c_dir:
            try:
                pathlib.Path(c_dir).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    tuning = _load_daemon_tuning_override(rt)
    eff_workers = max(1, int(tuning.get("max_workers") or args.workers))
    eff_max_bs = max(1, int(tuning.get("max_batch_size") or args.max_batch_size))
    eff_poly_slot = int(tuning.get("polyglot_slot_id") or 0)
    eff_pipeline_slots = int(tuning["pipeline_slots"]) if tuning.get("pipeline_slots") is not None else None
    eff_coalesce_win = float(tuning["coalesce_window_ms"]) if tuning.get("coalesce_window_ms") is not None else None
    worker_env_ov: dict[str, str] = {}
    for cfg_key, env_key in (
        ("best_of_n", "OPL_BREEZE_BEST_OF_N"),
        ("two_turn_best_of_n", "OPL_BREEZE_TWO_TURN_BEST_OF_N"),
        ("rescue_n", "OPL_BREEZE_RESCUE_N"),
        ("dynamic_token_cap", "OPL_BREEZE_DYNAMIC_TOKEN_CAP"),
        ("length_bucket", "OPL_BREEZE_LENGTH_BUCKET"),
        ("pre_rescue", "OPL_BREEZE_PRE_RESCUE"),
    ):
        if cfg_key in tuning and tuning[cfg_key] is not None:
            worker_env_ov[env_key] = str(tuning[cfg_key])

    POOL = BreezeWorkerPool(
        runtime_root=rt,
        model_root=m_root,
        worker_py=w_py,
        venv_py=v_py,
        max_workers=eff_workers,
        max_batch_size=eff_max_bs,
        idle_unload_sec=args.idle_unload_sec,
        max_temp_c=args.max_temp_c,
        soft_throttle_temp_c=args.soft_throttle_temp_c,
        soft_resume_temp_c=args.soft_resume_temp_c,
        runs_ttl_hours=args.runs_ttl_hours,
        runs_max_gib=args.runs_max_gib,
        device=args.device,
        worker_env_overrides=worker_env_ov,
        polyglot_slot_id=eff_poly_slot,
        pipeline_slots=eff_pipeline_slots,
        coalesce_window_ms=eff_coalesce_win,
        default_backend=args.default_backend,
    )

    def _on_term(_signum: int, _frame: Any) -> None:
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
