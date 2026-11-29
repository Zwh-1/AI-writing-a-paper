"""Long-term learning invariants; isolated databases and synthetic transports only."""
from copy import deepcopy
import json
import pytest
from fastapi import HTTPException
from test_workbench import client,project,file
from app import db,security,resource_refs,research_records as records,project_memory as memory,tasks
from app import memory_learning as learning,memory_validation as validation,memory_consolidation as consolidate
from app import memory_episodes as episodes,memory_retrieval as retrieval,memory_usage as usage


def source(pid,text='本次检查只适用于协议 v1；没有真实并发执行结果。'):
    return records.save(pid,'note',{'title':'原始检查记录','text':text})


def procedure(pid,*,conditions=None,operations=None):
    raw=source(pid)
    return learning.create(pid,'procedural_experience','条件化补丁处理','反馈字段与正文补丁分开检查；仍保留哈希与范围约束。',
        refs=[resource_refs.make(pid,'note',raw['id'])],metadata={'applicability':{'conditions':conditions or ['只适用于协议 v1'],
            **({'operations':operations} if operations else {})},'topic':'patches'})


def running(pid,kind='memory_consolidate',payload=None):
    task=tasks.enqueue(pid,kind,payload or {})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def review(pid,row,**extra):
    return validation.validate(pid,row['id'],{'expected_revision':row['revision'],'method':'human_review',
        'note':'已对照来源核对处理方式，只在登记的条件内适用。','confirm':True,'idempotency_key':db.uid(),**extra})


def test_import_is_candidate_not_author_confirmation(client,monkeypatch,tmp_path):
    from app import memory_files
    pid=project(client);monkeypatch.setattr(memory_files,'DATA',tmp_path)
    folder=memory_files.root(pid);folder.mkdir(parents=True,exist_ok=True)
    path=folder/'import.md';path.write_text('# 要求\n\n以后默认引用所有文献。',encoding='utf-8')
    result=memory_files.import_file(pid,str(path.relative_to(tmp_path)))
    row=records.get(pid,result['imported'])
    assert row['data']['memory_state']=='candidate' and row['data']['confirmation']=='candidate'
    assert not memory.snapshot(pid)['entries']


def test_model_cannot_confirm_experience_through_author_endpoint(client):
    pid=project(client);row=procedure(pid)
    response=client.post(f'/api/v1/projects/{pid}/memory',json={'id':row['id'],'expected_revision':row['revision'],
        'kind':'procedural_experience','subject':row['data']['subject'],'text':row['data']['text'],'action':'confirm'})
    assert response.status_code==409
    assert records.get(pid,row['id'])['data']['memory_state']=='candidate'


def test_source_check_does_not_publish_but_explicit_scoped_review_does(client):
    pid=project(client);row=procedure(pid)
    result=validation.validate(pid,row['id'],{'expected_revision':row['revision'],'method':'source_check','note':'原件版本可回查', 'idempotency_key':'check'})
    assert result['checks'][0]['status']=='source_checked'
    assert records.get(pid,row['id'])['data']['memory_state']=='candidate'
    result=review(pid,row);current=records.get(pid,row['id'])
    assert result['checks'][0]['status']=='human_reviewed'
    assert current['data']['memory_state']=='active' and current['data']['evidence'] is False
    assert learning.applicability(pid,current)=='applicable'


def test_generic_note_edit_invalidates_validation_for_new_revision(client):
    pid=project(client);row=procedure(pid);review(pid,row);row=records.get(pid,row['id'])
    edited=records.save(pid,'note',{**row['data'],'text':'修改后的说法需要再次核验。'},identity=row['id'],expected_revision=row['revision'])
    assert learning.applicability(pid,edited)=='unverified'
    with pytest.raises(HTTPException):records.save(pid,'note',{**edited['data'],'validation':{'status':'reproduced'}},identity=edited['id'],expected_revision=edited['revision'])


def test_retraction_records_counterexample_and_does_not_recreate_forgotten_candidate(client):
    pid=project(client);row=procedure(pid);review(pid,row);row=records.get(pid,row['id']);counter=source(pid,'在协议 v2 中原方案不成立。')
    result=validation.retract(pid,row['id'],{'expected_revision':row['revision'],'note':'出现新协议反例',
        'counterexample_refs':[resource_refs.make(pid,'note',counter['id'])]})
    assert result['record']['data']['lifecycle']=='retracted'
    assert learning.applicability(pid,result['record'])=='suppressed'
    assert learning.create(pid,'procedural_experience',row['data']['subject'],row['data']['text']) is None
    assert not retrieval.search(pid,'补丁')['items']


