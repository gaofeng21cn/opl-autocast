#!/usr/bin/env python3
"""3-Layer Proper-Noun, Numeral-Quantifier Compound, Guillemet & 20-Char Line-Length Zero-Split Guard for OPL AutoCast."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ModuleNotFoundError:
    yaml = None  # type: ignore

HANGING_OPEN_AT_EOL = re.compile(r"[《“（(\[][ \t]*\n")
HANGING_CLOSE_AT_SOL = re.compile(r"\n[ \t]*[》”）,。！？、：；,.!?;:\])]")

# Automatically protect Chinese numeral + quantifier compounds (e.g. 一万两千只, 两千五百年, 三百八十公里, 近两百个)
NUMERAL_QUANTIFIER_RE = re.compile(
    r"[上下近数几整约超多半]?[零一二三四五六七八九十百千万亿两半点]+(?:多|余|来|几)?"
    r"(?:个|只|件|条|座|块|粒|滴|克|斤|两|吨|米|尺|寸|里|公里|海里|年|万年|千年|百年|天|日|夜|月|岁|代|世|纪|世纪|"
    r"倍|成|次|场|回|番|种|类|层|重|道|把|口|杯|碗|盘|罐|桶|船|艘|辆|匹|头|枚|张|片|卷|册|部|篇|首|句|字|人|名|位|户|家|国|城|邦|州|省)"
)


def display_char_units(line: str) -> float:
    total = 0.0
    for ch in line.strip():
        if ord(ch) < 128:
            total += 0.55
        else:
            total += 1.0
    return round(total, 2)


def parse_srt_blocks(srt_text: str) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for raw in re.split(r"\n\s*\n", srt_text.strip()):
        lines = [ln.rstrip("\r") for ln in raw.splitlines() if ln.strip()]
        if len(lines) >= 2 and "-->" in lines[1]:
            blocks.append({"index": lines[0], "timing": lines[1], "text": "\n".join(lines[2:])})
        elif len(lines) >= 1 and "-->" in lines[0]:
            blocks.append({"index": str(len(blocks) + 1), "timing": lines[0], "text": "\n".join(lines[1:])})
    return blocks


def audit_srt_zero_split(
    srt_text: str,
    protected_terms: list[str],
    max_line_units: float = 21.5,
) -> dict[str, Any]:
    blocks = parse_srt_blocks(srt_text)
    full_flat = "".join(b["text"].replace("\n", "") for b in blocks)
    auto_quantifier_terms = sorted(set(m.group(0) for m in NUMERAL_QUANTIFIER_RE.finditer(full_flat) if len(m.group(0)) >= 2))
    effective_terms = list(dict.fromkeys([*protected_terms, *auto_quantifier_terms]))

    split_violations: list[dict[str, Any]] = []
    hanging_violations: list[dict[str, Any]] = []
    line_length_violations: list[dict[str, Any]] = []

    for b in blocks:
        txt = b["text"]
        if HANGING_OPEN_AT_EOL.search(txt) or HANGING_CLOSE_AT_SOL.search(txt):
            hanging_violations.append({"cue": b["index"], "text": txt})
        for line in txt.splitlines():
            units = display_char_units(line)
            if units > max_line_units:
                line_length_violations.append({
                    "cue": b["index"],
                    "line": line,
                    "units": units,
                    "max_line_units": max_line_units,
                })
        if "\n" in txt:
            flat_cue = txt.replace("\n", "")
            for term in effective_terms:
                if term and term in flat_cue and term not in txt:
                    split_violations.append({"kind": "intra_cue_line_wrap_split", "cue": b["index"], "term": term, "text": txt})

    cue_flats = [b["text"].replace("\n", "") for b in blocks]
    for idx in range(len(cue_flats) - 1):
        joined = cue_flats[idx] + cue_flats[idx + 1]
        for term in effective_terms:
            if term and term in joined and term not in cue_flats[idx] and term not in cue_flats[idx + 1]:
                split_violations.append({
                    "kind": "cross_cue_boundary_split",
                    "cues": [blocks[idx]["index"], blocks[idx + 1]["index"]],
                    "term": term,
                })

    ok = not split_violations and not hanging_violations and not line_length_violations
    return {
        "ok": ok,
        "cue_count": len(blocks),
        "protected_terms_checked": len(effective_terms),
        "auto_numeral_quantifiers_checked": len(auto_quantifier_terms),
        "present_protected_terms": sum(1 for t in effective_terms if t and t in full_flat),
        "split_violations": split_violations,
        "hanging_punctuation_violations": hanging_violations,
        "line_length_violations": line_length_violations,
    }


def load_terms(terms_file: Path | None) -> list[str]:
    if not terms_file or not terms_file.is_file():
        return []
    if terms_file.suffix.lower() in {".yaml", ".yml"}:
        raw_txt = terms_file.read_text(encoding="utf-8")
        if yaml is not None:
            data = yaml.safe_load(raw_txt) or {}
        else:
            return [ln.strip()[2:].strip().strip('"').strip("'") for ln in raw_txt.splitlines() if ln.strip().startswith("- ")]
        if isinstance(data, list):
            return [str(x) for x in data if x]
        return [str(x) for x in (data.get("protected_terms") or data.get("terms") or []) if x]
    data = json.loads(terms_file.read_text(encoding="utf-8"))
    return [str(x) for x in (data if isinstance(data, list) else data.get("terms", [])) if x]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--srt", type=Path, required=True)
    ap.add_argument("--terms", type=Path, default=None)
    ap.add_argument("--term", action="append", default=[])
    ap.add_argument("--max-line-units", type=float, default=21.5)
    args = ap.parse_args()

    terms = list(dict.fromkeys([*load_terms(args.terms), *args.term]))
    report = audit_srt_zero_split(args.srt.read_text(encoding="utf-8"), terms, max_line_units=args.max_line_units)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
