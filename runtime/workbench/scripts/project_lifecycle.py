#!/usr/bin/env python3
"""Three-state episode storage lifecycle: working -> sealed -> retired."""
from __future__ import annotations

import argparse, contextlib, hashlib, json, os, re, shutil, sys, tarfile, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import yaml

from workbench_core.native_exec import DEVNULL_SENTINEL as _V4_DEVNULL, NativeCommandError as _v4_cmd_err, run_compat as _v4_run_cmd
from workbench_core.workspace_storage import (
    build_storage_report as _fw_build_storage_report, clone_or_copy, cow_dedup_directory as _fw_cow_dedup_directory,
    dir_stats as _fw_dir_stats, iso_timestamp as stamp, read_json, sha256_file, write_json_atomic as write_json,
)

SCHEMA_HYDRATION, HYDRATION_FILE = "medical_video_project_hydration/v1", "storage-hydration.json"
VERSION_RE, QA_KEEP_STRIP_RE = re.compile(r"^v(\d+)$"), re.compile(r"^strip-s\d+(?:-r\d+)?\.jpg$")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".cache"}
COW_SCAN_DIRS = ("assets", "productions", "publish", "deliveries", "archive/deliveries", "work")
WORK_PRUNABLE_MEDIA_EXTS = {".png", ".webp", ".jpg", ".jpeg", ".mp4", ".mov", ".wav", ".flac", ".mp3", ".m4a", ".aac", ".ffconcat"}
WORK_PROTECTED_PREFIXES, WORK_PROTECTED_NAMES = ("disk-lifecycle-", "disk-cleanup-"), {"historical-interaction-review"}
QA_PRUNABLE_IMAGE_EXTS, QA_KEEP_FILENAMES = {".png", ".webp"}, {"contact.jpg", "cut-pairs.jpg", "mobile-360.jpg"}
LINEAGE_TEXT_EXTS = {".ts", ".tsx", ".js", ".mjs", ".cjs", ".css", ".html", ".svg", ".json", ".md", ".txt", ".yaml", ".yml", ".srt", ".py", ".sh"}
LINEAGE_SKIP_DIRS = {"assets", "qa", "out", "dist", "node_modules", "__pycache__", "entries"}
LINEAGE_AUDIO_KEEP = {"narration_beats.json", "mix-receipt.json", "timing-receipt.json", "narration.json", "pronunciation-review.json"}
DELIVERY_COMMON_FILES, DELIVERY_COPY_FILES = ("video.mp4", "发布交付包.md"), ("小红书文案.txt", "微信视频号文案.txt")
_SEAL_LOCKS_GUARD, _SEAL_LOCKS = threading.Lock(), {}


def dir_stats(directory: Path) -> tuple[int, int]:
    s = _fw_dir_stats(directory, skip_dirs=()); return s["files"], s["allocated_bytes"]


def build_global_asset_index(workspace: Path) -> dict[str, str]:
    workspace = workspace.resolve(); root = workspace / "assets"
    if not root.is_dir(): return {}
    cands = [Path(dp) / fn for dp, dns, fns in os.walk(root, followlinks=False) for _ in [dns.__setitem__(slice(None), [d for d in dns if d not in SKIP_DIRS and not (Path(dp) / d).is_symlink()])] for fn in fns if not (Path(dp) / fn).is_symlink() and (Path(dp) / fn).is_file()]
    cands.sort(key=lambda p: (0 if "entries" in p.parts else 1, str(p))); idx: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for p, dig in zip(cands, pool.map(sha256_file, cands)): idx.setdefault(dig, str(p.relative_to(workspace)))
    return idx


def _workspace_allowed_roots(workspace: Path) -> tuple[Path, ...]:
    ws = workspace.resolve(); roots = [ws]
    for sub in ("publish", "archive/deliveries", "archive"):
        if (c := ws / sub).exists() and (rc := c.resolve()) not in roots: roots.append(rc)
    return tuple(roots)


def _workspace_logical_rel(path: Path, workspace: Path) -> str:
    ws = workspace.resolve()
    for cand in (path, path.resolve()):
        try: return str(cand.relative_to(ws))
        except ValueError: pass
    rp = path.resolve()
    for sub in ("publish", "archive/deliveries", "archive"):
        if (c := ws / sub).exists() and rp.is_relative_to(rc := c.resolve()):
            t = rp.relative_to(rc); return str(Path(sub) / t) if str(t) != "." else sub
    raise ValueError(f"{path} is outside workspace {ws} and its linked vault roots")


