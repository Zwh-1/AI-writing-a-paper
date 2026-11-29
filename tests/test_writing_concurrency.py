"""Writing DAG overlap, durable candidates, annotation sends and strict recovery."""
from copy import deepcopy
import threading
import time
import pytest
from fastapi import HTTPException
from test_workbench import client  # noqa: F401
from test_writing_flow_integration import writing_project,response  # noqa: F401
from test_writing_flow_safety import _unit_setup
from test_writing_agent import env,start,fake_model  # noqa: F401
from app import db,tasks,provider,writing_flow,writing_concurrency
from app.ai_runtime import policy,cooperation_policy
from app.writing_agent.common import unblob


def planned(e,count=3,edges=()):
    task,section,context,manifest=_unit_setup(e)
    section['target_words']=1700*count
    rows=[{'id':'task-'+str(i),'question':'独立内容点 '+str(i),'words_min':1600,'words_max':1800,
           'atomic_group':None} for i in range(count)]
    context.update(instruction='按实际依据说明各任务点。',section=deepcopy(section))
    context['paper_plan']={'compiler':'paper.plan.compiler.v1','tasks':rows,
        'draft_dependencies':[{'producer':'task-'+str(a),'consumer':'task-'+str(b)} for a,b in edges]}
    context['argument_plan']={'paragraph_cards':[{'id':row['id'],'point_ids':[row['id']],
        'question':row['question'],'role':'claim_and_analysis'} for row in rows]}
    context['writing_brief']={'points':[{'id':row['id'],'text':row['question']} for row in rows]}
    return task,section,context,manifest


def install_drafts(monkeypatch,operation):
    def cached(task,system,request,manifest,**kw):
        assert kw['stage']=='argument_unit'
        index=kw['index'];text=operation(index,request)
        return {'text':db.dumps({'paragraphs':[{'text':text}]}),'run_id':None}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)


