"""One resumable manuscript task and one atomic adoption of its complete draft."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime
from time import monotonic

from fastapi import APIRouter, HTTPException, Request
from . import db, documents, provider, rules, security, summary_billing
from .writing_agent.common import digest
from .paper_plan_runtime import whole_adoption as plan_whole_adoption

router = APIRouter()
KIND = 'write_paper'
VERSION = 'whole_paper.v2'
PREPARATION_LIMIT_SECONDS = 3600
_PHASE = ContextVar('whole_paper_phase', default=None)
_WORKFLOW_TIMINGS = ContextVar('whole_paper_timings', default=None)
WORKFLOW_TIMING_STEPS = (
    'input_validation', 'snapshot_validation', 'revision_source_validation',
    'candidate_reconstruction', 'checkpoint_read', 'candidate_provenance_validation',
    'checkpoint_candidate_normalization', 'repository_refresh', 'checkpoint_persistence',
)
SECTION_FIELDS = ('id', 'title', 'kind', 'goal', 'position', 'parent_id',
                  'dependencies', 'target_words', 'current_revision_id')
ROLES = {
    'introduction': '界定研究问题、背景、意义和本文范围，不提前虚构结果。',
    'literature': '对照现有文献的方法、条件与局限，说明本文切入点，保留引用。',
    'requirements': '据项目文档分析角色、场景、需求与约束，区分需求和已实现能力。',
    'methods': '解释研究方法、选择依据、过程与适用条件。',
    'system_design': '依据项目文档总体架构、模块和数据关系，解释设计取舍。',
    'implementation': '据系统源代码解释关键实现，静态代码不能证明运行、测试或部署效果。',
    'results': '仅据真实实验或测试记录报告结果，说明过程、指标、条件与局限。',
    'conclusion': '回应研究问题，对照本次正文归纳成果、限制和后续工作。',
    'abstract': '在正文与结论完成后概括问题、方法和有依据的结果，保留缺口与限定。',
    'abstract_en': '仅翻译本次中文摘要，保持数字、术语、否定、限定与关键词一致。',
}


def writing_plan(sections, pid=None):
    from . import writing_ops, writing_brief
    params = writing_ops.params_for(pid, 'whole_paper') if pid else {}
    rows = []
    for s in sections:
        points = writing_brief.goal_points(s.get('goal', ''), s['kind'])
        plan = writing_ops.paragraph_plan(s['target_words'], s['kind'], params,
                                         purposes=[point['text'] for point in points])
        rows.append({'section_id': s['id'], 'title': s['title'], 'goal': s.get('goal', ''),
                     'role': ROLES.get(s['kind'], '围绕研究问题完成本节任务，保持证据范围和章节分工。'),
                     'dependencies': db.loads(s.get('dependencies'), []), 'target_words': s['target_words'],
                     'paragraphs': plan['count'],
                     'paragraph_plan_advisory': plan['advisory'],
                     'paragraph_plan': [{'purpose': row['purpose'], 'target_words': row['target_words']} for row in plan['paragraphs']]})
    return rows


def active_sections(pid):
    return db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived' ORDER BY position,id", (pid,))


def _static_state(pid):
    project = security.require_project(pid)
    sections = active_sections(pid)
    from .paper_plans import head as plan_head
    plan=plan_head(pid)
    return {**({'paper_plan_revision':plan['revision_id']} if plan else {}),'rule_package_id': project['rule_package_id'], 'outline_revision': project['outline_revision'],
            'brief': db.loads(project['brief'], {}), 'title': project['title'],
            'sections': [{k: s[k] for k in SECTION_FIELDS} for s in sections],
            'locks': db.rows('SELECT l.* FROM locks l JOIN sections s ON s.id=l.section_id WHERE s.project_id=? ORDER BY l.section_id,l.node_id', (pid,)),
            'terminology': db.rows('SELECT zh,en FROM terms WHERE project_id=? ORDER BY zh,en', (pid,))}


def frozen_state(pid):
    from .writing_live import versions
    value={**_static_state(pid),'live_sources':versions(pid),
            'facts':db.rows('SELECT id,revision,statement,status,verification,source_ids,artifact_id FROM facts WHERE project_id=? ORDER BY id',(pid,)),
            'references':db.rows('SELECT id,revision,metadata,file_id FROM bibliography WHERE project_id=? ORDER BY id',(pid,))}
    from .paper_budget import current as current_budget
    from .citation_sources import head as citation_head,version as citation_version
    rid=citation_head(pid)['revision_id']
    if rid:
        value['citation_plan']={'id':rid,'claims':[{k:c[k] for k in ('id','section_id','evidence_type','required','status')} for c in citation_version(pid,rid)['claims'].values()]}
    value['paper_budget']=current_budget(pid) if security.require_project(pid).get('current_budget_revision_id') else None
    return value


def config_for(route,pid=None):
    from . import model_routing
    if route not in ('primary', 'gpt'):
        raise HTTPException(422, '请选择有效的写作接口')
    cfg = model_routing.config() if route == 'gpt' else provider.config()
    key = security.get_key(model_routing.PROFILE) if route == 'gpt' else provider.get_key()
    if pid:
        from .expense_evidence import resolve_config
        return resolve_config(pid,cfg,key),key
    return summary_billing.priced_config(cfg, key), key


def generation_order(sections):
    from .completion import validate_outline
    from .abstract_translation import chinese_abstract
    validate_outline(sections)
    by_id = {s['id']: s for s in sections}
    deps = {s['id']: set(db.loads(s['dependencies'], [])) for s in sections}
    for s in sections:
        if s['kind'] == 'abstract_en':
            deps[s['id']].add(chinese_abstract(s['project_id'], s)['id'])
    priorities = {'conclusion': 1, 'abstract': 2, 'abstract_en': 3}
    pending = set(by_id)
    result = []
    while pending:
        ready = [by_id[sid] for sid in pending if not deps[sid].intersection(pending)]
        if not ready:
            raise HTTPException(422, '章节依赖无法形成完整写作顺序，请先解除循环依赖')
        current = min(ready, key=lambda s: (priorities.get(s['kind'], 0), s['position'], s['id']))
        result.append(current)
        pending.remove(current['id'])
    return result


@db.read_session()
def preflight(pid, route='primary', *, manuscript_revision=None, delivery_mode='standard', independent_regeneration=False):
    from .paper_delivery_policy import mode
    mode(delivery_mode)
    project = security.require_project(pid)
    sections = active_sections(pid)
    blockers = []
    warnings = []
    from .paper_plans import current as current_plan,validate_current
    plan=current_plan(pid)
    if not plan and db.setting('paper_plan_required:'+pid,False):blockers.append('请先完成并采用全文写作方案')
    if plan:
        try:validate_current(pid)
        except HTTPException as error:blockers.append(str(error.detail))
    cfg, key = config_for(route,pid)
    connection_admission=None
    if delivery_mode=='one_day' and key:
        from .provider_health import delivery_admission
        connection_admission=delivery_admission(cfg,key)
        if not connection_admission['can_send']:
            blockers.append('当前连接近期连续违反请求输出或思考限制，请修复连接或选择已批准的可用连接')
        elif connection_admission['state']=='unverified_load':
            warnings.append('当前连接尚无近期相似负载的完成记录，一天模式的完成时间需由实际运行验证。')
    if not sections:
        blockers.append('请先建立论文提纲，整篇任务会自动完成提纲中的全部章节')
    if len(sections) > 100:
        blockers.append('整篇任务最多包含100个章节，请先整理提纲')
    if not key or not cfg.get('model') or cfg.get('enabled') is False:
        blockers.append('请先配置所选模型接口与密钥')
    if key:
        from .expense_evidence import preflight as expense_preflight
        try:expense_preflight(pid,cfg,key,manuscript_revision=manuscript_revision)
        except summary_billing.BudgetExceeded as error:blockers.append(str(error))
    package = db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?', (project['rule_package_id'], pid))
    if not package:
        blockers.append('请先发布本项目的论文规则包')
    order = []
    if sections:
        try:
            order = generation_order(sections)
        except HTTPException as error:
            blockers.append(str(error.detail))
    derived_sources=[]
    if not independent_regeneration:
        from .writing_agent.provenance import revision_permissions
        for section in sections:
            rid=section['current_revision_id']
            if not rid:continue
            item={'section_id':section['id'],'revision_id':rid,'status':'ready'}
            try:revision_permissions(pid,rid)
            except HTTPException as error:
                detail=error.detail
                message=detail.get('message','原始来源访问受阻') if isinstance(detail,dict) else str(detail)
                item.update(status='blocked',reason=detail)
                blockers.append('“'+section['title']+'”的现有正文来源检查未通过：'+message)
            derived_sources.append(item)
    for s in sections:
        operation = 'translate' if s['kind'] == 'abstract_en' else 'generate'
        if package and not any(r['category'] != 'format' for r in rules.applicable(package, s, operation)):
            blockers.append(f'“{s["title"]}”没有适用的内容规则')
        if s['kind'] == 'abstract_en' and db.one('SELECT node_id FROM locks WHERE section_id=?', (s['id'],)):
            blockers.append(f'“{s["title"]}”含锁定段落，请先处理后再整体生成')
    try:
        reservation, _ = summary_billing.request_reservation(cfg, '', '')
    except summary_billing.BudgetExceeded as error:
        reservation = float(cfg.get('max_request_cost', 2))
        blockers.append(str(error))
    budget = summary_billing.budget(pid, reservation)
    if not budget['can_call']:
        blockers.append('项目可用预算不足以预留首次请求，请先核对费用或调整预算')
    if not db.one('SELECT id FROM facts WHERE project_id=?', (pid,)) and not any(s['current_revision_id'] for s in sections):
        source=db.one('SELECT target_snapshot_id FROM writing_project_state WHERE project_id=?',(pid,))
        if source and source['target_snapshot_id']:warnings.append('已连接项目代码，可以据当前实现组织内容；尚未登记研究结果与实验数据，涉及性能、测试通过或部署效果的内容仍需真实记录。')
        else:warnings.append('目前没有研究事实和已保存正文，生成结果可能包含【待补证据】。请在项目说明中提供研究问题、方法、已完成成果和验证结果。')
    if any(s['current_revision_id'] for s in sections):
        warnings.append('统一写入会为全部章节保存新草稿版本，已有版本可从历史中恢复；锁定内容继续保留。')
    warnings.append('整篇任务会连续调用模型，按实际请求计费。预算或模型容量不足时保留已完成候选，处理后可继续。')
    latest = db.one("SELECT id,status,result FROM tasks WHERE project_id=? AND kind=? ORDER BY created_at DESC LIMIT 1", (pid, KIND))
    active = db.one("SELECT id FROM tasks WHERE project_id=? AND kind=? AND status IN ('queued','running') ORDER BY created_at DESC,rowid DESC LIMIT 1", (pid, KIND))
    from .project_retrieval_overview import overview as evidence_overview
    evidence_readiness=evidence_overview(pid)
    for chapter in evidence_readiness['sections']:
        if chapter['assessment']['status']=='blocked_access':
            reasons={row['reason'].get('code') if isinstance(row.get('reason'),dict) else None
                     for row in chapter['assessment'].get('blocker') or []}
            if reasons and reasons <= {'SOURCE_REPLACED','EVIDENCE_STALE'}:
                blockers.append('“'+chapter['title']+'”的指定依据已更新或过期，请重新读取并关联当前原文')
            elif reasons and reasons <= {'SOURCE_REPLACED','SOURCE_EXCLUDED','EVIDENCE_STALE'}:
                blockers.append('“'+chapter['title']+'”的指定依据已更新或被排除，请重新核对适用来源')
            else:blockers.append('“'+chapter['title']+'”的明确指定来源访问受阻，请核对依据与权限')
        elif chapter['assessment']['status']=='needs_material':
            warnings.append('“'+chapter['title']+'”需要补充适用依据；具体缺口见章节证据预检。')
    return {'can_start': not blockers, 'blockers': blockers, 'warnings': warnings,
            'active_task_id': active['id'] if active else None,
            'evidence_preflight':evidence_readiness,'derived_sources_preflight':derived_sources,
            'delivery_mode':delivery_mode,
            'connection_admission':connection_admission,
            'outline_revision': project['outline_revision'],
            'section_versions': {s['id']: s['current_revision_id'] for s in sections},
            'sections': [{'id': s['id'], 'title': s['title'], 'kind': s['kind'], 'target_words': s['target_words'],
                          'has_content': bool(s['current_revision_id'])} for s in sections],
            'generation_order': [s['id'] for s in order],
            'writing_plan': writing_plan(sections, pid),
            'target_words': sum(s['target_words'] for s in sections if s['kind'] != 'abstract_en'),
            'paper_budget': __import__('app.paper_budget', fromlist=['current']).current(pid),
            'budget': {**budget, 'currency': cfg.get('currency', 'USD')},
            'latest_task_id': latest['id'] if latest and not db.loads(latest['result'], {}).get('adoption') else None}


@router.get('/projects/{pid}/paper-writing/preflight')
def preview(pid: str, provider_profile: str = 'primary', delivery_mode: str = 'standard', independent_regeneration: bool = False):
    return preflight(pid, provider_profile,delivery_mode=delivery_mode,independent_regeneration=independent_regeneration)


@router.post('/projects/{pid}/paper-writing')
def start(pid: str, body: dict, request: Request):
    from . import tasks
    security.require_project(pid)
    instruction = body.get('instruction', '')
    if not isinstance(instruction, str) or len(instruction) > 20000:
        raise HTTPException(422, '整篇写作要求最多20000字')
    route = body.get('provider_profile', 'primary')
    from .paper_delivery_policy import mode
    delivery_mode=mode(body.get('delivery_mode','standard'))
    force_new=body.get('force_new_generation',False)
    if type(force_new) is not bool:raise HTTPException(422,'重新生成开关必须是布尔值')
    independent_regeneration=body.get('independent_regeneration',False)
    if type(independent_regeneration) is not bool:raise HTTPException(422,'独立重新生成开关必须是布尔值')
    force_new=force_new or independent_regeneration
    from .paper_plan_runtime import bind_payload
    plan_binding=bind_payload(pid,KIND,{'independent_regeneration':independent_regeneration})
    signature = digest({'paper_plan_revision':plan_binding.get('paper_plan_revision'),'instruction': instruction, 'provider_profile': route,
                        'budget_limit': body.get('budget_limit'), 'outline_revision': body.get('outline_revision'),
                        'section_versions': body.get('section_versions'),
                        'investigation_id': body.get('investigation_id'),
                        'investigation_revision': body.get('investigation_revision'),
                        'independent_regeneration': independent_regeneration})
    if delivery_mode!='standard':signature=digest({'signature':signature,'delivery_mode':delivery_mode})
    if force_new:signature=digest({'signature':signature,'force_new_generation':True})
    key = request.headers.get('idempotency-key')
    if key:
        previous = db.one('SELECT * FROM tasks WHERE project_id=? AND idempotency_key=?', (pid, key))
        if previous:
            if previous['kind'] != KIND or db.loads(previous['payload'], {}).get('request_signature') != signature:
                raise HTTPException(409, '同一请求标识不能用于不同的整篇写作要求')
            return task_response(previous)
    if not force_new:
        from .paper_restart_guard import existing_generation
        previous=existing_generation(pid,body,instruction,route)
        if previous is not None:return previous
    check_options={'delivery_mode':delivery_mode} if delivery_mode!='standard' else {}
    if independent_regeneration:check_options['independent_regeneration']=True
    from .outline_binding import projection
    author=projection(pid,True)
    check = preflight(pid, route,**check_options)
    if not check['can_start']:
        raise HTTPException(422, {'code': 'PAPER_NOT_READY', 'message': '；'.join(check['blockers'])})
    cap = body.get('budget_limit', check['budget']['available'])
    if not summary_billing.finite(cap) or cap <= 0 or cap > check['budget']['available'] + 1e-9:
        raise HTTPException(422, '整篇任务预算必须为正数，且不能超过项目可用预算')
    with db.transaction():
        snapshot = frozen_state(pid)
        if body.get('outline_revision') != snapshot['outline_revision'] or body.get('section_versions') != {s['id']: s['current_revision_id'] for s in snapshot['sections']}:
            raise HTTPException(409, '论文提纲或正文已变化，请刷新整篇写作预览')
        # A competing start may have completed or failed while preflight was
        # running. Repeat the checkpoint lookup under the enqueue transaction.
        if not force_new:
            previous=existing_generation(pid,body,instruction,route)
            if previous is not None:return previous
        existing = db.one("SELECT * FROM tasks WHERE project_id=? AND kind=? AND status IN ('queued','running') LIMIT 1", (pid, KIND))
        if existing:
            if not force_new and db.loads(existing['payload'], {}).get('instruction') == instruction and db.loads(existing['payload'], {}).get('provider_profile') == route and db.loads(existing['payload'], {}).get('investigation_id') == body.get('investigation_id'):
                return task_response(existing)
            raise HTTPException(409, '已有整篇写作任务正在执行，请先查看或取消该任务')
        payload = {'instruction': instruction, 'provider_profile': route, 'budget_limit': cap,
                   'snapshot': snapshot, 'snapshot_hash': digest(snapshot), 'generation_order': check['generation_order'],
                   'writing_plan': check['writing_plan'],
                   **{k:v for k,v in plan_binding.items() if k.startswith('paper_plan_')},
                   'request_signature': signature}
        if force_new:payload['force_new_generation']=True
        if independent_regeneration:
            payload['independent_regeneration']=True
            payload['force_project_understanding']=True
        if delivery_mode!='standard':payload['delivery_mode']=delivery_mode
        if body.get('investigation_id') is not None:
            payload.update(investigation_id=body['investigation_id'], investigation_revision=body.get('investigation_revision'))
        if author:
            payload.update(outline_revision_id=author['id'],requirement_snapshot_id=author['requirement_snapshot_id'],outline_basis_hash=author['content_hash'])
            payload['request_signature']=digest({'base':payload['request_signature'],'outline':author['id']})
        payload['whole_paper_review_profile_id']=review_profile(pid,route)
        if force_new:payload['force_new_generation']=True
        from .memory_store import enqueue_author_task
        task = enqueue_author_task(pid, KIND, payload, request.headers.get('idempotency-key'))
        if author:
            from .outline_execution import freeze
            freeze(task,payload)
        if force_new:db.audit(pid,'whole_paper_explicit_new_generation',{'task_id':task['id']})
    return task_response(task)


def task_response(task):
    from .writing_quality_protocols import payload as quality_payload
    frozen=quality_payload(task)
    from .paper_recovery import stop_reason
    return {**task, 'stop_reason':stop_reason(task.get('error')) if task.get('error') else None, 'payload': db.loads(task.get('payload'), {}), 'result': db.loads(task.get('result'), {}),
            'quality_protocols':{key:frozen.get(key,default) for key,default in (
                ('verification_scope_version','legacy_full'),('revision_protocol_version','full_candidate'))},
            'resume_requires_ack': bool(uncheckpointed_runs(task)) if task.get('status') not in ('queued','running','succeeded') else False}


def review_profile(pid,route='primary'):
    from .writing_agent import profiles
    if route=='gpt':return profiles.create(pid,{'role':'verify','configuration':{'route':'gpt','max_output_tokens':6144}})['id']
    return profiles.current_verifier(pid,profiles.current_default(pid),6144)['id']


def require_task(pid, tid):
    security.require_project(pid)
    task = db.one('SELECT * FROM tasks WHERE id=? AND project_id=? AND kind=?', (tid, pid, KIND))
    if not task:
        raise HTTPException(404, '整篇写作任务不存在')
    return task


def validate_snapshot(task):
    payload=db.loads(task['payload'],{})
    expected=payload.get('snapshot') or {}
    volatile={'live_sources','facts','references','citation_plan','paper_budget'}
    expected_static={k:v for k,v in expected.items() if k not in volatile}
    frozen=db.one('SELECT * FROM writing_execution_snapshots WHERE task_id=? AND project_id=?',(task['id'],task['project_id']))
    if frozen:
        data=db.loads(frozen['frozen_json'],{})
        if data.get('outline_revision_id'):
            if data.get('input_hash')!=frozen['input_hash'] or data.get('snapshot_hash')!=payload.get('snapshot_hash'):
                raise HTTPException(409,{'code':'EXECUTION_FROZEN_VERSION','message':'写作冻结快照校验失败'})
            if data.get('outline_revision_id')!=payload.get('outline_revision_id') or data.get('plan_revision_id')!=payload.get('paper_plan_revision'):
                raise HTTPException(409,{'code':'EXECUTION_FROZEN_VERSION','message':'任务输入与冻结目录、计划版本不一致'})
            from .paper_plans import get
            plan=get(task['project_id'],data['plan_revision_id'])
            if plan.get('outline_revision_id')!=data['outline_revision_id']:
                raise HTTPException(409,{'code':'EXECUTION_FROZEN_VERSION','message':'冻结全文方案绑定已经损坏'})
            from .paper_plans import validate_lineage
            validate_lineage(task['project_id'],plan['lineage'],remote=True,independent=payload.get('independent_regeneration') is True)
            return
    current=_static_state(task['project_id'])
    current_static={k:v for k,v in current.items() if k not in volatile}
    previous=(expected.get('paper_budget') or {}).get('budget') or {}
    if previous.get('status')=='confirmed' and previous['id']!=security.require_project(task['project_id']).get('current_budget_revision_id'):
        from .writing_task_context import frozen_budget
        for row in current_static['sections']:
            row['target_words']=frozen_budget(task['project_id'],{'budget_revision_id':previous['id']},row['id'])['section_budget']['target']
    if digest(current_static)!=digest(expected_static):
        changed=[k for k in sorted(current_static.keys()|expected_static.keys()) if digest(current_static.get(k))!=digest(expected_static.get(k))]
        raise HTTPException(409,{'code':'PAPER_INPUT_CHANGED','message':'论文提纲、正文、规则或研究范围已变化（'+','.join(changed)+'），任务候选仍保留，请按当前版本重新规划。','changed_inputs':changed})


def validate_item(pid, item, task=None):
    from .paper_plan_runtime import validate_manifest,validate_coverage
    frozen_plan=None
    if task:
        snap=db.one('SELECT frozen_json FROM writing_execution_snapshots WHERE task_id=? AND project_id=?',(task['id'],pid))
        frozen_data=db.loads((snap or {}).get('frozen_json'),{})
        frozen_plan=frozen_data.get('plan_revision_id') if frozen_data.get('outline_revision_id') else None
    validate_manifest(pid,item.get('manifest',{}),remote=True,frozen_plan_revision=frozen_plan)
    if item.get('delivery_review',{}).get('status') not in ('pending','incomplete'):
        validate_coverage(pid,item.get('document',{}),item.get('manifest',{}),strict=False,frozen_plan_revision=frozen_plan)
    from .writing_agent.impact import check_manifest
    from .knowledge_service import source_is_excluded
    from .knowledge_units import get as get_unit
    from .document_reading import context as reading_context
    if not item.get('document') or documents.plain(item['document']) != item.get('text'):
        raise HTTPException(409, '候选文档与用于衔接的正文文本不一致，请重新生成')
    manifest = item.get('manifest', {})
    for fid in manifest.get('file_ids', []):
        if not security.file_allows_remote(fid, pid):
            raise HTTPException(409, '整篇候选所用资料权限已变化')
    if manifest.get('evidence_bundle'):
        from .writing_retrieval import validate as validate_bundle
        validate_bundle(pid,manifest['evidence_bundle'],remote=True)
    if manifest.get('writing_state') and check_manifest(pid, {k:v for k,v in manifest['writing_state'].items() if not frozen_plan or k!='paper_plan'}):
        raise HTTPException(409, '整篇候选所用正文或依据版本已变化')
    if any(source_is_excluded(pid, sid) for sid in manifest.get('source_ids', [])):
        raise HTTPException(409, '整篇候选所用来源已被排除')
    for uid, version in manifest.get('knowledge_unit_versions', {}).items():
        if get_unit(pid, uid, remote=True)['content_hash'] != version:
            raise HTTPException(409, '整篇候选所用原文单元已变化')
    for identity, version in manifest.get('document_reading_versions', {}).items():
        if reading_context(pid, identity, remote=True)['version'] != version:
            raise HTTPException(409, '整篇候选所用阅读范围已变化')
    if manifest.get('knowledge_refs'):
        from .knowledge_lineage import validate_refs
        validate_refs(pid, manifest['knowledge_refs'], remote=True)


def _workflow_timing_steps(output):
    timings = (output or {}).get('workflow_timings') or {}
    stored = timings.get('steps', {}) if isinstance(timings, dict) else {}
    steps = {}
    for name in WORKFLOW_TIMING_STEPS:
        entry = stored.get(name, {}) if isinstance(stored, dict) else {}
        try:
            calls = max(0, int(entry.get('calls', 0)))
            failures = max(0, int(entry.get('failures', 0)))
            total = max(0.0, float(entry.get('total_seconds', 0.0)))
            maximum = max(0.0, float(entry.get('max_seconds', 0.0)))
        except (AttributeError, TypeError, ValueError, OverflowError):
            calls, failures, total, maximum = 0, 0, 0.0, 0.0
        steps[name] = {'calls': calls, 'failures': failures,
                       'total_seconds': total, 'max_seconds': maximum}
    return steps


def _publish_workflow_timings(output, state):
    output['workflow_timings'] = {
        'schema': 'paper_workflow_timings.v1',
        'steps': {name: {**entry,
                         'total_seconds': round(entry['total_seconds'], 6),
                         'max_seconds': round(entry['max_seconds'], 6)}
                  for name, entry in state['steps'].items()},
    }


def _record_workflow_timing(state, name, elapsed, failed):
    entry = state['steps'][name]
    elapsed = max(0.0, elapsed)
    entry['calls'] += 1
    entry['failures'] += int(failed)
    entry['total_seconds'] += elapsed
    entry['max_seconds'] = max(entry['max_seconds'], elapsed)
    if state.get('output') is not None:
        _publish_workflow_timings(state['output'], state)


@contextmanager
def _measure_workflow_step(tid, name):
    state = _WORKFLOW_TIMINGS.get()
    if not state or state['task_id'] != tid:
        yield
        return
    started = monotonic()
    failed = False
    try:
        yield
    except BaseException:
        failed = True
        raise
    finally:
        _record_workflow_timing(state, name, monotonic() - started, failed)


def _persist_failed_workflow_timings(task, state):
    attempt = task.get('attempt')
    if not isinstance(attempt, int):
        return
    try:
        with db.transaction() as connection:
            live = connection.execute('SELECT result,attempt,status FROM tasks WHERE id=?',
                                      (task['id'],)).fetchone()
            if not live or live['attempt'] != attempt or live['status'] != 'running':
                return
            output = db.loads(live['result'], {}) or {}
            _publish_workflow_timings(output, state)
            connection.execute("UPDATE tasks SET result=? WHERE id=? AND attempt=? AND status='running'",
                               (db.dumps(output), task['id'], attempt))
    except Exception:
        # Preserve the original task failure if diagnostics cannot be saved.
        return


def validate_request(task, *, reuse_repository_observation=False, candidate_section_ids=None, checkpoint_output=None):
    from .knowledge_lineage import validation_batch
    from .writing_live import repository_validation_scope
    # Share only read-only checks within this boundary; each subsequent call
    # rechecks permissions, file versions and reading scopes from scratch.
    with _measure_workflow_step(task['id'], 'input_validation'):
        with repository_validation_scope(reuse_existing=reuse_repository_observation), validation_batch():
            with _measure_workflow_step(task['id'], 'snapshot_validation'):
                validate_snapshot(task)
            with _measure_workflow_step(task['id'], 'revision_source_validation'):
                source = revision_source(task)
            with _measure_workflow_step(task['id'], 'checkpoint_read'):
                output = (checkpoint_output if checkpoint_output is not None else
                          db.loads(db.one('SELECT result FROM tasks WHERE id=?', (task['id'],))['result'], {}))
                saved_items = {s['section_id']: s for s in output.get('paper_sections', [])}
            with _measure_workflow_step(task['id'], 'candidate_reconstruction'):
                items = {s['section_id']: (saved_items[s['section_id']]
                         if s['section_id'] in saved_items else rebase_item(s, task))
                         for s in (source or {}).get('paper_sections', [])}
                items.update(saved_items)
            with _measure_workflow_step(task['id'], 'candidate_provenance_validation'):
                selected=None if candidate_section_ids is None else set(candidate_section_ids)
                for sid,item in items.items():
                    if selected is None or sid in selected:
                        validate_item(task['project_id'], item, task)


def revision_source(task):
    payload = db.loads(task.get('payload'), {})
    identity = payload.get('revision_source_task_id')
    if not identity:
        return None
    source = require_task(task['project_id'], identity)
    result = db.loads(source['result'], {})
    if (source['status'] != 'succeeded' or not result.get('complete') or result.get('adoption')
            or result.get('paper_hash') != payload.get('source_paper_hash')
            or paper_hash(result) != payload.get('source_paper_hash')):
        raise HTTPException(409, '修订所依据的完整候选已变化，请重新打开全文审阅')
    expected = {section['id']: section for section in payload.get('snapshot', {}).get('sections', [])}
    if invalid_checkpoint_candidates(result, expected):
        raise HTTPException(409, {'code': 'PAPER_INVALID_CANDIDATE',
                                  'message': '修订来源含未通过章节契约校验的旧候选，不能作为已完成章节复用。'})
    return result


def rebase_item(item, task):
    """Reuse already validated prose; pin live checks to the new task's inputs."""
    result = deepcopy(item)
    payload = db.loads(task['payload'], {})
    for manifest in (result['manifest'], result['manifest'].get('writing_state', {})):
        if 'live_input_versions' in manifest:
            manifest['live_input_versions'] = deepcopy(payload['snapshot']['live_sources'])
        manifest['writing_task_id'] = task['id']
    result['retained_from_task_id'] = payload['revision_source_task_id']
    return result


