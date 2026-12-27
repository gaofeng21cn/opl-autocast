#!/usr/bin/env python3
"""OPL AutoCast CLI — standalone flexible-duration 2.5D papercut animation workbench & bundle packager."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import uuid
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
    import errno
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        try:
            os.replace(tmp, target)
        except OSError as exc:
            if exc.errno != errno.EBUSY:
                raise
            # macOS smbfs raises EBUSY (Errno 16) on rename-over-existing when SMB lease is cached;
            # unlink-then-replace or direct in-place write+fsync cleanly updates the file on NAS.
            try:
                target.unlink(missing_ok=True)
                os.replace(tmp, target)
            except OSError:
                with target.open("wb") as tfh:
                    tfh.write(raw)
                    tfh.flush()
                    os.fsync(tfh.fileno())
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def safe_smb_copy2(src: Path, dst: Path, retries: int = 4) -> None:
    """Copy `src` to `dst` resiliently against macOS smbfs EBUSY (Errno 16) lease contention."""
    import errno
    import time

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    last_exc: OSError | None = None
    for attempt in range(retries):
        try:
            shutil.copy2(src, tmp)
            try:
                os.replace(tmp, dst)
                return
            except OSError as exc:
                if exc.errno != errno.EBUSY:
                    raise
                dst.unlink(missing_ok=True)
                os.replace(tmp, dst)
                return
        except OSError as exc:
            last_exc = exc
            tmp.unlink(missing_ok=True)
            if exc.errno == errno.EBUSY:
                try:
                    with src.open("rb") as sfh, dst.open("wb") as dfh:
                        shutil.copyfileobj(sfh, dfh, length=1024 * 1024)
                        dfh.flush()
                        os.fsync(dfh.fileno())
                    return
                except OSError as stream_exc:
                    last_exc = stream_exc
            if attempt + 1 < retries:
                time.sleep(0.45 * (attempt + 1))
    if tmp.exists():
        tmp.unlink(missing_ok=True)
    if last_exc is not None:
        raise last_exc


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
    engine_ids = sorted(p.parent.name for p in (AGENT_ROOT / "runtime/engines").glob("*/engine.manifest.json"))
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
                "default_style": "papercut_theatre",
                "registered_engines": engine_ids,
                "unconstrained_custom_duration": durations.get("unconstrained_custom_duration"),
                "duration_profiles": list((durations.get("profiles") or {}).keys()),
                "domain_packs": list((domains.get("domains") or {}).keys()),
                "standalone_workbench_ready": (TEMPLATE_ROOT / "src/kit/theatreDirector.ts").is_file(),
                "anti_ppt_gate_ready": (WORKBENCH_ROOT / "scripts/anti_ppt_gate.py").is_file(),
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

    sys.path.insert(0, str(WORKBENCH_ROOT / "scripts"))
    import anti_ppt_gate as _apg
    import chinese_prosody_lexicon as _cpl

    anti_ppt_rep = _apg.audit_project_anti_ppt(proj)
    verbatim_violations: list[dict[str, Any]] = []
    nar_cand = next((proj / r for r in ("preproduction/narration.json", "narration.json") if (proj / r).is_file()), None)
    if nar_cand is not None:
        srt_p = next((proj / r for r in ("subtitles.srt", "audio/subtitles.srt") if (proj / r).is_file()), None)
        srt_txt = srt_p.read_text(encoding="utf-8", errors="ignore") if srt_p else None
        verbatim_violations = _cpl.audit_timed_cues_and_srt_verbatim(
            load_json(nar_cand), cues=cues, srt_text=srt_txt
        )

    spans = [round(float(s["end"]) - float(s["start"]), 2) for s in shots]
    overlong_shots = [s["id"] for s, sp in zip(shots, spans) if sp >= 13.0]
    ok = (
        len(shots) >= 4
        and len(cues) >= len(shots)
        and not overlong_shots
        and dur >= lo_s
        and not verbatim_violations
        and (anti_ppt_rep["ok"] or getattr(args, "allow_legacy_ppt", False))
    )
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
        "verbatim_subtitles_ok": len(verbatim_violations) == 0,
        "verbatim_violations": verbatim_violations,
        "anti_ppt": anti_ppt_rep,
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
    if getattr(args, "preserve_spoken_text", False):
        cmd.append("--preserve-spoken-text")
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
    if proj_dir is None:
        raise ValueError("emit-vault-bundle requires --project so Anti-PPT & 50-point visual QA receipts can be verified.")

    sys.path.insert(0, str(WORKBENCH_ROOT / "scripts"))
    import anti_ppt_gate as _apg
    import narration_text_guard as _ntg

    compliance_summary: dict[str, Any] | None = None
    if not getattr(args, "skip_compliance_gate", False):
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

    # Fail-closed Anti-PPT & Authentic 50-Point Visual/Motion Verification (Abolishes hardcoded 49.8/49.9)
    src_video = src_dir / "video.mp4"
    if not src_video.is_file():
        raise FileNotFoundError(f"Missing required delivery artifact: {src_video}")
    src_video_sha = sha256_file(src_video)
    vr_path = proj_dir / "qa/visual_review_report.json"
    vr_rep: dict[str, Any] | None = None
    if vr_path.is_file():
        cached_vr = load_json(vr_path)
        if (
            cached_vr.get("schema") == "opl_visual_review_report/v2"
            and cached_vr.get("video_sha256") == src_video_sha
        ):
            vr_rep = cached_vr
    if vr_rep is None:
        vr_rep = _apg.evaluate_rendered_video_50pt(
            proj_dir,
            src_video,
            out_report_json=vr_path,
            out_grid_jpg=proj_dir / "qa/qa_8frames.jpg",
        )
    allow_legacy_ppt = bool(getattr(args, "allow_legacy_ppt", False))
    blank_viol = int(((vr_rep.get("measured_telemetry") or {}).get("blank_strip_violations")) or 0)
    if blank_viol > 0 or (not vr_rep.get("ok") and not allow_legacy_ppt):
        raise ValueError(
            f"Anti-PPT & 50-Point Visual/Motion Gate BLOCKED emit-vault-bundle "
            f"(score={vr_rep.get('total_score_50')}/50, blank_strips={blank_viol}): "
            + json.dumps((vr_rep.get("anti_ppt_audit") or {}).get("violations") or vr_rep.get("measured_telemetry"), ensure_ascii=False)
        )
    if vr_rep.get("ok"):
        measured_qa_score_50 = float(vr_rep["total_score_50"])
    else:
        measured_qa_score_50 = round(min(50.0, sum(float(v) for v in (vr_rep.get("subscores_10") or {}).values())), 2)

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
            safe_smb_copy2(sp, dp)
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
    if (proj_dir / "score.json").is_file():
        sc = load_json(proj_dir / "score.json")
        if dur_sec <= 0 and sc.get("duration"):
            dur_sec = float(sc["duration"])
        if shot_cnt is None and isinstance(sc.get("shots"), list):
            shot_cnt = len(sc["shots"])

    sub_eng_meta: dict[str, str] = {}
    wse_path = WORKBENCH_ROOT / "worker_sub_engines.json"
    if wse_path.is_file():
        wse_doc = load_json(wse_path)
        if isinstance(wse_doc.get("sub_engines"), dict):
            sub_eng_meta = {str(k): str(v) for k, v in wse_doc["sub_engines"].items()}
    voice_rolling_v27 = False
    voice_consistency_v28 = False
    voice_consistency_audit: dict[str, Any] | None = None
    for nb_cand in (proj_dir / "audio/narration_beats.json", proj_dir / "narration_beats.json", src_dir / "narration_beats.json"):
        if nb_cand.is_file():
            nb_doc = load_json(nb_cand)
            if "voice_rolling_continuation_v27" in nb_doc:
                voice_rolling_v27 = bool(nb_doc["voice_rolling_continuation_v27"])
            if "voice_consistency_v28" in nb_doc:
                voice_consistency_v28 = bool(nb_doc["voice_consistency_v28"])
            if isinstance(nb_doc.get("voice_consistency_audit"), dict):
                voice_consistency_audit = nb_doc["voice_consistency_audit"]
            break
    else:
        voice_ver = str(sub_eng_meta.get("voice_engine") or "")
        ver_tuple = tuple(int(x) for x in voice_ver.split(".")[:2] if x.isdigit())
        voice_rolling_v27 = ver_tuple >= (2, 7)
        voice_consistency_v28 = ver_tuple >= (2, 8)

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
        "qa_score_50": round(measured_qa_score_50, 2),
        **({"sub_engines": sub_eng_meta} if sub_eng_meta else {}),
        "voice_rolling_continuation_v27": voice_rolling_v27,
        "voice_consistency_v28": voice_consistency_v28,
        **({"voice_consistency_audit": voice_consistency_audit} if voice_consistency_audit else {}),
        "visual_review_v2": {
            "schema": "opl_visual_review_report/v2",
            "layout_gate_version": str(vr_rep.get("layout_gate_version") or "2026-12-20-v2.2-zero-leak-layout"),
            "anti_ppt_passed": bool(vr_rep.get("anti_ppt_passed")),
            "subscores_10": vr_rep["subscores_10"],
            "mean_intra_shot_motion_l1": vr_rep["measured_telemetry"]["mean_intra_shot_motion_l1"],
            "distinct_mechanism_count": vr_rep["anti_ppt_audit"]["metrics"]["distinct_mechanism_count"],
        },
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
    p_aud.add_argument("--allow-legacy-ppt", action="store_true")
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
    p_pol.add_argument("--preserve-spoken-text", action="store_true")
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
    p_em.add_argument("--project", type=Path, required=True)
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
    p_em.add_argument("--qa-score-50", type=float, default=0.0, help="Deprecated: ignored in favor of measured opl_visual_review_report/v2")
    p_em.add_argument("--duration-profile", default="narrative_chapter")
    p_em.add_argument("--style-id", default="papercut_theatre")
    p_em.add_argument("--tier", default="papercut_longform")
    p_em.add_argument("--allow-legacy-ppt", action="store_true", help="Allow audio/subtitle remediation re-sealing of pre-storyboard-v2 episodes while enforcing pixel-apron & motion telemetry")
    p_em.add_argument("--skip-compliance-gate", action="store_true", help="Bypass platform moderation & OCR compliance gate")
    p_em.set_defaults(func=cmd_emit_vault_bundle)

    p_cd = sub.add_parser("compile-digest", help="Contract A: compile Early Cutoff per-stage effective digests")
    p_cd.add_argument("--spec", type=Path, required=True, help="Path to episode_spec JSON")
    p_cd.add_argument("--stage", choices=("audio", "srt", "video", "cover"), default=None)
    p_cd.add_argument("--domain-pack", default="", help="Domain pack ID or path to domain_pack.json")
    p_cd.set_defaults(func=cmd_compile_digest)

    p_ms = sub.add_parser("materialize-stage", help="Contract A: materialize one stage (audio|srt|video|cover)")
    p_ms.add_argument("--stage", choices=("audio", "srt", "video", "cover"), default=None)
    p_ms.add_argument("--request", type=Path, default=None, help="Path to StageRequest JSON")
    p_ms.add_argument("--spec", type=Path, default=None, help="Path to episode_spec JSON")
    p_ms.add_argument("--work-dir", type=Path, default=None)
    p_ms.add_argument("--domain-pack", default="")
    p_ms.add_argument("--upstream-audio", type=Path, default=None)
    p_ms.add_argument("--upstream-srt", type=Path, default=None)
    p_ms.set_defaults(func=cmd_materialize_stage)

    p_vs = sub.add_parser("verify-stage", help="Contract A: fail-closed stage invariant check")
    p_vs.add_argument("--stage", choices=("audio", "srt", "video", "cover"), required=True)
    p_vs.add_argument("--artifact", type=Path, required=True)
    p_vs.add_argument("--expected-duration-ms", type=int, default=None)
    p_vs.set_defaults(func=cmd_verify_stage)

    p_cc = sub.add_parser("compose-cover", help="Compose 1440x1080 4:3 editorial cover parameterized by DomainPack")
    p_cc.add_argument("--series-id", required=True)
    p_cc.add_argument("--episode-id", required=True)
    p_cc.add_argument("--series-title", default="")
    p_cc.add_argument("--number", type=int, default=1)
    p_cc.add_argument("--xhs-title", required=True)
    p_cc.add_argument("--full-title", default="")
    p_cc.add_argument("--cutout", action="append", default=None)
    p_cc.add_argument("--allow-missing-cutouts", action="store_true")
    p_cc.add_argument("--output", type=Path, required=True)
    p_cc.add_argument("--domain-pack", default="")
    p_cc.set_defaults(func=cmd_compose_cover)

    p_sm = sub.add_parser("run-season-manifest", help="Compile or materialize a declarative season manifest JSON")
    p_sm.add_argument("--manifest", type=Path, required=True)
    p_sm.add_argument("--work-root", type=Path, default=None)
    p_sm.add_argument("--digest-only", action="store_true")
    p_sm.set_defaults(func=cmd_run_season_manifest)

    args = ap.parse_args()
    return int(args.func(args))


def _load_v3_primitives() -> Any:
    scripts_dir = str(WORKBENCH_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import v3_stage_primitives as _v3p
    return _v3p


def cmd_compile_digest(args: argparse.Namespace) -> int:
    _v3p = _load_v3_primitives()
    spec = load_json(args.spec.resolve())
    dp = args.domain_pack.strip() or None
    res = _v3p.compile_effective_digest(spec, stage=args.stage, domain_pack=dp)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_materialize_stage(args: argparse.Namespace) -> int:
    _v3p = _load_v3_primitives()
    dp = args.domain_pack.strip() or None
    if args.request:
        req = load_json(args.request.resolve())
        res = _v3p.materialize_stage(req, domain_pack=dp)
    else:
        if not args.stage or not args.spec or not args.work_dir:
            raise ValueError("Provide either --request <json> or (--stage, --spec, --work-dir)")
        spec = load_json(args.spec.resolve())
        up: dict[str, Path] = {}
        if args.upstream_audio:
            up["audio"] = args.upstream_audio.resolve()
        if args.upstream_srt:
            up["srt"] = args.upstream_srt.resolve()
        res = _v3p.materialize_stage(args.stage, spec, args.work_dir.resolve(), upstream_artifacts=up, domain_pack=dp)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_verify_stage(args: argparse.Namespace) -> int:
    _v3p = _load_v3_primitives()
    res = _v3p.verify_stage_invariants(
        args.stage,
        args.artifact.resolve(),
        expected_duration_ms=args.expected_duration_ms,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_compose_cover(args: argparse.Namespace) -> int:
    scripts_dir = str(WORKBENCH_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import compose_episode_cover as _cec
    res = _cec.compose_episode_cover(
        series_id=args.series_id,
        episode_id=args.episode_id,
        series_title=args.series_title or args.series_id,
        ep_num=args.number,
        xhs_title=args.xhs_title,
        full_title=args.full_title or args.xhs_title,
        out_jpg=args.output.resolve(),
        domain_pack=args.domain_pack.strip() or None,
        cutout_paths=args.cutout or None,
        allow_missing_cutouts=bool(args.allow_missing_cutouts),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_run_season_manifest(args: argparse.Namespace) -> int:
    _v3p = _load_v3_primitives()
    manifest_doc = load_json(args.manifest.resolve())
    dp = manifest_doc.get("domain_pack_id") or None
    episodes = manifest_doc.get("episodes") or []
    results: list[dict[str, Any]] = []
    for ep in episodes:
        spec = dict(ep)
        spec.setdefault("series_id", manifest_doc.get("series_id", "season_s01"))
        spec.setdefault("series_display_name", manifest_doc.get("series_display_name", ""))
        spec.setdefault("owner_account_id", manifest_doc.get("owner_account_id", "standalone"))
        if args.digest_only or args.work_root is None:
            dig = _v3p.compile_effective_digest(spec, domain_pack=dp)
            results.append({"item_id": spec.get("item_id"), "digests": dig["stage_digests"], "compliance_ok": dig["compliance_ok"]})
        else:
            ep_root = args.work_root.resolve() / str(spec.get("item_id") or f"ep_{len(results)+1:02d}")
            r_aud = _v3p.materialize_stage("audio", spec, ep_root / "audio", domain_pack=dp)
            r_srt = _v3p.materialize_stage("srt", spec, ep_root / "srt", upstream_artifacts={"audio": r_aud["output_path"]}, domain_pack=dp)
            r_vid = _v3p.materialize_stage("video", spec, ep_root / "video", upstream_artifacts={"audio": r_aud["output_path"], "srt": r_srt["output_path"]}, domain_pack=dp)
            r_cov = _v3p.materialize_stage("cover", spec, ep_root / "cover", domain_pack=dp)
            results.append({
                "item_id": spec.get("item_id"),
                "audio": r_aud["output_path"],
                "srt": r_srt["output_path"],
                "video": r_vid["output_path"],
                "cover": r_cov["output_path"],
            })
    print(json.dumps({
        "ok": True,
        "schema": manifest_doc.get("schema", "opl.season_manifest.v1"),
        "series_id": manifest_doc.get("series_id"),
        "episode_count": len(results),
        "episodes": results,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
