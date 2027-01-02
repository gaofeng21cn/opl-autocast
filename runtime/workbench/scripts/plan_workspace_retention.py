#!/usr/bin/env python3
"""Necessity-first lifecycle plan, verified pruning, and selective lossless retention."""
from __future__ import annotations

import argparse, gzip, hashlib, json, os, re, shutil, time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import yaml

from workbench_core.native_exec import run_compat as _v4_run_cmd

SCHEMA = "medical_video_retention_plan/v2"
FRAME = re.compile(r"^(?:clean-\d+-s\d+-|event-|strip-s\d+-\d+|\d+-s\d+-).*\.(?:png|webp)$")
NUMBERED, STRIP_SOURCE = re.compile(r"^\d+-s\d+-.+\.(?:png|webp)$"), re.compile(r"^strip-s\d+-\d+\.(?:png|webp)$")
EVENT_SIDE = re.compile(r"^event-.+-(?:before|after)\.(?:png|webp)$")
PATH_TOKEN = re.compile(r'[^\s\"\'`<>\[\](){};,，：]+\.(?:png|webp|wav|flac|mp4)')
DERIVED_AUDIO, SKIP, ASSET_LIBRARY_MARKERS = {"foley", "music-raw", "music-prepared", "music-ducked", "premix"}, {".git", "node_modules", "__pycache__", ".venv", ".cache"}, {"assets", "entries", "payloads", "library"}


def stamp(): return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def read(path):
    p = Path(path)
    if p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8") as s: return json.load(s)
    return json.loads(p.read_text(encoding="utf-8"))


def write(path, value):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True); t = p.with_name(p.name + ".tmp")
    if p.suffix == ".gz":
        with gzip.open(t, "wt", encoding="utf-8", compresslevel=6) as s: json.dump(value, s, ensure_ascii=False, indent=2); s.write("\n")
    else: t.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(t, p)


def sha(path, cache=None):
    if cache is not None and path in cache: return cache[path]
    h = hashlib.sha256()
    with path.open("rb") as s:
        for ch in iter(lambda: s.read(1024 * 1024), b""): h.update(ch)
    d = h.hexdigest()
    if cache is not None: cache[path] = d
    return d


def compress_log_file(path: Path) -> Path | None:
    if not path.is_file() or path.suffix == ".gz": return None
    os_, tgt, tmp = sha(path), path.with_name(path.name + ".gz"), path.with_name(path.name + ".gz.tmp")
    try:
        with path.open("rb") as src, gzip.open(tmp, "wb", compresslevel=6) as dst: shutil.copyfileobj(src, dst, length=1024 * 1024)
        v = hashlib.sha256()
        with gzip.open(tmp, "rb") as chk:
            for ch in iter(lambda: chk.read(1024 * 1024), b""): v.update(ch)
        if v.hexdigest() != os_: raise RuntimeError(f"Gzip verification mismatch: {path}")
        st = path.stat(); os.replace(tmp, tgt); os.utime(tgt, ns=(st.st_atime_ns, st.st_mtime_ns)); path.unlink(); return tgt
    finally: tmp.unlink(missing_ok=True)


def leaves(root):
    for d, dns, fns in os.walk(root, followlinks=False):
        dns[:] = [n for n in dns if n not in SKIP and not (Path(d) / n).is_symlink()]
        for n in fns:
            if not (p := Path(d) / n).is_symlink(): yield p


def discover_project_node_modules(workspace, scan_roots=None):
    ws, found = workspace.resolve(), []
    for root in ([Path(r).resolve() for r in scan_roots] if scan_roots else [ws]):
        if not root.exists(): continue
        for d, dns, _ in os.walk(root, followlinks=False):
            cur = Path(d)
            if "node_modules" in dns:
                nm = cur / "node_modules"; dns.remove("node_modules")
                if not nm.is_symlink() and nm.resolve() != (ws / "node_modules").resolve() and (rel := nm.relative_to(ws).parts) and rel[0] not in {".cache", ".venv", ".git"}: found.append(nm)
            dns[:] = [n for n in dns if n not in {".git", "__pycache__", ".venv", ".cache"} and not (cur / n).is_symlink()]
    return sorted(set(found))


def directory_stats(directory):
    fc = sz = al = 0
    for dp, _, fns in os.walk(directory, followlinks=False):
        for fn in fns:
            try: st = (Path(dp) / fn).lstat(); fc += 1; sz += st.st_size; al += st.st_blocks * 512
            except OSError: pass
    return fc, sz, al


def record(path, workspace, sha_cache=None, **fields):
    st = path.stat(); return dict(path=str(path), relative_path=str(path.relative_to(workspace)), size=st.st_size, allocated_bytes=st.st_blocks * 512, mtime_ns=st.st_mtime_ns, sha256=sha(path, sha_cache), **fields)


def confined(path, workspace):
    if not path.is_relative_to(workspace) or path == workspace: raise ValueError(f"Path outside workspace: {path}")
    cur = workspace
    for pt in path.relative_to(workspace).parts:
        cur /= pt
        if cur.is_symlink(): raise ValueError(f"Symlink in action path: {cur}")
    return path


def project_for(path, workspace):
    r = path.relative_to(workspace).parts
    return c if len(r) >= 4 and r[0] == "productions" and ((c := workspace.joinpath(*r[:4])) / "project.json").is_file() else None


