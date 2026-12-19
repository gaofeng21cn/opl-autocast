#!/usr/bin/env python3
"""OPL AutoCast CLI — standalone flexible-duration 2.5D papercut animation workbench & bundle packager."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

AGENT_ROOT = Path(__file__).resolve().parents[2]
WORKBENCH_ROOT = AGENT_ROOT / "runtime/workbench"
TEMPLATE_ROOT = WORKBENCH_ROOT / "templates/animation/paper_theatre"


def load_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def resolve_companion_assets_root() -> Path | None:
    env_p = os.environ.get("OPL_AUTOCAST_ASSETS_ROOT", "").strip()
    if env_p and (Path(env_p).expanduser() / "catalog.json").is_file():
        return Path(env_p).expanduser().resolve()
    sib = AGENT_ROOT.parent / "opl-autocast-assets"
    if (sib / "catalog.json").is_file():
        return sib.resolve()
    return None


def resolve_shared_playwright_root(studio_root: Path | None = None) -> str | None:
    for key in ("OPL_AUTOCAST_PLAYWRIGHT_ROOT", "MED_AUTOCAST_PLAYWRIGHT_ROOT"):
        env_override = os.environ.get(key, "").strip()
        if env_override and Path(env_override).is_dir():
            return str(Path(env_override).resolve())
    candidates: list[Path] = [WORKBENCH_ROOT]
    if studio_root:
        candidates.append(studio_root.resolve())
        for sib in sorted(studio_root.resolve().parent.iterdir()) if studio_root.resolve().parent.is_dir() else []:
            if sib.is_dir():
                candidates.append(sib)
    for cand in candidates:
        if (cand / "node_modules/playwright").is_dir() or (cand / ".cache/ms-playwright").is_dir():
            return str(cand)
    if (WORKBENCH_ROOT / "scripts/render_javascript_animation.py").is_file():
        return str(WORKBENCH_ROOT)
    return None


def default_vault_root() -> Path:
    env_root = os.environ.get("OPL_CONTENT_VAULT_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser()
    return Path("deliveries/vault")


def cmd_doctor(_args: argparse.Namespace) -> int:
    styles = load_json(AGENT_ROOT / "contracts/animation_style_registry.json")
    durations = load_json(AGENT_ROOT / "contracts/duration_profiles.json")
    domains = load_json(AGENT_ROOT / "contracts/domain_packs.json")
    assets_root = resolve_companion_assets_root()
    assets_cnt = len(load_json(assets_root / "catalog.json").get("assets") or []) if assets_root else 0
    pw_root = resolve_shared_playwright_root()
    print(
        json.dumps(
            {
                "ok": True,
                "agent_id": "opl-autocast",
                "version": load_json(AGENT_ROOT / "opl-package.json")["identity"]["version"],
                "default_style": styles.get("default_style_id"),
                "unconstrained_custom_duration": durations.get("unconstrained_custom_duration"),
                "duration_profiles": list((durations.get("profiles") or {}).keys()),
                "domain_packs": list((domains.get("domains") or {}).keys()),
                "standalone_workbench_ready": (TEMPLATE_ROOT / "src/kit/papercutStage.ts").is_file(),
                "linked_asset_pack_count": assets_cnt,
                "shared_playwright_root": pw_root,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_scaffold_episode(args: argparse.Namespace) -> int:
    dst = args.output_dir.resolve()
    if dst.exists() and any(dst.iterdir()) and not args.force:
        raise FileExistsError(f"Destination directory is not empty (pass --force to overwrite): {dst}")
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(TEMPLATE_ROOT.iterdir()):
        if item.name in {"node_modules", "dist", "__pycache__", ".git"}:
            continue
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules"))
        else:
            shutil.copy2(item, target)
    proj_meta = {
        "schema": "opl_autocast_episode_project/v1",
        "series_id": args.series_id,
        "episode_id": args.episode_id,
        "title": args.title,
        "style_id": "papercut_theatre",
        "duration_profile": args.duration_profile,
        "assets": "asset_manifest.json",
        "score": "score.json",
    }
    atomic_write_json(dst / "project.json", proj_meta)
    staged_assets = []
    if args.asset_id:
        assets_root = resolve_companion_assets_root()
        if not assets_root:
            raise FileNotFoundError("opl-autocast-assets not found; set OPL_AUTOCAST_ASSETS_ROOT")
        cp = subprocess.run(
            [
                sys.executable,
                str(assets_root / "tools/query_assets.py"),
                "--stage-to-project",
                str(dst),
                *[x for aid in args.asset_id for x in ("--asset-id", aid)],
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        staged_assets = json.loads(cp.stdout).get("staged", [])
    print(json.dumps({"ok": True, "project_dir": str(dst), "duration_profile": args.duration_profile, "staged_assets": staged_assets}, ensure_ascii=False, indent=2))
    return 0


def cmd_audit_episode(args: argparse.Namespace) -> int:
    proj = args.project.resolve()
    score = load_json(proj / "score.json")
    dur = float(score.get("duration") or 0.0)
    shots = score.get("shots") or []
    cues = score.get("cues") or []
    profiles = load_json(AGENT_ROOT / "contracts/duration_profiles.json").get("profiles") or {}
    prof = profiles.get(args.duration_profile) or {}
    lo_s, hi_s = (prof.get("target_seconds") or [30, 900])[:2]

    spans = [round(float(s["end"]) - float(s["start"]), 2) for s in shots]
    overlong_shots = [s["id"] for s, sp in zip(shots, spans) if sp >= 13.0]
    ok = len(shots) >= 4 and len(cues) >= len(shots) and not overlong_shots and dur >= lo_s
    report = {
        "ok": ok,
        "project": str(proj),
        "duration_profile": args.duration_profile,
        "duration_seconds": round(dur, 2),
        "exceeds_legacy_60s_cap": dur > 65.0,
        "target_range_seconds": [lo_s, hi_s],
        "shot_count": len(shots),
        "shot_spans": spans,
        "max_shot_span": max(spans) if spans else 0.0,
        "overlong_shots_ge_13s": overlong_shots,
        "cue_count": len(cues),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_audit_narration(args: argparse.Namespace) -> int:
    guard = WORKBENCH_ROOT / "scripts/narration_text_guard.py"
    cmd = [sys.executable, str(guard), "--narration", str(args.narration.resolve())]
    if args.normalize:
        cmd.append("--normalize")
    if args.language:
        cmd.extend(["--language", args.language])
    if args.strict_warnings:
        cmd.append("--strict-warnings")
    cp = subprocess.run(cmd, text=True)
    return cp.returncode


def cmd_polish_narration(args: argparse.Namespace) -> int:
    polisher = WORKBENCH_ROOT / "scripts/chinese_prosody_lexicon.py"
    cmd = [sys.executable, str(polisher), "--narration", str(args.narration.resolve())]
    if args.terms:
        cmd.extend(["--terms", str(args.terms.resolve())])
    for t in args.term:
        cmd.extend(["--term", t])
    if args.in_place:
        cmd.append("--in-place")
    if args.output:
        cmd.extend(["--output", str(args.output.resolve())])
    if args.no_auto_polyphones:
        cmd.append("--no-auto-polyphones")
    cp = subprocess.run(cmd, text=True)
    return cp.returncode


def cmd_audit_zero_split(args: argparse.Namespace) -> int:
    guard = WORKBENCH_ROOT / "scripts/zero_split_guard.py"
    cmd = [sys.executable, str(guard), "--srt", str(args.srt.resolve()), "--max-line-units", str(args.max_line_units)]
    if args.terms:
        cmd.extend(["--terms", str(args.terms.resolve())])
    for t in args.term:
        cmd.extend(["--term", t])
    cp = subprocess.run(cmd, text=True)
    return cp.returncode


def cmd_audit_compliance(args: argparse.Namespace) -> int:
    guard = WORKBENCH_ROOT / "scripts/narration_text_guard.py"
    cmd = [sys.executable, str(guard), "--audit-compliance"]
    if args.publish_dir:
        cmd.extend(["--publish-dir", str(args.publish_dir.resolve())])
    if args.project:
        cmd.extend(["--project-dir", str(args.project.resolve())])
    cp = subprocess.run(cmd, text=True)
    return cp.returncode


def cmd_mix_looped_bgm(args: argparse.Namespace) -> int:
    mixer = WORKBENCH_ROOT / "scripts/mix_looped_bgm.py"
    bgm_p = args.bgm.resolve() if args.bgm else None
    if bgm_p is None:
        assets_root = resolve_companion_assets_root()
        if not assets_root:
            raise FileNotFoundError("Provide --bgm or install opl-autocast-assets")
        bgm_p = assets_root / "assets/audio/bgm/classical_myth_papercut_v1.wav"
    cp = subprocess.run(
        [
            sys.executable,
            str(mixer),
            "--voice",
            str(args.voice.resolve()),
            "--bgm",
            str(bgm_p),
            "--output",
            str(args.output.resolve()),
            "--target-lufs",
            str(args.target_lufs),
        ],
        text=True,
    )
    return cp.returncode


def cmd_emit_vault_bundle(args: argparse.Namespace) -> int:
    src_dir = args.publish_dir.resolve()
    proj_dir = args.project.resolve() if args.project else None
    compliance_summary: dict[str, Any] | None = None
    if not getattr(args, "skip_compliance_gate", False):
        sys.path.insert(0, str(WORKBENCH_ROOT / "scripts"))
        import narration_text_guard as _ntg

        comp_rep = _ntg.audit_delivery_compliance(publish_dir=src_dir, project_dir=proj_dir)
        for extra_field, extra_val in (("item.title", args.title), ("xiaohongshu.title", args.xhs_title)):
            if extra_val:
                comp_rep["violations"].extend(
                    _ntg.audit_platform_compliance_text(extra_val, surface=extra_field)
                )
        comp_rep["violation_count"] = len(comp_rep["violations"])
        comp_rep["ok"] = comp_rep["violation_count"] == 0
        if not comp_rep["ok"]:
            raise ValueError(
                "Platform moderation & video-OCR compliance gate blocked emit-vault-bundle "
                f"({comp_rep['violation_count']} violations): "
                + json.dumps(comp_rep["violations"][:5], ensure_ascii=False)
            )
        compliance_summary = {
            "status": "passed",
            "surfaces_checked": len(comp_rep["surfaces_checked"]),
        }

    vault_root = args.vault_root.resolve()
    vault_rel = f"accounts/{args.account}/{args.channel}/{args.series_display_name}/{args.item_folder}"
    dst_dir = vault_root / vault_rel
    dst_dir.mkdir(parents=True, exist_ok=True)

    required = ["video.mp4", "封面.jpg", "subtitles.srt", "小红书文案.txt", "微信视频号文案.txt", "发布交付包.md"]
    files_meta: dict[str, dict[str, Any]] = {}
    for fn in required:
        sp = src_dir / fn
        if not sp.is_file():
            raise FileNotFoundError(f"Missing required delivery artifact: {sp}")
        dp = dst_dir / fn
        if sp.resolve() != dp.resolve():
            shutil.copy2(sp, dp)
        digest = sha256_file(dp)
        if sp.resolve() != dp.resolve() and digest != sha256_file(sp):
            raise RuntimeError(f"Vault copy SHA-256 readback mismatch for {fn}")
        files_meta[fn] = {
            "size_bytes": dp.stat().st_size,
            "sha256": digest,
        }

    xhs_txt = (dst_dir / "小红书文案.txt").read_text(encoding="utf-8").strip().splitlines()
    xhs_title = args.xhs_title.strip() or (xhs_txt[0].strip() if xhs_txt else args.title)
    xhs_body = "\n".join(xhs_txt[1:]).strip() if len(xhs_txt) > 1 else "\n".join(xhs_txt)
    if len(xhs_title) > 20:
        raise ValueError(f"Xiaohongshu title exceeds 20 chars ({len(xhs_title)}): {xhs_title}")

    dur_sec = float(args.duration_seconds)
    shot_cnt = int(args.shot_count) if args.shot_count > 0 else None
    if args.project and (args.project / "score.json").is_file():
        sc = load_json(args.project / "score.json")
        if dur_sec <= 0 and sc.get("duration"):
            dur_sec = float(sc["duration"])
        if shot_cnt is None and isinstance(sc.get("shots"), list):
            shot_cnt = len(sc["shots"])

    bundle_payload: dict[str, Any] = {
        "schema": "opl.content_bundle.v1",
        "bundle_id": f"{args.account}:{args.series_id}:{args.item_id}",
        "created_at": dt.datetime.now().astimezone().isoformat(),
        "account_id": args.account,
        "channel_id": args.channel,
        "media_kind": "video",
        "primary_media": "video.mp4",
        "cover_media": "封面.jpg",
        "vault_rel_dir": vault_rel,
        "duration_seconds": round(dur_sec, 2),
        **({"shot_count": shot_cnt} if shot_cnt is not None else {}),
        **({"qa_score_50": round(float(args.qa_score_50), 2)} if args.qa_score_50 > 0 else {}),
        "engine": {
            "id": "opl-autocast",
            "style_id": args.style_id,
            "tier": args.tier,
            "duration_profile": args.duration_profile,
        },
        "series": {
            "id": args.series_id,
            "display_name": args.series_display_name,
            "topic_id": args.topic_id,
        },
        "item": {
            "id": args.item_id,
            "number": int(args.number),
            "folder": args.item_folder,
            "title": args.title,
        },
        "platforms": {
            "xiaohongshu": {
                "title": xhs_title,
                "title_len": len(xhs_title),
                "body_len": len(xhs_body),
                **({"compliance": compliance_summary} if compliance_summary else {}),
            }
        },
        "files": files_meta,
    }
    atomic_write_json(dst_dir / "bundle.json", bundle_payload)
    print(json.dumps({"ok": True, "vault_dir": str(dst_dir), "bundle": bundle_payload}, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor")
    p_doc.set_defaults(func=cmd_doctor)

    p_sc = sub.add_parser("scaffold-episode")
    p_sc.add_argument("--output-dir", type=Path, required=True)
    p_sc.add_argument("--series-id", default="demo_series_s01")
    p_sc.add_argument("--episode-id", default="01_demo_episode")
    p_sc.add_argument("--title", default="Demo 2.5D Papercut Episode")
    p_sc.add_argument("--duration-profile", default="narrative_chapter")
    p_sc.add_argument("--asset-id", action="append", default=[])
    p_sc.add_argument("--force", action="store_true")
    p_sc.set_defaults(func=cmd_scaffold_episode)

    p_aud = sub.add_parser("audit-episode")
    p_aud.add_argument("--project", type=Path, required=True)
    p_aud.add_argument("--duration-profile", default="narrative_chapter")
    p_aud.set_defaults(func=cmd_audit_episode)

    p_nar = sub.add_parser("audit-narration")
    p_nar.add_argument("--narration", type=Path, required=True)
    p_nar.add_argument("--normalize", action="store_true")
    p_nar.add_argument("--language", default="")
    p_nar.add_argument("--strict-warnings", action="store_true")
    p_nar.set_defaults(func=cmd_audit_narration)

    p_pol = sub.add_parser("polish-narration")
    p_pol.add_argument("--narration", type=Path, required=True)
    p_pol.add_argument("--terms", type=Path, default=None)
    p_pol.add_argument("--term", action="append", default=[])
    p_pol.add_argument("--in-place", action="store_true")
    p_pol.add_argument("--output", type=Path, default=None)
    p_pol.add_argument("--no-auto-polyphones", action="store_true")
    p_pol.set_defaults(func=cmd_polish_narration)

    p_zs = sub.add_parser("audit-zero-split")
    p_zs.add_argument("--srt", type=Path, required=True)
    p_zs.add_argument("--terms", type=Path, default=None)
    p_zs.add_argument("--term", action="append", default=[])
    p_zs.add_argument("--max-line-units", type=float, default=21.5)
    p_zs.set_defaults(func=cmd_audit_zero_split)

    p_cmp = sub.add_parser("audit-compliance")
    p_cmp.add_argument("--publish-dir", type=Path, default=None)
    p_cmp.add_argument("--project", type=Path, default=None)
    p_cmp.set_defaults(func=cmd_audit_compliance)

    p_mix = sub.add_parser("mix-looped-bgm")
    p_mix.add_argument("--voice", type=Path, required=True)
    p_mix.add_argument("--bgm", type=Path, default=None)
    p_mix.add_argument("--output", type=Path, required=True)
    p_mix.add_argument("--target-lufs", type=float, default=-16.0)
    p_mix.set_defaults(func=cmd_mix_looped_bgm)

    p_em = sub.add_parser("emit-vault-bundle")
    p_em.add_argument("--publish-dir", type=Path, required=True)
    p_em.add_argument("--project", type=Path, default=None)
    p_em.add_argument("--vault-root", type=Path, default=default_vault_root())
    p_em.add_argument("--account", required=True)
    p_em.add_argument("--channel", default="general-science-video")
    p_em.add_argument("--series-id", required=True)
    p_em.add_argument("--series-display-name", required=True)
    p_em.add_argument("--topic-id", required=True)
    p_em.add_argument("--item-id", required=True)
    p_em.add_argument("--number", type=int, required=True)
    p_em.add_argument("--item-folder", required=True)
    p_em.add_argument("--title", required=True)
    p_em.add_argument("--xhs-title", default="")
    p_em.add_argument("--duration-seconds", type=float, default=0.0)
    p_em.add_argument("--shot-count", type=int, default=0)
    p_em.add_argument("--qa-score-50", type=float, default=0.0)
    p_em.add_argument("--duration-profile", default="narrative_chapter")
    p_em.add_argument("--style-id", default="papercut_theatre")
    p_em.add_argument("--tier", default="papercut_longform")
    p_em.add_argument("--skip-compliance-gate", action="store_true", help="Bypass platform moderation & OCR compliance gate")
    p_em.set_defaults(func=cmd_emit_vault_bundle)

    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