def revision_candidate(task, sid):
    source = revision_source(task)
    return rebase_item(next(s for s in source['paper_sections'] if s['section_id'] == sid), task) if source else None


def candidate_context(task, sid=None):
    if task.get('kind') != KIND:
        return {}
    result = db.loads(db.one('SELECT result FROM tasks WHERE id=?', (task['id'],))['result'], {})
    payload = db.loads(task['payload'], {})
    source = revision_source(task)
    merged = {s['section_id']: s for s in (source or {}).get('paper_sections', [])}
    merged.update({s['section_id']: s for s in result.get('paper_sections', [])})
    from .paper_work_units import current as current_unit
    unit=current_unit(task['id'])
    if unit and unit.get('draft_sections') is not None:
        # The actual context is pinned at dispatch; sibling completion must not
        # silently change a draft's request or recovery identity mid-flight.
        merged={s['section_id']:s for s in unit['draft_sections']}
    return {'paper_draft_sections': [{'section_id': s['section_id'], 'title': s['title'], 'text': s['text'],
                                      'status': 'unadopted_candidate'} for s in sorted(merged.values(), key=lambda s: s['position']) if s['section_id'] != sid],
            'paper_plan': payload.get('writing_plan') or writing_plan(payload['snapshot']['sections'], task['project_id']),
            'paper_revision': {'source_task_id': payload['revision_source_task_id'],
                               'findings': payload.get('revision_findings', []),
                               'instruction': payload.get('revision_instruction', '')} if source else None,
            'paper_writing_policy': '这是同一次整篇论文任务。先通读已保存全文及paper_draft_sections中的完整候选，保持研究问题、术语、数值与章节分工一致；当前只输出本节候选，避免重复其他章节。尚未采用的候选只用于衔接，不是已核验事实或实验结果。摘要应归纳本次正文候选，不能把缺失成果编成已完成。'}


