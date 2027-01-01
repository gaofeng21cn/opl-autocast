#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adversarial SM-R4 & SM-R2 tests for V3 State Hub batch lease gating on GPU TTS and cluster rendering."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(WB_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(WB_SCRIPTS))

import fleet_cuda_pool as fcp  # noqa: E402
import renderd_cluster_client as rcc  # noqa: E402
import v3_batch_lease_gate as gate  # noqa: E402


class _DummySlotHandle:
    def close(self) -> None:
        pass


class TestV3BatchLeaseGate(unittest.TestCase):
    def setUp(self) -> None:
        gate.reset_batch_lease_gate_for_tests()

    def tearDown(self) -> None:
        gate.reset_batch_lease_gate_for_tests()

    def _init_fake_v3_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE campaigns (
                campaign_id TEXT PRIMARY KEY,
                state TEXT NOT NULL
            );
            CREATE TABLE asset_stages (
                episode_key TEXT NOT NULL,
                stage TEXT NOT NULL,
                campaign_id TEXT,
                state TEXT NOT NULL,
                PRIMARY KEY (episode_key, stage)
            );
            CREATE TABLE work_leases (
                lease_id TEXT PRIMARY KEY,
                episode_key TEXT NOT NULL,
                action_kind TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL
            );
            INSERT INTO campaigns(campaign_id, state) VALUES ('std27-demo-camp', 'active');
            INSERT INTO campaigns(campaign_id, state) VALUES ('paused-camp', 'paused');
            INSERT INTO asset_stages(episode_key, stage, campaign_id, state)
                VALUES ('demo:s01:ep01', 'audio', 'std27-demo-camp', 'running');
            INSERT INTO work_leases(lease_id, episode_key, action_kind, expires_at, status)
                VALUES ('lease_active_1', 'demo:s01:ep01', 'build_video', '2099-01-01T00:00:00Z', 'active');
            INSERT INTO work_leases(lease_id, episode_key, action_kind, expires_at, status)
                VALUES ('lease_active_2', 'demo:s01:ep02', 'build_video', '2099-01-01T00:00:00Z', 'active');
            INSERT INTO work_leases(lease_id, episode_key, action_kind, expires_at, status)
                VALUES ('lease_committed_old', 'demo:s01:ep01', 'build_audio', '2099-01-01T00:00:00Z', 'committed');
            """
        )
        conn.commit()
        conn.close()

    def _spawn_lock_holder(self, db_path: Path) -> subprocess.Popen[str]:
        lock_p = f"{db_path}.writer.lock"
        code = (
            "import fcntl, json, sys\n"
            f"fh = open({lock_p!r}, 'a+', encoding='utf-8')\n"
            "fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "fh.seek(0); fh.truncate()\n"
            "fh.write(json.dumps({'pid': 999999}) + '\\n'); fh.flush()\n"
            "print('LOCKED', flush=True)\n"
            "sys.stdin.readline()\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if line != "LOCKED":
            err_txt = proc.stderr.read() if proc.stderr else ""
            self.fail(f"Failed to lock {lock_p}: {err_txt}")
        return proc

    @staticmethod
    def _stop_lock_holder(proc: subprocess.Popen[str]) -> None:
        try:
            if proc.poll() is None:
                if proc.stdin:
                    proc.stdin.write("\n")
                    proc.stdin.flush()
                proc.wait(timeout=3.0)
        finally:
            for s in (proc.stdin, proc.stdout, proc.stderr):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def test_stream_episodes_dag_blocks_unleased_batch_and_allows_registered_active_campaign(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_v3_gate_dag_") as td:
            db_path = Path(td) / "matrix_v3.sqlite"
            self._init_fake_v3_db(db_path)
            holder = self._spawn_lock_holder(db_path)
            try:
                with mock.patch.dict(
                    os.environ,
                    {"OPL_MATRIX_V3_DB": str(db_path), "OPL_ACTIVE_V3_LEASE_ID": "", "OPL_ACTIVE_V3_CAMPAIGN_ID": ""},
                    clear=False,
                ):
                    voice_calls: list[str] = []
                    with self.assertRaises(gate.UnleasedBatchComputeError):
                        fcp.stream_episodes_dag(
                            ["ep1", "ep2"],
                            voice_stage_fn=lambda ep: voice_calls.append(ep),
                            render_seal_stage_fn=lambda ep, _v: ep,
                        )
                    self.assertEqual(voice_calls, [])

                    with self.assertRaises(gate.UnleasedBatchComputeError):
                        fcp.stream_episodes_dag(
                            ["ep1", "ep2"],
                            voice_stage_fn=lambda ep: ep,
                            render_seal_stage_fn=lambda ep, _v: ep,
                            state_hub_campaign_id="forged-unregistered-campaign",
                        )
                    with self.assertRaises(gate.UnleasedBatchComputeError):
                        fcp.stream_episodes_dag(
                            ["ep1", "ep2"],
                            voice_stage_fn=lambda ep: ep,
                            render_seal_stage_fn=lambda ep, _v: ep,
                            state_hub_campaign_id="paused-camp",
                        )

                    res = fcp.stream_episodes_dag(
                        ["ep1", "ep2"],
                        voice_stage_fn=lambda ep: f"v:{ep}",
                        render_seal_stage_fn=lambda ep, v: f"r:{ep}:{v}",
                        state_hub_campaign_id="std27-demo-camp",
                    )
                    self.assertEqual(res["completed"], ["r:ep1:v:ep1", "r:ep2:v:ep2"])
            finally:
                self._stop_lock_holder(holder)

    def test_cluster_render_blocks_second_unleased_episode_and_verifies_active_lease(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_v3_gate_render_") as td:
            root = Path(td)
            db_path = root / "matrix_v3.sqlite"
            self._init_fake_v3_db(db_path)

            pdir = root / "proj"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "score.json").write_text(json.dumps({"style": {"styleId": "papercut_theatre"}}), encoding="utf-8")
            audio_wav = root / "audio.wav"
            audio_wav.write_bytes(b"RIFF" + b"\x00" * 64)
            out_mp4 = root / "out" / "video.mp4"
            out_mp4.parent.mkdir(parents=True, exist_ok=True)

            nodes = [
                {"node_id": "render-node-01", "max_slots": 2, "endpoints": ["render-node-01.invalid:18930"], "is_apple_coretext": False, "_rank": 0}
            ]

            def fake_pack(*_a, **_kw):
                tp = root / "bundle.tar.gz"
                tp.write_bytes(b"tar")
                return tp, "gzip"

            def fake_post(_url, node_id, _tar, target_mp4, *_a, **_kw):
                target_mp4.write_bytes(b"m" * 600_000)
                return True, [], node_id

            holder = self._spawn_lock_holder(db_path)
            try:
                with (
                    mock.patch.dict(
                        os.environ,
                        {"OPL_MATRIX_V3_DB": str(db_path), "OPL_ACTIVE_V3_LEASE_ID": "", "OPL_ACTIVE_V3_CAMPAIGN_ID": ""},
                        clear=False,
                    ),
                    mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                    mock.patch.object(rcc, "_probe_node_renderd", return_value=(True, "mock-renderd", {"cas": False, "zstd": False})),
                    mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                    mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                    mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                    mock.patch.object(rcc.subprocess, "run", return_value=mock.Mock(returncode=1)),
                ):
                    used1 = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "s01", "ep-01")
                    self.assertEqual(used1, "render-node-01")

                    with self.assertRaises(gate.UnleasedBatchComputeError):
                        rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "s01", "ep-02")

                    with self.assertRaises(gate.UnleasedBatchComputeError):
                        rcc.render_episode_on_cluster(
                            pdir, audio_wav, out_mp4, 24, "s01", "ep-02", lease_id="lease_committed_old"
                        )

                    used_leased_1 = rcc.render_episode_on_cluster(
                        pdir, audio_wav, out_mp4, 24, "s01", "ep-01", lease_id="lease_active_1"
                    )
                    used_leased_2 = rcc.render_episode_on_cluster(
                        pdir, audio_wav, out_mp4, 24, "s01", "ep-02", lease_id="lease_active_2"
                    )
                    self.assertEqual(used_leased_1, "render-node-01")
                    self.assertEqual(used_leased_2, "render-node-01")
            finally:
                self._stop_lock_holder(holder)


if __name__ == "__main__":
    unittest.main()
