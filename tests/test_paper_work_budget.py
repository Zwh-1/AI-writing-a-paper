from copy import deepcopy
import pytest
from test_workbench import client, project
from app import db, documents, paper_writing
from app.paper_work_budget import ceiling
from app.expense_evidence import _bounded_revision_ancestors


@pytest.fixture
def work(client):
    pid = project(client)
    client.patch('/api/v1/projects/' + pid, json={'budget': 200})
    root, child = db.uid(), db.uid()
    doc = documents.text_document('只描述静态实现，不宣称已经执行。')
    output = {'complete': True, 'paper_sections': [{'section_id': 'synthetic-section', 'document': doc, 'manifest': {}, 'base_revision_id': None}]}
    output['paper_hash'] = paper_writing.paper_hash(output)
    parent_output = {**deepcopy(output), 'superseded_by_task_id': child}
    root_payload = {'budget_limit': 20}
    child_payload = {'budget_limit': 15, 'revision_source_task_id': root, 'source_paper_hash': output['paper_hash']}
    for tid, payload, result in [(root, root_payload, parent_output), (child, child_payload, output)]:
        db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,result,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                   (tid, pid, 'write_paper', db.dumps(payload), 'succeeded', db.dumps(result), db.now(), db.now()))
    run = db.uid()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,cost,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
               (run, root, pid, 'outcome_unknown', 'fixture', 'openai', '{}', None, 1., db.now()))
    body = {'paper_hash': output['paper_hash'], 'expected_limit': 20, 'limit': 25,
            'acknowledge_budget_change': True, 'authorization_note': '用户明确同意将关联论文任务总上限从20美元提高至25美元。'}
    return client, pid, root, child, run, body


def test_native_budget_amendment_keeps_original_caps_candidates_and_unknown_reservations(work):
    c, pid, root, child, run, body = work
    before = db.rows('SELECT id,payload,result FROM tasks ORDER BY id')
    ledger = db.one('SELECT * FROM generation_runs WHERE id=?', (run,))
    response = c.post(f'/api/v1/projects/{pid}/paper-writing/{child}/work-budget', json=body)
    assert response.status_code == 200, response.text
    assert response.json()['limit'] == 25 and response.json()['remaining'] == 24
    assert db.rows('SELECT id,payload,result FROM tasks ORDER BY id') == before
    assert db.one('SELECT * FROM generation_runs WHERE id=?', (run,)) == ledger
    assert ceiling(pid, root, 20) == 25
    assert db.one("SELECT id FROM audit WHERE action='whole_paper_work_budget_amended'")


def test_amendment_changes_only_explicit_native_revision_ceiling(work):
    c, pid, root, child, run, body = work
    h = body['paper_hash']
    assert not _bounded_revision_ancestors(pid, child, h, 20)
    assert c.post(f'/api/v1/projects/{pid}/paper-writing/{child}/work-budget', json=body).status_code == 200
    assert _bounded_revision_ancestors(pid, child, h, 20)
    assert not _bounded_revision_ancestors(pid, child, h, 25)


@pytest.mark.parametrize('field,value', [('paper_hash','wrong'),('expected_limit',19),('limit',20),
                                         ('limit',201),('limit',True),('acknowledge_budget_change',False),
                                         ('authorization_note','too short')])
def test_invalid_or_unconfirmed_budget_changes_fail_without_mutation(work, field, value):
    c, pid, root, child, run, body = work
    body[field] = value
    response = c.post(f'/api/v1/projects/{pid}/paper-writing/{child}/work-budget', json=body)
    assert response.status_code in (409,422)
    assert db.setting('paper_work_budget:' + root) is None
    assert db.one('SELECT status,cost,reserved FROM generation_runs WHERE id=?', (run,)) == {'status':'outcome_unknown','cost':None,'reserved':1.}


def test_active_family_review_prevents_budget_amendment(work):
    c, pid, root, child, run, body = work
    tid = db.uid()
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
               (tid,pid,'write_paper_review',db.dumps({'source_task_id':child}),'running',db.now(),db.now()))
    assert c.post(f'/api/v1/projects/{pid}/paper-writing/{child}/work-budget', json=body).status_code == 409


def test_explicit_amendment_reallocates_only_unused_completed_legacy_grants(work):
    c,pid,root,child,run,body=work
    row=db.one('SELECT payload FROM tasks WHERE id=?',(child,))
    old=db.loads(row['payload'],{});old['budget_limit']=20
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(old),child))
    db.execute('UPDATE generation_runs SET reserved=5.1 WHERE id=?',(run,))
    assert not _bounded_revision_ancestors(pid,child,body['paper_hash'],5)
    assert c.post(f'/api/v1/projects/{pid}/paper-writing/{child}/work-budget',json=body).status_code==200
    ancestors=_bounded_revision_ancestors(pid,child,body['paper_hash'],5)
    assert ancestors and ancestors[0][1]['budget_limit']==pytest.approx(19.9)
    assert db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(child,))['payload'])==old
    assert not _bounded_revision_ancestors(pid,child,body['paper_hash'],20)


@pytest.mark.parametrize('mode',['valid','wrong_hash','no_optin','running','inflight'])
def test_incomplete_budget_amendment_needs_explicit_checkpoint_and_idle_family(work,mode):
    c,pid,root,child,run,body=work
    output=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(child,))['result'])
    output.update(complete=False,paper_hash=None)
    db.execute('UPDATE tasks SET status=?,result=? WHERE id=?',
        ('running' if mode=='running' else 'failed',db.dumps(output),child))
    if mode=='inflight':db.execute("UPDATE generation_runs SET status='sent' WHERE id=?",(run,))
    body.update(allow_incomplete_candidate=mode!='no_optin',checkpoint_hash='wrong' if mode=='wrong_hash' else paper_writing.paper_hash(output))
    before=db.rows('SELECT id,payload,result FROM tasks ORDER BY id');ledger=db.rows('SELECT * FROM generation_runs')
    response=c.post(f'/api/v1/projects/{pid}/paper-writing/{child}/work-budget',json=body)
    if mode=='valid':
        assert response.status_code==200,response.text
        assert response.json()['candidate_complete'] is False
        assert response.json()['checkpoint_hash']==paper_writing.paper_hash(output)
        assert ceiling(pid,root,20)==25
    else:
        assert response.status_code==409
        assert db.setting('paper_work_budget:'+root) is None
    assert db.rows('SELECT id,payload,result FROM tasks ORDER BY id')==before
    assert db.rows('SELECT * FROM generation_runs')==ledger


@pytest.mark.parametrize('mode',['budget_blocked','incomplete','wrong_hash','no_optin'])
def test_complete_inactive_candidate_amendment_keeps_body_and_every_hold(work,mode):
    c,pid,root,child,run,body=work
    output=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(child,))['result'])
    db.execute('UPDATE tasks SET status=? WHERE id=?',('budget_blocked' if mode!='incomplete' else 'incomplete',child))
    body.update(allow_incomplete_candidate=mode!='no_optin',checkpoint_hash='wrong' if mode=='wrong_hash' else output['paper_hash'])
    before=db.rows('SELECT id,payload,result FROM tasks ORDER BY id');ledger=db.rows('SELECT * FROM generation_runs')
    r=c.post(f'/api/v1/projects/{pid}/paper-writing/{child}/work-budget',json=body)
    assert r.status_code==(409 if mode in ('wrong_hash','no_optin') else 200),r.text
    if r.status_code==200:assert r.json()['candidate_complete'] is True
    assert db.rows('SELECT id,payload,result FROM tasks ORDER BY id')==before
    assert db.rows('SELECT * FROM generation_runs')==ledger