def hydrate_project(project: Path, workspace: Path) -> dict:
    project, workspace = project.resolve(), workspace.resolve(); mp = project / HYDRATION_FILE
    if not mp.is_file(): return {"status": "already_working", "project": str(project), "restored_files": 0}
    data = read_json(mp)
    if data.get("schema") != SCHEMA_HYDRATION: raise ValueError(f"Unsupported hydration schema: {mp}")
    rc, ra, allowed = 0, 0, _workspace_allowed_roots(workspace)
    for e in data.get("entries", []):
        kind, rel, want = e.get("kind"), e["rel_path"], e["sha256"]; tgt = (project / rel).resolve()
        if not tgt.is_relative_to(project): raise ValueError(f"Hydration target escapes project: {rel}")
        if kind == "clone_from_workspace":
            if tgt.is_file() and sha256_file(tgt) == want: continue
            src = (workspace / e["source_rel"]).resolve()
            if not any(src.is_relative_to(r) for r in allowed) or not src.is_file(): raise FileNotFoundError(f"Missing hydration source: {e['source_rel']}")
            if sha256_file(src) != want: raise RuntimeError(f"Hydration source hash changed: {e['source_rel']}")
            clone_or_copy(src, tgt)
            if sha256_file(tgt) != want: raise RuntimeError(f"Hydrated hash mismatch: {rel}")
            rc += 1
        elif kind == "flac_audio":
            fp = (project / e["archive_rel"]).resolve()
            if not (tgt.is_file() and sha256_file(tgt) == want):
                if not fp.is_file() or not shutil.which("flac"): raise RuntimeError(f"Missing FLAC or flac binary for {e['archive_rel']}")
                tgt.parent.mkdir(parents=True, exist_ok=True); tmp = tgt.with_name(f".{tgt.name}.{os.getpid()}.restore-tmp")
                try:
                    _v4_run_cmd(["flac", "-s", "-d", "--keep-foreign-metadata", "-f", str(fp), "-o", str(tmp)], check=True, stdout=_V4_DEVNULL, stderr=_V4_DEVNULL)
                    if sha256_file(tmp) != want: raise RuntimeError(f"Restored WAV hash mismatch: {rel}")
                    os.replace(tmp, tgt)
                finally: tmp.unlink(missing_ok=True)
            fp.unlink(missing_ok=True); cp = fp.parent / "storage-compaction.json"
            if cp.is_file():
                comp = read_json(cp); comp["records"] = [r for r in comp.get("records", []) if Path(r.get("target", "")).name != fp.name]
                write_json(cp, comp) if comp["records"] else cp.unlink(missing_ok=True)
            ra += 1
        else: raise ValueError(f"Unknown hydration entry kind: {kind}")
    mp.unlink()
    return {"status": "hydrated", "project": str(project), "restored_clones": rc, "restored_audio": ra, "restored_files": rc + ra}


def _active_map(workspace: Path, wb_config: dict | None = None) -> dict[Path, tuple[str, str]]:
    if wb_config is None:
        wp = workspace / "workbench.yaml"; wb_config = yaml.safe_load(wp.read_text(encoding="utf-8")) if wp.is_file() else {}
    return {(workspace / ep["project"]).resolve(): (sid, eid) for sid, r in (wb_config.get("series") or {}).items() for eid, ep in (r.get("episodes") or {}).items() if ep.get("project")}


def _collect_external_qa_refs(workspace: Path) -> set[Path]:
    cited, rx = set(), re.compile(r'[^\s\"\'`<>\[\](){};,，：]+\.(?:png|webp)')
    for top in ("work/historical-interaction-review", "content", "docs", "deliveries"):
        if not (base := workspace / top).is_dir(): continue
        for dp, dns, fns in os.walk(base, followlinks=False):
            dns[:] = [d for d in dns if d not in SKIP_DIRS]
            for fn in fns:
                if (p := Path(dp) / fn).suffix.lower() not in {".md", ".json", ".txt", ".yaml", ".yml"}: continue
                try: txt = p.read_text(encoding="utf-8")
                except (OSError, UnicodeError): continue
                for tok in rx.findall(txt):
                    if "productions/" in tok and (c := (workspace / tok[tok.find("productions/"):]).resolve()).is_file(): cited.add(c)
    return cited


@contextlib.contextmanager
def _project_seal_lock(project: Path):
    key = str(project.resolve())
    with _SEAL_LOCKS_GUARD: tl = _SEAL_LOCKS.setdefault(key, threading.Lock())
    lp = Path(tempfile.gettempdir()) / f"med-autocast-seal-{hashlib.sha256(key.encode()).hexdigest()[:16]}.lock"
    with tl:
        fh = lp.open("a+", encoding="utf-8")
        try:
            try: import fcntl; fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except (ImportError, OSError): pass
            yield
        finally:
            try: import fcntl; fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError): pass
            fh.close()


def seal_project(project: Path, workspace: Path, *, global_index=None, wb_config=None, external_refs=None, apply: bool = False) -> dict:
    project, workspace = project.resolve(), workspace.resolve()
    if not project.is_relative_to(workspace): raise ValueError("Project must reside inside workspace")
    with (_project_seal_lock(project) if apply else contextlib.nullcontext()):
        return _seal_project_locked(project, workspace, global_index=global_index, wb_config=wb_config, external_refs=external_refs, apply=apply)


