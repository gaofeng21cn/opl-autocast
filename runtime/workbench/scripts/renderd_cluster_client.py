#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generic Multi-Node `opl-renderd` HTTP CAS + Zstd Cluster Client with 504/Timeout Circuit Breaker
and Multi-Engine v3 Capability-Aware Shot Dispatch.

Zero hardcoded private IPs, hostnames, or account names. Reads optional node topology from
`OPL_FLEET_YAML` or `${OPL_MATRIX_DATA_ROOT}/config/fleet.yaml`.
"""
from __future__ import annotations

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
LAN_HOST_SLOT_DIR = Path(os.environ.get("OPL_LAN_HOST_SLOT_DIR") or "/tmp/opl_lan_host_slots")

_ASSET_SHA_LOCK = threading.Lock()
_ASSET_SHA_CACHE: dict[tuple[int, int, int, int], str] = {}
_REMOTE_CAS_LOCK = threading.Lock()
_REMOTE_CAS_KNOWN: dict[str, set[str]] = {}
_RENDERD_HEALTH_LOCK = threading.Lock()
_RENDERD_HEALTH_CACHE: dict[str, tuple[float, bool, str, dict[str, Any]]] = {}
_RENDERD_ENGINES_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_TCP_SCREEN_CACHE: dict[str, tuple[float, bool]] = {}
_GPU_WOL_LOCK = threading.Lock()
_LAST_GPU_WOL_TS = 0.0
_CORETEXT_LANE_ACTIVE = threading.Event()
_LOCAL_PLAYWRIGHT_SEM = threading.Semaphore(1)

RENDERD_HTTP_TIMEOUT_SEC = max(120, int(os.environ.get("OPL_RENDERD_HTTP_TIMEOUT_SEC", "540")))
_BUNDLE_EXCLUDED_SUFFIXES = (".map", ".pyc", ".pyo", ".mp4", ".mov", ".avi", ".mkv", ".tmp")
_BUNDLE_EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".DS_Store", "node_modules"}


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{now_iso()}] {msg}", flush=True)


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
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _render_env() -> dict[str, str]:
    env = dict(os.environ)
    env["OPL_AUTOCAST_REMOTION_ROOT"] = str(OPL_WB)
    return env


def _load_fleet_yaml() -> dict[str, Any]:
    cands: list[Path] = []
    if os.environ.get("OPL_FLEET_YAML"):
        cands.append(Path(os.environ["OPL_FLEET_YAML"]).expanduser())
    for env_k in ("OPL_MATRIX_DATA_ROOT", "OPL_MATRIX_REPO_ROOT"):
        val = os.environ.get(env_k, "").strip()
        if val:
            cands.append(Path(val).expanduser() / "config" / "fleet.yaml")
    for p in cands:
        if p.is_file() and yaml is not None:
            try:
                doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                if isinstance(doc, dict):
                    return doc
            except Exception:
                continue
    return {"nodes": []}


def _load_cluster_nodes() -> list[dict[str, Any]]:
    fallback_eps: dict[str, str] = {}
    raw_fb = os.environ.get("OPL_RENDER_FALLBACK_ENDPOINTS_JSON") or os.environ.get("OPL_TAILSCALE_RENDER_ENDPOINTS_JSON") or "{}"
    try:
        parsed = json.loads(raw_fb)
        if isinstance(parsed, dict):
            fallback_eps = {str(k): str(v) for k, v in parsed.items()}
    except Exception:
        pass
    cfg = _load_fleet_yaml()
    nodes_out: list[dict[str, Any]] = []
    for nd in cfg.get("nodes") or []:
        if not isinstance(nd, dict):
            continue
        nid = str(nd.get("node_id") or "").strip()
        if int(nd.get("max_render_slots") or 0) <= 0:
            continue
        slots_obj = nd.get("slots") if isinstance(nd.get("slots"), dict) else {}
        slots = int(slots_obj.get("render_total") or nd.get("max_render_slots") or 0)
        eps = [str(e).strip() for e in (nd.get("render_endpoints") or []) if str(e).strip()]
        fb_ep = fallback_eps.get(nid)
        if fb_ep and fb_ep not in eps:
            eps.append(fb_ep)
        if not nid or slots <= 0 or not eps:
            continue
        os_fam = str(nd.get("os") or "").lower()
        caps = {str(c).lower() for c in (nd.get("capabilities") or [])}
        is_apple = (
            nid == "local"
            or "darwin" in os_fam
            or "macos" in os_fam
            or "coretext" in caps
            or eps[0].startswith("127.0.0.1:")
        )
        priority_rank = int(nd.get("render_priority") or (2 if is_apple else 1))
        nodes_out.append({
            "node_id": nid,
            "max_slots": slots,
            "endpoints": eps,
            "is_apple_coretext": is_apple,
            "_rank": priority_rank,
        })
    nodes_out.sort(key=lambda n: (n["_rank"], -n["max_slots"], n["node_id"]))
    return nodes_out


CLUSTER_NODES: list[dict[str, Any]] = _load_cluster_nodes()


def _fast_tcp_online(host_port: str) -> bool:
    now = time.monotonic()
    cached = _TCP_SCREEN_CACHE.get(host_port)
    if cached is not None:
        ttl = 12.0 if cached[1] else 4.0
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


def get_cached_node_engines(node_id: str, rd_caps: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Return cached `/healthz` `engines` capability dict for `node_id`."""
    if isinstance(rd_caps, dict):
        inline_eng = rd_caps.get("_engines") or rd_caps.get("engines")
        if isinstance(inline_eng, dict):
            return {str(k): dict(v) for k, v in inline_eng.items() if isinstance(v, dict)}
    with _RENDERD_HEALTH_LOCK:
        return dict(_RENDERD_ENGINES_CACHE.get(node_id) or {})


