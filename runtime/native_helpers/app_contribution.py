#!/usr/bin/env python3
"""Unified DomainPack-aware project/media projection and revision-bound review notes."""
from __future__ import annotations
import pathlib as _v4_pl, sys as _v4_sys
for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / 'workbench' / 'scripts', _a):
        if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid

HELPER_DIR = Path(__file__).resolve().parent
if str(HELPER_DIR) not in sys.path:
    sys.path.insert(0, str(HELPER_DIR))

from opl_autocast import ContractError, local_path, mapping  # noqa: E402

try:
    import yaml  # type: ignore[import-untyped]
    YAML_ERRORS: tuple[type[BaseException], ...] = (yaml.YAMLError,)
except ModuleNotFoundError:
    yaml = None  # type: ignore[assignment]
    YAML_ERRORS = ()


def _ensure_opl_client() -> None:
    try:
        import opl_client  # noqa: F401
        return
    except ModuleNotFoundError:
        pass
    candidates: list[Path] = []
    for env_var in ('OPL_PYTHON_CLIENT_DIR', 'OPL_PYTHON_SDK_ROOT'):
        env_path = os.environ.get(env_var, '').strip()
        if env_path:
            base = Path(env_path)
            candidates.extend((base / 'src', base))
    for repo_var in ('OPL_FRAMEWORK_ROOT', 'OPL_OWNER_REPO_ROOT'):
        repo_path = os.environ.get(repo_var, '').strip()
        if repo_path:
            candidates.append(Path(repo_path) / 'sdks/python-client/src')
    for parent in Path(__file__).resolve().parents:
        candidates.append(parent / 'one-person-lab/sdks/python-client/src')
    for candidate in candidates:
        if (candidate / 'opl_client/__init__.py').is_file() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
            return


try:
    _ensure_opl_client()
    from opl_client import helpers as opl_helpers
except ModuleNotFoundError as exc:
    if exc.name != 'opl_client':
        raise
    opl_helpers = None  # The standalone MCP carrier can call the owner directly.

BUNDLE = Path(__file__).resolve().parents[1] / 'workbench/scripts'
if str(BUNDLE) not in sys.path:
    sys.path.insert(0, str(BUNDLE))
from delivery_layout import locations  # noqa: E402
from _opl_file_hash import sha256_file  # noqa: E402
import domain_pack as _dp  # noqa: E402


def _resolve_active_identity(request: dict | None = None) -> tuple[str, str, str, str]:
    req_pkg = (request or {}).get('package_id')
    req_ref = (request or {}).get('ref') or (request or {}).get('action_id') or ''
    inferred_pkg = None
    if isinstance(req_pkg, str) and req_pkg.strip():
        inferred_pkg = req_pkg.strip()
    elif isinstance(req_ref, str) and '.workspace.v1#' in req_ref:
        inferred_pkg = req_ref.split('.workspace.v1#', 1)[0].strip()

    pack = _dp.load_domain_pack(inferred_pkg)
    pkg_id = str(inferred_pkg or pack.get('package_id') or 'opl-autocast')
    mini = pack.get('miniapp') or {}
    ws_ns = str(mini.get('workspace_namespace') or f'{pkg_id}.workspace.v1')
    if inferred_pkg and not ws_ns.startswith(f'{pkg_id}.'):
        ws_ns = f'{pkg_id}.workspace.v1'
    data_schema = str(mini.get('data_schema') or 'med_autocast_miniapp/v1')
    note_schema = str(mini.get('note_schema') or 'med_autocast_review_note/v1')
    return pkg_id, ws_ns, data_schema, note_schema


PACKAGE_ID, _DEFAULT_WS_NS, _DEFAULT_DATA_SCHEMA, _DEFAULT_NOTE_SCHEMA = _resolve_active_identity()
NOTE_ACTION = f'{_DEFAULT_WS_NS}#review.note'