@contextmanager
def phase(tid, title, start, end):
    token = _PHASE.set((tid, title, start, end))
    try:
        yield
    finally:
        _PHASE.reset(token)


def map_progress(tid, text, progress):
    scope = _PHASE.get()
    if not scope or scope[0] != tid:
        return text, progress
    _, title, start, end = scope
    return f'{title} · {text}', int(start + (end - start) * min(100, max(0, progress)) / 100)


def checkpoint(tid, output):
    from .paper_work_units import save_output
    if save_output(tid,output):return
    from .task_transitions import expected_attempt, transition
    with _measure_workflow_step(tid, 'checkpoint_persistence'):
        attempt=expected_attempt(tid)
        live=db.one('SELECT attempt,status FROM tasks WHERE id=?',(tid,))
        if not live:raise InterruptedError('整篇任务不存在，不能保存检查点')
        expected_status='running' if attempt is not None else live['status']
        if not transition(tid,live['attempt'] if attempt is None else attempt,expected_status,result=db.dumps(output)):
            raise InterruptedError('整篇任务代次或状态已变化，旧执行者不能覆盖检查点')


def _preparation_elapsed(started_at):
    try:
        return max(0.0,(datetime.fromisoformat(db.now())-datetime.fromisoformat(started_at)).total_seconds())
    except (TypeError,ValueError):
        return float(PREPARATION_LIMIT_SECONDS)


