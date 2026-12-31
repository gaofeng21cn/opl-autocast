#!/usr/bin/env python3
"""Contract, stage-manifest, link, and zero-private-leak verification for opl-autocast."""
from __future__ import annotations

import json
import re
from pathlib import Path
try:
    import yaml  # type: ignore
except ModuleNotFoundError:
    yaml = None  # type: ignore

def _parse_frontmatter(raw: str) -> dict:
    if yaml is not None:
        return yaml.safe_load(raw) or {}
    out = {}
    for ln in raw.splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out

R = Path(__file__).resolve().parents[1]

FORBIDDEN_PATTERNS = [
    re.compile(r"192\.168\.\d+\.\d+"),
    re.compile(r"100\.\d+\.\d+\.\d+"),
    re.compile(r"/Users/[A-Za-z0-9_-]+"),
    re.compile(r"/Volumes/[A-Za-z0-9_-]+"),
    re.compile(r"traveling[_-]anthropologist", re.IGNORECASE),
    re.compile(r"旅行中的人类学家"),
    re.compile(r"shuting", re.IGNORECASE),
]

for p in (R / "contracts").glob("*.json"):
    json.loads(p.read_text(encoding="utf-8"))

manifest = json.loads((R / "agent/stages/manifest.json").read_text(encoding="utf-8"))
assert manifest["surface_kind"] == "opl_standard_agent_declarative_stage_manifest"
for stage in manifest["stages"]:
    for ref in [stage["policy_ref"], stage["prompt_ref"], *stage["knowledge_refs"], *stage["quality_gate_refs"], *stage.get("skill_refs", []), *stage.get("tool_refs", [])]:
        assert (R / ref).is_file(), f"Missing stage ref: {ref}"

for p in [R / "agent/primary_skill/SKILL.md", *sorted((R / "agent/professional_skills").glob("*/SKILL.md"))]:
    body = p.read_text(encoding="utf-8")
    header = _parse_frontmatter(body.split("---", 2)[1])
    assert header.get("name") and header.get("description"), p
    for target in re.findall(r"\]\(([^)]+)\)", body):
        if "://" not in target and not target.startswith("#"):
            assert (p.parent / target.split("#")[0]).resolve().exists(), (p, target)

package = json.loads((R / "opl-package.json").read_text(encoding="utf-8"))
assert package["schema_version"] == "opl.package.v2"
assert package["identity"]["id"] == "opl-autocast"
provides = package["provides"]
assert (R / provides["agent"]["stages_ref"]).is_file()
assert (R / provides["skills"][0]["path"] / "SKILL.md").is_file()
assert (R / provides["contribution_handler"]["argv"][1]).is_file()
assert (R / provides["mcp_servers"][0]["command"]).is_file()
assert (R / provides["mcp_servers"][0]["args"][0]).is_file()

for p in sorted(R.rglob("*")):
    if any(part in p.parts for part in [".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "target"]) or p.is_dir():
        continue
    if p.suffix.lower() in {".webp", ".png", ".jpg", ".wav", ".flac", ".mp4", ".pyc"}:
        continue
    if p.resolve() == Path(__file__).resolve():
        continue
    txt = p.read_text(encoding="utf-8", errors="ignore")
    for rx in FORBIDDEN_PATTERNS:
        m = rx.search(txt)
        assert not m, f"Forbidden private/persona string {m.group(0)!r} in {p.relative_to(R)}"
    if p.suffix.lower() == ".md":
        for target in re.findall(r"\]\(([^)]+)\)", txt):
            if "://" in target or target.startswith("#") or target.startswith("mailto:"):
                continue
            rel_t = target.split("#", 1)[0].strip()
            if rel_t:
                assert (p.parent / rel_t).resolve().exists(), f"Broken markdown link {target!r} in {p.relative_to(R)}"

print(json.dumps({"status": "passed", "version": package["identity"]["version"], "stages": len(manifest["stages"]), "professional_skills": len(list((R / "agent/professional_skills").glob("*/SKILL.md")))}, ensure_ascii=False))
