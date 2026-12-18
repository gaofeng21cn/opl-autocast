#!/usr/bin/env python3
"""OPL AutoCast workspace preparation, read-only inspection and deterministic preflight.

Preparation ensures the external media dependency. Inspection and preflight do not approve media quality, medical claims or publication.
"""
from __future__ import annotations
import argparse
import json
import math
import subprocess
import sys
from pathlib import Path


class ContractError(ValueError):
    pass


def local_path(root: Path, ref: str, *, exists: bool = True) -> Path:
    if not isinstance(ref, str) or not ref.strip():
        raise ContractError('文件引用必须为非空字符串')
    path = (root / ref).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ContractError('文件引用越出工作区')
    if exists and not path.is_file():
        raise ContractError(f'缺少文件：{ref}')
    return path


def _fallback_minimal_yaml(raw: str) -> dict:
    try:
        return json.loads(raw)
    except Exception:
        pass
    out: dict = {}
    for ln in raw.splitlines():
        s = ln.strip()
        if not s or s.startswith('#'):
            continue
        if ':' in s and not ln.startswith((' ', '\t')):
            k, v = s.split(':', 1)
            v = v.strip()
            if v in ('{}', ''):
                out[k.strip()] = {}
            elif v == '[]':
                out[k.strip()] = []
            else:
                out[k.strip()] = v.strip('"').strip("'")
    return out


def mapping(path: Path, *, yaml_format: bool = False) -> dict:
    if yaml_format:
        try:
            import yaml
            data = yaml.safe_load(path.read_text(encoding='utf-8'))
        except ImportError:
            data = _fallback_minimal_yaml(path.read_text(encoding='utf-8'))
    else:
        data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ContractError(f'期望对象：{path.name}')
    return data


def prepare_workspace(root: Path) -> dict:
    """Ensure the external media dependency before active MAC work, without replacing user data."""
    config = mapping(local_path(root, 'workbench.yaml'), yaml_format=True)
    if config.get('schema') not in {'general_video_workbench/v2', 'medical_video_workbench/v2'}:
        raise ContractError('不支持的 workbench schema')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'workbench/scripts'))
    from media_asset_library import ensure
    return {'schema': 'opl_autocast_workspace_preparation/v1', 'read_only': False,
            'workspace_root': str(root), 'asset_library': ensure(root),
            'blocks_production': False}


def inspect_workspace(root: Path) -> dict:
    bundle = Path(__file__).resolve().parents[1] / 'workbench/scripts'
    sys.path.insert(0, str(bundle))
    try:
        from workspace_layout import status as layout_status
        layout = layout_status(root)
    except Exception as exc:  # Older copied workspaces remain inspectable.
        layout = {'state': 'unknown', 'repairable': True, 'error': str(exc)}
    config = mapping(local_path(root, 'workbench.yaml'), yaml_format=True)
    if config.get('schema') not in {'general_video_workbench/v2', 'medical_video_workbench/v2'}:
        raise ContractError('不支持的 workbench schema')
    profiles = config.get('active_profiles', {})
    profile_readback = {}
    for key in ('author', 'media_backends'):
        ref = profiles.get(key)
        local_path(root, ref)
        # Deliberately do not serialize profile body: it may contain secrets/endpoints.
        profile_readback[key] = {'ref': ref, 'exists': True}
    series = []
    for sid, item in config.get('series', {}).items():
        locations = {}
        for key in ('release_catalog', 'technical_qa', 'production_root', 'publish_root'):
            ref = item.get(key)
            if ref:
                p = local_path(root, ref, exists=False)
                locations[key] = {'ref': ref, 'exists': p.exists()}
        series.append({'series_id': sid, 'declared_status': item.get('status'), 'episode_count': item.get('episode_count'), 'locations': locations, 'projects': item.get('episodes', {})})
    scripts = {name: (root/'scripts'/name).is_file() for name in ('media_backend.py','workbench_config.py','build_release_packages.py','build_keyframe_library.py','init_workbench.py','workspace_layout.py')}
    from media_asset_library import report as asset_status
    return {'asset_library': asset_status(root), 'schema': 'med_autocast_workspace_inspection/v1', 'read_only': True,
            'workspace_root': str(root.resolve()), 'profiles': profile_readback, 'series': series,
            'workspace_layout': layout,
            'workbench_entrypoints': scripts,
            'keyframe_catalog_exists': (root/'assets/keyframes/catalog.json').is_file(),
            'animation_catalog_exists': (root/'assets/paper-theatre/catalog.json').is_file(),
            'production_ready': None, 'note': '仅配置与路径回读，未调用后端或批准任何媒体'}


