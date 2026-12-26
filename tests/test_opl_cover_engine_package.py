#!/usr/bin/env python3
"""Tests verifying the unified `opl_cover_engine` subpackage and backward-compatible shims."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import opl_cover_engine as oce  # noqa: E402
import compose_episode_cover as cec  # noqa: E402
import cover_perceptual_embed as cpe  # noqa: E402
import cover_visual_critic as cvc  # noqa: E402


def _make_cutout(path: Path, color: tuple[int, int, int, int], *, variant: int = 0) -> Path:
    im = cec.Image.new("RGBA", (300, 300), (0, 0, 0, 0))
    d = cec.ImageDraw.Draw(im)
    if variant == 0:
        d.ellipse((40, 40, 260, 260), fill=color)
        d.rectangle((100, 100, 200, 200), fill=(245, 240, 225, 255))
    else:
        d.polygon([(150, 24), (272, 254), (28, 254)], fill=color)
    im.save(path)
    return path


class OplCoverEnginePackageTests(unittest.TestCase):
    def test_shim_parity_and_spec_from_file_location(self) -> None:
        self.assertIs(cec.compose_episode_cover, oce.compose_episode_cover)
        self.assertIs(cec.COVER_EDITION, oce.COVER_EDITION)
        self.assertIs(cec.COVER_ENGINE_VERSION, oce.COVER_ENGINE_VERSION)
        self.assertTrue(callable(getattr(cec, "_verify_layout_bounds", None)))
        self.assertTrue(callable(getattr(cec, "_hex_rgb", None)))
        self.assertIs(cpe.embed_images, oce.embed_images)
        self.assertIs(cvc.evaluate_cover_mobile_critic, oce.evaluate_cover_mobile_critic)

        # Simulate external callers like bilibili_adapter loading compose_episode_cover.py by file path.
        shim_path = SCRIPTS_DIR / "compose_episode_cover.py"
        spec = importlib.util.spec_from_file_location("ext_loaded_cec_test", shim_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(Path(mod.__file__).resolve(), shim_path.resolve())
        self.assertEqual(mod.COVER_EDITION, oce.COVER_EDITION)
        self.assertTrue(callable(mod.compose_episode_cover))

    def test_cutout_selector_semantic_ranking_and_anatomical_guard(self) -> None:
        self.assertTrue(oce.anatomical_domain_conflict("前列腺增生 bph", "uterus ovary endometrial"))
        self.assertFalse(oce.anatomical_domain_conflict("甲状腺结节", "thyroid butterfly nodule"))
        with tempfile.TemporaryDirectory() as td:
            p1 = _make_cutout(Path(td) / "a.png", (180, 60, 60, 255), variant=0)
            p2 = _make_cutout(Path(td) / "b.png", (40, 120, 160, 255), variant=1)
            p3 = _make_cutout(Path(td) / "c.png", (90, 140, 60, 255), variant=0)
            records = [
                {"asset_id": "uterus_ovary_papercut_v1", "path": p1, "hay": "uterus ovary pelvic 子宫 卵巢", "is_generic_template": False},
                {"asset_id": "prostate_bladder_hero_v1", "path": p2, "hay": "prostate bladder urology 前列腺 膀胱", "is_generic_template": False},
                {"asset_id": "thyroid_nodule_papercut_v1", "path": p3, "hay": "thyroid nodule neck 甲状腺 结节", "is_generic_template": False},
            ]
            res = oce.select_cutouts_from_records(
                records,
                series_id="urology_s01",
                episode_id="01_bph",
                xhs_title="前列腺增生夜尿多？",
            )
            self.assertEqual(res["asset_ids"][0], "prostate_bladder_hero_v1")
            self.assertNotIn("uterus_ovary_papercut_v1", res["asset_ids"])
            self.assertGreater(res["semantic_fit_0_1"], 0.0)

    def test_compose_cover_16x9_modes_safe_zone_and_audit_batch(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow unavailable")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            c1 = _make_cutout(td_p / "c1.png", (190, 90, 60, 255), variant=0)
            c2 = _make_cutout(td_p / "c2.png", (40, 110, 150, 255), variant=1)
            outs: list[Path] = []
            for idx, st in enumerate(("archival", "cinematic", "contrast")):
                out_jpg = td_p / f"cov_{idx}_{st}.jpg"
                res = oce.compose_cover_16x9(
                    seed_key=f"demo_series:0{idx + 1}",
                    pill_text=f"专题 · 第 0{idx + 1} 集",
                    headline=["荷马为何写对失传头盔", "迈锡尼考古证据"],
                    subtitle="五百年前的野猪牙头盔如何穿过口述史留存",
                    signature_text="测试档案",
                    out_jpg=out_jpg,
                    cutout_paths=[c1, c2],
                    cover_style=st,
                    avoid_cover_paths=outs,
                    ep_num=idx + 1,
                )
                self.assertEqual(res["cover_dimensions"], [1920, 1080])
                self.assertTrue(res["safe_zone_clear"])
                self.assertTrue(out_jpg.is_file())
                outs.append(out_jpg)
            rep = oce.audit_cover_batch_quality(outs, min_median_dhash=8, include_embeddings=False)
            self.assertEqual(rep["count"], 3)
            self.assertEqual(rep["zeros"], 0)
            self.assertTrue(rep["ok"], rep)


if __name__ == "__main__":
    unittest.main()