def _seal_project_locked(project: Path, workspace: Path, *, global_index=None, wb_config=None, external_refs=None, apply: bool = False) -> dict:
    import delivery_layout as dl, plan_workspace_retention as retention
    from compact_workspace_media import convert_wav
    if wb_config is None: wb_config = yaml.safe_load((workspace / "workbench.yaml").read_text(encoding="utf-8")) or {}
    active = _active_map(workspace, wb_config)
    if project not in active: return {"status": "skipped", "project": str(project), "reason": "not_active_in_workbench"}
    sid, eid = active[project]; loc = dl.locations(workspace, sid, eid, config=wb_config)
    pub_v, cur_j = loc["user"] / "video.mp4", project / "out/current.json"
    if not (pub_v.is_file() and (loc["record"] / "manifest.json").is_file() and cur_j.is_file()): return {"status": "skipped", "project": str(project), "reason": "delivery_or_current_pointer_missing"}
    cur_data, pub_sha = read_json(cur_j), sha256_file(pub_v)
    if cur_data.get("sha256") != pub_sha: return {"status": "skipped_working", "project": str(project), "reason": "current_render_differs_from_published_video", "current_sha256": cur_data.get("sha256"), "publish_sha256": pub_sha}
    gidx = global_index if global_index is not None else build_global_asset_index(workspace)
    erefs = external_refs if external_refs is not None else _collect_external_qa_refs(workspace)
    hyd_by_rel = {e["rel_path"]: e for e in (read_json(project / HYDRATION_FILE).get("entries", []) if (project / HYDRATION_FILE).is_file() else [])}
    plan_mh = [{"path": str(mh), "files": fc, "allocated_bytes": al}] if (mh := project / "audio/mix-history").is_dir() and (fc := (st := dir_stats(mh))[0]) > 0 and ((al := st[1]) or True) else []
    plan_qa = []
    if (qa_dir := project / "qa").is_dir():
        cited_n = {Path(tok).name for md in [*project.glob("*.md"), *qa_dir.glob("*.md")] for tok in re.findall(r'[^\s\"\'`<>\[\](){};,，：]+\.(?:png|webp)', md.read_text(encoding="utf-8", errors="ignore"))}
        for dp, dns, fns in os.walk(qa_dir, followlinks=False):
            dns[:] = [d for d in dns if d != "asset-reviews" and not (Path(dp) / d).is_symlink()]
            for fn in fns:
                p = Path(dp) / fn
                if not p.is_symlink() and p.is_file() and fn not in QA_KEEP_FILENAMES and not QA_KEEP_STRIP_RE.fullmatch(fn) and p.suffix.lower() in QA_PRUNABLE_IMAGE_EXTS and p.resolve() not in erefs and fn not in cited_n:
                    plan_qa.append({"path": str(p), "allocated_bytes": p.lstat().st_blocks * 512})
    seg_d = project / "audio/segments"
    plan_aud = [{"source": str(w), "target": str(w.with_suffix(".flac")), "rel_path": str(w.relative_to(project)), "archive_rel": str(w.with_suffix(".flac").relative_to(project)), "size": (st := w.lstat()).st_size, "allocated_bytes": st.st_blocks * 512, "mtime_ns": st.st_mtime_ns} for w in (project / "audio.wav", project / "audio/narration-normalized.wav", *(sorted(p for p in seg_d.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() == ".wav") if seg_d.is_dir() else ())) if w.is_file() and not w.is_symlink() and w.open("rb").read(4) == b"RIFF"]
    plan_ad = []
    if (ad := project / "assets").is_dir():
        for dp, dns, fns in os.walk(ad, followlinks=False):
            dns[:] = [d for d in dns if d not in SKIP_DIRS and not (Path(dp) / d).is_symlink()]
            for fn in fns:
                if not (p := Path(dp) / fn).is_symlink() and p.is_file() and (grel := gidx.get(dig := sha256_file(p))):
                    st = p.lstat(); plan_ad.append({"path": str(p), "rel_path": str(p.relative_to(project)), "source_rel": grel, "sha256": dig, "size": st.st_size, "allocated_bytes": st.st_blocks * 512})
    plan_md, plan_sm, cur_mp4 = [], [], None
    if cr := cur_data.get("path"):
        cp = Path(cr); cur_mp4 = cp.resolve() if cp.is_absolute() else (project / cp).resolve()
        if cur_mp4.is_file() and not cur_mp4.is_symlink() and cur_mp4.is_relative_to(project) and sha256_file(cur_mp4) == pub_sha:
            st = cur_mp4.lstat(); plan_md.append({"path": str(cur_mp4), "rel_path": str(cur_mp4.relative_to(project)), "source_rel": _workspace_logical_rel(pub_v, workspace), "sha256": pub_sha, "size": st.st_size, "allocated_bytes": st.st_blocks * 512})
    if cur_mp4 is not None and (od := project / "out").is_dir():
        for om in sorted(od.glob("review-*.mp4")):
            if not om.is_symlink() and om.is_file() and om.resolve() != cur_mp4:
                plan_sm.append({"path": str(om), "allocated_bytes": om.lstat().st_blocks * 512})
                if (orc := om.with_suffix(".receipt.json")).is_file() and not orc.is_symlink(): plan_sm.append({"path": str(orc), "allocated_bytes": orc.lstat().st_blocks * 512})
    summary = {"mix_history_dirs": len(plan_mh), "mix_history_bytes": sum(x["allocated_bytes"] for x in plan_mh), "qa_pruned_files": len(plan_qa), "qa_pruned_bytes": sum(x["allocated_bytes"] for x in plan_qa), "audio_flac_files": len(plan_aud), "audio_flac_source_bytes": sum(x["allocated_bytes"] for x in plan_aud), "assets_dehydrated_files": len(plan_ad), "assets_dehydrated_bytes": sum(x["allocated_bytes"] for x in plan_ad), "mp4_dehydrated_files": len(plan_md), "mp4_dehydrated_bytes": sum(x["allocated_bytes"] for x in plan_md), "superseded_mp4_pruned_files": len(plan_sm), "superseded_mp4_pruned_bytes": sum(x["allocated_bytes"] for x in plan_sm)}
    if not apply: return {"status": "planned", "project": str(project), "series_id": sid, "episode_id": eid, "summary": summary}
    retention.assert_idle(workspace); saved = 0
    for r in plan_aud:
        wav = Path(r["source"]); conv = convert_wav({"source": r["source"], "target": r["target"], "kind": "audio_sealed", "allocated_bytes": r["allocated_bytes"], "size": r["size"], "mtime_ns": r["mtime_ns"]})
        cp = wav.parent / "storage-compaction.json"; prev = read_json(cp) if cp.is_file() else {"schema": "medical_video_storage_compaction_group/v1", "records": []}
        prev["records"] = [x for x in prev["records"] if x.get("source") != str(wav)] + [conv]; prev["necessity_policy"] = "sealed_published_episode_lossless_recoverable"; write_json(cp, prev)
        hyd_by_rel[r["rel_path"]] = {"kind": "flac_audio", "rel_path": r["rel_path"], "archive_rel": r["archive_rel"], "sha256": conv["source_sha256"], "size": r["size"]}
        saved += r["allocated_bytes"] - conv["target_allocated_bytes"]
    for it in plan_ad + plan_md: hyd_by_rel[it["rel_path"]] = {"kind": "clone_from_workspace", "rel_path": it["rel_path"], "source_rel": it["source_rel"], "sha256": it["sha256"], "size": it["size"]}
    if hyd_by_rel: write_json(project / HYDRATION_FILE, {"schema": SCHEMA_HYDRATION, "sealed_at": stamp(), "series_id": sid, "episode_id": eid, "published_video_rel": _workspace_logical_rel(pub_v, workspace), "published_video_sha256": pub_sha, "entries": sorted(hyd_by_rel.values(), key=lambda e: e["rel_path"])})
    for p in (*(r["source"] for r in plan_aud), *(x["path"] for x in plan_ad + plan_md + plan_sm + plan_qa)): Path(p).unlink(missing_ok=True)
    for mh in plan_mh: shutil.rmtree(Path(mh["path"]), ignore_errors=True)
    if ad.is_dir():
        for dp, _, _ in os.walk(ad, topdown=False, followlinks=False):
            if Path(dp) != ad:
                try: Path(dp).rmdir()
                except OSError: pass
    summary.update(audio_bytes_saved=saved, total_logical_bytes_reduced=summary["mix_history_bytes"] + summary["qa_pruned_bytes"] + saved + summary["assets_dehydrated_bytes"] + summary["mp4_dehydrated_bytes"] + summary["superseded_mp4_pruned_bytes"])
    return {"status": "sealed", "project": str(project), "series_id": sid, "episode_id": eid, "summary": summary}