def test_protocol_is_server_frozen_and_historical_tasks_are_not_upgraded(writing_project):
    task,*_=planned(writing_project)
    assert writing_concurrency.enabled(task)
    assert cooperation_policy.for_task(task)['writing']==3
    with pytest.raises(HTTPException):policy.freeze('write',{'ai_runtime':{'writing_parallel_version':None}},task['project_id'])
    old=deepcopy(task);body=db.loads(old['payload']);body['ai_runtime'].pop('writing_parallel_version')
    body['ai_runtime']['cooperation'].pop('writing');old['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(old['payload'],old['id']))
    assert not writing_concurrency.enabled(old)
    with policy.inherit_protocol(old):assert 'writing_parallel_version' not in policy.new_protocol(old['project_id'])


def test_independent_drafts_overlap_and_publish_in_plan_order(writing_project,monkeypatch):
    task,section,context,manifest=planned(writing_project)
    lock=threading.Lock();active=0;peak=0
    def draft(index,request):
        nonlocal active,peak
        with lock:active+=1;peak=max(peak,active)
        try:time.sleep([.22,.04,.09][index]);return '任务'+str(index)+'的独立正文。'
        finally:
            with lock:active-=1
    install_drafts(monkeypatch,draft)
    result=writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert peak>=2
    assert [row['text'] for row in db.loads(result['text'])['paragraphs']]==['任务0的独立正文。','任务1的独立正文。','任务2的独立正文。']
    assert manifest['argument_units']['scheduler']==writing_concurrency.VERSION
    assert len(db.rows("SELECT * FROM work_units WHERE kind='writing' AND status='succeeded'"))==3


def test_dependencies_use_actual_upstream_and_do_not_wait_for_unrelated_draft(writing_project,monkeypatch):
    cooperation_policy.settings({'writing':2})
    task,section,context,manifest=planned(writing_project,edges=[(0,2)])
    order=[];seen={};lock=threading.Lock()
    def draft(index,request):
        with lock:order.append(('start',index));seen[index]=deepcopy(request['argument_unit']['previous_actual_paragraphs'])
        time.sleep(.65 if index==1 else .04)
        with lock:order.append(('end',index))
        return '任务'+str(index)+'的已保存正文。'
    install_drafts(monkeypatch,draft)
    writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert order.index(('end',0))<order.index(('start',2))<order.index(('end',1))
    assert seen[0]==seen[1]==[]
    assert [row['text'] for row in seen[2]]==['任务0的已保存正文。']


def test_completed_parallel_units_replay_without_model_calls(writing_project,monkeypatch):
    task,section,context,manifest=planned(writing_project);calls=[]
    install_drafts(monkeypatch,lambda index,request:calls.append(index) or ('独立已保存正文'+str(index)))
    first=writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    second=writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert first==second and sorted(calls)==[0,1,2]


def test_healthy_sibling_survives_failure_and_only_missing_units_resume(writing_project,monkeypatch):
    cooperation_policy.settings({'writing':2})
    task,section,context,manifest=planned(writing_project,count=2)
    barrier=threading.Barrier(2);calls=[];failure=True
    def draft(index,request):
        calls.append(index)
        if failure:
            barrier.wait(timeout=8)
            if index==0:time.sleep(.15);raise provider.ProviderError('confirmed rejection',unknown=False)
        return '保留有效正文'+str(index)
    install_drafts(monkeypatch,draft)
    with pytest.raises(provider.ProviderError):writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert db.one("SELECT COUNT(*) AS n FROM work_units WHERE kind='writing' AND status='succeeded'")['n']==1
    failure=False
    result=writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert result['unit_count']==2 and calls.count(1)==1 and calls.count(0)==2


def test_duplicate_parallel_prose_is_retained_without_automatic_paid_rewrite(writing_project,monkeypatch):
    task,section,context,manifest=planned(writing_project,count=2);calls=[]
    install_drafts(monkeypatch,lambda index,request:calls.append(index) or '完全相同的长段落内容需要避免在独立单元反复出现。'*5)
    for _ in range(2):
        with pytest.raises(ValueError,match='并行正文合并未通过'):writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert sorted(calls)==[0,1]
    assert db.one("SELECT COUNT(*) AS n FROM work_units WHERE kind='writing' AND status='succeeded'")['n']==2


def test_cancellation_stops_queued_drafts(writing_project,monkeypatch):
    cooperation_policy.settings({'writing':1})
    task,section,context,manifest=planned(writing_project);calls=[]
    def draft(index,request):
        calls.append(index);db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
        return '取消前已返回的候选。'
    install_drafts(monkeypatch,draft)
    with pytest.raises(InterruptedError):writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert calls==[0]


def test_changed_original_never_publishes_parallel_candidate(writing_project,monkeypatch):
    cooperation_policy.settings({'writing':1})
    task,section,context,manifest=planned(writing_project);calls=[]
    def draft(index,request):
        calls.append(index);db.execute("UPDATE files SET egress='local_only' WHERE id=?",(writing_project['file']['id'],))
        return '来源权限变化时保留的候选。'
    install_drafts(monkeypatch,draft)
    with pytest.raises((ValueError,HTTPException)):writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert calls==[0]
    assert db.one("SELECT COUNT(*) AS n FROM writing_steps WHERE stage='parallel_argument_unit' AND output_blob IS NOT NULL")['n']==1


def test_dependency_cycle_sends_no_requests(writing_project,monkeypatch):
    task,section,context,manifest=planned(writing_project,edges=[(0,1),(1,0)])
    install_drafts(monkeypatch,lambda *args:pytest.fail('cyclic plan sent a request'))
    with pytest.raises(ValueError,match='依赖存在循环'):writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)


def test_historical_and_summary_drafts_keep_sequential_context(writing_project,monkeypatch):
    task,section,context,manifest=planned(writing_project,count=2)
    section['kind']='conclusion';previous=[]
    def draft(index,request):
        previous.append(deepcopy(request['argument_unit']['previous_actual_paragraphs']))
        return '按序起草的章节片段'+str(index)
    install_drafts(monkeypatch,draft)
    writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert previous[0]==[] and previous[1][0]['text']=='按序起草的章节片段0'
    assert 'scheduler' not in manifest['argument_units']


def test_preparation_sources_overlap_and_keep_result_names(writing_project):
    task,*_=planned(writing_project);barrier=threading.Barrier(2)
    def read(name):barrier.wait(timeout=8);return {'source':name}
    result=writing_concurrency.prepare_materials(task,lambda:read('literature'),lambda:read('guidance'))
    assert result=={'literature':{'source':'literature'},'guidance':{'source':'guidance'}}


