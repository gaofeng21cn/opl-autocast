from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(WB_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(WB_SCRIPTS))

import workbench_config as wc  # noqa: E402


class TestWorkbenchConfigCatalogFallback(unittest.TestCase):
    def test_load_backend_profile_falls_back_to_engine_ssot_catalog(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl-wb-catalog-fb-") as td:
            studio_root = Path(td)
            prof_dir = studio_root / "profiles" / "backends"
            prof_dir.mkdir(parents=True, exist_ok=True)
            prof_path = prof_dir / "local.yaml"
            prof_path.write_text(
                "\n".join(
                    [
                        "schema: medical_video_backend_profile/v1",
                        "profile_id: test_local_studio",
                        "catalog: backends/config/media_backends.yaml",
                        "video: {}",
                        "audio: {}",
                        "policy: {}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            wb = {
                "active_profiles": {
                    "media_backends": "profiles/backends/local.yaml",
                }
            }
            resolved_path, effective = wc.load_backend_profile(workbench=wb, root=studio_root)
            self.assertEqual(resolved_path, prof_path)
            self.assertEqual(effective["schema"], "medical_video_effective_backends/v1")
            expected_catalog = (REPO_ROOT / "runtime" / "workbench" / "backends" / "config" / "media_backends.yaml").resolve()
            self.assertEqual(Path(effective["catalog_path"]).resolve(), expected_catalog)


if __name__ == "__main__":
    unittest.main()
