"""Archive complete transport results before derived metadata can fail."""
import hashlib
import math

from . import db, security
from .ai_contracts import digest

RESULT_FIELDS = ('text', 'usage', 'cost', 'remote_id', 'request_hash', 'response_evidence',
    'provider_snapshot', 'actual_provider_credential_hash', 'stream_outcome', 'completion_evidence',
    'pool_used', 'pool_endpoint', 'pool_attempt')
CONFIG_FIELDS = ('base_url', 'protocol', 'model', 'currency', 'provider_endpoint_id',
    'input_price', 'output_price', 'cache_hit_input_price', 'cache_miss_input_price',
    'max_output_tokens', 'context_limit', 'thinking_enabled', 'reasoning_effort', 'streaming', 'agent_transport')


def _object(identity):
    raw = security.safe_object(identity).read_bytes()
    if hashlib.sha256(raw).hexdigest() != identity:
        raise ValueError('已归档模型响应的不可变哈希不匹配')
    return db.loads(raw)


def _complete(result):
    proof = result.get('completion_evidence') or result.get('stream_outcome') or {}
    return (proof.get('result_known') is True and proof.get('terminal_status') in ('stop', 'completed', 'tool_calls')
            and isinstance(result.get('text'), str) and bool(result['text'].strip())
            and (result.get('response_evidence') or {}).get('http_status') == 200)


def record(result):
    from .request_execution import _SCOPE, _event
    state = _SCOPE.get()
    attempt = (state or {}).get('last')
    if not state or not attempt or not _complete(result):
        return None
    details = db.one('SELECT prepared_blob,prepared_hash FROM provider_attempt_details WHERE attempt_id=?', (attempt['id'],))
    if not details or not details['prepared_blob']:
        return None
    prepared = _object(details['prepared_blob'])
    if details['prepared_hash'] != details['prepared_blob']:
        raise ValueError('原始请求归档哈希不匹配')
    value = {key: result[key] for key in RESULT_FIELDS if key in result}
    value['actual_provider_config'] = {key: val for key, val in result.get('actual_provider_config', state['cfg']).items()
                                       if key in CONFIG_FIELDS}
    request = {'path': prepared['path'], 'body': prepared['body']}
    proof=value.get('completion_evidence') or value.get('stream_outcome') or {}
    if proof.get('wire_hash')!=prepared.get('wire_hash') or proof['wire_hash']!=digest(request):
        raise ValueError('完整模型响应与实际发送请求不对应')
    snapshot = value.get('provider_snapshot') or {}
    if any(snapshot.get(key) != prepared['endpoint_identity'].get(key) for key in ('base_url', 'model', 'protocol')):
        raise ValueError('完整模型响应与实际连接身份不对应')
    identity = security.put_blob(db.dumps(value).encode('utf-8'))
    detail = {'result_blob': identity, 'prepared_hash': details['prepared_hash'],
              'generation_run_id': state['run_id'], 'business_accepted': False}
    _event(state, 'complete_response_archived', detail, attempt['id'])
    return identity


def restore(task, run_id):
    """Restore only an immutable complete result of this exact request, never fragments."""
    run = db.one('SELECT * FROM generation_runs WHERE id=? AND task_id=? AND project_id=?',
                 (run_id, task['id'], task['project_id']))
    if not run or run['status'] not in ('pending', 'sent', 'outcome_unknown'):
        return False
    rows = db.rows("SELECT e.detail,a.id attempt_id,a.identity,a.intent_id,d.prepared_blob,d.prepared_hash "
        "FROM request_execution_events e JOIN provider_attempts a ON a.id=e.attempt_id "
        "JOIN provider_attempt_details d ON d.attempt_id=a.id JOIN request_intent_runs r ON r.intent_id=a.intent_id "
        "WHERE r.generation_run_id=? AND e.event_type='complete_response_archived' ORDER BY e.id", (run_id,))
    rows = [row for row in rows if db.loads(row['detail'], {}).get('generation_run_id') == run_id]
    if len(rows) != 1:
        return False
    row = rows[0]; detail = db.loads(row['detail'], {})
    value = _object(detail['result_blob']); prepared = _object(row['prepared_blob'])
    if detail.get('prepared_hash') != row['prepared_hash'] or row['prepared_hash'] != row['prepared_blob'] or not _complete(value):
        raise ValueError('完整响应归档与当前请求证据不一致')
    identity = db.loads(row['identity'], {})
    proof=value.get('completion_evidence') or value.get('stream_outcome') or {}
    if proof.get('wire_hash')!=prepared.get('wire_hash') or proof['wire_hash']!=digest({'path':prepared['path'],'body':prepared['body']}):
        raise ValueError('归档响应的实际请求哈希不一致')
    if any((value.get('provider_snapshot') or {}).get(key) != identity.get(key) for key in ('base_url', 'model', 'protocol')):
        raise ValueError('归档响应连接身份不一致')
    if prepared['endpoint_identity'].get('credential_scope') != identity.get('credential_hash'):
        raise ValueError('归档响应账户范围不一致')
    cost = value.get('cost')
    if cost is not None and (type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0):
        raise ValueError('归档响应费用不可核算，保留原预留')
    from . import tasks
    tasks._validate_model_source_inputs(task['project_id'], db.loads(run['manifest'], {}))
    tasks._validate_model_presend(task, db.loads(run['manifest'], {}))
    meta = db.loads(run['manifest'], {})
    meta.update(output_blob=security.put_blob(value['text'].encode('utf-8')),
        response_evidence=value.get('response_evidence', {}), wire_request_hash=value['request_hash'],
        provider_snapshot=value['provider_snapshot'], actual_provider=value.get('actual_provider_config', {}),
        actual_provider_credential_hash=value.get('actual_provider_credential_hash', identity.get('credential_hash')),
        complete_response_archive={'result_blob': detail['result_blob'], 'attempt_id': row['attempt_id'],
                                   'restored_locally': True, 'new_model_requests': 0, 'fee_settlement': False})
    with db.transaction():
        current = db.one('SELECT attempt,status FROM tasks WHERE id=?', (task['id'],))
        if not current or current['attempt'] != task['attempt']:
            raise InterruptedError('执行代次已变化，归档响应不能覆盖新任务')
        if db.one("SELECT id FROM provider_attempts WHERE intent_id=? AND id!=? AND state IN ('send_started','response_received')",
                  (row['intent_id'], row['attempt_id'])):
            raise ValueError('同一意图还有其他在途尝试，未恢复归档')
        db.execute("UPDATE generation_runs SET status='completed',error=NULL,usage=?,cost=?,remote_id=?,manifest=? "
            "WHERE id=? AND status IN ('pending','sent','outcome_unknown')", (db.dumps(value['usage']), cost,
            value.get('remote_id'), db.dumps(meta), run_id))
        db.execute("UPDATE provider_attempts SET state='persisted',usage=?,cost=?,remote_id=?,updated_at=? WHERE id=?",
                   (db.dumps(value['usage']), cost, value.get('remote_id'), db.now(), row['attempt_id']))
        db.execute("UPDATE request_intents SET state='persisted',updated_at=? WHERE id=?", (db.now(), row['intent_id']))
        db.audit(task['project_id'], 'complete_model_response_restored_locally',
                 {'task_id': task['id'], 'run_id': run_id, 'result_blob': detail['result_blob'], 'new_model_requests': 0})
    return True


def restore_task(task):
    restored = []
    for row in db.rows("SELECT id FROM generation_runs WHERE task_id=? AND project_id=? AND status='outcome_unknown'", (task['id'], task['project_id'])):
        if restore(task, row['id']):
            restored.append(row['id'])
    return restored


def replay_key(system,user,images,manifest,cfg,key):
    from .adapter import credential_hash
    stable={name:value for name,value in manifest.items() if name not in ('automatic_retry_index',)}
    return digest({'schema':'complete_response_replay.v1','request':[system,user,images],
        'manifest':stable,'configuration':{name:cfg.get(name) for name in CONFIG_FIELDS},
        'credential':credential_hash(key)})


def replay(task,key):
    """Only locally recovered complete responses qualify for this narrow replay."""
    run=db.one("SELECT * FROM generation_runs WHERE task_id=? AND project_id=? AND status='completed' "
        "AND json_extract(manifest,'$.response_archive_replay_key')=? "
        "AND json_extract(manifest,'$.complete_response_archive.restored_locally')=1 "
        "ORDER BY created_at DESC,id DESC LIMIT 1",(task['id'],task['project_id'],key))
    if not run:return None
    meta=db.loads(run['manifest'],{})
    from . import tasks
    tasks._validate_model_source_inputs(task['project_id'],meta)
    tasks._validate_model_presend(task,meta)
    raw=security.safe_object(meta['output_blob']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=meta['output_blob']:
        raise ValueError('已恢复模型正文哈希不一致，未重发请求')
    db.audit(task['project_id'],'archived_complete_response_reused',
        {'task_id':task['id'],'run_id':run['id'],'new_model_requests':0})
    return {'text':raw.decode('utf-8'),'usage':db.loads(run['usage'],{}),'cost':run['cost'],
        'remote_id':run['remote_id'],'run_id':run['id'],'request_hash':meta.get('wire_request_hash'),
        'provider_snapshot':meta.get('provider_snapshot'),'response_evidence':meta.get('response_evidence',{}),
        'local_response_reuse':True,'complete_response_replay':True}
