#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified OPL AutoCast Fleet Dual-CUDA Router (`voice_engine 3.0.0`, Breeze TTS 2)."""
from __future__ import annotations

import concurrent.futures as _cf, http.client, io, json, os, tarfile, threading, time, urllib.parse, uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import _opl_audio_codec as _audio_codec
import fleet_cuda_pool as _fcp
from workbench_core.node_config import get_setting as _v4_cfg_get

_DETERMINISTIC_ERR_TOKS = ("ValueError", "TypeError", "KeyError", "NameError", "AttributeError", "SyntaxError", "AssertionError", "ZeroDivisionError", "ImportError", "FileNotFoundError", "UnboundLocalError")
_is_deterministic_worker_error = lambda sc, body: sc in (400, 409) or (sc in (500, 502) and any(t in body for t in _DETERMINISTIC_ERR_TOKS))


def dashboard_node_id(raw_node_id: str) -> str:
    low = str(raw_node_id or "").strip().lower()
    return next((tag for keys, tag in ((("workstation", "4090"), "ws-4090"), (("nuc", "3090"), "ws-3090"), (("mbp-i9", "pub-03"), "pub-03"), (("m4max",), "ws-m4max"), (("mini", "m5"), "ws-m5")) if any(k in low for k in keys)), "ws-m5" if (low == "local" or low.startswith("local-")) else (low or "ws-m5"))


def _report_active_v3_lease_worker_node(worker_node: str) -> bool:
    lid, tok, cn = _v4_cfg_get("active_v3_lease_id", "").strip(), _v4_cfg_get("active_v3_claim_token", "").strip(), str(worker_node or "").strip()
    if not lid or not tok or not cn: return False
    api = (_v4_cfg_get("state_api_url") or "http://127.0.0.1:18950").strip().rstrip("/")
    btok = _v4_cfg_get("state_bearer_token", "").strip()
    if not btok and (tp := Path.home() / ".config/opl/matrix-state-api.token").is_file():
        try: btok = tp.read_text(encoding="utf-8").strip()
        except OSError: btok = ""
    conn = None
    try:
        pu = urllib.parse.urlparse(api)
        conn = (http.client.HTTPSConnection if pu.scheme == "https" else http.client.HTTPConnection)(pu.hostname or "127.0.0.1", pu.port or (443 if pu.scheme == "https" else 80), timeout=2.0)
        body = json.dumps({"lease_id": lid, "claim_token": tok, "extend_sec": 300, "worker_node": cn}).encode("utf-8")
        conn.request("POST", f"{pu.path.rstrip('/')}/v1/leases/heartbeat", body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body)), **({"Authorization": f"Bearer {btok}"} if btok else {})})
        resp = conn.getresponse(); resp.read(); return resp.status == 200
    except Exception: return False
    finally:
        if conn:
            try: conn.close()
            except Exception: pass


map_remote_anchor_path = lambda local_ref, remote_root=None: f"{str(remote_root or _fcp.REMOTE_TTS_ROOT).rstrip('/')}/anchors/{Path(str(local_ref)).name}" if local_ref else None


def discover_studio_cuda_anchors(studio_root: Path, settings: dict[str, Any] | None = None, *, remote_root: str | None = None) -> dict[str, Path]:
    r_root, anchors = str(remote_root or _fcp.REMOTE_TTS_ROOT).rstrip("/"), {}
    for k in ("reference", "prompt_wav_path") if isinstance(settings, dict) else ():
        if (rv := str(settings.get(k) or "").strip()) and (lp := Path(rv).expanduser()).is_file(): anchors[map_remote_anchor_path(str(lp), r_root)] = lp.resolve()  # type: ignore[index]
    roots = ([studio_root / "assets/authors"] if (studio_root / "assets/authors").is_dir() else []) + (sorted(studio_root.parent.glob("*/assets/authors")) if studio_root.parent.name == "studios" else []) + (sorted((Path.home() / "Library/Application Support/OPL/opl/assets").glob("*/authors")) if (Path.home() / "Library/Application Support/OPL/opl/assets").is_dir() else [])
    for ar in dict.fromkeys(r for r in roots if r.is_dir()):
        for wp in sorted(ar.glob("*/*.wav")):
            if wp.is_file() and (rk := map_remote_anchor_path(str(wp), r_root)) and rk not in anchors: anchors[rk] = wp.resolve()
    return anchors


