"""Versioned local element storage; curation and creative approval stay model-owned."""
from __future__ import annotations
import copy, fcntl, hashlib, html, json, os, re, shutil, sys, tempfile, threading
from pathlib import Path
import yaml
from _opl_file_hash import sha256_file
from workbench_core.native_exec import run_compat as _v4_run_cmd

REFERENCE_KEYS = {"prompt_ref", "generation_receipt", "license_evidence", "medical_reference", "evidence_ref", "source_evidence_ref"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
read = lambda path: json.loads(Path(path).read_text())
digest = lambda path: sha256_file(Path(path))


def write(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n"); tmp.replace(path)


def token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value):
        raise ValueError("素材库 ID 仅允许字母、数字、下划线和连字符")
    return value


def is_character_image(asset, path):
    return (asset.get("visual_layer") or "character") == "character" and Path(path).suffix.lower() in IMAGE_SUFFIXES


def within(root, relative):
    root, dest = Path(root).resolve(), (Path(root).resolve() / relative).resolve()
    if not dest.is_relative_to(root) or dest == root: raise ValueError("素材包路径越界")
    return dest


def references(value):
    if isinstance(value, dict):
        for k, v in value.items():
            if k in REFERENCE_KEYS and isinstance(v, str): yield v
            else: yield from references(v)
    elif isinstance(value, list):
        for item in value: yield from references(item)


def map_references(value, mapper):
    if isinstance(value, dict):
        return {k: mapper(v) if k in REFERENCE_KEYS and isinstance(v, str) else map_references(v, mapper) for k, v in value.items()}
    return [map_references(i, mapper) for i in value] if isinstance(value, list) else value


def _archive_unlocked(root, metadata, files):
    identifier, descriptors, sources = token(metadata["id"]), [], []
    for item in files:
        source = Path(item["source"]).resolve() if item.get("source") else None
        rel = item.get("path") or ("files/" + source.name if source else "")
        if not rel: raise ValueError("素材条目缺少相对路径")
        within(root, rel)
        if rel in {"record.json", "library-record.json"}: raise ValueError("素材文件不能覆盖包记录")
        if any(r["path"] == rel for r in descriptors): raise ValueError("素材包内文件路径重复")
        if (source is None or not source.is_file()) and item.get("role") == "sample" and isinstance(item.get("sha256"), str) and isinstance(item.get("bytes"), int):
            descriptors.append({"path": rel, "role": "sample", "sha256": item["sha256"], "bytes": item["bytes"]}); sources.append(None); continue
        if source is None or not source.is_file(): raise FileNotFoundError(source or rel)
        descriptors.append({"path": rel, "role": item.get("role", "payload"), "sha256": digest(source), "bytes": source.stat().st_size}); sources.append(source)
    if not descriptors: return {"id": identifier, "status": "not_archived", "quality_debt": ["没有实际文件"]}
    metadata = {k: v for k, v in metadata.items() if k not in {"schema", "revision"}}
    body = {**metadata, "files": descriptors}
    within(root, metadata.get("entry", descriptors[0]["path"]))
    present = {d["path"] for s, d in zip(sources, descriptors) if s is not None}
    if metadata.get("entry") and metadata["entry"] not in present: raise ValueError("素材入口必须是实际归档的文件")
    revision = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
    dest, record = root / "entries" / identifier / revision, {"schema": "animation_element/v1", **body, "revision": revision}
    if dest.exists():
        if read(dest / "record.json") != record: raise ValueError("同一素材版本存在不同记录，保留原件")
        for _, item in zip(sources, descriptors):
            cand = within(dest, item["path"])
            if cand.is_file():
                if digest(cand) != item["sha256"]: raise ValueError("已有素材包字节已变化")
            elif item.get("role") != "sample": raise FileNotFoundError(cand)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".library-", dir=dest.parent) as tmp:
            staging = Path(tmp) / "package"; staging.mkdir()
            for src, item in zip(sources, descriptors):
                if src is None: continue
                tgt = within(staging, item["path"]); tgt.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, tgt)
                if digest(tgt) != item["sha256"]: raise ValueError("素材复制字节不一致")
            write(staging / "record.json", record); staging.rename(dest)
    cat_path = root / "catalog.json"
    cat = read(cat_path) if cat_path.exists() else {"schema": "animation_element_library/v1", "items": []}
    rel = str((dest / "record.json").relative_to(root))
    if not any(r.get("record") == rel for r in cat["items"]):
        cat["items"].append({"id": identifier, "revision": revision, "record": rel}); write(cat_path, cat)
    return {"id": identifier, "revision": revision, "record": rel, "status": "archived_and_verified"}


