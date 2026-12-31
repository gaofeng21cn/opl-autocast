#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sole V4 SE-R1 native binary execution boundary (`ffmpeg`, `ffprobe`, `opl-compile`, `node`, `biliup`, `xhs-ops`)."""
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



_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS: set[Any] = set()
_SHUTDOWN_EVENT = threading.Event()


class NativeProcessShutdownError(RuntimeError):
    pass

class NativeCommandError(subprocess.CalledProcessError, RuntimeError):
    def __init__(self, cmd: list[str], returncode: int, stdout: Any = "", stderr: Any = "") -> None:
        subprocess.CalledProcessError.__init__(self, int(returncode), cmd, output=stdout, stderr=stderr)
        self.cmd = cmd
        self.returncode = int(returncode)
        self.stdout = stdout
        self.stderr = stderr
        self.output = stdout

    def __str__(self) -> str:
        tail = str(self.stderr or self.stdout or "").strip()[-600:]
        first = self.cmd[0] if self.cmd else ""
        return f"native_cmd_failed:rc={self.returncode}:cmd={first}:{tail}"


class NativeTimeoutError(subprocess.TimeoutExpired, TimeoutError):
    def __init__(self, cmd: list[str], timeout_sec: float, stdout: Any = "", stderr: Any = "") -> None:
        subprocess.TimeoutExpired.__init__(self, cmd, float(timeout_sec), output=stdout, stderr=stderr)

    def __str__(self) -> str:
        first = self.cmd[0] if self.cmd else ""
        return f"native_cmd_timeout:{self.timeout}s:{first}"


@dataclass
class NativeCmdResult:
    args: list[str]
    returncode: int
    stdout: Any
    stderr: Any
    elapsed_ms: int = 0


def _reap_process_group(proc: Any, grace_sec: float = 2.0) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=max(0.2, float(grace_sec)))
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            pass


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
    eff_timeout = max(0.2, float(timeout_sec))
    t0 = time.monotonic()
    stdin_mode = subprocess.PIPE if input_data is not None else subprocess.DEVNULL
    proc = subprocess.Popen(
        argv,
        cwd=str(cwd) if cwd is not None else None,
        env=dict(env) if env is not None else None,
        stdin=stdin_mode,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=bool(text),
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        start_new_session=True,
    )
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_PROCS.add(proc)
    out_chunks: list[Any] = []
    err_chunks: list[Any] = []

    def _drain(stream: Any, target: list[Any]) -> None:
        if stream is None:
            return
        try:
            target.append(stream.read())
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _feed(stream: Any, payload: str | bytes) -> None:
        try:
            stream.write(payload)
            stream.flush()
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()
    t_in: threading.Thread | None = None
    if input_data is not None and proc.stdin is not None:
        t_in = threading.Thread(target=_feed, args=(proc.stdin, input_data), daemon=True)
        t_in.start()
    try:
        rc = proc.wait(timeout=eff_timeout)
    except subprocess.TimeoutExpired as exc:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.discard(proc)
        _reap_process_group(proc)
        if t_in is not None:
            t_in.join(timeout=1.0)
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        out_partial = ("".join(out_chunks) if text else b"".join(out_chunks))
        err_partial = ("".join(err_chunks) if text else b"".join(err_chunks))
        raise NativeTimeoutError(argv, eff_timeout, stdout=out_partial, stderr=err_partial) from exc
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_PROCS.discard(proc)
    if t_in is not None:
        t_in.join(timeout=2.0)
    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    out_val = ("".join(out_chunks) if text else b"".join(out_chunks))
    err_val = ("".join(err_chunks) if text else b"".join(err_chunks))
    res = NativeCmdResult(
        args=argv,
        returncode=int(rc or 0),
        stdout=out_val,
        stderr=err_val,
        elapsed_ms=max(1, int(round((time.monotonic() - t0) * 1000.0))),
    )
    if check and res.returncode != 0:
        raise NativeCommandError(argv, res.returncode, res.stdout, res.stderr)
    return res


PIPE_SENTINEL = subprocess.PIPE
DEVNULL_SENTINEL = subprocess.DEVNULL
STDOUT_SENTINEL = subprocess.STDOUT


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
            if isinstance(res.stdout, bytes):
                sys.stdout.buffer.write(res.stdout)
                sys.stdout.buffer.flush()
            else:
                sys.stdout.write(str(res.stdout))
                sys.stdout.flush()
        if res.stderr:
            if isinstance(res.stderr, bytes):
                sys.stderr.buffer.write(res.stderr)
                sys.stderr.buffer.flush()
            else:
                sys.stderr.write(str(res.stderr))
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
