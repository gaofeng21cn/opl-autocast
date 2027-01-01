#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified OPL AutoCast Fleet Dual-CUDA Router (`voice_engine 3.0.0`, Breeze TTS 2).

Routes whole-episode Breeze TTS 2 synthesis (`ws-4090` + `ws-3090`, 48 kHz polyphase PCM)
through Fleet Dual-CUDA daemons with zero local MPS spillover.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import concurrent.futures as _cf
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tarfile
import threading
import time
import urllib.parse
import uuid
from typing import Any, Iterator

import _opl_audio_codec as _audio_codec
import fleet_cuda_pool as _fcp


_DETERMINISTIC_WORKER_ERROR_TOKENS = (
    "ValueError",
    "TypeError",
    "KeyError",
    "NameError",
    "AttributeError",
    "SyntaxError",
    "AssertionError",
    "ZeroDivisionError",
    "ImportError",
    "FileNotFoundError",
    "UnboundLocalError",
)


def _is_deterministic_worker_error(status_code: int, body_text: str) -> bool:
    """Return True when retrying on the same or sibling GPU node cannot fix a code/data fault."""
    if status_code in (400, 409):
        return True
    if status_code in (500, 502):
        return any(tok in body_text for tok in _DETERMINISTIC_WORKER_ERROR_TOKENS)
    return False


def dashboard_node_id(raw_node_id: str) -> str:
    low = str(raw_node_id or "").strip().lower()
    if "workstation" in low or "4090" in low:
        return "ws-4090"
    if "nuc" in low or "3090" in low:
        return "ws-3090"
    if "mbp-i9" in low or "pub-03" in low:
        return "pub-03"
    if "m4max" in low:
        return "ws-m4max"
    if "mini" in low or "m5" in low or low == "local" or low.startswith("local-"):
        return "ws-m5"
    return low or "ws-m5"


