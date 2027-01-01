#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thin Node Execution Proxy for OPL AutoCast Narration Synthesis (`V4-WP1`).
Driven directly by `resource_grant.node_id` allocated atomically by `opl-state-hub` (`:18950`).
Eliminates duplicate Lease v3 (`opl-fleet lease`), cooperative `/tmp/*.lock` slot files,
ComfyUI VRAM cooperative yield, and multi-card turn-yield state machines.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT
import concurrent.futures as cf
from dataclasses import dataclass, field
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import queue as _q
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.parse
import opl_tts_client
_DEFAULT_REMOTE_USER = (_v4_cfg_get('remote_ssh_user', None) or getpass.getuser()).strip() or 'opl'
REMOTE_TTS_ROOT = _v4_cfg_get('remote_tts_root', '').strip() or f'/home/{_DEFAULT_REMOTE_USER}/ai/breeze-tts-prod'
REMOTE_MODEL_ROOT = f'{REMOTE_TTS_ROOT}/checkpoints/Breeze-TTS-2'
DEFAULT_LEASE_TTL_SECONDS = 240
MAX_GPU_TEMP_CELSIUS = 82
MAX_PREEXISTING_VRAM_MIB = 3072
_ANCHOR_SYNC_LOCK = threading.Lock()
_ANCHOR_SYNC_CACHE: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
_ROUTES_CACHE: dict[tuple[str, int], tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]] = {}
RUNTIME_SYNC_MODULES: tuple[str, ...] = (
    'tts_worker.py', 'tts_engine_plugins.py', 'voxcpm_plugin_worker.py', 'voxcpm_plugin_backends.py',
    'chatterbox_plugin_worker.py', 'tts_daemon.py', 'tts_backends.py', 'breeze_fast_depth.py', 'breeze_fast_backbone.py',
    'polyglot_seedvc.py', 'breeze_homophone_compiler.py', 'mandarin_pronunciation_ssot.json', 'brand_rules.py', 'brand_pronunciation_gate.py',
    '_opl_audio_codec.py', 'chinese_prosody_lexicon.py', 'narration_text_guard.py', 'compliance_pack_loader.py',
    'opl_tts_client.py', 'one_take_continuity.py', 'voice_noise_guard.py', 'conlang_proxies.json',
    'workbench_core/__init__.py', 'workbench_core/node_config.py', 'workbench_core/native_exec.py',
)

def select_daemon_wire_format(daemon_url: str, daemon_formats: tuple[str, ...] | None) -> str:
    fmts = {str(x).lower() for x in daemon_formats or ()}
    allow_lan_raw = _v4_cfg_get('tts_lan_raw_tar', '1').strip() != '0'
    try:
        host = (urllib.parse.urlparse(str(daemon_url or '')).hostname or '').strip().lower()
    except Exception:
        host = ''
    is_lan = False
    if host in ('localhost', '127.0.0.1', '::1') or host.endswith('.local'):
        is_lan = True
    elif host:
        try:
            ip_obj = ipaddress.ip_address(host)
            is_cgnat = ip_obj.version == 4 and ip_obj.packed[0] == 100 and (64 <= ip_obj.packed[1] <= 127)
            is_lan = bool(ip_obj.is_loopback or (ip_obj.version == 4 and ip_obj.is_private and (not is_cgnat)))
        except ValueError:
            is_lan = False
    if allow_lan_raw and is_lan and (not fmts or 'tar' in fmts): return 'tar'
    return 'tar-flac' if 'tar-flac' in fmts else 'tar'

def parse_semver_tuple(raw: Any) -> tuple[int, int, int]:
    nums = [int(x) for x in re.findall('\\d+', str(raw or '0.0.0'))[:3]]
    return (nums[0] if len(nums) > 0 else 0, nums[1] if len(nums) > 1 else 0, nums[2] if len(nums) > 2 else 0)

