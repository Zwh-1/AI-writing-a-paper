"""Cross-boundary regressions reproduced from the 24-image run."""
from copy import deepcopy
import hashlib
import time

import pytest

from test_workbench import client  # noqa: F401
from test_paper_writing import manuscript  # noqa: F401
from test_paper_restart_guards import saved_candidate
from test_request_execution import configured, wire
from test_deepseek_pool import ok
from task_test_helpers import claimed_task
from app import db, documents, tasks, provider, request_execution, runtime_identity
from app import model_response_archive as archive
from app.paper_operations import coverage
from app.writing_agent.review_response import coverage_batches


def test_operations_reads_progress_and_billing_without_mutating_requests(manuscript):
    tid, output=saved_candidate(manuscript, 'incomplete', complete=True)
    stamp=db.now()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
               ('unknown-retained',tid,manuscript['pid'],'outcome_unknown','synthetic','openai','{}',.75,stamp))
    before=db.rows('SELECT * FROM generation_runs')
    task_before=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    response=manuscript['client'].get(f'/api/v1/projects/{manuscript["pid"]}/paper-writing/{tid}/operations')
    assert response.status_code==200,response.text
    value=response.json()
    assert value['coverage']['generation_complete'] and value['coverage']['saved_sections']==5
    assert value['coverage']['blocks_reviewed']==0 and value['coverage']['delivery_level']=='candidate_preview'
    assert value['budget']['amounts']['unknown_reserved']==.75
    assert value['budget']['occupied']==.75 and value['budget']['remaining']==pytest.approx(value['budget']['limit']-.75)
    assert value['forecast']['remaining_estimate'] is None
    assert db.rows('SELECT * FROM generation_runs')==before
    assert db.one('SELECT * FROM tasks WHERE id=?',(tid,))==task_before


def candidate():
    doc=documents.normalize(documents.text_document('正文一。\n正文二。'))
    ids=[node['attrs']['nodeId'] for node in doc['content']]
    return {'paper_hash':'current','complete':True,'paper_sections':[{'section_id':'s','document':doc}]},ids


def test_provided_blocks_cannot_be_confused_with_declared_review_coverage():
    output,ids=candidate()
    output['whole_paper_review']={'paper_hash':'current','status':'completed','coverage_complete':True,
        'chunks':[{'section_id':'s','node_ids':ids,'coverage_complete':True,
                   'coverage_receipt':{'declaration':'not_reported'}}],
        'coherence_coverage':{'complete':True},'findings':[]}
    view=coverage(output)
    assert view['blocks_provided']==2 and view['blocks_reviewed']==0
    assert view['delivery_level']=='candidate_preview'
    output['whole_paper_review']['chunks'][0]['coverage_receipt']['declaration']='reported_true'
    assert coverage(output)['delivery_level']=='model_reviewed_draft'
    output['whole_paper_review']['findings']=[{'severity':'blocker','message':'仍有原始阻塞，桶尚未重建'}]
    assert coverage(output)['hard_blockers']==1
    assert coverage(output)['delivery_level']=='candidate_preview'


def test_outdated_reviews_and_rejected_revisions_are_visible_separately():
    output,ids=candidate()
    output['whole_paper_review']={'paper_hash':'older','status':'completed','coverage_complete':True,
        'chunks':[{'section_id':'s','node_ids':ids,'coverage_complete':True,'coverage_receipt':{'declaration':'reported_true'}}]}
    output['paper_sections'][0]['writing_quality']={'repair_rounds':[{'accepted':False,'reason':'超过既有字数限制'}]}
    value=coverage(output)
    assert value['blocks_reviewed']==0 and value['review_status']=='outdated'
    assert value['sections'][0]['latest_repair_accepted'] is False


