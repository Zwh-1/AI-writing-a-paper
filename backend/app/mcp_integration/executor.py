"""Durable call/attempt/result execution; no network operations inside write transactions."""
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from .. import db, security, tasks
from . import registry, catalog, policy, billing, client, normalization
from .contracts import CallRequest, canonical, digest, fail, validate_arguments

TERMINAL = ('completed', 'failed_known', 'denied', 'budget_blocked', 'cancelled_before_send')


class CallFailure(HTTPException):
    def __init__(self, code, state):
        self.task_status = 'outcome_unknown' if state == 'outcome_unknown' else 'incomplete' if state in ('awaiting_input', 'needs_review') else 'failed'
        super().__init__(409, {'code': code, 'message': 'MCP调用等待处理；原始响应、调用记录及费用已保留'})


def assert_owner(task):
    current = db.one('SELECT attempt,status FROM tasks WHERE id=? AND project_id=?', (task['id'], task['project_id']))
    if not current or current['attempt'] != task.get('attempt', 0) or current['status'] != 'running':
        fail('STALE_LEASE', '旧任务代次不能发送或提交MCP结果', 409)


def get(pid, identity, with_result=True):
    row = registry.owned('mcp_calls', pid, identity)
    row['request'] = db.loads(row.pop('request_json'), {})
    if row['state'] == 'awaiting_input':
        from .legacy_inputs import pending
        row['legacy_inputs'] = pending(pid, identity)
    if with_result and row['result_id']:
        saved = registry.owned('mcp_results', pid, row['result_id'])
        result = db.loads(security.safe_object(saved['normalized_blob']).read_text(encoding='utf-8'), {})
        policy.source_check(pid, result.get('source_refs', []), remote=True)
        row['result'] = result; row['import_receipt'] = db.loads(saved['domain_json'], {})
    return row


def resolve(pid, request):
    binding = registry.binding(pid, request['binding_id'])
    if binding['revision'] != request['expected_binding_revision']: fail('REVISION_CONFLICT', '绑定版本已变化', 409)
    service = registry.server(pid, binding['server_id'], binding['server_revision_id'])
    if service['state'] != 'enabled': fail('MCP_DISABLED', '服务已停用', 403)
    if service['config']['account_fingerprint'] != registry.server(pid, binding['server_id'])['config']['account_fingerprint']:
        fail('ACCOUNT_CHANGED', '服务账号已变化，请重新发现目录并确认项目绑定', 409)
    saved = catalog.get(pid, request['catalog_id'])
    if saved['server_revision_id'] != binding['server_revision_id']: fail('REVISION_CONFLICT', '目录版本不属于此绑定', 409)
    entry = next((r for r in saved['entries'] if r['kind'] == request['operation']['kind'] and r['name'] == request['operation']['name']), None)
    if not entry or entry.get('disabled'): fail('TOOL_DENIED', '操作未发现或Schema不受支持', 403)
    validate_arguments(entry['input_schema'], request['arguments'])
    binding = policy.priced_binding(binding, request)
    policy.preflight(pid, binding, service['config'], entry, request)
    return binding, service, entry


def authorized_result(pid, identity):
    row = get(pid, identity)
    resolve(pid, row['request'])
    return row


def resolved_continuation(pid, identity):
    """Read an explicitly submitted input chain without sending any request."""
    seen=set()
    for _ in range(16):
        if identity in seen:fail('CONTINUATION_CONFLICT','补充输入链出现循环',409)
        seen.add(identity);row=authorized_result(pid,identity)
        if row['state']!='continued':return row
        child=db.one('SELECT call_id FROM mcp_continuations WHERE project_id=? AND parent_call_id=?',(pid,identity))
        if not child:fail('CONTINUATION_CONFLICT','原调用缺少补充输入记录',409)
        identity=child['call_id']
    fail('CONTINUATION_CONFLICT','补充输入链超过上限',409)


