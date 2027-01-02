"""Native Workbench contracts and explicit tool dispatch; no second scheduler."""
from __future__ import annotations
import filecmp, hashlib, importlib.util, json, math, os, sys
from pathlib import Path
import yaml
from workbench_core.native_exec import run_compat as _v4_run_cmd

BUNDLE = Path(__file__).resolve().parents[1] / "workbench"
TOOLS = {
    "plan_workspace_retention": ("read_or_explicit_write", "先判断媒体与项目构建依赖的保留必要性，生成精确清单后清理派生物/项目级 node_modules、无损保留必要证据及恢复回读，支持 check 健康巡检"),
    "shared_node_deps": ("read_or_explicit_write", "按 package-lock.json 依赖指纹维护工作区共享 Node 构建依赖池，避免单集目录重复安装 node_modules"),
    "media_asset_library": ("read_or_explicit_write", "独立 MAC 资产库自动准备、只读查询和精确版本取用；允许适配和新创"),
    "publish_catalog": ("write", "中文主题与集名交付、总观看入口和文案合集；显式迁移、可恢复归档及只读链接回查"),
    "animation_lab": ("write", "风格圣经查询与原创媒介动作样例的构建、预览、声音和本地导出"),
    "paper_project": ("write", "单集制作与返修；library 检索、独立归档及精确版本复用图像、代码、动作和声音"),
    "render_narration": ("generate", "按明确旁白输入和声段生成；自动选择登记的独立声音环境"),
    "audit_pronunciation": ("write", "从当前系列定位具体词的注音覆盖、原音与待听范围；不判断发音通过"),
    "audit_paper_captions": ("read_only", "核对批准正文与当前字幕完整性、声段归属和时间窗口；输出独立提案，不批准同期或听感"),
    "audit_text_layout": ("write", "从登记的当前预览定位文字区域越界与遮挡疑点，生成审查裁图；不自动改布局或批准视觉"),
    "audit_label_contract": ("write", "扫描单集代码中未绑定文字安全区的低层调用；生成质量债导航，不阻断制作"),
    "build_no_music_mix": ("write", "导出绑定当前旁白与事件的无BGM审听音轨；不改正式混音"),
    "workbench_config": ("read_only", "配置、作者覆盖、依赖和资产校验"),
    "media_backend": ("network_read", "后端解析和按需服务诊断；不生成媒体"),
    "configure_voice": ("write", "显式选择参考声线或 Edge，保留参考音频并重置声线待审"),
    "environment_check": ("read_only", "本地核心、JS 渲染和可选媒体依赖诊断"),
    "audio_baseline": ("write", "整轨与场景响度检测；不推断情绪通过"),
    "check_animation_assets": ("read_only", "动画素材来源、医学用途、审核引用与镜头覆盖"),
    "render_javascript_animation": ("write", "素材准入后先 --preview 检查定帧与联系表，再执行本地 JS 渲染与合成"),
    "resolve_motion_audit": ("write", "只读汇集当前 Score 声明为待审材料；不写 Score、不推断反应/落定或批准真实动作"),
    "build_episode_timelines": ("write", "审定字幕、节拍和制作单"),
    "build_release_packages": ("write", "原正式 final 合同与双平台文案"),
    "build_keyframe_library": ("write", "已审目录校验及 HTML、CSV、缩略图投影"),
    "project_lifecycle": ("write", "三态生命周期治理：已发布单集定稿封存(seal)/按需自动解冻(hydrate)、已退役修订谱系归档退场与交付备份限额清理"),
}
CANONICAL_TOOLS = {"media_asset_library", "publish_catalog", "animation_lab", "paper_project", "plan_workspace_retention", "project_lifecycle", "shared_node_deps", "render_narration", "configure_voice", "environment_check", "render_javascript_animation", "audit_pronunciation", "audit_paper_captions", "audit_text_layout", "audit_label_contract", "build_no_music_mix", "resolve_motion_audit"}
_FAILED_STATES = frozenset({"failed", "rejected", "blocked", "denied", "disapproved", "invalid"})
_OK_STATES = frozenset({"approved", "passed", "accepted", "verified", "completed", "ok", "decoded_by_renderer"})


