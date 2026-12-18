"""Native Workbench contracts and explicit tool dispatch; no second scheduler."""

from __future__ import annotations

import hashlib
import filecmp
import json
import math
import os
from pathlib import Path
import subprocess
import sys

import yaml

BUNDLE = Path(__file__).resolve().parents[1] / "workbench"
TOOLS = {
    "plan_workspace_retention": ("read_or_explicit_write", "先判断媒体与项目构建依赖的保留必要性，生成精确清单后清理派生物/项目级 node_modules、无损保留必要证据及恢复回读，支持 check 健康巡检"),
    "shared_node_deps": ("read_or_explicit_write", "按 package-lock.json 依赖指纹维护工作区共享 Node 构建依赖池，避免单集目录重复安装 node_modules"),
    "media_asset_library": ("read_or_explicit_write", "独立 MAC 资产库自动准备、只读查询和精确版本取用；允许适配和新创"),

    "publish_catalog": ("write", "中文主题与集名交付、总观看入口和文案合集；显式迁移、可恢复归档及只读链接回查"),
    "animation_lab": ("write", "风格圣经查询与原创媒介动作样例的构建、预览、声音和本地导出"),
    "paper_project": (
        "write",
        "单集制作与返修；library 检索、独立归档及精确版本复用图像、代码、动作和声音",
    ),
    "render_narration": (
        "generate",
        "按明确旁白输入和声段生成；自动选择登记的独立声音环境",
    ),
    "audit_pronunciation": ("write", "从当前系列定位具体词的注音覆盖、原音与待听范围；不判断发音通过"),
    "audit_audio_freshness": ("read_only", "核对源 take、时码、混音、当前渲染和 publish 的 SHA 绑定；不判断发音或完整听感"),
    "audit_narration_samples": ("read_only", "逐段检查源 take 是否完整包含在原始拼接 PCM 中；不判断发音、语气或最终视频"),
    "audit_paper_captions": ("read_only", "核对批准正文与当前字幕完整性、声段归属和时间窗口；输出独立提案，不批准同期或听感"),
    "audit_text_layout": ("write", "从登记的当前预览定位文字区域越界与遮挡疑点，生成审查裁图；不自动改布局或批准视觉"),
    "audit_label_contract": ("write", "扫描单集代码中未绑定文字安全区的低层调用；生成质量债导航，不阻断制作"),
    "build_no_music_mix": ("write", "导出绑定当前旁白与事件的无BGM审听音轨；不改正式混音"),
    "workbench_config": ("read_only", "配置、作者覆盖、依赖和资产校验"),
    "media_backend": ("network_read", "后端解析和按需服务诊断；不生成媒体"),
    "configure_voice": ("write", "显式选择参考声线或 Edge，保留参考音频并重置声线待审"),
    "environment_check": ("read_only", "本地核心、JS 渲染和可选媒体依赖诊断"),
    "render_series_tts": ("generate", "已审旁白配音与逐段回执"),
    "render_edge_tts": (
        "generate",
        "整篇 Edge 保底旁白、固定参数、响度归一化；听感待审",
    ),
    "audio_baseline": ("write", "整轨与场景响度检测；不推断情绪通过"),
    "check_animation_assets": (
        "read_only",
        "动画素材来源、医学用途、审核引用与镜头覆盖",
    ),
    "render_javascript_animation": (
        "write",
        "素材准入后先 --preview 检查定帧与联系表，再执行本地 JS 渲染与合成",
    ),
    "resolve_motion_audit": (
        "write",
        "只读汇集当前 Score 声明为待审材料；不写 Score、不推断反应/落定或批准真实动作",
    ),
    "transcribe_series_whisper": ("write", "ASR 辅助对齐；不覆盖审定医学文字"),
    "build_episode_timelines": ("write", "审定字幕、节拍和制作单"),
    "queue_h3_shots": ("generate", "显式备选 H3 提交、原任务轮询、官方提示直通"),
    "render_series_h3": ("generate", "显式备选：按系列调用 H3 镜头队列"),
    "fetch_h3_receipt": ("download", "按原回执下载精确输出"),
    "build_episode_video": ("write", "旧制作单合成器：字幕、品牌、画布、混音"),
    "build_series_videos": ("write", "系列或指定单集合成与原动画合同"),
    "qa_series_videos": ("write", "技术 QA 与所选范围联系表"),
    "build_timeline_review": ("write", "同期画面、PCM、SRT、可选 ASR 联合定位"),
    "build_controlled_visuals": ("write", "确定性图示素材；仍须解释与视觉准入审查"),
    "build_handdrawn_pulse_animation": (
        "write",
        "手绘脉冲动画素材；不自动认定为合格成片",
    ),
    "generate_gentle_bgm": ("write", "确定性无歌词背景音乐"),
    "package_review": ("write", "原制作单的单集审看包、双平台文案与字节回读"),
    "build_release_packages": ("write", "原正式 final 合同与双平台文案"),
    "build_keyframe_library": ("write", "已审目录校验及 HTML、CSV、缩略图投影"),
    "project_lifecycle": (
        "write",
        "三态生命周期治理：已发布单集定稿封存(seal)/按需自动解冻(hydrate)、已退役修订谱系归档退场与交付备份限额清理",
    ),
}


