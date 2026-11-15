"""Persist legacy interactive requests while the original SDK session stays alive."""
import anyio
from .. import db, security
from .contracts import canonical, fail
from .io import run as run_io


def pending(pid, call_id):
    return [{**r, 'request': db.loads(r.pop('request_json'), {})} for r in
            db.rows("SELECT id,request_json,state,created_at FROM mcp_legacy_inputs WHERE project_id=? AND call_id=? AND state='pending' ORDER BY created_at", (pid, call_id))]


def callback(task, call_id):
    async def elicit(context, params):
        from mcp_types import ElicitResult
        from .executor import assert_owner
        request = params.model_dump(mode='json', by_alias=True, exclude_none=True)
        # Reuse form and sensitive-field validation before displaying a request.
        from .inputs import check_form
        check_form(request)
        identity = db.uid()
        def admit():
            with db.transaction():
                assert_owner(task)
                db.execute('INSERT INTO mcp_legacy_inputs VALUES(?,?,?,?,?,?,?,?,?)', (identity, task['project_id'], call_id, canonical(request), None, 'pending', task.get('attempt', 0), db.now(), db.now()))
                db.execute("UPDATE mcp_calls SET state='awaiting_input',updated_at=? WHERE id=?", (db.now(), call_id))
        def poll():
            row = db.one('SELECT * FROM mcp_legacy_inputs WHERE id=?', (identity,))
            assert_owner(task)
            if row and row['state'] == 'answered':
                answer = db.loads(security.safe_object(row['response_blob']).read_text(encoding='utf-8'))
                with db.transaction():
                    assert_owner(task)
                    db.execute("UPDATE mcp_calls SET state='sending',updated_at=? WHERE id=?", (db.now(), call_id))
                    db.execute("UPDATE mcp_legacy_inputs SET state='consumed',updated_at=? WHERE id=?", (db.now(), identity))
                return answer
        def finish():
            db.execute("UPDATE mcp_legacy_inputs SET state='session_closed',updated_at=? WHERE id=? AND state='pending'", (db.now(), identity))
        try:
            await run_io(admit)
            while True:
                answer = await run_io(poll)
                if answer is not None:
                    return ElicitResult.model_validate(answer)
                await anyio.sleep(.1)
        finally:
            with anyio.CancelScope(shield=True):
                await run_io(finish)
    return elicit


def submit(pid, call, responses):
    from .inputs import clean_responses
    from .executor import get, assert_owner
    rows = db.rows("SELECT * FROM mcp_legacy_inputs WHERE project_id=? AND call_id=? AND state IN ('pending','answered','consumed') ORDER BY created_at DESC", (pid, call['id']))
    wanted = [r for r in rows if r['id'] in responses]
    if not wanted or set(responses) != {r['id'] for r in wanted}: fail('INVALID_INPUT_RESPONSE', '补充答案必须对应当前请求ID')
    clean = clean_responses({r['id']: {'method': 'elicitation/create', 'params': db.loads(r['request_json'], {})} for r in wanted}, responses)
    with db.transaction():
        task = db.one('SELECT * FROM tasks WHERE id=?', (call['task_id'],))
        assert_owner({**task, 'attempt': wanted[0]['owner_epoch']})
        for row in wanted:
            answer = canonical(clean[row['id']])
            if row['response_blob']:
                if security.safe_object(row['response_blob']).read_text(encoding='utf-8') != answer: fail('IDEMPOTENCY_CONFLICT', '同一补充请求不能更改已提交答案', 409)
            else:
                if row['state'] != 'pending': fail('LEGACY_SESSION_LOST', '原交互连接已结束，不能自动重发', 409)
                db.execute("UPDATE mcp_legacy_inputs SET response_blob=?,state='answered',updated_at=? WHERE id=?", (security.put_blob(answer.encode()), db.now(), row['id']))
    return get(pid, call['id'])