def _load_task_output(task):
    from .paper_work_units import load_output
    return load_output(task)


def _save_preparation(task,output,preparation):
    output['preparation']=preparation
    checkpoint(task['id'],output)


def _expire_preparation(task,output,preparation,elapsed):
    preparation={**preparation,'status':'timed_out','elapsed_seconds':int(elapsed),
                 'timed_out_at':db.now(),'deadline_seconds':PREPARATION_LIMIT_SECONDS}
    _save_preparation(task,output,preparation)
    raise HTTPException(408,{'code':'PAPER_PREPARATION_DEADLINE_EXCEEDED',
        'message':'写作前准备超过60分钟，已停止；未在准备未完成时启动正文起草。',
        'elapsed_seconds':int(elapsed),'deadline_seconds':PREPARATION_LIMIT_SECONDS})


def begin_preparation(task,section_id,*,persist=True):
    """Start or resume the first-chapter preparation clock for a whole-paper task."""
    if task.get('kind')!=KIND:return None
    output=_load_task_output(task)
    preparation=output.get('preparation') or {}
    if preparation.get('status')=='ready':return preparation
    attempt=task.get('attempt',0)
    saved_attempt=preparation.get('attempt',1)
    if preparation and attempt>saved_attempt:
        # A user-authorized new execution gets a fresh bounded preparation
        # window. Stopped/queued time must never consume that window.
        history=list(output.get('preparation_attempts') or [])
        history.append({**preparation,'attempt':saved_attempt})
        output['preparation_attempts']=history
        preparation={'section_id':section_id,'status':'preparing','started_at':db.now(),
                     'deadline_seconds':PREPARATION_LIMIT_SECONDS,'elapsed_seconds':0,'attempt':attempt}
        if persist:_save_preparation(task,output,preparation)
        return preparation
    if preparation.get('status')=='timed_out':
        raise HTTPException(408,{'code':'PAPER_PREPARATION_DEADLINE_EXCEEDED',
            'message':'写作前准备已超过60分钟；请修复阻塞项后新建任务。',
            'elapsed_seconds':preparation.get('elapsed_seconds'),
            'deadline_seconds':PREPARATION_LIMIT_SECONDS})
    if preparation.get('section_id')!=section_id or not preparation.get('started_at'):
        preparation={'section_id':section_id,'status':'preparing','started_at':db.now(),
                     'deadline_seconds':PREPARATION_LIMIT_SECONDS,'elapsed_seconds':0,'attempt':attempt}
        if persist:_save_preparation(task,output,preparation)
        return preparation
    elapsed=_preparation_elapsed(preparation['started_at'])
    if elapsed>=PREPARATION_LIMIT_SECONDS:_expire_preparation(task,output,preparation,elapsed)
    return {**preparation,'elapsed_seconds':int(elapsed)}


def assert_preparation_deadline(task,section_id=None):
    if task.get('kind')!=KIND:return
    if section_id is None:
        output=_load_task_output(task)
        section_id=output.get('in_progress_section_id')
        if not section_id:
            payload=db.loads(task.get('payload'),{})
            section_id=next(iter(payload.get('generation_order') or []),None)
    if section_id is None:return
    preparation=begin_preparation(task,section_id)
    if preparation and preparation.get('status')!='ready':
        elapsed=_preparation_elapsed(preparation['started_at'])
        if elapsed>=PREPARATION_LIMIT_SECONDS:
            _expire_preparation(task,_load_task_output(task),preparation,elapsed)


def preparation_timeout_cap(task):
    if task.get('kind')!=KIND:return None
    output=_load_task_output(task)
    preparation=output.get('preparation') or {}
    if preparation.get('status')=='ready':return None
    section_id=output.get('in_progress_section_id')
    if not section_id:
        payload=db.loads(task.get('payload'),{})
        section_id=next(iter(payload.get('generation_order') or []),None)
    if section_id is None:return None
    assert_preparation_deadline(task,section_id)
    preparation=_load_task_output(task).get('preparation') or {}
    elapsed=_preparation_elapsed(preparation.get('started_at'))
    if elapsed>=PREPARATION_LIMIT_SECONDS:
        _expire_preparation(task,_load_task_output(task),preparation,elapsed)
    configured=float(provider.config().get('timeout_seconds',600))
    return min(configured,PREPARATION_LIMIT_SECONDS-elapsed)


def finish_preparation(task,section,context,manifest):
    """Persist the exact point at which all pre-draft work completed."""
    if task.get('kind')!=KIND:return None
    preparation=begin_preparation(task,section['id'])
    if preparation.get('status')=='ready':return preparation
    elapsed=_preparation_elapsed(preparation['started_at'])
    if elapsed>=PREPARATION_LIMIT_SECONDS:
        _expire_preparation(task,_load_task_output(task),preparation,elapsed)
    ready={**preparation,'status':'ready','completed_at':db.now(),
           'elapsed_seconds':int(elapsed),'deadline_seconds':PREPARATION_LIMIT_SECONDS,
           'input_fingerprint':digest({key:manifest.get(key) for key in (
               'section_id','project_grounding_hash','project_understanding_hash',
               'argument_plan_hash','evidence_versions','permission_stamps','rule_text_hash')})}
    output=_load_task_output(task)
    _save_preparation(task,output,ready)
    return ready


def merge_preparation_state(task,output):
    latest=_load_task_output(task)
    for key in ('preparation','project_understanding_checkpoint'):
        if key in latest:output[key]=latest[key]
    return output


def checkpoint_candidate_error(item, section_id, expected_sections):
    if not isinstance(item, dict):
        return '候选记录不是对象'
    if item.get('section_id') != section_id:
        return '候选章节编号与检查点不一致'
    expected = expected_sections.get(section_id)
    if not expected:
        return '候选章节不在当前任务提纲中'
    if item.get('degraded'):
        return item.get('validation_error') or '旧版纯文本降级候选未通过章节 JSON 契约'
    if item.get('validation_error'):
        return str(item['validation_error'])
    document = item.get('document')
    if not isinstance(document, dict):
        return '候选缺少结构化正文文档'
    try:
        text = documents.plain(document)
    except (TypeError, ValueError, KeyError) as error:
        return f'候选正文文档无法读取：{error}'
    if not text.strip():
        from .paper_plan_runtime import is_container
        if not is_container(item):return '候选正文为空'
    if item.get('text') != text:
        return '候选正文文本与结构化文档不一致'
    if not isinstance(item.get('manifest'), dict):
        return '候选缺少来源与版本清单'
    return None


def checkpoint_candidate_finding(item, expected_sections):
    section_id = item.get('section_id') if isinstance(item, dict) else None
    title = item.get('title', '未知章节') if isinstance(item, dict) else '未知章节'
    return {'section_id': section_id, 'title': title,
            'message': checkpoint_candidate_error(item, section_id, expected_sections)}


def invalid_checkpoint_candidates(output, expected_sections):
    findings = [checkpoint_candidate_finding(item, expected_sections)
                for item in output.get('paper_sections') or []]
    return [finding for finding in findings if finding['message']]


from .paper_execution import (
    normalize_checkpoint_candidates,
    normalize_legacy_invalid_output,
    _local_abstract_translation,
    translate_candidate,
    _run_whole_paper_review,
    _run_whole_paper_edit,
    _register_real_candidate_for_evaluation,
    _run
)






def rejected_checkpoint_error(rejected):
    titles = '、'.join(row['title'] for row in rejected)
    return (f'已将未通过章节契约校验的旧候选移回待生成章节：{titles}。'
            '此前模型请求可能已计费，请核实账单后再确认继续。')





def translation_data(value,source):
    """Preserve a returned keyword field as its own source-aligned paragraph."""
    from .schemas import SectionCandidate,CandidateParagraph
    value=deepcopy(value);normalizations=[]
    rows=value.get('paragraphs') if isinstance(value,dict) else None
    if not isinstance(rows,list):raise ValueError('英文摘要缺少段落列表')
    keywords=None
    for index,row in enumerate(rows):
        if not isinstance(row,dict):raise ValueError('英文摘要段落结构无效')
        if 'keywords' in row:
            keywords=row.pop('keywords')
            if (index!=len(rows)-1 or not isinstance(keywords,str) or not keywords.strip()
                    or not any('关键词' in documents.plain(n) or '关键字' in documents.plain(n)
                               for n in source['document'].get('content',[]))):
                raise ValueError('返回的关键词字段与中文来源不对应')
            normalizations.append({'source_path':f'paragraphs[{index}].keywords',
                                   'operation':'promote_returned_keyword_text_to_paragraph','text_unchanged':True})
        if set(row)-set(CandidateParagraph.model_fields):raise ValueError('英文摘要段落含未定义字段')
    if keywords is not None:rows.append({'text':'Keywords: '+keywords})
    if set(value)-set(SectionCandidate.model_fields):raise ValueError('英文摘要含未定义字段')
    return SectionCandidate.model_validate(value).model_dump(exclude_none=True),normalizations





def review(output, snapshot=None):
    from .paper_review_checks import review as local_review
    snapshot = snapshot or {}
    # Figure policy travels with the review so a chapter with no figure fails
    # here, at candidate time, instead of only at export.
    figure_policy = None
    pid = (snapshot.get('project') or {}).get('id')
    if pid:
        from .figure_standards import DEFAULT as FIGURE_DEFAULT
        figure_policy = {**FIGURE_DEFAULT,
                         **(snapshot.get('settings') or {}).get('figure_policy:' + pid, {})}
    review_sections = snapshot.get('sections', [])
    budget = snapshot.get('paper_budget') or {}
    budget_rows = {row.get('section_id'): row for row in budget.get('sections', [])}
    if budget_rows:
        review_sections = [{**row, **({'counting_rule': budget.get('counting_rule'), 'target_words': budget_rows[row['id']]['target'], 'min_words': budget_rows[row['id']].get('min'), 'max_words': budget_rows[row['id']].get('max'), 'budget_revision_id': budget.get('budget', {}).get('id')} if row.get('id') in budget_rows else {})} for row in review_sections]
    report=local_review(output, review_sections, snapshot.get('references'),citation_plan=snapshot.get('citation_plan'),
                        figure_policy=figure_policy)
    semantic=output.get('whole_paper_review') or {}
    all_sections=[s['section_id'] for s in output.get('paper_sections',[])]
    node_sections={n.get('attrs',{}).get('nodeId'):s['section_id'] for s in output.get('paper_sections',[]) for n in documents.nodes(s['document'])}
    if semantic and semantic.get('paper_hash')==output.get('paper_hash'):
        for raw in semantic.get('findings',[]):
            item=deepcopy(raw)
            located=node_sections.get(item.get('node_id')) if item.get('node_id') else None
            sids=item.get('section_ids') or ([located] if located else all_sections)
            item.update(id=item.get('id') or digest(['semantic',output.get('paper_hash'),raw])[:24],
                        section_ids=sids,code=item.get('kind','semantic'),
                        severity='error' if item.get('severity')=='blocker' else item.get('severity','warning'),
                        suggested_action=item.get('suggested_action') or item.get('rationale','对照已读依据修订后重新核验'),
                        method='whole_paper_semantic')
            report['findings'].append(item)
    if output.get('whole_paper_review_required') and (semantic.get('status')!='completed' or not semantic.get('coverage_complete')):
        report['findings'].append({'id':digest(['review-scope',output.get('paper_hash'),semantic.get('status')])[:24],
            'code':'whole_paper_review_incomplete','severity':'warning','section_ids':all_sections,
            'message':'全文审查未完成或仍有未覆盖范围，请重新审查；当前候选尚未通过全文验收。',
            'suggested_action':'保留候选，修复审查条件后点击重新审查。','method':'review_scope'})
    for raw in (output.get('whole_paper_edit') or {}).get('repeated_paragraphs',[]):
        report['findings'].append({'id':digest(['editing',output.get('paper_hash'),raw])[:24],
            'code':'repeated_boundary_paragraph','severity':'warning','section_ids':list(dict.fromkeys(x['section_id'] for x in raw['sections'])),
            'message':'同一长段落在多处重复，需核对其章节作用。','excerpt':raw.get('text',''),
            'suggested_action':'按章节职责合并重复命题，保留局部限定，修订后重新核验。','method':'editing_audit'})
    from collections import Counter
    report['counts']=dict(Counter(f['severity'] for f in report['findings']))
    report['whole_paper_review']={key:semantic.get(key) for key in ('status','coverage_complete','unresolved_scopes','error','note')}
    report['editing']=output.get('whole_paper_edit')
    report['evaluation']=output.get('whole_paper_evaluation')
    return report


