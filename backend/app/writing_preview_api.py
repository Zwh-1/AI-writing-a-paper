"""Authenticated writing snapshots and committed, resumable SSE. Reading never starts work."""
import asyncio
import time
from contextlib import closing
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from . import db, security, provider
from .http_io import run as run_io
from .writing_stream import KINDS, PROSE

router = APIRouter(prefix='/projects/{pid}/tasks/{tid}')
PAGE = 160
ACTIVE = ('queued', 'running')


def require(pid, tid):
    security.require_project(pid)
    row = db.one('SELECT kind FROM tasks WHERE project_id=? AND id=?', (pid, tid))
    if not row or row['kind'] not in KINDS:
        raise HTTPException(404, '未找到本项目的写作任务')
    if not db.setting('writing_preview:'+pid, True):
        raise HTTPException(404, '本项目已关闭写作预览')


def page(pid, tid, after, initial=False):
    # Use one short read transaction so the terminal flag and last page cannot race.
    with security.redaction_session(), closing(db.connect()) as c:
        c.execute('BEGIN')
        row = c.execute('''SELECT id,kind,status,attempt,phase,progress,cancel_requested,created_at,updated_at,error,
            acceptance_state FROM tasks WHERE id=? AND project_id=?''', (tid, pid)).fetchone()
        if not row or row['kind'] not in KINDS: raise HTTPException(404, '写作任务不存在')
        task = dict(row)
        task['error'] = provider.redact(task['error'])[:360] if task['error'] else None
        task['phase'] = provider.redact(task['phase'])[:180]
        task['phase_code'] = ('cancel_requested' if task['cancel_requested'] and task['status'] in ACTIVE else
                              'preparing' if task['status']=='running' else task['status'])
        if task['status']=='queued':
            policy = c.execute('SELECT next_eligible_at FROM ai_task_execution WHERE task_id=?',(tid,)).fetchone()
            blocked = c.execute("SELECT 1 FROM tasks WHERE project_id=? AND status='running' LIMIT 1",(pid,)).fetchone()
            task['waiting_message'] = ('正在等待重试时间' if policy and (policy[0] or 0)>time.time() else
                                       '项目内有任务正在运行，等待可用资源' if blocked else '等待工作进程领取任务')
        # Only follow server-owned same-project task relations, never IDs supplied in a cursor.
        ids=[tid]
        if task['kind']=='write_paper':
            ids.extend(r[0] for r in c.execute("""SELECT id FROM tasks WHERE project_id=? AND id<>?
                AND (parent_task_id=? OR root_task_id=?) AND kind IN ('write','agent_step','write_paper_review')""",
                (pid,tid,tid,tid)))
        slots=','.join('?' for _ in ids)
        if after and not c.execute(f'SELECT 1 FROM writing_events WHERE task_id IN ({slots}) AND id=?',(*ids,after)).fetchone():
            after=0
            initial=True
        rows=c.execute(f"""SELECT e.id,e.task_id,e.epoch,e.attempt_id,e.run_id,e.section_id,e.kind,e.stage,e.seq,e.created_at,
              e.payload,CASE WHEN e.kind='content_delta' AND e.payload IS NULL THEN s.text END AS fragment,
              sec.title AS section_title
              FROM writing_events e LEFT JOIN stream_chunks s ON s.run_id=e.run_id AND s.seq=e.seq
              LEFT JOIN sections sec ON sec.id=e.section_id AND sec.project_id=?
              WHERE e.task_id IN ({slots}) AND e.id>? ORDER BY e.id LIMIT ?""",(pid,*ids,after,PAGE+1)).fetchall()
        events=[]
        for item in rows[:PAGE]:
            event=dict(item)
            payload=db.loads(event.pop('payload'))
            fragment=event.pop('fragment')
            if event['kind']=='content_delta':
                if event['stage'] not in PROSE:
                    event['kind']='unavailable'
                else:
                    event['text']=security.redact_text(payload if isinstance(payload,str) else fragment or '')
            elif isinstance(payload,dict):event.update(payload)
            if event['section_title']:event['section_title']=security.redact_text(event['section_title'])[:120]
            event['stage']=security.redact_text(event['stage'])[:100]
            events.append(event)
        cursor=events[-1]['id'] if events else after
        last=c.execute('SELECT kind FROM writing_events WHERE task_id=? AND epoch=? ORDER BY id DESC LIMIT 1',(tid,task['attempt'])).fetchone()
        if last and task['phase_code']=='preparing':
            task['phase_code']={'admission':'admission','send_started':'requesting','headers':'headers','first_content':'streaming',
                'content_delta':'streaming','last_content':'validating','attempt_finished':'validating','usage':'validating'}.get(last[0],'preparing')
        # Keep costs separate. A missing monetary receipt is never equivalent to zero.
        usage=None
        if initial or task['status'] not in ACTIVE or any(e['kind']=='usage' for e in events):
            runs=c.execute(f'''SELECT id,task_id,status,cost,reserved,usage FROM generation_runs
                WHERE task_id IN ({slots}) AND project_id=? ORDER BY created_at,rowid''',(*ids,pid)).fetchall()
            usage=[]
            for run in runs:
                u=db.loads(run['usage'],{}) or {}
                if not isinstance(u,dict):u={}
                known=run['cost'] is not None and run['status'] not in ('pending','sent','outcome_unknown')
                usage.append({'task_id':run['task_id'],'run_id':run['id'],'status':run['status'],'cost':run['cost'] if known else None,
                              'reserved':run['reserved'],'usage_status':'known' if known else 'pending',
                              'tokens':{k:u[k] for k in ('input_tokens','output_tokens') if type(u.get(k)) is int}})
        return {'task':task,'events':events,'cursor':cursor,'has_more':len(rows)>PAGE,'reset':initial,'usage':usage}


@router.get('/writing-preview')
def preview(pid:str,tid:str,after:int=0):
    require(pid,tid)
    if not 0<=after<2**63:raise HTTPException(422,'无效的预览游标')
    return page(pid,tid,after,initial=not after)


def frame(kind, data, cursor=None):
    return (f'id: {cursor}\n' if cursor is not None else '')+f'event: {kind}\ndata: {db.dumps(data)}\n\n'


# Coalesce identical reads for tabs following the same committed cursor. No cross-loop sharing.
_reads = {}


async def subscription_page(pid, tid, position):
    loop=asyncio.get_running_loop()
    key=(loop,db.DB_PATH,pid,tid,position)
    pending=_reads.get(key)
    if pending is None:
        pending=loop.create_task(run_io(page,pid,tid,position,lane='status'))
        _reads[key]=pending
        def release(done):
            if not done.cancelled():done.exception()
            loop.call_later(.05,_reads.pop,key,None)
        pending.add_done_callback(release)
    return await asyncio.shield(pending)


@router.get('/writing-events')
async def events(pid:str,tid:str,request:Request,after:int=0):
    await run_io(require,pid,tid,lane='status')
    try:cursor=int(request.headers.get('last-event-id') or after)
    except ValueError:raise HTTPException(422,'无效的预览游标')
    if not 0<=cursor<2**63:raise HTTPException(422,'无效的预览游标')
    async def stream():
        position=cursor
        previous=None
        idle=0
        heartbeat=time.monotonic()
        while not await request.is_disconnected():
            data=await subscription_page(pid,tid,position)
            task=data['task']
            if data['reset']:
                yield frame('reset',{},0)
                position=0
            idle=0 if task!=previous or data['events'] else idle+1
            if task!=previous:
                yield frame('snapshot' if previous is None else 'progress',task)
                if task['phase_code']=='cancel_requested':yield frame('cancel_requested',task)
                previous=task
            for item in data['events']:
                position=item['id']
                yield frame('content_delta' if item['kind']=='content_delta' else 'stage',item,position)
            if data['usage'] is not None:yield frame('usage',data['usage'])
            if data['has_more']:continue
            if task['status'] not in ACTIVE:
                if task['error']:yield frame('warning',{'message':task['error']})
                yield frame('done',task)
                break
            if time.monotonic()-heartbeat>=10:
                yield ': heartbeat\n\n'
                heartbeat=time.monotonic()
            await asyncio.sleep(.12 if task['status']=='running' and idle<12 else .25)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'Cache-Control':'no-cache, no-transform','X-Accel-Buffering':'no'})
