import threading
import time
from test_workbench import client,project,file
from test_autopilot_parallel import setup
from test_ai_autopilot import fake_model
from app import ai_autopilot as auto,db,tasks,material_summary,summary_billing,rule_pipeline
from app.ai_autopilot_billing import after_workers


def test_billing_is_deferred_inside_workers_without_network_calls(client,monkeypatch):
    pid=project(client);task=tasks.enqueue(pid,auto.KIND,{})
    monkeypatch.setattr(material_summary,'scope',lambda *a,**k:(_ for _ in ()).throw(AssertionError('Worker tried billing HTTP')))
    with after_workers(task):
        assert summary_billing.reconcile(pid)['deferred']
        assert rule_pipeline.finalize_billing(task)[0]['deferred']


def test_budget_wait_finishes_all_file_workers_before_accounting(client,monkeypatch):
    pid,files,task=setup(client,monkeypatch)
    files+=[file(client,pid,'第四份资料讨论研究过程。'),file(client,pid,'第五份资料说明图表规范。')]
    lock=threading.Lock();seen=[];active=[0];bill=[]
    def summarize(current,payload):
        with lock:active[0]+=1;seen.append(payload['file_id'])
        try:time.sleep(.02);raise summary_billing.BudgetExceeded('项目仍有已发送但费用未核实的请求')
        finally:
            with lock:active[0]-=1
    def account(current):
        assert active[0]==0 and len(seen)==len(files)
        bill.append(True);return [{'reconciled':False,'reason':'synthetic pending bill'}]
    monkeypatch.setattr(material_summary,'generate',summarize)
    monkeypatch.setattr(rule_pipeline,'finalize_billing',account)
    monkeypatch.setattr(tasks,'model_call',fake_model([]))
    monkeypatch.setattr(auto,'context',lambda *a:(_ for _ in ()).throw(AssertionError('Built rule model context after known billing block')))
    output=auto.process(task,db.loads(task['payload']))
    assert output['pause_kind']=='expense_evidence' and len(bill)==1
    assert set(seen)=={f['id'] for f in files}


def test_successful_final_accounting_continues_only_unsent_work(client,monkeypatch):
    pid=project(client);task=tasks.enqueue(pid,auto.KIND,{})
    cycles=[];accounted=[]
    def process(current,payload):
        cycles.append(True)
        return {'complete':len(cycles)==2,'pause_kind':'expense_evidence' if len(cycles)==1 else None,'budget':{}}
    monkeypatch.setattr(auto,'_process',process)
    monkeypatch.setattr(rule_pipeline,'finalize_billing',lambda current:accounted.append(True) or [{'reconciled':True}])
    result=auto.process(task,{})
    assert result['complete'] and len(cycles)==len(accounted)==2