def test_coverage_batches_preserve_frozen_membership_when_capacity_changes(client):
    from test_workbench import project
    task={'id':'coverage-task','project_id':project(client)}
    passages=[{'node_id':f'p{i}','text':'实际正文'} for i in range(23)]
    first=coverage_batches(task,'original-review',passages,{'max_output_tokens':2048})
    assert [len(part) for part in first]==[10,10,3]
    assert [row for part in first for row in part]==passages
    assert coverage_batches(task,'original-review',passages,{'max_output_tokens':8192})==first
    with pytest.raises(ValueError):coverage_batches(task,'original-review',passages,{'max_output_tokens':1536})


def test_long_named_implementation_is_read_before_header_with_explicit_unread_tail():
    from app.project_grounding import implementation_ranges
    units=[{'kind':'function','symbol':'unrelated','line_start':90,'line_end':130},
           {'kind':'function','symbol':'evolveCombined','line_start':200,'line_end':700}]
    ranges,gaps=implementation_ranges(units,'evolve combined',800,70,True)
    assert ranges[:3]==[(200,309),(310,419),(420,529)]
    assert ranges[-1]==(1,70)
    assert gaps[0]['line_start']==530 and gaps[0]['line_end']==700
    assert all(end-start<110 for start,end in ranges)


def test_completed_response_survives_failure_before_derived_metadata_persistence(client,monkeypatch):
    from app import ai_request_cache
    pid,_=configured(client)
    sent=wire(monkeypatch,lambda request:ok())
    original=ai_request_cache.wire_key
    def failure(*args,**kwargs):
        if db.one("SELECT id FROM request_execution_events WHERE event_type='complete_response_archived'"):
            raise RuntimeError('derived metadata failure after a complete response')
        return original(*args,**kwargs)
    monkeypatch.setattr(ai_request_cache,'wire_key',failure)
    task=tasks.enqueue(pid,'provider_probe',{})
    with claimed_task(task) as owned:
        with pytest.raises(RuntimeError,match='derived metadata'):
            tasks.model_call(owned,'fixed system','fixed original',{})
    assert len(sent)==1
    row=db.one('SELECT * FROM generation_runs')
    assert row['status']=='completed' and db.loads(row['manifest'])['complete_response_archive']['restored_locally']
    assert db.loads(row['manifest'])['output_blob']
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='complete_model_response_restored_locally'")['n']==1
    assert db.one("SELECT COUNT(*) n FROM request_execution_events WHERE event_type='response_body_archived'")['n']==1
    monkeypatch.setattr(ai_request_cache,'wire_key',original)
    with claimed_task(db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))) as owned:
        replayed=tasks.model_call(owned,'fixed system','fixed original',{})
    assert replayed['complete_response_replay'] and len(sent)==1
    assert replayed['run_id']==row['id'] and db.one('SELECT COUNT(*) n FROM generation_runs')['n']==1


def test_archive_recovery_does_not_promote_partial_unknown_or_another_request(client,monkeypatch):
    import httpx
    pid,_=configured(client)
    seen=wire(monkeypatch,lambda request:(_ for _ in ()).throw(httpx.ReadTimeout('unknown',request=request)))
    task=tasks.enqueue(pid,'provider_probe',{})
    with claimed_task(task) as owned:
        with pytest.raises(provider.ProviderError):tasks.model_call(owned,'system','input',{})
        row=db.one('SELECT * FROM generation_runs')
        assert not archive.restore(owned,row['id'])
    assert len(seen)==1 and db.one('SELECT * FROM generation_runs')==row


def test_semantic_activity_is_not_suppressed_by_the_preceding_sse_keepalive(monkeypatch):
    from app import task_scheduling
    seen=[]
    monkeypatch.setattr(db,'execute',lambda *a,**k:None)
    monkeypatch.setattr(__import__('app.task_transitions',fromlist=['assert_current']),'assert_current',lambda task:None)
    monkeypatch.setattr(task_scheduling,'check_deadline',lambda task:None)
    monkeypatch.setattr(task_scheduling,'semantic',lambda task:seen.append(task['id']))
    token=request_execution._SCOPE.set({'task':{'id':'t'},'active':{'id':'a'}})
    try:
        request_execution.activity()
        request_execution.activity(semantic=True)
    finally:request_execution._SCOPE.reset(token)
    assert seen==['t']


