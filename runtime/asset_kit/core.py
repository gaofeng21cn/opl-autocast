#!/usr/bin/env python3
"""Shared pack/query/verify/stage core for JSONL (`mac-media-assets`) and flat JSON (`opl-autocast-assets`) repos."""
from __future__ import annotations

import argparse, json, os, re, shutil, sys, tempfile
from pathlib import Path
from typing import Any
import yaml

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "workbench/scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from _opl_file_hash import sha256_file
import domain_pack as _dp
from workbench_core.native_exec import run_compat as _v4_run_cmd
from workbench_core.node_config import get_setting as _v4_cfg_get

VISUAL_STYLES, AUDIO_KINDS, AUDIO_CATEGORIES = {"papercut_theatre", "paper_collage"}, {"audio", "music_score"}, {"sfx", "bgm"}
NOTE = "资产库提供可选起点；按当前故事适配、替换或新创，未完成当前镜头审查。"
ANIMATION_REFERENCE_NOTE = "动作库只提供可复用下限；当前镜头、风格、节奏和新效果仍由引擎自主设计。"
_POSE_ALIASES = {
    "站立": "stand_explain", "站立讲解": "stand_explain", "stand": "stand_explain",
    "连续步态": "walk_cycle", "走上前": "walk_cycle", "坐下起身": "sit_cycle", "坐站过渡": "sit_cycle",
    "连续递接报告": "handoff_action", "递接全过程": "handoff_action",
    "坐姿": "seated_consult", "问诊": "seated_consult", "坐姿问诊": "seated_consult", "seated": "seated_consult",
    "步行": "walk", "行走": "walk", "伸手": "reach", "接取": "reach", "递接": "reach", "伸手或接取": "reach",
    "指向": "pointing", "指认": "pointing", "递接报告": "handoff_report", "递交报告": "handoff_report", "给患者资料": "handoff_report",
    "papercut_desk": "papercut_desk", "剪纸半身": "papercut_desk", "剪纸桌前": "papercut_desk", "papercut_fullbody": "papercut_fullbody", "剪纸全身": "papercut_fullbody",
}
_MED_PKGS = frozenset({"mac-media-assets", "med-autocast-assets"})


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("wb") as fh: fh.write(content.encode("utf-8")); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally: tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _active_asset_cfg(workspace: Path | None = None, domain_pack: Any = None) -> dict[str, Any]:
    pack = _dp.load_domain_pack(domain_pack, workspace=workspace); alib = dict(pack.get("asset_library") or {})
    return {"pack": pack, "package_id": str(alib.get("package_id") or "opl-autocast-assets"), "repository": str(alib.get("repository") or _v4_cfg_get("asset_repository", None) or ""), "env_var": str(alib.get("env_var") or "OPL_AUTOCAST_ASSETS_ROOT"), "taxonomy": _dp.load_domain_taxonomy(pack)}


def _supports_flag(script_text: str, flag: str) -> bool:
    bare = flag.lstrip("-")
    return any(tok in script_text for tok in (f"'{bare}'", f'"{bare}"', f"'{flag}'", f'"{flag}"'))


def _effective_query_style(style: str | None, *, kind: str | None = None, category: str | None = None) -> str | None:
    return "shared_audio" if style in VISUAL_STYLES and (kind in AUDIO_KINDS or category in AUDIO_CATEGORIES) else style


def _resolve_opl_bin() -> str | None:
    for cand in (_v4_cfg_get("bin", "").strip(), str(Path(fw) / "bin/opl") if (fw := _v4_cfg_get("framework_root", "").strip()) else ""):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK): return cand
    return shutil.which("opl")


def locate_installed_companion(package_id: str = "opl-autocast-assets") -> list[Path]:
    if not (opl := _resolve_opl_bin()): return []
    try:
        cp = _v4_run_cmd([opl, "pack", "inspect", package_id, "--json"], capture_output=True, text=True, timeout=30)
        payload = json.loads(cp.stdout) if cp.returncode == 0 else {}
    except (OSError, TimeoutError, ValueError, TypeError): return []
    src = payload.get("installed") if isinstance(payload, dict) and isinstance(payload.get("installed"), dict) else (payload if isinstance(payload, dict) else {})
    pr = src.get("install_path") or src.get("dir")
    return [Path(pr).expanduser()] if isinstance(pr, str) and pr.strip() and Path(pr).expanduser().is_dir() else []


def config(workspace: Path) -> dict[str, Any]:
    p = workspace / "workbench.yaml"
    if not p.is_file(): return {}
    val = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(val, dict): raise ValueError("工作台配置应为对象，资产发现保持未完成")
    return val


def absolute(root: Path, ref: str | Path) -> Path:
    return (root / Path(ref).expanduser()).resolve()


def _is_jsonl_repo(root: Path | None) -> bool:
    return bool(root and (root / "catalog/assets.jsonl").is_file() and (root / "tools/query_assets.py").is_file())


def _is_flat_json_repo(root: Path | None) -> bool:
    return bool(root and (root / "catalog.json").is_file() and (root / "tools/query_assets.py").is_file())


def valid(root: Path | None) -> bool:
    return _is_jsonl_repo(root) or _is_flat_json_repo(root)


def locate(workspace: Path, explicit: Path | None = None, *, domain_pack: Any = None) -> tuple[Path | None, str]:
    wb = config(workspace); spec = wb.get("asset_library") or {}
    pkg = "mac-media-assets" if str(wb.get("schema") or "").startswith("medical_video_workbench") else _active_asset_cfg(workspace, domain_pack)["package_id"]
    if explicit:
        exp = absolute(workspace, explicit)
        return ((exp.parent / "med-autocast-assets").resolve(), "explicit") if (not exp.exists() and exp.name == "mac-media-assets" and valid(exp.parent / "med-autocast-assets")) else (exp, "explicit")
    if spec.get("enabled") is False: return None, "disabled"
    preferred: Path | None = None
    if raw_r := str(spec.get("root") or spec.get("repo") or ""):
        if raw_r in {"../med-autocast-assets", "../mac-media-assets"}: pkg = "mac-media-assets"
        preferred = absolute(workspace, raw_r)
        if valid(preferred) or preferred.exists(): return preferred, "workspace_config"
        if preferred.name == "mac-media-assets" and valid(preferred.parent / "med-autocast-assets"): return (preferred.parent / "med-autocast-assets").resolve(), "workspace_config"
        if raw_r not in {"../med-autocast-assets", "../mac-media-assets", "../opl-autocast-assets"}: return preferred, "workspace_config"
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    sources = Path(_v4_cfg_get("companion_sources_root", None) or codex / "opl-companion-sources")
    if pkg in _MED_PKGS:
        cands = ([Path(os.environ["MAC_MEDIA_ASSETS_ROOT"]).expanduser()] if os.environ.get("MAC_MEDIA_ASSETS_ROOT") else []) + locate_installed_companion("mac-media-assets") + [workspace.parent / "med-autocast-assets", workspace.parent / "mac-media-assets", sources / "mac-media-assets"] + ([((codex / "skills/mac-media-assets").resolve().parents[1])] if (codex / "skills/mac-media-assets").is_dir() else [])
    else:
        cands = ([Path(_v4_cfg_get("autocast_assets_root", "") or "").expanduser()] if _v4_cfg_get("autocast_assets_root", None) else []) + locate_installed_companion(pkg) + [workspace.parent / "opl-autocast-assets", Path(__file__).resolve().parents[4] / "opl-autocast-assets", sources / pkg]
    for c in cands:
        if valid(r := c.resolve()): return r, "installed_companion"
    return (preferred or (sources / "mac-media-assets" if pkg in _MED_PKGS else (workspace.parent / "opl-autocast-assets").resolve())), "install_target"


