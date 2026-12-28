"""Regression guards preventing paper_collage static actor atlases from sneaking into papercut_theatre*."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import anti_ppt_gate  # noqa: E402
import paper_project  # noqa: E402


def _seed_papercut_project(
    root: Path,
    *,
    style_id: str = "papercut_theatre",
    format_mode: str = "standard",
    host_blockings: list[str] | None = None,
    ts_body: str,
    write_rig: bool = True,
    manifest_assets: list[dict] | None = None,
) -> Path:
    ep = root / "ep"
    (ep / "src").mkdir(parents=True, exist_ok=True)
    (ep / "preproduction").mkdir(parents=True, exist_ok=True)
    blockings = host_blockings or ["left", "right", "desk", "offstage"]
    shots = [
        {"id": f"S0{i}", "title": f"Shot {i}", "start": (i - 1) * 5.0, "end": i * 5.0}
        for i in range(1, len(blockings) + 1)
    ]
    sb_shots = [
        {
            "shot_id": f"S0{i}",
            "silent_read": f"纸剧场物理装置清晰展示第 {i} 幕核心视觉隐喻变化",
            "host_blocking": blk,
            "camera_mode": "push_in",
            "heading": f"标题 {i}",
            "object_tags": [],
        }
        for i, blk in enumerate(blockings, start=1)
    ]
    (ep / "score.json").write_text(
        json.dumps(
            {
                "style": {"styleId": style_id, "renderer": "canvas2d"},
                "shots": shots,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep / "preproduction/storyboard.json").write_text(
        json.dumps(
            {
                "schema": "autocast_storyboard/v2",
                "format_mode": format_mode,
                "shots": sb_shots,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep / "asset_manifest.json").write_text(
        json.dumps({"assets": manifest_assets or []}, ensure_ascii=False),
        encoding="utf-8",
    )
    if write_rig:
        (ep / "src/dr-mie-rig.json").write_text(
            json.dumps({"version": 1, "actorId": "dr_mie", "imageId": "dr_mie_papercut_fullbody_v1"}),
            encoding="utf-8",
        )
    (ep / "src/episodeshots.ts").write_text(ts_body, encoding="utf-8")
    return ep


_VALID_TS = """
export const shots = [
  { id: "S01", depth: "theatre", camera: cameraPushIn({x:640,y:300}), render(c) { drawOpenChronicleCodex(c, {}); actStagePuppet(c, {}); } },
  { id: "S02", depth: "theatre", camera: cameraPullBack({x:640,y:300}), render(c) { drawArticulatedBalanceScale(c, {}); actStagePuppet(c, {}); } },
  { id: "S03", depth: "theatre", camera: cameraPanFollow({x:300,y:300},{x:900,y:300},1.1), render(c) { drawMagnifyingLoupeInspection(c, {}); drawPuppetRig(c, {}); } },
  { id: "S04", depth: "theatre", camera: cameraTabletopDrift(640,300,1.0,20), render(c) { drawUnfoldingExpeditionMap(c, {}); } },
];
"""


class TestPapercutSkeletalRigGuard(unittest.TestCase):
    def test_blocks_legacy_paper_collage_actor_in_ts_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ep_ts = _seed_papercut_project(
                Path(td) / "ts_case",
                ts_body=_VALID_TS.replace("actStagePuppet(c, {});", "drawActorAtlas(c, 'dr_mie_acting_v2');"),
            )
            rep_ts = anti_ppt_gate.audit_project_anti_ppt(ep_ts)
            self.assertFalse(rep_ts["ok"])
            self.assertIn("legacy_paper_collage_actor_in_papercut", {v["code"] for v in rep_ts["violations"]})

            ep_mf = _seed_papercut_project(
                Path(td) / "mf_case",
                ts_body=_VALID_TS,
                manifest_assets=[
                    {"asset_id": "dr_mie_acting_v2", "path": "assets/dr_mie_acting_v2/sheet.png", "visual_layer": "character"}
                ],
            )
            rep_mf = anti_ppt_gate.audit_project_anti_ppt(ep_mf)
            self.assertFalse(rep_mf["ok"])
            self.assertIn("legacy_paper_collage_actor_in_papercut", {v["code"] for v in rep_mf["violations"]})

    def test_blocks_missing_rig_json_or_missing_skeletal_driver(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ep_norig = _seed_papercut_project(Path(td) / "norig", ts_body=_VALID_TS, write_rig=False)
            rep_norig = anti_ppt_gate.audit_project_anti_ppt(ep_norig)
            self.assertFalse(rep_norig["ok"])
            self.assertIn("missing_skeletal_puppet_rig_in_papercut", {v["code"] for v in rep_norig["violations"]})

            ts_no_drv = _VALID_TS.replace("actStagePuppet(c, {});", "").replace("drawPuppetRig(c, {});", "")
            ep_nodrv = _seed_papercut_project(Path(td) / "nodrv", ts_body=ts_no_drv, write_rig=True)
            rep_nodrv = anti_ppt_gate.audit_project_anti_ppt(ep_nodrv)
            self.assertFalse(rep_nodrv["ok"])
            self.assertIn("missing_skeletal_puppet_rig_in_papercut", {v["code"] for v in rep_nodrv["violations"]})

    def test_allows_valid_skeletal_rig_and_sindarin_storyteller_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ep_ok = _seed_papercut_project(
                Path(td) / "sjn_ok",
                style_id="papercut_theatre_sjn",
                format_mode="sindarin_storyteller",
                host_blockings=["storyteller_desk", "storyteller_desk_closeup", "offstage", "offstage"],
                ts_body=_VALID_TS,
                write_rig=True,
            )
            rep = anti_ppt_gate.audit_project_anti_ppt(ep_ok)
            self.assertTrue(rep["ok"], rep["violations"])

    def test_project_style_selection_defaults_to_papercut_theatre(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "score.json").write_text("{}", encoding="utf-8")
            sel = paper_project.project_style_selection(p, {})
            self.assertEqual(sel["style_id"], "papercut_theatre")
            self.assertEqual(sel["style_profile_ref"], "runtime/engines/papercut_theatre/engine.manifest.json")

    def test_engine_manifest_includes_yue_and_sjn(self) -> None:
        mf = json.loads((REPO_ROOT / "runtime/engines/papercut_theatre/engine.manifest.json").read_text(encoding="utf-8"))
        for st in ("papercut_theatre", "papercut_theatre_en", "papercut_theatre_yue", "papercut_theatre_sjn"):
            self.assertIn(st, mf["styles"])


if __name__ == "__main__":
    unittest.main()
