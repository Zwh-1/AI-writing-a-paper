"""Positive regressions for DA01–DA18. Models and research sources are synthetic."""
import base64,hashlib,json,sqlite3,time,zlib
from pathlib import Path
import pytest
from fastapi import HTTPException
from test_writing_agent import env
from test_writing_tool_runtime import running_task
from test_deepagent_runtime import Adapter
from app import db,tasks,parsers,resource_refs,research_records,provider,security
from app.deepagent_runtime import adapters,api,checkpoints,delegation,health,journal,model_bridge,policy,reports,runner,timing
from app.deepagent_runtime.contracts import ResearchStop


def prepare(e,adapter=None):
    task=running_task(e);adapter=adapter or Adapter(e)
    run=runner.ensure_run(task,adapter,'paper_research','optimization',policy.selected(task));adapter.run_id=run['id']
    return task,adapter,run


def persist(task,adapter,run,name,args,index=0,path='root'):
    packet={'execution_path':path,'operation_index':index,'resume_segment':run['resume_segment'],'payload':{'name':name,'arguments':args}}
    op,_=journal.admit(task,run,packet,'business_tool',policy.DEFAULTS)
    value=adapter.invoke(name,args,'test:'+str(index));journal.finish(task,run,op,value,refs=value.get('source_refs',[]))
    return value,op


@pytest.mark.parametrize('change',[
    {'schema_version':'invalid'},
    {'questions':[{'id':'Q1','question':'x','coverage':'covered'}]},
    {'findings':[{'id':'F1','statement':'x'},{'id':'F1','statement':'y'}]},
    {'questions':[{'id':'Q1','question':'x','gap_ids':['absent']}]},
    {'gaps':[{'id':'G1','question_ids':['absent'],'reason':'x'}]},
    {'contradictions':[{'finding_ids':['absent'],'reason':'x'}]},
    {'questions':[{'id':'Q1','question':'x','coverage':'covered','evidence_ids':['fixture'],'gap_ids':['G1']}],
     'gaps':[{'id':'G1','question_ids':['Q1'],'blocking':True,'reason':'blocking'}]},
])
def test_invalid_reports_are_rejected(env,change):
    task,adapter,run=prepare(env)
    with pytest.raises(ValueError):runner.result_value(task,run,adapter,{'summary':'synthetic',**change})


def test_required_questions_keep_the_frozen_denominator():
    result=reports.normalize({'summary':'x'},[{'id':'Q1','question':'required'}])
    assert result['required_question_ids']==['Q1']
    assert result['questions'][0]['coverage']=='missing' and result['questions'][0]['gap_ids']


def test_auto_prewrite_skips_when_prepared_sources_cover_the_section(env,monkeypatch):
    task=running_task(env);context={'project_understanding':{'hash':'current'},
        'project_evidence':[{'id':'code'}],'evidence_gaps':[],'investigation':None}
    monkeypatch.setattr(policy,'enabled',lambda *args,**kwargs:True)
    monkeypatch.setattr(policy,'selected',lambda task_arg:{'depth':'auto'})
    monkeypatch.setattr(policy,'decision',lambda *args,**kwargs:{'enabled':True,'reason':'paper_coordination'})
    from app import writing_tool_runtime
    monkeypatch.setattr(writing_tool_runtime,'collect',lambda *args,**kwargs:pytest.fail('covered auto research should be skipped'))
    state={'context':context,'manifest':{}}
    result=adapters.prewrite(task,{'kind':'implementation','title':'实现'},state)
    assert result['manifest']['deep_prewrite_decision']=={
        'status':'skipped','reason':'prepared_materials_available_no_recorded_gaps',
        'evidence_lanes':['project_evidence'],'research_depth':'auto'}