def report(workspace: Path, explicit: Path | None = None, *, domain_pack: Any = None) -> dict[str, Any]:
    acfg = _active_asset_cfg(workspace, domain_pack); root, source = locate(workspace, explicit, domain_pack=domain_pack); core_root = root
    is_med = acfg["package_id"] in _MED_PKGS or _is_jsonl_repo(root) or (root is not None and root.name in _MED_PKGS)
    if root and _is_jsonl_repo(root):
        spec = config(workspace).get("asset_library") or {}
        cache = Path(spec.get("cache_root") or os.environ.get("MAC_MEDIA_CACHE") or Path.home() / ".cache/mac-media-assets").expanduser().resolve()
        if (ptr := cache / "offline/current.json").is_file():
            full = (cache / "offline" / _read_json(ptr)["directory"]).resolve()
            if not full.is_relative_to(cache / "offline/versions"): raise ValueError("离线安装目录越界")
            if (mk := full / "offline-installation.json").is_file() and _is_jsonl_repo(full):
                rcpt = _read_json(mk)
                cd = (_read_json(root / "opl-release.lock.json").get("digest") if (root / "opl-release.lock.json").is_file() else None) or (_read_json(root / "opl-package.json").get("content_lock", {}).get("digest") if (root / "opl-package.json").is_file() else None)
                if rcpt.get("source_catalog_sha256") == sha256_file(root / "catalog/assets.jsonl") and rcpt.get("core_content_digest") == cd:
                    root, source = full, "complete_offline_installation"
    res: dict[str, Any] = {"schema": "mac_media_assets_status/v1" if is_med else "opl_autocast_assets_status/v1", "package_id": "mac-media-assets" if is_med else acfg["package_id"], "read_only": True, "status": "unavailable", "repo": str(root) if root else None, "discovery": source, "core_repo": str(core_root) if core_root else None, "repository": acfg["repository"], "blocks_production": False, "note": NOTE}
    if root is None: res["status"] = "disabled"
    elif _is_jsonl_repo(root):
        try:
            rows = _read_jsonl(root / "catalog/assets.jsonl"); st = root / "catalog/media-storage.json"
            res.update(status="available", asset_count=len({r.get("source_id", r["id"]) for r in rows}), registered_versions=len(rows), payload_files=sum(len(r.get("payload", [])) for r in rows), skill=str(root / "skills/mac-media-assets/SKILL.md"), storage_profile=_read_json(st).get("profile", "full") if st.is_file() else "full")
        except (OSError, ValueError, TypeError) as e: res.update(status="diagnostic", diagnostic=type(e).__name__)
    elif _is_flat_json_repo(root):
        cat = _read_json(root / "catalog.json")
        res.update(status="available", version=cat.get("version"), asset_count=len(cat.get("assets") or []), audio_count=len(cat.get("audio") or []), skill=str(root / "skills/opl-autocast-assets/SKILL.md"))
    return res


def ensure(workspace: Path, explicit: Path | None = None, repository: str | None = None, offline: bool = False, *, domain_pack: Any = None) -> dict[str, Any]:
    res = {**report(workspace, explicit, domain_pack=domain_pack), "read_only": False}
    pkg_id, target_repo = str(res.get("package_id") or "opl-autocast-assets"), (repository if repository is not None else str(res.get("repository") or ""))
    if (config(workspace).get("asset_library") or {}).get("auto_install") is False: return {**res, "installation": "auto_install_disabled"}
    if res["status"] in {"available", "disabled"}: return {**res, "installation": "reused_existing" if res["status"] == "available" else "disabled"}
    root = Path(res["repo"])
    if root.exists(): return {**res, "installation": "preserved_existing", "diagnostic": "配置目录已有内容，未覆盖"}
    if offline or _v4_cfg_get("companion_disable_remote_install", None) == "1": return {**res, "installation": "not_downloaded", "diagnostic": "离线模式；继续本地素材或新创"}
    if repository is None and (opl := _resolve_opl_bin()):
        try: cp = _v4_run_cmd([opl, "pack", "ensure", pkg_id, "--json"], capture_output=True, timeout=600)
        except (OSError, TimeoutError): return {**res, "installation": "framework_install_unresolved", "diagnostic": "Framework 安装未确认完成"}
        if cp.returncode: return {**res, "installation": "framework_install_failed", "diagnostic": "Framework 素材库安装失败"}
        inst = report(workspace, explicit, domain_pack=domain_pack)
        return {**inst, "read_only": False, "installation": "installed_via_framework" if inst["status"] == "available" else "framework_install_not_discovered"}
    if not target_repo or not shutil.which("git"): return {**res, "installation": "not_downloaded", "diagnostic": "缺少仓库源或 Git"}
    root.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix=".opl-media-assets-", dir=root.parent) as td:
            st = Path(td) / "repo"
            for cmd, kw in (
                (["git", "clone", "--filter=blob:none", "--no-checkout", "--depth", "1", "--single-branch", "--branch", "main", "--", target_repo, str(st)], {"timeout": 240, "env": {**os.environ, "GIT_TERMINAL_PROMPT": "0"}}),
                (["git", "-C", str(st), "sparse-checkout", "set", "--no-cone", "--stdin"], {"input": "/*\n!/payloads/\n!/records/**/files/\n", "text": True, "timeout": 120}),
                (["git", "-C", str(st), "checkout", "main"], {"timeout": 120}),
            ):
                if _v4_run_cmd(cmd, capture_output=True, **kw).returncode: return {**res, "installation": "not_downloaded", "diagnostic": "获取失败"}
            if not valid(st): return {**res, "installation": "not_downloaded", "diagnostic": "获取后目录无效"}
            if (st / "tools/verify_catalog.py").is_file():
                vc = [sys.executable, "-B", str(st / "tools/verify_catalog.py")]
                if (st / "catalog/media-storage.json").is_file():
                    vc.append("--metadata-only")
                    if bundled := _read_json(st / "catalog/media-storage.json").get("bundled_source_ids", []):
                        _v4_run_cmd(["git", "-C", str(st), "sparse-checkout", "add", *["/payloads/paper-theatre/" + i + "/" for i in bundled]], capture_output=True, timeout=120, check=True)
                if _v4_run_cmd(vc, capture_output=True, timeout=120).returncode: return {**res, "installation": "not_installed", "diagnostic": "资产库校验失败"}
            st.rename(root)
        return {**report(workspace, root, domain_pack=domain_pack), "read_only": False, "installation": "installed_and_verified"}
    except Exception: return {**res, "installation": "not_downloaded", "diagnostic": "获取或校验失败"}


def confined(root: Path, ref: str | Path) -> Path:
    p = (root / ref).resolve()
    if not p.is_relative_to(root.resolve()) or p == root.resolve(): raise ValueError("素材路径越界")
    return p


def author_id(workspace: Path, series: str | None = None) -> str | None:
    from workbench_config import load_author_profile
    try: return load_author_profile(root=workspace, series_id=series)[1].get("profile_id")
    except (OSError, ValueError, KeyError): return None


