#!/usr/bin/env python3
"""Offline GPU-free unit tests for declarative conlang proxies, Sindarin/Quenya transliteration, and flat-dir PolyglotSeedVC isolation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from runtime.voice_studio.conlang import (  # noqa: E402
    get_conlang_proxy,
    is_conlang_lang,
    list_conlang_proxies,
    transliterate_conlang,
)
import chinese_prosody_lexicon as cpl  # noqa: E402
import polyglot_seedvc as psv  # noqa: E402


class TestConlangProxyAndRouting(unittest.TestCase):
    def test_registry_json_and_language_badges_registered(self) -> None:
        reg_path = REPO_ROOT / "runtime" / "workbench" / "data" / "conlang_proxies.json"
        self.assertTrue(reg_path.is_file())
        doc = json.loads(reg_path.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema_version"], "opl.conlang_proxies.v1")
        self.assertIn("sjn", doc["proxies"])
        self.assertIn("qya", doc["proxies"])
        self.assertEqual(len(doc["proxies"]["sjn"]["rules"]), 6)
        self.assertEqual(doc["proxies"]["sjn"]["rule_set_id"], "sindarin_to_welsh_v1")
        self.assertEqual(doc["proxies"]["qya"]["rule_set_id"], "quenya_to_finnish_v1")

        proxies = list_conlang_proxies()
        self.assertIn("sjn", proxies)
        self.assertIn("qya", proxies)
        self.assertTrue(is_conlang_lang("sjn"))
        self.assertTrue(is_conlang_lang("qya"))
        self.assertFalse(is_conlang_lang("zh"))

        for code, expected_badge in (
            ("cy", "威尔士语 · Cymraeg"),
            ("sjn", "辛达语 · Sindarin"),
            ("qya", "昆雅语 · Quenya"),
        ):
            self.assertIn(code, cpl.LANGUAGE_BADGE_REGISTRY)
            self.assertEqual(cpl.resolve_language_badge(code, doc_default_lang="zh"), expected_badge)

    def test_sindarin_six_ordered_rules_and_preservation(self) -> None:
        expected_words = {
            "galvorn": "galforn",
            "elloth": "elloth",
            "alf": "alf",
            "eff": "eff",
            "aff": "aff",
            "OFF": "OFF",
            "nefn": "neffn",
            "fíriel": "ffíriel",
            "Fíriel": "Ffíriel",
            "daur": "dawr",
            "Daur": "Dawr",
            "lhûg": "llŵg",
            "Lhûg": "Llŵg",
            "dadh": "dadd",
            "Dadh": "Dadd",
            "roch": "roch",
            "ithil": "ithil",
            "rhûn": "rhŵn",
            "ân": "ân",
            "êl": "êl",
            "îr": "îr",
            "nôr": "nôr",
        }
        for src, expected in expected_words.items():
            with self.subTest(word=src):
                self.assertEqual(transliterate_conlang(src, "sjn"), expected)

        subtitle_original = "Mae govannen! Elen síla erin daur, a galvorn dadh nuin lhûg."
        subtitle_copy = str(subtitle_original)
        spoken = transliterate_conlang(subtitle_original, "sjn")
        self.assertEqual(subtitle_original, subtitle_copy)
        self.assertEqual(spoken, "Mae gofannen! Elen síla erin dawr, a galforn dadd nwin llŵg.")

    def test_quenya_orthography_and_custom_extra_registry(self) -> None:
        qya_src = "Elen síla lúmenn' omentielvo, Quenya cala! Calaquendi."
        self.assertEqual(
            transliterate_conlang(qya_src, "qya"),
            "Elen síla lúmenn' omentielvo, Kvenya kala! Kalakvendi.",
        )

        with tempfile.TemporaryDirectory() as tmp:
            custom_json = Path(tmp) / "custom_conlang.json"
            custom_json.write_text(
                json.dumps({
                    "schema_version": "opl.conlang_proxies.v1",
                    "proxies": {
                        "epo": {
                            "display_name": "Esperanto",
                            "endonym": "世界语 · Esperanto",
                            "proxy_lang": "it",
                            "edge_female": "it-IT-ElsaNeural",
                            "edge_male": "it-IT-DiegoNeural",
                            "mms_repo": "facebook/mms-tts-epo",
                            "rules": [
                                {"pattern": "ĉ", "replacement": "ci", "flags": ["IGNORECASE"], "preserve_case": True}
                            ],
                        }
                    },
                }),
                encoding="utf-8",
            )
            entry = get_conlang_proxy("epo", extra_registry_paths=[custom_json])
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertEqual(entry["proxy_lang"], "it")
            self.assertEqual(transliterate_conlang("Ĉielo", "epo", extra_registry_paths=[custom_json]), "Ciielo")

    def test_polyglot_seedvc_conlang_routing_and_subtitle_separation(self) -> None:
        self.assertTrue(psv.is_polyglot_seedvc_lang("cy"))
        self.assertTrue(psv.is_polyglot_seedvc_lang("sjn"))
        self.assertTrue(psv.is_polyglot_seedvc_lang("qya"))

        cy_entry = psv.get_polyglot_voice_entry("cy")
        self.assertEqual(cy_entry["edge_female"], "cy-GB-NiaNeural")
        self.assertEqual(cy_entry["edge_male"], "cy-GB-AledNeural")
        self.assertEqual(cy_entry["mms_repo"], "facebook/mms-tts-cym")

        sjn_entry = psv.get_polyglot_voice_entry("sjn")
        self.assertTrue(sjn_entry.get("conlang_proxy"))
        self.assertEqual(sjn_entry["proxy_lang"], "cy")
        self.assertEqual(sjn_entry["edge_female"], "cy-GB-NiaNeural")
        self.assertEqual(sjn_entry["edge_male"], "cy-GB-AledNeural")
        self.assertEqual(sjn_entry["mms_repo"], "facebook/mms-tts-cym")
        self.assertEqual(sjn_entry["rule_set_id"], "sindarin_to_welsh_v1")

        qya_entry = psv.get_polyglot_voice_entry("qya")
        self.assertTrue(qya_entry.get("conlang_proxy"))
        self.assertEqual(qya_entry["proxy_lang"], "fi")
        self.assertEqual(qya_entry["edge_female"], "fi-FI-NooraNeural")
        self.assertEqual(qya_entry["edge_male"], "fi-FI-HarriNeural")
        self.assertEqual(qya_entry["mms_repo"], "facebook/mms-tts-fin")

        with tempfile.TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "sjn_src.wav"
            captured: dict[str, str] = {}

            def _fake_edge(spoken_txt: str, voice: str, dst: Path, **kwargs) -> None:
                captured["text"] = spoken_txt
                captured["voice"] = voice
                dst.write_bytes(b"RIFFfake")

            raw_caption = "Fíriel a galvorn dadh nuin lhûg, alf!"
            with mock.patch.object(psv, "_edge_synthesize_to_wav", side_effect=_fake_edge):
                res = psv.synthesize_native_source_wav(raw_caption, "sjn", gender="female", out_wav=out_wav)

            self.assertEqual(captured["voice"], "cy-GB-NiaNeural")
            self.assertEqual(captured["text"], "Ffíriel a galforn dadd nwin llŵg, alf!")
            self.assertTrue(res["conlang_proxy_applied"])
            self.assertEqual(res["proxy_lang"], "cy")
            self.assertEqual(res["original_text"], raw_caption)
            self.assertEqual(res["spoken_proxy_text"], "Ffíriel a galforn dadd nwin llŵg, alf!")

    def test_remote_flat_directory_isolated_import_without_voice_studio_tree(self) -> None:
        src_py = SCRIPTS_DIR / "polyglot_seedvc.py"
        with tempfile.TemporaryDirectory(prefix="opl-flat-gpu-node-") as flat_dir:
            flat_p = Path(flat_dir)
            shutil.copy2(src_py, flat_p / "polyglot_seedvc.py")

            probe_code = (
                "import json, pathlib, unittest.mock as mock\n"
                "import polyglot_seedvc as psv\n"
                "assert psv.is_polyglot_seedvc_lang('sjn') is True\n"
                "entry = psv.get_polyglot_voice_entry('sjn')\n"
                "assert entry['edge_female'] == 'cy-GB-NiaNeural'\n"
                "assert entry['edge_male'] == 'cy-GB-AledNeural'\n"
                "assert entry['mms_repo'] == 'facebook/mms-tts-cym'\n"
                "seen = {}\n"
                "def fake_edge(txt, voice, out_wav, **kw):\n"
                "    seen['txt'] = txt\n"
                "    seen['voice'] = voice\n"
                "    pathlib.Path(out_wav).write_bytes(b'RIFF')\n"
                "with mock.patch.object(psv, '_edge_synthesize_to_wav', side_effect=fake_edge):\n"
                "    res = psv.synthesize_native_source_wav('galvorn dadh lhûg daur', 'sjn', gender='male', out_wav=pathlib.Path('o.wav'))\n"
                "assert seen['voice'] == 'cy-GB-AledNeural'\n"
                "assert seen['txt'] == 'galforn dadd llŵg dawr'\n"
                "assert res['conlang_proxy_applied'] is True\n"
                "print(json.dumps({'ok': True, 'entry': entry, 'spoken': seen['txt']}))\n"
            )
            env = {
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(flat_p),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            cp = subprocess.run(
                [os.path.abspath(sys.executable), "-S", "-c", f"import site; {probe_code}"],
                cwd=str(flat_p),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=20.0,
                check=False,
            )
            self.assertEqual(cp.returncode, 0, f"Isolated flat import failed:\nSTDOUT={cp.stdout}\nSTDERR={cp.stderr}")
            payload = json.loads(cp.stdout.strip().splitlines()[-1])
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["spoken"], "galforn dadd llŵg dawr")

    def test_sjn_rules_parity_and_nonzero_rate_pct_passthrough(self) -> None:
        from runtime.voice_studio.conlang import BUILTIN_CONLANG_PROXIES

        reg_path = REPO_ROOT / "runtime" / "workbench" / "data" / "conlang_proxies.json"
        json_rules = json.loads(reg_path.read_text(encoding="utf-8"))["proxies"]["sjn"]["rules"]
        json_sig = [(r["id"], r["pattern"], r["replacement"]) for r in json_rules]
        builtin_sig = [(r["id"], r["pattern"], r["replacement"]) for r in BUILTIN_CONLANG_PROXIES["sjn"]["rules"]]
        fallback_sig = [(r["id"], r["pattern"], r["replacement"]) for r in psv._FALLBACK_CONLANG_PROXIES["sjn"]["rules"]]
        self.assertEqual(json_sig, builtin_sig)
        self.assertEqual(json_sig, fallback_sig)
        ids = [r[0] for r in json_sig]
        self.assertLess(ids.index("05_diphthong_au_to_aw"), ids.index("06_close_back_u_to_w"))

        with tempfile.TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "slow.wav"
            seen_edge_kw: dict = {}

            def _fake_edge_kw(spoken_txt: str, voice: str, dst: Path, **kwargs) -> None:
                seen_edge_kw.update(kwargs)
                dst.write_bytes(b"RIFF")

            custom_entry = {**psv.get_polyglot_voice_entry("sjn"), "rate_pct": -10}
            with mock.patch.object(psv, "get_polyglot_voice_entry", return_value=custom_entry), mock.patch.object(
                psv, "_edge_synthesize_to_wav", side_effect=_fake_edge_kw
            ):
                psv.synthesize_native_source_wav("daur", "sjn", gender="female", out_wav=out_wav)
            self.assertEqual(seen_edge_kw.get("rate_pct"), -10)

            comm_kwargs: dict = {}

            class _FakeComm:
                def __init__(self, **kw) -> None:
                    comm_kwargs.update(kw)

                async def save(self, path_str: str) -> None:
                    Path(path_str).write_bytes(b"X" * 256)

            fake_edge_mod = mock.MagicMock(Communicate=_FakeComm)
            with mock.patch.dict(sys.modules, {"edge_tts": fake_edge_mod}), mock.patch.object(
                psv, "_decode_mp3_to_wav", side_effect=lambda _src, dst, **_kw: Path(dst).write_bytes(b"RIFF")
            ):
                psv._edge_synthesize_to_wav("dawr", "cy-GB-NiaNeural", out_wav, rate_pct=-10)
            self.assertEqual(comm_kwargs.get("rate"), "-10%")


if __name__ == "__main__":
    unittest.main()
