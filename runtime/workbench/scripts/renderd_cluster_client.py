#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generic Multi-Node `opl-renderd` HTTP CAS + Zstd Cluster Client with 504/Timeout Circuit Breaker,
Dynamic Co-Located Voice-Load-Aware `VideoToolbox` / `NVENC` Affinity Routing, and Multi-Engine v3
Capability-Aware Shot Dispatch.

Zero hardcoded private IPs, hostnames, or account names. Reads optional node topology from
`OPL_FLEET_YAML`, `OPL_FLEET_CONFIG`, or `${OPL_MATRIX_DATA_ROOT}/config/fleet.yaml`.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None

OPL_WB = Path(__file__).resolve().parents[1]
LAN_HOST_SLOT_DIR = Path(_v4_cfg_get('lan_host_slot_dir', None) or "/tmp/opl_lan_host_slots")

_ASSET_SHA_LOCK = threading.Lock()
_ASSET_SHA_CACHE: dict[tuple[int, int, int, int], str] = {}
_REMOTE_CAS_LOCK = threading.Lock()
_REMOTE_CAS_KNOWN: dict[str, set[str]] = {}
_RENDERD_HEALTH_LOCK = threading.Lock()
_RENDERD_HEALTH_CACHE: dict[str, tuple[float, bool, str, dict[str, Any]]] = {}
_RENDERD_ENGINES_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_FLEET_ALIGN_LOCK = threading.Lock()
_FLEET_ALIGN_CACHE: tuple[float, dict[str, dict[str, Any]]] = (0.0, {})
_FLEET_SYNC_LAST_TS: dict[str, float] = {}
_TCP_SCREEN_LOCK = threading.Lock()
_TCP_SCREEN_CACHE: dict[str, tuple[float, bool]] = {}

_TTS_LOAD_LOCK = threading.Lock()
_TTS_LOAD_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_TTS_INFLIGHT: dict[str, threading.Event] = {}

_GPU_WOL_LOCK = threading.Lock()
_LAST_GPU_WOL_TS = 0.0
_CORETEXT_LANE_ACTIVE = threading.Event()
_LOCAL_PLAYWRIGHT_SEM = threading.Semaphore(1)

RENDERD_HTTP_TIMEOUT_SEC = max(120, int(_v4_cfg_get('renderd_http_timeout_sec', "540")))
TTS_LOAD_CACHE_TTL_SEC = max(0.25, float(_v4_cfg_get('render_tts_probe_ttl_sec', "2.5") or 2.5))
TTS_HTTP_PROBE_TIMEOUT_SEC = max(0.15, min(2.0, float(_v4_cfg_get('render_tts_probe_timeout_sec', "0.65") or 0.65)))
_TTS_CACHE_MAX_ENTRIES = 256
_TCP_CACHE_MAX_ENTRIES = 512

_BUNDLE_EXCLUDED_SUFFIXES = (".map", ".pyc", ".pyo", ".mp4", ".mov", ".avi", ".mkv", ".tmp")
_BUNDLE_EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".DS_Store", "node_modules"}


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{now_iso()}] {msg}", flush=True)


def reset_affinity_caches_for_tests() -> None:
    """Clear bounded in-memory health and TTS load caches for deterministic unit tests."""
    with _RENDERD_HEALTH_LOCK:
        _RENDERD_HEALTH_CACHE.clear()
        _RENDERD_ENGINES_CACHE.clear()
    with _TCP_SCREEN_LOCK:
        _TCP_SCREEN_CACHE.clear()
    with _TTS_LOAD_LOCK:
        _TTS_LOAD_CACHE.clear()
        _TTS_INFLIGHT.clear()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _memo_sha256_file(path: Path) -> str:
    st = path.stat()
    key = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    with _ASSET_SHA_LOCK:
        hit = _ASSET_SHA_CACHE.get(key)
    if hit:
        return hit
    digest = sha256_file(path)
    with _ASSET_SHA_LOCK:
        if len(_ASSET_SHA_CACHE) > 20000:
            _ASSET_SHA_CACHE.clear()
        _ASSET_SHA_CACHE[key] = digest
    return digest


def _atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _render_env() -> dict[str, str]:
    env = dict(os.environ)
    env["OPL_AUTOCAST_REMOTION_ROOT"] = str(OPL_WB)
    return env


def _load_fleet_yaml() -> dict[str, Any]:
    cands: list[Path] = []
    for cfg_k in ("fleet_yaml", "fleet_config"):
        raw_p = str(_v4_cfg_get(cfg_k) or "").strip()
        if raw_p:
            cands.append(Path(raw_p).expanduser())
    for root_k in ("content_root", "matrix_data_root", "matrix_repo_root"):
        val = str(_v4_cfg_get(root_k) or "").strip()
        if val:
            cands.append(Path(val).expanduser() / "config" / "fleet.yaml")
    for p in cands:
        if p.is_file():
            try:
                raw_txt = p.read_text(encoding="utf-8")
                if yaml is not None:
                    doc = yaml.safe_load(raw_txt) or {}
                else:
                    doc = json.loads(raw_txt) or {}
                if isinstance(doc, dict):
                    return doc
            except Exception:
                continue
    return {"nodes": []}


def _derive_tts_endpoints(render_endpoints: list[str], explicit_tts_endpoints: list[str], tts_port: int) -> list[str]:
    out: list[str] = []
    for ep in explicit_tts_endpoints:
        clean = str(ep).replace("http://", "").replace("https://", "").strip().rstrip("/")
        if clean and clean not in out:
            out.append(clean)
    if out:
        return out
    for hp in render_endpoints:
        clean_hp = str(hp).replace("http://", "").replace("https://", "").strip().rstrip("/")
        host = clean_hp.rsplit(":", 1)[0].strip()
        if host:
            cand = f"{host}:{tts_port}"
            if cand not in out:
                out.append(cand)
    return out


def _load_cluster_nodes() -> list[dict[str, Any]]:
    fallback_eps: dict[str, str] = {}
    raw_fb = _v4_cfg_get('render_fallback_endpoints_json', None) or _v4_cfg_get('tailscale_render_endpoints_json', None) or "{}"
    try:
        parsed = json.loads(raw_fb)
        if isinstance(parsed, dict):
            fallback_eps = {str(k): str(v) for k, v in parsed.items()}
    except Exception:
        pass
    default_tts_port = max(1, int(_v4_cfg_get('tts_port', "18940") or 18940))
    cfg = _load_fleet_yaml()
    nodes_out: list[dict[str, Any]] = []
    for nd in cfg.get("nodes") or []:
        if not isinstance(nd, dict):
            continue
        nid = str(nd.get("node_id") or "").strip()
        if int(nd.get("max_render_slots") or 0) <= 0:
            continue
        slots_obj = nd.get("slots") if isinstance(nd.get("slots"), dict) else {}
        slots = int(
            slots_obj.get("render_total")
            or slots_obj.get("idle_render_total")
            or nd.get("max_render_slots")
            or 0
        )
        eps = [str(e).strip() for e in (nd.get("render_endpoints") or []) if str(e).strip()]
        fb_ep = fallback_eps.get(nid)
        if fb_ep and fb_ep not in eps:
            eps.append(fb_ep)
        if not nid or slots <= 0 or not eps:
            continue

        os_fam = str(nd.get("os") or "").strip().lower()
        role = str(nd.get("role") or "").strip().lower()
        enc_hint = str(nd.get("encoder") or "").strip().lower()
        caps = {str(c).strip().lower() for c in (nd.get("capabilities") or []) if str(c).strip()}
        is_publisher = ("publisher" in caps) or ("xhs_chrome" in caps) or ("publisher" in role)
        is_apple = (
            nid == "local"
            or "darwin" in os_fam
            or "macos" in os_fam
            or "coretext" in caps
            or "videotoolbox" in caps
            or "videotoolbox" in enc_hint
            or eps[0].startswith(("127.0.0.1:", "localhost:"))
        )
        explicit_tts_eps = [str(e).strip() for e in (nd.get("tts_endpoints") or []) if str(e).strip()]
        tts_slots_cfg = int(slots_obj.get("tts_total") or 0)
        has_tts = bool(explicit_tts_eps) or ("tts" in caps) or ("tts-worker" in role) or (tts_slots_cfg > 0)
        node_tts_port = max(1, int(nd.get("tts_port") or default_tts_port))
        tts_eps = _derive_tts_endpoints(eps, explicit_tts_eps, node_tts_port) if has_tts else []

        default_rank = 3 if is_publisher else (2 if is_apple else 1)
        explicit_rank = int(nd["render_priority"]) if nd.get("render_priority") is not None else None
        priority_rank = explicit_rank if explicit_rank is not None else default_rank
        nodes_out.append({
            "node_id": nid,
            "max_slots": slots,
            "endpoints": eps,
            "tts_endpoints": tts_eps,
            "has_tts": has_tts,
            "is_publisher": is_publisher,
            "os_family": os_fam,
            "encoder_hint": enc_hint,
            "is_apple_coretext": is_apple,
            "_explicit_rank": explicit_rank,
            "_rank": priority_rank,
        })
    nodes_out.sort(key=lambda n: (n["_rank"], -n["max_slots"], n["node_id"]))
    return nodes_out