def clinician_author_policy(workspace: Path, series: str | None = None):
    from workbench_config import load_author_profile
    try: _, p = load_author_profile(root=workspace, series_id=series)
    except (OSError, ValueError, KeyError): return None
    ident, lib = (p.get("visual_identity") or {}), ((p.get("visual_identity") or {}).get("character_library") or {})
    return (p, ident, lib) if ident.get("enabled") and lib.get("default_for_clinician") else None


def clinician_role(record: dict[str, Any]) -> str | None:
    d = record.get("discovery") or {}; r = d.get("character_role")
    if r: return r if r in {"clinician", "clinician_man", "clinician_woman"} else None
    t = " ".join(str(v) for v in (record.get("id"), record.get("title"), record.get("source_id"), *(record.get("tags") or []), *(d.get("aliases") or [])) if v).casefold()
    return "clinician_woman" if any(k in t for k in ("clinician_woman", "female doctor", "女医生", "女性医生")) else ("clinician_man" if any(k in t for k in ("clinician_man", "male doctor", "男医生", "男性医生")) else ("clinician" if any(k in t for k in ("clinician", "physician", "doctor", "医师", "医生")) else None))


def clinician_pose_from_request(*values: Any) -> str | None:
    t = " ".join(str(v) for v in values if v).casefold()
    return next((p for ts, p in ((("handoff_action", "连续递接报告", "递接全过程"), "handoff_action"), (("sit_cycle", "坐站过渡", "坐下起身"), "sit_cycle"), (("walk_cycle", "连续步态", "走上前"), "walk_cycle"), (("handoff_report", "递接报告", "递交报告"), "handoff_report"), (("pointing", "point", "指向", "指认"), "pointing"), (("seated", "sit", "坐姿", "问诊"), "seated_consult"), (("walk", "步行", "行走"), "walk"), (("reach", "接取", "伸手", "递接"), "reach"), (("stand", "站姿", "站立"), "stand_explain")) if any(k in t for k in ts)), None)


def clinician_request(*values: Any) -> bool:
    t = " ".join(str(v) for v in values if v).casefold()
    return any(k in t for k in ("clinician", "physician", "doctor", "医生", "医师", "clinician_man", "clinician_woman", "男医生", "女医生", "男性医生", "女性医生"))


def _row_styles(row: dict[str, Any]) -> set[str]:
    s = (row.get("discovery") or {}).get("style")
    return {s.strip()} if isinstance(s, str) and s.strip() else ({str(i).strip() for i in s if str(i).strip()} if isinstance(s, list) and s else ({"shared_audio"} if row.get("kind") in AUDIO_KINDS else {"paper_collage"}))


def _effective_style_spec(root: Path | None, spec: dict[str, Any]) -> dict[str, Any]:
    if root and (Path(root) / "collections/papercut-coverage.json").is_file() and all(spec.get(k) is None for k in ("default_style", "allowed_styles", "allow_legacy_collage")):
        return {**spec, "default_style": "papercut_theatre", "allowed_styles": ["papercut_theatre", "shared_audio"], "allow_legacy_collage": False}
    return spec


def _style_allowed(row: dict[str, Any], spec: dict[str, Any], include_legacy: bool) -> bool:
    allowed = spec.get("allowed_styles")
    if allowed is None and (d := spec.get("default_style")): allowed = [d, "shared_audio"] if d in VISUAL_STYLES else [d]
    st = _row_styles(row); leg = st == {"paper_collage"}
    return True if (leg and include_legacy) else ((allowed is None or bool(st.intersection(allowed))) and (not leg or spec.get("allow_legacy_collage") is not False))


def author_character_query(workspace: Path, profile: dict, identity: dict, library: dict, *, pose=None, identifier=None, style=None):
    pid = profile["profile_id"]
    if identifier and not identifier.startswith(f"author:{pid}/"): raise ValueError("作者人物素材与当前系列作者不一致")
    root = confined(workspace, library["root"]); idx = _read_json(confined(root, library.get("poses", "poses.json"))); sel_p = _POSE_ALIASES.get(pose, pose); assets = []
    for pose_id, item in (idx.get("poses") or {}).items():
        if sel_p and sel_p != pose_id: continue
        rp = confined(root, item["record"]); rec = _read_json(rp)
        if rec.get("id") != item["id"] or rec.get("revision") != item["revision"]: raise ValueError("作者姿态索引与原记录不一致")
        if rec.get("reuse_scope") != {"kind": "author", "id": pid}: raise ValueError("作者人物范围不匹配")
        aid = f"author:{pid}/{rec['id']}@{rec['revision']}"
        if (identifier and identifier != aid) or (style and style not in _row_styles({"discovery": rec.get("discovery") or {}})): continue
        assets.append({"id": aid, "source_id": rec["id"], "revision": rec["revision"], "pose": pose_id, "title": rec.get("title"), "kind": rec.get("kind"), "reuse_scope": rec["reuse_scope"], "discovery": rec.get("discovery") or {}, "registration": rec.get("registration"), "content_bounds": rec.get("content_bounds"), "human_scale": rec.get("human_scale"), "resolved_payloads": [{"role": pt.get("role"), "path": str(confined(rp.parent, pt["path"])), "exists": confined(rp.parent, pt["path"]).is_file()} for pt in rec.get("files", [])], "review_boundary": rec.get("review")})
    return {"schema": "med_autocast_asset_query/v1", "library": "author_private", "status": "available" if assets else "needs_author_pose", "read_only": True, "author_id": pid, "identity_reference": str(confined(workspace, identity["character_reference"])), "count": len(assets), "assets": assets, "blocks_production": False, "quality_debt": [] if assets else ["作者姿态尚缺；沿当前作者母版补齐。"], "note": "角色默认使用当前作者形象。"}


def effective_asset_row(root: Path, row: dict[str, Any]) -> dict[str, Any]:
    cur_p = root / "collections/curation.json"; cur = _read_json(cur_p) if cur_p.exists() else {"assets": {}}
    if not isinstance(cur, dict) or not isinstance(cur.get("assets"), dict): raise ValueError("策展登记不可读")
    dec = cur["assets"].get(row["id"], row.get("curation", {}))
    if (mk := root / "offline-installation.json").is_file() and (oid := row.get("delivery", {}).get("source_asset_id")) and (orig := _read_json(mk).get("source_library_root")):
        c2 = _read_json(Path(orig) / "collections/curation.json").get("assets")
        if not isinstance(c2, dict): raise ValueError("来源策展登记不可读")
        if oid in c2: dec = {**dec, **{k: c2[oid][k] for k in ("status", "reason", "review_boundary") if k in c2[oid]}}
    if not isinstance(dec, dict) or not isinstance(dec.get("review_boundary", {}), dict): raise ValueError("策展决定必须是对象")
    bd = {**row.get("review_boundary", {}), **dec.get("review_boundary", {})}
    if row.get("delivery", {}).get("encoding_review") == "pending":
        bd["encoding"] = "pending"
        for f in ("static", "motion", "listening"):
            if bd.get(f) not in (None, "not_applicable"): bd[f] = "pending"
    return {**row, "curation": dec, "review_boundary": bd}