def resolve_tool(root: Path, name: str, bundled=False) -> tuple[Path, Path]:
    if name not in TOOLS: raise ValueError("未知工作台工具")
    local = root / "scripts" / (name + ".py")
    script = BUNDLE / "scripts" / (name + ".py") if (bundled or name in CANONICAL_TOOLS or not local.is_file()) else local
    core = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return script, core if core.is_file() else Path(sys.executable)


def tool_inventory(root: Path) -> dict:
    return {"read_only": True, "production_ready": None, "tools": [{"name": n, "effect": e, "purpose": p, "path": str(s), "python": str(py), "exists": s.is_file(), "implementation": "package" if s.is_relative_to(BUNDLE) else "workspace"} for n, (e, p) in TOOLS.items() for s, py in (resolve_tool(root, n),)]}


def run_tool(root: Path, name: str, arguments: list[str], bundled=False) -> int:
    root = root.resolve(); script, python = resolve_tool(root, name, bundled)
    return _v4_run_cmd([str(python), str(script), *arguments], cwd=root, env={**os.environ, "MED_AUTOCAST_WORKSPACE_ROOT": str(root), "MED_AUTOCAST_HELPERS_ROOT": str(Path(__file__).resolve().parent), "PYTHONDONTWRITEBYTECODE": "1"}).returncode


def read_object(path: Path) -> dict:
    val = yaml.safe_load(path.read_text()) if path.suffix in (".yaml", ".yml") else json.loads(path.read_text())
    if not isinstance(val, dict): raise ValueError(f"期望对象：{path.name}")
    return val


def _is_failed_review_state(v) -> bool:
    return v is False or (isinstance(v, str) and v.strip().lower() in _FAILED_STATES) or (isinstance(v, dict) and (v.get("accepted") is False or v.get("approved") is False or (isinstance(v.get("status"), str) and v["status"].strip().lower() in _FAILED_STATES)))


def _is_satisfied_review_state(v) -> bool:
    return v is True or (isinstance(v, str) and v.strip().lower() in _OK_STATES) or (isinstance(v, dict) and (v.get("accepted") is True or v.get("approved") is True or (isinstance(v.get("status"), str) and v["status"].strip().lower() in _OK_STATES)))


def _append_unique_debt(debt_list: list[dict], item: dict) -> None:
    if isinstance(item, dict) and item not in debt_list: debt_list.append(item)


def _report_failed_reviews(debts: list[dict]) -> None:
    if failures := [r for r in debts if _is_failed_review_state(r.get("status"))]:
        raise ValueError(f"{'交付文案审查未通过' if failures[0].get('review') == 'editorial_review' else '交付包含未通过的审查项'}，返工清单 {json.dumps(debts, ensure_ascii=False)}")