CLUSTER_NODES: list[dict[str, Any]] = _load_cluster_nodes()


def _fast_tcp_online(host_port: str, *, positive_ttl: float = 12.0, negative_ttl: float = 4.0) -> bool:
    now = time.monotonic()
    with _TCP_SCREEN_LOCK:
        cached = _TCP_SCREEN_CACHE.get(host_port)
    if cached is not None:
        ttl = positive_ttl if cached[1] else negative_ttl
        if (now - cached[0]) < ttl:
            return cached[1]
    hp = host_port.rsplit(":", 1)
    ok = False
    if len(hp) == 2:
        try:
            with socket.create_connection((hp[0], int(hp[1])), timeout=0.15):
                ok = True
        except OSError:
            ok = False
    with _TCP_SCREEN_LOCK:
        if len(_TCP_SCREEN_CACHE) >= _TCP_CACHE_MAX_ENTRIES:
            _TCP_SCREEN_CACHE.clear()
        _TCP_SCREEN_CACHE[host_port] = (now, ok)
    return ok


def _probe_node_renderd(node: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    nid = node["node_id"]
    now = time.monotonic()
    with _RENDERD_HEALTH_LOCK:
        cached = _RENDERD_HEALTH_CACHE.get(nid)
    if cached is not None:
        ttl = 20.0 if cached[1] else 5.0
        if (now - cached[0]) < ttl:
            return cached[1], cached[2], cached[3]
    for hp in node["endpoints"]:
        if not _fast_tcp_online(hp):
            continue
        url = f"http://{hp}"
        try:
            with urllib.request.urlopen(f"{url}/healthz", timeout=1.5) as resp:
                if resp.status == 200:
                    doc = json.loads(resp.read().decode("utf-8"))
                    if doc.get("ok") and doc.get("ready") is not False:
                        caps = dict(doc.get("capabilities") or {})
                        encoders_obj = doc.get("encoders") if isinstance(doc.get("encoders"), dict) else {}
                        enc = str(doc.get("encoder") or encoders_obj.get("h264") or "").strip().lower()
                        if enc:
                            caps["_encoder"] = enc
                        rd_ver = str(doc.get("version") or "").strip()
                        if rd_ver:
                            caps["_renderd_version"] = rd_ver
                        raw_max_jobs = doc.get("maxJobs") if doc.get("maxJobs") is not None else doc.get("max_jobs")
                        if raw_max_jobs is not None:
                            try:
                                caps["_max_jobs"] = max(1, int(raw_max_jobs))
                            except (TypeError, ValueError):
                                pass
                        raw_busy_jobs = doc.get("busyJobs") if doc.get("busyJobs") is not None else doc.get("active_jobs")
                        if raw_busy_jobs is not None:
                            try:
                                caps["_busy_jobs"] = max(0, int(raw_busy_jobs))
                            except (TypeError, ValueError):
                                pass
                        raw_cpu_cores = doc.get("cpu_cores") if doc.get("cpu_cores") is not None else doc.get("cpuCores")
                        if raw_cpu_cores is not None:
                            try:
                                caps["_cpu_cores"] = max(1, int(raw_cpu_cores))
                            except (TypeError, ValueError):
                                pass
                        engines_map = doc.get("engines") if isinstance(doc.get("engines"), dict) else {}
                        norm_engines = {
                            str(k): dict(v)
                            for k, v in engines_map.items()
                            if isinstance(v, dict)
                        }
                        if norm_engines:
                            caps["_engines"] = norm_engines
                        with _RENDERD_HEALTH_LOCK:
                            _RENDERD_HEALTH_CACHE[nid] = (now, True, url, caps)
                            _RENDERD_ENGINES_CACHE[nid] = norm_engines
                        return True, url, caps
        except Exception:
            continue
    fallback_url = f"http://{node['endpoints'][0]}"
    with _RENDERD_HEALTH_LOCK:
        _RENDERD_HEALTH_CACHE[nid] = (now, False, fallback_url, {})
        _RENDERD_ENGINES_CACHE.pop(nid, None)
    return False, fallback_url, {}


def _empty_tts_load_snapshot() -> dict[str, Any]:
    return {
        "reachable": False,
        "device": "",
        "streams_max": 0,
        "streams_busy": 0,
        "workers_loaded": 0,
        "thermal_throttled": False,
        "saturated": False,
        "busy_ratio": 0.0,
        "free_vram_mib": -1,
        "active_backend": "",
        "nvenc_cohost_single_slot": False,
    }


def _dynamic_tts_affinity_enabled() -> bool:
    raw = _v4_cfg_get('render_dynamic_tts_affinity', "1").strip().lower()
    return raw not in ("0", "false", "off", "no")


def _probe_node_tts_load(node: dict[str, Any]) -> dict[str, Any]:
    """Probe co-located TTS daemon (`/healthz`) with single-flight locking, short TTL cache, and fail-open timeout."""
    if not _dynamic_tts_affinity_enabled():
        return _empty_tts_load_snapshot()
    raw_tts_eps = [str(e).strip() for e in (node.get("tts_endpoints") or []) if str(e).strip()]
    has_tts = bool(node.get("has_tts")) or bool(raw_tts_eps)
    if not has_tts:
        return _empty_tts_load_snapshot()
    if not raw_tts_eps:
        tts_port = max(1, int(_v4_cfg_get('tts_port', "18940") or 18940))
        raw_tts_eps = _derive_tts_endpoints(list(node.get("endpoints") or []), [], tts_port)
    if not raw_tts_eps:
        return _empty_tts_load_snapshot()

    nid = str(node["node_id"])
    ttl_s = max(0.25, float(TTS_LOAD_CACHE_TTL_SEC))
    now = time.monotonic()

    wait_evt: threading.Event | None = None
    is_leader = False
    with _TTS_LOAD_LOCK:
        cached = _TTS_LOAD_CACHE.get(nid)
        if cached is not None and (now - cached[0]) < ttl_s:
            return dict(cached[1])
        existing_evt = _TTS_INFLIGHT.get(nid)
        if existing_evt is not None:
            wait_evt = existing_evt
        else:
            wait_evt = threading.Event()
            _TTS_INFLIGHT[nid] = wait_evt
            is_leader = True

    if not is_leader and wait_evt is not None:
        wait_evt.wait(timeout=min(1.2, TTS_HTTP_PROBE_TIMEOUT_SEC + 0.35))
        with _TTS_LOAD_LOCK:
            after = _TTS_LOAD_CACHE.get(nid)
            if after is not None:
                return dict(after[1])
        return _empty_tts_load_snapshot()

    snap = _empty_tts_load_snapshot()
    try:
        for hp in raw_tts_eps:
            clean_hp = hp.replace("http://", "").replace("https://", "").rstrip("/")
            if not _fast_tcp_online(clean_hp, positive_ttl=ttl_s, negative_ttl=ttl_s):
                continue
            try:
                with urllib.request.urlopen(f"http://{clean_hp}/healthz", timeout=TTS_HTTP_PROBE_TIMEOUT_SEC) as resp:
                    if resp.status != 200:
                        continue
                    doc = json.loads(resp.read().decode("utf-8"))
                    if not isinstance(doc, dict) or doc.get("ok") is False:
                        continue
                    raw_smax = doc.get("streams_max")
                    if raw_smax is None:
                        raw_smax = doc.get("workers_max")
                    raw_sbusy = doc.get("streams_busy")
                    if raw_sbusy is None:
                        raw_sbusy = doc.get("workers_busy")
                    s_max = max(0, int(raw_smax or 0))
                    s_busy = max(0, int(raw_sbusy or 0))
                    raw_wloaded = doc.get("workers_loaded")
                    w_loaded = max(0, int(raw_wloaded)) if raw_wloaded is not None else (1 if s_busy > 0 else 0)
                    vram_tts_loaded = (
                        (raw_wloaded is not None and w_loaded >= 2)
                        or (raw_wloaded is not None and s_max >= 2 and s_busy >= 1 and w_loaded >= 1)
                    )
                    active_backend = str(doc.get("active_backend") or doc.get("tts_backend") or "").strip().lower()
                    raw_used_vram = doc.get("used_vram_mib")
                    raw_total_vram = doc.get("total_vram_mib")
                    free_vram_mib = -1
                    if raw_used_vram is not None and raw_total_vram is not None:
                        try:
                            used_v = int(raw_used_vram)
                            total_v = int(raw_total_vram)
                            if total_v > 0 and used_v >= 0:
                                free_vram_mib = max(0, total_v - used_v)
                        except (TypeError, ValueError):
                            free_vram_mib = -1
                    try:
                        min_free_vram_mib = max(
                            0,
                            int(_v4_cfg_get('render_nvenc_min_free_vram_mib', "8192") or 8192),
                        )
                    except ValueError:
                        min_free_vram_mib = 8192
                    throttled = bool(doc.get("thermal_throttled") is True)
                    # A single-worker (`1w`) Breeze TTS 2 GPU with generous free VRAM keeps its dedicated
                    # hardware NVENC silicon idle — allow 1 safe concurrent NVENC slot alongside TTS.
                    # Stay fail-closed (`saturated=True`) for `voxcpm_2`, multi-worker TTS, low VRAM, or throttling.
                    nvenc_cohost_safe = bool(
                        s_max == 1
                        and w_loaded <= 1
                        and not throttled
                        and active_backend != "voxcpm_2"
                        and free_vram_mib >= min_free_vram_mib
                    )
                    saturated = bool(
                        ((s_max > 0 and s_busy >= s_max) and not nvenc_cohost_safe)
                        or throttled
                        or vram_tts_loaded
                    )
                    ratio = (float(s_busy) / float(s_max)) if s_max > 0 else 0.0
                    snap = {
                        "reachable": True,
                        "device": str(doc.get("device") or "").strip().lower(),
                        "streams_max": s_max,
                        "streams_busy": s_busy,
                        "workers_loaded": w_loaded,
                        "thermal_throttled": throttled,
                        "saturated": saturated,
                        "busy_ratio": round(ratio, 4),
                        "free_vram_mib": free_vram_mib,
                        "active_backend": active_backend,
                        "nvenc_cohost_single_slot": bool(nvenc_cohost_safe and s_busy >= 1),
                    }
                    break
            except Exception:
                continue
        store_ts = time.monotonic()
        with _TTS_LOAD_LOCK:
            if len(_TTS_LOAD_CACHE) >= _TTS_CACHE_MAX_ENTRIES:
                _TTS_LOAD_CACHE.clear()
            _TTS_LOAD_CACHE[nid] = (store_ts, dict(snap))
        return snap
    finally:
        with _TTS_LOAD_LOCK:
            evt = _TTS_INFLIGHT.pop(nid, None)
        if evt is not None:
            evt.set()


def classify_render_hardware_tier(node: dict[str, Any], rd_caps: dict[str, Any] | None = None) -> str:
    """Classify a render node into `'cuda_nvenc'`, `'videotoolbox'`, or `'software_fallback'`."""
    caps_doc = rd_caps if isinstance(rd_caps, dict) else {}
    enc = str(caps_doc.get("_encoder") or node.get("encoder_hint") or "").strip().lower()
    if bool(node.get("is_publisher")) or enc in ("libx264", "libx265", "openh264"):
        return "software_fallback"
    if "videotoolbox" in enc:
        return "videotoolbox"
    if "nvenc" in enc:
        return "cuda_nvenc"
    if bool(node.get("is_apple_coretext")):
        return "videotoolbox"
    return "cuda_nvenc"


def node_is_apple_coretext(node: dict[str, Any], rd_caps: dict[str, Any] | None = None) -> bool:
    """Return True when the node runs macOS CoreText (either declared in topology or detected via VideoToolbox)."""
    if bool(node.get("is_apple_coretext")):
        return True
    enc = str((rd_caps or {}).get("_encoder") or node.get("encoder_hint") or "").strip().lower()
    return "videotoolbox" in enc


def _rotate_by_rank_groups(nodes: list[dict[str, Any]], seed_label: str) -> list[dict[str, Any]]:
    if len(nodes) <= 1:
        return list(nodes)
    rank_groups: dict[int, list[dict[str, Any]]] = {}
    for nd in nodes:
        if "_explicit_rank" in nd:
            rk = int(nd["_explicit_rank"]) if nd["_explicit_rank"] is not None else 1
        else:
            rk = int(nd.get("_rank", 1) if nd.get("_rank") is not None else 1)
        rank_groups.setdefault(rk, []).append(nd)
    stable_seed = int.from_bytes(hashlib.sha256(seed_label.encode("utf-8")).digest()[:4], "little")
    out: list[dict[str, Any]] = []
    for rk in sorted(rank_groups):
        grp = rank_groups[rk]
        rot = stable_seed % len(grp)
        out.extend(grp[rot:] + grp[:rot])
    return out


def _compute_effective_render_slots(
    node: dict[str, Any],
    rd_caps: dict[str, Any] | None,
    *,
    is_long_episode: bool = False,
    for_shot: bool = False,
    tts_load: dict[str, Any] | None = None,
) -> int:
    tier = classify_render_hardware_tier(node, rd_caps)
    cfg_slots = max(1, int(node.get("max_slots") or 1))
    raw_daemon_max = (rd_caps or {}).get("_max_jobs") if isinstance(rd_caps, dict) else None
    if is_long_episode and not for_shot and (tier == "videotoolbox" or node_is_apple_coretext(node, rd_caps)):
        raw_vt_long = _v4_cfg_get('render_vt_long_slots', "1").strip()
        vt_long_cap = max(1, min(3, int(raw_vt_long))) if raw_vt_long.isdigit() else 1
        daemon_cap = min(int(raw_daemon_max), 4) if raw_daemon_max is not None else 3
        return max(1, min(vt_long_cap, cfg_slots, daemon_cap))
    if tier == "videotoolbox":
        daemon_cap = min(int(raw_daemon_max), 4) if raw_daemon_max is not None else 3
        return max(1, min(cfg_slots, daemon_cap))
    if tier == "software_fallback":
        daemon_cap = min(int(raw_daemon_max), 2) if raw_daemon_max is not None else (3 if for_shot else 2)
        return max(1, min(cfg_slots, daemon_cap))
    # CUDA NVENC tier: allow configurable co-hosted NVENC slots on high-core nodes
    # alongside single-worker Breeze TTS 2 while keeping smaller nodes capped at 1 slot.
    if bool((tts_load or {}).get("nvenc_cohost_single_slot")):
        cpu_cores = int((rd_caps or {}).get("_cpu_cores") or node.get("cpu_cores") or 0)
        if cpu_cores >= 24:
            raw_cohost_max = str(_v4_cfg_get("render_nvenc_cohost_max_slots", "3") or "3").strip()
            cohost_cap = max(1, min(4, int(raw_cohost_max))) if raw_cohost_max.isdigit() else 3
            daemon_cap = min(int(raw_daemon_max), 4) if raw_daemon_max is not None else cohost_cap
            return max(1, min(cohost_cap, cfg_slots, daemon_cap))
        if cpu_cores >= 16:
            raw_cohost_max = str(_v4_cfg_get("render_nvenc_cohost_max_slots", "2") or "2").strip()
            cohost_cap = max(1, min(3, int(raw_cohost_max))) if raw_cohost_max.isdigit() else 2
            daemon_cap = min(int(raw_daemon_max), 3) if raw_daemon_max is not None else cohost_cap
            return max(1, min(cohost_cap, cfg_slots, daemon_cap))
        return 1
    default_cuda_cap = 3 if for_shot else 2
    daemon_cap = min(int(raw_daemon_max), 4) if raw_daemon_max is not None else default_cuda_cap
    return max(1, min(cfg_slots, daemon_cap))


def select_ordered_render_candidates(
    nodes: list[dict[str, Any]],
    seed_label: str,
    *,
    require_coretext: bool = False,
    is_long_episode: bool = False,
    coretext_lane_active: bool = False,
    exclude_node_ids: set[str] | None = None,
    capability_filter: Callable[[str, dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Build dynamic voice-load-aware candidate lists across online cluster render nodes.

    Affinity Priority Order:
      1. `Bucket 0` — TTS-Unsaturated CUDA NVENC nodes (`streams_busy < streams_max` and not `thermal_throttled`),
         with completely voice-idle (`0` busy streams) ranked ahead of partially busy (`1/2` busy) CUDA nodes.
      2. `Bucket 1` — Apple Silicon `VideoToolbox` nodes (`h264_videotoolbox` / `hevc_videotoolbox`).
         Automatically promoted to #1 primary whenever all online CUDA NVENC nodes have saturated dual-stream TTS!
      3. `Bucket 2` — TTS-Saturated CUDA NVENC nodes (`streams_busy >= streams_max` or `thermal_throttled`),
         held out of primary passes while online `VideoToolbox` capacity is available so transient worker bursts
         do not contend with dual-stream GPU voice synthesis, then unlocked automatically for NVENC backfill
         if all `VideoToolbox` slots remain full or offline.
      4. `Bucket 3` — Software `libx264` / dedicated publisher spillover nodes (strictly last resort).
    """
    excl = exclude_node_ids or set()
    # L2 Inference & Media Gateway fast path: ask OPL Fleet Gateway (`POST /v1/route`) instead of
    # reading fleet.yaml or probing remote TTS load directly in the client.
    try:
        import opl_tts_client as _otc
        _gw_url = _otc.resolve_fleet_gateway_url()
        if _gw_url and _otc.probe_gateway_reachable(_gw_url):
            import urllib.request as _ureq
            _cap = "render.coretext" if require_coretext else "render.video"
            _rbody = json.dumps({"capability": _cap, "require_coretext": bool(require_coretext), "seed": str(seed_label or "")}).encode("utf-8")
            _rreq = _ureq.Request(f"{_gw_url}/v1/route", data=_rbody, headers={"Content-Type": "application/json"}, method="POST")
            with _ureq.urlopen(_rreq, timeout=2.0) as _rresp:
                _rdoc = json.loads(_rresp.read().decode("utf-8"))
            _gw_eps = _rdoc.get("endpoints") if isinstance(_rdoc, dict) else None
            if isinstance(_gw_eps, list) and _gw_eps:
                _by_nid = {str(n["node_id"]): n for n in nodes if n.get("node_id")}
                _by_lid = {str(n.get("logical_node_id") or n["node_id"]): n for n in nodes if n.get("node_id")}
                _ordered_gw: list[dict[str, Any]] = []
                _probed_gw: dict[str, tuple[str, dict[str, Any]]] = {}
                _skipped_gw: set[str] = set()
                for _item in _gw_eps:
                    _g_nid = str(_item.get("logical_node_id") or _item.get("node_id") or "").strip()
                    if not _g_nid or _g_nid in excl:
                        continue
                    _cand_n = _by_lid.get(_g_nid) or _by_nid.get(str(_item.get("node_id") or ""))
                    if _cand_n is None:
                        continue
                    _ep = str(_item.get("endpoint") or "").rstrip("/")
                    _rd_caps = {"ok": True, "encoder": _item.get("encoder"), "max_jobs": _item.get("slots_total"), "active_jobs": _item.get("slots_busy"), "coretext": bool(_item.get("coretext"))}
                    if capability_filter is not None and not capability_filter(str(_cand_n["node_id"]), _rd_caps):
                        _skipped_gw.add(str(_cand_n["node_id"]))
                        continue
                    _probed_gw[str(_cand_n["node_id"])] = (_ep, _rd_caps)
                    _ordered_gw.append(_cand_n)
                if _ordered_gw:
                    return {
                        "primary_ordered": list(_ordered_gw),
                        "backfill_ordered": list(_ordered_gw),
                        "full_ordered": list(_ordered_gw),
                        "bucket_idle_cuda": [n for n in _ordered_gw if "nvenc" in str(_probed_gw[n["node_id"]][1].get("encoder") or "")],
                        "bucket_videotoolbox": [n for n in _ordered_gw if "videotoolbox" in str(_probed_gw[n["node_id"]][1].get("encoder") or "")],
                        "bucket_saturated_cuda": [],
                        "bucket_software": [],
                        "offline_nodes": [],
                        "probed_map": _probed_gw,
                        "tts_load_by_node": {},
                        "capability_skipped_nodes": _skipped_gw,
                    }
    except Exception:
        pass
    cuda_zero_busy: list[dict[str, Any]] = []
    cuda_partial_busy: list[dict[str, Any]] = []
    videotoolbox_nodes: list[dict[str, Any]] = []
    cuda_saturated: list[dict[str, Any]] = []
    software_nodes: list[dict[str, Any]] = []
    offline_nodes: list[dict[str, Any]] = []
    probed_map: dict[str, tuple[str, dict[str, Any]]] = {}
    tts_load_by_node: dict[str, dict[str, Any]] = {}
    capability_skipped: set[str] = set()

    for node in nodes:
        nid = str(node["node_id"])
        if nid in excl:
            continue
        if require_coretext and not node.get("is_apple_coretext"):
            enc_static = str(node.get("encoder_hint") or "").strip().lower()
            os_static = str(node.get("os_family") or "").strip().lower()
            if "nvenc" in enc_static or "linux" in os_static:
                continue

        ok_h, rd_url, rd_caps = _probe_node_renderd(node)
        if not ok_h:
            if not require_coretext or bool(node.get("is_apple_coretext")):
                offline_nodes.append(node)
            continue

        if require_coretext and not node_is_apple_coretext(node, rd_caps):
            continue

        if capability_filter is not None and not capability_filter(nid, rd_caps):
            capability_skipped.add(nid)
            continue

        probed_map[nid] = (rd_url, rd_caps)
        tier = classify_render_hardware_tier(node, rd_caps)
        if tier == "cuda_nvenc":
            tts_snap = _probe_node_tts_load(node)
            tts_load_by_node[nid] = tts_snap
            if bool(tts_snap.get("saturated")):
                cuda_saturated.append(node)
            elif int(tts_snap.get("streams_busy") or 0) == 0:
                cuda_zero_busy.append(node)
            else:
                cuda_partial_busy.append(node)
        elif tier == "videotoolbox":
            videotoolbox_nodes.append(node)
        else:
            software_nodes.append(node)

    bucket_idle_cuda = (
        _rotate_by_rank_groups(cuda_zero_busy, seed_label)
        + _rotate_by_rank_groups(cuda_partial_busy, f"{seed_label}:partial")
    )
    bucket_vt = _rotate_by_rank_groups(videotoolbox_nodes, seed_label)
    bucket_sat_cuda = _rotate_by_rank_groups(cuda_saturated, seed_label)
    bucket_sw = _rotate_by_rank_groups(software_nodes, seed_label)

    if bucket_idle_cuda:
        if cuda_zero_busy and (is_long_episode or (coretext_lane_active and not require_coretext)):
            primary_ordered = list(bucket_idle_cuda)
        else:
            # Spread across 1w NVENC co-host nodes AND VideoToolbox in Pass 1 for max aggregate throughput
            primary_ordered = [*bucket_idle_cuda, *bucket_vt]
        backfill_ordered = [*bucket_idle_cuda, *bucket_vt, *bucket_sat_cuda]
        full_ordered = [*bucket_idle_cuda, *bucket_vt, *bucket_sat_cuda, *bucket_sw, *offline_nodes]
    elif bucket_sat_cuda:
        if bucket_vt:
            primary_ordered = list(bucket_vt)
            backfill_ordered = [*bucket_vt, *bucket_sat_cuda]
        else:
            primary_ordered = list(bucket_sat_cuda)
            backfill_ordered = list(bucket_sat_cuda)
        full_ordered = [*bucket_vt, *bucket_sat_cuda, *bucket_sw, *offline_nodes]
    elif bucket_vt:
        primary_ordered = list(bucket_vt)
        backfill_ordered = list(bucket_vt)
        full_ordered = [*bucket_vt, *bucket_sw, *offline_nodes]
    elif bucket_sw:
        primary_ordered = list(bucket_sw)
        backfill_ordered = list(bucket_sw)
        full_ordered = [*bucket_sw, *offline_nodes]
    else:
        primary_ordered = list(offline_nodes)
        backfill_ordered = list(offline_nodes)
        full_ordered = list(offline_nodes)

    return {
        "primary_ordered": primary_ordered,
        "backfill_ordered": backfill_ordered,
        "full_ordered": full_ordered,
        "bucket_idle_cuda": bucket_idle_cuda,
        "bucket_videotoolbox": bucket_vt,
        "bucket_saturated_cuda": bucket_sat_cuda,
        "bucket_software": bucket_sw,
        "offline_nodes": offline_nodes,
        "probed_map": probed_map,
        "tts_load_by_node": tts_load_by_node,
        "capability_skipped_nodes": capability_skipped,
    }


def get_cached_node_engines(node_id: str, rd_caps: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Return cached `/healthz` `engines` capability dict for `node_id`."""
    if isinstance(rd_caps, dict):
        inline_eng = rd_caps.get("_engines") or rd_caps.get("engines")
        if isinstance(inline_eng, dict):
            return {str(k): dict(v) for k, v in inline_eng.items() if isinstance(v, dict)}
    with _RENDERD_HEALTH_LOCK:
        return dict(_RENDERD_ENGINES_CACHE.get(node_id) or {})


def probe_cluster_engines_union() -> dict[str, dict[str, Any]]:
    """Aggregate `/healthz` `engines` availability across all online cluster nodes."""
    union: dict[str, dict[str, Any]] = {}
    for node in CLUSTER_NODES:
        nid = node["node_id"]
        ok_h, _rd_url, rd_caps = _probe_node_renderd(node)
        if not ok_h:
            continue
        eng_map = get_cached_node_engines(nid, rd_caps)
        for eid, info in eng_map.items():
            if not isinstance(info, dict):
                continue
            prev = union.get(eid)
            is_avail = bool(info.get("available") is True)
            if prev is None:
                entry = dict(info)
                entry["available"] = is_avail
                entry["nodes"] = [nid] if is_avail else []
                union[eid] = entry
            else:
                if is_avail:
                    prev["available"] = True
                    nodes_list = prev.setdefault("nodes", [])
                    if nid not in nodes_list:
                        nodes_list.append(nid)
    return union


def read_fleet_workload_alignment_snapshot(max_age_sec: float = 180.0) -> dict[str, dict[str, Any]]:
    """Read OPL Fleet's atomic `workload_alignment_snapshot.json` with a 5s TTL cache (Fail-Open)."""
    global _FLEET_ALIGN_CACHE
    now_mono = time.monotonic()
    with _FLEET_ALIGN_LOCK:
        if (now_mono - _FLEET_ALIGN_CACHE[0]) < 5.0:
            return dict(_FLEET_ALIGN_CACHE[1])
    state_root_raw = _v4_cfg_get('fleet_state_root', "").strip()
    if state_root_raw:
        cands = [Path(state_root_raw).expanduser() / "controller/workload_alignment_snapshot.json"]
    else:
        cands = [
            Path.home() / ".local/state/opl-flow/fleet/controller/workload_alignment_snapshot.json",
            Path.home() / ".local/state/opl-fleet/controller/workload_alignment_snapshot.json",
        ]
    snap_path = next((p for p in cands if p.is_file()), cands[0])
    result: dict[str, dict[str, Any]] = {}
    if snap_path.is_file():
        try:
            age_sec = max(0.0, time.time() - snap_path.stat().st_mtime)
            if max_age_sec <= 0 or age_sec <= max_age_sec:
                doc = json.loads(snap_path.read_text(encoding="utf-8"))
                nodes_map = doc.get("nodes") if isinstance(doc, dict) else {}
                if isinstance(nodes_map, dict):
                    for fid, entry in nodes_map.items():
                        if not isinstance(entry, dict):
                            continue
                        norm_e = dict(entry)
                        fid_k = str(fid).strip().lower()
                        aid_k = str(entry.get("autocast_node_id") or fid).strip().lower()
                        if fid_k:
                            result[fid_k] = norm_e
                        if aid_k:
                            result[aid_k] = norm_e
        except (OSError, ValueError):
            result = {}
    with _FLEET_ALIGN_LOCK:
        _FLEET_ALIGN_CACHE = (now_mono, result)
    return dict(result)


def _maybe_trigger_fleet_node_sync(fleet_node_id: str) -> None:
    if _v4_cfg_get('fleet_auto_sync_on_drift', "1").strip() == "0":
        return
    opl_fleet = shutil.which("opl-fleet")
    if not opl_fleet:
        return
    now_mono = time.monotonic()
    with _FLEET_ALIGN_LOCK:
        if (now_mono - _FLEET_SYNC_LAST_TS.get(fleet_node_id, 0.0)) < 180.0:
            return
        _FLEET_SYNC_LAST_TS[fleet_node_id] = now_mono

    def _run_sync() -> None:
        try:
            subprocess.run(
                [opl_fleet, "workload", "sync", "renderd", "--node", fleet_node_id],
                capture_output=True,
                timeout=300,
                check=False,
            )
        except Exception:
            pass

    threading.Thread(target=_run_sync, daemon=True, name=f"fleet-sync-{fleet_node_id[:16]}").start()


def _drift_is_unrelated_optional_engine(drift_reasons: Any, requested_engine_id: str | None) -> bool:
    """Return True iff every drift reason is `missing_npm_capability:<other_engine>:*` for a different engine."""
    req_eng = str(requested_engine_id or "").strip().lower()
    if not req_eng or not isinstance(drift_reasons, list) or not drift_reasons:
        return False
    for raw_r in drift_reasons:
        r = str(raw_r or "").strip().lower()
        if not r.startswith("missing_npm_capability:"):
            return False
        parts = r.split(":")
        if len(parts) < 2 or not parts[1] or parts[1] == req_eng:
            return False
    return True


def is_node_fleet_aligned(
    node_id: str,
    rd_caps: dict[str, Any] | None = None,
    *,
    requested_engine_id: str | None = None,
    trigger_sync: bool = True,
) -> tuple[bool, str]:
    """Return `(eligible, reason)` from OPL Fleet's alignment snapshot; Fail-Open when absent/stale."""
    del rd_caps  # reserved for future inline cross-check
    snap = read_fleet_workload_alignment_snapshot()
    entry = snap.get(str(node_id or "").strip().lower())
    if not entry:
        return True, "aligned_untracked"
    status = str(entry.get("alignment_status") or "").strip().lower()
    if entry.get("dispatch_eligible") is False or status in ("drifting", "syncing"):
        if status == "drifting" and _drift_is_unrelated_optional_engine(entry.get("drift_reasons"), requested_engine_id):
            return True, "aligned_for_engine"
        if status == "drifting" and trigger_sync:
            fid = str(entry.get("fleet_node_id") or node_id).strip()
            if fid:
                _maybe_trigger_fleet_node_sync(fid)
        return False, f"fleet_{status or 'drifting'}"
    return True, "aligned"


def node_supports_engine_request(
    node_id: str,
    rd_caps: dict[str, Any],
    *,
    engine_id: str | None = None,
    alpha: bool = False,
    time_offset_sec: float | None = None,
    enforce_fleet_alignment: bool = True,
) -> bool:
    """Verify whether an online `opl-renderd` node satisfies Fleet alignment, engine, alpha, and time-slicing capabilities."""
    eff_engine = str(engine_id or "papercut_theatre").strip() or "papercut_theatre"
    if enforce_fleet_alignment:
        aligned_ok, _reason = is_node_fleet_aligned(
            node_id, rd_caps, requested_engine_id=eff_engine, trigger_sync=True
        )
        if not aligned_ok:
            return False
    engines_map = get_cached_node_engines(node_id, rd_caps)

    if alpha and rd_caps.get("alpha_mov_output") is not True:
        return False
    if time_offset_sec is not None and abs(float(time_offset_sec)) > 1e-6:
        if rd_caps.get("time_offset_slicing") is not True:
            return False

    if eff_engine == "papercut_theatre":
        if not engines_map:
            return True
        info = engines_map.get("papercut_theatre")
        return bool(isinstance(info, dict) and info.get("available") is True)

    info = engines_map.get(eff_engine)
    return bool(isinstance(info, dict) and info.get("available") is True)


def _try_acquire_node_slot(node_id: str, max_slots: int, wait_sec: float = 0.0):
    LAN_HOST_SLOT_DIR.mkdir(parents=True, exist_ok=True)
    safe_h = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in node_id)
    deadline = time.monotonic() + max(0.0, wait_sec)
    while True:
        for idx in range(max_slots):
            fh = (LAN_HOST_SLOT_DIR / f"{safe_h}_slot_{idx}.lock").open("a+", encoding="utf-8")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fh.seek(0)
                fh.truncate()
                fh.write(f"{os.getpid()}\n")
                fh.flush()
                return fh
            except BlockingIOError:
                fh.close()
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.30)


def _query_renderd_cas_missing(base_url: str, hashes: list[str]) -> tuple[list[str], list[str]] | None:
    if not hashes:
        return [], []
    body = json.dumps({"hashes": hashes}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/cas/missing",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
    )
    tok = _v4_cfg_get('renderd_token', "").strip()
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            if resp.status != 200:
                return None
            doc = json.loads(resp.read().decode("utf-8"))
            return list(doc.get("missing") or []), list(doc.get("present") or [])
    except Exception:
        return None


def _probe_episode_duration_sec(pdir: Path, audio_wav: Path) -> float:
    score_p = pdir / "score.json"
    if score_p.is_file():
        try:
            dur = float((json.loads(score_p.read_text(encoding="utf-8"))).get("duration") or 0.0)
            if dur > 0.0:
                return dur
        except Exception:
            pass
    try:
        cp = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(audio_wav)],
            capture_output=True, text=True, timeout=8, check=False,
        )
        if cp.returncode == 0 and cp.stdout.strip():
            return max(0.0, float(cp.stdout.strip()))
    except Exception:
        pass
    return 0.0