def sub_engines_satisfy(have: dict[str, Any] | None, required: dict[str, Any] | None) -> bool:
    if not isinstance(required, dict) or not required: return True
    return False if not isinstance(have, dict) or not have else all(not ((eng := str(k or '').strip()) and (rv := str(v or '').strip())) or ((hv := have.get(eng, have.get(eng.split(':', 1)[0]) if ':' in eng else None)) and parse_semver_tuple(hv) >= parse_semver_tuple(rv)) for k, v in required.items())

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()

def _opl_fleet_bin() -> str | None:
    cand = shutil.which('opl-fleet')
    if cand: return cand
    fb = Path.home() / '.local' / 'bin' / 'opl-fleet'
    return str(fb) if fb.is_file() else None

def _fleet_env() -> dict[str, str]:
    env = os.environ.copy()
    env['PATH'] = f"/opt/homebrew/bin:/usr/local/bin:{env.get('PATH', '/usr/bin:/bin')}"
    return env

def _run_fleet_json(args: list[str], timeout: float=15.0) -> tuple[int, dict[str, Any], str]:
    fleet_bin = _opl_fleet_bin()
    if not fleet_bin: return (-1, {}, 'opl_fleet_missing')
    try:
        cp = subprocess.run([fleet_bin, *args, '--json'], capture_output=True, text=True, timeout=max(1.0, float(timeout)), env=_fleet_env(), check=False)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return (-1, {}, f'{type(exc).__name__}:{exc}')
    raw = (cp.stdout or '').strip()
    if not raw: return (cp.returncode, {}, (cp.stderr or '').strip())
    try:
        doc = json.loads(raw)
        return (cp.returncode, doc if isinstance(doc, dict) else {}, (cp.stderr or '').strip())
    except ValueError:
        return (cp.returncode, {}, (cp.stderr or raw)[:240])

def _load_fleet_registry_and_routes() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    routes: dict[str, dict[str, Any]] = {}
    nodes: dict[str, dict[str, Any]] = {}
    raw_map = _v4_cfg_get('tts_daemon_map', '').strip()
    if raw_map:
        try:
            doc = json.loads(raw_map)
            if isinstance(doc, dict):
                for nid, val in doc.items():
                    urls = [str(x) for x in val] if isinstance(val, list) else [str(val)]
                    routes[str(nid)] = {'tts_daemon_urls': urls}
                    nodes[str(nid)] = {'node_id': str(nid)}
        except ValueError:
            pass
    for rk in ('content_root', 'matrix_data_root', 'matrix_repo_root'):
        rval = str(_v4_cfg_get(rk, '') or '').strip()
        fp = (Path(rval).expanduser() / 'config' / 'fleet.yaml') if rval else None
        if fp is None or not fp.is_file(): continue
        try:
            ck = (str(fp), int(fp.stat().st_mtime_ns))
            if ck in _ROUTES_CACHE:
                cn, cr = _ROUTES_CACHE[ck]
                for nid, rdoc in cr.items(): routes.setdefault(nid, dict(rdoc)); nodes.setdefault(nid, dict(cn[nid]))
                break
            raw_txt = fp.read_text(encoding='utf-8')
            fdoc = (__import__('yaml').safe_load(raw_txt) if not raw_txt.lstrip().startswith('{') else json.loads(raw_txt)) or {}
        except Exception: continue
        raw_nodes = sorted([nd for nd in (fdoc.get('nodes') or []) if isinstance(nd, dict) and nd.get('tts_endpoints')], key=lambda nd: (0 if 'nvenc' in str(nd.get('encoder') or '').lower() else 1, str(nd.get('node_id') or '')))
        pn, pr = {}, {}
        for nd in raw_nodes:
            nid, urls = str(nd.get('node_id') or '').strip(), [str(e).strip() if '://' in str(e) else f'http://{str(e).strip()}' for e in (nd.get('tts_endpoints') or []) if str(e).strip()]
            if not nid or not urls: continue
            is_loc, aliases = any(u.split('://', 1)[-1].startswith(('127.0.0.1:', 'localhost:')) for u in urls), [str(a).strip() for a in (nd.get('aliases') or []) if str(a).strip()]
            rdoc: dict[str, Any] = {'tts_daemon_urls': urls, 'local': is_loc, **({'lan_ssh_alias': aliases[0]} if aliases and not is_loc else {}), **({'workload_role': str(nd['workload_role']).strip()} if nd.get('workload_role') else {}), **({'pinned_backends': [str(x).strip().lower() for x in nd['pinned_backends'] if str(x).strip()]} if isinstance(nd.get('pinned_backends'), list) else {})}
            pr[nid] = rdoc; pn[nid] = {'node_id': nid, **rdoc}; routes.setdefault(nid, dict(rdoc)); nodes.setdefault(nid, dict(pn[nid]))
        if pr: _ROUTES_CACHE.clear(); _ROUTES_CACHE[ck] = (pn, pr); break
    if not routes:
        rc, payload, _ = _run_fleet_json(['routes'], timeout=4.0)
        if rc == 0 and isinstance(payload.get('routes'), dict):
            for nid, rdoc in payload['routes'].items():
                if isinstance(rdoc, dict): routes.setdefault(str(nid), rdoc); nodes.setdefault(str(nid), {'node_id': str(nid), **rdoc})
    if not routes and str(_v4_cfg_get('tts_api_url', '') or '').strip():
        routes['local'] = {'tts_daemon_urls': [str(_v4_cfg_get('tts_api_url')).strip()], 'local': True}; nodes['local'] = {'node_id': 'local', **routes['local']}
    return (nodes, routes)

