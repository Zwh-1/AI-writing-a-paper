import pytest
from test_workbench import client
from test_ai_request_singleflight import invoke,save_response
from test_writing_recovery_content_cache import setup
from app import db,tasks,writing_flow,expense_evidence as expense


@pytest.mark.parametrize('original_status,reuse',[('completed',True),('outcome_unknown',False)])
def test_fee_closure_does_not_change_whether_response_was_actually_received(client,monkeypatch,original_status,reuse):
    task,context,manifest,_=setup(client);sent=[]
    def send(parent,system,user,meta,images=None):
        sent.append(1);return save_response(parent,meta)
    monkeypatch.setattr(tasks,'model_call',send)
    first=invoke(task,context,manifest)
    db.execute('UPDATE generation_runs SET status=?,cost=NULL,reserved=0.2 WHERE id=?',(original_status,first['run_id']))
    expense.close_unverifiable(task['project_id'],[first['run_id']],
        '作者已选择按原预算预留结转；服务商用量互相冲突，非实际扣款凭证。','reserved')
    second=invoke(task,context,manifest)
    assert (first['run_id']==second['run_id']) is reuse
    assert len(sent)==(1 if reuse else 2)
    closed=db.one('SELECT status,cost FROM generation_runs WHERE id=?',(first['run_id'],))
    assert closed['status']=='manually_settled' and closed['cost']==.2