def query(
    workspace: Path, *, explicit=None, text=None, kind=None, scope=None, series=None, include_author_assets=False, include_reference=False,
    category=None, action=None, story_role=None, medium=None, collection=None, maturity=None, limit=None, character_role=None, pose=None,
    asset_id=None, all_versions=False, character_context=None, topic=None, system=None, patient_task=None, style=None, pack=None,
    pair_group=None, state_role=None, layering=None, usable_for=None, include_legacy=False, domain_pack=None,
):
    policy = clinician_author_policy(workspace, series)
    if policy and (character_role or text or asset_id or character_context == "generic"):
        prof, ident, lib = policy; req = str(character_role or text or "").replace(" ", "").casefold()
        aliases = {str(v).replace(" ", "").casefold() for v in lib.get("request_aliases", [])} | {"医生", "男医生", "男性医生", "女医生", "女性医生", "主讲医生", "讲解医生", "作者医生", "doctor", "physician", "clinician", "clinician_man", "clinician_woman", "male doctor", "female doctor", "presenter", str(prof.get("profile_id", "")).casefold(), str(prof.get("display_name", "")).replace(" ", "").casefold()}
        if req in aliases or clinician_request(character_role, text, asset_id) or character_context == "generic" or str(asset_id or "").startswith(f"author:{prof.get('profile_id')}/"):
            return author_character_query(workspace, prof, ident, lib, pose=pose or clinician_pose_from_request(character_role, text, asset_id), identifier=asset_id if str(asset_id or "").startswith("author:") else None, style=style)
    st = report(workspace, explicit, domain_pack=domain_pack); res = {**st, "schema": "med_autocast_asset_query/v1", "library": "external", "count": 0, "assets": []}
    if st["status"] != "available": return res
    root = Path(st["repo"])
    if _is_flat_json_repo(root) and not _is_jsonl_repo(root):
        cmd = [sys.executable, str(root / "tools/query_assets.py")] + (["--query", str(text)] if text else []) + (["--category", str(category)] if category else [])
        cp = _v4_run_cmd(cmd, capture_output=True, text=True, timeout=60, check=False)
        if cp.returncode == 0 and cp.stdout.strip():
            parsed = json.loads(cp.stdout); rows = parsed.get("assets", parsed) if isinstance(parsed, dict) else parsed
            rows = rows[:limit] if (limit is not None and isinstance(rows, list)) else rows
            res.update(assets=rows, count=len(rows) if isinstance(rows, list) else 0)
        return res
    spec = _effective_style_spec(root, config(workspace).get("asset_library") or {})
    filtered = bool(spec.get("default_style") or spec.get("allowed_styles") is not None or spec.get("allow_legacy_collage") is False)
    eff_style = _effective_query_style(style or (spec.get("default_style") if not include_legacy else None), kind=kind, category=category)
    qt = root / "tools/query_assets.py"; qt_txt = qt.read_text(encoding="utf-8", errors="ignore") if qt.is_file() else ""
    cmd = [sys.executable, "-B", str(qt), "--json"]
    for fl, val in (("--query", text), ("--kind", kind), ("--scope", scope), ("--series", series), ("--author-id", author_id(workspace, series)), ("--category", category), ("--action", action), ("--story-role", story_role), ("--medium", medium), ("--collection", collection), ("--maturity", maturity), ("--limit", None if filtered else limit), ("--character-role", character_role), ("--pose", pose), ("--id", asset_id)):
        if val: cmd.extend([fl, str(val)])
    for fl, val in (("--topic", topic), ("--system", system), ("--patient-task", patient_task), ("--pack", pack), ("--pair-group", pair_group), ("--state-role", state_role), ("--layering", layering), ("--usable-for", usable_for), ("--style", eff_style)):
        if val and _supports_flag(qt_txt, fl): cmd.extend([fl, str(val)])
    cmd.extend([fl for ok, fl in ((include_author_assets, "--include-author-assets"), (include_reference, "--include-reference"), (all_versions, "--all-versions")) if ok])
    try:
        env = {**os.environ, **({"MAC_MEDIA_CACHE": str(Path(spec["cache_root"]).expanduser())} if spec.get("cache_root") else {})}
        cp = _v4_run_cmd(cmd, capture_output=True, text=True, timeout=30, env=env)
        if cp.returncode: raise ValueError("query_failed")
        rows = json.loads(cp.stdout)
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows): raise ValueError("invalid_query_output")
        rows = [effective_asset_row(root, r) for r in rows]
        c_rows = [r for r in rows if clinician_role(r)] if policy else []
        if c_rows and (asset_id or character_role or text or character_context == "generic"):
            return author_character_query(workspace, *policy, pose=pose or clinician_pose_from_request(character_role, text, asset_id, *(v for r in c_rows for v in (r.get("id"), r.get("source_id"), r.get("title")))), style=style)
        if policy: rows = [r for r in rows if not clinician_role(r)]
        aid_sel = author_id(workspace, series)
        rows = [r for r in rows if (not eff_style or eff_style in _row_styles(r)) and _style_allowed(r, spec, include_legacy) and (include_author_assets or (r.get("reuse_scope") or {}).get("kind") != "author" or r["reuse_scope"].get("id") == aid_sel) and (include_reference or kind == "reference_frame" or (r.get("review_boundary", {}).get("admission") != "reference_only" and r.get("curation", {}).get("status") not in {"needs_rebuild", "superseded"}))]
        if filtered and limit is not None: rows = rows[:limit]
        for r in rows:
            cached = {pt["path"]: pt.get("resolved_path") for pt in r.get("storage", {}).get("files", [])}
            r["resolved_payloads"] = [{"role": it.get("role"), "path": str(c := Path(cached[it["path"]]) if cached.get(it["path"]) else confined(root, it["path"])), "exists": c.is_file()} for it in r.get("payload", [])]
        res.update(assets=rows, count=len(rows))
    except (OSError, ValueError, KeyError, TimeoutError) as e: res.update(status="diagnostic", diagnostic=type(e).__name__)
    return res


def animation_reference(workspace: Path, *, explicit=None, text=None, series=None, action=None, story_role=None, medium=None, collection=None, limit=12, style=None, include_legacy=False, domain_pack=None):
    st = report(workspace, explicit, domain_pack=domain_pack)
    res = {**st, "schema": "med_autocast_animation_reference/v1", "library": "external", "status": "available" if st.get("status") == "available" else "unavailable", "baseline_only": True, "creative_ceiling": "open", "note": ANIMATION_REFERENCE_NOTE, "query": {"text": text, "series": series, "action": action, "story_role": story_role, "medium": medium, "collection": collection, "style": style}, "candidates": [], "quality_debt": []}
    if st.get("status") != "available": return {**res, "quality_debt": ["资产库不可用；继续本地素材或新创"]}
    sel: dict[str, dict[str, Any]] = {}
    for kind, prio, role in (("motion_recipe", 100, "motion_baseline"), ("code_component", 95, "motion_baseline"), ("component", 85, "layered_part"), ("transparent_subject", 75, "character_or_subject"), ("medical_cutout", 70, "medical_layer"), ("environment", 60, "environment"), ("environment_plate", 55, "environment")):
        fd = query(workspace, explicit=explicit, text=text, kind=kind, series=series, action=action, story_role=story_role, medium=medium, collection=collection, style=style, include_legacy=include_legacy, domain_pack=domain_pack)
        if fd.get("status") != "available": res["quality_debt"].append({"kind": kind, "diagnostic": fd.get("diagnostic", fd.get("status"))}); continue
        for r in fd.get("assets", []):
            if ident := r.get("id"):
                sel[ident] = {**r, "reference_role": role, "reference_priority": prio, "reference_score": prio * 1000 + (r.get("search_match") or {}).get("score", 0), "reference_mode": "baseline_reference"}
    cands = sorted(sel.values(), key=lambda x: (-x["reference_score"], x.get("display_title", x.get("title", ""))))[:limit]
    return {**res, "candidates": cands, "count": len(cands), "matched_count": len(sel), **({"quality_debt": ["没有匹配的动画基线"]} if not cands else {})}