def is_render_scratch(path, workspace):
    pts = path.relative_to(workspace).parts
    return bool(pts and pts[0] in {"productions", "out", "work"} and not any(m in pts for m in ASSET_LIBRARY_MARKERS) and any(p.startswith(".render-") and ((pts[i - 1] == "out" if i > 0 else False) or (pts[0] == "productions" and i == 4)) for i, p in enumerate(pts)))


def is_archivable_wav(path, workspace):
    pts = path.relative_to(workspace).parts
    return path.suffix.lower() == ".wav" and bool(pts) and (pts[0] == "work" or (len(pts) >= 2 and pts[0] == "archive" and pts[1] == "deliveries"))


def active_projects(workspace, policy):
    wp = workspace / "workbench.yaml"; cfg = (yaml.safe_load(wp.read_text(encoding="utf-8")) if wp.is_file() else {}) or {}
    return {(workspace / ep["project"]).resolve() for s in (cfg.get("series") or {}).values() for ep in (s.get("episodes") or {}).values() if ep.get("project")}, {(workspace / p).resolve() for p in policy.get("protected_projects", [])}


def semantic_document(path, workspace=None):
    if path.suffix.lower() not in {".md", ".json", ".yaml", ".yml", ".txt"} or path.name in {"preview.json", "storage-compaction.json", "lifecycle-receipt.json", "snapshot.json", "project.json", "revision.json", "mix-receipt.json", "timing-receipt.json", "narration_beats.json", "previous-narration_beats.json", "contact-frames.ffconcat", "motion-audit.json", "pipeline-progress.json", "package.json", "package-lock.json", "kit-lock.json"}: return False
    if path.suffix == ".json" and (any(w in path.name.lower() for w in ("prune", "cleanup", "retention", "compaction", "inventory", "checkpoint", "queue", "build-receipt", "lifecycle", "audio-freshness", "narration-samples", "audio-source-samples", "audio-delivery-binding", "dedup-plan")) or path.name.lower().endswith((".receipt.json", ".motion-audit.json", ".runtime.json"))): return False
    pts = path.relative_to(workspace).parts if workspace and path.is_relative_to(workspace) else path.parts
    return not (any(p.startswith(("disk-lifecycle-", "disk-cleanup-")) for p in pts) or ("segments" in pts and "audio" in pts and path.suffix == ".json") or (pts and pts[0] == "archive"))


def references(files, candidates, workspace):
    if not candidates: return defaultdict(set)
    al, by_p, by_ar, by_aa, cpar = defaultdict(set), defaultdict(set), defaultdict(lambda: defaultdict(set)), defaultdict(lambda: defaultdict(set)), set()
    for p in candidates:
        pr, pa, prl = project_for(p, workspace), str(p.parent), str(p.parent.relative_to(workspace)); cpar.add((pa, prl))
        for nm in ({p.name, p.with_suffix(".webp" if p.suffix == ".png" else ".png").name} if p.suffix in {".png", ".webp"} else {p.name}):
            al[nm].add(p); by_ar[nm][prl].add(p); by_aa[nm][pa].add(p)
            if pr is not None: by_p[(pr, nm)].add(p)
    refs = defaultdict(set)
    for doc in files:
        if not semantic_document(doc, workspace): continue
        try: txt = doc.read_text(encoding="utf-8")
        except (OSError, UnicodeError): continue
        if not (toks := set(PATH_TOKEN.findall(txt))): continue
        dp, drel, dpars, mb = project_for(doc, workspace), str(doc.relative_to(workspace)), [q for q in (workspace, doc.parent, *doc.parent.parents) if q.is_relative_to(workspace)], None
        for rt in toks:
            tok = rt.rstrip(".:"); nm = Path(tok).name; poss = al.get(nm)
            if not poss: continue
            res = {v for q in dpars for x in (Path(os.path.abspath(q / tok)),) for v in (x, x.with_suffix(".png"), x.with_suffix(".webp")) if v in poss}
            if not res and "/" not in tok:
                res = set(by_p.get((dp, nm), ())) if dp is not None else set()
                if not res:
                    if mb is None: mb = {(pa, prl) for pa, prl in cpar if prl in txt or pa in txt}
                    for pa, prl in mb: res |= by_aa[nm].get(pa, set()) | by_ar[nm].get(prl, set())
            for p in res: refs[p].add(drel)
    return refs


def preview_evidence(directory, report, workspace, sha_cache=None):
    ct = directory / Path(report.get("contact_sheet") or "contact.jpg").name
    st = [directory / s["sheet"] for s in report.get("motionStrips", []) if s.get("sheet")]
    return dict(valid=ct.is_file() and bool(st) and all(p.is_file() for p in st), substitutes=[record(p, workspace, sha_cache) for p in (ct, *st) if p.is_file()], exact_rebuild=False)


