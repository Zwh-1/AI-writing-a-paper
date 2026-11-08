"""Provider-declared remote job receipts; polling never resubmits the start tool."""
from .. import db, security
from .contracts import canonical, digest, fail

STATES = {'pending', 'running', 'completed', 'failed', 'cancelled', 'outcome_unknown'}


def capture(pid, call_id, entry, binding, normalized):
    contract = binding['policy'].get('job_contracts', {}).get(entry['name'])
    data = normalized.get('structured_data')
    if not contract or not isinstance(data, dict): return None
    remote = data.get(contract.get('job_id_field', 'job_id'))
    state = data.get(contract.get('state_field', 'state'), 'pending')
    if not isinstance(remote, str) or not remote or len(remote) > 500 or state not in STATES: fail('INVALID_JOB_RECEIPT', '远端任务回执缺少稳定ID或有效状态')
    normalized.update(remote_job={'id': remote, 'state': state}, outcome='remote_pending' if state in ('pending', 'running') else normalized['outcome'])
    return {'remote_id': remote, 'state': state, 'contract': {**contract, '_controls': []}}


@db.atomic
def get(pid, identity):
    from .registry import owned
    from .executor import authorized_result
    row = owned('mcp_jobs', pid, identity); parent = authorized_result(pid, row['call_id'])
    contract = db.loads(row['contract_json'], {})
    for control in contract.get('_controls', []):
        if control.get('consumed'): continue
        call = authorized_result(pid, control['call_id'])
        if call['state'] == 'outcome_unknown':
            if row['state'] not in ('completed', 'failed', 'cancelled'): row['state'] = 'outcome_unknown'
            control['consumed'] = True
        elif call['state'] == 'completed' and call.get('result', {}).get('outcome') == 'succeeded':
            data = call['result'].get('structured_data')
            if not isinstance(data, dict): fail('INVALID_JOB_RECEIPT', '远端任务状态必须为结构化对象')
            state = data.get(contract.get('state_field', 'state'))
            if state not in STATES: fail('INVALID_JOB_RECEIPT', '远端任务返回未知状态')
            remote = data.get(contract.get('job_id_field', 'job_id'), row['remote_id'])
            if remote != row['remote_id']: fail('JOB_ID_MISMATCH', '状态回执属于另一个远端任务', 409)
            # A late status response cannot regress an observed terminal state.
            if row['state'] not in ('completed', 'failed', 'cancelled'):
                row['state'] = state
                row['receipt_blob'] = security.put_blob(canonical(data).encode())
                contract['_receipt_call_id'] = call['id']
            control['consumed'] = True
        elif call['state'] in ('failed_known', 'cancelled_before_send', 'denied', 'budget_blocked'):
            control['consumed'] = True
    db.execute('UPDATE mcp_jobs SET state=?,receipt_blob=?,contract_json=?,updated_at=? WHERE id=?', (row['state'], row['receipt_blob'], canonical(contract), db.now(), identity))
    return {k: v for k, v in row.items() if k != 'contract_json'} | {'controls': contract.get('_controls', []), 'result': db.loads(security.safe_object(row['receipt_blob']).read_text(encoding='utf-8'), {}) if row['receipt_blob'] else None}