INPUT_SCHEMA = {
    'type': 'object',
    'properties': {
        'series_id': {'type': 'string', 'title': '系列'},
        'episode_id': {'type': 'string', 'title': '集号'},
        'shot_id': {'type': 'string', 'title': '镜头（可选）'},
        'request_id': {'type': 'string', 'title': '回查意见编号（可选）'},
    },
    'additionalProperties': False,
}
NOTE_SCHEMA = {
    'type': 'object',
    'required': ['series_id', 'episode_id', 'revision', 'request_id', 'note'],
    'properties': {
        **{name: {**field, **({'readOnly': True} if name != 'shot_id' else {})}
           for name, field in INPUT_SCHEMA['properties'].items()},
        'revision': {'type': 'string', 'title': '候选版本', 'readOnly': True},
        'request_id': {'type': 'string', 'title': '意见编号', 'readOnly': True},
        'note': {'type': 'string', 'title': '审看意见', 'format': 'textarea', 'maxLength': 20000},
    },
    'additionalProperties': False,
}


def resolve_workspace_root() -> Path:
    if opl_helpers is not None and hasattr(opl_helpers, 'resolve_workspace_root'):
        resolved = opl_helpers.resolve_workspace_root()
        if resolved is None:
            raise ContractError('请先选择已登记制作工作区')
        return resolved
    selected = Path(_v4_cfg_get('profile_workspace', ''))
    if not selected.is_absolute():
        raise ContractError('请先选择已登记制作工作区')
    return selected.resolve(strict=True)


def list_feedback_notes(directory: Path, revision: str) -> list[dict]:
    notes = []
    for note_path in sorted(directory.glob('*.json')):
        if note_path.is_symlink():
            raise ContractError('审看意见文件不能是符号链接')
        note = mapping(note_path)
        notes.append({
            **note,
            'artifact_ref': str(note_path),
            'matches_current_revision': note.get('revision') == revision,
        })
    return notes


def read_note(target: Path, identity: dict) -> dict:
    if target.is_symlink():
        raise ContractError('审看意见文件不能是符号链接')
    saved = mapping(target)
    if any(saved.get(key) != value for key, value in identity.items()):
        raise ContractError('意见编号已被不同输入使用')
    return saved


def write_note(target: Path, record: dict, identity: dict) -> dict:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=target.parent, suffix='.tmp', delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, target)
        except FileExistsError:
            return read_note(target, identity)
        return record
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value):
        raise ContractError('需要有效的系列、集号或请求编号')
    return value


def relative(root: Path, path: Path) -> str:
    return str(path.resolve().relative_to(root.resolve()))


def optional_record(root: Path, path: Path) -> dict:
    path = local_path(root, str(path), exists=False)
    return mapping(path) if path.is_file() else {}


def artifact(root: Path, path: Path, title: str, kind: str) -> dict | None:
    path = local_path(root, str(path), exists=False)
    if not path.is_file():
        return None
    return {
        'id': relative(root, path),
        'title': title,
        'artifact_ref': str(path),
        'artifact_kind': kind,
        'status': 'available',
    }


