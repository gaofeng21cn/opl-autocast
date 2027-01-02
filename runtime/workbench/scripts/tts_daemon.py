#!/usr/bin/env python3
"""Persistent HTTP daemon for unified multi-plugin TTS (`breeze_tts_2` / `voice_engine = 3.0.0`)."""
from __future__ import annotations

import argparse, asyncio, collections, hashlib, hmac, io, ipaddress, json, os, pathlib, queue, shutil, signal, subprocess, sys, tarfile, threading, time, urllib.parse, uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
import uvicorn

from workbench_core.node_config import get_setting as _v4_cfg_get

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import polyglot_seedvc as _polyglot_seedvc  # noqa: E402
import tts_engine_plugins as _plugins  # noqa: E402

APP = FastAPI(title="OPL Unified Multi-Plugin TTS Daemon", version="3.1.0")
_MANIFEST_CACHE: dict[str, Any] = {"sig": None, "files": {}, "anchors": {}, "digest": ""}
CONTAINERIZED = _v4_cfg_get("tts_containerized", "0").strip().lower() in ("1", "true", "yes", "on")
IMMUTABLE_CODE = CONTAINERIZED or _v4_cfg_get("tts_immutable_code", "0").strip().lower() in ("1", "true", "yes", "on")
_SYNC_FILES = (
    "tts_worker.py", "tts_engine_plugins.py", "voxcpm_plugin_worker.py", "voxcpm_plugin_backends.py",
    "chatterbox_plugin_worker.py", "tts_daemon.py", "tts_backends.py", "breeze_fast_depth.py",
    "breeze_fast_backbone.py", "polyglot_seedvc.py", "breeze_homophone_compiler.py",
    "mandarin_pronunciation_ssot.json", "brand_rules.py", "brand_pronunciation_gate.py",
    "_opl_audio_codec.py", "chinese_prosody_lexicon.py", "narration_text_guard.py",
    "compliance_pack_loader.py", "opl_tts_client.py", "one_take_continuity.py",
    "voice_noise_guard.py", "conlang_proxies.json",
    "workbench_core/__init__.py", "workbench_core/node_config.py", "workbench_core/native_exec.py",
)
POOL: BreezeWorkerPool | None = None
LAN_ONLY: bool = _v4_cfg_get("tts_lan_only", "1").strip() != "0"


def _resolve_audio_dsp_kernel_tag() -> str:
    if _v4_cfg_get("disable_rust_audio_dsp", "").strip().lower() in ("1", "true", "yes", "on"):
        return "python_fallback"
    try:
        import opl_audio_dsp_rs as _dsp  # type: ignore[import-not-found]
        return f"opl_audio_dsp_rs/{_dsp.kernel_version()}"
    except Exception:
        return "python_fallback"