def plan(workspace, policy, *, project_filter=None):
    ws = workspace.resolve(); scoped = [Path(p).resolve() for p in project_filter] if project_filter else None
    if scoped:
        files = [f for pr in scoped if not confined(pr, ws) is None for f in leaves(pr)]
        doc_files = list(files) + [p for t in ("work", "review", "content", "docs", "deliveries") if (ws / t).is_dir() for p in leaves(ws / t) if semantic_document(p, ws)]
        nm_dirs = discover_project_node_modules(ws, scan_roots=scoped)
    else: files = doc_files = list(leaves(ws)); nm_dirs = discover_project_node_modules(ws)
    active, wip = active_projects(ws, policy); sc: dict = {}
    pfiles = sorted(p for p in files if p.name == "preview.json"); pdirs = {p.parent for p in pfiles}
    frames = {p for p in files if FRAME.fullmatch(p.name) and (p.parent in pdirs or "qa" in p.relative_to(ws).parts or p.relative_to(ws).parts[0] in {"work", "qa", "out"})}
    paud = {p for p in files if p.suffix.lower() in {".wav", ".flac"} and p.relative_to(ws).parts[0] == "productions"}
    awavs, rtmp = {p for p in files if is_archivable_wav(p, ws)}, {p for p in files if is_render_scratch(p, ws)}
    cur_map, sup_mp4 = {}, set()
    for cp in (p for p in files if p.name == "current.json" and p.parent.name == "out"):
        if (pr := project_for(cp, ws)) and cp.parent == pr / "out":
            try:
                cd = read(cp); cm = Path(cd.get("path") or ""); cm = cm.resolve() if cm.is_absolute() else (pr / cm).resolve()
                if cm.is_file() and cd.get("sha256") and sha(cm, sc) == cd["sha256"]:
                    cur_map[pr] = (cp, cm); sup_mp4 |= {x for x in cp.parent.glob("*.mp4") if x.is_file() and not x.is_symlink() and x.resolve() != cm}
            except (OSError, ValueError, TypeError): pass
    nb_map, orphans = {}, set()
    for np_ in (p for p in files if p.name == "narration_beats.json" and p.parent.name == "audio"):
        if (pr := project_for(np_, ws)) and np_.parent == pr / "audio":
            try:
                used = {Path(b["audio"]).stem for b in read(np_).get("beats", []) if isinstance(b, dict) and b.get("audio")}
                if used and (sd := pr / "audio/segments").is_dir():
                    nb_map[pr] = (np_, used); orphans |= {s for s in sd.iterdir() if s.is_file() and not s.is_symlink() and s.suffix.lower() in {".wav", ".flac"} and s.stem not in used}
            except (OSError, ValueError, TypeError): pass
    all_c = frames | paud | awavs | rtmp | sup_mp4 | orphans; refs = references(doc_files, all_c, ws)
    if len(all_c) > 32:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for p, d in zip(list(all_c), pool.map(sha, list(all_c))): sc[p] = d
    decs, groups, handled = [], [], set()
    for pv in pfiles:
        try: data = read(pv)
        except (OSError, ValueError): continue
        pr = project_for(pv, ws) or (Path(data["project"]) if Path(data.get("project") or "").is_absolute() and Path(data["project"]).is_relative_to(ws) else None)
        ev = preview_evidence(pv.parent, data, ws, sc); inps = (data.get("runtime_receipt") or {}).get("inputs", {})
        frz = ev["valid"] and bool(inps.get("score") and inps.get("bundle")) and all(Path(inps[k].get("path", "")).is_file() and sha(Path(inps[k]["path"]), sc) == inps[k].get("sha256") for k in ("score", "bundle"))
        ev.update(source_inputs_match=frz, rebuild_scope="seekable_source_replay_not_historical_png_bytes", source_inputs=[record(Path(inps[k]["path"]), ws, sc) for k in ("score", "bundle") if frz and Path(inps[k]["path"]).is_relative_to(ws)])
        acts = []
        for p in sorted(x for x in pv.parent.iterdir() if x in frames):
            handled.add(p); cited = sorted(refs.get(p, []))
            if cited: act, rsn = "keep_operational", "explicit_issue_reference_exact_container"
            elif not ev["valid"]: act, rsn = "keep_compressed", "summary_incomplete_unique_evidence"
            elif STRIP_SOURCE.fullmatch(p.name) or NUMBERED.fullmatch(p.name): act, rsn = "delete_redundant", "motion_strip_sheet_preserved" if STRIP_SOURCE.fullmatch(p.name) else "contact_and_event_evidence_preserved"
            elif pr in wip: act, rsn = "keep_compressed", "active_independent_repair_evidence"
            elif frz: act, rsn = "delete_rebuildable", "frozen_score_bundle_contact_and_strips_preserved"
            elif EVENT_SIDE.fullmatch(p.name): act, rsn = ("delete_redundant", "historical_event_center_preserved_no_exact_rebuild_claim") if (pv.parent / re.sub(r"-(?:before|after)\.(png|webp)$", r"-at.\1", p.name)).is_file() else ("keep_compressed", "event_center_missing")
            elif p.name.startswith("clean-"):
                mids = {"clean-" + f["file"] for i, f in enumerate(data.get("frames", [])) if i % 6 == 3 or abs(float((f.get("state") or {}).get("progress", -1)) - 0.5) < 0.001}
                act, rsn = ("keep_compressed", "historical_text_free_scene_anchor") if p.name in mids else ("delete_redundant", "historical_scene_midpoint_and_contact_preserved")
            else: act, rsn = "keep_compressed", "clean_or_event_anchor_for_review"
            row = record(p, ws, sc, category="review_frame", decision=act, reason=rsn, preview=str(pv), project=str(pr) if pr else None, references=cited, **({"target": str(p.with_suffix(".webp"))} if act == "keep_compressed" and p.suffix == ".png" else {}))
            decs.append(row); acts.append(row)
        if acts: groups.append(dict(directory=str(pv.parent), preview=record(pv, ws, sc), project=str(pr) if pr else None, evidence=ev, files=len(acts)))
    decs.extend(record(p, ws, sc, category="unbound_review_frame", decision="defer_review", reason="no_preview_binding") for p in sorted(frames - handled))
    recipes = {}
    for rc in (p for p in files if p.name == "mix-receipt.json" and "mix-history" not in p.parts):
        if not (pr := project_for(rc, ws)): continue
        try:
            d, cfg = read(rc), read(pr / "project.json"); fin = pr / cfg.get("audio", "audio.wav")
            v = Path(d.get("voice_source") or pr / cfg.get("voice", "audio/narration-normalized.wav")); v = v if v.is_absolute() else pr / v
            ok = fin.is_file() and d.get("audio_sha256") == sha(fin, sc) and v.is_file() and (not d.get("voice_sha256") or sha(v, sc) == d["voice_sha256"]) and all((s := Path(t.get("resolved_path") or t.get("path") or "") if Path(t.get("resolved_path") or t.get("path") or "").is_absolute() else pr / (t.get("resolved_path") or t.get("path") or "")).is_file() and (not t.get("sha256") or sha(s, sc) == t["sha256"]) for t in (d.get("music_tracks") or []))
            if ok: recipes[pr] = (rc, fin)
        except (ValueError, OSError, TypeError): pass
    for p in sorted(paud):
        if not (pr := project_for(p, ws)): continue
        if p in orphans and not refs.get(p) and pr not in wip:
            rej = False
            try: rej = (read(p.with_suffix(".json")).get("pronunciation_review") or {}).get("status") == "rejected" if p.with_suffix(".json").is_file() else False
            except (OSError, ValueError): pass
            decs.append(record(p, ws, sc, category="orphan_take", decision="delete_rebuildable", reason="rejected_take_not_in_narration_beats" if rej else "unreferenced_take_not_in_narration_beats", project=str(pr), references=[], substitutes=[record(nb_map[pr][0], ws, sc)])); continue
        cited = sorted(refs.get(p, []))
        if p.stem in DERIVED_AUDIO and p.parent == pr / "audio" and pr in recipes and not cited: act, rsn = "delete_rebuildable", "final_mix_and_recipe_sources_verified"
        elif p.suffix == ".flac": act, rsn = "keep_compressed", "lossless_historical_or_source_audio"
        elif "mix-history" in p.relative_to(pr).parts and not cited: act, rsn = "keep_compressed", "prior_mix_history_lossless_flac_restorable"
        elif pr in active or pr in wip: act, rsn = "keep_operational", "active_audio_input_or_explicit_reference"
        else: act, rsn = "keep_compressed", "frozen_revision_source_or_mix_for_restoration"
        decs.append(record(p, ws, sc, category="audio", decision=act, reason=rsn, project=str(pr), references=cited, **({"target": str(p.with_suffix(".flac"))} if act == "keep_compressed" and p.suffix == ".wav" else {}), **({"substitutes": [record(x, ws, sc) for x in recipes[pr]]} if pr in recipes and act.startswith("delete") else {})))
    decs.extend(record(p, ws, sc, category="audio", decision="keep_compressed", reason="archived_delivery_audio_lossless_flac_restorable" if p.relative_to(ws).parts[0] == "archive" else "work_cache_audio_lossless_flac_restorable", target=str(p.with_suffix(".flac")), project=None, references=sorted(refs.get(p, []))) for p in sorted(awavs))
    for p in sorted(sup_mp4):
        pr, cited = project_for(p, ws), sorted(refs.get(p, []))
        decs.append(record(p, ws, sc, category="superseded_render", decision="keep_operational" if (pr in wip or cited) else "delete_rebuildable", reason=("wip_protected_project" if pr in wip else "explicit_reference_to_prior_render") if (pr in wip or cited) else "superseded_by_verified_current_render", project=str(pr), references=cited, **({} if (pr in wip or cited) else {"substitutes": [record(cur_map[pr][0], ws, sc), record(cur_map[pr][1], ws, sc)]})))
    decs.extend(record(p, ws, sc, category="render_temporary", decision="keep_operational" if refs.get(p) else "delete_rebuildable", reason="explicit_reference" if refs.get(p) else "renderer_scratch_not_a_source", references=sorted(refs.get(p, []))) for p in sorted(rtmp))
    for nm in nm_dirs:
        par, lf, pf, (fc, sz, al), pr = nm.parent, nm.parent / "package-lock.json", nm.parent / "package.json", directory_stats(nm), project_for(nm, ws)
        decs.append(dict(path=str(nm), relative_path=str(nm.relative_to(ws)), entry_type="directory", files_count=fc, size=sz, allocated_bytes=al, mtime_ns=nm.stat().st_mtime_ns, category="node_modules", decision="delete_rebuildable" if (lf.is_file() and pf.is_file()) else "defer_review", reason="lockfile_present_shared_deps_or_npm_ci_rebuildable" if (lf.is_file() and pf.is_file()) else "missing_package_lockfile", project=str(pr or par), **({"substitutes": [record(lf, ws, sc), record(pf, ws, sc)], "rebuild_command": "paper_project build (shared_node_deps) or npm ci --no-audit --no-fund"} if (lf.is_file() and pf.is_file()) else {})))
    totals = defaultdict(lambda: {"files": 0, "allocated_bytes": 0})
    for r in decs: k = f"{r['category']}:{r['decision']}"; totals[k]["files"] += 1; totals[k]["allocated_bytes"] += r["allocated_bytes"]
    inv = defaultdict(lambda: {"files": 0, "size": 0, "allocated_bytes": 0})
    for p in files:
        try: s = p.stat(); k = p.relative_to(ws).parts[0]; inv[k]["files"] += 1; inv[k]["size"] += s.st_size; inv[k]["allocated_bytes"] += s.st_blocks * 512
        except OSError: pass
    if nm_dirs: inv["project_node_modules"] = {"directories": len(nm_dirs), "files": sum(r.get("files_count", 0) for r in decs if r["category"] == "node_modules"), "size": sum(r["size"] for r in decs if r["category"] == "node_modules"), "allocated_bytes": sum(r["allocated_bytes"] for r in decs if r["category"] == "node_modules")}
    vfs = os.statvfs(ws)
    return dict(schema=SCHEMA, created_at=stamp(), workspace=str(ws), status="planned", policy=policy, scoped_projects=[str(p) for p in scoped] if scoped else None, protected_projects=sorted(map(str, active | wip)), groups=groups, decisions=decs, summary=dict(totals), inventory=dict(inv), disk_free_bytes=vfs.f_bavail * vfs.f_frsize)


