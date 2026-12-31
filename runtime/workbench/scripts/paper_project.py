#!/usr/bin/env python3
"""One local project entry: existing creative code remains the director's source."""

from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT
import argparse, hashlib, html, json, os, re, shutil, subprocess, sys, tempfile, time, uuid
from _opl_file_hash import sha256_file
from pathlib import Path
import yaml
from workbench_config import load_author_profile
from delivery_layout import locations, install
from build_release_packages import platform_text
from render_javascript_animation import renderer_selection_report
from scene_scale_contract import default_scale_contract, fresh_contract_for_manifest

BUNDLE = Path(__file__).resolve().parents[1]


class UniqueStoryKeyLoader(yaml.SafeLoader):
    """Reject ambiguous story mappings rather than silently discarding a key."""


def _unique_story_mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise yaml.constructor.ConstructorError(None, None, "duplicate mapping key", key_node.start_mark)
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueStoryKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_story_mapping)


def read(p):
    return json.loads(Path(p).read_text())


def save(p, v):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(v, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)


def resolve_project_output(project_dir: Path, raw_output: Path, workspace: Path | None = None) -> Path:
    """Resolve --output safely for project-scoped commands (preview/render/prune).

    Absolute paths and workspace-rooted paths (productions/, work/, publish/, deliveries/, tmp/)
    keep workspace/cwd resolution; project-relative shorthands such as `qa/preview-final` or
    `out/review.mp4` anchor inside `project_dir` so concurrent multi-channel runs never collide
    at the workspace root.
    """
    if raw_output.is_absolute():
        return raw_output.resolve()
    first = raw_output.parts[0] if raw_output.parts else ""
    if first in ("productions", "work", "publish", "deliveries", "tmp"):
        base = workspace.resolve() if workspace else Path.cwd()
        return (base / raw_output).resolve()
    return (project_dir / raw_output).resolve()


def story_source_for(workspace: Path, series_id: str, episode_id: str, *, workbench_data=None) -> dict:
    """Locate this episode in its series story source; content still needs review."""
    data = workbench_data if workbench_data is not None else yaml.safe_load((workspace / "workbench.yaml").read_text()) or {}
    row = (data.get("series") or {}).get(series_id) or {}
    content_root = row.get("content_root", f"content/{series_id}")
    series_stories = Path(content_root) / "episode_stories.yaml"
    story_path = workspace / series_stories
    status = "pending_series_story_bible"
    pointer = None
    if story_path.is_file():
        try:
            source = yaml.load(story_path.read_text(encoding="utf-8"), Loader=UniqueStoryKeyLoader)
            episodes = source.get("episodes") if isinstance(source, dict) else None
            if isinstance(episodes, list):
                matches = [(i, item) for i, item in enumerate(episodes)
                           if isinstance(item, dict) and item.get("id") == episode_id]
                if len(matches) > 1:
                    status = "pending_duplicate_episode_story"
                elif not matches:
                    status = "pending_episode_story_missing"
                elif not any(value for key, value in matches[0][1].items() if key != "id"):
                    status = "pending_invalid_episode_story"
                else:
                    status = "ready"
                    pointer = f"#/episodes/{matches[0][0]}"
            elif isinstance(episodes, dict):
                entry = episodes.get(episode_id)
                if episode_id not in episodes:
                    status = "pending_episode_story_missing"
                elif not isinstance(entry, dict) or entry.get("id", episode_id) != episode_id or not any(
                    value for key, value in entry.items() if key != "id"
                ):
                    status = "pending_invalid_episode_story"
                else:
                    status = "ready"
                    escaped = episode_id.replace("~", "~0").replace("/", "~1")
                    pointer = f"#/episodes/{escaped}"
            else:
                status = "pending_invalid_series_story_bible"
        except (OSError, UnicodeError, TypeError, yaml.YAMLError):
            status = "pending_invalid_series_story_bible"
    return {
        "schema": "paper_theatre_story_source/v1",
        "series_stories": series_stories.as_posix(),
        "series_episode_pointer": pointer,
        "series_episode_id": episode_id,
        "episode_story": "preproduction/02_单集故事.md",
        "required": True,
        "status": status,
        "evidence": "episode_identity_location_only; story_content_review_pending",
    }


def sha(p):
    return sha256_file(Path(p))


def stamp():
    # Distinguish history/output paths even when retries share a clock tick.
    return time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex


def safe_id(s):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", s):
        raise ValueError("ID 仅允许字母、数字、下划线和连字符")
    return s


def clone_or_copy(src, dst):
    """Copy a file using APFS CoW clone on macOS (independent inode, zero extra blocks); fallback to copy2."""
    src_path, dst_path = Path(src), Path(dst)
    if sys.platform == "darwin" and not src_path.is_symlink():
        try:
            import ctypes
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            clonefile = lib.clonefile
            clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
            clonefile.restype = ctypes.c_int
            if dst_path.exists() or dst_path.is_symlink():
                dst_path.unlink()
            if clonefile(os.fsencode(src_path), os.fsencode(dst_path), 0) == 0:
                return str(dst_path)
        except OSError:
            pass
    return shutil.copy2(src_path, dst_path)


def run(cmd, cwd, workspace, *, extra_env=None):
    env = dict(
        os.environ,
        MED_AUTOCAST_WORKSPACE_ROOT=str(workspace),
        PYTHONDONTWRITEBYTECODE="1",
    )
    if extra_env:
        env.update(extra_env)
    _v4_run_cmd(
        [str(x) for x in cmd],
        cwd=cwd,
        check=True,
        env=env,
    )


def get_project(a, *, auto_hydrate: bool = True):
    if not a.project:
        raise ValueError("需要 --project 指向明确单集目录")
    p = a.project.resolve()
    config = read(p / "project.json")
    if config.get("schema") != "paper_project/v1":
        raise ValueError("不是已登记的纸剧场项目")
    if auto_hydrate and (p / "storage-hydration.json").is_file():
        import project_lifecycle
        project_lifecycle.hydrate_project(p, a.workspace)
    return p, config


def selected_visual_format(workspace, series_id):
    data = yaml.safe_load((workspace / "workbench.yaml").read_text()) or {}
    _, author = load_author_profile(
        root=workspace,
        series_id=series_id if series_id in data.get("series", {}) else None,
    )
    visual = author.get("visual_format", {})
    return visual if isinstance(visual, dict) else {}


def project_style_selection(project, config):
    score = read(project / config.get("score", "score.json"))
    style = score.get("style", {})
    style = style if isinstance(style, dict) else {}
    return {
        "style_id": style.get("styleId") or style.get("style_id") or config.get("style_id") or "papercut_theatre",
        "renderer_id": style.get("renderer") or config.get("renderer_id") or "canvas2d",
        "style_profile_ref": (
            style.get("styleProfileRef")
            or style.get("style_profile_ref")
            or config.get("style_profile_ref")
            or "runtime/engines/papercut_theatre/engine.manifest.json"
        ),
    }


def enforce_anti_ppt_if_papercut(project: Path, style_selection: dict, *, allow_legacy: bool = False) -> dict | None:
    style_id = str(style_selection.get("style_id") or "")
    if not style_id.startswith("papercut_theatre"):
        return None
    if allow_legacy or os.environ.get("AUTOCAST_ALLOW_LEGACY_PPT") == "1":
        return None
    import anti_ppt_gate
    rep = anti_ppt_gate.audit_project_anti_ppt(project)
    if not rep["ok"]:
        details = "; ".join(f"[{v['code']}] {v['message']}" for v in rep.get("violations", [])[:6])
        raise ValueError(f"反 PPT 导演/分镜硬门禁拦截 ({len(rep.get('violations', []))} 项违规): {details}")
    return rep


def register(workspace, p, c):
    path = workspace / "workbench.yaml"
    data = yaml.safe_load(path.read_text())
    series = data.setdefault("series", {})
    row = series.setdefault(
        c["series_id"],
        {
            "title": c["series_id"],
            "production_root": str(p.parent.relative_to(workspace)),
            "content_root": f"content/{c['series_id']}",
            "publish_root": f"publish/{c['series_id']}",
            "episode_count": 0,
            "status": "paper_theatre_in_progress",
        },
    )
    row.setdefault("episodes", {})[c["episode_id"]] = {
        "project": str(p.relative_to(workspace)),
        "entry": "project.json",
    }
    row["episode_count"] = max(row.get("episode_count", 0), len(row["episodes"]))
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def adopt(a):
    p = a.project.resolve()
    safe_id(a.series)
    safe_id(a.episode)
    if not p.is_relative_to(a.workspace):
        raise ValueError("项目登记需位于工作区内")
    if (p / "project.json").exists():
        raise ValueError("项目已登记；使用 inspect，保留原描述")
    for f in ["score.json", "asset_manifest.json", "index.html", "package.json"]:
        if not (p / f).is_file():
            raise ValueError(f"缺少 {f}")
    manifest_path = p / "asset_manifest.json"
    manifest = read(manifest_path)
    if "scale_contract" not in manifest:
        manifest["scale_contract"] = fresh_contract_for_manifest(manifest)
        save(manifest_path, manifest)
    score = read(p / "score.json")
    score_style = score.get("style", {})
    score_style = score_style if isinstance(score_style, dict) else {}
    visual = selected_visual_format(a.workspace, a.series)
    style_id = (
        getattr(a, "style_id", None)
        or score_style.get("styleId")
        or score_style.get("style_id")
        or visual.get("style_id")
        or "papercut_theatre"
    )
    renderer_id = getattr(a, "renderer", None) or score_style.get("renderer") or visual.get("renderer") or "canvas2d"
    style_profile_ref = (
        getattr(a, "style_profile_ref", None)
        or score_style.get("styleProfileRef")
        or score_style.get("style_profile_ref")
        or visual.get("style_profile_ref")
        or "runtime/engines/papercut_theatre/engine.manifest.json"
    )
    score["style"] = {
        **score_style,
        "styleId": style_id,
        "renderer": renderer_id,
        "styleProfileRef": style_profile_ref,
    }
    save(p / "score.json", score)
    narration = p / "preproduction/narration.json"
    beats = read(narration).get("beats", []) if narration.exists() else []
    c = {
        "schema": "paper_project/v1",
        "storage_profile": {
            "policy": "necessity_first",
            "build_deps": "shared_lockfile_pool",
            "review_frames": "lossless_selected_evidence",
            "numbered_frames": "findings_only_contact_preserved",
            "strip_sources": "temporary",
            "mix_intermediates": "temporary",
            "history_audio": "flac_exact_restore",
        },
        "series_id": a.series,
        "episode_id": a.episode,
        "title": a.title or a.episode,
        "score": "score.json",
        "assets": "asset_manifest.json",
        "narration": "preproduction/narration.json",
        "voice": "audio/narration-normalized.wav",
        "audio": "audio.wav",
        "entry": "index.html",
        "style_id": style_id,
        "renderer_id": renderer_id,
        "style_profile_ref": style_profile_ref,
        "story_source": story_source_for(a.workspace, a.series, a.episode),
        "scale_contract": {
            "manifest": "asset_manifest.json",
            "required_before": "rough_animatic",
        },
        "beat_shots": {b["id"]: s["id"] for b, s in zip(beats, score["shots"])},
        "kit_version": read(p / "package.json").get("version", "1.0.0"),
    }
    if beats and len(beats) != len(score["shots"]):
        c["beat_shots"] = {}
    save(p / "project.json", c)
    no_register = bool(getattr(a, "no_register", False))
    if not no_register:
        register(a.workspace, p, c)
    return {
        "project": str(p),
        "registered": not no_register,
        "series": a.series,
        "episode": a.episode,
    }


