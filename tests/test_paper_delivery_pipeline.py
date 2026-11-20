"""Real draft compiler and metered fake transport through the new workflow."""
from copy import deepcopy
from threading import Barrier, Lock
import pytest
from test_workbench import client, project
from test_writing_flow_integration import writing_project
from app import db, tasks, paper_writing as paper, paper_delivery_graph as graph
from app import paper_delivery_policy as delivery


def launch(env):
    c,pid=env['client'],env['pid']
    preview=c.get(f'/api/v1/projects/{pid}/paper-writing/preflight').json()
    response=c.post(f'/api/v1/projects/{pid}/paper-writing',json={
        'instruction':'保留原文支持范围。','outline_revision':preview['outline_revision'],
        'section_versions':preview['section_versions'],'budget_limit':10,'delivery_mode':'one_day'})
    assert response.status_code==200,response.text
    return response.json()['id']


def run_task(tid):
    # A durable scheduling boundary can legitimately yield after 30 seconds.
    # Exercise the same worker continuation rather than assuming one claim.
    for _ in range(12):
        assert tasks.run_one(tid)
        task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
        if task['status']!='queued':return task
    raise AssertionError('synthetic paper did not finish after 12 durable claims')


def test_independent_chapter_reviews_overlap_and_resume_does_not_redraft(writing_project,monkeypatch):
    env=writing_project;c,pid=env['client'],env['pid']
    c.post(f'/api/v1/projects/{pid}/sections',json={'title':'独立机制说明','kind':'methods'})
    # The final native review already has its own coverage regressions. This
    # test isolates draft compilation and independent initial chapter checks.
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *args:{'status':'completed','coverage_complete':True})
    barrier=Barrier(2);seen=[];lock=Lock();original=graph._review
    def overlapping(task,item):
        with lock:seen.append(item['section_id'])
        barrier.wait(timeout=15)
        return original(task,item)
    monkeypatch.setattr(graph,'_review',overlapping)
    tid=launch(env)
    run_task(tid)
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    assert task['status']=='succeeded',task['error']
    result=db.loads(task['result'])
    assert len(set(seen))==2
    assert all(row['delivery_review']['status']=='reviewed' for row in result['paper_sections'])
    assert all(row['writing_quality']['semantic']['coverage_complete'] for row in result['paper_sections'])
    before=len(env['sent'])
    assert paper.run(task)['complete'] is True
    assert len(env['sent'])==before


def test_pending_or_incomplete_reviews_cannot_be_counted_as_ready():
    for state in ('pending','incomplete'):
        with pytest.raises(Exception):graph.validate_ready({'paper_sections':[{'section_id':'a','delivery_review':{'status':state}}]})


def test_review_refuses_changed_candidate_before_model_call(writing_project,monkeypatch):
    env=writing_project
    monkeypatch.setattr(graph,'flush',lambda *args,**kwargs:None)
    tid=launch(env)
    run_task(tid)
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    result=db.loads(task['result']);item=deepcopy(result['paper_sections'][0])
    item['document']['content'][0]['content'].append({'type':'text','text':'修改后的新断言'})
    before=len(env['sent'])
    with pytest.raises(Exception):graph._review(task,item)
    assert len(env['sent'])==before


def test_declared_upstream_is_reviewed_before_dependent_draft(writing_project,monkeypatch):
    env=writing_project;c,pid=env['client'],env['pid']
    response=c.post(f'/api/v1/projects/{pid}/sections',json={'title':'依赖章节','kind':'methods'})
    sid=response.json()['id']
    patched=c.patch(f'/api/v1/sections/{sid}',json={'dependencies':[env['sid']]})
    assert patched.status_code==200,patched.text
    original=tasks._chapter_draft;seen=[]
    def draft(task,section,state):
        if section['id']==sid:
            output=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])
            upstream=next(row for row in output['paper_sections'] if row['section_id']==env['sid'])
            assert upstream['delivery_review']['status']=='reviewed'
            seen.append(section['id'])
        return original(task,section,state)
    monkeypatch.setattr(tasks,'_chapter_draft',draft)
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *args:{'status':'completed','coverage_complete':True})
    tid=launch(env);run_task(tid)
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    assert task['status']=='succeeded',task['error']
    assert seen==[sid]


def test_completed_sibling_review_survives_failure_and_is_not_repeated(writing_project,monkeypatch):
    from threading import Event
    env=writing_project;c,pid=env['client'],env['pid']
    c.post(f'/api/v1/projects/{pid}/sections',json={'title':'另一独立章节','kind':'methods'})
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *args:{'status':'completed','coverage_complete':True})
    original=graph._review;completed=Event()
    def fail_one(task,item):
        if item['section_id']==env['sid']:
            value=original(task,item);completed.set();return value
        assert completed.wait(20)
        raise ValueError('isolated deterministic failure')
    monkeypatch.setattr(graph,'_review',fail_one)
    tid=launch(env);run_task(tid)
    failed=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    assert failed['status']=='failed'
    output=db.loads(failed['result'])
    by_id={row['section_id']:row for row in output['paper_sections']}
    assert by_id[env['sid']]['delivery_review']['status']=='reviewed'
    assert any(row['delivery_review']['status']=='pending' for row in by_id.values())
    drafts=sum(1 for _,request in env['sent'] if request.get('operation') not in ('review_candidate_discourse','verify_claim_batch'))
    called=[]
    def resume(task,item):called.append(item['section_id']);return original(task,item)
    monkeypatch.setattr(graph,'_review',resume)
    db.execute("UPDATE tasks SET status='queued',error=NULL WHERE id=?",(tid,))
    run_task(tid)
    current=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    assert current['status']=='succeeded',current['error']
    assert env['sid'] not in called
    assert drafts==sum(1 for _,request in env['sent'] if request.get('operation') not in ('review_candidate_discourse','verify_claim_batch'))