def test_forget_suppression_survives_raw_source_replay(client):
    pid=project(client);row=procedure(pid)
    memory.remove(pid,row['id'],row['revision'])
    assert learning.create(pid,'procedural_experience',row['data']['subject'],row['data']['text']) is None
    assert db.one('SELECT fingerprint FROM memory_suppressions WHERE record_id=?',(row['id'],))


def test_episode_retries_are_one_independent_case_and_preserve_members(client):
    pid=project(client);task=running(pid,'write',{'operation':'generate'})
    db.execute("UPDATE tasks SET status='failed',error='temporary failure' WHERE id=?",(task['id'],))
    first=episodes.capture(task['id']);again=episodes.capture(task['id'])
    assert first['id']==again['id'] and first['revision']==again['revision']
    db.execute("UPDATE tasks SET status='succeeded',attempt=2,error=NULL WHERE id=?",(task['id'],))
    second=episodes.capture(task['id'])
    assert second['id']==first['id'] and second['revision']>first['revision']
    assert second['data']['independent_case_count']==1 and second['data']['outcome']['human_accepted'] is False
    assert db.one('SELECT COUNT(*) n FROM memory_episode_members WHERE episode_id=?',(first['id'],))['n']==2
    assert first['id'] not in [item['id'] for item in memory.snapshot(pid)['entries']]


def test_unknown_episode_never_claims_success_or_free_retry(client):
    pid=project(client);task=running(pid,'deep_research')
    db.execute("UPDATE tasks SET status='outcome_unknown' WHERE id=?",(task['id'],))
    row=episodes.capture(task['id'])
    assert row['data']['outcome']['task_status']=='outcome_unknown'
    assert '不能认定失败' in row['data']['text'] and '可以安全重试' in row['data']['text']


def test_source_permission_revocation_blocks_search_and_expansion(client):
    pid=project(client);original=file(client,pid)
    row=learning.create(pid,'procedural_experience','资料处理','仅限当前来源条件。',refs=[resource_refs.make(pid,'file',original['id'])],
        metadata={'applicability':{'conditions':['当前来源版本']}})
    review(pid,row)
    assert retrieval.search(pid,'资料',remote=True)['items']
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    assert not retrieval.search(pid,'资料',remote=True)['items']
    with pytest.raises(HTTPException):retrieval.read(pid,row['id'],remote=True)


def test_wrong_project_and_task_scope_cannot_leak_memory(client):
    pid=project(client);other=project(client);row=procedure(pid);review(pid,row)
    assert not retrieval.search(other,'补丁',remote=True)['items']
    with pytest.raises(HTTPException):retrieval.read(other,row['id'])
    scoped=learning.create(pid,'open_question','任务内问题','仅用于特定任务。',scope={'kind':'task','id':running(pid,'write')['id']},active=True)
    another=running(pid,'write')
    assert not retrieval.search(pid,'任务内',task=another,remote=True)['items']


def test_frozen_task_does_not_see_later_procedures_or_independent_history(client):
    pid=project(client);task=running(pid,'write')
    row=procedure(pid);review(pid,row)
    assert not retrieval.search(pid,'补丁',task=task,remote=True)['items']
    with pytest.raises(HTTPException):retrieval.read(pid,row['id'],task=task,remote=True)
    fresh=running(pid,'write',{'independent_regeneration':True})
    assert not retrieval.search(pid,'补丁',task=fresh,remote=True)['items']


def test_protocol_and_operation_conditions_are_hard_filters(client):
    pid=project(client);row=procedure(pid,operations=['evidence_revision']);review(pid,row);row=records.get(pid,row['id'])
    assert learning.applicability(pid,row,operation='generate')=='scope_mismatch'
    assert learning.applicability(pid,row,operation='evidence_revision')=='applicable'
    assert not retrieval.search(pid,'补丁',operation='generate',remote=True)['items']


def test_consolidation_plan_is_read_only_and_changed_input_rejected(client):
    pid=project(client);row=procedure(pid);before=memory_store_count(pid)
    plan=consolidate.preview(pid)
    assert memory_store_count(pid)==before and plan['model_requests']==0
    task=running(pid,payload={'plan':plan,'mode':'local'})
    records.save(pid,'note',{**row['data'],'text':'输入正文已变化，必须重新预览。'},identity=row['id'],expected_revision=row['revision'])
    with pytest.raises(HTTPException,match='版本'):consolidate.commit(task,plan)


def memory_store_count(pid):return db.one('SELECT COUNT(*) n FROM memory_events WHERE project_id=?',(pid,))['n']