def is_trusted_lan_client_ip(host_str: str | None) -> bool:
    raw = str(host_str or "").strip()
    if not raw or raw in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(raw)
        ip = ip.ipv4_mapped if (ip.version == 6 and ip.ipv4_mapped is not None) else ip
        cgnat = ipaddress.ip_network(".".join(("100", "64", "0", "0")) + "/10")
        return ip.is_loopback or ip.is_private or (ip.version == 4 and ip in cgnat)
    except ValueError:
        return False


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_json_safe(path: pathlib.Path) -> dict[str, Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _load_worker_sub_engines(runtime_root: pathlib.Path) -> dict[str, str]:
    cands = (SCRIPT_DIR.parent / "worker_sub_engines.json", runtime_root / "worker_sub_engines.json")
    for cand in (cands if IMMUTABLE_CODE else cands[::-1]):
        if cand.is_file() and isinstance((se := _load_json_safe(cand).get("sub_engines")), dict):
            return {str(k): str(v) for k, v in se.items()}
    return {"voice_engine": "3.0.0"}


def _load_daemon_tuning_override(runtime_root: pathlib.Path) -> dict[str, Any]:
    return _load_json_safe(runtime_root / "daemon_config.json") if (runtime_root / "daemon_config.json").is_file() else {}


def _parse_semver(raw: Any) -> tuple[int, int, int]:
    parts = [int(p) for p in str(raw or "0").split(".")[:3] if p.isdigit()]
    return tuple((parts + [0, 0, 0])[:3])  # type: ignore[return-value]


def check_version_fencing(have: dict[str, str], required: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(required, dict):
        return []
    return [{"engine": str(k), "have": have.get(str(k), "0.0.0"), "required": str(req_v)} for k, req_v in required.items() if _parse_semver(have.get(str(k), "0.0.0")) < _parse_semver(req_v)]


def _resolve_sync_code_file(runtime_root: pathlib.Path, fn: str) -> pathlib.Path | None:
    cands = (SCRIPT_DIR / fn, SCRIPT_DIR.parent / "data" / fn, runtime_root / fn) if IMMUTABLE_CODE else (runtime_root / fn, SCRIPT_DIR / fn, SCRIPT_DIR.parent / "data" / fn)
    return next((c for c in cands if c.is_file()), None)


def _compute_runtime_manifest(runtime_root: pathlib.Path) -> tuple[dict[str, str], dict[str, str], str]:
    sig_items, resolved_code = [], []
    for fn in _SYNC_FILES:
        if (fp := _resolve_sync_code_file(runtime_root, fn)) is not None:
            st = fp.stat(); sig_items.append((fn, int(st.st_mtime_ns), int(st.st_size))); resolved_code.append((fn, fp))
    anc_dir = runtime_root / "anchors"
    anc_files = sorted(anc_dir.glob("*.wav")) if anc_dir.is_dir() else []
    for fp in anc_files:
        st = fp.stat(); sig_items.append((f"anchors/{fp.name}", int(st.st_mtime_ns), int(st.st_size)))
    sig = tuple(sig_items)
    if _MANIFEST_CACHE["sig"] == sig:
        return _MANIFEST_CACHE["files"], _MANIFEST_CACHE["anchors"], _MANIFEST_CACHE["digest"]
    files_sha = {fn: _sha256_file(fp) for fn, fp in resolved_code}
    anchors_sha = {fp.name: _sha256_file(fp) for fp in anc_files}
    digest = hashlib.sha256(json.dumps({"f": files_sha, "a": anchors_sha}, sort_keys=True).encode()).hexdigest()
    _MANIFEST_CACHE.update(sig=sig, files=files_sha, anchors=anchors_sha, digest=digest)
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


def _query_gpu_telemetry(owned_pids: set[int], *, device: str = "cuda") -> dict[str, Any]:
    if str(device).lower() == "mps":
        try: load1 = round(float(os.getloadavg()[0]), 2)
        except Exception: load1 = 0.0
        return {"gpu_name": "Apple Silicon MPS", "used_vram_mib": 0, "total_vram_mib": 0, "temp_c": 0, "foreign_vram_mib": 0, "cpu_load1": load1}
    smi = next((c for c in ("/usr/lib/wsl/lib/nvidia-smi", "/usr/local/bin/nvidia-smi", "/usr/bin/nvidia-smi") if os.path.isfile(c) and os.access(c, os.X_OK)), "nvidia-smi")
    try:
        parts = [p.strip() for p in subprocess.check_output([smi, "--query-gpu=name,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"], text=True, timeout=3.0).strip().splitlines()[0].split(",")]
        used = int(float(parts[1]))
        return {"gpu_name": parts[0], "used_vram_mib": used, "total_vram_mib": int(float(parts[2])), "temp_c": int(float(parts[3])), "foreign_vram_mib": 0 if owned_pids else used}
    except Exception:
        return {"gpu_name": "unknown", "used_vram_mib": 0, "total_vram_mib": 0, "temp_c": 0, "foreign_vram_mib": 0}


class WorkerSlot:
    def __init__(self, slot_id: int, proc: subprocess.Popen[str], manifest_sha256: str) -> None:
        self.slot_id, self.proc, self.pid, self.manifest_sha256 = slot_id, proc, proc.pid, manifest_sha256
        self.io_lock, self._r_lock = threading.Lock(), threading.Lock()
        self.inflight, self.initializing, self.draining, self.last_used = 0, False, False, time.monotonic()
        self.ready_info: dict[str, Any] = {}
        self._pending: dict[str, queue.Queue[dict[str, Any] | BaseException]] = {}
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
                    if not raw.startswith("{"): continue
                    try: msg = json.loads(raw)
                    except ValueError: continue
                    with self._r_lock: q = self._pending.pop(str(msg.get("req_id") or ""), None)
                    if q is not None: q.put_nowait(msg)
            finally:
                with self._r_lock:
                    for q in self._pending.values():
                        try: q.put_nowait(RuntimeError(f"worker slot {self.slot_id} stdout closed"))
                        except queue.Full: pass
                    self._pending.clear()
        self._router = threading.Thread(target=_loop, daemon=True, name=f"breeze-router-{self.slot_id}")
        self._router.start()

    def send_and_recv(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        self.start_router()
        rid = str(payload.get("req_id") or uuid.uuid4().hex[:12])
        res_q: queue.Queue[dict[str, Any] | BaseException] = queue.Queue(maxsize=1)
        with self._r_lock: self._pending[rid] = res_q
        try:
            with self.io_lock:
                if not self.alive() or self.proc.stdin is None: raise RuntimeError(f"worker slot {self.slot_id} dead")
                self.proc.stdin.write(json.dumps({**payload, "req_id": rid}, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            res = res_q.get(timeout=timeout)
            if isinstance(res, BaseException): raise res
            return res
        finally:
            with self._r_lock: self._pending.pop(rid, None)

    def terminate(self, grace_sec: float = 2.5) -> None:
        if not self.alive(): return
        try:
            with self.io_lock:
                if self.proc.stdin and not self.proc.stdin.closed:
                    self.proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n"); self.proc.stdin.flush()
            self.proc.wait(timeout=grace_sec); return
        except Exception: pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try: os.killpg(os.getpgid(self.proc.pid), sig); self.proc.wait(timeout=2.0); return
            except Exception: continue


class _PendingCoalescedBatch:
    def __init__(self, compat_key: tuple[Any, ...], max_batch_size: int, window_sec: float, max_wait_sec: float = 120.0) -> None:
        now = time.monotonic()
        self.compat_key, self.max_batch_size = compat_key, max_batch_size
        self.deadline, self.hard_deadline = now + window_sec, now + max(window_sec, float(max_wait_sec))
        self.subjobs: list[dict[str, Any]] = []
        self.total_beats, self.dispatched, self.done = 0, False, False
        self.error: BaseException | None = None
        self.receipt_by_subjob: dict[str, dict[str, Any]] = {}


class DynamicBatchCoalescer:
    """Coalesce compatible `breeze_tts_2` subjobs within `window_ms` or while the GPU worker is busy."""

    def __init__(self, *, window_ms: float = 80.0, max_coalesce_wait_sec: float = 120.0) -> None:
        self.window_sec = max(0.0, float(window_ms) / 1000.0)
        self.max_coalesce_wait_sec = max(self.window_sec, float(max_coalesce_wait_sec))
        self._lock = threading.Lock(); self._cond = threading.Condition(self._lock)
        self._pending: dict[tuple[Any, ...], collections.deque[_PendingCoalescedBatch]] = {}

    def notify_worker_idle(self) -> None:
        with self._cond: self._cond.notify_all()

    def submit_and_wait(
        self, *, compat_key: tuple[Any, ...], subjob_id: str, beats: list[dict[str, Any]],
        base_job: dict[str, Any], max_batch_size: int, execute_fn: Any,
        is_worker_busy_fn: Any | None = None, window_sec_override: float | None = None,
    ) -> dict[str, Any]:
        n_beats, is_leader, batch = len(beats), False, None
        eff_win = self.window_sec if window_sec_override is None else max(0.0, float(window_sec_override))
        with self._cond:
            q = self._pending.setdefault(compat_key, collections.deque())
            for ex in q:
                if not ex.dispatched and (ex.total_beats + n_beats) <= max_batch_size:
                    batch = ex; ex.subjobs.append({"subjob_id": subjob_id, "beats": beats, "base_job": base_job}); ex.total_beats += n_beats
                    if window_sec_override is not None: ex.deadline = min(ex.deadline, time.monotonic() + eff_win)
                    self._cond.notify_all() if (window_sec_override is not None or ex.total_beats >= max_batch_size) else None
                    break
            if batch is None:
                batch = _PendingCoalescedBatch(compat_key, max_batch_size, eff_win, max_wait_sec=self.max_coalesce_wait_sec)
                batch.subjobs.append({"subjob_id": subjob_id, "beats": beats, "base_job": base_job}); batch.total_beats = n_beats
                q.append(batch); is_leader = True
            if is_leader:
                while batch.total_beats < max_batch_size:
                    now, busy = time.monotonic(), bool(is_worker_busy_fn()) if is_worker_busy_fn is not None else False
                    rem = (batch.hard_deadline if busy else batch.deadline) - now
                    if rem <= 0: break
                    self._cond.wait(timeout=min(0.25, rem) if busy else rem)
                batch.dispatched = True
                if (cq := self._pending.get(compat_key)) is not None:
                    try: cq.remove(batch)
                    except ValueError: pass
                    if not cq: self._pending.pop(compat_key, None)
        if is_leader:
            try:
                merged_beats: list[dict[str, Any]] = []
                for sj in batch.subjobs:
                    sid, sj_seed = sj["subjob_id"], sj["base_job"].get("seed")
                    for b in sj["beats"]:
                        ok = str(b.get("key") or b.get("id") or "")
                        bc = {**b, "_subjob_id": sid, "_orig_key": ok, "key": f"{sid}__{ok}"}
                        if sj_seed is not None: bc.setdefault("seed", sj_seed)
                        merged_beats.append(bc)
                full = execute_fn({**batch.subjobs[0]["base_job"], "beats": merged_beats})
                if not full.get("ok"): raise RuntimeError(str(full.get("error") or "synthesis_failed"))
                by_b: dict[str, list[dict[str, Any]]] = {sj["subjob_id"]: [] for sj in batch.subjobs}
                by_o: dict[str, list[str]] = {sj["subjob_id"]: [] for sj in batch.subjobs}
                raw_outs = list(full.get("outputs") or [])
                for idx_b, evt in enumerate(full.get("beats") or []):
                    sid = str(evt.get("_subjob_id") or (str(evt.get("key") or "").split("__", 1)[0] if "__" in str(evt.get("key") or "") else ""))
                    if sid not in by_b: continue
                    cl = {k: v for k, v in evt.items() if k != "_subjob_id"}
                    if str(cl.get("key") or "").startswith(f"{sid}__"): cl["key"] = str(cl["key"])[len(sid) + 2 :]
                    by_b[sid].append(cl)
                    if (op := str(cl.get("output") or (raw_outs[idx_b] if idx_b < len(raw_outs) else ""))): by_o[sid].append(op)
                shared = {k: v for k, v in full.items() if k not in ("beats", "outputs", "total_audio_seconds", "rescued_beats")}
                for sj in batch.subjobs:
                    sid = sj["subjob_id"]; sb = by_b[sid]
                    batch.receipt_by_subjob[sid] = {**shared, "ok": True, "beats": sb, "outputs": by_o[sid], "total_audio_seconds": round(sum(float(b.get("duration_seconds") or 0.0) for b in sb), 3), "rescued_beats": sum(1 for b in sb if b.get("rescued")), "coalesced_subjobs": len(batch.subjobs)}
            except BaseException as exc:
                batch.error = exc
            finally:
                with self._cond: batch.done = True; self._cond.notify_all()
        else:
            with self._cond:
                while not batch.done: self._cond.wait(timeout=1.0)
        if batch.error is not None: raise batch.error
        return batch.receipt_by_subjob[subjob_id]


class BreezeWorkerPool:
    def __init__(
        self, *, runtime_root: pathlib.Path, model_root: pathlib.Path, worker_py: pathlib.Path, venv_py: pathlib.Path,
        max_workers: int, max_batch_size: int, idle_unload_sec: float, max_temp_c: int, soft_throttle_temp_c: int,
        soft_resume_temp_c: int, runs_ttl_hours: float, runs_max_gib: float, device: str = "auto",
        worker_env_overrides: dict[str, str] | None = None, polyglot_slot_id: int = 0,
        pipeline_slots: int | None = None, coalesce_window_ms: float | None = None, default_backend: str = "breeze_tts_2",
    ) -> None:
        self.runtime_root, self.model_root, self.worker_py, self.venv_py = runtime_root, model_root, worker_py, venv_py
        self.device = _resolve_daemon_device(device)
        self.max_workers, self.max_batch_size = max(1, int(max_workers)), max(1, int(max_batch_size))
        self.idle_unload_sec, self.max_temp_c = float(idle_unload_sec), int(max_temp_c)
        self.soft_throttle_temp_c = int(soft_throttle_temp_c)
        self.soft_resume_temp_c = min(int(soft_resume_temp_c), self.soft_throttle_temp_c - 1)
        self.runs_ttl_hours, self.runs_max_gib = float(runs_ttl_hours), float(runs_max_gib)
        self.worker_env_overrides = dict(worker_env_overrides or {})
        self.polyglot_slot_id = max(0, min(self.max_workers - 1, int(polyglot_slot_id)))
        self.default_backend = _plugins.canonicalize_plugin_id(default_backend or "breeze_tts_2")
        self._thermal_throttled, self._lock = False, threading.Lock(); self._cond = threading.Condition(self._lock)
        self._slots: list[WorkerSlot] = []; self._next_id = 0; self._last_activity = time.monotonic()
        self._active_run_dirs: dict[str, int] = {}; self._stop = threading.Event()
        self._telemetry_cache = _query_gpu_telemetry(set(), device=self.device)
        self._atomic_state = (0, 0, 0, self.max_workers); self._active_backend = self.default_backend
        dyn_raw = os.environ.get("OPL_TTS_DYNAMIC_COALESCE") or _v4_cfg_get("tts_dynamic_coalesce", "1" if self.device == "cuda" else "0")
        self.dynamic_coalesce_enabled = str(dyn_raw).strip().lower() not in ("0", "false", "no", "off")
        win_raw = os.environ.get("OPL_TTS_COALESCE_WINDOW_MS") or _v4_cfg_get("tts_coalesce_window_ms", "200" if self.device == "cuda" else "80")
        self.coalesce_window_ms = max(0.0, float(coalesce_window_ms if coalesce_window_ms is not None else (win_raw or 80.0)))
        ps_env = os.environ.get("OPL_TTS_PIPELINE_SLOTS")
        raw_ps = int(pipeline_slots) if (pipeline_slots is not None and int(pipeline_slots) > 0) else (int(ps_env) if (ps_env and ps_env.strip().isdigit()) else ((4 if self.max_batch_size >= 32 else 2) if (self.device == "cuda" and self.dynamic_coalesce_enabled) else 1))
        self.pipeline_slots = max(1, min(12, raw_ps))
        self.coalescer = DynamicBatchCoalescer(window_ms=self.coalesce_window_ms)
        self._wd = threading.Thread(target=self._watchdog_loop, daemon=True, name="breeze-watchdog"); self._wd.start()

    def is_backend_busy(self, backend: str) -> bool:
        req = _plugins.canonicalize_plugin_id(backend)
        with self._cond:
            alive = [s for s in self._slots if s.alive()]
            if not alive: return False
            if any(getattr(s, "backend", "breeze_tts_2") != req for s in alive): return True
            return len(alive) >= self._effective_max_workers(req) and all((s.inflight > 0 or s.initializing) for s in alive)

    def _effective_max_workers(self, backend: str | None = None) -> int:
        if self._thermal_throttled: return 1
        return self.max_workers if _plugins.ENGINE_PLUGINS[_plugins.canonicalize_plugin_id(backend or self._active_backend)].supports_multi_worker else 1

    def _publish_state_locked(self) -> None:
        alive = [s for s in self._slots if s.alive()]
        self._atomic_state = (len(alive), sum(1 for s in alive if s.inflight > 0), sum(s.inflight for s in alive), self._effective_max_workers())

    def _spawn_locked(self, manifest_sha256: str, *, backend: str = "breeze_tts_2", forced_slot_id: int | None = None) -> WorkerSlot:
        used = {s.slot_id for s in self._slots if s.alive()}
        sid = int(forced_slot_id) if (forced_slot_id is not None and forced_slot_id not in used) else next((i for i in range(self.max_workers) if i not in used), self._next_id)
        self._next_id = max(self._next_id, sid + 1); req = _plugins.canonicalize_plugin_id(backend)
        spec = _plugins.resolve_plugin_runtime(req, runtime_root=self.runtime_root, device=self.device, breeze_model_root=self.model_root, breeze_worker_py=self.worker_py, breeze_venv_py=self.venv_py, max_batch_size=self.max_batch_size)
        if spec is None: raise RuntimeError(f"TTS engine plugin runtime not found: {req!r}")
        cmd = [os.path.abspath(str(spec.venv_py)), "-u", os.path.abspath(str(spec.worker_py)), "--daemon-worker", *(("--model-root", str(spec.model_root)) if spec.model_root is not None else ()), "--device", self.device, *spec.extra_args]
        env = {**os.environ, "PYTORCH_CUDA_ALLOC_CONF": os.environ.get("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True"), **({k: str(v) for k, v in self.worker_env_overrides.items()} if req == "breeze_tts_2" else {}), **{k: str(v) for k, v in spec.env_overrides.items()}}
        slot = WorkerSlot(sid, subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr, text=True, bufsize=1, env=env, start_new_session=True), manifest_sha256)
        slot.backend = req; return slot  # type: ignore[attr-defined]

    def _wait_ready(self, slot: WorkerSlot, timeout: float = 180.0) -> None:
        dl = time.monotonic() + timeout; assert slot.proc.stdout is not None
        while time.monotonic() < dl:
            if not slot.alive(): raise RuntimeError(f"Breeze worker slot {slot.slot_id} exited during load (rc={slot.proc.returncode})")
            line = slot.proc.stdout.readline()
            if not line: time.sleep(0.05); continue
            if line.strip().startswith("{"):
                try:
                    if (evt := json.loads(line.strip())).get("event") == "ready": slot.ready_info = evt; return
                except ValueError: pass
        raise TimeoutError(f"Breeze worker slot {slot.slot_id} ready timeout")

    def acquire_slot(self, wait_timeout: float, *, backend: str = "breeze_tts_2", prefer_slot_id: int | None = None) -> tuple[WorkerSlot, bool]:
        req, dl, live_sha = _plugins.canonicalize_plugin_id(backend), time.monotonic() + max(0.05, wait_timeout), _compute_runtime_manifest(self.runtime_root)[2]
        stale: list[WorkerSlot] = []; swapped: list[WorkerSlot] = []; chosen = spawned = None
        with self._cond:
            while True:
                self._slots = [s for s in self._slots if s.alive()]; keep = []
                for s in self._slots:
                    s_be = getattr(s, "backend", "breeze_tts_2")
                    if (s.manifest_sha256 and s.manifest_sha256 != live_sha) or s_be != req:
                        if s.inflight == 0 and not s.initializing: (swapped if s_be != req else stale).append(s); continue
                        s.draining = True
                    keep.append(s)
                self._slots = keep; self._publish_state_locked()
                if not any(getattr(s, "backend", "breeze_tts_2") != req for s in self._slots):
                    eff_max = self._effective_max_workers(req)
                    eff_pref = min(int(prefer_slot_id), eff_max - 1) if (prefer_slot_id is not None and eff_max > 1 and req == "breeze_tts_2") else None
                    idle = [s for s in self._slots if not s.initializing and not s.draining and s.inflight == 0 and getattr(s, "backend", "breeze_tts_2") == req]
                    pref_idle = [s for s in idle if s.slot_id == eff_pref] if eff_pref is not None else idle
                    if pref_idle:
                        chosen = pref_idle[0]; chosen.inflight = 1; self._active_backend = req; self._last_activity = time.monotonic(); self._publish_state_locked(); break
                    if not swapped and len(self._slots) < eff_max and (eff_pref is None or not any(s.slot_id == eff_pref for s in self._slots)):
                        spawned = self._spawn_locked(live_sha, backend=req, forced_slot_id=eff_pref); spawned.initializing = True; spawned.inflight = 1
                        self._active_backend = req; self._slots.append(spawned); self._last_activity = time.monotonic(); self._publish_state_locked(); break
                if swapped: break
                if (rem := dl - time.monotonic()) <= 0: raise TimeoutError("daemon_streams_busy")
                self._cond.wait(timeout=min(0.5, rem))
        for s in stale: s.terminate(grace_sec=1.0)
        if swapped and chosen is None and spawned is None:
            for s in swapped: s.terminate(grace_sec=3.0)
            time.sleep(0.6); return self.acquire_slot(max(1.0, dl - time.monotonic()), backend=req, prefer_slot_id=prefer_slot_id)
        if chosen is not None: return chosen, False
        assert spawned is not None
        try:
            self._wait_ready(spawned)
            with self._cond: spawned.initializing = False; self._publish_state_locked(); self._cond.notify_all()
            return spawned, True
        except Exception:
            with self._cond: self._slots = [s for s in self._slots if s is not spawned]; self._publish_state_locked(); self._cond.notify_all()
            spawned.terminate(grace_sec=1.0); raise

    def release_slot(self, slot: WorkerSlot, *, failed: bool = False) -> None:
        live_sha, kill = _compute_runtime_manifest(self.runtime_root)[2], None
        with self._cond:
            slot.inflight = max(0, slot.inflight - 1); slot.last_used = time.monotonic()
            if failed or not slot.alive() or (slot.inflight == 0 and (slot.draining or slot.manifest_sha256 != live_sha)):
                self._slots = [s for s in self._slots if s is not slot]; kill = slot
            self._last_activity = time.monotonic(); self._publish_state_locked(); self._cond.notify_all()
        self.coalescer.notify_worker_idle()
        if kill is not None: kill.terminate(grace_sec=1.0)

    def unload(self, *, force: bool = False) -> dict[str, Any]:
        with self._cond:
            kill = [s for s in self._slots if force or (s.inflight == 0 and not s.initializing)]
            keep = [s for s in self._slots if s not in kill]
            for s in keep: s.draining = True
            self._slots = keep; self._active_backend = self.default_backend if not keep else self._active_backend
            self._publish_state_locked(); self._cond.notify_all()
        for s in kill: s.terminate()
        return {"unloaded": len(kill), "killed_pids": [s.pid for s in kill], "remaining": len(self._slots)}

    def gc_runs_dir(self, grace_sec: float = 1800.0) -> dict[str, Any]:
        runs_dir = self.runtime_root / "runs"
        if not runs_dir.is_dir(): return {"removed_dirs": 0, "reclaimed_mib": 0.0}
        now_t, removed, reclaimed, entries = time.time(), 0, 0, []
        for p in runs_dir.iterdir():
            if not p.is_dir(): continue
            with self._lock:
                if self._active_run_dirs.get(str(p), 0) > 0: continue
            entries.append((p.stat().st_mtime, sum(f.stat().st_size for f in p.rglob("*") if f.is_file()), p))
        entries.sort(); total_b, max_b = sum(x[1] for x in entries), int(self.runs_max_gib * (1024 ** 3))
        for mtime, sz, p in entries:
            if (age := now_t - mtime) >= grace_sec and (age > self.runs_ttl_hours * 3600.0 or total_b > max_b):
                shutil.rmtree(p, ignore_errors=True); removed += 1; reclaimed += sz; total_b -= sz
        return {"removed_dirs": removed, "reclaimed_mib": round(reclaimed / (1024 ** 2), 2)}

    def _watchdog_loop(self) -> None:
        while not self._stop.wait(10.0):
            try:
                with self._lock:
                    owned, any_busy, idle_s = {s.pid for s in self._slots if s.alive()}, any(s.inflight > 0 or s.initializing for s in self._slots), time.monotonic() - self._last_activity
                self._telemetry_cache = tel = _query_gpu_telemetry(owned, device=self.device)
                temp = int(tel.get("temp_c") or 0)
                if self.device != "mps":
                    if not self._thermal_throttled and temp >= self.soft_throttle_temp_c: self._thermal_throttled = True
                    elif self._thermal_throttled and 0 < temp <= self.soft_resume_temp_c: self._thermal_throttled = False
                if not any_busy and owned and (idle_s >= self.idle_unload_sec or (self.device != "mps" and temp >= self.max_temp_c)): self.unload(force=False)
                self.gc_runs_dir()
            except Exception: pass

    def health_snapshot_nonblocking(self) -> dict[str, Any]:
        loaded, busy, s_busy, s_max = self._atomic_state
        files_sha, anchors_sha, digest = _compute_runtime_manifest(self.runtime_root)
        poly_ready = _polyglot_seedvc.is_polyglot_runtime_ready(self.runtime_root)
        plug_map = _plugins.probe_plugins_readiness(self.runtime_root, device=self.device, breeze_model_root=self.model_root, breeze_worker_py=self.worker_py, breeze_venv_py=self.venv_py, polyglot_ready=poly_ready)
        return {
            "ok": True, "status": "ok", "engine": "unified_multi_plugin_tts", "tts_backend": self._active_backend,
            "active_backend": self._active_backend, "loaded_backend": self._active_backend if loaded > 0 else None,
            "idle_unload_sec": self.idle_unload_sec, "voice_engine": "3.0.0", "audio_dsp_kernel": _resolve_audio_dsp_kernel_tag(),
            "device": self.device, "containerized": CONTAINERIZED, "immutable_code": IMMUTABLE_CODE,
            "code_root": str(SCRIPT_DIR), "runtime_root": str(self.runtime_root),
            "host_runtime_root": _v4_cfg_get("tts_host_runtime_dir", "").strip() or str(self.runtime_root),
            "auth_enabled": bool(_configured_tts_bearer_token()), "plugins": plug_map,
            "voxcpm_2_ready": bool(plug_map["voxcpm_2"]["ready"]), "voxcpm_2_variant": plug_map["voxcpm_2"]["variant"],
            "chatterbox_ready": bool(plug_map["chatterbox"]["ready"]), "polyglot_seedvc_ready": poly_ready,
            "conlang_proxies": _polyglot_seedvc.list_registered_conlang_codes(self.runtime_root),
            "sub_engines": _load_worker_sub_engines(self.runtime_root), "workers_loaded": loaded, "workers_busy": busy,
            "workers_max": self._effective_max_workers(), "streams_busy": s_busy, "streams_max": s_max,
            "max_batch_size": self.max_batch_size, "pipeline_slots": self.pipeline_slots,
            "dynamic_coalesce": bool(self.dynamic_coalesce_enabled), "coalesce_window_ms": self.coalesce_window_ms,
            "polyglot_slot_id": self.polyglot_slot_id,
            "daemon_tuning": {**self.worker_env_overrides, "OPL_BREEZE_FAST_BACKBONE": os.environ.get("OPL_BREEZE_FAST_BACKBONE", "auto"), "OPL_BREEZE_FAST_DEPTH": os.environ.get("OPL_BREEZE_FAST_DEPTH", "auto"), "OPL_BREEZE_BACKBONE_CUDAGRAPH": os.environ.get("OPL_BREEZE_BACKBONE_CUDAGRAPH", "0"), "OPL_BREEZE_WEIGHT_QUANT": os.environ.get("OPL_BREEZE_WEIGHT_QUANT", "none"), "OPL_TTS_DEFAULT_BACKEND": self.default_backend},
            "thermal_throttled": self._thermal_throttled, "formats": ["tar", "tar-flac", "json"],
            "runtime_files_sha256": files_sha, "anchors_sha256": anchors_sha, "runtime_manifest_sha256": digest, **self._telemetry_cache,
        }

    def shutdown(self) -> None:
        self._stop.set(); self.unload(force=True)


def _remap_anchor(raw: str | None, rr: pathlib.Path) -> str | None:
    val = str(raw or "").strip()
    if not val or pathlib.Path(val).is_file(): return raw
    return next((str(c) for c in (rr / "anchors" / pathlib.Path(val).name, rr / pathlib.Path(val).name) if c.is_file()), val)


def _remap_obj(obj: dict[str, Any], rr: pathlib.Path) -> dict[str, Any]:
    out = dict(obj)
    for k in ("reference", "reference_audio", "prompt_wav_path"):
        if isinstance(out.get(k), str) and out[k].strip(): out[k] = _remap_anchor(out[k], rr)
    if isinstance(out.get("brand_anchor_pair"), list): out["brand_anchor_pair"] = [_remap_anchor(p, rr) if isinstance(p, str) else p for p in out["brand_anchor_pair"]]
    if isinstance(out.get("settings"), dict): out["settings"] = _remap_obj(out["settings"], rr)
    return out


_remap_container_anchor_path = _remap_anchor
_remap_obj_anchor_fields = _remap_obj


def _configured_tts_bearer_token() -> str:
    if (tok := _v4_cfg_get("tts_bearer_token", "").strip()): return tok
    rf = _v4_cfg_get("tts_bearer_token_file", "").strip()
    cands = ([pathlib.Path(rf).expanduser()] if rf else []) + ([] if CONTAINERIZED else [pathlib.Path.home() / ".config/opl/tts.token"])
    for p in cands:
        try:
            if p.is_file() and (val := p.read_text(encoding="utf-8").strip()): return val
        except OSError: pass
    return ""


def _synthesize_shard_sync(job: dict[str, Any], fmt: str, queue_wait_sec: float, coalesce_window_ms: float | None = None) -> Response:
    assert POOL is not None
    if isinstance((req_sub := job.get("required_sub_engines")), dict) and req_sub and (lag := check_version_fencing(_load_worker_sub_engines(POOL.runtime_root), req_sub)):
        raise HTTPException(status_code=409, detail={"ok": False, "error": "version_fenced", "lagging": lag})
    if int((snap := POOL.health_snapshot_nonblocking()).get("temp_c") or 0) >= POOL.max_temp_c:
        raise HTTPException(status_code=503, detail=f"gpu_temp_high({snap['temp_c']}C)")
    run_tag, run_dir = uuid.uuid4().hex[:10], POOL.runtime_root / "runs" / uuid.uuid4().hex[:10]
    run_dir = POOL.runtime_root / "runs" / run_tag; run_dir.mkdir(parents=True, exist_ok=True)
    patched = [{**bc, "output": str(run_dir / f"{bc.get('key') or bc.get('id') or f'b{i:03d}'}.wav")} for i, b in enumerate(job.get("beats") or []) if isinstance(b, dict) and (bc := _remap_obj(b, POOL.runtime_root))]
    req_be = _plugins.canonicalize_plugin_id(job.get("tts_backend") or (job.get("runtime_profile") or {}).get("tts_backend") or "breeze_tts_2")
    job = {**_remap_obj(job, POOL.runtime_root), "beats": patched, "runtime_root": str(POOL.runtime_root), "tts_backend": req_be, **({"model_root": str(POOL.model_root)} if req_be == "breeze_tts_2" else {})}
    needs_pg = req_be == "breeze_tts_2" and any(_polyglot_seedvc.is_polyglot_seedvc_lang(str(b.get("lang") or b.get("language") or job.get("language") or "zh")) for b in patched)
    pref_slot = POOL.polyglot_slot_id if needs_pg else None
    def _run(exec_job: dict[str, Any]) -> dict[str, Any]:
        slot, spawned = POOL.acquire_slot(wait_timeout=float(queue_wait_sec) if float(queue_wait_sec) > 0 else 3600.0, backend=req_be, prefer_slot_id=pref_slot)
        failed = False
        try:
            rec = slot.send_and_recv({"cmd": "synthesize", "job": exec_job}, timeout=3600.0).get("receipt") or {"ok": False, "error": "bad_worker_resp"}
            if not rec.get("ok"): raise HTTPException(status_code=500, detail=str(rec.get("error") or "synthesis_failed"))
            return {**rec, "worker_slot": slot.slot_id, "worker_pid": slot.pid, "worker_spawned": spawned}
        except HTTPException: raise
        except Exception: failed = True; raise
        finally: POOL.release_slot(slot, failed=failed)
    with POOL._lock: POOL._active_run_dirs[str(run_dir)] = POOL._active_run_dirs.get(str(run_dir), 0) + 1
    try:
        if POOL.dynamic_coalesce_enabled and req_be == "breeze_tts_2" and not needs_pg and 0 < len(patched) < POOL.max_batch_size and POOL.coalesce_window_ms > 0:
            rt_p = dict(job.get("runtime_profile") or {})
            ck = (req_be, str(job.get("language") or "zh"), str(rt_p.get("sampling_preset") or rt_p.get("preset") or ""), int(rt_p.get("max_new_tokens") or 1100), bool(rt_p.get("strict_repair", False)), rt_p.get("best_of_n"), rt_p.get("two_turn_best_of_n"), rt_p.get("rescue_n"), str((patched[0].get("ref_audio_path") if patched else "") or (patched[0].get("reference") if patched else "") or job.get("reference") or job.get("reference_audio") or ""))
            receipt = POOL.coalescer.submit_and_wait(compat_key=ck, subjob_id=run_tag, beats=patched, base_job=job, max_batch_size=POOL.max_batch_size, execute_fn=_run, is_worker_busy_fn=lambda: POOL.is_backend_busy(req_be), window_sec_override=(max(0.0, float(coalesce_window_ms)) / 1000.0) if coalesce_window_ms is not None else None)
        else:
            receipt = _run(job); receipt.setdefault("coalesced_subjobs", 1)
        wt = receipt.get("wave_timings") if isinstance(receipt.get("wave_timings"), dict) else {}
        sys.stderr.write(f"[tts-batch] backend={req_be} subjobs={receipt.get('coalesced_subjobs', 1)} beats={len(patched)} wave0={wt.get('wave0_s', '-')}s rescue={wt.get('rescue_s', '-')}s({wt.get('rescue_beats_n', 0)}) wall={receipt.get('wall_seconds', '-')}s rtf={receipt.get('rtf', '-')}\n"); sys.stderr.flush()
        if fmt.lower().strip() in ("tar", "tar-flac"):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tf:
                for p in (receipt.get("outputs") or []):
                    if (fp := pathlib.Path(p)).is_file(): tf.add(fp, arcname=fp.name)
            wire = buf.getvalue()
            compact = {k: v for k, v in receipt.items() if k not in ("outputs", "beats")} | {"audio_codec": "wav", "wire_bytes": len(wire)}
            return Response(content=wire, media_type="application/x-tar", headers={"X-Opl-Tts-Receipt": urllib.parse.quote(json.dumps(compact, ensure_ascii=False))})
        return JSONResponse(receipt)
    except TimeoutError as exc: raise HTTPException(status_code=503, detail="daemon_streams_busy") from exc
    except HTTPException: raise
    except Exception as exc: raise HTTPException(status_code=500, detail=repr(exc)) from exc
    finally:
        with POOL._lock:
            if (cnt := POOL._active_run_dirs.get(str(run_dir), 1) - 1) <= 0: POOL._active_run_dirs.pop(str(run_dir), None)
            else: POOL._active_run_dirs[str(run_dir)] = cnt


@APP.post("/unload")
def unload_endpoint(force: int = Query(default=0)) -> JSONResponse:
    assert POOL is not None; return JSONResponse({"ok": True, **POOL.unload(force=bool(force))})


@APP.post("/gc-runs")
def gc_runs_endpoint(grace_sec: float = Query(default=1800.0)) -> JSONResponse:
    assert POOL is not None; return JSONResponse(POOL.gc_runs_dir(grace_sec=max(0.0, grace_sec)))


@APP.post("/synthesize-shard")
async def synthesize_shard(request: Request, format: str = Query(default="tar"), queue_wait_sec: float = Query(default=0.0), coalesce_window_ms: float | None = Query(default=None)) -> Response:
    job = await request.json()
    if not isinstance(job, dict) or not job.get("beats"): raise HTTPException(status_code=400, detail="missing beats")
    return await asyncio.to_thread(_synthesize_shard_sync, job, format, queue_wait_sec, coalesce_window_ms)


class _HealthzLanGuardASGI:
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        async def _reply(code: int, body: bytes, cc: bytes | None = None) -> None:
            hdrs = [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode())] + ([(b"cache-control", cc)] if cc else [])
            await send({"type": "http.response.start", "status": code, "headers": hdrs})
            await send({"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else body})
        if scope.get("type") == "http":
            ch = scope["client"][0] if isinstance(scope.get("client"), (tuple, list)) and scope["client"] else None
            if LAN_ONLY and not is_trusted_lan_client_ip(ch): return await _reply(403, b'{"ok":false,"error":"forbidden_ip"}\n')
            if scope.get("path") == "/healthz" and scope.get("method") in ("GET", "HEAD") and POOL is not None:
                return await _reply(200, json.dumps(POOL.health_snapshot_nonblocking(), ensure_ascii=False).encode("utf-8"), b"no-store")
            if (tok := _configured_tts_bearer_token()) and not any(hk.lower() == b"authorization" and (r := hv.decode("latin-1", "ignore").strip()).lower().startswith("bearer ") and hmac.compare_digest(r[7:].strip(), tok) for hk, hv in (scope.get("headers") or ())):
                return await _reply(401, b'{"ok":false,"error":"unauthorized"}\n')
        await self.inner(scope, receive, send)


ASGI_APP = _HealthzLanGuardASGI(APP)


def main() -> None:
    global POOL, LAN_ONLY
    ap = argparse.ArgumentParser(description=__doc__)
    for fl, kw in (("--host", dict(default="0.0.0.0")), ("--port", dict(type=int, default=18940)), ("--runtime-root", dict(type=pathlib.Path, default=pathlib.Path.home() / "ai/breeze-tts-prod")), ("--model-root", dict(type=pathlib.Path, default=None)), ("--worker-py", dict(type=pathlib.Path, default=None)), ("--venv-py", dict(type=pathlib.Path, default=None)), ("--workers", dict(type=int, default=int(_v4_cfg_get("tts_workers", "1")))), ("--device", dict(choices=("auto", "cuda", "mps"), default=_v4_cfg_get("tts_device", "auto"))), ("--max-batch-size", dict(type=int, default=int(_v4_cfg_get("breeze_max_batch_size", "24")))), ("--idle-unload-sec", dict(type=float, default=float(_v4_cfg_get("tts_idle_unload_sec", "600")))), ("--default-backend", dict(default=os.environ.get("OPL_TTS_DEFAULT_BACKEND", _v4_cfg_get("tts_default_backend", "breeze_tts_2")))), ("--max-temp-c", dict(type=int, default=82)), ("--soft-throttle-temp-c", dict(type=int, default=79)), ("--soft-resume-temp-c", dict(type=int, default=74)), ("--runs-ttl-hours", dict(type=float, default=24.0)), ("--runs-max-gib", dict(type=float, default=4.0))):
        ap.add_argument(fl, **kw)
    ap.add_argument("--allow-public-bind", action="store_true"); args = ap.parse_args()
    if args.allow_public_bind: LAN_ONLY = False
    rt = args.runtime_root.expanduser().resolve()
    m_root = args.model_root.expanduser().resolve() if args.model_root else (rt / "checkpoints/Breeze-TTS-2")
    w_py = args.worker_py.expanduser().resolve() if args.worker_py else (SCRIPT_DIR / "tts_worker.py" if (IMMUTABLE_CODE and (SCRIPT_DIR / "tts_worker.py").is_file()) else (rt / "tts_worker.py" if (rt / "tts_worker.py").is_file() else SCRIPT_DIR / "tts_worker.py"))
    env_bp = _v4_cfg_get("breeze_python", "").strip()
    v_py = pathlib.Path(os.path.abspath(str(args.venv_py or (pathlib.Path(env_bp).expanduser() if env_bp else rt / ".venv/bin/python"))))
    for ce in ("TORCHINDUCTOR_CACHE_DIR", "TRITON_CACHE_DIR"):
        if (cd := os.environ.get(ce, "").strip()): pathlib.Path(cd).mkdir(parents=True, exist_ok=True)
    tuning = _load_daemon_tuning_override(rt)
    env_map = (("best_of_n", "OPL_BREEZE_BEST_OF_N"), ("two_turn_best_of_n", "OPL_BREEZE_TWO_TURN_BEST_OF_N"), ("rescue_n", "OPL_BREEZE_RESCUE_N"), ("dynamic_token_cap", "OPL_BREEZE_DYNAMIC_TOKEN_CAP"), ("length_bucket", "OPL_BREEZE_LENGTH_BUCKET"), ("pre_rescue", "OPL_BREEZE_PRE_RESCUE"), ("backbone_cudagraph", "OPL_BREEZE_BACKBONE_CUDAGRAPH"), ("weight_quant", "OPL_BREEZE_WEIGHT_QUANT"))
    POOL = BreezeWorkerPool(runtime_root=rt, model_root=m_root, worker_py=w_py, venv_py=v_py, max_workers=max(1, int(tuning.get("max_workers") or args.workers)), max_batch_size=max(1, int(tuning.get("max_batch_size") or args.max_batch_size)), idle_unload_sec=args.idle_unload_sec, max_temp_c=args.max_temp_c, soft_throttle_temp_c=args.soft_throttle_temp_c, soft_resume_temp_c=args.soft_resume_temp_c, runs_ttl_hours=args.runs_ttl_hours, runs_max_gib=args.runs_max_gib, device=args.device, worker_env_overrides={ek: str(tuning[ck]) for ck, ek in env_map if tuning.get(ck) is not None}, polyglot_slot_id=int(tuning.get("polyglot_slot_id") or 0), pipeline_slots=int(tuning["pipeline_slots"]) if tuning.get("pipeline_slots") is not None else None, coalesce_window_ms=float(tuning["coalesce_window_ms"]) if tuning.get("coalesce_window_ms") is not None else None, default_backend=args.default_backend)
    for sig in (signal.SIGTERM, signal.SIGINT): signal.signal(sig, lambda _s, _f: (POOL.shutdown() if POOL else None, (_ for _ in ()).throw(SystemExit(0))))
    try: uvicorn.run(ASGI_APP, host=args.host, port=args.port, log_level="warning")
    finally:
        if POOL is not None: POOL.shutdown()


if __name__ == "__main__":
    main()
