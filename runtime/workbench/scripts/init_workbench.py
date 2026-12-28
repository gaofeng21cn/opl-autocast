#!/usr/bin/env python3
"""Initialize or non-destructively upgrade a Med Auto Cast workspace."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil

from workspace_layout import ensure

SOURCE = Path(__file__).resolve().parents[1]


def _ensure_first_draft_record(target: Path) -> dict:
    """Provide an editable guide, never a second production-state owner."""
    record = target / 'work/first-draft-review.md'
    created = not record.exists()
    if created:
        record.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SOURCE / 'templates/series/08_first_draft_review.md', record)
    return {'path': str(record), 'created': created,
            'purpose': '初稿复核工作记录；引用真实系列产物，不代表审核通过'}


def _ensure_asset_library_config(target: Path) -> dict:
    """Add the optional external asset-repo pointer without rewriting existing YAML."""
    config = target / 'workbench.yaml'
    if not config.is_file():
        return {'path': str(config), 'created': False, 'status': 'missing_workbench'}
    text = config.read_text(encoding='utf-8')
    if any(line.strip() == 'asset_library:' for line in text.splitlines()):
        return {'path': str(config), 'created': False, 'status': 'present'}
    block = '''\nasset_library:\n  mode: catalog_with_on_demand_media\n  auto_install: true\n  auto_fetch: true\n  offline: false\n  cache_limit_bytes: 2147483648\n  default_style: papercut_theatre\n  allowed_styles:\n    - papercut_theatre\n    - shared_audio\n  allow_legacy_collage: false\n  repository: https://github.com/gaofeng21cn/med-autocast-assets.git\n  root: ../med-autocast-assets\n  catalog: ../med-autocast-assets/catalog/assets.jsonl\n  query_tool: ../med-autocast-assets/tools/query_assets.py\n  sync_tool: ../med-autocast-assets/tools/sync_from_workbench.py\n  verify_tool: ../med-autocast-assets/tools/verify_catalog.py\n  note: 默认锁定最新立体剪纸剧场风格；索引离线查询，取用时按精确版本自动抓取运行时媒体\n'''
    config.write_text(text.rstrip() + block, encoding='utf-8')
    return {'path': str(config), 'created': True, 'status': 'added_optional_pointer'}


def _ensure_quality_guides(target: Path) -> dict:
    """Supply missing guides without replacing a workspace's existing copies."""
    paths = (
        'docs/48_人物同场真实尺度与图解层契约.md',
        'docs/49_示意图分类与跨层排景逻辑.md',
        'docs/50_纸剧场重拍经验与初稿进化.md',
        'docs/50_媒体文件生命周期与存储治理规范.md',
        'docs/51_初稿动态表现与跨镜状态规范.md',
        'templates/series/09_episode_experience_note.md',
    )
    created = []
    for relative in paths:
        dest = target / relative
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / relative, dest)
            created.append(relative)
    return {'created': created}


def _ensure_scale_contract_authority(target: Path) -> dict:
    """Make the same-scene human-scale contract a default workbench authority."""
    config = target / 'workbench.yaml'
    if not config.is_file():
        return {'path': str(config), 'created': False, 'status': 'missing_workbench'}
    text = config.read_text(encoding='utf-8')
    marker = 'same_scene_human_scale_contract:'
    classification = 'visual_scale_classification:'
    if marker in text and classification in text:
        return {'path': str(config), 'created': False, 'status': 'present'}
    line = '  same_scene_human_scale_contract: docs/48_人物同场真实尺度与图解层契约.md\n'
    classification_line = '  visual_scale_classification: docs/49_示意图分类与跨层排景逻辑.md\n'
    if marker in text:
        lines = text.splitlines(keepends=True)
        for index, current in enumerate(lines):
            if current.startswith('  same_scene_human_scale_contract:'):
                lines.insert(index + 1, classification_line)
                config.write_text(''.join(lines), encoding='utf-8')
                return {'path': str(config), 'created': True, 'status': 'added_authority'}
    anchor = '  character_and_scale_contract:'
    lines = text.splitlines(keepends=True)
    for index, current in enumerate(lines):
        if current.startswith(anchor):
            lines.insert(index + 1, line)
            lines.insert(index + 2, classification_line)
            config.write_text(''.join(lines), encoding='utf-8')
            return {'path': str(config), 'created': True, 'status': 'added_authority'}
    return {'path': str(config), 'created': False, 'status': 'authority_block_missing'}


def _check_location(target: Path) -> Path:
    target = target.resolve()
    # A copied workbench owns its top-level scripts and may upgrade itself;
    # the packaged runtime/workbench tree has no workbench.yaml and remains
    # protected from accidental initialization.
    if target == SOURCE and (target / 'workbench.yaml').is_file():
        return target
    if target == SOURCE or SOURCE.is_relative_to(target) or target.is_relative_to(SOURCE):
        raise ValueError('制作工作区应位于随包 runtime/workbench 之外，避免混入插件文件')
    return target


