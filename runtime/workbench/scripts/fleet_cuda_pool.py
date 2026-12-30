#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OPL Fleet Dynamic Multi-CUDA Pool Dispatcher for Breeze TTS 2 Narration Synthesis.

Replaces hardcoded single-node SSH + local `/tmp` GPU lock routing with OPL Fleet
Lease v3 (`gpu-exclusive`) dynamic multi-host discovery, on-demand WoL wake, cooling &
Windows gaming occupancy governance, self-WSL2 render non-starvation, automatic
worker/reference anchor SHA-256 sync, and episode-contiguous multi-GPU parallel
sharding across dedicated CUDA nodes (`ws-4090` + `ws-3090`, plus P1 Apple Silicon MPS spillover).
"""

from __future__ import annotations

import atexit
from collections import deque
import concurrent.futures as cf
import datetime as dt
import fcntl
import getpass
import hashlib
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_DEFAULT_REMOTE_USER = (os.environ.get("OPL_REMOTE_SSH_USER") or getpass.getuser()).strip() or "opl"
REMOTE_TTS_ROOT = (
    os.environ.get("OPL_REMOTE_TTS_ROOT", "").strip()
    or f"/home/{_DEFAULT_REMOTE_USER}/ai/breeze-tts-prod"
)
REMOTE_MODEL_ROOT = f"{REMOTE_TTS_ROOT}/checkpoints/Breeze-TTS-2"
MAX_GPU_TEMP_CELSIUS = 82
MAX_PREEXISTING_VRAM_MIB = 3072
LOCAL_GPU_COEXEC_LOCK_DIR = Path("/tmp/opl_wsl_cuda_coexec_locks")
GAMING_YIELD_STATE_PATH = Path("/tmp/opl_wsl_gaming_yield.json")
WAKE_COOLDOWN_STATE_PATH = Path("/tmp/opl_cuda_wake_cooldown.json")
FAST_LAN_TCP_TIMEOUT_SEC = 0.12
WAKE_COOLDOWN_SECONDS = 300.0
DEFAULT_LEASE_TTL_SECONDS = 240
MAX_SHARED_LEASE_TTL_SECONDS = 240
DEFAULT_RENEW_INTERVAL_SEC = 60.0
_FAST_LAN_SCREEN_CACHE: dict[str, tuple[float, bool]] = {}
_ANCHOR_SYNC_LOCK = threading.Lock()
_ANCHOR_SYNC_CACHE: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
_POST_KEEPAWAKE_CACHE: dict[str, float] = {}
_ACTIVE_POOLS_LOCK = threading.Lock()
_ACTIVE_POOLS: weakref.WeakSet["FleetCudaLeasePool"] = weakref.WeakSet()
_ATEXIT_REGISTERED = False
_SIGTERM_HOOK_INSTALLED = False
_PREV_SIGTERM_HANDLER: Any = None
_GPU_DEMAND_CACHE_LOCK = threading.Lock()
_GPU_DEMAND_CACHE: tuple[str, int, int, dict[str, Any]] | None = None


def _effective_lease_ttl(requested_ttl: int, *, shared_node: bool = True) -> int:
    req = max(60, int(requested_ttl or DEFAULT_LEASE_TTL_SECONDS))
    if not shared_node:
        return req
    raw_cap = os.environ.get("OPL_CUDA_SHARED_LEASE_MAX_TTL_SECONDS", str(MAX_SHARED_LEASE_TTL_SECONDS)).strip()
    try:
        cap = max(90, int(raw_cap or MAX_SHARED_LEASE_TTL_SECONDS))
    except ValueError:
        cap = MAX_SHARED_LEASE_TTL_SECONDS
    return min(req, cap)


def _effective_keepawake_seconds(requested_ttl: int) -> int:
    return max(int(requested_ttl or DEFAULT_LEASE_TTL_SECONDS) + 300, 1800)


def select_daemon_wire_format(daemon_url: str, daemon_formats: tuple[str, ...] | None) -> str:
    """Use lossless raw `tar` on LAN/loopback to skip FLAC encode/decode overhead; keep `tar-flac` on WAN/Tailscale."""
    fmts = {str(x).lower() for x in (daemon_formats or ())}
    allow_lan_raw = os.environ.get("OPL_TTS_LAN_RAW_TAR", "1").strip() != "0"
    host = ""
    try:
        import urllib.parse as _up

        host = (_up.urlparse(str(daemon_url or "")).hostname or "").strip().lower()
    except Exception:
        host = ""
    is_lan = False
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        is_lan = True
    elif host:
        try:
            ip_obj = ipaddress.ip_address(host)
            is_cgnat = ip_obj.version == 4 and ip_obj.packed[0] == 100 and (64 <= ip_obj.packed[1] <= 127)
            if ip_obj.is_loopback:
                is_lan = True
            elif ip_obj.version == 4 and ip_obj.is_private and not is_cgnat:
                is_lan = True
        except ValueError:
            is_lan = False
    if allow_lan_raw and is_lan and (not fmts or "tar" in fmts):
        return "tar"
    if "tar-flac" in fmts:
        return "tar-flac"
    return "tar"


def _release_all_active_pools(*, fast_signal_path: bool = False) -> None:
    if fast_signal_path:
        pools = list(_ACTIVE_POOLS)
    else:
        with _ACTIVE_POOLS_LOCK:
            pools = list(_ACTIVE_POOLS)
    for pool in pools:
        try:
            pool.close(fast_signal_path=fast_signal_path)
        except Exception:
            pass


def _handle_sigterm(signum: int, frame: Any) -> None:
    try:
        _release_all_active_pools(fast_signal_path=True)
    except Exception:
        pass
    prev = _PREV_SIGTERM_HANDLER
    if callable(prev) and prev is not _handle_sigterm:
        prev(signum, frame)
        return
    if prev == signal.SIG_IGN:
        return
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _install_process_release_hooks() -> None:
    global _ATEXIT_REGISTERED, _SIGTERM_HOOK_INSTALLED, _PREV_SIGTERM_HANDLER
    if not _ATEXIT_REGISTERED:
        atexit.register(_release_all_active_pools)
        _ATEXIT_REGISTERED = True
    if not _SIGTERM_HOOK_INSTALLED and threading.current_thread() is threading.main_thread():
        _PREV_SIGTERM_HANDLER = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle_sigterm)
        _SIGTERM_HOOK_INSTALLED = True



def parse_semver_tuple(raw: Any) -> tuple[int, int, int]:
    import re as _re

    nums = [int(x) for x in _re.findall(r"\d+", str(raw or "0.0.0"))[:3]]
    return (
        nums[0] if len(nums) > 0 else 0,
        nums[1] if len(nums) > 1 else 0,
        nums[2] if len(nums) > 2 else 0,
    )


def sub_engines_satisfy(have: dict[str, Any] | None, required: dict[str, Any] | None) -> bool:
    if not isinstance(required, dict) or not required:
        return True
    if not isinstance(have, dict) or not have:
        return False
    for raw_k, raw_req in required.items():
        eng = str(raw_k or "").strip()
        req_v = str(raw_req or "").strip()
        if not eng or not req_v:
            continue
        hv = have.get(eng)
        if hv is None and ":" in eng:
            hv = have.get(eng.split(":", 1)[0])
        if not hv or parse_semver_tuple(hv) < parse_semver_tuple(req_v):
            return False
    return True


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _opl_fleet_bin() -> str:
    explicit = os.environ.get("OPL_FLEET_BIN", "").strip()
    candidates = [
        *([Path(explicit).expanduser()] if explicit else []),
        Path.home() / ".local/bin/opl-fleet-core",
        Path.home() / ".local/bin/opl-fleet",
        Path.home() / "workspace/opl-flow/scripts/opl_fleet.py",
    ]
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    raise RuntimeError("opl-fleet CLI not found in ~/.local/bin/opl-fleet or workspace/opl-flow")


def _fleet_env() -> dict[str, str]:
    env = dict(os.environ)
    path_parts = [
        str(Path.home() / ".local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        env.get("PATH", ""),
    ]
    env["PATH"] = ":".join(p for p in path_parts if p)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_fleet_json(args: list[str], timeout: int = 35) -> tuple[int, dict[str, Any], str]:
    try:
        cp = subprocess.run(
            [_opl_fleet_bin(), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_fleet_env(),
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return -1, {}, f"{type(exc).__name__}: {exc}"
    payload: dict[str, Any] = {}
    raw_out = (cp.stdout or "").strip()
    if raw_out:
        try:
            parsed = json.loads(raw_out)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}
    err_text = ((cp.stderr or "").strip() + "\n" + raw_out).strip()
    return cp.returncode, payload, err_text


def _load_fleet_registry_and_routes() -> tuple[dict[str, Any], dict[str, Any]]:
    cfg_dir = Path.home() / ".config/opl-flow"
    pointer_path = Path(
        os.environ.get("OPL_FLEET_INSTANCE_POINTER")
        or os.environ.get("OPL_FLOW_INSTANCE_POINTER")
        or (cfg_dir / "instance.json")
    ).expanduser()
    routes_path = Path(
        os.environ.get("OPL_FLEET_ROUTES_PATH")
        or os.environ.get("OPL_FLEET_ROUTES")
        or (cfg_dir / "fleet/routes.json")
    ).expanduser()

    nodes_map: dict[str, Any] = {}
    if pointer_path.is_file():
        try:
            inst_dir = Path(json.loads(pointer_path.read_text(encoding="utf-8"))["path"]).expanduser()
            nodes_file = inst_dir / "fleet/nodes.json"
            if nodes_file.is_file():
                nodes_map = json.loads(nodes_file.read_text(encoding="utf-8")).get("nodes") or {}
        except Exception:
            nodes_map = {}

    routes_map: dict[str, Any] = {}
    if routes_path.is_file():
        try:
            routes_map = json.loads(routes_path.read_text(encoding="utf-8")).get("routes") or {}
        except Exception:
            routes_map = {}
    return nodes_map, routes_map


def _tcp_reachable(host: str, port: int, timeout_sec: float = 0.75) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_sec):
            return True
    except OSError:
        return False


def _route_lan_endpoint(route: dict[str, Any]) -> tuple[str, int]:
    lan_host = str(route.get("lan_host") or "").strip()
    port_raw = route.get("lan_probe_port") or (route.get("power_control") or {}).get("lan_probe_port") or 22
    port = int(port_raw) if isinstance(port_raw, int) and 1 <= port_raw <= 65535 else 22
    return lan_host, port


def _route_lan_service_probe_ports(route: dict[str, Any]) -> tuple[int, ...]:
    """Return deduplicated LAN TCP probe ports: primary SSH/probe port, TTS daemon port, and renderd port."""
    import urllib.parse

    _, primary_port = _route_lan_endpoint(route)
    tts_port = 18940
    raw_url = str(route.get("tts_daemon_url") or "").strip()
    if raw_url:
        try:
            parsed = urllib.parse.urlparse(raw_url if "://" in raw_url else f"http://{raw_url}")
            if parsed.port and 1 <= parsed.port <= 65535:
                tts_port = int(parsed.port)
        except ValueError:
            tts_port = 18940
    ports: list[int] = []
    for p in (primary_port, tts_port, 18930):
        if isinstance(p, int) and 1 <= p <= 65535 and p not in ports:
            ports.append(p)
    return tuple(ports)


def _is_same_ipv4_24_subnet(lan_host: str) -> bool:
    parts = lan_host.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((lan_host, 9))
            local_ip = s.getsockname()[0]
        return local_ip.split(".")[:3] == parts[:3]
    except OSError:
        return False


def _fast_screen_lan_node(node_id: str, route: dict[str, Any], *, force_refresh: bool = False) -> tuple[bool, bool]:
    """Millisecond-level LAN reachability screen.

    Returns `(has_lan_screen, is_online)`:
      - `(False, True)` when node has no same-subnet `lan_host` (defer to standard SSH route).
      - `(True, True)` when `lan_host` answers TCP on the primary port or fallback service ports
        (`18940`/`18930`) within `120ms` (~3.6ms on Home-LAN).
      - `(True, False)` when same-subnet LAN host fails all probe ports within `120ms`
        (sleeping/powered-off; do NOT fall back to 19s Tailscale SSH timeout).
    """
    lan_host, _ = _route_lan_endpoint(route)
    if not lan_host:
        return False, True
    now = time.monotonic()
    cached = _FAST_LAN_SCREEN_CACHE.get(node_id)
    if not force_refresh and cached is not None:
        ttl = 8.0 if cached[1] else 3.0
        if (now - cached[0]) < ttl:
            return True, cached[1]
    ok = any(_tcp_reachable(lan_host, p, FAST_LAN_TCP_TIMEOUT_SEC) for p in _route_lan_service_probe_ports(route))
    if ok:
        _FAST_LAN_SCREEN_CACHE[node_id] = (now, True)
        return True, True
    # Only enforce hard fast-fail without Tailscale fallback when controller sits on the same /24 LAN
    # or when WoL power_control targets that exact /24 broadcast.
    bcast = str(((route.get("power_control") or {}).get("broadcast")) or "").strip()
    same_lan = _is_same_ipv4_24_subnet(lan_host) or (
        bool(bcast) and bcast.split(".")[:3] == lan_host.split(".")[:3] and _is_same_ipv4_24_subnet(bcast)
    )
    if same_lan:
        _FAST_LAN_SCREEN_CACHE[node_id] = (now, False)
        return True, False
    return False, True


def _wake_cooldown_ready(node_id: str, cooldown_sec: float = WAKE_COOLDOWN_SECONDS) -> bool:
    now = time.time()
    try:
        if WAKE_COOLDOWN_STATE_PATH.is_file():
            doc = json.loads(WAKE_COOLDOWN_STATE_PATH.read_text(encoding="utf-8")) or {}
            last_ts = float(doc.get(node_id) or 0.0)
            if (now - last_ts) < cooldown_sec:
                return False
    except Exception:
        pass
    return True


def _record_wake_attempt(node_id: str) -> None:
    now = time.time()
    doc: dict[str, Any] = {}
    try:
        if WAKE_COOLDOWN_STATE_PATH.is_file():
            doc = json.loads(WAKE_COOLDOWN_STATE_PATH.read_text(encoding="utf-8")) or {}
    except Exception:
        doc = {}
    doc[node_id] = now
    tmp = WAKE_COOLDOWN_STATE_PATH.with_name(f".{WAKE_COOLDOWN_STATE_PATH.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(doc), encoding="utf-8")
        os.replace(tmp, WAKE_COOLDOWN_STATE_PATH)
    except OSError:
        tmp.unlink(missing_ok=True)


def _send_nonblocking_wol_magic_packet(route: dict[str, Any]) -> bool:
    pc = route.get("power_control") or {}
    if not isinstance(pc, dict) or pc.get("kind") != "wol":
        return False
    mac_hex = "".join(ch for ch in str(pc.get("mac") or "") if ch in "0123456789abcdefABCDEF")
    bcast = str(pc.get("broadcast") or "255.255.255.255").strip()
    port = int(pc.get("port") or 9)
    if len(mac_hex) != 12:
        return False
    pkt = (b"\xff" * 6) + (bytes.fromhex(mac_hex) * 16)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(pkt, (bcast, port))
        return True
    except OSError:
        return False


def resolve_fast_ssh_alias(node_id: str, route: dict[str, Any]) -> str:
    lan_host, port = _route_lan_endpoint(route)
    lan_ssh = str(route.get("lan_ssh") or "").strip()
    default_ssh = str(route.get("ssh") or node_id).strip()
    if lan_host and lan_ssh and _tcp_reachable(lan_host, port, FAST_LAN_TCP_TIMEOUT_SEC):
        return lan_ssh
    return default_ssh


def _ssh_run(
    ssh_alias: str,
    command: str,
    *,
    timeout: int = 30,
    input_bytes: bytes | None = None,
    retries_on_255: int = 3,
) -> subprocess.CompletedProcess[bytes]:
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ControlMaster=no",
        "-o",
        "ConnectTimeout=6",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=3",
        "-T",
        ssh_alias,
        command,
    ]
    last_cp = subprocess.CompletedProcess(cmd, 255, b"", b"ssh_uninitialized")
    for attempt in range(1, max(1, retries_on_255) + 1):
        try:
            cp = subprocess.run(
                cmd,
                input=input_bytes,
                capture_output=True,
                timeout=timeout,
                env=_fleet_env(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(cmd, 124, b"", b"ssh_timeout")
        last_cp = cp
        if cp.returncode != 255 or attempt >= retries_on_255:
            return cp
        time.sleep(0.25 * attempt)
    return last_cp


def _node_requires_cooling_software(node_meta: dict[str, Any]) -> bool:
    notes = node_meta.get("notes")
    if not isinstance(notes, list):
        return False
    return any(isinstance(n, dict) and str(n.get("category") or "").lower() == "cooling" for n in notes)


def _collect_live_remote_inventory(ssh_alias: str) -> dict[str, Any] | None:
    cp = _ssh_run(
        ssh_alias,
        'python3 "$HOME/workspace/opl-flow/scripts/opl_fleet.py" inventory 2>/dev/null || "$HOME/.local/bin/opl-fleet" inventory 2>/dev/null',
        timeout=20,
    )
    if cp.returncode != 0:
        return None
    try:
        parsed = json.loads(cp.stdout.decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _resolve_lease_snapshot_path() -> Path:
    explicit = os.environ.get("OPL_FLEET_LEASE_SNAPSHOT", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    state_root = os.environ.get("OPL_FLEET_STATE_ROOT", "").strip()
    if state_root:
        return Path(state_root).expanduser() / "controller/lease_snapshot.json"
    return Path.home() / ".local/state/opl-flow/fleet/controller/lease_snapshot.json"


def _read_cached_lease_snapshot(max_age_sec: float = 15.0) -> dict[str, Any] | None:
    """Read atomic `<1ms` read-only `lease_snapshot.json` written by native `opl-fleet-core` without forking."""
    snap_path = _resolve_lease_snapshot_path()
    try:
        st = snap_path.stat()
    except OSError:
        return None
    if max_age_sec > 0 and (time.time() - st.st_mtime) > max_age_sec:
        return None
    try:
        doc = json.loads(snap_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("leases"), list):
        return None
    return doc


def _lease_list_blocks_gpu_node(leases: list[Any], node_id: str) -> bool:
    for it in leases:
        if not isinstance(it, dict):
            continue
        rec_node = str(it.get("node_id") or "")
        if rec_node and rec_node != node_id:
            continue
        if str(it.get("state") or "") != "leased":
            continue
        tags = {str(t) for t in (it.get("exclusive_tags") or [])}
        excl_flag = it.get("exclusive_node")
        # Legacy v2 records omit `exclusive_node` (treat as exclusive); v3 shared-node leases
        # without `gpu-exclusive` do NOT block discovery of remaining streams/slots.
        if excl_flag is None or bool(excl_flag) or "gpu-exclusive" in tags:
            return True
    return False


def _count_fleet_active_slots(node_id: str, snap: dict[str, Any] | None = None) -> int:
    """Sum active `opl-fleet` leased slots on `node_id` from `<1ms` cached `lease_snapshot.json`."""
    if not node_id:
        return 0
    doc = snap if snap is not None else _read_cached_lease_snapshot()
    if not isinstance(doc, dict):
        return 0
    total = 0
    for it in (doc.get("leases") or []):
        if not isinstance(it, dict):
            continue
        if str(it.get("node_id") or "") != node_id:
            continue
        if str(it.get("state") or "") != "leased":
            continue
        try:
            total += max(1, int(it.get("slots") or 1))
        except (TypeError, ValueError):
            total += 1
    return total


def _node_confirmed_unleased_gpu(node_id: str) -> bool:
    """Confirm zero active gpu-exclusive lease via `<1ms` zero-fork `lease_snapshot.json` (with CLI fallback when stale)."""
    if not node_id:
        return False
    snap = _read_cached_lease_snapshot()
    if snap is not None:
        return not _lease_list_blocks_gpu_node(snap.get("leases") or [], node_id)
    rc, doc, _ = _run_fleet_json(["lease", "show", node_id], timeout=10)
    if rc != 0 or not isinstance(doc, dict) or not doc:
        return False
    if str(doc.get("state") or "") == "leased":
        return False
    lease_sub = doc.get("lease")
    if isinstance(lease_sub, dict) and str(lease_sub.get("state") or "") == "leased":
        return False
    for k in ("active_leases", "leases", "slots"):
        if _lease_list_blocks_gpu_node(list(doc.get(k) or []), node_id):
            return False
    return True


def _try_acquire_local_gpu_coexec_lock(node_id: str) -> Any | None:
    LOCAL_GPU_COEXEC_LOCK_DIR.mkdir(parents=True, exist_ok=True)
    safe_n = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in node_id)
    for _idx in range(8):
        _dp = LOCAL_GPU_COEXEC_LOCK_DIR / f"{safe_n}_dslot_{_idx}.lock"
        if _dp.is_file():
            _dfh = _dp.open("r", encoding="utf-8")
            try:
                fcntl.flock(_dfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(_dfh.fileno(), fcntl.LOCK_UN)
            except BlockingIOError:
                return None
            finally:
                _dfh.close()
    fh = (LOCAL_GPU_COEXEC_LOCK_DIR / f"{safe_n}.lock").open("w", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        return fh
    except BlockingIOError:
        fh.close()
        return None


def _count_held_daemon_slots(node_id: str, slot_cap: int = 2) -> int:
    """Count currently held local flock slots for `node_id` without modifying or truncating lock files."""
    safe_n = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in node_id)
    coexec_p = LOCAL_GPU_COEXEC_LOCK_DIR / f"{safe_n}.lock"
    if coexec_p.is_file():
        chk_fh = coexec_p.open("r", encoding="utf-8")
        try:
            fcntl.flock(chk_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(chk_fh.fileno(), fcntl.LOCK_UN)
        except BlockingIOError:
            return max(1, int(slot_cap))
        finally:
            chk_fh.close()
    held = 0
    for idx in range(max(1, int(slot_cap))):
        slot_p = LOCAL_GPU_COEXEC_LOCK_DIR / f"{safe_n}_dslot_{idx}.lock"
        if not slot_p.is_file():
            continue
        chk_fh = slot_p.open("r", encoding="utf-8")
        try:
            fcntl.flock(chk_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(chk_fh.fileno(), fcntl.LOCK_UN)
        except BlockingIOError:
            held += 1
        finally:
            chk_fh.close()
    return held


def _try_acquire_daemon_slot_lock(node_id: str, slot_cap: int = 2) -> Any | None:
    """Acquire one of `slot_cap` concurrent micro-batch HTTP dispatch slots for a persistent `opl-tts-daemon` node."""
    LOCAL_GPU_COEXEC_LOCK_DIR.mkdir(parents=True, exist_ok=True)
    safe_n = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in node_id)
    coexec_p = LOCAL_GPU_COEXEC_LOCK_DIR / f"{safe_n}.lock"
    if coexec_p.is_file():
        chk_fh = coexec_p.open("r", encoding="utf-8")
        try:
            fcntl.flock(chk_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(chk_fh.fileno(), fcntl.LOCK_UN)
        except BlockingIOError:
            return None
        finally:
            chk_fh.close()
    for idx in range(max(1, int(slot_cap))):
        fh = (LOCAL_GPU_COEXEC_LOCK_DIR / f"{safe_n}_dslot_{idx}.lock").open("a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fh.seek(0)
            fh.truncate(0)
            fh.write(f"{os.getpid()}\n")
            fh.flush()
            return fh
        except BlockingIOError:
            fh.close()
    return None


def _default_daemon_urls(node_id: str, route: dict[str, Any] | None = None) -> list[str]:
    urls: list[str] = []
    override = os.environ.get("OPL_TTS_DAEMON_MAP", "").strip()
    if override:
        try:
            doc = json.loads(override)
            val = doc.get(node_id)
            if val:
                urls.extend(val if isinstance(val, list) else [str(val)])
        except Exception:
            pass
    if route:
        r_single = str(route.get("tts_daemon_url") or route.get("voxcpm_daemon_url") or "").strip()
        if r_single:
            urls.append(r_single)
        r_list = route.get("tts_daemon_urls") or route.get("voxcpm_daemon_urls")
        if isinstance(r_list, list):
            urls.extend(str(x).strip() for x in r_list if str(x).strip())
    nid_low = (node_id or "").lower()
    lan_host = str((route or {}).get("lan_host") or "").strip()
    tunnel_url = ""
    if "workstation" in nid_low or "4090" in nid_low:
        tunnel_url = "http://127.0.0.1:18941"
    elif "nuc" in nid_low or "3090" in nid_low:
        tunnel_url = "http://127.0.0.1:18942"
    elif (route or {}).get("local") is True or "mini-m5" in nid_low or nid_low in ("local", "local-mps"):
        urls.append("http://127.0.0.1:18940")

    # Prefer zero-overhead 10GbE/GbE direct LAN HTTP over single-core SSH loopback port-forwards
    if lan_host and _is_same_ipv4_24_subnet(lan_host):
        urls.append(f"http://{lan_host}:18940")
        if tunnel_url:
            urls.append(tunnel_url)
    else:
        if tunnel_url:
            urls.append(tunnel_url)
        if lan_host:
            urls.append(f"http://{lan_host}:18940")
    return list(dict.fromkeys(u.rstrip("/") for u in urls if u))


def _probe_tts_daemon(node_id: str, route: dict[str, Any] | None = None, timeout: float = 1.5) -> tuple[str | None, dict[str, Any]]:
    import http.client
    import urllib.parse

    for u in _default_daemon_urls(node_id, route):
        p = urllib.parse.urlparse(u)
        conn: http.client.HTTPConnection | None = None
        try:
            conn = http.client.HTTPConnection(p.hostname or "127.0.0.1", p.port or 18940, timeout=timeout)
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status == 200:
                doc = json.loads(raw.decode("utf-8"))
                if doc.get("ok"):
                    return u, doc
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return None, {}


def _load_tts_bearer_token() -> str:
    tok = os.environ.get("OPL_TTS_BEARER_TOKEN", "").strip()
    if tok:
        return tok
    raw_file = os.environ.get("OPL_TTS_BEARER_TOKEN_FILE", "").strip()
    cands = [Path(raw_file).expanduser()] if raw_file else []
    cands.append(Path.home() / ".config" / "opl" / "tts.token")
    for p in cands:
        try:
            if p.is_file():
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            continue
    return ""


def _tts_auth_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    hdrs = dict(extra or {})
    tok = _load_tts_bearer_token()
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


def _unload_tts_daemon(daemon_url: str | None) -> None:
    if not daemon_url:
        return
    import http.client
    import urllib.parse

    p = urllib.parse.urlparse(daemon_url.rstrip("/"))
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection(p.hostname or "127.0.0.1", p.port or 18940, timeout=6.0)
        conn.request("POST", "/unload", headers=_tts_auth_headers())
        resp = conn.getresponse()
        resp.read()
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def try_cooperative_comfy_vram_yield(
    node_id: str,
    route: dict[str, Any] | None = None,
    *,
    lease_snap: dict[str, Any] | None = None,
    comfy_port: int = 28189,
    wait_sec: float = 2.5,
    max_wait_sec: float = 16.0,
) -> bool:
    """Ask an unleased, queue-idle ComfyUI server on `node_id` to unload cached models via `POST /free`."""
    import http.client

    if os.environ.get("OPL_FLEET_COOPERATIVE_COMFY_YIELD", "1").strip() == "0":
        return False
    if not node_id:
        return False
    if isinstance(lease_snap, dict) and _lease_list_blocks_gpu_node(lease_snap.get("leases") or [], node_id):
        return False
    if not _node_confirmed_unleased_gpu(node_id):
        return False

    if int(comfy_port) == 28189 and str((route or {}).get("lan_host") or "") != "127.0.0.1":
        ev_rc, ev_pay, _ = _run_fleet_json(
            ["gpu", "evict", "--node", node_id, "--exclude", "tts", "--force-idle-only"],
            timeout=10,
        )
        if ev_rc == 0 and isinstance(ev_pay, dict) and ev_pay.get("ok") is True:
            raw_ev = ev_pay.get("evicted_services") if "evicted_services" in ev_pay else ev_pay.get("evicted")
            evicted_list = raw_ev if isinstance(raw_ev, list) else []
            if evicted_list:
                print(f"[FLEET CUDA COOP-YIELD] opl-fleet gpu evict on {node_id}: {evicted_list}", flush=True)
                if wait_sec > 0:
                    rt_chk = route or {}
                    deadline = time.monotonic() + max(wait_sec, max_wait_sec)
                    first_sleep = True
                    while time.monotonic() < deadline:
                        time.sleep(min(wait_sec if first_sleep else 1.5, max(0.1, deadline - time.monotonic())))
                        first_sleep = False
                        _du, dsnap = _probe_tts_daemon(node_id, rt_chk, timeout=1.5)
                        if not isinstance(dsnap, dict) or "foreign_vram_mib" not in dsnap:
                            break
                        if int(dsnap.get("foreign_vram_mib") or 0) <= MAX_PREEXISTING_VRAM_MIB:
                            break
                return True

    rt = route or {}
    hosts: list[str] = []
    for key in ("lan_host", "tailscale_host"):
        val = str(rt.get(key) or "").strip()
        if val and val not in hosts:
            hosts.append(val)
    if not hosts:
        return False

    freed_host: str | None = None
    for host in hosts:
        conn: http.client.HTTPConnection | None = None
        try:
            conn = http.client.HTTPConnection(host, int(comfy_port), timeout=1.5)
            conn.request("GET", "/queue")
            qresp = conn.getresponse()
            qraw = qresp.read()
            if qresp.status != 200:
                continue
            qdoc = json.loads(qraw.decode("utf-8"))
            if not isinstance(qdoc, dict) or qdoc.get("queue_running") or qdoc.get("queue_pending"):
                return False
            conn.close()
            conn = http.client.HTTPConnection(host, int(comfy_port), timeout=3.0)
            body = json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8")
            conn.request("POST", "/free", body=body, headers={"Content-Type": "application/json"})
            fresp = conn.getresponse()
            fresp.read()
            if fresp.status == 200:
                freed_host = host
                break
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    if not freed_host:
        return False
    print(
        f"[FLEET CUDA COOP-YIELD] Requested idle ComfyUI /free on {node_id} ({freed_host}:{int(comfy_port)})",
        flush=True,
    )
    if wait_sec <= 0:
        return True
    deadline = time.monotonic() + max(wait_sec, max_wait_sec)
    first_sleep = True
    while time.monotonic() < deadline:
        time.sleep(min(wait_sec if first_sleep else 1.5, max(0.1, deadline - time.monotonic())))
        first_sleep = False
        _du, dsnap = _probe_tts_daemon(node_id, rt, timeout=1.5)
        if not isinstance(dsnap, dict) or "foreign_vram_mib" not in dsnap:
            break
        if int(dsnap.get("foreign_vram_mib") or 0) <= MAX_PREEXISTING_VRAM_MIB:
            break
    return True


def _probe_remote_gpu_and_runtime(
    ssh_alias: str,
    *,
    node_id: str = "",
    route: dict[str, Any] | None = None,
    _reap_attempted: bool = False,
) -> tuple[bool, str, dict[str, Any]]:
    probe_py = (
        "import json, pathlib, subprocess\n"
        f"root = pathlib.Path({REMOTE_TTS_ROOT!r})\n"
        "venv_py = root / '.venv/bin/python'\n"
        "model_cfg = root / 'checkpoints/Breeze-TTS-2/config.json'\n"
        "worker_py = root / 'tts_worker.py'\n"
        "if not (venv_py.is_file() and model_cfg.is_file() and worker_py.is_file()):\n"
        "    print(json.dumps({'ok': False, 'reason': 'tts_runtime_missing'}))\n"
        "    raise SystemExit(0)\n"
        "smi = subprocess.run(['nvidia-smi', '--query-gpu=name,temperature.gpu,memory.used,memory.total', '--format=csv,noheader,nounits'], capture_output=True, text=True)\n"
        "if smi.returncode != 0 or not smi.stdout.strip():\n"
        "    print(json.dumps({'ok': False, 'reason': 'nvidia_smi_unavailable'}))\n"
        "    raise SystemExit(0)\n"
        "parts = [p.strip() for p in smi.stdout.splitlines()[0].split(',')]\n"
        "pg = subprocess.run(['pgrep', '-af', 'tts_worker.py'], capture_output=True, text=True)\n"
        "owned_pids = set()\n"
        "orphan_workers = []\n"
        "for ln in pg.stdout.splitlines():\n"
        "    if 'tts_worker.py' not in ln or 'pgrep' in ln:\n"
        "        continue\n"
        "    pid_tok = ln.split(' ', 1)[0].strip()\n"
        "    if '--daemon-worker' in ln:\n"
        "        if pid_tok.isdigit():\n"
        "            owned_pids.add(int(pid_tok))\n"
        "    else:\n"
        "        orphan_workers.append(ln)\n"
        "apps = subprocess.run(['nvidia-smi', '--query-compute-apps=pid,used_memory', '--format=csv,noheader,nounits'], capture_output=True, text=True)\n"
        "foreign_mib = 0\n"
        "daemon_mib = 0\n"
        "if apps.returncode == 0:\n"
        "    for ln in apps.stdout.splitlines():\n"
        "        cols = [c.strip() for c in ln.split(',')]\n"
        "        if len(cols) >= 2 and cols[0].isdigit():\n"
        "            p_id = int(cols[0])\n"
        "            mem = int(float(cols[1])) if cols[1].replace('.','',1).isdigit() else 0\n"
        "            if p_id in owned_pids:\n"
        "                daemon_mib += mem\n"
        "            else:\n"
        "                foreign_mib += mem\n"
        "used_mib = int(float(parts[2])) if len(parts) > 2 and parts[2].replace('.','',1).isdigit() else 0\n"
        "win_game = False\n"
        "tl_bin = pathlib.Path('/mnt/c/Windows/System32/tasklist.exe')\n"
        "if tl_bin.is_file():\n"
        "    try:\n"
        "        tl = subprocess.run([str(tl_bin), '/NH'], capture_output=True, text=True, timeout=3)\n"
        "        low = tl.stdout.lower()\n"
        "        if any(g in low for g in ('playnite.fullscreenapp.exe', 'cyberpunk2077.exe', 'b1-win64-shipping.exe', 'eldenring.exe', 'baldur.exe', 'cs2.exe', 'dota2.exe', 'starfield.exe', 'helldivers2.exe', 'monsterhunter')):\n"
        "            win_game = True\n"
        "    except Exception:\n"
        "        pass\n"
        "print(json.dumps({\n"
        "    'ok': True,\n"
        "    'gpu_name': parts[0],\n"
        "    'temp_c': int(float(parts[1])) if len(parts) > 1 and parts[1].replace('.','',1).isdigit() else 0,\n"
        "    'vram_used_mib': used_mib,\n"
        "    'vram_total_mib': int(float(parts[3])) if len(parts) > 3 and parts[3].replace('.','',1).isdigit() else 0,\n"
        "    'daemon_vram_mib': daemon_mib,\n"
        "    'foreign_vram_mib': foreign_mib if apps.returncode == 0 else max(0, used_mib - daemon_mib),\n"
        "    'active_tts_workers': len(orphan_workers),\n"
        "    'daemon_workers': len(owned_pids),\n"
        "    'windows_game_running': win_game,\n"
        "}))\n"
    )
    cp = _ssh_run(ssh_alias, "python3 -", timeout=15, input_bytes=probe_py.encode("utf-8"))
    if cp.returncode != 0:
        return False, "ssh_probe_failed", {}
    try:
        info = json.loads(cp.stdout.decode("utf-8", errors="replace").strip().splitlines()[-1])
    except Exception:
        return False, "invalid_gpu_probe_json", {}
    if not info.get("ok"):
        return False, str(info.get("reason") or "gpu_not_ready"), info
    if info.get("windows_game_running") is True:
        return False, "windows_game_active", info
    if int(info.get("temp_c") or 0) >= MAX_GPU_TEMP_CELSIUS:
        return False, f"gpu_temp_high({info.get('temp_c')}C)", info
    if int(info.get("active_tts_workers") or 0) > 0:
        if not _reap_attempted and _node_confirmed_unleased_gpu(node_id):
            lk_probe = _try_acquire_local_gpu_coexec_lock(node_id)
            if lk_probe is not None:
                lk_probe.close()
                print(
                    f"[FLEET CUDA AUTO-REAP] Reaping {info.get('active_tts_workers')} orphaned unleased tts_worker.py on {node_id}...",
                    flush=True,
                )
                _ssh_run(ssh_alias, "pkill -9 -f 'tts_worker.py --job' >/dev/null 2>&1 || true", timeout=10)
                time.sleep(1.5)
                return _probe_remote_gpu_and_runtime(ssh_alias, node_id=node_id, _reap_attempted=True)
        return False, f"unleased_tts_worker_active({info.get('active_tts_workers')})", info
    foreign_vram = int(info.get("foreign_vram_mib") if info.get("foreign_vram_mib") is not None else info.get("vram_used_mib") or 0)
    if foreign_vram > MAX_PREEXISTING_VRAM_MIB:
        if not _reap_attempted and node_id and try_cooperative_comfy_vram_yield(node_id, route):
            return _probe_remote_gpu_and_runtime(
                ssh_alias,
                node_id=node_id,
                route=route,
                _reap_attempted=True,
            )
        return False, f"gpu_vram_busy({foreign_vram}MiB)", info
    return True, "ok", info


RUNTIME_SYNC_MODULES: tuple[str, ...] = (
    "tts_worker.py",
    "tts_engine_plugins.py",
    "voxcpm_plugin_worker.py",
    "voxcpm_plugin_backends.py",
    "chatterbox_plugin_worker.py",
    "tts_daemon.py",
    "tts_backends.py",
    "breeze_fast_depth.py",
    "polyglot_seedvc.py",
    "breeze_homophone_compiler.py",
    "brand_rules.py",
    "brand_pronunciation_gate.py",
    "_opl_audio_codec.py",
    "chinese_prosody_lexicon.py",
    "narration_text_guard.py",
    "one_take_continuity.py",
    "voice_noise_guard.py",
    "conlang_proxies.json",
)


def _is_immutable_container_daemon(daemon_health: dict[str, Any] | None) -> bool:
    if not isinstance(daemon_health, dict):
        return False
    if daemon_health.get("immutable_code") is True or daemon_health.get("containerized") is True:
        return True
    return str(daemon_health.get("runtime_root") or "").strip().startswith("/data/")


def _resolve_host_runtime_root(daemon_health: dict[str, Any] | None) -> str:
    if isinstance(daemon_health, dict):
        hrt = str(daemon_health.get("host_runtime_root") or "").strip().rstrip("/")
        if hrt and not hrt.startswith("/data/"):
            return hrt
    return REMOTE_TTS_ROOT.rstrip("/")


def _sync_worker_and_anchors(
    ssh_alias: str,
    local_worker_py: Path,
    local_anchor_wavs: dict[str, Path],
    *,
    daemon_health: dict[str, Any] | None = None,
    daemon_url: str | None = None,
) -> None:
    import shlex as _shlex

    if _is_immutable_container_daemon(daemon_health):
        # Immutable OCI container nodes serve `.py` and `worker_sub_engines.json` strictly from `/app` inside the image.
        # Never push `.py` files over SSH/SCP (eliminating container-restart rollback brain-split); sync ONLY missing anchor WAVs.
        host_rt = _resolve_host_runtime_root(daemon_health)
        anchor_targets: dict[str, tuple[Path, str]] = {}
        for remote_path, local_path in local_anchor_wavs.items():
            if local_path.is_file():
                target_rp = f"{host_rt}/anchors/{Path(remote_path).name}"
                anchor_targets[target_rp] = (local_path, _sha256_file(local_path))
        if not anchor_targets:
            return
        cache_key = (ssh_alias, ("immutable_anchors", *sorted((rp, dg) for rp, (_lp, dg) in anchor_targets.items())))
        now_mono = time.monotonic()
        with _ANCHOR_SYNC_LOCK:
            last_sync = _ANCHOR_SYNC_CACHE.get(cache_key)
        if last_sync is not None and (now_mono - last_sync) < 900.0:
            return
        anc_map = (
            daemon_health.get("anchors_sha256")
            if isinstance(daemon_health, dict) and isinstance(daemon_health.get("anchors_sha256"), dict)
            else {}
        )
        missing = [
            (rp, lp)
            for rp, (lp, dg) in anchor_targets.items()
            if anc_map.get(Path(rp).name) != dg
        ]
        if not missing:
            with _ANCHOR_SYNC_LOCK:
                _ANCHOR_SYNC_CACHE[cache_key] = now_mono
            return
        if ssh_alias not in ("local", "127.0.0.1"):
            _ssh_run(ssh_alias, f"mkdir -p {_shlex.quote(host_rt + '/anchors')}", timeout=15)
            for rp, lp in missing:
                subprocess.run(
                    ["scp", "-q", str(lp), f"{ssh_alias}:{rp}"],
                    env=_fleet_env(),
                    timeout=60,
                    check=True,
                )
        with _ANCHOR_SYNC_LOCK:
            _ANCHOR_SYNC_CACHE[cache_key] = time.monotonic()
        return

    expected: dict[str, tuple[Path, str]] = {
        f"{REMOTE_TTS_ROOT}/tts_worker.py": (local_worker_py, _sha256_file(local_worker_py)),
    }
    for mod_name in RUNTIME_SYNC_MODULES:
        if mod_name == "tts_worker.py":
            continue
        cand = local_worker_py.with_name(mod_name)
        if not cand.is_file():
            cand = local_worker_py.parent.parent / "data" / mod_name
        if cand.is_file():
            expected[f"{REMOTE_TTS_ROOT}/{mod_name}"] = (cand, _sha256_file(cand))
    se_cand = local_worker_py.parent.parent / "worker_sub_engines.json"
    if se_cand.is_file():
        expected[f"{REMOTE_TTS_ROOT}/worker_sub_engines.json"] = (se_cand, _sha256_file(se_cand))
    for remote_path, local_path in local_anchor_wavs.items():
        if local_path.is_file():
            expected[remote_path] = (local_path, _sha256_file(local_path))

    cache_key = (ssh_alias, tuple(sorted((rp, dg) for rp, (_lp, dg) in expected.items())))
    now_mono = time.monotonic()
    with _ANCHOR_SYNC_LOCK:
        last_sync = _ANCHOR_SYNC_CACHE.get(cache_key)
    if last_sync is not None and (now_mono - last_sync) < 900.0:
        return

    # Fast zero-SSH verification via tts_daemon self-describing /healthz manifest
    if isinstance(daemon_health, dict) and isinstance(daemon_health.get("runtime_files_sha256"), dict):
        rt_map = daemon_health["runtime_files_sha256"]
        anc_map = daemon_health.get("anchors_sha256") if isinstance(daemon_health.get("anchors_sha256"), dict) else {}
        se_ok = True
        if se_cand.is_file():
            try:
                local_se = (json.loads(se_cand.read_text(encoding="utf-8")).get("sub_engines") or {})
                se_ok = (daemon_health.get("sub_engines") == local_se)
            except Exception:
                se_ok = False
        if se_ok and all(
            (rt_map.get(Path(rp).name) if rp.endswith(".py") else anc_map.get(Path(rp).name)) == dg
            for rp, (_lp, dg) in expected.items()
            if not rp.endswith("worker_sub_engines.json")
        ):
            with _ANCHOR_SYNC_LOCK:
                _ANCHOR_SYNC_CACHE[cache_key] = now_mono
            return

    if ssh_alias in ("local", "127.0.0.1"):
        import shutil as _shutil

        rt_from_health = ""
        if isinstance(daemon_health, dict):
            rt_from_health = str(daemon_health.get("runtime_root") or "").strip()
        rt_from_env = os.environ.get("OPL_LOCAL_TTS_ROOT", "").strip()
        local_rt = (
            Path(rt_from_health).expanduser()
            if rt_from_health
            else (Path(rt_from_env).expanduser() if rt_from_env else (Path.home() / "ai/breeze-tts-prod"))
        )
        local_rt.mkdir(parents=True, exist_ok=True)
        py_updated = False
        ordered_items = sorted(expected.items(), key=lambda kv: 1 if kv[0].endswith("worker_sub_engines.json") else 0)
        for remote_path, (local_path, digest) in ordered_items:
            dst = local_rt / Path(remote_path).name
            if dst.is_file() and _sha256_file(dst) == digest:
                continue
            if local_path.resolve() != dst.resolve():
                tmp_dst = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
                try:
                    _shutil.copy2(local_path, tmp_dst)
                    os.replace(tmp_dst, dst)
                finally:
                    tmp_dst.unlink(missing_ok=True)
            if dst.suffix == ".py":
                py_updated = True
        if py_updated and daemon_url:
            _unload_tts_daemon(daemon_url)
        with _ANCHOR_SYNC_LOCK:
            _ANCHOR_SYNC_CACHE[cache_key] = time.monotonic()
        return

    check_py = (
        "import hashlib, json, pathlib\n"
        f"targets = {json.dumps(list(expected.keys()))}\n"
        "out = {}\n"
        "for p in targets:\n"
        "    fp = pathlib.Path(p)\n"
        "    out[p] = hashlib.sha256(fp.read_bytes()).hexdigest() if fp.is_file() else None\n"
        "print(json.dumps(out))\n"
    )
    cp = _ssh_run(ssh_alias, "python3 -", timeout=15, input_bytes=check_py.encode("utf-8"))
    remote_hashes: dict[str, str | None] = {}
    if cp.returncode == 0:
        try:
            remote_hashes = json.loads(cp.stdout.decode("utf-8", errors="replace").strip().splitlines()[-1])
        except Exception:
            remote_hashes = {}

    py_updated = False
    for remote_path, (local_path, digest) in expected.items():
        if remote_hashes.get(remote_path) == digest:
            continue
        subprocess.run(
            ["scp", "-q", str(local_path), f"{ssh_alias}:{remote_path}"],
            env=_fleet_env(),
            timeout=60,
            check=True,
        )
        if remote_path.endswith(".py"):
            py_updated = True
    if py_updated and daemon_url:
        _unload_tts_daemon(daemon_url)
    with _ANCHOR_SYNC_LOCK:
        _ANCHOR_SYNC_CACHE[cache_key] = time.monotonic()


WSL_PS_BIN = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def _start_lease_keepawake(ssh_alias: str, max_seconds: int = 3900) -> str | None:
    """Refresh Windows ES_CONTINUOUS | ES_SYSTEM_REQUIRED every 30s (display stays dark) so Windows never sleeps mid-wave."""
    bounded = max(120, min(int(max_seconds), 7200))
    loops = max(4, (bounded + 29) // 30)
    cmd = (
        f"PS_BIN={WSL_PS_BIN}; [ -x \"$PS_BIN\" ] || PS_BIN=$(command -v powershell.exe 2>/dev/null || true); "
        "if [ -n \"$PS_BIN\" ]; then "
        "nohup \"$PS_BIN\" -NoProfile -WindowStyle Hidden -Command "
        "\"Add-Type -MemberDefinition '[DllImport(\\\"kernel32.dll\\\")] public static extern uint SetThreadExecutionState(uint f);' "
        f"-Name P -Namespace W; for ($i=0; $i -lt {loops}; $i++) {{ [W.P]::SetThreadExecutionState(0x80000001) | Out-Null; Start-Sleep -Seconds 30 }}\" "
        ">/dev/null 2>&1 </dev/null & echo $!; "
        "fi"
    )
    cp = _ssh_run(ssh_alias, cmd, timeout=10)
    if cp.returncode != 0:
        return None
    pid = cp.stdout.decode("utf-8", errors="replace").strip().splitlines()
    last = pid[-1].strip() if pid else ""
    return last if last.isdigit() else None


def _stop_lease_keepawake(ssh_alias: str, pid: str | None) -> None:
    if not pid or not str(pid).isdigit():
        return
    _ssh_run(ssh_alias, f"kill {pid} >/dev/null 2>&1 || true", timeout=6)


def _resolve_gpu_demand_path() -> Path:
    explicit = os.environ.get("OPL_FLEET_GPU_DEMAND_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    state_root = os.environ.get("OPL_FLEET_STATE_ROOT", "").strip()
    if state_root:
        return Path(state_root).expanduser() / "controller/gpu_demand.json"
    home = Path.home()
    share_p = home / ".local/share/opl-flow/fleet/controller/gpu_demand.json"
    if share_p.is_file():
        return share_p
    state_p = home / ".local/state/opl-flow/fleet/controller/gpu_demand.json"
    if state_p.is_file():
        return state_p
    return share_p


def _parse_iso_utc_ts(raw: Any) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def read_raw_gpu_demand_doc(demand_path: Path | None = None) -> dict[str, Any] | None:
    """<1ms stat-cached reader for `<state_root>/controller/gpu_demand.json` (`SE-R5`)."""
    global _GPU_DEMAND_CACHE
    path = demand_path if demand_path is not None else _resolve_gpu_demand_path()
    try:
        st = path.stat()
    except OSError:
        return None
    path_key = str(path)
    with _GPU_DEMAND_CACHE_LOCK:
        if (
            _GPU_DEMAND_CACHE is not None
            and _GPU_DEMAND_CACHE[0] == path_key
            and _GPU_DEMAND_CACHE[1] == st.st_mtime_ns
            and _GPU_DEMAND_CACHE[2] == st.st_size
        ):
            doc = _GPU_DEMAND_CACHE[3]
        else:
            try:
                parsed = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if not isinstance(parsed, dict):
                return None
            _GPU_DEMAND_CACHE = (path_key, st.st_mtime_ns, st.st_size, parsed)
            doc = parsed
    raw_tickets = doc.get("tickets")
    if not isinstance(raw_tickets, list):
        return None
    now_ts = time.time()
    active_tickets: list[dict[str, Any]] = []
    for t in raw_tickets:
        if not isinstance(t, dict):
            continue
        exp_ts = _parse_iso_utc_ts(t.get("expires_at"))
        if exp_ts is not None and exp_ts > now_ts:
            active_tickets.append(t)
    return {**doc, "tickets": active_tickets, "active": bool(active_tickets)}


def read_gpu_demand_directive_for_tts(
    cuda_nodes: list["LeasedCudaNode"],
    *,
    demand_path: Path | None = None,
    scaled_down_already: bool = False,
) -> dict[str, Any] | None:
    """Evaluate `<1ms` cross-service elastic yield directive for currently held shared CUDA nodes."""
    if not cuda_nodes:
        return None
    doc = read_raw_gpu_demand_doc(demand_path)
    if not doc or not doc.get("tickets"):
        return None
    cross_tickets = [
        t
        for t in doc["tickets"]
        if str(t.get("service_id") or "").strip() not in ("", "tts")
    ]
    if not cross_tickets:
        return None

    directives = doc.get("directives") if isinstance(doc.get("directives"), dict) else None
    tts_dir = directives.get("tts") if isinstance(directives, dict) else None
    held_count = len(cuda_nodes)

    if held_count >= 2:
        hinted_yield: set[str] = set()
        if isinstance(tts_dir, dict) and isinstance(tts_dir.get("yield_nodes"), list):
            hinted_yield = {str(x) for x in tts_dir["yield_nodes"] if x}
        pinned_nodes = {
            str(t.get("requested_node") or "").strip()
            for t in cross_tickets
            if str(t.get("requested_node") or "").strip().lower() not in ("", "auto")
        }
        ordered = sorted(
            cuda_nodes,
            key=lambda n: (
                n.node_id not in pinned_nodes,
                (n.node_id not in hinted_yield) if hinted_yield else False,
                n.inflight_shards > 0,
                int(n.score),
                float(n.weight),
                n.node_id,
            ),
        )
        yield_count = held_count - 1
        yield_nodes = [n.node_id for n in ordered[:yield_count]]
        retain_nodes = [n.node_id for n in ordered[yield_count:]]
        return {
            "yield_mode": "scale_down_to_one",
            "target_max_cards": 1,
            "yield_nodes": yield_nodes,
            "retain_nodes": retain_nodes,
            "waiting_services": sorted({str(t.get("service_id") or "") for t in cross_tickets}),
            "tickets": cross_tickets,
        }

    # held_count == 1: single_card_turn_yield ONLY when sole online card & foreground ticket waiting,
    # NEVER right after scaling down 2 -> 1 while the freed sibling card is waiting for pickup!
    if scaled_down_already:
        return None
    sole = cuda_nodes[0]
    fg_tickets = [
        t
        for t in cross_tickets
        if int(t.get("priority") if t.get("priority") is not None else 500) >= 500
        and str(t.get("requested_node") or "auto").strip().lower() in ("", "auto", sole.node_id.lower())
    ]
    if not fg_tickets:
        return None
    if isinstance(tts_dir, dict):
        if tts_dir.get("yield_mode") == "single_card_turn_yield":
            return {
                "yield_mode": "single_card_turn_yield",
                "target_max_cards": 0,
                "yield_nodes": [sole.node_id],
                "retain_nodes": [],
                "waiting_services": sorted({str(t.get("service_id") or "") for t in fg_tickets}),
                "tickets": fg_tickets,
            }
        return None
    if directives is not None:
        # Authoritative directives map present and omitted `tts` because free_online_gpu_count >= 1
        return None
    free_cnt = int(doc.get("free_online_gpu_count") or 0)
    online_cnt = int(doc.get("online_gpu_count") or 1)
    pinned_here = any(
        str(t.get("requested_node") or "").strip().lower() == sole.node_id.lower()
        for t in fg_tickets
    )
    if free_cnt == 0 and (online_cnt <= 1 or pinned_here or "online_gpu_count" not in doc):
        return {
            "yield_mode": "single_card_turn_yield",
            "target_max_cards": 0,
            "yield_nodes": [sole.node_id],
            "retain_nodes": [],
            "waiting_services": sorted({str(t.get("service_id") or "") for t in fg_tickets}),
            "tickets": fg_tickets,
        }
    return None


@dataclass
class LeasedCudaNode:
    node_id: str
    ssh_alias: str
    gpu_name: str
    score: int
    lease_id: str
    generation: int
    nonce: str
    owner_task: str
    ttl_seconds: int
    woken: bool = False
    max_shards: int = 1
    weight: float = 1.0
    keepawake_pid: str | None = None
    daemon_url: str | None = None
    daemon_formats: tuple[str, ...] = ("json", "tar")
    local_coexec_only: bool = False
    local_lock_fh: Any = field(default=None, repr=False)
    draining: bool = False
    renew_forced_drain: bool = False
    released: bool = False
    inflight_shards: int = 0
    yield_mode: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class FleetCudaLeasePool:
    """Context-managed multi-node OPL Fleet Lease v3 (`gpu-exclusive`) pool with background renewal & elastic yield."""

    def __init__(
        self,
        nodes: list[LeasedCudaNode],
        renew_interval_sec: float | None = None,
        *,
        desired_max_nodes: int | None = None,
    ) -> None:
        self.nodes = nodes
        self.desired_max_nodes = max(1, int(desired_max_nodes if desired_max_nodes is not None else max(1, len(nodes))))
        self.scaled_down_in_wave = False
        self.yield_events: list[dict[str, Any]] = []
        self._reacquire_factory: Callable[[int, set[str], bool], list[LeasedCudaNode]] | None = None
        if renew_interval_sec is not None:
            self._renew_interval_sec = float(renew_interval_sec)
        else:
            leased_ttls = [int(n.ttl_seconds or DEFAULT_LEASE_TTL_SECONDS) for n in nodes if not n.local_coexec_only]
            min_ttl = min(leased_ttls) if leased_ttls else DEFAULT_LEASE_TTL_SECONDS
            self._renew_interval_sec = min(DEFAULT_RENEW_INTERVAL_SEC, max(15.0, float(min_ttl) / 4.0))
        self._stop_event = threading.Event()
        self._renew_thread: threading.Thread | None = None
        self._closed = False
        self._close_lock = threading.Lock()
        if self.nodes:
            with _ACTIVE_POOLS_LOCK:
                _ACTIVE_POOLS.add(self)
            _install_process_release_hooks()

    def active_cuda_nodes(self) -> list[LeasedCudaNode]:
        with self._close_lock:
            return [n for n in self.nodes if not n.local_coexec_only and not n.released]

    def __enter__(self) -> "FleetCudaLeasePool":
        if self.nodes and not self._closed and (self._renew_thread is None or not self._renew_thread.is_alive()):
            self._renew_thread = threading.Thread(
                target=self._renew_loop,
                name="opl-fleet-cuda-lease-renew",
                daemon=True,
            )
            self._renew_thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _renew_loop(self) -> None:
        while not self._stop_event.wait(self._renew_interval_sec):
            snapshot_nodes = list(self.nodes)
            cuda_count = sum(1 for x in snapshot_nodes if not x.local_coexec_only and not x.released)
            for node in snapshot_nodes:
                if node.local_coexec_only or node.released:
                    continue
                with node._lock:
                    if node.released:
                        continue
                    rc, payload, _ = _run_fleet_json(
                        [
                            "cap",
                            "renew",
                            "--node",
                            node.node_id,
                            "--lease-id",
                            node.lease_id,
                            "--generation",
                            str(node.generation),
                            "--nonce",
                            node.nonce,
                            "--owner-task",
                            node.owner_task,
                            "--ttl-seconds",
                            str(node.ttl_seconds),
                        ],
                        timeout=15,
                    )
                    if rc == 0 and isinstance(payload, dict):
                        lease_obj = payload.get("lease") or {}
                        next_gen = lease_obj.get("generation")
                        if isinstance(next_gen, int):
                            node.generation = next_gen
                        next_nonce = lease_obj.get("nonce")
                        if isinstance(next_nonce, str) and next_nonce:
                            node.nonce = next_nonce
                        raw_ynodes = payload.get("yield_nodes")
                        yield_nodes_list = [str(x) for x in raw_ynodes if x] if isinstance(raw_ynodes, list) else []
                        ymode = str(payload.get("yield_mode") or "") or None
                        if yield_nodes_list:
                            for peer in snapshot_nodes:
                                if peer.node_id in yield_nodes_list and not peer.released:
                                    peer.draining = True
                                    peer.renew_forced_drain = True
                                    peer.yield_mode = ymode or (
                                        "scale_down_to_one" if cuda_count >= 2 else "single_card_turn_yield"
                                    )
                        elif bool(payload.get("yield_requested")) and (
                            bool(payload.get("this_node_yield_recommended"))
                            or cuda_count <= 1
                        ):
                            node.draining = True
                            node.renew_forced_drain = True
                            node.yield_mode = ymode or "single_card_turn_yield"

    def _release_single_node(self, node: LeasedCudaNode, *, force_unload_self: bool = False) -> None:
        should_unload = force_unload_self or os.environ.get("OPL_TTS_UNLOAD_ON_CLOSE", "0").strip() == "1"
        unloaded_by_fleet = False
        with node._lock:
            node.released = True
            node.draining = False
            if not node.local_coexec_only:
                rel_args = [
                    "cap",
                    "release",
                    "--node",
                    node.node_id,
                    "--lease-id",
                    node.lease_id,
                    "--generation",
                    str(node.generation),
                    "--nonce",
                    node.nonce,
                    "--owner-task",
                    node.owner_task,
                ]
                if should_unload:
                    rel_args.append("--unload-self")
                rc_rel, pay_rel, _ = _run_fleet_json(rel_args, timeout=15)
                if rc_rel == 0 and isinstance(pay_rel, dict) and pay_rel.get("unloaded_self") is True:
                    unloaded_by_fleet = True
            if node.local_lock_fh is not None:
                try:
                    node.local_lock_fh.close()
                except Exception:
                    pass
                node.local_lock_fh = None
            if should_unload and not unloaded_by_fleet:
                _unload_tts_daemon(node.daemon_url)
            _stop_lease_keepawake(node.ssh_alias, node.keepawake_pid)
            now_ka = time.monotonic()
            if not node.daemon_url or (now_ka - _POST_KEEPAWAKE_CACHE.get(node.ssh_alias, -999.0)) >= 300.0:
                _POST_KEEPAWAKE_CACHE[node.ssh_alias] = now_ka
                _start_lease_keepawake(node.ssh_alias, 900)
            node.keepawake_pid = None

    def release_node(self, node: LeasedCudaNode, *, unload_self: bool = False, reason: str = "elastic_yield") -> bool:
        """Atomically detach and release a single leased GPU node (optionally unloading VRAM weights)."""
        removed = False
        with self._close_lock:
            if node in self.nodes:
                self.nodes.remove(node)
                removed = True
        if not removed and node.released:
            return False
        self.yield_events.append(
            {
                "node_id": node.node_id,
                "lease_id": node.lease_id,
                "unload_self": unload_self,
                "reason": reason,
                "yield_mode": node.yield_mode or reason,
                "timestamp": time.time(),
            }
        )
        print(
            f"[FLEET CUDA YIELD] Releasing {node.node_id} ({node.gpu_name}, reason={reason}, unload_self={unload_self})",
            flush=True,
        )
        self._release_single_node(node, force_unload_self=unload_self)
        return True

    def check_and_apply_yield_directives(self, *, demand_path: Path | None = None) -> dict[str, Any] | None:
        """<1ms shard-boundary check: mark draining nodes and release any idle draining cards immediately."""
        cuda_nodes = self.active_cuda_nodes()
        raw_doc = read_raw_gpu_demand_doc(demand_path)
        has_cross_tickets = bool(
            raw_doc
            and any(
                str(t.get("service_id") or "").strip() not in ("", "tts")
                for t in (raw_doc.get("tickets") or [])
            )
        )
        if not has_cross_tickets:
            self.scaled_down_in_wave = False

        directive = read_gpu_demand_directive_for_tts(
            cuda_nodes,
            demand_path=demand_path,
            scaled_down_already=self.scaled_down_in_wave,
        )
        if directive is not None:
            ymode = str(directive.get("yield_mode") or "scale_down_to_one")
            yield_set = {str(x) for x in (directive.get("yield_nodes") or [])}
            for n in cuda_nodes:
                if n.node_id in yield_set:
                    n.draining = True
                    n.yield_mode = ymode
                elif not n.renew_forced_drain:
                    n.draining = False
                    n.yield_mode = None
            for n in list(cuda_nodes):
                if n.draining and n.inflight_shards <= 0:
                    if ymode == "scale_down_to_one":
                        self.scaled_down_in_wave = True
                    self.release_node(n, unload_self=True, reason=ymode)
            return directive

        # No file-backed directive: honor any explicit `_renew_loop` forced drain once in-flight shard finishes,
        # otherwise clear transient draining flags.
        for n in list(cuda_nodes):
            if n.renew_forced_drain:
                if n.inflight_shards <= 0:
                    ym = n.yield_mode or ("scale_down_to_one" if len(cuda_nodes) >= 2 else "single_card_turn_yield")
                    if ym == "scale_down_to_one":
                        self.scaled_down_in_wave = True
                    self.release_node(n, unload_self=True, reason=ym)
            else:
                n.draining = False
                n.yield_mode = None
        return None

    def try_reexpand_pool(self, *, demand_path: Path | None = None) -> int:
        """Re-expand back up to `desired_max_nodes` once cross-service demand clears."""
        if self._closed or self._reacquire_factory is None:
            return 0
        raw_doc = read_raw_gpu_demand_doc(demand_path)
        if raw_doc and any(
            str(t.get("service_id") or "").strip() not in ("", "tts")
            for t in (raw_doc.get("tickets") or [])
        ):
            return 0
        with self._close_lock:
            held_ids = {n.node_id for n in self.nodes if not n.released}
        needed = self.desired_max_nodes - len(held_ids)
        if needed <= 0:
            return 0
        try:
            new_nodes = self._reacquire_factory(needed, held_ids, False)
        except Exception:
            return 0
        added = 0
        for nn in new_nodes:
            if self.attach_node(nn):
                added += 1
        if added > 0:
            self.scaled_down_in_wave = False
            print(
                f"[FLEET CUDA RE-EXPAND] Demand cleared; expanded pool back to {len(self.nodes)} GPU node(s)",
                flush=True,
            )
        return added

    def reacquire_after_turn_yield(
        self,
        *,
        demand_path: Path | None = None,
        min_pause_sec: float = 0.35,
        max_wait_sec: float = 45.0,
        poll_sec: float = 0.25,
    ) -> int:
        """After `single_card_turn_yield`, pause 1 turn for foreground pickup, then boundedly re-acquire."""
        if self._closed or self._reacquire_factory is None:
            return 0
        if min_pause_sec > 0:
            time.sleep(min_pause_sec)
        deadline = time.monotonic() + max(0.2, float(max_wait_sec))
        while time.monotonic() < deadline:
            raw_doc = read_raw_gpu_demand_doc(demand_path)
            fg_waiting = bool(
                raw_doc
                and any(
                    str(t.get("service_id") or "").strip() not in ("", "tts")
                    and int(t.get("priority") if t.get("priority") is not None else 500) >= 500
                    for t in (raw_doc.get("tickets") or [])
                )
            )
            if not fg_waiting:
                try:
                    new_nodes = self._reacquire_factory(self.desired_max_nodes, set(), False)
                except Exception:
                    new_nodes = []
                added = sum(1 for nn in new_nodes if self.attach_node(nn))
                if added > 0:
                    return added
            time.sleep(min(poll_sec, max(0.05, deadline - time.monotonic())))
        # Final bounded attempt after wait window
        new_nodes = self._reacquire_factory(self.desired_max_nodes, set(), True)
        return sum(1 for nn in new_nodes if self.attach_node(nn))

    def release_all_nodes(self) -> int:
        """Release all currently attached node leases while keeping this pool open for future `attach_node()` calls."""
        with self._close_lock:
            if self._closed:
                return 0
            nodes_to_release = list(self.nodes)
            self.nodes.clear()
        for node in nodes_to_release:
            self._release_single_node(node)
        return len(nodes_to_release)

    def attach_node(self, node: LeasedCudaNode) -> bool:
        """Attach a dynamically leased node into this pool's renewal and shutdown lifecycle."""
        with self._close_lock:
            if self._closed:
                return False
            if any(existing.node_id == node.node_id for existing in self.nodes):
                return False
            node.released = False
            node.draining = False
            node.renew_forced_drain = False
            self.nodes.append(node)
            if not node.local_coexec_only:
                ttl_val = int(node.ttl_seconds or DEFAULT_LEASE_TTL_SECONDS)
                self._renew_interval_sec = min(
                    self._renew_interval_sec,
                    min(DEFAULT_RENEW_INTERVAL_SEC, max(15.0, float(ttl_val) / 4.0)),
                )
            need_thread = (
                not self._stop_event.is_set()
                and (self._renew_thread is None or not self._renew_thread.is_alive())
            )
            if need_thread:
                self._renew_thread = threading.Thread(
                    target=self._renew_loop,
                    name="opl-fleet-cuda-lease-renew",
                    daemon=True,
                )
                self._renew_thread.start()
        with _ACTIVE_POOLS_LOCK:
            _ACTIVE_POOLS.add(self)
        _install_process_release_hooks()
        return True

    def close(self, *, fast_signal_path: bool = False) -> None:
        if fast_signal_path:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
            nodes_to_release = list(self.nodes)
            self.nodes.clear()
            _ACTIVE_POOLS.discard(self)
            for node in nodes_to_release:
                if not node.local_coexec_only and not node.released:
                    try:
                        _run_fleet_json(
                            [
                                "cap",
                                "release",
                                "--node",
                                node.node_id,
                                "--lease-id",
                                node.lease_id,
                                "--generation",
                                str(node.generation),
                                "--nonce",
                                node.nonce,
                                "--owner-task",
                                node.owner_task,
                            ],
                            timeout=4,
                        )
                    except Exception:
                        pass
                if node.local_lock_fh is not None:
                    try:
                        node.local_lock_fh.close()
                    except Exception:
                        pass
                    node.local_lock_fh = None
                node.keepawake_pid = None
            return

        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            nodes_to_release = list(self.nodes)
            self.nodes.clear()
        with _ACTIVE_POOLS_LOCK:
            _ACTIVE_POOLS.discard(self)
        self._stop_event.set()
        if self._renew_thread and self._renew_thread.is_alive():
            self._renew_thread.join(timeout=3.0)
        for node in nodes_to_release:
            if not node.released:
                self._release_single_node(node)