def project_knowledge_locator(root: Path, series_id: str, episode_id: str) -> dict:
    """Resolve one native episode against the Framework-owned project inventory."""
    root = root.resolve()
    config = mapping(local_path(root, 'workbench.yaml'), yaml_format=True)
    if config.get('schema') not in {'general_video_workbench/v2', 'medical_video_workbench/v2'}:
        raise ContractError('不支持的 workbench schema')
    spec = config.get('series', {}).get(series_id, {}).get('episodes', {}).get(episode_id)
    if not isinstance(spec, dict):
        raise ContractError('单集未在 workbench.yaml 登记')
    project = local_path(root, spec.get('project'), exists=False)
    if project == root or not project.is_dir():
        raise ContractError('单集工程必须是工作区内独立目录')
    entry = local_path(project, spec.get('entry', 'project.json'))
    native = mapping(entry)
    if native.get('series_id') != series_id or native.get('episode_id') != episode_id:
        raise ContractError('登记工程与系列/集号不一致')
    result = {'schema': 'med_autocast_project_knowledge_locator/v1', 'read_only': True,
              'workspace_root': str(root), 'series_id': series_id, 'episode_id': episode_id,
              'project_root': str(project), 'native_registration_ref': 'workbench.yaml',
              'project_ref': str(entry), 'inventory_ref': 'workspace_index.json',
              'project_id': None, 'knowledge_project_args': [],
              'status': 'missing', 'quality_debt': ['project_knowledge_inventory_registration_missing']}
    index_path = local_path(root, 'workspace_index.json', exists=False)
    if not index_path.is_file():
        return result
    projects = mapping(index_path).get('projects')
    if not isinstance(projects, list):
        raise ContractError('正式项目 inventory 缺少 projects 数组')
    matches = []
    ids = set()
    for row in projects:
        if not isinstance(row, dict) or not isinstance(row.get('project_id'), str) or not row['project_id'].strip():
            raise ContractError('正式项目 inventory 包含无效身份')
        if row['project_id'] in ids:
            raise ContractError('正式项目 inventory 包含重复身份')
        ids.add(row['project_id'])
        if local_path(root, row.get('project_root'), exists=False) == project:
            matches.append(row)
    if len(matches) > 1:
        raise ContractError('同一单集目录对应多个正式项目身份')
    if matches:
        result.update(project_id=matches[0]['project_id'], status='ready', quality_debt=[],
                      knowledge_project_args=['--project', str(project)])
    return result


def query_assets(root: Path, category: str | None = None, series: str | None = None) -> dict:
    catalog = mapping(local_path(root, 'assets/keyframes/catalog.json'))
    if catalog.get('schema') != 'medical_keyframe_library/v1':
        raise ContractError('不支持的关键帧 catalog schema')
    if category is not None and category not in catalog.get('categories', {}):
        raise ContractError('未知关键帧类别')
    if series is not None and series not in catalog.get('series', {}):
        raise ContractError('未知关键帧系列')
    base = local_path(root, catalog.get('asset_base', 'assets/keyframes'), exists=False)
    seen = set()
    assets = []
    for item in catalog.get('assets', []):
        aid = item.get('id')
        if not isinstance(aid,str) or not aid or aid in seen:
            raise ContractError('关键帧 ID 缺失或重复')
        seen.add(aid)
        if category and item.get('category') != category:
            continue
        if series and item.get('series_id') != series:
            continue
        file = local_path(base, item.get('file'))
        if item.get('admission', {}).get('decision') != 'reference_library_only':
            continue
        related_review = item.get('related_video_review') or {}
        video = related_review.get('snapshot') or {}
        assets.append({'id': aid, 'title': item.get('title'), 'category': item.get('category'),
                       'series_id': item.get('series_id'), 'file': str(file),
                       'purpose': item.get('purpose'), 'reuse_notes': item.get('reuse_notes', []),
                       'static_reference_only': True, 'related_video_rejected': video.get('accepted') is False,
                       'related_video_usable_range': None if video.get('accepted') is False else video.get('usable_range'),
                       'review_ref': related_review.get('path')})
    return {'schema': 'med_autocast_asset_query/v1', 'read_only': True, 'count': len(assets), 'assets': assets,
            'note': '仅静态参考检索；真实复用前看图和审核医学细节、人物及关联动态'}