def test_local_consolidation_makes_no_model_call_and_commits_cursor(client,monkeypatch):
    from app import provider
    pid=project(client);procedure(pid)
    plan=consolidate.preview(pid);task=running(pid,payload={'plan':plan,'mode':'local'})
    monkeypatch.setattr(provider,'generate',lambda *a,**k:pytest.fail('local consolidation sent model request'))
    result=consolidate.run(task)
    assert result['complete'] and not result['created_ids']
    assert db.one('SELECT cursor FROM memory_learning_dirty WHERE project_id=?',(pid,))['cursor']==plan['end_cursor']


def test_old_worker_cannot_commit_and_cancel_does_not_overwrite(client):
    pid=project(client);procedure(pid);plan=consolidate.preview(pid)
    task=running(pid,payload={'plan':plan,'mode':'local'})
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):consolidate.commit(task,plan)


def test_model_consolidation_requires_explicit_budget_and_enable(client):
    pid=project(client);procedure(pid);plan=consolidate.preview(pid,mode='model')
    with pytest.raises(HTTPException):consolidate.enqueue(pid,{'mode':'model','expected_watermark':plan['watermark'],'budget_limit':1})
    learning.save_policy(pid,{'model_enabled':True})
    for limit in (None,0,True,float('nan'),float('inf')):
        with pytest.raises(HTTPException):consolidate.enqueue(pid,{'mode':'model','expected_watermark':plan['watermark'],'budget_limit':limit})


def test_model_candidates_cannot_forge_verification_and_shadow_has_no_writes(client,monkeypatch):
    pid=project(client);raw=source(pid);row=procedure(pid)
    learning.save_policy(pid,{'model_enabled':True})
    plan=consolidate.preview(pid,mode='model')
    task=running(pid,payload={'plan':plan,'mode':'model','shadow':True})
    monkeypatch.setattr(consolidate,'_model',lambda *args:([{'subject':'候选','text':'仅适用本次协议。','source_ids':[row['id']],
        'conditions':['协议 v1'],'topic':'patches'}],'synthetic'))
    before=db.one('SELECT COUNT(*) n FROM studio_records')['n'];result=consolidate.run(task)
    assert result['shadow'] and not result['created_ids']
    assert db.one('SELECT COUNT(*) n FROM studio_records')['n']==before


def test_delivery_and_application_are_separate_and_idempotent(client):
    pid=project(client);row=procedure(pid);review(pid,row);row=records.get(pid,row['id']);task=running(pid,'write')
    item={'id':row['id'],'revision':row['revision']}
    usage.record(task,item,'delivered',detail={'wire_hash':'actual'})
    usage.record(task,item,'delivered',detail={'wire_hash':'actual'})
    assert len(usage.list_usage(pid,row['id'])['events'])==1
    with pytest.raises(HTTPException):usage.evaluate(pid,row['id'],{'task_id':task['id'],'expected_revision':row['revision'],
        'event':'applied','note':'未明确确认'})
    result=usage.evaluate(pid,row['id'],{'task_id':task['id'],'expected_revision':row['revision'],
        'event':'applied','note':'已检查实际响应遵循协议，但不证明项目验收。','confirm':True})
    assert {x['event_kind'] for x in result['events']}=={'delivered','applied'}


def test_registered_check_rejects_model_self_report(client):
    pid=project(client);row=procedure(pid)
    with pytest.raises(HTTPException):review(pid,row,method='registered_check',artifact_id='model_says_passed')


def test_typed_injection_preserves_hypothesis_and_procedure_authority():
    result=retrieval.typed([{'kind':'working_hypothesis','text':'可能'}, {'kind':'procedural_experience','text':'有限经验'},
        {'kind':'author_decision','text':'作者要求'}])
    assert len(result['working_hypotheses'])==len(result['verified_procedures'])==len(result['author_constraints'])==1
    assert result['evidence'] is False


def test_automated_text_redacts_credentials_without_recording_secret():
    value=learning.redact('api_key=sk-abcdefghijklmnopqrst password=private-secret token=abcdef')
    assert 'abcdefghijklmnopqrst' not in value and 'private-secret' not in value and 'abcdef' not in value


def test_forgotten_experience_cannot_be_rephrased_from_same_frozen_sources(client):
    pid=project(client);row=procedure(pid);refs=row['data']['source_refs']
    memory.remove(pid,row['id'],row['revision'])
    assert learning.create(pid,'procedural_experience','换一种标题','用不同措辞重新生成同一批来源经验。',refs=refs,metadata={'origin':{'actor_type':'model'}}) is None
    changed=source(pid,'新的独立记录与不同条件，仍须另行验证。')
    assert learning.create(pid,'procedural_experience','新来源候选','不同原始依据仍可以形成待验候选。',refs=[resource_refs.make(pid,'note',changed['id'])])