def section_check(section, item):
    """What this chapter actually produced, read back from its own document."""
    from .paper_review_checks import PLACEHOLDER, word_count
    document = item.get('document') or {}
    nodes = list(documents.nodes(document)) if document else []
    text = item.get('text') or documents.plain(document)
    target = int(section['target_words'] or 0)
    words = word_count(text)
    brief = item.get('brief_check') or {}
    return {'section_id': section['id'], 'title': section['title'], 'words': words, 'target_words': target,
            'ratio': round(words / target, 3) if target else None,
            'degraded': bool(item.get('degraded')),
            'response_format_retries': max(0, len(item.get('validation_attempts', [])) - 1),
            'response_validation_errors': [attempt['error'] for attempt in item.get('validation_attempts', [])
                                           if attempt.get('error')],
            'placeholders': len(PLACEHOLDER.findall(text)),
            'missing_materials': len(item.get('missing_materials') or []),
            'citations': len([n for n in nodes if n['type'] == 'citation']),
            'visuals': len([n for n in nodes if n['type'] in ('figure', 'table')]),
            'points': brief.get('coverage'),
            'brief_findings': len(brief.get('findings') or [])}


def paper_hash(output):
    fields = ('section_id', 'document', 'manifest', 'base_revision_id')
    if output.get('schema') != 'whole_paper.v1':
        fields += ('text', 'title', 'kind', 'position', 'citation_proposals', 'missing_materials')
    return digest([{k: s.get(k) for k in fields} for s in output['paper_sections']])





# Phrases that appear as repeated evidence/limitation boundaries across the
# manuscript and are candidates for compression.  These are conservative: they
# only flag *verbatim* repeated boundary clauses, so no factual claim is touched.
DISCLAIMER_BOUNDARY = (
    '不能证明', '尚未验证', '尚未测试', '仍需', '待后续', '由于缺少', '由于当前',
    '不代表', '不等于', '未能证明', '无法据此', '仅能说明', '有待进一步', '尚未执行',
    '未进行', '未获得', '不包含', '未覆盖',
)











def run(task):
    initial = db.loads(task.get('result'), {}) or {}
    state = {'task_id': task['id'], 'steps': _workflow_timing_steps(initial), 'output': None}
    token = _WORKFLOW_TIMINGS.set(state)
    try:
        output = _run(task)
        _publish_workflow_timings(output, state)
        return output
    except BaseException:
        _persist_failed_workflow_timings(task, state)
        raise
    finally:
        _WORKFLOW_TIMINGS.reset(token)


@router.get('/projects/{pid}/paper-writing/{tid}/review')
def review_route(pid: str, tid: str):
    from .paper_study import revision_advice
    task = require_task(pid, tid)
    output = db.loads(task['result'], {})
    payload = db.loads(task['payload'], {})
    expected = {section['id']: section for section in payload.get('snapshot', {}).get('sections', [])}
    invalid = invalid_checkpoint_candidates(output, expected)
    if invalid:
        raise HTTPException(422, {'code': 'PAPER_INVALID_CANDIDATE',
                                  'message': '整篇候选含未通过章节契约校验的旧结果，请恢复任务并重新生成对应章节。',
                                  'findings': invalid})
    if not output.get('complete') or paper_hash(output) != output.get('paper_hash'):
        raise HTTPException(409, '请等待完整候选生成后审阅')
    report = review(output, payload['snapshot'])
    return {'paper_hash': output['paper_hash'], **report,
            'advice': revision_advice(report, payload['snapshot'].get('sections', []))}


@router.get('/projects/{pid}/paper-writing/{tid}/operations')
def operations(pid: str, tid: str):
    from .paper_operations import status
    return status(pid, tid)


@router.post('/projects/{pid}/paper-writing/{tid}/recheck')
@db.atomic
def recheck(pid: str,tid: str,body: dict,request: Request):
    from . import tasks
    from . import paper_restart_guard as restart
    force=body.get('force_review',False)
    if type(force) is not bool:raise HTTPException(422,'重新审查开关必须是布尔值')
    source=require_task(pid,tid);output=db.loads(source['result'],{})
    if source['status'] in ('running','queued','outcome_unknown'):
        raise HTTPException(409,'任务仍在执行或远端结果未知，请先核实原任务')
    if not output.get('complete') or output.get('paper_hash')!=body.get('paper_hash') or paper_hash(output)!=body.get('paper_hash'):
        raise HTTPException(409,'请先取得当前完整候选及其哈希')
    validate_request(source)
    payload=db.loads(source['payload'],{})
    if any(r['status'] in ('pending','sent','outcome_unknown') for r in uncheckpointed_runs(source)):
        raise HTTPException(409,'原任务仍有未核实的远端请求，请先核实并通过原任务恢复流程处理')
    profile_id=review_profile(pid,payload.get('provider_profile','primary'))
    key=request.headers.get('idempotency-key')
    if key:
        previous=db.one('SELECT * FROM tasks WHERE project_id=? AND idempotency_key=?',(pid,key))
        if previous:
            saved=db.loads(previous['payload'],{})
            if (previous['kind']!='write_paper_review' or saved.get('source_task_id')!=tid
                    or saved.get('paper_hash')!=output['paper_hash'] or bool(saved.get('force_review'))!=force):
                raise HTTPException(409,'同一请求标识不能用于不同的审查要求')
            return restart.resume_review(restart.assess_review(previous,source,profile_id))
    if not force:
        previous=restart.existing_review(pid,source,output['paper_hash'],profile_id)
        if previous:return restart.resume_review(previous)
    from .ai_runtime.receipts import unacknowledged_runs
    for stopped in db.rows("SELECT * FROM tasks WHERE project_id=? AND kind='write_paper_review' "
            "AND json_extract(payload,'$.source_task_id')=?",(pid,tid)):
        if unacknowledged_runs(stopped):
            raise HTTPException(409,{'code':'PAPER_REVIEW_REMOTE_ACK_REQUIRED','task_id':stopped['id'],
                'message':'原审查仍有未确认请求，保留原检查点和费用；不能通过强制重审或更换接口绕过'})
    if db.one("SELECT id FROM tasks WHERE project_id=? AND kind='write_paper_review' AND json_extract(payload,'$.source_task_id')=? AND status IN ('queued','running','outcome_unknown')",(pid,tid)):
        raise HTTPException(409,'已有全文审查正在执行或远端结果未知，请先核对该审查任务')
    review_body={'source_task_id':tid,'paper_hash':output['paper_hash'],
        'whole_paper_review_profile_id':profile_id,
        'budget_limit':payload['budget_limit'],'provider_profile':payload.get('provider_profile','primary'),
        **restart.inherited_guidance(source)}
    if force:review_body['force_review']=True
    from .ai_runtime.policy import inherit_protocol
    with inherit_protocol(source):
        result=tasks.enqueue(pid,'write_paper_review',review_body,key)
    if force:db.audit(pid,'whole_paper_explicit_review',{'task_id':result['id'],'source_task_id':tid})
    return result


@router.post('/projects/{pid}/paper-writing/{tid}/regenerate-pending')
@db.atomic
def regenerate_pending(pid: str, tid: str, body: dict):
    from .pending_candidate_regeneration import regenerate
    return regenerate(pid, tid, body)


@router.post('/projects/{pid}/paper-writing/{tid}/refresh-local-checks')
@db.atomic
def refresh_local_checks(pid: str, tid: str, body: dict):
    """Archive obsolete deterministic decisions; keep the text and semantic verdicts."""
    from .local_result_recheck import recheck as classify_result
    from .writing_agent.common import blob, unblob
    task = require_task(pid, tid)
    output = db.loads(task['result'], {})
    if task['status'] not in ('succeeded','incomplete','cancelled','budget_blocked') or not output.get('complete') or output.get('adoption'):
        raise HTTPException(409, '仅已完成且未采用的候选可以重新核对本地检查')
    if body.get('paper_hash') != output.get('paper_hash') or paper_hash(output) != output.get('paper_hash'):
        raise HTTPException(409, '候选内容已变化，未重新核对')
    if db.one("SELECT id FROM generation_runs WHERE task_id=? AND status IN ('pending','sent') LIMIT 1", (tid,)):
        raise HTTPException(409, '候选仍有正在执行的请求，未重新核对')
    validate_request(task)
    before = deepcopy(output)
    if body.get('classification_only') is True:
        from .local_diagnostic_projection import obsolete_mapping,current
        selections=body.get('obsolete_mapping_sources',[])
        if not isinstance(selections,list) or len(selections)>10 or any(not isinstance(row,dict) for row in selections):
            raise HTTPException(422,'最多核对十条旧定位诊断')
        additions=[obsolete_mapping(task,output,row.get('run_id'),row.get('finding_id')) for row in selections]
        for receipt_ in additions:
            if receipt_ not in output.setdefault('local_diagnostic_projections',[]):
                output['local_diagnostic_projections'].append(receipt_)
        _,receipts=current(output)
        archive=blob(before)
        output['review']=review(output,db.loads(task['payload'],{})['snapshot'])
        if paper_hash(output)!=before['paper_hash'] or output['whole_paper_review']!=before['whole_paper_review']:
            raise HTTPException(409,'重新分类不得改变正文、来源清单或模型回执')
        output.setdefault('local_diagnostic_revisions',[]).append({'at':db.now(),
            'previous_candidate_blob':archive,'paper_hash':output['paper_hash'],'receipts':receipts,
            'model_request':False,'semantic_support_unchanged':True})
        checkpoint(tid,output)
        db.audit(pid,'whole_paper_current_diagnostics_recomputed',{'task_id':tid,
            'previous_candidate_blob':archive,'paper_hash':output['paper_hash'],'receipts':receipts,
            'new_model_requests':0,'semantic_support_unchanged':True})
        return {'changed':True,'paper_hash':output['paper_hash'],'receipts':receipts,
            'whole_paper_review_preserved':True,'model_request':False,
            'local_error_count':sum(f.get('severity') in ('error','blocker') for f in output['review']['findings'])}
    receipts = []
    candidates = []
    predecessors = [section for edit in output.get('candidate_editorial_edits', [])
                    for section in unblob(edit['previous_candidate_blob']).get('paper_sections', [])]
    for item in output['paper_sections']:
        updated, receipt_ = classify_result(item, editorial_predecessors=predecessors)
        candidates.append(updated)
        if receipt_:
            receipts.append({'section_id': item['section_id'], **receipt_})
    if not receipts:
        return {'changed': False, 'paper_hash': output['paper_hash'], 'receipts': []}
    archive = blob(before)
    output['paper_sections'] = candidates
    output['paper_hash'] = paper_hash(output)
    output.setdefault('local_check_revisions', []).append(
        {'at': db.now(), 'previous_candidate_blob': archive,
         'previous_paper_hash': before['paper_hash'], 'receipts': receipts})
    output['whole_paper_review'] = {**output.get('whole_paper_review', {}), 'status': 'outdated', 'coverage_complete': False,
                                  'reason': 'local_checks_recomputed', 'paper_hash': output['paper_hash']}
    output['whole_paper_review_required'] = True
    output['review'] = review(output, db.loads(task['payload'], {})['snapshot'])
    checkpoint(tid, output)
    db.execute("UPDATE tasks SET status='incomplete',error=?,lease_until=NULL,updated_at=? WHERE id=?",
               ('本地检查已重新计算；请从同一检查点完成全文审查', db.now(), tid))
    db.audit(pid, 'whole_paper_local_checks_recomputed',
             {'task_id': tid, 'previous_candidate_blob': archive, 'paper_hash': output['paper_hash']})
    return {'changed': True, 'paper_hash': output['paper_hash'], 'receipts': receipts}


