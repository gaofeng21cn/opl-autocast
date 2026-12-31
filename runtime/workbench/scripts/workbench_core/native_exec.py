#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thin delegation wrapper over canonical `opl_content_matrix.native_exec` (`SSOT §2.4` / `G9`)."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Mapping, Sequence


def _load_canonical_native_exec():
    if os.environ.get("OPL_FORCE_STANDALONE_NATIVE_EXEC") == "1":
        return None
    try:
        from opl_content_matrix import native_exec as _cm_ne
        return _cm_ne
    except ImportError:
        site_src = Path.home() / ".local" / "share" / "opl" / "current" / "site_src"
        if (site_src / "opl_content_matrix" / "native_exec.py").is_file():
            if str(site_src) not in sys.path:
                sys.path.insert(0, str(site_src))
            try:
                from opl_content_matrix import native_exec as _cm_ne
                return _cm_ne
            except ImportError:
                return None
    return None


_CM_NE = _load_canonical_native_exec()

if _CM_NE is not None:
    NativeProcessShutdownError = _CM_NE.NativeProcessShutdownError
    NativeCommandError = _CM_NE.NativeCommandError
    NativeTimeoutError = _CM_NE.NativeTimeoutError
    NativeCmdResult = _CM_NE.NativeCmdResult
    PIPE_SENTINEL = _CM_NE.PIPE_SENTINEL
    DEVNULL_SENTINEL = _CM_NE.DEVNULL_SENTINEL
    STDOUT_SENTINEL = _CM_NE.STDOUT_SENTINEL
    run_native_cmd = _CM_NE.run_native_cmd
    run_compat = _CM_NE.run_compat
    check_output_compat = _CM_NE.check_output_compat
    popen_compat = getattr(_CM_NE, "popen_compat", lambda cmd, **kw: subprocess.Popen([str(x) for x in cmd], **{**kw, "start_new_session": kw.get("start_new_session", True)}))
    popen_native_cmd = popen_compat
