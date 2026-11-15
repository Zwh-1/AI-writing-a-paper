"""Fenced full-paper review sends are unknown, never left as locally in flight."""
from copy import deepcopy
import pytest
from test_workbench import client,project  # noqa: F401
from app import db,paper_writing,tasks


def stopped(client,status='outcome_unknown'):
    pid=project(client);tid=db.uid();rid=db.uid();stamp=db.now()
    output={'complete':True,'whole_paper_review_required':True,
        'paper_sections':[],'whole_paper_review':{'status':'running','coverage_complete':False}}
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,result,attempt,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (tid,pid,'write_paper','{}',status,db.dumps(output),1,stamp,stamp))
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (rid,tid,pid,'sent','fixture','openai','{}',.25,stamp))
    return db.one('SELECT * FROM tasks WHERE id=?',(tid,)),rid,output


def test_current_worker_recovery_normalizes_review_send_without_discarding_candidate(client,monkeypatch):
    task,rid,output=stopped(client,'running')
    monkeypatch.setattr(paper_writing,'normalize_checkpoint_candidates',lambda task,output:(output,[],set()))
    assert paper_writing.recover(task)
    row=db.one('SELECT * FROM generation_runs WHERE id=?',(rid,))
    assert row['status']=='outcome_unknown' and row['reserved']==.25 and row['cost'] is None
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])==output


def test_worker_startup_reconciles_legacy_stopped_review_without_new_send(client):
    task,rid,output=stopped(client)
    tasks.recover()
    assert db.one('SELECT status FROM tasks WHERE id=?',(task['id'],))['status']=='outcome_unknown'
    row=db.one('SELECT status,reserved,cost,error FROM generation_runs WHERE id=?',(rid,))
    assert row['status']=='outcome_unknown' and row['reserved']==.25 and row['cost'] is None
    assert '本地执行器已中断' in row['error']
    assert paper_writing.reconcile_stopped_review_requests(task)==[]
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])==output
    assert not db.rows('SELECT * FROM provider_attempts')


@pytest.mark.parametrize('status',['running','queued','succeeded','cancelled'])
def test_live_or_other_task_states_are_not_reclassified(client,status):
    task,rid,_=stopped(client,status)
    assert paper_writing.reconcile_stopped_review_requests(task)==[]
    assert db.one('SELECT status FROM generation_runs WHERE id=?',(rid,))['status']=='sent'