def initialize(a):
    p = a.project.resolve()
    if not p.is_relative_to(a.workspace):
        raise ValueError("项目需要位于工作区内")
    safe_id(a.series)
    safe_id(a.episode)
    if p.exists() and any(p.iterdir()):
        raise ValueError("init 只接受空目录；已有作品使用 adopt")
    source = (
        a.from_project.resolve()
        if a.from_project
        else BUNDLE / "templates/animation/paper_theatre"
    )
    if a.from_project:
        from check_animation_assets import check_assets

        check_assets(source / "asset_manifest.json")
        for asset in read(source / "asset_manifest.json")["assets"]:
            for key in [
                "path",
                "prompt_ref",
                "generation_receipt",
                "license_evidence",
                "medical_reference",
            ]:
                if asset.get(key) and not (
                    source / asset[key]
                ).resolve().is_relative_to(source):
                    raise ValueError(
                        "复制模板需要自包含的素材与来源证据：" + asset[key]
                    )
    p.mkdir(parents=True, exist_ok=True)
    for name in [
        "src",
        "scripts",
        "tests",
        "compare.html",
        "kit-lock.json",
        "README.md",
        "package.json",
        "package-lock.json",
        "tsconfig.json",
        "index.html",
        "asset_manifest.json",
        "score.json",
        "brand.json",
        "assets",
        "preproduction",
    ]:
        f = source / name
        if f.is_dir():
            shutil.copytree(
                f,
                p / name,
                ignore=shutil.ignore_patterns("node_modules", "__pycache__"),
                copy_function=clone_or_copy,
                dirs_exist_ok=True,
            )
        elif f.is_file():
            clone_or_copy(f, p / name)
    if not (p / "asset_manifest.json").exists():
        save(
            p / "asset_manifest.json",
            {"schema": "medical_animation_assets/v1",
             "scale_contract": default_scale_contract(), "assets": [], "shots": []},
        )
    else:
        manifest = read(p / "asset_manifest.json")
        if "scale_contract" not in manifest:
            manifest["scale_contract"] = fresh_contract_for_manifest(manifest)
            save(p / "asset_manifest.json", manifest)
    if not (p / "score.json").exists():
        raise ValueError("模板缺少 score.json")
    (p / "preproduction").mkdir(exist_ok=True)
    if a.narration:
        shutil.copy2(a.narration, p / "preproduction/narration.json")
    else:
        (p / "preproduction").mkdir(exist_ok=True)
    config = yaml.safe_load((a.workspace / "workbench.yaml").read_text())
    profile, author = load_author_profile(
        root=a.workspace,
        series_id=a.series if a.series in config.get("series", {}) else None,
    )
    brand = author.get("brand", {})
    visual = author.get("visual_format", {})
    visual = visual if isinstance(visual, dict) else {}
    score = read(p / "score.json")
    score_style = score.get("style", {})
    score_style = score_style if isinstance(score_style, dict) else {}
    selected_style_id = (
        getattr(a, "style_id", None)
        or score_style.get("styleId")
        or visual.get("style_id")
        or "papercut_theatre"
    )
    applied_style_id = score_style.get("appliedStyleId") or score_style.get("applied_style_id")
    if not applied_style_id and selected_style_id == "paper_collage":
        applied_style_id = "paper_collage"
    score["style"] = {
        **score_style,
        "styleId": selected_style_id,
        "renderer": getattr(a, "renderer", None) or score_style.get("renderer") or visual.get("renderer") or "canvas2d",
        "styleProfileRef": (
            getattr(a, "style_profile_ref", None)
            or score_style.get("styleProfileRef")
            or visual.get("style_profile_ref")
            or "runtime/engines/papercut_theatre/engine.manifest.json"
        ),
    }
    if applied_style_id:
        score["style"]["appliedStyleId"] = applied_style_id
    else:
        score["style"].pop("appliedStyleId", None)
        score["style"].pop("applied_style_id", None)
    if a.narration and not a.from_project:
        nar_beats = read(p / "preproduction/narration.json").get("beats", [])
        if nar_beats and len(nar_beats) != len(score.get("shots", [])):
            score["shots"] = [
                {
                    "id": f"S{i:02d}",
                    "title": b.get("title", f"Shot {i}"),
                    "start": float((i - 1) * 8),
                    "end": float(i * 8),
                    "events": {f"s{i:02d}_reveal": 1.2},
                }
                for i, b in enumerate(nar_beats, 1)
            ]
            score["duration"] = float(len(nar_beats) * 8)
            score["sounds"] = []
    save(p / "score.json", score)
    save(
        p / "brand.json",
        {
            "profile": str(profile),
            "text": brand.get("overlay_text", ""),
            "ink": "#254a48",
            "accent": "#b55243",
            "paper": "#f5eddc",
            "enabled": brand.get("enabled", bool(brand.get("overlay_text"))),
        },
    )
    return adopt(a)


def inspect(a):
    p, c = get_project(a, auto_hydrate=False)
    style_selection = project_style_selection(p, c)
    score = read(p / c["score"])
    manifest = read(p / c["assets"])
    return {
        "project": str(p),
        "series": c["series_id"],
        "episode": c["episode_id"],
        "shots": [s["id"] for s in score["shots"]],
        "assets": len(manifest["assets"]),
        "duration": score["duration"],
        "kit_version": c["kit_version"],
        **style_selection,
        "voice_exists": (p / c["voice"]).exists(),
        "mix_exists": (p / c["audio"]).exists(),
        "latest_render": read(p / "out/current.json")
        if (p / "out/current.json").exists()
        else None,
        "commands": [
            "revise",
            "assets",
            "library",
            "narrate",
            "retime",
            "align",
            "captions",
            "build",
            "preview",
            "mix",
            "render",
            "package",
            "prune",
        ],
    }


def build(a):
    from first_draft_preflight import interaction_source, preflight

    p, c = get_project(a)
    style_selection = project_style_selection(p, c)
    enforce_anti_ppt_if_papercut(p, style_selection, allow_legacy=bool(getattr(a, "allow_legacy_ppt", False)))
    manifest = read(p / c["assets"])
    scale_contract = manifest.get("scale_contract") or {}
    if scale_contract.get("enforcement") == "required":
        scale_report = preflight(p, scan_interactions=False)
        if scale_report.get("status") == "blocked":
            raise ValueError("scale_contract 未完成：先完成真实人物标定与同场试装，再 build")
    from shared_node_deps import build_env_for_project
    build_env, deps_pool = build_env_for_project(p, a.workspace)
    run(["npm", "run", "build"], p, a.workspace, extra_env=build_env)
    inputs = {
        str(f.relative_to(p)): sha(f)
        for folder in ["src", "scripts"]
        for f in sorted((p / folder).rglob("*"))
        if f.is_file() and "__pycache__" not in f.parts
    }
    for item in read(p / c["assets"]).get("assets", []):
        asset = p / item["path"]
        if not asset.is_file():
            raise ValueError("素材不存在：" + item["path"])
        inputs[item["path"]] = sha(asset)
    for f in [
        "score.json",
        "asset_manifest.json",
        "brand.json",
        "package-lock.json",
        "index.html",
        "preproduction/storyboard.json",
    ]:
        if (p / f).exists():
            inputs[f] = sha(p / f)
    save(
        p / "dist/build-receipt.json",
        {
            "inputs": inputs,
            "bundle_sha256": sha(p / "dist/film.js"),
            "shared_deps_fingerprint": deps_pool["fingerprint"],
        },
    )
    return {
        "status": "built",
        "project": str(p),
        "entry": c["entry"],
        "shared_deps_fingerprint": deps_pool["fingerprint"],
        "interaction_source": interaction_source(
            p, deps_pool["node_modules"] / "typescript/lib/typescript.js"
        ),
    }