def _discover_cuda_candidates(nodes_meta: dict[str, Any], allow_wake: bool) -> tuple[list[dict[str, Any]], str]:
    snap = _read_cached_lease_snapshot()
    if snap is not None and nodes_meta:
        leases = snap.get("leases") or []
        raw = []
        for nid, meta in nodes_meta.items():
            if not isinstance(meta, dict) or not meta.get("approved"):
                continue
            labels = {str(x).lower() for x in (meta.get("labels") or [])}
            cw = meta.get("compute_workload") if isinstance(meta.get("compute_workload"), dict) else {}
            caps = {str(x).lower() for x in (cw.get("capabilities") or [])}
            if "cuda" in labels or "cuda_tts" in caps or ("gpu" in labels and "wsl" in labels):
                if not allow_wake and str(cw.get("offline_state") or "") == "sleeping":
                    continue
                if _lease_list_blocks_gpu_node(leases, nid):
                    continue
                prio = int(((meta.get("scheduling") or {}).get("priority")) or 500)
                raw.append({"node_id": nid, "score": prio})
        sel_err = ""
    else:
        rc, sel_payload, sel_err = _run_fleet_json(
            [
                "select",
                "--gpu-api",
                "cuda",
                "--shared-node",
                "--exclusive-tags",
                "gpu-exclusive",
                "--include-on-demand",
                *(["--include-wakeable"] if allow_wake else []),
            ],
            timeout=20,
        )
        raw = sel_payload.get("nodes") if rc == 0 and isinstance(sel_payload.get("nodes"), list) else []
    by_id: dict[str, dict[str, Any]] = {}
    for item in raw:
        if isinstance(item, dict) and item.get("node_id"):
            by_id[str(item["node_id"])] = dict(item)

    # Union approved Windows/WSL GPU nodes from registry when unleased so stale remote catalog `busy` snapshots never starve an idle GPU
    snap_leases = (snap.get("leases") or []) if snap is not None else []
    for nid, meta in nodes_meta.items():
        if not isinstance(meta, dict) or not meta.get("approved"):
            continue
        if snap is not None and _lease_list_blocks_gpu_node(snap_leases, nid):
            continue
        labels = {str(x).lower() for x in (meta.get("labels") or [])}
        if "cuda" in labels or ("gpu" in labels and "wsl" in labels):
            if nid not in by_id:
                prio = int(((meta.get("scheduling") or {}).get("priority")) or 500)
                by_id[nid] = {"node_id": nid, "score": prio}

    if os.environ.get("OPL_TTS_ENABLE_MPS_SPILLOVER", "1").strip() != "0" and os.environ.get("OPL_DISABLE_LOCAL_TTS_DAEMON", "0").strip() != "1":
        for nid, meta in nodes_meta.items():
            if not isinstance(meta, dict) or not meta.get("approved") or nid in by_id:
                continue
            cw = meta.get("compute_workload") if isinstance(meta.get("compute_workload"), dict) else {}
            caps = {str(x).lower() for x in (cw.get("capabilities") or [])}
            labels = {str(x).lower() for x in (meta.get("labels") or [])}
            if "mps_tts" in caps or ("mps" in labels and "macos" in labels):
                by_id[nid] = {"node_id": nid, "score": 180, "mps_spillover": True}
        if sys.platform == "darwin" and "local-mps" not in by_id and not any(v.get("mps_spillover") for v in by_id.values()):
            try:
                _load1 = float(os.getloadavg()[0])
            except Exception:
                _load1 = 0.0
            if _load1 < 10.0:
                by_id["local-mps"] = {"node_id": "local-mps", "score": 180, "mps_spillover": True}

    ordered = sorted(by_id.values(), key=lambda c: (-int(c.get("score") or 500), str(c.get("node_id") or "")))
    return ordered, sel_err


