"""Explicit user continuations; opaque server state never changes original arguments."""
import re
from .. import db, security
from .contracts import canonical, digest, fail, validate_arguments


def for_call(identity):
    row = db.one('SELECT * FROM mcp_continuations WHERE call_id=?', (identity,))
    if not row: return None
    state = db.loads(security.safe_object(row['request_state_blob']).read_text(encoding='utf-8')) if row['request_state_blob'] else None
    return {'request_state': state, 'input_responses': db.loads(security.safe_object(row['responses_blob']).read_text(encoding='utf-8'), {})}


def check_form(params):
    if params.get('mode', 'form') == 'form':
        schema = params.get('requestedSchema', params.get('requested_schema', {}))
        from .contracts import validate_schema
        validate_schema(schema)
        if any(re.search(r'password|secret|token|credential|密[码钥]|凭据', name, re.I) for name in schema.get('properties', {})):
            fail('SENSITIVE_INPUT_DENIED', '秘密须通过专用授权流程，不能作为普通补充输入', 403)


def clean_responses(requests, responses):
    if set(responses) != set(requests): fail('INVALID_INPUT_RESPONSE', '答案须与等待中的请求ID一一对应')
    from mcp_types import ElicitResult
    from pydantic import ValidationError
    clean = {}
    for key, request in requests.items():
        if request['method'] != 'elicitation/create': fail('INPUT_CAPABILITY_DENIED', '不开放服务端采样或roots扩权', 403)
        params = request.get('params', {}); check_form(params)
        try: response = ElicitResult.model_validate(responses[key])
        except ValidationError: fail('INVALID_INPUT_RESPONSE', '补充答案不符合请求格式')
        if response.action == 'accept':
            if params.get('mode', 'form') == 'url':
                if response.content: fail('INVALID_INPUT_RESPONSE', 'URL确认不能提交凭据或表单值')
            else: validate_arguments(params.get('requestedSchema', params.get('requested_schema', {})), response.content or {})
        elif response.content: fail('INVALID_INPUT_RESPONSE', '拒绝或取消不能带入表单值')
        clean[key] = response.model_dump(mode='json', by_alias=True, exclude_none=True)
    return clean


def submit(pid, identity, body):
    from . import executor
    if set(body) != {'input_responses'} or not isinstance(body['input_responses'], dict):
        fail('INVALID_INPUT_RESPONSE', '仅接受用户填写的input_responses')
    responses = body['input_responses']
    if len(canonical(responses).encode('utf-8')) > 32000: fail('INPUT_TOO_LARGE', '补充输入过长')
    with db.transaction():
        parent = executor.authorized_result(pid, identity)
        if db.one('SELECT id FROM mcp_legacy_inputs WHERE project_id=? AND call_id=?', (pid, identity)):
            from .legacy_inputs import submit as submit_legacy
            return submit_legacy(pid, parent, responses)
        prior = db.one('SELECT * FROM mcp_continuations WHERE project_id=? AND parent_call_id=?', (pid, identity))
        if prior:
            if for_call(prior['call_id'])['input_responses'] != responses: fail('IDEMPOTENCY_CONFLICT', '同一补充输入不能改变答案', 409)
            return executor.get(pid, prior['call_id'])
        if parent['state'] != 'awaiting_input': fail('INPUT_NOT_PENDING', '此调用未等待补充输入', 409)
        pending = parent['result']['input_request']
        requests = pending.get('inputRequests', pending.get('input_requests', {})) or {}
        clean = clean_responses(requests, responses)
        original = parent['request']
        # Existing side-effect approvals bind exact arguments. Continuations never
        # substitute a new tool, target, account, or expanded argument set.
        child = executor.prepare(pid, {**original, 'idempotency_key': 'input:' + digest([identity, clean])}, continuation_parent=identity)
        raw_state = pending.get('requestState', pending.get('request_state'))
        state_blob = security.put_blob(canonical(raw_state).encode('utf-8')) if raw_state is not None else None
        db.execute('INSERT INTO mcp_continuations VALUES(?,?,?,?,?,?)', (child['id'], identity, pid, security.put_blob(canonical(clean).encode('utf-8')), state_blob, db.now()))
        db.execute('UPDATE mcp_calls SET parent_call_id=? WHERE id=?', (identity, child['id']))
        db.execute("UPDATE mcp_calls SET state='continued',updated_at=? WHERE id=?", (db.now(), identity))
        db.audit(pid, 'mcp_user_input_submitted', {'parent_call_id': identity, 'call_id': child['id'], 'request_ids': list(clean)})
    return executor.get(pid, child['id'])