def resolve_fast_ssh_alias(node_id: str, route: dict[str, Any] | None=None) -> str:
    if isinstance(route, dict):
        if route.get('local') is True: return 'local'
        alias = str(route.get('lan_ssh_alias') or route.get('lan_ssh') or route.get('ssh_alias') or route.get('ssh') or '').strip()
        if alias: return alias
    nid = (node_id or '').strip().lower()
    if nid in ('local', 'local-mps', '127.0.0.1', 'localhost'): return 'local'
    return node_id.strip() or 'local'

def _ssh_run(ssh_alias: str, remote_cmd: str, *, timeout: float=20.0, input_bytes: bytes | None=None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=4', ssh_alias, remote_cmd], input=input_bytes, capture_output=True, timeout=max(2.0, float(timeout)), env=_fleet_env(), check=False)

def _tts_auth_headers(extra: dict[str, str] | None=None) -> dict[str, str]:
    return opl_tts_client.build_tts_auth_headers(extra)

def _default_daemon_urls(node_id: str, route: dict[str, Any] | None=None) -> list[str]:
    urls: list[str] = []
    override = _v4_cfg_get('tts_daemon_map', '').strip()
    if override:
        try:
            doc = json.loads(override)
            val = doc.get(node_id)
            if val:
                urls.extend(val if isinstance(val, list) else [str(val)])
        except ValueError:
            pass
    if isinstance(route, dict):
        single = str(route.get('tts_daemon_url') or route.get('voxcpm_daemon_url') or '').strip()
        if single:
            urls.append(single)
        multi = route.get('tts_daemon_urls') or route.get('voxcpm_daemon_urls')
        if isinstance(multi, list):
            urls.extend((str(x).strip() for x in multi if str(x).strip()))
        lan_host = str(route.get('lan_host') or '').strip()
        if lan_host:
            urls.append(f'http://{lan_host}:18940')
        if route.get('local') is True:
            urls.append('http://127.0.0.1:18940')
    nid_low = (node_id or '').strip().lower()
    if nid_low in ('local', 'local-mps', '127.0.0.1', 'localhost') or 'mps' in nid_low:
        urls.append('http://127.0.0.1:18940')
    elif '4090' in nid_low or 'workstation' in nid_low:
        urls.append('http://127.0.0.1:18941')
    elif '3090' in nid_low or 'nuc' in nid_low:
        urls.append('http://127.0.0.1:18942')
    return list(dict.fromkeys((u.rstrip('/') for u in urls if u)))

def _probe_tts_daemon(node_id: str, route: dict[str, Any] | None=None, timeout: float=1.8) -> tuple[str | None, dict[str, Any]]:
    for url in _default_daemon_urls(node_id, route):
        try:
            client = opl_tts_client.OplTtsClient(url, timeout_sec=timeout, max_attempts=1)
            status, doc = client.healthz(timeout_sec=timeout)
            if status == 200 and isinstance(doc, dict) and (doc.get('ok') is not False): return (url, doc)
        except Exception:
            continue
    return (None, {})

def _unload_tts_daemon(daemon_url: str, timeout: float=5.0) -> bool:
    try:
        client = opl_tts_client.OplTtsClient(daemon_url, timeout_sec=timeout, max_attempts=1)
        status, _ = client.unload(timeout_sec=timeout)
        return status == 200
    except Exception:
        return False

def _is_immutable_container_daemon(daemon_health: dict[str, Any] | None) -> bool:
    if not isinstance(daemon_health, dict): return False
    if daemon_health.get('immutable_code') is True or daemon_health.get('containerized') is True: return True
    return str(daemon_health.get('runtime_root') or '').strip().startswith('/data/')

def _resolve_host_runtime_root(daemon_health: dict[str, Any] | None) -> str:
    if isinstance(daemon_health, dict):
        hrt = str(daemon_health.get('host_runtime_root') or '').strip().rstrip('/')
        if hrt and (not hrt.startswith('/data/')): return hrt
    return REMOTE_TTS_ROOT.rstrip('/')

def _sync_worker_and_anchors(ssh_alias: str, local_worker_py: Path, local_anchor_wavs: dict[str, Path], *, daemon_health: dict[str, Any] | None=None, daemon_url: str | None=None) -> None:
    import shlex as _shlex
    if _is_immutable_container_daemon(daemon_health):
        host_rt = _resolve_host_runtime_root(daemon_health)
        anchor_targets = {f'{host_rt}/anchors/{Path(rp).name}': (lp, _sha256_file(lp)) for rp, lp in local_anchor_wavs.items() if lp.is_file()}
        if not anchor_targets: return
        cache_key = (ssh_alias, ('immutable_anchors', *sorted(((rp, dg) for rp, (_lp, dg) in anchor_targets.items()))))
        now_mono = time.monotonic()
        with _ANCHOR_SYNC_LOCK:
            last_sync = _ANCHOR_SYNC_CACHE.get(cache_key)
        if last_sync is not None and now_mono - last_sync < 900.0: return
        anc_map = daemon_health.get('anchors_sha256') if isinstance(daemon_health, dict) and isinstance(daemon_health.get('anchors_sha256'), dict) else {}
        missing = [(rp, lp) for rp, (lp, dg) in anchor_targets.items() if anc_map.get(Path(rp).name) != dg]
        if missing and ssh_alias not in ('local', '127.0.0.1'):
            _ssh_run(ssh_alias, f"mkdir -p {_shlex.quote(host_rt + '/anchors')}", timeout=15)
            for rp, lp in missing:
                subprocess.run(['scp', '-q', str(lp), f'{ssh_alias}:{rp}'], env=_fleet_env(), timeout=60, check=True)
        with _ANCHOR_SYNC_LOCK:
            _ANCHOR_SYNC_CACHE[cache_key] = time.monotonic()
        return
    expected: dict[str, tuple[Path, str]] = {f'{REMOTE_TTS_ROOT}/tts_worker.py': (local_worker_py, _sha256_file(local_worker_py))}
    for mod_name in RUNTIME_SYNC_MODULES:
        if mod_name == 'tts_worker.py': continue
        cand = local_worker_py.parent / mod_name
        if not cand.is_file(): cand = local_worker_py.parent.parent / 'data' / mod_name
        if cand.is_file(): expected[f'{REMOTE_TTS_ROOT}/{mod_name}'] = (cand, _sha256_file(cand))
    se_cand = local_worker_py.parent.parent / 'worker_sub_engines.json'
    if se_cand.is_file(): expected[f'{REMOTE_TTS_ROOT}/worker_sub_engines.json'] = (se_cand, _sha256_file(se_cand))
    for rp, lp in local_anchor_wavs.items():
        if lp.is_file(): expected[rp] = (lp, _sha256_file(lp))
    _rt_pfx = REMOTE_TTS_ROOT + '/'
    _rel_rt = lambda rp_s: rp_s[len(_rt_pfx):] if rp_s.startswith(_rt_pfx) else Path(rp_s).name
    cache_key = (ssh_alias, tuple(sorted(((rp, dg) for rp, (_lp, dg) in expected.items()))))
    now_mono = time.monotonic()
    with _ANCHOR_SYNC_LOCK: last_sync = _ANCHOR_SYNC_CACHE.get(cache_key)
    if last_sync is not None and now_mono - last_sync < 900.0: return
    if isinstance(daemon_health, dict) and isinstance(daemon_health.get('runtime_files_sha256'), dict):
        rt_map = daemon_health['runtime_files_sha256']
        anc_map = daemon_health.get('anchors_sha256') if isinstance(daemon_health.get('anchors_sha256'), dict) else {}
        se_ok = True
        if se_cand.is_file():
            try: se_ok = daemon_health.get('sub_engines') == (json.loads(se_cand.read_text(encoding='utf-8')).get('sub_engines') or {})
            except Exception: se_ok = False
        if se_ok and all(((rt_map.get(_rel_rt(rp)) if rp.endswith('.py') else anc_map.get(Path(rp).name)) == dg for rp, (_lp, dg) in expected.items() if not rp.endswith('worker_sub_engines.json'))):
            with _ANCHOR_SYNC_LOCK: _ANCHOR_SYNC_CACHE[cache_key] = now_mono
            return
    if ssh_alias in ('local', '127.0.0.1'):
        rt_from_health = str(daemon_health.get('runtime_root') or '').strip() if isinstance(daemon_health, dict) else ''
        rt_from_env = _v4_cfg_get('local_tts_root', '').strip()
        local_rt = Path(rt_from_health).expanduser() if rt_from_health else Path(rt_from_env).expanduser() if rt_from_env else Path.home() / 'ai/breeze-tts-prod'
        local_rt.mkdir(parents=True, exist_ok=True)
        py_updated = False
        for rp, (lp, dg) in sorted(expected.items(), key=lambda kv: 1 if kv[0].endswith('worker_sub_engines.json') else 0):
            dst = local_rt / _rel_rt(rp)
            if dst.is_file() and _sha256_file(dst) == dg: continue
            if lp.resolve() != dst.resolve():
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp_dst = dst.with_name(f'.{dst.name}.tmp.{os.getpid()}')
                try:
                    shutil.copy2(lp, tmp_dst)
                    os.replace(tmp_dst, dst)
                finally: tmp_dst.unlink(missing_ok=True)
            if dst.suffix == '.py': py_updated = True
        if py_updated and daemon_url: _unload_tts_daemon(daemon_url)
        with _ANCHOR_SYNC_LOCK: _ANCHOR_SYNC_CACHE[cache_key] = time.monotonic()
        return
    check_py = f'import hashlib, json, pathlib\ntargets = {json.dumps(list(expected.keys()))}\nprint(json.dumps({{p: (hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() if pathlib.Path(p).is_file() else None) for p in targets}}))\n'
    cp = _ssh_run(ssh_alias, 'python3 -', timeout=15, input_bytes=check_py.encode('utf-8'))
    remote_hashes = {}
    if cp.returncode == 0:
        try: remote_hashes = json.loads(cp.stdout.decode('utf-8', errors='replace').strip().splitlines()[-1])
        except Exception: remote_hashes = {}
    py_updated = False
    for rp, (lp, dg) in expected.items():
        if remote_hashes.get(rp) == dg: continue
        if '/' in _rel_rt(rp): _ssh_run(ssh_alias, f'mkdir -p {_shlex.quote(str(Path(rp).parent))}', timeout=15)
        subprocess.run(['scp', '-q', str(lp), f'{ssh_alias}:{rp}'], env=_fleet_env(), timeout=60, check=True)
        if rp.endswith('.py'):
            py_updated = True
    if py_updated and daemon_url:
        _unload_tts_daemon(daemon_url)
    with _ANCHOR_SYNC_LOCK:
        _ANCHOR_SYNC_CACHE[cache_key] = time.monotonic()

@dataclass
class LeasedCudaNode:
    node_id: str
    ssh_alias: str
    gpu_name: str = 'granted-tts-node'
    score: int = 100
    lease_id: str = ''
    generation: int = 1
    nonce: str = ''
    owner_task: str = 'state-hub-grant'
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS
    woken: bool = False
    max_shards: int = 1
    weight: float = 1.0
    keepawake_pid: str | None = None
    daemon_url: str | None = None
    daemon_formats: tuple[str, ...] = ('json', 'tar')
    local_coexec_only: bool = False
    draining: bool = False
    renew_forced_drain: bool = False
    released: bool = False
    inflight_shards: int = 0
    yield_mode: str | None = None
    slot_index: int = 0
    resource_class: str = 'cuda_tts'
    fencing_epoch: int = 1
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

class FleetCudaLeasePool:

    def __init__(self, nodes: list[LeasedCudaNode], renew_interval_sec: float | None=None, *, desired_max_nodes: int | None=None) -> None:
        del renew_interval_sec
        self.nodes = list(nodes)
        self.desired_max_nodes = max(1, int(desired_max_nodes if desired_max_nodes is not None else max(1, len(self.nodes))))
        self._closed = False

    def active_cuda_nodes(self) -> list[LeasedCudaNode]:
        return [n for n in self.nodes if not n.released and (not n.draining)]

    def close(self, *, fast_signal_path: bool=False) -> None:
        del fast_signal_path
        self._closed = True
        for n in self.nodes:
            n.released = True

    def __enter__(self) -> 'FleetCudaLeasePool':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

def resolve_node_from_grant(resource_grant: dict[str, Any], *, routes: dict[str, dict[str, Any]] | None=None, local_worker_py: Path | None=None, local_anchor_wavs: dict[str, Path] | None=None, required_sub_engines: dict[str, Any] | None=None) -> LeasedCudaNode:
    node_id = str(resource_grant.get('node_id') or '').strip()
    if not node_id:
        raise ValueError('resource_grant_missing_node_id')
    route = (routes or {}).get(node_id)
    if route is None:
        _, loaded_routes = _load_fleet_registry_and_routes()
        route = loaded_routes.get(node_id)
    ssh_alias = resolve_fast_ssh_alias(node_id, route)
    d_url, health = _probe_tts_daemon(node_id, route)
    if not d_url:
        if ssh_alias not in ('local', '127.0.0.1'):
            raise RuntimeError(f'fleet_cuda_daemon_failed:unreachable:{node_id}')
        fallback_urls = _default_daemon_urls(node_id, route)
        d_url = fallback_urls[0] if fallback_urls else 'http://127.0.0.1:18940'
    if required_sub_engines and health:
        have_se = health.get('sub_engines') if isinstance(health.get('sub_engines'), dict) else {}
        if have_se and (not sub_engines_satisfy(have_se, required_sub_engines)):
            raise RuntimeError(f'sub_engines_mismatch:{node_id}:have={have_se}:req={required_sub_engines}')
    if local_worker_py is not None and local_worker_py.is_file():
        _sync_worker_and_anchors(ssh_alias, local_worker_py, local_anchor_wavs or {}, daemon_health=health or None, daemon_url=d_url)
    raw_fmts = health.get('formats') if isinstance(health, dict) else None
    fmts = tuple((str(x) for x in raw_fmts)) if isinstance(raw_fmts, list) and raw_fmts else ('json', 'tar', 'tar-flac')
    rc = str(resource_grant.get('resource_class') or 'cuda_tts')
    return LeasedCudaNode(node_id=node_id, ssh_alias=ssh_alias, gpu_name=str(health.get('device_name') or rc), lease_id=str(resource_grant.get('lease_id') or resource_grant.get('grant_id') or ''), generation=int(resource_grant.get('fencing_epoch') or 1), owner_task=str(resource_grant.get('episode_key') or 'state-hub-grant'), daemon_url=d_url, daemon_formats=fmts, local_coexec_only=rc == 'mps_tts' or ssh_alias == 'local', slot_index=int(resource_grant.get('slot_index') or 0), resource_class=rc, fencing_epoch=int(resource_grant.get('fencing_epoch') or 1))

def _effective_hot_backend(health: dict[str, Any] | None) -> str:
    if not isinstance(health, dict):
        return ''
    w_loaded = health.get('workers_loaded')
    if w_loaded is not None:
        try:
            if int(w_loaded) <= 0:
                return ''
        except (TypeError, ValueError):
            pass
    for key in ('loaded_backend', 'active_backend', 'tts_backend'):
        val = str(health.get(key) or '').strip().lower()
        if val:
            return val
    return ''

def acquire_cuda_pool(*, owner_prefix: str='tts-proxy', local_worker_py: Path | None=None, local_anchor_wavs: dict[str, Path] | None=None, required_sub_engines: dict[str, Any] | None=None, resource_grant: dict[str, Any] | None=None, max_nodes: int=1, ttl_seconds: int=DEFAULT_LEASE_TTL_SECONDS, preferred_backend: str | None=None, **_: Any) -> FleetCudaLeasePool:
    grant_doc = dict(resource_grant) if isinstance(resource_grant, dict) else None
    if grant_doc is None:
        raw_env_grant = _v4_cfg_get('resource_grant_json', '').strip()
        if raw_env_grant:
            try:
                parsed = json.loads(raw_env_grant)
                if isinstance(parsed, dict) and parsed.get('node_id'):
                    grant_doc = parsed
            except ValueError:
                grant_doc = None
        elif _v4_cfg_get('grant_node_id', '').strip():
            grant_doc = {'node_id': (_v4_cfg_get('grant_node_id', '') or '').strip()}
    def _pick_alt_backend(g_nid: str, pref: str) -> str | None:
        g_rt = routes.get(g_nid) or {}
        _, g_h = _probe_tts_daemon(g_nid, g_rt)
        g_be = _effective_hot_backend(g_h)
        g_pin = g_rt.get('pinned_backends') or []
        if not ((g_be and g_be != pref) or (g_pin and pref not in g_pin)): return None
        alts = [(0 if _effective_hot_backend(h) == pref else 1, 1 if str(rt.get('workload_role') or '') == 'batch_primary' else 0, nid) for nid, rt in routes.items() if nid != g_nid and (not rt.get('pinned_backends') or pref in rt['pinned_backends']) for u, h in [_probe_tts_daemon(nid, rt)] if u]
        return sorted(alts)[0][2] if alts else None
    _, routes = _load_fleet_registry_and_routes()
    pref_clean = str(preferred_backend or '').strip().lower()
    if grant_doc is not None and pref_clean:
        alt_nid = _pick_alt_backend(str(grant_doc.get('node_id') or '').strip(), pref_clean)
        if alt_nid: grant_doc = {**grant_doc, 'node_id': alt_nid}
    if grant_doc is not None:
        node = resolve_node_from_grant(grant_doc, routes=routes, local_worker_py=local_worker_py, local_anchor_wavs=local_anchor_wavs, required_sub_engines=required_sub_engines)
        node.ttl_seconds = int(ttl_seconds or DEFAULT_LEASE_TTL_SECONDS)
        return FleetCudaLeasePool([node], desired_max_nodes=1)
    selected: list[LeasedCudaNode] = []
    cands = [(1 if (pref_clean and rt.get('pinned_backends') and pref_clean not in rt['pinned_backends']) else 0, 0 if (pref_clean and _effective_hot_backend(h) == pref_clean) else 1, -i if (pref_clean and pref_clean != 'breeze_tts_2') else i, nid) for i, (nid, rt) in enumerate(routes.items()) for d_url, h in [_probe_tts_daemon(nid, rt)] if d_url and not (required_sub_engines and isinstance(h.get('sub_engines'), dict) and not sub_engines_satisfy(h['sub_engines'], required_sub_engines))]
    for _, _, _, nid in sorted(cands):
        if len(selected) >= max(1, int(max_nodes)): break
        node = resolve_node_from_grant({'node_id': nid, 'episode_key': owner_prefix}, routes=routes, local_worker_py=local_worker_py, local_anchor_wavs=local_anchor_wavs, required_sub_engines=required_sub_engines)
        node.ttl_seconds = int(ttl_seconds or DEFAULT_LEASE_TTL_SECONDS)
        selected.append(node)
    if not selected:
        raise RuntimeError('no_healthy_tts_daemon_available_for_proxy')
    return FleetCudaLeasePool(selected, desired_max_nodes=len(selected))

def stream_episodes_dag(episodes: list[Any], *, voice_stage_fn: Callable[[Any], Any], render_seal_stage_fn: Callable[[Any, Any], Any], max_voice_workers: int=4, max_render_workers: int=9, max_inflight_queue: int=12, fail_fast: bool=False, state_hub_lease_id: str | None=None, state_hub_campaign_id: str | None=None) -> dict[str, Any]:
    import v3_batch_lease_gate as _v3_gate
    if not episodes: return {'total': 0, 'completed': [], 'errors': []}
    _v3_gate.enforce_v3_lease_for_batch(scope='episodes_dag', episode_count=len(episodes), episode_tag=repr(episodes[0])[:120], lease_id=state_hub_lease_id, campaign_id=state_hub_campaign_id, allow_campaign_driver=True)
    v_workers = max(1, min(int(max_voice_workers), len(episodes)))
    r_workers = max(1, int(max_render_workers))
    ready_q: _q.Queue[tuple[int, Any, Any] | None] = _q.Queue(maxsize=max(1, int(max_inflight_queue)))
    abort_ev = threading.Event()
    results_lock = threading.Lock()
    completed: list[tuple[int, Any]] = []
    errors: list[dict[str, Any]] = []

    def _voice_one(item: tuple[int, Any]) -> None:
        idx, ep = item
        if abort_ev.is_set(): return
        try:
            voiced = voice_stage_fn(ep)
            while not abort_ev.is_set():
                try:
                    ready_q.put((idx, ep, voiced), timeout=0.25)
                    return
                except _q.Full:
                    continue
        except BaseException as exc:
            with results_lock:
                errors.append({'index': idx, 'stage': 'voice_s2_s3', 'episode': repr(ep)[:160], 'error': repr(exc)})
            if fail_fast:
                abort_ev.set()

    def _producer() -> None:
        try:
            with cf.ThreadPoolExecutor(max_workers=v_workers) as pool:
                for fut in cf.as_completed([pool.submit(_voice_one, (i, ep)) for i, ep in enumerate(episodes)]):
                    fut.result()
        finally:
            for _ in range(r_workers):
                ready_q.put(None)

    def _consumer() -> None:
        while True:
            item = ready_q.get()
            try:
                if item is None: return
                idx, ep, voiced = item
                if abort_ev.is_set(): continue
                try:
                    res = render_seal_stage_fn(ep, voiced)
                    with results_lock:
                        completed.append((idx, res))
                except BaseException as exc:
                    with results_lock:
                        errors.append({'index': idx, 'stage': 'render_seal_s4_s6', 'episode': repr(ep)[:160], 'error': repr(exc)})
                    if fail_fast:
                        abort_ev.set()
            finally:
                ready_q.task_done()
    pt = threading.Thread(target=_producer, daemon=True)
    pt.start()
    cts = [threading.Thread(target=_consumer, daemon=True) for _ in range(r_workers)]
    for t in cts:
        t.start()
    pt.join()
    for t in cts:
        t.join()
    completed.sort(key=lambda pair: pair[0])
    return {'total': len(episodes), 'completed': [r for _, r in completed], 'errors': errors}
