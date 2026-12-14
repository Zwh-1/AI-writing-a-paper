"""Writing operation, cancellation, durable projection and replay invariants. No external requests."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import HTTPException
from test_workbench import client, project, section, manual_package
from app import db, tasks, main, task_transitions, advanced, request_execution, task_scheduling
from app import writing_preview_api as preview, writing_stream as stream


def setup_write(client, kind='write'):
    pid=project(client)
    sid=section(client,pid)
    t=tasks.enqueue(pid,kind,{'section_id':sid,'instruction':'A'},'one')
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(t['id'],))
    return pid,sid,t


def emit(task,sid,stage,chunks):
    rid=db.uid()
    db.execute("INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,'outcome_unknown','fake','openai','{}',?)",(rid,task['id'],task['project_id'],db.now()))
    state={'id':db.uid(),'task':task,'manifest':{'section_id':sid,'writing_stage':stage},'run_id':rid,'active':{'id':db.uid(),'http_started':time.perf_counter()}}
    token=request_execution._SCOPE.set(state)
    try:
        for chunk in chunks:stream.append(chunk)
    finally:request_execution._SCOPE.reset(token)
    return rid


def test_same_key_different_instruction_or_section_is_conflict(client):
    pid,sid,t=setup_write(client)
    assert tasks.enqueue(pid,'write',{'instruction':'A','section_id':sid},'one')['id']==t['id']
    for payload in [{'section_id':sid,'instruction':'B'},{'section_id':'another','instruction':'A'},{'section_id':sid,'instruction':'A','base_revision_id':'rev'}]:
        with pytest.raises(HTTPException) as e:tasks.enqueue(pid,'write',payload,'one')
        assert e.value.status_code==409


def test_parallel_submit_and_lost_response_replay(client,monkeypatch):
    from app import memory_store
    pid=project(client);manual_package(client,pid);sid=section(client,pid)
    calls=[]
    monkeypatch.setattr(memory_store,'capture_instruction',lambda *a,**k:calls.append(1))
    url=f'/api/v2/sections/{sid}/writing-tasks'
    def send(ins='one'):
        return client.post(url,json={'operation':'generate','instruction':ins,'base_revision_id':None},headers={'Idempotency-Key':'operation'})
    with ThreadPoolExecutor(2) as executor:
        responses=list(executor.map(send,['one','one']))
    assert all(r.status_code==200 for r in responses),[r.text[:250] for r in responses]
    assert len({r.json()['data']['task']['id'] for r in responses})==1
    assert len(calls)==1 and send('two').status_code==409
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write'")['n']==1


def test_stop_before_commit_and_commit_before_stop(client):
    pid,sid,t=setup_write(client);tid=t['id']
    main.cancel(tid)
    assert not task_transitions.transition(tid,0,'running',status='succeeded',result='{}')
    assert db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'] is None
    assert task_transitions.transition(tid,0,'running',status='cancelled')
    other=tasks.enqueue(pid,'write',{'section_id':sid})
    assert task_transitions.transition(other['id'],0,'queued',status='succeeded')
    assert main.cancel(other['id'])['cancel_requested']==0
    q=tasks.enqueue(pid,'write',{'section_id':sid});cancelled=main.cancel(q['id'])
    assert cancelled['execution_state']==cancelled['status']=='cancelled'


@pytest.mark.parametrize('width',[1,2,3,8,1000])
def test_utf8_json_projection(width):
    raw=json.dumps({'text':'private','paragraphs':[{'text':'甲😀"\\\n','links':[{'text':'private'}]},{'text':'尾段'}],'notes':'private'})
    reader=stream.ParagraphReader()
    assert ''.join(reader.feed(raw[i:i+width]) for i in range(0,len(raw),width))=='甲😀"\\\n\n\n尾段'
    assert stream.ParagraphReader().feed('{"paragraphs":[{"text":"断流')=='断流'
    assert stream.ParagraphReader().feed('{"tools":[{"paragraphs":[{"text":"secret"}]}]}')==''


@pytest.mark.parametrize('kind',['write','write_paper','agent_step'])
def test_snapshot_sse_resume_and_recovery(client,monkeypatch,kind):
    pid,sid,t=setup_write(client,kind);tid=t['id']
    a=emit(t,sid,'draft',[' ', '{"paragraphs":[{"text":"开','头"}]}'])
    b=emit(t,sid,'draft',['{"paragraphs":[{"text":"下一次"}]}'])
    emit(t,sid,'semantic_review',['{"paragraphs":[{"text":"private"}]}'])
    assert advanced.stream(tid,0,b)['chunks'][0]['seq']==1
    assert len(advanced.stream(tid,1,a)['chunks'])==2
    with pytest.raises(HTTPException):advanced.stream(tid,0,'other')
    assert advanced.recover_stream(tid,b)['chunks']==1
    task_transitions.transition(tid,0,'running',status='outcome_unknown')
    monkeypatch.setattr(preview,'PAGE',2)
    base=f'/api/v2/projects/{pid}/tasks/{tid}/writing-'
    initial=client.get(base+'preview').json()['data']
    assert initial['has_more'] and initial['usage'][0]['cost'] is None
    response=client.get(base+'events',headers={'Last-Event-ID':str(initial['cursor'])})
    assert response.status_code==200 and 'private' not in response.text
    assert response.text.count('event: done')==1 and 'event: content_delta' in response.text
    data=initial['events']+[json.loads(s[6:]) for s in response.text.splitlines() if s.startswith('data: {')]
    assert ''.join(e['text'] for e in data if e.get('kind')=='content_delta')=='开头下一次'
    assert client.get(base+'events?after=-1').status_code==422
    assert client.get(base.replace(pid,project(client))+'preview').status_code==404
    assert db.one('SELECT count(*) n FROM generation_runs')['n']==3
    assert db.one('SELECT current_revision_id FROM sections WHERE id=?',(sid,))['current_revision_id'] is None
    for metric in ('first_model_content','first_preview'):
        row=db.one('SELECT metadata FROM ai_runtime_events WHERE event_kind=?',(metric,))
        assert db.loads(row['metadata'])['attempt_id']


def test_queue_deadline_does_not_send(client):
    db.set_setting('task_execution_policy',{'queue_timeout_seconds':2})
    pid=project(client);task=tasks.enqueue(pid,'write',{'section_id':section(client,pid)})
    with db.transaction() as c:task_scheduling.expire_queued(c,time.time()+3)
    assert main.task(task['id'])['status']=='failed'
    assert db.one('SELECT COUNT(*) n FROM generation_runs')['n']==0


def test_project_bound_parallel_children_and_split_secret(client,monkeypatch):
    pid,sid,parent=setup_write(client,'write_paper')
    other,other_sid,foreign=setup_write(client)
    monkeypatch.setenv('PAPER_API_KEY','synthetic-cross-frame-token')
    def child(sid):
        task=tasks.enqueue(pid,'write',{'section_id':sid})
        db.execute("UPDATE tasks SET parent_task_id=?,status='running' WHERE id=?",(parent['id'],task['id']))
        return task
    left,right=child(sid),child(section(client,pid))
    db.execute('UPDATE tasks SET parent_task_id=? WHERE id=?',(parent['id'],foreign['id']))
    emit(foreign,other_sid,'draft',['{"paragraphs":[{"text":"别的项目"}]}'])
    emit(left,sid,'draft',['{"paragraphs":[{"text":"本章synthetic-cro','ss-frame-token结束"}]}'])
    emit(right,db.loads(right['payload'])['section_id'],'draft',['{"paragraphs":[{"text":"第二章"}]}'])
    data=preview.page(pid,parent['id'],0,True)
    assert {u['task_id'] for u in data['usage']}=={left['id'],right['id']}
    assert '别的项目' not in db.dumps(data) and 'synthetic-cro' not in db.dumps(data)
    assert ''.join(e.get('text','') for e in data['events'])=='本章[已隐藏密钥]结束第二章'
    assert preview.page(pid,parent['id'],data['cursor'])['events']==[]
    assert preview.page(pid,parent['id'],9999999)['reset']
    main.cancel(parent['id'])
    assert all(main.task(t['id'])['cancel_requested'] for t in (left,right))
    assert not main.task(foreign['id'])['cancel_requested']


@pytest.mark.parametrize('status',['cancelled','succeeded','failed','outcome_unknown'])
def test_no_late_preview_in_terminal_task(client,status):
    from app import provider
    pid,sid,t=setup_write(client);task_transitions.transition(t['id'],0,'running',status=status)
    with pytest.raises(provider.ProviderError):emit(t,sid,'draft',['{"paragraphs":[{"text":"迟到"}]}'])
    assert not db.one('SELECT 1 FROM stream_chunks')


def test_first_content_deadline_scoped_to_live_attempt(client):
    pid,sid,t=setup_write(client);rid=emit(t,sid,'draft',[])
    with request_execution.scope(t,rid,{'writing_stage':'draft'},{},'','') as state:
        with request_execution.attempt() as value:
            db.execute("UPDATE provider_attempts SET state='send_started' WHERE id=?",(value['id'],))
            stream.mark(state,'send_started',{'stream':True});stream.append('  ')
            assert task_scheduling.first_content_expired(t['id'],1,time.time()+2)
            stream.append('{')
            assert not task_scheduling.first_content_expired(t['id'],1,time.time()+2)
        with request_execution.attempt() as value:
            db.execute("UPDATE provider_attempts SET state='send_started' WHERE id=?",(value['id'],))
            stream.mark(state,'send_started',{'stream':True})
            assert task_scheduling.first_content_expired(t['id'],1,time.time()+2)
        assert not task_scheduling.first_content_expired(t['id'],1,time.time()+2)


def test_synchronous_cancel_rolls_back_result(client):
    from app.ai_runtime.synchronous import execute
    from app import documents
    pid=project(client);t=tasks.enqueue(pid,'write',{'section_id':section(client,pid)})
    def operation(_):
        main.cancel(t['id'])
        return {'document':documents.text_document('迟到候选')}
    with pytest.raises(InterruptedError):execute(t,operation)
    assert main.task(t['id'])['status']=='cancelled' and not main.task(t['id'])['result']


def test_observer_failure_preserves_capacity_and_ledger(client,monkeypatch):
    pid,sid,t=setup_write(client);rid=emit(t,sid,'draft',[]);released=[]
    class Lease:
        def __exit__(self,*args):released.append(1)
    def broken(*args,**kwargs):raise RuntimeError('observer unavailable')
    with request_execution.scope(t,rid,{'writing_stage':'draft'},{},'','') as state:
        with request_execution.attempt() as value:
            value['capacity_context']=Lease();monkeypatch.setattr(stream,'measure',broken)
        assert released==[1] and state['active'] is None
    assert request_execution._SCOPE.get() is None


def test_matching_tabs_share_read(monkeypatch):
    import asyncio
    seen=[]
    async def fake(fn,*args,**kwargs):seen.append(args);await asyncio.sleep(.01);return 42
    monkeypatch.setattr(preview,'run_io',fake)
    async def check():
        assert await asyncio.gather(*(preview.subscription_page('p','t',4) for _ in range(8)))==[42]*8
        assert len(seen)==1
        await asyncio.sleep(.07)
        assert await preview.subscription_page('p','t',4)==42 and len(seen)==2
        await asyncio.sleep(.07)
    asyncio.run(check())


def test_legacy_preview_masks_across_page_boundaries(client,monkeypatch):
    pid,sid,t=setup_write(client);key='masked-fixture-credential'
    monkeypatch.setenv('PAPER_API_KEY',key)
    rid=emit(t,sid,'semantic_review',[])
    with db.transaction() as c:
        c.executemany('INSERT INTO stream_chunks VALUES(?,?,?,?,?)',[(rid,i+1,text,'upstream_delta',db.now()) for i,text in enumerate(['甲']*499+[key[:10],key[10:],'乙'])])
    rows=advanced.stream(t['id'],0,rid)['chunks']+advanced.stream(t['id'],500,rid)['chunks']
    assert ''.join(r['text'] for r in rows)=='甲'*499+'•'*len(key)+'乙'
    assert key not in advanced.stream_download(rid).body.decode()
    assert key in ''.join(r['text'] for r in db.rows('SELECT text FROM stream_chunks ORDER BY seq'))


def test_repair_hidden_and_attempt_metrics_linked(client):
    from app.ai_runtime import telemetry
    pid,sid,t=setup_write(client)
    assert stream.stage({'manifest':{'stage':'draft','structured_json_attempt':1}})=='format_repair'
    rid=emit(t,sid,'draft',['{"paragraphs":[{"text":"草稿"}]}'])
    events=telemetry.attempts(pid,t['id'])['events']
    assert {e['event_kind'] for e in events}=={'first_model_content','first_preview'}
    assert all(e['run_id']==rid and e['attempt_id'] and e['intent_id'] for e in events)
    assert '草稿' not in db.dumps(events)


def test_existing_database_upgrade_and_repeat_start(tmp_path,monkeypatch):
    from app.writing_agent import migrations
    from contextlib import closing
    monkeypatch.setattr(db,'DB_PATH',tmp_path/'old.sqlite3')
    version=next(n for n,name in migrations.FILES if name=='049_writing_live.sql')
    with monkeypatch.context() as old:
        old.setattr(migrations,'CURRENT',version-1)
        old.setattr(migrations,'FILES',[(n,name) for n,name in migrations.FILES if n<version])
        db.init()
        assert not db.one("SELECT 1 FROM sqlite_master WHERE name='writing_events'")
        with closing(db.connect()) as c:
            c.execute('PRAGMA foreign_keys=ON')
            c.execute("INSERT INTO tasks(id,kind,status,payload,created_at,updated_at) VALUES('legacy','write','succeeded','{}',?,?)",(db.now(),db.now()))
            c.execute("INSERT INTO generation_runs(id,task_id,status,model,protocol,manifest,created_at) VALUES('old-run','legacy','completed','local','openai','{}',?)",(db.now(),))
            c.execute("INSERT INTO stream_chunks VALUES('old-run',1,'旧片段','upstream_delta',?)",(db.now(),))
            c.commit()
    db.init();db.init()
    assert db.one('PRAGMA user_version')['user_version']==migrations.CURRENT
    assert db.one("SELECT text FROM stream_chunks WHERE run_id='old-run'")['text']=='旧片段'
    assert db.one("SELECT status FROM tasks WHERE id='legacy'")['status']=='succeeded'
    assert db.one('SELECT COUNT(*) n FROM schema_migrations WHERE number=?',(version,))['n']==1
    assert not db.one('SELECT 1 FROM writing_events')