def revise(a):
    """Create independent editable bytes; register a successor after it is rendered."""
    source = a.from_project.resolve()
    target = a.project.resolve()
    if not source.is_relative_to(a.workspace) or not target.is_relative_to(a.workspace):
        raise ValueError("修订源与目标须位于当前工作区")
    if target.exists():
        raise ValueError("修订目标已存在；请恢复现有修订或选择新的明确路径")
    config = read(source / "project.json")
    def revision_ignore(directory, names):
        relative = Path(directory).relative_to(source)
        omitted = {name for name in names if name in {"node_modules", "__pycache__"}}
        if relative == Path("."):
            omitted |= set(names) & {"out", "qa", "dist", "history", "work", "entries"}
        if relative == Path("audio"):
            omitted |= {name for name in names if name == "mix-history" or
                        Path(name).stem in {"foley", "premix", "music-raw", "music-prepared", "music-ducked"}}
        return omitted
    shutil.copytree(source, target, ignore=revision_ignore, copy_function=clone_or_copy)
    if (target / "storage-hydration.json").is_file():
        import project_lifecycle
        project_lifecycle.hydrate_project(target, a.workspace)
    refreshed_kit = False
    if getattr(a, "refresh_kit", False):
        kit_src = BUNDLE / "templates/animation/paper_theatre/src/kit"
        kit_dst = target / "src/kit"
        if kit_src.is_dir():
            kit_dst.mkdir(parents=True, exist_ok=True)
            for item in kit_src.glob("*.ts"):
                shutil.copy2(item, kit_dst / item.name)
            refreshed_kit = True
    evidence = source / "qa/asset-reviews"
    if evidence.is_dir():
        shutil.copytree(evidence, target / "qa/asset-reviews", copy_function=clone_or_copy)
    for name in ("project.json", config["narration"], config["score"]):
        if (target / name).is_file() and os.path.samefile(source / name, target / name):
            raise ValueError("修订文件没有隔离；未注册为当前版本")
    save(target / "revision.json", {
        "source_project": str(source), "source_score_sha256": sha(source / config["score"]),
        "source_narration_sha256": sha(source / config["narration"]),
        "copy_method": "independent_files", "registered_as_current": False,
        "refreshed_kit": refreshed_kit,
        "review_inheritance": "unchanged_asset_evidence_only",
    })
    return {"status": "revision_created", "project": str(target), "source": str(source), "refreshed_kit": refreshed_kit}


def assert_built(p):
    if not (p / "dist/build-receipt.json").exists():
        raise ValueError("请先 build，生成绑定当前源码的 JS")
    r = read(p / "dist/build-receipt.json")
    actual = {
        str(f.relative_to(p))
        for folder in ["src", "scripts"]
        for f in (p / folder).rglob("*")
        if f.is_file() and "__pycache__" not in f.parts
    }
    if actual != {k for k in r["inputs"] if k.startswith(("src/", "scripts/"))}:
        raise ValueError("源码文件列表已变，请重新 build")
    for name, value in r["inputs"].items():
        if not (p / name).exists() or sha(p / name) != value:
            raise ValueError(f"构建已过期：{name}；请重新 build")
    if sha(p / "dist/film.js") != r["bundle_sha256"]:
        raise ValueError("构建文件已变动，请重新 build")


def assert_narration(p, c):
    from render_narration import narration_signature, audio_rejected, prepare_model_text, pronunciation_controls, tts_text
    receipt = p / "audio/narration_beats.json"
    if receipt.exists():
        beats = read(receipt)["beats"]
        if narration_signature(beats) != narration_signature(
            read(p / c["narration"])["beats"]
        ):
            raise ValueError("旁白正文或发音控制已变化，请重新配音改动声段")
        for beat in beats:
            baseline = read(receipt).get("baseline", {})
            spoken = tts_text(beat)
            # Historical receipts retain their original model input without a
            # dependency on retired weights or environments. New generation is
            # always selected from the current registered backend.
            expected = (prepare_model_text(spoken, baseline.get("definition"))
                        if baseline.get("definition") == "breeze_tts_2"
                        else beat.get("model_text", spoken))
            if beat.get("model_text", spoken) != expected:
                raise ValueError(f"声段 {beat['id']} 的实际模型文本与当前发音控制不一致，请重配该声段")
            if pronunciation_controls(spoken) and beat.get("control_status") not in ("manual_review_required", None):
                raise ValueError(f"声段 {beat['id']} 的发音控制状态异常，请保留人工听辨门")
            take = Path(beat["audio"]).with_suffix(".json")
            if take.is_file() and audio_rejected(read(take)):
                raise ValueError(f"声段 {beat['id']} 已被明确拒用，请重新配音该声段")


def narrate(a):
    p, c = get_project(a)
    from render_narration import synthesize

    prior = p / "audio/narration_beats.json"
    if prior.is_file():
        save(p / "audio/previous-narration_beats.json", read(prior))
    result = synthesize(
        a.workspace,
        p / c["narration"],
        p / "audio",
        c["series_id"],
        a.beat,
        a.force,
        style_id=project_style_selection(p, c)["style_id"],
    )
    if (p / "audio/mix-receipt.json").exists():
        save(p / "audio/needs-remix.json", {"reason": "narration_updated"})
    return {
        k: result[k] for k in ["audio", "duration", "backend", "generated", "reused"]
    }


def retime(a):
    from paper_captions import complete_caption_proposal

    p, c = get_project(a)
    score = read(p / c["score"])
    reference = getattr(a, "reference_score", None)
    old_score = read(reference) if reference else read(p / c["score"])
    receipt = read(p / "audio/narration_beats.json")
    mapping = c["beat_shots"]
    byshot = {mapping.get(b["id"]): b for b in receipt["beats"]}
    if set(byshot) != set(s["id"] for s in score["shots"]):
        raise ValueError("请在 project.json 的 beat_shots 中明确声段与镜头关系")
    ordered = [byshot[s["id"]] for s in score["shots"]]
    cuts = (
        [0]
        + [
            (ordered[i - 1]["end"] + ordered[i]["start"]) / 2
            for i in range(1, len(ordered))
        ]
        + [receipt["duration"]]
    )
    old_shots_by_id = {str(s.get("id")): s for s in old_score.get("shots", [])}
    for i, s in enumerate(score["shots"]):
        s.update(start=cuts[i], end=cuts[i + 1])
        # A newly synthesized take can be shorter or longer than the previous
        # voice.  Shot-local event times must follow that change; leaving the
        # old offsets in place is what made retime reject otherwise usable
        # narration with events beyond the new shot end.  Preserve the event's
        # relative position inside its shot and keep the event shape (scalar
        # or {time}/{at} object) intact.
        old_shot = old_shots_by_id.get(str(s.get("id")))
        old_span = (float(old_shot.get("end", 0)) - float(old_shot.get("start", 0))) if old_shot else 0.0
        new_span = float(s.get("end", 0)) - float(s.get("start", 0))
        if old_shot and old_span > 0 and new_span >= 0 and abs(old_span - new_span) > 1e-9:
            ratio = new_span / old_span
            events = s.get("events") or {}
            adjusted = {}
            for name, raw in events.items():
                if isinstance(raw, dict):
                    value_key = "time" if "time" in raw else "at" if "at" in raw else None
                    if value_key is None:
                        adjusted[name] = raw
                        continue
                    value = raw.get(value_key)
                    try:
                        copied = dict(raw)
                        copied[value_key] = round(float(value) * ratio, 6)
                        adjusted[name] = copied
                    except (TypeError, ValueError):
                        adjusted[name] = raw
                else:
                    try:
                        adjusted[name] = round(float(raw) * ratio, 6)
                    except (TypeError, ValueError):
                        adjusted[name] = raw
            s["events"] = adjusted
    score["duration"] = receipt["duration"]
    # Editorial line breaks survive voice edits. Retiming is only a time proposal.
    prior = p / "audio/previous-narration_beats.json"
    reference_narration = getattr(a, "reference_narration", None)
    if not reference_narration and reference and (reference.parent / "narration_beats.json").is_file():
        reference_narration = reference.parent / "narration_beats.json"
    source_receipt = reference_narration or (prior if prior.is_file() and not reference else None)
    prior_beats = {b["id"]: b for b in read(source_receipt).get("beats", [])} if source_receipt else {}
    # Repeating retime for an unchanged voice must not repeatedly remap beat
    # padding onto itself. Exact same voice/cuts can preserve timing only when
    # the captions still contain the complete approved text.
    timing_path = p / "audio/timing-receipt.json"
    timing = read(timing_path) if timing_path.is_file() else {}
    same_voice = timing.get("voice_sha256") == sha(p / c["voice"])
    same_cuts = len(old_score.get("shots", [])) == len(score["shots"]) and all(
        abs(old["start"] - shot["start"]) < 1e-6 and abs(old["end"] - shot["end"]) < 1e-6
        for old, shot in zip(old_score.get("shots", []), score["shots"])
    )
    narration_path = p / c.get("narration", "preproduction/narration.json")
    editorial = {b['id']: b for b in read(narration_path).get('beats', [])} if narration_path.is_file() else {}
    caption_beats = [{**beat, 'text': editorial.get(beat['id'], beat)['text']} for beat in ordered]
    source_text_changes = [beat['id'] for beat, caption_beat in zip(ordered, caption_beats)
                           if beat['text'] != caption_beat['text']]
    source_without_audio = sorted(set(editorial) - {beat['id'] for beat in ordered})
    cues, caption_report = complete_caption_proposal(
        caption_beats, old_score.get("cues", []), prior_beats=prior_beats,
        preserve_timing=not reference and same_voice and same_cuts and (
            timing.get("caption_status") == "editorial_timing"
            or (timing.get("caption_proposal") or {}).get("schema") == "paper_caption_timing/v2"
        ),
    )
    caption_report['source_beats_without_audio'] = source_without_audio
    caption_report['complete_text_check']['source_beats_without_audio'] = source_without_audio
    if source_without_audio:
        # Keep usable captions for real source takes, but never fabricate a
        # time window or report all approved words covered by that subset.
        caption_report['complete_text_check']['text_complete'] = False
    score["cues"] = cues
    def event_time(value):
        if isinstance(value, dict):
            value = value.get("time", value.get("at", 0))
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    overflow = [
        s["id"]
        for s in score["shots"]
        if max((event_time(value) for value in (s.get("events") or {}).values()), default=0)
        > s["end"] - s["start"]
    ]
    save(p / "score.proposed.json", score)
    if overflow:
        raise ValueError(
            "新声音短于镜头动作，请调整这些镜头的事件后再采用 score.proposed.json："
            + ",".join(overflow)
        )
    archive = p / "history" / stamp()
    archive.mkdir(parents=True)
    shutil.copy2(p / c["score"], archive / "score.json")
    save(p / c["score"], score)
    save(
        p / "audio/timing-receipt.json",
        {
            "voice_sha256": sha(p / c["voice"]),
            "caption_status": "draft",
            "caption_breaks": "complete_editorial_breaks_or_full_text_rebuild",
            "caption_proposal": caption_report,
            "event_retiming": "scaled_to_new_shot_spans",
            "narration_text_changes_need_new_audio": source_text_changes,
            "source_beats_without_audio": source_without_audio,
            "reference_score": str(reference) if reference else None,
            "reference_narration": str(source_receipt) if source_receipt else None,
            "score_sha256": sha(p / c["score"]),
        },
    )
    return {
        "status": "retimed",
        "duration": score["duration"],
        "caption_status": "draft",
        "caption_breaks": "complete_editorial_breaks_or_full_text_rebuild",
        "caption_text_complete": caption_report["complete_text_check"]["text_complete"],
        "caption_repairs": caption_report["changes"],
        "narration_text_changes_need_new_audio": source_text_changes,
        "source_beats_without_audio": source_without_audio,
        "note": ("缺失声段或正文已变，须补配音后再建立全量字幕；现有声段时间为待审提案，未拉伸动作"
                 if source_without_audio or source_text_changes else
                 "完整正文已保留；句级时间为提案，实际原音与字幕同期仍需审听，未拉伸动作"),
    }