@router.post('/projects/{pid}/paper-writing/{tid}/work-budget')
def amend_work_budget(pid: str, tid: str, body: dict):
    from .paper_work_budget import amend
    return amend(pid, tid, body)


@router.post('/projects/{pid}/paper-writing/{tid}/deduplicate-blocks')
def deduplicate_candidate_blocks(pid: str, tid: str, body: dict):
    from .paper_candidate_editor import deduplicate
    return deduplicate(pid, tid, body)


@router.post('/projects/{pid}/paper-writing/{tid}/refresh-saved-local-checks')
def refresh_saved_local_checks(pid: str, tid: str, body: dict):
    from .paper_candidate_editor import refresh_saved_checks
    return refresh_saved_checks(pid, tid, body)


@router.post('/projects/{pid}/paper-writing/{tid}/local-draft')
def register_local_pending_draft(pid: str, tid: str, body: dict):
    from .paper_local_draft import register
    return register(pid, tid, body)


@router.post('/projects/{pid}/paper-writing/{tid}/recover-completed-stream')
def recover_completed_native_stream(pid: str,tid: str,body: dict):
    from .paper_stream_recovery import recover
    return recover(pid,tid,body)


@router.post('/projects/{pid}/paper-writing/{tid}/edit-candidate-text')
def edit_candidate_text(pid: str, tid: str, body: dict):
    from .paper_candidate_text_editor import edit
    return edit(pid, tid, body)


@router.post('/projects/{pid}/paper-writing/{tid}/append-candidate-visuals')
def append_candidate_visuals(pid: str, tid: str, body: dict):
    from .paper_candidate_visual_editor import append
    return append(pid,tid,body)


@router.post('/projects/{pid}/paper-writing/{tid}/refresh-candidate-visuals')
def refresh_candidate_visuals(pid: str, tid: str, body: dict):
    from .paper_candidate_visual_editor import refresh
    return refresh(pid,tid,body)


def process_recheck(task,body):
    source=require_task(task['project_id'],body['source_task_id']);output=db.loads(source['result'],{})
    if output.get('paper_hash')!=body['paper_hash'] or paper_hash(output)!=body['paper_hash']:
        raise HTTPException(409,'重新审查所用候选已变化')
    validate_request(source);payload=db.loads(source['payload'],{})
    # Before a first request, old queued review tasks can inherit the source's
    # prompt layout. Once any request exists, its original cache identity stays.
    from .paper_restart_guard import inherited_guidance
    inherited=inherited_guidance(source)
    if (any(key not in body for key in inherited)
            and not db.one('SELECT id FROM generation_runs WHERE task_id=? LIMIT 1',(task['id'],))):
        body={**inherited,**body};task={**task,'payload':db.dumps(body)}
        from .task_transitions import transition
        from .ai_runtime.receipts import owner
        owner(task)
        if not transition(task['id'],task['attempt'],'running',payload=task['payload']):
            raise InterruptedError('审查任务代次已变化，未改变原检查点')
    output['whole_paper_review_required']=True
    payload['whole_paper_review_profile_id']=body.get('whole_paper_review_profile_id') or payload.get('whole_paper_review_profile_id')
    try:
        output['whole_paper_review']=_run_whole_paper_review(task,output,payload)
        output['whole_paper_edit']=_run_whole_paper_edit(output,payload)
        output['review']=review(output,payload['snapshot'])
    finally:
        fresh=db.loads(require_task(task['project_id'],source['id'])['result'],{})
        if fresh.get('paper_hash')==body['paper_hash']:
            for field in ('whole_paper_review','whole_paper_edit','review','whole_paper_review_required'):
                if field in output:fresh[field]=output[field]
            checkpoint(source['id'],fresh)
    return {'source_task_id':source['id'],'paper_hash':body['paper_hash'],
            'whole_paper_review':output['whole_paper_review']}


def revision_scope(sections, selected):
    scope = set(selected)
    changed = True
    while changed:
        before = set(scope)
        for s in sections:
            if set(db.loads(s['dependencies'], [])).intersection(scope):
                scope.add(s['id'])
        if any(s['id'] in scope and s['kind'] not in ('abstract', 'abstract_en') for s in sections):
            scope.update(s['id'] for s in sections if s['kind'] in ('conclusion', 'abstract', 'abstract_en'))
        if any(s['id'] in scope and s['kind'] == 'abstract' for s in sections):
            scope.update(s['id'] for s in sections if s['kind'] == 'abstract_en')
        changed = before != scope
    return scope


def revision_evidence_inputs(pid, snapshot_id, scope, value):
    """Task-scoped original code pins, without republishing frozen contracts."""
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - set(scope):
        raise HTTPException(422, '补读依据必须按本次修订章节映射')
    from .writing_agent import evidence
    result = {}
    for sid, ids in value.items():
        if not isinstance(ids, list) or len(ids) > 200 or any(not isinstance(eid, str) or not eid.strip() for eid in ids):
            raise HTTPException(422, '每章最多指定200项已登记原始依据')
        selected = list(dict.fromkeys(ids))
        for eid in selected:
            item = evidence.get(pid, eid, remote=True)
            if (not item['version_current'] or item['validity'] not in ('current','historical')
                    or item['origin_type'] != 'code' or item['origin_id'] != snapshot_id):
                raise HTTPException(409, '定向补读必须使用当前冻结快照中的有效原始代码依据')
        result[sid] = selected
    return result


@router.post('/projects/{pid}/paper-writing/{tid}/revise')
@db.atomic
def revise(pid: str, tid: str, body: dict, request: Request):
    from . import tasks
    source = require_task(pid, tid)
    signature = digest({'revision_source_task_id': tid, 'body': body})
    key = request.headers.get('idempotency-key')
    if key:
        previous = db.one('SELECT * FROM tasks WHERE project_id=? AND idempotency_key=?', (pid, key))
        if previous:
            if previous['kind'] != KIND or db.loads(previous['payload'], {}).get('request_signature') != signature:
                raise HTTPException(409, '同一请求标识不能用于不同的修订要求')
            return task_response(previous)
    output = db.loads(source['result'], {})
    if output.get('superseded_by_task_id'):
        raise HTTPException(409, '此候选已有修订任务，请打开后续修订稿继续审阅')
    if source['status'] != 'succeeded' or not output.get('complete') or output.get('adoption'):
        raise HTTPException(409, '仅完整且尚未写入的候选可以发起统一修订')
    if body.get('paper_hash') != output.get('paper_hash') or paper_hash(output) != output.get('paper_hash'):
        raise HTTPException(409, '整篇候选已变化，请重新审阅后修订')
    source_payload = db.loads(source['payload'], {})
    expected = {section['id']: section for section in source_payload.get('snapshot', {}).get('sections', [])}
    if invalid_checkpoint_candidates(output, expected):
        raise HTTPException(422, {'code': 'PAPER_INVALID_CANDIDATE',
                                  'message': '整篇候选含未通过章节契约校验的旧结果，请恢复并重新生成对应章节后再修订。'})
    validate_request(source)
    instruction = body.get('instruction', '')
    if not isinstance(instruction, str) or len(instruction) > 20000:
        raise HTTPException(422, '整篇修订要求最多20000字')
    ids = body.get('section_ids', [])
    issue_ids = body.get('finding_ids', [])
    if any(not isinstance(values, list) or len(values) > 1000 or any(not isinstance(v, str) for v in values)
           for values in (ids, issue_ids)):
        raise HTTPException(422, '修订范围或问题编号格式无效')
    report = review(output, source_payload['snapshot'])
    findings = {f['id']: f for f in report['findings']}
    if set(issue_ids) - findings.keys():
        raise HTTPException(409, '选中的审阅问题已变化，请刷新审阅结果')
    selected = set(ids) | {sid for fid in issue_ids for sid in findings[fid]['section_ids']}
    if not selected or selected - {s['section_id'] for s in output['paper_sections']}:
        raise HTTPException(422, '请选择本篇候选中需要修订的章节或问题')
    if not issue_ids and not instruction.strip():
        raise HTTPException(422, '请填写修订要求，或选择具体审阅问题')
    route = body.get('provider_profile', source_payload['provider_profile'])
    check = preflight(pid, route,manuscript_revision={'source_task_id':tid,
        'paper_hash':output['paper_hash'],'budget_limit':body.get('budget_limit')})
    if not check['can_start']:
        raise HTTPException(422, {'code': 'PAPER_NOT_READY', 'message': '；'.join(check['blockers'])})
    if db.one("SELECT id FROM tasks WHERE project_id=? AND kind=? AND status IN ('queued','running')", (pid, KIND)):
        raise HTTPException(409, '已有整篇任务正在执行，请先查看该任务')
    cap = body.get('budget_limit', check['budget']['available'])
    if not summary_billing.finite(cap) or cap <= 0 or cap > check['budget']['available'] + 1e-9:
        raise HTTPException(422, '修订任务预算必须为正数，且不能超过项目可用预算')
    sections = active_sections(pid)
    scope = revision_scope(sections, selected)
    project = security.require_project(pid)
    package = db.one('SELECT * FROM rule_packages WHERE id=?', (project['rule_package_id'],))
    for s in sections:
        if s['id'] in scope and s['kind'] != 'abstract_en' and not any(r['category'] != 'format' for r in rules.applicable(package, s, 'revise')):
            raise HTTPException(422, f'“{s["title"]}”没有适用的修订规则，请先完善规则范围')
    snapshot = frozen_state(pid)
    pins = revision_evidence_inputs(pid, snapshot.get('live_sources',{}).get('writing_state',{}).get('target_snapshot_id'),
                                    scope, body.get('recovery_evidence_ids_by_section'))
    payload = {'instruction': source_payload.get('instruction', ''), 'provider_profile': route, 'budget_limit': cap,
               'snapshot': snapshot, 'snapshot_hash': digest(snapshot), 'generation_order': check['generation_order'],
               'writing_plan': check['writing_plan'],
               'revision_source_task_id': tid, 'source_paper_hash': output['paper_hash'],
               'revision_instruction': instruction.strip(), 'revision_section_ids': [s for s in check['generation_order'] if s in scope],
               'selected_section_ids': sorted(selected), 'revision_findings': [findings[fid] for fid in dict.fromkeys(issue_ids)],
               'revision_number': source_payload.get('revision_number', 0) + 1, 'request_signature': signature}
    if pins:
        payload['recovery_evidence_ids_by_section'] = pins
    if source_payload.get('investigation_id'):
        payload['investigation_id']=source_payload['investigation_id']
    payload['whole_paper_review_profile_id']=review_profile(pid,route)
    from .memory_store import enqueue_author_task
    task = enqueue_author_task(pid, KIND, payload, key)
    retained = [rebase_item(item, task) for item in output['paper_sections'] if item['section_id'] not in scope]
    retained_checks = [section_check(security.require_section(item['section_id']), item) for item in retained]
    checkpoint(task['id'], {'schema': VERSION, 'paper_sections': retained, 'completed_run_ids': [],
                            'section_checks': retained_checks,
                            'total_sections': len(sections), 'completed_sections': len(retained),
                            'retained_sections': len(retained), 'revised_sections': 0, 'complete': False,
                            'revision_source_task_id': tid, 'revision_number': payload['revision_number']})
    output['superseded_by_task_id'] = task['id']
    checkpoint(tid, output)
    db.audit(pid, 'whole_paper_revision_started', {'source_task_id': tid, 'task_id': task['id'],
                                                 'revision_section_ids': payload['revision_section_ids']})
    return task_response(require_task(pid, task['id']))