def assert_idle(workspace):
    try: out = _v4_run_cmd(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True).stdout
    except PermissionError: return
    for ln in out.splitlines():
        if str(workspace) not in ln: continue
        try: pid = int(ln.split(None, 1)[0])
        except ValueError: continue
        if pid != os.getpid() and any(t in ln for t in ("preview_local_animation.mjs", "render_local_animation.mjs", "render_javascript_animation.py", "ffmpeg ", "render_narration.py", "npm ci", "npm install", "npm run build", "scripts/build.mjs")):
            raise RuntimeError(f"Active media/build writer: {ln[:240]}")


def apply(plan_path, output, *, parts):
    data = read(plan_path)
    if data.get("schema") != SCHEMA: raise ValueError("Expected necessity-first v2 plan")
    ws = Path(data["workspace"]).resolve(); sel = [r for r in data["decisions"] if r["category"] in parts and (r["decision"].startswith("delete") or r.get("target"))]
    assert_idle(ws)
    if any(r.get("target", "").endswith(".webp") for r in sel) and not shutil.which("cwebp"): raise RuntimeError("Missing cwebp")
    if any(r.get("target", "").endswith(".flac") for r in sel) and not shutil.which("flac"): raise RuntimeError("Missing flac")
    gmap, pe, rnm, cr = {g["preview"]["path"]: g for g in data["groups"]}, {}, (ws / "node_modules").resolve(), (ws / ".cache").resolve()
    for r in sel:
        p = confined(Path(r["path"]), ws)
        if r.get("target"): confined(Path(r["target"]), ws)
        if r["category"] == "node_modules":
            if p.name != "node_modules" or p.resolve() == rnm or p.resolve().is_relative_to(cr) or not r.get("substitutes") or (p.exists() and not p.is_dir()): raise ValueError(f"Invalid node_modules: {p}")
        else:
            pr = project_for(p, ws)
            if (r["category"] == "review_frame" and (not FRAME.fullmatch(p.name) or str(p.parent / "preview.json") != r.get("preview"))) or (r["category"] == "render_temporary" and not is_render_scratch(p, ws)): raise ValueError(f"Invalid candidate: {p}")
            if r["category"] == "audio":
                rp = p.relative_to(ws).parts
                if p.suffix.lower() not in {".wav", ".flac"} or not (rp[0] in {"productions", "work"} or (len(rp) >= 2 and rp[0] == "archive" and rp[1] == "deliveries")): raise ValueError(f"Invalid audio: {p}")
                if r["decision"].startswith("delete") and (pr is None or p.parent != pr / "audio" or p.stem not in DERIVED_AUDIO): raise ValueError(f"Audio source cannot be deleted: {p}")
            if r["category"] == "orphan_take" and (pr is None or p.parent != pr / "audio/segments" or p.suffix.lower() not in {".wav", ".flac"} or not r.get("substitutes")): raise ValueError(f"Invalid orphan_take: {p}")
            if r["category"] == "superseded_render" and (pr is None or p.parent != pr / "out" or p.suffix.lower() != ".mp4" or len(r.get("substitutes") or []) < 2): raise ValueError(f"Invalid superseded_render: {p}")
            if p.exists() and sha(p) != r["sha256"]: raise RuntimeError(f"Changed candidate: {p}")
        if r.get("preview"):
            g = gmap[r["preview"]]
            if r["decision"].startswith("delete") and not g["evidence"]["valid"]: raise ValueError("Missing preserved evidence")
            for it in (g["preview"], *g["evidence"]["substitutes"], *g["evidence"].get("source_inputs", [])): pe[it["path"]] = it
        for it in r.get("substitutes", []): pe[it["path"]] = it
    for it in pe.values():
        if not (p := confined(Path(it["path"]), ws)).is_file() or sha(p) != it["sha256"]: raise RuntimeError(f"Changed substitute: {it['path']}")
    output.parent.mkdir(parents=True, exist_ok=True); journal = (output.with_suffix("") if output.suffix == ".gz" else output).with_suffix(".jsonl")
    recs, gacts = [], defaultdict(list)
    from compact_workspace_media import convert_png, convert_wav, update_mix_snapshot
    def _emit(r, conv=None):
        src = Path(r["path"])
        if conv is None:
            if r["category"] == "node_modules": shutil.rmtree(src); res = {**r, "action": "deleted_directory"}
            else: src.unlink(); res = {**r, "action": "deleted"}
        else:
            cp = src.parent / "storage-compaction.json"; pv = read(cp) if cp.exists() else {"schema": "medical_video_storage_compaction_group/v1", "records": []}
            pv["records"] = [x for x in pv["records"] if x.get("source") != str(src)] + [conv]; pv["necessity_policy"] = "retained_after_necessity_decision"; write(cp, pv)
            if "mix-history" in src.parts and src.suffix == ".wav": update_mix_snapshot(src.parent, {src.name: Path(r["target"]).name})
            src.unlink(); res = {**r, **conv, "action": "lossless_compressed"}
        recs.append(res); gacts[r["preview"]].append(res) if r.get("preview") else None
        jf.write(json.dumps(res, ensure_ascii=False) + "\n"); jf.flush()
    with journal.open("a", encoding="utf-8") as jf:
        for i, r in enumerate(x for x in sel if x["decision"].startswith("delete")):
            if not Path(r["path"]).exists(): recs.append(dict(path=r["path"], action="already_absent")); continue
            if i % 250 == 0: assert_idle(ws)
            _emit(r)
        comp = [r for r in sel if r.get("target") and Path(r["path"]).exists()]
        with ThreadPoolExecutor(max_workers=8) as pool:
            for off in range(0, len(comp), 64):
                assert_idle(ws)
                futs = {pool.submit(lambda row: (convert_png if Path(row["path"]).suffix == ".png" else convert_wav)(dict(source=row["path"], target=row["target"], kind="qa_png" if Path(row["path"]).suffix == ".png" else "audio_retained", allocated_bytes=row["allocated_bytes"], size=row["size"], mtime_ns=row["mtime_ns"])), r): r for r in comp[off:off + 64]}
                for f in as_completed(futs): _emit(futs[f], f.result())
    for pv, acts in gacts.items():
        pp = Path(pv); rep = read(pp)
        mp, rm = {Path(x["path"]).name: Path(x["target"]).name for x in acts if x["action"] == "lossless_compressed"}, {Path(x["path"]).name for x in acts if x["action"] == "deleted"}
        def _tr(v):
            if isinstance(v, list): return [_tr(x) for x in v]
            if isinstance(v, dict):
                o = {k: _tr(x) for k, x in v.items()}
                for k in ("file", "clean_file", "evidence_ref"):
                    if o.get(k) in rm: o.update(file_state="pruned", retention_receipt=str(output))
                return o
            return mp.get(v, v) if isinstance(v, str) else v
        rep = _tr(rep)
        for st in rep.get("motionStrips", []):
            st["frames"] = [mp.get(f, f) for f in st.get("frames", []) if f not in rm]
            if not st["frames"]: st["frames_retained"] = False
        rep.setdefault("storage_lifecycle", []).append(dict(receipt=str(output), deleted_files=len(rm), compressed_files=len(mp), exact_rebuild=gmap[pv]["evidence"]["exact_rebuild"], summary_is_lossy=True, review_states_unchanged=True))
        write(pp, rep); (pp.parent / "contact-frames.ffconcat").unlink(missing_ok=True)
        write(pp.parent / "lifecycle-receipt.json", dict(schema="medical_video_media_lifecycle/v1", plan=str(plan_path), receipt=str(output), actions=acts, substitutes=gmap[pv]["evidence"]["substitutes"]))
    del_by_d = defaultdict(set)
    for x in recs:
        if x["action"] == "deleted": del_by_d[Path(x["path"]).parent].add(x["path"])
    for d, ds in del_by_d.items():
        if (cp := d / "storage-compaction.json").is_file():
            pl = read(cp)
            for e in pl.get("records", []):
                if e.get("source") in ds or e.get("target") in ds: e.update(retention_status="deleted_by_necessity_decision", retention_receipt=str(output))
            write(cp, pl)
    if "render_temporary" in parts:
        for d in sorted({Path(r["path"]).parent for r in sel if r["category"] == "render_temporary"}, key=lambda p: len(p.parts), reverse=True):
            if d.exists() and d.name.startswith(".render-"):
                try: d.rmdir()
                except OSError: pass
    if journal.is_file() and journal.stat().st_size > 256 * 1024: compress_log_file(journal)
    saved = sum(r.get("allocated_bytes", 0) - r.get("target_allocated_bytes", 0) for r in recs if r["action"] in {"deleted", "deleted_directory", "lossless_compressed"})
    vfs = os.statvfs(ws); rcpt = dict(schema="medical_video_retention_apply/v2", created_at=stamp(), plan=str(plan_path), plan_sha256=sha(plan_path), parts=sorted(parts), records=recs, summary=dict(actions=dict(Counter(r["action"] for r in recs)), allocated_bytes_reduced=saved), disk_free_bytes=vfs.f_bavail * vfs.f_frsize)
    write(output, rcpt); print(json.dumps(rcpt["summary"], ensure_ascii=False))


