"""Actual ordinary-manuscript drafting runs concurrently, with pinned inputs."""
from copy import deepcopy
from threading import Barrier,Event,Lock
import json,time,os
from pathlib import Path
import pytest
from fastapi import HTTPException
from test_workbench import client,project  # noqa: F401
from test_writing_flow_integration import writing_project  # noqa: F401
from test_paper_delivery_pipeline import run_task
from app import db,tasks,provider,documents,paper_writing as paper,paper_generation_policy as generation
from app.ai_runtime import policy


def launch(env,**extra):
    pid=env['pid'];c=env['client'];pre=c.get(f'/api/v1/projects/{pid}/paper-writing/preflight').json()
    r=c.post(f'/api/v1/projects/{pid}/paper-writing',json={'instruction':'保留原文支持边界。',
        'outline_revision':pre['outline_revision'],'section_versions':pre['section_versions'],'budget_limit':10,**extra})
    assert r.status_code==200,r.text
    return r.json()['id']


def add_section(env,title='独立正文',kind='methods'):
    r=env['client'].post(f'/api/v1/projects/{env["pid"]}/sections',json={'title':title,'kind':kind})
    assert r.status_code==200,r.text
    return r.json()['id']


def test_standard_new_tasks_schedule_drafts_without_enabling_deadlines(client):
    pid=project(client);task=tasks.enqueue(pid,'write_paper',{'budget_limit':10})
    assert generation.enabled(task) and generation.scheduled(task)
    from app.paper_delivery_policy import policy as delivery
    assert delivery(task) is None
    old=deepcopy(task);body=db.loads(old['payload']);body['ai_runtime'].pop('paper_generation_version')
    old['payload']=db.dumps(body);db.execute('UPDATE tasks SET payload=? WHERE id=?',(old['payload'],old['id']))
    assert not generation.enabled(old) and not generation.scheduled(old)
    with policy.inherit_protocol(old):assert 'paper_generation_version' not in policy.new_protocol(pid)
    with pytest.raises(HTTPException):policy.freeze('write_paper',{'ai_runtime':{'paper_generation_version':None}},pid)


def test_three_real_chapter_drafts_overlap_before_section_reviews(writing_project,monkeypatch):
    env=writing_project;add_section(env);add_section(env,'另一正文')
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *a:{'status':'completed','coverage_complete':True})
    original=tasks._chapter_draft;barrier=Barrier(3);lock=Lock();active=peak=0;threads=set();seen=[]
    def draft(task,section,state):
        nonlocal active,peak
        with lock:active+=1;peak=max(peak,active);threads.add(__import__('threading').get_ident())
        try:
            barrier.wait(15)
            seen.append(section['id'])
            return original(task,section,state)
        finally:
            with lock:active-=1
    monkeypatch.setattr(tasks,'_chapter_draft',draft)
    tid=launch(env);task=run_task(tid)
    assert task['status']=='succeeded',task['error']
    result=db.loads(task['result'])
    assert peak==3 and len(threads)==3 and len(set(seen))==3
    assert all(row['delivery_review']['status']=='reviewed' for row in result['paper_sections'])
    assert len(result['generation_inputs'])==3
    assert result['delivery_pipeline']['drafted_sections']==3
    assert all(row.get('draft_elapsed_seconds',0)>0 for row in result['section_timings'].values())


def test_dependent_draft_and_summary_wait_for_reviewed_upstream(writing_project,monkeypatch):
    env=writing_project;dependent=add_section(env,'依赖正文');summary=add_section(env,'结论','conclusion')
    assert env['client'].patch('/api/v1/sections/'+dependent,json={'dependencies':[env['sid']]}).status_code==200
    original=tasks._chapter_draft;seen=[]
    def draft(task,section,state):
        if section['id'] in (dependent,summary):
            needed={env['sid']} if section['id']==dependent else {env['sid'],dependent}
            output=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])
            actual={row['section_id'] for row in output['paper_sections'] if row['delivery_review']['status']=='reviewed'}
            assert needed<=actual;seen.append(section['id'])
        return original(task,section,state)
    monkeypatch.setattr(tasks,'_chapter_draft',draft)
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *a:{'status':'completed','coverage_complete':True})
    tid=launch(env);task=run_task(tid)
    assert task['status']=='succeeded',task['error']
    assert seen==[dependent,summary]


def test_resumed_draft_retains_dispatch_context_when_sibling_finishes(writing_project,monkeypatch):
    env=writing_project;pid=env['pid'];task=tasks.enqueue(pid,'write_paper',{'snapshot_hash':'frozen','instruction':'scope'})
    output={'paper_sections':[]};calls=[]
    monkeypatch.setattr(paper,'checkpoint',lambda tid,value:calls.append(deepcopy(value)))
    monkeypatch.setattr(paper,'validate_item',lambda pid,row:None)
    assert generation.draft_context(task,output,'pending',{},set())=={}
    doc=documents.text_document('另一章刚完成。')
    sibling={'section_id':'sibling','document':doc,'text':documents.plain(doc),'delivery_review':{'status':'reviewed'}}
    assert generation.draft_context(task,output,'pending',{'sibling':sibling},set())=={}
    assert len(calls)==1
    selected=generation.draft_context(task,output,'dependent',{'sibling':sibling},{'sibling'})
    assert selected['sibling']==sibling
    changed=deepcopy(sibling);changed['document']=documents.text_document('上游已修改。')
    with pytest.raises(HTTPException,match='上游候选已变化'):
        generation.draft_context(task,output,'dependent',{'sibling':changed},{'sibling'})