@pytest.mark.parametrize(('section','context','expected'),[
    ({'kind':'implementation'},{'project_understanding':{'hash':'h'},'project_evidence':[{'id':'e'}]},['project_evidence']),
    ({'kind':'implementation'},{'project_understanding':{'hash':'h'},'project_evidence':[{'id':'e'}],
                                'evidence_gaps':[{'reason':'缺少权限实现原文'}]},[]),
    ({'kind':'literature'},{'knowledge_units':[{'unit_id':'u'}]},['knowledge_units']),
    ({'kind':'results'},{'facts':[{'id':'f'}],'research_products':[{'id':'p'}]},['facts','research_products']),
    ({'kind':'conclusion'},{'paper_draft_sections':[{'section_id':'s'}]},['paper_draft_sections']),
    ({'kind':'literature'},{'references':[{'id':'r'}]},[]),
])
def test_auto_prewrite_coverage_requires_readable_section_materials(section,context,expected):
    assert adapters._prepared_material_coverage(section,context)==expected


def test_explicit_deep_prewrite_is_never_skipped(env,monkeypatch):
    task=running_task(env)
    monkeypatch.setattr(policy,'selected',lambda task_arg:{'depth':'deep'})
    monkeypatch.setattr(policy,'decision',lambda *args,**kwargs:{'enabled':True,'reason':'explicit_deep'})
    context={'project_understanding':{'hash':'h'},'project_evidence':[{'id':'e'}]}
    assert adapters._auto_prewrite_skip(task,{'kind':'implementation'},context,{}) is None


def test_section_passages_survive_adapter_reconstruction_and_candidate_identity(env):
    task=running_task(env)
    payload={'question':'x','sections':[{'section_id':env['sid'],'revision_id':'candidate-digest','candidate_hash':'candidate-digest','paragraphs':[{'node_id':'P1','text':'原文'*10000}]}]}
    adapter=adapters.ReadingAdapter(task,payload,{},env['profile'])
    run=runner.ensure_run(task,adapter,'cross_chapter_review','section',policy.selected(task));adapter.run_id=run['id']
    directory,_=persist(task,adapter,run,'read_research_section',{'section_id':env['sid']})
    assert adapter.provided_ids()==(set(),set()) and directory['data']['items']
    value,_=persist(task,adapter,run,'read_research_section',{'section_id':env['sid'],'node_id':'P1','start_cp':19000,'end_cp':20000},1)
    passage=value['data']['passage_id']
    restored=adapters.ReadingAdapter(task,payload,{},env['profile']);restored.run_id=run['id']
    result=runner.result_value(task,run,restored,{'summary':'x','findings':[{'id':'F1','statement':'x','support':'supported','passage_ids':[passage],'section_id':env['sid'],'revision_id':'candidate-digest','node_id':'P1'}]})
    assert result['read_scope'][0]['candidate_hash']=='candidate-digest'
    assert api.get_run(env['pid'],run['id'])['citations'][0]['excerpt']=='原文'*500
    with pytest.raises(ValueError):runner.validate_result(restored,{'summary':'x','findings':[{'id':'F1','statement':'unread','section_id':env['sid'],'revision_id':'candidate-digest','node_id':'P2'}]},[])


@pytest.mark.parametrize('role,expected',[('research',True),('rules',False)])
def test_original_support_depends_on_material_use_and_keeps_notes_out(env,role,expected):
    original,_=parsers.register_file(env['pid'],'synthetic.txt','研究原文'.encode(),role);parsers.parse_file(original['id'])
    db.execute("UPDATE pages SET notes='UNVERIFIED_NOTE' WHERE file_id=?",(original['id'],))
    research_records.file_units(env['pid'],original['id'],True)
    ref=resource_refs.make(env['pid'],'file',original['id'])
    from app.deepagent_runtime.reading import product,can_support
    item=product(env['pid'],ref)
    task=running_task(env);adapter=adapters.ReadingAdapter(task,{'question':'x','originals':[item]},{'resource_refs':[ref]},env['profile'])
    run=runner.ensure_run(task,adapter,'paper_research','file',policy.selected(task));adapter.run_id=run['id']
    value,_=persist(task,adapter,run,'read_research_product',{'source_id':ref['id']})
    assert 'UNVERIFIED_NOTE' not in value['data']['text']
    assert (ref['id'] in adapter.supporting_ids()) is expected
    assert can_support(env['pid'],item['units'][0]['source_ref']) is expected
    report={'summary':'x','findings':[{'id':'F1','statement':'x','support':'supported','evidence_ids':[ref['id']]}]}
    if expected:assert runner.result_value(task,run,adapter,report)['findings']
    else:
        with pytest.raises(ValueError):runner.result_value(task,run,adapter,report)