def _probe_daemon_streams_max(daemon_url: str, *, is_local_daemon: bool, fallback_shards: int = 1) -> int:
    if is_local_daemon or not (pu := urllib.parse.urlparse(str(daemon_url or "").rstrip("/"))).hostname: return 1 if is_local_daemon else max(1, int(fallback_shards or 1))
    conn = http.client.HTTPConnection(pu.hostname, pu.port or 18940, timeout=1.2)
    try:
        conn.request("GET", "/healthz"); resp = conn.getresponse(); raw = resp.read()
        if resp.status == 200 and raw and (sm := (d := json.loads(raw.decode("utf-8"))).get("streams_max") or d.get("workers_max")) is not None and int(sm) >= 1: return int(sm)
    except Exception: pass
    finally:
        try: conn.close()
        except Exception: pass
    return max(1, int(fallback_shards or 1))


def build_cuda_daemon_shard_payload(req_doc: dict[str, Any], *, is_local_daemon: bool, run_tag: str) -> tuple[dict[str, Any], dict[str, Path], list[dict[str, Any]]]:
    _ = is_local_daemon; beats = list(req_doc.get("beats") or [])
    if not beats: raise ValueError("empty_beats_in_shard")
    run_dir, k2out, patched = f"{_fcp.REMOTE_TTS_ROOT}/runs/{run_tag}", {}, []
    _rp = lambda pv: [{**it, "wav": map_remote_anchor_path(str(it["wav"]))} if (isinstance(it, dict) and it.get("wav")) else it for it in pv] if isinstance(pv, list) else pv
    for b in beats:
        k = str(b["key"]); k2out[k] = Path(str(b["output"])); bc = {**b, "output": f"{run_dir}/{k}.wav"}
        for fk in ("reference", "prompt_wav_path"):
            if bc.get(fk): bc[fk] = map_remote_anchor_path(str(bc[fk]))
        for pk in ("two_turn_anchor_pair", "brand_anchor_pair"):
            if isinstance(bc.get(pk), list): bc[pk] = _rp(bc[pk])
        if isinstance(bc.get("runtime_profile"), dict):
            bc["runtime_profile"] = {**bc["runtime_profile"], **{pk: _rp(bc["runtime_profile"][pk]) for pk in ("two_turn_anchor_pair", "brand_anchor_pair") if isinstance(bc["runtime_profile"].get(pk), list)}}
        patched.append(bc)
    rt = {**dict(req_doc.get("runtime_profile") or {})}
    for pk in ("two_turn_anchor_pair", "brand_anchor_pair"):
        if isinstance(rt.get(pk), list): rt[pk] = _rp(rt[pk])
    return {**req_doc, "device": "cuda", "runtime_root": _fcp.REMOTE_TTS_ROOT, "model_root": _fcp.REMOTE_MODEL_ROOT, "reference": map_remote_anchor_path(str(req_doc["reference"])) if req_doc.get("reference") else None, **({"prompt_wav_path": map_remote_anchor_path(str(req_doc["prompt_wav_path"]))} if req_doc.get("prompt_wav_path") else {}), "runtime_profile": rt, "required_sub_engines": {"voice_engine": "3.0.0"}, "beats": patched}, k2out, patched


def _json_reply(handler: BaseHTTPRequestHandler, status: int, body: bytes) -> None:
    handler.send_response(status); handler.send_header("Content-Type", "application/json"); handler.send_header("Content-Length", str(len(body))); handler.end_headers(); handler.wfile.write(body)


