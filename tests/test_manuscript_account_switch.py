import hashlib
import pytest
from test_workbench import client  # noqa: F401
from test_manuscript_revision_expense_scope import family
from app import db,expense_evidence as expense,manuscript_account_switch as switch
from app.summary_billing import BudgetExceeded,budget


def prepared(client,monkeypatch):
    pid,old,rid,parent,child,_=family(client,monkeypatch)
    new_key='official-fixture-secret'
    cfg={**old,'base_url':'https://official.example/v1','model':'new-model'}
    cfg['expense_pricing_basis']={'kind':'endpoint_configured',**{k:cfg[k] for k in ('base_url','model','currency','input_price','output_price')},
                                'credential_hash':hashlib.sha256(new_key.encode()).hexdigest()}
    db.execute("UPDATE tasks SET status='succeeded' WHERE project_id=? AND status='queued'",(pid,))
    db.execute("UPDATE tasks SET status='budget_blocked' WHERE id=?",(child['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(child['id'],));payload=db.loads(task['payload'])
    before=db.rows('SELECT * FROM generation_runs')
    record=switch.register(pid,task,payload,cfg,new_key,'用户授权切换既有官方连接，保留全部旧未知费用预留与同一论文总上限。')
    payload['account_switch_ack_blob']=record
    db.execute("UPDATE tasks SET status='running',payload=? WHERE id=?",(db.dumps(payload),child['id']))
    assert db.rows('SELECT * FROM generation_runs')==before
    return pid,cfg,new_key,rid,parent,child,payload


def test_explicit_native_account_switch_keeps_original_reservations_and_currency(client,monkeypatch):
    pid,cfg,key,rid,_,task,_=prepared(client,monkeypatch)
    before=db.rows('SELECT * FROM generation_runs');occupied=budget(pid)
    result=expense.preflight(pid,cfg,key,task=task)
    assert result['acknowledged_unknown_run_ids']==[rid]
    assert db.rows('SELECT * FROM generation_runs')==before and budget(pid)==occupied
    assert expense.policy(pid)['block_on_unresolved'] is True


@pytest.mark.parametrize('mode',['target_account','target_model','source_account','reserve','budget','unapproved','sent','completed','wrong_task','unrelated'])
def test_account_switch_receipt_is_not_a_project_wide_or_mutable_fee_exemption(client,monkeypatch,mode):
    from test_expense_evidence import seed
    from test_manuscript_expense_ack import actual
    pid,cfg,key,rid,parent,task,payload=prepared(client,monkeypatch)
    if mode=='target_account':key='changed-key'
    elif mode=='target_model':cfg={**cfg,'model':'changed-model'}
    elif mode=='source_account':
        m=db.loads(db.one('SELECT manifest FROM generation_runs WHERE id=?',(rid,))['manifest']);m['actual_provider_credential_hash']='changed'
        db.execute('UPDATE generation_runs SET manifest=? WHERE id=?',(db.dumps(m),rid))
    elif mode=='reserve':db.execute('UPDATE generation_runs SET reserved=2.01 WHERE id=?',(rid,))
    elif mode=='budget':
        payload['budget_limit']=18.01;db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(payload),task['id']))
    elif mode=='unapproved':
        p=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(parent['id'],))['payload']);p['acknowledged_run_ids']=[]
        db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(p),parent['id']))
    elif mode in ('sent','completed'):db.execute('UPDATE generation_runs SET status=? WHERE id=?',(mode,rid))
    elif mode=='wrong_task':task={**task,'id':parent['id']}
    else:seed(pid,cfg,status='outcome_unknown',extra=actual(cfg))
    with pytest.raises(BudgetExceeded):expense.preflight(pid,cfg,key,task=task)