def initialize(target: Path) -> dict:
    """Create a new isolated workspace and its explicit directory contract."""
    target = _check_location(target)
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError('只初始化空目录；已有工作区请使用 --upgrade 或 setup_workbench.sh，不覆盖专用代码和档案')
    target.mkdir(parents=True, exist_ok=True)
    for name in ('scripts', 'backends', 'templates', 'docs'):
        shutil.copytree(SOURCE / name, target / name,
                        ignore=shutil.ignore_patterns('__pycache__', '.venv', 'node_modules', '*.pyc'))
    for name in ('requirements.txt', 'requirements-alignment.txt', 'package.json', 'package-lock.json'):
        if (SOURCE / name).is_file():
            shutil.copyfile(SOURCE / name, target / name)
    author = target / 'profiles/authors/example_author.yaml'
    author.parent.mkdir(parents=True)
    # An anonymous, no-presenter profile is a technical starting point, never an approved doctor identity.
    author.write_text('''schema: medical_video_author_profile/v1
profile_id: example_author
display_name: 医学科普作者（待设定）
language: zh-CN
baseline:
  version: null
  asset_authorization_refs: []
  review:
    identity: pending
    visual: pending
    voice: pending
    style: pending
    evidence_refs: []
persona:
  tone: [clear, calm, trustworthy]
voice:
  # 入库第 1 代真人干声（opl_autocast_ctl.py voice ingest）后切换为 mode: reference 与 preferred_backend_definition: breeze_tts_2（voice_engine: "3.0.0"）
  mode: edge
  voice_engine: "3.0.0"
  preferred_backend_definition: edge_tts
  reference_audio: null
  delivery_style: structured_explanation
  direction: Professional medical education narration, warm and composed, measured steady pace, precise articulation, clear sentence boundaries, deliberate pauses, subtle emphasis on key facts and logical distinctions, restrained pitch variation.
visual_identity:
  enabled: false
  character_reference: null
brand:
  enabled: false
  avatar_source: null
visual_format:
  requirement: papercut_theatre_skeletal_puppet_animation
  style: papercut_theatre_skeletal_puppet
  style_id: papercut_theatre
  renderer: canvas2d
  style_profile_ref: runtime/engines/papercut_theatre/engine.manifest.json
  animation_mode: papercut_theatre_skeletal_puppet_animation
  precise_medical_visuals: reviewed_insert_only
  default_shot_seconds: [5, 10]
  simple_single_action_max_seconds: 14
  width: 1280
  height: 720
  fps: 24
audio_mix:
  background_music: null
  lyric_free: true
''', encoding='utf-8')
    backend = target / 'profiles/backends/example_deployment.yaml'
    backend.parent.mkdir(parents=True)
    shutil.copyfile(SOURCE / 'templates/profiles/backend_profile.example.yaml', backend)
    shutil.copyfile(SOURCE / 'templates/workbench.example.yaml', target / 'workbench.yaml')
    layout = ensure(target)
    first_draft = _ensure_first_draft_record(target)
    asset_library = _ensure_asset_library_config(target)
    quality_guides = _ensure_quality_guides(target)
    scale_contract = _ensure_scale_contract_authority(target)
    (target / 'README.md').write_text('''# 医学动画工作台

先运行 `bash scripts/setup_workbench.sh --check`。告诉 Med Auto Cast 主题、受众和时长即可开始；首步先建立作者/医生形象、品牌识别和声音基线，再进入纸剧场分镜与素材准备。默认立体剪纸剧场；有授权第 1 代棚级参考干声时启用统一多引擎语音架构（voice_engine = 3.0.0：breeze_tts_2 普通话/英语 + voxcpm_2 双槽暖引子粤语 + polyglot_seedvc 30+ 外语与声明式人造语代理），Edge TTS 只在没有专用声线或用户明确跳过时保底。

- content：医学事实、患者问题地图、系列和单集故事包。
- profiles：作者/医生、品牌、声线和部署档案。
- assets：工作台本地缓存、兼容入口和已登记的稳定可分层素材；跨工作区统一资产库由 `workbench.yaml.asset_library` 指向。
- productions：按系列/单集保存分镜、素材、JS、候选、QA 和 final。
- publish：面向用户的唯一最新版；直接取视频、封面和平台文案，不放版本子目录。
- deliveries：内部 Stage 交接与机器清单；archive/deliveries：交付旧版（默认每集保留最新 1 份回滚备份，WAV 自动无损 FLAC 归档）；work/output/tmp：运行态、批量输出和可重建临时文件。
- .cache/node-deps：工作区共享 Node 构建依赖池（严禁在单集目录单独 `npm ci`）。单集收尾用 `paper_project prune/seal --apply`，批次结束用 `project_lifecycle optimize --apply` 与 `plan_workspace_retention check` 维持存储最优（详见 `docs/50_媒体文件生命周期与存储治理规范.md`）。

用户交付从 `publish/观看与发布.html` 进入；主题与分集采用展示名称，英文 ID 留在内部登记。`publish_catalog` 维护观看页与文案合集，迁移已有目录须显式执行并保留归档。

新单集顺序是“患者问题地图 -> 系列故事圣经/episode_stories.yaml -> 资产库查询 -> episode_blueprint/beat grid -> 真实人物同场尺度合同与试装 -> 粗动态分镜 -> 透明分层素材准入 -> JS 实现 -> 连续预览 -> QA -> 编码”。真实人物进入同场前必须在 `asset_manifest.json.scale_contract` 登记共同 `pixels_per_cm`、载荷 SHA、姿态身体段和原尺寸/移动端试装；结构图解、放大细节、数据图和符号隐喻按解释职责独立定比例，纸张或屏幕容器仍按物理关系排景。`enforcement=required` 且合同未齐时，不进入粗动态或 build。角色、语气和医学审核从 pending 开始；不使用技术 smoke 代替质量样片。外部资产库由 `workbench.yaml.asset_library` 指向；库不可用时继续本地缓存或新创候选，不把同步失败当成启动门。

初稿复核入口是 `work/first-draft-review.md` 和 `docs/28_初版质量与高效返修流程.md`。先做代表镜头与完整代表集，检查真实 alpha、认知比例、去文字事件、动作弧、承接物、阅读停留和首句/术语整段声音；源码更新后重新 build/preview，再 render 并回读实际媒体。纸剧场按 `docs/42_paper-collage-mv制作方法适配.md` 先做道具状态图和完整小戏，动作快慢服务内容。resolve_motion_audit 只读汇集声明，不补反应/落定、方向或跨镜证据。预览与正式渲染自动附带 `motion_audit` 和 `medical_animation_runtime_receipt/v1`；整季或大批量复核先运行 `scripts/environment_check.py --workspace <目录>`，长任务按 `scripts/paper_project.py` 的文件回执续跑，再逐集消费声音链与视觉证据。队列、动作审计和运行回执只定位质量债，不批准成片、不阻断其他可消费工作。欠项保留候选和可用成果，不作为表单启动门。
''', encoding='utf-8')
    (target / '.gitignore').write_text(
        '.venv/\n.cache/\nnode_modules/\n__pycache__/\n*.pyc\n.env\n.DS_Store\n'
        '# 可重建批量输出和临时文件；work/ 可能包含恢复回执，保留其可追踪性\n'
        'output/\ntmp/\n',
        encoding='utf-8',
    )
    from publish_catalog import refresh
    navigation = refresh(target)
    return {'status': 'initialized', 'workspace': str(target), 'author_baseline': 'pending',
            'navigation': navigation,
            'layout': layout,
            'first_draft_review': first_draft,
            'asset_library': asset_library,
            'quality_guides': quality_guides,
            'scale_contract': scale_contract,
            'next': '运行 scripts/setup_workbench.sh；首次创作先确定作者形象与声音基线，再查询资产库'}