class FleetCudaWholeEpisodeProxy:
    """Localhost `/synthesize-shard` proxy forwarding whole-episode batches to a leased Fleet CUDA daemon."""

    def __init__(self, cuda_node: _fcp.LeasedCudaNode) -> None:
        self.node, self.short_id, self.is_local_daemon = cuda_node, dashboard_node_id(cuda_node.node_id), False
        self.hw_streams = _probe_daemon_streams_max(str(cuda_node.daemon_url or "").rstrip("/"), is_local_daemon=False, fallback_shards=int(getattr(cuda_node, "max_shards", 0) or 1))
        self.latest_receipt: dict[str, Any] = {}; self._lock, self._hw_sem, outer = threading.Lock(), threading.BoundedSemaphore(self.hw_streams), self

        class _H(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None: return
            def do_GET(self) -> None:
                _json_reply(self, 200, json.dumps({"ok": True, "node_id": outer.short_id, "gpu_name": outer.node.gpu_name}).encode()) if self.path.startswith("/healthz") else self.send_error(404)
            def do_POST(self) -> None:
                if not self.path.startswith("/synthesize-shard"): self.send_error(404); return
                try:
                    req_doc = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode("utf-8"))
                    rp, k2out, patched = build_cuda_daemon_shard_payload(req_doc, is_local_daemon=outer.is_local_daemon, run_tag=f"ac300_{uuid.uuid4().hex[:8]}")
                    d_url = str(outer.node.daemon_url or "").rstrip("/"); pu = urllib.parse.urlparse(d_url)
                    req_fmt = _fcp.select_daemon_wire_format(d_url, outer.node.daemon_formats)
                    qwr = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("queue_wait_sec") or [""])[0].strip()
                    qws = f"&queue_wait_sec={float(qwr):g}" if (qwr and qwr.replace(".", "", 1).isdigit() and float(qwr) > 0) else ""
                    out_raw = json.dumps(rp, ensure_ascii=False).encode("utf-8")
                    with outer._hw_sem:
                        if not outer.is_local_daemon: _report_active_v3_lease_worker_node(outer.short_id)
                        t0, sc, tar_raw, rec_hdr, last_err = time.perf_counter(), 0, b"", "", ""
                        for att in range(1, 4):
                            conn = http.client.HTTPConnection(pu.hostname or "127.0.0.1", pu.port or 18940, timeout=1800)
                            try:
                                conn.request("POST", f"/synthesize-shard?format={req_fmt}{qws}", body=out_raw, headers=_fcp._tts_auth_headers({"Content-Type": "application/json", "Content-Length": str(len(out_raw)), "Connection": "close"}))
                                resp = conn.getresponse(); tar_raw, rec_hdr, sc = resp.read(), resp.getheader("x-opl-tts-receipt") or "", resp.status
                                if sc == 200 and tar_raw: break
                                et = tar_raw[:400].decode("utf-8", "replace"); last_err = f"http_{sc}:{et}"
                                if sc == 401 or (sc == 503 and qws and "daemon_streams_busy" in et) or _is_deterministic_worker_error(sc, et): break
                            except Exception as exc: last_err = repr(exc)
                            finally: conn.close()
                            if att < 3: time.sleep(1.5 * att)
                        dt_s = round(time.perf_counter() - t0, 2)
                    if sc == 503 and qws and "daemon_streams_busy" in last_err:
                        _json_reply(self, 503, json.dumps({"ok": False, "detail": "daemon_streams_busy", "error": last_err}).encode()); return
                    if sc != 200 or not tar_raw: raise RuntimeError(f"fleet_cuda_daemon_failed({outer.short_id}):{last_err}")
                    flacs: list[tuple[str, bytes]] = []
                    with tarfile.open(fileobj=io.BytesIO(tar_raw), mode="r:") as tf:
                        for m in tf.getmembers():
                            if not m.isfile() or "/" in m.name or ".." in m.name or (stem := Path(m.name).stem) not in k2out or (fh := tf.extractfile(m)) is None: continue
                            mb = fh.read()
                            if m.name.lower().endswith(".flac"): flacs.append((stem, mb))
                            else: dst = k2out[stem]; dst.parent.mkdir(parents=True, exist_ok=True); dst.write_bytes(mb)
                    def _dec(it: tuple[str, bytes]) -> None: dst = k2out[it[0]]; dst.parent.mkdir(parents=True, exist_ok=True); _audio_codec.flac_bytes_to_wav_file(it[1], dst)
                    if len(flacs) > 1:
                        with _cf.ThreadPoolExecutor(max_workers=min(8, len(flacs))) as dp: list(dp.map(_dec, flacs))
                    elif flacs: _dec(flacs[0])
                    if (miss := [k for k, p in k2out.items() if not p.is_file() or p.stat().st_size < 512]): raise RuntimeError(f"missing_synthesized_wavs:{miss[:3]}")
                    try: ri = json.loads(urllib.parse.unquote(rec_hdr)) if rec_hdr else {}
                    except Exception: ri = {}
                    summary = {"node_id": outer.short_id, "gpu_name": outer.node.gpu_name, "device": "cuda", "voice_engine": "3.0.0", "units": len(patched), "seconds": dt_s, "rtf": ri.get("rtf"), "wire_bytes": len(tar_raw), "tts_backend": ri.get("tts_backend") or "breeze_tts_2"}
                    with outer._lock: outer.latest_receipt = summary
                    _json_reply(self, 200, json.dumps({"ok": True, "cuda_receipt": summary}).encode())
                except Exception as exc: _json_reply(self, 502, json.dumps({"ok": False, "error": repr(exc)}).encode())

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _H); self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name=f"autocast-cuda-{self.short_id}"); self._thread.start()

    def close(self) -> None:
        try: self._server.shutdown(); self._server.server_close()
        except Exception: pass