def domain_call(pid, call):
    """Expose final data with both start and status receipts; never rewrite raw bytes."""
    row = db.one('SELECT * FROM mcp_jobs WHERE project_id=? AND call_id=?', (pid, call['id']))
    if not row: return call
    job = get(pid, row['id'])
    if job['state'] != 'completed': fail('JOB_NOT_COMPLETED', '远端任务尚未完成，启动回执不能采用为最终产物', 409)
    row = db.one('SELECT * FROM mcp_jobs WHERE id=? AND project_id=?', (row['id'], pid))
    contract = db.loads(row['contract_json'], {})
    data = (job.get('result') or {}).get(contract.get('result_field', 'result'))
    if not isinstance(data, dict): fail('JOB_RESULT_INVALID', '完成回执没有符合约定的最终业务对象', 409)
    from .adapters import normalize
    from . import normalization, executor
    controls = [c for c in job['controls'] if c.get('consumed')]
    if not controls: fail('JOB_RESULT_INVALID', '缺少最终状态调用证据', 409)
    status_call = executor.authorized_result(pid, contract.get('_receipt_call_id', controls[-1]['call_id']))
    normalized = normalization.normalize({'structuredContent': data, 'content': []}, {'kind': 'tool', 'output_schema': None}, 8*1024*1024)
    if call['request'].get('business_id'):
        normalized = normalize(call['request']['business_id'], data, normalized, 8*1024*1024)
    normalized.update({key: call['result'][key] for key in ('provider', 'retrieved_at', 'call_id', 'protocol_version')})
    normalized['source_refs'] = call['result'].get('source_refs', []) + status_call['result'].get('source_refs', [])
    normalized['final_job_receipt'] = {'job_id': row['id'], 'status_call_id': status_call['id'], 'sha256': job['receipt_blob']}
    return {**call, 'outcome': 'succeeded', 'result': normalized}


def action(pid, identity, kind, key, intent_id=None):
    from . import executor, registry
    with db.transaction():
        row = get(pid, identity)
        if row['state'] in ('completed', 'failed', 'cancelled'): return {'job': row, 'call': None}
        if kind not in ('status', 'cancel'): fail('INVALID_JOB_ACTION', '只支持状态查询与取消')
        saved = registry.owned('mcp_jobs', pid, identity); contract = db.loads(saved['contract_json'], {})
        controls = contract.get('_controls', [])
        pending = next((c for c in reversed(controls) if not c.get('consumed')), None)
        if pending: return {'job': row, 'call': executor.get(pid, pending['call_id'])}
        if row['state'] == 'outcome_unknown' and kind == 'cancel': fail('JOB_CANCEL_UNKNOWN', '上次取消结果未知，请先查询状态，不自动重复取消', 409)
        parent = executor.authorized_result(pid, row['call_id'])
        operation = contract.get(kind + '_operation')
        if not operation: fail('JOB_ACTION_UNSUPPORTED', '提供方没有登记此任务操作', 409)
        body = {**parent['request'], 'business_id': None, 'operation': {'kind': 'tool', 'name': operation},
                'arguments': {contract.get('id_argument', 'job_id'): row['remote_id']}, 'idempotency_key': 'job:' + digest([identity, kind, key]), 'intent_id': intent_id}
        call = executor.prepare(pid, body)
        controls.append({'call_id': call['id'], 'kind': kind, 'consumed': False})
        contract['_controls'] = controls
        db.execute('UPDATE mcp_jobs SET contract_json=?,updated_at=? WHERE id=?', (canonical(contract), db.now(), identity))
        return {'job': row, 'call': call}


def cancel_intent(pid, identity, key):
    from . import executor, registry
    row = get(pid, identity)
    if row['state'] in ('completed', 'failed', 'cancelled'): fail('JOB_ALREADY_TERMINAL', '远端任务已结束', 409)
    saved = registry.owned('mcp_jobs', pid, identity); contract = db.loads(saved['contract_json'], {})
    if not contract.get('cancel_operation'): fail('JOB_ACTION_UNSUPPORTED', '提供方没有登记取消合同', 409)
    parent = executor.authorized_result(pid, row['call_id'])
    body = {**parent['request'], 'business_id': None, 'operation': {'kind': 'tool', 'name': contract['cancel_operation']},
            'arguments': {contract.get('id_argument', 'job_id'): row['remote_id']}, 'idempotency_key': 'job:' + digest([identity, 'cancel', key]), 'intent_id': None}
    return {'intent': executor.intent(pid, body), 'request_key': key, 'job_id': identity}
