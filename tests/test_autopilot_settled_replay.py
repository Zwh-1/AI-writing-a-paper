from test_workbench import client,project,file
from app import db,tasks,ai_autopilot as auto,expense_evidence as expenses,provider,material_summary
from test_ai_autopilot import seed,fake_model
import pytest


def unknown(pid,task,fid,fingerprint='old-contract'):
    rid=db.uid()
    manifest={'purpose':'material_summary','material_file_id':fid,'file_ids':[fid],'source_hash':fingerprint,'autopilot_fingerprints':[fingerprint]}
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(rid,task['id'],pid,'outcome_unknown','test','openai',db.dumps(manifest),.075693,db.now()))
    return rid


def test_closure_preserves_unknown_replay_guard_across_material_contract_changes(client):
    pid=project(client);f=file(client,pid,'旧请求对应原件。',role='rules');t=tasks.enqueue(pid,auto.KIND,{'budget_limit':5})
    rid=unknown(pid,t,f['id'])
    result=expenses.close_unverifiable(pid,[rid],'服务商不提供逐请求回执，用户授权按原预留上界结转并保留未知响应','reserved')
    assert result['amount']==.075693
    assert db.one('SELECT status,cost,reserved FROM generation_runs WHERE id=?',(rid,))=={'status':'manually_settled','cost':.075693,'reserved':.075693}
    assert auto.unknown_request(pid,'old-contract')
    assert auto.material_unknown_request(pid,f['id'],'changed-contract')
    other=file(client,pid,'其他可继续处理资料。',role='rules')
    assert not auto.material_unknown_request(pid,other['id'],'other-contract')
    from app.autopilot_recovery import blockers
    assert not blockers(pid)


def test_resume_skips_settled_unknown_material_and_continues_other_work(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch);other=file(client,pid,'其他资料包含完整写作指导。')
    t=tasks.enqueue(pid,auto.KIND,{'budget_limit':5,'auto_publish':False})
    rid=unknown(pid,t,f['id'])
    expenses.close_unverifiable(pid,[rid],'逐请求账单和响应均无法取得，授权按预留上界登记而不重发旧请求','reserved')
    summarized=[]
    def generate(task,payload):
        assert payload['file_id']!=f['id'],'Settled unknown material was resent'
        summarized.append(payload['file_id'])
        _,pages,fp=material_summary.source(payload['file_id'])
        data={'overview':'已保存的独立资料归纳','key_points':[{'text':'其他资料包含完整写作指导。','pages':[1]}],'topics':[]}
        db.execute('INSERT OR REPLACE INTO material_summaries VALUES(?,?,?,?,?,?,?)',(payload['file_id'],fp,'synthetic',db.dumps(data),'synthetic',task['id'],db.now()))
    db.execute('DELETE FROM material_summaries WHERE file_id=?',(f['id'],))
    monkeypatch.setattr(material_summary,'generate',generate)
    monkeypatch.setattr(tasks,'model_call',fake_model([]))
    result=auto._process(t,db.loads(t['payload']))
    assert f['id'] not in summarized and other['id'] in summarized
    assert db.one('SELECT status FROM generation_runs WHERE id=?',(rid,))['status']=='manually_settled'
    assert not result['complete']
