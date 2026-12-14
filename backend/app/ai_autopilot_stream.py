"""Read-only, resumable live output for an autopilot and its child tasks."""
import asyncio
from datetime import datetime, timezone
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from . import db, security, provider
from .http_io import run as run_http_io

ACTIVE = ('queued', 'running')
KINDS = ('materials_rules_autopilot', 'autopilot_exception_repair')
CHUNK_LIMIT = 160
EVENT_LIMIT = 80
POLL_SECONDS = 1
TREE = """WITH RECURSIVE family(id) AS (
    SELECT id FROM tasks WHERE id=? AND project_id=?
    UNION
    SELECT t.id FROM tasks t JOIN family p
      ON json_extract(t.payload,'$.parent_task_id')=p.id OR t.parent_task_id=p.id OR t.root_task_id=p.id
    WHERE t.project_id=?
) """


def require_task(pid, tid):
    security.require_project(pid)
    task = db.one('SELECT id,kind FROM tasks WHERE id=? AND project_id=?', (tid,pid))
    if not task or task['kind'] not in KINDS:
        raise HTTPException(404, '此项目不存在该托管任务')


def cursor(value):
    try:
        parts = value.split(':')
        if len(parts)!=2 or any(not p.isdecimal() or len(p)>19 for p in parts):raise ValueError()
        result = tuple(int(p) for p in parts)
        if any(p>9223372036854775807 for p in result):raise ValueError()
        return result
    except (ValueError, AttributeError):
        raise HTTPException(422, '流式输出游标无效')


def age(stamp):
    if not stamp:return 0
    return max(0, int((datetime.now(timezone.utc)-datetime.fromisoformat(stamp)).total_seconds()))


@db.read_session()
def poll(pid, tid, chunk_after, event_after):
    args = (tid,pid,pid)
    task = db.one('SELECT id,status,phase,progress,error,result,created_at,updated_at,cancel_requested FROM tasks WHERE id=? AND project_id=?',(tid,pid))
    if not task:raise HTTPException(404,'托管任务已不存在')
    task['error'] = provider.readable_error(task['error'])
    saved=db.loads(task.pop('result'),{})
    task['pause_reason']=saved.get('pause_reason') or task['error']
    from .ai_autopilot_outcome import pause_kind
    task['pause_kind']=saved.get('pause_kind') or pause_kind(task['pause_reason'])
    chunks = db.rows(TREE+"""SELECT c.rowid AS cursor,c.run_id,c.seq,c.text,c.created_at,r.task_id,
        json_extract(r.manifest,'$.progress_phase') AS phase,json_extract(r.manifest,'$.stage') AS stage,r.status AS run_status
        FROM family f CROSS JOIN generation_runs r ON r.task_id=f.id CROSS JOIN stream_chunks c ON c.run_id=r.id
        WHERE c.rowid>? ORDER BY c.rowid LIMIT ?""",(*args,chunk_after,CHUNK_LIMIT))
    events = db.rows(TREE+"""SELECT e.id,e.task_id,e.payload,e.created_at FROM family f CROSS JOIN task_events e ON e.task_id=f.id
        WHERE e.id>? AND e.event_type='progress' ORDER BY e.id LIMIT ?""",(*args,event_after,EVENT_LIMIT))
    blocker = None
    message = ''
    if task['status']=='queued':
        from .runtime_identity import is_draining
        blocker = db.one("""SELECT t.id,t.kind,t.phase,t.updated_at,t.heartbeat,f.name AS file_name FROM tasks t
            LEFT JOIN files f ON f.id=json_extract(t.payload,'$.file_id')
            WHERE t.status='running' AND (t.project_id=? OR t.project_id IS NULL) AND t.id<>?
            ORDER BY t.created_at LIMIT 1""",(pid,tid))
        if is_draining():message='服务正在维护排空，恢复接收任务后继续执行。'
        elif blocker:
            blocker['quiet_seconds']=age(blocker['updated_at'])
            blocker['last_progress']=db.one("SELECT created_at,payload FROM task_events WHERE task_id=? AND event_type='progress' ORDER BY id DESC LIMIT 1",(blocker['id'],))
            if blocker['last_progress']:
                item=blocker['last_progress'];blocker['last_progress']={'created_at':item['created_at'],**db.loads(item['payload'],{})}
            label=blocker['file_name'] or blocker['phase'] or blocker['kind']
            message='等待当前任务完成：'+label
            if age(blocker['updated_at'])>=120:message+='；该任务已超过 2 分钟没有新的阶段进展。'
        else:message='已进入执行队列，等待可用工作进程。'
    inflight=db.rows(TREE+"""SELECT r.id,r.task_id,r.status,r.created_at,json_extract(r.manifest,'$.progress_phase') AS phase
        FROM family f CROSS JOIN generation_runs r ON r.task_id=f.id WHERE r.status IN ('pending','sent')
        ORDER BY r.created_at""",args)
    workers=db.one("SELECT payload FROM task_events WHERE task_id=? AND event_type='progress' AND json_type(payload,'$.detail.material_workers')='object' ORDER BY id DESC LIMIT 1",(tid,))
    workers=db.loads(workers['payload'],{}).get('detail',{}).get('material_workers') if workers else None
    if workers:
        workers={**workers,'phase_finished':not workers.get('active'),'task_finished':task['status'] not in ACTIVE,
                 'not_checked':max(0,workers['total']-workers['checked'])}
    run_states=db.rows(TREE+"SELECT r.id,r.status FROM family f CROSS JOIN generation_runs r ON r.task_id=f.id",args)
    return {'run_states':run_states,'material_workers':workers,'task':task,'waiting_message':message,'blocker':blocker,'inflight':inflight,
            'quiet_seconds':age(blocker['updated_at']) if task['status']=='queued' and blocker else age(task['updated_at']),'queue_wait_seconds':age(task['created_at']),'chunks':chunks,'events':events,
            'has_more':len(chunks)==CHUNK_LIMIT or len(events)==EVENT_LIMIT}


async def response(pid, tid, request, after='0:0'):
    await run_http_io(require_task,pid,tid,lane='status')
    start=cursor(request.headers.get('last-event-id') or after)
    def frame(kind, data, position=None):
        return (f'id: {position[0]}:{position[1]}\n' if position else '')+f'event: {kind}\ndata: {db.dumps(data)}\n\n'
    async def stream():
        chunk_after,event_after=start
        previous=None
        for _ in range(300):
            if await request.is_disconnected():break
            value=await run_http_io(poll,pid,tid,chunk_after,event_after,lane='status')
            snapshot={k:v for k,v in value.items() if k not in ('chunks','events','has_more')}
            encoded=db.dumps(snapshot)
            if encoded!=previous:
                yield frame('snapshot',snapshot)
                previous=encoded
            for item in value['events']:
                event_after=item['id']
                yield frame('progress',{'task_id':item['task_id'],'created_at':item['created_at'],**db.loads(item['payload'],{})},(chunk_after,event_after))
            for item in value['chunks']:
                chunk_after=item.pop('cursor')
                yield frame('delta',item,(chunk_after,event_after))
            if value['task']['status'] not in ACTIVE and not value['has_more']:
                yield frame('done',{'status':value['task']['status']})
                break
            if value['has_more']:continue
            yield ': heartbeat\n\n'
            await asyncio.sleep(POLL_SECONDS)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={
        'Cache-Control':'no-cache, no-transform','X-Accel-Buffering':'no'})