def retire_revisions(workspace: Path, *, archive_path: Path | None = None, protected_projects=None, apply: bool = False) -> dict:
    import plan_workspace_retention as retention
    workspace = workspace.resolve(); wp = workspace / "workbench.yaml"
    wb = yaml.safe_load(wp.read_text(encoding="utf-8")) if wp.is_file() else {}
    active = set(_active_map(workspace, wb).keys()); prot = set(active) | {p.resolve() for p in (protected_projects or ())}
    for cur in list(active):
        if m := VERSION_RE.match(cur.name):
            for sib in cur.parent.iterdir():
                if sib.is_dir() and (sm := VERSION_RE.match(sib.name)) and int(sm.group(1)) > int(m.group(1)) and (sib / "dist/build-receipt.json").is_file() and not (sib / "out/current.json").is_file(): prot.add(sib.resolve())
    for mf in ((workspace / "deliveries").glob("*/*/manifest.json") if (workspace / "deliveries").is_dir() else ()):
        try:
            if pj := read_json(mf).get("project"): prot.add(Path(pj).resolve())
        except (OSError, ValueError): pass
    cands = [{"project": str(pr := pj.parent.resolve()), "relative_project": str(pr.relative_to(workspace)), "files": fc, "allocated_bytes": al} for pj in (sorted((workspace / "productions").glob("*/*/*/project.json")) if (workspace / "productions").is_dir() else ()) if pj.parent.resolve() not in prot for fc, al in (dir_stats(pj.parent.resolve()),)]
    tf, ta = sum(c["files"] for c in cands), sum(c["allocated_bytes"] for c in cands)
    if not apply: return {"status": "planned" if cands else "noop_no_candidates", "retired_revisions_count": len(cands), "total_files": tf, "total_allocated_bytes": ta, "total_allocated_gib": round(ta / 1024**3, 2), "protected_projects_count": len(prot), "samples": [c["relative_project"] for c in cands[:10]]}
    if not cands: return {"schema": "medical_video_retired_revisions_archive/v1", "status": "noop_no_candidates", "created_at": stamp(), "archive": None, "lineage_archive": None, "archive_sha256": None, "archive_bytes": 0, "retired_revisions": 0, "retired_revisions_removed": 0, "lineage_files_archived": 0, "removed_files": 0, "reclaimed_allocated_bytes": 0, "reclaimed_allocated_gib": 0.0, "protected_projects_count": len(prot), "revisions": []}
    retention.assert_idle(workspace)
    if archive_path is None:
        stem = f"retired-revisions-lineage-{time.strftime('%Y%m%d-%H%M%S')}"; ap, k = workspace / f"archive/{stem}.tar.gz", 2
        while ap.exists(): ap, k = workspace / f"archive/{stem}-{k}.tar.gz", k + 1
        archive_path = ap.resolve()
    elif (archive_path := archive_path.resolve()).exists(): raise FileExistsError(f"Archive exists: {archive_path}")
    archive_path.parent.mkdir(parents=True, exist_ok=True); lf, tmp = 0, archive_path.with_name(archive_path.name + ".tmp")
    try:
        with tarfile.open(tmp, "w:gz", compresslevel=6) as tar:
            for it in cands:
                proj = Path(it["project"])
                for dp, dns, fns in os.walk(proj, followlinks=False):
                    rdir = Path(dp).relative_to(proj)
                    dns[:] = [d for d in dns if d not in (LINEAGE_SKIP_DIRS if rdir == Path(".") else SKIP_DIRS) and not (Path(dp) / d).is_symlink()] if not (rdir.parts and rdir.parts[0] == "audio") else []
                    for fn in sorted(fns):
                        p = Path(dp) / fn
                        if not p.is_symlink() and p.is_file() and (not (rdir.parts and rdir.parts[0] == "audio") or fn in LINEAGE_AUDIO_KEEP) and p.suffix.lower() in LINEAGE_TEXT_EXTS and p.stat().st_size <= 2 * 1024 * 1024:
                            tar.add(p, arcname=str(p.relative_to(workspace))); lf += 1
                if (cj := proj / "out/current.json").is_file() and not cj.is_symlink(): tar.add(cj, arcname=str(cj.relative_to(workspace))); lf += 1
        with tarfile.open(tmp, "r:gz") as chk:
            if len(chk.getmembers()) != lf: raise RuntimeError("Lineage archive member mismatch")
        os.replace(tmp, archive_path)
    finally: tmp.unlink(missing_ok=True)
    for it in cands:
        if (proj := Path(it["project"])) in prot: raise RuntimeError(f"Refusing to delete protected project: {proj}")
        shutil.rmtree(proj)
    sz = archive_path.stat().st_size
    return {"status": "retired", "retired_revisions_removed": len(cands), "total_files_removed": tf, "total_allocated_bytes_reduced": ta, "total_allocated_gib_reduced": round(ta / 1024**3, 2), "lineage_archive": str(archive_path), "lineage_archive_sha256": sha256_file(archive_path), "lineage_archive_files": lf, "lineage_archive_size_bytes": sz, "lineage_archive_mib": round(sz / 1024**2, 2)}


