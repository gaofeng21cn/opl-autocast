#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OPL Fleet Dynamic Multi-CUDA Pool Dispatcher for VoxCPM2 Narration Synthesis.

Replaces hardcoded single-node SSH + local `/tmp` GPU lock routing with OPL Fleet
Lease v3 (`gpu-exclusive`) dynamic multi-host discovery, on-demand WoL wake, cooling &
gaming occupancy governance, automatic worker/reference anchor SHA-256 sync, and
episode-contiguous multi-GPU parallel sharding (e.g. RTX 4090 + RTX 3090).
"""

from __future__ import annotations

import concurrent.futures as cf
import getpass
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_DEFAULT_REMOTE_USER = (os.environ.get("OPL_REMOTE_SSH_USER") or getpass.getuser()).strip() or "opl"
REMOTE_VOXCPM_ROOT = (
    os.environ.get("OPL_REMOTE_VOXCPM_ROOT", "").strip()
    or f"/home/{_DEFAULT_REMOTE_USER}/ai/voxcpm-remote"
)
REMOTE_MODEL_ROOT = f"{REMOTE_VOXCPM_ROOT}/models/VoxCPM2"
MAX_GPU_TEMP_CELSIUS = 82
MAX_PREEXISTING_VRAM_MIB = 6144


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _opl_fleet_bin() -> str:
    explicit = os.environ.get("OPL_FLEET_BIN", "").strip()
    candidates = [
        *( [Path(explicit).expanduser()] if explicit else [] ),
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
    cp = subprocess.run(
        [_opl_fleet_bin(), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_fleet_env(),
        check=False,
    )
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


def resolve_fast_ssh_alias(node_id: str, route: dict[str, Any]) -> str:
    lan_host = str(route.get("lan_host") or "").strip()
    lan_ssh = str(route.get("lan_ssh") or "").strip()
    default_ssh = str(route.get("ssh") or node_id).strip()
    port_raw = route.get("lan_probe_port") or (route.get("power_control") or {}).get("lan_probe_port") or 22
    port = int(port_raw) if isinstance(port_raw, int) and 1 <= port_raw <= 65535 else 22
    if lan_host and lan_ssh and _tcp_reachable(lan_host, port, 0.75):
        return lan_ssh
    return default_ssh


def _ssh_run(
    ssh_alias: str,
    command: str,
    *,
    timeout: int = 30,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=3",
        "-T",
        ssh_alias,
        command,
    ]
    try:
        return subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            env=_fleet_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, b"", b"ssh_timeout")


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


def _probe_remote_gpu_and_runtime(ssh_alias: str) -> tuple[bool, str, dict[str, Any]]:
    probe_py = (
        "import json, pathlib, subprocess\n"
        f"root = pathlib.Path({REMOTE_VOXCPM_ROOT!r})\n"
        "venv_py = root / '.venv/bin/python'\n"
        "model_sf = root / 'models/VoxCPM2/model.safetensors'\n"
        "worker_py = root / 'voxcpm_worker.py'\n"
        "if not (venv_py.is_file() and model_sf.is_file() and worker_py.is_file()):\n"
        "    print(json.dumps({'ok': False, 'reason': 'voxcpm_runtime_missing'}))\n"
        "    raise SystemExit(0)\n"
        "smi = subprocess.run(['nvidia-smi', '--query-gpu=name,temperature.gpu,memory.used,memory.total', '--format=csv,noheader,nounits'], capture_output=True, text=True)\n"
        "if smi.returncode != 0 or not smi.stdout.strip():\n"
        "    print(json.dumps({'ok': False, 'reason': 'nvidia_smi_unavailable'}))\n"
        "    raise SystemExit(0)\n"
        "parts = [p.strip() for p in smi.stdout.splitlines()[0].split(',')]\n"
        "pg = subprocess.run(['pgrep', '-af', 'voxcpm_worker.py'], capture_output=True, text=True)\n"
        "workers = [ln for ln in pg.stdout.splitlines() if 'voxcpm_worker.py' in ln and 'pgrep' not in ln]\n"
        "print(json.dumps({\n"
        "    'ok': True,\n"
        "    'gpu_name': parts[0],\n"
        "    'temp_c': int(float(parts[1])) if len(parts) > 1 and parts[1].replace('.','',1).isdigit() else 0,\n"
        "    'vram_used_mib': int(float(parts[2])) if len(parts) > 2 and parts[2].replace('.','',1).isdigit() else 0,\n"
        "    'vram_total_mib': int(float(parts[3])) if len(parts) > 3 and parts[3].replace('.','',1).isdigit() else 0,\n"
        "    'active_voxcpm_workers': len(workers),\n"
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
    if int(info.get("temp_c") or 0) >= MAX_GPU_TEMP_CELSIUS:
        return False, f"gpu_temp_high({info.get('temp_c')}C)", info
    if int(info.get("active_voxcpm_workers") or 0) > 0:
        return False, f"unleased_voxcpm_worker_active({info.get('active_voxcpm_workers')})", info
    if int(info.get("vram_used_mib") or 0) > MAX_PREEXISTING_VRAM_MIB:
        return False, f"gpu_vram_busy({info.get('vram_used_mib')}MiB)", info
    return True, "ok", info


def _sync_worker_and_anchors(
    ssh_alias: str,
    local_worker_py: Path,
    local_anchor_wavs: dict[str, Path],
) -> None:
    expected: dict[str, tuple[Path, str]] = {
        f"{REMOTE_VOXCPM_ROOT}/voxcpm_worker.py": (local_worker_py, _sha256_file(local_worker_py)),
    }
    for remote_path, local_path in local_anchor_wavs.items():
        if local_path.is_file():
            expected[remote_path] = (local_path, _sha256_file(local_path))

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

    for remote_path, (local_path, digest) in expected.items():
        if remote_hashes.get(remote_path) == digest:
            continue
        subprocess.run(
            ["scp", "-q", str(local_path), f"{ssh_alias}:{remote_path}"],
            env=_fleet_env(),
            timeout=60,
            check=True,
        )


WSL_PS_BIN = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def _start_lease_keepawake(ssh_alias: str, max_seconds: int = 3900) -> str | None:
    """Hold Windows ES_SYSTEM_REQUIRED (display stays dark) while an OPL Fleet CUDA lease is active."""
    bounded = max(120, min(int(max_seconds), 7200))
    cmd = (
        f"PS_BIN={WSL_PS_BIN}; [ -x \"$PS_BIN\" ] || PS_BIN=$(command -v powershell.exe 2>/dev/null || true); "
        "if [ -n \"$PS_BIN\" ]; then "
        "nohup \"$PS_BIN\" -NoProfile -WindowStyle Hidden -Command "
        "\"Add-Type -MemberDefinition '[DllImport(\\\"kernel32.dll\\\")] public static extern uint SetThreadExecutionState(uint f);' "
        f"-Name P -Namespace W; [W.P]::SetThreadExecutionState(0x80000001) | Out-Null; Start-Sleep -Seconds {bounded}\" "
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
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class FleetCudaLeasePool:
    """Context-managed multi-node OPL Fleet Lease v3 (`gpu-exclusive`) pool with background renewal."""

    def __init__(self, nodes: list[LeasedCudaNode], renew_interval_sec: float = 120.0) -> None:
        self.nodes = nodes
        self._renew_interval_sec = renew_interval_sec
        self._stop_event = threading.Event()
        self._renew_thread: threading.Thread | None = None

    def __enter__(self) -> "FleetCudaLeasePool":
        if self.nodes:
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
            for node in list(self.nodes):
                with node._lock:
                    rc, payload, _ = _run_fleet_json(
                        [
                            "lease",
                            "renew",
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
                    if rc == 0:
                        lease_obj = payload.get("lease") or {}
                        next_gen = lease_obj.get("generation")
                        if isinstance(next_gen, int):
                            node.generation = next_gen
                        next_nonce = lease_obj.get("nonce")
                        if isinstance(next_nonce, str) and next_nonce:
                            node.nonce = next_nonce

    def close(self) -> None:
        self._stop_event.set()
        if self._renew_thread and self._renew_thread.is_alive():
            self._renew_thread.join(timeout=3.0)
        for node in list(self.nodes):
            with node._lock:
                _run_fleet_json(
                    [
                        "lease",
                        "release",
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
                    timeout=15,
                )
                _stop_lease_keepawake(node.ssh_alias, node.keepawake_pid)
                node.keepawake_pid = None
        self.nodes.clear()


def acquire_cuda_pool(
    *,
    owner_prefix: str,
    local_worker_py: Path,
    local_anchor_wavs: dict[str, Path] | None = None,
    max_nodes: int = 2,
    priority: int = 450,
    ttl_seconds: int = 3600,
    allow_wake: bool = True,
    wait_if_busy: bool = True,
    poll_seconds: float = 12.0,
    should_yield: Callable[[int], str | None] | None = None,
    on_wait: Callable[[str], None] | None = None,
) -> FleetCudaLeasePool:
    """Discover, safety-gate, wake if needed, and acquire up to `max_nodes` CUDA `gpu-exclusive` leases."""
    anchors = local_anchor_wavs or {}
    while True:
        nodes_meta, routes_map = _load_fleet_registry_and_routes()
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
        candidates = sel_payload.get("nodes") if rc == 0 and isinstance(sel_payload.get("nodes"), list) else []

        if should_yield is not None:
            yield_reason = should_yield(len(candidates))
            if yield_reason:
                if on_wait:
                    on_wait(yield_reason)
                time.sleep(poll_seconds)
                continue

        leased: list[LeasedCudaNode] = []
        skip_reasons: list[str] = []

        try:
            for cand in candidates:
                if len(leased) >= max(1, max_nodes):
                    break
                node_id = str(cand.get("node_id") or "").strip()
                if not node_id:
                    continue
                route = routes_map.get(node_id) or {}
                meta = nodes_meta.get(node_id) or {}
                ssh_alias = resolve_fast_ssh_alias(node_id, route)

                probe = _ssh_run(ssh_alias, "true", timeout=8)
                woken = False
                early_keepawake_pid: str | None = None
                if probe.returncode != 0:
                    if not allow_wake or not route.get("power_control"):
                        skip_reasons.append(f"{node_id}:offline")
                        continue
                    print(f"[FLEET CUDA] Waking sleeping CUDA node {node_id} via WoL...", flush=True)
                    w_rc, w_pay, w_err = _run_fleet_json(
                        ["power", "wake", node_id, "--wait", "90", "--json"],
                        timeout=110,
                    )
                    if w_rc != 0 or not w_pay.get("online", True):
                        skip_reasons.append(f"{node_id}:wake_failed({w_err[:60]})")
                        continue
                    woken = True
                    ssh_alias = resolve_fast_ssh_alias(node_id, route)
                    # Pin Windows ES_SYSTEM_REQUIRED immediately upon WoL wake so 60-120s unattended sleep cannot fire
                    early_keepawake_pid = _start_lease_keepawake(ssh_alias, ttl_seconds + 300)

                inv = _collect_live_remote_inventory(ssh_alias)
                if inv is not None:
                    sched = inv.get("scheduling") or {}
                    idle_s = sched.get("idle_seconds")
                    idle_thr = sched.get("idle_threshold_seconds")
                    is_user_active = sched.get("interactive_busy") is True or (
                        isinstance(idle_s, (int, float))
                        and isinstance(idle_thr, (int, float))
                        and idle_thr > 0
                        and idle_s < idle_thr
                    )
                    if is_user_active:
                        _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                        skip_reasons.append(
                            f"{node_id}:interactive_busy(idle={idle_s}s<{idle_thr}s)"
                        )
                        continue
                    if sched.get("thermal_ok") is False or sched.get("storage_ok") is False:
                        _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                        skip_reasons.append(f"{node_id}:health_gate_failed")
                        continue
                    if _node_requires_cooling_software(meta):
                        spec_sw = inv.get("specialized_software") or []
                        fan_entries = [
                            s for s in spec_sw if isinstance(s, dict) and s.get("id") == "gpu-fan-management"
                        ]
                        if not fan_entries:
                            _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                            skip_reasons.append(f"{node_id}:cooling_software_missing")
                            continue
                        if any(s.get("running") is False for s in fan_entries) and not any(
                            s.get("running") is True for s in fan_entries
                        ):
                            _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                            skip_reasons.append(f"{node_id}:cooling_fancontrol_not_running")
                            continue

                gpu_ok, gpu_reason, gpu_info = _probe_remote_gpu_and_runtime(ssh_alias)
                if not gpu_ok:
                    _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                    skip_reasons.append(f"{node_id}:{gpu_reason}")
                    continue

                owner_task = f"{owner_prefix}-{uuid.uuid4().hex[:8]}"
                l_rc, l_pay, l_err = _run_fleet_json(
                    [
                        "lease",
                        "acquire",
                        node_id,
                        "--owner-task",
                        owner_task,
                        "--owner-thread",
                        owner_task,
                        "--owner-run",
                        owner_task,
                        "--workload-class",
                        "job",
                        "--priority",
                        str(priority),
                        "--shared-node",
                        "--slots",
                        "1",
                        "--exclusive-tags",
                        "gpu-exclusive",
                        "--ttl-seconds",
                        str(ttl_seconds),
                        "--allow-drifted",
                        "--allow-interactive",
                    ],
                    timeout=35,
                )
                if l_rc != 0:
                    _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                    skip_reasons.append(f"{node_id}:lease_busy")
                    continue

                lease_obj = l_pay.get("lease") or {}
                lease_id = str(lease_obj.get("lease_id") or "")
                nonce = str(lease_obj.get("nonce") or "")
                gen = lease_obj.get("generation")
                if not lease_id or not nonce or not isinstance(gen, int):
                    _stop_lease_keepawake(ssh_alias, early_keepawake_pid)
                    skip_reasons.append(f"{node_id}:malformed_lease")
                    continue

                keepawake_pid = early_keepawake_pid or _start_lease_keepawake(
                    ssh_alias, ttl_seconds + 300
                )
                gpu_name = str(gpu_info.get("gpu_name") or "CUDA GPU")
                is_4090 = "4090" in gpu_name
                node_handle = LeasedCudaNode(
                    node_id=node_id,
                    ssh_alias=ssh_alias,
                    gpu_name=gpu_name,
                    score=int(cand.get("score") or 500),
                    lease_id=lease_id,
                    generation=gen,
                    nonce=nonce,
                    owner_task=owner_task,
                    ttl_seconds=ttl_seconds,
                    woken=woken,
                    max_shards=2 if is_4090 else 1,
                    weight=1.45 if is_4090 else 1.0,
                    keepawake_pid=keepawake_pid,
                )
                try:
                    _sync_worker_and_anchors(ssh_alias, local_worker_py, anchors)
                except Exception as sync_exc:
                    _run_fleet_json(
                        [
                            "lease",
                            "release",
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
                    _stop_lease_keepawake(ssh_alias, keepawake_pid)
                    skip_reasons.append(f"{node_id}:anchor_sync_failed({str(sync_exc)[:40]})")
                    continue

                leased.append(node_handle)

            if leased:
                summary = ", ".join(
                    f"{n.node_id}({n.gpu_name}, lease={n.lease_id[:8]}, shards<={n.max_shards})"
                    for n in leased
                )
                print(f"[FLEET CUDA LEASED] Active pool ({len(leased)} GPU node(s)): {summary}", flush=True)
                return FleetCudaLeasePool(leased)
        except Exception:
            for n in leased:
                _run_fleet_json(
                    [
                        "lease",
                        "release",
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
                _stop_lease_keepawake(n.ssh_alias, n.keepawake_pid)
            raise

        reason_summary = ", ".join(skip_reasons) if skip_reasons else (sel_err[:100] or "all_cuda_leases_busy")
        if not wait_if_busy:
            raise RuntimeError(f"No OPL Fleet CUDA nodes currently available ({reason_summary})")
        if on_wait:
            on_wait(f"waiting_for_fleet_cuda_lease ({reason_summary})")
        print(f"[FLEET CUDA QUEUE] All CUDA nodes busy/gated ({reason_summary}); polling in {poll_seconds:.0f}s...", flush=True)
        time.sleep(poll_seconds)


def prehydrate_remote_wave_wavs(wave_slug: str, dest_dir: Path) -> int:
    """Pull any previously synthesized WAVs for `wave_slug` from currently online Fleet CUDA hosts."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    nodes_meta, routes_map = _load_fleet_registry_and_routes()
    remote_dir = f"{REMOTE_VOXCPM_ROOT}/runs/{wave_slug}"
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
        tar_cmd = f"cd {remote_dir} && ls *.wav >/dev/null 2>&1 && tar -cf - *.wav"
        cp = _ssh_run(ssh_alias, tar_cmd, timeout=90)
        if cp.returncode == 0 and cp.stdout:
            with tempfile.NamedTemporaryFile(suffix=".tar", delete=False) as tf:
                tf.write(cp.stdout)
                tar_path = Path(tf.name)
            try:
                subprocess.run(["tar", "-xf", str(tar_path), "-C", str(dest_dir)], check=False)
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
) -> dict[str, Any]:
    """Partition whole-episode buckets proportionally across leased CUDA GPUs and synthesize concurrently.

    `episode_groups`: list of `(voice_style_id, episode_template_settings, episode_beat_items)`.
    Whole episodes are kept contiguous inside a single worker shard so 4D cross-sentence acoustic
    continuity is strictly preserved.
    """
    if not pool.nodes:
        raise RuntimeError("FleetCudaLeasePool has no active nodes")
    download_dir.mkdir(parents=True, exist_ok=True)
    remote_dir = f"{REMOTE_VOXCPM_ROOT}/runs/{wave_slug}"

    # Assign whole-episode groups to leased nodes via weighted greedy load balancing
    ordered_nodes = sorted(pool.nodes, key=lambda n: (-n.weight, -n.score, n.node_id))
    assigned_by_node: dict[str, list[tuple[str, dict[str, Any], list[dict[str, Any]]]]] = {
        n.node_id: [] for n in ordered_nodes
    }
    weighted_load: dict[str, float] = {n.node_id: 0.0 for n in ordered_nodes}

    # Sort episode groups largest-first for balanced multi-GPU makespan while preserving per-episode beat order
    indexed_groups = list(enumerate(episode_groups))
    indexed_groups.sort(key=lambda item: (-len(item[1][2]), item[0]))
    for _orig_idx, grp in indexed_groups:
        target_node = min(
            ordered_nodes,
            key=lambda n: (weighted_load[n.node_id] / max(0.1, n.weight), len(assigned_by_node[n.node_id])),
        )
        assigned_by_node[target_node.node_id].append(grp)
        weighted_load[target_node.node_id] += float(max(1, len(grp[2])))

    active_nodes = [n for n in ordered_nodes if assigned_by_node[n.node_id]]
    shard_tasks: list[tuple[LeasedCudaNode, int, dict[str, Any], list[dict[str, Any]]]] = []
    shard_seq = 0

    for node in active_nodes:
        node_eps = assigned_by_node[node.node_id]
        by_style: dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]] = {}
        for v_style, ep_set, beat_items in node_eps:
            by_style.setdefault(v_style, []).append((ep_set, beat_items))

        for _v_style, style_eps in by_style.items():
            tmpl_settings = style_eps[0][0]
            if node.max_shards <= 1 or len(style_eps) == 1:
                merged_items = [it for _es, items in style_eps for it in items]
                if merged_items:
                    shard_tasks.append((node, shard_seq, tmpl_settings, merged_items))
                    shard_seq += 1
            else:
                mid = (len(style_eps) + 1) // 2
                sh_a = [it for _es, items in style_eps[:mid] for it in items]
                sh_b = [it for _es, items in style_eps[mid:] for it in items]
                if sh_a:
                    shard_tasks.append((node, shard_seq, tmpl_settings, sh_a))
                    shard_seq += 1
                if sh_b:
                    shard_tasks.append((node, shard_seq, tmpl_settings, sh_b))
                    shard_seq += 1

    with tempfile.TemporaryDirectory(prefix=f"{wave_slug}_fleet_cuda_") as tmp_stage_str:
        tmp_stage = Path(tmp_stage_str)
        for node in active_nodes:
            cp = _ssh_run(node.ssh_alias, f"mkdir -p {remote_dir}", timeout=15)
            if cp.returncode != 0:
                raise RuntimeError(f"Failed to create remote run dir on {node.node_id}: {cp.stderr.decode('utf-8', 'replace')}")

        for node, s_idx, tmpl_set, sh_items in shard_tasks:
            patched_items = [{**it, "output": f"{remote_dir}/{it['key']}.wav"} for it in sh_items]
            remote_settings: dict[str, Any] = {
                **tmpl_set,
                "device": "cuda",
                "runtime_root": REMOTE_VOXCPM_ROOT,
                "model_root": REMOTE_MODEL_ROOT,
                "reference": remote_wav_mapper(tmpl_set.get("reference"))
                or f"{REMOTE_VOXCPM_ROOT}/voice_reference_prosody_v2.wav",
            }
            if tmpl_set.get("prompt_wav_path"):
                remote_settings["prompt_wav_path"] = remote_wav_mapper(tmpl_set["prompt_wav_path"])
            job_file = tmp_stage / f"job_shard_{node.node_id}_{s_idx}.json"
            job_file.write_text(
                json.dumps({**remote_settings, "beats": patched_items}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["scp", "-q", str(job_file), f"{node.ssh_alias}:{remote_dir}/job_shard_{s_idx}.json"],
                env=_fleet_env(),
                timeout=60,
                check=True,
            )

        def _exec_remote_shard(task: tuple[LeasedCudaNode, int, dict[str, Any], list[dict[str, Any]]]) -> dict[str, Any]:
            node, s_idx, _tset, sh_items = task
            t_s0 = time.perf_counter()
            print(
                f"[FLEET CUDA START] {node.node_id} ({node.gpu_name}) <- shard_{s_idx} ({len(sh_items)} sub-segments)",
                flush=True,
            )
            # Hold Windows ES_SYSTEM_REQUIRED inhibitor via WSLInterop only while voxcpm_worker runs
            cmd = (
                f"cd {REMOTE_VOXCPM_ROOT} && "
                f"(PS_BIN={WSL_PS_BIN}; [ -x \"$PS_BIN\" ] || PS_BIN=$(command -v powershell.exe 2>/dev/null || true); "
                "if [ -n \"$PS_BIN\" ]; then "
                "\"$PS_BIN\" -NoProfile -WindowStyle Hidden -Command "
                "\"Add-Type -MemberDefinition '[DllImport(\\\"kernel32.dll\\\")] public static extern uint SetThreadExecutionState(uint f);' "
                "-Name P -Namespace W; [W.P]::SetThreadExecutionState(0x80000001) | Out-Null; Start-Sleep -Seconds 3600\" "
                ">/dev/null 2>&1 & INH_PID=$!; trap 'kill $INH_PID 2>/dev/null || true' EXIT; fi; "
                f"./.venv/bin/python voxcpm_worker.py --job {remote_dir}/job_shard_{s_idx}.json)"
            )
            cp = subprocess.run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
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
            }

        shard_receipts: list[dict[str, Any]] = []
        with cf.ThreadPoolExecutor(max_workers=max(1, len(shard_tasks))) as executor:
            futures = [executor.submit(_exec_remote_shard, t) for t in shard_tasks]
            for fut in cf.as_completed(futures):
                shard_receipts.append(fut.result())

        # Stream synthesized WAVs back from each participating node via tar over SSH
        for node in active_nodes:
            tar_cmd = f"cd {remote_dir} && tar -cf - *.wav"
            cp = _ssh_run(node.ssh_alias, tar_cmd, timeout=180)
            if cp.returncode != 0 or not cp.stdout:
                raise RuntimeError(f"Failed to retrieve synthesized WAV archive from {node.node_id}")
            tar_file = tmp_stage / f"{node.node_id}_wavs.tar"
            tar_file.write_bytes(cp.stdout)
            subprocess.run(["tar", "-xf", str(tar_file), "-C", str(download_dir)], check=True)

    return {
        "wave_slug": wave_slug,
        "nodes_used": [
            {"node_id": n.node_id, "gpu_name": n.gpu_name, "lease_id": n.lease_id, "woken": n.woken}
            for n in active_nodes
        ],
        "shards": sorted(shard_receipts, key=lambda r: r["shard_index"]),
    }