def restore_file(requested):
    data = read(requested.parent / "storage-compaction.json")
    row = next((r for r in data.get("records", []) if str(requested) in {r.get("source"), r.get("target")}), None)
    if row is None or row.get("retention_status") == "deleted_by_necessity_decision": raise ValueError("File unavailable or intentionally retired")
    src, tgt = Path(row["source"]), Path(row["target"])
    if src.exists():
        if sha(src) != row.get("source_sha256"): raise ValueError("Existing source differs")
        return {"source": str(src), "action": "already_restored"}
    if sha(tgt) != row["target_sha256"]: raise ValueError("Compressed bytes changed")
    tmp = src.with_name("." + src.name + ".restore-tmp")
    try:
        if tgt.suffix == ".flac":
            _v4_run_cmd(["flac", "-s", "-d", "--keep-foreign-metadata", "-f", str(tgt), "-o", str(tmp)], check=True)
            if sha(tmp) != row["source_sha256"]: raise ValueError("Restored WAV hash mismatch")
        else:
            from compact_workspace_media import pixel_sha256
            from PIL import Image
            with Image.open(tgt) as im: im.save(tmp, format="PNG")
            if pixel_sha256(tmp) != row["pixel_sha256"]: raise ValueError("Restored RGBA mismatch")
        os.link(tmp, src)
    finally: tmp.unlink(missing_ok=True)
    return {"source": str(src), "compressed": str(tgt), "sha256": sha(src), "action": "restored"}


