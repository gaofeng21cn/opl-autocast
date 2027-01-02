#!/usr/bin/env python3
"""One local project entry: existing creative code remains the director's source."""
from __future__ import annotations

import argparse, hashlib, html, json, os, re, shutil, sys, tempfile, time, uuid
from pathlib import Path
import yaml

from _opl_file_hash import sha256_file
from build_release_packages import platform_text
from delivery_layout import install, locations
from render_javascript_animation import renderer_selection_report
from scene_scale_contract import default_scale_contract, fresh_contract_for_manifest
from workbench_config import load_author_profile
from workbench_core.native_exec import DEVNULL_SENTINEL as _V4_DEVNULL, NativeCommandError as _V4_cmd_err, PIPE_SENTINEL as _V4_PIPE, run_compat as _v4_run_cmd

BUNDLE = Path(__file__).resolve().parents[1]
_STYLE_PROFILE_DEF = "runtime/engines/papercut_theatre/engine.manifest.json"


class UniqueStoryKeyLoader(yaml.SafeLoader):
    """Reject ambiguous story mappings rather than silently discarding a key."""


def _unique_story_mapping(loader, node, deep=False):
    loader.flatten_mapping(node); out = {}
    for kn, vn in node.value:
        k = loader.construct_object(kn, deep=deep)
        if k in out: raise yaml.constructor.ConstructorError(None, None, "duplicate mapping key", kn.start_mark)
        out[k] = loader.construct_object(vn, deep=deep)
    return out


UniqueStoryKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_story_mapping)


def read(p): return json.loads(Path(p).read_text())
def sha(p): return sha256_file(Path(p))
def stamp(): return time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex


def save(p, v):
    p = Path(p); p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try: tmp.write_text(json.dumps(v, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"); os.replace(tmp, p)
    finally: tmp.unlink(missing_ok=True)


def safe_id(s):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", s): raise ValueError("ID 仅允许字母、数字、下划线和连字符")
    return s


def resolve_project_output(project_dir: Path, raw_output: Path, workspace: Path | None = None) -> Path:
    if raw_output.is_absolute(): return raw_output.resolve()
    return ((workspace.resolve() if workspace else Path.cwd()) / raw_output).resolve() if (raw_output.parts and raw_output.parts[0] in ("productions", "work", "publish", "deliveries", "tmp")) else (project_dir / raw_output).resolve()


def story_source_for(workspace: Path, series_id: str, episode_id: str, *, workbench_data=None) -> dict:
    data = workbench_data if workbench_data is not None else yaml.safe_load((workspace / "workbench.yaml").read_text()) or {}
    ss = Path(((data.get("series") or {}).get(series_id) or {}).get("content_root", f"content/{series_id}")) / "episode_stories.yaml"
    sp, status, ptr = workspace / ss, "pending_series_story_bible", None
    if sp.is_file():
        try:
            eps = (yaml.load(sp.read_text(encoding="utf-8"), Loader=UniqueStoryKeyLoader) or {}).get("episodes")
            if isinstance(eps, list):
                m = [(i, x) for i, x in enumerate(eps) if isinstance(x, dict) and x.get("id") == episode_id]
                status, ptr = ("pending_duplicate_episode_story", None) if len(m) > 1 else (("pending_episode_story_missing", None) if not m else (("pending_invalid_episode_story", None) if not any(v for k, v in m[0][1].items() if k != "id") else ("ready", f"#/episodes/{m[0][0]}")))
            elif isinstance(eps, dict):
                e = eps.get(episode_id)
                status, ptr = ("pending_episode_story_missing", None) if episode_id not in eps else (("pending_invalid_episode_story", None) if not isinstance(e, dict) or e.get("id", episode_id) != episode_id or not any(v for k, v in e.items() if k != "id") else ("ready", f"#/episodes/{episode_id.replace('~', '~0').replace('/', '~1')}"))
            else: status = "pending_invalid_series_story_bible"
        except (OSError, UnicodeError, TypeError, yaml.YAMLError): status = "pending_invalid_series_story_bible"
    return {"schema": "paper_theatre_story_source/v1", "series_stories": ss.as_posix(), "series_episode_pointer": ptr, "series_episode_id": episode_id, "episode_story": "preproduction/02_单集故事.md", "required": True, "status": status, "evidence": "episode_identity_location_only; story_content_review_pending"}


def clone_or_copy(src, dst):
    sp, dp = Path(src), Path(dst)
    if sys.platform == "darwin" and not sp.is_symlink():
        try:
            import ctypes
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib"); cf = lib.clonefile
            cf.argtypes, cf.restype = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_int
            if dp.exists() or dp.is_symlink(): dp.unlink()
            if cf(os.fsencode(sp), os.fsencode(dp), 0) == 0: return str(dp)
        except OSError: pass
    return shutil.copy2(sp, dp)


def run(cmd, cwd, workspace, *, extra_env=None):
    _v4_run_cmd([str(x) for x in cmd], cwd=cwd, check=True, env={**os.environ, "MED_AUTOCAST_WORKSPACE_ROOT": str(workspace), "PYTHONDONTWRITEBYTECODE": "1", **(extra_env or {})})


def get_project(a, *, auto_hydrate: bool = True):
    if not a.project: raise ValueError("需要 --project 指向明确单集目录")
    p = a.project.resolve(); cfg = read(p / "project.json")
    if cfg.get("schema") != "paper_project/v1": raise ValueError("不是已登记的纸剧场项目")
    if auto_hydrate and (p / "storage-hydration.json").is_file():
        import project_lifecycle
        project_lifecycle.hydrate_project(p, a.workspace)
    return p, cfg


def selected_visual_format(workspace, series_id):
    data = yaml.safe_load((workspace / "workbench.yaml").read_text()) or {}
    v = load_author_profile(root=workspace, series_id=series_id if series_id in data.get("series", {}) else None)[1].get("visual_format", {})
    return v if isinstance(v, dict) else {}


def project_style_selection(project, config):
    st = read(project / config.get("score", "score.json")).get("style", {})
    st = st if isinstance(st, dict) else {}
    return {"style_id": st.get("styleId") or st.get("style_id") or config.get("style_id") or "papercut_theatre", "renderer_id": st.get("renderer") or config.get("renderer_id") or "canvas2d", "style_profile_ref": st.get("styleProfileRef") or st.get("style_profile_ref") or config.get("style_profile_ref") or _STYLE_PROFILE_DEF}


def enforce_anti_ppt_if_papercut(project: Path, style_selection: dict, *, allow_legacy: bool = False) -> dict | None:
    if not str(style_selection.get("style_id") or "").startswith("papercut_theatre") or allow_legacy or os.environ.get("AUTOCAST_ALLOW_LEGACY_PPT") == "1": return None
    import anti_ppt_gate
    rep = anti_ppt_gate.audit_project_anti_ppt(project)
    if not rep["ok"]: raise ValueError(f"反 PPT 导演/分镜硬门禁拦截 ({len(rep.get('violations', []))} 项违规): " + "; ".join(f"[{v['code']}] {v['message']}" for v in rep.get("violations", [])[:6]))
    return rep


def register(workspace, p, c):
    path = workspace / "workbench.yaml"; data = yaml.safe_load(path.read_text())
    row = data.setdefault("series", {}).setdefault(c["series_id"], {"title": c["series_id"], "production_root": str(p.parent.relative_to(workspace)), "content_root": f"content/{c['series_id']}", "publish_root": f"publish/{c['series_id']}", "episode_count": 0, "status": "paper_theatre_in_progress"})
    row.setdefault("episodes", {})[c["episode_id"]] = {"project": str(p.relative_to(workspace)), "entry": "project.json"}
    row["episode_count"] = max(row.get("episode_count", 0), len(row["episodes"]))
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def adopt(a):
    p = a.project.resolve(); safe_id(a.series); safe_id(a.episode)
    if not p.is_relative_to(a.workspace): raise ValueError("项目登记需位于工作区内")
    if (p / "project.json").exists(): raise ValueError("项目已登记；使用 inspect，保留原描述")
    for f in ("score.json", "asset_manifest.json", "index.html", "package.json"):
        if not (p / f).is_file(): raise ValueError(f"缺少 {f}")
    mp = p / "asset_manifest.json"; man = read(mp)
    if "scale_contract" not in man: man["scale_contract"] = fresh_contract_for_manifest(man); save(mp, man)
    score = read(p / "score.json"); ss = score.get("style", {}) if isinstance(score.get("style"), dict) else {}; vis = selected_visual_format(a.workspace, a.series)
    sid = getattr(a, "style_id", None) or ss.get("styleId") or ss.get("style_id") or vis.get("style_id") or "papercut_theatre"
    rid = getattr(a, "renderer", None) or ss.get("renderer") or vis.get("renderer") or "canvas2d"
    spr = getattr(a, "style_profile_ref", None) or ss.get("styleProfileRef") or ss.get("style_profile_ref") or vis.get("style_profile_ref") or _STYLE_PROFILE_DEF
    score["style"] = {**ss, "styleId": sid, "renderer": rid, "styleProfileRef": spr}; save(p / "score.json", score)
    nar = p / "preproduction/narration.json"; beats = read(nar).get("beats", []) if nar.exists() else []
    c = {
        "schema": "paper_project/v1", "storage_profile": {"policy": "necessity_first", "build_deps": "shared_lockfile_pool", "review_frames": "lossless_selected_evidence", "numbered_frames": "findings_only_contact_preserved", "strip_sources": "temporary", "mix_intermediates": "temporary", "history_audio": "flac_exact_restore"},
        "series_id": a.series, "episode_id": a.episode, "title": a.title or a.episode, "score": "score.json", "assets": "asset_manifest.json", "narration": "preproduction/narration.json", "voice": "audio/narration-normalized.wav", "audio": "audio.wav", "entry": "index.html",
        "style_id": sid, "renderer_id": rid, "style_profile_ref": spr, "story_source": story_source_for(a.workspace, a.series, a.episode), "scale_contract": {"manifest": "asset_manifest.json", "required_before": "rough_animatic"},
        "beat_shots": {b["id"]: s["id"] for b, s in zip(beats, score["shots"])} if not beats or len(beats) == len(score["shots"]) else {}, "kit_version": read(p / "package.json").get("version", "1.0.0"),
    }
    save(p / "project.json", c)
    if not (no_reg := bool(getattr(a, "no_register", False))): register(a.workspace, p, c)
    return {"project": str(p), "registered": not no_reg, "series": a.series, "episode": a.episode}


def initialize(a):
    p = a.project.resolve(); safe_id(a.series); safe_id(a.episode)
    if not p.is_relative_to(a.workspace): raise ValueError("项目需要位于工作区内")
    if p.exists() and any(p.iterdir()): raise ValueError("init 只接受空目录；已有作品使用 adopt")
    src = a.from_project.resolve() if a.from_project else BUNDLE / "templates/animation/paper_theatre"
    if a.from_project:
        from check_animation_assets import check_assets
        check_assets(src / "asset_manifest.json")
        for asset in read(src / "asset_manifest.json")["assets"]:
            for k in ("path", "prompt_ref", "generation_receipt", "license_evidence", "medical_reference"):
                if asset.get(k) and not (src / asset[k]).resolve().is_relative_to(src): raise ValueError("复制模板需要自包含的素材：" + asset[k])
    p.mkdir(parents=True, exist_ok=True)
    for name in ("src", "scripts", "tests", "compare.html", "kit-lock.json", "README.md", "package.json", "package-lock.json", "tsconfig.json", "index.html", "asset_manifest.json", "score.json", "brand.json", "assets", "preproduction"):
        f = src / name
        if f.is_dir(): shutil.copytree(f, p / name, ignore=shutil.ignore_patterns("node_modules", "__pycache__"), copy_function=clone_or_copy, dirs_exist_ok=True)
        elif f.is_file(): clone_or_copy(f, p / name)
    if not (p / "asset_manifest.json").exists(): save(p / "asset_manifest.json", {"schema": "medical_animation_assets/v1", "scale_contract": default_scale_contract(), "assets": [], "shots": []})
    elif "scale_contract" not in (m := read(p / "asset_manifest.json")): m["scale_contract"] = fresh_contract_for_manifest(m); save(p / "asset_manifest.json", m)
    if not (p / "score.json").exists(): raise ValueError("模板缺少 score.json")
    (p / "preproduction").mkdir(exist_ok=True)
    if a.narration: shutil.copy2(a.narration, p / "preproduction/narration.json")
    wb = yaml.safe_load((a.workspace / "workbench.yaml").read_text())
    prof, author = load_author_profile(root=a.workspace, series_id=a.series if a.series in wb.get("series", {}) else None)
    brand, vis = author.get("brand", {}), (author.get("visual_format", {}) if isinstance(author.get("visual_format"), dict) else {})
    score = read(p / "score.json"); ss = score.get("style", {}) if isinstance(score.get("style"), dict) else {}
    sid = getattr(a, "style_id", None) or ss.get("styleId") or vis.get("style_id") or "papercut_theatre"
    app_sid = ss.get("appliedStyleId") or ss.get("applied_style_id") or ("paper_collage" if sid == "paper_collage" else None)
    score["style"] = {**ss, "styleId": sid, "renderer": getattr(a, "renderer", None) or ss.get("renderer") or vis.get("renderer") or "canvas2d", "styleProfileRef": getattr(a, "style_profile_ref", None) or ss.get("styleProfileRef") or vis.get("style_profile_ref") or _STYLE_PROFILE_DEF}
    if app_sid: score["style"]["appliedStyleId"] = app_sid
    else: score["style"].pop("appliedStyleId", None); score["style"].pop("applied_style_id", None)
    if a.narration and not a.from_project and (nb := read(p / "preproduction/narration.json").get("beats", [])) and len(nb) != len(score.get("shots", [])):
        score.update(shots=[{"id": f"S{i:02d}", "title": b.get("title", f"Shot {i}"), "start": float((i - 1) * 8), "end": float(i * 8), "events": {f"s{i:02d}_reveal": 1.2}} for i, b in enumerate(nb, 1)], duration=float(len(nb) * 8), sounds=[])
    save(p / "score.json", score)
    save(p / "brand.json", {"profile": str(prof), "text": brand.get("overlay_text", ""), "ink": "#254a48", "accent": "#b55243", "paper": "#f5eddc", "enabled": brand.get("enabled", bool(brand.get("overlay_text")))})
    return adopt(a)


def inspect(a):
    p, c = get_project(a, auto_hydrate=False); sc, man = read(p / c["score"]), read(p / c["assets"])
    return {"project": str(p), "series": c["series_id"], "episode": c["episode_id"], "shots": [s["id"] for s in sc["shots"]], "assets": len(man["assets"]), "duration": sc["duration"], "kit_version": c["kit_version"], **project_style_selection(p, c), "voice_exists": (p / c["voice"]).exists(), "mix_exists": (p / c["audio"]).exists(), "latest_render": read(p / "out/current.json") if (p / "out/current.json").exists() else None, "commands": ["revise", "assets", "library", "narrate", "retime", "align", "captions", "build", "preview", "mix", "render", "package", "prune"]}


def build(a):
    from first_draft_preflight import interaction_source, preflight
    from shared_node_deps import build_env_for_project
    p, c = get_project(a); enforce_anti_ppt_if_papercut(p, project_style_selection(p, c), allow_legacy=bool(getattr(a, "allow_legacy_ppt", False)))
    if (read(p / c["assets"]).get("scale_contract") or {}).get("enforcement") == "required" and preflight(p, scan_interactions=False).get("status") == "blocked":
        raise ValueError("scale_contract 未完成：先完成真实人物标定与同场试装，再 build")
    benv, pool = build_env_for_project(p, a.workspace); run(["npm", "run", "build"], p, a.workspace, extra_env=benv)
    inputs = {str(f.relative_to(p)): sha(f) for fl in ("src", "scripts") for f in sorted((p / fl).rglob("*")) if f.is_file() and "__pycache__" not in f.parts}
    for it in read(p / c["assets"]).get("assets", []):
        if not (p / it["path"]).is_file(): raise ValueError("素材不存在：" + it["path"])
        inputs[it["path"]] = sha(p / it["path"])
    for f in ("score.json", "asset_manifest.json", "brand.json", "package-lock.json", "index.html", "preproduction/storyboard.json"):
        if (p / f).exists(): inputs[f] = sha(p / f)
    save(p / "dist/build-receipt.json", {"inputs": inputs, "bundle_sha256": sha(p / "dist/film.js"), "shared_deps_fingerprint": pool["fingerprint"]})
    return {"status": "built", "project": str(p), "entry": c["entry"], "shared_deps_fingerprint": pool["fingerprint"], "interaction_source": interaction_source(p, pool["node_modules"] / "typescript/lib/typescript.js")}


def revise(a):
    src, tgt = a.from_project.resolve(), a.project.resolve()
    if not src.is_relative_to(a.workspace) or not tgt.is_relative_to(a.workspace): raise ValueError("修订源与目标须位于当前工作区")
    if tgt.exists(): raise ValueError("修订目标已存在")
    cfg = read(src / "project.json")
    def _ign(d, names):
        rel = Path(d).relative_to(src); om = {n for n in names if n in {"node_modules", "__pycache__"}}
        if rel == Path("."): om |= set(names) & {"out", "qa", "dist", "history", "work", "entries"}
        if rel == Path("audio"): om |= {n for n in names if n == "mix-history" or Path(n).stem in {"foley", "premix", "music-raw", "music-prepared", "music-ducked"}}
        return om
    shutil.copytree(src, tgt, ignore=_ign, copy_function=clone_or_copy)
    if (tgt / "storage-hydration.json").is_file():
        import project_lifecycle
        project_lifecycle.hydrate_project(tgt, a.workspace)
    ref_kit = False
    if getattr(a, "refresh_kit", False) and (ks := BUNDLE / "templates/animation/paper_theatre/src/kit").is_dir():
        kd = tgt / "src/kit"; kd.mkdir(parents=True, exist_ok=True)
        for it in ks.glob("*.ts"): shutil.copy2(it, kd / it.name)
        ref_kit = True
    if (src / "qa/asset-reviews").is_dir(): shutil.copytree(src / "qa/asset-reviews", tgt / "qa/asset-reviews", copy_function=clone_or_copy)
    for n in ("project.json", cfg["narration"], cfg["score"]):
        if (tgt / n).is_file() and os.path.samefile(src / n, tgt / n): raise ValueError("修订文件没有隔离")
    save(tgt / "revision.json", {"source_project": str(src), "source_score_sha256": sha(src / cfg["score"]), "source_narration_sha256": sha(src / cfg["narration"]), "copy_method": "independent_files", "registered_as_current": False, "refreshed_kit": ref_kit, "review_inheritance": "unchanged_asset_evidence_only"})
    return {"status": "revision_created", "project": str(tgt), "source": str(src), "refreshed_kit": ref_kit}


def assert_built(p):
    if not (p / "dist/build-receipt.json").exists(): raise ValueError("请先 build")
    r = read(p / "dist/build-receipt.json")
    actual = {str(f.relative_to(p)) for fl in ("src", "scripts") for f in (p / fl).rglob("*") if f.is_file() and "__pycache__" not in f.parts}
    if actual != {k for k in r["inputs"] if k.startswith(("src/", "scripts/"))}: raise ValueError("源码文件列表已变，请重新 build")
    for n, v in r["inputs"].items():
        if not (p / n).exists() or sha(p / n) != v: raise ValueError(f"构建已过期：{n}；请重新 build")
    if sha(p / "dist/film.js") != r["bundle_sha256"]: raise ValueError("构建文件已变动，请重新 build")


def assert_narration(p, c):
    from render_narration import audio_rejected, narration_signature, prepare_model_text, pronunciation_controls, tts_text
    rp = p / "audio/narration_beats.json"
    if not rp.exists(): return
    rec = read(rp); beats, bl = rec["beats"], rec.get("baseline", {})
    if narration_signature(beats) != narration_signature(read(p / c["narration"])["beats"]): raise ValueError("旁白正文或发音控制已变化，请重新配音")
    for b in beats:
        sp = tts_text(b); exp = prepare_model_text(sp, bl.get("definition")) if bl.get("definition") == "breeze_tts_2" else b.get("model_text", sp)
        if b.get("model_text", sp) != exp: raise ValueError(f"声段 {b['id']} 实际模型文本与发音控制不一致")
        if pronunciation_controls(sp) and b.get("control_status") not in ("manual_review_required", None): raise ValueError(f"声段 {b['id']} 发音控制状态异常")
        if (tk := Path(b["audio"]).with_suffix(".json")).is_file() and audio_rejected(read(tk)): raise ValueError(f"声段 {b['id']} 已被明确拒用")


def narrate(a):
    from render_narration import synthesize
    p, c = get_project(a)
    if (pr := p / "audio/narration_beats.json").is_file(): save(p / "audio/previous-narration_beats.json", read(pr))
    res = synthesize(a.workspace, p / c["narration"], p / "audio", c["series_id"], a.beat, a.force, style_id=project_style_selection(p, c)["style_id"])
    if (p / "audio/mix-receipt.json").exists(): save(p / "audio/needs-remix.json", {"reason": "narration_updated"})
    return {k: res[k] for k in ("audio", "duration", "backend", "generated", "reused")}


def retime(a):
    from paper_captions import complete_caption_proposal
    p, c = get_project(a); score = read(p / c["score"]); ref = getattr(a, "reference_score", None); old_sc = read(ref) if ref else read(p / c["score"])
    rcpt = read(p / "audio/narration_beats.json"); byshot = {c["beat_shots"].get(b["id"]): b for b in rcpt["beats"]}
    if set(byshot) != {s["id"] for s in score["shots"]}: raise ValueError("请在 project.json 的 beat_shots 中明确声段与镜头关系")
    ordered = [byshot[s["id"]] for s in score["shots"]]
    cuts = [0] + [(ordered[i - 1]["end"] + ordered[i]["start"]) / 2 for i in range(1, len(ordered))] + [rcpt["duration"]]
    old_by_id = {str(s.get("id")): s for s in old_sc.get("shots", [])}
    for i, s in enumerate(score["shots"]):
        s.update(start=cuts[i], end=cuts[i + 1]); os_ = old_by_id.get(str(s.get("id")))
        osp, nsp = (float(os_.get("end", 0)) - float(os_.get("start", 0))) if os_ else 0.0, float(s["end"]) - float(s["start"])
        if os_ and osp > 0 and nsp >= 0 and abs(osp - nsp) > 1e-9:
            ratio, adj = nsp / osp, {}
            for k, raw in (s.get("events") or {}).items():
                if isinstance(raw, dict) and (vk := "time" if "time" in raw else ("at" if "at" in raw else None)):
                    try: adj[k] = {**raw, vk: round(float(raw[vk]) * ratio, 6)}
                    except (TypeError, ValueError): adj[k] = raw
                elif isinstance(raw, dict): adj[k] = raw
                else:
                    try: adj[k] = round(float(raw) * ratio, 6)
                    except (TypeError, ValueError): adj[k] = raw
            s["events"] = adj
    score["duration"] = rcpt["duration"]
    ref_nar = getattr(a, "reference_narration", None) or ((ref.parent / "narration_beats.json") if ref and (ref.parent / "narration_beats.json").is_file() else None)
    src_r = ref_nar or (p / "audio/previous-narration_beats.json" if (p / "audio/previous-narration_beats.json").is_file() and not ref else None)
    prior_b = {b["id"]: b for b in read(src_r).get("beats", [])} if src_r else {}
    tp = p / "audio/timing-receipt.json"; timing = read(tp) if tp.is_file() else {}
    same_v = timing.get("voice_sha256") == sha(p / c["voice"])
    same_c = len(old_sc.get("shots", [])) == len(score["shots"]) and all(abs(o["start"] - s["start"]) < 1e-6 and abs(o["end"] - s["end"]) < 1e-6 for o, s in zip(old_sc.get("shots", []), score["shots"]))
    np_ = p / c.get("narration", "preproduction/narration.json"); ed = {b["id"]: b for b in read(np_).get("beats", [])} if np_.is_file() else {}
    cb = [{**b, "text": ed.get(b["id"], b)["text"]} for b in ordered]
    chgs, miss = [b["id"] for b, x in zip(ordered, cb) if b["text"] != x["text"]], sorted(set(ed) - {b["id"] for b in ordered})
    cues, crep = complete_caption_proposal(cb, old_sc.get("cues", []), prior_beats=prior_b, preserve_timing=not ref and same_v and same_c and (timing.get("caption_status") == "editorial_timing" or (timing.get("caption_proposal") or {}).get("schema") == "paper_caption_timing/v2"))
    crep["source_beats_without_audio"] = crep["complete_text_check"]["source_beats_without_audio"] = miss
    if miss: crep["complete_text_check"]["text_complete"] = False
    score["cues"] = cues; save(p / "score.proposed.json", score)
    def _ev_t(v):
        x = v.get("time", v.get("at", 0)) if isinstance(v, dict) else v
        try:
            return float(x) if x not in (None, "") else 0.0
        except (TypeError, ValueError):
            return 0.0
    if ov := [s["id"] for s in score["shots"] if max((_ev_t(v) for v in (s.get("events") or {}).values()), default=0.0) > s["end"] - s["start"]]:
        raise ValueError("新声音短于镜头动作：" + ",".join(ov))
    arch = p / "history" / stamp(); arch.mkdir(parents=True); shutil.copy2(p / c["score"], arch / "score.json"); save(p / c["score"], score)
    save(tp, {"voice_sha256": sha(p / c["voice"]), "caption_status": "draft", "caption_breaks": "complete_editorial_breaks_or_full_text_rebuild", "caption_proposal": crep, "event_retiming": "scaled_to_new_shot_spans", "narration_text_changes_need_new_audio": chgs, "source_beats_without_audio": miss, "reference_score": str(ref) if ref else None, "reference_narration": str(src_r) if src_r else None, "score_sha256": sha(p / c["score"])})
    return {"status": "retimed", "duration": score["duration"], "caption_status": "draft", "caption_breaks": "complete_editorial_breaks_or_full_text_rebuild", "caption_text_complete": crep["complete_text_check"]["text_complete"], "caption_repairs": crep["changes"], "narration_text_changes_need_new_audio": chgs, "source_beats_without_audio": miss, "note": "完整正文已保留；句级时间为提案"}


def align(a):
    p, _ = get_project(a); run([a.python, BUNDLE / "scripts/chinese_prosody_lexicon.py", "--receipt", p / "audio/narration_beats.json", "--output", p / "audio/alignment", "--model", a.model, "--device", a.device], p, a.workspace)
    return {"status": "proposed", "cues": str(p / "audio/alignment/cues.proposed.json"), "note": "用 captions 采用校准稿"}


def library(a):
    from animation_library import run as library_run
    return library_run(a)


def clamp_cue_micro_overlaps(cues_list: list[dict], max_overlap: float = 0.15) -> int:
    if max_overlap <= 0 or len(cues_list) < 2: return 0
    cl = 0
    for i in range(len(cues_list) - 1):
        cs, ce, ns = float(cues_list[i]["start"]), float(cues_list[i]["end"]), float(cues_list[i + 1]["start"])
        if 0 < ce - ns <= max_overlap and ns > cs: cues_list[i] = {**cues_list[i], "end": round(ns, 6)}; cl += 1
    return cl


def captions(a):
    p, c = get_project(a); score, doc = read(p / c["score"]), read(a.cues)
    if isinstance(doc, dict) and doc.get("voice_sha256") and doc["voice_sha256"] != sha(p / c["voice"]): raise ValueError("字幕提案来自旧声音")
    cues = [dict(r) for r in (doc["cues"] if isinstance(doc, dict) else doc)]
    cl = clamp_cue_micro_overlaps(cues, max_overlap=float(getattr(a, "clamp_micro_overlap", 0.0) or 0.0)); prev = 0
    for r in cues:
        if not (prev <= r["start"] < r["end"] <= score["duration"] + 0.01): raise ValueError("字幕区间无效或重叠")
        prev = r["end"]
    score["cues"] = cues; save(p / c["score"], score); vd = sha(p / c["voice"])
    if getattr(a, "sync_captions_json", False): save(p / "captions.json", {"voice_sha256": vd, "cues": cues})
    save(p / "audio/timing-receipt.json", {"voice_sha256": vd, "caption_status": "editorial_timing", "source": str(a.cues), "clamped_micro_overlaps": cl, "score_sha256": sha(p / c["score"])})
    return {"cues": len(cues), "status": "timing_applied", "medical_review": "pending", **({"clamped_micro_overlaps": cl} if cl else {})}


def preview(a):
    p, c = get_project(a); ss = project_style_selection(p, c); assert_built(p); score = read(p / c["score"]); st, en = 0, score["duration"]
    if a.shot:
        i = next(i for i, s in enumerate(score["shots"]) if s["id"] == a.shot)
        st, en = score["shots"][max(0, i - 1) if a.neighbors else i]["start"], score["shots"][min(len(score["shots"]) - 1, i + 1) if a.neighbors else i]["end"]
    st, en = (a.start if a.start is not None else st), (a.end if a.end is not None else en)
    if not 0 <= st < en <= score["duration"]: raise ValueError("审片窗口超出单集")
    out = resolve_project_output(p, a.output, a.workspace) if a.output else p / "qa" / ("preview-" + stamp())
    cmd = [sys.executable, BUNDLE / "scripts/render_javascript_animation.py", "--project-root", p, "--html-entry", c["entry"] + ("?clean=1" if a.clean else ""), "--preview", "--preview-output", out, "--width", str(a.width), "--height", str(a.height), "--start", str(st), "--end", str(en), "--asset-manifest", c["assets"], "--requested-style-id", ss["style_id"], "--requested-renderer-id", ss["renderer_id"], "--review-candidate", "--compact-motion-strips" if getattr(a, "compact_motion_strips", True) else "--retain-motion-strip-frames"] + (["--retain-numbered-frames"] if getattr(a, "retain_numbered_frames", False) else [])
    run(cmd, p, a.workspace); prp = out / "preview.json"
    if prp.is_file():
        pr = read(prp); rsel = renderer_selection_report(ss["style_id"], ss["renderer_id"], pr.get("renderer_runtime", {}))
        qd = list(pr.get("quality_debt", [])); known = {x.get("code") for x in qd if isinstance(x, dict)}
        qd.extend(x for x in rsel["quality_debt"] if x.get("code") not in known); pr.update(renderer_selection=rsel, quality_debt=qd); save(prp, pr)
        status = pr.get("status") if pr.get("status") in {"not_rendered_with_quality_debt", "preview_attempted_with_quality_debt"} else "previewed"
    else:
        rsel = renderer_selection_report(ss["style_id"], ss["renderer_id"], {}); qd = [*rsel["quality_debt"], {"code": "preview_receipt_missing", "owner_stage": "visual-review", "blocks_stage_progress": False}]; status = "preview_attempted_with_quality_debt"
    return {"status": status, "output": str(out), "range": [st, en], **ss, "renderer_selection": rsel, "quality_debt": qd, "preview_receipt": str(prp) if prp.is_file() else None, "full_listening": "pending"}


def audio_score_inputs(project, config):
    if (project / config["score"]).resolve() != (project / "score.json").resolve(): raise ValueError("当前 mixer 读取 score.json")
    sc, assets = read(project / config["score"]), read(project / "asset_manifest.json")["assets"]
    sa = {q["asset_id"]: sha(project / next(r for r in assets if r["asset_id"] == q["asset_id"])["path"]) for q in sc.get("sounds", []) if q.get("asset_id")}
    return {"duration": sc["duration"], "sounds": sc.get("sounds", []), "shots": [{"id": s["id"], "start": s["start"], "events": s.get("events", {})} for s in sc["shots"]], "sound_assets_sha256": sa}


def consumed_audio_inputs(snapshot):
    used: dict[str, set] = {}
    for q in snapshot["sounds"]: used.setdefault(q["shot"], set()).add(q.get("event"))
    return {**snapshot, "shots": [{**s, "events": {k: v for k, v in s["events"].items() if k in used[s["id"]]}} for s in snapshot["shots"] if s["id"] in used]}


def attach_mix(project, config):
    ep = project / config["entry"]; mk = ep.read_text()
    if 'id="voice"' not in mk: ep.write_text(mk.replace("<script ", f'<audio id="voice" src="{config["audio"]}" preload="metadata"></audio><script ', 1))
    (project / "audio/needs-remix.json").unlink(missing_ok=True)


def _archive_mix_audio(audio: Path, history: Path) -> tuple[str, dict]:
    src_sha = sha(audio)
    if audio.suffix.lower() == ".wav" and shutil.which("flac"):
        try:
            if audio.open("rb").read(4) == b"RIFF":
                ft, tf, tw = history / "audio.flac", history / f".audio.{os.getpid()}.tmp.flac", history / f".audio.{os.getpid()}.verify.wav"
                try:
                    _v4_run_cmd(["flac", "-s", "--verify", "--keep-foreign-metadata", "-8", "-f", str(audio), "-o", str(tf)], check=True, stdout=_V4_DEVNULL, stderr=_V4_DEVNULL)
                    _v4_run_cmd(["flac", "-s", "-d", "--keep-foreign-metadata", "-f", str(tf), "-o", str(tw)], check=True, stdout=_V4_DEVNULL, stderr=_V4_DEVNULL)
                    if sha(tw) == src_sha:
                        os.replace(tf, ft); cs, st, fst = sha(ft), audio.stat(), ft.stat()
                        save(history / "storage-compaction.json", {"schema": "medical_video_storage_compaction_group/v1", "directory": str(history), "kind": "audio_retained", "policy": "lossless_flac_exact_wav_bytes_recoverable", "records": [{"source": str(history / "audio.wav"), "target": str(ft), "kind": "audio_retained", "source_sha256": src_sha, "restored_wav_sha256": src_sha, "target_sha256": cs, "size": st.st_size, "allocated_bytes": st.st_blocks * 512, "target_size": fst.st_size, "target_allocated_bytes": fst.st_blocks * 512}]})
                        return "audio.flac", {"source": str(audio), "sha256": src_sha, "format": "flac_lossless", "compressed_file": "audio.flac", "compressed_sha256": cs, "restore": {"source": "audio.flac", "command": "flac -d --keep-foreign-metadata audio.flac -o audio.wav", "expected_wav_sha256": src_sha}}
                finally: tf.unlink(missing_ok=True); tw.unlink(missing_ok=True)
        except (OSError, _v4_cmd_err): pass
    n = "audio" + audio.suffix; clone_or_copy(audio, history / n)
    if sha(history / n) != src_sha: raise ValueError("旧混音保全校验失败")
    return n, {"source": str(audio), "sha256": src_sha}


def preserve_mix(project, config):
    audio, rp = project / config["audio"], project / "audio/mix-receipt.json"
    if not audio.is_file() and not rp.is_file(): return None
    hist = project / "audio/mix-history" / stamp(); hist.mkdir(parents=True, exist_ok=False); files = {}
    for n, s in (("project.json", project / "project.json"), ("score.json", project / config["score"]), ("mix-receipt.json", rp), ("timing-receipt.json", project / "audio/timing-receipt.json"), ("current-render.json", project / "out/current.json")):
        if s.is_file():
            shutil.copyfile(s, hist / n); files[n] = {"source": str(s), "sha256": sha(hist / n)}
            if files[n]["sha256"] != sha(s): raise ValueError("旧混音保全校验失败：" + str(s))
    if audio.is_file(): nm, meta = _archive_mix_audio(audio, hist); files[nm] = meta
    rc = read(rp) if rp.is_file() else {}
    save(hist / "snapshot.json", {"purpose": "prior_mix_recovery", "files": files, "receipt_matches_current_inputs": {k: (rc.get(k) == sha(project / config[f])) if (project / config[f]).is_file() and rc.get(k) else None for k, f in (("audio_sha256", "audio"), ("score_sha256", "score"), ("voice_sha256", "voice"))}, "limits": "保存覆盖前实际文件。"})
    return str(hist)


def reuse_mix(a, project, config):
    src = a.reuse_from_project.resolve()
    if src == project: raise ValueError("复用混音需要独立的原工程")
    if (src / "storage-hydration.json").is_file():
        import project_lifecycle
        project_lifecycle.hydrate_project(src, a.workspace)
    sc = read(src / "project.json")
    if sc.get("schema") != "paper_project/v1" or any(sc.get(k) != config.get(k) for k in ("series_id", "episode_id")): raise ValueError("只能从同一系列、同一集的原工程复用混音")
    rp = src / "audio/mix-receipt.json"; rc = read(rp)
    for k, f in (("voice_sha256", "voice"), ("score_sha256", "score"), ("audio_sha256", "audio")):
        if rc.get(k) != sha(src / sc[f]): raise ValueError("原混音回执已过期：" + k)
    vsha = sha(project / config["voice"])
    if vsha != rc["voice_sha256"]: raise ValueError("旁白已变化，不能复用原混音")
    oi, ni = audio_score_inputs(src, sc), audio_score_inputs(project, config)
    if (rc.get("audio_score_inputs") is not None and rc["audio_score_inputs"] != oi) or (rc.get("audio_score_inputs") is None and oi["sound_assets_sha256"]) or consumed_audio_inputs(oi) != consumed_audio_inputs(ni):
        raise ValueError("声音输入已变化，不能复用原混音")
    prev, ta = preserve_mix(project, config), project / config["audio"]; ta.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ta.parent, prefix=".reuse-mix-") as td:
        cp = Path(td) / "audio"; clone_or_copy(src / sc["audio"], cp)
        if sha(cp) != rc["audio_sha256"]: raise ValueError("原混音复制校验失败")
        os.replace(cp, ta)
    rec = {**rc, "voice_source": str(project / config["voice"]), "voice_sha256": vsha, "score": config["score"], "score_sha256": sha(project / config["score"]), "audio_sha256": sha(ta), "audio_score_inputs": ni, "previous_mix_snapshot": prev, "full_listening": "pending", "tone_consistency": "unchanged_source_not_reapproved", "reused_mix": {"reason": "audio_inputs_unchanged_visual_revision", "source_project": str(src), "source_receipt": str(rp), "source_receipt_sha256": sha(rp), "source_score_sha256": rc["score_sha256"], "source_audio_sha256": rc["audio_sha256"], "audio_inputs_sha256": hashlib.sha256(json.dumps(ni, sort_keys=True, ensure_ascii=False).encode()).hexdigest(), "sound_assets_sha256": ni["sound_assets_sha256"], "source_review": {"full_listening": rc.get("full_listening"), "tone_consistency": rc.get("tone_consistency")}}}
    save(project / "audio/mix-receipt.json", rec); attach_mix(project, config)
    return {"status": "mixed_reused", "audio": str(ta), "audio_sha256": rec["audio_sha256"], "reused_mix": rec["reused_mix"]}


def mix(a):
    p, c = get_project(a); assert_narration(p, c)
    if read(p / "audio/timing-receipt.json").get("voice_sha256") != sha(p / c["voice"]): raise ValueError("旁白已变化，请先 retime")
    if getattr(a, "reuse_from_project", None):
        if getattr(a, "music", None) or getattr(a, "music_plan", None): raise ValueError("复用原混音不能同时指定新的音乐")
        return reuse_mix(a, p, c)
    music, mp = a.music, getattr(a, "music_plan", None)
    if music is None and mp is None and (v := load_author_profile(root=a.workspace, series_id=c["series_id"])[1].get("audio_mix", {}).get("background_music")): music = a.workspace / v
    cmd = [sys.executable, BUNDLE / "templates/animation/paper_theatre/scripts/mix_audio.py", "--project", p, "--voice", p / c["voice"], "--output", p / c["audio"]] + (["--music", Path(music).resolve()] if music else []) + (["--music-plan", mp.resolve()] if mp else [])
    ai, prev = audio_score_inputs(p, c), preserve_mix(p, c); run(cmd, p, a.workspace)
    r = {**read(p / "audio/mix-receipt.json"), "voice_sha256": sha(p / c["voice"]), "score_sha256": sha(p / c["score"]), "audio_sha256": sha(p / c["audio"]), "audio_score_inputs": ai, "previous_mix_snapshot": prev}
    save(p / "audio/mix-receipt.json", r); attach_mix(p, c); return {"status": "mixed", "audio": str(p / c["audio"])}


def render(a):
    p, c = get_project(a); ss = project_style_selection(p, c); al = bool(getattr(a, "allow_legacy_ppt", False))
    enforce_anti_ppt_if_papercut(p, ss, allow_legacy=al); assert_narration(p, c); assert_built(p); r = read(p / "audio/mix-receipt.json")
    if any(r.get(k) != sha(p / f) for k, f in (("voice_sha256", c["voice"]), ("score_sha256", c["score"]), ("audio_sha256", c["audio"]))): raise ValueError("声音或时间轴已变，请先 mix")
    out = resolve_project_output(p, a.output, a.workspace) if a.output else p / "out" / ("review-" + stamp() + ".mp4")
    run([sys.executable, BUNDLE / "scripts/render_javascript_animation.py", "--project-root", p, "--html-entry", c["entry"], "--audio", p / c["audio"], "--output", out, "--fps", str(read(p / c["score"])["fps"]), "--requested-style-id", ss["style_id"], "--requested-renderer-id", ss["renderer_id"], "--review-candidate"], p, a.workspace)
    rrp = out.with_suffix(".receipt.json"); rr = read(rrp) if rrp.is_file() else {}
    rsel = rr.get("renderer_selection") or renderer_selection_report(ss["style_id"], ss["renderer_id"], {})
    if not out.is_file(): return {"status": rr.get("status", "render_not_completed_with_quality_debt"), "path": None, "output_target": str(out), "render_receipt": str(rrp) if rrp.is_file() else None, **ss, "renderer_selection": rsel, "quality_debt": rr.get("quality_debt", [{"code": "render_output_missing", "owner_stage": "media-production", "blocks_stage_progress": False, "blocks_quality_export": True}]), "release_eligible": False}
    qd = list(rr.get("quality_debt", rsel["quality_debt"])) + ([] if rrp.is_file() else [{"code": "render_receipt_missing", "owner_stage": "visual-review", "blocks_stage_progress": False}])
    res = {"status": rr.get("status", "rendered"), "path": str(out), "sha256": sha(out), "score_sha256": sha(p / c["score"]), "bundle_sha256": sha(p / "dist/film.js"), "audio_sha256": sha(p / c["audio"]), **ss, "renderer_selection": rsel, "quality_debt": qd, "render_receipt": str(rrp) if rrp.is_file() else None, "release_eligible": False}
    if res["status"] == "rendered" and str(ss.get("style_id") or "").startswith("papercut_theatre") and not (al or os.environ.get("AUTOCAST_ALLOW_LEGACY_PPT") == "1"):
        import anti_ppt_gate
        vrp, vrg = p / "qa/visual_review_report.json", p / "qa/qa_8frames.jpg"
        vr = anti_ppt_gate.evaluate_rendered_video_50pt(p, out, out_report_json=vrp, out_grid_jpg=vrg)
        res.update(qa_score_50=vr["total_score_50"], visual_review_v2={"ok": vr["ok"], "total_score_50": vr["total_score_50"], "subscores_10": vr["subscores_10"], "mean_intra_shot_motion_l1": vr["measured_telemetry"]["mean_intra_shot_motion_l1"], "report": str(vrp), "contact_sheet": str(vrg)})
        if not vr["ok"]: raise ValueError(f"成片 50 分制实测未达标 ({vr['total_score_50']}/50): {vrp}")
    if res["status"] == "rendered": save(p / "out/current.json", res)
    return res


def assets(a):
    p, c = get_project(a); data = read(p / c["assets"])
    if a.asset:
        safe_id(a.asset_id)
        if not (a.source and a.usage and a.kind and a.limits): raise ValueError("素材导入需要 --source 和 --usage")
        if any(r["asset_id"] == a.asset_id for r in data["assets"]): raise ValueError("素材 ID 已存在")
        if not a.asset.is_file(): raise ValueError(f"素材文件不存在：{a.asset}")
        dest = p / "assets/imported" / (a.asset_id + a.asset.suffix.lower())
        entry = {"asset_id": a.asset_id, "path": str(dest.relative_to(p)), "source_type": a.kind, "source": a.source, "visual_meaning": a.usage, "must_not_imply": a.limits, "status": "pending_review", "medical": False, "registration": {"pivot": {"x": 0.5, "y": 0.5}, "anchors": {}}}
        ec = []
        if a.metadata:
            meta = read(a.metadata); entry.update({k: meta[k] for k in ("source_url", "license", "prompt_ref", "generation_receipt", "license_evidence", "medical", "medical_reference") if k in meta})
            for k in ("prompt_ref", "generation_receipt", "license_evidence", "medical_reference"):
                if entry.get(k):
                    ev = (a.metadata.parent / entry[k]).resolve()
                    if not ev.is_file(): raise ValueError(f"素材证据 {k} 不存在：{ev}")
                    dst = p / "assets/evidence" / (a.asset_id + "-" + k + ev.suffix); ec.append((ev, dst)); entry[k] = str(dst.relative_to(p))
        dest.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(a.asset, dest)
        for ev, dst in ec: dst.parent.mkdir(exist_ok=True); shutil.copy2(ev, dst)
        data["assets"].append(entry); save(p / c["assets"], data)
    if a.registration:
        patch, row = read(a.registration), next(x for x in data["assets"] if x["asset_id"] == a.asset_id)
        for q in (patch.get("pivot", {"x": 0.5, "y": 0.5}), *patch.get("anchors", {}).values()):
            if not all(isinstance(q.get(k), (int, float)) and 0 <= q[k] <= 1 for k in ("x", "y")): raise ValueError("连接点须在 [0,1]")
        row["registration"] = patch; save(p / c["assets"], data)
    from PIL import Image, ImageDraw
    dest = p / "qa/assets"; dest.mkdir(parents=True, exist_ok=True); cards, rows = [], []
    for it in data["assets"]:
        src = p / it["path"]
        if src.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"):
            rows.append({"id": it["asset_id"], "kind": "procedural_or_vector", "path": it["path"]}); cards.append(f"<p>{html.escape(it['asset_id'])}</p>"); continue
        im = Image.open(src).convert("RGBA"); th = im.copy(); th.thumbnail((280, 210)); sh = Image.new("RGB", (900, 260), "white"); dr = ImageDraw.Draw(sh)
        for i, col in enumerate(("#f5eddd", "#263b36", "#bd8cac")):
            sh.paste(col, (i * 300, 0, (i + 1) * 300, 225)); sh.paste(th, (i * 300 + (300 - th.width) // 2, (225 - th.height) // 2), th)
        dr.text((10, 232), it["asset_id"], fill="black"); fn = dest / (safe_id(it["asset_id"]) + ".jpg"); sh.save(fn)
        rows.append({"id": it["asset_id"], "width": im.width, "height": im.height, "alpha_bounds": im.getchannel("A").getbbox(), "registration": it.get("registration", {})})
        cards.append(f'<section><h2>{html.escape(it["asset_id"])}</h2><img src="{fn.name}" width="900"><p>{html.escape(it.get("visual_meaning", it.get("usage", "")))}</p><pre>{html.escape(json.dumps(it.get("registration", {}), ensure_ascii=False, indent=2))}</pre></section>')
    (dest / "index.html").write_text('<!doctype html><meta charset="utf-8"><title>纸件素材台</title><h1>纸件素材台</h1>' + "".join(cards))
    save(dest / "inspection.json", rows); return {"count": len(rows), "board": str(dest / "index.html")}


def package(a):
    p, c = get_project(a); assert_narration(p, c); r = read(p / "out/current.json"); src = Path(r["path"]); assert_built(p)
    if read(p / "audio/mix-receipt.json").get("voice_sha256") != sha(p / c["voice"]): raise ValueError("旁白已变化")
    if sha(src) != r["sha256"] or sha(p / "dist/film.js") != r["bundle_sha256"] or sha(p / c["score"]) != r["score_sha256"] or sha(p / c["audio"]) != r["audio_sha256"]: raise ValueError("成片与当前源码/声音不一致")
    rev = {"technical": "decoded_by_renderer", "visual": "pending", "full_motion": "pending", "full_listening": "pending", "medical": "pending"}; ev = {}
    if a.review:
        ev = read(a.review)
        if ev.get("video_sha256") != r["sha256"]: raise ValueError("审看记录必须对应当前视频字节")
        rev.update(ev.get("reviews", {}))
    from publish_catalog import prepare_names
    prepare_names(a.workspace, c["series_id"]); loc = locations(a.workspace, c["series_id"], c["episode_id"]); tgt = a.output.resolve() if a.output else loc["user"]
    internal = tgt != loc["user"]
    if internal and (tgt.is_relative_to(loc["user"].parent) or tgt.exists()): raise ValueError("过程导出路径非法或已存在")
    sc = read(p / c["score"]); tc = lambda t: f"{round(t * 1000) // 3600000:02}:{round(t * 1000) // 60000 % 60:02}:{round(t * 1000) // 1000 % 60:02},{round(t * 1000) % 1000:03}"
    scr = a.workspace / "tmp"; scr.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="delivery-", dir=scr) as fd:
        ud, rd = Path(fd) / "publish", Path(fd) / "record"; ud.mkdir(); rd.mkdir()
        clone_or_copy(src, ud / "video.mp4"); clone_or_copy(p / c["score"], rd / "score.json"); clone_or_copy(p / c["narration"], rd / "narration.json")
        (ud / "subtitles.srt").write_text("\n\n".join(f"{i + 1}\n{tc(q['start'])} --> {tc(q['end'])}\n{q['text'] + chr(10) + str(q['subtext']).strip() if str(q.get('subtext') or '').strip() else q['text']}" for i, q in enumerate(sc["cues"])) + "\n", encoding="utf-8")
        if sha(ud / "video.mp4") != r["sha256"]: raise ValueError("交付复制不一致")
        wb = yaml.safe_load((a.workspace / "workbench.yaml").read_text()) or {}; cat_ref = wb.get("series", {}).get(c["series_id"], {}).get("release_catalog"); cat, entry = {}, None
        if cat_ref and (a.workspace / cat_ref).is_file():
            cat = yaml.safe_load((a.workspace / cat_ref).read_text()) or {}
            es = [e for e in cat.get("episodes", []) if e.get("id") == c["episode_id"]]
            if len(es) == 1: entry = es[0]
        debt = list(r.get("quality_debt", []))
        if entry:
            for plat, nm in (("xiaohongshu", "小红书文案.txt"), ("channels", "微信视频号文案.txt")): (ud / nm).write_text(platform_text(entry, plat), encoding="utf-8")
        else: debt.append({"code": "release_copy_pending", "owner_stage": "evidence-plan", "blocks_stage_progress": False})
        try: _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-ss", str(min(3.5, float(sc["duration"]) / 2)), "-i", str(src), "-frames:v", "1", str(ud / "封面.jpg")], check=True, stdout=_V4_DEVNULL, stderr=_V4_PIPE)
        except (OSError, _v4_cmd_err): debt.append({"code": "cover_pending", "owner_stage": "review-handoff", "blocks_stage_progress": False})
        att = {}
        for s_rel, nm, k in (("audio/narration-normalized.wav", "narration.wav", "voice"), ("audio/narration_beats.json", "narration_beats.json", "narration_receipt"), ("audio/pronunciation-review.json", "pronunciation-review.json", "pronunciation_review"), ("audio/narration-foley-only.wav", "narration-foley-only.wav", "no_music"), ("audio/mix-receipt.json", "mix-receipt.json", "mix_receipt"), ("audio/narration-foley-only.receipt.json", "no-music-receipt.json", "no_music_receipt"), ("preproduction/music-plan.json", "music-plan.json", "music_plan"), ("preproduction/storyboard.json", "storyboard.json", "storyboard"), ("qa/visual_review_report.json", "visual_review_report.json", "visual_review_report"), ("qa/qa_8frames.jpg", "qa_8frames.jpg", "visual_review_contact")):
            if (p / s_rel).is_file(): clone_or_copy(p / s_rel, rd / nm); att[k] = nm
        rrp = Path(r.get("render_receipt", "_missing_")); rrp = rrp if rrp.is_absolute() else p / rrp
        if rrp.is_file(): shutil.copy2(rrp, rd / "render-receipt.json"); att["render_receipt"] = "render-receipt.json"
        if (pref := ev.get("review_scope", {}).get("preview")) and Path(pref).is_file():
            shutil.copy2(pref, rd / "preview.json"); att["preview"] = "preview.json"
            if (Path(pref).parent / "contact.jpg").is_file(): shutil.copy2(Path(pref).parent / "contact.jpg", rd / "contact.jpg"); att["contact_sheet"] = "contact.jpg"
        arec, relf = (tgt if internal else loc["record"]), lambda f: os.path.relpath(f, tgt)
        res = {**r, "schema": "paper_review_delivery/v1", "series_id": c["series_id"], "episode_id": c["episode_id"], "project": str(p), "production_version": p.name, "video": relf(tgt / "video.mp4"), "delivery_layout": "internal_export" if internal else "latest_only", "reviews": rev, "quality_debt": debt, "release_eligible": False, "uploaded": False, "artifacts": {"video": relf(tgt / "video.mp4"), "subtitles": relf(tgt / "subtitles.srt"), "score": str(arec / "score.json"), "narration_script": str(arec / "narration.json"), "source_project": str(p), **att}, "review_scope": ev.get("review_scope", {}), "review_evidence": str(a.review.resolve()) if a.review else None}
        if entry:
            res["copy_revision"] = cat.get("copy_revision")
            res["publication_copy"] = {"catalog": str(a.workspace / cat_ref), "catalog_sha256": sha(a.workspace / cat_ref), "artifacts": {pl: {"path": str(tgt / nm), "sha256": sha(ud / nm)} for pl, nm in (("xiaohongshu", "小红书文案.txt"), ("channels", "微信视频号文案.txt"))}, "editorial_review": entry.get("copy_review", "pending")}
        save(rd / "manifest.json", res)
        (ud / "发布交付包.md").write_text(f"# {c['title']}\n\n[观看视频](video.mp4) · [小红书文案](小红书文案.txt) · [视频号文案](微信视频号文案.txt)\n\n本目录只保留最新版。\n", encoding="utf-8")
        if internal:
            tgt.mkdir(parents=True)
            for d in (ud, rd):
                for f in d.iterdir(): shutil.copy2(f, tgt / f.name)
            return {"status": "packaged_internal_candidate", "directory": str(tgt), "release_eligible": False}
        ptr = install(a.workspace, c["series_id"], c["episode_id"], ud, rd)
    return {"status": "packaged_and_read_back", "directory": str(tgt), "manifest": ptr["manifest"], "previous_delivery": ptr["previous_delivery"], "quality_debt": debt, "release_eligible": False, "navigation": ptr.get("navigation")}


def prune(a):
    import plan_workspace_retention as ret
    p, _ = get_project(a, auto_hydrate=False); parts = set(getattr(a, "parts", None) or ["node_modules", "review_frame", "audio", "render_temporary"])
    pd = ret.plan(a.workspace, {"protected_projects": [str(p.relative_to(a.workspace))] if getattr(a, "keep_wip", False) else [], "scope": "single_project", "project": str(p.relative_to(a.workspace))}, project_filter=[p])
    op = resolve_project_output(p, a.output, a.workspace) if getattr(a, "output", None) else p / "qa" / ("lifecycle-apply.json" if getattr(a, "apply", False) else "lifecycle-plan.json")
    if not getattr(a, "apply", False): ret.write(op, pd); return {"status": "planned", "project": str(p), "plan": str(op), "summary": pd["summary"]}
    pp = op.with_name(op.stem + "-plan.json"); ret.write(pp, pd); ret.apply(pp, op, parts=parts)
    return {"status": "pruned", "project": str(p), "plan": str(pp), "receipt": str(op), "parts": sorted(parts), "summary": read(op)["summary"]}


def seal(a):
    import project_lifecycle
    if extra := list(getattr(a, "batch_project", None) or []):
        tgts = ([a.project] if getattr(a, "project", None) else []) + extra
        for cand in tgts:
            if read((cand.resolve() if cand.is_absolute() else (a.workspace / cand).resolve()) / "project.json").get("schema") != "paper_project/v1": raise ValueError(f"不是已登记的纸剧场项目：{cand}")
        return project_lifecycle.seal_projects_batch(tgts, a.workspace, apply=getattr(a, "apply", False), workers=int(getattr(a, "workers", 6) or 6))
    return project_lifecycle.seal_project(get_project(a, auto_hydrate=False)[0], a.workspace, apply=getattr(a, "apply", False))


def hydrate(a):
    import project_lifecycle
    return project_lifecycle.hydrate_project(get_project(a, auto_hydrate=False)[0], a.workspace)


def main():
    p = argparse.ArgumentParser(description=__doc__); p.add_argument("--workspace", type=Path, default=Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", "."))); p.add_argument("--project", type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    for cmd in ("init", "adopt"):
        s = sub.add_parser(cmd); s.add_argument("--series", required=True); s.add_argument("--episode", required=True); s.add_argument("--title"); s.add_argument("--from-project", type=Path); s.add_argument("--narration", type=Path); s.add_argument("--style-id"); s.add_argument("--renderer"); s.add_argument("--style-profile-ref"); s.add_argument("--no-register", action="store_true")
    sub.add_parser("inspect"); sub.add_parser("hydrate")
    s = sub.add_parser("revise"); s.add_argument("--from-project", type=Path, required=True); s.add_argument("--refresh-kit", action="store_true")
    sub.add_parser("build").add_argument("--allow-legacy-ppt", action="store_true")
    s = sub.add_parser("retime"); s.add_argument("--reference-score", type=Path); s.add_argument("--reference-narration", type=Path)
    s = sub.add_parser("library"); s.add_argument("--query"); s.add_argument("--kind"); s.add_argument("--scope"); s.add_argument("--refresh", action="store_true")
    mg = s.add_mutually_exclusive_group(); mg.add_argument("--ingest-project", action="store_true"); mg.add_argument("--register", type=Path); mg.add_argument("--use")
    s.add_argument("--asset-id", action="append"); s.add_argument("--revision"); s.add_argument("--notes", type=Path)
    s = sub.add_parser("align"); s.add_argument("--python", required=True); s.add_argument("--model", required=True); s.add_argument("--device", default="cpu")
    s = sub.add_parser("narrate"); s.add_argument("--beat", action="append"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("captions"); s.add_argument("--cues", type=Path, required=True); s.add_argument("--clamp-micro-overlap", type=float, default=0.0); s.add_argument("--sync-captions-json", action="store_true")
    s = sub.add_parser("assets"); s.add_argument("--asset", type=Path); s.add_argument("--asset-id"); s.add_argument("--source"); s.add_argument("--usage"); s.add_argument("--limits"); s.add_argument("--kind", choices=["authored_graphic", "reviewed_library", "imagegen", "licensed_web"]); s.add_argument("--registration", type=Path); s.add_argument("--metadata", type=Path)
    s = sub.add_parser("preview"); s.add_argument("--shot"); s.add_argument("--neighbors", action="store_true"); s.add_argument("--start", type=float); s.add_argument("--end", type=float); s.add_argument("--clean", action="store_true"); s.add_argument("--compact-motion-strips", action="store_true", default=True); s.add_argument("--retain-motion-strip-frames", action="store_false", dest="compact_motion_strips"); s.add_argument("--retain-numbered-frames", action="store_true", default=False); s.add_argument("--output", type=Path); s.add_argument("--width", type=int, default=1280); s.add_argument("--height", type=int, default=720)
    s = sub.add_parser("mix"); mg = s.add_mutually_exclusive_group(); mg.add_argument("--music", type=Path); mg.add_argument("--music-plan", type=Path); mg.add_argument("--reuse-from-project", type=Path)
    s = sub.add_parser("render"); s.add_argument("--output", type=Path); s.add_argument("--allow-legacy-ppt", action="store_true")
    s = sub.add_parser("package"); s.add_argument("--output", type=Path); s.add_argument("--review", type=Path)
    s = sub.add_parser("prune"); s.add_argument("--apply", action="store_true"); s.add_argument("--keep-wip", action="store_true"); s.add_argument("--parts", nargs="+", choices=["node_modules", "review_frame", "audio", "render_temporary"], default=["node_modules", "review_frame", "audio", "render_temporary"]); s.add_argument("--output", type=Path)
    s = sub.add_parser("seal"); s.add_argument("--apply", action="store_true"); s.add_argument("--batch-project", type=Path, action="append"); s.add_argument("--workers", type=int, default=6)
    a = p.parse_args(); a.workspace = a.workspace.resolve()
    if not a.project and a.command != "library" and not (a.command == "seal" and getattr(a, "batch_project", None)): p.error("需要 --project")
    try:
        res = globals()[{"init": "initialize"}.get(a.command, a.command)](a)
        if a.command == "preview":
            debts, groups = res.get("quality_debt", []), {}
            for d in debts:
                k = (d.get("code") or d.get("kind") or "unspecified", d.get("owner_stage"), d.get("blocks_quality_export", False))
                groups.setdefault(k, {**{f: d[f] for f in ("code", "kind", "owner_stage", "blocks_stage_progress", "blocks_quality_export", "semantic_review_required") if f in d}, "count": 0, "evidence_ref": res.get("preview_receipt")})["count"] += 1
            res = {**res, "quality_debt": list(groups.values()), "quality_debt_count": len(debts), "diagnostic_scope": "summary_full_report_in_receipt"}
        print(json.dumps(res, ensure_ascii=False))
    except (ValueError, OSError, KeyError, StopIteration) as e: p.exit(1, f"{e}\n")


if __name__ == "__main__":
    main()