def align(a):
    p, c = get_project(a)
    run(
        [
            a.python,
            BUNDLE / "scripts/chinese_prosody_lexicon.py",
            "--receipt",
            p / "audio/narration_beats.json",
            "--output",
            p / "audio/alignment",
            "--model",
            a.model,
            "--device",
            a.device,
        ],
        p,
        a.workspace,
    )
    return {
        "status": "proposed",
        "cues": str(p / "audio/alignment/cues.proposed.json"),
        "note": "核对识别差异并拆句；用 captions 采用校准稿，不将 ASR 改写为正文",
    }


def library(a):
    from animation_library import run as library_run
    return library_run(a)


def clamp_cue_micro_overlaps(cues_list: list[dict], max_overlap: float = 0.15) -> int:
    """Clamp tiny ASR word-boundary jitter (0 < cur.end - next.start <= max_overlap) without masking real overlaps."""
    if max_overlap <= 0 or len(cues_list) < 2:
        return 0
    clamped = 0
    for idx in range(len(cues_list) - 1):
        cur_start = float(cues_list[idx]["start"])
        cur_end = float(cues_list[idx]["end"])
        nxt_start = float(cues_list[idx + 1]["start"])
        overlap = cur_end - nxt_start
        if 0 < overlap <= max_overlap and nxt_start > cur_start:
            cues_list[idx] = {**cues_list[idx], "end": round(nxt_start, 6)}
            clamped += 1
    return clamped


def captions(a):
    p, c = get_project(a)
    score = read(p / c["score"])
    cues_doc = read(a.cues)
    if isinstance(cues_doc, dict):
        if cues_doc.get("voice_sha256") and cues_doc["voice_sha256"] != sha(p / c["voice"]):
            raise ValueError("字幕提案来自旧声音")
        cues = [dict(row) for row in cues_doc["cues"]]
    else:
        cues = [dict(row) for row in cues_doc]
    max_overlap = float(getattr(a, "clamp_micro_overlap", 0.0) or 0.0)
    clamped = clamp_cue_micro_overlaps(cues, max_overlap=max_overlap)
    previous = 0
    for row in cues:
        if not (previous <= row["start"] < row["end"] <= score["duration"] + 0.01):
            raise ValueError("字幕区间无效或重叠")
        previous = row["end"]
    score["cues"] = cues
    save(p / c["score"], score)
    voice_digest = sha(p / c["voice"])
    if getattr(a, "sync_captions_json", False):
        save(p / "captions.json", {"voice_sha256": voice_digest, "cues": cues})
    save(
        p / "audio/timing-receipt.json",
        {
            "voice_sha256": voice_digest,
            "caption_status": "editorial_timing",
            "source": str(a.cues),
            "clamped_micro_overlaps": clamped,
            "score_sha256": sha(p / c["score"]),
        },
    )
    res = {"cues": len(cues), "status": "timing_applied", "medical_review": "pending"}
    if clamped:
        res["clamped_micro_overlaps"] = clamped
    return res


def preview(a):
    p, c = get_project(a)
    style_selection = project_style_selection(p, c)
    assert_built(p)
    score = read(p / c["score"])
    start, end = 0, score["duration"]
    if a.shot:
        i = next(i for i, s in enumerate(score["shots"]) if s["id"] == a.shot)
        start = score["shots"][max(0, i - 1) if a.neighbors else i]["start"]
        end = score["shots"][min(len(score["shots"]) - 1, i + 1) if a.neighbors else i][
            "end"
        ]
    if a.start is not None:
        start = a.start
    if a.end is not None:
        end = a.end
    if not 0 <= start < end <= score["duration"]:
        raise ValueError("审片窗口超出单集")
    out = resolve_project_output(p, a.output, a.workspace) if a.output else p / "qa" / ("preview-" + stamp())
    entry = c["entry"] + ("?clean=1" if a.clean else "")
    command = [
        sys.executable,
        BUNDLE / "scripts/render_javascript_animation.py",
        "--project-root",
        p,
        "--html-entry",
        entry,
        "--preview",
        "--preview-output",
        out,
        "--width",
        str(a.width),
        "--height",
        str(a.height),
        "--start",
        str(start),
        "--end",
        str(end),
        "--asset-manifest",
        c["assets"],
        "--requested-style-id",
        style_selection["style_id"],
        "--requested-renderer-id",
        style_selection["renderer_id"],
        "--review-candidate",
    ]
    if getattr(a, "compact_motion_strips", True):
        command.append("--compact-motion-strips")
    else:
        command.append("--retain-motion-strip-frames")
    if getattr(a, "retain_numbered_frames", False):
        command.append("--retain-numbered-frames")
    run(command, p, a.workspace)
    preview_report_path = out / "preview.json"
    renderer_selection = None
    quality_debt = []
    if preview_report_path.is_file():
        preview_report = read(preview_report_path)
        renderer_selection = renderer_selection_report(
            style_selection["style_id"],
            style_selection["renderer_id"],
            preview_report.get("renderer_runtime", {}),
        )
        quality_debt = list(preview_report.get("quality_debt", []))
        known_debt = {item.get("code") for item in quality_debt if isinstance(item, dict)}
        quality_debt.extend(
            item for item in renderer_selection["quality_debt"]
            if item.get("code") not in known_debt
        )
        preview_report["renderer_selection"] = renderer_selection
        preview_report["quality_debt"] = quality_debt
        save(preview_report_path, preview_report)
        preview_status = (
            preview_report.get("status")
            if preview_report.get("status") in {
                "not_rendered_with_quality_debt",
                "preview_attempted_with_quality_debt",
            }
            else "previewed"
        )
    else:
        renderer_selection = renderer_selection_report(
            style_selection["style_id"],
            style_selection["renderer_id"],
            {},
        )
        quality_debt = [
            *renderer_selection["quality_debt"],
            {
                "code": "preview_receipt_missing",
                "owner_stage": "visual-review",
                "blocks_stage_progress": False,
            },
        ]
        preview_status = "preview_attempted_with_quality_debt"
    return {
        "status": preview_status,
        "output": str(out),
        "range": [start, end],
        **style_selection,
        "renderer_selection": renderer_selection,
        "quality_debt": quality_debt,
        "preview_receipt": str(preview_report_path) if preview_report_path.is_file() else None,
        "full_listening": "pending",
    }


def audio_score_inputs(project, config):
    """Only inputs consumed by mix_audio; visual recipes do not change sound."""
    if (project / config["score"]).resolve() != (project / "score.json").resolve():
        raise ValueError("当前 mixer 读取 score.json，不能复用其他 Score 路径的混音")
    score = read(project / config["score"])
    assets = read(project / "asset_manifest.json")["assets"]
    sound_assets = {}
    for cue in score.get("sounds", []):
        if cue.get("asset_id"):
            asset = next(row for row in assets if row["asset_id"] == cue["asset_id"])
            sound_assets[cue["asset_id"]] = sha(project / asset["path"])
    return {
        "duration": score["duration"],
        "sounds": score.get("sounds", []),
        "shots": [
            {"id": shot["id"], "start": shot["start"], "events": shot.get("events", {})}
            for shot in score["shots"]
        ],
        "sound_assets_sha256": sound_assets,
    }