def _load_bundled_mod(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, BUNDLE / rel)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def preflight_native(root: Path, series: str, episode: str, plan_ref: str, master_ref: str, delivery_ref=None, source_review_ref=None, allowed_roots=()) -> dict:
    """Read original YAML/JSON in place. Preserve quality debt, never mint approval."""
    roots = [root.resolve(), *(Path(p).resolve() for p in allowed_roots)]
    def resolve_dir(ref, base=root) -> Path:
        p = (base / ref).resolve()
        if not any(p.is_relative_to(r) for r in roots): raise ValueError("引用越出工作区；外部存储需显式 --allow-root")
        return p
    def path(ref, base=root) -> Path:
        if not isinstance(ref, (str, Path)) or not str(ref): raise ValueError("缺少精确文件引用")
        if not (p := resolve_dir(ref, base)).is_file(): raise ValueError(f"引用文件不存在：{p}")
        return p
    sha = lambda f: hashlib.sha256(f.read_bytes()).hexdigest()

    cfg = read_object(path("workbench.yaml"))
    if cfg.get("schema") != "medical_video_workbench/v2": raise ValueError("不支持的工作台合同")
    row = cfg.get("series", {}).get(series)
    if not row or not episode or Path(episode).name != episode or episode in (".", ".."): raise ValueError("未知系列或无效集号")
    dirs = cfg.get("directories", {}) if isinstance(cfg.get("directories"), dict) else {}
    deliv_root, pub_s_root = resolve_dir(dirs.get("deliveries", "deliveries")), resolve_dir(row.get("publish_root", str(Path(dirs.get("publish", "publish")) / series)))
    ep_folder = (row.get("delivery") or {}).get("episode_dirs", {}).get(episode, episode)
    if not isinstance(ep_folder, str) or not ep_folder or Path(ep_folder).name != ep_folder or ep_folder in (".", ".."): raise ValueError("无效交付目录名称")
    def_user_dir, ep_root, plan_p, master = pub_s_root / ep_folder, (root / row["production_root"] / episode).resolve(), path(plan_ref), path(master_ref)
    plan = read_object(plan_p)

    if plan.get("schema") == "paper_project/v1":
        if plan.get("series_id") != series or plan.get("episode_id") != episode: raise ValueError("纸剧场项目身份不一致")
        project = plan_p.parent
        if path(row.get("episodes", {}).get(episode, {}).get("project", "") + "/project.json") != plan_p: raise ValueError("项目不是工作区登记的当前单集")
        pf = deliv_root / series / f"{episode}.json"; ptr = read_object(path(pf)) if pf.is_file() else None
        dp = path(delivery_ref) if delivery_ref else path(ptr["manifest"]) if (ptr and ptr.get("manifest")) else path(deliv_root / series / episode / "manifest.json")
        deliv = read_object(dp)
        if deliv.get("schema") != "paper_review_delivery/v1" or deliv.get("series_id") != series or deliv.get("episode_id") != episode: raise ValueError("纸剧场交付身份不一致")
        user_dir = dp.parent if deliv.get("delivery_layout") == "internal_export" else (resolve_dir(ptr["current"]) if (ptr and ptr.get("current") and (not delivery_ref or (ptr.get("manifest") and path(ptr["manifest"]) == dp))) else (dp.parent if (dp.parent / str(deliv.get("video", "video.mp4"))).is_file() else def_user_dir))
        cur = read_object(path("out/current.json", project))
        if path(cur["path"]) != master: raise ValueError("不是当前选择的成片")
        if not sha(master) == sha(path(deliv["video"], user_dir)) == deliv["sha256"] == cur["sha256"]: raise ValueError("交付不是当前成片字节")
        for k, ref in (("score_sha256", plan["score"]), ("bundle_sha256", "dist/film.js"), ("audio_sha256", plan["audio"])):
            if sha(path(ref, project)) != deliv[k]: raise ValueError("交付与当前项目输入不一致")
        for n, v in read_object(path("dist/build-receipt.json", project))["inputs"].items():
            if sha(path(n, project)) != v: raise ValueError("成片后源码或素材已变化，请重新构建与交付")
        if read_object(path("audio/mix-receipt.json", project)).get("voice_sha256") != sha(path(plan["voice"], project)): raise ValueError("交付后旁白已变化")
        if (project / "audio/needs-remix.json").is_file(): raise ValueError("旁白已更新且存在待混音标记，请重新混音与交付")
        arts = deliv.get("artifacts", {})
        if sha(path(arts.get("score", "score.json"), dp.parent)) != sha(path(plan["score"], project)) or sha(path(arts.get("narration_script", "narration.json"), dp.parent)) != sha(path(plan["narration"], project)): raise ValueError("交付文稿与当前项目不一致")
        sub_ref = arts.get("subtitles", "subtitles.srt")
        sub_f = path(sub_ref, user_dir if ((user_dir / str(sub_ref)).is_file() or deliv.get("delivery_layout") != "internal_export") else dp.parent)
        if read_object(path(plan["score"], project)).get("cues") and not sub_f.read_text(encoding="utf-8").strip(): raise ValueError("交付字幕为空")
        pc = deliv.get("publication_copy")
        if isinstance(pc, dict):
            if pc.get("catalog") and pc.get("catalog_sha256") and sha(path(pc["catalog"])) != pc["catalog_sha256"]: raise ValueError("交付文案目录已变化，请重新打包交付")
            for pk, pm in (pc.get("artifacts") if isinstance(pc.get("artifacts"), dict) else {}).items():
                if isinstance(pm, dict) and pm.get("path") and pm.get("sha256") and sha(path(pm["path"], user_dir)) != pm["sha256"]: raise ValueError(f"交付平台文案 {pk} 与打包回执不一致")
        raw_c = deliv.get("reviews", {})
        if not isinstance(raw_c, dict): raise ValueError("交付审查声明必须为对象")
        claims, pdebt = dict(raw_c), [dict(x) for x in (deliv.get("quality_debt", []) or []) if isinstance(x, dict)]
        for rk, rv in claims.items():
            if _is_failed_review_state(rv) or not _is_satisfied_review_state(rv): _append_unique_debt(pdebt, {"review": rk, "status": rv})
        if isinstance(pc, dict) and "editorial_review" in pc and (_is_failed_review_state(pc["editorial_review"]) or not _is_satisfied_review_state(pc["editorial_review"])):
            _append_unique_debt(pdebt, {"review": "editorial_review", "status": pc["editorial_review"]})
        if (tf := project / "audio/timing-receipt.json").is_file() and ((td := read_object(path(tf))).get("source_beats_without_audio") or td.get("narration_text_changes_need_new_audio")):
            _append_unique_debt(pdebt, {"code": "incomplete_narration_audio_coverage", "status": "pending", "source_beats_without_audio": td.get("source_beats_without_audio", []), "narration_text_changes_need_new_audio": td.get("narration_text_changes_need_new_audio", [])})
        _report_failed_reviews(pdebt)
        return {"schema": "med_autocast_native_preflight/v1", "status": "passed", "read_only": True, "series_id": series, "episode_id": episode, "plan": str(plan_p), "master": str(master), "delivery": str(dp), "publish_directory": str(user_dir), "video_bytes_equal": True, "review_claims": claims, "quality_debt": pdebt, "domain_quality_approved": False, "publication_authorized": False, "release_eligible": False}

    if plan.get("schema") not in ("video_production_plan/v2", "video_production_plan/v3") or plan.get("episode_id") != episode:
        raise ValueError("不支持的制作单合同" if plan.get("schema") not in ("video_production_plan/v2", "video_production_plan/v3") else "制作单集号不一致")
    audio, srt, cat = path(plan.get("audio", {}).get("source"), ep_root), path(plan.get("subtitles", {}).get("source"), ep_root), read_object(path(row["release_catalog"]))
    if cat.get("series_id") != series: raise ValueError("文案目录系列不一致")
    cat_e = [e for e in cat.get("episodes", []) if e.get("id") == episode]
    if len(cat_e) != 1: raise ValueError("文案目录缺少本集或集号重复")
    debt, checked = [], []
    if plan.get("animation", {}).get("renderer") == "javascript" or plan.get("delivery", {}).get("primary_video_backend") == "js_animation_local":
        adm = _load_bundled_mod("animation_asset_admission", "scripts/check_animation_assets.py").check_assets(path(plan.get("animation", {}).get("asset_manifest"), plan_p.parent))
        if adm["status"] != "passed": raise ValueError("动画素材未准入：" + ", ".join(adm["pending"]))
    reviews = read_object(path(source_review_ref)) if source_review_ref else {}
    if not isinstance(reviews := reviews.get("shots", reviews), dict): raise ValueError("源片审查记录必须为对象")
    if not isinstance(timeline := plan.get("visual_timeline"), list) or not timeline: raise ValueError("制作单缺少实际时间轴")
    prev = 0.0
    for seg in timeline:
        st, en, bg = float(seg["start"]), float(seg["end"]), float(seg.get("source_start", 0))
        fn = float(seg.get("source_end", bg + en - st))
        if not all(math.isfinite(v) for v in (st, en, bg, fn)) or abs(st - prev) > 0.002 or en <= st or bg < 0 or fn <= bg: raise ValueError("镜头时间轴或源区间无效")
        prev, src = en, path(seg["source"], ep_root / "candidates"); sid = seg.get("source_id") or seg.get("diversity_scene")
        cands = [reviews.get(sid, {}) if sid else {}]
        for ref in (plan.get("source_review"), seg.get("source_review")):
            if ref:
                lk = read_object(path(ref))
                if not isinstance(lk := lk.get("shots", lk), dict): raise ValueError("源片审查记录必须为对象")
                cands.extend(v for k, v in lk.items() if k == sid or (isinstance(v, dict) and (r := v.get("source_ref") or v.get("source") or v.get("path")) and path(r) == src))
        cands.extend(v for v in reviews.values() if isinstance(v, dict) and (r := v.get("source_ref") or v.get("source") or v.get("path")) and path(r) == src)
        if any(not isinstance(v, dict) for v in cands): raise ValueError("无效源片审查项")
        if any(v.get("accepted") is False for v in cands): raise ValueError(f"制作单使用已拒绝的源片：{sid or src.name}")
        rec = ([v for v in cands if v.get("source_ref") or v.get("source") or v.get("path")] or cands)[-1]
        if rec.get("accepted") is False: raise ValueError(f"制作单使用已拒绝的源片：{sid}")
        bound = rec.get("source_ref") or rec.get("source") or rec.get("path")
        if bound and path(bound) != src: raise ValueError(f"源片审查与实际文件不一致：{sid}")
        if rec.get("accepted") is True and bound:
            lo, hi = map(float, rec["usable_range"])
            if not all(math.isfinite(v) for v in (lo, hi)) or not 0 <= lo < hi or bg < lo - 0.002 or fn > hi + 0.002: raise ValueError(f"源区间超出批准范围：{sid}")
        else: debt.append({"segment": seg["segment_id"], "review": "source_admission", "status": "needs_evidence", "reason": "需按原回执和视觉记录核对；不由名称猜测批准"})
        checked.append({"segment_id": seg["segment_id"], "source": str(src), "source_range": [bg, fn]})
    if (ed := plan.get("audio", {}).get("duration_seconds")) is not None and (not math.isfinite(float(ed)) or abs(prev - float(ed)) > 0.3): raise ValueError("时间轴与登记音轨时长不一致")
    iem, ism = deliv_root / series / episode / "manifest.json", deliv_root / series / "manifest.json"
    dp = path(delivery_ref or str(iem if iem.is_file() else (ism if ism.is_file() else pub_s_root / "manifest.json")))
    deliv = read_object(dp)
    if deliv.get("schema") not in ("medical_video_review_package/v1", "medical_video_series_delivery/v2") or deliv.get("series_id") != series: raise ValueError("不支持的交付合同或系列不一致")
    ents = [e for e in deliv.get("episodes", []) if (e.get("id") or e.get("episode_id")) == episode]
    if len(ents) != 1: raise ValueError("交付清单缺少本集或集号重复")
    ent = ents[0]
    if ent.get("source") and path(ent["source"]) != master: raise ValueError("交付清单来源不是当前选定母版")
    is_split, rvr = dp.is_relative_to(deliv_root) or deliv.get("delivery_layout") == "latest_only", ent.get("video")
    pub = path(rvr) if (rvr and Path(rvr).is_absolute()) else (path(rvr or f"{episode}/video.mp4", dp.parent) if not is_split else (path(dp.parent / (rvr or f"{episode}/video.mp4")) if (dp.parent / (rvr or f"{episode}/video.mp4")).resolve().is_file() else (path(rvr or "video.mp4", def_user_dir) if (not rvr or Path(rvr).parent == Path(".")) else path(rvr, pub_s_root))))
    filecmp.clear_cache()
    if not filecmp.cmp(master, pub, shallow=False): raise ValueError("交付视频与当前母版字节不一致")
    scripts = str(BUNDLE / "scripts"); sys.path.insert(0, scripts)
    try:
        fmt = _load_bundled_mod("medcast_release_format", "scripts/build_release_packages.py")
        for pl, fn in (("xiaohongshu", "小红书文案.txt"), ("channels", "微信视频号文案.txt")):
            if path(fn, pub.parent).read_text(encoding="utf-8") != fmt.platform_text(cat_e[0], pl): raise ValueError(f"{fn} 与当前文案目录不一致")
    finally: sys.path.remove(scripts)
    path("发布交付包.md", pub.parent)
    if (psrt := pub.parent / "字幕.srt").is_file():
        if not filecmp.cmp(srt, path("字幕.srt", pub.parent), shallow=False): raise ValueError("交付字幕与制作单不一致")
    elif is_split: raise ValueError(f"交付目录缺少字幕文件：{psrt}")
    else: _append_unique_debt(debt, {"review": "delivery_subtitles", "status": "missing", "reason": "旧版发布目录未包含独立 字幕.srt"})
    rp = path(ent["review"], dp.parent) if ent.get("review") else (deliv_root / series / episode / "审看记录.json" if (deliv_root / series / episode / "审看记录.json").is_file() else pub.parent / "审看记录.json")
    rev = read_object(path(rp)) if rp.is_file() else {}
    for f, exp in (("production_plan", plan_p), ("video_source", master), ("audio_source", audio), ("srt_source", srt)):
        if rev.get(f) and path(rev[f]) != exp: raise ValueError(f"审看记录 {f} 与当前输入不一致")
    if "segments" in rev and rev["segments"] != timeline:
        sig = lambda ss: [(s["segment_id"], float(s["start"]), float(s["end"]), str(path(s["source"], ep_root / "candidates")), float(s.get("source_start", 0)), float(s.get("source_end", float(s.get("source_start", 0)) + float(s["end"]) - float(s["start"])))) for s in ss]
        if sig(rev["segments"]) != sig(timeline): raise ValueError("审看记录与当前制作单的镜头或区间不一致")
    if not rev.get("production_plan") and "segments" not in rev: debt.append({"review": "current_plan_binding", "status": "needs_evidence", "reason": "需回读当前构建记录；母版字节一致不单独证明制作单被实际使用"})
    std_keys, claims = ("technical_qa", "sampled_semantic_review", "full_motion_review", "full_listening", "tone_consistency", "medical_review"), {}
    for r in (deliv, ent, rev):
        nest = r.get("reviews")
        for s in (nest if isinstance(nest, dict) else {}, r):
            for k, v in s.items():
                if (s is r and k not in std_keys and not k.endswith("_review")) or k == "source_review" or v == "see_individual_review_records": continue
                if _is_failed_review_state(v): _append_unique_debt(debt, {"review": k, "status": v})
                claims[k] = v
    for k in std_keys: claims.setdefault(k, "pending")
    for c in (deliv, ent, rev):
        for inh in c.get("quality_debt", []) or []: _append_unique_debt(debt, dict(inh)) if isinstance(inh, dict) else None
    for k, v in claims.items():
        if not _is_satisfied_review_state(v): _append_unique_debt(debt, {"review": k, "status": v})
    _report_failed_reviews(debt)
    return {"schema": "med_autocast_native_preflight/v1", "status": "passed", "read_only": True, "series_id": series, "episode_id": episode, "plan": str(plan_p), "master": str(master), "delivery": str(dp), "checked_shots": len(checked), "sources": checked, "video_bytes_equal": True, "platform_copy_equal": True, "review_claims": claims, "series_review_summary": {k: deliv[k] for k in claims if k in deliv}, "quality_debt": debt, "domain_quality_approved": False, "publication_authorized": False, "note": "原合同和交付字节一致；保留原复核声明，未重新审定证据、动态、听感或医学质量"}
