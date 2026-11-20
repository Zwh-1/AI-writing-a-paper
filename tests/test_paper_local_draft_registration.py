"""Local recovery registration must preserve fees and require native review."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project  # noqa: F401
from app import db,paper_writing,paper_local_draft


@pytest.fixture
def pending(client,monkeypatch):
    pid=project(client);tid=db.uid();sid=db.uid();stamp=db.now()
    section={'id':sid,'kind':'implementation','target_words':1000,'title':'系统实现'}
    payload={'generation_order':[sid],'snapshot':{'sections':[section]},'budget_limit':10.}
    output={'paper_sections':[],'complete':False}
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,attempt,result,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (tid,pid,'write_paper',db.dumps(payload),'outcome_unknown',1,db.dumps(output),stamp,stamp))
    rid=db.uid();manifest={'section_id':sid,'base_revision_id':None,'writing_stage':'draft'}
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,usage,cost,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (rid,tid,pid,'outcome_unknown','model','openai',db.dumps(manifest),'{}',None,2.,stamp))
    context={'section':section,'operation':'revise'}
    monkeypatch.setattr(paper_local_draft,'recovery_input',lambda *a:(deepcopy(manifest),deepcopy(context)))
    monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    body={'section_id':sid,'source_run_id':rid,'checkpoint_hash':paper_writing.paper_hash(output),
        'candidate':{'paragraphs':[{'text':'本节讨论源码实现和异常边界，所有执行效果仍需记录核验。'}]},
        'acknowledge_local_draft':True,'note':'本地草稿仅供原任务继续做来源和语义核验，不声称服务商返回或人工批准。'}
    return pid,tid,sid,rid,body


def test_registration_keeps_unknown_hold_and_does_not_complete_or_adopt(pending):
    pid,tid,sid,rid,body=pending
    before=db.one('SELECT * FROM generation_runs WHERE id=?',(rid,))
    receipt=paper_local_draft.register(pid,tid,body)
    from app.writing_agent.common import unblob
    assert unblob(receipt['previous_candidate_blob'])=={'paper_sections':[],'complete':False}
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,));result=db.loads(task['result'])
    record=result['local_argument_unit_recoveries'][sid]['0']
    assert record['external_api_response'] is False and record['provenance']['origin']=='codex_recovery_draft'
    assert record['human_review']==record['semantic_review']=='pending'
    assert task['status']=='outcome_unknown' and result['complete'] is False and not result.get('adoption')
    assert result['paper_sections']==[] and receipt['requires_native_resume'] is True
    assert db.one('SELECT * FROM generation_runs WHERE id=?',(rid,))==before


@pytest.mark.parametrize('change',['active','complete','adopted','superseded','hash','section','english','consent'])
def test_registration_rejects_invalid_scope_without_saving_a_record(pending,change):
    pid,tid,sid,rid,body=pending
    t=db.one('SELECT * FROM tasks WHERE id=?',(tid,));out=db.loads(t['result']);payload=db.loads(t['payload'])
    if change=='active':db.execute("UPDATE tasks SET status='running' WHERE id=?",(tid,))
    elif change=='complete':out['complete']=True
    elif change=='adopted':out['adoption']={'review_state':'unverified'}
    elif change=='superseded':out['superseded_by_task_id']='another-task'
    elif change=='hash':body['checkpoint_hash']='changed'
    elif change=='section':body['section_id']='another-section'
    elif change=='english':payload['snapshot']['sections'][0]['kind']='abstract_en'
    else:body['acknowledge_local_draft']=False
    db.execute('UPDATE tasks SET result=?,payload=? WHERE id=?',(db.dumps(out),db.dumps(payload),tid))
    with pytest.raises(HTTPException):paper_local_draft.register(pid,tid,body)
    saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    assert not saved.get('local_argument_unit_recoveries')


def test_registered_draft_is_idempotent_but_cannot_be_silently_replaced(pending):
    pid,tid,sid,rid,body=pending
    first=paper_local_draft.register(pid,tid,body)
    again=paper_local_draft.register(pid,tid,body)
    assert again['idempotent'] is True and again['candidate_blob']==first['candidate_blob']
    body['candidate']['paragraphs'][0]['text']='不同的正文不得静默覆盖已登记草稿。'
    with pytest.raises(HTTPException,match='不同'):paper_local_draft.register(pid,tid,body)