def episode(root: Path, sid: str, eid: str, series: dict, spec: dict, *, note_action: str = NOTE_ACTION) -> dict:
    identifier(sid)
    identifier(eid)
    project = local_path(root, spec.get('project'), exists=False)
    project_file = local_path(root, str(project / spec.get('entry', 'project.json')), exists=False)
    config = optional_record(root, project_file)
    if config and any(config.get(key) not in (None, value) for key, value in [('series_id', sid), ('episode_id', eid)]):
        raise ContractError('登记工程与系列/集号不一致')
    score_path = local_path(root, str(project / config.get('score', 'score.json')), exists=False)
    score = optional_record(root, score_path)
    pointer = local_path(root, str(project / 'out/current.json'), exists=False)
    current = optional_record(root, pointer)
    current_path = local_path(root, str(project / current['path']), exists=False) if current.get('path') else None
    hydration_path = local_path(root, str(project / 'storage-hydration.json'), exists=False)
    hydration = optional_record(root, hydration_path)
    is_sealed = hydration.get('schema') == 'medical_video_project_hydration/v1'
    media_path = current_path if current_path and current_path.is_file() else None
    media_digest = sha256_file(media_path) if media_path else None
    if media_path is None and is_sealed and current_path is not None:
        rel_cur = str(current_path.resolve().relative_to(project.resolve()))
        entry = next(
            (
                item for item in hydration.get('entries', [])
                if isinstance(item, dict)
                and item.get('kind') == 'clone_from_workspace'
                and item.get('rel_path') == rel_cur
                and isinstance(item.get('source_rel'), str)
            ),
            None,
        )
        source_rel = entry['source_rel'] if entry else hydration.get('published_video_rel')
        expected_sha = entry.get('sha256') if entry else hydration.get('published_video_sha256')
        if isinstance(source_rel, str) and isinstance(expected_sha, str):
            sealed_media = local_path(root, source_rel, exists=False)
            if sealed_media.is_file():
                actual_sha = sha256_file(sealed_media)
                if actual_sha == expected_sha and current.get('sha256') in (None, actual_sha):
                    media_path = sealed_media
                    media_digest = actual_sha
    lifecycle_state = 'sealed' if is_sealed and media_path is not None else 'working'
    title = str(config.get('title') or spec.get('title') or eid)
    artifacts = [
        item
        for item in (
            artifact(root, project_file, '当前工程', 'project'),
            artifact(root, score_path, '镜头与时码', 'score'),
            artifact(root, media_path, title, 'video') if media_path else None,
        )
        if item
    ]
    fingerprint = hashlib.sha256()
    for source in (project_file, score_path, pointer):
        fingerprint.update(relative(root, source).encode())
        fingerprint.update(source.read_bytes() if source.is_file() else b'')
    if media_digest:
        fingerprint.update(media_digest.encode())
    revision = 'sha256:' + fingerprint.hexdigest()
    shots = []
    for shot in score.get('shots', []):
        if not isinstance(shot, dict) or not isinstance(shot.get('id'), str):
            continue
        start, end = shot.get('start'), shot.get('end')
        if any(isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in (start, end)) or not 0 <= start < end:
            continue
        shots.append({'id': shot['id'], 'title': shot.get('title', shot['id']), 'start': start, 'end': end})
    loc = locations(root, sid, eid)
    delivery_path = local_path(root, str(loc['record'] / 'manifest.json'), exists=False)
    delivery = optional_record(root, delivery_path)
    for key, expected in [('series_id', sid), ('episode_id', eid)]:
        if delivery and delivery.get(key) not in (None, expected):
            raise ContractError('交付记录与系列/集号不一致')
    delivered = artifact(root, delivery_path, '交付与原审查记录', 'review')
    if delivered:
        artifacts.append(delivered)
    notes_root = project / 'qa/miniapp-notes'
    if notes_root.is_symlink():
        raise ContractError('审看意见目录不能是符号链接')
    notes = list_feedback_notes(local_path(root, str(notes_root), exists=False), revision)
    defaults = {'series_id': sid, 'episode_id': eid, 'revision': revision, 'request_id': str(uuid.uuid4())}
    status_copy = (
        '当前定稿已封存，可直接审看'
        if lifecycle_state == 'sealed'
        else ('当前候选可审看' if media_path else '制作中，已有材料可继续使用')
    )
    return {
        'id': f'{sid}/{eid}',
        'title': f'{series.get("title", sid)} · {title}',
        'series_id': sid,
        'episode_id': eid,
        'project_ref': str(project_file),
        'summary': f'{len(shots)} 个镜头 · {status_copy}',
        'status': 'candidate_available' if media_path else 'in_progress',
        'lifecycle_state': lifecycle_state,
        'revision': revision,
        'artifacts': artifacts,
        'shots': shots,
        'media': {'artifact_ref': str(media_path), 'kind': 'video', 'sha256': media_digest} if media_digest else None,
        'current_candidate': current,
        'delivery_review': {
            'source_ref': str(delivery_path),
            'reviews': delivery.get('reviews', {}),
            'quality_debt': delivery.get('quality_debt', []),
            'master_ref': delivery.get('path') or delivery.get('master_ref'),
            'scope': 'delivered_artifact_only',
        } if delivery else None,
        'review_notes': notes,
        'next_action': {
            'title': '阅读审看意见并继续当前任务',
            'summary': '通过当前 OPL 任务动作将意见交给复核或返修阶段',
        },
        'actions': [{'action_ref': note_action, 'input': defaults}],
        'source_refs': [str(p) for p in (project_file, score_path, pointer) if p.is_file()],
    }


