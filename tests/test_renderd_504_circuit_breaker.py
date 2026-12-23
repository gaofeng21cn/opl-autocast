#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for `opl-renderd` HTTP 504/timeout circuit breaking and fallback isolation."""
from __future__ import annotations

import importlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib import error as urlerror

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(WB_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(WB_SCRIPTS))

import renderd_cluster_client as rcc  # noqa: E402


class _DummySlotHandle:
    def close(self) -> None:
        pass


def _make_fake_project(root: Path) -> tuple[Path, Path, Path]:
    pdir = root / "proj"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "score.json").write_text(json.dumps({"style": {"styleId": "papercut_theatre"}}), encoding="utf-8")
    audio_wav = root / "audio.wav"
    audio_wav.write_bytes(b"RIFF" + b"\x00" * 64)
    out_mp4 = root / "out" / "review-final.mp4"
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    return pdir, audio_wav, out_mp4


class TestRenderd504CircuitBreaker(unittest.TestCase):
    def test_http_timeout_default_and_env_override(self) -> None:
        self.assertGreaterEqual(rcc.RENDERD_HTTP_TIMEOUT_SEC, 540)
        with mock.patch.dict("os.environ", {"OPL_RENDERD_HTTP_TIMEOUT_SEC": "600"}, clear=False):
            reloaded = importlib.reload(rcc)
            self.assertEqual(reloaded.RENDERD_HTTP_TIMEOUT_SEC, 600)
        importlib.reload(rcc)

    def test_single_node_504_breaks_after_one_attempt_and_disables_local_renderd_on_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_cb_single_") as td:
            pdir, audio_wav, out_mp4 = _make_fake_project(Path(td))
            nodes = [
                {"node_id": "node-local-mac", "max_slots": 3, "endpoints": ["127.0.0.1:18930"], "is_apple_coretext": True, "_rank": 2}
            ]
            captured_calls: list[str] = []
            captured_fb_env: dict[str, str] = {}

            def fake_pack(*_args, **_kwargs):
                tar_p = Path(td) / "bundle.tar.gz"
                tar_p.write_bytes(b"tar")
                return tar_p, "gzip"

            def fake_urlopen(_req, timeout=None):
                captured_calls.append(f"http:{timeout}")
                raise urlerror.HTTPError(
                    url="http://127.0.0.1:18930/render",
                    code=504,
                    msg="Gateway Timeout",
                    hdrs=None,
                    fp=io.BytesIO(b"timeout"),
                )

            def fake_subproc_run(cmd, **kwargs):
                if isinstance(cmd, list) and any("render_javascript_animation.py" in str(c) for c in cmd):
                    captured_fb_env.update(kwargs.get("env") or {})
                    out_mp4.write_bytes(b"0" * 600_000)
                    return mock.Mock(returncode=0)
                return mock.Mock(returncode=1)

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", return_value=(True, "http://127.0.0.1:18930", {"cas": False, "zstd": False})),
                mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
                mock.patch.object(rcc.urllib.request, "urlopen", side_effect=fake_urlopen),
                mock.patch.object(rcc.subprocess, "run", side_effect=fake_subproc_run),
                mock.patch.object(rcc.time, "sleep"),
            ):
                used = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "polyglot_test", "ep-1")

            self.assertEqual(used, "local-playwright")
            self.assertEqual(len(captured_calls), 1)
            self.assertEqual(captured_calls[0], f"http:{rcc.RENDERD_HTTP_TIMEOUT_SEC}")
            self.assertEqual(captured_fb_env.get("OPL_DISABLE_LOCAL_RENDERD"), "1")

    def test_dual_node_504_fails_over_immediately_to_healthy_node(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_cb_dual_") as td:
            pdir, audio_wav, out_mp4 = _make_fake_project(Path(td))
            nodes = [
                {"node_id": "gpu-node-a", "max_slots": 2, "endpoints": ["198.51.100.11:18930"], "is_apple_coretext": False, "_rank": 0},
                {"node_id": "gpu-node-b", "max_slots": 2, "endpoints": ["198.51.100.12:18930"], "is_apple_coretext": False, "_rank": 1},
            ]
            attempts: list[str] = []

            def fake_probe(node):
                return True, f"http://{node['endpoints'][0]}", {"cas": False, "zstd": False}

            def fake_pack(*_args, **_kwargs):
                tar_p = Path(td) / "bundle.tar.gz"
                tar_p.write_bytes(b"tar")
                return tar_p, "gzip"

            def fake_post(base_url, node_id, _tar, target_mp4, *_args, out_meta=None, **_kwargs):
                attempts.append(node_id)
                if len(attempts) == 1:
                    if out_meta is not None:
                        out_meta["http_status"] = 504
                        out_meta["timed_out"] = True
                    return False, [], ""
                target_mp4.write_bytes(b"1" * 600_000)
                return True, [], node_id

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=fake_probe),
                mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
                mock.patch.object(rcc.subprocess, "run", return_value=mock.Mock(returncode=1)),
                mock.patch.object(rcc.time, "sleep"),
            ):
                used = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "regular_series", "ep-2")

            self.assertEqual(len(attempts), 2)
            self.assertNotEqual(attempts[0], attempts[1])
            self.assertEqual(used, attempts[1])

    def test_409_version_fenced_fails_over_immediately_without_retry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_cb_fence_") as td:
            pdir, audio_wav, out_mp4 = _make_fake_project(Path(td))
            nodes = [
                {"node_id": "gpu-node-lag", "max_slots": 2, "endpoints": ["198.51.100.21:18930"], "is_apple_coretext": False, "_rank": 0},
                {"node_id": "gpu-node-ok", "max_slots": 2, "endpoints": ["198.51.100.22:18930"], "is_apple_coretext": False, "_rank": 1},
            ]
            attempts: list[str] = []
            seen_meta: dict[str, object] = {}
            fenced_id: dict[str, str] = {}

            def fake_urlopen(req, timeout=None):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                nid = "gpu-node-lag" if "198.51.100.21" in url else "gpu-node-ok"
                attempts.append(nid)
                if len(attempts) == 1:
                    fenced_id["id"] = nid
                    raise urlerror.HTTPError(
                        url=url,
                        code=409,
                        msg="Conflict",
                        hdrs=None,
                        fp=io.BytesIO(json.dumps({"ok": False, "error": "version_fenced", "lagging": [{"engine": "stage_engine"}]}).encode("utf-8")),
                    )
                resp = mock.MagicMock()
                resp.status = 200
                resp.read.return_value = b"2" * 600_000
                resp.headers = {}
                resp.__enter__.return_value = resp
                resp.__exit__.return_value = False
                return resp

            def fake_pack(*_args, **_kwargs):
                tar_p = Path(td) / "bundle.tar.gz"
                tar_p.write_bytes(b"tar")
                return tar_p, "gzip"

            orig_post = rcc._post_renderd_job

            def wrap_post(*args, out_meta=None, **kwargs):
                res = orig_post(*args, out_meta=out_meta, **kwargs)
                if len(attempts) == 1 and isinstance(out_meta, dict):
                    seen_meta.update(out_meta)
                return res

            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=lambda n: (True, f"http://{n['endpoints'][0]}", {"cas": False, "zstd": False})),
                mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                mock.patch.object(rcc, "_pack_render_bundle", side_effect=fake_pack),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=wrap_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
                mock.patch.object(rcc.subprocess, "run", return_value=mock.Mock(returncode=1)),
                mock.patch.object(rcc.urllib.request, "urlopen", side_effect=fake_urlopen),
                mock.patch.object(rcc.time, "sleep") as sleep_mock,
            ):
                used = rcc.render_episode_on_cluster(pdir, audio_wav, out_mp4, 24, "regular_series", "ep-fence")

            self.assertEqual(len(attempts), 2)
            self.assertNotEqual(attempts[0], attempts[1])
            self.assertEqual(used, attempts[1])
            self.assertEqual(attempts[0], fenced_id["id"])
            self.assertTrue(seen_meta.get("version_fenced"))
            sleep_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