def _maybe_trigger_gpu_wol(reason: str) -> None:
    global _LAST_GPU_WOL_TS
    now = time.monotonic()
    with _GPU_WOL_LOCK:
        if (now - _LAST_GPU_WOL_TS) < 120.0:
            return
        _LAST_GPU_WOL_TS = now
    opl_fleet = shutil.which("opl-fleet")
    if not opl_fleet:
        return

    def _poke() -> None:
        try:
            subprocess.run([opl_fleet, "workload", "health", "--push-hub"], capture_output=True, timeout=15, check=False)
        except Exception:
            pass

    threading.Thread(target=_poke, daemon=True, name=f"wol-{reason[:16]}").start()


def _pack_render_bundle(
    pdir: Path,
    audio_src: Path,
    audio_arcname: str,
    local_tar_base: Path,
    *,
    include_assets: bool,
    cas_blobs: list[tuple[str, Path]],
    use_zstd: bool,
    cas_excluded_rels: set[str] | None = None,
) -> tuple[Path, str]:
    zstd_bin = shutil.which("zstd") or ""
    actual_zstd = bool(use_zstd and zstd_bin and Path(zstd_bin).is_file())
    raw_tar = local_tar_base.with_suffix(".tar")
    out_path = local_tar_base.with_suffix(".tar.zst" if actual_zstd else ".tar.gz")
    excl = cas_excluded_rels or set()

    def _flt(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        norm = ti.name.lstrip("./")
        parts = Path(norm).parts
        if any(p in _BUNDLE_EXCLUDED_DIRS for p in parts):
            return None
        if norm.lower().endswith(_BUNDLE_EXCLUDED_SUFFIXES):
            return None
        if norm in excl:
            return None
        return ti

    meta_files = [
        "index.html",
        "score.json",
        "brand.json",
        "project.json",
        "captions.json",
        "asset_manifest.json",
        "dist",
        "scenes",
        "preproduction/scenes",
        "preproduction/storyboard.json",
    ]
    if include_assets:
        meta_files.append("assets")

    if actual_zstd:
        with tarfile.open(raw_tar, "w", dereference=True) as tf:
            for rel in meta_files:
                fp = pdir / rel
                if fp.exists():
                    tf.add(fp, arcname=rel, filter=_flt)
            tf.add(audio_src, arcname=audio_arcname)
            for sha, bp in cas_blobs:
                tf.add(bp, arcname=f"cas_blobs/{sha}")
        cp = subprocess.run([zstd_bin, "-1", "-q", "-f", str(raw_tar), "-o", str(out_path)], capture_output=True, timeout=60, check=False)
        raw_tar.unlink(missing_ok=True)
        if cp.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            return out_path, "zstd"
        out_path.unlink(missing_ok=True)
        out_path = local_tar_base.with_suffix(".tar.gz")

    with tarfile.open(out_path, "w:gz", compresslevel=1, dereference=True) as tf:
        for rel in meta_files:
            fp = pdir / rel
            if fp.exists():
                tf.add(fp, arcname=rel, filter=_flt)
        tf.add(audio_src, arcname=audio_arcname)
        for sha, bp in cas_blobs:
            tf.add(bp, arcname=f"cas_blobs/{sha}")
    return out_path, "gzip"


def _post_renderd_job(
    base_url: str,
    node_id: str,
    local_tar: Path,
    out_mp4: Path,
    fps: int,
    skia_workers: int,
    ep_label: str,
    *,
    cas_links: dict[str, str] | None,
    bundle_codec: str,
    uploaded_hashes: list[str],
    out_meta: dict[str, Any] | None = None,
    width: int = 1280,
    height: int = 720,
    clean: bool = False,
    engine_id: str | None = None,
    engine_params: dict[str, Any] | None = None,
    theme_tokens: dict[str, Any] | None = None,
    alpha: bool = False,
    time_offset_sec: float | None = None,
    codec: str | None = None,
    min_output_bytes: int | None = None,
) -> tuple[bool, list[str], str]:
    boundary = f"----OplRenderd{uuid.uuid4().hex}"
    meta_doc: dict[str, Any] = {
        "fps": int(fps),
        "width": int(width),
        "height": int(height),
        "clean": bool(clean),
        "skia_workers": int(skia_workers),
        "skia_gpu": False,
        "alpha": bool(alpha),
    }
    if engine_id:
        meta_doc["engine_id"] = str(engine_id)
    if engine_params is not None:
        meta_doc["engine_params"] = engine_params
    if theme_tokens is not None:
        meta_doc["theme_tokens"] = theme_tokens
    if time_offset_sec is not None:
        meta_doc["time_offset_sec"] = float(time_offset_sec)
    if codec:
        meta_doc["codec"] = str(codec)
    if cas_links:
        meta_doc["cas_links"] = cas_links

    eff_min_bytes = (
        int(min_output_bytes)
        if min_output_bytes is not None
        else (1024 if alpha else 500_000)
    )
    meta_json = json.dumps(meta_doc).encode("utf-8")
    tar_bytes = local_tar.read_bytes()
    b_name = "bundle.tar.zst" if bundle_codec == "zstd" else "bundle.tar.gz"
    b_mime = "application/zstd" if bundle_codec == "zstd" else "application/gzip"
    body = b"".join([
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"meta\"\r\nContent-Type: application/json\r\n\r\n").encode("utf-8"),
        meta_json,
        b"\r\n",
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"bundle\"; filename=\"{b_name}\"\r\nContent-Type: {b_mime}\r\n\r\n").encode("utf-8"),
        tar_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ])
    req = urllib.request.Request(
        f"{base_url}/render",
        data=body,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
    )
    tok = _v4_cfg_get('renderd_token', "").strip()
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=RENDERD_HTTP_TIMEOUT_SEC) as resp:
            if resp.status != 200:
                return False, [], ""
            mp4_data = resp.read()
            if len(mp4_data) < eff_min_bytes:
                return False, [], ""
            out_mp4.parent.mkdir(parents=True, exist_ok=True)
            tmp_mp4 = out_mp4.with_name(f".{out_mp4.name}.rd.{os.getpid()}.{uuid.uuid4().hex[:6]}")
            with tmp_mp4.open("wb") as mfh:
                mfh.write(mp4_data)
                mfh.flush()
                os.fsync(mfh.fileno())
            os.replace(tmp_mp4, out_mp4)
            if uploaded_hashes:
                with _REMOTE_CAS_LOCK:
                    _REMOTE_CAS_KNOWN.setdefault(base_url, set()).update(uploaded_hashes)
            rec_hdr = resp.headers.get("x-opl-render-receipt") or ""
            if rec_hdr:
                try:
                    rd = json.loads(rec_hdr)
                    if out_meta is not None and isinstance(rd, dict):
                        out_meta["receipt"] = rd
                    qa = rd.get("qa_inline") or {}
                    if isinstance(qa, dict) and int(qa.get("sampled_shots") or 0) >= 1:
                        _atomic_write_json(Path(f"{out_mp4}.qa_inline.json"), qa)
                except Exception:
                    pass
            wall = time.perf_counter() - t0
            log(f"[RENDERD OK {node_id}] {ep_label} out={len(mp4_data)//1024}KiB wall={wall:.1f}s")
            return True, [], node_id
    except urllib.error.HTTPError as he:
        if out_meta is not None:
            out_meta["http_status"] = he.code
            if he.code in (408, 504):
                out_meta["timed_out"] = True
        if he.code == 409:
            try:
                err_doc = json.loads(he.read().decode("utf-8"))
                if err_doc.get("error") == "version_fenced":
                    lagging = err_doc.get("lagging") or []
                    if out_meta is not None:
                        out_meta["version_fenced"] = True
                        out_meta["lagging"] = lagging
                    with _RENDERD_HEALTH_LOCK:
                        _RENDERD_HEALTH_CACHE.pop(node_id, None)
                    log(f"[RENDERD FENCED {node_id}] {ep_label} lagging={lagging}; failing over to aligned node")
                    return False, [], ""
                missing = [str(h).lower() for h in (err_doc.get("missing") or []) if h]
                if missing:
                    with _REMOTE_CAS_LOCK:
                        known = _REMOTE_CAS_KNOWN.get(base_url)
                        if known is not None:
                            known.difference_update(missing)
                    return False, missing, ""
            except Exception:
                pass
        log(f"[RENDERD WARN {node_id}] {ep_label} HTTP {he.code}")
        return False, [], ""
    except Exception as exc:
        if out_meta is not None and (
            isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in str(exc).lower()
        ):
            out_meta["timed_out"] = True
        log(f"[RENDERD WARN {node_id}] {ep_label} {exc!r}")
        with _RENDERD_HEALTH_LOCK:
            _RENDERD_HEALTH_CACHE.pop(node_id, None)
        return False, [], ""