def check_health(workspace):
    ws = workspace.resolve(); nm_dirs = discover_project_node_modules(ws); nm_al = sum(directory_stats(nm)[2] for nm in nm_dirs)
    active, _ = active_projects(ws, {})
    cnt = defaultdict(int); alc = defaultdict(int)
    for p in leaves(ws):
        try: st = p.stat()
        except OSError: continue
        al, rp = st.st_blocks * 512, p.relative_to(ws).parts
        if is_render_scratch(p, ws): cnt["rs"] += 1; alc["rs"] += al
        elif (NUMBERED.fullmatch(p.name) or STRIP_SOURCE.fullmatch(p.name)) and (p.parent / "preview.json").is_file() and (p.parent / "contact.jpg").is_file() and any(p.parent.glob("strip-s*.jpg")): cnt["fr"] += 1; alc["fr"] += al
        elif p.suffix.lower() == ".wav":
            if rp[0] == "productions" and (pr := project_for(p, ws)):
                k = "mh" if "mix-history" in p.relative_to(pr).parts else ("iw" if pr not in active else None)
                if k: cnt[k] += 1; alc[k] += al
            elif len(rp) >= 2 and rp[0] == "archive" and rp[1] == "deliveries": cnt["aw"] += 1; alc["aw"] += al
            elif rp[0] == "work": cnt["ww"] += 1; alc["ww"] += al
        elif rp[0] == "work" and len(rp) >= 2 and rp[1].startswith("disk-lifecycle-") and p.suffix in {".json", ".jsonl"} and st.st_size > 2 * 1024 * 1024: cnt["lg"] += 1; alc["lg"] += al
    cr = ws / ".cache/node-deps"; pools = [{"fingerprint": c.name, "files": (s := directory_stats(c))[0], "allocated_bytes": s[2]} for c in (sorted(cr.iterdir()) if cr.is_dir() else ()) if c.is_dir() and (c / ".ready.json").is_file()]
    wp = ws / "workbench.yaml"; wb = yaml.safe_load(wp.read_text(encoding="utf-8")) if wp.is_file() else {}
    keep_l = int(((wb or {}).get("delivery_policy") or {}).get("archive_keep_latest", 1))
    vr, inflight = re.compile(r"^v(\d+)$"), set()
    for cur in active:
        if (m := vr.match(cur.name)) and cur.parent.is_dir():
            for sib in cur.parent.iterdir():
                if sib.is_dir() and (sm := vr.match(sib.name)) and int(sm.group(1)) > int(m.group(1)) and (sib / "dist/build-receipt.json").is_file() and not (sib / "out/current.json").is_file(): inflight.add(sib.resolve())
    dang = mis = mis_a = ret_r = ret_a = uns = exc = exc_a = 0
    if (pr_r := ws / "productions").is_dir():
        for dp, dns, fns in os.walk(pr_r, followlinks=False):
            dang += sum(1 for n in (*dns, *fns) if n == "node_modules" and (Path(dp) / n).is_symlink() and not (Path(dp) / n).exists())
        for pj in pr_r.glob("*/*/*/project.json"):
            pr = pj.parent.resolve()
            if (e := pr / "entries").is_dir() and not e.is_symlink(): mis += 1; mis_a += directory_stats(e)[2]
            if pr not in active and pr not in inflight: ret_r += 1; ret_a += directory_stats(pr)[2]
    if wb and wb.get("series"):
        import delivery_layout as dl
        for sid, srow in wb["series"].items():
            for eid, ep in (srow.get("episodes") or {}).items():
                if not ep.get("project"): continue
                pr = (ws / ep["project"]).resolve(); cj = pr / "out/current.json"
                if not cj.is_file() or (pr / "storage-hydration.json").is_file(): continue
                try:
                    loc = dl.locations(ws, sid, eid, config=wb); pv = loc["user"] / "video.mp4"
                    if pv.is_file() and (loc["record"] / "manifest.json").is_file() and read(cj).get("sha256") == sha(pv):
                        if ((pr / "audio.wav").is_file() and (pr / "audio.wav").read_bytes()[:4] == b"RIFF") or ((pr / "audio/mix-history").is_dir() and any((pr / "audio/mix-history").iterdir())): uns += 1
                except (OSError, ValueError, TypeError): pass
    if (ar := ws / "archive/deliveries").is_dir() and keep_l >= 0:
        for sd in (d for d in ar.iterdir() if d.is_dir() and not d.name.startswith("_")):
            for ed in (d for d in sd.iterdir() if d.is_dir()):
                sn = sorted((d for d in ed.iterdir() if d.is_dir()), key=lambda x: x.name)
                for st_d in ((sn[:len(sn) - keep_l] if keep_l > 0 else sn) if len(sn) > keep_l else ()): exc += 1; exc_a += directory_stats(st_d)[2]
    specs = (("project_node_modules_present", len(nm_dirs), nm_al), ("dangling_node_modules_symlinks", dang, 0), ("misplaced_entries_mirrors", mis, mis_a), ("render_scratch_present", cnt["rs"], alc["rs"]), ("redundant_numbered_or_strip_frames", cnt["fr"], alc["fr"]), ("uncompressed_mix_history_wavs", cnt["mh"], alc["mh"]), ("inactive_revision_wavs", cnt["iw"], alc["iw"]), ("archive_delivery_uncompressed_wavs", cnt["aw"], alc["aw"]), ("work_cache_uncompressed_wavs", cnt["ww"], alc["ww"]), ("uncompressed_large_lifecycle_logs", cnt["lg"], alc["lg"]), ("unsealed_published_episodes", uns, 0), ("retired_revisions_present", ret_r, ret_a), ("excess_archived_deliveries", exc, exc_a))
    findings = [{"code": c, "count": n, "allocated_bytes": a} for c, n, a in specs if n]
    vfs = os.statvfs(ws)
    return {"schema": "medical_video_storage_health/v1", "checked_at": stamp(), "workspace": str(ws), "status": "clean" if not findings else "attention_needed", "shared_node_deps_pools": pools, "project_node_modules": {"directories": len(nm_dirs), "allocated_bytes": nm_al}, "dangling_node_modules_symlinks": {"count": dang}, "misplaced_entries_mirrors": {"directories": mis, "allocated_bytes": mis_a}, "render_scratch": {"files": cnt["rs"], "allocated_bytes": alc["rs"]}, "redundant_preview_frames": {"files": cnt["fr"], "allocated_bytes": alc["fr"]}, "uncompressed_mix_history_wavs": {"files": cnt["mh"], "allocated_bytes": alc["mh"]}, "inactive_revision_wavs": {"files": cnt["iw"], "allocated_bytes": alc["iw"]}, "archive_delivery_uncompressed_wavs": {"files": cnt["aw"], "allocated_bytes": alc["aw"]}, "work_cache_uncompressed_wavs": {"files": cnt["ww"], "allocated_bytes": alc["ww"]}, "uncompressed_large_lifecycle_logs": {"files": cnt["lg"], "allocated_bytes": alc["lg"]}, "unsealed_published_episodes": {"count": uns}, "retired_revisions_present": {"directories": ret_r, "allocated_bytes": ret_a}, "excess_archived_deliveries": {"snapshots": exc, "allocated_bytes": exc_a}, "findings": findings, "disk_free_bytes": vfs.f_bavail * vfs.f_frsize}