def consumed_audio_inputs(snapshot):
    """Compare only events read by the mixer; retain full snapshots for provenance."""
    used = {}
    for cue in snapshot["sounds"]:
        used.setdefault(cue["shot"], set()).add(cue.get("event"))
    return {
        **snapshot,
        "shots": [
            {**shot, "events": {key: value for key, value in shot["events"].items()
                                 if key in used[shot["id"]]}}
            for shot in snapshot["shots"] if shot["id"] in used
        ],
    }


def attach_mix(project, config):
    entry = project / config["entry"]
    markup = entry.read_text()
    if 'id="voice"' not in markup:
        entry.write_text(
            markup.replace(
                "<script ",
                '<audio id="voice" src="' + config["audio"]
                + '" preload="metadata"></audio><script ',
                1,
            )
        )
    (project / "audio/needs-remix.json").unlink(missing_ok=True)


def _archive_mix_audio(audio: Path, history: Path) -> tuple[str, dict]:
    """Archive prior mix WAV as exact-restore lossless FLAC when possible; fallback to CoW clone."""
    source_sha = sha(audio)
    if audio.suffix.lower() == ".wav" and shutil.which("flac"):
        try:
            with audio.open("rb") as handle:
                header = handle.read(4)
            if header == b"RIFF":
                flac_target = history / "audio.flac"
                temp_flac = history / f".audio.{os.getpid()}.tmp.flac"
                temp_wav = history / f".audio.{os.getpid()}.verify.wav"
                try:
                    _v4_run_cmd(
                        ["flac", "-s", "--verify", "--keep-foreign-metadata", "-8",
                         "-f", str(audio), "-o", str(temp_flac)],
                        check=True,
                        stdout=_V4_DEVNULL,
                        stderr=_V4_DEVNULL,
                    )
                    _v4_run_cmd(
                        ["flac", "-s", "-d", "--keep-foreign-metadata", "-f",
                         str(temp_flac), "-o", str(temp_wav)],
                        check=True,
                        stdout=_V4_DEVNULL,
                        stderr=_V4_DEVNULL,
                    )
                    if sha(temp_wav) == source_sha:
                        os.replace(temp_flac, flac_target)
                        compressed_sha = sha(flac_target)
                        stat = audio.stat()
                        flac_stat = flac_target.stat()
                        save(history / "storage-compaction.json", {
                            "schema": "medical_video_storage_compaction_group/v1",
                            "directory": str(history),
                            "kind": "audio_retained",
                            "policy": "lossless_flac_exact_wav_bytes_recoverable",
                            "records": [{
                                "source": str(history / "audio.wav"),
                                "target": str(flac_target),
                                "kind": "audio_retained",
                                "source_sha256": source_sha,
                                "restored_wav_sha256": source_sha,
                                "target_sha256": compressed_sha,
                                "size": stat.st_size,
                                "allocated_bytes": stat.st_blocks * 512,
                                "target_size": flac_stat.st_size,
                                "target_allocated_bytes": flac_stat.st_blocks * 512,
                            }],
                        })
                        return "audio.flac", {
                            "source": str(audio),
                            "sha256": source_sha,
                            "format": "flac_lossless",
                            "compressed_file": "audio.flac",
                            "compressed_sha256": compressed_sha,
                            "restore": {
                                "source": "audio.flac",
                                "command": "flac -d --keep-foreign-metadata audio.flac -o audio.wav",
                                "expected_wav_sha256": source_sha,
                            },
                        }
                finally:
                    temp_flac.unlink(missing_ok=True)
                    temp_wav.unlink(missing_ok=True)
        except (OSError, _v4_cmd_err):
            pass
    name = "audio" + audio.suffix
    clone_or_copy(audio, history / name)
    if sha(history / name) != source_sha:
        raise ValueError("旧混音保全校验失败：" + str(audio))
    return name, {"source": str(audio), "sha256": source_sha}


def preserve_mix(project, config):
    """Keep exact prior audio and honest input snapshots before any overwrite."""
    audio = project / config["audio"]
    receipt_path = project / "audio/mix-receipt.json"
    if not audio.is_file() and not receipt_path.is_file():
        return None
    history = project / "audio/mix-history" / stamp()
    history.mkdir(parents=True, exist_ok=False)
    files = {}
    sources = {
        "project.json": project / "project.json",
        "score.json": project / config["score"],
        "mix-receipt.json": receipt_path,
        "timing-receipt.json": project / "audio/timing-receipt.json",
        "current-render.json": project / "out/current.json",
    }
    for name, source in sources.items():
        if source.is_file():
            shutil.copyfile(source, history / name)
            files[name] = {"source": str(source), "sha256": sha(history / name)}
            if files[name]["sha256"] != sha(source):
                raise ValueError("旧混音保全校验失败：" + str(source))
    if audio.is_file():
        archived_name, archived_meta = _archive_mix_audio(audio, history)
        files[archived_name] = archived_meta
    receipt = read(receipt_path) if receipt_path.is_file() else {}
    matches = {}
    for key, field in (("audio_sha256", "audio"), ("score_sha256", "score"), ("voice_sha256", "voice")):
        source = project / config[field]
        matches[key] = (receipt.get(key) == sha(source)) if source.is_file() and receipt.get(key) else None
    save(history / "snapshot.json", {
        "purpose": "prior_mix_recovery", "files": files,
        "receipt_matches_current_inputs": matches,
        "limits": "保存的是覆盖前实际文件；false或null不证明原混音输入，不能据此伪造历史绑定或批准听感。",
    })
    return str(history)