def query_animation_assets(root: Path, query=None, kind=None, scope=None) -> dict:
    bundle = Path(__file__).resolve().parents[1] / 'workbench/scripts'
    sys.path.insert(0, str(bundle))
    from animation_library import run
    result = run(argparse.Namespace(workspace=root, query=query, kind=kind, scope=scope))
    return {**result, 'schema': 'med_autocast_asset_query/v1', 'library': 'animation',
            'read_only': True, 'note': '持久素材与工程发现结果分开标记；复用仍需按新镜头审看'}


def query_external_assets(root: Path, query=None, kind=None, scope=None, series=None, **facets) -> dict:
    """Discover the installed companion without downloading during a read-only query."""
    bundle = Path(__file__).resolve().parents[1] / 'workbench/scripts'
    sys.path.insert(0, str(bundle))
    from media_asset_library import query as external_query
    return external_query(root, text=query, kind=kind, scope=scope, series=series, **facets)


def query_animation_reference(root: Path, query=None, series=None, **facets) -> dict:
    """Return ranked executable animation starting points as a read-only brief."""
    bundle = Path(__file__).resolve().parents[1] / 'workbench/scripts'
    sys.path.insert(0, str(bundle))
    from media_asset_library import animation_reference
    return animation_reference(root, text=query, series=series, **facets)


def interval(value) -> tuple[float,float]:
    if not isinstance(value,list) or len(value)!=2:
        raise ContractError('区间必须为 [start,end]')
    if any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) for x in value):
        raise ContractError('区间必须为有限数字')
    start,end=value
    if start<0 or end<=start:
        raise ContractError('区间必须满足 0 <= start < end')
    return start,end


def ids(values, label):
    if not isinstance(values,list) or not values or any(not isinstance(v,str) or not v for v in values):
        raise ContractError(f'{label}必须为非空字符串列表')
    if len(values)!=len(set(values)):
        raise ContractError(f'{label}存在重复集号')
    return values


REVIEW_GATES=('technical','visual','continuous_motion','listening','medical')