def test_runtime_source_mismatch_is_a_presend_failure(monkeypatch):
    monkeypatch.setattr(runtime_identity,'_LOADED',{'worker':{'source_fingerprint':'old'}})
    monkeypatch.setattr(runtime_identity,'packaged_manifest',lambda:None)
    monkeypatch.setattr(runtime_identity,'build_manifest',lambda **kwargs:{'source_fingerprint':'new'})
    with pytest.raises(provider.ProviderError) as failure:runtime_identity.assert_loaded_current()
    assert failure.value.failure_phase=='policy_before_http' and failure.value.code=='RUNTIME_BUILD_MISMATCH'


def test_separate_transport_timeouts_are_bounded_and_do_not_change_identity():
    base={**provider.DEFAULT,'timeout_seconds':60,'base_url':'https://example.invalid','model':'fixed'}
    result=provider.apply_request_options(base,{'read_timeout_seconds':30,'write_timeout_seconds':15,'pool_timeout_seconds':5})
    assert result['read_timeout_seconds']==30 and result['base_url']==base['base_url']
    assert result['model']==base['model']
    for invalid in (0,-1,61,float('inf'),True):
        with pytest.raises(ValueError):provider.apply_request_options(base,{'read_timeout_seconds':invalid})


def test_start_rechecks_existing_failed_progress_inside_enqueue_transaction(manuscript,monkeypatch):
    from app import paper_restart_guard
    from test_paper_writing import launch
    tid,output=saved_candidate(manuscript)
    original=paper_restart_guard.existing_generation;calls=[]
    def competing_start(*args,**kwargs):
        calls.append(True)
        return None if len(calls)==1 else original(*args,**kwargs)
    monkeypatch.setattr(paper_restart_guard,'existing_generation',competing_start)
    response=launch(manuscript)
    assert response.status_code==200,response.text
    assert len(calls)==2 and response.json()['id']==tid
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write_paper'")['n']==1
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])==output


def test_circuit_counts_distinct_real_failures_and_never_releases_unknowns(client,monkeypatch):
    import httpx
    from app import provider_health, security
    pid,_=configured(client)
    seen=wire(monkeypatch,lambda request:(_ for _ in ()).throw(httpx.ReadTimeout('unknown',request=request)))
    for index in range(2):
        task=tasks.enqueue(pid,'provider_probe',{'index':index})
        with claimed_task(task) as owned:
            with pytest.raises(provider.ProviderError) as failure:tasks.model_call(owned,'system',str(index),{})
            assert failure.value.unknown
    unknowns=db.rows("SELECT * FROM generation_runs WHERE status='outcome_unknown' ORDER BY id")
    latest=db.loads(unknowns[0]['manifest'])['actual_provider']
    value=provider_health.status(latest,security.get_key())
    assert value['state']=='cooldown' and value['recent_unknown_failures']==2
    third=tasks.enqueue(pid,'provider_probe',{'index':3})
    with claimed_task(third) as owned:
        with pytest.raises(provider.ProviderError) as blocked:tasks.model_call(owned,'system','third',{})
    assert blocked.value.code=='PROVIDER_CIRCUIT_OPEN' and len(seen)==2
    assert db.rows("SELECT * FROM generation_runs WHERE status='outcome_unknown' ORDER BY id")==unknowns
    after=provider_health.status(latest,security.get_key(),now=time.time()+61)
    assert after['state']=='degraded' and after['retry_after_seconds']==0