def _report_active_v3_lease_worker_node(worker_node: str) -> bool:
    """Best-effort fail-open heartbeat updating active V3 lease `worker_node` to the actual CUDA node."""
    lease_id = _v4_cfg_get('active_v3_lease_id', "").strip()
    claim_token = _v4_cfg_get('active_v3_claim_token', "").strip()
    clean_node = str(worker_node or "").strip()
    if not lease_id or not claim_token or not clean_node:
        return False
    api_url = (_v4_cfg_get("state_api_url") or "http://127.0.0.1:18950").strip().rstrip("/")
    token = _v4_cfg_get("state_bearer_token", "").strip()
    if not token:
        tok_path = Path.home() / ".config/opl/matrix-state-api.token"
        try:
            if tok_path.is_file():
                token = tok_path.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    conn = None
    try:
        parsed = urllib.parse.urlparse(api_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        base_path = parsed.path.rstrip("/")
        conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port, timeout=2.0)
        body = json.dumps(
            {
                "lease_id": lease_id,
                "claim_token": claim_token,
                "extend_sec": 300,
                "worker_node": clean_node,
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request("POST", f"{base_path}/v1/leases/heartbeat", body=body, headers=headers)
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def map_remote_anchor_path(local_ref_str: str | None, remote_root: str | None = None) -> str | None:
    if not local_ref_str:
        return None
    r_root = str(remote_root or _fcp.REMOTE_TTS_ROOT).rstrip("/")
    name = Path(str(local_ref_str)).name
    return f"{r_root}/anchors/{name}"


def discover_studio_cuda_anchors(
    studio_root: Path,
    settings: dict[str, Any] | None = None,
    *,
    remote_root: str | None = None,
) -> dict[str, Path]:
    """Collect active episode anchors and studio author `.wav` anchors generically (zero persona hardcoding)."""
    r_root = str(remote_root or _fcp.REMOTE_TTS_ROOT).rstrip("/")
    anchors: dict[str, Path] = {}

    if isinstance(settings, dict):
        for k in ("reference", "prompt_wav_path"):
            raw_v = str(settings.get(k) or "").strip()
            if raw_v:
                lp = Path(raw_v).expanduser()
                if lp.is_file():
                    rp = map_remote_anchor_path(str(lp), r_root)
                    if rp:
                        anchors[rp] = lp.resolve()

    author_roots: list[Path] = []
    if (studio_root / "assets/authors").is_dir():
        author_roots.append(studio_root / "assets/authors")
    if studio_root.parent.name == "studios":
        for sib in sorted(studio_root.parent.glob("*/assets/authors")):
            if sib.is_dir() and sib not in author_roots:
                author_roots.append(sib)
    app_sup = Path.home() / "Library/Application Support/OPL/opl/assets"
    if app_sup.is_dir():
        for ext_a in sorted(app_sup.glob("*/authors")):
            if ext_a.is_dir() and ext_a not in author_roots:
                author_roots.append(ext_a)

    for a_root in author_roots:
        for wav_p in sorted(a_root.glob("*/*.wav")):
            if not wav_p.is_file():
                continue
            r_key = map_remote_anchor_path(str(wav_p), r_root)
            if r_key and r_key not in anchors:
                anchors[r_key] = wav_p.resolve()

    return anchors


def _probe_daemon_streams_max(daemon_url: str, *, is_local_daemon: bool, fallback_shards: int = 1) -> int:
    if is_local_daemon:
        return 1
    parsed = urllib.parse.urlparse(str(daemon_url or "").rstrip("/"))
    if parsed.hostname:
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port or 18940, timeout=1.2)
        try:
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status == 200 and raw:
                doc = json.loads(raw.decode("utf-8"))
                s_max = doc.get("streams_max")
                if s_max is None:
                    s_max = doc.get("workers_max")
                if s_max is not None and int(s_max) >= 1:
                    return int(s_max)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
    return max(1, int(fallback_shards or 1))


def build_cuda_daemon_shard_payload(
    req_doc: dict[str, Any],
    *,
    is_local_daemon: bool,
    run_tag: str,
) -> tuple[dict[str, Any], dict[str, Path], list[dict[str, Any]]]:
    """Translate local episode beat paths and Breeze two-turn anchor pairs for remote CUDA daemons."""
    _ = is_local_daemon
    beats = list(req_doc.get("beats") or [])
    if not beats:
        raise ValueError("empty_beats_in_shard")
    key_to_local_out: dict[str, Path] = {}
    patched_beats: list[dict[str, Any]] = []
    run_dir = f"{_fcp.REMOTE_TTS_ROOT}/runs/{run_tag}"

    def _remap_pair(pair_val: Any) -> Any:
        if not isinstance(pair_val, list):
            return pair_val
        out_p = []
        for item in pair_val:
            if isinstance(item, dict) and item.get("wav"):
                out_p.append({**item, "wav": map_remote_anchor_path(str(item["wav"]))})
            else:
                out_p.append(item)
        return out_p

    for b in beats:
        k = str(b["key"])
        key_to_local_out[k] = Path(str(b["output"]))
        b_copy = dict(b)
        b_copy["output"] = f"{run_dir}/{k}.wav"
        if b_copy.get("reference"):
            b_copy["reference"] = map_remote_anchor_path(str(b_copy["reference"]))
        if b_copy.get("prompt_wav_path"):
            b_copy["prompt_wav_path"] = map_remote_anchor_path(str(b_copy["prompt_wav_path"]))
        if isinstance(b_copy.get("two_turn_anchor_pair"), list):
            b_copy["two_turn_anchor_pair"] = _remap_pair(b_copy["two_turn_anchor_pair"])
        if isinstance(b_copy.get("brand_anchor_pair"), list):
            b_copy["brand_anchor_pair"] = _remap_pair(b_copy["brand_anchor_pair"])
        if isinstance(b_copy.get("runtime_profile"), dict):
            brp = dict(b_copy["runtime_profile"])
            if isinstance(brp.get("two_turn_anchor_pair"), list):
                brp["two_turn_anchor_pair"] = _remap_pair(brp["two_turn_anchor_pair"])
            if isinstance(brp.get("brand_anchor_pair"), list):
                brp["brand_anchor_pair"] = _remap_pair(brp["brand_anchor_pair"])
            b_copy["runtime_profile"] = brp
        patched_beats.append(b_copy)

    rt_prof = dict(req_doc.get("runtime_profile") or {})
    if isinstance(rt_prof.get("two_turn_anchor_pair"), list):
        rt_prof["two_turn_anchor_pair"] = _remap_pair(rt_prof["two_turn_anchor_pair"])
    if isinstance(rt_prof.get("brand_anchor_pair"), list):
        rt_prof["brand_anchor_pair"] = _remap_pair(rt_prof["brand_anchor_pair"])

    remote_payload: dict[str, Any] = {
        **req_doc,
        "device": "cuda",
        "runtime_root": _fcp.REMOTE_TTS_ROOT,
        "model_root": _fcp.REMOTE_MODEL_ROOT,
        "reference": map_remote_anchor_path(str(req_doc["reference"])) if req_doc.get("reference") else None,
        "runtime_profile": rt_prof,
        "required_sub_engines": {"voice_engine": "3.0.0"},
        "beats": patched_beats,
    }
    if req_doc.get("prompt_wav_path"):
        remote_payload["prompt_wav_path"] = map_remote_anchor_path(str(req_doc["prompt_wav_path"]))
    return remote_payload, key_to_local_out, patched_beats


class FleetCudaWholeEpisodeProxy:
    """Localhost `/synthesize-shard` proxy forwarding whole-episode batches to a leased Fleet CUDA daemon."""

    def __init__(self, cuda_node: _fcp.LeasedCudaNode) -> None:
        self.node = cuda_node
        self.short_id = dashboard_node_id(cuda_node.node_id)
        d_url_init = str(cuda_node.daemon_url or "").rstrip("/")
        self.is_local_daemon = False
        self.hw_streams = _probe_daemon_streams_max(
            d_url_init,
            is_local_daemon=False,
            fallback_shards=int(getattr(cuda_node, "max_shards", 0) or 1),
        )
        self.latest_receipt: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._hw_sem = threading.BoundedSemaphore(self.hw_streams)
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/healthz"):
                    raw = json.dumps(
                        {"ok": True, "node_id": outer.short_id, "gpu_name": outer.node.gpu_name}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_error(404)

            def do_POST(self) -> None:
                if not self.path.startswith("/synthesize-shard"):
                    self.send_error(404)
                    return
                clen = int(self.headers.get("Content-Length") or "0")
                body_bytes = self.rfile.read(clen)
                try:
                    req_doc = json.loads(body_bytes.decode("utf-8"))
                    run_tag = f"ac300_{uuid.uuid4().hex[:8]}"
                    remote_payload, key_to_local_out, patched_beats = build_cuda_daemon_shard_payload(
                        req_doc,
                        is_local_daemon=outer.is_local_daemon,
                        run_tag=run_tag,
                    )
                    d_url = str(outer.node.daemon_url or "").rstrip("/")
                    parsed = urllib.parse.urlparse(d_url)
                    req_fmt = _fcp.select_daemon_wire_format(d_url, outer.node.daemon_formats)
                    q_params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    q_wait_raw = (q_params.get("queue_wait_sec") or [""])[0].strip()
                    q_wait_suffix = ""
                    if q_wait_raw:
                        try:
                            q_wait_val = float(q_wait_raw)
                            if q_wait_val > 0.0:
                                q_wait_suffix = f"&queue_wait_sec={q_wait_val:g}"
                        except ValueError:
                            pass
                    out_raw = json.dumps(remote_payload, ensure_ascii=False).encode("utf-8")

                    with outer._hw_sem:
                        if not outer.is_local_daemon:
                            _report_active_v3_lease_worker_node(outer.short_id)
                        t0 = time.perf_counter()
                        status_code = 0
                        tar_raw = b""
                        rec_hdr = ""
                        last_err = ""
                        for att in range(1, 4):
                            conn = http.client.HTTPConnection(
                                parsed.hostname or "127.0.0.1", parsed.port or 18940, timeout=1800
                            )
                            try:
                                conn.request(
                                    "POST",
                                    f"/synthesize-shard?format={req_fmt}{q_wait_suffix}",
                                    body=out_raw,
                                    headers=_fcp._tts_auth_headers({
                                        "Content-Type": "application/json",
                                        "Content-Length": str(len(out_raw)),
                                        "Connection": "close",
                                    }),
                                )
                                resp = conn.getresponse()
                                tar_raw = resp.read()
                                rec_hdr = resp.getheader("x-opl-tts-receipt") or ""
                                status_code = resp.status
                                if status_code == 200 and tar_raw:
                                    break
                                err_text = tar_raw[:400].decode("utf-8", errors="replace")
                                last_err = f"http_{status_code}:{err_text}"
                                if status_code == 401:
                                    break
                                if status_code == 503 and q_wait_suffix and "daemon_streams_busy" in err_text:
                                    break
                                if _is_deterministic_worker_error(status_code, err_text):
                                    break
                            except Exception as net_exc:
                                last_err = repr(net_exc)
                            finally:
                                conn.close()
                            if att < 3:
                                time.sleep(1.5 * att)
                        hw_elapsed_s = round(time.perf_counter() - t0, 2)

                    if status_code == 503 and q_wait_suffix and "daemon_streams_busy" in last_err:
                        busy_bytes = json.dumps({"ok": False, "detail": "daemon_streams_busy", "error": last_err}).encode("utf-8")
                        self.send_response(503)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(busy_bytes)))
                        self.end_headers()
                        self.wfile.write(busy_bytes)
                        return

                    if status_code != 200 or not tar_raw:
                        raise RuntimeError(f"fleet_cuda_daemon_failed({outer.short_id}):{last_err}")

                    flac_items: list[tuple[str, bytes]] = []
                    with tarfile.open(fileobj=io.BytesIO(tar_raw), mode="r:") as tf:
                        for member in tf.getmembers():
                            if not member.isfile() or "/" in member.name or ".." in member.name:
                                continue
                            stem = Path(member.name).stem
                            if stem not in key_to_local_out:
                                continue
                            fh = tf.extractfile(member)
                            if fh is None:
                                continue
                            mbytes = fh.read()
                            if member.name.lower().endswith(".flac"):
                                flac_items.append((stem, mbytes))
                            else:
                                dst_w = key_to_local_out[stem]
                                dst_w.parent.mkdir(parents=True, exist_ok=True)
                                dst_w.write_bytes(mbytes)

                    def _decode_flac_one(item: tuple[str, bytes]) -> None:
                        stem_k, fbytes_v = item
                        dst_w = key_to_local_out[stem_k]
                        dst_w.parent.mkdir(parents=True, exist_ok=True)
                        _audio_codec.flac_bytes_to_wav_file(fbytes_v, dst_w)

                    if len(flac_items) > 1:
                        with _cf.ThreadPoolExecutor(max_workers=min(8, len(flac_items))) as _dec_pool:
                            list(_dec_pool.map(_decode_flac_one, flac_items))
                    elif flac_items:
                        _decode_flac_one(flac_items[0])

                    missing = [
                        k for k, p_out in key_to_local_out.items() if not p_out.is_file() or p_out.stat().st_size < 512
                    ]
                    if missing:
                        raise RuntimeError(f"missing_synthesized_wavs:{missing[:3]}")

                    rec_info: dict[str, Any] = {}
                    if rec_hdr:
                        try:
                            rec_info = json.loads(urllib.parse.unquote(rec_hdr))
                        except Exception:
                            rec_info = {}
                    rec_summary = {
                        "node_id": outer.short_id,
                        "gpu_name": outer.node.gpu_name,
                        "device": "cuda",
                        "voice_engine": "3.0.0",
                        "units": len(patched_beats),
                        "seconds": hw_elapsed_s,
                        "rtf": rec_info.get("rtf"),
                        "wire_bytes": len(tar_raw),
                        "tts_backend": rec_info.get("tts_backend") or "breeze_tts_2",
                    }
                    with outer._lock:
                        outer.latest_receipt = rec_summary
                    ok_bytes = json.dumps({"ok": True, "cuda_receipt": rec_summary}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(ok_bytes)))
                    self.end_headers()
                    self.wfile.write(ok_bytes)
                except Exception as exc:
                    err_bytes = json.dumps({"ok": False, "error": repr(exc)}).encode("utf-8")
                    self.send_response(502)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err_bytes)))
                    self.end_headers()
                    self.wfile.write(err_bytes)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True, name=f"autocast-cuda-{self.short_id}"
        )
        self._thread.start()

    def close(self) -> None:
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass


class DualCudaRoundRobinRouter:
    """Round-robin localhost `/synthesize-shard` router across leased Dual-CUDA proxies with v2.2 elastic yield."""

    def __init__(
        self,
        proxies: list[FleetCudaWholeEpisodeProxy],
        cuda_pool: _fcp.FleetCudaLeasePool | None = None,
    ) -> None:
        if not proxies:
            raise ValueError("No FleetCudaWholeEpisodeProxy backends supplied")
        self.proxies = list(proxies)
        self.cuda_pool = cuda_pool
        self._extra_proxies: list[FleetCudaWholeEpisodeProxy] = []
        self._idx = 0
        self._lock = threading.Lock()
        self.last_receipt: dict[str, Any] = {}
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/healthz"):
                    active_px = [
                        px
                        for px in outer.proxies
                        if not getattr(getattr(px, "node", None), "released", False)
                        and not getattr(getattr(px, "node", None), "draining", False)
                    ]
                    raw = json.dumps(
                        {"ok": True, "backends": [px.short_id for px in active_px]}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_error(404)

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(clen)

                if outer.cuda_pool is not None and hasattr(outer.cuda_pool, "check_and_apply_yield_directives"):
                    outer.cuda_pool.check_and_apply_yield_directives()
                    if len(outer.cuda_pool.active_cuda_nodes()) < outer.cuda_pool.desired_max_nodes:
                        added = outer.cuda_pool.try_reexpand_pool()
                        if added > 0:
                            with outer._lock:
                                known_ids = {
                                    getattr(p, "node").node_id
                                    for p in outer.proxies
                                    if getattr(p, "node", None) is not None
                                    and not getattr(getattr(p, "node", None), "released", False)
                                }
                                for cn in list(outer.cuda_pool.nodes):
                                    if cn.daemon_url and cn.node_id not in known_ids and not cn.released:
                                        npx = FleetCudaWholeEpisodeProxy(cn)
                                        outer.proxies.append(npx)
                                        outer._extra_proxies.append(npx)

                def _usable_proxies() -> list[FleetCudaWholeEpisodeProxy]:
                    with outer._lock:
                        return [
                            px
                            for px in outer.proxies
                            if not getattr(getattr(px, "node", None), "released", False)
                            and not getattr(getattr(px, "node", None), "draining", False)
                        ]

                usable = _usable_proxies()
                if not usable and outer.cuda_pool is not None and hasattr(outer.cuda_pool, "reacquire_after_turn_yield"):
                    reacq = outer.cuda_pool.reacquire_after_turn_yield()
                    if reacq > 0:
                        with outer._lock:
                            outer.proxies = [
                                px
                                for px in outer.proxies
                                if not getattr(getattr(px, "node", None), "released", False)
                            ]
                            known_ids = {
                                getattr(p, "node").node_id
                                for p in outer.proxies
                                if getattr(p, "node", None) is not None
                            }
                            for cn in list(outer.cuda_pool.nodes):
                                if cn.daemon_url and cn.node_id not in known_ids and not cn.released:
                                    npx = FleetCudaWholeEpisodeProxy(cn)
                                    outer.proxies.append(npx)
                                    outer._extra_proxies.append(npx)
                        usable = _usable_proxies()

                if not usable:
                    err_raw = b'{"ok":false,"error":"all_cuda_backends_yielded_or_unavailable"}'
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err_raw)))
                    self.end_headers()
                    self.wfile.write(err_raw)
                    return

                with outer._lock:
                    start_i = outer._idx % len(usable)
                    outer._idx = (outer._idx + 1) % max(1, len(usable))

                def _append_queue_wait(path_s: str, q_sec: float) -> str:
                    sep = "&" if "?" in path_s else "?"
                    return f"{path_s}{sep}queue_wait_sec={q_sec:g}"

                def _try_proxy(px_obj: FleetCudaWholeEpisodeProxy, req_path: str) -> tuple[int, bytes]:
                    px_node = getattr(px_obj, "node", None)
                    if px_node is not None:
                        with outer._lock:
                            px_node.inflight_shards = int(getattr(px_node, "inflight_shards", 0)) + 1
                    conn = http.client.HTTPConnection("127.0.0.1", px_obj.port, timeout=1800)
                    try:
                        conn.request(
                            "POST",
                            req_path,
                            body=body,
                            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
                        )
                        resp = conn.getresponse()
                        return resp.status, resp.read()
                    except Exception as exc:
                        return 502, json.dumps({"ok": False, "error": repr(exc)}).encode("utf-8")
                    finally:
                        conn.close()
                        if px_node is not None:
                            with outer._lock:
                                px_node.inflight_shards = max(0, int(getattr(px_node, "inflight_shards", 1)) - 1)
                        if outer.cuda_pool is not None and hasattr(outer.cuda_pool, "check_and_apply_yield_directives"):
                            outer.cuda_pool.check_and_apply_yield_directives()

                last_status = 502
                last_raw = b'{"ok":false,"error":"all_cuda_backends_failed"}'
                use_fast_failover = len(usable) >= 2 and "queue_wait_sec=" not in self.path
                try:
                    q_wait_cfg = max(0.0, float(_v4_cfg_get('cuda_router_queue_wait_sec', "12") or "12"))
                except ValueError:
                    q_wait_cfg = 12.0
                all_busy = True if use_fast_failover and q_wait_cfg > 0 else False
                for off in range(len(usable)):
                    px = usable[(start_i + off) % len(usable)]
                    pnode = getattr(px, "node", None)
                    if getattr(pnode, "released", False) or getattr(pnode, "draining", False):
                        continue
                    eff_path = _append_queue_wait(self.path, q_wait_cfg) if (use_fast_failover and q_wait_cfg > 0) else self.path
                    last_status, last_raw = _try_proxy(px, eff_path)
                    if last_status == 200:
                        all_busy = False
                        try:
                            rdoc = json.loads(last_raw.decode("utf-8"))
                            if isinstance(rdoc.get("cuda_receipt"), dict):
                                with outer._lock:
                                    outer.last_receipt = dict(rdoc["cuda_receipt"])
                        except Exception:
                            pass
                        break
                    raw_txt = last_raw.decode("utf-8", errors="replace")
                    if last_status == 503 and "daemon_streams_busy" in raw_txt:
                        continue
                    all_busy = False
                    if _is_deterministic_worker_error(last_status, raw_txt):
                        break
                if all_busy and use_fast_failover:
                    px_fb = usable[start_i % len(usable)]
                    if not getattr(getattr(px_fb, "node", None), "released", False):
                        last_status, last_raw = _try_proxy(px_fb, self.path)
                        if last_status == 200:
                            try:
                                rdoc = json.loads(last_raw.decode("utf-8"))
                                if isinstance(rdoc.get("cuda_receipt"), dict):
                                    with outer._lock:
                                        outer.last_receipt = dict(rdoc["cuda_receipt"])
                            except Exception:
                                pass
                self.send_response(last_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(last_raw)))
                self.end_headers()
                self.wfile.write(last_raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True, name="autocast-dual-cuda-rr"
        )
        self._thread.start()

    def close(self) -> None:
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass
        for epx in list(self._extra_proxies):
            epx.close()