def collections(workspace: Path, explicit=None, *, domain_pack=None):
    st = report(workspace, explicit, domain_pack=domain_pack)
    res = {**st, "assemblies": [], "event_kits": [], "audio": [], "packs": [], "papercut_coverage": None, "blocks_production": False}
    if st["status"] != "available": return res
    root = Path(st["repo"])
    for fn, key, fld in (("assemblies.json", "assemblies", "assemblies"), ("event-kits.json", "event_kits", "kits"), ("audio.json", "audio", "assets"), ("packs.json", "packs", "packs")):
        if (p := root / "collections" / fn).is_file():
            try: res[key] = _read_json(p).get(fld, [])
            except (OSError, ValueError): res.setdefault("quality_debt", []).append("集合登记不可读：" + fn)
    if (cov := root / "collections/papercut-coverage.json").is_file():
        try: d = _read_json(cov); res["papercut_coverage"] = {"style_contract": d.get("style_contract"), "summary": d.get("summary")}
        except (OSError, ValueError): res.setdefault("quality_debt", []).append("集合登记不可读：papercut-coverage.json")
    return res


def character_coverage(workspace: Path, explicit=None, *, domain_pack=None):
    st = report(workspace, explicit, domain_pack=domain_pack); res = {**st, "schema": "med_autocast_character_coverage/v1", "roles": [], "missing": [], "blocks_production": False}
    if st["status"] != "available": return res
    try:
        cp = _v4_run_cmd([sys.executable, "-B", str(Path(st["repo"]) / "tools/audit_character_coverage.py")], capture_output=True, text=True, timeout=30)
        if cp.returncode: raise ValueError("coverage_audit_failed")
        res.update(json.loads(cp.stdout))
    except (OSError, ValueError, KeyError, TimeoutError) as e: res.update(status="diagnostic", diagnostic=type(e).__name__)
    return res


def motion_registration_readback(record: dict[str, Any], directory: Path) -> dict[str, Any]:
    copied, ref = _read_json(directory / "library-record.json"), (record.get("registration") or {}).get("frames_ref")
    seq = confined(directory, ref) if ref else None
    ok = copied.get("registration") == record.get("registration") and seq is not None and seq.is_file()
    status = "preserved" if ok else "diagnostic"
    return {"registration_readback": {"status": status, "scope": "motion_package_registration", "checked_files": [ref] if ref else [], "checked_assets": [], "mismatches": [] if ok else ["motion_registration"]}, "motion_recipe_readback": {"sequence": str(seq) if seq else None, "status": status, "current_shot": "pending"}}


def register_animation_reference(project: Path | str, selected: dict, row: dict, record: dict, imported: dict):
    if record.get("kind") not in {"motion_recipe", "code_component"}: return None
    proj_p = Path(project).resolve(); mp = proj_p / selected.get("assets", "asset_manifest.json")
    if not mp.is_file(): imported.setdefault("quality_debt", []).append("animation_reference_manifest_missing"); return None
    man = _read_json(mp); refs = man.setdefault("animation_references", []); d = Path(imported["directory"]).resolve()
    try: entry, lrec = (d / record.get("entry", "index.html")).resolve(), (d / "library-record.json").resolve(); eref, rref = str(entry.relative_to(proj_p)), str(lrec.relative_to(proj_p))
    except ValueError as e: raise ValueError("动画动作包入口越出当前项目") from e
    if not entry.is_file() or not lrec.is_file(): raise ValueError("动画动作包缺少入口或本地记录")
    ref = {"package": "mac-media-assets", "external_asset_id": row["id"], "source_id": row.get("source_id"), "revision": row.get("revision"), "kind": record.get("kind"), "library_record": rref, "library_record_sha256": sha256_file(lrec), "entry": eref, "mode": "baseline_reference", "creative_ceiling": "open", "shots": [], "current_shot_review": "pending", "dependencies": record.get("dependencies", []), "discovery": row.get("discovery", {}), "note": ANIMATION_REFERENCE_NOTE}
    same = [x for x in refs if x.get("external_asset_id") == row["id"]]
    if same and same[0] != ref: raise ValueError("当前项目已有不同入口的同一动画基线")
    if not same: refs.append(ref); _atomic_write_text(mp, json.dumps(man, ensure_ascii=False, indent=2) + "\n")
    return ref