def uncheckpointed_runs(task):
    output = db.loads(task.get('result'), {})
    payload = db.loads(task['payload'], {})
    covered = set(output.get('completed_run_ids', [])) | set(payload.get('acknowledged_run_ids', []))
    from .review_receipts import checkpointed_runs
    covered.update(checkpointed_runs(task,output))
    from .project_understanding import checkpointed_run_ids
    covered.update(checkpointed_run_ids(task,output,already_covered=covered))
    from .writing_flow import completed_invalid_draft,checkpointed_candidate_run_ids
    covered.update(checkpointed_candidate_run_ids(task, already_covered=covered))
    returned = completed_invalid_draft(task)
    if returned:
        covered.add(returned['run_id'])
    return [r for r in db.rows("SELECT id,status FROM generation_runs WHERE task_id=? AND status IN ('pending','sent','completed','completed_invalid','outcome_unknown')", (task['id'],)) if r['id'] not in covered]


@router.get('/projects/{pid}/paper-writing/{tid}/resume-preflight')
def resume_preflight(pid: str, tid: str):
    from .paper_recovery import status
    return status(pid, tid)


@router.post('/projects/{pid}/paper-writing/{tid}/resume')
def resume_route(pid: str, tid: str, body: dict):
    return resume(require_task(pid, tid), body)


def _review_retryable(task):
    output=db.loads(task.get('result'),{}) or {}
    whole=output.get('whole_paper_review') or {}
    return (task['status']=='succeeded' and output.get('complete') and not output.get('adoption')
            and not output.get('superseded_by_task_id')
            and output.get('whole_paper_review_required')
            and (whole.get('status') in ('failed','outdated','skipped')
                 or whole.get('status')=='completed' and whole.get('coverage_complete') is False)
            and output.get('paper_hash')==paper_hash(output))


def resume(task, body):
    fresh = require_task(task['project_id'], task['id'])
    if fresh['status'] in ('queued', 'running'):
        return task_response(fresh)
    if fresh['status'] not in ('failed', 'cancelled', 'budget_blocked', 'incomplete', 'outcome_unknown') and not _review_retryable(fresh):
        raise HTTPException(409, '此整篇任务当前不能继续')
    from .runtime_identity import require_task_admission
    require_task_admission()
    with db.transaction():
        fresh = require_task(task['project_id'], task['id'])
        output = db.loads(fresh['result'], {}) or {}
        output, rejected, _ = normalize_checkpoint_candidates(fresh, output)
        output, diagnostic_changed = normalize_legacy_invalid_output(fresh, output)
        if rejected or diagnostic_changed:
            if rejected:
                error = rejected_checkpoint_error(rejected)
            else:
                invalid = output.get('invalid_output', {})
                error = (f"“{invalid.get('title', '未知章节')}”的历史响应未通过候选校验："
                         f"{invalid.get('validation_error', '原始响应已保留')}")
            db.execute('UPDATE tasks SET result=?,error=?,updated_at=? WHERE id=?',
                       (db.dumps(output), error, db.now(), fresh['id']))
            db.audit(fresh['project_id'], 'whole_paper_invalid_checkpoint_removed' if rejected else 'whole_paper_legacy_response_diagnosed',
                     {'task_id': fresh['id'], 'sections': [row['section_id'] for row in rejected],
                      'reasons': [row['validation_error'] for row in rejected] if rejected else
                                 [output['invalid_output']['validation_error']]})
    return resume_normalized(require_task(task['project_id'], task['id']), body)


def resume_normalized(task, body):
    fresh = require_task(task['project_id'], task['id'])
    output = db.loads(fresh.get('result'), {}) or {}
    if fresh['status'] in ('queued', 'running'):
        return task_response(fresh)
    if fresh['status'] not in ('failed', 'cancelled', 'budget_blocked', 'incomplete', 'outcome_unknown') and not _review_retryable(fresh):
        raise HTTPException(409, '此整篇任务当前不能继续')
    validate_request(fresh)
    from .paper_recovery import validate_sources
    validate_sources(fresh)
    from .model_response_archive import restore_task
    restore_task(fresh)
    unsafe = uncheckpointed_runs(fresh)
    if unsafe and body.get('acknowledge_possible_duplicate_charge') is not True:
        result = db.loads(fresh['result'], {})
        rejected = result.get('invalid_output', {})
        if rejected.get('removed_from_checkpoint') is True:
            message = rejected_checkpoint_error([rejected])
        elif rejected.get('validation_error'):
            message = (f"“{rejected.get('title', '未知章节')}”未通过历史响应校验："
                       f"{rejected['validation_error']}。已保留原始响应；此前请求可能已计费，请核实账单后再确认继续。")
        else:
            message = '上次未完成部分可能已在远端执行，请核实费用；继续该部分可能再次计费。已完成的候选会复用。'
        raise HTTPException(422, {'code': 'PAPER_REMOTE_ACK_REQUIRED', 'message': message})
    return _resume_validated(fresh,body,output,unsafe)


@db.atomic
def _resume_validated(fresh,body,output,unsafe):
    # Source traversal and recovery can take minutes. Hold the writer only for
    # the final budget/queue decision, fencing every task field checked above.
    current=require_task(fresh['project_id'],fresh['id'])
    if current['status'] in ('queued','running'):return task_response(current)
    if any(current.get(key)!=fresh.get(key) for key in
           ('status','attempt','updated_at','payload','result')):
        raise HTTPException(409,'继续前任务或候选已变化，请读取当前检查点后重试')
    from .runtime_identity import require_task_admission
    require_task_admission()
    payload = db.loads(fresh['payload'], {})
    charge = db.one("SELECT COALESCE(SUM(COALESCE(cost,reserved)),0) used FROM generation_runs WHERE task_id=? AND status NOT IN ('rejected','failed_before_send')", (fresh['id'],))['used']
    available = summary_billing.budget(fresh['project_id'])['available']
    upper = charge + available
    requested_cap = body.get('budget_limit')
    if requested_cap is None:
        # 未显式指定新预算时，沿用原预算但不超过「本任务已用+项目可用」上限，
        # 避免原预算因项目可用额度变化而失效，导致无法继续。
        cap = min(float(payload['budget_limit']), upper)
    else:
        cap = requested_cap
        # 用户显式指定的预算若略超上限，自动钳制到合法上限而非报错，
        # 避免前端默认回填的原预算因项目可用变化而卡死。
        if cap > upper + 1e-9:
            cap = upper
    if not summary_billing.finite(cap) or cap <= 0:
        raise HTTPException(422, '继续写作的总预算必须为正数，且不能超过本任务已用费用加项目可用预算')
    payload['budget_limit'] = cap
    if not output.get('whole_paper_review') or output['whole_paper_review'].get('status') not in ('running','failed'):
        payload['whole_paper_review_profile_id']=review_profile(fresh['project_id'],payload.get('provider_profile','primary'))
    if 'provider_profile' in body:
        config_for(body['provider_profile'])
        payload['provider_profile'] = body['provider_profile']
        if body['provider_profile'] == 'primary':
            route_key = 'model_routing_task:' + fresh['id']
            previous_route = db.setting(route_key, {})
            if previous_route:
                db.set_setting(route_key, {})
                db.audit(fresh['project_id'], 'whole_paper_primary_route_restored',
                         {'task_id': fresh['id'], 'previous_route': previous_route.get('route')})
    if body.get('whole_paper_review_profile_id') is not None:
        from .writing_agent import profiles
        selected, _, _ = profiles.for_session(fresh['project_id'], body['whole_paper_review_profile_id'])
        if selected['role'] != 'verify':
            raise HTTPException(422, '全文审查必须选择本项目当前有效的核验角色配置')
        payload['whole_paper_review_profile_id'] = selected['id']
    payload['acknowledged_run_ids'] = list(set(payload.get('acknowledged_run_ids', [])) | {r['id'] for r in unsafe})
    if body.get('acknowledge_account_switch_preserving_reservations') is True:
        from . import manuscript_account_switch
        if body.get('acknowledge_possible_duplicate_charge') is not True:
            raise HTTPException(422,'跨连接继续仍须明确确认原请求可能产生重复费用')
        route=payload.get('provider_profile','primary')
        cfg,key=config_for(route)
        payload['account_switch_ack_blob']=manuscript_account_switch.register(
            fresh['project_id'],fresh,payload,cfg,key,body.get('account_switch_authorization_note'))
    db.execute("UPDATE tasks SET payload=?,status='queued',error=NULL,cancel_requested=0,lease_until=NULL,updated_at=? WHERE id=?", (db.dumps(payload), db.now(), fresh['id']))
    db.audit(fresh['project_id'], 'whole_paper_resumed', {'task_id': fresh['id'], 'reused_sections': len(db.loads(fresh['result'], {}).get('paper_sections', [])), 'acknowledged_run_ids': [r['id'] for r in unsafe]})
    return task_response(require_task(fresh['project_id'], fresh['id']))