def test_quality_branches_start_without_waiting_for_local_checks(writing_project,monkeypatch):
    from app.ai_graphs import quality
    from app import paper_review_compact
    task,section,context,manifest=planned(writing_project)
    discourse_started=threading.Event();local_done=threading.Event();calls=[]
    def local(*args):assert discourse_started.wait(8);calls.append('local');local_done.set();return {'findings':[],'claim_checks':[]}
    def semantic(*args):assert local_done.is_set();calls.append('semantic');return {'findings':[],'claims':[],'coverage_complete':True}
    def discourse(*args):discourse_started.set();calls.append('discourse');return {'findings':[],'coverage_complete':True}
    monkeypatch.setattr(writing_flow,'_local_quality',local);monkeypatch.setattr(writing_flow,'_semantic',semantic)
    monkeypatch.setattr(writing_flow,'_discourse',discourse);monkeypatch.setattr(writing_flow,'_originality',lambda *args:{'findings':[]})
    monkeypatch.setattr(paper_review_compact,'merge_task_coverage',lambda *args:None)
    result=quality.initial(task,section,[{'text':'候选正文'}],context,manifest)
    assert set(result)=={'local','semantic','discourse','originality'} and calls.index('local')<calls.index('semantic')


def annotation_case(e,count=6):
    from app.writing_agent import coordinator,preparation,profiles,prompts
    session=start(e);step=coordinator.enqueue(session['id'],'annotation')
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(step['task_id'],))
    db.execute("UPDATE writing_steps SET state='running',lease_epoch=1 WHERE id=?",(step['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(step['task_id'],));step=db.one('SELECT * FROM writing_steps WHERE id=?',(step['id'],))
    profile=profiles.get(e['pid'],e['profile']['id']);_,cfg,_=profiles.for_session(e['pid'],profile['id'])
    data,manifest=preparation.load(session,profile,[],lambda:None)
    data['sentences']=[{'id':'sentence-'+str(index),'node_id':'paragraph-'+str(index),'text':'候选实际限定语句'+str(index),'start_cp':0,'end_cp':10} for index in range(count)]
    manifest.update(stage='annotation',writing_step_id=step['id'],lease_epoch=1)
    return task,step,profile,data,manifest,prompts.ANNOTATE,{**cfg,'max_output_tokens':4096}


def test_annotation_actual_adapter_overlaps_sends_and_recovers_without_duplicates(env,monkeypatch):
    from app.writing_agent import preparation
    fake_model(monkeypatch);original=provider.generate
    args=annotation_case(env);lock=threading.Lock();entered=threading.Event();active=peak=0
    def transport(*values,**kwargs):
        nonlocal active,peak
        with lock:
            active+=1;peak=max(peak,active)
            if active>=2:entered.set()
        try:assert entered.wait(8);time.sleep(.05);return original(*values,**kwargs)
        finally:
            with lock:active-=1
    monkeypatch.setattr(provider,'generate',transport)
    result,corrections=preparation.annotation(*args,analysis_id='offline-analysis')
    assert peak>=2 and len(result['sentences'])==6
    rows=db.rows('SELECT * FROM generation_runs WHERE task_id=?',(args[0]['id'],))
    assert len(rows)==3 and all(row['status']=='completed' for row in rows)
    assert sum(row['cost'] or 0 for row in rows)==0
    repeat=list(args);repeat[1]=db.one('SELECT * FROM writing_steps WHERE id=?',(args[1]['id'],))
    assert preparation.annotation(*repeat,analysis_id='offline-analysis')==(result,corrections)
    assert len(db.rows('SELECT * FROM generation_runs WHERE task_id=?',(args[0]['id'],)))==3


def test_unknown_annotation_batch_blocks_other_batch_without_new_send(env,monkeypatch):
    from app.writing_agent import provider_adapter
    from app.ai_runtime import parallel
    fake_model(monkeypatch);task,step,profile,data,manifest,system,cfg=annotation_case(env,count=2)
    meta={**manifest,'writing_parallel_version':writing_concurrency.VERSION,'annotation_batch':0,'annotation_sentence_ids':['sentence-0','sentence-1']}
    provider_adapter.call(task,profile,system,data,meta)
    old=db.one('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    db.execute("UPDATE generation_runs SET status='outcome_unknown' WHERE id=?",(old['id'],))
    with parallel.session(task),pytest.raises(provider.ProviderError) as error:
        provider_adapter.call(task,profile,system,data,{**meta,'annotation_batch':1,'annotation_sentence_ids':['other']})
    assert error.value.unknown and db.one('SELECT COUNT(*) AS n FROM generation_runs WHERE task_id=?',(task['id'],))['n']==1


def test_actual_draft_requests_overlap_and_keep_one_ledger_record_per_unit(writing_project,monkeypatch):
    task,section,context,manifest=planned(writing_project)
    lock=threading.Lock();entered=threading.Event();active=peak=0
    def transport(system,user,images=None):
        nonlocal active,peak
        body=db.loads(user);index=body['paper_plan_unit']['index']
        with lock:
            active+=1;peak=max(peak,active)
            if active>=2:entered.set()
        try:
            assert entered.wait(8);time.sleep(.04)
            return response({'paragraphs':[{'text':'真实请求路径中的独立正文'+str(index)}]})
        finally:
            with lock:active-=1
    monkeypatch.setattr(provider,'generate',transport)
    result=writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    rows=db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert peak>=2 and result['unit_count']==3
    assert len(rows)==3 and all(row['status']=='completed' for row in rows)
    assert {db.loads(row['manifest'])['writing_unit_index'] for row in rows}=={0,1,2}
    before={row['id'] for row in rows}
    assert writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)==result
    assert {row['id'] for row in db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))}==before


def test_annotation_healthy_batch_is_saved_when_sibling_fails(env,monkeypatch):
    from app.writing_agent import preparation,provider_adapter
    task,step,profile,data,manifest,system,cfg=annotation_case(env,count=4)
    barrier=threading.Barrier(2);calls=[];failure=True
    def call(task,profile,system,body,meta):
        index=meta['annotation_batch'];calls.append(index)
        if failure:
            barrier.wait(timeout=8)
            if index==0:time.sleep(.1);raise provider.ProviderError('known rejection',unknown=False)
        return {'text':db.dumps({'sentences':[{'sentence_id':row['id'],'role':'transition','claims':[]} for row in body['sentences']],
            'findings':[],'coverage_complete':True,'summary':'当前批次已检查'})}
    monkeypatch.setattr(provider_adapter,'call',call)
    with pytest.raises(provider.ProviderError):preparation.annotation(task,step,profile,data,manifest,system,cfg,'offline-analysis')
    step=db.one('SELECT * FROM writing_steps WHERE id=?',(step['id'],));saved=unblob(step['output_blob'])
    assert set(saved['annotation_checkpoint']['parts'])=={'1'}
    failure=False
    result,_=preparation.annotation(task,step,profile,data,manifest,system,cfg,'offline-analysis')
    assert len(result['sentences'])==4 and calls.count(1)==1 and calls.count(0)==2


def test_coherence_original_ranges_overlap_and_merge_in_request_order(env,monkeypatch):
    from app import documents,security
    from app.writing_agent import coherence,provider_adapter,tools
    task,step,profile,data,manifest,system,cfg=annotation_case(env,count=2)
    section=security.require_section(env['sid']);document=documents.text_document('第一段实际正文。\n\n第二段实际正文。')
    revision=documents.save(section,document,None)
    live=security.require_section(env['sid']);rid=live['current_revision_id']
    actual=documents.current(live);nodes=db.loads(actual['document'])['content']
    requests=[{'section_id':env['sid'],'revision_id':rid,'node_id':node['attrs']['nodeId'],'before':0,'after':0,'reason':'核对原文'} for node in nodes]
    assert len(requests)>=2
    requests=requests[:2];barrier=threading.Barrier(2)
    def call(task,profile,system,body,meta):
        turn=meta['coherence_expansion_round']
        if turn==0:return {'text':db.dumps({'findings':[],'coverage_complete':False,'summary':'需要完整原文','context_requests':requests})}
        assert [row['node_id'] for row in body['expanded_original_passages']]==[row['node_id'] for row in requests]
        return {'text':db.dumps({'findings':[],'coverage_complete':True,'summary':'已核对','context_requests':[]})}
    def read(pid,step_id,name,arguments,*args):
        assert name=='read_section_range';barrier.wait(timeout=8)
        return {'data':{'node_id':arguments['node_id'],'paragraphs':[]}}
    monkeypatch.setattr(provider_adapter,'call',call);monkeypatch.setattr(tools,'execute',read)
    result,final_manifest=coherence.run(task,profile,data,{**manifest,'stage':'coherence'},step['id'])
    assert result['coverage_complete'] and final_manifest['related_revisions'][env['sid']]==rid


def test_synthetic_draft_benchmark_compares_same_outputs_and_records_scope(writing_project,monkeypatch,tmp_path):
    import hashlib,json,os,statistics
    from pathlib import Path
    cooperation_policy.settings({'writing':3});samples=[]
    def transport(system,user,images=None):
        index=db.loads(user)['paper_plan_unit']['index'];time.sleep(.35)
        return response({'paragraphs':[{'text':'相同计划第'+str(index)+'组的完整模拟结果。'}]})
    monkeypatch.setattr(provider,'generate',transport)
    for repeat in range(3):
        for enabled in ((False,True) if repeat%2==0 else (True,False)):
            task,section,context,manifest=planned(writing_project)
            if not enabled:
                body=db.loads(task['payload']);body['ai_runtime'].pop('writing_parallel_version')
                task['payload']=db.dumps(body);db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
            started=time.perf_counter();result=writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
            elapsed=time.perf_counter()-started
            db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],))
            samples.append({'repeat':repeat,'enabled':enabled,'seconds':elapsed,'result_hash':hashlib.sha256(result['text'].encode()).hexdigest()})
    baseline=statistics.median(row['seconds'] for row in samples if not row['enabled']);parallel=statistics.median(row['seconds'] for row in samples if row['enabled'])
    value={'scope':'synthetic_model_delay_in_actual_draft_cache_budget_ledger_and_checkpoints','units':3,'delay_per_call_seconds':.35,'repetitions':3,
        'baseline_median_seconds':baseline,'parallel_median_seconds':parallel,'reduction_percent':100*(baseline-parallel)/baseline,
        'identical_outputs':len({row['result_hash'] for row in samples})==1,'external_model_requests':0,'paid_calls':0,'samples':samples,
        'limitations':['Mocked provider responses; not real model latency or quality','Draft-unit stage only; not complete paper generation']}
    output=Path(os.environ.get('PAPER_WRITING_BENCHMARK_OUTPUT',str(tmp_path/'writing-concurrency-benchmark.json')))
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
    assert value['identical_outputs']