def read_workspace(
    root: Path,
    value: dict,
    view: str,
    *,
    ws_ns: str = _DEFAULT_WS_NS,
    data_schema: str = _DEFAULT_DATA_SCHEMA,
) -> dict:
    root = root.resolve()
    note_action = f'{ws_ns}#review.note'
    config = mapping(local_path(root, 'workbench.yaml'), yaml_format=True)
    series_map = config.get('series') or {}
    selected_series = value.get('series_id')
    selected_episode = value.get('episode_id')
    if selected_episode and not selected_series:
        raise ContractError('选择集号时同时指定系列')
    if selected_series and selected_series not in series_map:
        raise ContractError('所选系列未登记')
    items = []
    diagnostics = []
    for sid, series in series_map.items():
        if selected_series and sid != selected_series:
            continue
        episodes = series.get('episodes') or {}
        if selected_episode and selected_episode not in episodes:
            raise ContractError('所选集号未登记')
        for eid, spec in episodes.items():
            if selected_episode and eid != selected_episode:
                continue
            try:
                row = episode(root, sid, eid, series, spec, note_action=note_action)
                if value.get('request_id'):
                    request_id = identifier(value['request_id'])
                    saved = next((note for note in row['review_notes'] if note.get('request_id') == request_id), None)
                    row['requested_note'] = {'status': 'recorded', 'note': saved} if saved else {'status': 'not_found', 'request_id': request_id}
                if value.get('shot_id'):
                    if not selected_episode:
                        raise ContractError('定位镜头时先选择系列与集号')
                    shot = next((s for s in row['shots'] if s['id'] == value['shot_id']), None)
                    if not shot:
                        raise ContractError('所选镜头不在当前 Score 中')
                    row['selected_shot'] = shot
                    row['actions'][0]['input']['shot_id'] = shot['id']
                    if row['media']:
                        row['media'].update(start=shot['start'], end=shot['end'])
                items.append(row)
            except (ValueError, OSError, TypeError) as exc:
                if selected_episode:
                    raise
                diagnostics.append({'series_id': sid, 'episode_id': eid, 'message': str(exc)})
    return {
        'state': 'ready',
        'input_schema': INPUT_SCHEMA,
        'data': {
            'schema': data_schema,
            'view': view,
            'items': items,
            'diagnostics': diagnostics,
            'command_inputs': {note_action: {'input_schema': NOTE_SCHEMA}},
            'workspace_ref': str(root),
            'domain_quality_approved': False,
        },
    }


def record_note(
    root: Path,
    value: dict,
    *,
    ws_ns: str = _DEFAULT_WS_NS,
    note_schema: str = _DEFAULT_NOTE_SCHEMA,
) -> dict:
    text = value.get('note')
    if not isinstance(text, str) or not text.strip() or len(text) > 20000:
        raise ContractError('审看意见必须为 1–20000 字符')
    request_id = identifier(value.get('request_id'))
    for key in ('series_id', 'episode_id'):
        identifier(value.get(key))
    selection = {key: value[key] for key in ('series_id', 'episode_id')}
    row = read_workspace(root, selection, 'media', ws_ns=ws_ns)['data']['items'][0]
    project = Path(row['project_ref']).parent
    notes_dir = local_path(root, str(project / 'qa/miniapp-notes'), exists=False)
    target = notes_dir / f'{request_id}.json'
    identity_keys = ('series_id', 'episode_id', 'shot_id', 'revision', 'request_id', 'note')
    identity = {key: value.get(key, '') for key in identity_keys}
    if target.is_file() or target.is_symlink():
        return note_result(target, read_note(target, identity), ws_ns=ws_ns)
    if value.get('revision') != row['revision']:
        raise ContractError('当前工程或候选已变化；刷新后针对当前版本记录意见')
    if value.get('shot_id'):
        shot = next((item for item in row['shots'] if item['id'] == value['shot_id']), None)
        if not shot:
            raise ContractError('所选镜头不在当前 Score 中')
        row['selected_shot'] = shot
        if row['media']:
            row['media'].update(start=shot['start'], end=shot['end'])
    record = {
        'schema': note_schema,
        **identity,
        'project_ref': row['project_ref'],
        'media': row['media'],
        'shot': row.get('selected_shot'),
        'domain_quality_approved': False,
        'handoff_stage': 'visual-review',
    }
    from datetime import datetime, timezone
    record['recorded_at'] = datetime.now(timezone.utc).isoformat()
    return note_result(target, write_note(target, record, identity), ws_ns=ws_ns)


