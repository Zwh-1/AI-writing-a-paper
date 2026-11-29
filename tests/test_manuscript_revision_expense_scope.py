"""A native revision may share only its acknowledged, bounded manuscript family."""
import pytest
from test_workbench import client,project  # noqa: F401
from test_expense_evidence import configured,import_tariff,seed
from test_manuscript_expense_ack import approved_manuscript,actual
# This suite checks budget lineage; use chapters with supplied research sources.
# The original implementation fixture has no code and must fail evidence preflight.
from test_paper_review_coverage import manuscript, base_manuscript  # noqa: F401
from app import db,expense_evidence as expense
from app.summary_billing import BudgetExceeded,budget


def family(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    rid=seed(pid,cfg,status='outcome_unknown',extra=actual(cfg));parent=approved_manuscript(pid,cfg,rid)
    hash='a'*64;child_id=db.uid();stamp=db.now()
    output={'complete':True,'paper_hash':hash,'superseded_by_task_id':child_id}
    db.execute("UPDATE tasks SET status='succeeded',result=? WHERE id=?",(db.dumps(output),parent['id']))
    payload={'budget_limit':18,'revision_source_task_id':parent['id'],'source_paper_hash':hash}
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,attempt,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
        (child_id,pid,'write_paper',db.dumps(payload),'running',1,stamp,stamp))
    child={'id':child_id,'project_id':pid,'kind':'write_paper','payload':'{}'}
    return pid,cfg,rid,parent,child,hash


def test_bounded_native_child_retains_parent_unknown_and_its_hold(client,monkeypatch):
    pid,cfg,rid,parent,child,hash=family(client,monkeypatch);before=budget(pid)
    result=expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=child)
    assert result['acknowledged_unknown_run_ids']==[rid]
    assert budget(pid)['used']==before['used']
    assert db.one('SELECT status,reserved FROM generation_runs WHERE id=?',(rid,))=={'status':'outcome_unknown','reserved':2.}
    assert expense.policy(pid)['block_on_unresolved'] is True


@pytest.mark.parametrize('change',['budget','hash','backlink','unapproved','parent_active','account','pending','completed_unpriced'])
def test_revision_scope_cannot_expand_budget_identity_or_request_types(client,monkeypatch,change):
    pid,cfg,rid,parent,child,hash=family(client,monkeypatch)
    p=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(child['id'],))['payload'])
    if change=='budget':p['budget_limit']=18.01
    elif change=='hash':p['source_paper_hash']='b'*64
    elif change=='backlink':db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps({'complete':True,'paper_hash':hash,'superseded_by_task_id':'other'}),parent['id']))
    elif change=='unapproved':db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps({'budget_limit':20}),parent['id']))
    elif change=='parent_active':db.execute("UPDATE tasks SET status='running' WHERE id=?",(parent['id'],))
    elif change=='account':
        m=db.loads(db.one('SELECT manifest FROM generation_runs WHERE id=?',(rid,))['manifest']);m['actual_provider_credential_hash']='other';db.execute('UPDATE generation_runs SET manifest=? WHERE id=?',(db.dumps(m),rid))
    elif change=='pending':db.execute("UPDATE generation_runs SET status='sent' WHERE id=?",(rid,))
    else:db.execute("UPDATE generation_runs SET status='completed',cost=NULL WHERE id=?",(rid,))
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(p),child['id']))
    with pytest.raises(BudgetExceeded,match='未核实'):
        expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=child)


def test_prospective_revision_preflight_is_scoped_to_unadopted_unsuperseded_source(client,monkeypatch):
    pid,cfg,rid,parent,child,hash=family(client,monkeypatch)
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps({'complete':True,'paper_hash':hash}),parent['id']))
    revision={'source_task_id':parent['id'],'paper_hash':hash,'budget_limit':18}
    result=expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',manuscript_revision=revision)
    assert result['acknowledged_unknown_run_ids']==[rid]
    with pytest.raises(BudgetExceeded):
        expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret')
    with pytest.raises(BudgetExceeded):
        expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',manuscript_revision={**revision,'budget_limit':19})


@pytest.mark.parametrize('excess',[False,True])
def test_multiple_native_revision_generations_share_the_original_ceiling(client,monkeypatch,excess):
    pid,cfg,rid,parent,child,hash=family(client,monkeypatch)
    next_id=db.uid();next_hash='b'*64;stamp=db.now()
    child_rid=seed(pid,cfg,status='outcome_unknown',extra=actual(cfg))
    db.execute('UPDATE generation_runs SET task_id=?,reserved=3 WHERE id=?',(child['id'],child_rid))
    payload=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(child['id'],))['payload']);payload['acknowledged_run_ids']=[child_rid]
    db.execute("UPDATE tasks SET status='succeeded',payload=?,result=? WHERE id=?",(db.dumps(payload),db.dumps({'complete':True,'paper_hash':next_hash,'superseded_by_task_id':next_id}),child['id']))
    next_payload={'budget_limit':15.01 if excess else 15,'revision_source_task_id':child['id'],'source_paper_hash':next_hash}
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,attempt,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
        (next_id,pid,'write_paper',db.dumps(next_payload),'running',1,stamp,stamp))
    args=(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret')
    if excess:
        with pytest.raises(BudgetExceeded):expense.preflight(*args,task={'id':next_id,'project_id':pid})
    else:
        result=expense.preflight(*args,task={'id':next_id,'project_id':pid})
        assert set(result['acknowledged_unknown_run_ids'])=={rid,child_rid}


def test_revision_api_passes_server_validated_source_hash_and_requested_cap(manuscript,monkeypatch):
    from test_paper_writing import finish
    e=manuscript;tid,output=finish(e);seen=[];original=expense.preflight
    def capture(*args,**kwargs):
        if kwargs.get('manuscript_revision'):seen.append(kwargs['manuscript_revision'])
        return original(*args,**kwargs)
    monkeypatch.setattr(expense,'preflight',capture)
    response=e['client'].post('/api/v1/projects/'+e['pid']+'/paper-writing/'+tid+'/revise',json={
        'paper_hash':output['paper_hash'],'section_ids':[e['sections'][3]['id']],
        'instruction':'根据实际原文修订当前候选。','budget_limit':1})
    assert response.status_code==200,response.text
    assert seen==[{'source_task_id':tid,'paper_hash':output['paper_hash'],'budget_limit':1}]
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])['superseded_by_task_id']==response.json()['id']