def test_unknown_draft_stops_queued_drafts_and_keeps_completed_sibling(writing_project,monkeypatch):
    env=writing_project;other=add_section(env);third=add_section(env,'第三章');fourth=add_section(env,'不得启动')
    original=tasks._chapter_draft;barrier=Barrier(3);healthy_done=Event();started=[]
    def draft(task,section,state):
        started.append(section['id']);barrier.wait(15)
        if section['id']==env['sid']:
            assert healthy_done.wait(15)
            raise provider.ProviderError('synthetic draft outcome unknown',unknown=True)
        try:return original(task,section,state)
        finally:healthy_done.set()
    monkeypatch.setattr(tasks,'_chapter_draft',draft)
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *a:{'status':'completed','coverage_complete':True})
    tid=launch(env);task=run_task(tid)
    assert task['status']=='outcome_unknown',task['error']
    assert fourth not in started
    result=db.loads(task['result'])
    assert any(row['section_id'] in (other,third) for row in result['paper_sections'])


def test_generation_context_is_used_instead_of_opportunistic_live_siblings(writing_project,monkeypatch):
    from app import paper_work_units
    env=writing_project;tid=launch(env);task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    monkeypatch.setattr(paper_work_units,'current',lambda identity:{'draft_sections':[]})
    context=paper.candidate_context(task,env['sid'])
    assert context['paper_draft_sections']==[] and context['paper_plan']


def test_offline_actual_generation_transport_comparison(writing_project,monkeypatch):
    """Use the real draft/compiler/checkpoint path and controlled model latency."""
    env=writing_project;add_section(env);add_section(env,'另一独立正文')
    original=provider.generate;records={};mode='legacy';lock=Lock();active=0;peak=0
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *a:{'status':'completed','coverage_complete':True})
    def transport(system,user,images=None):
        nonlocal active,peak
        value=db.loads(user)
        is_draft=value.get('operation')=='generate' and 'sources' in value
        if is_draft:
            with lock:
                active+=1;peak=max(peak,active)
                records[mode]['calls'].append({'section_id':value['section']['id'],'start':time.perf_counter()})
                record=records[mode]['calls'][-1]
            try:
                time.sleep(2.0)
                return original(system,user,images)
            finally:
                with lock:record['end']=time.perf_counter();active-=1
        return original(system,user,images)
    monkeypatch.setattr(provider,'generate',transport)
    for mode in ('legacy','pipeline'):
        records[mode]={'calls':[]};peak=0
        tid=launch(env,independent_regeneration=True)
        if mode=='legacy':
            task=db.one('SELECT * FROM tasks WHERE id=?',(tid,));body=db.loads(task['payload'])
            body['ai_runtime'].pop('paper_generation_version')
            db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(body),tid))
        begin=time.perf_counter();task=run_task(tid);elapsed=time.perf_counter()-begin
        assert task['status']=='succeeded',task['error']
        output=db.loads(task['result']);calls=records[mode]['calls'];assert len(calls)==3
        records[mode].update(total_task_seconds=elapsed,peak_draft_model_calls=peak,
            first_draft_to_last_response_seconds=max(r['end'] for r in calls)-min(r['start'] for r in calls),
            draft_model_wait_seconds=2.0,model_calls=len(calls),
            text_by_section={r['section_id']:r['text'] for r in output['paper_sections']})
    assert records['legacy']['peak_draft_model_calls']==1
    assert records['pipeline']['peak_draft_model_calls']==3
    assert records['legacy']['text_by_section']==records['pipeline']['text_by_section']
    target=os.environ.get('PAPER_GENERATION_BENCHMARK')
    if target:
        Path(target).write_text(json.dumps({'basis':'Actual standard manuscript draft, metering, compilation and checkpoint code with an isolated synthetic provider. Each of three draft model calls waits exactly 2 seconds. No external HTTP or charges. Includes local pipeline overhead; not a paid real-model speed claim.',
            'same_text':True,'results':records},ensure_ascii=False,indent=2),'utf-8')


@pytest.mark.parametrize('field',['enabled','semantic_review'])
def test_disabled_quality_preference_keeps_original_serial_path(client,field):
    pid=project(client);task=tasks.enqueue(pid,'write_paper',{'budget_limit':10})
    body=db.loads(task['payload']);body['ai_runtime']['writing_flow_policy'][field]=False
    task['payload']=db.dumps(body)
    assert not generation.enabled(task) and not generation.scheduled(task)


def test_confirmed_failed_draft_resumes_without_regenerating_completed_siblings(writing_project,monkeypatch):
    env=writing_project;other=add_section(env);original=tasks._chapter_draft;first=True;calls=[]
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *a:{'status':'completed','coverage_complete':True})
    healthy_draft=Event()
    def draft(task,section,state):
        nonlocal first
        calls.append(section['id'])
        if section['id']==other and first:
            first=False
            assert healthy_draft.wait(15)
            raise provider.ProviderError('confirmed pre-send rejection',unknown=False)
        value=original(task,section,state)
        if section['id']==env['sid']:healthy_draft.set()
        return value
    monkeypatch.setattr(tasks,'_chapter_draft',draft)
    tid=launch(env);task=run_task(tid)
    assert task['status']=='failed',task['error']
    before=db.loads(task['result']);context=deepcopy(before['generation_inputs'])
    assert any(row['section_id']==env['sid'] for row in before['paper_sections'])
    db.execute("UPDATE tasks SET status='queued',error=NULL WHERE id=?",(tid,))
    task=run_task(tid)
    assert task['status']=='succeeded',task['error']
    assert calls.count(env['sid'])==1 and calls.count(other)==2
    assert db.loads(task['result'])['generation_inputs']==context
