#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fail-Closed State Hub (:18950) Batch Lease Gate for AutoCast GPU TTS & Cluster Rendering.

Whenever the V3 State Hub daemon (`matrix_state_daemon.py`) holds `<db_path>.writer.lock`,
multi-episode (`>= 2`) batch synthesis or cluster rendering is physically rejected unless
backed by a verified `active` `work_lease` (`lease_id` / `OPL_ACTIVE_V3_LEASE_ID`) or an
`active` registered campaign (`OPL_ACTIVE_V3_CAMPAIGN_ID` with reconciled `asset_stages`).
Single-episode local debugging (`1` episode max per process) remains available when no second
episode is dispatched.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import errno
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time


class UnleasedBatchComputeError(RuntimeError):
    """Raised when `>= 2` episodes attempt GPU TTS or cluster rendering while State Hub is live without a lease."""


_GATE_LOCK = threading.Lock()
_VERIFIED_LEASE_CACHE: dict[tuple[str, str], float] = {}
_VERIFIED_CAMPAIGN_CACHE: dict[tuple[str, str], float] = {}
_UNLEASED_EPISODE_TAGS_BY_SCOPE: dict[str, set[str]] = {}


def reset_batch_lease_gate_for_tests() -> None:
    with _GATE_LOCK:
        _VERIFIED_LEASE_CACHE.clear()
        _VERIFIED_CAMPAIGN_CACHE.clear()
        _UNLEASED_EPISODE_TAGS_BY_SCOPE.clear()


def resolve_v3_db_path(db_path: Path | str | None = None) -> Path | None:
    if db_path is not None:
        return Path(db_path).expanduser()
    in_test_runner = ("unittest" in sys.modules) or ("pytest" in sys.modules) or ("PYTEST_CURRENT_TEST" in os.environ)
    if in_test_runner and os.environ.get("OPL_ENFORCE_HOME_V3_LOCK_IN_TESTS", "").strip() != "1":
        explicit_env_db = os.environ.get("OPL_MATRIX_V3_DB", "").strip()
        if explicit_env_db:
            return Path(explicit_env_db).expanduser()
        explicit_env_state = os.environ.get("OPL_AUTOCAST_STATE_DIR", "").strip()
        if explicit_env_state:
            return Path(explicit_env_state).expanduser() / "matrix_v3.sqlite"
        return None
    env_db = _v4_cfg_get("matrix_v3_db", "").strip()
    if env_db:
        return Path(env_db).expanduser()
    env_state = _v4_cfg_get("state_dir", "").strip()
    if env_state:
        return Path(env_state).expanduser() / "matrix_v3.sqlite"
    return Path.home() / ".opl" / "autocast-state" / "matrix_v3.sqlite"


def is_v3_writer_lock_held_by_other_pid(db_path: Path | str | None = None) -> tuple[bool, Path | None]:
    resolved = resolve_v3_db_path(db_path)
    if resolved is None:
        return False, None
    lock_p = Path(f"{resolved}.writer.lock")
    if not lock_p.is_file():
        return False, resolved
    fh = None
    try:
        try:
            fh = lock_p.open("a+", encoding="utf-8")
        except OSError:
            fh = lock_p.open("r", encoding="utf-8")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False, resolved
    except (BlockingIOError, OSError) as exc:
        if isinstance(exc, BlockingIOError) or getattr(exc, "errno", None) in (
            errno.EAGAIN,
            errno.EWOULDBLOCK,
            errno.EACCES,
        ):
            if fh is not None:
                try:
                    fh.seek(0)
                    meta = json.loads(fh.read().strip() or "{}")
                    if isinstance(meta, dict) and int(meta.get("pid") or -1) == os.getpid():
                        return False, resolved
                except (OSError, ValueError, TypeError):
                    pass
            return True, resolved
        return False, resolved
    finally:
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass


def _open_ro_sqlite(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000;")
    conn.execute("PRAGMA query_only=ON;")
    return conn


def _verify_active_lease_in_db(db_path: Path, lease_id: str) -> bool:
    if not db_path.is_file():
        return False
    cache_key = (str(db_path), lease_id)
    now_m = time.monotonic()
    with _GATE_LOCK:
        ts = _VERIFIED_LEASE_CACHE.get(cache_key)
    if ts is not None and (now_m - ts) < 15.0:
        return True
    conn = _open_ro_sqlite(db_path)
    try:
        row = conn.execute("SELECT status FROM work_leases WHERE lease_id = ?", (lease_id,)).fetchone()
    finally:
        conn.close()
    ok = bool(row is not None and str(row["status"]) == "active")
    if ok:
        with _GATE_LOCK:
            if len(_VERIFIED_LEASE_CACHE) > 2048:
                _VERIFIED_LEASE_CACHE.clear()
            _VERIFIED_LEASE_CACHE[cache_key] = now_m
    return ok


def _verify_active_campaign_in_db(db_path: Path, campaign_id: str) -> bool:
    if not db_path.is_file():
        return False
    cache_key = (str(db_path), campaign_id)
    now_m = time.monotonic()
    with _GATE_LOCK:
        ts = _VERIFIED_CAMPAIGN_CACHE.get(cache_key)
    if ts is not None and (now_m - ts) < 15.0:
        return True
    conn = _open_ro_sqlite(db_path)
    try:
        row = conn.execute(
            """
            SELECT c.state
            FROM campaigns c
            WHERE c.campaign_id = ?
              AND c.state = 'active'
              AND EXISTS (SELECT 1 FROM asset_stages s WHERE s.campaign_id = c.campaign_id)
            """,
            (campaign_id,),
        ).fetchone()
    finally:
        conn.close()
    ok = bool(row is not None)
    if ok:
        with _GATE_LOCK:
            if len(_VERIFIED_CAMPAIGN_CACHE) > 512:
                _VERIFIED_CAMPAIGN_CACHE.clear()
            _VERIFIED_CAMPAIGN_CACHE[cache_key] = now_m
    return ok


def enforce_v3_lease_for_batch(
    *,
    scope: str,
    episode_count: int = 1,
    episode_tag: str = "",
    lease_id: str | None = None,
    campaign_id: str | None = None,
    allow_campaign_driver: bool = False,
    db_path: Path | str | None = None,
) -> None:
    """Reject unleased `>= 2` episode batch execution whenever V3 State Hub holds `.writer.lock`."""
    lock_active, resolved_db = is_v3_writer_lock_held_by_other_pid(db_path)
    if not lock_active or resolved_db is None:
        return

    eff_lease = (lease_id or _v4_cfg_get('active_v3_lease_id', None) or "").strip()
    if eff_lease:
        if not _verify_active_lease_in_db(resolved_db, eff_lease):
            raise UnleasedBatchComputeError(
                f"unleased_batch_{scope}_blocked:inactive_or_unknown_v3_lease:{eff_lease}"
            )
        return

    eff_campaign = (campaign_id or _v4_cfg_get('active_v3_campaign_id', None) or "").strip()
    if allow_campaign_driver and eff_campaign:
        if not _verify_active_campaign_in_db(resolved_db, eff_campaign):
            raise UnleasedBatchComputeError(
                f"unleased_batch_{scope}_blocked:inactive_or_unregistered_v3_campaign:{eff_campaign}"
            )
        return

    if int(episode_count) >= 2:
        raise UnleasedBatchComputeError(
            f"unleased_batch_{scope}_blocked:count={episode_count}:register_campaign_and_claim_leases_on_state_hub_18950"
        )

    tag = episode_tag.strip() or f"__ep_{int(episode_count)}__"
    with _GATE_LOCK:
        seen = _UNLEASED_EPISODE_TAGS_BY_SCOPE.setdefault(scope, set())
        if len(seen) >= 1 and tag not in seen:
            raise UnleasedBatchComputeError(
                f"unleased_batch_{scope}_blocked:second_unleased_episode={tag!r}:register_campaign_and_claim_leases_on_state_hub_18950"
            )
        seen.add(tag)