def probe_cluster_engines_union() -> dict[str, dict[str, Any]]:
    """Aggregate `/healthz` `engines` availability across all online cluster nodes.

    An engine is marked `available: True` if ANY online node reports it available,
    preventing unnecessary `visual_kind` downgrade when only a remote node hosts an engine.
    """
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


def node_supports_engine_request(
    node_id: str,
    rd_caps: dict[str, Any],
    *,
    engine_id: str | None = None,
    alpha: bool = False,
    time_offset_sec: float | None = None,
) -> bool:
    """Verify whether an online `opl-renderd` node satisfies engine, alpha, and time-slicing capabilities."""
    eff_engine = str(engine_id or "papercut_theatre").strip() or "papercut_theatre"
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
    tok = os.environ.get("OPL_RENDERD_TOKEN", "").strip()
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
    tok = os.environ.get("OPL_RENDERD_TOKEN", "").strip()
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
            tmp_mp4.write_bytes(mp4_data)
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

    Nodes lacking `engines[engine_id].available` (or `alpha_mov_output` / `time_offset_slicing`) are
    filtered out cleanly and NEVER added to `timed_out_nodes`.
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

    candidates: list[dict[str, Any]] = [
        n for n in CLUSTER_NODES
        if (not require_coretext or n.get("is_apple_coretext"))
    ]
    if not candidates and fallback_renderd_url:
        hp = fallback_renderd_url.replace("http://", "").replace("https://", "").rstrip("/")
        candidates = [{
            "node_id": "local-fallback",
            "max_slots": 2,
            "endpoints": [hp],
            "is_apple_coretext": True,
            "_rank": 1,
        }]

    remote_gpu = [n for n in candidates if not n.get("is_apple_coretext")]
    apple_nodes = [n for n in candidates if n.get("is_apple_coretext")]
    if remote_gpu:
        rank_groups: dict[int, list[dict[str, Any]]] = {}
        for nd in remote_gpu:
            rank_groups.setdefault(int(nd.get("_rank", 1) if nd.get("_rank") is not None else 1), []).append(nd)
        stable_seed = int.from_bytes(hashlib.sha256(shot_label.encode("utf-8")).digest()[:4], "little")
        rotated_gpu: list[dict[str, Any]] = []
        for rk in sorted(rank_groups):
            grp = rank_groups[rk]
            rot = stable_seed % len(grp)
            rotated_gpu.extend(grp[rot:] + grp[:rot])
        ordered = rotated_gpu + apple_nodes
    else:
        ordered = apple_nodes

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

    for wait_s in (0.4, 3.0, 12.0, 30.0):
        any_busy_only = False
        capable_online = 0
        for node in ordered:
            nid = node["node_id"]
            if nid in timed_out_nodes or nid in fenced_nodes:
                continue
            ok_h, rd_url, rd_caps = _probe_node_renderd(node)
            if not ok_h:
                continue
            if not node_supports_engine_request(
                nid,
                rd_caps,
                engine_id=eff_engine,
                alpha=alpha,
                time_offset_sec=time_offset_sec,
            ):
                # Capability filter ONLY — strictly never trips `timed_out_nodes` circuit breaker!
                capability_skipped_nodes.add(nid)
                continue

            capable_online += 1
            eff_slots = min(int(node["max_slots"]), 3)
            slot_fh = _try_acquire_node_slot(nid, max(1, eff_slots), wait_sec=wait_s)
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
                        max(2, eff_slots * 2),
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
    """Render MP4 via online `opl-renderd` cluster with single-attempt 504/timeout circuit breaking."""
    import v3_batch_lease_gate as _v3_gate

    _v3_gate.enforce_v3_lease_for_batch(
        scope="cluster_render",
        episode_count=1,
        episode_tag=f"{series_id}:{ep_label}",
        lease_id=lease_id,
        allow_campaign_driver=False,
    )
    lease_cb = on_lease_node_update or update_v3_remediation_lease_node
    eligible_nodes = [
        n for n in CLUSTER_NODES
        if (not require_coretext or n.get("is_apple_coretext"))
    ]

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

        long_ep_threshold = float(os.environ.get("OPL_RENDER_LONG_EPISODE_SEC", "180") or 180.0)
        ep_dur_sec = _probe_episode_duration_sec(pdir, audio_wav)
        is_long_episode = ep_dur_sec >= long_ep_threshold and not require_coretext

        remote_gpu = [n for n in eligible_nodes if not n.get("is_apple_coretext")]
        apple_nodes = [n for n in eligible_nodes if n.get("is_apple_coretext")]
        if remote_gpu:
            rot = abs(hash(ep_label)) % len(remote_gpu)
            if is_long_episode:
                ordered = remote_gpu
            elif _CORETEXT_LANE_ACTIVE.is_set() and not require_coretext:
                ordered = remote_gpu[rot:] + remote_gpu[:rot]
            else:
                ordered = remote_gpu[rot:] + remote_gpu[:rot] + apple_nodes
        else:
            ordered = apple_nodes

        all_candidates = ordered if ordered == apple_nodes else (ordered + [n for n in apple_nodes if n not in ordered])
        timed_out_nodes: set[str] = set()
        fenced_nodes: set[str] = set()
        local_renderd_tripped = False
        allow_apple_overflow = False
        if is_long_episode and remote_gpu:
            if not any(_probe_node_renderd(gn)[0] for gn in remote_gpu):
                _maybe_trigger_gpu_wol(f"long_{ep_label}")

        for wait_s in (0.6, 4.0, 14.0, 35.0, 75.0, 120.0, 120.0):
            cur_ordered = all_candidates if (wait_s >= 75.0 or allow_apple_overflow) else ordered
            any_busy_only = False
            online_non_tripped = 0
            for node in cur_ordered:
                if node["node_id"] in timed_out_nodes or node["node_id"] in fenced_nodes:
                    continue
                ok_h, rd_url, rd_caps = _probe_node_renderd(node)
                if not ok_h:
                    continue
                online_non_tripped += 1
                eff_slots = 1 if (is_long_episode and node.get("is_apple_coretext")) else min(int(node["max_slots"]), 2)
                slot_fh = _try_acquire_node_slot(node["node_id"], max(1, eff_slots), wait_sec=wait_s)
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
                        lease_cb(lease_id, node["node_id"])
                        req_meta: dict[str, Any] = {}
                        ok_r, retry_miss, used_nid = _post_renderd_job(
                            rd_url,
                            node["node_id"],
                            local_tar,
                            out_mp4,
                            fps,
                            max(4, eff_slots * 2),
                            ep_label,
                            cas_links=cas_links if use_cas else None,
                            bundle_codec=codec,
                            uploaded_hashes=[h for h, _ in blobs],
                            out_meta=req_meta,
                        )
                        if ok_r and out_mp4.is_file() and out_mp4.stat().st_size >= 500_000:
                            return used_nid
                        if req_meta.get("version_fenced"):
                            fenced_nodes.add(node["node_id"])
                            online_non_tripped = max(0, online_non_tripped - 1)
                            break
                        if req_meta.get("timed_out"):
                            timed_out_nodes.add(node["node_id"])
                            if node["node_id"] == "local" or any(str(ep).startswith(("127.0.0.1:", "localhost:")) for ep in (node.get("endpoints") or [])):
                                local_renderd_tripped = True
                            online_non_tripped = max(0, online_non_tripped - 1)
                            log(
                                f"[RENDERD CIRCUIT-BREAK {node['node_id']}] {ep_label} "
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
                if len(cur_ordered) < len(all_candidates):
                    allow_apple_overflow = True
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
