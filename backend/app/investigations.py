"""Internal material context shared by ordinary writing, papers and chat.

Normal tasks derive their scope from existing task inputs, without a separate
user session. Explicit records remain readable for tasks created previously.
"""
from fastapi import APIRouter, HTTPException
from . import db, security, research_records as records, resource_refs

router = APIRouter()
GOALS = {'quick_write', 'full_article', 'research'}


def _complete_record(record):
    # Read compatibility must not rewrite a historical revision or frozen task.
    return {**record, 'data':{'goal':'quick_write','section_id':None,'file_ids':[],**record['data']}}


def get(pid, identity):
    if not isinstance(identity, str) or not identity:
        raise HTTPException(422, '调查会话标识无效')
    return _complete_record(records.get(pid, identity, 'investigation'))


def _validate(pid, data, remote=False):
    if not isinstance(data.get('topic'), str) or not 1 <= len(data['topic'].strip()) <= 6000:
        raise HTTPException(422, '调查主题须为1至6000字')
    if not isinstance(data.get('goal', 'quick_write'), str) or data.get('goal', 'quick_write') not in GOALS:
        raise HTTPException(422, '调查模式无效')
    sid = data.get('section_id')
    if sid is not None and not isinstance(sid, str):
        raise HTTPException(422, '调查章节标识无效')
    if sid:
        section = security.require_section(sid)
        if section['project_id'] != pid:
            raise HTTPException(404, '调查章节不属于当前项目')
        if section['state'] == 'archived':
            raise HTTPException(409, '调查关联章节已归档，请重新选择')
    file_ids = data.get('file_ids', [])
    if not isinstance(file_ids, list) or len(file_ids) > 20 or any(not isinstance(fid, str) for fid in file_ids):
        raise HTTPException(422, '优先资料最多20份')
    for fid in file_ids:
        records.require_file(pid, fid, remote)


@router.get('/projects/{pid}/investigations')
def list_sessions(pid: str):
    return [_complete_record(record) for record in reversed(records.list_records(pid, 'investigation'))]


@router.post('/projects/{pid}/investigations')
def create(pid: str, body: dict):
    security.require_project(pid)
    data = {key: body[key] for key in ('topic', 'goal', 'section_id', 'file_ids') if key in body}
    _validate(pid, data)
    data['topic'] = data['topic'].strip()
    data['title'] = data['topic'][:80]
    return records.save(pid, 'investigation', data)


@router.get('/projects/{pid}/investigations/{identity}')
def detail(pid: str, identity: str):
    record = get(pid, identity)
    history = db.rows("""SELECT id,kind,status,phase,progress,error,created_at,updated_at
        FROM tasks WHERE project_id=? AND json_extract(payload,'$.investigation_id')=?
        ORDER BY created_at DESC,rowid DESC LIMIT 100""", (pid, identity))
    active = any(task['status'] in ('queued', 'running') for task in history)
    record['tasks'] = history
    record['status'] = 'running' if active else history[0]['status'] if history else 'ready'
    return record


@router.patch('/projects/{pid}/investigations/{identity}')
@db.atomic
def update(pid: str, identity: str, body: dict):
    record = get(pid, identity)
    if type(body.get('revision')) is not int:
        raise HTTPException(422, '请提供调查内容的当前版本')
    data = {**record['data'], **{key: body[key] for key in ('topic', 'goal', 'section_id', 'file_ids') if key in body}}
    _validate(pid, data)
    data['topic'] = data['topic'].strip()
    data['title'] = data['topic'][:80]
    return records.save(pid, 'investigation', data, identity, expected_revision=body.get('revision'))


def _task_scope(pid, kind, payload):
    """Infer the local research scope; never inherit another task's question."""
    project = security.require_project(pid)
    sid = payload.get('section_id')
    section = security.require_section(sid) if sid else None
    if section and section['project_id'] != pid:
        raise HTTPException(404, '章节不属于当前项目')
    if kind == 'write' and (payload.get('operation') in ('polish', 'translate') or section and section['kind'] == 'abstract_en'):
        return None
    topic = payload.get('instruction', '')
    if kind == 'write_paper' and payload.get('revision_instruction'):
        topic = '\n\n'.join(value for value in (topic, payload['revision_instruction']) if isinstance(value, str) and value.strip())
    files = payload.get('file_ids', [])
    search = True
    if kind == 'studio':
        capabilities = set(payload.get('agent_snapshot', {}).get('capabilities', []))
        files = files if 'document' in capabilities else []
        search = bool(payload.get('use_knowledge', True) and 'knowledge' in capabilities)
        message = records.get(pid, payload['message_id'], 'message') if payload.get('message_id') else None
        if message and message['owner_id'] != payload.get('conversation_id'):
            raise HTTPException(404, '消息不属于当前对话')
        topic = message['data']['text'] if message else ''
    if not isinstance(topic, str):
        raise HTTPException(422, '任务要求须为文字')
    topic = topic.strip() or ' · '.join(value for value in (
        project['title'], section['title'] if section else '', section.get('goal', '') if section else '',
    ) if value)
    if not isinstance(files, list) or any(not isinstance(fid, str) for fid in files):
        raise HTTPException(422, '资料范围无效')
    return {'topic': topic, 'section_id': sid, 'file_ids': files}, search