def use(workspace: Path, project: str | Path, identifier: str, explicit=None, asset_id=None, *, include_legacy=False, domain_pack=None):
    workspace = workspace.resolve()
    from animation_library import IMAGE_SUFFIXES, archive, digest, is_character_image, read, reuse, save_curation, write
    if identifier.startswith("author:"):
        pp = confined(workspace, project); pc = read(pp / "project.json"); pol = clinician_author_policy(workspace, pc.get("series_id"))
        if not pol: raise ValueError("当前系列未配置作者人物素材")
        prof, _, lib = pol; pfx = f"author:{prof['profile_id']}/"
        if not identifier.startswith(pfx): raise ValueError("作者人物素材与当前系列作者不一致")
        sid, rev = identifier[len(pfx):].rsplit("@", 1); imp = reuse(workspace, confined(workspace, lib["root"]), pp, sid, rev, asset_id)
        if imp.get("status") == "copied_and_verified" and (rec := read(confined(workspace, lib["root"]) / "entries" / sid / rev / "record.json")).get("kind") == "motion_recipe":
            imp.update(motion_registration_readback(rec, Path(imp["directory"])))
        return {**imp, "author_asset_id": identifier, "library": "author_private", "blocks_production": False}
    st = report(workspace, explicit, domain_pack=domain_pack); res = {"status": "not_imported", "blocks_production": False, "note": NOTE}
    if st["status"] != "available": return {**res, "quality_debt": ["资产库不可用，可继续本地素材或新创"]}
    root = Path(st["repo"]); rows = _read_jsonl(root / "catalog/assets.jsonl") + (_read_jsonl(root / "catalog/reference-assets.jsonl") if (root / "catalog/reference-assets.jsonl").is_file() else [])
    row = next((x for x in rows if x["id"] == identifier), None)
    if row is None and (root / "catalog/delivery-report.json").is_file():
        al = _read_json(root / "catalog/delivery-report.json").get("aliases", {}).get(identifier)
        if row := next((x for x in rows if x["id"] == al), None): identifier = row["id"]
    if not row: return {**res, "quality_debt": ["未找到所选精确资产 ID"]}
    spec = _effective_style_spec(root, config(workspace).get("asset_library") or {})
    if not _style_allowed(row, spec, include_legacy): return {**res, "external_asset_id": identifier, "quality_debt": [f"风格白名单排除了 {', '.join(sorted(_row_styles(row)))}"]}
    orig_rb = row.get("review_boundary")
    try: row = effective_asset_row(root, row)
    except (ValueError, OSError) as e: return {**res, "quality_debt": ["无法读取策展决定：" + type(e).__name__]}
    if row.get("kind") == "reference_frame" or row.get("review_boundary", {}).get("admission") == "reference_only": return {**res, "quality_debt": ["静态参考不能作为可运动纸件导入"], "asset": row}
    if row.get("curation", {}).get("status") in {"needs_rebuild", "superseded"}: return {**res, "quality_debt": [row["curation"].get("reason", "该版本已退出推荐")], "asset": row}
    if not (rref := row.get("portable_record")): return {**res, "quality_debt": ["缺少独立原记录"]}
    rp = confined(root, rref)
    if row.get("portable_record_sha256") and digest(rp) != row["portable_record_sha256"]: raise ValueError("资产原记录字节已变化")
    rec, pp = read(rp), confined(workspace, project); sel = read(pp / "project.json")
    if clinician_role(rec) and (pol := clinician_author_policy(workspace, sel.get("series_id"))):
        return {"status": "not_imported", "blocks_production": False, "external_asset_id": identifier, "replacement": {"library": "author_private", "author_id": pol[0].get("profile_id")}, "quality_debt": ["当前作者档案指定作者医生形象"]}
    sc = rec.get("reuse_scope") or {}
    if sc.get("kind") == "author" and sc.get("id") != author_id(workspace, sel["series_id"]): return {**res, "quality_debt": ["作者身份与资产复用范围不一致"]}
    if rec["id"] != row["source_id"] or rec["revision"] != row["revision"]: raise ValueError("外库原记录与索引身份不一致")
    resolved_media, src_id, prep_scale = {}, identifier, None
    def _run_lib_tool(tool_name: str, extra: list[str]):
        tl = root / "tools" / tool_name
        if not tl.is_file(): return None
        txt = tl.read_text(encoding="utf-8", errors="ignore")
        cmd = [sys.executable, "-B", str(tl), *extra] + (["--runtime-only"] if _supports_flag(txt, "--runtime-only") else []) + (["--cache", str(Path(spec["cache_root"]).expanduser())] if spec.get("cache_root") else []) + (["--offline"] if (spec.get("offline") or spec.get("auto_fetch") is False) else []) + (["--max-bytes", str(spec["cache_limit_bytes"])] if spec.get("cache_limit_bytes") is not None else [])
        return txt, cmd
    if any(not confined(root, pt["path"]).is_file() for pt in ([p for p in row["payload"] if p.get("role") != "sample"] or row["payload"])):
        t_info = _run_lib_tool("media_store.py", ["fetch", "--id", identifier])
        if not t_info: return {**res, "quality_debt": ["媒体尚未安装且不支持按需获取"]}
        if include_legacy or (_row_styles(row) == {"paper_collage"} and _supports_flag(t_info[0], "--include-legacy")): t_info[1].append("--include-legacy")
        try: cp = _v4_run_cmd(t_info[1], capture_output=True, text=True, timeout=240)
        except (OSError, TimeoutError) as e: return {**res, "quality_debt": ["媒体获取未完成：" + type(e).__name__]}
        if cp.returncode: return {**res, "quality_debt": ["所选媒体获取未完成"], "media_fetch": json.loads(cp.stdout) if cp.stdout.strip() else {"status": "diagnostic"}}
        resolved_media = json.loads(cp.stdout)["resolved"]
    if not row.get("delivery") and (p_info := _run_lib_tool("prepare_media.py", ["--id", identifier])):
        try: pr = _v4_run_cmd(p_info[1], capture_output=True, text=True, timeout=240); prep = json.loads(pr.stdout)
        except (OSError, ValueError, TimeoutError) as e: return {**res, "quality_debt": ["无损使用版准备未完成：" + type(e).__name__]}
        if pr.returncode: return {**res, "quality_debt": ["无损使用版准备未完成：" + prep.get("reason", "")]}
        if prep.get("status") == "prepared": row, rec, resolved_media, identifier, prep_scale = prep["row"], prep["record"], prep["resolved"], prep["row"]["id"], prep.get("human_scale")
    files = []
    for it in rec["files"]:
        matches = [pt for pt in row["payload"] if pt["path"].endswith(f"/{row['source_id']}/{row['revision']}/{it['path']}")]
        if len(matches) != 1: raise ValueError("缺少精确载荷映射")
        src = Path(resolved_media[matches[0]["path"]]) if matches[0]["path"] in resolved_media else confined(root, matches[0]["path"])
        if it.get("role") == "sample" and not src.is_file():
            if it["sha256"] != matches[0]["sha256"] or it["bytes"] != matches[0]["bytes"]: raise ValueError("载荷字节与所选版本不一致")
            files.append({"source": None, "path": it["path"], "role": "sample", "sha256": it["sha256"], "bytes": it["bytes"]}); continue
        if digest(src) != it["sha256"] or it["sha256"] != matches[0]["sha256"]: raise ValueError("载荷字节与所选版本不一致")
        files.append({"source": str(src), "path": it["path"], "role": it.get("role", "payload")})
    local = workspace / "assets/paper-theatre"
    if archive(local, rec, files)["revision"] != rec["revision"]: raise ValueError("独立原记录无法重建原版本")
    dec = {**row.get("curation", {}), "review_boundary": row.get("review_boundary", {}), **({"external_library_root": str(root)} if (root / "collections/curation.json").is_file() else {})}
    if row.get("delivery", {}).get("source_asset_id") and (root / "offline-installation.json").is_file() and (org := read(root / "offline-installation.json").get("source_library_root")): dec.update(external_library_root=org, external_asset_id=row["delivery"]["source_asset_id"])
    if src_id != identifier: dec["external_asset_id"] = src_id
    save_curation(local, identifier, dec)
    imp = reuse(workspace, local, project, rec["id"], rec["revision"], asset_id)
    if imp.get("status") == "copied_and_verified":
        if ar := register_animation_reference(pp, sel, row, rec, imp): imp["animation_reference"] = ar
        mp = confined(pp, sel.get("assets", "asset_manifest.json")); s_assets = rec.get("asset_bundle") or [rec.get("asset") or rec]
        act_m = {x["asset_id"]: x for x in read(mp).get("assets", [])} if imp.get("imported_assets") and mp.is_file() else {}
        chk, mm = [], []
        for sa, ta in zip(s_assets, imp.get("imported_assets", [])):
            if (ex := sa.get("registration")) is not None:
                chk.append(ta["asset_id"])
                if act_m.get(ta["asset_id"], {}).get("registration") != ex: mm.append(ta["asset_id"])
        imp["registration_readback"] = {"status": "diagnostic" if mm else ("preserved" if chk else "not_applicable"), "checked_assets": chk, "mismatches": mm}
        if mm: imp.setdefault("quality_debt", []).append("原件连接点未完整进入本集素材清单：" + ", ".join(mm))
        if rec.get("kind") == "motion_recipe": imp.update(motion_registration_readback(rec, Path(imp["directory"])))
        tids = {x["asset_id"] for x in imp.get("imported_assets", [])}
        if tids and mp.is_file():
            man, chg, evd = read(mp), False, Path(imp["directory"]) / "evidence"
            ev = (evd / "usage.md") if (evd / "usage.md").is_file() else (next((p for p in sorted(evd.iterdir()) if p.is_file() and p.suffix.lower() in (IMAGE_SUFFIXES | {".md", ".markdown"})), None) if evd.is_dir() else None)
            for it in man.get("assets", []):
                if it["asset_id"] in tids and it.get("medical") is True and not it.get("medical_reference") and ev: it["medical_reference"] = str(ev.resolve().relative_to(pp)); chg = True
            if chg: write(mp, man)
        scale = prep_scale or (read(root / "collections/character-scale.json").get("assets", {}).get(identifier) if (root / "collections/character-scale.json").is_file() else None)
        if scale:
            if scale.get("source_asset_id") != identifier or scale.get("source_sha256") not in {x["sha256"] for x in rec["files"] if x["path"] == rec["entry"]}: raise ValueError("人物尺度与素材版本不一致")
            man = read(mp); app_ids = {it["asset_id"] for it in man.get("assets", []) if it["asset_id"] in tids and is_character_image(it, it["path"])}
            for it in man.get("assets", []):
                if it["asset_id"] in app_ids: it["human_scale"] = scale
            if app_ids: write(mp, man)
            imp["human_scale_readback"] = {"status": ("preserved" if all(x.get("human_scale") == scale for x in read(mp)["assets"] if x["asset_id"] in app_ids) else "diagnostic") if app_ids else "not_applicable", "source_asset_id": identifier, "calibration_status": (scale.get("calibration") or {}).get("status", "pending")}
        _atomic_write_text(Path(imp["directory"]) / "external-source.json", json.dumps({"package_id": st.get("package_id") or "mac-media-assets", "asset_id": row["id"], "revision": row["revision"], "repository": st.get("repository"), "original_review_boundary": orig_rb, "effective_review_boundary": row.get("review_boundary"), "curation": row.get("curation"), "discovery": row.get("discovery"), "human_scale": scale, "current_shot_review": "pending"}, ensure_ascii=False, indent=2) + "\n")
    return {**imp, "external_asset_id": identifier, "effective_review_boundary": row.get("review_boundary"), "curation": row.get("curation"), "blocks_production": False}


