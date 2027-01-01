#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified authenticated HTTP client (`OplTtsClient`) for `:18940` TTS daemons (`V4-WP0`, `SE-R1`, `SE-R4`).

Reads `tts_token_file` consistently via `RuntimeConfig` (when `opl_content_matrix` is installed)
or canonical bootstrap `OPL_TTS_TOKEN_FILE` / `~/.config/opl/tts.token`, automatically injects
`Authorization: Bearer <token>`, fast-fails `401`/`403` (`TtsUnauthorizedError`) and `409`
(`TtsConflictError`), and retries transient `429`/`5xx` transport errors with jittered backoff.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import http.client
import json
import os
from pathlib import Path
import random
import time
from typing import Any, Mapping
import urllib.parse


class TtsHttpError(RuntimeError):
    """Structured TTS HTTP error carrying status code and response body."""

    def __init__(self, status_code: int, message: str, body: dict[str, Any] | bytes | None = None) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.body = body


class TtsUnauthorizedError(TtsHttpError):
    """Fast-fail HTTP 401/403 TTS token rejection (never retried)."""


class TtsConflictError(TtsHttpError):
    """Explicit HTTP 409 Conflict exception (never retried)."""


def resolve_tts_bearer_token(
    *,
    bearer_token: str | None = None,
    token_file: Path | str | None = None,
    config: Any | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve TTS Bearer token from explicit args, `RuntimeConfig`, `OPL_TTS_TOKEN_FILE`, or `~/.config/opl/tts.token`."""
    if bearer_token is not None:
        return str(bearer_token).strip()
    if token_file is not None:
        tp = Path(token_file).expanduser()
        try:
            return tp.read_text(encoding="utf-8").strip() if tp.is_file() else ""
        except OSError:
            return ""
    if config is not None and hasattr(config, "resolve_tts_bearer_token"):
        tok = str(config.resolve_tts_bearer_token() or "").strip()
        if tok:
            return tok

    env_map = os.environ if environ is None else environ
    inline = str(_v4_cfg_get("tts_bearer_token") or "").strip()
    if inline:
        return inline

    raw_file = (
        str(_v4_cfg_get("tts_token_file") or "").strip()
        or str(_v4_cfg_get("tts_bearer_token_file") or "").strip()
    )
    if not raw_file and environ is None:
        try:
            from opl_content_matrix import runtime_config as _rc  # type: ignore[import-not-found]
            cfg = _rc.load_runtime_config()
            tok = cfg.resolve_tts_bearer_token()
            if tok:
                return tok
        except Exception:
            pass

    home_dir = Path(str(env_map.get("HOME") or Path.home()))
    candidates = [Path(raw_file).expanduser()] if raw_file else []
    candidates.append(home_dir / ".config" / "opl" / "tts.token")
    for cand in candidates:
        try:
            if cand.is_file():
                val = cand.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            continue
    return ""


def build_tts_auth_headers(
    extra: Mapping[str, str] | None = None,
    *,
    bearer_token: str | None = None,
    token_file: Path | str | None = None,
) -> dict[str, str]:
    hdrs = dict(extra or {})
    tok = resolve_tts_bearer_token(bearer_token=bearer_token, token_file=token_file)
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


class OplTtsClient:
    """Lightweight authenticated HTTP client for OPL TTS daemons (`:18940`)."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:18940",
        *,
        bearer_token: str | None = None,
        token_file: Path | str | None = None,
        config: Any | None = None,
        timeout_sec: float = 30.0,
        max_attempts: int = 3,
    ) -> None:
        eff_url = base_url
        if not eff_url and config is not None:
            eff_url = str(getattr(config, "tts_api_url", "") or "http://127.0.0.1:18940")
        self.base_url = str(eff_url or "http://127.0.0.1:18940").strip().rstrip("/")
        self.bearer_token = resolve_tts_bearer_token(
            bearer_token=bearer_token,
            token_file=token_file,
            config=config,
        )
        self.timeout_sec = max(0.5, float(timeout_sec))
        self.max_attempts = max(1, int(max_attempts))

    def _headers(self, extra: Mapping[str, str] | None = None, *, auth: bool = True) -> dict[str, str]:
        hdrs = dict(extra or {})
        if auth and self.bearer_token:
            hdrs["Authorization"] = f"Bearer {self.bearer_token}"
        return hdrs

    def request_raw(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        auth: bool = True,
        timeout_sec: float | None = None,
        max_attempts: int | None = None,
        raise_on_auth_error: bool = True,
        raise_on_conflict: bool = True,
        fast_fail_on_busy: bool = False,
    ) -> tuple[int, bytes, dict[str, str]]:
        parsed = urllib.parse.urlparse(self.base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 18940)
        conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        rel = path if path.startswith("/") else f"/{path}"
        full_path = f"{parsed.path.rstrip('/')}{rel}"
        req_hdrs = self._headers(headers, auth=auth)
        if body is not None:
            req_hdrs.setdefault("Content-Length", str(len(body)))
        eff_timeout = self.timeout_sec if timeout_sec is None else max(0.5, float(timeout_sec))
        attempts = self.max_attempts if max_attempts is None else max(1, int(max_attempts))

        last_status = 0
        last_raw = b""
        last_resp_hdrs: dict[str, str] = {}
        for idx in range(attempts):
            conn: http.client.HTTPConnection | None = None
            try:
                conn = conn_cls(host, port, timeout=eff_timeout)
                conn.request(method.upper(), full_path, body=body, headers=req_hdrs)
                resp = conn.getresponse()
                raw = resp.read()
                resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                status = int(resp.status)
            except OSError:
                if idx + 1 >= attempts:
                    raise
                time.sleep(min(3.0, 0.15 * (2 ** idx) * (0.8 + random.random() * 0.4)))
                continue
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

            last_status, last_raw, last_resp_hdrs = status, raw, resp_hdrs
            if status in (401, 403):
                if raise_on_auth_error:
                    raise TtsUnauthorizedError(status, f"tts_auth_rejected_{status}:{rel}", raw)
                return status, raw, resp_hdrs
            if status == 409:
                if raise_on_conflict:
                    raise TtsConflictError(409, f"tts_conflict_409:{rel}", raw)
                return status, raw, resp_hdrs
            if status == 503 and fast_fail_on_busy and b"daemon_streams_busy" in raw:
                return status, raw, resp_hdrs
            if (status == 429 or status >= 500) and idx + 1 < attempts:
                time.sleep(min(3.0, 0.15 * (2 ** idx) * (0.8 + random.random() * 0.4)))
                continue
            return status, raw, resp_hdrs

        return last_status, last_raw, last_resp_hdrs

    def request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        auth: bool = True,
        timeout_sec: float | None = None,
        max_attempts: int | None = None,
        raise_on_auth_error: bool = True,
        raise_on_conflict: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        body_bytes: bytes | None = None
        hdrs: dict[str, str] = {"Accept": "application/json"}
        if payload is not None:
            hdrs["Content-Type"] = "application/json; charset=utf-8"
            body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, raw, _ = self.request_raw(
            method,
            path,
            body=body_bytes,
            headers=hdrs,
            auth=auth,
            timeout_sec=timeout_sec,
            max_attempts=max_attempts,
            raise_on_auth_error=raise_on_auth_error,
            raise_on_conflict=raise_on_conflict,
        )
        txt = raw.decode("utf-8", errors="replace").strip()
        if not txt:
            return status, {}
        try:
            parsed = json.loads(txt)
            return status, (parsed if isinstance(parsed, dict) else {"data": parsed})
        except ValueError:
            return status, {"error": txt[:400]}

    def healthz(self, *, timeout_sec: float = 2.0) -> tuple[int, dict[str, Any]]:
        return self.request_json("GET", "/healthz", auth=False, timeout_sec=timeout_sec, max_attempts=1)

    def unload(self, *, timeout_sec: float = 6.0) -> tuple[int, dict[str, Any]]:
        return self.request_json("POST", "/unload", auth=True, timeout_sec=timeout_sec, max_attempts=1)