def acquire_cuda_pool(
    *,
    owner_prefix: str,
    local_worker_py: Path,
    local_anchor_wavs: dict[str, Path] | None = None,
    required_sub_engines: dict[str, str] | None = None,
    max_nodes: int = 2,
    priority: int = 450,
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    allow_wake: bool = True,
    wait_if_busy: bool = True,
    poll_seconds: float = 12.0,
    should_yield: Callable[[int], str | None] | None = None,
    on_wait: Callable[[str], None] | None = None,
    exclude_node_ids: set[str] | None = None,
) -> FleetCudaLeasePool:
    """Discover, safety-gate, wake if needed, and acquire up to `max_nodes` CUDA (+ optional MPS spillover) leases.

    SSOT v2.2 Hard Redline: Shared CUDA nodes strictly require a real `opl-fleet cap acquire` lease
    (one lease instance per shared CUDA card) and Fail-Closed on rejection or timeout.
    """
    anchors = local_anchor_wavs or {}
    excluded = set(exclude_node_ids or ())
    eff_shared_ttl = _effective_lease_ttl(ttl_seconds, shared_node=True)
    keepawake_sec = _effective_keepawake_seconds(ttl_seconds)
    while True:
        nodes_meta, routes_map = _load_fleet_registry_and_routes()
        candidates, sel_err = _discover_cuda_candidates(nodes_meta, allow_wake)
        if excluded:
            candidates = [c for c in candidates if str(c.get("node_id") or "").strip() not in excluded]

        if should_yield is not None:
            yield_reason = should_yield(len(candidates))
            if yield_reason:
                if on_wait:
                    on_wait(yield_reason)
                time.sleep(poll_seconds)
                continue

        leased: list[LeasedCudaNode] = []
        skip_reasons: list[str] = []
        gaming_flags: dict[str, Any] = {}
        if GAMING_YIELD_STATE_PATH.is_file():
            try:
                gaming_flags = json.loads(GAMING_YIELD_STATE_PATH.read_text(encoding="utf-8")) or {}
            except Exception:
                gaming_flags = {}

        try:
            # Millisecond-level pre-screen across all candidate LAN endpoints so we know immediately
            # whether at least one peer GPU is already awake before deciding whether WoL should block.
            screen_by_id: dict[str, tuple[bool, bool]] = {}
            for _c in candidates:
                _nid = str(_c.get("node_id") or "").strip()
                if _nid and not _c.get("mps_spillover"):
                    screen_by_id[_nid] = _fast_screen_lan_node(_nid, routes_map.get(_nid) or {})
            any_lan_peer_awake = any(is_up for _nid, (_has_s, is_up) in screen_by_id.items() if is_up and not gaming_flags.get(_nid))

            # Pre-probe awake non-gaming daemons once and sort healthy CUDA nodes by lowest utilization first.
            lease_snap = _read_cached_lease_snapshot()
            preprobed_daemons: dict[str, tuple[str | None, dict[str, Any]]] = {}
            for _c in candidates:
                _nid = str(_c.get("node_id") or "").strip()
                if not _nid:
                    continue
                _is_mps = bool(_c.get("mps_spillover"))
                _route = dict(routes_map.get(_nid) or {})
                _lan_ssh_cfg = str(_route.get("lan_ssh") or "").strip()
                if gaming_flags.get(_nid) is True or (_lan_ssh_cfg and gaming_flags.get(_lan_ssh_cfg) is True):
                    continue
                _has_s, _lan_up = screen_by_id.get(_nid, (False, True))
                if not (_has_s and not _lan_up):
                    preprobed_daemons[_nid] = _probe_tts_daemon(_nid, _route, timeout=3.5)

            def _candidate_sort_key(c_obj: dict[str, Any]) -> tuple[int, int, int, float, int, int, str]:
                _nid = str(c_obj.get("node_id") or "").strip()
                if bool(c_obj.get("mps_spillover")):
                    return (1, 0, 0, 0.0, 0, -int(c_obj.get("score") or 180), _nid)
                _d_url, _snap = preprobed_daemons.get(_nid, (None, {}))
                if _d_url and isinstance(_snap, dict) and "total_vram_mib" in _snap:
                    _fenced = bool(required_sub_engines and not sub_engines_satisfy(_snap.get("sub_engines"), required_sub_engines))
                    _temp_ok = int(_snap.get("temp_c") or 0) < MAX_GPU_TEMP_CELSIUS
                    _vram_ok = int(_snap.get("foreign_vram_mib") or 0) <= MAX_PREEXISTING_VRAM_MIB
                    _unleased = not (isinstance(lease_snap, dict) and _lease_list_blocks_gpu_node(lease_snap.get("leases") or [], _nid))
                    if not _fenced and _temp_ok and (_vram_ok or _unleased):
                        _raw_smax = _snap.get("streams_max")
                        _slot_cap = max(1, int(_raw_smax if _raw_smax is not None else (_snap.get("workers_max") or 2)))
                        _raw_sbusy = _snap.get("streams_busy")
                        _d_busy = int(_raw_sbusy if _raw_sbusy is not None else (_snap.get("workers_busy") or 0))
                        _fleet_slots = _count_fleet_active_slots(_nid, lease_snap)
                        _eff_busy = max(_d_busy, _count_held_daemon_slots(_nid, slot_cap=_slot_cap), _fleet_slots)
                        _saturated = 1 if _eff_busy >= _slot_cap else 0
                        _throttled = (1 if _snap.get("thermal_throttled") else 0) + (0 if _vram_ok else 1)
                        return (0, _saturated, _throttled, round(_eff_busy / float(_slot_cap), 4), _eff_busy, -int(c_obj.get("score") or 500), _nid)
                return (0, 2, 0, 2.0, 999, -int(c_obj.get("score") or 500), _nid)

            candidates = sorted(candidates, key=_candidate_sort_key)

            for cand in candidates:
                if len(leased) >= max(1, max_nodes):
                    break
                node_id = str(cand.get("node_id") or "").strip()
                if not node_id:
                    continue
                is_mps_spill = bool(cand.get("mps_spillover"))
                if is_mps_spill and leased and max_nodes <= 2:
                    # Keep 2-node CUDA batches purely on fast CUDA when at least one CUDA slot was already acquired;
                    # use MPS daemon strictly when CUDA slots are full/sleeping or when 3+ slots are requested.
                    continue
                route = dict(routes_map.get(node_id) or {})
                meta = nodes_meta.get(node_id) or {}
                lan_ssh_cfg = str(route.get("lan_ssh") or "").strip()

                if gaming_flags.get(node_id) is True or (lan_ssh_cfg and gaming_flags.get(lan_ssh_cfg) is True):
                    skip_reasons.append(f"{node_id}:gaming_yield_active")
                    continue

                has_lan_screen, lan_awake = screen_by_id.get(node_id, (False, True))
                woken = False
                early_keepawake_pid: str | None = None

                if not is_mps_spill and has_lan_screen and not lan_awake:
                    if not allow_wake or not route.get("power_control"):
                        skip_reasons.append(f"{node_id}:offline_fast_skip")
                        continue
                    has_other_awake = bool(leased) or any(
                        other_id != node_id and is_up and not gaming_flags.get(other_id)
                        for other_id, (_hs, is_up) in screen_by_id.items()
                    )
                    if has_other_awake:
                        # Non-blocking <1ms UDP WoL magic packet + instant spillover to online peer GPU!
                        if _wake_cooldown_ready(node_id):
                            _record_wake_attempt(node_id)
                            _send_nonblocking_wol_magic_packet(route)
                        skip_reasons.append(f"{node_id}:sleeping_fast_skip")
                        continue
                    if not _wake_cooldown_ready(node_id):
                        skip_reasons.append(f"{node_id}:wake_cooldown_fast_skip")
                        continue

                # Lock-Free Per-Slot Persistent Daemon Fast-Path (<5ms HTTP healthz, zero SSH inventory/lease bubble):
                # Activates when live opl-tts-daemon reports real GPU telemetry (`total_vram_mib` present).
                if is_mps_spill or not (has_lan_screen and not lan_awake):
                    if node_id in preprobed_daemons:
                        fast_d_url, fast_d_snap = preprobed_daemons[node_id]
                    else:
                        fast_d_url, fast_d_snap = _probe_tts_daemon(node_id, route, timeout=3.5)
                    if fast_d_url and isinstance(fast_d_snap, dict) and "total_vram_mib" in fast_d_snap:
                        if required_sub_engines and not sub_engines_satisfy(fast_d_snap.get("sub_engines"), required_sub_engines):
                            skip_reasons.append(f"{node_id}:version_fenced")
                            continue
                        if is_mps_spill and float(fast_d_snap.get("cpu_load1") or 0.0) >= 10.0:
                            skip_reasons.append(f"{node_id}:mps_yield_high_cpu_load")
                            continue
                        d_temp = int(fast_d_snap.get("temp_c") or 0)
                        d_foreign = int(fast_d_snap.get("foreign_vram_mib") or 0)
                        if d_temp >= MAX_GPU_TEMP_CELSIUS:
                            skip_reasons.append(f"{node_id}:gpu_temp_high({d_temp}C)")
                            continue
                        raw_smax = fast_d_snap.get("streams_max")
                        d_wmax = max(
                            1,
                            int(raw_smax if raw_smax is not None else (fast_d_snap.get("workers_max") or (1 if is_mps_spill else 2))),
                        )
                        slot_cap = d_wmax
                        raw_sbusy = fast_d_snap.get("streams_busy")
                        d_busy = int(raw_sbusy if raw_sbusy is not None else (fast_d_snap.get("workers_busy") or 0))
                        fleet_busy_now = _count_fleet_active_slots(node_id, lease_snap) if not is_mps_spill else 0
                        if not is_mps_spill and (fleet_busy_now >= 1 or d_busy >= slot_cap):
                            skip_reasons.append(f"{node_id}:fleet_slot_rejected")
                            continue

                        owner_task = f"{owner_prefix}-{uuid.uuid4().hex[:8]}"
                        dslot_fh: Any = None
                        if not is_mps_spill:
                            l_rc, l_pay, l_err = _run_fleet_json(
                                [
                                    "cap",
                                    "acquire",
                                    "tts.zh",
                                    "--node",
                                    node_id,
                                    "--on-busy",
                                    "reject",
                                    "--priority",
                                    str(priority),
                                    "--ttl",
                                    str(eff_shared_ttl),
                                    "--owner-task",
                                    owner_task,
                                    "--owner-pid",
                                    str(os.getpid()),
                                    "--include-on-demand",
                                ],
                                timeout=15,
                            )
                            lease_doc = (l_pay.get("lease") if isinstance(l_pay, dict) else None) or {}
                            lease_id_raw = str(lease_doc.get("lease_id") or "") if isinstance(lease_doc, dict) else ""
                            lease_nonce_raw = str(lease_doc.get("nonce") or "") if isinstance(lease_doc, dict) else ""
                            lease_gen_raw = lease_doc.get("generation") if isinstance(lease_doc, dict) else None
                            if l_rc != 0 or not lease_id_raw or not lease_nonce_raw or not isinstance(lease_gen_raw, int):
                                err_code = (
                                    str((l_pay or {}).get("error_code") or "")
                                    if isinstance(l_pay, dict)
                                    else ""
                                ).strip() or "fleet_slot_rejected"
                                skip_reasons.append(f"{node_id}:{err_code}")
                                continue
                            lease_id_eff = lease_id_raw
                            lease_gen_eff = int(lease_gen_raw)
                            lease_nonce_eff = lease_nonce_raw
                            local_coexec_only_eff = False
                            if d_foreign > MAX_PREEXISTING_VRAM_MIB:
                                if not (l_pay.get("evicted_services") if isinstance(l_pay, dict) else None):
                                    try_cooperative_comfy_vram_yield(node_id, route, lease_snap=lease_snap)
                                fast_d_url, fast_d_snap = _probe_tts_daemon(node_id, route, timeout=3.0)
                                d_foreign = int((fast_d_snap or {}).get("foreign_vram_mib") or 0)
                                if (not fast_d_url) or d_foreign > MAX_PREEXISTING_VRAM_MIB:
                                    _run_fleet_json(
                                        [
                                            "cap",
                                            "release",
                                            "--node",
                                            node_id,
                                            "--lease-id",
                                            lease_id_eff,
                                            "--generation",
                                            str(lease_gen_eff),
                                            "--nonce",
                                            lease_nonce_eff,
                                            "--owner-task",
                                            owner_task,
                                        ],
                                        timeout=10,
                                    )
                                    skip_reasons.append(f"{node_id}:gpu_vram_busy({d_foreign}MiB)")
                                    continue
                        else:
                            # Tier 0 Local Apple Silicon MPS spillover only (never shared CUDA nodes)
                            if d_foreign > MAX_PREEXISTING_VRAM_MIB:
                                skip_reasons.append(f"{node_id}:gpu_vram_busy({d_foreign}MiB)")
                                continue
                            dslot_fh = _try_acquire_daemon_slot_lock(node_id, slot_cap=slot_cap)
                            if dslot_fh is None:
                                skip_reasons.append(f"{node_id}:daemon_slots_full({slot_cap})")
                                continue
                            lease_id_eff = f"local-mps-{uuid.uuid4().hex[:8]}"
                            lease_gen_eff = 1
                            lease_nonce_eff = "mps"
                            local_coexec_only_eff = True

                        fast_ssh = (
                            "local"
                            if route.get("local") is True
                            else resolve_fast_ssh_alias(node_id, route)
                        )
                        try:
                            _sync_worker_and_anchors(fast_ssh, local_worker_py, anchors, daemon_health=fast_d_snap, daemon_url=fast_d_url)
                        except Exception as sync_exc:
                            if not local_coexec_only_eff:
                                _run_fleet_json(
                                    [
                                        "cap",
                                        "release",
                                        "--node",
                                        node_id,
                                        "--lease-id",
                                        lease_id_eff,
                                        "--generation",
                                        str(lease_gen_eff),
                                        "--nonce",
                                        lease_nonce_eff,
                                        "--owner-task",
                                        owner_task,
                                    ],
                                    timeout=10,
                                )
                            if dslot_fh is not None:
                                dslot_fh.close()
                            skip_reasons.append(f"{node_id}:anchor_sync_failed({str(sync_exc)[:40]})")
                            continue
                        gpu_name = str(fast_d_snap.get("gpu_name") or ("Apple Silicon MPS" if is_mps_spill else "CUDA GPU"))
                        vram_total_mib = int(fast_d_snap.get("total_vram_mib") or 0)
                        is_4090 = "4090" in gpu_name
                        is_24gb = (not is_mps_spill) and (is_4090 or ("3090" in gpu_name) or (vram_total_mib >= 22000))
                        raw_fmts = fast_d_snap.get("formats")
                        daemon_fmts = tuple(str(x).lower() for x in raw_fmts) if isinstance(raw_fmts, list) and raw_fmts else ("json", "tar")
                        base_w = 0.08 if is_mps_spill else (1.45 if is_4090 else (1.05 if is_24gb else 0.65))
                        eff_weight = base_w * (1.0 if d_busy == 0 else (0.72 if d_busy == 1 else 0.45))
                        leased.append(
                            LeasedCudaNode(
                                node_id=node_id,
                                ssh_alias=fast_ssh,
                                gpu_name=gpu_name,
                                score=int(cand.get("score") or 500),
                                lease_id=lease_id_eff,
                                generation=lease_gen_eff,
                                nonce=lease_nonce_eff,
                                owner_task=owner_task,
                                ttl_seconds=eff_shared_ttl,
                                woken=False,
                                max_shards=slot_cap,
                                weight=eff_weight,
                                keepawake_pid=None,
                                daemon_url=fast_d_url,
                                daemon_formats=daemon_fmts,
                                local_coexec_only=local_coexec_only_eff,
                                local_lock_fh=dslot_fh,
                            )
                        )
                        continue
                    if is_mps_spill:
                        skip_reasons.append(f"{node_id}:mps_daemon_offline")
                        continue

                local_lock_fh = _try_acquire_local_gpu_coexec_lock(node_id)
                if local_lock_fh is None:
                    skip_reasons.append(f"{node_id}:local_gpu_lane_active")
                    continue

                if has_lan_screen and not lan_awake:
                    _record_wake_attempt(node_id)
                    print(f"[FLEET CUDA] Waking sleeping CUDA node {node_id} via WoL (no online peer)...", flush=True)
                    w_rc, w_pay, w_err = _run_fleet_json(
                        ["power", "wake", node_id, "--wait", "45"],
                        timeout=55,
                    )
                    _FAST_LAN_SCREEN_CACHE.pop(node_id, None)
                    if w_rc != 0 or not w_pay.get("online", True):
                        local_lock_fh.close()
                        skip_reasons.append(f"{node_id}:wake_failed({w_err[:60]})")
                        continue
                    woken = True
                    ssh_alias = resolve_fast_ssh_alias(node_id, route)
                    early_keepawake_pid = _start_lease_keepawake(ssh_alias, keepawake_sec)
                else:
                    ssh_alias = resolve_fast_ssh_alias(node_id, route)
                    probe = _ssh_run(ssh_alias, "true", timeout=5, retries_on_255=1)
                    if probe.returncode != 0:
                        _FAST_LAN_SCREEN_CACHE[node_id] = (time.monotonic(), False)
                        if not allow_wake or not route.get("power_control") or any_lan_peer_awake:
                            if allow_wake and route.get("power_control") and _wake_cooldown_ready(node_id):
                                _record_wake_attempt(node_id)
                                _send_nonblocking_wol_magic_packet(route)
                            local_lock_fh.close()
                            skip_reasons.append(f"{node_id}:offline")
                            continue
                        if not _wake_cooldown_ready(node_id):
                            local_lock_fh.close()
                            skip_reasons.append(f"{node_id}:wake_cooldown_fast_skip")
                            continue
                        _record_wake_attempt(node_id)
                        print(f"[FLEET CUDA] Waking sleeping CUDA node {node_id} via WoL...", flush=True)
                        w_rc, w_pay, w_err = _run_fleet_json(
                            ["power", "wake", node_id, "--wait", "45"],
                            timeout=55,
                        )
                        if w_rc != 0 or not w_pay.get("online", True):
                            local_lock_fh.close()
                            skip_reasons.append(f"{node_id}:wake_failed({w_err[:60]})")
                            continue
                        woken = True
                        ssh_alias = resolve_fast_ssh_alias(node_id, route)
                        early_keepawake_pid = _start_lease_keepawake(ssh_alias, keepawake_sec)

                inv = _collect_live_remote_inventory(ssh_alias)
                if inv is not None:
                    sched = inv.get("scheduling") or {}
                    idle_s = sched.get("idle_seconds")
                    idle_thr = sched.get("idle_threshold_seconds") or ((meta.get("scheduling") or {}).get("idle_threshold_seconds")) or 900
                    allow_interactive_override = (
                        woken
                        or os.environ.get("OPL_FLEET_ALLOW_INTERACTIVE", "").strip() == "1"
                    )
                    is_user_active = (not allow_interactive_override) and (
                        sched.get("interactive_busy") is True
                        or (
                            isinstance(idle_s, (int, float))
                            and isinstance(idle_thr, (int, float))
                            and idle_thr > 0
                            and idle_s < idle_thr
                        )
                    )
                    if is_user_active:
                        _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                        local_lock_fh.close()
                        skip_reasons.append(
                            f"{node_id}:interactive_busy(idle={idle_s}s<{idle_thr}s)"
                        )
                        continue
                    if sched.get("thermal_ok") is False or sched.get("storage_ok") is False:
                        _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                        local_lock_fh.close()
                        skip_reasons.append(f"{node_id}:health_gate_failed")
                        continue
                    if _node_requires_cooling_software(meta):
                        spec_sw = inv.get("specialized_software") or []
                        fan_entries = [
                            s for s in spec_sw if isinstance(s, dict) and s.get("id") == "gpu-fan-management"
                        ]
                        if not fan_entries:
                            _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                            local_lock_fh.close()
                            skip_reasons.append(f"{node_id}:cooling_software_missing")
                            continue
                        if any(s.get("running") is False for s in fan_entries) and not any(
                            s.get("running") is True for s in fan_entries
                        ):
                            _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                            local_lock_fh.close()
                            skip_reasons.append(f"{node_id}:cooling_fancontrol_not_running")
                            continue

                gpu_ok, gpu_reason, gpu_info = _probe_remote_gpu_and_runtime(ssh_alias, node_id=node_id, route=route)
                if not gpu_ok:
                    _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                    local_lock_fh.close()
                    skip_reasons.append(f"{node_id}:{gpu_reason}")
                    continue

                owner_task = f"{owner_prefix}-{uuid.uuid4().hex[:8]}"
                acquire_args = [
                    "cap",
                    "acquire",
                    "tts.zh",
                    "--node",
                    node_id,
                    "--on-busy",
                    "reject",
                    "--priority",
                    str(priority),
                    "--ttl",
                    str(eff_shared_ttl),
                    "--owner-task",
                    owner_task,
                    "--owner-pid",
                    str(os.getpid()),
                    "--include-on-demand",
                ]
                l_rc, l_pay, l_err = _run_fleet_json(acquire_args, timeout=35)

                local_coexec_only = False
                if l_rc == 0:
                    lease_obj = (l_pay.get("lease") if isinstance(l_pay, dict) else None) or {}
                    lease_id = str(lease_obj.get("lease_id") or "")
                    nonce = str(lease_obj.get("nonce") or "")
                    gen = lease_obj.get("generation")
                    if not lease_id or not nonce or not isinstance(gen, int):
                        _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                        local_lock_fh.close()
                        skip_reasons.append(f"{node_id}:malformed_lease")
                        continue
                else:
                    # SSOT v2.2 Fail-Closed: never bypass Fleet GPU lease on shared CUDA nodes.
                    _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                    local_lock_fh.close()
                    err_code = (
                        str((l_pay or {}).get("error_code") or "")
                        if isinstance(l_pay, dict)
                        else ""
                    ).strip() or "lease_busy"
                    skip_reasons.append(f"{node_id}:{err_code}")
                    continue

                keepawake_pid = early_keepawake_pid or _start_lease_keepawake(
                    ssh_alias, keepawake_sec
                )
                gpu_name = str(gpu_info.get("gpu_name") or "CUDA GPU")
                vram_total_mib = int(gpu_info.get("vram_total_mib") or 0)
                is_4090 = "4090" in gpu_name
                is_24gb_dual_shard = is_4090 or ("3090" in gpu_name) or (vram_total_mib >= 22000)
                daemon_url, daemon_snap = (None, {}) if _node_requires_cooling_software(meta) else _probe_tts_daemon(node_id, route)
                raw_fmts = daemon_snap.get("formats") if isinstance(daemon_snap, dict) else None
                daemon_fmts = tuple(str(x).lower() for x in raw_fmts) if isinstance(raw_fmts, list) and raw_fmts else ("json", "tar")
                if daemon_url and isinstance(daemon_snap, dict):
                    raw_slow_smax = daemon_snap.get("streams_max")
                    d_wmax_slow = max(1, int(raw_slow_smax if raw_slow_smax is not None else (daemon_snap.get("workers_max") or 1)))
                else:
                    d_wmax_slow = 2 if is_24gb_dual_shard else 1
                node_handle = LeasedCudaNode(
                    node_id=node_id,
                    ssh_alias=ssh_alias,
                    gpu_name=gpu_name,
                    score=int(cand.get("score") or 500),
                    lease_id=lease_id,
                    generation=gen,
                    nonce=nonce,
                    owner_task=owner_task,
                    ttl_seconds=eff_shared_ttl,
                    woken=woken,
                    max_shards=d_wmax_slow,
                    weight=1.40 if is_4090 else (1.00 if is_24gb_dual_shard else 0.65),
                    keepawake_pid=keepawake_pid,
                    daemon_url=daemon_url,
                    daemon_formats=daemon_fmts,
                    local_coexec_only=local_coexec_only,
                    local_lock_fh=local_lock_fh,
                )
                try:
                    _sync_worker_and_anchors(ssh_alias, local_worker_py, anchors, daemon_health=daemon_snap, daemon_url=daemon_url)
                except Exception as sync_exc:
                    if not local_coexec_only:
                        _run_fleet_json(
                            [
                                "cap",
                                "release",
                                "--node",
                                node_id,
                                "--lease-id",
                                lease_id,
                                "--generation",
                                str(gen),
                                "--nonce",
                                nonce,
                                "--owner-task",
                                owner_task,
                            ],
                            timeout=15,
                        )
                    local_lock_fh.close()
                    _stop_lease_keepawake(ssh_alias, keepawake_pid)
                    skip_reasons.append(f"{node_id}:anchor_sync_failed({str(sync_exc)[:40]})")
                    continue

                leased.append(node_handle)

            if leased:
                summary = ", ".join(
                    f"{n.node_id}({n.gpu_name}, lease={n.lease_id[:10]}, shards<={n.max_shards})"
                    for n in leased
                )
                print(f"[FLEET CUDA LEASED] Active pool ({len(leased)} GPU node(s)): {summary}", flush=True)
                pool_obj = FleetCudaLeasePool(leased, desired_max_nodes=max(1, max_nodes))

                def _reacq(count: int, skip_ids: set[str], wait_flag: bool) -> list[LeasedCudaNode]:
                    sub = acquire_cuda_pool(
                        owner_prefix=owner_prefix,
                        local_worker_py=local_worker_py,
                        local_anchor_wavs=anchors,
                        required_sub_engines=required_sub_engines,
                        max_nodes=max(1, int(count)),
                        priority=priority,
                        ttl_seconds=ttl_seconds,
                        allow_wake=False,
                        wait_if_busy=wait_flag,
                        poll_seconds=min(poll_seconds, 0.5),
                        exclude_node_ids=skip_ids,
                    )
                    picked = list(sub.nodes)
                    sub.nodes.clear()
                    sub._closed = True
                    with _ACTIVE_POOLS_LOCK:
                        _ACTIVE_POOLS.discard(sub)
                    return picked

                pool_obj._reacquire_factory = _reacq
                return pool_obj
        except Exception:
            for n in leased:
                if not n.local_coexec_only:
                    _run_fleet_json(
                        [
                            "cap",
                            "release",
                            "--node",
                            n.node_id,
                            "--lease-id",
                            n.lease_id,
                            "--generation",
                            str(n.generation),
                            "--nonce",
                            n.nonce,
                            "--owner-task",
                            n.owner_task,
                        ],
                        timeout=15,
                    )
                if n.local_lock_fh is not None:
                    try:
                        n.local_lock_fh.close()
                    except Exception:
                        pass
                _stop_lease_keepawake(n.ssh_alias, n.keepawake_pid)
            raise

        reason_summary = ", ".join(skip_reasons) if skip_reasons else (sel_err[:100] or "all_cuda_leases_busy")
        if not wait_if_busy:
            raise RuntimeError(f"No OPL Fleet CUDA nodes currently available ({reason_summary})")
        eff_poll = min(poll_seconds, 1.8) if "daemon_slots_full" in reason_summary else poll_seconds
        if on_wait:
            on_wait(f"waiting_for_fleet_cuda_lease ({reason_summary})")
        print(f"[FLEET CUDA QUEUE] All CUDA nodes busy/gated ({reason_summary}); polling in {eff_poll:.1f}s...", flush=True)
        time.sleep(eff_poll)


