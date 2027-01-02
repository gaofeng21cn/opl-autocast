#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Multi-node `opl-renderd` HTTP CAS + Zstd cluster client with circuit breaking & voice-load affinity."""
from __future__ import annotations

import datetime as dt, fcntl, hashlib, json, os, shutil, socket, subprocess, sys, tarfile, threading, time, urllib.error, urllib.request, uuid
from pathlib import Path
from typing import Any, Callable

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None

from workbench_core.node_config import get_setting as _v4_cfg_get

OPL_WB = Path(__file__).resolve().parents[1]
LAN_HOST_SLOT_DIR = Path(_v4_cfg_get("lan_host_slot_dir", None) or "/tmp/opl_lan_host_slots")
_ASSET_SHA_LOCK, _ASSET_SHA_CACHE = threading.Lock(), {}
_REMOTE_CAS_LOCK, _REMOTE_CAS_KNOWN = threading.Lock(), {}
_RENDERD_HEALTH_LOCK, _RENDERD_HEALTH_CACHE, _RENDERD_ENGINES_CACHE = threading.Lock(), {}, {}
_FLEET_ALIGN_LOCK, _FLEET_ALIGN_CACHE, _FLEET_SYNC_LAST_TS = threading.Lock(), (0.0, {}), {}
_TCP_SCREEN_LOCK, _TCP_SCREEN_CACHE = threading.Lock(), {}
_TTS_LOAD_LOCK, _TTS_LOAD_CACHE, _TTS_INFLIGHT = threading.Lock(), {}, {}
_GPU_WOL_LOCK, _LAST_GPU_WOL_TS = threading.Lock(), 0.0
_CORETEXT_LANE_ACTIVE, _LOCAL_PLAYWRIGHT_SEM = threading.Event(), threading.Semaphore(1)

RENDERD_HTTP_TIMEOUT_SEC = max(120, int(_v4_cfg_get("renderd_http_timeout_sec", "540")))
TTS_LOAD_CACHE_TTL_SEC = max(0.25, float(_v4_cfg_get("render_tts_probe_ttl_sec", "2.5") or 2.5))
TTS_HTTP_PROBE_TIMEOUT_SEC = max(0.15, min(2.0, float(_v4_cfg_get("render_tts_probe_timeout_sec", "0.65") or 0.65)))
_BUNDLE_EXCLUDED_SUFFIXES = (".map", ".pyc", ".pyo", ".mp4", ".mov", ".avi", ".mkv", ".tmp")
_BUNDLE_EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".DS_Store", "node_modules"}

now_iso = lambda: dt.datetime.now().astimezone().isoformat(timespec="seconds")
log = lambda msg: print(f"[{now_iso()}] {msg}", flush=True)


def reset_affinity_caches_for_tests() -> None:
    with _RENDERD_HEALTH_LOCK: _RENDERD_HEALTH_CACHE.clear(); _RENDERD_ENGINES_CACHE.clear()
    with _TCP_SCREEN_LOCK: _TCP_SCREEN_CACHE.clear()
    with _TTS_LOAD_LOCK: _TTS_LOAD_CACHE.clear(); _TTS_INFLIGHT.clear()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()


def _memo_sha256_file(path: Path) -> str:
    st = path.stat(); key = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    with _ASSET_SHA_LOCK:
        if (hit := _ASSET_SHA_CACHE.get(key)): return hit
    d = sha256_file(path)
    with _ASSET_SHA_LOCK:
        if len(_ASSET_SHA_CACHE) > 20000: _ASSET_SHA_CACHE.clear()
        _ASSET_SHA_CACHE[key] = d
    return d


