import hashlib,json
import httpx
import pytest
from test_ai_autopilot import client
from test_autopilot_original_review import setup,saved
from test_expense_evidence import configured,import_tariff,seed
from app import db,tasks,provider,ai_autopilot as a,autopilot_original_review as v,rule_pipeline,expense_evidence as expense
from app.summary_billing import budget,BudgetExceeded


def policy(retry=False):
    return {'version':v.FAILURE_POLICY_VERSION,'continue_http520':True,'retry_http520':retry}


def prepared(client,monkeypatch,second=False,retry=False):
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    if second:
        pid2=db.uid();sid=db.uid();rid=db.uid()
        original=db.one('SELECT * FROM pages WHERE id=?',(page['page_id'],))
        db.execute('INSERT INTO pages(id,file_id,page_number,text,images) VALUES(?,?,?,?,?)',(pid2,f['id'],2,original['text'],original['images']))
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,f['id'],pid2,'{}',value['transcript'],value['transcript'],'rule_candidate','windows_ocr',0))
        db.execute('INSERT INTO rules(id,project_id,source_id,statement,created_at) VALUES(?,?,?,?,?)',(rid,pid,sid,value['transcript'],db.now()))
    frozen=v.plan(pid);payload={**db.loads(task['payload']), 'automatic':True,'original_review_plan':frozen,'original_review_failure_policy':policy(retry)}
    rule_pipeline.ensure_job(task,payload)
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    monkeypatch.setattr(v,'configuration',lambda *args:({},'test-key'))
    return pid,task,payload,frozen['pages'],value


@pytest.mark.parametrize('status',[520,524])
def test_520_does_not_abort_an_independent_page(client,monkeypatch,status):
    pid,task,payload,pages,value=prepared(client,monkeypatch,second=True);calls=[]
    def respond(routed,system,user,manifest,images=None):
        page=manifest['original_review_snapshot'];calls.append(page['page_number'])
        assert manifest['request_options']['streaming'] is True
        if page['page_number']==1:raise provider.ProviderError(f'中转站 HTTP {status}，远端是否执行未知',unknown=True)
        output=json.loads(db.dumps(value));output['decisions'][0]['id']=page['rules'][0]['id']
        rid=saved(pid,task,page,output)
        return {'text':db.dumps(output),'run_id':rid,'provider_snapshot':{'model':'test-vision'}}
    monkeypatch.setattr(tasks,'model_call',respond)
    result=v.process(task,payload)
    assert set(calls)=={1,2} and not result['complete']
    assert result['original_review']['isolated_http520_pages']==1
    assert result['original_review']['fixed_ids']==[pages[1]['rules'][0]['id']]
    assert a.receipt(pid,'rule',pages[1]['rules'][0]['id'])['completed']
    assert not a.receipt(pid,'rule',pages[0]['rules'][0]['id']).get('completed')


def test_unknown_520_is_never_resent_without_explicit_attempt_consent(client,monkeypatch):
    pid,task,payload,pages,value=prepared(client,monkeypatch)
    rid=saved(pid,task,pages[0],value)
    db.execute("UPDATE generation_runs SET status='outcome_unknown',cost=NULL,error='HTTP 520' WHERE id=?",(rid,))
    monkeypatch.setattr(tasks,'model_call',lambda *args,**kw:pytest.fail('Unknown request resent'))
    result=v.process(task,payload)
    assert not result['complete'] and result['original_review']['remaining']


def test_explicit_520_attempt_is_bounded_across_reentry(client,monkeypatch):
    pid,task,payload,pages,value=prepared(client,monkeypatch,retry=True);calls=[]
    def fail(routed,system,user,manifest,images=None):
        calls.append(manifest['original_review_attempt_key']);rid=db.uid()
        db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (rid,task['id'],pid,'outcome_unknown','test-vision','openai',db.dumps(manifest),.3,'HTTP 520',db.now()))
        raise provider.ProviderError('HTTP 520',unknown=True)
    monkeypatch.setattr(tasks,'model_call',fail)
    for _ in range(3):v.process(task,payload)
    assert len(calls)==2 and len(set(calls))==2
    assert db.one("SELECT COUNT(*) n FROM generation_runs WHERE status='outcome_unknown'")['n']==2
    assert budget(pid)['unresolved_reserved']==pytest.approx(.6)


def test_other_http_errors_still_pause_before_later_serial_page(client,monkeypatch):
    pid,task,payload,pages,value=prepared(client,monkeypatch,second=True)
    payload.pop('original_review_failure_policy');db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(payload),task['id']))
    calls=[]
    def fail(*args,**kw):calls.append(1);raise provider.ProviderError('HTTP 403')
    monkeypatch.setattr(tasks,'model_call',fail)
    result=v.process(task,payload)
    assert len(calls)==1 and result['pause_reason']=='HTTP 403'


def expense_fixture(client,monkeypatch,case=None):
    pid,task,payload,pages,value=prepared(client,monkeypatch)
    cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    key_hash=hashlib.sha256(b'expense-fixture-secret').hexdigest()
    extra={'purpose':'autopilot_original_review','rule_job_id':payload['rule_job_id'],'original_review_key':v.digest([v.VERSION,pages[0]]),
           'original_review_failure_policy':policy(),'provider_route':'gpt','actual_provider':cfg,'actual_provider_credential_hash':key_hash}
    if case=='other_page':extra['original_review_key']='unrelated-page'
    if case=='other_job':extra['rule_job_id']='unrelated-job'
    if case=='other_account':extra['actual_provider_credential_hash']='another-account'
    if case=='other_model':extra['actual_provider']={**cfg,'model':'another-model'}
    rid=seed(pid,cfg,status='completed' if case=='completed_unpriced' else 'outcome_unknown',extra=extra)
    db.execute('UPDATE generation_runs SET task_id=?,error=? WHERE id=?',(task['id'],'HTTP 502' if case=='other_error' else 'HTTP 520',rid))
    if case=='unconsented':payload.pop('original_review_failure_policy')
    db.execute("UPDATE tasks SET status='running',payload=? WHERE id=?",(db.dumps(payload),task['id']))
    return pid,cfg,rid,db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def test_owned_520_hold_can_continue_without_settling_or_releasing_it(client,monkeypatch):
    pid,cfg,rid,task=expense_fixture(client,monkeypatch)
    before=db.one('SELECT * FROM generation_runs WHERE id=?',(rid,));occupation=budget(pid)
    result=expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=task)
    assert result['acknowledged_unknown_run_ids']==[rid]
    assert db.one('SELECT * FROM generation_runs WHERE id=?',(rid,))==before
    assert budget(pid)['used']==occupation['used'] and budget(pid)['unresolved_reserved']==2
    assert expense.policy(pid)['block_on_unresolved'] is True
    with pytest.raises(BudgetExceeded):expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret')


@pytest.mark.parametrize('case',['other_page','other_job','other_account','other_model','other_error','unconsented','completed_unpriced'])
def test_520_scope_cannot_exempt_other_obligations(client,monkeypatch,case):
    pid,cfg,rid,task=expense_fixture(client,monkeypatch,case)
    with pytest.raises(BudgetExceeded,match='未核实'):
        expense.preflight(pid,expense.resolve_config(pid,cfg,'expense-fixture-secret'),'expense-fixture-secret',task=task)


def test_transport_520_carries_status_but_is_not_a_safe_automatic_retry():
    with pytest.raises(provider.ProviderError) as result:provider.response_error(httpx.Response(520,json={'error':'gateway'}))
    assert result.value.http_status==520 and result.value.unknown and not result.value.retryable