def main():
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan"); p.add_argument("--workspace", type=Path, required=True); p.add_argument("--policy", type=Path, required=True); p.add_argument("--project", type=Path, action="append"); p.add_argument("--output", type=Path, required=True)
    p = sub.add_parser("apply"); p.add_argument("--plan", type=Path, required=True); p.add_argument("--output", type=Path, required=True); p.add_argument("--parts", nargs="+", choices=["review_frame", "audio", "render_temporary", "node_modules", "orphan_take", "superseded_render"], required=True)
    p = sub.add_parser("restore"); p.add_argument("--path", type=Path, required=True); p.add_argument("--output", type=Path, required=True)
    p = sub.add_parser("check"); p.add_argument("--workspace", type=Path, required=True); p.add_argument("--output", type=Path)
    a = ap.parse_args()
    if a.command == "plan": res = plan(a.workspace.resolve(), read(a.policy), project_filter=a.project); write(a.output, res); print(json.dumps(res["summary"], ensure_ascii=False))
    elif a.command == "restore": res = restore_file(a.path.absolute()); write(a.output, res); print(json.dumps(res, ensure_ascii=False))
    elif a.command == "check":
        res = check_health(a.workspace.resolve())
        if a.output: write(a.output, res)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else: apply(a.plan, a.output, parts=set(a.parts))


if __name__ == "__main__":
    main()