def note_result(target: Path, saved: dict, *, ws_ns: str = _DEFAULT_WS_NS) -> dict:
    return {
        'state': 'ready',
        'result': {
            'status': 'recorded',
            'artifact_ref': str(target),
            'note': saved,
            'readback': {
                'data_ref': f'{ws_ns}#status',
                'input': {key: saved[key] for key in ('series_id', 'episode_id', 'request_id')},
            },
        },
    }


def read_request() -> dict:
    if opl_helpers is not None:
        return opl_helpers.read_stdin_json()
    raw = sys.stdin.read().strip()
    request = json.loads(raw) if raw else {}
    if not isinstance(request, dict):
        raise ContractError('请求必须是 JSON 对象')
    return request


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else None
    execute = command == 'note'
    active_pkg = PACKAGE_ID
    ws_ns = _DEFAULT_WS_NS
    data_schema = _DEFAULT_DATA_SCHEMA
    note_schema = _DEFAULT_NOTE_SCHEMA
    ref = f'{ws_ns}#review.note' if execute else None
    try:
        request = read_request()
        active_pkg, ws_ns, data_schema, note_schema = _resolve_active_identity(request)
        note_action = f'{ws_ns}#review.note'
        if execute and ref is not None:
            ref = note_action
        if command is None and 'operation' in request:
            operation = request['operation']
            execute = operation == 'execute'
            ref = request.get('ref') or request.get('action_id')
            value = request.get('input', request.get('payload'))
            if not isinstance(value, dict):
                raise ContractError('请求输入必须是 JSON 对象')
            if execute and ref == note_action:
                command = 'note'
            elif operation == 'read':
                command = {
                    f'{ws_ns}#status': 'status',
                    f'{ws_ns}#media': 'media',
                }.get(ref)
        else:
            command = command or 'status'
            value = request
        expected_pkg = _v4_cfg_get('expected_package_id', '').strip()
        if expected_pkg and request.get('package_id') not in (None, expected_pkg):
            raise ContractError(f'请求的软件包标识与 {expected_pkg} 不一致')
        if request.get('package_id') not in (None, active_pkg):
            raise ContractError(f'请求的软件包标识与 {active_pkg} 不一致')
        if command not in ('status', 'media', 'note'):
            raise ContractError('未知 Mini App 操作')

        root = resolve_workspace_root()
        result = (
            record_note(root, value, ws_ns=ws_ns, note_schema=note_schema)
            if command == 'note'
            else read_workspace(root, value, command, ws_ns=ws_ns, data_schema=data_schema)
        )
        if opl_helpers is not None and command != 'note':
            result = {**opl_helpers.ready_envelope(package_id=active_pkg, data=result['data']), **result}
    except (ValueError, OSError, TypeError, KeyError, *YAML_ERRORS) as exc:
        result = {'state': 'unavailable', 'reason': str(exc), 'error': {'message': str(exc)}}
        if opl_helpers is not None:
            result = {**result, **opl_helpers.unavailable_envelope(package_id=active_pkg, reason=str(exc))}

    if execute:
        envelope = {
            'schema_version': 'opl-package-app-contribution-response.v1',
            'package_id': active_pkg,
            'operation': 'execute',
            'ref': ref,
            'ok': result['state'] == 'ready',
        }
        if envelope['ok']:
            result = {**envelope, 'result': result['result']} if command == 'note' and len(sys.argv) == 1 else result
        else:
            result = {**envelope, 'error': result['error']}

    if opl_helpers is not None:
        opl_helpers.write_json_stdout(result)
    else:
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
