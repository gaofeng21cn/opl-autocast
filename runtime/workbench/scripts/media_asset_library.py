#!/usr/bin/env python3
"""Unified DomainPack-parameterized companion discovery, non-blocking installation, and exact-revision staging.

Supports both:
1. JSONL exact-revision companion repositories (`catalog/assets.jsonl` + `records/` + `collections/`, e.g. `mac-media-assets` / `med-autocast-assets`)
2. JSON flat companion packs (`catalog.json` + `tools/query_assets.py`, e.g. `opl-autocast-assets`)

Domain specialization (companion package ID, repository source, private author role aliases, and specialty taxonomy)
is loaded dynamically from `DomainPack` (`domain_pack.py`), keeping `opl-autocast` as the single core engine.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _opl_file_hash import sha256_file  # noqa: E402
import domain_pack as _dp  # noqa: E402


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = content.encode("utf-8")
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)

VISUAL_STYLES = {'papercut_theatre', 'paper_collage'}
AUDIO_KINDS = {'audio', 'music_score'}
AUDIO_CATEGORIES = {'sfx', 'bgm'}
NOTE = '资产库提供可选起点；按当前故事适配、替换或新创，未完成当前镜头审查。'
ANIMATION_REFERENCE_NOTE = '动作库只提供可复用下限；当前镜头、风格、节奏和新效果仍由引擎自主设计。'


def _active_asset_cfg(workspace: Path | None = None, domain_pack: Any = None) -> dict[str, Any]:
    pack = _dp.load_domain_pack(domain_pack, workspace=workspace)
    alib = dict(pack.get('asset_library') or {})
    pkg_id = str(alib.get('package_id') or 'opl-autocast-assets')
    repo_ref = str(alib.get('repository') or _v4_cfg_get('asset_repository', None) or '')
    return {
        'pack': pack,
        'package_id': pkg_id,
        'repository': repo_ref,
        'env_var': str(alib.get('env_var') or 'OPL_AUTOCAST_ASSETS_ROOT'),
        'taxonomy': _dp.load_domain_taxonomy(pack),
    }


def _supports_flag(script_text: str, flag: str) -> bool:
    bare = flag.lstrip('-')
    return any(token in script_text for token in (f"'{bare}'", f'"{bare}"', f"'{flag}'", f'"{flag}"'))


def _effective_query_style(style: str | None, *, kind: str | None = None, category: str | None = None) -> str | None:
    if style in VISUAL_STYLES and (kind in AUDIO_KINDS or category in AUDIO_CATEGORIES):
        return 'shared_audio'
    return style


def _resolve_opl_bin() -> str | None:
    env_bin = _v4_cfg_get('bin', '').strip()
    if env_bin:
        return env_bin
    fw_root = _v4_cfg_get('framework_root', '').strip()
    if fw_root:
        candidate = Path(fw_root) / 'bin' / 'opl'
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which('opl')


def locate_installed_companion(package_id: str = 'opl-autocast-assets') -> list[Path]:
    """Resolve an installed companion through Framework v2 Package inspection."""
    opl = _resolve_opl_bin()
    if not opl:
        return []
    try:
        completed = _v4_run_cmd(
            [opl, 'pack', 'inspect', package_id, '--json'],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, TimeoutError):
        return []
    if completed.returncode != 0:
        return []
    try:
        payload = json.loads(completed.stdout)
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    installed = payload.get('installed')
    if isinstance(installed, dict):
        package_root = installed.get('install_path') or installed.get('dir')
    else:
        package_root = payload.get('install_path') or payload.get('dir')
    if not isinstance(package_root, str) or not package_root.strip():
        return []
    candidate = Path(package_root).expanduser()
    return [candidate] if candidate.is_dir() else []


def config(workspace: Path) -> dict[str, Any]:
    path = workspace / 'workbench.yaml'
    if not path.is_file():
        return {}
    value = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    if not isinstance(value, dict):
        raise ValueError('工作台配置应为对象，资产发现保持未完成')
    return value


def absolute(root: Path, ref: str | Path) -> Path:
    return (root / Path(ref).expanduser()).resolve()


def _is_jsonl_repo(root: Path | None) -> bool:
    return bool(root and (root / 'catalog/assets.jsonl').is_file() and (root / 'tools/query_assets.py').is_file())


def _is_flat_json_repo(root: Path | None) -> bool:
    return bool(root and (root / 'catalog.json').is_file() and (root / 'tools/query_assets.py').is_file())


def valid(root: Path | None) -> bool:
    return _is_jsonl_repo(root) or _is_flat_json_repo(root)


def locate(workspace: Path, explicit: Path | None = None, *, domain_pack: Any = None) -> tuple[Path | None, str]:
    wb_cfg = config(workspace)
    spec = wb_cfg.get('asset_library') or {}
    acfg = _active_asset_cfg(workspace, domain_pack)
    default_pkg = acfg['package_id']
    if str(wb_cfg.get('schema') or '').startswith('medical_video_workbench'):
        default_pkg = 'mac-media-assets'

    if explicit:
        exp = absolute(workspace, explicit)
        if not exp.exists() and exp.name == 'mac-media-assets' and valid(exp.parent / 'med-autocast-assets'):
            return (exp.parent / 'med-autocast-assets').resolve(), 'explicit'
        return exp, 'explicit'
    if spec.get('enabled') is False:
        return None, 'disabled'

    preferred: Path | None = None
    if spec.get('root') or spec.get('repo'):
        raw_root = str(spec.get('root') or spec['repo'])
        if raw_root in {'../med-autocast-assets', '../mac-media-assets'}:
            default_pkg = 'mac-media-assets'
        preferred = absolute(workspace, raw_root)
        if valid(preferred) or preferred.exists():
            return preferred, 'workspace_config'
        if preferred.name == 'mac-media-assets' and valid(preferred.parent / 'med-autocast-assets'):
            return (preferred.parent / 'med-autocast-assets').resolve(), 'workspace_config'
        if raw_root not in {'../med-autocast-assets', '../mac-media-assets', '../opl-autocast-assets'}:
            return preferred, 'workspace_config'

    codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    sources = Path(_v4_cfg_get('companion_sources_root', None) or codex / 'opl-companion-sources')
    candidates: list[Path] = []

    if default_pkg in ('mac-media-assets', 'med-autocast-assets'):
        if os.environ.get('MAC_MEDIA_ASSETS_ROOT'):
            candidates.append(Path(os.environ['MAC_MEDIA_ASSETS_ROOT']).expanduser())
        candidates.extend(locate_installed_companion('mac-media-assets'))
        candidates.append(workspace.parent / 'med-autocast-assets')
        candidates.append(workspace.parent / 'mac-media-assets')
        candidates.append(sources / 'mac-media-assets')
        skill = codex / 'skills/mac-media-assets'
        if skill.is_dir():
            candidates.append(skill.resolve().parents[1])
    else:
        if _v4_cfg_get('autocast_assets_root', None):
            candidates.append(Path((_v4_cfg_get('autocast_assets_root', '') or '')).expanduser())
        candidates.extend(locate_installed_companion(default_pkg))
        candidates.append(workspace.parent / 'opl-autocast-assets')
        candidates.append(Path(__file__).resolve().parents[4] / 'opl-autocast-assets')
        candidates.append(sources / default_pkg)

    for cand in candidates:
        resolved = cand.resolve()
        if valid(resolved):
            return resolved, 'installed_companion'

    fallback = preferred or (
        sources / 'mac-media-assets'
        if default_pkg in ('mac-media-assets', 'med-autocast-assets')
        else (workspace.parent / 'opl-autocast-assets').resolve()
    )
    return fallback, 'install_target'


def report(workspace: Path, explicit: Path | None = None, *, domain_pack: Any = None) -> dict[str, Any]:
    acfg = _active_asset_cfg(workspace, domain_pack)
    root, source = locate(workspace, explicit, domain_pack=domain_pack)
    core_root = root
    is_med_mode = (
        acfg['package_id'] in ('mac-media-assets', 'med-autocast-assets')
        or _is_jsonl_repo(root)
        or (root is not None and root.name in ('mac-media-assets', 'med-autocast-assets'))
    )

    if root and _is_jsonl_repo(root):
        spec = config(workspace).get('asset_library') or {}
        cache = Path(
            spec.get('cache_root') or os.environ.get('MAC_MEDIA_CACHE') or Path.home() / '.cache/mac-media-assets'
        ).expanduser().resolve()
        pointer = cache / 'offline/current.json'
        if pointer.is_file():
            selected = json.loads(pointer.read_text(encoding='utf-8'))
            full = (cache / 'offline' / selected['directory']).resolve()
            if not full.is_relative_to(cache / 'offline/versions'):
                raise ValueError('离线安装目录越界')
            marker = full / 'offline-installation.json'
            if marker.is_file() and _is_jsonl_repo(full):
                receipt = json.loads(marker.read_text(encoding='utf-8'))
                descriptor = root / 'opl-package.json'
                v2_lock = root / 'opl-release.lock.json'
                core_digest = (
                    json.loads(v2_lock.read_text(encoding='utf-8')).get('digest') if v2_lock.is_file() else None
                ) or (
                    json.loads(descriptor.read_text(encoding='utf-8')).get('content_lock', {}).get('digest')
                    if descriptor.is_file()
                    else None
                )
                if (
                    receipt.get('source_catalog_sha256') == sha256_file(root / 'catalog/assets.jsonl')
                    and receipt.get('core_content_digest') == core_digest
                ):
                    root, source = full, 'complete_offline_installation'

    result: dict[str, Any] = {
        'schema': 'mac_media_assets_status/v1' if is_med_mode else 'opl_autocast_assets_status/v1',
        'package_id': 'mac-media-assets' if is_med_mode else acfg['package_id'],
        'read_only': True,
        'status': 'unavailable',
        'repo': str(root) if root else None,
        'discovery': source,
        'core_repo': str(core_root) if core_root else None,
        'repository': acfg['repository'],
        'blocks_production': False,
        'note': NOTE,
    }
    if root is None:
        result['status'] = 'disabled'
    elif _is_jsonl_repo(root):
        try:
            rows = [json.loads(line) for line in (root / 'catalog/assets.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
            result.update(
                status='available',
                asset_count=len({row.get('source_id', row['id']) for row in rows}),
                registered_versions=len(rows),
                payload_files=sum(len(row.get('payload', [])) for row in rows),
                skill=str(root / 'skills/mac-media-assets/SKILL.md'),
            )
            storage = root / 'catalog/media-storage.json'
            result['storage_profile'] = json.loads(storage.read_text(encoding='utf-8')).get('profile', 'full') if storage.is_file() else 'full'
        except (OSError, ValueError, TypeError) as error:
            result.update(status='diagnostic', diagnostic=type(error).__name__)
    elif _is_flat_json_repo(root):
        cat = json.loads((root / 'catalog.json').read_text(encoding='utf-8'))
        result.update(
            status='available',
            version=cat.get('version'),
            asset_count=len(cat.get('assets') or []),
            audio_count=len(cat.get('audio') or []),
            skill=str(root / 'skills/opl-autocast-assets/SKILL.md'),
        )
    return result


def ensure(
    workspace: Path,
    explicit: Path | None = None,
    repository: str | None = None,
    offline: bool = False,
    *,
    domain_pack: Any = None,
) -> dict[str, Any]:
    result = report(workspace, explicit, domain_pack=domain_pack)
    result['read_only'] = False
    default_repo = str(result.get('repository') or '')
    target_repo = repository if repository is not None else default_repo
    pkg_id = str(result.get('package_id') or 'opl-autocast-assets')

    if (config(workspace).get('asset_library') or {}).get('auto_install') is False:
        return {**result, 'installation': 'auto_install_disabled'}
    if result['status'] in {'available', 'disabled'}:
        result['installation'] = 'reused_existing' if result['status'] == 'available' else 'disabled'
        return result
    root = Path(result['repo'])
    if root.exists():
        return {**result, 'installation': 'preserved_existing', 'diagnostic': '配置目录已有内容，未覆盖；请检查资产库路径'}
    if offline or _v4_cfg_get('companion_disable_remote_install', None) == '1':
        return {**result, 'installation': 'not_downloaded', 'diagnostic': '离线模式；继续本地素材或新创'}

    opl = _resolve_opl_bin()
    if repository is None and opl:
        try:
            completed = _v4_run_cmd([opl, 'pack', 'ensure', pkg_id, '--json'], capture_output=True, timeout=600)
        except (OSError, TimeoutError):
            return {
                **result,
                'installation': 'framework_install_unresolved',
                'diagnostic': 'Framework 安装未确认完成；下次先检查已安装库，不重复克隆或覆盖',
            }
        if completed.returncode:
            return {
                **result,
                'installation': 'framework_install_failed',
                'diagnostic': 'Framework 素材库安装失败；保留现有配置，继续其他制作工作',
            }
        installed = report(workspace, explicit, domain_pack=domain_pack)
        return {
            **installed,
            'read_only': False,
            'installation': 'installed_via_framework' if installed['status'] == 'available' else 'framework_install_not_discovered',
            **(
                {}
                if installed['status'] == 'available'
                else {'diagnostic': 'Framework 命令完成，但尚未发现可用素材库；未声明配置成功'}
            ),
        }

    if not target_repo or not shutil.which('git'):
        return {**result, 'installation': 'not_downloaded', 'diagnostic': '缺少仓库源或 Git；继续本地素材或新创'}
    root.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix='.opl-media-assets-', dir=root.parent) as temporary:
            staged = Path(temporary) / 'repo'
            completed = _v4_run_cmd(
                ['git', 'clone', '--filter=blob:none', '--no-checkout', '--depth', '1', '--single-branch', '--branch', 'main', '--', target_repo, str(staged)],
                capture_output=True,
                timeout=240,
                env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
            )
            if not completed.returncode:
                completed = _v4_run_cmd(
                    ['git', '-C', str(staged), 'sparse-checkout', 'set', '--no-cone', '--stdin'],
                    input='/*\n!/payloads/\n!/records/**/files/\n',
                    text=True,
                    capture_output=True,
                    timeout=120,
                )
            if not completed.returncode:
                completed = _v4_run_cmd(['git', '-C', str(staged), 'checkout', 'main'], capture_output=True, timeout=120)
            if completed.returncode or not valid(staged):
                return {**result, 'installation': 'not_downloaded', 'diagnostic': '获取失败，请检查网络和仓库访问权限'}
            if (staged / 'tools/verify_catalog.py').is_file():
                verify_command = [sys.executable, '-B', str(staged / 'tools/verify_catalog.py')]
                if (staged / 'catalog/media-storage.json').is_file():
                    verify_command.append('--metadata-only')
                    bundled = json.loads((staged / 'catalog/media-storage.json').read_text(encoding='utf-8')).get('bundled_source_ids', [])
                    if bundled:
                        _v4_run_cmd(
                            ['git', '-C', str(staged), 'sparse-checkout', 'add', *['/payloads/paper-theatre/' + ident + '/' for ident in bundled]],
                            capture_output=True,
                            timeout=120,
                            check=True,
                        )
                verification = _v4_run_cmd(verify_command, capture_output=True, timeout=120)
                if verification.returncode:
                    return {**result, 'installation': 'not_installed', 'diagnostic': '资产库文件校验失败，保留原工作区并继续新创'}
            staged.rename(root)
        return {**report(workspace, root, domain_pack=domain_pack), 'read_only': False, 'installation': 'installed_and_verified'}
    except (OSError, TimeoutError, Exception):
        return {**result, 'installation': 'not_downloaded', 'diagnostic': '获取或校验超时/失败；继续本地素材或新创'}


def confined(root: Path, ref: str | Path) -> Path:
    path = (root / ref).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError('素材路径越界')
    return path


def author_id(workspace: Path, series: str | None = None) -> str | None:
    from workbench_config import load_author_profile
    try:
        _, profile = load_author_profile(root=workspace, series_id=series)
        return profile.get('profile_id')
    except (OSError, ValueError, KeyError):
        return None


def clinician_author_policy(workspace: Path, series: str | None = None):
    from workbench_config import load_author_profile
    try:
        _, profile = load_author_profile(root=workspace, series_id=series)
    except (OSError, ValueError, KeyError):
        return None
    identity = profile.get('visual_identity') or {}
    library = identity.get('character_library') or {}
    return (profile, identity, library) if identity.get('enabled') and library.get('default_for_clinician') else None


def clinician_role(record: dict[str, Any]) -> str | None:
    discovery = record.get('discovery') or {}
    role = discovery.get('character_role')
    if role:
        return role if role in {'clinician', 'clinician_man', 'clinician_woman'} else None
    values = [record.get('id'), record.get('title'), record.get('source_id'), *(record.get('tags') or []), *((discovery.get('aliases') or []))]
    text = ' '.join(str(value) for value in values if value).casefold()
    if any(value in text for value in ('clinician_woman', 'female doctor', '女医生', '女性医生')):
        return 'clinician_woman'
    if any(value in text for value in ('clinician_man', 'male doctor', '男医生', '男性医生')):
        return 'clinician_man'
    if any(value in text for value in ('clinician', 'physician', 'doctor', '医师', '医生')):
        return 'clinician'
    return None


def clinician_pose_from_request(*values: Any) -> str | None:
    text = ' '.join(str(value) for value in values if value).casefold()
    for terms, pose in [
        (('handoff_action', '连续递接报告', '递接全过程'), 'handoff_action'),
        (('sit_cycle', '坐站过渡', '坐下起身'), 'sit_cycle'),
        (('walk_cycle', '连续步态', '走上前'), 'walk_cycle'),
        (('handoff_report', '递接报告', '递交报告'), 'handoff_report'),
        (('pointing', 'point', '指向', '指认'), 'pointing'),
        (('seated', 'sit', '坐姿', '问诊'), 'seated_consult'),
        (('walk', '步行', '行走'), 'walk'),
        (('reach', '接取', '伸手', '递接'), 'reach'),
        (('stand', '站姿', '站立'), 'stand_explain'),
    ]:
        if any(term in text for term in terms):
            return pose
    return None


def clinician_request(*values: Any) -> bool:
    text = ' '.join(str(value) for value in values if value).casefold()
    return any(
        term in text
        for term in ('clinician', 'physician', 'doctor', '医生', '医师', 'clinician_man', 'clinician_woman', '男医生', '女医生', '男性医生', '女性医生')
    )


def _row_styles(row: dict[str, Any]) -> set[str]:
    styles = (row.get('discovery') or {}).get('style')
    if isinstance(styles, str) and styles.strip():
        values = [styles.strip()]
    elif isinstance(styles, list) and styles:
        values = [str(item).strip() for item in styles if str(item).strip()]
    else:
        values = ['shared_audio'] if row.get('kind') in AUDIO_KINDS else ['paper_collage']
    return set(values)


def _effective_style_spec(root: Path | None, spec: dict[str, Any]) -> dict[str, Any]:
    if (
        root
        and (Path(root) / 'collections/papercut-coverage.json').is_file()
        and spec.get('default_style') is None
        and spec.get('allowed_styles') is None
        and spec.get('allow_legacy_collage') is None
    ):
        return {
            **spec,
            'default_style': 'papercut_theatre',
            'allowed_styles': ['papercut_theatre', 'shared_audio'],
            'allow_legacy_collage': False,
        }
    return spec


def _matches_style(row: dict[str, Any], style: str | None) -> bool:
    return not style or style in _row_styles(row)


def _style_allowed(row: dict[str, Any], spec: dict[str, Any], include_legacy: bool) -> bool:
    allowed = spec.get('allowed_styles')
    default = spec.get('default_style')
    if allowed is None and default:
        allowed = [default, 'shared_audio'] if default in VISUAL_STYLES else [default]
    styles = _row_styles(row)
    legacy = styles == {'paper_collage'}
    if legacy and include_legacy:
        return True
    return (allowed is None or bool(styles.intersection(allowed))) and (not legacy or spec.get('allow_legacy_collage') is not False)


def author_character_query(workspace: Path, profile: dict, identity: dict, library: dict, *, pose=None, identifier=None, style=None):
    if identifier and not identifier.startswith(f"author:{profile['profile_id']}/"):
        raise ValueError('作者人物素材与当前系列作者不一致')
    root = confined(workspace, library['root'])
    index = json.loads(confined(root, library.get('poses', 'poses.json')).read_text(encoding='utf-8'))
    pose_aliases = {
        '站立': 'stand_explain', '站立讲解': 'stand_explain', 'stand': 'stand_explain',
        '连续步态': 'walk_cycle', '走上前': 'walk_cycle',
        '坐下起身': 'sit_cycle', '坐站过渡': 'sit_cycle',
        '连续递接报告': 'handoff_action', '递接全过程': 'handoff_action',
        '坐姿': 'seated_consult', '问诊': 'seated_consult', '坐姿问诊': 'seated_consult', 'seated': 'seated_consult',
        '步行': 'walk', '行走': 'walk', '伸手': 'reach', '接取': 'reach', '递接': 'reach', '伸手或接取': 'reach',
        '指向': 'pointing', '指认': 'pointing',
        '递接报告': 'handoff_report', '递交报告': 'handoff_report', '给患者资料': 'handoff_report',
        'papercut_desk': 'papercut_desk', '剪纸半身': 'papercut_desk', '剪纸桌前': 'papercut_desk',
        'papercut_fullbody': 'papercut_fullbody', '剪纸全身': 'papercut_fullbody',
    }
    selected_pose = pose_aliases.get(pose, pose)
    assets = []
    for pose_id, item in (index.get('poses') or {}).items():
        if selected_pose and selected_pose != pose_id:
            continue
        record_path = confined(root, item['record'])
        record = json.loads(record_path.read_text(encoding='utf-8'))
        if record.get('id') != item['id'] or record.get('revision') != item['revision']:
            raise ValueError('作者姿态索引与原记录不一致')
        if record.get('reuse_scope') != {'kind': 'author', 'id': profile.get('profile_id')}:
            raise ValueError('作者人物范围不匹配')
        if identifier and identifier != f"author:{profile['profile_id']}/{record['id']}@{record['revision']}":
            continue
        if style and not _matches_style({'discovery': record.get('discovery') or {}}, style):
            continue
        assets.append({
            'id': f"author:{profile['profile_id']}/{record['id']}@{record['revision']}",
            'source_id': record['id'], 'revision': record['revision'], 'pose': pose_id,
            'title': record.get('title'), 'kind': record.get('kind'), 'reuse_scope': record['reuse_scope'],
            'discovery': record.get('discovery') or {},
            'registration': record.get('registration'), 'content_bounds': record.get('content_bounds'),
            'human_scale': record.get('human_scale'),
            'resolved_payloads': [
                {'role': part.get('role'), 'path': str(confined(record_path.parent, part['path'])), 'exists': confined(record_path.parent, part['path']).is_file()}
                for part in record.get('files', [])
            ],
            'review_boundary': record.get('review'),
        })
    return {
        'schema': 'med_autocast_asset_query/v1', 'library': 'author_private',
        'status': 'available' if assets else 'needs_author_pose', 'read_only': True,
        'author_id': profile.get('profile_id'), 'identity_reference': str(confined(workspace, identity['character_reference'])),
        'count': len(assets), 'assets': assets, 'blocks_production': False,
        'quality_debt': [] if assets else ['作者姿态尚缺；沿当前作者母版补齐，不回退通用主讲。'],
        'note': '本机作者档案启用 default_for_clinician 时，角色默认使用当前作者形象。',
    }


def effective_asset_row(root: Path, row: dict[str, Any]) -> dict[str, Any]:
    path = root / 'collections/curation.json'
    curation = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'assets': {}}
    if not isinstance(curation, dict) or not isinstance(curation.get('assets'), dict):
        raise ValueError('策展登记不可读，不能判断该版本是否已撤回')
    decision = curation['assets'].get(row['id'], row.get('curation', {}))
    marker = root / 'offline-installation.json'
    original_id = row.get('delivery', {}).get('source_asset_id')
    if marker.is_file() and original_id:
        origin = json.loads(marker.read_text(encoding='utf-8')).get('source_library_root')
        if origin:
            current = json.loads((Path(origin) / 'collections/curation.json').read_text(encoding='utf-8')).get('assets')
            if not isinstance(current, dict):
                raise ValueError('来源策展登记不可读')
            if original_id in current:
                decision = {**decision, **{key: current[original_id][key] for key in ('status', 'reason', 'review_boundary') if key in current[original_id]}}
    if not isinstance(decision, dict) or not isinstance(decision.get('review_boundary', {}), dict):
        raise ValueError('策展决定必须是对象')
    boundary = {**row.get('review_boundary', {}), **decision.get('review_boundary', {})}
    if row.get('delivery', {}).get('encoding_review') == 'pending':
        boundary['encoding'] = 'pending'
        for field in ('static', 'motion', 'listening'):
            if boundary.get(field) not in (None, 'not_applicable'):
                boundary[field] = 'pending'
    return {**row, 'curation': decision, 'review_boundary': boundary}


def query(
    workspace: Path,
    *,
    explicit=None,
    text=None,
    kind=None,
    scope=None,
    series=None,
    include_author_assets=False,
    include_reference=False,
    category=None,
    action=None,
    story_role=None,
    medium=None,
    collection=None,
    maturity=None,
    limit=None,
    character_role=None,
    pose=None,
    asset_id=None,
    all_versions=False,
    character_context=None,
    topic=None,
    system=None,
    patient_task=None,
    style=None,
    pack=None,
    pair_group=None,
    state_role=None,
    layering=None,
    usable_for=None,
    include_legacy=False,
    domain_pack=None,
):
    policy = clinician_author_policy(workspace, series)
    if policy and (character_role or text or asset_id or character_context == 'generic'):
        profile, identity, library = policy
        requested = str(character_role or text or '').replace(' ', '').casefold()
        aliases = {str(value).replace(' ', '').casefold() for value in library.get('request_aliases', [])}
        aliases.update({
            '医生', '男医生', '男性医生', '女医生', '女性医生', '主讲医生', '讲解医生', '作者医生',
            'doctor', 'physician', 'clinician', 'clinician_man', 'clinician_woman', 'male doctor', 'female doctor', 'presenter',
            str(profile.get('profile_id', '')).casefold(), str(profile.get('display_name', '')).replace(' ', '').casefold(),
        })
        if (
            requested in aliases
            or clinician_request(character_role, text, asset_id)
            or character_context == 'generic'
            or str(asset_id or '').startswith(f"author:{profile.get('profile_id')}/")
        ):
            return author_character_query(
                workspace,
                profile,
                identity,
                library,
                pose=pose or clinician_pose_from_request(character_role, text, asset_id),
                identifier=asset_id if str(asset_id or '').startswith('author:') else None,
                style=style,
            )

    status = report(workspace, explicit, domain_pack=domain_pack)
    result = {**status, 'schema': 'med_autocast_asset_query/v1', 'library': 'external', 'count': 0, 'assets': []}
    if status['status'] != 'available':
        return result
    root = Path(status['repo'])

    if _is_flat_json_repo(root) and not _is_jsonl_repo(root):
        qtool = root / 'tools/query_assets.py'
        cmd = [sys.executable, str(qtool)]
        if text:
            cmd.extend(['--query', str(text)])
        if category:
            cmd.extend(['--category', str(category)])
        cp = _v4_run_cmd(cmd, capture_output=True, text=True, timeout=60, check=False)
        if cp.returncode == 0 and cp.stdout.strip():
            parsed = json.loads(cp.stdout)
            rows = parsed.get('assets', parsed) if isinstance(parsed, dict) else parsed
            if limit is not None and isinstance(rows, list):
                rows = rows[:limit]
            result.update(assets=rows, count=len(rows) if isinstance(rows, list) else 0)
        return result

    spec = _effective_style_spec(root, config(workspace).get('asset_library') or {})
    filtered = spec.get('default_style') or spec.get('allowed_styles') is not None or spec.get('allow_legacy_collage') is False
    effective_style = _effective_query_style(style or (spec.get('default_style') if not include_legacy else None), kind=kind, category=category)
    command = [sys.executable, '-B', str(root / 'tools/query_assets.py'), '--json']
    for flag, value in [
        ('--query', text), ('--kind', kind), ('--scope', scope), ('--series', series),
        ('--author-id', author_id(workspace, series)), ('--category', category),
        ('--action', action), ('--story-role', story_role), ('--medium', medium),
        ('--collection', collection), ('--maturity', maturity), ('--limit', None if filtered else limit),
        ('--character-role', character_role), ('--pose', pose), ('--id', asset_id),
    ]:
        if value:
            command.extend([flag, str(value)])
    query_script = root / 'tools/query_assets.py'
    script_text = query_script.read_text(encoding='utf-8', errors='ignore') if query_script.is_file() else ''
    for flag, value in [
        ('--topic', topic), ('--system', system), ('--patient-task', patient_task),
        ('--pack', pack), ('--pair-group', pair_group), ('--state-role', state_role),
        ('--layering', layering), ('--usable-for', usable_for), ('--style', effective_style),
    ]:
        if value and _supports_flag(script_text, flag):
            command.extend([flag, str(value)])
    if include_author_assets:
        command.append('--include-author-assets')
    if include_reference:
        command.append('--include-reference')
    if all_versions:
        command.append('--all-versions')
    try:
        environment = dict(os.environ)
        cache_path = spec.get('cache_root')
        if cache_path:
            environment['MAC_MEDIA_CACHE'] = str(Path(cache_path).expanduser())
        completed = _v4_run_cmd(command, capture_output=True, text=True, timeout=30, env=environment)
        if completed.returncode:
            raise ValueError('query_failed')
        rows = json.loads(completed.stdout)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError('invalid_query_output')
        rows = [effective_asset_row(root, row) for row in rows]
        policy = clinician_author_policy(workspace, series)
        clinician_rows = [row for row in rows if clinician_role(row)] if policy else []
        if clinician_rows and (asset_id or character_role or text or character_context == 'generic'):
            profile, identity, library = policy
            requested_pose = pose or clinician_pose_from_request(
                character_role,
                text,
                asset_id,
                *(value for row in clinician_rows for value in [row.get('id'), row.get('source_id'), row.get('title')]),
            )
            return author_character_query(workspace, profile, identity, library, pose=requested_pose, style=style)
        if policy:
            rows = [row for row in rows if not clinician_role(row)]
        rows = [row for row in rows if _matches_style(row, effective_style) and _style_allowed(row, spec, include_legacy)]
        selected_author = author_id(workspace, series)
        rows = [
            row for row in rows
            if include_author_assets or (row.get('reuse_scope') or {}).get('kind') != 'author' or row['reuse_scope'].get('id') == selected_author
        ]
        if not include_reference and kind != 'reference_frame':
            rows = [
                row for row in rows
                if row.get('review_boundary', {}).get('admission') != 'reference_only'
                and row.get('curation', {}).get('status') not in {'needs_rebuild', 'superseded'}
            ]
        if filtered and limit is not None:
            rows = rows[:limit]
        for row in rows:
            cached = {part['path']: part.get('resolved_path') for part in row.get('storage', {}).get('files', [])}
            resolved_paths = []
            for item in row.get('payload', []):
                resolved = cached.get(item['path'])
                candidate = Path(resolved) if resolved else confined(root, item['path'])
                resolved_paths.append({'role': item.get('role'), 'path': str(candidate), 'exists': candidate.is_file()})
            row['resolved_payloads'] = resolved_paths
        result.update(assets=rows, count=len(rows))
    except (OSError, ValueError, KeyError, TimeoutError) as error:
        result.update(status='diagnostic', diagnostic=type(error).__name__)
    return result


def animation_reference(
    workspace: Path,
    *,
    explicit=None,
    text=None,
    series=None,
    action=None,
    story_role=None,
    medium=None,
    collection=None,
    limit=None,
    style=None,
    include_legacy=False,
    domain_pack=None,
):
    if limit is None:
        limit = 12
    status = report(workspace, explicit, domain_pack=domain_pack)
    result = {
        **status,
        'schema': 'med_autocast_animation_reference/v1',
        'library': 'external',
        'status': 'unavailable' if status.get('status') != 'available' else 'available',
        'baseline_only': True,
        'creative_ceiling': 'open',
        'note': ANIMATION_REFERENCE_NOTE,
        'query': {'text': text, 'series': series, 'action': action, 'story_role': story_role, 'medium': medium, 'collection': collection, 'style': style},
        'candidates': [],
        'quality_debt': [],
        'next_steps': [
            '查看候选的 resolved_payloads、动作样例和当前限制',
            '需要复用时用精确 ID 执行 media_asset_library use',
            '把候选当作 baseline_reference；可适配、替换或新创，不设复用率和效果上限',
        ],
    }
    if status.get('status') != 'available':
        result['quality_debt'] = ['资产库不可用；继续本地素材或新创，不阻断动画制作']
        return result
    requests = [
        ('motion_recipe', 100, 'motion_baseline'),
        ('code_component', 95, 'motion_baseline'),
        ('component', 85, 'layered_part'),
        ('transparent_subject', 75, 'character_or_subject'),
        ('medical_cutout', 70, 'medical_layer'),
        ('environment', 60, 'environment'),
        ('environment_plate', 55, 'environment'),
    ]
    selected = {}
    for kind, priority, role in requests:
        found = query(
            workspace,
            explicit=explicit,
            text=text,
            kind=kind,
            series=series,
            action=action,
            story_role=story_role,
            medium=medium,
            collection=collection,
            style=style,
            include_legacy=include_legacy,
            domain_pack=domain_pack,
        )
        if found.get('status') != 'available':
            result['quality_debt'].append({'kind': kind, 'diagnostic': found.get('diagnostic', found.get('status'))})
            continue
        for row in found.get('assets', []):
            identity = row.get('id')
            if not identity:
                continue
            score = (row.get('search_match') or {}).get('score', 0)
            candidate = dict(row)
            candidate['reference_role'] = role
            candidate['reference_priority'] = priority
            candidate['reference_score'] = priority * 1000 + score
            candidate['reference_mode'] = 'baseline_reference'
            selected[identity] = candidate
    candidates = sorted(selected.values(), key=lambda item: (-item['reference_score'], item.get('display_title', item.get('title', ''))))
    if limit is not None:
        candidates = candidates[:limit]
    result['candidates'] = candidates
    result['count'] = len(candidates)
    result['matched_count'] = len(selected)
    if not candidates:
        result['quality_debt'].append('没有匹配的动画基线；继续导演和新创，不阻断制作')
    return result


def collections(workspace: Path, explicit=None, *, domain_pack=None):
    status = report(workspace, explicit, domain_pack=domain_pack)
    result = {**status, 'assemblies': [], 'event_kits': [], 'audio': [], 'packs': [], 'papercut_coverage': None, 'blocks_production': False}
    if status['status'] != 'available':
        return result
    root = Path(status['repo'])
    for path, key, field in [
        ('assemblies.json', 'assemblies', 'assemblies'),
        ('event-kits.json', 'event_kits', 'kits'),
        ('audio.json', 'audio', 'assets'),
        ('packs.json', 'packs', 'packs'),
    ]:
        source = root / 'collections' / path
        if source.is_file():
            try:
                result[key] = json.loads(source.read_text(encoding='utf-8')).get(field, [])
            except (OSError, ValueError):
                result.setdefault('quality_debt', []).append('集合登记不可读：' + path)
    coverage = root / 'collections/papercut-coverage.json'
    if coverage.is_file():
        try:
            data = json.loads(coverage.read_text(encoding='utf-8'))
            result['papercut_coverage'] = {'style_contract': data.get('style_contract'), 'summary': data.get('summary')}
        except (OSError, ValueError):
            result.setdefault('quality_debt', []).append('集合登记不可读：papercut-coverage.json')
    return result


def character_coverage(workspace: Path, explicit=None, *, domain_pack=None):
    status = report(workspace, explicit, domain_pack=domain_pack)
    result = {**status, 'schema': 'med_autocast_character_coverage/v1', 'roles': [], 'missing': [], 'blocks_production': False}
    if status['status'] != 'available':
        return result
    root = Path(status['repo'])
    try:
        completed = _v4_run_cmd([sys.executable, '-B', str(root / 'tools/audit_character_coverage.py')], capture_output=True, text=True, timeout=30)
        if completed.returncode:
            raise ValueError('coverage_audit_failed')
        result.update(json.loads(completed.stdout))
    except (OSError, ValueError, KeyError, TimeoutError) as error:
        result.update(status='diagnostic', diagnostic=type(error).__name__)
    return result


def motion_registration_readback(record: dict[str, Any], directory: Path) -> dict[str, Any]:
    copied = json.loads((directory / 'library-record.json').read_text(encoding='utf-8'))
    reference = (record.get('registration') or {}).get('frames_ref')
    sequence = confined(directory, reference) if reference else None
    preserved = copied.get('registration') == record.get('registration') and sequence is not None and sequence.is_file()
    status = 'preserved' if preserved else 'diagnostic'
    return {
        'registration_readback': {
            'status': status,
            'scope': 'motion_package_registration',
            'checked_files': [reference] if reference else [],
            'checked_assets': [],
            'mismatches': [] if preserved else ['motion_registration'],
        },
        'motion_recipe_readback': {'sequence': str(sequence) if sequence else None, 'status': status, 'current_shot': 'pending'},
    }


def register_animation_reference(project: Path | str, selected: dict, row: dict, record: dict, imported: dict):
    if record.get('kind') not in {'motion_recipe', 'code_component'}:
        return None
    proj_p = Path(project).resolve()
    manifest_path = proj_p / selected.get('assets', 'asset_manifest.json')
    if not manifest_path.is_file():
        imported.setdefault('quality_debt', []).append('animation_reference_manifest_missing')
        return None
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    references = manifest.setdefault('animation_references', [])
    directory = Path(imported['directory']).resolve()
    try:
        entry = (directory / record.get('entry', 'index.html')).resolve()
        local_record = (directory / 'library-record.json').resolve()
        entry_ref = str(entry.relative_to(proj_p))
        record_ref = str(local_record.relative_to(proj_p))
    except ValueError as error:
        raise ValueError('动画动作包入口越出当前项目') from error
    if not entry.is_file() or not local_record.is_file():
        raise ValueError('动画动作包缺少复制后的入口或本地记录')
    reference = {
        'package': 'mac-media-assets',
        'external_asset_id': row['id'],
        'source_id': row.get('source_id'),
        'revision': row.get('revision'),
        'kind': record.get('kind'),
        'library_record': record_ref,
        'library_record_sha256': sha256_file(local_record),
        'entry': entry_ref,
        'mode': 'baseline_reference',
        'creative_ceiling': 'open',
        'shots': [],
        'current_shot_review': 'pending',
        'dependencies': record.get('dependencies', []),
        'discovery': row.get('discovery', {}),
        'note': ANIMATION_REFERENCE_NOTE,
    }
    same = [item for item in references if item.get('external_asset_id') == row['id']]
    if same and same[0] != reference:
        raise ValueError('当前项目已有不同入口的同一动画基线，请使用新 ID 或显式更新')
    if not same:
        references.append(reference)
        _atomic_write_text(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return reference


def _medical_reference(directory: Path) -> Path | None:
    usage = directory / 'usage.md'
    if usage.is_file():
        return usage
    from animation_library import IMAGE_SUFFIXES
    files = sorted(path for path in directory.iterdir() if path.is_file()) if directory.is_dir() else []
    return next((path for path in files if path.suffix.lower() in IMAGE_SUFFIXES | {'.md', '.markdown'}), files[0] if files else None)


def use(workspace: Path, project: str | Path, identifier: str, explicit=None, asset_id=None, *, include_legacy=False, domain_pack=None):
    workspace = workspace.resolve()
    from animation_library import archive, digest, is_character_image, read, reuse, save_curation, write
    if identifier.startswith('author:'):
        project_path = confined(workspace, project)
        project_config = read(project_path / 'project.json')
        policy = clinician_author_policy(workspace, project_config.get('series_id'))
        if not policy:
            raise ValueError('当前系列未配置作者人物素材')
        profile, _identity, library = policy
        prefix = f"author:{profile['profile_id']}/"
        if not identifier.startswith(prefix):
            raise ValueError('作者人物素材与当前系列作者不一致')
        source_id, revision = identifier[len(prefix):].rsplit('@', 1)
        imported = reuse(workspace, confined(workspace, library['root']), project_path, source_id, revision, asset_id)
        if imported.get('status') == 'copied_and_verified':
            record = read(confined(workspace, library['root']) / 'entries' / source_id / revision / 'record.json')
            if record.get('kind') == 'motion_recipe':
                imported.update(motion_registration_readback(record, Path(imported['directory'])))
        return {**imported, 'author_asset_id': identifier, 'library': 'author_private', 'blocks_production': False}

    status = report(workspace, explicit, domain_pack=domain_pack)
    result = {'status': 'not_imported', 'blocks_production': False, 'note': NOTE}
    if status['status'] != 'available':
        return {**result, 'quality_debt': ['资产库不可用，可继续本地素材或新创']}
    root = Path(status['repo'])
    rows = [json.loads(line) for line in (root / 'catalog/assets.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    reference_catalog = root / 'catalog/reference-assets.jsonl'
    if reference_catalog.is_file():
        rows.extend(json.loads(line) for line in reference_catalog.read_text(encoding='utf-8').splitlines() if line.strip())
    row = next((item for item in rows if item['id'] == identifier), None)
    if row is None and (root / 'catalog/delivery-report.json').is_file():
        alias = json.loads((root / 'catalog/delivery-report.json').read_text(encoding='utf-8')).get('aliases', {}).get(identifier)
        row = next((item for item in rows if item['id'] == alias), None)
        if row:
            identifier = row['id']
    if not row:
        return {**result, 'quality_debt': ['未找到所选精确资产 ID，可重新检索或新创']}
    spec = _effective_style_spec(root, config(workspace).get('asset_library') or {})
    if not _style_allowed(row, spec, include_legacy):
        styles = ', '.join(sorted(_row_styles(row)))
        return {
            **result,
            'external_asset_id': identifier,
            'quality_debt': [f'工作台风格白名单排除了 {styles}。请选择允许的风格，旧版拼贴可显式添加 --include-legacy。'],
        }
    original_review_boundary = row.get('review_boundary')
    try:
        row = effective_asset_row(root, row)
    except (ValueError, OSError) as error:
        return {**result, 'quality_debt': ['无法读取当前策展决定：' + type(error).__name__]}
    if row.get('kind') == 'reference_frame' or row.get('review_boundary', {}).get('admission') == 'reference_only':
        return {**result, 'quality_debt': ['静态参考只能参考构图，不能作为可运动纸件导入'], 'asset': row}
    if row.get('curation', {}).get('status') in {'needs_rebuild', 'superseded'}:
        return {**result, 'quality_debt': [row['curation'].get('reason', '该版本退出推荐，请使用替代部件或新创')], 'asset': row}
    record_ref = row.get('portable_record')
    if not record_ref:
        return {**result, 'quality_debt': ['该版本缺少独立原记录，请更新库或先作为参考查看']}
    record_path = confined(root, record_ref)
    if row.get('portable_record_sha256') and digest(record_path) != row['portable_record_sha256']:
        raise ValueError('资产原记录字节已变化')
    record = read(record_path)
    project_path = confined(workspace, project)
    selected = read(project_path / 'project.json')
    if clinician_role(record) and clinician_author_policy(workspace, selected.get('series_id')):
        profile = clinician_author_policy(workspace, selected.get('series_id'))[0]
        return {
            'status': 'not_imported',
            'blocks_production': False,
            'external_asset_id': identifier,
            'replacement': {'library': 'author_private', 'author_id': profile.get('profile_id'), 'query': 'media_asset_library query --character-role 医生 --pose <姿态>'},
            'quality_debt': ['当前作者档案指定作者医生形象；通用医生没有复制到本集。'],
        }
    scope = record.get('reuse_scope') or {}
    if scope.get('kind') == 'author' and scope.get('id') != author_id(workspace, selected['series_id']):
        return {**result, 'quality_debt': ['作者身份与资产复用范围不一致，请换用通用资产或新创']}
    if record['id'] != row['source_id'] or record['revision'] != row['revision']:
        raise ValueError('外库原记录与索引身份不一致')

    resolved_media = {}
    runtime_payload = [part for part in row['payload'] if part.get('role') != 'sample'] or row['payload']
    if any(not confined(root, part['path']).is_file() for part in runtime_payload):
        store_tool = root / 'tools/media_store.py'
        if not store_tool.is_file():
            return {**result, 'quality_debt': ['所选版本的媒体尚未安装，当前库不支持按需获取']}
        store_script_text = store_tool.read_text(encoding='utf-8', errors='ignore')
        command = [sys.executable, '-B', str(store_tool), 'fetch', '--id', identifier]
        if _supports_flag(store_script_text, '--runtime-only'):
            command.append('--runtime-only')
        if include_legacy or (_row_styles(row) == {'paper_collage'} and _supports_flag(store_script_text, '--include-legacy')):
            command.append('--include-legacy')
        if spec.get('cache_root'):
            command.extend(['--cache', str(Path(spec['cache_root']).expanduser())])
        if spec.get('offline') or spec.get('auto_fetch') is False:
            command.append('--offline')
        if spec.get('cache_limit_bytes') is not None:
            command.extend(['--max-bytes', str(spec['cache_limit_bytes'])])
        try:
            completed = _v4_run_cmd(command, capture_output=True, text=True, timeout=240)
        except (OSError, TimeoutError) as error:
            return {**result, 'quality_debt': ['所选媒体获取未完成：' + type(error).__name__], 'media_fetch': {'status': 'diagnostic'}}
        if completed.returncode:
            return {
                **result,
                'quality_debt': ['所选媒体获取未完成；可离线预取、调整缓存或继续新创'],
                'media_fetch': json.loads(completed.stdout) if completed.stdout.strip() else {'status': 'diagnostic'},
            }
        resolved_media = json.loads(completed.stdout)['resolved']

    source_identifier = identifier
    prepared_scale = None
    prepare_tool = root / 'tools/prepare_media.py'
    if prepare_tool.is_file() and not row.get('delivery'):
        prepare_script_text = prepare_tool.read_text(encoding='utf-8', errors='ignore')
        command = [sys.executable, '-B', str(prepare_tool), '--id', identifier]
        if _supports_flag(prepare_script_text, '--runtime-only'):
            command.append('--runtime-only')
        if spec.get('cache_root'):
            command.extend(['--cache', str(Path(spec['cache_root']).expanduser())])
        if spec.get('offline') or spec.get('auto_fetch') is False:
            command.append('--offline')
        if spec.get('cache_limit_bytes') is not None:
            command.extend(['--max-bytes', str(spec['cache_limit_bytes'])])
        try:
            prepared_run = _v4_run_cmd(command, capture_output=True, text=True, timeout=240)
            prepared = json.loads(prepared_run.stdout)
        except (OSError, ValueError, TimeoutError) as error:
            return {**result, 'quality_debt': ['无损使用版准备未完成：' + type(error).__name__]}
        if prepared_run.returncode:
            return {**result, 'quality_debt': ['无损使用版准备未完成：' + prepared.get('reason', '请检查素材库处理工具')]}
        if prepared.get('status') == 'prepared':
            row, record = prepared['row'], prepared['record']
            resolved_media = prepared['resolved']
            identifier = row['id']
            prepared_scale = prepared.get('human_scale')

    files = []
    for item in record['files']:
        exact_suffix = '/' + row['source_id'] + '/' + row['revision'] + '/' + item['path']
        matches = [part for part in row['payload'] if part['path'].endswith(exact_suffix)]
        if len(matches) != 1:
            raise ValueError('缺少精确载荷映射')
        source = Path(resolved_media[matches[0]['path']]) if matches[0]['path'] in resolved_media else confined(root, matches[0]['path'])
        if item.get('role') == 'sample' and not source.is_file():
            if item['sha256'] != matches[0]['sha256'] or item['bytes'] != matches[0]['bytes']:
                raise ValueError('载荷字节与所选版本不一致')
            files.append({'source': None, 'path': item['path'], 'role': 'sample', 'sha256': item['sha256'], 'bytes': item['bytes']})
            continue
        if digest(source) != item['sha256'] or item['sha256'] != matches[0]['sha256']:
            raise ValueError('载荷字节与所选版本不一致')
        files.append({'source': str(source), 'path': item['path'], 'role': item.get('role', 'payload')})

    local = workspace / 'assets/paper-theatre'
    archived = archive(local, record, files)
    if archived['revision'] != record['revision']:
        raise ValueError('独立原记录无法重建原版本，不冒充原资产')
    decision = {**row.get('curation', {}), 'review_boundary': row.get('review_boundary', {})}
    if (root / 'collections/curation.json').is_file():
        decision['external_library_root'] = str(root)
    if row.get('delivery', {}).get('source_asset_id') and (root / 'offline-installation.json').is_file():
        origin = read(root / 'offline-installation.json').get('source_library_root')
        if origin:
            decision.update(external_library_root=origin, external_asset_id=row['delivery']['source_asset_id'])
    if source_identifier != identifier:
        decision['external_asset_id'] = source_identifier
    save_curation(local, identifier, decision)

    imported = reuse(workspace, local, project, record['id'], record['revision'], asset_id)
    if imported.get('status') == 'copied_and_verified':
        imported_reference = register_animation_reference(project_path, selected, row, record, imported)
        if imported_reference:
            imported['animation_reference'] = imported_reference
    if imported['status'] == 'copied_and_verified':
        source_assets = record.get('asset_bundle') or [record.get('asset') or record]
        actual_assets = {}
        if imported.get('imported_assets') and any(item.get('registration') is not None for item in source_assets):
            manifest_path = confined(confined(workspace, project), selected.get('assets', 'asset_manifest.json'))
            actual_assets = {item['asset_id']: item for item in read(manifest_path).get('assets', [])}
        checked, mismatches = [], []
        for source_asset, target_asset in zip(source_assets, imported.get('imported_assets', [])):
            expected = source_asset.get('registration')
            if expected is None:
                continue
            target_id = target_asset['asset_id']
            actual = actual_assets.get(target_id, {}).get('registration')
            checked.append(target_id)
            if actual != expected:
                mismatches.append(target_id)
        imported['registration_readback'] = {
            'status': 'diagnostic' if mismatches else 'preserved' if checked else 'not_applicable',
            'checked_assets': checked,
            'mismatches': mismatches,
            'note': '只核对原件连接点是否完整复制；当前镜头的接触、比例与姿态需另看。',
        }
        if mismatches:
            imported.setdefault('quality_debt', []).append('原件连接点未完整进入本集素材清单：' + ', '.join(mismatches))
        if record.get('kind') == 'motion_recipe':
            imported.update(motion_registration_readback(record, Path(imported['directory'])))
        manifest_path = confined(confined(workspace, project), selected.get('assets', 'asset_manifest.json'))
        target_ids = {item['asset_id'] for item in imported.get('imported_assets', [])}
        if target_ids and manifest_path.is_file():
            manifest = read(manifest_path)
            manifest_changed = False
            ev_dir = Path(imported['directory']) / 'evidence'
            evidence = _medical_reference(ev_dir)
            for item in manifest.get('assets', []):
                if item['asset_id'] in target_ids and item.get('medical') is True and not item.get('medical_reference'):
                    if evidence:
                        item['medical_reference'] = str(evidence.resolve().relative_to(project_path))
                        manifest_changed = True
            if manifest_changed:
                write(manifest_path, manifest)
        scale_index = root / 'collections/character-scale.json'
        scale = prepared_scale or (read(scale_index).get('assets', {}).get(identifier) if scale_index.is_file() else None)
        if scale:
            payload_hashes = {item['sha256'] for item in record['files'] if item['path'] == record['entry']}
            if scale.get('source_asset_id') != identifier or scale.get('source_sha256') not in payload_hashes:
                raise ValueError('人物尺度与所选精确素材版本不一致')
            manifest = read(manifest_path)
            applied_ids = set()
            for item in manifest.get('assets', []):
                if item['asset_id'] in target_ids and is_character_image(item, item['path']):
                    item['human_scale'] = scale
                    applied_ids.add(item['asset_id'])
            if applied_ids:
                write(manifest_path, manifest)
                actual = read(manifest_path)
                imported['human_scale_readback'] = {
                    'status': 'preserved' if all(item.get('human_scale') == scale for item in actual['assets'] if item['asset_id'] in applied_ids) else 'diagnostic',
                    'source_asset_id': identifier,
                    'calibration_status': (scale.get('calibration') or {}).get('status', 'pending'),
                    'note': '精确版本的项目尺度注解；原始不可变素材包保持原字节。',
                }
            else:
                imported['human_scale_readback'] = {
                    'status': 'not_applicable',
                    'source_asset_id': identifier,
                    'calibration_status': (scale.get('calibration') or {}).get('status', 'pending'),
                    'note': '非人物图层素材不附加人物尺度注解。',
                }
        provenance = Path(imported['directory']) / 'external-source.json'
        _atomic_write_text(provenance, 
            json.dumps(
                {
                    'package_id': status.get('package_id') or 'mac-media-assets',
                    'asset_id': row['id'],
                    'revision': row['revision'],
                    'repository': status.get('repository'),
                    'original_review_boundary': original_review_boundary,
                    'effective_review_boundary': row.get('review_boundary'),
                    'curation': row.get('curation'),
                    'review_note': '原包审看记录仅作历史证据；当前有效结论以 effective_review_boundary 和 curation 为准。',
                    'discovery': row.get('discovery'),
                    'human_scale': scale,
                    'current_shot_review': 'pending',
                },
                ensure_ascii=False,
                indent=2,
            ) + '\n',
            encoding='utf-8',
        )
    return {
        **imported,
        'external_asset_id': identifier,
        'effective_review_boundary': row.get('review_boundary'),
        'curation': row.get('curation'),
        'blocks_production': False,
    }


def use_collection(workspace: Path, project: str | Path, identifier: str, explicit=None, *, include_legacy=False, domain_pack=None):
    inventory = collections(workspace, explicit, domain_pack=domain_pack)
    selected = next((item for item in inventory['assemblies'] + inventory['event_kits'] if item['id'] == identifier), None)
    result = {'status': 'not_imported', 'collection': identifier, 'imports': [], 'quality_debt': [], 'blocks_production': False}
    if not selected:
        result['quality_debt'].append('未找到组合，可继续选单件或新创')
        return result
    for part in selected.get('parts', []):
        try:
            item = use(workspace, project, part['asset_id'], explicit, include_legacy=include_legacy, domain_pack=domain_pack)
            result['imports'].append(item)
            if item.get('status') != 'copied_and_verified':
                result['quality_debt'].extend(item.get('quality_debt', ['部件未导入']))
        except (OSError, ValueError, KeyError) as error:
            result['quality_debt'].append({'asset_id': part.get('asset_id'), 'diagnostic': type(error).__name__})
    copied = [item for item in result['imports'] if item.get('status') == 'copied_and_verified']
    if copied:
        directory = confined(workspace, project) / 'library-collections'
        directory.mkdir(parents=True, exist_ok=True)
        safe_name = selected['id'].replace('/', '_').replace('\\', '_')
        receipt = directory / (safe_name + '.json')
        _atomic_write_text(receipt, 
            json.dumps({'collection': selected, 'imports': copied, 'current_shot_review': 'pending', 'locks_story': False}, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
        result.update(status='copied_with_debt' if result['quality_debt'] else 'copied_and_verified', receipt=str(receipt))
    return result


def _validate_papercut_item(raw: dict, taxonomy: dict, base: Path, private_root: Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError('沉淀清单的资产条目应为对象')
    item = dict(raw)
    identifier = str(item.get('id') or '')
    scope = item.get('scope')
    reuse_scope = item.get('reuse_scope') or {}
    if (
        identifier.lower().startswith('author:')
        or any(name in identifier.lower() for name in ('dr_mie', 'drmie'))
        or item.get('kind') == 'brand'
        or scope == 'author'
        or (isinstance(reuse_scope, dict) and reuse_scope.get('kind') == 'author')
    ):
        raise ValueError('作者私有形象与品牌素材请归入 profiles/authors/ 私有层')
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', identifier) or not str(item.get('title') or '').strip():
        raise ValueError('沉淀需要合法的资产 ID 和非空标题')
    discovery = dict(item.get('discovery') or {})
    category = item.get('category', discovery.get('category'))
    if category not in {c['id'] for c in taxonomy.get('categories', [])}:
        raise ValueError(f'{identifier} 的分类无效，请使用 taxonomy.json 登记的 category')
    systems = item.get('medical_systems', item.get('system', discovery.get('medical_systems', [])))
    if isinstance(systems, str):
        systems = [systems]
    if not isinstance(systems, list) or any(not isinstance(value, str) for value in systems):
        raise ValueError(f'{identifier} 的 medical_systems 应为临床系统 ID 列表')
    systems = list(dict.fromkeys(term.strip() for group in systems for term in group.split(',') if term.strip()))
    invalid_systems = set(systems) - {s['id'] for s in taxonomy.get('medical_systems', [])}
    if not systems or invalid_systems:
        raise ValueError(
            f'{identifier} 需要填写 taxonomy.json 登记的临床系统'
            + (f'，无效 ID：{", ".join(sorted(invalid_systems))}' if invalid_systems else '')
        )
    tier = item.get('pack_tier', discovery.get('pack_tier', 'papercut-specialty'))
    if tier not in ('papercut-core', 'papercut-specialty'):
        raise ValueError(f'{identifier} 的 pack_tier 应为 papercut-core 或 papercut-specialty')
    pair = item.get('pair_group') or item.get('pair_group_id') or discovery.get('pair_group_id')
    state = item.get('state_role', discovery.get('state_role'))
    if pair and state not in ('normal', 'relieved', 'pathology'):
        raise ValueError(f'{identifier} 设置 pair_group 时需要 state_role 为 normal、relieved 或 pathology')
    item.update(pack_tier=tier, medical_systems=systems, discovery={**discovery, 'category': category})
    if pair:
        item.update(pair_group_id=pair, state_role=state)

    def source_path(ref):
        if not isinstance(ref, (str, Path)) or not ref:
            raise ValueError(f'{identifier} 缺少源文件路径')
        path = absolute(base, ref)
        if path.is_relative_to(private_root):
            raise ValueError('作者私有形象与品牌素材请归入 profiles/authors/ 私有层')
        if not path.is_file():
            raise ValueError(f'{identifier} 找不到源文件 {path}')
        return str(path)

    mode = item.get('mode', 'single')
    if mode == 'single':
        item['source'] = source_path(item.get('source'))
    elif mode == 'bundle':
        parts = item.get('parts')
        if not isinstance(parts, list) or not parts or any(not isinstance(part, dict) or not part.get('part_id') for part in parts):
            raise ValueError(f'{identifier} 的 bundle 需要带 part_id 和 source 的 parts 清单')
        item['parts'] = [{**part, 'source': source_path(part.get('source'))} for part in parts]
    elif mode == 'puppet_rig':
        item['atlas_png'] = source_path(item.get('atlas_png') or item.get('atlas_source'))
        item['rig_json'] = source_path(item.get('rig_json'))
        if not isinstance(item.get('nominal_height_cm'), (int, float)) or item['nominal_height_cm'] <= 0:
            raise ValueError(f'{identifier} 的 puppet_rig 需要正数 nominal_height_cm')
    else:
        raise ValueError(f'{identifier} 的模式应为 single、bundle 或 puppet_rig')
    return item


def precipitate(
    workspace: Path,
    *,
    spec=None,
    identifier=None,
    title=None,
    source=None,
    category=None,
    system=None,
    pack_tier=None,
    pair_group=None,
    state_role=None,
    mode=None,
    medical=None,
    usage_notes=None,
    prompt=None,
    project=None,
    explicit=None,
    domain_pack=None,
):
    workspace = Path(workspace).resolve()
    direct = {
        'id': identifier, 'title': title, 'category': category, 'medical_systems': system,
        'pack_tier': pack_tier, 'pair_group': pair_group, 'state_role': state_role,
        'mode': mode, 'medical': medical, 'usage_notes': usage_notes, 'prompt': prompt,
    }
    direct = {key: value for key, value in direct.items() if value is not None}
    base = workspace
    if spec is not None:
        if direct or source is not None:
            raise ValueError('请使用 --spec 清单或单件命令行参数')
        if isinstance(spec, dict):
            payload = spec
        else:
            spec_path = absolute(workspace, spec)
            base = spec_path.parent
            payload = json.loads(spec_path.read_text(encoding='utf-8'))
    elif mode in ('bundle', 'puppet_rig') and source is not None:
        spec_path = absolute(workspace, source)
        base = spec_path.parent
        options = json.loads(spec_path.read_text(encoding='utf-8'))
        if not isinstance(options, dict):
            raise ValueError('bundle 或 puppet_rig 的 --source 应指向单件 JSON 清单')
        payload = {**options, **direct}
    else:
        payload = {**direct, 'source': source}
    if not isinstance(payload, dict):
        raise ValueError('沉淀清单应为单件对象或包含 assets 的对象')
    items = payload.get('assets', [payload])
    if not isinstance(items, list) or not items:
        raise ValueError('沉淀清单需包含至少一件资产')

    root, _ = locate(workspace, explicit, domain_pack=domain_pack)
    if root is None or not valid(root):
        raise ValueError('公共资产库不可用，请配置可写的资产仓库')
    packer, verifier = root / 'tools/pack_papercut_asset.py', root / 'tools/verify_catalog.py'
    tax_path = root / 'collections/taxonomy.json'
    taxonomy = (
        json.loads(tax_path.read_text(encoding='utf-8'))
        if tax_path.is_file()
        else _active_asset_cfg(workspace, domain_pack)['taxonomy']
    )
    private_root = (workspace / 'profiles/authors').resolve()
    items = [_validate_papercut_item(item, taxonomy, base, private_root) for item in items]
    if len({item['id'] for item in items}) != len(items):
        raise ValueError('同一沉淀清单中的资产 ID 必须唯一')
    project_path = confined(workspace, project) if project is not None else None
    if project_path is not None and not (project_path / 'project.json').is_file():
        raise ValueError('--project 需要指向包含 project.json 的单集工程')
    workspace_python = workspace / '.venv/bin/python3'
    python = str(workspace_python) if workspace_python.is_file() else sys.executable
    with tempfile.TemporaryDirectory(prefix='opl-papercut-') as directory:
        spec_path = Path(directory) / 'spec.json'
        spec_path.write_text(json.dumps({'assets': items}, ensure_ascii=False))
        packed = _v4_run_cmd([python, '-B', str(packer), 'pack', '--root', str(root), '--spec', str(spec_path)], capture_output=True, text=True, timeout=600)
    if packed.returncode:
        diagnostic = packed.stderr.strip().splitlines()
        raise ValueError('剪纸打包失败：' + (diagnostic[-1] if diagnostic else '无诊断'))
    assets = json.loads(packed.stdout)['packed']
    checked = _v4_run_cmd([python, '-B', str(verifier), '--root', str(root), '--metadata-only'], capture_output=True, text=True, timeout=240)
    verification = json.loads(checked.stdout) if checked.stdout.strip() else {}
    errors = verification.get('errors')
    if checked.returncode or errors != []:
        return {'status': 'verification_failed', 'packed': assets, 'errors': errors or [checked.stderr.strip() or '目录校验没有返回结果']}
    if project_path is not None:
        for asset in assets:
            asset['import'] = use(workspace, project_path, asset['id'], explicit=root, domain_pack=domain_pack)
    status_str = 'packed_and_verified'
    if project_path is not None and any(asset['import'].get('status') != 'copied_and_verified' for asset in assets):
        status_str = 'packed_with_import_debt'
    return {'status': status_str, 'packed': assets, 'errors': [], 'drifted_files': verification.get('drifted_files', [])}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'action',
        nargs='?',
        default='status',
        choices=['status', 'ensure', 'query', 'stage', 'animation-reference', 'use', 'collections', 'character-coverage', 'use-collection', 'precipitate'],
    )
    parser.add_argument('--workspace', type=Path, default=Path(os.environ.get('MED_AUTOCAST_WORKSPACE_ROOT', '.')))
    parser.add_argument('--root', type=Path)
    parser.add_argument('--domain-pack', default='')
    parser.add_argument('--offline', action='store_true')
    for name in [
        'query', 'kind', 'scope', 'series', 'id', 'project', 'category', 'motion-action',
        'story-role', 'medium', 'style', 'collection', 'maturity', 'character-role', 'pose', 'topic',
        'patient-task', 'pack', 'pair-group', 'state-role', 'layering', 'usable-for',
        'title', 'usage-notes', 'prompt', 'pack-tier',
    ]:
        parser.add_argument('--' + name)
    parser.add_argument('--asset-id', action='append', default=[])
    parser.add_argument('--system', action='append')
    parser.add_argument('--spec', type=Path)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--mode', choices=['single', 'bundle', 'puppet_rig'])
    parser.add_argument('--medical', action=argparse.BooleanOptionalAction)
    parser.add_argument('--character-context', choices=['generic'])
    parser.add_argument('--limit', type=int)
    parser.add_argument('--include-author-assets', action='store_true')
    parser.add_argument('--include-reference', action='store_true')
    parser.add_argument('--include-legacy', action='store_true')
    parser.add_argument('--all-versions', action='store_true')
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    dpack = args.domain_pack or None

    try:
        if args.action == 'stage':
            st = report(workspace, args.root, domain_pack=dpack)
            if st['status'] != 'available':
                print(json.dumps(st, ensure_ascii=False, indent=2))
                return 0
            if not args.project:
                raise SystemExit('--project is required for stage')
            qtool = Path(st['repo']) / 'tools/query_assets.py'
            cmd = [sys.executable, str(qtool), '--stage-to-project', str((workspace / args.project).resolve())]
            for aid in args.asset_id:
                cmd.extend(['--asset-id', aid])
            cp = _v4_run_cmd(cmd, capture_output=True, text=True, timeout=120, check=True)
            print(cp.stdout.strip())
            return 0

        if args.action == 'ensure':
            result = ensure(workspace, args.root, offline=args.offline, domain_pack=dpack)
        elif args.action == 'query':
            result = query(
                workspace,
                explicit=args.root,
                text=args.query,
                kind=args.kind,
                scope=args.scope,
                series=args.series,
                include_author_assets=args.include_author_assets,
                include_reference=args.include_reference,
                category=args.category,
                action=args.motion_action,
                story_role=args.story_role,
                medium=args.medium,
                collection=args.collection,
                maturity=args.maturity,
                limit=args.limit,
                character_role=getattr(args, 'character_role'),
                pose=args.pose,
                asset_id=args.id,
                all_versions=args.all_versions,
                character_context=getattr(args, 'character_context', None),
                topic=args.topic,
                system=args.system[-1] if args.system else None,
                patient_task=args.patient_task,
                style=args.style,
                pack=args.pack,
                pair_group=args.pair_group,
                state_role=args.state_role,
                layering=args.layering,
                usable_for=args.usable_for,
                include_legacy=args.include_legacy,
                domain_pack=dpack,
            )
        elif args.action == 'animation-reference':
            result = animation_reference(
                workspace,
                explicit=args.root,
                text=args.query,
                series=args.series,
                action=args.motion_action,
                story_role=args.story_role,
                medium=args.medium,
                collection=args.collection,
                limit=args.limit,
                style=args.style,
                include_legacy=args.include_legacy,
                domain_pack=dpack,
            )
        elif args.action == 'collections':
            result = collections(workspace, args.root, domain_pack=dpack)
        elif args.action == 'character-coverage':
            result = character_coverage(workspace, args.root, domain_pack=dpack)
        elif args.action == 'use-collection':
            result = use_collection(workspace, args.project, args.id, args.root, include_legacy=args.include_legacy, domain_pack=dpack)
        elif args.action == 'use':
            if not args.id or not args.project:
                parser.error('use 需要 --id 精确版本ID和 --project 工作区内单集路径')
            single_aid = args.asset_id[-1] if args.asset_id else None
            result = use(workspace, args.project, args.id, args.root, single_aid, include_legacy=args.include_legacy, domain_pack=dpack)
        elif args.action == 'precipitate':
            result = precipitate(
                workspace,
                spec=args.spec,
                identifier=args.id,
                title=args.title,
                source=args.source,
                category=args.category,
                system=args.system,
                pack_tier=args.pack_tier,
                pair_group=args.pair_group,
                state_role=args.state_role,
                mode=args.mode,
                medical=args.medical,
                usage_notes=args.usage_notes,
                prompt=args.prompt,
                project=args.project,
                explicit=args.root,
                domain_pack=dpack,
            )
        else:
            result = report(workspace, args.root, domain_pack=dpack)
    except (OSError, ValueError, KeyError, TimeoutError, yaml.YAMLError) as error:
        result = {
            'status': 'diagnostic',
            'diagnostic': str(error),
            'blocks_production': False,
            'quality_debt': ['资产取用未完成，请检查所选版本或使用其他素材'],
            'note': NOTE,
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