def test_completed_archive_restores_after_process_loss_without_a_second_send(client,monkeypatch):
    pid,_=configured(client)
    sent=wire(monkeypatch,lambda request:ok())
    task=tasks.enqueue(pid,'provider_probe',{})
    with claimed_task(task) as owned:
        result=tasks.model_call(owned,'system','input',{})
        row=db.one('SELECT * FROM generation_runs WHERE id=?',(result['run_id'],))
        meta=db.loads(row['manifest']);meta.pop('output_blob',None)
        db.execute("UPDATE generation_runs SET status='outcome_unknown',cost=NULL,manifest=? WHERE id=?",(db.dumps(meta),row['id']))
        assert archive.restore(owned,row['id'])
        assert not archive.restore(owned,row['id'])
    restored=db.one('SELECT * FROM generation_runs WHERE id=?',(row['id'],))
    assert len(sent)==1 and restored['status']=='completed' and restored['reserved']==row['reserved']
    assert restored['cost']==row['cost'] and db.loads(restored['usage'])==db.loads(row['usage'])


def test_export_delivery_receipt_binds_exact_document_bytes_and_versions(client):
    from app import export_service,exports
    from test_workbench import project,manual_package,section,save
    pid=project(client);manual_package(client,pid);sid=section(client,pid)
    assert save(client,sid,'静态设计说明，执行证据待补。').status_code==200
    before=db.rows('SELECT * FROM generation_runs')
    result=export_service.generate(pid,{'format':'markdown','mode':'draft'})
    receipt=result['delivery_receipt']
    assert receipt['human_approval_implied'] is False and receipt['visual_verification']=='not_run'
    assert receipt['sections']==[{'section_id':sid,'revision_id':db.one('SELECT current_revision_id FROM sections WHERE id=?',(sid,))['current_revision_id']}]
    target=next(item for item in receipt['artifacts'] if item['name']=='document.md')
    folder=exports.DATA/'exports'/result['export_id']
    assert target['sha256']==hashlib.sha256((folder/'document.md').read_bytes()).hexdigest()
    assert '待补' in (folder/'document.md').read_text(encoding='utf-8')
    assert db.loads((folder/'交付回执.json').read_text(encoding='utf-8'))==receipt
    assert db.rows('SELECT * FROM generation_runs')==before


def test_reload_guard_allows_idle_unknowns_but_never_active_work(client):
    import importlib.util
    from pathlib import Path
    from test_workbench import project
    spec=importlib.util.spec_from_file_location('reload_guard_fixture',Path(__file__).resolve().parents[1]/'scripts/runtime_reload_guard.py')
    guard=importlib.util.module_from_spec(spec);spec.loader.exec_module(guard)
    pid=project(client)
    task=tasks.enqueue(pid,'provider_probe',{})
    db.execute("UPDATE tasks SET status='failed' WHERE id=?",(task['id'],))
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
               ('historical-unknown',task['id'],pid,'outcome_unknown','synthetic','openai','{}',.5,db.now()))
    before=guard.observe(db.DB_PATH.parent)
    assert before['can_reload'] and before['historical_unknowns']==1
    db.set_setting('runtime_drain',True)
    after=guard.observe(db.DB_PATH.parent)
    assert before['ledger_hash']==after['ledger_hash'] and before['settings_hash']==after['settings_hash']
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(task['id'],))
    assert not guard.observe(db.DB_PATH.parent)['can_reload']


def test_loaded_source_fence_leaves_queued_tasks_untouched(client,monkeypatch):
    from test_workbench import project
    task=tasks.enqueue(project(client),'provider_probe',{})
    monkeypatch.setattr(runtime_identity,'_LOADED',{'worker':{'source_fingerprint':'old'}})
    monkeypatch.setattr(runtime_identity,'packaged_manifest',lambda:None)
    monkeypatch.setattr(runtime_identity,'build_manifest',lambda **kwargs:{'source_fingerprint':'new'})
    before=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert tasks.run_one(task['id']) is False
    assert db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))==before