def use_collection(workspace: Path, project: str | Path, identifier: str, explicit=None, *, include_legacy=False, domain_pack=None):
    inv = collections(workspace, explicit, domain_pack=domain_pack)
    sel = next((x for x in inv["assemblies"] + inv["event_kits"] if x["id"] == identifier), None)
    res: dict[str, Any] = {"status": "not_imported", "collection": identifier, "imports": [], "quality_debt": [], "blocks_production": False}
    if not sel: return {**res, "quality_debt": ["未找到组合"]}
    for pt in sel.get("parts", []):
        try:
            it = use(workspace, project, pt["asset_id"], explicit, include_legacy=include_legacy, domain_pack=domain_pack); res["imports"].append(it)
            if it.get("status") != "copied_and_verified": res["quality_debt"].extend(it.get("quality_debt", ["部件未导入"]))
        except (OSError, ValueError, KeyError) as e: res["quality_debt"].append({"asset_id": pt.get("asset_id"), "diagnostic": type(e).__name__})
    copied = [x for x in res["imports"] if x.get("status") == "copied_and_verified"]
    if copied:
        d = confined(workspace, project) / "library-collections"; d.mkdir(parents=True, exist_ok=True)
        rcpt = d / (sel["id"].replace("/", "_").replace("\\", "_") + ".json")
        _atomic_write_text(rcpt, json.dumps({"collection": sel, "imports": copied, "current_shot_review": "pending", "locks_story": False}, ensure_ascii=False, indent=2) + "\n")
        res.update(status="copied_with_debt" if res["quality_debt"] else "copied_and_verified", receipt=str(rcpt))
    return res


def _validate_papercut_item(raw: dict, taxonomy: dict, base: Path, private_root: Path) -> dict[str, Any]:
    if not isinstance(raw, dict): raise ValueError("沉淀清单的资产条目应为对象")
    it = dict(raw); ident = str(it.get("id") or ""); rs = it.get("reuse_scope") or {}
    if ident.lower().startswith("author:") or any(n in ident.lower() for n in ("dr_mie", "drmie")) or it.get("kind") == "brand" or it.get("scope") == "author" or (isinstance(rs, dict) and rs.get("kind") == "author"):
        raise ValueError("作者私有形象与品牌素材请归入 profiles/authors/ 私有层")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", ident) or not str(it.get("title") or "").strip(): raise ValueError("沉淀需要合法的资产 ID 和非空标题")
    disc = dict(it.get("discovery") or {}); cat = it.get("category", disc.get("category"))
    if cat not in {c["id"] for c in taxonomy.get("categories", [])}: raise ValueError(f"{ident} 分类无效")
    syms = it.get("medical_systems", it.get("system", disc.get("medical_systems", []))); syms = [syms] if isinstance(syms, str) else syms
    if not isinstance(syms, list) or any(not isinstance(v, str) for v in syms): raise ValueError(f"{ident} medical_systems 应为列表")
    syms = list(dict.fromkeys(t.strip() for g in syms for t in g.split(",") if t.strip()))
    if not syms or (set(syms) - {s["id"] for s in taxonomy.get("medical_systems", [])}): raise ValueError(f"{ident} 临床系统无效")
    tier = it.get("pack_tier", disc.get("pack_tier", "papercut-specialty"))
    if tier not in ("papercut-core", "papercut-specialty"): raise ValueError(f"{ident} pack_tier 无效")
    pair, state = it.get("pair_group") or it.get("pair_group_id") or disc.get("pair_group_id"), it.get("state_role", disc.get("state_role"))
    if pair and state not in ("normal", "relieved", "pathology"): raise ValueError(f"{ident} state_role 无效")
    it.update(pack_tier=tier, medical_systems=syms, discovery={**disc, "category": cat}, **({"pair_group_id": pair, "state_role": state} if pair else {}))
    def _sp(ref):
        if not isinstance(ref, (str, Path)) or not ref: raise ValueError(f"{ident} 缺少源文件路径")
        p = absolute(base, ref)
        if p.is_relative_to(private_root): raise ValueError("作者私有素材请归入 profiles/authors/")
        if not p.is_file(): raise ValueError(f"{ident} 找不到源文件 {p}")
        return str(p)
    mode = it.get("mode", "single")
    if mode == "single": it["source"] = _sp(it.get("source"))
    elif mode == "bundle":
        pts = it.get("parts")
        if not isinstance(pts, list) or not pts or any(not isinstance(p, dict) or not p.get("part_id") for p in pts): raise ValueError(f"{ident} bundle parts 无效")
        it["parts"] = [{**p, "source": _sp(p.get("source"))} for p in pts]
    elif mode == "puppet_rig":
        it["atlas_png"], it["rig_json"] = _sp(it.get("atlas_png") or it.get("atlas_source")), _sp(it.get("rig_json"))
        if not isinstance(it.get("nominal_height_cm"), (int, float)) or it["nominal_height_cm"] <= 0: raise ValueError(f"{ident} puppet_rig nominal_height_cm 无效")
    else: raise ValueError(f"{ident} mode 应为 single/bundle/puppet_rig")
    return it