def prepare(pid, body, task=None, enqueue=True, step_id=None, continuation_parent=None):
    request = CallRequest.model_validate(body).model_dump()
    stamp = digest({k: v for k, v in request.items() if k != 'idempotency_key'})
    prior = db.one('SELECT id,request_hash FROM mcp_calls WHERE project_id=? AND logical_key=?', (pid, request['idempotency_key']))
    if prior:
        if prior['request_hash'] != stamp: fail('IDEMPOTENCY_CONFLICT', '相同调用键不能改变参数', 409)
        # Current permission must also hold when reusing cached results.
        resolve(pid, request)
        return get(pid, prior['id'])
    binding, service, entry = resolve(pid, request)
    if task:
        frozen = registry.task_snapshot(task)
        selected = next((b for b in frozen.get('bindings', []) if b['binding']['id'] == binding['id']), None)
        if not selected or selected['catalog_id'] != request['catalog_id'] or selected['binding']['revision'] != binding['revision']:
            fail('SNAPSHOT_CONFLICT', '任务冻结目录中没有此操作', 403)
    identity = db.uid(); now = db.now()
    budget_scope = {}
    if step_id:
        step = db.one('SELECT st.session_id,st.task_id FROM writing_steps st JOIN writing_sessions s ON s.id=st.session_id WHERE st.id=? AND s.project_id=?', (step_id, pid))
        if not step or not task or step['task_id'] != task['id']: fail('NOT_FOUND', '取材步骤不属于当前任务', 404)
        budget_scope = {'writing_session_id': step['session_id'], 'writing_step_id': step_id, 'writing_parent_task_id': task['id'], 'stage': 'investigate'}
    from ..deepagent_runtime.context import current as research_scope
    budget_scope.update(research_scope())
    if continuation_parent:
        original=get(pid,continuation_parent,False)
        if original['state']!='awaiting_input' or {k:v for k,v in original['request'].items() if k!='idempotency_key'}!={k:v for k,v in request.items() if k!='idempotency_key'}:
            fail('CONTINUATION_CONFLICT','补充输入必须保留原调用参数',409)
        budget_scope={**db.loads(original['budget_scope_json'],{}),**budget_scope}
    with db.transaction():
        prior = db.one('SELECT id,request_hash FROM mcp_calls WHERE project_id=? AND logical_key=?', (pid, request['idempotency_key']))
        if prior:
            if prior['request_hash'] != stamp: fail('IDEMPOTENCY_CONFLICT', '并发调用参数发生冲突', 409)
            return get(pid, prior['id'])
        # One approval authorizes one logical call. Idempotent replay uses that
        # call; a different key cannot turn a single approval into repeated writes.
        if request.get('intent_id') and db.one('SELECT id FROM mcp_calls WHERE project_id=? AND intent_id=?', (pid, request['intent_id'])):
            parent = get(pid, continuation_parent, False) if continuation_parent else None
            if not parent or parent['state'] != 'awaiting_input' or parent['intent_id'] != request['intent_id'] or {k: v for k, v in parent['request'].items() if k != 'idempotency_key'} != {k: v for k, v in request.items() if k != 'idempotency_key'}:
                fail('INTENT_ALREADY_USED', '此写入授权已用于另一调用，请重新预览并批准', 409)
        db.execute('INSERT INTO mcp_calls(id,project_id,task_id,step_id,budget_scope_json,logical_key,request_hash,request_json,binding_id,binding_revision,catalog_id,state,intent_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (identity, pid, task['id'] if task else None, step_id, db.dumps(budget_scope), request['idempotency_key'], stamp, db.dumps(request), binding['id'], binding['revision'], request['catalog_id'], 'prepared', request.get('intent_id'), now, now))
        if enqueue and not task:
            queued = tasks.enqueue(pid, 'mcp_call', {'call_id': identity}, key='mcp:' + identity)
            db.execute('UPDATE mcp_calls SET task_id=? WHERE id=?', (queued['id'], identity))
    return get(pid, identity)


def run(task, identity):
    pid = task['project_id']; row = get(pid, identity, False); request = row['request']
    if row['task_id'] != task['id']: fail('NOT_FOUND', '调用不属于此任务', 404)
    binding, service, entry = resolve(pid, request)
    if row['state'] in TERMINAL: return get(pid, identity)
    if row['state'] in ('sending', 'outcome_unknown', 'needs_review', 'awaiting_input', 'continued'):
        raise CallFailure('CALL_REQUIRES_REVIEW', row['state'])
    assert_owner(task)
    if row['state'] == 'response_received':
        saved = db.one('SELECT * FROM mcp_call_attempts WHERE call_id=? AND raw_blob IS NOT NULL ORDER BY attempt_no DESC LIMIT 1', (identity,))
        if not saved: raise CallFailure('RAW_RESPONSE_MISSING', 'needs_review')
        raw = db.loads(security.safe_object(saved['raw_blob']).read_text(encoding='utf-8'), {})
        return commit_response(task, identity, saved['id'], saved['raw_blob'], raw, entry, binding, saved['protocol_version'])
    epoch = task.get('attempt', 0); sent = False
    def active():
        current = db.one('SELECT * FROM tasks WHERE id=? AND project_id=?', (task['id'], pid))
        return current and current['attempt'] == epoch and current['status'] == 'running' and not current['cancel_requested']
    def cancelled():
        call = db.one('SELECT cancel_requested FROM mcp_calls WHERE id=?', (identity,))
        return not active() or not call or bool(call['cancel_requested']) or registry.server(pid, binding['server_id'])['state'] != 'enabled'
    if cancelled():
        db.execute("UPDATE mcp_calls SET state='cancelled_before_send',updated_at=? WHERE id=?", (db.now(), identity))
        return get(pid, identity)
    attempt_id = db.uid()
    with db.transaction() as connection:
        current = get(pid, identity, False)
        assert_owner(task)
        if current['state'] not in ('prepared', 'reserved'): fail('CALL_BUSY', '调用已由其他执行器接管', 409)
        prior_attempt = db.one('SELECT * FROM mcp_call_attempts WHERE call_id=? ORDER BY attempt_no DESC LIMIT 1', (identity,))
        if prior_attempt and prior_attempt['sent_at']: raise CallFailure('CALL_REQUIRES_REVIEW', 'outcome_unknown')
        try: billing.reserve(pid, row, binding)
        except HTTPException as error:
            # Re-raising outside would roll this state back, so the task reports it after commit.
            code = error.detail.get('code', 'BUDGET_BLOCKED') if isinstance(error.detail, dict) else 'BUDGET_BLOCKED'
            connection.execute("UPDATE mcp_calls SET state='budget_blocked',error_code=?,updated_at=? WHERE id=?", (code, db.now(), identity))
            blocked = True
        else:
            blocked = False
            connection.execute("UPDATE mcp_calls SET state='reserved',lease_epoch=?,updated_at=? WHERE id=?", (epoch, db.now(), identity))
            if prior_attempt:
                connection.execute("UPDATE mcp_call_attempts SET phase='abandoned_before_send',ended_at=? WHERE id=?", (db.now(), prior_attempt['id']))
            connection.execute('INSERT INTO mcp_call_attempts(id,project_id,call_id,attempt_no,phase,started_at) VALUES(?,?,?,?,?,?)',
                (attempt_id, pid, identity, prior_attempt['attempt_no'] + 1 if prior_attempt else 1, 'prepared', db.now()))
    if blocked: return get(pid, identity)
    def before_send():
        nonlocal sent
        with db.transaction():
            assert_owner(task)
            if cancelled(): raise InterruptedError('发送前取消')
            resolve(pid, request)
            if db.one("SELECT COUNT(*) n FROM mcp_calls WHERE project_id=? AND state='sending'", (pid,))['n'] >= 2:
                fail('CONCURRENCY_LIMIT', '项目外部并发上限为2', 409)
            current = get(pid, identity, False)
            if current['state'] != 'reserved' or current['lease_epoch'] != epoch: fail('STALE_LEASE', '此调用已由其他代次接管', 409)
            db.execute("UPDATE mcp_calls SET state='sending',updated_at=? WHERE id=? AND lease_epoch=?", (db.now(), identity, epoch))
            db.execute("UPDATE mcp_call_attempts SET phase='sending',sent_at=? WHERE id=?", (db.now(), attempt_id))
            sent = True
    raw_blob = None
    try:
        from .inputs import for_call
        continuation = for_call(identity)
        from .legacy_inputs import callback
        legacy_callback = callback(task, identity)
        from .api_providers import managed_profile
        routed = managed_profile(pid, binding, service['config'], request)
        if routed:
            business_id, saved_profile = routed
            if saved_profile['mode'] == 'demo':
                from .providers import demo
                before_send()
                raw, version = {'structuredContent': demo(business_id, request['arguments']), 'content': []}, 'yantai.demo.v1'
            else:
                from .api_providers import execute as execute_api
                raw = execute_api(pid, business_id, request['arguments'], saved_profile, before_send, cancelled, identity)
                version = 'yantai.api.v1'
        else:
            raw, version = client.sync(client.invoke(pid, service['config'], service['id'], entry, request['arguments'], binding['policy']['timeout_seconds'], before_send, cancelled, continuation, legacy_callback))
        raw_blob = security.put_blob(canonical(raw).encode('utf-8'))
        # Persist raw response before normalization. Recovery can validate it without another send.
        with db.transaction():
            db.execute("UPDATE mcp_call_attempts SET phase='response_received',raw_blob=?,protocol_version=?,ended_at=? WHERE id=?", (raw_blob, version, db.now(), attempt_id))
            owner = db.one('SELECT attempt,status FROM tasks WHERE id=?', (task['id'],))
            if owner and owner['attempt'] == epoch and owner['status'] == 'running':
                db.execute("UPDATE mcp_calls SET state='response_received',updated_at=? WHERE id=? AND lease_epoch=?", (db.now(), identity, epoch))
        return commit_response(task, identity, attempt_id, raw_blob, raw, entry, binding, version)
    except Exception as error:
        from mcp.shared.exceptions import MCPError
        def leaves(item):
            if isinstance(item, BaseExceptionGroup): return [child for group in item.exceptions for child in leaves(group)]
            return [item]
        errors = leaves(error)
        primary = errors[0]
        code = primary.detail.get('code', 'MCP_ERROR') if isinstance(primary, HTTPException) and isinstance(primary.detail, dict) else type(primary).__name__
        from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT
        known_response = all(isinstance(item, MCPError) and item.code not in (CONNECTION_CLOSED, REQUEST_TIMEOUT) for item in errors)
        state = 'failed_known' if raw_blob or known_response else 'cancelled_before_send' if not sent and isinstance(error, InterruptedError) else 'failed_known' if not sent else 'outcome_unknown'
        with db.transaction():
            owner = db.one('SELECT attempt,status FROM tasks WHERE id=?', (task['id'],))
            if not owner or owner['attempt'] != epoch or owner['status'] != 'running':
                # The raw receipt belongs to this attempt, but a late worker may not
                # overwrite a successor's state or release its retained reservation.
                raise CallFailure('STALE_LEASE', 'needs_review') from None
            db.execute('UPDATE mcp_calls SET state=?,error_code=?,updated_at=? WHERE id=? AND lease_epoch=?', (state, code, db.now(), identity, epoch))
            db.execute('UPDATE mcp_call_attempts SET phase=?,failure_code=?,ended_at=? WHERE id=?', (state, code, db.now(), attempt_id))
            billing.finish(identity, sent=sent, completed=known_response or bool(raw_blob))
        # Error details may contain remote text/secrets; only a stable code enters task logs.
        raise CallFailure(code, state) from None


def commit_response(task, identity, attempt_id, raw_blob, raw, entry, binding, version):
    try:
        normalized = normalization.normalize(raw, entry, binding['policy']['max_result_bytes'])
        from .jobs import capture
        remote_job = capture(task['project_id'], identity, entry, binding, normalized)
        request = get(task['project_id'], identity, False)['request']
        if request.get('business_id') and normalized['outcome'] == 'succeeded':
            from . import adapters
            normalized = adapters.normalize(request['business_id'], normalized.get('structured_data'), normalized, binding['policy']['max_result_bytes'])
    except HTTPException as error:
        remote_job = None
        normalized = {'schema': 'mcp.result.v1', 'outcome': 'invalid', 'content': [], 'source_refs': [],
                      'error_code': error.detail.get('code', 'RESULT_INVALID'), 'read_scope': 'not_provided'}
    from .domains import collect_refs
    refs = collect_refs(task['project_id'], raw) if registry.server(task['project_id'], binding['server_id'], binding['server_revision_id'])['config']['builtin'] else []
    normalized.update(call_id=identity, protocol_version=version, source_refs=refs, provider=binding['server_id'], retrieved_at=db.now())
    normalized_blob = security.put_blob(canonical(normalized).encode('utf-8')); result_id = db.uid()
    state = 'awaiting_input' if normalized['outcome'] == 'input_required' else 'completed'
    with db.transaction():
        assert_owner(task)
        prior = db.one('SELECT id FROM mcp_results WHERE call_id=? AND attempt_id=?', (identity, attempt_id))
        if prior: return get(task['project_id'], identity)
        db.execute('INSERT INTO mcp_results VALUES(?,?,?,?,?,?,?,?,?,?)',
            (result_id, task['project_id'], identity, attempt_id, raw_blob, normalized_blob, digest(raw), db.dumps({'outcome': normalized['outcome'], 'protocol_version': version}), '{}', db.now()))
        db.execute('UPDATE mcp_calls SET result_id=?,state=?,outcome=?,updated_at=? WHERE id=?', (result_id, state, normalized['outcome'], db.now(), identity))
        if remote_job:
            db.execute('INSERT OR IGNORE INTO mcp_jobs VALUES(?,?,?,?,?,?,?,?,?)', (db.uid(), task['project_id'], identity, remote_job['remote_id'], canonical(remote_job['contract']), remote_job['state'], None, db.now(), db.now()))
        db.execute("UPDATE mcp_call_attempts SET phase='committed',ended_at=? WHERE id=?", (db.now(), attempt_id))
        billing.finish(identity, sent=True, completed=state == 'completed')
    return get(task['project_id'], identity)


def cancel(pid, identity):
    with db.transaction():
        row = get(pid, identity, False)
        db.execute('UPDATE mcp_calls SET cancel_requested=1,updated_at=? WHERE id=?', (db.now(), identity))
        if row['task_id']: db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?', (row['task_id'],))
        if row['state'] in ('prepared', 'reserved'):
            db.execute("UPDATE mcp_calls SET state='cancelled_before_send' WHERE id=?", (identity,)); billing.finish(identity, sent=False, completed=False)
    return get(pid, identity)


def intent(pid, body):
    request = CallRequest.model_validate(body).model_dump()
    identity = {k: request.get(k) for k in ('binding_id', 'expected_binding_revision', 'catalog_id', 'operation', 'arguments', 'source_refs', 'purpose')}
    registry.binding(pid, request['binding_id'])
    key = db.uid(); stamp = db.now(); expiry = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
    db.execute('INSERT INTO mcp_write_intents VALUES(?,?,?,?,?,?,?,?)', (key, pid, digest(identity), db.dumps(identity), 'pending', expiry, None, stamp))
    return registry.owned('mcp_write_intents', pid, key)
