import hashlib
import pytest
from test_workbench import client,project
from test_expense_evidence import configured,import_tariff,seed
from app import db,expense_evidence as expense
from app.summary_billing import BudgetExceeded,budget


def approved_manuscript(pid,cfg,rid,*,persist=True):
    stamp=db.now();tid=db.uid()
    payload={'budget_limit':20,'acknowledged_run_ids':[rid]} if persist else {'budget_limit':20}
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,attempt,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
        (tid,pid,'write_paper',db.dumps(payload),'running',1,stamp,stamp))
    db.execute('UPDATE generation_runs SET task_id=? WHERE id=?',(tid,rid))
    return {'id':tid,'project_id':pid,'kind':'write_paper','payload':db.dumps({'budget_limit':20,'acknowledged_run_ids':[rid]})}


def actual(cfg):
    return {'actual_provider':cfg,'actual_provider_credential_hash':hashlib.sha256(b'expense-fixture-secret').hexdigest()}


def test_own_approved_unknown_may_retry_but_remains_an_unknown_budget_hold(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    rid=seed(pid,cfg,status='outcome_unknown',extra=actual(cfg));task=approved_manuscript(pid,cfg,rid)
    before=budget(pid)
    result=expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=task)
    assert result['acknowledged_unknown_run_ids']==[rid] and result['estimate_only'] is True
    after=budget(pid)
    assert before['used']==after['used'] and before['unknown_reserved']==after['unknown_reserved']
    row=db.one('SELECT status,cost,reserved FROM generation_runs WHERE id=?',(rid,))
    assert row['status']=='outcome_unknown' and row['cost'] is None and row['reserved']==2
    assert expense.policy(pid)['block_on_unresolved'] is True


@pytest.mark.parametrize('case',['unapproved','sent','pending','completed_unpriced','other_task','unknown_actual_identity','other_account','other_model'])
def test_manuscript_ack_does_not_release_unrelated_or_unverified_obligations(client,monkeypatch,case):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    status=case if case in ('sent','pending') else 'completed' if case=='completed_unpriced' else 'outcome_unknown'
    evidence={} if case=='unknown_actual_identity' else actual(cfg)
    if case=='other_account':evidence['actual_provider_credential_hash']='different-account'
    if case=='other_model':evidence['actual_provider']={**cfg,'model':'different-model'}
    rid=seed(pid,cfg,status=status,extra=evidence);task=approved_manuscript(pid,cfg,rid,persist=case!='unapproved')
    if case=='other_task':db.execute('UPDATE generation_runs SET task_id=NULL WHERE id=?',(rid,))
    with pytest.raises(BudgetExceeded,match='未核实'):
        expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=task)


def test_project_preflight_without_the_owning_task_still_blocks(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    rid=seed(pid,cfg,status='outcome_unknown',extra=actual(cfg));approved_manuscript(pid,cfg,rid)
    with pytest.raises(BudgetExceeded,match='未核实'):
        expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret')


def test_explicit_resume_of_invalid_unpriced_response_preserves_every_ledger_field(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    rid=seed(pid,cfg,status='completed_invalid',extra=actual(cfg));task=approved_manuscript(pid,cfg,rid)
    before=db.one('SELECT * FROM generation_runs WHERE id=?',(rid,));occupied=budget(pid)['used']
    result=expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=task)
    assert result['acknowledged_unknown_run_ids']==[rid]
    assert db.one('SELECT * FROM generation_runs WHERE id=?',(rid,))==before
    assert budget(pid)['used']==occupied and expense.policy(pid)['block_on_unresolved'] is True


@pytest.mark.parametrize('case',['unapproved','other_task','other_account','other_model','no_task'])
def test_invalid_unpriced_response_needs_exact_native_resume_scope(client,monkeypatch,case):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    evidence=actual(cfg)
    if case=='other_account':evidence['actual_provider_credential_hash']='other-account'
    if case=='other_model':evidence['actual_provider']={**cfg,'model':'other-model'}
    rid=seed(pid,cfg,status='completed_invalid',extra=evidence);task=approved_manuscript(pid,cfg,rid,persist=case!='unapproved')
    if case=='other_task':db.execute('UPDATE generation_runs SET task_id=NULL WHERE id=?',(rid,))
    with pytest.raises(BudgetExceeded,match='未核实'):
        expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=None if case=='no_task' else task)
