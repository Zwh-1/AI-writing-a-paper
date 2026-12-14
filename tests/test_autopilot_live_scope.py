import pytest
from test_workbench import client,project
from app import db,tasks,provider,expense_evidence as expense
from app.ai_runtime import parallel
from app.summary_billing import BudgetExceeded
from test_expense_evidence import configured,import_tariff


def live(pid,kind='materials_rules_autopilot',parent=None):
    task=tasks.enqueue(pid,kind,{'parent_task_id':parent['id']} if parent else {})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def sent(task):
    rid=db.uid();db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
        (rid,task['id'],task['project_id'],'sent','test-model','openai',db.dumps({'task_attempt':task['attempt']}),db.now()))
    parallel.register_run(task,rid)
    return rid


def test_live_parent_child_requests_share_expense_exemption_but_unknown_does_not(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg);cfg=expense.resolve_config(pid,cfg,'expense-fixture-secret')
    parent=live(pid);child=live(pid,'rules_ai',parent)
    with parallel.session(parent),parallel.related_task(parent,child):
        rid=sent(child)
        assert rid in parallel.active_run_ids(parent) and rid in parallel.active_run_ids(child)
        assert expense.preflight(pid,cfg,'expense-fixture-secret',task=parent)
        assert expense.preflight(pid,cfg,'expense-fixture-secret',task=child)
        db.execute("UPDATE generation_runs SET status='outcome_unknown' WHERE id=?",(rid,))
        assert rid not in parallel.active_run_ids(parent)
        with pytest.raises(BudgetExceeded,match='费用未核实'):expense.preflight(pid,cfg,'expense-fixture-secret',task=parent)


def test_unregistered_sibling_and_superseded_epoch_are_not_exempt(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg);cfg=expense.resolve_config(pid,cfg,'expense-fixture-secret')
    parent=live(pid);unrelated=live(pid,'rules_ai')
    with parallel.session(parent):
        rid=sent(unrelated)
        assert parallel.active_run_ids(parent)==set()
        with pytest.raises(BudgetExceeded):expense.preflight(pid,cfg,'expense-fixture-secret',task=parent)
        db.execute("UPDATE generation_runs SET status='failed_before_send' WHERE id=?",(rid,))
        rid=sent(parent);db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(parent['id'],))
        assert rid not in parallel.active_run_ids(parent)
        with pytest.raises(BudgetExceeded):expense.preflight(pid,cfg,'expense-fixture-secret',task=parent)


def test_nested_failure_does_not_call_still_executing_sibling_unknown(client):
    pid=project(client);task=live(pid)
    with parallel.session(task):
        sent(task)
        with pytest.raises(ValueError,match='known local failure'):
            parallel._raise_errors(task,[ValueError('known local failure')])


def test_related_task_requires_saved_parent_link(client):
    pid=project(client);parent=live(pid);child=live(pid,'rules_ai')
    with parallel.session(parent),pytest.raises(InterruptedError):
        with parallel.related_task(parent,child):pass


def test_handled_nested_failure_does_not_poison_other_files(client):
    pid=project(client);task=live(pid);finished=[]
    def file_operation(name):
        try:
            if name=='bad':parallel.run(task,{'invalid':lambda:(_ for _ in ()).throw(ValueError('invalid local output'))})
            else:parallel.run(task,{'read':lambda:finished.append(name)})
        except ValueError:return {'exception_saved':True}
        return {'saved':True}
    result=parallel.run(task,{name:lambda name=name:file_operation(name) for name in ('bad','one','two','three','four')},coordinators=True)
    assert set(result)=={'bad','one','two','three','four'} and set(finished)=={'one','two','three','four'}


def test_false_unknown_receipt_rechecks_actual_file_requests(client,monkeypatch):
    from test_ai_autopilot import seed,fake_model,run
    from app import ai_autopilot as auto
    pid,f,ids=seed(client,monkeypatch)
    fp=auto.material_fingerprint(f['id'])
    auto.save_receipt(pid,'material',f['id'],{'fingerprint':fp,'state':'unknown','completed':False,'reason':'old nested scope error'})
    monkeypatch.setattr(tasks,'model_call',fake_model([]))
    assert run(client,pid)['status']=='succeeded'
    assert auto.receipt(pid,'material',f['id'])['completed']