def prune_archived_deliveries(workspace: Path, *, keep_latest: int = 1, apply: bool = False) -> dict:
    import delivery_layout, plan_workspace_retention as retention
    if keep_latest < 0: raise ValueError("keep_latest must be >= 0")
    workspace = workspace.resolve(); ar = workspace / "archive/deliveries"; rem, pins, kept = [], [], 0
    if ar.is_dir():
        for sd in sorted(d for d in ar.iterdir() if d.is_dir() and not d.name.startswith("_")):
            for ed in sorted(d for d in sd.iterdir() if d.is_dir()):
                unp = []
                for sn in sorted((d for d in ed.iterdir() if d.is_dir()), key=lambda p: p.name):
                    ok, rsn = delivery_layout.is_pinned_delivery_snapshot(sn)
                    if ok: kept += 1; pins.append({"relative_path": _workspace_logical_rel(sn, workspace), "reason": rsn})
                    else: unp.append(sn)
                kept += min(len(unp), keep_latest)
                for st_d in (unp[:len(unp) - keep_latest] if keep_latest > 0 else unp) if len(unp) > keep_latest else ():
                    fc, al = dir_stats(st_d); rem.append({"path": str(st_d), "relative_path": _workspace_logical_rel(st_d, workspace), "files": fc, "allocated_bytes": al})
    tf, ta = sum(x["files"] for x in rem), sum(x["allocated_bytes"] for x in rem)
    if apply:
        retention.assert_idle(workspace)
        for x in rem: shutil.rmtree(Path(x["path"]))
    return {"status": "pruned" if apply else "planned", "keep_latest": keep_latest, "snapshots_kept": kept, "pinned_preserved_count": len(pins), "pinned_preserved_samples": pins[:20], ("snapshots_removed" if apply else "snapshots_to_remove"): len(rem), ("files_removed" if apply else "files_to_remove"): tf, ("allocated_bytes_reduced" if apply else "allocated_bytes_to_reduce"): ta, ("allocated_gib_reduced" if apply else "allocated_gib_to_reduce"): round(ta / 1024**3, 2)}


def pin_delivery_snapshot(workspace: Path, snapshot_dir: Path, *, reason: str = "published_release", release_tag: str | None = None) -> dict:
    workspace = workspace.resolve(); snap = snapshot_dir.resolve()
    if not snap.is_dir() or not snap.is_relative_to((workspace / "archive/deliveries").resolve()): raise ValueError(f"Invalid snapshot dir: {snapshot_dir}")
    v = snap / "publish/video.mp4"
    mk = {"schema": "medical_video_delivery_pin/v1", "pinned_at": stamp(), "reason": reason, "release_tag": release_tag, "snapshot": _workspace_logical_rel(snap, workspace), "video_sha256": sha256_file(v) if v.is_file() else None}
    write_json(snap / ".pinned.json", mk); return {"status": "pinned", **mk}