def reuse_mix(a, project, config):
    source = a.reuse_from_project.resolve()
    if source == project:
        raise ValueError("复用混音需要独立的原工程，不能以当前工程自证")
    if (source / "storage-hydration.json").is_file():
        import project_lifecycle
        project_lifecycle.hydrate_project(source, a.workspace)
    source_config = read(source / "project.json")
    if source_config.get("schema") != "paper_project/v1":
        raise ValueError("混音来源不是已登记的纸剧场项目")
    if any(source_config.get(key) != config.get(key) for key in ("series_id", "episode_id")):
        raise ValueError("只能从同一系列、同一集的原工程复用混音")
    receipt_path = source / "audio/mix-receipt.json"
    receipt = read(receipt_path)
    for key, field in (
        ("voice_sha256", "voice"), ("score_sha256", "score"), ("audio_sha256", "audio")
    ):
        if receipt.get(key) != sha(source / source_config[field]):
            raise ValueError("原混音回执已过期：" + key)
    voice_sha = sha(project / config["voice"])
    if voice_sha != receipt["voice_sha256"]:
        raise ValueError("旁白已变化，不能复用原混音")
    old_inputs = audio_score_inputs(source, source_config)
    new_inputs = audio_score_inputs(project, config)
    recorded_inputs = receipt.get("audio_score_inputs")
    if recorded_inputs is not None and recorded_inputs != old_inputs:
        raise ValueError("原混音的声音输入记录已过期")
    if recorded_inputs is None and old_inputs["sound_assets_sha256"]:
        raise ValueError("原混音未记录音效载荷字节，不能验证注册音效的复用")
    if consumed_audio_inputs(old_inputs) != consumed_audio_inputs(new_inputs):
        raise ValueError("声音时长、事件或音效素材已变化，不能复用原混音")
    source_receipt_sha = sha(receipt_path)
    previous_mix = preserve_mix(project, config)
    target_audio = project / config["audio"]
    target_audio.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target_audio.parent, prefix=".reuse-mix-") as temp:
        copied = Path(temp) / "audio"
        clone_or_copy(source / source_config["audio"], copied)
        if sha(copied) != receipt["audio_sha256"]:
            raise ValueError("原混音复制校验失败")
        os.replace(copied, target_audio)
    record = dict(receipt)
    record.update(
        voice_source=str(project / config["voice"]),
        voice_sha256=voice_sha,
        score=config["score"],
        score_sha256=sha(project / config["score"]),
        audio_sha256=sha(target_audio),
        audio_score_inputs=new_inputs,
        previous_mix_snapshot=previous_mix,
        full_listening="pending",
        tone_consistency="unchanged_source_not_reapproved",
        reused_mix={
            "reason": "audio_inputs_unchanged_visual_revision",
            "source_project": str(source),
            "source_receipt": str(receipt_path),
            "source_receipt_sha256": source_receipt_sha,
            "source_score_sha256": receipt["score_sha256"],
            "source_audio_sha256": receipt["audio_sha256"],
            "audio_inputs_sha256": hashlib.sha256(
                json.dumps(new_inputs, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest(),
            "sound_assets_sha256": new_inputs["sound_assets_sha256"],
            "source_review": {
                "full_listening": receipt.get("full_listening"),
                "tone_consistency": receipt.get("tone_consistency"),
            },
        },
    )
    save(project / "audio/mix-receipt.json", record)
    attach_mix(project, config)
    return {"status": "mixed_reused", "audio": str(target_audio),
            "audio_sha256": record["audio_sha256"], "reused_mix": record["reused_mix"]}


def mix(a):
    p, c = get_project(a)
    assert_narration(p, c)
    timing = read(p / "audio/timing-receipt.json")
    if timing.get("voice_sha256") != sha(p / c["voice"]):
        raise ValueError("旁白已变化，请先 retime 并校准字幕")
    if getattr(a, "reuse_from_project", None):
        if getattr(a, "music", None) or getattr(a, "music_plan", None):
            raise ValueError("复用原混音不能同时指定新的音乐")
        return reuse_mix(a, p, c)
    music = a.music
    music_plan = getattr(a, "music_plan", None)
    if music is None and music_plan is None:
        _, profile = load_author_profile(root=a.workspace, series_id=c["series_id"])
        value = profile.get("audio_mix", {}).get("background_music")
        if value:
            music = a.workspace / value
    cmd = [
        sys.executable,
        BUNDLE / "templates/animation/paper_theatre/scripts/mix_audio.py",
        "--project",
        p,
        "--voice",
        p / c["voice"],
        "--output",
        p / c["audio"],
    ]
    if music:
        cmd += ["--music", Path(music).resolve()]
    if music_plan:
        cmd += ["--music-plan", music_plan.resolve()]
    audio_inputs = audio_score_inputs(p, c)
    previous_mix = preserve_mix(p, c)
    run(cmd, p, a.workspace)
    r = read(p / "audio/mix-receipt.json")
    r.update(
        voice_sha256=sha(p / c["voice"]),
        score_sha256=sha(p / c["score"]),
        audio_sha256=sha(p / c["audio"]),
        audio_score_inputs=audio_inputs,
        previous_mix_snapshot=previous_mix,
    )
    save(p / "audio/mix-receipt.json", r)
    attach_mix(p, c)
    return {"status": "mixed", "audio": str(p / c["audio"])}


def render(a):
    p, c = get_project(a)
    style_selection = project_style_selection(p, c)
    allow_legacy = bool(getattr(a, "allow_legacy_ppt", False))
    enforce_anti_ppt_if_papercut(p, style_selection, allow_legacy=allow_legacy)
    assert_narration(p, c)
    assert_built(p)
    r = read(p / "audio/mix-receipt.json")
    if any(
        r.get(k) != sha(p / f)
        for k, f in [
            ("voice_sha256", c["voice"]),
            ("score_sha256", c["score"]),
            ("audio_sha256", c["audio"]),
        ]
    ):
        raise ValueError("声音或时间轴已变，请先 mix")
    out = resolve_project_output(p, a.output, a.workspace) if a.output else p / "out" / ("review-" + stamp() + ".mp4")
    run(
        [
            sys.executable,
            BUNDLE / "scripts/render_javascript_animation.py",
            "--project-root",
            p,
            "--html-entry",
            c["entry"],
            "--audio",
            p / c["audio"],
            "--output",
            out,
            "--fps",
            str(read(p / c["score"])["fps"]),
            "--requested-style-id",
            style_selection["style_id"],
            "--requested-renderer-id",
            style_selection["renderer_id"],
            "--review-candidate",
        ],
        p,
        a.workspace,
    )
    render_receipt_path = out.with_suffix(".receipt.json")
    render_receipt = read(render_receipt_path) if render_receipt_path.is_file() else {}
    if not out.is_file():
        return {
            "status": render_receipt.get("status", "render_not_completed_with_quality_debt"),
            "path": None,
            "output_target": str(out),
            "render_receipt": str(render_receipt_path) if render_receipt_path.is_file() else None,
            **style_selection,
            "renderer_selection": render_receipt.get("renderer_selection") or renderer_selection_report(
                style_selection["style_id"], style_selection["renderer_id"], {}
            ),
            "quality_debt": render_receipt.get("quality_debt", [{
                "code": "render_output_missing",
                "owner_stage": "media-production",
                "blocks_stage_progress": False,
                "blocks_quality_export": True,
            }]),
            "release_eligible": False,
        }
    renderer_selection = render_receipt.get("renderer_selection") or renderer_selection_report(
        style_selection["style_id"],
        style_selection["renderer_id"],
        {},
    )
    quality_debt = list(render_receipt.get("quality_debt", renderer_selection["quality_debt"]))
    if not render_receipt_path.is_file():
        quality_debt.append({
            "code": "render_receipt_missing",
            "owner_stage": "visual-review",
            "blocks_stage_progress": False,
        })
    result = {
        "status": render_receipt.get("status", "rendered"),
        "path": str(out),
        "sha256": sha(out),
        "score_sha256": sha(p / c["score"]),
        "bundle_sha256": sha(p / "dist/film.js"),
        "audio_sha256": sha(p / c["audio"]),
        **style_selection,
        "renderer_selection": renderer_selection,
        "quality_debt": quality_debt,
        "render_receipt": str(render_receipt_path) if render_receipt_path.is_file() else None,
        "release_eligible": False,
    }
    if result["status"] == "rendered" and str(style_selection.get("style_id") or "").startswith("papercut_theatre"):
        if not (allow_legacy or os.environ.get("AUTOCAST_ALLOW_LEGACY_PPT") == "1"):
            import anti_ppt_gate
            vr_report_path = p / "qa/visual_review_report.json"
            vr_grid_path = p / "qa/qa_8frames.jpg"
            vr_rep = anti_ppt_gate.evaluate_rendered_video_50pt(
                p,
                out,
                out_report_json=vr_report_path,
                out_grid_jpg=vr_grid_path,
            )
            result["qa_score_50"] = vr_rep["total_score_50"]
            result["visual_review_v2"] = {
                "ok": vr_rep["ok"],
                "total_score_50": vr_rep["total_score_50"],
                "subscores_10": vr_rep["subscores_10"],
                "mean_intra_shot_motion_l1": vr_rep["measured_telemetry"]["mean_intra_shot_motion_l1"],
                "report": str(vr_report_path),
                "contact_sheet": str(vr_grid_path),
            }
            if not vr_rep["ok"]:
                raise ValueError(
                    f"成片动态与视觉 50 分制实测未达标 (得分 {vr_rep['total_score_50']}/50, "
                    f"帧内动态 dM={vr_rep['measured_telemetry']['mean_intra_shot_motion_l1']}): "
                    f"详情见 {vr_report_path}"
                )
    if result["status"] == "rendered":
        save(p / "out/current.json", result)
    return result


def assets(a):
    p, c = get_project(a)
    data = read(p / c["assets"])
    if a.asset:
        safe_id(a.asset_id)
        if not a.source or not a.usage or not a.kind or not a.limits:
            raise ValueError("素材导入需要 --source 和 --usage 记录出处与使用边界")
        if any(r["asset_id"] == a.asset_id for r in data["assets"]):
            raise ValueError("素材 ID 已存在；新版本使用独立 ID，保留旧图")
        dest = p / "assets/imported" / (a.asset_id + a.asset.suffix.lower())
        if not a.asset.is_file():
            raise ValueError(f"素材文件不存在：{a.asset}")
        entry = {
            "asset_id": a.asset_id,
            "path": str(dest.relative_to(p)),
            "source_type": a.kind,
            "source": a.source,
            "visual_meaning": a.usage,
            "must_not_imply": a.limits,
            "status": "pending_review",
            "medical": False,
            "registration": {"pivot": {"x": 0.5, "y": 0.5}, "anchors": {}},
        }
        evidence_copies = []
        if a.metadata:
            meta = read(a.metadata)
            for k in [
                "source_url",
                "license",
                "prompt_ref",
                "generation_receipt",
                "license_evidence",
                "medical",
                "medical_reference",
            ]:
                if k in meta:
                    entry[k] = meta[k]
            for k in [
                "prompt_ref",
                "generation_receipt",
                "license_evidence",
                "medical_reference",
            ]:
                if entry.get(k):
                    evidence = (a.metadata.parent / entry[k]).resolve()
                    if not evidence.is_file():
                        raise ValueError(
                            f"素材证据 {k} 不存在：{evidence}；相对路径以 metadata 所在目录 {a.metadata.parent.resolve()} 为基准，尚未导入"
                        )
                    dst = (
                        p / "assets/evidence" / (a.asset_id + "-" + k + evidence.suffix)
                    )
                    evidence_copies.append((evidence, dst))
                    entry[k] = str(dst.relative_to(p))
        # Validate every evidence reference before touching imported files.
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(a.asset, dest)
        for evidence, dst in evidence_copies:
            dst.parent.mkdir(exist_ok=True)
            shutil.copy2(evidence, dst)
        data["assets"].append(entry)
        save(p / c["assets"], data)
    if a.registration:
        patch = read(a.registration)
        row = next(x for x in data["assets"] if x["asset_id"] == a.asset_id)
        for q in [
            patch.get("pivot", {"x": 0.5, "y": 0.5}),
            *patch.get("anchors", {}).values(),
        ]:
            if not all(
                isinstance(q.get(k), (int, float)) and 0 <= q[k] <= 1
                for k in ["x", "y"]
            ):
                raise ValueError("连接点须为图片内的归一化坐标")
        row["registration"] = patch
        save(p / c["assets"], data)
    from PIL import Image, ImageDraw

    dest = p / "qa/assets"
    dest.mkdir(parents=True, exist_ok=True)
    cards = []
    rows = []
    for item in data["assets"]:
        src = p / item["path"]
        if src.suffix.lower() not in [
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".tif",
            ".tiff",
        ]:
            rows.append(
                {
                    "id": item["asset_id"],
                    "kind": "procedural_or_vector",
                    "path": item["path"],
                }
            )
            cards.append(
                f"<p>{html.escape(item['asset_id'])}：程序或矢量素材，使用镜头预览查看。</p>"
            )
            continue
        im = Image.open(src).convert("RGBA")
        thumb = im.copy()
        thumb.thumbnail((280, 210))
        sheet = Image.new("RGB", (900, 260), "white")
        draw = ImageDraw.Draw(sheet)
        for i, color in enumerate(["#f5eddd", "#263b36", "#bd8cac"]):
            sheet.paste(color, (i * 300, 0, (i + 1) * 300, 225))
            sheet.paste(
                thumb,
                (i * 300 + (300 - thumb.width) // 2, (225 - thumb.height) // 2),
                thumb,
            )
        draw.text((10, 232), item["asset_id"], fill="black")
        file = dest / (safe_id(item["asset_id"]) + ".jpg")
        sheet.save(file)
        bbox = im.getchannel("A").getbbox()
        rows.append(
            {
                "id": item["asset_id"],
                "width": im.width,
                "height": im.height,
                "alpha_bounds": bbox,
                "registration": item.get("registration", {}),
            }
        )
        cards.append(
            f'<section><h2>{html.escape(item["asset_id"])}</h2><img src="{file.name}" width="900"><p>{html.escape(item.get("visual_meaning", item.get("usage", "")))}</p><pre>{html.escape(json.dumps(item.get("registration", {}), ensure_ascii=False, indent=2))}</pre></section>'
        )
    (dest / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>纸件素材台</title><style>body{font:16px system-ui;background:#eee;padding:24px}section{background:white;margin:20px;padding:20px}img{max-width:100%}</style><h1>纸件素材台</h1><p>浅、深、彩底与连接点记录；不自动批准视觉或医学质量。</p>'
        + "".join(cards)
    )
    save(dest / "inspection.json", rows)
    return {"count": len(rows), "board": str(dest / "index.html")}


def package(a):
    p, c = get_project(a)
    assert_narration(p, c)
    r = read(p / "out/current.json")
    source = Path(r["path"])
    assert_built(p)
    mix_record = read(p / "audio/mix-receipt.json")
    if mix_record.get("voice_sha256") != sha(p / c["voice"]):
        raise ValueError("旁白已变化，请重新对齐、混音并导出")
    if (
        sha(source) != r["sha256"]
        or sha(p / "dist/film.js") != r["bundle_sha256"]
        or sha(p / c["score"]) != r["score_sha256"]
        or sha(p / c["audio"]) != r["audio_sha256"]
    ):
        raise ValueError("成片与当前源码/声音不一致，不能交付旧版")
    review = {
        "technical": "decoded_by_renderer",
        "visual": "pending",
        "full_motion": "pending",
        "full_listening": "pending",
        "medical": "pending",
    }
    evidence = {}
    if a.review:
        evidence = read(a.review)
        if evidence.get("video_sha256") != r["sha256"]:
            raise ValueError("审看记录必须对应当前视频字节")
        review.update(evidence.get("reviews", {}))
    from publish_catalog import prepare_names
    prepare_names(a.workspace, c['series_id'])
    loc = locations(a.workspace, c['series_id'], c['episode_id'])
    target = a.output.resolve() if a.output else loc['user']
    # Explicit technical exports remain available outside the user delivery tree.
    internal_export = target != loc['user']
    if internal_export and target.is_relative_to(loc['user'].parent):
        raise ValueError("publish 只保留每集最新版；过程导出请放 work/ 或 productions/，不要建立版本子目录")
    if internal_export and target.exists():
        raise ValueError("过程导出已存在，请选择独立路径")
    score = read(p / c['score'])

    def tc(t):
        ms = round(t * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    scratch = a.workspace / 'tmp'
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='delivery-', dir=scratch) as folder:
        user = Path(folder) / 'publish'
        record = Path(folder) / 'record'
        user.mkdir(); record.mkdir()
        clone_or_copy(source, user / 'video.mp4')
        clone_or_copy(p / c['score'], record / 'score.json')
        clone_or_copy(p / c['narration'], record / 'narration.json')
        def _srt_lines(q):
            sub = str(q.get('subtext') or '').strip()
            return f"{q['text']}\n{sub}" if sub else str(q['text'])

        (user / 'subtitles.srt').write_text(
            "\n\n".join(f"{i + 1}\n{tc(q['start'])} --> {tc(q['end'])}\n{_srt_lines(q)}"
                         for i, q in enumerate(score['cues'])) + "\n", encoding='utf-8')
        if sha(user / 'video.mp4') != r['sha256']:
            raise ValueError("交付复制不一致")
        config = yaml.safe_load((a.workspace / 'workbench.yaml').read_text()) or {}
        catalog_ref = config.get('series', {}).get(c['series_id'], {}).get('release_catalog')
        entry = None
        catalog = {}
        if catalog_ref and (a.workspace / catalog_ref).is_file():
            catalog = yaml.safe_load((a.workspace / catalog_ref).read_text()) or {}
            entries = [e for e in catalog.get('episodes', []) if e.get('id') == c['episode_id']]
            if len(entries) == 1:
                entry = entries[0]
        debt = list(r.get('quality_debt', []))
        if entry:
            for platform, name in [('xiaohongshu', '小红书文案.txt'), ('channels', '微信视频号文案.txt')]:
                (user / name).write_text(platform_text(entry, platform), encoding='utf-8')
        else:
            debt.append({'code': 'release_copy_pending', 'owner_stage': 'evidence-plan',
                         'blocks_stage_progress': False})
        try:
            _v4_run_cmd(['ffmpeg', '-y', '-v', 'error', '-ss', str(min(3.5, float(score['duration']) / 2)),
                            '-i', str(source), '-frames:v', '1', str(user / '封面.jpg')], check=True,
                           stdout=_V4_DEVNULL, stderr=_V4_PIPE)
        except (OSError, _v4_cmd_err):
            debt.append({'code': 'cover_pending', 'owner_stage': 'review-handoff',
                         'blocks_stage_progress': False})
        attachments = {}
        for src, name, key in [
            ('audio/narration-normalized.wav', 'narration.wav', 'voice'),
            ('audio/narration_beats.json', 'narration_beats.json', 'narration_receipt'),
            ('audio/pronunciation-review.json', 'pronunciation-review.json', 'pronunciation_review'),
            ('audio/narration-foley-only.wav', 'narration-foley-only.wav', 'no_music'),
            ('audio/mix-receipt.json', 'mix-receipt.json', 'mix_receipt'),
            ('audio/narration-foley-only.receipt.json', 'no-music-receipt.json', 'no_music_receipt'),
            ('preproduction/music-plan.json', 'music-plan.json', 'music_plan'),
            ('preproduction/storyboard.json', 'storyboard.json', 'storyboard'),
            ('qa/visual_review_report.json', 'visual_review_report.json', 'visual_review_report'),
            ('qa/qa_8frames.jpg', 'qa_8frames.jpg', 'visual_review_contact'),
        ]:
            if (p / src).is_file():
                clone_or_copy(p / src, record / name)
                attachments[key] = name
        preview_ref = evidence.get('review_scope', {}).get('preview')
        render_receipt = Path(r.get('render_receipt', '_missing_'))
        if not render_receipt.is_absolute():
            render_receipt = p / render_receipt
        if render_receipt.is_file():
            shutil.copy2(render_receipt, record / 'render-receipt.json')
            attachments['render_receipt'] = 'render-receipt.json'
        if preview_ref and Path(preview_ref).is_file():
            preview = Path(preview_ref)
            shutil.copy2(preview, record / 'preview.json')
            attachments['preview'] = 'preview.json'
            if (preview.parent / 'contact.jpg').is_file():
                shutil.copy2(preview.parent / 'contact.jpg', record / 'contact.jpg')
                attachments['contact_sheet'] = 'contact.jpg'
        # Human-facing latest-only publish folders contain the media and copy.
        # Review evidence lives in deliveries; never write relative links to
        # files that exist only in that internal record from the public folder.
        final_record = target
        artifact_record = target if internal_export else loc['record']
        relative = lambda file: os.path.relpath(file, final_record)
        result = {**r, 'schema': 'paper_review_delivery/v1', 'series_id': c['series_id'],
                  'episode_id': c['episode_id'], 'project': str(p),
                  'production_version': p.name, 'video': relative(target / 'video.mp4'),
                  'delivery_layout': 'internal_export' if internal_export else 'latest_only',
                  'reviews': review, 'quality_debt': debt, 'release_eligible': False, 'uploaded': False,
                  'artifacts': {'video': relative(target / 'video.mp4'),
                                'subtitles': relative(target / 'subtitles.srt'),
                                'score': str(artifact_record / 'score.json'),
                                'narration_script': str(artifact_record / 'narration.json'),
                                'source_project': str(p), **attachments},
                  'review_scope': evidence.get('review_scope', {}),
                  'review_evidence': str(a.review.resolve()) if a.review else None}
        if entry:
            result['copy_revision'] = catalog.get('copy_revision')
            result['publication_copy'] = {
                'catalog': str(a.workspace / catalog_ref),
                'catalog_sha256': sha(a.workspace / catalog_ref),
                'artifacts': {platform: {'path': str(target / name), 'sha256': sha(user / name)}
                    for platform, name in [('xiaohongshu', '小红书文案.txt'), ('channels', '微信视频号文案.txt')]},
                'editorial_review': entry.get('copy_review', 'pending'),
            }
        save(record / 'manifest.json', result)
        (user / '发布交付包.md').write_text(
            f"# {c['title']}\n\n[观看视频](video.mp4) · [小红书文案](小红书文案.txt) · [视频号文案](微信视频号文案.txt)\n\n"
            "本目录只保留最新版。视频用于审看，完整动态、听感和医学审核按当前记录分别确认；尚未上传平台。\n",
            encoding='utf-8')
        if internal_export:
            target.mkdir(parents=True)
            for directory in (user, record):
                for file in directory.iterdir():
                    shutil.copy2(file, target / file.name)
            return {'status': 'packaged_internal_candidate', 'directory': str(target), 'release_eligible': False}
        pointer = install(a.workspace, c['series_id'], c['episode_id'], user, record)
    return {'status': 'packaged_and_read_back', 'directory': str(target),
            'manifest': pointer['manifest'], 'previous_delivery': pointer['previous_delivery'],
            'quality_debt': debt, 'release_eligible': False,
            'navigation': pointer.get('navigation')}


def prune(a):
    """Project-scoped lifecycle closeout: plan or apply verified pruning without full-workspace scans."""
    p, _c = get_project(a, auto_hydrate=False)
    import plan_workspace_retention as retention
    parts = set(getattr(a, "parts", None) or ["node_modules", "review_frame", "audio", "render_temporary"])
    policy = {
        "protected_projects": [str(p.relative_to(a.workspace))] if getattr(a, "keep_wip", False) else [],
        "scope": "single_project",
        "project": str(p.relative_to(a.workspace)),
    }
    plan_data = retention.plan(a.workspace, policy, project_filter=[p])
    output_path = (
        resolve_project_output(p, a.output, a.workspace)
        if getattr(a, "output", None)
        else p / "qa" / ("lifecycle-apply.json" if getattr(a, "apply", False) else "lifecycle-plan.json")
    )
    if not getattr(a, "apply", False):
        retention.write(output_path, plan_data)
        return {
            "status": "planned",
            "project": str(p),
            "plan": str(output_path),
            "summary": plan_data["summary"],
        }
    plan_path = output_path.with_name(output_path.stem + "-plan.json")
    retention.write(plan_path, plan_data)
    retention.apply(plan_path, output_path, parts=parts)
    receipt = read(output_path)
    return {
        "status": "pruned",
        "project": str(p),
        "plan": str(plan_path),
        "receipt": str(output_path),
        "parts": sorted(parts),
        "summary": receipt["summary"],
    }


def seal(a):
    """Seal one or a batch of verified published episodes sharing one global asset index."""
    import project_lifecycle
    extra = list(getattr(a, "batch_project", None) or [])
    if extra:
        targets = ([a.project] if getattr(a, "project", None) else []) + extra
        for cand in targets:
            resolved = cand.resolve() if cand.is_absolute() else (a.workspace / cand).resolve()
            if read(resolved / "project.json").get("schema") != "paper_project/v1":
                raise ValueError(f"不是已登记的纸剧场项目：{resolved}")
        return project_lifecycle.seal_projects_batch(
            targets,
            a.workspace,
            apply=getattr(a, "apply", False),
            workers=int(getattr(a, "workers", 6) or 6),
        )
    p, _c = get_project(a, auto_hydrate=False)
    return project_lifecycle.seal_project(p, a.workspace, apply=getattr(a, "apply", False))


def hydrate(a):
    """Restore dehydrated assets, MP4, and lossless FLAC audio back into working state."""
    p, _c = get_project(a, auto_hydrate=False)
    import project_lifecycle
    return project_lifecycle.hydrate_project(p, a.workspace)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--workspace",
        type=Path,
        default=Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", ".")),
    )
    p.add_argument("--project", type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    for cmd in ["init", "adopt"]:
        s = sub.add_parser(cmd)
        s.add_argument("--series", required=True)
        s.add_argument("--episode", required=True)
        s.add_argument("--title")
        s.add_argument("--from-project", type=Path)
        s.add_argument("--narration", type=Path)
        s.add_argument("--style-id", help="单集风格选择；未知风格保留并交给导演/Review 判断")
        s.add_argument("--renderer", help="单集 renderer 选择；未激活后端不阻断前置工作")
        s.add_argument("--style-profile-ref")
        s.add_argument("--no-register", action="store_true", help="初始化或纳管独立沙盒工程，不写入或修改全局 workbench.yaml")
    sub.add_parser("inspect")
    s = sub.add_parser("revise")
    s.add_argument("--from-project", type=Path, required=True, help="明确源工程；独立复制可编辑文件，不使用硬链接")
    s.add_argument("--refresh-kit", action="store_true", help="创建修订后顺带从工作台模板同步最新 src/kit/*.ts（保留源工程独有文件）")
    s = sub.add_parser("build")
    s.add_argument("--allow-legacy-ppt", action="store_true", help="仅用于历史旧稿只读排查，正式生产严禁开启")
    s = sub.add_parser("retime")
    s.add_argument("--reference-score", type=Path, help="可选：用精确旧版Score恢复原字幕断句，不改变当前镜头动作")
    s.add_argument("--reference-narration", type=Path, help="可选：原声段回执，用真实声音区间映射字幕；优先读取参考Score同目录回执")
    s = sub.add_parser("library")
    s.add_argument("--query")
    s.add_argument("--kind", help="按已登记类型检索，不强制类型枚举")
    s.add_argument("--scope", help="按复用范围检索")
    s.add_argument("--refresh", action="store_true", help="重建完整看图库，不受查询过滤影响")
    library_action = s.add_mutually_exclusive_group()
    library_action.add_argument("--ingest-project", action="store_true", help="独立保存所选单集素材与现有来源证据")
    library_action.add_argument("--register", type=Path, help="登记代码、动作、声音或其他素材包")
    library_action.add_argument("--use", help="将素材库精确版本复制到当前项目")
    s.add_argument("--asset-id", action="append", help="归档时选择素材；复用图像时指定新 ID")
    s.add_argument("--revision", help="复用的精确版本；缺省取最新登记版本")
    s.add_argument("--notes", type=Path, help="可选策展说明：标题、用途、范围与标签")
    s = sub.add_parser("align")
    s.add_argument("--python", required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--device", default="cpu")
    s = sub.add_parser("narrate")
    s.add_argument("--beat", action="append")
    s.add_argument("--force", action="store_true")
    s = sub.add_parser("captions")
    s.add_argument("--cues", type=Path, required=True)
    s.add_argument("--clamp-micro-overlap", type=float, default=0.0,
                   help="自动夹紧不超过指定秒数（如 0.15）的 ASR 词边界微重叠，真实重叠仍报错")
    s.add_argument("--sync-captions-json", action="store_true",
                   help="同步将校准后的字幕原子落盘至项目根目录 captions.json")
    s = sub.add_parser("assets")
    s.add_argument("--asset", type=Path)
    s.add_argument("--asset-id")
    s.add_argument("--source")
    s.add_argument("--usage")
    s.add_argument("--limits")
    s.add_argument(
        "--kind",
        choices=["authored_graphic", "reviewed_library", "imagegen", "licensed_web"],
    )
    s.add_argument("--registration", type=Path)
    s.add_argument("--metadata", type=Path)
    s = sub.add_parser("preview")
    s.add_argument("--shot")
    s.add_argument("--neighbors", action="store_true")
    s.add_argument("--start", type=float)
    s.add_argument("--end", type=float)
    s.add_argument("--clean", action="store_true")
    s.add_argument("--compact-motion-strips", action="store_true", default=True,
                   help="保留动作条带与关键/事件帧，省去条带的逐张源帧")
    s.add_argument("--retain-motion-strip-frames", action="store_false", dest="compact_motion_strips",
                   help="本次动作诊断确需时保留逐张源帧；默认仅保留条带")
    s.add_argument("--retain-numbered-frames", action="store_true", default=False,
                   help="除疑点帧外额外保留全部编号帧；默认仅留 contact.jpg 与疑点定位帧")
    s.add_argument("--output", type=Path)
    s.add_argument("--width", type=int, default=1280)
    s.add_argument("--height", type=int, default=720)
    s = sub.add_parser("mix")
    music_options = s.add_mutually_exclusive_group()
    music_options.add_argument("--music", type=Path)
    music_options.add_argument("--music-plan", type=Path)
    music_options.add_argument("--reuse-from-project", type=Path,
                               help="Reuse unchanged audio bytes from the same episode before visual revision")
    s = sub.add_parser("render")
    s.add_argument("--output", type=Path)
    s.add_argument("--allow-legacy-ppt", action="store_true", help="仅用于历史旧稿只读排查，正式生产严禁开启")
    s = sub.add_parser("package")
    s.add_argument("--output", type=Path)
    s.add_argument("--review", type=Path)
    s = sub.add_parser("prune")
    s.add_argument("--apply", action="store_true", help="按精确计划执行单集收尾清理与无损归档；默认只输出计划")
    s.add_argument("--keep-wip", action="store_true", help="将该单集按在制返修保护（仍清理编号帧、动作条源帧与项目级 node_modules）")
    s.add_argument("--parts", nargs="+", choices=["node_modules", "review_frame", "audio", "render_temporary"],
                   default=["node_modules", "review_frame", "audio", "render_temporary"])
    s.add_argument("--output", type=Path)
    s = sub.add_parser("seal")
    s.add_argument("--apply", action="store_true", help="将已发布且字节一致的定稿单集转入封存态（清理过程数据、无损压缩混音/片段并脱水库素材副本）；默认只预览")
    s.add_argument("--batch-project", type=Path, action="append",
                   help="批量封存多个单集目录并共享一次全局资产哈希索引（比逐集子进程快约 19 倍）")
    s.add_argument("--workers", type=int, default=6, help="批量封存并发工作线程数（默认 6）")
    sub.add_parser("hydrate")
    a = p.parse_args()
    a.workspace = a.workspace.resolve()
    if not a.project and a.command != "library" and not (a.command == "seal" and getattr(a, "batch_project", None)):
        p.error("需要 --project")
    try:
        result = globals()[{"init": "initialize"}.get(a.command, a.command)](a)
        if a.command == "preview":
            # Full locators remain in preview.json; do not replay the entire
            # frame-by-frame report into a long-running conversation.
            debts = result.get("quality_debt", [])
            groups = {}
            for debt in debts:
                key = (debt.get("code") or debt.get("kind") or "unspecified",
                       debt.get("owner_stage"), debt.get("blocks_quality_export", False))
                if key not in groups:
                    groups[key] = {k: debt[k] for k in (
                        "code", "kind", "owner_stage", "blocks_stage_progress",
                        "blocks_quality_export", "semantic_review_required") if k in debt}
                    groups[key].update(count=0, evidence_ref=result.get("preview_receipt"))
                groups[key]["count"] += 1
            result = {**result, "quality_debt": list(groups.values()),
                      "quality_debt_count": len(debts), "diagnostic_scope": "summary_full_report_in_receipt"}
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, KeyError, StopIteration) as e:
        p.exit(1, f"{e}\n")


if __name__ == "__main__":
    main()
