#!/usr/bin/env python3
"""Unit tests for shared `runtime/asset_kit/tooling.py` (pack, dual-layout verify, query/review)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "runtime") not in sys.path:
    sys.path.insert(0, str(ROOT / "runtime"))

from asset_kit import pack_papercut_core, query_assets_core, verify_catalog_core  # noqa: E402
from asset_kit import tooling as ak_tool  # noqa: E402


def _write_wav(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(b"\x00\x00" * 480)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestAssetKitTooling(unittest.TestCase):
    def test_pack_papercut_core_cutout_and_rig_smoke(self) -> None:
        try:
            from PIL import Image, ImageDraw  # type: ignore[import-not-found]
        except ImportError:
            self.skipTest("PIL not installed")
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "raw_prop.png"
            im = Image.new("RGB", (256, 256), (255, 0, 255))
            ImageDraw.Draw(im).ellipse((64, 48, 192, 208), fill=(220, 120, 60))
            im.save(src)

            part_a = base / "part_a.png"
            part_b = base / "part_b.png"
            pa = Image.new("RGB", (120, 120), (255, 0, 255))
            ImageDraw.Draw(pa).rectangle((20, 20, 100, 100), fill=(90, 150, 200))
            pa.save(part_a)
            pb = Image.new("RGB", (80, 120), (0, 255, 0))
            ImageDraw.Draw(pb).rectangle((15, 15, 65, 105), fill=(210, 170, 80))
            pb.save(part_b)

            spec = {
                "assets": [
                    {"asset_id": "demo_cutout", "source": "raw_prop.png", "category": "props", "canvas_size": 256, "pad": 16},
                    {
                        "asset_id": "demo_rig",
                        "category": "characters",
                        "parts": {"body": "part_a.png", "arm": "part_b.png"},
                        "rig": {
                            "schema": "opl.autocast_assets.articulated_rig.v1",
                            "logicalWidth": 220,
                            "logicalHeight": 220,
                            "nodes": [
                                {"id": "root", "part": "body", "localPivot": [0, 0]},
                                {"id": "arm", "part": "arm", "parentId": "root", "localPivot": [30, -10], "swayAmpRad": 0.2},
                            ],
                        },
                    },
                ]
            }
            out = pack_papercut_core(spec, base_dir=base, out_root=base / "out")
            self.assertEqual(len(out), 2)
            self.assertTrue((base / "out/payloads/demo_cutout.webp").is_file())
            self.assertTrue((base / "out/qa/demo_cutout_qa.jpg").is_file())
            self.assertTrue((base / "out/qa/demo_rig_poses.jpg").is_file())
            self.assertTrue(out[0]["alpha_measurement"]["usable_alpha"])

    def test_flat_json_catalog_verify_query_review_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "payloads").mkdir()
            (root / "qa").mkdir()
            (root / "entries/lamp/v1").mkdir(parents=True)
            (root / "entries/lamp/v1/record.json").write_text("{}", encoding="utf-8")
            wp = root / "payloads/lamp.webp"
            wp.write_bytes(b"RIFF\x04\x00\x00\x00WEBPfake")
            wsha = hashlib.sha256(wp.read_bytes()).hexdigest()
            (root / "qa/lamp_qa.jpg").write_bytes(b"\xff\xd8\xff")
            asha = _write_wav(root / "audio/loop.wav")
            (root / "opl-package.json").write_text(json.dumps({"schema_version": "opl.package.v2", "identity": {"id": "opl-autocast-assets", "version": "1.0.0"}}), encoding="utf-8")
            (root / "catalog.json").write_text(json.dumps({
                "schema": "opl.autocast_assets.catalog.v2",
                "assets": [{
                    "asset_id": "lamp", "revision": "v1", "category": "props", "asset_kind": "atomic_cutout",
                    "reuse_policy": "universal_atomic", "style_id": "papercut_theatre",
                    "payload_path": "payloads/lamp.webp", "qa_board_path": "qa/lamp_qa.jpg",
                    "sha256": wsha, "size_bytes": wp.stat().st_size, "title": {"zh": "油灯", "en": "Oil lamp"},
                    "tags": ["light"],
                }],
                "audio": [{"audio_id": "bgm1", "payload_path": "audio/loop.wav", "sha256": asha, "channels": 1, "sample_rate_hz": 48000}],
            }), encoding="utf-8")

            # ThreadPool fallback (simulating public CI with no opl-preflight binary)
            res_tp = verify_catalog_core(root, preflight_bin="/nonexistent/opl-preflight")
            self.assertTrue(res_tp["ok"], res_tp)
            self.assertEqual(res_tp["accelerator"], "threadpool")
            self.assertEqual(res_tp["verified_assets"], 1)
            self.assertEqual(res_tp["verified_audio"], 1)

            # Query + verify + app-review
            q = query_assets_core(root, query="oil", tag="light")
            self.assertEqual(q["count"], 1)
            self.assertEqual(q["assets"][0]["asset_id"], "lamp")
            rv = query_assets_core(root, app_review=True, request={"asset_id": "lamp", "revision": "v1"})
            self.assertTrue(rv["ok"] and rv["integrity_verified"])
            self.assertTrue(query_assets_core(root, verify=True)["ok"])

            # Tamper payload -> verify catches SHA drift
            wp.write_bytes(b"RIFF\x04\x00\x00\x00WEBPbad!")
            bad = verify_catalog_core(root, preflight_bin="/nonexistent/opl-preflight")
            self.assertFalse(bad["ok"])
            self.assertTrue(bad["drifted_files"])

    def test_jsonl_catalog_verify_metadata_only_query_and_app_review(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "catalog").mkdir()
            (root / "collections").mkdir()
            (root / "records/desk/r1").mkdir(parents=True)
            (root / "payloads/paper-theatre/desk/r1").mkdir(parents=True)
            rec = {"id": "desk", "revision": "r1", "title": "诊桌", "files": []}
            rec_p = root / "records/desk/r1/record.json"
            rec_p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            rec_sha = hashlib.sha256(rec_p.read_bytes()).hexdigest()
            local_p = root / "payloads/paper-theatre/desk/r1/desk.webp"
            local_p.write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
            local_sha = hashlib.sha256(local_p.read_bytes()).hexdigest()
            rows = [
                {
                    "id": "paper:desk@r1", "source_id": "desk", "revision": "r1", "kind": "component", "title": "诊桌",
                    "portable_record": "records/desk/r1/record.json", "portable_record_sha256": rec_sha,
                    "discovery": {"category": "furniture", "style": ["papercut_theatre"], "aliases": ["desk"]},
                    "payload": [{"path": "payloads/paper-theatre/desk/r1/desk.webp", "sha256": local_sha, "bytes": local_p.stat().st_size}],
                    "series_ids": ["s01"], "review_boundary": {"admission": "approved"},
                },
                {
                    "id": "paper:remote@r1", "source_id": "remote_item", "revision": "r1", "kind": "component", "title": "远端道具",
                    "discovery": {"category": "furniture", "style": ["papercut_theatre"]},
                    "payload": [{"path": "payloads/paper-theatre/remote_item/r1/x.webp", "sha256": "0" * 64, "bytes": 10}],
                    "series_ids": ["s01"],
                },
            ]
            (root / "opl-package.json").write_text(json.dumps({"schema_version": "opl.package.v2", "identity": {"id": "mac-media-assets", "version": "2.0.0"}}), encoding="utf-8")
            (root / "catalog/assets.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
            (root / "catalog/media-storage.json").write_text(json.dumps({"bundled_source_ids": ["desk"]}), encoding="utf-8")
            (root / "collections/series.json").write_text(json.dumps({"series": {"s01": {}}, "aliases": {}}), encoding="utf-8")

            res_meta = verify_catalog_core(root, metadata_only=True)
            self.assertTrue(res_meta["ok"], res_meta)
            self.assertEqual(res_meta["remote_payloads_not_verified"], 1)
            res_full = verify_catalog_core(root, metadata_only=False)
            self.assertFalse(res_full["ok"])

            q = query_assets_core(root, query="desk", style="papercut_theatre")
            self.assertEqual(q["count"], 1)
            self.assertEqual(q["assets"][0]["id"], "paper:desk@r1")
            rv = query_assets_core(root, app_review=True, request={"schema_version": "opl-package-app-contribution-request.v1", "package_id": "mac-media-assets", "operation": "read", "ref": "mac.media.v1#review", "input": {"asset_id": "paper:desk@r1", "revision": "r1"}})
            self.assertEqual(rv["schema_version"], "opl-package-app-contribution-response.v1")
            self.assertEqual(rv["result"]["state"], "ready")
            with Path(ak_tool.__file__).open(encoding="utf-8") as fh:
                self.assertLessEqual(sum(1 for _ in fh), 900)


if __name__ == "__main__":
    unittest.main()