def should_auto_route_fleet_cuda(settings: dict[str, Any]) -> bool:
    """Return True only for legacy direct Breeze TTS 2 synthesis calls when no L2 Fleet Gateway is active."""
    if str(settings.get("definition") or "") != "breeze_tts_2":
        return False
    try:
        import opl_tts_client as _otc
        _gw_url = _otc.resolve_fleet_gateway_url()
        if _gw_url and _otc.probe_gateway_reachable(_gw_url):
            return False
    except Exception:
        pass
    if _v4_cfg_get('auto_fleet_cuda', "1").strip() == "0":
        return False
    if _v4_cfg_get('disable_local_tts_daemon', "0").strip() == "1":
        return False
    if (
        os.environ.get("PYTEST_CURRENT_TEST")
        and _v4_cfg_get('force_auto_fleet_cuda_in_tests', "0").strip() != "1"
    ):
        return False
    if (
        _v4_cfg_get('bili_dual_cuda_proxy_active', None) == "1"
        or _v4_cfg_get('fleet_cuda_proxy_active', None) == "1"
    ):
        return False
    cur_port = int(_v4_cfg_get('local_tts_port', "18940") or "18940")
    if cur_port != 18940:
        return False
    m_root = str(settings.get("model_root") or "").strip()
    if m_root and not Path(m_root).expanduser().is_dir():
        return False
    return True