CANONICAL_TOOLS = {"media_asset_library", "publish_catalog", "animation_lab", "paper_project", "plan_workspace_retention", "project_lifecycle", "shared_node_deps", "render_narration", "render_series_tts", "configure_voice", "environment_check", "render_javascript_animation", "audit_pronunciation", "audit_audio_freshness", "audit_narration_samples", "audit_paper_captions", "audit_text_layout", "audit_label_contract", "build_no_music_mix", "resolve_motion_audit"}


def resolve_tool(root: Path, name: str, bundled=False) -> tuple[Path, Path]:
    if name not in TOOLS:
        raise ValueError("未知工作台工具")
    local = root / "scripts" / (name + ".py")
    script = (
        BUNDLE / "scripts" / (name + ".py")
        if bundled or name in CANONICAL_TOOLS or not local.is_file()
        else local
    )
    core = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    # Model workers select their registered isolated interpreter themselves.
    python = core if core.is_file() else Path(sys.executable)
    return script, python


def tool_inventory(root: Path) -> dict:
    entries = []
    for name, (effect, purpose) in TOOLS.items():
        script, python = resolve_tool(root, name)
        entries.append(
            {
                "name": name,
                "effect": effect,
                "purpose": purpose,
                "path": str(script),
                "python": str(python),
                "exists": script.is_file(),
                "implementation": "package"
                if script.is_relative_to(BUNDLE)
                else "workspace",
            }
        )
    return {"read_only": True, "tools": entries, "production_ready": None}