def precipitate(workspace: Path, *, spec=None, identifier=None, title=None, source=None, category=None, system=None, pack_tier=None, pair_group=None, state_role=None, mode=None, medical=None, usage_notes=None, prompt=None, project=None, explicit=None, domain_pack=None):
    workspace = Path(workspace).resolve(); base = workspace
    direct = {k: v for k, v in {"id": identifier, "title": title, "category": category, "medical_systems": system, "pack_tier": pack_tier, "pair_group": pair_group, "state_role": state_role, "mode": mode, "medical": medical, "usage_notes": usage_notes, "prompt": prompt}.items() if v is not None}
    if spec is not None:
        if direct or source is not None: raise ValueError("请使用 --spec 清单或单件参数")
        payload = spec if isinstance(spec, dict) else _read_json(sp := absolute(workspace, spec))
        if not isinstance(spec, dict): base = sp.parent
    elif mode in ("bundle", "puppet_rig") and source is not None:
        sp = absolute(workspace, source); base = sp.parent; opts = _read_json(sp)
        if not isinstance(opts, dict): raise ValueError("bundle/puppet_rig --source 应指向 JSON 清单")
        payload = {**opts, **direct}
    else: payload = {**direct, "source": source}
    items = payload.get("assets", [payload]) if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items: raise ValueError("沉淀清单需包含至少一件资产")
    root, _ = locate(workspace, explicit, domain_pack=domain_pack)
    if root is None or not valid(root): raise ValueError("公共资产库不可用")
    tax = _read_json(root / "collections/taxonomy.json") if (root / "collections/taxonomy.json").is_file() else _active_asset_cfg(workspace, domain_pack)["taxonomy"]
    items = [_validate_papercut_item(i, tax, base, (workspace / "profiles/authors").resolve()) for i in items]
    if len({i["id"] for i in items}) != len(items): raise ValueError("资产 ID 必须唯一")
    pp = confined(workspace, project) if project is not None else None
    if pp is not None and not (pp / "project.json").is_file(): raise ValueError("--project 需含 project.json")
    py = str(workspace / ".venv/bin/python3") if (workspace / ".venv/bin/python3").is_file() else sys.executable
    with tempfile.TemporaryDirectory(prefix="opl-papercut-") as td:
        sp_f = Path(td) / "spec.json"; sp_f.write_text(json.dumps({"assets": items}, ensure_ascii=False))
        pk = _v4_run_cmd([py, "-B", str(root / "tools/pack_papercut_asset.py"), "pack", "--root", str(root), "--spec", str(sp_f)], capture_output=True, text=True, timeout=600)
    if pk.returncode: raise ValueError("剪纸打包失败：" + ((pk.stderr.strip().splitlines() or ["无诊断"])[-1]))
    assets = json.loads(pk.stdout)["packed"]
    chk = _v4_run_cmd([py, "-B", str(root / "tools/verify_catalog.py"), "--root", str(root), "--metadata-only"], capture_output=True, text=True, timeout=240)
    ver = json.loads(chk.stdout) if chk.stdout.strip() else {}
    if chk.returncode or ver.get("errors") != []: return {"status": "verification_failed", "packed": assets, "errors": ver.get("errors") or [chk.stderr.strip() or "校验无结果"]}
    if pp is not None:
        for a in assets: a["import"] = use(workspace, pp, a["id"], explicit=root, domain_pack=domain_pack)
    return {"status": "packed_with_import_debt" if (pp is not None and any(a["import"].get("status") != "copied_and_verified" for a in assets)) else "packed_and_verified", "packed": assets, "errors": [], "drifted_files": ver.get("drifted_files", [])}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", nargs="?", default="status", choices=["status", "ensure", "query", "stage", "animation-reference", "use", "collections", "character-coverage", "use-collection", "precipitate"])
    ap.add_argument("--workspace", type=Path, default=Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", ".")))
    ap.add_argument("--root", type=Path); ap.add_argument("--domain-pack", default=""); ap.add_argument("--offline", action="store_true")
    for n in ("query", "kind", "scope", "series", "id", "project", "category", "motion-action", "story-role", "medium", "style", "collection", "maturity", "character-role", "pose", "topic", "patient-task", "pack", "pair-group", "state-role", "layering", "usable-for", "title", "usage-notes", "prompt", "pack-tier"):
        ap.add_argument("--" + n)
    ap.add_argument("--asset-id", action="append", default=[]); ap.add_argument("--system", action="append"); ap.add_argument("--spec", type=Path); ap.add_argument("--source", type=Path)
    ap.add_argument("--mode", choices=["single", "bundle", "puppet_rig"]); ap.add_argument("--medical", action=argparse.BooleanOptionalAction); ap.add_argument("--character-context", choices=["generic"]); ap.add_argument("--limit", type=int)
    for f in ("include-author-assets", "include-reference", "include-legacy", "all-versions"): ap.add_argument("--" + f, action="store_true")
    a = ap.parse_args(); ws, dp = a.workspace.resolve(), a.domain_pack or None
    try:
        if a.action == "stage":
            st = report(ws, a.root, domain_pack=dp)
            if st["status"] != "available": print(json.dumps(st, ensure_ascii=False, indent=2)); return 0
            if not a.project: raise SystemExit("--project is required for stage")
            cmd = [sys.executable, str(Path(st["repo"]) / "tools/query_assets.py"), "--stage-to-project", str((ws / a.project).resolve())] + [x for aid in a.asset_id for x in ("--asset-id", aid)]
            print(_v4_run_cmd(cmd, capture_output=True, text=True, timeout=120, check=True).stdout.strip()); return 0
        if a.action == "ensure": res = ensure(ws, a.root, offline=a.offline, domain_pack=dp)
        elif a.action == "query": res = query(ws, explicit=a.root, text=a.query, kind=a.kind, scope=a.scope, series=a.series, include_author_assets=a.include_author_assets, include_reference=a.include_reference, category=a.category, action=a.motion_action, story_role=a.story_role, medium=a.medium, collection=a.collection, maturity=a.maturity, limit=a.limit, character_role=a.character_role, pose=a.pose, asset_id=a.id, all_versions=a.all_versions, character_context=a.character_context, topic=a.topic, system=a.system[-1] if a.system else None, patient_task=a.patient_task, style=a.style, pack=a.pack, pair_group=a.pair_group, state_role=a.state_role, layering=a.layering, usable_for=a.usable_for, include_legacy=a.include_legacy, domain_pack=dp)
        elif a.action == "animation-reference": res = animation_reference(ws, explicit=a.root, text=a.query, series=a.series, action=a.motion_action, story_role=a.story_role, medium=a.medium, collection=a.collection, limit=a.limit, style=a.style, include_legacy=a.include_legacy, domain_pack=dp)
        elif a.action == "collections": res = collections(ws, a.root, domain_pack=dp)
        elif a.action == "character-coverage": res = character_coverage(ws, a.root, domain_pack=dp)
        elif a.action == "use-collection": res = use_collection(ws, a.project, a.id, a.root, include_legacy=a.include_legacy, domain_pack=dp)
        elif a.action == "use":
            if not a.id or not a.project: ap.error("use 需要 --id 和 --project")
            res = use(ws, a.project, a.id, a.root, a.asset_id[-1] if a.asset_id else None, include_legacy=a.include_legacy, domain_pack=dp)
        elif a.action == "precipitate": res = precipitate(ws, spec=a.spec, identifier=a.id, title=a.title, source=a.source, category=a.category, system=a.system, pack_tier=a.pack_tier, pair_group=a.pair_group, state_role=a.state_role, mode=a.mode, medical=a.medical, usage_notes=a.usage_notes, prompt=a.prompt, project=a.project, explicit=a.root, domain_pack=dp)
        else: res = report(ws, a.root, domain_pack=dp)
    except (OSError, ValueError, KeyError, TimeoutError, yaml.YAMLError) as e:
        res = {"status": "diagnostic", "diagnostic": str(e), "blocks_production": False, "quality_debt": ["资产取用未完成"], "note": NOTE}
    print(json.dumps(res, ensure_ascii=False, indent=2)); return 0


if __name__ == "__main__":
    raise SystemExit(main())