def preflight(root: Path, delivery_ref: str, current_ref: str, review_ref: str) -> dict:
    delivery=mapping(local_path(root,delivery_ref));current=mapping(local_path(root,current_ref));sources=mapping(local_path(root,review_ref))
    if delivery.get('schema')!='med_autocast_delivery/v1' or current.get('schema')!='med_autocast_current_selection/v1':
        raise ContractError('不支持的交付/当前制作单 schema')
    for key in ('series_id','revision'):
        if not isinstance(current.get(key),str) or not current[key] or delivery.get(key)!=current[key]:
            raise ContractError(f'交付与当前制作单 {key} 不一致')
    expected=ids(current.get('episode_ids'),'当前集号')
    episodes=delivery.get('episodes')
    if not isinstance(episodes,list) or any(not isinstance(e,dict) for e in episodes):
        raise ContractError('episodes 必须为对象列表')
    actual=ids([e.get('episode_id') for e in episodes],'交付集号')
    if set(actual)!=set(expected):
        raise ContractError('交付选集不等于当前期望清单')
    if delivery.get('intent') not in ('review','publication_candidate'):
        raise ContractError('交付 intent 必须为 review 或 publication_candidate')
    debt=[];checked_shots=0
    for episode in episodes:
        eid=episode['episode_id']
        for key in ('master_ref','narration_ref','subtitles_ref'):
            local_path(root,episode.get(key))
        # Bind current authority to exact selected master, not just a revision label.
        expected_master=current.get('master_refs',{}).get(eid)
        if not expected_master or local_path(root,expected_master)!=local_path(root,episode['master_ref']):
            raise ContractError(f'{eid} 母版与当前制作单不符')
        shots=episode.get('shots')
        if not isinstance(shots,list) or not shots:
            raise ContractError(f'{eid} 缺少实际时间轴镜头')
        for shot in shots:
            if not isinstance(shot,dict):raise ContractError('镜头必须为对象')
            source_id=shot.get('source_id');source=sources.get(source_id)
            if not isinstance(source,dict) or source.get('accepted') is not True:
                raise ContractError(f'{eid} 使用未批准或已拒用源：{source_id}')
            begin,end=interval(shot.get('source_range'));lower,upper=interval(source.get('usable_range'))
            if begin<lower or end>upper:raise ContractError(f'{eid} 区间超出已审可用范围：{source_id}')
            source_path=local_path(root,source.get('source_ref'))
            if local_path(root,shot.get('source_ref'))!=source_path:
                raise ContractError(f'{eid} 源 ID 与实际文件不一致')
            checked_shots+=1
        gates=episode.get('reviews',{})
        if not isinstance(gates,dict):raise ContractError('reviews必须为对象')
        for key in REVIEW_GATES:
            record=gates.get(key,{'status':'pending'})
            if not isinstance(record,dict) or record.get('status') not in ('passed','pending','failed','not_applicable'):
                raise ContractError(f'{eid} {key} 状态无效')
            state=record['status']
            if state=='passed':
                local_path(root,record.get('evidence_ref'))
                if record.get('artifact_ref')!=episode['master_ref']:
                    raise ContractError(f'{eid} {key} 审查证据未绑定当前母版')
            elif state=='not_applicable':
                # N/A cannot make the machine treat a missing review as approval.
                if not record.get('reason'):raise ContractError(f'{eid} {key} 不适用缺少理由')
                debt.append(f'{eid}:{key}:not_applicable_needs_owner_review')
            else:debt.append(f'{eid}:{key}:{state}')
    if delivery['intent']=='publication_candidate' and debt:
        raise ContractError('发布候选仍有未完成或未通过的复核')
    return {'schema':'med_autocast_preflight/v1','read_only':True,'status':'passed',
            'series_id':current['series_id'],'revision':current['revision'],'episode_ids':actual,
            'checked_shots':checked_shots,'quality_debt':debt,'domain_quality_approved':False,
            'publication_authorized':False,'uploaded':False,
            'note':'只证明引用、当前性和声明一致；未审查证据内容、审查者权限、真实动态或医学质量'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    for name in ('prepare','inspect','project-knowledge-locator','assets','preflight','tools','preflight-workbench'):
        p=sub.add_parser(name);p.add_argument('--workspace',type=Path,required=True)
        if name=='project-knowledge-locator':
            p.add_argument('--series',required=True);p.add_argument('--episode',required=True)
        if name=='assets':
            p.add_argument('--category');p.add_argument('--series')
            p.add_argument('--library', choices=['keyframes', 'animation', 'external'], default='keyframes')
            p.add_argument('--query');p.add_argument('--kind');p.add_argument('--scope')
            for flag in ('motion-action','story-role','medium','collection','maturity','character-role','pose','topic','system','patient-task'):
                p.add_argument('--'+flag)
            p.add_argument('--limit',type=int)
            p.add_argument('--animation-reference', action='store_true',
                           help='返回动作/代码/分层素材的优先参考清单；只提供下限，保持开放创作')
        if name=='preflight':
            p.add_argument('--delivery',required=True);p.add_argument('--current',required=True);p.add_argument('--source-review',required=True)
        if name=='preflight-workbench':
            p.add_argument('--series',required=True);p.add_argument('--episode',required=True)
            p.add_argument('--plan',required=True);p.add_argument('--master',required=True)
            p.add_argument('--delivery');p.add_argument('--source-review')
            p.add_argument('--allow-root',action='append',default=[])
    a=parser.parse_args()
    try:
        root=a.workspace.resolve()
        if not root.is_dir():raise ContractError('workspace 必须为现有目录')
        if a.command=='prepare':result=prepare_workspace(root)
        elif a.command=='inspect':result=inspect_workspace(root)
        elif a.command=='project-knowledge-locator':result=project_knowledge_locator(root,a.series,a.episode)
        elif a.command=='assets':
            result = (query_animation_assets(root, a.query, a.kind, a.scope) if a.library == 'animation'
                      else (query_animation_reference(root, a.query, a.series,
                           action=a.motion_action, story_role=a.story_role, medium=a.medium,
                           collection=a.collection, limit=a.limit)
                           if a.animation_reference else query_external_assets(root, a.query, a.kind, a.scope, a.series,
                           category=a.category, action=a.motion_action, story_role=a.story_role,
                           medium=a.medium, collection=a.collection, maturity=a.maturity, limit=a.limit,
                           character_role=a.character_role, pose=a.pose,
                           topic=a.topic, system=a.system, patient_task=a.patient_task)) if a.library == 'external'
                      else query_assets(root, a.category, a.series))
        elif a.command=='preflight':result=preflight(root,a.delivery,a.current,a.source_review)
        else:
            from workbench_adapter import tool_inventory, preflight_native
            if a.command=='tools':result=tool_inventory(root)
            else:result=preflight_native(root,a.series,a.episode,a.plan,a.master,a.delivery,a.source_review,a.allow_root)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    except (ValueError,OSError,TypeError,AttributeError,KeyError) as exc:
        print(json.dumps({'status':'blocked','error':str(exc)},ensure_ascii=False));return 2


if __name__=='__main__':raise SystemExit(main())