def upgrade(target: Path) -> dict:
    """Add missing layout roots and markers without changing existing files."""
    target = _check_location(target)
    if not target.is_dir() or not (target / 'workbench.yaml').is_file():
        raise ValueError('升级需要包含 workbench.yaml 的已有工作区；不自动猜测目录身份')
    layout = ensure(target)
    first_draft = _ensure_first_draft_record(target)
    asset_library = _ensure_asset_library_config(target)
    quality_guides = _ensure_quality_guides(target)
    scale_contract = _ensure_scale_contract_authority(target)
    return {
        'status': 'upgraded' if layout['created'] or first_draft['created'] or asset_library['created'] or quality_guides['created'] or scale_contract['created'] else 'already_present',
        'workspace': str(target),
        'layout': layout,
        'first_draft_review': first_draft,
        'asset_library': asset_library,
        'quality_guides': quality_guides,
        'scale_contract': scale_contract,
        'next': '运行 scripts/environment_check.py --workspace <目录> --pretty；缺项是可修复诊断，不代表内容或发布通过',
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--upgrade', action='store_true', help='为已有工作区补齐缺失目录、指南和入口标记，不覆盖现有文件')
    args = parser.parse_args()
    try:
        result = upgrade(args.workspace) if args.upgrade else initialize(args.workspace)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