def archive(root, metadata, files):
    """Archive under one cross-process lock."""
    root = Path(root).resolve(); root.mkdir(parents=True, exist_ok=True)
    with (root / ".library.lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try: result = _archive_unlocked(root, metadata, files)
        finally: fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    if root.name == "paper-theatre" and root.parent.name == "assets" and (metadata.get("reuse_scope") or {}).get("kind") in {"general", "topic"} and not metadata.get("delivery"):
        ws, cfg_p = root.parent.parent, root.parent.parent / "workbench.yaml"
        if cfg_p.is_file() and (spec := (yaml.safe_load(cfg_p.read_text()) or {}).get("asset_library") or {}) and spec.get("auto_ingest", True) and (ref := spec.get("root") or spec.get("repo")):
            repo = (ws / Path(ref).expanduser()).resolve(); tool = repo / "tools/repository_media.py"
            if tool.is_file():
                try:
                    done = _v4_run_cmd([sys.executable, "-B", str(tool), "reconcile", "--root", str(repo), "--source-library", str(root), "--source-record", str(root / result["record"])], capture_output=True, text=True, timeout=240)
                    result["repository_ingestion"] = json.loads(done.stdout)
                except (OSError, ValueError, TimeoutError) as err:
                    result["repository_ingestion"] = {"status": "blocked", "errors": [type(err).__name__]}
    return result


def ingest_project(workspace, root, project, selected=None, notes=None):
    project = within(workspace, project); cfg = read(project / "project.json")
    manifest = read(within(project, cfg.get("assets", "asset_manifest.json"))); notes = notes or {}
    results, debts, found = [], [], set()
    for asset in manifest.get("assets", []):
        if not (aid := asset.get("asset_id")) or (selected and aid not in selected): continue
        found.add(aid); extra = notes.get(aid, {})
        if not asset.get("path"): debts.append({"asset_id": aid, "detail": "素材没有实际路径"}); continue
        orig = within(project, asset["path"])
        paths, files, unresolved = {asset["path"]: "files/payload" + orig.suffix.lower()}, [{"source": orig, "path": "files/payload" + orig.suffix.lower()}], []
        for i, ref in enumerate(dict.fromkeys(references(asset))):
            if "://" in ref: continue
            ev = (project / ref).resolve()
            if ev.is_relative_to(workspace) and ev.is_file(): paths[ref] = f"evidence/{i}-{ev.name}"; files.append({"source": ev, "path": paths[ref], "role": "evidence"})
            else: unresolved.append(ref)
        stored = map_references(copy.deepcopy(asset), lambda r: paths.get(r, r)); stored["path"] = paths[asset["path"]]
        meta = {"id": extra.get("id") or f"{cfg['series_id']}_{aid}", "title": asset.get("visual_meaning") or aid, "kind": "image", "tags": ["paper_collage", aid], "entry": paths[asset["path"]], "asset": stored, "source": {"project": str(project), "series": cfg["series_id"], "episode": cfg["episode_id"], "asset_id": aid, "original_manifest": asset}, "reuse_scope": {"kind": "unclassified"}, "quality_debt": [], **extra}
        meta["quality_debt"] = list(extra.get("quality_debt", [])) + ["未归档来源: " + r for r in unresolved] + ([] if extra.get("reuse_scope") else ["复用范围尚待策展"])
        try: results.append(archive(root, meta, files))
        except FileNotFoundError as err: debts.append({"asset_id": aid, "detail": str(err)})
    return results, debts + [{"asset_id": m, "detail": "不在当前素材清单中"} for m in set(selected or []) - found]


def register_records(root, path):
    path = Path(path).resolve(); val = read(path)
    results, debts = [], []
    for item in (val.get("records", [val]) if isinstance(val, dict) else val):
        meta = {k: v for k, v in item.items() if k != "files"}
        if not meta.get("id"): debts.append({"detail": "条目缺少可定位 ID", "record": meta}); continue
        try: results.append(archive(root, meta, [{**f, "source": (path.parent / f["source"]).resolve()} for f in item.get("files", [])]))
        except FileNotFoundError as err: debts.append({"id": meta["id"], "detail": str(err)})
    return results, debts


def current_curation(root):
    p = root / "curation.json"; decisions = read(p).get("assets", {}) if p.exists() else {}; ext = {}
    for ident, dec in list(decisions.items()):
        if not (sr := dec.get("external_library_root")): continue
        if sr not in ext:
            try:
                src = read(Path(sr) / "collections/curation.json")
                if not (isinstance(src, dict) and isinstance(src.get("assets"), dict)): raise ValueError("策展登记格式无效")
                ext[sr] = src["assets"]
            except (OSError, ValueError): ext[sr] = None
        oid = dec.get("external_asset_id", ident)
        latest = ext[sr].get(oid, dec) if ext[sr] is not None else None
        if not (isinstance(latest, dict) and isinstance(latest.get("review_boundary", {}), dict)):
            latest = {"status": "needs_rebuild", "reason": "无法读取外库当前策展决定，恢复库后重新取用", "review_boundary": {"motion": "pending", "static": "pending"}}
        decisions[ident] = {**latest, "external_library_root": sr, **({"external_asset_id": oid} if oid != ident else {})}
    return decisions


def save_curation(root, identifier, decision):
    with (root / ".curation.lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            p = root / "curation.json"; cur = read(p) if p.exists() else {"assets": {}}
            cur.setdefault("assets", {})[identifier] = decision; write(p, cur)
        finally: fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def managed_records(root):
    cat, cur, latest, debts = root / "catalog.json", current_curation(root), {}, []
    if cat.exists():
        for row in read(cat).get("items", []):
            rp = within(root, row["record"])
            try:
                rec = read(rp)
                if rec["id"] != row["id"] or rec["revision"] != row["revision"]: raise ValueError("目录与包身份不一致")
                a = cur.get(f"paper:{rec['id']}@{rec['revision']}", {})
                latest[rec["id"]] = {**rec, "curation": a, "effective_review_boundary": a.get("review_boundary", {}), "record": row["record"], "managed": True, "resolved_path": str(within(rp.parent, rec.get("entry", rec["files"][0]["path"])))}
            except (OSError, json.JSONDecodeError, KeyError, IndexError, ValueError) as err:
                debts.append({"record": row["record"], "detail": str(err)})
    return list(latest.values()), debts


def scan_projects(workspace):
    entries, debts, cfg_p = [], [], workspace / "workbench.yaml"
    if not cfg_p.exists(): return entries, [{"detail": "无工作台登记；仍可使用持久素材库"}]
    for sid, ser in (yaml.safe_load(cfg_p.read_text()) or {}).get("series", {}).items():
        for eid, row in ser.get("episodes", {}).items():
            if not row.get("project"): debts.append({"series": sid, "episode": eid, "detail": "单集未登记代码工程"}); continue
            proj = (workspace / row["project"]).resolve()
            if not proj.is_relative_to(workspace): raise ValueError("登记项目路径越界")
            try: manifest = read(proj / read(proj / row.get("entry", "project.json")).get("assets", "asset_manifest.json"))
            except (OSError, json.JSONDecodeError) as err: debts.append({"project": str(proj), "detail": str(err)}); continue
            for item in manifest.get("assets", []):
                if not item.get("path"): debts.append({"project": str(proj), "detail": "素材没有实际路径"}); continue
                entries.append({**item, "id": f"{sid}_{item.get('asset_id', 'unclassified')}", "kind": "image", "series": sid, "episode": eid, "project": str(proj), "managed": False, "resolved_path": str(within(proj, item["path"]))})
    return entries, debts


def reuse(workspace, root, project, identifier, revision=None, asset_id=None):
    ws, proj = Path(workspace).resolve(), within(Path(workspace).resolve(), project)
    with (proj / ".library-use.lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try: return _reuse_unlocked(ws, root, proj, identifier, revision, asset_id)
        finally: fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _reuse_unlocked(workspace, root, project, identifier, revision=None, asset_id=None):
    identifier = token(identifier); records, _ = managed_records(root)
    record = next((i for i in records if i["id"] == identifier), None)
    if revision:
        rp = root / "entries" / identifier / token(revision) / "record.json"
        if not rp.is_file(): return {"status": "not_imported", "quality_debt": ["找不到所选素材版本"]}
        record = {**read(rp), "record": str(rp.relative_to(root))}
    if not record: return {"status": "not_imported", "quality_debt": ["找不到持久素材条目"]}
    assessment = current_curation(root).get(f"paper:{record['id']}@{record['revision']}", {})
    if assessment.get("status") in {"needs_rebuild", "superseded"} or record.get("status") == "reference_only":
        return {"status": "not_imported", "quality_debt": [assessment.get("reason", "该原件仅作参考，请选替代部件或新创")]}
    scope, cfg = record.get("reuse_scope", {}), read(project / "project.json")
    if scope.get("kind") == "author":
        from workbench_config import load_author_profile
        if load_author_profile(root=workspace, series_id=cfg["series_id"])[1].get("profile_id") != scope.get("id"):
            return {"status": "not_imported", "quality_debt": ["作者身份与资产复用范围不一致"]}
    source = within(root, record["record"]).parent
    rel_dir = Path("src/library" if record.get("kind") in {"code_component", "motion_recipe"} else "assets/library") / identifier / record["revision"]
    dest = within(project, rel_dir); asset, bundle = copy.deepcopy(record.get("asset")), copy.deepcopy(record.get("asset_bundle") or [])
    if not asset and not bundle and record.get("kind") in {"image", "transparent_subject", "medical_cutout", "environment", "environment_plate"} and Path(record.get("entry", "")).suffix.lower() in IMAGE_SUFFIXES:
        asset = {"asset_id": identifier, "path": record["entry"], "source_type": (record.get("source") or {}).get("kind", "registered_original"), "visual_meaning": record.get("title", identifier), "content_bounds": record.get("content_bounds"), "content_bounds_format": record.get("content_bounds_format"), "registration": record.get("registration"), "medical": record.get("medical_review") not in (None, "not_applicable"), "visual_review": {"status": "source_scope_only", "original_review": copy.deepcopy(record.get("review", {}))}}
    assets = bundle or ([asset] if asset else [])
    man_path = project / cfg.get("assets", "asset_manifest.json"); manifest = read(man_path) if assets else None
    new_id = token(asset_id or identifier) if assets else None
    planned, payload_paths = [], {i["path"] for i in record["files"]}
    for part in assets:
        pp, pid = (part["path"] if bundle else record["entry"]), new_id
        if bundle:
            rp_id = token(part["asset_id"])
            pid = token(new_id + rp_id[len(identifier):]) if rp_id.startswith(identifier + "_") else (token(new_id + "__" + rp_id) if rp_id != identifier else new_id)
        if is_character_image(part, pp):
            if record.get("human_scale"): part.setdefault("human_scale", copy.deepcopy(record["human_scale"]))
        else: part.pop("human_scale", None)
        if pp not in payload_paths: raise ValueError("分层素材缺少已保管的独立文件")
        if any(i["asset_id"] == pid for i in planned): raise ValueError("分层素材 ID 重复")
        ex = next((r for r in manifest["assets"] if r["asset_id"] == pid), None)
        if ex and (ex.get("library_ref") != record["record"] or ex.get("path") != str(rel_dir / pp)): raise ValueError("目标素材 ID 已存在，保留原素材；请使用新 ID")
        planned.append({"asset_id": pid, "path": pp, "asset": part, "existing": ex})
    planned_paths = {p["path"] for p in planned}
    for pass_copy in (False, True):
        for item in record["files"]:
            orig, tgt = within(source, item["path"]), within(dest, item["path"])
            if item.get("role") == "sample" and item["path"] not in planned_paths and not orig.is_file(): continue
            if not pass_copy:
                if digest(orig) != item["sha256"]: raise ValueError("素材库字节已变化，不能继续复用")
                if tgt.exists() and digest(tgt) != item["sha256"]: raise ValueError("目标目录有不同字节，不覆盖")
            else:
                tgt.parent.mkdir(parents=True, exist_ok=True)
                if not tgt.exists(): shutil.copy2(orig, tgt)
                tgt.chmod(tgt.stat().st_mode | 0o200)
                if digest(tgt) != item["sha256"]: raise ValueError("复用复制字节不一致")
    write(dest / "library-record.json", {k: v for k, v in record.items() if k != "resolved_path"})
    changed = False
    for part in planned:
        if part["existing"]: continue
        a = map_references(part["asset"], lambda r: str(rel_dir / r) if (source / r).is_file() else r)
        a.update({"asset_id": part["asset_id"], "path": str(rel_dir / part["path"]), "source_type": "reviewed_library", "library_ref": record["record"], "original_source_type": part["asset"].get("source_type"), "source_review": copy.deepcopy(a.get("visual_review", {})), "status": "pending_review", "visual_review": {"status": "pending"}})
        a.setdefault("visual_meaning", record.get("title", identifier))
        a.setdefault("must_not_imply", "资产原件只用于当前画面中的普通纸件或人物；不是真实患者影像、诊断或作者医生，当前镜头仍需复核语义、尺度、接触和遮挡。")
        if Path(part["path"]).suffix.lower() not in IMAGE_SUFFIXES: a.setdefault("medical", False); a.setdefault("requires_alpha", False)
        if a.get("medical"): a["medical_review"] = {"status": "pending"}
        manifest["assets"].append(a); changed = True
    if changed: write(man_path, manifest)
    u_path = root / "uses.json"; usage = read(u_path) if u_path.exists() else {"schema": "animation_element_uses/v1", "uses": []}
    use = {"id": identifier, "revision": record["revision"], "project": str(project.relative_to(workspace)), "series": cfg["series_id"], "episode": cfg["episode_id"], "asset_id": new_id, "directory": str(dest.relative_to(workspace))}
    if use not in usage["uses"]: usage["uses"].append(use); write(u_path, usage)
    s_exp = {p["asset_id"]: p["asset"]["human_scale"] for p in planned if p["asset"].get("human_scale")}
    s_act = {p["asset_id"]: p.get("human_scale") for p in read(man_path).get("assets", [])} if s_exp else {}
    return {"status": "copied_and_verified", "id": identifier, "revision": record["revision"], "human_scale_readback": {"status": ("preserved" if all(s_act.get(k) == v for k, v in s_exp.items()) else "diagnostic") if s_exp else "not_applicable", "checked_assets": sorted(s_exp)}, "directory": str(dest), "entry": str(dest / record.get("entry", record["files"][0]["path"])), "asset_id": new_id, "review": "evaluate_in_current_shot", "curation": assessment, "effective_review_boundary": assessment.get("review_boundary", {}), "imported_assets": [{"asset_id": p["asset_id"], "path": str(rel_dir / p["path"])} for p in planned], "assembly": record.get("assembly"), "quality_debt": record.get("quality_debt", []), "dependencies": record.get("dependencies", [])}


def board(root, records):
    k_lbl = {"image": "透明图像", "environment": "环境板", "code_component": "代码组件", "motion_recipe": "动作方法", "audio": "声音分轨", "music_score": "配乐工程", "brand": "作者品牌"}
    s_lbl = {"general": "通用", "topic": "选题", "series": "系列", "author": "作者", "unclassified": "待归类"}
    cards = []
    for item in records:
        pkg = within(root, item["record"]).parent; path = within(pkg, item.get("entry", item["files"][0]["path"])); src = str(path.relative_to(root))
        poster = next((f["path"] for f in item["files"] if f["role"] == "poster"), None)
        sample = next((f["path"] for f in item["files"] if f["role"] == "sample"), None)
        if path.suffix.lower() in IMAGE_SUFFIXES: media = f'<div class="image"><img loading="lazy" src="{html.escape(src)}" alt=""></div>'
        elif sample and Path(sample).suffix.lower() in {".mp4", ".webm"}:
            poster_attr = f' poster="{html.escape(str((pkg / poster).relative_to(root)))}"' if poster else ""
            media = f'<video controls muted playsinline preload="none"{poster_attr} src="{html.escape(str((pkg / sample).relative_to(root)))}"></video>'
        elif path.suffix.lower() in {".wav", ".mp3", ".flac", ".m4a", ".ogg"}: media = f'<audio controls preload="none" src="{html.escape(src)}"></audio>'
        elif poster: media = f'<div class="image"><img loading="lazy" src="{html.escape(str((pkg / poster).relative_to(root)))}" alt=""></div>'
        else: media = ""
        sk = item.get("reuse_scope", {}).get("kind", "unclassified")
        st = {"approved_direct_use": "原件视觉已查", "pending_review": "素材待审"}.get(item.get("asset", {}).get("status") or item.get("review_status", "待审"), item.get("asset", {}).get("status") or item.get("review_status", "待审"))
        if item.get("asset", {}).get("medical") and item["asset"].get("medical_review", {}).get("status") != "passed": st += " · 医学待审"
        cards.append(f'<article data-search="{html.escape(json.dumps(item, ensure_ascii=False).lower(), quote=True)}" data-kind="{html.escape(item.get("kind", "unclassified"))}" data-scope="{html.escape(sk)}">{media}<h2>{html.escape(item.get("title", item["id"]))}</h2><div class="meta">{html.escape(k_lbl.get(item.get("kind"), item.get("kind", "待归类")))} · {s_lbl.get(sk, sk)} · {html.escape(st)}</div><p>{html.escape(item.get("usage_notes", ""))}</p><code>{html.escape(item["id"])}<br>{html.escape(item["revision"])}</code><nav><a href="{html.escape(src)}">原文件</a><a href="{html.escape(item["record"])}">来源与版本</a></nav></article>')
    opts = "".join(f'<option value="{html.escape(k)}">{html.escape(k_lbl.get(k, k))}</option>' for k in sorted({i.get("kind", "unclassified") for i in records}))
    page = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>纸剧场素材库</title>'
            '<style>*{box-sizing:border-box}body{margin:0;font:15px system-ui;color:#25292b;background:#f1f3f3}header{padding:20px 24px;background:#fff;border-bottom:1px solid #ccd2d2}h1{margin:0 0 14px;font-size:23px}form{display:flex;flex-wrap:wrap;gap:10px;align-items:center}input,select{font:inherit;padding:8px;border:1px solid #a5b0b0;border-radius:4px}input{min-width:200px;flex:1}main{padding:20px 24px;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:16px}article{border:1px solid #ccd2d2;border-radius:6px;padding:14px;background:#fff;min-width:0}article[hidden]{display:none}.image,video{width:100%;aspect-ratio:4/3;display:block;overflow:hidden;background:#e4e9e8}.image{display:grid;place-items:center}.image img{width:100%;height:100%;object-fit:contain}audio{width:100%}.meta{color:#535b60;font-size:13px}code{display:block;font-size:12px;overflow-wrap:anywhere}nav{display:flex;gap:20px;margin-top:12px}a{color:#196363}</style>'
            '<header><h1>纸剧场素材库</h1><form onsubmit="return false"><input id="query" type="search" aria-label="检索素材" placeholder="检索素材"><select id="kind"><option value="">全部类型</option>' + opts +
            '</select><select id="scope"><option value="">全部范围</option><option value="general">通用</option><option value="topic">选题</option><option value="series">系列</option><option value="author">作者</option></select><select id="matte"><option value="">透明格</option><option value="#f4f5f5">浅底</option><option value="#303437">深底</option><option value="#b6c8d6">彩底</option></select><output id="count"></output></form></header><main>' + "".join(cards) +
            '</main><script>const cards=[...document.querySelectorAll("article")],q=document.querySelector("#query"),k=document.querySelector("#kind"),s=document.querySelector("#scope");function f(){let n=0;for(const c of cards){c.hidden=!(c.dataset.search.includes(q.value.toLowerCase())&&(!k.value||k.value===c.dataset.kind)&&(!s.value||s.value===c.dataset.scope));if(!c.hidden)n++}document.querySelector("#count").textContent=n+" 项"}q.oninput=k.onchange=s.onchange=f;document.querySelector("#matte").onchange=e=>{for(const b of document.querySelectorAll(".image"))b.style.backgroundColor=e.target.value||""};f();</script></html>')
    (root / "index.html").write_text(page)


def run(args):
    ws, root = args.workspace.resolve(), args.workspace.resolve() / "assets/paper-theatre"
    actions, debts = [], []
    if getattr(args, "ingest_project", False):
        if not args.project: raise ValueError("归档需选择实际 --project")
        actions, debts = ingest_project(ws, root, args.project, getattr(args, "asset_id", None), read(args.notes) if getattr(args, "notes", None) else {})
    elif getattr(args, "register", None): actions, debts = register_records(root, args.register.resolve())
    elif getattr(args, "use", None):
        if not args.project: raise ValueError("复用需选择实际 --project")
        sel = getattr(args, "asset_id", None) or []
        actions = [reuse(ws, root, args.project, args.use, getattr(args, "revision", None), sel[0] if sel else None)]
    managed, m_debts = managed_records(root); live, l_debts = scan_projects(ws)
    s_keys = {(i.get("source", {}).get("project"), i.get("source", {}).get("asset_id")) for i in managed}
    all_e = managed + [i for i in live if (i["project"], i.get("asset_id")) not in s_keys]
    if getattr(args, "refresh", False) or getattr(args, "ingest_project", False) or getattr(args, "register", None):
        write(root / "index.json", {"schema": "animation_element_index/v1", "assets": all_e, "quality_debt": m_debts + l_debts}); board(root, managed)
    q, kind, scope = (getattr(args, "query", None) or "").lower(), getattr(args, "kind", None), getattr(args, "scope", None)
    matches = [i for i in all_e if (not q or q in json.dumps(i, ensure_ascii=False).lower()) and (not kind or i.get("kind") == kind) and (not scope or i.get("reuse_scope", {}).get("kind") == scope) and i.get("curation", {}).get("status") not in {"needs_rebuild", "superseded"} and i.get("status") != "reference_only"]
    matched_count, mutating = len(matches), bool(getattr(args, "ingest_project", False) or getattr(args, "register", None) or getattr(args, "use", None))
    if mutating and not q:
        touched = {(i.get("id"), i.get("revision")) for i in actions}
        matches = [i for i in matches if (i.get("id"), i.get("revision")) in touched]
    all_debts = debts + m_debts + l_debts + [d for a in actions for d in a.get("quality_debt", [])]
    return {"status": "completed_with_quality_debt" if all_debts else "completed", "count": len(matches), "matched_count": matched_count, "response_scope": "current_actions" if mutating and not q else "query", "managed_count": len(managed), "assets": matches, "actions": actions, "catalog": str(root / "catalog.json"), "index": str(root / "index.json"), "board": str(root / "index.html"), "quality_debt": all_debts}