def run_tool(root: Path, name: str, arguments: list[str], bundled=False) -> int:
    root = root.resolve()
    script, python = resolve_tool(root, name, bundled)
    env = dict(
        os.environ,
        MED_AUTOCAST_WORKSPACE_ROOT=str(root),
        MED_AUTOCAST_HELPERS_ROOT=str(Path(__file__).resolve().parent),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return subprocess.run(
        [str(python), str(script), *arguments], cwd=root, env=env
    ).returncode


def read_object(path: Path) -> dict:
    value = (
        yaml.safe_load(path.read_text())
        if path.suffix in (".yaml", ".yml")
        else json.loads(path.read_text())
    )
    if not isinstance(value, dict):
        raise ValueError(f"期望对象：{path.name}")
    return value


_FAILED_REVIEW_STATES = frozenset(
    {"failed", "rejected", "blocked", "denied", "disapproved", "invalid"}
)
_SATISFIED_REVIEW_STATES = frozenset(
    {
        "approved",
        "passed",
        "accepted",
        "verified",
        "completed",
        "ok",
        "decoded_by_renderer",
    }
)


def _is_failed_review_state(value) -> bool:
    if value is False:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _FAILED_REVIEW_STATES
    if isinstance(value, dict):
        if value.get("accepted") is False or value.get("approved") is False:
            return True
        status = value.get("status")
        if isinstance(status, str) and status.strip().lower() in _FAILED_REVIEW_STATES:
            return True
    return False


def _is_satisfied_review_state(value) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _SATISFIED_REVIEW_STATES
    if isinstance(value, dict):
        if value.get("accepted") is True or value.get("approved") is True:
            return True
        status = value.get("status")
        if isinstance(status, str) and status.strip().lower() in _SATISFIED_REVIEW_STATES:
            return True
    return False


def _append_unique_debt(debt_list: list[dict], item: dict) -> None:
    if not isinstance(item, dict):
        return
    if item not in debt_list:
        debt_list.append(item)


def _report_failed_reviews(debts: list[dict]) -> None:
    failures = [row for row in debts if _is_failed_review_state(row.get("status"))]
    if failures:
        label = "交付文案审查未通过" if failures[0].get("review") == "editorial_review" else "交付包含未通过的审查项"
        details = json.dumps(debts, ensure_ascii=False)
        raise ValueError(f"{label}，返工清单 {details}")


def preflight_native(
    root: Path,
    series: str,
    episode: str,
    plan_ref: str,
    master_ref: str,
    delivery_ref=None,
    source_review_ref=None,
    allowed_roots=(),
) -> dict:
    """Read original YAML/JSON in place. Preserve quality debt, never mint approval.

    plan/master are independent current-task selections, not inferred from mtime
    or the delivery being checked. No new selection/delivery JSON is required.
    """
    roots = [root.resolve(), *(Path(p).resolve() for p in allowed_roots)]

    def path(ref, base=root):
        if not isinstance(ref, (str, Path)) or not str(ref):
            raise ValueError("缺少精确文件引用")
        p = (base / ref).resolve()
        if not any(p.is_relative_to(r) for r in roots):
            raise ValueError("引用越出工作区；外部存储需显式 --allow-root")
        if not p.is_file():
            raise ValueError(f"引用文件不存在：{p}")
        return p

    def resolve_dir(ref, base=root) -> Path:
        p = (base / ref).resolve()
        if not any(p.is_relative_to(r) for r in roots):
            raise ValueError("引用越出工作区；外部存储需显式 --allow-root")
        return p

    config = read_object(path("workbench.yaml"))
    if config.get("schema") != "medical_video_workbench/v2":
        raise ValueError("不支持的工作台合同")
    row = config.get("series", {}).get(series)
    if (
        not row
        or not episode
        or Path(episode).name != episode
        or episode in (".", "..")
    ):
        raise ValueError("未知系列或无效集号")
    directories = config.get("directories", {}) if isinstance(config.get("directories"), dict) else {}
    deliveries_root = resolve_dir(directories.get("deliveries", "deliveries"))
    publish_series_root = resolve_dir(
        row.get("publish_root", str(Path(directories.get("publish", "publish")) / series))
    )
    episode_folder = (row.get("delivery") or {}).get("episode_dirs", {}).get(episode, episode)
    if (
        not isinstance(episode_folder, str)
        or not episode_folder
        or Path(episode_folder).name != episode_folder
        or episode_folder in (".", "..")
    ):
        raise ValueError("无效交付目录名称")
    default_user_dir = publish_series_root / episode_folder

    episode_root = (root / row["production_root"] / episode).resolve()
    plan_path, master = path(plan_ref), path(master_ref)
    plan = read_object(plan_path)
    if plan.get("schema") == "paper_project/v1":
        if plan.get("series_id") != series or plan.get("episode_id") != episode:
            raise ValueError("纸剧场项目身份不一致")
        project = plan_path.parent
        selected = path(
            row.get("episodes", {}).get(episode, {}).get("project", "")
            + "/project.json"
        )
        if selected != plan_path:
            raise ValueError("项目不是工作区登记的当前单集")
        pointer_file = deliveries_root / series / f"{episode}.json"
        pointer = read_object(path(pointer_file)) if pointer_file.is_file() else None
        delivery_path = (
            path(delivery_ref)
            if delivery_ref
            else path(pointer["manifest"])
            if pointer and pointer.get("manifest")
            else path(deliveries_root / series / episode / "manifest.json")
        )
        delivery = read_object(delivery_path)
        if (
            delivery.get("schema") != "paper_review_delivery/v1"
            or delivery.get("series_id") != series
            or delivery.get("episode_id") != episode
        ):
            raise ValueError("纸剧场交付身份不一致")
        if delivery.get("delivery_layout") == "internal_export":
            user_dir = delivery_path.parent
        elif (
            pointer
            and pointer.get("current")
            and (
                not delivery_ref
                or (pointer.get("manifest") and path(pointer["manifest"]) == delivery_path)
            )
        ):
            user_dir = resolve_dir(pointer["current"])
        elif (delivery_path.parent / str(delivery.get("video", "video.mp4"))).is_file():
            user_dir = delivery_path.parent
        else:
            user_dir = default_user_dir

        sha = lambda f: hashlib.sha256(f.read_bytes()).hexdigest()
        current = read_object(path("out/current.json", project))
        if path(current["path"]) != master:
            raise ValueError("不是当前选择的成片")
        published = path(delivery["video"], user_dir)
        if not sha(master) == sha(published) == delivery["sha256"] == current["sha256"]:
            raise ValueError("交付不是当前成片字节")
        for key, ref in [
            ("score_sha256", plan["score"]),
            ("bundle_sha256", "dist/film.js"),
            ("audio_sha256", plan["audio"]),
        ]:
            if sha(path(ref, project)) != delivery[key]:
                raise ValueError("交付与当前项目输入不一致")
        build = read_object(path("dist/build-receipt.json", project))
        for name, value in build["inputs"].items():
            if sha(path(name, project)) != value:
                raise ValueError("成片后源码或素材已变化，请重新构建与交付")
        mix = read_object(path("audio/mix-receipt.json", project))
        if mix.get("voice_sha256") != sha(path(plan["voice"], project)):
            raise ValueError("交付后旁白已变化")
        if (project / "audio/needs-remix.json").is_file():
            raise ValueError("旁白已更新且存在待混音标记，请重新混音与交付")
        artifacts = delivery.get("artifacts", {})
        score_copy = path(artifacts.get("score", "score.json"), delivery_path.parent)
        narration_copy = path(artifacts.get("narration_script", "narration.json"), delivery_path.parent)
        if sha(score_copy) != sha(
            path(plan["score"], project)
        ) or sha(narration_copy) != sha(
            path(plan["narration"], project)
        ):
            raise ValueError("交付文稿与当前项目不一致")
        subtitles_ref = artifacts.get("subtitles", "subtitles.srt")
        subtitles_base = (
            user_dir
            if (user_dir / str(subtitles_ref)).is_file() or delivery.get("delivery_layout") != "internal_export"
            else delivery_path.parent
        )
        subtitles_file = path(subtitles_ref, subtitles_base)
        project_score = read_object(path(plan["score"], project))
        if project_score.get("cues") and not subtitles_file.read_text(encoding="utf-8").strip():
            raise ValueError("交付字幕为空")

        pub_copy = delivery.get("publication_copy")
        if isinstance(pub_copy, dict):
            if pub_copy.get("catalog") and pub_copy.get("catalog_sha256"):
                if sha(path(pub_copy["catalog"])) != pub_copy["catalog_sha256"]:
                    raise ValueError("交付文案目录已变化，请重新打包交付")
            copy_artifacts = pub_copy.get("artifacts")
            if isinstance(copy_artifacts, dict):
                for platform_key, copy_meta in copy_artifacts.items():
                    if isinstance(copy_meta, dict) and copy_meta.get("path") and copy_meta.get("sha256"):
                        if sha(path(copy_meta["path"], user_dir)) != copy_meta["sha256"]:
                            raise ValueError(f"交付平台文案 {platform_key} 与打包回执不一致")

        raw_claims = delivery.get("reviews", {})
        if not isinstance(raw_claims, dict):
            raise ValueError("交付审查声明必须为对象")
        claims = dict(raw_claims)
        paper_debt: list[dict] = []
        for inherited in delivery.get("quality_debt", []) or []:
            if isinstance(inherited, dict):
                _append_unique_debt(paper_debt, dict(inherited))
        for review_key, review_val in claims.items():
            if _is_failed_review_state(review_val) or not _is_satisfied_review_state(review_val):
                _append_unique_debt(paper_debt, {"review": review_key, "status": review_val})
        if isinstance(pub_copy, dict) and "editorial_review" in pub_copy:
            editorial_val = pub_copy["editorial_review"]
            if _is_failed_review_state(editorial_val) or not _is_satisfied_review_state(editorial_val):
                _append_unique_debt(
                    paper_debt,
                    {"review": "editorial_review", "status": editorial_val},
                )
        timing_file = project / "audio/timing-receipt.json"
        if timing_file.is_file():
            timing_data = read_object(path(timing_file))
            if timing_data.get("source_beats_without_audio") or timing_data.get(
                "narration_text_changes_need_new_audio"
            ):
                _append_unique_debt(
                    paper_debt,
                    {
                        "code": "incomplete_narration_audio_coverage",
                        "status": "pending",
                        "source_beats_without_audio": timing_data.get("source_beats_without_audio", []),
                        "narration_text_changes_need_new_audio": timing_data.get(
                            "narration_text_changes_need_new_audio", []
                        ),
                    },
                )
        _report_failed_reviews(paper_debt)

        return {
            "schema": "med_autocast_native_preflight/v1",
            "status": "passed",
            "read_only": True,
            "series_id": series,
            "episode_id": episode,
            "plan": str(plan_path),
            "master": str(master),
            "delivery": str(delivery_path),
            "publish_directory": str(user_dir),
            "video_bytes_equal": True,
            "review_claims": claims,
            "quality_debt": paper_debt,
            "domain_quality_approved": False,
            "publication_authorized": False,
            "release_eligible": False,
        }
    if plan.get("schema") not in (
        "video_production_plan/v2",
        "video_production_plan/v3",
    ):
        raise ValueError("不支持的制作单合同")
    if plan.get("episode_id") != episode:
        raise ValueError("制作单集号不一致")
    audio = path(plan.get("audio", {}).get("source"), episode_root)
    srt = path(plan.get("subtitles", {}).get("source"), episode_root)
    catalog_path = path(row["release_catalog"])
    catalog = read_object(catalog_path)
    if catalog.get("series_id") != series:
        raise ValueError("文案目录系列不一致")
    catalog_entries = [e for e in catalog.get("episodes", []) if e.get("id") == episode]
    if len(catalog_entries) != 1:
        raise ValueError("文案目录缺少本集或集号重复")
    debt, checked = [], []
    if (
        plan.get("animation", {}).get("renderer") == "javascript"
        or plan.get("delivery", {}).get("primary_video_backend") == "js_animation_local"
    ):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "animation_asset_admission", BUNDLE / "scripts/check_animation_assets.py"
        )
        admission_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(admission_module)
        admission = admission_module.check_assets(
            path(plan.get("animation", {}).get("asset_manifest"), plan_path.parent)
        )
        if admission["status"] != "passed":
            raise ValueError("动画素材未准入：" + ", ".join(admission["pending"]))
    reviews = read_object(path(source_review_ref)) if source_review_ref else {}
    # Native source-review files may use either a direct ID map or a shots map.
    reviews = reviews.get("shots", reviews)
    if not isinstance(reviews, dict):
        raise ValueError("源片审查记录必须为对象")
    timeline = plan.get("visual_timeline")
    if not isinstance(timeline, list) or not timeline:
        raise ValueError("制作单缺少实际时间轴")
    previous = 0.0
    for segment in timeline:
        start, end = float(segment["start"]), float(segment["end"])
        begin = float(segment.get("source_start", 0))
        finish = float(segment.get("source_end", begin + end - start))
        if (
            not all(math.isfinite(v) for v in (start, end, begin, finish))
            or abs(start - previous) > 0.002
            or end <= start
            or begin < 0
            or finish <= begin
        ):
            raise ValueError("镜头时间轴或源区间无效")
        previous = end
        source = path(segment["source"], episode_root / "candidates")
        sid = segment.get("source_id") or segment.get("diversity_scene")
        record = reviews.get(sid, {}) if sid else {}
        candidates = [record]
        for ref in (plan.get("source_review"), segment.get("source_review")):
            if ref:
                linked = read_object(path(ref))
                linked = linked.get("shots", linked)
                if not isinstance(linked, dict):
                    raise ValueError("源片审查记录必须为对象")
                candidates.extend(
                    v
                    for key, v in linked.items()
                    if key == sid
                    or (
                        isinstance(v, dict)
                        and (v.get("source_ref") or v.get("source") or v.get("path"))
                        and path(
                            v.get("source_ref") or v.get("source") or v.get("path")
                        )
                        == source
                    )
                )
        # Explicit path mappings also apply when an older plan has no source ID.
        candidates.extend(
            v
            for v in reviews.values()
            if isinstance(v, dict)
            and (v.get("source_ref") or v.get("source") or v.get("path"))
            and path(v.get("source_ref") or v.get("source") or v.get("path")) == source
        )
        if any(not isinstance(v, dict) for v in candidates):
            raise ValueError("无效源片审查项")
        if any(v.get("accepted") is False for v in candidates):
            raise ValueError(f"制作单使用已拒绝的源片：{sid or source.name}")
        bound_records = [
            v
            for v in candidates
            if v.get("source_ref") or v.get("source") or v.get("path")
        ]
        if bound_records:
            record = bound_records[-1]
        if record.get("accepted") is False:
            raise ValueError(f"制作单使用已拒绝的源片：{sid}")
        # A name/ID alone cannot bind a review to media bytes or even its path.
        bound = record.get("source_ref") or record.get("source") or record.get("path")
        if bound and path(bound) != source:
            raise ValueError(f"源片审查与实际文件不一致：{sid}")
        if record.get("accepted") is True and bound:
            lo, hi = map(float, record["usable_range"])
            if (
                not all(math.isfinite(v) for v in (lo, hi))
                or not 0 <= lo < hi
                or begin < lo - 0.002
                or finish > hi + 0.002
            ):
                raise ValueError(f"源区间超出批准范围：{sid}")
        else:
            debt.append(
                {
                    "segment": segment["segment_id"],
                    "review": "source_admission",
                    "status": "needs_evidence",
                    "reason": "需按原回执和视觉记录核对；不由名称猜测批准",
                }
            )
        checked.append(
            {
                "segment_id": segment["segment_id"],
                "source": str(source),
                "source_range": [begin, finish],
            }
        )
    expected_duration = plan.get("audio", {}).get("duration_seconds")
    if expected_duration is not None and (
        not math.isfinite(float(expected_duration))
        or abs(previous - float(expected_duration)) > 0.3
    ):
        raise ValueError("时间轴与登记音轨时长不一致")
    internal_episode_manifest = deliveries_root / series / episode / "manifest.json"
    internal_series_manifest = deliveries_root / series / "manifest.json"
    delivery_path = path(
        delivery_ref
        or (
            str(internal_episode_manifest)
            if internal_episode_manifest.is_file()
            else str(internal_series_manifest)
            if internal_series_manifest.is_file()
            else str(publish_series_root / "manifest.json")
        )
    )
    delivery = read_object(delivery_path)
    if (
        delivery.get("schema")
        not in ("medical_video_review_package/v1", "medical_video_series_delivery/v2")
        or delivery.get("series_id") != series
    ):
        raise ValueError("不支持的交付合同或系列不一致")
    entries = [
        e
        for e in delivery.get("episodes", [])
        if (e.get("id") or e.get("episode_id")) == episode
    ]
    if len(entries) != 1:
        raise ValueError("交付清单缺少本集或集号重复")
    entry = entries[0]
    if entry.get("source") and path(entry["source"]) != master:
        raise ValueError("交付清单来源不是当前选定母版")
    is_split_deliveries_layout = (
        delivery_path.is_relative_to(deliveries_root)
        or delivery.get("delivery_layout") == "latest_only"
    )
    raw_video_ref = entry.get("video")
    if raw_video_ref and Path(raw_video_ref).is_absolute():
        published = path(raw_video_ref)
    elif is_split_deliveries_layout:
        candidate_in_record = (
            delivery_path.parent / (raw_video_ref or f"{episode}/video.mp4")
        ).resolve()
        if candidate_in_record.is_file():
            published = path(candidate_in_record)
        elif not raw_video_ref or Path(raw_video_ref).parent == Path("."):
            published = path(raw_video_ref or "video.mp4", default_user_dir)
        else:
            published = path(raw_video_ref, publish_series_root)
    else:
        published = path(raw_video_ref or f"{episode}/video.mp4", delivery_path.parent)
    filecmp.clear_cache()
    if not filecmp.cmp(master, published, shallow=False):
        raise ValueError("交付视频与当前母版字节不一致")
    # Use the original formatter, so platform content stays single-source.
    import importlib.util

    scripts = str(BUNDLE / "scripts")
    sys.path.insert(0, scripts)
    try:
        spec = importlib.util.spec_from_file_location(
            "medcast_release_format", BUNDLE / "scripts/build_release_packages.py"
        )
        formatter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(formatter)
        for platform, filename in [
            ("xiaohongshu", "小红书文案.txt"),
            ("channels", "微信视频号文案.txt"),
        ]:
            if path(filename, published.parent).read_text(
                encoding="utf-8"
            ) != formatter.platform_text(catalog_entries[0], platform):
                raise ValueError(f"{filename} 与当前文案目录不一致")
    finally:
        sys.path.remove(scripts)
    path("发布交付包.md", published.parent)
    published_srt = published.parent / "字幕.srt"
    if published_srt.is_file():
        if not filecmp.cmp(srt, path("字幕.srt", published.parent), shallow=False):
            raise ValueError("交付字幕与制作单不一致")
    elif is_split_deliveries_layout:
        raise ValueError(f"交付目录缺少字幕文件：{published_srt}")
    else:
        _append_unique_debt(
            debt,
            {
                "review": "delivery_subtitles",
                "status": "missing",
                "reason": "旧版发布目录未包含独立 字幕.srt",
            },
        )
    if entry.get("review"):
        review_path = path(entry["review"], delivery_path.parent)
    elif (deliveries_root / series / episode / "审看记录.json").is_file():
        review_path = deliveries_root / series / episode / "审看记录.json"
    else:
        review_path = published.parent / "审看记录.json"
    review = read_object(path(review_path)) if review_path.is_file() else {}
    for field, expected in [
        ("production_plan", plan_path),
        ("video_source", master),
        ("audio_source", audio),
        ("srt_source", srt),
    ]:
        if review.get(field) and path(review[field]) != expected:
            raise ValueError(f"审看记录 {field} 与当前输入不一致")
    if "segments" in review and review["segments"] != timeline:
        # Review records may add annotations. Compare actual selected ranges only.
        signature = lambda segs: [
            (
                s["segment_id"],
                float(s["start"]),
                float(s["end"]),
                str(path(s["source"], episode_root / "candidates")),
                float(s.get("source_start", 0)),
                float(
                    s.get(
                        "source_end",
                        float(s.get("source_start", 0))
                        + float(s["end"])
                        - float(s["start"]),
                    )
                ),
            )
            for s in segs
        ]
        if signature(review["segments"]) != signature(timeline):
            raise ValueError("审看记录与当前制作单的镜头或区间不一致")
    if not review.get("production_plan") and "segments" not in review:
        debt.append(
            {
                "review": "current_plan_binding",
                "status": "needs_evidence",
                "reason": "需回读当前构建记录；母版字节一致不单独证明制作单被实际使用",
            }
        )
    # Series summaries cannot approve a newly selected episode revision.
    standard_review_keys = (
        "technical_qa",
        "sampled_semantic_review",
        "full_motion_review",
        "full_listening",
        "tone_consistency",
        "medical_review",
    )
    # Retain failed decisions even when a different source has a later pass.
    claims = {}
    for record in (delivery, entry, review):
        nested = record.get("reviews")
        for source in (nested if isinstance(nested, dict) else {}, record):
            for key, value in source.items():
                if source is record and key not in standard_review_keys and not key.endswith("_review"):
                    continue
                if key == "source_review" or value == "see_individual_review_records":
                    continue
                if _is_failed_review_state(value):
                    _append_unique_debt(debt, {"review": key, "status": value})
                claims[key] = value
    for key in standard_review_keys:
        claims.setdefault(key, "pending")

    for container in (delivery, entry, review):
        for inherited in container.get("quality_debt", []) or []:
            if isinstance(inherited, dict):
                _append_unique_debt(debt, dict(inherited))
    for key, val in claims.items():
        if not _is_satisfied_review_state(val):
            _append_unique_debt(debt, {"review": key, "status": val})
    _report_failed_reviews(debt)

    return {
        "schema": "med_autocast_native_preflight/v1",
        "status": "passed",
        "read_only": True,
        "series_id": series,
        "episode_id": episode,
        "plan": str(plan_path),
        "master": str(master),
        "delivery": str(delivery_path),
        "checked_shots": len(checked),
        "sources": checked,
        "video_bytes_equal": True,
        "platform_copy_equal": True,
        "review_claims": claims,
        "series_review_summary": {
            key: delivery[key] for key in claims if key in delivery
        },
        "quality_debt": debt,
        "domain_quality_approved": False,
        "publication_authorized": False,
        "note": "原合同和交付字节一致；保留原复核声明，未重新审定证据、动态、听感或医学质量",
    }
