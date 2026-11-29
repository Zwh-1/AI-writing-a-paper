"""Frozen manuscript delivery limits; no budget changes or inferred receipts."""
from copy import deepcopy
from datetime import datetime, timezone
import math
import time

from fastapi import HTTPException
from . import db

VERSION = 'paper.delivery.24h.v1'
ACCELERATION = 'paper.acceleration.v2'
MODES = ('standard', 'one_day')
POLICY = {
    'version': VERSION, 'target_seconds': 18 * 3600, 'total_seconds': 24 * 3600,
    'closing_reserve_seconds': 4 * 3600, 'closing_budget_fraction': .30,
    'context_fraction': .80, 'review_output_tokens': 6144,
    'format_attempts': 2, 'revision_rounds': 1, 'hard_revision_rounds': 2,
    'planned_requests': 80, 'exception_requests': 16,
}


def mode(value='standard'):
    if not isinstance(value, str) or value not in MODES:
        raise HTTPException(422, '整篇交付模式必须为standard或one_day')
    return value


def payload(task):
    value = task.get('payload') or {}
    return db.loads(value, {}) if isinstance(value, str) else value


def policy(task):
    result = payload(task).get('delivery_policy')
    if result is None:
        return None
    if (not isinstance(result, dict) or result.get('version') != VERSION
            or result.get('acceleration_version') not in (None, ACCELERATION)
            or any(result.get(key) != value for key, value in POLICY.items())
            or not isinstance(result.get('root_task_id'), str)
            or any(type(result.get(key)) not in (int, float)
                   or not math.isfinite(result[key]) for key in ('started_at', 'deadline_at'))
            or result['deadline_at'] != result['started_at'] + POLICY['total_seconds']):
        raise HTTPException(409, '整篇限时协议不完整，已保留原任务和费用记录')
    return deepcopy(result)


def freeze(pid, kind, body, task_id, stamp):
    """Resolve inheritance from persisted parents, never trust supplied deadlines."""
    result = deepcopy(body)
    supplied = result.pop('delivery_policy', None)
    parent = None
    for field in ('revision_source_task_id', 'source_task_id', 'writing_task_id'):
        identity = body.get(field)
        if identity:
            candidate = db.one('SELECT * FROM tasks WHERE id=? AND project_id=?', (identity, pid))
            if candidate and _inheritable(candidate):
                parent = candidate
                break
    if parent is None:
        from .task_transitions import active_owner
        owner = active_owner()
        if owner and owner['project_id'] == pid:
            candidate = db.one('SELECT * FROM tasks WHERE id=?', (owner['id'],))
            if candidate and _inheritable(candidate):
                parent = candidate
    if parent is not None:
        result['delivery_policy'] = policy(parent)
        result['delivery_mode'] = 'one_day'
    elif kind == 'write_paper' and mode(body.get('delivery_mode', 'standard')) == 'one_day':
        started = datetime.fromisoformat(stamp).timestamp()
        result['delivery_policy'] = {**POLICY, 'root_task_id': task_id,
                                     'acceleration_version': ACCELERATION,
                                     'started_at': started,
                                     'deadline_at': started + POLICY['total_seconds']}
    elif supplied is not None:
        raise HTTPException(422, '交付时限只能由服务端冻结，不能提交或重置历史截止时间')
    if result.get('delivery_policy') and kind in ('write_paper', 'write', 'agent_step'):
        from .writing_quality_protocols import VERIFICATION,REVISION
        result['verification_scope_version']=VERIFICATION
        result['revision_protocol_version']=REVISION
        from .writing_flow import settings
        frozen = result.get('ai_runtime') or {}
        if not isinstance(frozen, dict):
            raise HTTPException(422, 'AI运行协议必须为对象')
        # This is a new-task policy only. Existing tasks are never re-frozen.
        flow = deepcopy(frozen.get('writing_flow_policy') or settings(pid))
        flow.update(context_mode='hierarchical_v1', max_revision_rounds=1,
                    max_research_rounds=min(flow['max_research_rounds'],2),
                    max_tool_calls=min(flow['max_tool_calls'],8))
        result['ai_runtime'] = {**frozen, 'writing_flow_policy': flow}
    return result