else:
    PIPE_SENTINEL = subprocess.PIPE
    DEVNULL_SENTINEL = subprocess.DEVNULL
    STDOUT_SENTINEL = subprocess.STDOUT

    class NativeProcessShutdownError(RuntimeError):
        pass

    class NativeCommandError(subprocess.CalledProcessError, RuntimeError):
        pass

    class NativeTimeoutError(subprocess.TimeoutExpired, TimeoutError):
        pass

    @dataclass
    class NativeCmdResult:
        args: list[str]
        returncode: int
        stdout: Any
        stderr: Any
        elapsed_ms: int = 0

    def _reap_pg(proc: subprocess.Popen[Any]) -> None:
        for sig, wait_s in ((signal.SIGTERM, 0.4), (signal.SIGKILL, 0.4)):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                return
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    return
            try:
                proc.wait(timeout=wait_s)
                return
            except subprocess.TimeoutExpired:
                continue

    def run_native_cmd(
        cmd: Sequence[str | Path],
        *,
        timeout_sec: float = 300.0,
        cwd: Path | str | None = None,
        env: Mapping[str, str] | None = None,
        check: bool = False,
        text: bool = True,
        input_data: str | bytes | None = None,
    ) -> NativeCmdResult:
        argv = [str(x) for x in cmd]
        eff_t = max(0.2, float(timeout_sec))
        t0 = time.monotonic()
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd) if cwd is not None else None,
            env=dict(env) if env is not None else None,
            stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=bool(text),
            encoding="utf-8" if text else None,
            errors="replace" if text else None,
            start_new_session=True,
        )
        out_c: list[Any] = []
        err_c: list[Any] = []

        def _drain(s: Any, dst: list[Any]) -> None:
            try:
                dst.append(s.read())
            except Exception:
                pass
            finally:
                try:
                    s.close()
                except Exception:
                    pass

        def _feed(s: Any, data: Any) -> None:
            try:
                s.write(data)
                s.flush()
            except Exception:
                pass
            finally:
                try:
                    s.close()
                except Exception:
                    pass

        to = threading.Thread(target=_drain, args=(proc.stdout, out_c), daemon=True)
        te = threading.Thread(target=_drain, args=(proc.stderr, err_c), daemon=True)
        to.start()
        te.start()
        ti = threading.Thread(target=_feed, args=(proc.stdin, input_data), daemon=True) if input_data is not None else None
        if ti is not None:
            ti.start()
        try:
            rc = proc.wait(timeout=eff_t)
        except subprocess.TimeoutExpired as exc:
            _reap_pg(proc)
            to.join(timeout=1.0)
            te.join(timeout=1.0)
            op = "".join(out_c) if text else b"".join(out_c)
            ep = "".join(err_c) if text else b"".join(err_c)
            raise NativeTimeoutError(argv, eff_t, output=op, stderr=ep) from exc
        if ti is not None:
            ti.join(timeout=1.0)
        to.join(timeout=1.0)
        te.join(timeout=1.0)
        ov = "".join(out_c) if text else b"".join(out_c)
        ev = "".join(err_c) if text else b"".join(err_c)
        res = NativeCmdResult(argv, int(rc or 0), ov, ev, max(1, int((time.monotonic() - t0) * 1000)))
        if check and res.returncode != 0:
            raise NativeCommandError(res.returncode, argv, output=res.stdout, stderr=res.stderr)
        return res

    def run_compat(cmd: Any, **kwargs: Any) -> NativeCmdResult:
        has_cap = ("capture_output" in kwargs) or ("stdout" in kwargs) or ("stderr" in kwargs)
        stdout_arg = kwargs.get("stdout", "__UNSET__")
        stderr_arg = kwargs.get("stderr", "__UNSET__")
        is_text = bool(kwargs.get("text") or kwargs.get("universal_newlines") or ("encoding" in kwargs))
        res = run_native_cmd(
            cmd,
            timeout_sec=float(kwargs.get("timeout") or kwargs.get("timeout_sec") or 600.0),
            cwd=kwargs.get("cwd"),
            env=kwargs.get("env"),
            check=bool(kwargs.get("check", False)),
            text=is_text,
            input_data=kwargs.get("input", kwargs.get("input_data")),
        )
        if stderr_arg == STDOUT_SENTINEL and res.stderr:
            res.stdout = (res.stdout + res.stderr) if is_text else (bytes(res.stdout) + bytes(res.stderr))
            res.stderr = "" if is_text else b""
        if not has_cap:
            if res.stdout:
                (sys.stdout.buffer.write(res.stdout) if isinstance(res.stdout, bytes) else sys.stdout.write(str(res.stdout)))
                sys.stdout.flush()
            if res.stderr:
                (sys.stderr.buffer.write(res.stderr) if isinstance(res.stderr, bytes) else sys.stderr.write(str(res.stderr)))
                sys.stderr.flush()
        else:
            if stdout_arg is DEVNULL_SENTINEL:
                res.stdout = "" if is_text else b""
            if stderr_arg is DEVNULL_SENTINEL:
                res.stderr = "" if is_text else b""
            if hasattr(stdout_arg, "write"):
                stdout_arg.write(res.stdout if isinstance(res.stdout, (bytes, str)) else str(res.stdout))
            if hasattr(stderr_arg, "write"):
                stderr_arg.write(res.stderr if isinstance(res.stderr, (bytes, str)) else str(res.stderr))
        return res

    def check_output_compat(cmd: Any, **kwargs: Any) -> Any:
        kwargs["check"] = True
        if "capture_output" not in kwargs and "stdout" not in kwargs:
            kwargs["capture_output"] = True
        return run_compat(cmd, **kwargs).stdout

    def popen_compat(cmd: Sequence[str | Path], **kwargs: Any) -> subprocess.Popen[Any]:
        kwargs.setdefault("start_new_session", True)
        return subprocess.Popen([str(x) for x in cmd], **kwargs)

    def popen_native_cmd(cmd: Sequence[str | Path], **kwargs: Any) -> subprocess.Popen[Any]:
        kwargs.setdefault("start_new_session", True)
        return subprocess.Popen([str(x) for x in cmd], **kwargs)