def update_v3_remediation_lease_node(lease_id: str | None, worker_node: str) -> None:
    """No-op default hook; callers may pass `on_lease_node_update` or patch this symbol."""
    return None


def _collect_project_cas_hashes(pdir: Path) -> tuple[dict[str, str], dict[str, Path], set[str], list[str]]:
    cas_links: dict[str, str] = {}
    hash_to_src: dict[str, Path] = {}
    if (pdir / "assets").is_dir():
        for ap in sorted((pdir / "assets").rglob("*")):
            if ap.is_file():
                rel_a = ap.relative_to(pdir).as_posix()
                ah = _memo_sha256_file(ap)
                cas_links[rel_a] = ah
                hash_to_src.setdefault(ah, ap)
    cas_bundle_rels: set[str] = set()
    for rel_b in ("dist/film.js", "dist/kit.js"):
        bp = pdir / rel_b
        if bp.is_file() and bp.stat().st_size >= 64 * 1024:
            bh = _memo_sha256_file(bp)
            cas_links[rel_b] = bh
            hash_to_src.setdefault(bh, bp)
            cas_bundle_rels.add(rel_b)
    return cas_links, hash_to_src, cas_bundle_rels, sorted(hash_to_src.keys())


def render_shot_on_cluster(
    pdir: Path,
    audio_wav: Path,
    out_media: Path,
    fps: int,
    series_id: str,
    shot_label: str,
    *,
    engine_id: str = "papercut_theatre",
    engine_params: dict[str, Any] | None = None,
    theme_tokens: dict[str, Any] | None = None,
    width: int = 1280,
    height: int = 720,
    clean: bool = False,
    alpha: bool = False,
    time_offset_sec: float | None = None,
    codec: str | None = None,
    lease_id: str | None = None,
    require_coretext: bool = False,
    fallback_renderd_url: str | None = None,
    on_lease_node_update: Callable[[str | None, str], None] | None = None,
) -> dict[str, Any]:
    """Dispatch a single multi-engine shot or Alpha overlay across capability-qualified `opl-renderd` nodes.

    Applies dynamic voice-load-aware affinity (`VideoToolbox` ahead of TTS-saturated CUDA `NVENC`,
    and TTS-idle CUDA `NVENC` ahead of `VideoToolbox`). Nodes lacking `engines[engine_id].available`
    (or `alpha_mov_output` / `time_offset_slicing`) are filtered out cleanly without tripping `timed_out_nodes`.
    """
    import v3_batch_lease_gate as _v3_gate

    _v3_gate.enforce_v3_lease_for_batch(
        scope="cluster_render",
        episode_count=1,
        episode_tag=f"{series_id}:{shot_label}",
        lease_id=lease_id,
        allow_campaign_driver=False,
    )
    lease_cb = on_lease_node_update or update_v3_remediation_lease_node
    eff_engine = str(engine_id or "papercut_theatre").strip() or "papercut_theatre"
    min_bytes = 1024 if alpha else 4096

    base_candidates = list(CLUSTER_NODES)
    if (not base_candidates or (require_coretext and not any(n.get("is_apple_coretext") for n in base_candidates))) and fallback_renderd_url:
        hp = fallback_renderd_url.replace("http://", "").replace("https://", "").rstrip("/")
        if not any(hp in (n.get("endpoints") or []) for n in base_candidates):
            base_candidates = [*base_candidates, {
                "node_id": "local-fallback",
                "max_slots": 2,
                "endpoints": [hp],
                "is_apple_coretext": True,
                "_rank": 2,
            }]

    uid = f"{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:8]}"
    local_tar_base = Path(f"/tmp/opl_rd_shot_{uid}")
    need_papercut_cas = eff_engine == "papercut_theatre"
    if need_papercut_cas:
        cas_links, hash_to_src, cas_bundle_rels, all_hashes = _collect_project_cas_hashes(pdir)
    else:
        cas_links, hash_to_src, cas_bundle_rels, all_hashes = {}, {}, set(), []

    timed_out_nodes: set[str] = set()
    fenced_nodes: set[str] = set()
    capability_skipped_nodes: set[str] = set()
    allow_overflow = False

    def _shot_cap_ok(nid: str, rd_caps: dict[str, Any]) -> bool:
        return node_supports_engine_request(
            nid,
            rd_caps,
            engine_id=eff_engine,
            alpha=alpha,
            time_offset_sec=time_offset_sec,
        )

    for wait_s in (0.4, 3.0, 12.0, 30.0):
        plan = select_ordered_render_candidates(
            base_candidates,
            shot_label,
            require_coretext=require_coretext,
            exclude_node_ids=(timed_out_nodes | fenced_nodes),
            capability_filter=_shot_cap_ok,
        )
        capability_skipped_nodes.update(plan["capability_skipped_nodes"])
        probed_map: dict[str, tuple[str, dict[str, Any]]] = plan["probed_map"]
        tts_load_by_node: dict[str, dict[str, Any]] = plan.get("tts_load_by_node") or {}
        if wait_s >= 30.0:
            cur_ordered = plan["full_ordered"]
        elif wait_s >= 12.0 or allow_overflow:
            cur_ordered = plan["backfill_ordered"]
        else:
            cur_ordered = plan["primary_ordered"]

        any_busy_only = False
        capable_online = 0
        per_node_wait = min(wait_s, max(0.2, wait_s / max(1, len(cur_ordered))))
        for node in cur_ordered:
            nid = node["node_id"]
            if nid in timed_out_nodes or nid in fenced_nodes:
                continue
            probed_hit = probed_map.get(nid)
            if probed_hit is not None:
                rd_url, rd_caps = probed_hit
            else:
                ok_h, rd_url, rd_caps = _probe_node_renderd(node)
                if not ok_h:
                    continue
                if require_coretext and not node_is_apple_coretext(node, rd_caps):
                    continue
                if not _shot_cap_ok(nid, rd_caps):
                    capability_skipped_nodes.add(nid)
                    continue

            capable_online += 1
            eff_slots = _compute_effective_render_slots(
                node, rd_caps, for_shot=True, tts_load=tts_load_by_node.get(nid)
            )
            slot_fh = _try_acquire_node_slot(nid, max(1, eff_slots), wait_sec=per_node_wait)
            if slot_fh is None:
                any_busy_only = True
                continue
            local_tar: Path | None = None
            try:
                use_cas = bool(rd_caps.get("cas")) and bool(cas_links)
                use_zstd = bool(rd_caps.get("zstd"))
                missing_hashes: list[str] = []
                if use_cas:
                    with _REMOTE_CAS_LOCK:
                        known = set(_REMOTE_CAS_KNOWN.get(rd_url) or ())
                    unknown = [h for h in all_hashes if h not in known]
                    if unknown:
                        q_res = _query_renderd_cas_missing(rd_url, unknown)
                        if q_res is not None:
                            missing_hashes, q_pres = q_res
                            if q_pres:
                                with _REMOTE_CAS_LOCK:
                                    _REMOTE_CAS_KNOWN.setdefault(rd_url, set()).update(q_pres)
                        else:
                            missing_hashes = unknown

                for att in range(2):
                    blobs = [(h, hash_to_src[h]) for h in missing_hashes if h in hash_to_src] if use_cas else []
                    if local_tar is not None:
                        local_tar.unlink(missing_ok=True)
                    local_tar, b_codec = _pack_render_bundle(
                        pdir,
                        audio_wav,
                        "audio.wav",
                        local_tar_base,
                        include_assets=(need_papercut_cas and not use_cas),
                        cas_blobs=blobs,
                        use_zstd=use_zstd,
                        cas_excluded_rels=cas_bundle_rels if use_cas else None,
                    )
                    out_media.unlink(missing_ok=True)
                    lease_cb(lease_id, nid)
                    req_meta: dict[str, Any] = {}
                    ok_r, retry_miss, used_nid = _post_renderd_job(
                        rd_url,
                        nid,
                        local_tar,
                        out_media,
                        fps,
                        min(4, max(2, eff_slots * 2)),
                        shot_label,
                        cas_links=cas_links if use_cas else None,
                        bundle_codec=b_codec,
                        uploaded_hashes=[h for h, _ in blobs],
                        out_meta=req_meta,
                        width=width,
                        height=height,
                        clean=clean,
                        engine_id=eff_engine,
                        engine_params=engine_params,
                        theme_tokens=theme_tokens,
                        alpha=alpha,
                        time_offset_sec=time_offset_sec,
                        codec=codec,
                        min_output_bytes=min_bytes,
                    )
                    if ok_r and out_media.is_file() and out_media.stat().st_size > min_bytes:
                        rcp = dict(req_meta.get("receipt") or {})
                        rcp.setdefault("node_id", used_nid)
                        rcp.setdefault("engine_id", eff_engine)
                        rcp.setdefault("output", str(out_media))
                        rcp["node_id"] = used_nid
                        rcp["capability_skipped_nodes"] = sorted(capability_skipped_nodes)
                        rcp["timed_out_nodes"] = sorted(timed_out_nodes)
                        return rcp
                    if req_meta.get("version_fenced"):
                        fenced_nodes.add(nid)
                        capable_online = max(0, capable_online - 1)
                        break
                    if req_meta.get("timed_out"):
                        timed_out_nodes.add(nid)
                        capable_online = max(0, capable_online - 1)
                        log(
                            f"[RENDERD CIRCUIT-BREAK {nid}] {shot_label} "
                            f"timed out (http={req_meta.get('http_status')}); skipping further retries on this node"
                        )
                        break
                    if retry_miss and att == 0 and use_cas:
                        missing_hashes = sorted(set(missing_hashes) | set(retry_miss))
                        continue
                    time.sleep(0.5)
                    break
            finally:
                if local_tar is not None:
                    local_tar.unlink(missing_ok=True)
                slot_fh.close()
        if not any_busy_only and capable_online == 0:
            if len(cur_ordered) < len(plan["full_ordered"]):
                allow_overflow = True
                continue
            break

    raise RuntimeError(
        f"Cluster shot render failed for {shot_label} (engine={eff_engine}, alpha={alpha}, "
        f"capability_skipped={sorted(capability_skipped_nodes)}, timed_out={sorted(timed_out_nodes)}, "
        f"fenced={sorted(fenced_nodes)})"
    )