def accelerated(task):
    value = policy(task)
    return bool(value and value.get('acceleration_version') == ACCELERATION)


def _inheritable(task):
    value=policy(task)
    if not value:return False
    root=db.one('SELECT result FROM tasks WHERE id=? AND project_id=?',
                (value['root_task_id'],task['project_id']))
    output=db.loads(root['result'],{}) if root else {}
    export=(output or {}).get('delivery_export') or {}
    # A later author-initiated edit is a new workflow. In-flight recovery and
    # all descendants of an unfinished delivery retain the original deadline.
    return not (export.get('status')=='completed' and export.get('paper_hash')==(output or {}).get('paper_hash'))


def check(task, now=None):
    value = policy(task)
    if not value:
        return
    now = time.time() if now is None else now
    if now >= value['deadline_at']:
        error = TimeoutError('整篇24小时交付时限已到，已保留候选、回执和未知费用；未将待审稿计为完成')
        error.failure_phase = 'policy_before_http'
        raise error
    if value['root_task_id'] != task['id']:
        root = db.one('SELECT id,project_id,status,cancel_requested FROM tasks WHERE id=?',
                      (value['root_task_id'],))
        if not root or root['project_id'] != task['project_id'] or root['cancel_requested']:
            raise InterruptedError('整篇父任务已取消或不存在，不能继续派发')


def effective_config(task, cfg, *, review=False):
    value = policy(task)
    if not value:
        return cfg
    result = dict(cfg)
    result['context_limit'] = max(1, int(cfg.get('context_limit', 100000) * value['context_fraction']))
    if review:
        result['max_output_tokens'] = min(int(cfg.get('max_output_tokens', 8192)),
                                          value['review_output_tokens'])
    return result


def draft_output_limit(task, section, cfg):
    """Grow only a priced, confirmed truncated response within the configured cap."""
    cap=int(cfg.get('max_output_tokens',8192))
    normal=4096 if section['kind']=='abstract' else max(8192,int(section['target_words'])*5+2048)
    owner=task.get('parent_task_id') or task['id']
    for run in db.rows("SELECT manifest FROM generation_runs WHERE task_id=? AND project_id=? AND status='completed_invalid' AND cost IS NOT NULL AND error=?",
                       (owner,task['project_id'],'模型输出被截断，请减少单次篇幅或调整输出上限')):
        manifest=db.loads(run['manifest'],{})
        if manifest.get('section_id')!=section['id']:continue
        previous=(manifest.get('request_options') or {}).get('max_output_tokens')
        if type(previous) is int:normal=max(normal,previous*2)
    return min(cap,normal)


REVIEW_STAGES = frozenset({'semantic_review', 'discourse_review', 'semantic_format_repair',
    'discourse_format_repair', 'paper_chunk', 'paper_chunk_coverage', 'paper_cross_passages',
    'paper_cross_coverage', 'paper_navigation'})


def request_manifest(task, manifest, stage):
    value = policy(task)
    if not value:
        return manifest
    result = deepcopy(manifest)
    already_scoped=result.get('delivery_policy_version')==value['version']
    result['delivery_policy_version'] = value['version']
    from . import provider
    options = result.setdefault('request_options', {})
    base_limit=int(provider.config().get('context_limit',100000))
    target=base_limit if already_scoped and 'context_limit' in options else int(base_limit*value['context_fraction'])
    options['context_limit'] = min(int(options.get('context_limit',base_limit)),target)
    if stage in REVIEW_STAGES:
        options['max_output_tokens'] = min(int(options.get('max_output_tokens',
            provider.config().get('max_output_tokens', 8192))), value['review_output_tokens'])
    return result