def verify_delivery_rollback(workspace: Path, snapshot_dir: Path, *, restore_to: Path | None = None) -> dict:
    workspace, snap = workspace.resolve(), snapshot_dir.resolve(); pub, rec, errs, man, recs = snap / "publish", snap / "record", [], {}, []
    if not pub.is_dir(): errs.append("missing publish/")
    if not rec.is_dir(): errs.append("missing record/")
    if not (mp := rec / "manifest.json").is_file(): errs.append("missing record/manifest.json")
    else:
        try: man = read_json(mp) if isinstance(read_json(mp), dict) else {}
        except (OSError, ValueError) as e: errs.append(f"invalid manifest: {e}")
    debts = {d.get("code") for d in (man.get("quality_debt") or []) if isinstance(d, dict)}
    req = [*DELIVERY_COMMON_FILES, *(["字幕.srt"] if man.get("schema") == "medical_video_review_package/v1" else (["subtitles.srt"] + ([] if "cover_pending" in debts else ["封面.jpg"]))), *([] if "release_copy_pending" in debts else DELIVERY_COPY_FILES)]
    if miss := [fn for fn in req if not (pub / fn).is_file() or (pub / fn).stat().st_size == 0]: errs.append(f"missing files: {miss}")
    asha, esha = (sha256_file(pub / "video.mp4") if (pub / "video.mp4").is_file() else None), man.get("sha256")
    if not isinstance(esha, str) or not re.fullmatch(r"[0-9a-f]{64}", esha): errs.append("missing valid video SHA-256")
    elif asha != esha: errs.append(f"video SHA mismatch: {esha} != {asha}")
    if (cp := rec / "storage-compaction.json").is_file():
        try:
            recs = list(read_json(cp).get("records") or [])
            for it in recs:
                if not (fn := Path(str(it.get("target", ""))).name) or not (rec / fn).is_file(): errs.append(f"missing FLAC: {fn}")
        except (OSError, ValueError) as e: errs.append(f"invalid storage-compaction.json: {e}")
    rest_n, rsha = 0, None
    if restore_to is not None and not errs:
        rr = restore_to.resolve()
        if rr.exists() and any(rr.iterdir()): raise ValueError(f"restore_to not empty: {rr}")
        rr.mkdir(parents=True, exist_ok=True); shutil.copytree(pub, rr / "publish", dirs_exist_ok=True); shutil.copytree(rec, rr / "record", dirs_exist_ok=True)
        rsha = sha256_file(rr / "publish/video.mp4")
        if esha and rsha != esha: errs.append("restored video SHA mismatch")
        if recs and not (fb := shutil.which("flac")): errs.append("flac binary missing")
        elif recs:
            for it in recs:
                sn, tn, ws = Path(str(it.get("source", ""))).name, Path(str(it.get("target", ""))).name, it.get("restored_wav_sha256") or it.get("source_sha256")
                try:
                    _v4_run_cmd([fb, "-s", "-d", "--keep-foreign-metadata", "-f", str(rr / "record" / tn), "-o", str(rr / "record" / sn)], check=True, stdout=_V4_DEVNULL, stderr=_V4_DEVNULL)
                    if ws and sha256_file(rr / "record" / sn) != ws: errs.append(f"restored WAV SHA mismatch: {sn}")
                    else: rest_n += 1
                except (OSError, _v4_cmd_err) as e: errs.append(f"flac decode failed: {e}")
    return {"schema": "medical_video_delivery_rollback_verify/v1", "status": "verified" if not errs else "failed", "checked_at": stamp(), "snapshot": str(snap.relative_to(workspace)) if snap.is_relative_to(workspace) else str(snap), "expected_video_sha256": esha, "actual_video_sha256": asha, "restored_to": str(restore_to.resolve()) if restore_to else None, "restored_video_sha256": rsha, "restored_audio_verified_count": rest_n, "errors": errs}


def seal_projects_batch(projects: list[Path], workspace: Path, *, apply: bool = False, workers: int = 6, wb_config=None) -> dict:
    import plan_workspace_retention as retention
    workspace = workspace.resolve()
    if apply: retention.assert_idle(workspace)
    wb = wb_config if wb_config is not None else (yaml.safe_load((workspace / "workbench.yaml").read_text(encoding="utf-8")) or {})
    uniq = list(dict.fromkeys(p.resolve() if p.is_absolute() else (workspace / p).resolve() for p in projects))
    gidx, erefs = (build_global_asset_index(workspace), _collect_external_qa_refs(workspace)) if uniq else ({}, set())
    if apply and len(uniq) > 1 and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            res = [f.result() for f in as_completed([pool.submit(seal_project, pr, workspace, global_index=gidx, wb_config=wb, external_refs=erefs, apply=True) for pr in uniq])]
    else: res = [seal_project(pr, workspace, global_index=gidx, wb_config=wb, external_refs=erefs, apply=apply) for pr in uniq]
    res.sort(key=lambda r: r.get("project", "")); ok_r = [r for r in res if r["status"] in {"sealed", "planned"}]; sk_r = [r for r in res if r["status"] not in {"sealed", "planned"}]
    keys = ("mix_history_bytes", "qa_pruned_files", "qa_pruned_bytes", "audio_flac_files", "audio_flac_source_bytes", "audio_bytes_saved", "assets_dehydrated_files", "assets_dehydrated_bytes", "mp4_dehydrated_files", "mp4_dehydrated_bytes", "superseded_mp4_pruned_files", "superseded_mp4_pruned_bytes", "total_logical_bytes_reduced")
    return {"schema": "medical_video_seal_batch/v1", "created_at": stamp(), "mode": "apply" if apply else "dry_run", "workspace": str(workspace), "totals": {"episodes_total": len(uniq), "episodes_eligible": len(ok_r), "episodes_skipped": len(sk_r), "skipped_details": sk_r, **{k: sum(r["summary"].get(k, 0) for r in ok_r) for k in keys}}, "results": res}


def seal_all_published(workspace: Path, *, apply: bool = False, workers: int = 6) -> dict:
    workspace = workspace.resolve(); wb = yaml.safe_load((workspace / "workbench.yaml").read_text(encoding="utf-8")) or {}
    return {k: v for k, v in seal_projects_batch(sorted(_active_map(workspace, wb).keys()), workspace, apply=apply, workers=workers, wb_config=wb).items() if k != "results"}


def storage_report(workspace: Path) -> dict:
    return _fw_build_storage_report(workspace, scan_dirs=COW_SCAN_DIRS, skip_dirs=SKIP_DIRS, schema="medical_video_storage_report/v1", timestamp=stamp())


def cow_dedup(workspace: Path, *, min_size: int = 65536, apply: bool = False) -> dict:
    if sys.platform != "darwin": return {"status": "skipped_unsupported_platform", "platform": sys.platform}
    import plan_workspace_retention as retention
    if apply: retention.assert_idle(workspace.resolve())
    return _fw_cow_dedup_directory(workspace.resolve(), scan_dirs=COW_SCAN_DIRS, skip_dirs=SKIP_DIRS, min_bytes=min_size, apply=apply, schema="medical_video_apfs_cow_dedup/v1", preferred_top_dir="assets", timestamp=stamp())