def _atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh: fh.write((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally: tmp.unlink(missing_ok=True)


def _load_fleet_yaml() -> dict[str, Any]:
    cands = [Path(p).expanduser() for k in ("fleet_yaml", "fleet_config") if (p := str(_v4_cfg_get(k) or "").strip())]
    cands += [Path(p).expanduser() / "config/fleet.yaml" for k in ("content_root", "matrix_data_root", "matrix_repo_root") if (p := str(_v4_cfg_get(k) or "").strip())]
    for p in cands:
        if p.is_file():
            try:
                doc = (yaml.safe_load if yaml else json.loads)(p.read_text(encoding="utf-8")) or {}
                if isinstance(doc, dict): return doc
            except Exception: continue
    return {"nodes": []}


def _derive_tts_endpoints(render_endpoints: list[str], explicit_tts_endpoints: list[str], tts_port: int) -> list[str]:
    out = list(dict.fromkeys(str(e).replace("http://", "").replace("https://", "").strip().rstrip("/") for e in explicit_tts_endpoints if str(e).strip()))
    if out: return out
    return list(dict.fromkeys(f"{h}:{tts_port}" for hp in render_endpoints if (h := str(hp).replace("http://", "").replace("https://", "").strip().rstrip("/").rsplit(":", 1)[0].strip())))


def _load_cluster_nodes() -> list[dict[str, Any]]:
    try: fb_eps = json.loads(_v4_cfg_get("render_fallback_endpoints_json", None) or _v4_cfg_get("tailscale_render_endpoints_json", None) or "{}")
    except Exception: fb_eps = {}
    def_tp = max(1, int(_v4_cfg_get("tts_port", "18940") or 18940))
    nodes = []
    for nd in _load_fleet_yaml().get("nodes") or []:
        if not isinstance(nd, dict) or int(nd.get("max_render_slots") or 0) <= 0: continue
        nid, so = str(nd.get("node_id") or "").strip(), nd.get("slots") if isinstance(nd.get("slots"), dict) else {}
        slots = int(so.get("render_total") or so.get("idle_render_total") or nd.get("max_render_slots") or 0)
        eps = [str(e).strip() for e in (nd.get("render_endpoints") or []) if str(e).strip()]
        if (fb := fb_eps.get(nid) if isinstance(fb_eps, dict) else None) and str(fb) not in eps: eps.append(str(fb))
        if not nid or slots <= 0 or not eps: continue
        osf, role, enc = str(nd.get("os") or "").lower(), str(nd.get("role") or "").lower(), str(nd.get("encoder") or "").lower()
        caps = {str(c).strip().lower() for c in (nd.get("capabilities") or []) if str(c).strip()}
        is_pub = ("publisher" in caps) or ("xhs_chrome" in caps) or ("publisher" in role)
        is_apple = nid == "local" or "darwin" in osf or "macos" in osf or "coretext" in caps or "videotoolbox" in caps or "videotoolbox" in enc or eps[0].startswith(("127.0.0.1:", "localhost:"))
        ex_tts = [str(e).strip() for e in (nd.get("tts_endpoints") or []) if str(e).strip()]
        has_tts = bool(ex_tts) or ("tts" in caps) or ("tts-worker" in role) or int(so.get("tts_total") or 0) > 0
        ex_rank = int(nd["render_priority"]) if nd.get("render_priority") is not None else None
        nodes.append({"node_id": nid, "max_slots": slots, "endpoints": eps, "tts_endpoints": _derive_tts_endpoints(eps, ex_tts, max(1, int(nd.get("tts_port") or def_tp))) if has_tts else [], "has_tts": has_tts, "is_publisher": is_pub, "os_family": osf, "encoder_hint": enc, "is_apple_coretext": is_apple, "_explicit_rank": ex_rank, "_rank": ex_rank if ex_rank is not None else (3 if is_pub else (2 if is_apple else 1))})
    return sorted(nodes, key=lambda n: (n["_rank"], -n["max_slots"], n["node_id"]))


CLUSTER_NODES: list[dict[str, Any]] = _load_cluster_nodes()


def _fast_tcp_online(host_port: str, *, positive_ttl: float = 12.0, negative_ttl: float = 4.0) -> bool:
    now = time.monotonic()
    with _TCP_SCREEN_LOCK: c = _TCP_SCREEN_CACHE.get(host_port)
    if c is not None and (now - c[0]) < (positive_ttl if c[1] else negative_ttl): return c[1]
    hp, ok = host_port.rsplit(":", 1), False
    if len(hp) == 2:
        try:
            with socket.create_connection((hp[0], int(hp[1])), timeout=0.15): ok = True
        except OSError: pass
    with _TCP_SCREEN_LOCK:
        if len(_TCP_SCREEN_CACHE) >= 512: _TCP_SCREEN_CACHE.clear()
        _TCP_SCREEN_CACHE[host_port] = (now, ok)
    return ok


def _probe_node_renderd(node: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    nid, now = node["node_id"], time.monotonic()
    with _RENDERD_HEALTH_LOCK: c = _RENDERD_HEALTH_CACHE.get(nid)
    if c is not None and (now - c[0]) < (20.0 if c[1] else 5.0): return c[1], c[2], c[3]
    for hp in node["endpoints"]:
        if not _fast_tcp_online(hp): continue
        url = f"http://{hp}"
        try:
            with urllib.request.urlopen(f"{url}/healthz", timeout=1.5) as resp:
                if resp.status != 200: continue
                doc = json.loads(resp.read().decode("utf-8"))
                if not (doc.get("ok") and doc.get("ready") is not False): continue
                caps = dict(doc.get("capabilities") or {})
                encs = doc.get("encoders") if isinstance(doc.get("encoders"), dict) else {}
                if (enc := str(doc.get("encoder") or encs.get("h264") or "").strip().lower()): caps["_encoder"] = enc
                if (rv := str(doc.get("version") or "").strip()): caps["_renderd_version"] = rv
                for dk, ck, lo in (("maxJobs", "_max_jobs", 1), ("max_jobs", "_max_jobs", 1), ("busyJobs", "_busy_jobs", 0), ("active_jobs", "_busy_jobs", 0), ("cpu_cores", "_cpu_cores", 1), ("cpuCores", "_cpu_cores", 1)):
                    if doc.get(dk) is not None and ck not in caps:
                        try: caps[ck] = max(lo, int(doc[dk]))
                        except (TypeError, ValueError): pass
                norm_e = {str(k): dict(v) for k, v in (doc.get("engines") or {}).items() if isinstance(v, dict)} if isinstance(doc.get("engines"), dict) else {}
                if norm_e: caps["_engines"] = norm_e
                with _RENDERD_HEALTH_LOCK: _RENDERD_HEALTH_CACHE[nid] = (now, True, url, caps); _RENDERD_ENGINES_CACHE[nid] = norm_e
                return True, url, caps
        except Exception: continue
    fb = f"http://{node['endpoints'][0]}"
    with _RENDERD_HEALTH_LOCK: _RENDERD_HEALTH_CACHE[nid] = (now, False, fb, {}); _RENDERD_ENGINES_CACHE.pop(nid, None)
    return False, fb, {}


def _empty_tts_load_snapshot() -> dict[str, Any]:
    return {"reachable": False, "device": "", "streams_max": 0, "streams_busy": 0, "workers_loaded": 0, "thermal_throttled": False, "saturated": False, "busy_ratio": 0.0, "free_vram_mib": -1, "active_backend": "", "nvenc_cohost_single_slot": False}


def _probe_node_tts_load(node: dict[str, Any]) -> dict[str, Any]:
    if _v4_cfg_get("render_dynamic_tts_affinity", "1").strip().lower() in ("0", "false", "off", "no"): return _empty_tts_load_snapshot()
    raw_eps = [str(e).strip() for e in (node.get("tts_endpoints") or []) if str(e).strip()]
    if not (node.get("has_tts") or raw_eps): return _empty_tts_load_snapshot()
    if not raw_eps: raw_eps = _derive_tts_endpoints(list(node.get("endpoints") or []), [], max(1, int(_v4_cfg_get("tts_port", "18940") or 18940)))
    if not raw_eps: return _empty_tts_load_snapshot()
    nid, ttl_s, now, is_leader, wait_evt = str(node["node_id"]), max(0.25, float(TTS_LOAD_CACHE_TTL_SEC)), time.monotonic(), False, None
    with _TTS_LOAD_LOCK:
        if (c := _TTS_LOAD_CACHE.get(nid)) is not None and (now - c[0]) < ttl_s: return dict(c[1])
        if (wait_evt := _TTS_INFLIGHT.get(nid)) is None: _TTS_INFLIGHT[nid] = wait_evt = threading.Event(); is_leader = True
    if not is_leader:
        wait_evt.wait(timeout=min(1.2, TTS_HTTP_PROBE_TIMEOUT_SEC + 0.35))
        with _TTS_LOAD_LOCK: return dict(_TTS_LOAD_CACHE[nid][1]) if nid in _TTS_LOAD_CACHE else _empty_tts_load_snapshot()
    snap = _empty_tts_load_snapshot()
    try:
        min_free = max(0, int(_v4_cfg_get("render_nvenc_min_free_vram_mib", "8192") or 8192))
    except ValueError: min_free = 8192
    try:
        for hp in raw_eps:
            chp = hp.replace("http://", "").replace("https://", "").rstrip("/")
            if not _fast_tcp_online(chp, positive_ttl=ttl_s, negative_ttl=ttl_s): continue
            try:
                with urllib.request.urlopen(f"http://{chp}/healthz", timeout=TTS_HTTP_PROBE_TIMEOUT_SEC) as resp:
                    if resp.status != 200 or not isinstance(doc := json.loads(resp.read().decode("utf-8")), dict) or doc.get("ok") is False: continue
                    s_max = max(0, int(doc.get("streams_max") if doc.get("streams_max") is not None else (doc.get("workers_max") or 0)))
                    s_busy = max(0, int(doc.get("streams_busy") if doc.get("streams_busy") is not None else (doc.get("workers_busy") or 0)))
                    rwl = doc.get("workers_loaded"); w_loaded = max(0, int(rwl)) if rwl is not None else (1 if s_busy > 0 else 0)
                    vram_busy = rwl is not None and (w_loaded >= 2 or (s_max >= 2 and s_busy >= 1 and w_loaded >= 1))
                    be, throt = str(doc.get("active_backend") or doc.get("tts_backend") or "").strip().lower(), doc.get("thermal_throttled") is True
                    free_v = max(0, int(doc["total_vram_mib"]) - int(doc["used_vram_mib"])) if (doc.get("used_vram_mib") is not None and doc.get("total_vram_mib") is not None and int(doc["total_vram_mib"]) > 0 and int(doc["used_vram_mib"]) >= 0) else -1
                    cohost = bool(s_max == 1 and w_loaded <= 1 and not throt and be != "voxcpm_2" and free_v >= min_free)
                    snap = {"reachable": True, "device": str(doc.get("device") or "").strip().lower(), "streams_max": s_max, "streams_busy": s_busy, "workers_loaded": w_loaded, "thermal_throttled": throt, "saturated": bool(((s_max > 0 and s_busy >= s_max) and not cohost) or throt or vram_busy), "busy_ratio": round(s_busy / s_max, 4) if s_max > 0 else 0.0, "free_vram_mib": free_v, "active_backend": be, "nvenc_cohost_single_slot": bool(cohost and s_busy >= 1)}
                    break
            except Exception: continue
        with _TTS_LOAD_LOCK:
            if len(_TTS_LOAD_CACHE) >= 256: _TTS_LOAD_CACHE.clear()
            _TTS_LOAD_CACHE[nid] = (time.monotonic(), dict(snap))
        return snap
    finally:
        with _TTS_LOAD_LOCK: evt = _TTS_INFLIGHT.pop(nid, None)
        if evt is not None: evt.set()


def classify_render_hardware_tier(node: dict[str, Any], rd_caps: dict[str, Any] | None = None) -> str:
    enc = str((rd_caps or {}).get("_encoder") or node.get("encoder_hint") or "").strip().lower()
    if bool(node.get("is_publisher")) or enc in ("libx264", "libx265", "openh264"): return "software_fallback"
    return "videotoolbox" if ("videotoolbox" in enc or ("nvenc" not in enc and bool(node.get("is_apple_coretext")))) else "cuda_nvenc"


def node_is_apple_coretext(node: dict[str, Any], rd_caps: dict[str, Any] | None = None) -> bool:
    return bool(node.get("is_apple_coretext")) or "videotoolbox" in str((rd_caps or {}).get("_encoder") or node.get("encoder_hint") or "").lower()


def _rotate_by_rank_groups(nodes: list[dict[str, Any]], seed_label: str) -> list[dict[str, Any]]:
    if len(nodes) <= 1: return list(nodes)
    groups: dict[int, list[dict[str, Any]]] = {}
    for nd in nodes: groups.setdefault(int(nd["_explicit_rank"]) if ("_explicit_rank" in nd and nd["_explicit_rank"] is not None) else (1 if "_explicit_rank" in nd else int(nd.get("_rank") if nd.get("_rank") is not None else 1)), []).append(nd)
    seed, out = int.from_bytes(hashlib.sha256(seed_label.encode("utf-8")).digest()[:4], "little"), []
    for rk in sorted(groups):
        g = groups[rk]; r = seed % len(g); out.extend(g[r:] + g[:r])
    return out


def _compute_effective_render_slots(node: dict[str, Any], rd_caps: dict[str, Any] | None, *, is_long_episode: bool = False, for_shot: bool = False, tts_load: dict[str, Any] | None = None) -> int:
    tier, cfg_s = classify_render_hardware_tier(node, rd_caps), max(1, int(node.get("max_slots") or 1))
    dmax = (rd_caps or {}).get("_max_jobs") if isinstance(rd_caps, dict) else None
    if is_long_episode and not for_shot and (tier == "videotoolbox" or node_is_apple_coretext(node, rd_caps)):
        rv = _v4_cfg_get("render_vt_long_slots", "1").strip()
        return max(1, min(max(1, min(3, int(rv))) if rv.isdigit() else 1, cfg_s, min(int(dmax), 4) if dmax is not None else 3))
    if tier == "videotoolbox": return max(1, min(cfg_s, min(int(dmax), 4) if dmax is not None else 3))
    if tier == "software_fallback": return max(1, min(cfg_s, min(int(dmax), 2) if dmax is not None else (3 if for_shot else 2)))
    if bool((tts_load or {}).get("nvenc_cohost_single_slot")):
        cores = int((rd_caps or {}).get("_cpu_cores") or node.get("cpu_cores") or 0)
        if cores >= 16:
            hi = cores >= 24; raw_c = str(_v4_cfg_get("render_nvenc_cohost_max_slots", "3" if hi else "2") or ("3" if hi else "2")).strip()
            cc = max(1, min(4 if hi else 3, int(raw_c))) if raw_c.isdigit() else (3 if hi else 2)
            return max(1, min(cc, cfg_s, min(int(dmax), 4 if hi else 3) if dmax is not None else cc))
        return 1
    return max(1, min(cfg_s, min(int(dmax), 4) if dmax is not None else (3 if for_shot else 2)))


def select_ordered_render_candidates(
    nodes: list[dict[str, Any]], seed_label: str, *, require_coretext: bool = False, is_long_episode: bool = False,
    coretext_lane_active: bool = False, exclude_node_ids: set[str] | None = None,
    capability_filter: Callable[[str, dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    excl = exclude_node_ids or set()
    try:
        import opl_tts_client as _otc
        if (gw := _otc.resolve_fleet_gateway_url()) and _otc.probe_gateway_reachable(gw):
            req = urllib.request.Request(f"{gw}/v1/route", data=json.dumps({"capability": "render.coretext" if require_coretext else "render.video", "require_coretext": bool(require_coretext), "seed": str(seed_label or "")}).encode(), headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=2.0) as resp: eps = (json.loads(resp.read().decode("utf-8")) or {}).get("endpoints")
            if isinstance(eps, list) and eps:
                by_n = {str(n["node_id"]): n for n in nodes if n.get("node_id")}; by_l = {str(n.get("logical_node_id") or n["node_id"]): n for n in nodes if n.get("node_id")}
                og, pg, sk = [], {}, set()
                for it in eps:
                    gn = str(it.get("logical_node_id") or it.get("node_id") or "").strip()
                    if not gn or gn in excl or (cn := by_l.get(gn) or by_n.get(str(it.get("node_id") or ""))) is None: continue
                    rc = {"ok": True, "encoder": it.get("encoder"), "max_jobs": it.get("slots_total"), "active_jobs": it.get("slots_busy"), "coretext": bool(it.get("coretext"))}
                    if capability_filter and not capability_filter(str(cn["node_id"]), rc): sk.add(str(cn["node_id"])); continue
                    pg[str(cn["node_id"])] = (str(it.get("endpoint") or "").rstrip("/"), rc); og.append(cn)
                if og:
                    return {"primary_ordered": list(og), "backfill_ordered": list(og), "full_ordered": list(og), "bucket_idle_cuda": [n for n in og if "nvenc" in str(pg[n["node_id"]][1].get("encoder") or "")], "bucket_videotoolbox": [n for n in og if "videotoolbox" in str(pg[n["node_id"]][1].get("encoder") or "")], "bucket_saturated_cuda": [], "bucket_software": [], "offline_nodes": [], "probed_map": pg, "tts_load_by_node": {}, "capability_skipped_nodes": sk}
    except Exception: pass
    c0, cp, vt, cs, sw, off, pm, tl, sk = [], [], [], [], [], [], {}, {}, set()
    for node in nodes:
        nid = str(node["node_id"])
        if nid in excl: continue
        if require_coretext and not node.get("is_apple_coretext") and ("nvenc" in str(node.get("encoder_hint") or "").lower() or "linux" in str(node.get("os_family") or "").lower()): continue
        ok_h, url, caps = _probe_node_renderd(node)
        if not ok_h:
            if not require_coretext or bool(node.get("is_apple_coretext")): off.append(node)
            continue
        if require_coretext and not node_is_apple_coretext(node, caps): continue
        if capability_filter and not capability_filter(nid, caps): sk.add(nid); continue
        pm[nid] = (url, caps); tier = classify_render_hardware_tier(node, caps)
        if tier == "cuda_nvenc":
            tl[nid] = ts = _probe_node_tts_load(node)
            (cs if ts.get("saturated") else (c0 if int(ts.get("streams_busy") or 0) == 0 else cp)).append(node)
        else: (vt if tier == "videotoolbox" else sw).append(node)
    b_idle = _rotate_by_rank_groups(c0, seed_label) + _rotate_by_rank_groups(cp, f"{seed_label}:partial")
    b_vt, b_sat, b_sw = _rotate_by_rank_groups(vt, seed_label), _rotate_by_rank_groups(cs, seed_label), _rotate_by_rank_groups(sw, seed_label)
    if b_idle: prim, bf, full = (list(b_idle) if (c0 and (is_long_episode or (coretext_lane_active and not require_coretext))) else [*b_idle, *b_vt]), [*b_idle, *b_vt, *b_sat], [*b_idle, *b_vt, *b_sat, *b_sw, *off]
    elif b_sat: prim, bf, full = (list(b_vt), [*b_vt, *b_sat], [*b_vt, *b_sat, *b_sw, *off]) if b_vt else (list(b_sat), list(b_sat), [*b_sat, *b_sw, *off])
    elif b_vt: prim = bf = list(b_vt); full = [*b_vt, *b_sw, *off]
    elif b_sw: prim = bf = list(b_sw); full = [*b_sw, *off]
    else: prim = bf = full = list(off)
    return {"primary_ordered": prim, "backfill_ordered": bf, "full_ordered": full, "bucket_idle_cuda": b_idle, "bucket_videotoolbox": b_vt, "bucket_saturated_cuda": b_sat, "bucket_software": b_sw, "offline_nodes": off, "probed_map": pm, "tts_load_by_node": tl, "capability_skipped_nodes": sk}


def get_cached_node_engines(node_id: str, rd_caps: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    if isinstance(rd_caps, dict) and isinstance((ie := rd_caps.get("_engines") or rd_caps.get("engines")), dict):
        return {str(k): dict(v) for k, v in ie.items() if isinstance(v, dict)}
    with _RENDERD_HEALTH_LOCK: return dict(_RENDERD_ENGINES_CACHE.get(node_id) or {})


def probe_cluster_engines_union() -> dict[str, dict[str, Any]]:
    union: dict[str, dict[str, Any]] = {}
    for node in CLUSTER_NODES:
        nid = node["node_id"]; ok_h, _, caps = _probe_node_renderd(node)
        if not ok_h: continue
        for eid, info in get_cached_node_engines(nid, caps).items():
            if not isinstance(info, dict): continue
            avail = bool(info.get("available") is True)
            prev = union.setdefault(eid, {**info, "available": False, "nodes": []})
            if avail:
                prev["available"] = True
                if nid not in prev["nodes"]: prev["nodes"].append(nid)
    return union


def read_fleet_workload_alignment_snapshot(max_age_sec: float = 180.0) -> dict[str, dict[str, Any]]:
    global _FLEET_ALIGN_CACHE
    now = time.monotonic()
    with _FLEET_ALIGN_LOCK:
        if (now - _FLEET_ALIGN_CACHE[0]) < 5.0: return dict(_FLEET_ALIGN_CACHE[1])
    sr = _v4_cfg_get("fleet_state_root", "").strip()
    cands = [Path(sr).expanduser() / "controller/workload_alignment_snapshot.json"] if sr else [Path.home() / ".local/state/opl-flow/fleet/controller/workload_alignment_snapshot.json", Path.home() / ".local/state/opl-fleet/controller/workload_alignment_snapshot.json"]
    sp, res = next((p for p in cands if p.is_file()), cands[0]), {}
    if sp.is_file():
        try:
            if max_age_sec <= 0 or max(0.0, time.time() - sp.stat().st_mtime) <= max_age_sec:
                nm = (json.loads(sp.read_text(encoding="utf-8")) or {}).get("nodes") or {}
                for fid, entry in (nm.items() if isinstance(nm, dict) else ()):
                    if isinstance(entry, dict):
                        ne = dict(entry); res[str(fid).strip().lower()] = ne; res[str(entry.get("autocast_node_id") or fid).strip().lower()] = ne
        except (OSError, ValueError): res = {}
    with _FLEET_ALIGN_LOCK: _FLEET_ALIGN_CACHE = (now, res)
    return dict(res)


def _maybe_trigger_fleet_node_sync(fleet_node_id: str) -> None:
    if _v4_cfg_get("fleet_auto_sync_on_drift", "1").strip() == "0" or not (opl_f := shutil.which("opl-fleet")): return
    now = time.monotonic()
    with _FLEET_ALIGN_LOCK:
        if (now - _FLEET_SYNC_LAST_TS.get(fleet_node_id, 0.0)) < 180.0: return
        _FLEET_SYNC_LAST_TS[fleet_node_id] = now
    threading.Thread(target=lambda: subprocess.run([opl_f, "workload", "sync", "renderd", "--node", fleet_node_id], capture_output=True, timeout=300, check=False), daemon=True, name=f"fleet-sync-{fleet_node_id[:16]}").start()


def _drift_is_unrelated_optional_engine(drift_reasons: Any, requested_engine_id: str | None) -> bool:
    req = str(requested_engine_id or "").strip().lower()
    if not req or not isinstance(drift_reasons, list) or not drift_reasons: return False
    return all((r := str(x or "").strip().lower()).startswith("missing_npm_capability:") and len(p := r.split(":")) >= 2 and p[1] and p[1] != req for x in drift_reasons)


def is_node_fleet_aligned(node_id: str, rd_caps: dict[str, Any] | None = None, *, requested_engine_id: str | None = None, trigger_sync: bool = True) -> tuple[bool, str]:
    del rd_caps
    entry = read_fleet_workload_alignment_snapshot().get(str(node_id or "").strip().lower())
    if not entry: return True, "aligned_untracked"
    st = str(entry.get("alignment_status") or "").strip().lower()
    if entry.get("dispatch_eligible") is False or st in ("drifting", "syncing"):
        if st == "drifting" and _drift_is_unrelated_optional_engine(entry.get("drift_reasons"), requested_engine_id): return True, "aligned_for_engine"
        if st == "drifting" and trigger_sync and (fid := str(entry.get("fleet_node_id") or node_id).strip()): _maybe_trigger_fleet_node_sync(fid)
        return False, f"fleet_{st or 'drifting'}"
    return True, "aligned"


def node_supports_engine_request(node_id: str, rd_caps: dict[str, Any], *, engine_id: str | None = None, alpha: bool = False, time_offset_sec: float | None = None, enforce_fleet_alignment: bool = True) -> bool:
    eff = str(engine_id or "papercut_theatre").strip() or "papercut_theatre"
    if enforce_fleet_alignment and not is_node_fleet_aligned(node_id, rd_caps, requested_engine_id=eff, trigger_sync=True)[0]: return False
    if (alpha and rd_caps.get("alpha_mov_output") is not True) or (time_offset_sec is not None and abs(float(time_offset_sec)) > 1e-6 and rd_caps.get("time_offset_slicing") is not True): return False
    emap = get_cached_node_engines(node_id, rd_caps)
    if eff == "papercut_theatre" and not emap: return True
    return bool(isinstance(info := emap.get(eff), dict) and info.get("available") is True)


def _try_acquire_node_slot(node_id: str, max_slots: int, wait_sec: float = 0.0):
    LAN_HOST_SLOT_DIR.mkdir(parents=True, exist_ok=True)
    safe, dl = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in node_id), time.monotonic() + max(0.0, wait_sec)
    while True:
        for idx in range(max_slots):
            fh = (LAN_HOST_SLOT_DIR / f"{safe}_slot_{idx}.lock").open("a+", encoding="utf-8")
            try: fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB); fh.seek(0); fh.truncate(); fh.write(f"{os.getpid()}\n"); fh.flush(); return fh
            except BlockingIOError: fh.close()
        if time.monotonic() >= dl: return None
        time.sleep(0.30)


def _query_renderd_cas_missing(base_url: str, hashes: list[str]) -> tuple[list[str], list[str]] | None:
    if not hashes: return [], []
    body = json.dumps({"hashes": hashes}).encode("utf-8")
    req = urllib.request.Request(f"{base_url}/cas/missing", data=body, method="POST", headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
    if (tok := _v4_cfg_get("renderd_token", "").strip()): req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            if resp.status != 200: return None
            d = json.loads(resp.read().decode("utf-8")); return list(d.get("missing") or []), list(d.get("present") or [])
    except Exception: return None


def _probe_episode_duration_sec(pdir: Path, audio_wav: Path) -> float:
    if (sp := pdir / "score.json").is_file():
        try:
            if (dur := float(json.loads(sp.read_text(encoding="utf-8")).get("duration") or 0.0)) > 0: return dur
        except Exception: pass
    try:
        cp = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(audio_wav)], capture_output=True, text=True, timeout=8, check=False)
        return max(0.0, float(cp.stdout.strip())) if (cp.returncode == 0 and cp.stdout.strip()) else 0.0
    except Exception: return 0.0


def _maybe_trigger_gpu_wol(reason: str) -> None:
    global _LAST_GPU_WOL_TS
    now = time.monotonic()
    with _GPU_WOL_LOCK:
        if (now - _LAST_GPU_WOL_TS) < 120.0: return
        _LAST_GPU_WOL_TS = now
    if (opl_f := shutil.which("opl-fleet")):
        threading.Thread(target=lambda: subprocess.run([opl_f, "workload", "health", "--push-hub"], capture_output=True, timeout=15, check=False), daemon=True, name=f"wol-{reason[:16]}").start()


def _pack_render_bundle(pdir: Path, audio_src: Path, audio_arcname: str, local_tar_base: Path, *, include_assets: bool, cas_blobs: list[tuple[str, Path]], use_zstd: bool, cas_excluded_rels: set[str] | None = None) -> tuple[Path, str]:
    zstd_bin, excl = shutil.which("zstd") or "", cas_excluded_rels or set()
    def _flt(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        n = ti.name.lstrip("./")
        return None if (any(p in _BUNDLE_EXCLUDED_DIRS for p in Path(n).parts) or n.lower().endswith(_BUNDLE_EXCLUDED_SUFFIXES) or n in excl) else ti
    rels = ["index.html", "score.json", "brand.json", "project.json", "captions.json", "asset_manifest.json", "dist", "scenes", "preproduction/scenes", "preproduction/storyboard.json"] + (["assets"] if include_assets else [])
    def _fill(tf: tarfile.TarFile) -> None:
        for rel in rels:
            if (fp := pdir / rel).exists(): tf.add(fp, arcname=rel, filter=_flt)
        tf.add(audio_src, arcname=audio_arcname)
        for sha, bp in cas_blobs: tf.add(bp, arcname=f"cas_blobs/{sha}")
    if use_zstd and zstd_bin and Path(zstd_bin).is_file():
        raw_tar, out_p = local_tar_base.with_suffix(".tar"), local_tar_base.with_suffix(".tar.zst")
        with tarfile.open(raw_tar, "w", dereference=True) as tf: _fill(tf)
        cp = subprocess.run([zstd_bin, "-1", "-q", "-f", str(raw_tar), "-o", str(out_p)], capture_output=True, timeout=60, check=False)
        raw_tar.unlink(missing_ok=True)
        if cp.returncode == 0 and out_p.is_file() and out_p.stat().st_size > 0: return out_p, "zstd"
        out_p.unlink(missing_ok=True)
    out_p = local_tar_base.with_suffix(".tar.gz")
    with tarfile.open(out_p, "w:gz", compresslevel=1, dereference=True) as tf: _fill(tf)
    return out_p, "gzip"


def _post_renderd_job(
    base_url: str, node_id: str, local_tar: Path, out_mp4: Path, fps: int, skia_workers: int, ep_label: str, *,
    cas_links: dict[str, str] | None, bundle_codec: str, uploaded_hashes: list[str], out_meta: dict[str, Any] | None = None,
    width: int = 1280, height: int = 720, clean: bool = False, engine_id: str | None = None,
    engine_params: dict[str, Any] | None = None, theme_tokens: dict[str, Any] | None = None, alpha: bool = False,
    time_offset_sec: float | None = None, codec: str | None = None, min_output_bytes: int | None = None,
) -> tuple[bool, list[str], str]:
    bnd = f"----OplRenderd{uuid.uuid4().hex}"
    meta: dict[str, Any] = {"fps": int(fps), "width": int(width), "height": int(height), "clean": bool(clean), "skia_workers": int(skia_workers), "skia_gpu": False, "alpha": bool(alpha), **({"engine_id": str(engine_id)} if engine_id else {}), **({"engine_params": engine_params} if engine_params is not None else {}), **({"theme_tokens": theme_tokens} if theme_tokens is not None else {}), **({"time_offset_sec": float(time_offset_sec)} if time_offset_sec is not None else {}), **({"codec": str(codec)} if codec else {}), **({"cas_links": cas_links} if cas_links else {})}
    eff_min = int(min_output_bytes) if min_output_bytes is not None else (1024 if alpha else 500_000)
    b_name, b_mime = ("bundle.tar.zst", "application/zstd") if bundle_codec == "zstd" else ("bundle.tar.gz", "application/gzip")
    body = f'--{bnd}\r\nContent-Disposition: form-data; name="meta"\r\nContent-Type: application/json\r\n\r\n'.encode() + json.dumps(meta).encode() + f'\r\n--{bnd}\r\nContent-Disposition: form-data; name="bundle"; filename="{b_name}"\r\nContent-Type: {b_mime}\r\n\r\n'.encode() + local_tar.read_bytes() + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(f"{base_url}/render", data=body, method="POST", headers={"Content-Type": f"multipart/form-data; boundary={bnd}", "Content-Length": str(len(body))})
    if (tok := _v4_cfg_get("renderd_token", "").strip()): req.add_header("Authorization", f"Bearer {tok}")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=RENDERD_HTTP_TIMEOUT_SEC) as resp:
            if resp.status != 200 or len(mp4 := resp.read()) < eff_min: return False, [], ""
            out_mp4.parent.mkdir(parents=True, exist_ok=True)
            tmp = out_mp4.with_name(f".{out_mp4.name}.rd.{os.getpid()}.{uuid.uuid4().hex[:6]}")
            with tmp.open("wb") as fh: fh.write(mp4); fh.flush(); os.fsync(fh.fileno())
            os.replace(tmp, out_mp4)
            if uploaded_hashes:
                with _REMOTE_CAS_LOCK: _REMOTE_CAS_KNOWN.setdefault(base_url, set()).update(uploaded_hashes)
            if (rec_hdr := resp.headers.get("x-opl-render-receipt") or ""):
                try:
                    rd = json.loads(rec_hdr)
                    if out_meta is not None and isinstance(rd, dict): out_meta["receipt"] = rd
                    if isinstance(qa := rd.get("qa_inline") or {}, dict) and int(qa.get("sampled_shots") or 0) >= 1: _atomic_write_json(Path(f"{out_mp4}.qa_inline.json"), qa)
                except Exception: pass
            log(f"[RENDERD OK {node_id}] {ep_label} out={len(mp4)//1024}KiB wall={time.perf_counter()-t0:.1f}s")
            return True, [], node_id
    except urllib.error.HTTPError as he:
        if out_meta is not None:
            out_meta["http_status"] = he.code
            if he.code in (408, 504): out_meta["timed_out"] = True
        if he.code == 409:
            try:
                ed = json.loads(he.read().decode("utf-8"))
                if ed.get("error") == "version_fenced":
                    if out_meta is not None: out_meta["version_fenced"] = True; out_meta["lagging"] = ed.get("lagging") or []
                    with _RENDERD_HEALTH_LOCK: _RENDERD_HEALTH_CACHE.pop(node_id, None)
                    log(f"[RENDERD FENCED {node_id}] {ep_label}; failing over"); return False, [], ""
                if (miss := [str(h).lower() for h in (ed.get("missing") or []) if h]):
                    with _REMOTE_CAS_LOCK:
                        if (kn := _REMOTE_CAS_KNOWN.get(base_url)) is not None: kn.difference_update(miss)
                    return False, miss, ""
            except Exception: pass
        log(f"[RENDERD WARN {node_id}] {ep_label} HTTP {he.code}"); return False, [], ""
    except Exception as exc:
        if out_meta is not None and (isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in str(exc).lower()): out_meta["timed_out"] = True
        log(f"[RENDERD WARN {node_id}] {ep_label} {exc!r}")
        with _RENDERD_HEALTH_LOCK: _RENDERD_HEALTH_CACHE.pop(node_id, None)
        return False, [], ""


def update_v3_remediation_lease_node(lease_id: str | None, worker_node: str) -> None:
    return None


def _collect_project_cas_hashes(pdir: Path) -> tuple[dict[str, str], dict[str, Path], set[str], list[str]]:
    links, src_map, rels = {}, {}, set()
    if (pdir / "assets").is_dir():
        for ap in sorted((pdir / "assets").rglob("*")):
            if ap.is_file(): links[ap.relative_to(pdir).as_posix()] = ah = _memo_sha256_file(ap); src_map.setdefault(ah, ap)
    for rb in ("dist/film.js", "dist/kit.js"):
        if (bp := pdir / rb).is_file() and bp.stat().st_size >= 65536:
            links[rb] = bh = _memo_sha256_file(bp); src_map.setdefault(bh, bp); rels.add(rb)
    return links, src_map, rels, sorted(src_map.keys())


def _dispatch_cluster_loop(
    *, base_nodes: list[dict[str, Any]], pdir: Path, audio_src: Path, audio_arcname: str, out_media: Path,
    fps: int, label: str, local_tar_base: Path, cas_links: dict[str, str], hash_to_src: dict[str, Path],
    cas_bundle_rels: set[str], all_hashes: list[str], need_cas: bool, require_coretext: bool, is_long_episode: bool,
    for_shot: bool, wait_schedule: tuple[float, ...], cap_filter: Callable[[str, dict[str, Any]], bool],
    post_kw: dict[str, Any], min_bytes: int, lease_id: str | None, lease_cb: Callable[[str | None, str], None],
) -> tuple[dict[str, Any] | None, set[str], set[str], set[str], bool]:
    timed_out, fenced, cap_skipped = set(), set(), set()
    local_tripped = allow_bf = allow_full = False
    for wait_s in wait_schedule:
        plan = select_ordered_render_candidates(base_nodes, label, require_coretext=require_coretext, is_long_episode=is_long_episode, coretext_lane_active=(not for_shot and _CORETEXT_LANE_ACTIVE.is_set()), exclude_node_ids=(timed_out | fenced), capability_filter=cap_filter)
        cap_skipped.update(plan["capability_skipped_nodes"])
        pm, tl = plan["probed_map"], plan.get("tts_load_by_node") or {}
        cur = plan["full_ordered"] if (wait_s >= (30.0 if for_shot else 35.0) or allow_full) else (plan["backfill_ordered"] if (wait_s >= (12.0 if for_shot else 14.0) or allow_bf) else plan["primary_ordered"])
        any_busy, online_ok, per_w = False, 0, min(wait_s, max(0.2 if for_shot else 0.25, wait_s / max(1, len(cur))))
        for node in cur:
            nid = node["node_id"]
            if nid in timed_out or nid in fenced: continue
            if nid in pm: url, caps = pm[nid]
            else:
                ok_h, url, caps = _probe_node_renderd(node)
                if not ok_h or (require_coretext and not node_is_apple_coretext(node, caps)): continue
                if not cap_filter(nid, caps): cap_skipped.add(nid); continue
            online_ok += 1
            eff_s = _compute_effective_render_slots(node, caps, is_long_episode=is_long_episode, for_shot=for_shot, tts_load=tl.get(nid))
            if (fh := _try_acquire_node_slot(nid, max(1, eff_s), wait_sec=per_w)) is None: any_busy = True; continue
            tar_p: Path | None = None
            try:
                use_cas, use_zstd, miss = bool(caps.get("cas")) and bool(cas_links), bool(caps.get("zstd")), []
                if use_cas:
                    with _REMOTE_CAS_LOCK: known = set(_REMOTE_CAS_KNOWN.get(url) or ())
                    if (unk := [h for h in all_hashes if h not in known]):
                        if (qr := _query_renderd_cas_missing(url, unk)) is not None:
                            miss, pres = qr
                            if pres:
                                with _REMOTE_CAS_LOCK: _REMOTE_CAS_KNOWN.setdefault(url, set()).update(pres)
                        else: miss = unk
                for att in range(2):
                    blobs = [(h, hash_to_src[h]) for h in miss if h in hash_to_src] if use_cas else []
                    if tar_p: tar_p.unlink(missing_ok=True)
                    tar_p, bc = _pack_render_bundle(pdir, audio_src, audio_arcname, local_tar_base, include_assets=(need_cas and not use_cas), cas_blobs=blobs, use_zstd=use_zstd, cas_excluded_rels=cas_bundle_rels if use_cas else None)
                    out_media.unlink(missing_ok=True); lease_cb(lease_id, nid); meta: dict[str, Any] = {}
                    ok_r, r_miss, used = _post_renderd_job(url, nid, tar_p, out_media, fps, min(4, max(2 if for_shot else 4, eff_s * 2)), label, cas_links=cas_links if use_cas else None, bundle_codec=bc, uploaded_hashes=[h for h, _ in blobs], out_meta=meta, min_output_bytes=min_bytes, **post_kw)
                    if ok_r and out_media.is_file() and out_media.stat().st_size >= min_bytes:
                        return {**dict(meta.get("receipt") or {}), "node_id": used}, cap_skipped, timed_out, fenced, local_tripped
                    if meta.get("version_fenced"): fenced.add(nid); online_ok = max(0, online_ok - 1); break
                    if meta.get("timed_out"):
                        timed_out.add(nid); online_ok = max(0, online_ok - 1)
                        if nid == "local" or any(str(e).startswith(("127.0.0.1:", "localhost:")) for e in (node.get("endpoints") or [])): local_tripped = True
                        log(f"[RENDERD CIRCUIT-BREAK {nid}] {label} timed out (http={meta.get('http_status')}); skipping retries"); break
                    if r_miss and att == 0 and use_cas: miss = sorted(set(miss) | set(r_miss)); continue
                    time.sleep(0.5 if for_shot else 1.5); break
            finally:
                if tar_p: tar_p.unlink(missing_ok=True)
                fh.close()
        if not any_busy and online_ok == 0:
            if not for_shot and len(cur) < len(plan["backfill_ordered"]): allow_bf = True; continue
            if len(cur) < len(plan["full_ordered"]): allow_full = True; continue
            if for_shot or timed_out or fenced: break
    return None, cap_skipped, timed_out, fenced, local_tripped


def render_shot_on_cluster(
    pdir: Path, audio_wav: Path, out_media: Path, fps: int, series_id: str, shot_label: str, *,
    engine_id: str = "papercut_theatre", engine_params: dict[str, Any] | None = None, theme_tokens: dict[str, Any] | None = None,
    width: int = 1280, height: int = 720, clean: bool = False, alpha: bool = False, time_offset_sec: float | None = None,
    codec: str | None = None, lease_id: str | None = None, require_coretext: bool = False, fallback_renderd_url: str | None = None,
    on_lease_node_update: Callable[[str | None, str], None] | None = None,
) -> dict[str, Any]:
    import v3_batch_lease_gate as _v3_gate
    _v3_gate.enforce_v3_lease_for_batch(scope="cluster_render", episode_count=1, episode_tag=f"{series_id}:{shot_label}", lease_id=lease_id, allow_campaign_driver=False)
    eff, min_b, base = str(engine_id or "papercut_theatre").strip() or "papercut_theatre", (1024 if alpha else 4096), list(CLUSTER_NODES)
    if (not base or (require_coretext and not any(n.get("is_apple_coretext") for n in base))) and fallback_renderd_url:
        hp = fallback_renderd_url.replace("http://", "").replace("https://", "").rstrip("/")
        if not any(hp in (n.get("endpoints") or []) for n in base): base.append({"node_id": "local-fallback", "max_slots": 2, "endpoints": [hp], "is_apple_coretext": True, "_rank": 2})
    links, src_m, rels, hashes = _collect_project_cas_hashes(pdir) if eff == "papercut_theatre" else ({}, {}, set(), [])
    rcp, skipped, to_n, fn_n, _ = _dispatch_cluster_loop(base_nodes=base, pdir=pdir, audio_src=audio_wav, audio_arcname="audio.wav", out_media=out_media, fps=fps, label=shot_label, local_tar_base=Path(f"/tmp/opl_rd_shot_{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:8]}"), cas_links=links, hash_to_src=src_m, cas_bundle_rels=rels, all_hashes=hashes, need_cas=(eff == "papercut_theatre"), require_coretext=require_coretext, is_long_episode=False, for_shot=True, wait_schedule=(0.4, 3.0, 12.0, 30.0), cap_filter=lambda nid, c: node_supports_engine_request(nid, c, engine_id=eff, alpha=alpha, time_offset_sec=time_offset_sec), post_kw={"width": width, "height": height, "clean": clean, "engine_id": eff, "engine_params": engine_params, "theme_tokens": theme_tokens, "alpha": alpha, "time_offset_sec": time_offset_sec, "codec": codec}, min_bytes=min_b, lease_id=lease_id, lease_cb=on_lease_node_update or update_v3_remediation_lease_node)
    if rcp is not None:
        rcp.setdefault("engine_id", eff); rcp.setdefault("output", str(out_media))
        rcp.update(capability_skipped_nodes=sorted(skipped), timed_out_nodes=sorted(to_n)); return rcp
    raise RuntimeError(f"Cluster shot render failed for {shot_label} (engine={eff}, alpha={alpha}, capability_skipped={sorted(skipped)}, timed_out={sorted(to_n)}, fenced={sorted(fn_n)})")


def render_episode_on_cluster(
    pdir: Path, audio_wav: Path, out_mp4: Path, fps: int, series_id: str, ep_label: str, *,
    lease_id: str | None = None, require_coretext: bool = False, python_bin: str | Path | None = None,
    fallback_env: dict[str, str] | None = None, on_lease_node_update: Callable[[str | None, str], None] | None = None,
) -> str:
    import v3_batch_lease_gate as _v3_gate
    _v3_gate.enforce_v3_lease_for_batch(scope="cluster_render", episode_count=1, episode_tag=f"{series_id}:{ep_label}", lease_id=lease_id, allow_campaign_driver=False)
    lease_cb, base_nodes = on_lease_node_update or update_v3_remediation_lease_node, list(CLUSTER_NODES)
    uid = f"{os.getpid()}_{uuid.uuid4().hex[:8]}"; local_m4a = Path(f"/tmp/opl_rd_aud_{uid}.m4a")
    base_env = dict(fallback_env) if fallback_env is not None else {**os.environ, "OPL_AUTOCAST_REMOTION_ROOT": str(OPL_WB)}
    audio_src, audio_arc = audio_wav, "audio.wav"
    try:
        for enc in ("aac_at", "aac"):
            if subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(audio_wav), "-vn", "-c:a", enc, "-b:a", "192k", str(local_m4a)], capture_output=True, timeout=45, env=base_env, check=False).returncode == 0 and local_m4a.is_file() and local_m4a.stat().st_size > 16384:
                audio_src, audio_arc = local_m4a, "audio.m4a"; break
        links, src_m, rels, hashes = _collect_project_cas_hashes(pdir)
        is_long = _probe_episode_duration_sec(pdir, audio_wav) >= float(_v4_cfg_get("render_long_episode_sec", "180") or 180.0) and not require_coretext
        if is_long and (na := [n for n in base_nodes if not n.get("is_apple_coretext") and not n.get("is_publisher")]) and not any(_probe_node_renderd(g)[0] for g in na): _maybe_trigger_gpu_wol(f"long_{ep_label}")
        rcp, _, to_n, _, local_tripped = _dispatch_cluster_loop(base_nodes=base_nodes, pdir=pdir, audio_src=audio_src, audio_arcname=audio_arc, out_media=out_mp4, fps=fps, label=ep_label, local_tar_base=Path(f"/tmp/opl_rd_pack_{uid}"), cas_links=links, hash_to_src=src_m, cas_bundle_rels=rels, all_hashes=hashes, need_cas=True, require_coretext=require_coretext, is_long_episode=is_long, for_shot=False, wait_schedule=(0.6, 4.0, 14.0, 35.0, 75.0, 120.0, 120.0), cap_filter=lambda nid, caps: is_node_fleet_aligned(nid, caps, requested_engine_id="papercut_theatre", trigger_sync=True)[0], post_kw={}, min_bytes=500_000, lease_id=lease_id, lease_cb=lease_cb)
        if rcp is not None: return str(rcp["node_id"])
        with _LOCAL_PLAYWRIGHT_SEM:
            lease_cb(lease_id, "local-playwright")
            style_id = str((json.loads((pdir / "score.json").read_text(encoding="utf-8")).get("style") or {}).get("styleId") or "papercut_theatre")
            out_mp4.unlink(missing_ok=True); fb_env = {**base_env, **({"OPL_DISABLE_LOCAL_RENDERD": "1"} if (local_tripped or "local" in to_n) else {})}
            subprocess.run([str(python_bin or sys.executable), str(OPL_WB / "scripts/render_javascript_animation.py"), "--project-root", str(pdir), "--html-entry", "index.html", "--audio", str(audio_wav), "--output", str(out_mp4), "--fps", str(fps), "--requested-style-id", style_id, "--requested-renderer-id", "canvas2d", "--review-candidate"], check=True, capture_output=True, text=True, timeout=1200, env=fb_env)
            if not out_mp4.is_file() or out_mp4.stat().st_size < 500_000: raise RuntimeError(f"Fallback render failed on {ep_label}")
            return "local-playwright"
    finally: local_m4a.unlink(missing_ok=True)


render_on_cluster = render_episode_on_cluster
