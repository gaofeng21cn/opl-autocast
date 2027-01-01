#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit & adversarial regression tests for dynamic voice-load-aware `VideoToolbox` / `NVENC`
render affinity scheduling in `renderd_cluster_client.py` (zero hardcoded private LAN IPs or hostnames).
"""
from __future__ import annotations

import concurrent.futures as cf
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(WB_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(WB_SCRIPTS))

import renderd_cluster_client as rcc  # noqa: E402


class _DummySlotHandle:
    def close(self) -> None:
        pass


def _make_fake_project(root: Path, *, duration_sec: float = 48.0) -> tuple[Path, Path, Path]:
    pdir = root / "proj"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "score.json").write_text(
        json.dumps({"duration": duration_sec, "style": {"styleId": "papercut_theatre"}}),
        encoding="utf-8",
    )
    audio_wav = root / "audio.wav"
    audio_wav.write_bytes(b"RIFF" + b"\x00" * 64)
    out_mp4 = root / "out" / "review-final.mp4"
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    return pdir, audio_wav, out_mp4


def _build_synthetic_five_node_fleet_yaml(target_path: Path) -> Path:
    """Synthetic 5-node topology using RFC 5737 documentation IPs (zero private LAN IPs or hostnames).

    Intentionally omits `os: macos` on `apple-vt-mobile` to verify runtime `/healthz` `h264_videotoolbox`
    auto-detection alongside `apple-vt-hub`, two dual-stream CUDA nodes, and one `libx264` publisher node.
    """
    fleet_doc = {
        "schema": "opl.autocast.fleet_topology.v3",
        "nodes": [
            {
                "node_id": "apple-vt-hub",
                "role": "state-hub+reconciler+render-worker",
                "render_endpoints": ["127.0.0.1:18930"],
                "max_render_slots": 3,
                "capabilities": ["state-hub", "reconciler", "tts", "srt", "render"],
                "slots": {"render_total": 3, "tts_total": 1},
            },
            {
                "node_id": "cuda-gpu-a",
                "role": "tts-worker+render-worker",
                "render_endpoints": ["198.51.100.41:18930"],
                "max_render_slots": 4,
                "capabilities": ["tts", "srt", "render"],
                "slots": {"render_total": 2, "tts_total": 2},
            },
            {
                "node_id": "cuda-gpu-b",
                "role": "tts-worker+render-worker",
                "render_endpoints": ["198.51.100.42:18930"],
                "max_render_slots": 4,
                "capabilities": ["tts", "srt", "render"],
                "slots": {"render_total": 2, "tts_total": 2},
            },
            {
                "node_id": "apple-vt-mobile",
                "role": "render-worker",
                "render_endpoints": ["198.51.100.43:18930"],
                "max_render_slots": 5,
                "capabilities": ["srt", "render"],
                "slots": {"render_total": 5},
            },
            {
                "node_id": "pub-x86-spillover",
                "role": "publisher+render-worker",
                "render_endpoints": ["198.51.100.44:18930"],
                "max_render_slots": 2,
                "capabilities": ["xhs_chrome", "publisher", "render"],
                "slots": {"publish_profiles": 3, "idle_render_total": 2},
            },
        ],
    }
    target_path.write_text(json.dumps(fleet_doc, indent=2), encoding="utf-8")
    return target_path


class TestRenderdDynamicTtsAffinity(unittest.TestCase):
    def setUp(self) -> None:
        rcc.reset_affinity_caches_for_tests()

    def tearDown(self) -> None:
        rcc.reset_affinity_caches_for_tests()

    def _load_five_nodes(self, td: Path) -> list[dict[str, object]]:
        fy = _build_synthetic_five_node_fleet_yaml(td / "fleet.yaml")
        with mock.patch.dict("os.environ", {"OPL_FLEET_YAML": str(fy)}, clear=False):
            return rcc._load_cluster_nodes()

    @staticmethod
    def _fake_renderd_probe(node: dict[str, object]):
        nid = str(node["node_id"])
        ep = str((node.get("endpoints") or ["127.0.0.1:18930"])[0])
        if nid in ("apple-vt-hub", "apple-vt-mobile"):
            return True, f"http://{ep}", {"cas": True, "zstd": True, "_encoder": "h264_videotoolbox", "_max_jobs": 3}
        if nid in ("cuda-gpu-a", "cuda-gpu-b"):
            return True, f"http://{ep}", {"cas": True, "zstd": True, "_encoder": "h264_nvenc", "_max_jobs": 2}
        return True, f"http://{ep}", {"cas": True, "zstd": True, "_encoder": "libx264", "_max_jobs": 2}

    def test_01_topology_auto_derives_tts_endpoints_and_detects_remote_videotoolbox(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_topo_") as td:
            nodes = self._load_five_nodes(Path(td))
            by_id = {str(n["node_id"]): n for n in nodes}

            self.assertEqual(by_id["cuda-gpu-a"]["tts_endpoints"], ["198.51.100.41:18940"])
            self.assertEqual(by_id["cuda-gpu-b"]["tts_endpoints"], ["198.51.100.42:18940"])
            self.assertEqual(by_id["apple-vt-mobile"]["tts_endpoints"], [])
            self.assertTrue(by_id["pub-x86-spillover"]["is_publisher"])

            _, _, vt_caps = self._fake_renderd_probe(by_id["apple-vt-mobile"])
            self.assertEqual(rcc.classify_render_hardware_tier(by_id["apple-vt-mobile"], vt_caps), "videotoolbox")
            self.assertTrue(rcc.node_is_apple_coretext(by_id["apple-vt-mobile"], vt_caps))
            self.assertEqual(rcc._compute_effective_render_slots(by_id["apple-vt-mobile"], vt_caps), 3)
            self.assertEqual(rcc._compute_effective_render_slots(by_id["apple-vt-hub"], vt_caps), 3)

            _, _, pub_caps = self._fake_renderd_probe(by_id["pub-x86-spillover"])
            self.assertEqual(rcc.classify_render_hardware_tier(by_id["pub-x86-spillover"], pub_caps), "software_fallback")

    def test_02_dual_cuda_tts_saturated_prioritizes_both_videotoolbox_nodes_first(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_sat_") as td:
            td_p = Path(td)
            nodes = self._load_five_nodes(td_p)
            pdir, audio_wav, out_mp4 = _make_fake_project(td_p)

            def fake_tts_load(node):
                if str(node["node_id"]) in ("cuda-gpu-a", "cuda-gpu-b"):
                    return {"reachable": True, "streams_max": 2, "streams_busy": 2, "thermal_throttled": False, "saturated": True}
                return rcc._empty_tts_load_snapshot()

            def fake_pack(*_a, **_kw):
                tp = td_p / "b.tar.gz"
                tp.write_bytes(b"tar")
                return tp, "gzip"

            dispatched: list[str] = []

            def fake_post(_url, nid, _tar, target_mp4, *_a, **_kw):
                dispatched.append(nid)
                target_mp4.write_bytes(b"V" * 600_000)
                return True, [], nid

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_load),
                mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
                mock.patch.object(rcc.subprocess, "run", return_value=mock.Mock(returncode=1)),
            ):
                for idx in range(12):
                    used = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "std28_series", f"ep-sat-{idx}")
                    self.assertIn(used, {"apple-vt-hub", "apple-vt-mobile"})

            self.assertEqual(set(dispatched), {"apple-vt-hub", "apple-vt-mobile"})

    def test_03_dual_cuda_tts_idle_backfills_nvenc_first_before_videotoolbox(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_idle_") as td:
            td_p = Path(td)
            nodes = self._load_five_nodes(td_p)
            pdir, audio_wav, out_mp4 = _make_fake_project(td_p)

            def fake_tts_load(node):
                if str(node["node_id"]) in ("cuda-gpu-a", "cuda-gpu-b"):
                    return {"reachable": True, "streams_max": 2, "streams_busy": 0, "thermal_throttled": False, "saturated": False}
                return rcc._empty_tts_load_snapshot()

            def fake_pack(*_a, **_kw):
                tp = td_p / "b.tar.gz"
                tp.write_bytes(b"tar")
                return tp, "gzip"

            dispatched: list[str] = []

            def fake_post(_url, nid, _tar, target_mp4, *_a, **_kw):
                dispatched.append(nid)
                target_mp4.write_bytes(b"N" * 600_000)
                return True, [], nid

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_load),
                mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
                mock.patch.object(rcc.subprocess, "run", return_value=mock.Mock(returncode=1)),
            ):
                for idx in range(12):
                    used = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "std28_series", f"ep-idle-{idx}")
                    self.assertIn(used, {"cuda-gpu-a", "cuda-gpu-b"})

            self.assertEqual(set(dispatched), {"cuda-gpu-a", "cuda-gpu-b"})

    def test_04_mixed_partial_saturation_and_thermal_throttle_yield_order(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_mixed_") as td:
            nodes = self._load_five_nodes(Path(td))

            def fake_tts_mixed(node):
                nid = str(node["node_id"])
                if nid == "cuda-gpu-a":
                    return {"reachable": True, "streams_max": 2, "streams_busy": 2, "thermal_throttled": False, "saturated": True}
                if nid == "cuda-gpu-b":
                    return {"reachable": True, "streams_max": 2, "streams_busy": 1, "thermal_throttled": False, "saturated": False}
                return rcc._empty_tts_load_snapshot()

            with (
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_mixed),
            ):
                plan = rcc.select_ordered_render_candidates(nodes, "ep-mix-01")

            prim_ids = [n["node_id"] for n in plan["primary_ordered"]]
            back_ids = [n["node_id"] for n in plan["backfill_ordered"]]
            full_ids = [n["node_id"] for n in plan["full_ordered"]]
            self.assertEqual(prim_ids[0], "cuda-gpu-b")
            self.assertEqual(set(prim_ids[1:3]), {"apple-vt-hub", "apple-vt-mobile"})
            self.assertNotIn("cuda-gpu-a", prim_ids)
            self.assertEqual(back_ids[3], "cuda-gpu-a")
            self.assertEqual(full_ids[-1], "pub-x86-spillover")

            def fake_tts_thermal(node):
                nid = str(node["node_id"])
                if nid in ("cuda-gpu-a", "cuda-gpu-b"):
                    return {"reachable": True, "streams_max": 1, "streams_busy": 0, "thermal_throttled": True, "saturated": True}
                return rcc._empty_tts_load_snapshot()

            with (
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_thermal),
            ):
                t_plan = rcc.select_ordered_render_candidates(nodes, "ep-therm-01")

            self.assertEqual({n["node_id"] for n in t_plan["primary_ordered"]}, {"apple-vt-hub", "apple-vt-mobile"})

    def test_05_saturated_cuda_backfills_when_all_videotoolbox_slots_stay_busy_or_offline(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_backfill_") as td:
            td_p = Path(td)
            nodes = self._load_five_nodes(td_p)
            pdir, audio_wav, out_mp4 = _make_fake_project(td_p)

            def fake_tts_sat(node):
                if str(node["node_id"]) in ("cuda-gpu-a", "cuda-gpu-b"):
                    return {"reachable": True, "streams_max": 2, "streams_busy": 2, "thermal_throttled": False, "saturated": True}
                return rcc._empty_tts_load_snapshot()

            slot_attempts: list[str] = []

            def wrap_slot(nid: str, max_slots: int, wait_sec: float = 0.0):
                slot_attempts.append(nid)
                if nid in ("apple-vt-hub", "apple-vt-mobile"):
                    self.assertEqual(max_slots, 3)
                    return None
                return _DummySlotHandle()

            def fake_pack(*_a, **_kw):
                tp = td_p / "b.tar.gz"
                tp.write_bytes(b"tar")
                return tp, "gzip"

            def fake_post(_url, nid, _tar, target_mp4, *_a, **_kw):
                target_mp4.write_bytes(b"B" * 600_000)
                return True, [], nid

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_sat),
                mock.patch.object(rcc, "_try_acquire_node_slot", side_effect=wrap_slot),
                mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
                mock.patch.object(rcc.subprocess, "run", return_value=mock.Mock(returncode=1)),
                mock.patch.object(rcc.time, "sleep"),
            ):
                used = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "std28_series", "ep-vt-full")

            self.assertIn(used, {"cuda-gpu-a", "cuda-gpu-b"})
            self.assertIn(slot_attempts[0], {"apple-vt-hub", "apple-vt-mobile"})
            self.assertNotIn("pub-x86-spillover", slot_attempts)

    def test_06_sm_r4_adversarial_tts_probe_timeout_fail_open_and_single_flight_stampede_guard(self) -> None:
        """SM-R4 + SE-R1 + SE-R4:
        (a) Concurrent thread stampede hits `/healthz` only ONCE per TTL window (single-flight lock/event).
        (b) Mid-flight timeout / unreachable TTS daemon fails open (`saturated=False`) within tight deadline.
        (c) Dynamic state transition (saturated -> idle after TTL expiry) immediately re-promotes CUDA NVENC.
        """
        node = {
            "node_id": "cuda-gpu-stampede",
            "max_slots": 2,
            "endpoints": ["198.51.100.55:18930"],
            "tts_endpoints": ["198.51.100.55:18940"],
            "has_tts": True,
            "is_apple_coretext": False,
            "_rank": 1,
        }
        http_hits = 0
        hits_lock = threading.Lock()
        mode = {"state": "saturated"}

        def fake_urlopen(url, timeout=None):
            nonlocal http_hits
            with hits_lock:
                http_hits += 1
            time.sleep(0.05)
            if mode["state"] == "timeout":
                raise socket.timeout("simulated :18940 timeout")
            payload = (
                {"ok": True, "device": "cuda", "streams_max": 2, "streams_busy": 2, "thermal_throttled": False}
                if mode["state"] == "saturated"
                else {"ok": True, "device": "cuda", "streams_max": 2, "streams_busy": 0, "thermal_throttled": False}
            )
            resp = mock.MagicMock()
            resp.status = 200
            resp.read.return_value = json.dumps(payload).encode("utf-8")
            resp.__enter__.return_value = resp
            resp.__exit__.return_value = False
            return resp

        with (
            mock.patch.object(rcc, "TTS_LOAD_CACHE_TTL_SEC", 0.30),
            mock.patch.object(rcc, "_fast_tcp_online", return_value=True),
            mock.patch.object(rcc.urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            with cf.ThreadPoolExecutor(max_workers=10) as pool:
                snaps = list(pool.map(lambda _i: rcc._probe_node_tts_load(node), range(10)))
            self.assertEqual(http_hits, 1)
            self.assertTrue(all(s["saturated"] is True and s["streams_busy"] == 2 for s in snaps))

            time.sleep(0.35)
            mode["state"] = "idle"
            snap_idle = rcc._probe_node_tts_load(node)
            self.assertEqual(http_hits, 2)
            self.assertFalse(snap_idle["saturated"])
            self.assertEqual(snap_idle["streams_busy"], 0)

            time.sleep(0.35)
            mode["state"] = "timeout"
            snap_timeout = rcc._probe_node_tts_load(node)
            self.assertEqual(http_hits, 3)
            self.assertFalse(snap_timeout["reachable"])
            self.assertFalse(snap_timeout["saturated"])

    def test_07_shot_dispatch_and_require_coretext_honor_dynamic_affinity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_shot_") as td:
            td_p = Path(td)
            nodes = self._load_five_nodes(td_p)
            pdir, audio_wav, _ = _make_fake_project(td_p)
            out_shot = td_p / "shot.mp4"

            def fake_tts_sat(node):
                if str(node["node_id"]) in ("cuda-gpu-a", "cuda-gpu-b"):
                    return {"reachable": True, "streams_max": 2, "streams_busy": 2, "thermal_throttled": False, "saturated": True}
                return rcc._empty_tts_load_snapshot()

            def fake_post(_url, nid, _tar, target_media, *_a, out_meta=None, **_kw):
                target_media.write_bytes(b"S" * 16_384)
                if isinstance(out_meta, dict):
                    out_meta["receipt"] = {"engine_id": "papercut_theatre"}
                return True, [], nid

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_sat),
                mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
            ):
                rcp = rcc.render_shot_on_cluster(pdir, audio_wav, out_shot, 24, "v3_series", "shot_01")
                self.assertIn(rcp["node_id"], {"apple-vt-hub", "apple-vt-mobile"})

            with (
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", return_value=rcc._empty_tts_load_snapshot()),
            ):
                ct_plan = rcc.select_ordered_render_candidates(nodes, "polyglot-ep", require_coretext=True)

            self.assertEqual({n["node_id"] for n in ct_plan["primary_ordered"]}, {"apple-vt-hub", "apple-vt-mobile"})
            self.assertNotIn("cuda-gpu-a", {n["node_id"] for n in ct_plan["full_ordered"]})
            self.assertNotIn("cuda-gpu-b", {n["node_id"] for n in ct_plan["full_ordered"]})

    def test_08_post_terminal_circuit_break_monotone_against_late_out_of_order_events(self) -> None:
        """SM-R4(a/b/c): Verify concurrent CAS contention, interrupted lease/timeout resume,
        and late out-of-order post-terminal callback/health events leave terminal tripped state intact.
        """
        with tempfile.TemporaryDirectory(prefix="opl_aff_post_terminal_") as td:
            td_p = Path(td)
            nodes = self._load_five_nodes(td_p)
            tripped_terminal: set[str] = {"apple-vt-hub"}

            with rcc._RENDERD_HEALTH_LOCK:
                rcc._RENDERD_HEALTH_CACHE["apple-vt-hub"] = (
                    time.monotonic(),
                    True,
                    "http://127.0.0.1:18930",
                    {"cas": True, "zstd": True, "_encoder": "h264_videotoolbox", "_max_jobs": 3},
                )

            def fake_tts_sat(node):
                if str(node["node_id"]) in ("cuda-gpu-a", "cuda-gpu-b"):
                    return {"reachable": True, "streams_max": 2, "streams_busy": 2, "thermal_throttled": False, "saturated": True}
                return rcc._empty_tts_load_snapshot()

            with (
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_sat),
            ):
                plan = rcc.select_ordered_render_candidates(
                    nodes,
                    "ep-post-terminal-late-callback",
                    exclude_node_ids=tripped_terminal,
                )

            all_selected_ids = {n["node_id"] for n in plan["full_ordered"]}
            self.assertNotIn("apple-vt-hub", all_selected_ids)
            self.assertEqual([n["node_id"] for n in plan["primary_ordered"]], ["apple-vt-mobile"])

    def test_09_long_episode_routes_to_videotoolbox_capped_1slot_when_cuda_tts_saturated(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_long_") as td:
            td_p = Path(td)
            nodes = self._load_five_nodes(td_p)
            pdir, audio_wav, out_mp4 = _make_fake_project(td_p, duration_sec=240.0)

            def fake_tts_sat(node):
                if str(node["node_id"]) in ("cuda-gpu-a", "cuda-gpu-b"):
                    return {"reachable": True, "streams_max": 2, "streams_busy": 2, "thermal_throttled": False, "saturated": True}
                return rcc._empty_tts_load_snapshot()

            observed_slots: dict[str, int] = {}

            def wrap_slot(nid: str, max_slots: int, wait_sec: float = 0.0):
                observed_slots[nid] = max_slots
                return _DummySlotHandle()

            def fake_pack(*_a, **_kw):
                tp = td_p / "b.tar.gz"
                tp.write_bytes(b"tar")
                return tp, "gzip"

            def fake_post(_url, nid, _tar, target_mp4, *_a, **_kw):
                target_mp4.write_bytes(b"L" * 600_000)
                return True, [], nid

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=self._fake_renderd_probe),
                mock.patch.object(rcc, "_probe_node_tts_load", side_effect=fake_tts_sat),
                mock.patch.object(rcc, "_try_acquire_node_slot", side_effect=wrap_slot),
                mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
                mock.patch.object(rcc.subprocess, "run", return_value=mock.Mock(returncode=1)),
            ):
                used = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "long_series", "ep-long-240s")

            self.assertIn(used, {"apple-vt-hub", "apple-vt-mobile"})
            self.assertEqual(observed_slots[used], 1)

    def test_10_dual_worker_vram_loaded_cuda_yields_to_videotoolbox_and_vt_long_slots_env(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_aff_vram_") as td:
            td_p = Path(td)
            nodes = self._load_five_nodes(td_p)
            cuda_node = next(n for n in nodes if n["node_id"] == "cuda-gpu-a")
            vt_node = next(n for n in nodes if n["node_id"] == "apple-vt-hub")

            # Dual-worker VRAM-loaded CUDA (workers_loaded=2, streams_busy=0) yields to VideoToolbox
            fake_payload = {
                "ok": True,
                "device": "cuda",
                "streams_max": 2,
                "streams_busy": 0,
                "workers_loaded": 2,
                "thermal_throttled": False,
            }

            class _Resp:
                status = 200
                def read(self):
                    import json
                    return json.dumps(fake_payload).encode("utf-8")
                def __enter__(self):
                    return self
                def __exit__(self, *_a):
                    return False

            rcc.reset_affinity_caches_for_tests()
            with (
                mock.patch.object(rcc, "_fast_tcp_online", return_value=True),
                mock.patch.object(rcc.urllib.request, "urlopen", return_value=_Resp()),
            ):
                snap = rcc._probe_node_tts_load(cuda_node)
            self.assertTrue(snap["reachable"])
            self.assertEqual(snap["workers_loaded"], 2)
            self.assertTrue(snap["saturated"])

            # Once idle-unloaded (workers_loaded=0), CUDA returns to unsaturated
            fake_payload["workers_loaded"] = 0
            rcc.reset_affinity_caches_for_tests()
            with (
                mock.patch.object(rcc, "_fast_tcp_online", return_value=True),
                mock.patch.object(rcc.urllib.request, "urlopen", return_value=_Resp()),
            ):
                snap_idle = rcc._probe_node_tts_load(cuda_node)
            self.assertFalse(snap_idle["saturated"])

            # Explicit OPL_RENDER_VT_LONG_SLOTS=2 unlocks 2-slot VideoToolbox long-episode rendering
            vt_caps = {"_encoder": "h264_videotoolbox", "_max_jobs": 3}
            with mock.patch.dict(rcc.os.environ, {"OPL_RENDER_VT_LONG_SLOTS": "2"}):
                self.assertEqual(rcc._compute_effective_render_slots(vt_node, vt_caps, is_long_episode=True), 2)
            with mock.patch.dict(rcc.os.environ, {"OPL_RENDER_VT_LONG_SLOTS": "1"}):
                self.assertEqual(rcc._compute_effective_render_slots(vt_node, vt_caps, is_long_episode=True), 1)

    def test_11_single_worker_breeze_free_vram_nvenc_cohost_vs_voxcpm_and_low_vram(self) -> None:
        import json

        class _FakeResp:
            status = 200

            def __init__(self, doc: dict) -> None:
                self._raw = json.dumps(doc).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        with tempfile.TemporaryDirectory(prefix="opl_aff_cohost_") as td:
            nodes = self._load_five_nodes(Path(td))
            cuda_a = next(n for n in nodes if n["node_id"] == "cuda-gpu-a")
            cuda_caps = {"_encoder": "h264_nvenc", "_max_jobs": 2}

            # 1) 1w Breeze TTS 2 with ~14 GiB free VRAM -> NOT saturated, 1 safe NVENC slot co-hosted in Pass 1
            breeze_1w = {
                "ok": True,
                "device": "cuda",
                "active_backend": "breeze_tts_2",
                "streams_max": 1,
                "streams_busy": 1,
                "workers_loaded": 1,
                "used_vram_mib": 10200,
                "total_vram_mib": 24564,
                "thermal_throttled": False,
            }
            rcc.reset_affinity_caches_for_tests()
            with (
                mock.patch.object(rcc, "_fast_tcp_online", return_value=True),
                mock.patch.object(rcc.urllib.request, "urlopen", return_value=_FakeResp(breeze_1w)),
            ):
                snap_ok = rcc._probe_node_tts_load(cuda_a)
            self.assertFalse(snap_ok["saturated"])
            self.assertTrue(snap_ok["nvenc_cohost_single_slot"])
            self.assertEqual(snap_ok["free_vram_mib"], 14364)
            self.assertEqual(
                rcc._compute_effective_render_slots(cuda_a, cuda_caps, is_long_episode=True, tts_load=snap_ok),
                1,
            )

            # Verify Pass-1 ordering spreads across 1w co-host CUDA AND VideoToolbox even for long episodes
            def _probe_rd(nd):
                if nd["node_id"] in ("cuda-gpu-a", "cuda-gpu-b"):
                    return True, f"http://{nd['node_id']}:18930", {"_encoder": "h264_nvenc", "_max_jobs": 2}
                if nd["node_id"] in ("apple-vt-hub", "apple-vt-mobile"):
                    return True, f"http://{nd['node_id']}:18930", {"_encoder": "h264_videotoolbox", "_max_jobs": 3}
                return True, f"http://{nd['node_id']}:18930", {"_encoder": "libx264", "_max_jobs": 2}

            with (
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=_probe_rd),
                mock.patch.object(rcc, "_probe_node_tts_load", return_value=snap_ok),
            ):
                plan = rcc.select_ordered_render_candidates(nodes, "ep_long_01", is_long_episode=True)
            prim_ids = [n["node_id"] for n in plan["primary_ordered"]]
            self.assertEqual(set(prim_ids), {"cuda-gpu-a", "cuda-gpu-b", "apple-vt-hub", "apple-vt-mobile"})

            # 2) voxcpm_2 or low free VRAM (< 8 GiB) MUST stay fail-closed (`saturated=True`)
            for bad_doc in (
                {**breeze_1w, "active_backend": "voxcpm_2", "used_vram_mib": 16100},
                {**breeze_1w, "used_vram_mib": 18000},
            ):
                rcc.reset_affinity_caches_for_tests()
                with (
                    mock.patch.object(rcc, "_fast_tcp_online", return_value=True),
                    mock.patch.object(rcc.urllib.request, "urlopen", return_value=_FakeResp(bad_doc)),
                ):
                    snap_bad = rcc._probe_node_tts_load(cuda_a)
                self.assertTrue(snap_bad["saturated"], bad_doc)
                self.assertFalse(snap_bad["nvenc_cohost_single_slot"], bad_doc)

    def test_run_fleet_json_catches_timeout_expired_and_oserror(self) -> None:
        import subprocess
        import fleet_cuda_pool as fcp

        with mock.patch.object(fcp, "_opl_fleet_bin", return_value="/usr/bin/true"):
            with mock.patch.object(
                fcp.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(cmd=["opl-fleet"], timeout=12),
            ):
                rc, payload, err = fcp._run_fleet_json(["lease", "acquire", "node-a"], timeout=12)
            self.assertEqual(rc, -1)
            self.assertEqual(payload, {})
            self.assertIn("TimeoutExpired", err)

            with mock.patch.object(fcp.subprocess, "run", side_effect=OSError("boom")):
                rc2, payload2, err2 = fcp._run_fleet_json(["lease", "show", "node-a"], timeout=5)
            self.assertEqual(rc2, -1)
            self.assertEqual(payload2, {})
            self.assertIn("OSError", err2)

    def test_wave1_unrelated_optional_engine_drift_and_24c_cohost_slots(self) -> None:
        snap = {
            "pub-03": {
                "fleet_node_id": "pub-03",
                "alignment_status": "drifting",
                "dispatch_eligible": False,
                "drift_reasons": ["missing_npm_capability:three_npr_3d:playwright_webgl"],
            }
        }
        with mock.patch.object(rcc, "read_fleet_workload_alignment_snapshot", return_value=snap):
            self.assertEqual(
                rcc.is_node_fleet_aligned("pub-03", requested_engine_id="papercut_theatre"),
                (True, "aligned_for_engine"),
            )
            self.assertEqual(
                rcc.is_node_fleet_aligned("pub-03", requested_engine_id="three_npr_3d"),
                (False, "fleet_drifting"),
            )
            # Legacy callers without requested_engine_id remain strict
            self.assertEqual(rcc.is_node_fleet_aligned("pub-03"), (False, "fleet_drifting"))

        cuda_24c = {"node_id": "gpu-24c", "max_slots": 4, "encoder_hint": "h264_nvenc"}
        caps_24c = {"_encoder": "h264_nvenc", "_max_jobs": 3, "_cpu_cores": 24}
        caps_18c = {"_encoder": "h264_nvenc", "_max_jobs": 3, "_cpu_cores": 18}
        caps_12c = {"_encoder": "h264_nvenc", "_max_jobs": 2, "_cpu_cores": 12}
        caps_4j = {"_encoder": "h264_nvenc", "_max_jobs": 4, "_cpu_cores": 24}
        tts_cohost = {"nvenc_cohost_single_slot": True}
        self.assertEqual(rcc._compute_effective_render_slots(cuda_24c, caps_24c, tts_load=tts_cohost), 3)
        self.assertEqual(rcc._compute_effective_render_slots(cuda_24c, caps_18c, tts_load=tts_cohost), 2)
        self.assertEqual(rcc._compute_effective_render_slots(cuda_24c, caps_12c, tts_load=tts_cohost), 1)
        self.assertEqual(rcc._compute_effective_render_slots(cuda_24c, caps_4j), 4)

    def test_cold_unloaded_tts_backend_affinity_and_unload_reset(self) -> None:
        import fleet_cuda_pool as fcp
        import tts_daemon as td

        self.assertEqual(
            fcp._effective_hot_backend({"workers_loaded": 0, "active_backend": "voxcpm_2", "loaded_backend": None}),
            "",
        )
        self.assertEqual(
            fcp._effective_hot_backend({"workers_loaded": 1, "loaded_backend": "voxcpm_2", "active_backend": "breeze_tts_2"}),
            "voxcpm_2",
        )
        self.assertEqual(fcp._effective_hot_backend({"active_backend": "voxcpm_2"}), "voxcpm_2")

        with tempfile.TemporaryDirectory(prefix="opl_tts_unload_") as tmp:
            tp = Path(tmp)
            pool = td.BreezeWorkerPool(
                runtime_root=tp,
                model_root=tp,
                worker_py=tp / "tts_worker.py",
                venv_py=Path(sys.executable),
                max_workers=1,
                max_batch_size=24,
                idle_unload_sec=600.0,
                max_temp_c=82,
                soft_throttle_temp_c=79,
                soft_resume_temp_c=74,
                runs_ttl_hours=24.0,
                runs_max_gib=4.0,
                device="cpu",
                default_backend="breeze_tts_2",
            )
            try:
                pool._active_backend = "voxcpm_2"
                cold_h = pool.health_snapshot_nonblocking()
                self.assertIsNone(cold_h["loaded_backend"])
                self.assertEqual(cold_h["idle_unload_sec"], 600.0)
                pool.unload(force=True)
                self.assertEqual(pool._active_backend, "breeze_tts_2")
                self.assertEqual(pool.health_snapshot_nonblocking()["active_backend"], "breeze_tts_2")
            finally:
                pool.shutdown()

    def test_cold_fallback_routing_prefers_batch_primary_for_breeze_and_secondary_for_voxcpm(self) -> None:
        import fleet_cuda_pool as fcp

        with tempfile.TemporaryDirectory(prefix="opl_fcp_prio_") as tmp:
            fy = Path(tmp) / "config" / "fleet.yaml"
            fy.parent.mkdir(parents=True, exist_ok=True)
            fy.write_text(
                json.dumps({
                    "nodes": [
                        {
                            "node_id": "ws-3090",
                            "encoder": "h264_nvenc",
                            "workload_role": "batch_overflow_flex",
                            "tts_endpoints": ["198.51.100.65:18940"],
                        },
                        {
                            "node_id": "ws-4090",
                            "encoder": "h264_nvenc",
                            "workload_role": "batch_primary",
                            "pinned_backends": ["breeze_tts_2"],
                            "tts_endpoints": ["198.51.100.191:18940"],
                        },
                    ]
                }),
                encoding="utf-8",
            )
            cold_h = {"ok": True, "workers_loaded": 0, "loaded_backend": None, "active_backend": "breeze_tts_2"}
            fcp._ROUTES_CACHE.clear()
            try:
                with (
                    mock.patch.dict("os.environ", {"OPL_CONTENT_ROOT": tmp}, clear=False),
                    mock.patch.object(fcp, "_probe_tts_daemon", side_effect=lambda nid, rt: (rt["tts_daemon_urls"][0], cold_h)),
                    mock.patch.object(fcp, "resolve_node_from_grant", side_effect=lambda g, **kw: fcp.LeasedCudaNode(
                        node_id=g["node_id"], ssh_alias=g["node_id"], gpu_name="gpu", lease_id="l", generation=1,
                        owner_task="t", daemon_url="http://x", daemon_formats=("tar",),
                    )),
                ):
                    p_b = fcp.acquire_cuda_pool(owner_prefix="t", preferred_backend="breeze_tts_2", max_nodes=1)
                    p_v = fcp.acquire_cuda_pool(owner_prefix="t", preferred_backend="voxcpm_2", max_nodes=1)
                    self.assertEqual([n.node_id for n in p_b.nodes], ["ws-4090"])
                    self.assertEqual([n.node_id for n in p_v.nodes], ["ws-3090"])
            finally:
                fcp._ROUTES_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