_GW_REACH_CACHE: dict[str, tuple[float, bool]] = {}


def resolve_fleet_gateway_url(explicit_url: str | None = None) -> str:
    """Return configured L2 OPL Fleet Inference & Media Gateway URL (empty string if unset)."""
    raw = str(explicit_url or os.environ.get("OPL_FLEET_GATEWAY_URL") or _v4_cfg_get("fleet_gateway_url", "") or "").strip()
    return raw.rstrip("/")


def probe_gateway_reachable(gateway_url: str | None = None, *, timeout_sec: float = 0.6, ttl_sec: float = 5.0) -> bool:
    """Cached loopback health probe for the L2 OPL Fleet Gateway (`:18945/healthz`)."""
    url = resolve_fleet_gateway_url(gateway_url)
    if not url:
        return False
    now = time.monotonic()
    cached = _GW_REACH_CACHE.get(url)
    if cached is not None and (now - cached[0]) < ttl_sec:
        return cached[1]
    ok = False
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 18945)
        cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = cls(host, port, timeout=timeout_sec)
        try:
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            if resp.status == 200:
                doc = json.loads(resp.read().decode("utf-8"))
                ok = bool(isinstance(doc, dict) and doc.get("ok"))
        finally:
            conn.close()
    except Exception:
        ok = False
    _GW_REACH_CACHE[url] = (now, ok)
    return ok


def build_gateway_tts_headers(
    settings: Mapping[str, Any] | None = None,
    *,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build declarative L3->L2 routing headers without exposing hardware topology."""
    st = settings or {}
    lang = str(st.get("language") or "zh").strip().lower()
    raw_be = str(
        st.get("backend")
        or os.environ.get("OPL_TTS_PREFERRED_BACKEND")
        or st.get("definition")
        or ""
    ).strip().lower()
    if raw_be == "voxcpm2":
        raw_be = "voxcpm_2"
    if not raw_be:
        if lang.startswith("yue") or "cantonese" in lang:
            raw_be = "voxcpm_2"
        elif lang.startswith("zh") or lang.startswith("en") or lang == "cmn":
            raw_be = "breeze_tts_2"
        else:
            raw_be = "polyglot_seedvc"
    if raw_be == "voxcpm_2":
        cap = "tts.yue"
    elif raw_be == "polyglot_seedvc":
        cap = "tts.polyglot"
    elif lang.startswith("en"):
        cap = "tts.en"
    else:
        cap = "tts.zh"
    track = str(os.environ.get("OPL_TTS_TRACK") or st.get("track") or "batch").strip().lower()
    if track not in ("batch", "realtime"):
        track = "batch"
    hdrs: dict[str, str] = {
        "X-Opl-Capability": cap,
        "X-Opl-Backend": raw_be,
        "X-Opl-Track": track,
        "X-Opl-Allow-Mps-Fallback": "1" if os.environ.get("OPL_TTS_ENABLE_MPS_SPILLOVER", "0") == "1" else "0",
    }
    cohort = str(os.environ.get("OPL_TTS_COHORT") or st.get("cohort") or "").strip()
    if cohort:
        hdrs["X-Opl-Cohort"] = cohort
    if extra:
        hdrs.update({str(k): str(v) for k, v in extra.items()})
    return hdrs