def prehydrate_remote_wave_wavs(wave_slug: str, dest_dir: Path) -> int:
    """Pull any previously synthesized WAVs for `wave_slug` from currently online Fleet CUDA hosts."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    nodes_meta, routes_map = _load_fleet_registry_and_routes()
    remote_dir = f"{REMOTE_TTS_ROOT}/runs/{wave_slug}"
    pulled = 0
    for node_id, meta in nodes_meta.items():
        if not isinstance(meta, dict) or not meta.get("approved"):
            continue
        labels = {str(x).lower() for x in (meta.get("labels") or [])}
        if "cuda" not in labels and "gpu" not in labels:
            continue
        route = routes_map.get(node_id) or {}
        if route.get("local") is True:
            continue
        lan_host = str(route.get("lan_host") or "").strip()
        port_raw = route.get("lan_probe_port") or (route.get("power_control") or {}).get("lan_probe_port") or 22
        port = int(port_raw) if isinstance(port_raw, int) and 1 <= port_raw <= 65535 else 22
        if lan_host and not _tcp_reachable(lan_host, port, 0.5):
            continue
        ssh_alias = resolve_fast_ssh_alias(node_id, route)
        if _ssh_run(ssh_alias, f"test -d {remote_dir}", timeout=5).returncode != 0:
            continue
        tar_cmd = f"cd {remote_dir} && ls *.wav >/dev/null 2>&1 && tar -czf - *.wav"
        cp = _ssh_run(ssh_alias, tar_cmd, timeout=90)
        if cp.returncode == 0 and cp.stdout:
            with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
                tf.write(cp.stdout)
                tar_path = Path(tf.name)
            try:
                subprocess.run(["tar", "-xzf", str(tar_path), "-C", str(dest_dir)], check=False)
            finally:
                tar_path.unlink(missing_ok=True)
    for wav in dest_dir.glob("*.wav"):
        if wav.stat().st_size >= 1024:
            pulled += 1
    return pulled


def dispatch_episode_buckets_across_pool(
    *,
    pool: FleetCudaLeasePool,
    wave_slug: str,
    episode_groups: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
    remote_wav_mapper: Callable[[str | None], str | None],
    download_dir: Path,
    shard_timeout_sec: int = 3600,
    required_sub_engines: dict[str, str] | None = None,
    state_hub_lease_id: str | None = None,
    state_hub_campaign_id: str | None = None,
) -> dict[str, Any]:
    """Partition whole-episode buckets proportionally across leased CUDA GPUs and synthesize concurrently.

    `episode_groups`: list of `(voice_style_id, episode_template_settings, episode_beat_items)`.
    Whole episodes are kept contiguous inside a single worker shard so 4D cross-sentence acoustic
    continuity is strictly preserved.
    """
    import v3_batch_lease_gate as _v3_gate

    _v3_gate.enforce_v3_lease_for_batch(
        scope="cuda_tts",
        episode_count=max(1, len(episode_groups)),
        episode_tag=str(wave_slug or "cuda_wave"),
        lease_id=state_hub_lease_id,
        campaign_id=state_hub_campaign_id,
        allow_campaign_driver=True,
    )
    if not pool.nodes:
        raise RuntimeError("FleetCudaLeasePool has no active nodes")
    download_dir.mkdir(parents=True, exist_ok=True)
    remote_dir = f"{REMOTE_TTS_ROOT}/runs/{wave_slug}"

    initial_nodes = sorted(pool.nodes, key=lambda n: (-n.weight, -n.score, n.node_id))
    unique_styles: dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]] = {}
    for v_style, ep_set, beat_items in episode_groups:
        if beat_items:
            unique_styles.setdefault(v_style, []).append((ep_set, beat_items))

    atomic_shards: list[tuple[int, dict[str, Any], list[dict[str, Any]]]] = []
    shard_seq = 0
    if (
        len(initial_nodes) == 1
        and len(unique_styles) >= max(2, int(initial_nodes[0].max_shards))
        and all(len(items) <= 2 for _vs, _es, items in episode_groups)
    ):
        for _v_style, style_eps in unique_styles.items():
            merged_items = [it for _es, items in style_eps for it in items]
            if merged_items:
                atomic_shards.append((shard_seq, style_eps[0][0], merged_items))
                shard_seq += 1
    else:
        # Keep every single episode contiguous inside 1 atomic shard (3-15s boundary for elastic auto-yield)
        for _v_style, ep_set, beat_items in episode_groups:
            if beat_items:
                atomic_shards.append((shard_seq, ep_set, list(beat_items)))
                shard_seq += 1

    with tempfile.TemporaryDirectory(prefix=f"{wave_slug}_fleet_cuda_") as tmp_stage_str:
        tmp_stage = Path(tmp_stage_str)
        def _try_daemon_shard(
            node: LeasedCudaNode,
            s_idx: int,
            payload_doc: dict[str, Any],
            url_override: str | None = None,
        ) -> dict[str, Any] | None:
            eff_url = (url_override or node.daemon_url or "").rstrip("/")
            if not eff_url:
                return None
            import http.client
            import io
            import tarfile
            import urllib.parse

            class _KeepAliveHTTPConnection(http.client.HTTPConnection):
                def connect(self) -> None:
                    super().connect()
                    if self.sock is not None:
                        try:
                            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                            if hasattr(socket, "TCP_KEEPALIVE"):
                                self.sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPALIVE"), 20)
                            elif hasattr(socket, "TCP_KEEPIDLE"):
                                self.sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPIDLE"), 20)
                            if hasattr(socket, "TCP_KEEPINTVL"):
                                self.sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPINTVL"), 10)
                            if hasattr(socket, "TCP_KEEPCNT"):
                                self.sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPCNT"), 6)
                        except OSError:
                            pass

            p = urllib.parse.urlparse(eff_url)
            body = json.dumps(payload_doc, ensure_ascii=False).encode("utf-8")
            req_fmt = select_daemon_wire_format(eff_url, node.daemon_formats)
            conn: http.client.HTTPConnection | None = None
            t_d0 = time.perf_counter()
            try:
                conn_cls = _KeepAliveHTTPConnection if isinstance(http.client.HTTPConnection, type) else http.client.HTTPConnection
                conn = conn_cls(p.hostname or "127.0.0.1", p.port or 18940, timeout=shard_timeout_sec)
                conn.request(
                    "POST",
                    f"/synthesize-shard?format={req_fmt}",
                    body=body,
                    headers=_tts_auth_headers({"Content-Type": "application/json", "Content-Length": str(len(body)), "Connection": "close"}),
                )
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status != 200 or not raw:
                    err_snip = raw[:200].decode("utf-8", errors="replace").strip().replace("\n", " ") if raw else ""
                    print(f"[FLEET CUDA DAEMON FALLBACK] {node.node_id} shard_{s_idx} status={resp.status} detail={err_snip!r}; falling back to SSH", flush=True)
                    return None
                flac_members: list[tuple[str, bytes]] = []
                with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
                    for member in tf.getmembers():
                        if not member.isfile() or "/" in member.name or ".." in member.name:
                            continue
                        if member.name.lower().endswith(".flac"):
                            fh = tf.extractfile(member)
                            if fh is not None:
                                flac_members.append((Path(member.name).stem, fh.read()))
                        else:
                            tf.extract(member, path=download_dir, filter="data")
                if flac_members:
                    import _opl_audio_codec as _audio_codec

                    def _dec_one(item: tuple[str, bytes]) -> None:
                        stem, fbytes = item
                        _audio_codec.flac_bytes_to_wav_file(fbytes, download_dir / f"{stem}.wav")

                    with cf.ThreadPoolExecutor(max_workers=min(4, len(flac_members))) as dec_pool:
                        list(dec_pool.map(_dec_one, flac_members))
                dur = round(time.perf_counter() - t_d0, 2)
                rec_raw = resp.getheader("x-opl-tts-receipt") or ""
                rec_info = {}
                if rec_raw:
                    try:
                        rec_info = json.loads(urllib.parse.unquote(rec_raw))
                    except Exception:
                        rec_info = {}
                wire_mib = len(raw) / (1024**2)
                raw_wav_b = int(rec_info.get("raw_wav_bytes") or 0)
                ratio_txt = f" ({100.0 * (1.0 - len(raw) / raw_wav_b):.0f}% smaller)" if raw_wav_b > 0 else ""
                wt = rec_info.get("wave_timings") if isinstance(rec_info.get("wave_timings"), dict) else {}
                wt_txt = (
                    f", wave0={wt.get('wave0_s')}s res={wt.get('rescue_s')}s({wt.get('rescue_beats_n')}) "
                    f"pre={wt.get('pre_rescue_s')}s({wt.get('pre_rescue_beats_n')}) "
                    f"fd={wt.get('fast_depth_mode')}"
                    if wt
                    else ""
                )
                print(
                    f"[FLEET CUDA DAEMON DONE] {node.node_id} ({node.gpu_name}) -> shard_{s_idx} ok "
                    f"({len(payload_doc['beats'])} sub-segments in {dur:.1f}s, rtf={rec_info.get('rtf')}, "
                    f"wire={wire_mib:.2f}MiB {rec_info.get('audio_codec', req_fmt)}{ratio_txt}, "
                    f"cache_hit={rec_info.get('prompt_cache_hit')}, spawned={rec_info.get('worker_spawned')}{wt_txt})",
                    flush=True,
                )
                return {
                    "node_id": node.node_id,
                    "gpu_name": node.gpu_name,
                    "shard_index": s_idx,
                    "segments": len(payload_doc["beats"]),
                    "seconds": dur,
                    "wire_bytes": len(raw),
                    "transport": "tts_daemon_http",
                    "receipt": rec_info,
                }
            except Exception as exc:
                print(f"[FLEET CUDA DAEMON FALLBACK] {node.node_id} shard_{s_idx} {exc!r}; falling back to SSH", flush=True)
                return None
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        daemon_payloads: dict[int, dict[str, Any]] = {}
        for s_idx, tmpl_set, sh_items in atomic_shards:
            patched_items = [{**it, "output": f"{remote_dir}/{it['key']}.wav"} for it in sh_items]
            remote_settings: dict[str, Any] = {
                **tmpl_set,
                "device": "cuda",
                "runtime_root": REMOTE_TTS_ROOT,
                "model_root": REMOTE_MODEL_ROOT,
                "reference": remote_wav_mapper(tmpl_set.get("reference"))
                or f"{REMOTE_TTS_ROOT}/anchors/breeze_dr_mie_02_explainer_clean.wav",
            }
            if tmpl_set.get("prompt_wav_path"):
                remote_settings["prompt_wav_path"] = remote_wav_mapper(tmpl_set["prompt_wav_path"])
            payload_doc = {
                **remote_settings,
                **({"required_sub_engines": dict(required_sub_engines)} if required_sub_engines else {}),
                "beats": patched_items,
            }
            daemon_payloads[s_idx] = payload_doc

        def _salvage_completed_remote_wavs(node: LeasedCudaNode) -> set[str]:
            if node.ssh_alias in ("local", "127.0.0.1"):
                return {w.stem for w in download_dir.glob("*.wav") if w.stat().st_size >= 1024}
            cp_t = _ssh_run(node.ssh_alias, f"cd {remote_dir} 2>/dev/null && ls *.wav >/dev/null 2>&1 && tar -czf - *.wav", timeout=60)
            if cp_t.returncode == 0 and cp_t.stdout:
                with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
                    tf.write(cp_t.stdout)
                    tp = Path(tf.name)
                try:
                    subprocess.run(["tar", "-xzf", str(tp), "-C", str(download_dir)], check=False)
                finally:
                    tp.unlink(missing_ok=True)
            return {w.stem for w in download_dir.glob("*.wav") if w.stat().st_size >= 1024}

        def _exec_remote_shard_bounded(node: LeasedCudaNode, s_idx: int, sh_items: list[dict[str, Any]]) -> dict[str, Any]:
            if node.daemon_url:
                nid_l = node.node_id.lower()
                tun_port = 18941 if ("workstation" in nid_l or "4090" in nid_l) else (18942 if ("nuc" in nid_l or "3090" in nid_l) else 0)
                tun_url = f"{'ht' + 'tp'}://127.0.0.1:{tun_port}" if (tun_port and _tcp_reachable("127.0.0.1", tun_port, 0.25)) else None
                cur_payload = dict(daemon_payloads[s_idx])
                for _d_att in range(1, 4):
                    if _d_att >= 2:
                        have_keys = _salvage_completed_remote_wavs(node)
                        rem_beats = [b for b in (cur_payload.get("beats") or []) if str(b.get("key") or "") not in have_keys]
                        if not rem_beats:
                            print(
                                f"[FLEET CUDA DAEMON SALVAGED] {node.node_id} shard_{s_idx}: all {len(sh_items)} WAVs already completed on remote host!",
                                flush=True,
                            )
                            return {
                                "node_id": node.node_id,
                                "gpu_name": node.gpu_name,
                                "shard_index": s_idx,
                                "segments": len(sh_items),
                                "seconds": 0.1,
                                "transport": "tts_daemon_http",
                            }
                        cur_payload = {**cur_payload, "beats": rem_beats}
                    use_url = tun_url if (_d_att >= 2 and tun_url) else node.daemon_url
                    print(
                        f"[FLEET CUDA DAEMON START] {node.node_id} ({node.gpu_name}) <- shard_{s_idx} ({len(cur_payload.get('beats') or [])} sub-segments, att={_d_att})",
                        flush=True,
                    )
                    d_res = _try_daemon_shard(node, s_idx, cur_payload, url_override=use_url)
                    if d_res is not None:
                        return d_res
                    if _d_att < 3:
                        time.sleep(2.0 * _d_att)
                have_final = _salvage_completed_remote_wavs(node)
                if all(str(b.get("key") or "") in have_final for b in (daemon_payloads[s_idx].get("beats") or [])):
                    return {
                        "node_id": node.node_id,
                        "gpu_name": node.gpu_name,
                        "shard_index": s_idx,
                        "segments": len(sh_items),
                        "seconds": 0.1,
                        "transport": "tts_daemon_http",
                    }
                if str(node.lease_id).startswith(("daemon-slot-", "local-mps-")):
                    raise RuntimeError(
                        f"opl-tts-daemon HTTP failed after 3 attempts on {node.node_id} ({node.daemon_url}); refusing unguarded SSH --job fallback"
                    )

            _ssh_run(node.ssh_alias, f"mkdir -p {remote_dir}", timeout=15)
            job_file = tmp_stage / f"job_shard_{node.node_id}_{s_idx}.json"
            job_file.write_text(json.dumps(daemon_payloads[s_idx], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for _scp_att in range(1, 4):
                scp_cp = subprocess.run(
                    ["scp", "-q", "-o", "ControlMaster=no", str(job_file), f"{node.ssh_alias}:{remote_dir}/job_shard_{s_idx}.json"],
                    env=_fleet_env(),
                    timeout=60,
                    check=False,
                )
                if scp_cp.returncode == 0:
                    break
                if _scp_att == 3:
                    scp_cp.check_returncode()
                time.sleep(0.3 * _scp_att)

            t_s0 = time.perf_counter()
            print(
                f"[FLEET CUDA START] {node.node_id} ({node.gpu_name}) <- shard_{s_idx} ({len(sh_items)} sub-segments)",
                flush=True,
            )
            cmd = (
                f"cd {REMOTE_TTS_ROOT} && "
                f"(PS_BIN={WSL_PS_BIN}; [ -x \"$PS_BIN\" ] || PS_BIN=$(command -v powershell.exe 2>/dev/null || true); "
                "if [ -n \"$PS_BIN\" ]; then "
                "\"$PS_BIN\" -NoProfile -WindowStyle Hidden -Command "
                "\"Add-Type -MemberDefinition '[DllImport(\\\"kernel32.dll\\\")] public static extern uint SetThreadExecutionState(uint f);' "
                "-Name P -Namespace W; for ($i=0; $i -lt 120; $i++) { [W.P]::SetThreadExecutionState(0x80000001) | Out-Null; Start-Sleep -Seconds 30 }\" "
                ">/dev/null 2>&1 & INH_PID=$!; trap 'kill $INH_PID 2>/dev/null || true' EXIT; fi; "
                f"./.venv/bin/python tts_worker.py --job {remote_dir}/job_shard_{s_idx}.json)"
            )
            cp: subprocess.CompletedProcess[str] | None = None
            for _ssh_att in range(1, 4):
                cp = subprocess.run(
                    [
                        "ssh",
                        "-o",
                        "BatchMode=yes",
                        "-o",
                        "ControlMaster=no",
                        "-o",
                        "ServerAliveInterval=15",
                        "-o",
                        "ServerAliveCountMax=4",
                        node.ssh_alias,
                        cmd,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=shard_timeout_sec,
                    env=_fleet_env(),
                    check=False,
                )
                if cp.returncode != 255 or _ssh_att == 3:
                    break
                time.sleep(0.35 * _ssh_att)
            assert cp is not None
            if cp.returncode != 0:
                raise RuntimeError(
                    f"Fleet CUDA shard_{s_idx} failed on {node.node_id} ({node.gpu_name}):\n{cp.stdout[-2000:]}\n{cp.stderr[-2000:]}"
                )
            dur = round(time.perf_counter() - t_s0, 2)
            print(
                f"[FLEET CUDA DONE] {node.node_id} ({node.gpu_name}) -> shard_{s_idx} ok ({len(sh_items)} sub-segments in {dur:.1f}s)",
                flush=True,
            )
            return {
                "node_id": node.node_id,
                "gpu_name": node.gpu_name,
                "shard_index": s_idx,
                "segments": len(sh_items),
                "seconds": dur,
                "transport": "ssh_tts_worker",
            }

        shard_receipts: list[dict[str, Any]] = []
        ever_used_nodes: dict[str, LeasedCudaNode] = {}
        pending_q: deque[tuple[int, dict[str, Any], list[dict[str, Any]]]] = deque(atomic_shards)
        sched_lock = threading.Lock()

        def _run_one_shard(node: LeasedCudaNode, s_idx: int, sh_items: list[dict[str, Any]]) -> dict[str, Any]:
            try:
                return _exec_remote_shard_bounded(node, s_idx, sh_items)
            finally:
                with sched_lock:
                    node.inflight_shards = max(0, node.inflight_shards - 1)
                pool.check_and_apply_yield_directives()

        max_pool_threads = max(2, sum(max(1, int(n.max_shards)) for n in initial_nodes) + 2)
        inflight_futs: dict[cf.Future[dict[str, Any]], LeasedCudaNode] = {}
        with cf.ThreadPoolExecutor(max_workers=max_pool_threads) as executor:
            while pending_q or inflight_futs:
                pool.check_and_apply_yield_directives()
                if (
                    len(pending_q) >= 1
                    and (len(pending_q) + len(inflight_futs)) >= 2
                    and len(pool.active_cuda_nodes()) < pool.desired_max_nodes
                ):
                    pool.try_reexpand_pool()

                dispatched_any = False
                with sched_lock:
                    candidates_now = sorted(
                        [n for n in pool.nodes if not n.released and not n.draining],
                        key=lambda n: (
                            n.inflight_shards / max(1.0, float(n.max_shards)),
                            -float(n.weight),
                            -int(n.score),
                            n.node_id,
                        ),
                    )
                    for cand_node in candidates_now:
                        while pending_q and cand_node.inflight_shards < max(1, int(cand_node.max_shards)):
                            s_idx, _tset, sh_items = pending_q.popleft()
                            cand_node.inflight_shards += 1
                            ever_used_nodes[cand_node.node_id] = cand_node
                            fut = executor.submit(_run_one_shard, cand_node, s_idx, sh_items)
                            inflight_futs[fut] = cand_node
                            dispatched_any = True

                if inflight_futs:
                    done_set, _ = cf.wait(list(inflight_futs.keys()), timeout=0.25, return_when=cf.FIRST_COMPLETED)
                    for dfut in done_set:
                        inflight_futs.pop(dfut, None)
                        shard_receipts.append(dfut.result())
                    continue

                if pending_q and not dispatched_any:
                    # All previously held cards drained/yielded (`single_card_turn_yield`); pause 1 turn & re-acquire.
                    reacquired = pool.reacquire_after_turn_yield()
                    if reacquired <= 0 and not pool.nodes:
                        raise RuntimeError(
                            "FleetCudaLeasePool yielded sole GPU card and could not re-acquire within turn-yield budget"
                        )

        ssh_fallback_node_ids = {r["node_id"] for r in shard_receipts if r.get("transport") != "tts_daemon_http"}
        for node_id_used, node in ever_used_nodes.items():
            if node_id_used not in ssh_fallback_node_ids:
                continue
            tar_cmd = f"cd {remote_dir} && tar -czf - *.wav"
            cp = _ssh_run(node.ssh_alias, tar_cmd, timeout=180)
            if cp.returncode != 0 or not cp.stdout:
                raise RuntimeError(f"Failed to retrieve synthesized WAV archive from {node.node_id}")
            tar_file = tmp_stage / f"{node.node_id}_wavs.tar.gz"
            tar_file.write_bytes(cp.stdout)
            subprocess.run(["tar", "-xzf", str(tar_file), "-C", str(download_dir)], check=True)

    return {
        "wave_slug": wave_slug,
        "nodes_used": [
            {"node_id": n.node_id, "gpu_name": n.gpu_name, "lease_id": n.lease_id, "woken": n.woken}
            for n in ever_used_nodes.values()
        ],
        "yield_events": list(pool.yield_events),
        "shards": sorted(shard_receipts, key=lambda r: r["shard_index"]),
    }


def stream_episodes_dag(
    episodes: list[Any],
    *,
    voice_stage_fn: Callable[[Any], Any],
    render_seal_stage_fn: Callable[[Any, Any], Any],
    max_voice_workers: int = 4,
    max_render_workers: int = 9,
    max_inflight_queue: int = 12,
    fail_fast: bool = False,
    state_hub_lease_id: str | None = None,
    state_hub_campaign_id: str | None = None,
) -> dict[str, Any]:
    """Bounded async single-episode streaming DAG executor (Std 2.5 SSOT Pillar 1 §二.3).

    Eliminates batch barriers between S2/S3 (CUDA+MPS VoxCPM2 synthesis + One-Take continuity splice)
    and S4/S5/S6 (9-13 slot `opl-renderd` CAS fanout + 50-pt QA + NAS .248 seal):
    the millisecond ANY single episode finishes `voice_stage_fn`, it is pushed into a bounded
    backpressure queue and picked up immediately by `render_seal_stage_fn` while the next episode
    enters an idle CUDA/MPS voice slot.
    """
    import queue as _q
    import v3_batch_lease_gate as _v3_gate

    if not episodes:
        return {"total": 0, "completed": [], "errors": []}

    _v3_gate.enforce_v3_lease_for_batch(
        scope="episodes_dag",
        episode_count=len(episodes),
        episode_tag=repr(episodes[0])[:120],
        lease_id=state_hub_lease_id,
        campaign_id=state_hub_campaign_id,
        allow_campaign_driver=True,
    )

    v_workers = max(1, min(int(max_voice_workers), len(episodes)))
    r_workers = max(1, int(max_render_workers))
    ready_q: _q.Queue[tuple[int, Any, Any] | None] = _q.Queue(maxsize=max(1, int(max_inflight_queue)))
    abort_ev = threading.Event()
    results_lock = threading.Lock()
    completed: list[tuple[int, Any]] = []
    errors: list[dict[str, Any]] = []

    def _voice_one(indexed_ep: tuple[int, Any]) -> None:
        idx, ep = indexed_ep
        if abort_ev.is_set():
            return
        try:
            voiced_ctx = voice_stage_fn(ep)
            while not abort_ev.is_set():
                try:
                    ready_q.put((idx, ep, voiced_ctx), timeout=0.25)
                    return
                except _q.Full:
                    continue
        except BaseException as exc:
            with results_lock:
                errors.append({"index": idx, "stage": "voice_s2_s3", "episode": repr(ep)[:160], "error": repr(exc)})
            if fail_fast:
                abort_ev.set()

    def _producer_driver() -> None:
        try:
            with cf.ThreadPoolExecutor(max_workers=v_workers, thread_name_prefix="opl-dag-voice") as v_pool:
                futs = [v_pool.submit(_voice_one, (i, ep)) for i, ep in enumerate(episodes)]
                for f in cf.as_completed(futs):
                    f.result()
        finally:
            for _ in range(r_workers):
                ready_q.put(None)

    def _render_consumer() -> None:
        while True:
            item = ready_q.get()
            try:
                if item is None:
                    return
                idx, ep, voiced_ctx = item
                if abort_ev.is_set():
                    continue
                try:
                    sealed_res = render_seal_stage_fn(ep, voiced_ctx)
                    with results_lock:
                        completed.append((idx, sealed_res))
                except BaseException as exc:
                    with results_lock:
                        errors.append({"index": idx, "stage": "render_seal_s4_s6", "episode": repr(ep)[:160], "error": repr(exc)})
                    if fail_fast:
                        abort_ev.set()
            finally:
                ready_q.task_done()

    prod_t = threading.Thread(target=_producer_driver, name="opl-dag-voice-driver", daemon=True)
    prod_t.start()
    cons_threads = [
        threading.Thread(target=_render_consumer, name=f"opl-dag-render-{i}", daemon=True)
        for i in range(r_workers)
    ]
    for t in cons_threads:
        t.start()
    prod_t.join()
    for t in cons_threads:
        t.join()

    completed.sort(key=lambda pair: pair[0])
    return {
        "total": len(episodes),
        "completed": [res for _idx, res in completed],
        "errors": errors,
    }