def prune_work_caches(workspace: Path, *, targets=None, all_completed: bool = False, prune_root_scratch: bool = False, apply: bool = False) -> dict:
    import plan_workspace_retention as retention
    workspace = workspace.resolve()
    if apply: retention.assert_idle(workspace)
    wr, sel, skip = workspace / "work", [], []
    if wr.is_dir():
        if targets:
            for nm in targets:
                if not (c := (wr / nm).resolve()).is_relative_to(wr) or not c.is_dir(): raise ValueError(f"Invalid work target: {nm}")
                sel.append(c)
        elif all_completed:
            for ch in sorted(c for c in wr.iterdir() if c.is_dir() and not c.is_symlink()):
                has_q = any(isinstance(it := (d if isinstance(d := read_json(q), list) else (d.get("episodes") or d.get("items") or d.get("queue") or [])), list) and len(it) > 0 for q in ch.glob("*queue*.json"))
                if ch.name in WORK_PROTECTED_NAMES or ch.name.startswith(WORK_PROTECTED_PREFIXES) or has_q: skip.append(ch.name)
                else: sel.append(ch)
    recs, tf, ta = [], 0, 0
    for rd in sel:
        fc = al = 0
        for dp, dns, fns in os.walk(rd, topdown=False, followlinks=False):
            for fn in fns:
                if not (p := Path(dp) / fn).is_symlink() and p.is_file() and (p.suffix.lower() in WORK_PRUNABLE_MEDIA_EXTS or fn == ".DS_Store"):
                    al += p.lstat().st_blocks * 512; fc += 1
                    if apply: p.unlink()
            for dn in dns:
                sub = Path(dp) / dn
                if sub.is_dir() and not sub.is_symlink():
                    if dn == "__pycache__":
                        sfc, sal = dir_stats(sub); fc += sfc; al += sal
                        if apply: shutil.rmtree(sub)
                    elif apply:
                        try: sub.rmdir()
                        except OSError: pass
        if fc > 0: tf += fc; ta += al; recs.append({"path": str(rd.relative_to(workspace)), "files": fc, "allocated_bytes": al})
    if prune_root_scratch:
        wbt = (workspace / "workbench.yaml").read_text(encoding="utf-8") if (workspace / "workbench.yaml").is_file() else ""
        for rn in ("qa", "out", "tmp", "review"):
            if (rd := workspace / rn).is_dir() and not rd.is_symlink() and f": {rn}" not in wbt and (st := dir_stats(rd))[0] > 0:
                tf += st[0]; ta += st[1]; recs.append({"path": rn, "files": st[0], "allocated_bytes": st[1], "kind": "root_scratch"})
                if apply: shutil.rmtree(rd)
    return {"schema": "medical_video_work_cache_prune/v1", "status": "pruned" if apply else "planned", "created_at": stamp(), "skipped_protected_dirs": skip, "total_files": tf, "total_allocated_bytes": ta, "total_allocated_gib": round(ta / 1024**3, 2), "records": recs}


def clean_dangling_node_modules_symlinks(workspace: Path, *, apply: bool = False) -> dict:
    workspace = workspace.resolve(); found = []
    if (pr := workspace / "productions").is_dir():
        for dp, dns, fns in os.walk(pr, followlinks=False):
            for n in (*dns, *fns):
                if n == "node_modules" and (p := Path(dp) / n).is_symlink() and not p.exists():
                    found.append({"path": str(p.relative_to(workspace)), "broken_target": os.readlink(p)})
                    if apply: p.unlink()
    return {"status": "cleaned" if apply else "planned", "count": len(found), "samples": found[:20]}