class DualCudaRoundRobinRouter:
    """Round-robin localhost `/synthesize-shard` router across leased Dual-CUDA proxies with elastic yield."""

    def __init__(self, proxies: list[FleetCudaWholeEpisodeProxy], cuda_pool: _fcp.FleetCudaLeasePool | None = None) -> None:
        if not proxies: raise ValueError("No FleetCudaWholeEpisodeProxy backends supplied")
        self.proxies, self.cuda_pool, self._extra_proxies = list(proxies), cuda_pool, []
        self._idx, self._lock, self.last_receipt, outer = 0, threading.Lock(), {}, self

        def _sync_pool_proxies(prune: bool = False) -> None:
            with outer._lock:
                if prune: outer.proxies = [p for p in outer.proxies if not getattr(getattr(p, "node", None), "released", False)]
                known = {p.node.node_id for p in outer.proxies if getattr(p, "node", None) and not getattr(p.node, "released", False)}
                for cn in list(outer.cuda_pool.nodes if outer.cuda_pool else ()):
                    if cn.daemon_url and cn.node_id not in known and not cn.released:
                        npx = FleetCudaWholeEpisodeProxy(cn); outer.proxies.append(npx); outer._extra_proxies.append(npx)

        class _H(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None: return
            def do_GET(self) -> None:
                active = [p.short_id for p in outer.proxies if not getattr(getattr(p, "node", None), "released", False) and not getattr(getattr(p, "node", None), "draining", False)]
                _json_reply(self, 200, json.dumps({"ok": True, "backends": active}).encode()) if self.path.startswith("/healthz") else self.send_error(404)
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or "0"))
                if outer.cuda_pool and hasattr(outer.cuda_pool, "check_and_apply_yield_directives"):
                    outer.cuda_pool.check_and_apply_yield_directives()
                    if len(outer.cuda_pool.active_cuda_nodes()) < outer.cuda_pool.desired_max_nodes and outer.cuda_pool.try_reexpand_pool() > 0: _sync_pool_proxies()
                _usable = lambda: [p for p in outer.proxies if not getattr(getattr(p, "node", None), "released", False) and not getattr(getattr(p, "node", None), "draining", False)]
                with outer._lock: usable = _usable()
                if not usable and outer.cuda_pool and hasattr(outer.cuda_pool, "reacquire_after_turn_yield") and outer.cuda_pool.reacquire_after_turn_yield() > 0:
                    _sync_pool_proxies(prune=True)
                    with outer._lock: usable = _usable()
                if not usable: _json_reply(self, 503, b'{"ok":false,"error":"all_cuda_backends_yielded_or_unavailable"}'); return
                with outer._lock: si = outer._idx % len(usable); outer._idx = (outer._idx + 1) % max(1, len(usable))
                def _try(px: FleetCudaWholeEpisodeProxy, rpath: str) -> tuple[int, bytes]:
                    pn = getattr(px, "node", None)
                    if pn is not None:
                        with outer._lock: pn.inflight_shards = int(getattr(pn, "inflight_shards", 0)) + 1
                    conn = http.client.HTTPConnection("127.0.0.1", px.port, timeout=1800)
                    try: conn.request("POST", rpath, body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))}); r = conn.getresponse(); return r.status, r.read()
                    except Exception as exc: return 502, json.dumps({"ok": False, "error": repr(exc)}).encode()
                    finally:
                        conn.close()
                        if pn is not None:
                            with outer._lock: pn.inflight_shards = max(0, int(getattr(pn, "inflight_shards", 1)) - 1)
                        if outer.cuda_pool and hasattr(outer.cuda_pool, "check_and_apply_yield_directives"): outer.cuda_pool.check_and_apply_yield_directives()
                try: q_wait = max(0.0, float(_v4_cfg_get("cuda_router_queue_wait_sec", "12") or "12"))
                except ValueError: q_wait = 12.0
                fast_fo, last_sc, last_raw = (len(usable) >= 2 and "queue_wait_sec=" not in self.path), 502, b'{"ok":false,"error":"all_cuda_backends_failed"}'
                all_busy = bool(fast_fo and q_wait > 0)
                for off in range(len(usable)):
                    px = usable[(si + off) % len(usable)]; pn = getattr(px, "node", None)
                    if getattr(pn, "released", False) or getattr(pn, "draining", False): continue
                    ep = f"{self.path}{'&' if '?' in self.path else '?'}queue_wait_sec={q_wait:g}" if (fast_fo and q_wait > 0) else self.path
                    last_sc, last_raw = _try(px, ep)
                    if last_sc == 200:
                        all_busy = False
                        try:
                            if isinstance(rc := json.loads(last_raw.decode("utf-8")).get("cuda_receipt"), dict):
                                with outer._lock: outer.last_receipt = dict(rc)
                        except Exception: pass
                        break
                    rt = last_raw.decode("utf-8", "replace")
                    if last_sc == 503 and "daemon_streams_busy" in rt: continue
                    all_busy = False
                    if _is_deterministic_worker_error(last_sc, rt): break
                if all_busy and fast_fo and not getattr(getattr(usable[si % len(usable)], "node", None), "released", False):
                    last_sc, last_raw = _try(usable[si % len(usable)], self.path)
                    if last_sc == 200:
                        try:
                            if isinstance(rc := json.loads(last_raw.decode("utf-8")).get("cuda_receipt"), dict):
                                with outer._lock: outer.last_receipt = dict(rc)
                        except Exception: pass
                _json_reply(self, last_sc, last_raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _H); self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="autocast-dual-cuda-rr"); self._thread.start()

    def close(self) -> None:
        try: self._server.shutdown(); self._server.server_close()
        except Exception: pass
        for epx in list(self._extra_proxies): epx.close()