@pytest.mark.parametrize('guard',['transaction','attempt_budget','held_http_slot'])
def test_drafts_do_not_split_transaction_attempt_allowance_or_held_slot(writing_project,monkeypatch,guard):
    from contextlib import ExitStack
    from app.ai_runtime import parallel
    task,section,context,manifest=planned(writing_project,count=2);seen=[]
    def draft(index,request):seen.append(threading.get_ident());return '受保护的顺序单元'+str(index)
    install_drafts(monkeypatch,draft)
    with ExitStack() as stack:
        if guard=='transaction':stack.enter_context(db.transaction())
        elif guard=='attempt_budget':stack.enter_context(provider.attempt_budget(3))
        else:stack.enter_context(parallel.session(task));stack.enter_context(parallel.http_slot(task))
        writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert seen==[threading.get_ident(),threading.get_ident()]
    assert 'scheduler' not in manifest['argument_units']


def test_historical_annotation_keeps_serial_sends_and_original_stage_lock(env,monkeypatch):
    from app.writing_agent import preparation
    fake_model(monkeypatch);original=provider.generate
    task,step,profile,data,manifest,system,cfg=annotation_case(env,count=4)
    protocol=policy.frozen(task);protocol.pop('writing_parallel_version')
    body=db.loads(task['payload']);body['ai_runtime']=protocol;task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    db.execute('UPDATE ai_task_protocols SET protocol=? WHERE task_id=?',(db.dumps(protocol),task['id']))
    active=peak=0
    def transport(*args,**kwargs):
        nonlocal active,peak
        active+=1;peak=max(peak,active)
        try:time.sleep(.02);return original(*args,**kwargs)
        finally:active-=1
    monkeypatch.setattr(provider,'generate',transport)
    result,_=preparation.annotation(task,step,profile,data,manifest,system,cfg,'offline-analysis')
    assert peak==1 and len(result['sentences'])==4
    rows=db.rows('SELECT manifest FROM generation_runs WHERE task_id=?',(task['id'],))
    assert len(rows)==2 and all('writing_parallel_version' not in db.loads(row['manifest']) for row in rows)