def optimize_workspace(workspace: Path, *, keep_latest_deliveries=None, include_retire=True, include_seal=True, include_cow_dedup=True, include_work_prune=False, prune_root_scratch=False, apply=False, output_dir=None) -> dict:
    import plan_workspace_retention as retention
    workspace = workspace.resolve()
    if apply: retention.assert_idle(workspace)
    wb = yaml.safe_load((workspace / "workbench.yaml").read_text(encoding="utf-8")) if (workspace / "workbench.yaml").is_file() else {}
    keep_l = int(((wb or {}).get("delivery_policy") or {}).get("archive_keep_latest", 1)) if keep_latest_deliveries is None else keep_latest_deliveries
    od = (output_dir or workspace / f"work/disk-lifecycle-{time.strftime('%Y%m%d')}").resolve()
    br, bh = storage_report(workspace), retention.check_health(workspace)
    stages = {"dangling_symlinks": clean_dangling_node_modules_symlinks(workspace, apply=apply)}
    rp = retention.plan(workspace, {"protected_projects": []})
    parts = sorted({r["category"] for r in rp["decisions"] if r["category"] in {"node_modules", "render_temporary", "review_frame", "audio", "orphan_take", "superseded_render"} and (r["decision"].startswith("delete") or r.get("target"))})
    if apply and parts:
        od.mkdir(parents=True, exist_ok=True); pg, ag = od / "optimize-retention-plan.json.gz", od / "optimize-retention-apply.json.gz"
        retention.write(pg, rp); retention.apply(pg, ag, parts=set(parts)); stages["retention"] = {"status": "applied", "parts": parts, "summary": retention.read(ag)["summary"]}
    else: stages["retention"] = {"status": "planned" if parts else "clean", "parts": parts, "summary": rp["summary"]}
    logs = [p for d in ((workspace / "work").glob("disk-lifecycle-*") if (workspace / "work").is_dir() else ()) if d.is_dir() for p in sorted(d.rglob("*")) if p.is_file() and not p.is_symlink() and p.suffix in {".json", ".jsonl"} and p.stat().st_size > 2 * 1024 * 1024]
    if apply:
        for p in logs: retention.compress_log_file(p)
    stages["lifecycle_logs"] = {"status": "compressed" if apply else "planned", "files": len(logs)}
    stages["delivery_archives"] = prune_archived_deliveries(workspace, keep_latest=keep_l, apply=apply)
    if include_retire: stages["retire_revisions"] = retire_revisions(workspace, apply=apply)
    if include_seal: stages["seal_published"] = seal_all_published(workspace, apply=apply)
    if include_work_prune or prune_root_scratch: stages["work_caches"] = prune_work_caches(workspace, all_completed=include_work_prune, prune_root_scratch=prune_root_scratch, apply=apply)
    if include_cow_dedup: stages["cow_dedup"] = cow_dedup(workspace, apply=apply)
    ah, ar = (retention.check_health(workspace), storage_report(workspace)) if apply else (bh, br)
    res = {"schema": "medical_video_workspace_optimize/v1", "created_at": stamp(), "mode": "apply" if apply else "dry_run", "workspace": str(workspace), "before": {"logical_gib": br["total_logical_alloc_gib"], "unique_physical_gib": br["total_unique_physical_gib"], "total_files": br["total_files"], "health_status": bh["status"], "findings_count": len(bh["findings"])}, "after": {"logical_gib": ar["total_logical_alloc_gib"], "unique_physical_gib": ar["total_unique_physical_gib"], "total_files": ar["total_files"], "health_status": ah["status"], "findings_count": len(ah["findings"]), "findings": ah["findings"]}, "stages": stages}
    if apply: od.mkdir(parents=True, exist_ok=True); write_json(od / "optimize-receipt.json", res)
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__); sub = ap.add_subparsers(dest="command", required=True)
    for nm, extras in (
        ("seal", (("--project", dict(type=Path, action="append", required=True)), ("--workers", dict(type=int, default=6)), ("--apply", dict(action="store_true")), ("--output", dict(type=Path)))),
        ("hydrate", (("--project", dict(type=Path, required=True)),)),
        ("seal-all", (("--apply", dict(action="store_true")), ("--workers", dict(type=int, default=6)), ("--output", dict(type=Path)))),
        ("retire-revisions", (("--archive", dict(type=Path)), ("--apply", dict(action="store_true")), ("--output", dict(type=Path)))),
        ("prune-delivery-archives", (("--keep-latest", dict(type=int, default=1)), ("--apply", dict(action="store_true")), ("--output", dict(type=Path)))),
        ("pin-delivery", (("--snapshot", dict(type=Path, required=True)), ("--reason", dict(default="published_release")), ("--release-tag", {}), ("--output", dict(type=Path)))),
        ("verify-rollback", (("--snapshot", dict(type=Path, required=True)), ("--restore-to", dict(type=Path)), ("--output", dict(type=Path)))),
        ("cow-dedup", (("--min-size", dict(type=int, default=65536)), ("--apply", dict(action="store_true")), ("--output", dict(type=Path)))),
        ("prune-work", (("--target", dict(action="append")), ("--all-completed", dict(action="store_true")), ("--prune-root-scratch", dict(action="store_true")), ("--apply", dict(action="store_true")), ("--output", dict(type=Path)))),
        ("report", (("--output", dict(type=Path)),)),
        ("optimize", (("--keep-latest-deliveries", dict(type=int)), ("--no-retire", dict(action="store_true")), ("--no-seal", dict(action="store_true")), ("--no-cow-dedup", dict(action="store_true")), ("--include-work-prune", dict(action="store_true")), ("--prune-root-scratch", dict(action="store_true")), ("--apply", dict(action="store_true")), ("--output", dict(type=Path)))),
    ):
        sp = sub.add_parser(nm); sp.add_argument("--workspace", type=Path, required=True)
        for fl, kw in extras: sp.add_argument(fl, **kw)
    a = ap.parse_args(); ws = a.workspace.resolve()
    res = (seal_project(a.project[0], ws, apply=a.apply) if len(a.project) == 1 else seal_projects_batch(a.project, ws, apply=a.apply, workers=a.workers)) if a.command == "seal" else (
        hydrate_project(a.project, ws) if a.command == "hydrate" else (
            seal_all_published(ws, apply=a.apply, workers=a.workers) if a.command == "seal-all" else (
                retire_revisions(ws, archive_path=a.archive, apply=a.apply) if a.command == "retire-revisions" else (
                    prune_archived_deliveries(ws, keep_latest=a.keep_latest, apply=a.apply) if a.command == "prune-delivery-archives" else (
                        pin_delivery_snapshot(ws, a.snapshot, reason=a.reason, release_tag=a.release_tag) if a.command == "pin-delivery" else (
                            verify_delivery_rollback(ws, a.snapshot, restore_to=a.restore_to) if a.command == "verify-rollback" else (
                                cow_dedup(ws, min_size=a.min_size, apply=a.apply) if a.command == "cow-dedup" else (
                                    prune_work_caches(ws, targets=a.target, all_completed=a.all_completed, prune_root_scratch=a.prune_root_scratch, apply=a.apply) if a.command == "prune-work" else (
                                        storage_report(ws) if a.command == "report" else optimize_workspace(ws, keep_latest_deliveries=a.keep_latest_deliveries, include_retire=not a.no_retire, include_seal=not a.no_seal, include_cow_dedup=not a.no_cow_dedup, include_work_prune=a.include_work_prune, prune_root_scratch=a.prune_root_scratch, apply=a.apply))))))))))
    if getattr(a, "output", None): write_json(a.output, res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return int(a.command == "verify-rollback" and res["status"] != "verified")


if __name__ == "__main__":
    sys.exit(main())