def review_prompt(task, stage):
    if not policy(task) or stage not in REVIEW_STAGES:
        return ''
    return ('\n限时核验输出协议：仅输出本阶段约定JSON，逐项保留全部必需回执和问题。'
            '通过项用简短状态及必要的逐字依据定位；问题项说明具体条件和最小修改方向。'
            'reason、summary不重复复述章节或规则，每项理由尽量不超过60字。'
            '不得输出思维链、论文正文或完整替换稿；不得为节省输出省略ID、依据、阻塞或覆盖声明。')


def format_attempts(task, legacy):
    value = policy(task)
    return min(legacy, value['format_attempts']) if value else legacy


def scope_context(task, request):
    """Remove unrelated chapter copies; never alter source text or required reads."""
    if not policy(task):
        return request
    result = deepcopy(request)
    section = result.get('section') or {}
    if section.get('kind') in ('abstract', 'abstract_en', 'conclusion'):
        return result
    dependencies = section.get('dependencies') or []
    if isinstance(dependencies, str):
        dependencies = db.loads(dependencies, [])
    required = set(dependencies)
    omitted = []
    from .writing_agent.common import digest
    for field in ('paper_draft_sections', 'related_sections'):
        kept = []
        for row in result.get(field, []):
            sid = row.get('section_id') or row.get('id')
            if (sid in required or row.get('scope') == 'full_required_dependency'
                    or row.get('relation') in ('dependency', 'required')):
                kept.append(row)
            else:
                omitted.append({'section_id': sid})
        if field in result:
            result[field] = kept
    if omitted:
        result['delivery_context_scope'] = {
            'version': VERSION, 'omitted_chapters': omitted,
            'global_coherence_checked': False,
            'policy': '未提供的其他章节未在本阶段核查；完整正文将在最终跨章检查中提供。'}
    return result


def optional_allowed(task, now=None):
    value = policy(task)
    if not value:
        return True
    now = time.time() if now is None else now
    if now >= value['started_at'] + value['target_seconds'] - value['closing_reserve_seconds']:
        return False
    root = db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',
                  (value['root_task_id'], task['project_id']))
    if not root:
        return False
    from .paper_work_budget import family, ceiling
    from .budget_usage import charge_tasks
    original = payload(root).get('budget_limit')
    if type(original) not in (int, float) or not math.isfinite(original) or original <= 0:
        return False
    ancestor, identities = family(task['project_id'], root)
    maximum = ceiling(task['project_id'], ancestor['id'], payload(ancestor)['budget_limit'])
    occupied = charge_tasks(task['project_id'], identities)
    return maximum - occupied > maximum * value['closing_budget_fraction']


def status(task, output=None, now=None):
    value = policy(task)
    if not value:
        return {'enabled': False}
    now = time.time() if now is None else now
    pending = [row['section_id'] for row in (output or {}).get('paper_sections', [])
               if (row.get('delivery_review') or {}).get('status') == 'pending']
    export=(output or {}).get('delivery_export') or {}
    delivered=(export.get('status')=='completed' and export.get('paper_hash')==(output or {}).get('paper_hash')
               and type(export.get('completed_at')) in (int,float)
               and export['completed_at']<=value['deadline_at'])
    observed=export['completed_at'] if delivered else now
    remaining = max(0., value['deadline_at'] - observed)
    return {'enabled': True, 'version': value['version'],
        **({'acceleration_version':ACCELERATION,'optimization_target_seconds':8*3600,
             'pipeline':(output or {}).get('delivery_pipeline',{})} if accelerated(task) else {}),
        'deadline_at': datetime.fromtimestamp(value['deadline_at'], timezone.utc).isoformat(),
        'target_seconds': value['target_seconds'], 'elapsed_seconds': max(0., observed-value['started_at']),
        'remaining_seconds': remaining, 'pending_section_ids': pending,
        'closing_only': observed >= value['started_at']+value['target_seconds']-value['closing_reserve_seconds'],
        'deadline_exceeded': remaining == 0 and not delivered,
        'completed':delivered,'export':export,
        'time_guaranteed': False, 'quality_gate_preserved': True}