@contextmanager
def auto_fleet_cuda_proxy_scope(
    studio_root: Path,
    settings: dict[str, Any],
) -> Iterator[DualCudaRoundRobinRouter | None]:
    """Automatically lease Fleet Dual-CUDA (`ws-4090` / `ws-3090`) for real Breeze TTS 2 (`3.0.0`) jobs."""
    if not should_auto_route_fleet_cuda(settings):
        yield None
        return

    keys = (
        "OPL_LOCAL_TTS_PORT",
        "OPL_FLEET_CUDA_PROXY_ACTIVE",
    )
    saved = {k: os.environ.get(k) for k in keys}
    worker_py = Path(__file__).with_name("tts_worker.py")
    anchors = discover_studio_cuda_anchors(studio_root, settings)

    cuda_pool: _fcp.FleetCudaLeasePool | None = None
    proxies: list[FleetCudaWholeEpisodeProxy] = []
    router: DualCudaRoundRobinRouter | None = None
    try:
        auto_max_nodes = max(1, int(_v4_cfg_get('auto_fleet_cuda_max_nodes', "1") or "1"))
        cuda_pool = _fcp.acquire_cuda_pool(
            owner_prefix="autocast-v300-cuda",
            local_worker_py=worker_py,
            local_anchor_wavs=anchors,
            required_sub_engines={"voice_engine": "3.0.0"},
            max_nodes=auto_max_nodes,
            ttl_seconds=_fcp.DEFAULT_LEASE_TTL_SECONDS,
            allow_wake=True,
            wait_if_busy=True,
        )
        cuda_pool.__enter__()
        for cnode in list(cuda_pool.nodes):
            if not cnode.daemon_url:
                continue
            proxies.append(FleetCudaWholeEpisodeProxy(cnode))
        if not proxies:
            raise RuntimeError("Fleet Dual-CUDA auto-routing acquired 0 daemon-backed CUDA nodes")
        router = DualCudaRoundRobinRouter(proxies, cuda_pool=cuda_pool)
        os.environ[("OPL" + "_LOCAL_TTS_PORT")] = str(router.port)
        os.environ[("OPL" + "_FLEET_CUDA_PROXY_ACTIVE")] = "1"
        yield router
    finally:
        if router is not None:
            router.close()
        for px in proxies:
            px.close()
        if cuda_pool is not None:
            cuda_pool.__exit__(None, None, None)
        for k, prev in saved.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev
