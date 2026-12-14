"""Exercise durable replay, isolation and actual SSE delivery without paid calls."""
import asyncio
import json
import pytest
from test_workbench import client, project
from app import db, tasks, provider, security, material_summary
from app import ai_autopilot_stream as live


def task(pid, kind='materials_rules_autopilot', parent=None):
    tid=db.uid();stamp=db.now()
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,parent_task_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
        (tid,pid,kind,db.dumps({'parent_task_id':parent} if parent else {}),'succeeded',parent,stamp,stamp))
    return tid


def chunk(pid,tid,text='第一段',seq=1,run=None):
    run=run or db.uid()
    if not db.one('SELECT id FROM generation_runs WHERE id=?',(run,)):
        db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
            (run,tid,pid,'completed','synthetic','openai',db.dumps({'progress_phase':'资料总结'}),db.now()))
    db.execute('INSERT INTO stream_chunks VALUES(?,?,?,?,?)',(run,seq,text,'upstream_delta',db.now()))
    return run


def decode(text,kind):
    return [json.loads(frame.split('data: ',1)[1].split('\n')[0]) for frame in text.split('\n\n') if f'event: {kind}\n' in frame]


def test_sse_replays_parent_and_child_only_and_supports_last_event_id(client):
    pid=project(client);root=task(pid);child=task(pid,'rules_ai',root)
    chunk(pid,root,'父任务输出');chunk(pid,child,'子任务输出')
    foreign=project(client);chunk(foreign,task(foreign),'不可泄漏')
    tasks.event(root,'正在核对',42)
    url=f'/api/v1/projects/{pid}/ai-autopilot/tasks/{root}/events'
    response=client.get(url)
    assert response.status_code==200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert [v['text'] for v in decode(response.text,'delta')]==['父任务输出','子任务输出']
    assert decode(response.text,'progress')[0]['phase']=='正在核对'
    assert '不可泄漏' not in response.text
    last=[line[4:] for line in response.text.splitlines() if line.startswith('id: ')][-1]
    resumed=client.get(url,headers={'Last-Event-ID':last})
    assert decode(resumed.text,'delta')==[] and decode(resumed.text,'progress')==[]
    assert decode(resumed.text,'done')[0]['status']=='succeeded'
    assert client.get(f'/api/v1/projects/{foreign}/ai-autopilot/tasks/{root}/events').status_code==404
    assert client.get(url+'?after=broken').status_code==422
    v2=client.get(url.replace('/api/v1/','/api/v2/'))
    assert v2.headers['content-type'].startswith('text/event-stream')
    assert decode(v2.text,'delta')


def test_completed_task_drains_multiple_pages_before_done(client,monkeypatch):
    pid=project(client);root=task(pid);run=chunk(pid,root,'1')
    for seq in range(2,6):chunk(pid,root,str(seq),seq,run)
    monkeypatch.setattr(live,'CHUNK_LIMIT',2)
    response=client.get(f'/api/v1/projects/{pid}/ai-autopilot/tasks/{root}/events')
    assert ''.join(v['text'] for v in decode(response.text,'delta'))=='12345'
    assert len(decode(response.text,'done'))==1


def test_queue_reports_blocking_parser_and_stalled_phase(client):
    pid=project(client);root=task(pid);blocker=task(pid,'parse')
    db.execute("UPDATE tasks SET status='queued' WHERE id=?",(root,))
    db.execute("UPDATE tasks SET status='running',phase='解析原文',updated_at='2026-01-01T00:00:00+00:00' WHERE id=?",(blocker,))
    value=live.poll(pid,root,0,0)
    assert value['blocker']['id']==blocker
    assert '解析原文' in value['waiting_message'] and '没有新的阶段进展' in value['waiting_message']
    db.set_setting('runtime_drain',True)
    assert '维护排空' in live.poll(pid,root,0,0)['waiting_message']


def test_delta_is_available_before_task_completes(client):
    pid=project(client);root=task(pid);chunk(pid,root)
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(root,))
    class Request:
        headers={}
        async def is_disconnected(self):return False
    async def read():
        response=await live.response(pid,root,Request())
        iterator=response.body_iterator
        try:
            assert 'event: snapshot' in await anext(iterator)
            assert 'event: delta' in await anext(iterator)
            assert db.one('SELECT status FROM tasks WHERE id=?',(root,))['status']=='running'
        finally:await iterator.aclose()
    asyncio.run(read())


@pytest.mark.parametrize('streaming',[False,True])
def test_autopilot_summary_respects_its_route_transport_without_inheriting_parent(client,monkeypatch,streaming):
    monkeypatch.setattr(material_summary,'config',lambda:{**provider.DEFAULT,'streaming':streaming})
    monkeypatch.setattr(security,'get_key',lambda *a:'synthetic')
    with provider.request_scope({**provider.DEFAULT,'streaming':not streaming},'parent',request_options={'streaming':not streaming}):
        with material_summary.scope(autopilot=True):
            assert provider.config()['streaming'] is streaming
            assert provider._REQUEST.get()['request_options']['streaming'] is streaming
        assert provider._REQUEST.get()['request_options']['streaming'] is not streaming
    with material_summary.scope():assert provider.config()['streaming'] is streaming


def test_queue_quiet_time_uses_live_blocker_instead_of_old_queued_task(client):
    pid=project(client);root=task(pid);blocker=task(pid,'parse')
    db.execute("UPDATE tasks SET status='queued',created_at='2026-01-01T00:00:00+00:00',updated_at='2026-01-01T00:00:00+00:00' WHERE id=?",(root,))
    db.execute("UPDATE tasks SET status='running',phase='解析服务处理中',updated_at=? WHERE id=?",(db.now(),blocker))
    tasks.event(blocker,'解析服务处理中',45,{'job_id':'ongoing'})
    value=live.poll(pid,root,0,0)
    assert value['quiet_seconds']<5 and value['queue_wait_seconds']>120
    assert value['blocker']['last_progress']['detail']['job_id']=='ongoing'


def test_terminal_snapshot_preserves_pause_reason_and_saved_run_status(client):
    pid=project(client);root=task(pid);run=chunk(pid,root)
    db.execute("UPDATE tasks SET status='incomplete',result=? WHERE id=?",(db.dumps({'pause_reason':'运行进程尚未加载当前修复','pause_kind':'runtime_update'}),root))
    db.execute('INSERT INTO task_events(task_id,event_type,payload,created_at) VALUES(?,?,?,?)',(root,'progress',db.dumps({'phase':'旧进度','detail':{'material_workers':{'limit':3,'total':25,'checked':16,'active':[]}}}),db.now()))
    value=live.poll(pid,root,0,0)
    assert value['task']['pause_reason']=='运行进程尚未加载当前修复'
    assert value['task']['pause_kind']=='runtime_update'
    assert value['chunks'][0]['run_status']=='completed'
    assert value['run_states']==[{'id':run,'status':'completed'}]
    assert value['material_workers']['not_checked']==9 and value['material_workers']['task_finished']


@pytest.mark.parametrize('streaming',[False,True])
def test_rule_judgment_respects_selected_transport(client,monkeypatch,streaming):
    from app import ai_autopilot
    pid=project(client);t=tasks.enqueue(pid,'materials_rules_autopilot',{'budget_limit':5});seen=[]
    def model(current,system,user,manifest,**kwargs):
        assert provider.config()['streaming'] is streaming
        assert provider._REQUEST.get()['request_options']['streaming'] is streaming
        assert manifest['streaming_text'] is streaming and manifest['request_options']['streaming'] is streaming
        seen.append(True);return {'text':'{"decisions":[]}','provider_snapshot':{'model':'test'}}
    monkeypatch.setattr(tasks,'model_call',model)
    with provider.request_scope({**provider.DEFAULT,'streaming':streaming},'synthetic',request_options={'streaming':not streaming}):
        ai_autopilot.request(t,t['id'],'materials',[])
    assert seen==[True]