def test_long_original_reaches_paginated_tool_without_full_text_in_initial_frame(env,monkeypatch):
    text='合成原文范围\n'*7000
    original,_=parsers.register_file(env['pid'],'long.txt',text.encode(),'research');parsers.parse_file(original['id'])
    ref=resource_refs.make(env['pid'],'file',original['id']);task=running_task(env)
    def inspect(task,adapter,**kwargs):
        assert len(json.dumps(adapter.payload,ensure_ascii=False))<len(text)
        frozen=adapter.originals[0]['text'];assert len(frozen)>40000
        value=adapter.invoke('read_research_product',{'source_id':ref['id'],'start_cp':len(frozen)-100,'end_cp':len(frozen)},'tail')
        assert value['data']['text']==frozen[-100:]
        return {'status':'inspected'}
    monkeypatch.setattr(runner,'run',inspect)
    assert adapters.standalone(task,{'question':'read tail','source_refs':[ref]})['status']=='inspected'


def test_deep_assistant_keeps_recent_turns_and_history_tool(env,monkeypatch):
    conversation=research_records.save(env['pid'],'conversation',{'title':'history','agent_id':'academic'})
    task=tasks.enqueue(env['pid'],'studio',{'action':'chat','conversation_id':conversation['id']})
    monkeypatch.setattr('app.reading_context.catalog',lambda task:[])
    def inspect(task,adapter,**kwargs):
        assert [m['text'] for m in adapter.payload['messages']]==['previous restriction','previous answer','continue']
        assert 'read_conversation_history' in {t['function']['name'] for t in adapter.catalog}
        return {'summary':'x','findings':[],'gaps':[],'suggested_edits':[],'run_id':'synthetic'}
    monkeypatch.setattr(runner,'run',inspect)
    adapters.assistant_chat(task,{'messages':[{'role':r,'text':t} for r,t in [('user','previous restriction'),('assistant','previous answer'),('user','continue')]],'history_scope':{'complete':False}},'',[],None,[],{},None)


def test_history_page_is_frozen_and_revalidated_before_next_model(env):
    conversation=research_records.save(env['pid'],'conversation',{'title':'history','agent_id':'academic'})
    message=research_records.save(env['pid'],'message',{'role':'user','text':'earlier condition'},owner=conversation['id'])
    task=tasks.enqueue(env['pid'],'studio',{'action':'chat','conversation_id':conversation['id'],'research_depth':'deep'})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    adapter=adapters.ReadingAdapter(task,{'question':'continue'},{'conversation_id':conversation['id']},env['profile'])
    run=runner.ensure_run(task,adapter,'assistant_research','history',policy.selected(task));adapter.run_id=run['id']
    value,_=persist(task,adapter,run,'read_conversation_history',{})
    assert value['data']['messages'][0]['text']=='earlier condition'
    assert adapter.provided_ids()==(set(),set())
    adapter.validate()
    research_records.save(env['pid'],'message',{'role':'user','text':'changed'},message['id'],conversation['id'],message['revision'])
    with pytest.raises((ValueError,HTTPException)):adapter.validate()