def _mark_interrupted_requests(task,rows):
    marked=[]
    for row in rows:
        if row['status'] not in ('pending','sent'):continue
        db.execute("UPDATE generation_runs SET status='outcome_unknown',error=COALESCE(error,?) WHERE id=? AND task_id=? AND project_id=? AND status IN ('pending','sent')",
            ('本地执行器已中断，远端执行情况未知；片段及费用预留保留',row['id'],task['id'],task['project_id']))
        marked.append(row['id'])
    return marked


@db.atomic
def reconcile_stopped_review_requests(task):
    """Repair the interrupted-review state left by older worker recovery."""
    live=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(task['id'],task['project_id']))
    if (not live or live['kind']!=KIND or live['status'] not in ('outcome_unknown','incomplete')
            or live['lease_until'] is not None and live['lease_until']>=__import__('time').time()):return []
    output=db.loads(live.get('result'),{}) or {}
    if (not output.get('complete') or not output.get('whole_paper_review_required')
            or (output.get('whole_paper_review') or {}).get('status')=='completed'):return []
    rows=db.rows("SELECT id,status FROM generation_runs WHERE task_id=? AND project_id=? AND status IN ('pending','sent')",(live['id'],live['project_id']))
    marked=_mark_interrupted_requests(live,rows)
    if marked:db.audit(live['project_id'],'stopped_paper_review_requests_reconciled',{
        'task_id':live['id'],'run_ids':marked,'remote_outcome':'unknown','reservations_retained':True})
    return marked


@db.atomic
def recover(task):
    from .task_transitions import transition
    live=db.one('SELECT attempt,status FROM tasks WHERE id=?',(task['id'],))
    if not live or live['attempt']!=task.get('attempt',live['attempt']) or live['status']!='running':
        return False
    output = db.loads(task.get('result'), {})
    output, rejected, _ = normalize_checkpoint_candidates(task, output)
    if rejected:
        checkpoint(task['id'], output)
        task['result'] = db.dumps(output)
    unsafe = uncheckpointed_runs(task)
    # Both generation and the post-generation review can lose their executor.
    # Fenced local sends become unknown; this never claims remote cancellation.
    _mark_interrupted_requests(task,unsafe)
    if output.get('complete') and output.get('whole_paper_review_required') and (output.get('whole_paper_review') or {}).get('status')!='completed':
        status='outcome_unknown' if any(r['status'] in ('pending','sent','outcome_unknown') for r in unsafe) else 'incomplete'
        error='全文候选已保存，全文审查尚未完成；按原任务检查点恢复审查。'
    elif output.get('complete'):
        status, error = 'succeeded', None
    elif unsafe:
        status = 'outcome_unknown' if any(r['status'] in ('pending', 'sent', 'outcome_unknown') for r in unsafe) else 'incomplete'
        error = '进程中断，已保存整篇候选进度；未完成部分可能已在远端执行，请核实后继续。'
    else:
        status, error = 'queued', None
    if rejected:
        error = rejected_checkpoint_error(rejected)
    return transition(task['id'],live['attempt'],'running',status=status,error=error,lease_until=None)


@router.post('/projects/{pid}/paper-writing/{tid}/accept')
@db.atomic
@plan_whole_adoption
def accept(pid: str, tid: str, body: dict, request: Request):
    from .writing_agent import adoption
    from .writing_agent.common import dependency
    task = require_task(pid, tid)
    output = db.loads(task['result'], {})
    if body.get('reviewed') is not True or body.get('accept_policy', 'draft') != 'draft':
        raise HTTPException(422, '请先统一审阅全文，再将整篇候选按草稿写入；此入口不能标记核验通过')
    if not output.get('paper_hash') or body.get('paper_hash') != output['paper_hash'] or paper_hash(output) != output['paper_hash']:
        raise HTTPException(409, '整篇候选内容已变化，请重新打开审阅')
    request_hash = digest({'kind': KIND, 'task_id': tid, 'paper_hash': output['paper_hash'], 'policy': 'draft'})
    key = request.headers.get('idempotency-key') or 'whole-paper:' + request_hash
    prior = adoption.receipt(pid, key, request_hash)
    if prior:
        return prior
    if output.get('adoption'):
        return {**output['adoption'], 'idempotent_replay': True}
    if output.get('superseded_by_task_id'):
        raise HTTPException(409, '已有后续整篇修订稿，请审阅最新候选后统一写入')
    if task['cancel_requested'] or task['status'] != 'succeeded' or not output.get('complete'):
        raise HTTPException(409, '整篇任务尚未完整完成，不能部分写入正文')
    expected = {section['id']: section for section in db.loads(task['payload'], {}).get('snapshot', {}).get('sections', [])}
    invalid = invalid_checkpoint_candidates(output, expected)
    if invalid:
        raise HTTPException(422, {'code': 'PAPER_INVALID_CANDIDATE',
                                  'message': '整篇候选含未通过章节契约校验的旧结果，不能整体写入；请重新生成对应章节。',
                                  'findings': invalid})
    validate_request(task)
    payload = db.loads(task['payload'], {})
    integrity = review(output, payload['snapshot'])
    structural_errors = [f for f in integrity['findings'] if f['severity'] == 'error' and f.get('method')!='whole_paper_semantic']
    if structural_errors:
        raise HTTPException(422, {'code': 'PAPER_STRUCTURE_INVALID', 'message': '候选存在章节、引用或摘要版本问题，请修订后整体写入', 'findings': structural_errors})
    # P0 gate: whole-paper semantic review is now a mandatory step.  Hard
    # blockers from a completed review must be resolved before adoption.
    # A review that could not run (no verify profile / model failure) does not
    # silently count as passed — the draft is written with an explicit
    # "unverified" marker, and a strict accept still requires it to complete.
    whole_paper_review = output.get('whole_paper_review')
    result_extra = {}
    if whole_paper_review:
        from .paper_review_checks import hard_blockers as review_blockers
        known_blockers=review_blockers(whole_paper_review)
        if known_blockers:raise HTTPException(422,{'code':'PAPER_WHOLE_REVIEW_BLOCKED','message':'仍有已发现的全文阻塞问题，请修订并重新审查。','findings':known_blockers})
    if output.get('whole_paper_review_required') and (not whole_paper_review or whole_paper_review.get('status')!='completed'):
        raise HTTPException(422,{'code':'PAPER_WHOLE_REVIEW_INCOMPLETE','message':'新候选必须完成全文审查后才能整体写入。'})
    if whole_paper_review and whole_paper_review.get('status') == 'completed':
        if whole_paper_review.get('paper_hash') and whole_paper_review['paper_hash'] != output.get('paper_hash'):
            raise HTTPException(409, '整篇候选已变化，全文审阅结果失效，请重新审阅')
        hard_blockers = (whole_paper_review.get('buckets') or {}).get('hard_blocker', [])
        if hard_blockers:
            raise HTTPException(422, {'code': 'PAPER_WHOLE_REVIEW_BLOCKED',
                                      'message': '全文审查发现未解决的硬阻塞项，请修订后重新审查。',
                                      'findings': hard_blockers})
        if not whole_paper_review.get('coverage_complete'):
            raise HTTPException(422, {'code': 'PAPER_WHOLE_REVIEW_INCOMPLETE',
                                      'message': '全文审查未覆盖当前全部章节范围，请核对未覆盖范围或人工复核。',
                                      'unresolved_scopes': whole_paper_review.get('unresolved_scopes', [])})
        result_extra = {'whole_paper_review_status': 'completed',
                        'whole_paper_review_verification_run_id': whole_paper_review.get('verification_run_id')}
    else:
        # Review did not complete (skipped/failed).  Draft writing stays
        # possible, but the record must show why the gate was not satisfied.
        status = whole_paper_review.get('status') if whole_paper_review else 'missing'
        result_extra = {'whole_paper_review_status': status or 'missing',
                        'whole_paper_review_reason': whole_paper_review.get('reason') if whole_paper_review else 'not_run'}
    if {s['section_id'] for s in output['paper_sections']} != set(payload['generation_order']) or len(output['paper_sections']) != len(payload['generation_order']):
        raise HTTPException(409, '整篇候选章节覆盖不完整')
    saved = {}
    by_id = {s['section_id']: s for s in output['paper_sections']}
    if payload.get('outline_revision_id'):
        from .outline_execution import adopt_compatibility
        mismatches=[{'section_id':item['section_id'],'compatibility':adopt_compatibility(pid,task,item)} for item in output['paper_sections']]
        mismatches=[x for x in mismatches if x['compatibility']['state']!='compatible']
        if mismatches:raise HTTPException(409,{'code':'EXECUTION_FROZEN_VERSION','message':'旧目录候选已保留，请先逐章检查迁移兼容性','compatibility':mismatches})
    for sid in payload['generation_order']:
        item = by_id[sid]
        section = security.require_section(sid)
        manifest = {**item['manifest'].get('writing_state', {}), **item['manifest']}
        if item['kind'] == 'abstract_en':
            translation = manifest.get('paper_translation', {})
            source = by_id.get(translation.get('source_section_id'))
            if not source or translation.get('source_text_hash') != digest(source['text']):
                raise HTTPException(409, '英文摘要与本次中文摘要候选不对应')
        revision, analysis, _ = adoption.commit_document(pid, section, item['document'], manifest,
            {'base_revision_id': item['base_revision_id'], 'placement': 'replace_section', 'accept_policy': 'draft'},
            kind='whole_paper_accepted', task_id=tid, citation_proposals=item.get('citation_proposals', []))
        saved[sid] = revision['id']
        for fid, version in item['manifest'].get('fact_revisions', {}).items():
            db.execute('INSERT INTO dependencies VALUES(?,?,?,?,?,?,?)', (db.uid(), pid, 'fact', fid, str(version), sid, revision['id']))
    for sid, item in by_id.items():
        for source_sid in item['manifest'].get('paper_draft_hashes', {}):
            if source_sid in saved:
                dependency(pid, 'revision', saved[source_sid], saved[source_sid], 'revision', saved[sid], saved[sid])
        if item['kind'] == 'abstract_en':
            source_sid = item['manifest']['paper_translation']['source_section_id']
            dependency(pid, 'revision', saved[source_sid], saved[source_sid], 'revision', saved[sid], saved[sid])
    result = {'task_id': tid, 'revision_ids': list(saved.values()), 'section_revisions': saved,
              'review_state': 'unverified', 'accept_policy': 'draft', 'whole_paper': True}
    # Carry the whole-paper review outcome into the adoption record so a later
    # reader can tell whether the P0 gate was actually satisfied.
    result.update(result_extra)
    output['adoption'] = result
    checkpoint(tid, output)
    adoption.save_receipt(pid, key, request_hash, KIND, tid, result)
    db.audit(pid, 'whole_paper_adopted', {'task_id': tid, 'section_revisions': saved, 'review_state': 'unverified'})
    return result