def render_episode_on_cluster(
    pdir: Path,
    audio_wav: Path,
    out_mp4: Path,
    fps: int,
    series_id: str,
    ep_label: str,
    *,
    lease_id: str | None = None,
    require_coretext: bool = False,
    python_bin: str | Path | None = None,
    fallback_env: dict[str, str] | None = None,
    on_lease_node_update: Callable[[str | None, str], None] | None = None,
) -> str:
    """Render MP4 via online `opl-renderd` cluster with dynamic voice-load-aware affinity and 504 circuit breaking."""
    import v3_batch_lease_gate as _v3_gate

    _v3_gate.enforce_v3_lease_for_batch(
        scope="cluster_render",
        episode_count=1,
        episode_tag=f"{series_id}:{ep_label}",
        lease_id=lease_id,
        allow_campaign_driver=False,
    )
    lease_cb = on_lease_node_update or update_v3_remediation_lease_node
    base_nodes = list(CLUSTER_NODES)

    uid = f"{os.getpid()}_{uuid.uuid4().hex[:8]}"
    local_m4a = Path(f"/tmp/opl_rd_aud_{uid}.m4a")
    local_tar_base = Path(f"/tmp/opl_rd_pack_{uid}")
    audio_src = audio_wav
    audio_arcname = "audio.wav"
    base_env = dict(fallback_env) if fallback_env is not None else _render_env()

    try:
        for aac_enc in ("aac_at", "aac"):
            cp = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(audio_wav), "-vn", "-c:a", aac_enc, "-b:a", "192k", str(local_m4a)],
                capture_output=True,
                timeout=45,
                env=base_env,
                check=False,
            )
            if cp.returncode == 0 and local_m4a.is_file() and local_m4a.stat().st_size > 16_384:
                audio_src = local_m4a
                audio_arcname = "audio.m4a"
                break

        cas_links, hash_to_src, cas_bundle_rels, all_hashes = _collect_project_cas_hashes(pdir)

        long_ep_threshold = float(_v4_cfg_get('render_long_episode_sec', "180") or 180.0)
        ep_dur_sec = _probe_episode_duration_sec(pdir, audio_wav)
        is_long_episode = ep_dur_sec >= long_ep_threshold and not require_coretext

        timed_out_nodes: set[str] = set()
        fenced_nodes: set[str] = set()
        local_renderd_tripped = False
        allow_backfill_overflow = False
        allow_full_overflow = False

        if is_long_episode:
            non_apple = [n for n in base_nodes if not n.get("is_apple_coretext") and not n.get("is_publisher")]
            if non_apple and not any(_probe_node_renderd(gn)[0] for gn in non_apple):
                _maybe_trigger_gpu_wol(f"long_{ep_label}")

        for wait_s in (0.6, 4.0, 14.0, 35.0, 75.0, 120.0, 120.0):
            plan = select_ordered_render_candidates(
                base_nodes,
                ep_label,
                require_coretext=require_coretext,
                is_long_episode=is_long_episode,
                coretext_lane_active=_CORETEXT_LANE_ACTIVE.is_set(),
                exclude_node_ids=(timed_out_nodes | fenced_nodes),
                capability_filter=lambda nid, caps: is_node_fleet_aligned(
                    nid, caps, requested_engine_id="papercut_theatre", trigger_sync=True
                )[0],
            )
            probed_map: dict[str, tuple[str, dict[str, Any]]] = plan["probed_map"]
            tts_load_by_node: dict[str, dict[str, Any]] = plan.get("tts_load_by_node") or {}
            if wait_s >= 35.0 or allow_full_overflow:
                cur_ordered = plan["full_ordered"]
            elif wait_s >= 14.0 or allow_backfill_overflow:
                cur_ordered = plan["backfill_ordered"]
            else:
                cur_ordered = plan["primary_ordered"]

            any_busy_only = False
            online_non_tripped = 0
            per_node_wait = min(wait_s, max(0.25, wait_s / max(1, len(cur_ordered))))
            for node in cur_ordered:
                nid = node["node_id"]
                if nid in timed_out_nodes or nid in fenced_nodes:
                    continue
                probed_hit = probed_map.get(nid)
                if probed_hit is not None:
                    rd_url, rd_caps = probed_hit
                else:
                    ok_h, rd_url, rd_caps = _probe_node_renderd(node)
                    if not ok_h:
                        continue
                    if require_coretext and not node_is_apple_coretext(node, rd_caps):
                        continue
                    aligned_ok, _align_reason = is_node_fleet_aligned(
                        nid, rd_caps, requested_engine_id="papercut_theatre", trigger_sync=True
                    )
                    if not aligned_ok:
                        continue

                online_non_tripped += 1
                eff_slots = _compute_effective_render_slots(
                    node,
                    rd_caps,
                    is_long_episode=is_long_episode,
                    for_shot=False,
                    tts_load=tts_load_by_node.get(nid),
                )
                slot_fh = _try_acquire_node_slot(nid, max(1, eff_slots), wait_sec=per_node_wait)
                if slot_fh is None:
                    any_busy_only = True
                    continue
                local_tar: Path | None = None
                try:
                    use_cas = bool(rd_caps.get("cas")) and bool(cas_links)
                    use_zstd = bool(rd_caps.get("zstd"))
                    missing_hashes: list[str] = []
                    if use_cas:
                        with _REMOTE_CAS_LOCK:
                            known = set(_REMOTE_CAS_KNOWN.get(rd_url) or ())
                        unknown = [h for h in all_hashes if h not in known]
                        if unknown:
                            q_res = _query_renderd_cas_missing(rd_url, unknown)
                            if q_res is not None:
                                missing_hashes, q_pres = q_res
                                if q_pres:
                                    with _REMOTE_CAS_LOCK:
                                        _REMOTE_CAS_KNOWN.setdefault(rd_url, set()).update(q_pres)
                            else:
                                missing_hashes = unknown

                    for att in range(2):
                        blobs = [(h, hash_to_src[h]) for h in missing_hashes if h in hash_to_src] if use_cas else []
                        if local_tar is not None:
                            local_tar.unlink(missing_ok=True)
                        local_tar, codec = _pack_render_bundle(
                            pdir,
                            audio_src,
                            audio_arcname,
                            local_tar_base,
                            include_assets=not use_cas,
                            cas_blobs=blobs,
                            use_zstd=use_zstd,
                            cas_excluded_rels=cas_bundle_rels if use_cas else None,
                        )
                        out_mp4.unlink(missing_ok=True)
                        lease_cb(lease_id, nid)
                        req_meta: dict[str, Any] = {}
                        ok_r, retry_miss, used_nid = _post_renderd_job(
                            rd_url,
                            nid,
                            local_tar,
                            out_mp4,
                            fps,
                            min(4, max(4, eff_slots * 2)),
                            ep_label,
                            cas_links=cas_links if use_cas else None,
                            bundle_codec=codec,
                            uploaded_hashes=[h for h, _ in blobs],
                            out_meta=req_meta,
                        )
                        if ok_r and out_mp4.is_file() and out_mp4.stat().st_size >= 500_000:
                            return used_nid
                        if req_meta.get("version_fenced"):
                            fenced_nodes.add(nid)
                            online_non_tripped = max(0, online_non_tripped - 1)
                            break
                        if req_meta.get("timed_out"):
                            timed_out_nodes.add(nid)
                            if nid == "local" or any(str(ep).startswith(("127.0.0.1:", "localhost:")) for ep in (node.get("endpoints") or [])):
                                local_renderd_tripped = True
                            online_non_tripped = max(0, online_non_tripped - 1)
                            log(
                                f"[RENDERD CIRCUIT-BREAK {nid}] {ep_label} "
                                f"timed out (http={req_meta.get('http_status')}); skipping further retries on this node"
                            )
                            break
                        if retry_miss and att == 0 and use_cas:
                            missing_hashes = sorted(set(missing_hashes) | set(retry_miss))
                            continue
                        time.sleep(1.5)
                        break
                finally:
                    if local_tar is not None:
                        local_tar.unlink(missing_ok=True)
                    slot_fh.close()
            if not any_busy_only and online_non_tripped == 0:
                if len(cur_ordered) < len(plan["backfill_ordered"]):
                    allow_backfill_overflow = True
                    continue
                if len(cur_ordered) < len(plan["full_ordered"]):
                    allow_full_overflow = True
                    continue
                if timed_out_nodes or fenced_nodes:
                    break

        with _LOCAL_PLAYWRIGHT_SEM:
            lease_cb(lease_id, "local-playwright")
            style_id = str((json.loads((pdir / "score.json").read_text(encoding="utf-8")).get("style") or {}).get("styleId") or "papercut_theatre")
            out_mp4.unlink(missing_ok=True)
            fb_env = dict(base_env)
            if local_renderd_tripped or "local" in timed_out_nodes:
                fb_env["OPL_DISABLE_LOCAL_RENDERD"] = "1"
            py_exe = str(python_bin or sys.executable)
            subprocess.run(
                [
                    py_exe,
                    str(OPL_WB / "scripts/render_javascript_animation.py"),
                    "--project-root", str(pdir),
                    "--html-entry", "index.html",
                    "--audio", str(audio_wav),
                    "--output", str(out_mp4),
                    "--fps", str(fps),
                    "--requested-style-id", style_id,
                    "--requested-renderer-id", "canvas2d",
                    "--review-candidate",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=1200,
                env=fb_env,
            )
            if not out_mp4.is_file() or out_mp4.stat().st_size < 500_000:
                raise RuntimeError(f"Fallback render failed on {ep_label}")
            return "local-playwright"
    finally:
        local_m4a.unlink(missing_ok=True)


# 100% backward-compatible alias
render_on_cluster = render_episode_on_cluster