def should_auto_route_fleet_cuda(settings: dict[str, Any]) -> bool:
    if str(settings.get("definition") or "") != "breeze_tts_2": return False
    try:
        import opl_tts_client as _otc
        if (gw := _otc.resolve_fleet_gateway_url()) and _otc.probe_gateway_reachable(gw): return False
    except Exception: pass
    if _v4_cfg_get("auto_fleet_cuda", "1").strip() == "0" or _v4_cfg_get("disable_local_tts_daemon", "0").strip() == "1": return False
    if os.environ.get("PYTEST_CURRENT_TEST") and _v4_cfg_get("force_auto_fleet_cuda_in_tests", "0").strip() != "1": return False
    if _v4_cfg_get("bili_dual_cuda_proxy_active", None) == "1" or _v4_cfg_get("fleet_cuda_proxy_active", None) == "1" or int(_v4_cfg_get("local_tts_port", "18940") or "18940") != 18940: return False
    return not (mr := str(settings.get("model_root") or "").strip()) or Path(mr).expanduser().is_dir()


@contextmanager
def auto_fleet_cuda_proxy_scope(studio_root: Path, settings: dict[str, Any]) -> Iterator[DualCudaRoundRobinRouter | None]:
    if not should_auto_route_fleet_cuda(settings): yield None; return
    keys = ("OPL_LOCAL_TTS_PORT", "OPL_FLEET_CUDA_PROXY_ACTIVE"); saved = {k: os.environ.get(k) for k in keys}
    pool, proxies, router = None, [], None
    try:
        pool = _fcp.acquire_cuda_pool(owner_prefix="autocast-v300-cuda", local_worker_py=Path(__file__).with_name("tts_worker.py"), local_anchor_wavs=discover_studio_cuda_anchors(studio_root, settings), required_sub_engines={"voice_engine": "3.0.0"}, max_nodes=max(1, int(_v4_cfg_get("auto_fleet_cuda_max_nodes", "1") or "1")), ttl_seconds=_fcp.DEFAULT_LEASE_TTL_SECONDS, allow_wake=True, wait_if_busy=True)
        pool.__enter__()
        proxies = [FleetCudaWholeEpisodeProxy(cn) for cn in list(pool.nodes) if cn.daemon_url]
        if not proxies: raise RuntimeError("Fleet Dual-CUDA auto-routing acquired 0 daemon-backed CUDA nodes")
        router = DualCudaRoundRobinRouter(proxies, cuda_pool=pool)
        os.environ["OPL_LOCAL_TTS_PORT"], os.environ["OPL_FLEET_CUDA_PROXY_ACTIVE"] = str(router.port), "1"
        yield router
    finally:
        if router: router.close()
        for px in proxies: px.close()
        if pool: pool.__exit__(None, None, None)
        for k, v in saved.items(): os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
