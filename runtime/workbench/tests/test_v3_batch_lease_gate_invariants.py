#!/usr/bin/env python3
"""Regression tests for INV-S10-02: v3_batch_lease_gate expiry, claim_token, and episode_key enforcement."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import v3_batch_lease_gate as gate  # noqa: E402


class TestV3BatchLeaseGateInvariants(unittest.TestCase):
    def tearDown(self) -> None:
        gate.reset_batch_lease_gate_for_tests()

    def _init_db_with_lock(self, td: str):
        db_p = Path(td) / "matrix_v3.sqlite"
        conn = sqlite3.connect(str(db_p))
        conn.execute(
            """
            CREATE TABLE work_leases (
                lease_id TEXT PRIMARY KEY,
                episode_key TEXT,
                claim_token TEXT,
                expires_at TEXT,
                status TEXT
            )
            """
        )
        now = dt.datetime.now(dt.timezone.utc)
        fut = (now + dt.timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
        past = (now - dt.timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.executemany(
            "INSERT INTO work_leases VALUES (?, ?, ?, ?, ?)",
            [
                ("lease_ok", "acct:s01:ep1", "tok_ok", fut, "active"),
                ("lease_expired", "acct:s01:ep1", "tok_exp", past, "active"),
                ("lease_short", "acct:s01:ep1", "tok_short", (now + dt.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "active"),
            ],
        )
        conn.commit()
        conn.close()
        lock_fh = Path(f"{db_p}.writer.lock").open("a+", encoding="utf-8")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fh.write(json.dumps({"pid": os.getpid() + 99999}))
        lock_fh.flush()
        return db_p, lock_fh

    def test_expired_and_mismatched_leases_fail_closed_even_if_cached(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_p, lock_fh = self._init_db_with_lock(td)
            try:
                gate.enforce_v3_lease_for_batch(
                    scope="test",
                    episode_count=2,
                    lease_id="lease_ok",
                    claim_token="tok_ok",
                    episode_key="acct:s01:ep1",
                    db_path=db_p,
                )
                with self.assertRaises(gate.UnleasedBatchComputeError):
                    gate.enforce_v3_lease_for_batch(
                        scope="test",
                        episode_count=2,
                        lease_id="lease_expired",
                        claim_token="tok_exp",
                        episode_key="acct:s01:ep1",
                        db_path=db_p,
                    )
                with self.assertRaises(gate.UnleasedBatchComputeError):
                    gate.enforce_v3_lease_for_batch(
                        scope="test",
                        episode_count=2,
                        lease_id="lease_ok",
                        claim_token="wrong_tok",
                        episode_key="acct:s01:ep1",
                        db_path=db_p,
                    )
                with self.assertRaises(gate.UnleasedBatchComputeError):
                    gate.enforce_v3_lease_for_batch(
                        scope="test",
                        episode_count=2,
                        lease_id="lease_ok",
                        claim_token="tok_ok",
                        episode_key="acct:s01:other",
                        db_path=db_p,
                    )
                # Cache entry must never outlive expires_at
                self.assertTrue(gate._verify_active_lease_in_db(db_p, "lease_short", claim_token="tok_short"))
                conn = sqlite3.connect(str(db_p))
                past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
                conn.execute("UPDATE work_leases SET expires_at = ? WHERE lease_id = 'lease_short'", (past,))
                conn.commit()
                conn.close()
                # Force past expires_at inside cache tuple to confirm cache invalidation
                for k, (md, _exp) in list(gate._VERIFIED_LEASE_CACHE.items()):
                    if k[1] == "lease_short":
                        gate._VERIFIED_LEASE_CACHE[k] = (md, dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1))
                self.assertFalse(gate._verify_active_lease_in_db(db_p, "lease_short", claim_token="tok_short"))
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()


if __name__ == "__main__":
    unittest.main()