@pytest.mark.parametrize('generation,accepted',[('completed',True),('outcome_unknown',False)])
def test_resume_reconciles_completed_model_but_retains_unknown_barrier(env,generation,accepted):
    task,adapter,run=prepare(env)
    op,_=journal.admit(task,run,{'execution_path':'root','operation_index':0,'resume_segment':0,'payload':{'purpose':'research'}},'model',policy.DEFAULTS)
    journal.mark(task,run,op,'sending')
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,cost,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(db.uid(),task['id'],env['pid'],generation,'synthetic','openai',db.dumps({'deepagent_operation_id':op['id']}),0,db.now()))
    journal.stop(task,run,'failed','synthetic crash');db.execute("UPDATE tasks SET status='failed' WHERE id=?",(task['id'],))
    if accepted:
        assert api.resume(env['pid'],run['id'])['status']=='queued'
        assert db.one('SELECT state FROM deepagent_operations WHERE id=?',(op['id'],))['state']=='prepared'
    else:
        with pytest.raises(HTTPException):api.resume(env['pid'],run['id'])


def test_paid_response_replay_precedes_budget_reservation(env,monkeypatch):
    task,adapter,run=prepare(env);used=[0.0];sent=[]
    monkeypatch.setattr('app.budget_usage.charge',lambda *a,**k:used[0])
    monkeypatch.setattr('app.summary_billing.request_reservation',lambda *a,**k:(0.4,{}))
    db.execute('UPDATE deepagent_runs SET policy_blob=? WHERE id=?',(journal.blob({**policy.DEFAULTS,'budget_limit':1.0}),run['id']))
    def generate(system,user,images=None):
        sent.append(user)
        return {'text':json.dumps({'text':'saved','message':{'role':'assistant','content':'saved'},'tool_calls':[]}),'usage':{'input_tokens':100,'output_tokens':30},'cost':0,'remote_id':'synthetic','request_hash':hashlib.sha256(user.encode()).hexdigest()}
    monkeypatch.setattr(provider,'generate',generate)
    def operation(index):return journal.admit(task,run,{'execution_path':'root','operation_index':index,'resume_segment':0,'payload':{'purpose':'research'}},'model',policy.DEFAULTS)[0]
    op=operation(0);payload={'messages':[{'role':'user','content':'synthetic'}]}
    first=model_bridge.call_frame(task,run,op,payload,{},env['profile'],policy.DEFAULTS)
    used[0]=0.7
    second=model_bridge.call_frame(task,run,op,payload,{},env['profile'],policy.DEFAULTS)
    assert first['run_id']==second['run_id'] and len(sent)==1
    with pytest.raises(ResearchStop,match='费用上限'):model_bridge.call_frame(task,run,operation(1),payload,{},env['profile'],policy.DEFAULTS)
    assert len(sent)==1


