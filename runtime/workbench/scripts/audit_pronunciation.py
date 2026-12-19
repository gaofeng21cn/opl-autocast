#!/usr/bin/env python3
"""Create a non-blocking Chinese pronunciation review index for a series."""

from __future__ import annotations

import argparse
import json
import re
from _opl_file_hash import sha256_file
import yaml
from pathlib import Path
from chinese_prosody_lexicon import CONTEXT_HOMOGRAPH_NOTES, POLYPHONE_LEXICON
from narration_text_guard import validate_narration_beats

RISK_PATTERNS: dict[str, str] = {
    **{phrase: note for phrase, (note, _tchar) in CONTEXT_HOMOGRAPH_NOTES.items()},
    **{phrase: py for phrase, (py, _tchar, _auto, _note) in POLYPHONE_LEXICON.items()},
}


def load(path: Path):
    return json.loads(path.read_text())


def annotation_spans(value):
    spans = []
    cursor = 0
    last = 0
    for match in re.finditer(r"<([^<>|]+)\|([^<>|]+)>", value):
        cursor += len(value[last:match.start()])
        spans.append({"start": cursor, "end": cursor + len(match[1]), "text": match[1], "pronunciation": match[2]})
        cursor += len(match[1]); last = match.end()
    return spans


TARGET_CHAR: dict[str, str] = {
    **{phrase: tchar for phrase, (_note, tchar) in CONTEXT_HOMOGRAPH_NOTES.items()},
    **{phrase: tchar for phrase, (_py, tchar, _auto, _note) in POLYPHONE_LEXICON.items()},
}


def _annotation_conflicts_expected(phrase: str, expected: str, matched_annots: list[dict]) -> str | None:
    """Detect when an explicit <word|PINYIN> uses an unambiguously wrong tone for TARGET_CHAR."""
    exp_tokens = re.findall(r"[A-Z]+[1-5]", expected.upper())
    tchar = TARGET_CHAR.get(phrase)
    if not tchar or not exp_tokens or not matched_annots:
        return None
    if phrase in CONTEXT_HOMOGRAPH_NOTES:
        return None
    expected_char_py = exp_tokens[phrase.index(tchar)] if phrase.index(tchar) < len(exp_tokens) else exp_tokens[-1]
    for ann in matched_annots:
        word = ann["text"]
        tokens = ann["pronunciation"].upper().split()
        if tchar not in word or not tokens:
            continue
        idx = word.index(tchar)
        actual_py = tokens[idx] if idx < len(tokens) else tokens[-1]
        if actual_py != expected_char_py:
            return f"{phrase} 标注为 <{word}|{ann['pronunciation']}>，与预期 {expected} 冲突（实际读音为 {actual_py}）"
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", type=Path, required=True)
    selection = ap.add_mutually_exclusive_group(required=True)
    selection.add_argument("--series", help="从workbench.yaml读取精确当前项目；推荐入口")
    selection.add_argument("--episodes", type=Path, help="兼容明确选集JSON；不猜最大版本")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    root = args.workspace.resolve()
    if args.series:
        config = yaml.safe_load((root / "workbench.yaml").read_text())
        episodes = [{"id": eid, "project": row["project"]} for eid, row in
                    config["series"][args.series]["episodes"].items()]
    else:
        episodes = load(root / args.episodes)
    diagnostics = []
    rows = []
    text_guard_errors = []
    text_guard_warnings = []
    for episode in episodes:
        project = (root / episode["project"]).resolve()
        config_path = project / "project.json"
        config = load(config_path) if config_path.is_file() else {}
        narration_path = project / config.get("narration", "preproduction/narration.json")
        if not narration_path.is_file():
            diagnostics.append({"episode": episode["id"], "code": "narration_missing", "project": str(project)})
            continue
        narration = load(narration_path)
        guard = validate_narration_beats(narration.get("beats", []), normalize=False)
        for err in guard.get("errors", []):
            text_guard_errors.append({"episode": episode["id"], **err})
        for warn in guard.get("warnings", []):
            text_guard_warnings.append({"episode": episode["id"], **warn})
        receipt = project / "audio/narration_beats.json"
        receipt_data = load(receipt) if receipt.is_file() else {}
        by_id = {b["id"]: b for b in receipt_data.get("beats", [])}
        for beat in narration.get("beats", []):
            for phrase, expected in RISK_PATTERNS.items():
                start = 0
                while True:
                    index = beat["text"].find(phrase, start)
                    if index < 0:
                        break
                    ann_spans = annotation_spans(beat.get("tts_text", beat["text"]))
                    matched_ann = [
                        a for a in ann_spans
                        if a["start"] <= index + phrase.index(TARGET_CHAR[phrase]) < a["end"]
                    ]
                    conflict = _annotation_conflicts_expected(phrase, expected, matched_ann)
                    if conflict:
                        diagnostics.append({
                            "episode": episode["id"],
                            "beat": beat["id"],
                            "code": "conflicting_pinyin_annotation",
                            "phrase": phrase,
                            "message": conflict,
                        })
                    audio = by_id.get(beat["id"], {})
                    row_status = "conflict" if conflict else "review_target"
                    rows.append(
                        {
                            "episode": episode["id"],
                            "beat": beat["id"],
                            "phrase": phrase,
                            "context": beat["text"],
                            "expected": expected,
                            "tts_control_present": bool(matched_ann) and not conflict,
                            "requested_annotations": matched_ann,
                            "project": str(project),
                            "narration_sha256": sha256_file(narration_path),
                            "source_offset": index,
                            "model_text": audio.get("model_text"),
                            "audio": audio.get("audio"),
                            "audio_pronunciation_review": (
                                "rejected"
                                if conflict
                                else (
                                    "pending"
                                    if not audio
                                    else (load(Path(audio["audio"]).with_suffix(".json")).get("pronunciation_review", "pending")
                                     if audio.get("audio") and Path(audio["audio"]).with_suffix(".json").is_file()
                                     else "pending")
                                )
                            ),
                            "status": row_status,
                            "note": conflict or "AI/ASR 只定位；实际音频仍需正常速度听辨，ASR同字转写不能证明多音字读音",
                        }
                    )
                    start = index + len(phrase)
    annotated_count = sum(1 for r in rows if r["tts_control_present"])
    out = {
        "schema": "medical_pronunciation_audit/v1",
        "status": "review_index_only",
        "episodes": len(episodes),
        "summary": {
            "total_targets": len(rows),
            "annotated_targets": annotated_count,
            "unannotated_targets": len(rows) - annotated_count,
            "annotation_coverage_ratio": round(annotated_count / max(1, len(rows)), 4) if rows else 1.0,
            "text_guard_errors": len(text_guard_errors),
            "text_guard_warnings": len(text_guard_warnings),
        },
        "targets": rows,
        "text_guard_errors": text_guard_errors,
        "text_guard_warnings": text_guard_warnings,
        "diagnostics": diagnostics,
        "confirmed_errors": [r for r in rows if r["audio_pronunciation_review"] in ("failed", "rejected")
                             or isinstance(r["audio_pronunciation_review"], dict) and
                             r["audio_pronunciation_review"].get("status") in ("failed", "rejected")],
        "method": "语境规则 + 断句/文本门禁 + 可选 ASR 定位；不把规则、ASR、响度或 TTS 输入成功当作发音通过",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": out["status"], "targets": len(rows), "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
