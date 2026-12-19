#!/usr/bin/env python3
"""Pre-synthesis Chinese Polyphone & Pronunciation Guard (Medical + General Science / Humanities).

Scans narration scripts before Stage 3 TTS synthesis (VoxCPM2 / IndexTTS / Edge TTS)
to flag high-frequency heteronyms (多音字) with their canonical Putonghua pinyin,
preventing zero-shot TTS mispronunciations.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from chinese_prosody_lexicon import POLYPHONE_LEXICON

# Backwards-compatible unified lexicon mapping phrase -> (expected_pinyin, note)
MEDICAL_POLYPHONE_LEXICON: dict[str, tuple[str, str]] = {
    phrase: (py.lower(), note)
    for phrase, (py, _tchar, _auto, note) in POLYPHONE_LEXICON.items()
}


def scan_narration_polyphones(text: str) -> dict[str, Any]:
    hits: list[dict[str, Any]] = []
    lines = text.splitlines()
    for line_no, line in enumerate(lines, 1):
        for phrase, (pinyin, note) in MEDICAL_POLYPHONE_LEXICON.items():
            if phrase in line:
                hits.append(
                    {
                        "line": line_no,
                        "phrase": phrase,
                        "canonical_pinyin": pinyin,
                        "voxcpm_tag": f"<{phrase}|{POLYPHONE_LEXICON[phrase][0]}>",
                        "auto_annotate_tier1": POLYPHONE_LEXICON[phrase][2],
                        "note": note,
                        "context": line.strip()[:120],
                    }
                )
    return {
        "schema": "med_autocast.polyphone_precheck.v1",
        "ok": True,
        "hit_count": len(hits),
        "unique_phrases": sorted({h["phrase"] for h in hits}),
        "hits": hits,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan narration script for high-risk Chinese polyphones")
    parser.add_argument("--script", required=True, type=Path, help="Path to narration text, JSON, or markdown file")
    args = parser.parse_args(argv)
    rep = scan_narration_polyphones(args.script.read_text(encoding="utf-8"))
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