def test_waiting_days_does_not_consume_active_allowance(env,monkeypatch):
    policy.save(env['pid'],{'depth':'deep'});task,adapter,run=prepare(env)
    db.execute("UPDATE deepagent_runs SET status='awaiting_input',created_at='2020-01-01T00:00:00Z',active_seconds=20 WHERE id=?",(run['id'],))
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(task['id'],));api.resume(env['pid'],run['id'])
    db.execute("UPDATE tasks SET status='running',attempt=2 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    calls=[];monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',lambda *a:calls.append(True) or {'text':'{"summary":"synthetic"}'})
    result=runner.run(task,adapter,mode='paper_research',episode_key='optimization')
    assert result['status']=='completed' and calls
    assert 20<=db.one('SELECT active_seconds FROM deepagent_runs WHERE id=?',(run['id'],))['active_seconds']<60


def test_interrupted_allowance_uses_old_heartbeat_and_rejects_late_saves(env,monkeypatch):
    task,adapter,run=prepare(env)
    db.execute('UPDATE deepagent_runs SET active_seconds=10,active_started_at=100 WHERE id=?',(run['id'],))
    run=db.one('SELECT * FROM deepagent_runs WHERE id=?',(run['id'],));task['heartbeat']=105
    timing.recover(task,run)
    assert run['active_seconds']==15
    timing.start(task,run);saved=db.one('SELECT active_seconds FROM deepagent_runs WHERE id=?',(run['id'],))['active_seconds']
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
    monkeypatch.setattr(timing,'elapsed',lambda run:115);timing.save(task,run)
    assert db.one('SELECT active_seconds FROM deepagent_runs WHERE id=?',(run['id'],))['active_seconds']==saved


def test_limited_report_preserves_validated_findings_questions_and_read_scope(env):
    task,adapter,run=prepare(env)
    op,_=journal.admit(task,run,{'execution_path':'root','operation_index':0,'resume_segment':0,'payload':{'purpose':'research'}},'model',policy.DEFAULTS)
    text=json.dumps({'summary':'partial','questions':[{'id':'Q1','question':'x','coverage':'covered','evidence_ids':['fixture']}],'findings':[{'id':'F1','statement':'observed','evidence_ids':['fixture'],'support':'supported'}],
        'contradictions':[{'finding_ids':['F1'],'question_ids':['Q1'],'statement':'待进一步比较'}]})
    reports.record_model(task,run,op,{'text':text},adapter)
    reports.record_model(task,run,op,{'text':text},adapter)
    result=runner.result_value(task,run,adapter,reports.partial(run,adapter,'limit'),'limited')
    assert result['findings'][0]['statement']=='observed' and result['questions'] and result['read_scope']
    assert result['questions'][0]['id']=='Q1' and result['questions'][0]['coverage']=='covered'
    assert len(result['contradictions'])==1 and result['contradictions'][0]['finding_ids']==[result['findings'][0]['id']]
    assert not result['verification']['independent_review']


def test_partial_report_retains_earlier_blocking_question_gaps(env):
    task,adapter,run=prepare(env)
    op,_=journal.admit(task,run,{'execution_path':'root','operation_index':0,'resume_segment':0,'payload':{'purpose':'research'}},'model',policy.DEFAULTS)
    missing={'summary':'missing','questions':[{'id':'Q1','question':'x','coverage':'missing'}],'gaps':[{'id':'G1','question_ids':['Q1'],'reason':'condition missing','blocking':True}]}
    reports.record_model(task,run,op,{'text':json.dumps(missing)},adapter)
    reports.record_model(task,run,op,{'text':json.dumps({'summary':'covered','questions':[{'id':'Q1','question':'x','coverage':'covered','evidence_ids':['fixture']}]})},adapter)
    result=runner.result_value(task,run,adapter,reports.partial(run,adapter,'limit'),'limited')
    assert result['questions'][0]['coverage']=='partial'
    assert any(g['blocking'] for g in result['gaps'])


def test_two_delegations_retain_critic_and_one_marks_unreviewed(env):
    task,adapter,run=prepare(env)
    adapter.manifest['target_snapshot_id']='synthetic';adapter.catalog.append({'function':{'name':'read_code'}})
    adapter.payload['evidence_catalog']=[{'origin_type':'source'}]
    assert delegation.plan(adapter,'chapter_research',{**policy.DEFAULTS,'max_delegations':2})==['project','evidence_critic']
    assert not runner.result_value(task,run,adapter,{'summary':'synthetic'})['verification']['independent_review']


def test_report_pagination_preserves_early_conditions_and_tracks_omissions(env):
    task,adapter,run=prepare(env);child=journal.execution(run,'root/task:expert','literature')
    text='EARLY_CRITICAL_CONDITION\n'+'x'*20000+'\nEND'
    db.execute('INSERT INTO deepagent_operations(id,project_id,run_id,execution_id,logical_key,resume_segment,operation_index,kind,purpose,request_hash,state,result_blob,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(db.uid(),env['pid'],run['id'],child['id'],'a'*64,0,0,'model','research','b'*64,'completed',journal.blob({'text':text}),db.now(),db.now()))
    report=reports.catalog(run)['items'][0]
    assert report['omitted'] and report['total_cp']==len(text)
    pages=[reports.page(run,{'report_id':report['report_id'],'start_cp':at,'end_cp':min(at+6000,len(text))})['data']['excerpt'] for at in range(0,len(text),6000)]
    assert ''.join(pages)==text and pages[0].startswith('EARLY_CRITICAL_CONDITION')
    assert reports.review_scope(run)==[report['report_id']]


def test_compressed_checkpoint_bounds_and_immutable_blob_cache(env,tmp_path):
    raw=b'SQLite format 3\0'+b'0'*10000;encoded=b'DAZ1'+zlib.compress(raw)
    assert checkpoints.decode_image(encoded,len(raw))==raw
    with pytest.raises(ResearchStop):checkpoints.decode_image(encoded,len(raw)-1)
    with pytest.raises(ResearchStop):checkpoints.decode_image(encoded+b'trailing',len(raw))
    ref=journal.blob({'value':[1]});journal._read.cache_clear()
    first=journal.read(ref);first['value'].append(2)
    assert journal.read(ref)=={'value':[1]} and journal._read.cache_info().hits==1
    security.safe_object(ref).write_text('{"value":[3]}',encoding='utf-8')
    import os
    os.utime(security.safe_object(ref),ns=(time.time_ns(),time.time_ns()+1_000_000_000))
    assert journal.read(ref)=={'value':[3]}


def test_nested_native_writing_passages_keep_original_excerpt_and_version(env):
    from app.deepagent_runtime.reading import citations
    value={'provenance':{'project_id':env['pid']},'data':{'passages':[{'passage_id':'native-passage','unit_id':'frozen-unit','unit_hash':'frozen-hash','text':'实际返回的原文','char_start':10,'char_end':18}]}}
    result=citations([{'result_blob':journal.blob(value)}])
    assert result[0]['excerpt']=='实际返回的原文' and result[0]['start_cp']==10
    assert result[0]['source_ref']['version']=='frozen-hash'


def test_dependency_edits_invalidate_integrity_without_manifest_touch(tmp_path,monkeypatch):
    root=tmp_path/'runtime';lock=root/'deployment/requirements-deepagents.lock.txt';lock.parent.mkdir(parents=True);lock.write_text('lock')
    directory=root/'.runtime/deepagents-deps';metadata=directory/f'deepagents-{health.SDK_VERSION}.dist-info/METADATA';metadata.parent.mkdir(parents=True);metadata.write_text('metadata')
    component=directory/'component.py';component.write_text('original')
    manifest=root/'.runtime/deepagents-manifest.json';manifest.write_text(json.dumps({'sdk':health.SDK_VERSION,'lock_hash':hashlib.sha256(lock.read_bytes()).hexdigest(),'files':{'component.py':hashlib.sha256(component.read_bytes()).hexdigest()}}))
    monkeypatch.setattr(health,'ROOT',root);health._verify.cache_clear()
    assert health.status()['dependency_integrity_verified']
    component.write_text('modified')
    assert not health.status()['dependency_integrity_verified']


def test_quality_status_comes_from_project_evaluation(env,monkeypatch):
    assert health.status(env['pid'])['quality_status']=='not_evaluated'
    from app import quality_experiments
    original=db.rows
    monkeypatch.setattr(db,'rows',lambda sql,args=():[{'id':'evaluation','policy_blob':journal.blob({'axis':'research_depth'})}] if sql.startswith('SELECT id,policy_blob FROM quality_experiments') else original(sql,args))
    monkeypatch.setattr(quality_experiments,'report',lambda *a,**k:{'quality_verified':True,'human_evaluation_complete':True})
    status=health.status(env['pid'])
    assert status['quality_verified'] and status['quality_experiment_id']=='evaluation'