def freeze_payload(pid, kind, payload):
    """Called only by enqueue. Preparing context makes no model requests."""
    payload = {key: value for key, value in payload.items() if key != 'investigation_context'}
    identity = payload.get('investigation_id')
    supported = kind in ('write', 'write_paper') or kind == 'studio' and payload.get('action') == 'chat'
    if not supported:
        if identity is not None:
            raise HTTPException(422, '该任务不支持调查会话')
        return payload
    if identity is not None:
        record = get(pid, identity)
        expected = payload.get('investigation_revision')
        if expected is not None and expected != record['revision']:
            raise HTTPException(409, '调查内容已更新，请重新读取后启动任务')
        data = record['data']
        _validate(pid, data, remote=True)
        revision, origin, search = record['revision'], 'saved_record', True
    else:
        scope = _task_scope(pid, kind, payload)
        if scope is None:
            return payload
        data, search = scope
        revision, origin = 1, 'task_inputs'
    file_ids = list(dict.fromkeys(data.get('file_ids', [])))
    for fid in file_ids:
        records.require_file(pid, fid, True)
        if kind == 'studio':
            # The chat reader builds missing text units. Do that before taking
            # the file stamp so its first local read cannot invalidate itself.
            records.file_units(pid, fid, True)
    file_refs = [resource_refs.make(pid, 'file', fid) for fid in file_ids]
    if file_ids:
        from .document_observations import current_source_sql
        placeholders = ','.join('?' for _ in file_ids)
        hits = db.rows(f"""SELECT s.id,s.file_id FROM sources s JOIN files f ON f.id=s.file_id
            LEFT JOIN pages p ON p.id=s.page_id WHERE f.project_id=? AND f.id IN ({placeholders})
            AND {current_source_sql()} AND COALESCE(p.review_state,'')!='not_applicable'
            ORDER BY f.id,p.page_number,s.id LIMIT 41""", (pid, *file_ids))
    elif search:
        from .parsers import keyword_search
        hits = keyword_search(pid, data['topic'][:5000], kind='all', limit=12, remote=True)
    else:
        hits = []
    sources = [resource_refs.make(pid, 'source', hit['id']) for hit in hits[:40]]
    gaps = ['优先资料超过40个原文片段，本次仅提供前40个，其他内容仍需补读'] if len(hits) > 40 else []
    if payload.get('quality_experiment_id'):
        # Registered experiments own an exact material scope. Ordinary keyword
        # navigation must not introduce source aliases or unregistered files.
        from .quality_experiments import get as experiment, _load
        registered=experiment(pid,payload['quality_experiment_id'])
        case=next((c for c in _load(registered['dataset_blob']) if c['case_id']==payload.get('quality_case_id')),None)
        if case is None:raise HTTPException(422,'实验样本不存在')
        sources=case['source_refs'];resource_refs.validate(pid,sources,remote=True)
        file_ids=[];file_refs=[];gaps=[];origin='quality_registration'
    if not sources:
        gaps.append('尚未检索到可读取的原文依据，不能将调查主题当作研究结果')
    return {**payload, 'investigation_context': {
        'id': identity, 'revision': revision, 'origin': origin, 'topic': data['topic'],
        'goal': {'write': 'quick_write', 'write_paper': 'full_article', 'studio': 'research'}[kind], 'section_id': data.get('section_id'),
        'file_ids': file_ids, 'file_refs': file_refs, 'source_refs': sources, 'gaps': gaps,
        'classification': 'author_task_not_evidence',
    }}


def frozen(task):
    return db.loads(task.get('payload'), {}).get('investigation_context')


def validate(pid, context):
    # The saved task keeps its old topic when the author edits the investigation.
    # Original permissions and versions must still be current on every read.
    if context:
        if context.get('id'):
            get(pid, context['id'])
        resource_refs.validate(pid, context['file_refs'] + context['source_refs'], remote=True)


def for_model(context):
    return {key: context[key] for key in ('id', 'revision', 'topic', 'goal', 'gaps', 'classification')} | {'origin': context.get('origin', 'saved_record')}


def writing_context(pid, sid, context, max_chars=24000):
    validate(pid, context)
    from .writing_retrieval import read
    return read(pid, sid, context['source_refs'], context['topic'], max_chars=max_chars, remote=True)


def chat_context(pid, context, max_chars=24000):
    validate(pid, context)
    from .material_policy import source_context, is_research
    originals = []; remaining = max_chars; gaps = list(context['gaps'])
    for ref in context['source_refs']:
        row = db.one('SELECT s.*,f.name FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?', (ref['id'], pid))
        original = records.require_file(pid, row['file_id'], True)
        policy = source_context(original, 'research' if is_research(original) else 'guidance')
        if not policy['allowed_for_intent']:
            gaps.append(original['name'] + '的用途不允许作为本次研究依据'); continue
        if len(row['text']) > remaining:
            gaps.append(original['name'] + '的片段超出本次读取容量，尚未提供'); continue
        remaining -= len(row['text'])
        originals.append({'source_id': row['id'], 'file_id': row['file_id'], 'name': row['name'],
                          'text': row['text'], 'locator': db.loads(row['locator'], {}),
                          'source_ref': ref, 'material_use': policy})
    return originals, gaps
