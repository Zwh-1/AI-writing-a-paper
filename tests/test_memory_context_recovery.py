"""Offline recovery/compatibility tests for unified context and SDK maintenance."""
import base64,hashlib,json
import pytest
from fastapi import HTTPException
from test_workbench import client,project
from test_writing_agent import env
from test_writing_tool_runtime import running_task
from test_deepagent_runtime import Adapter
from test_memory_context_protocol import remember
from app import db,security,tasks,memory_store,memory_rebase,context_runtime
from app.deepagent_runtime import runner,policy,journal,model_bridge,checkpoint_storage
from app.deepagent_runtime.contracts import RPC,ResearchStop


def test_chunked_checkpoints_deduplicate_verify_and_exceed_old_raw_limit(client):
    raw=b'A'*(25*1024*1024)+b'last page'
    first,manifest=checkpoint_storage.save(raw)
    assert len(set(manifest['chunks']))<len(manifest['chunks'])
    assert checkpoint_storage.load(first,96*1024*1024)==raw
    with pytest.raises(ResearchStop):checkpoint_storage.load(first,24*1024*1024)
    second,next_manifest=checkpoint_storage.save(raw[:-1]+b'X')
    assert first!=second and set(manifest['chunks'])&set(next_manifest['chunks'])
    security.safe_object(next_manifest['chunks'][-1]).write_bytes(b'corrupt')
    with pytest.raises(ValueError):checkpoint_storage.load(second,96*1024*1024)


def test_chunk_manifest_includes_nested_object_reference_for_gc_and_export(client):
    nested=security.put_blob(b'protected nested source')
    root,value=checkpoint_storage.save(('sqlite-content '+nested).encode(),{nested})
    assert nested in value['references']
    _,unowned=checkpoint_storage.save(('sqlite-content '+nested).encode())
    assert nested not in unowned['references']


def test_sdk_capacity_error_returns_safe_compression_handshake(env,monkeypatch):
    task=running_task(env);adapter=Adapter(env);selected=policy.selected(task)
    run=runner.ensure_run(task,adapter,'chapter_research','capacity-test',selected)
    def overflow(*args,**kwargs):raise context_runtime.ContextCapacityError('synthetic overflow before HTTP')
    monkeypatch.setattr(model_bridge,'call_frame',overflow)
    packet={'rpc_version':RPC,'run_id':run['id'],'resume_segment':run['resume_segment'],
            'type':'model.generate','execution_path':'root','operation_index':0,
            'payload':{'purpose':'research','role':'coordinator','messages':[{'role':'user','content':'fixture'}],'tools':[]}}
    result=runner.dispatch(task,run,adapter,packet,selected)
    assert result['_context_overflow'] is True and result['safe_before_send'] is True
    assert journal.counts(run['id'])['model_responses']==0
    assert db.one('SELECT state FROM deepagent_operations WHERE run_id=?',(run['id'],))['state']=='failed_before_send'
    assert not db.one('SELECT id FROM generation_runs WHERE task_id=?',(task['id'],))


def test_multiple_summary_calls_have_separate_budget_and_receipts(env,monkeypatch):
    task=running_task(env);adapter=Adapter(env);selected=policy.selected(task)
    assert selected['version']=='research.policy.v3' and selected['max_summary_calls']>1
    run=runner.ensure_run(task,adapter,'chapter_research','summary-budget',selected)
    monkeypatch.setattr(model_bridge,'call_frame',lambda *a,**k:{'text':'原文限制与待解问题保留。'})
    for index in range(2):
        packet={'rpc_version':RPC,'run_id':run['id'],'resume_segment':run['resume_segment'],
                'type':'model.generate','execution_path':'root','operation_index':index,
                'payload':{'purpose':'summary','role':'coordinator','messages':[{'role':'user','content':'summary fixture'}],'tools':[]}}
        assert runner.dispatch(task,run,adapter,packet,selected)['text']
    assert db.one("SELECT COUNT(*) n FROM ai_context_receipts WHERE task_id=? AND kind='context_compression'",(task['id'],))['n']==2
    packet['operation_index']=2;runner.dispatch(task,run,adapter,packet,selected)
    packet['operation_index']=3
    assert runner.dispatch(task,run,adapter,packet,selected)['_maintenance_exhausted'] is True
    packet['operation_index']=4;packet['payload']={**packet['payload'],'purpose':'research'}
    assert runner.dispatch(task,run,adapter,packet,selected)['text']


def test_legacy_cache_salvage_is_navigation_only_and_idempotent(env):
    from app.memory_migration import review
    packet={'version':2,'status':'complete','understanding':{'observations':[{
        'question_id':'entry','status':'observed','summary':'历史代码观察，仍须按原文核对。','evidence_ids':[env['eid']]}]}}
    db.execute('INSERT INTO project_understanding_cache VALUES(?,?,?,?,?,?)',
               (env['pid'],env['snapshot']['id'],'legacy-cache',db.dumps(packet),db.now(),db.now()))
    result=review(env['pid'],True)
    assert result['rewritten_cache_versions']==0 and result['records'][0]['state']=='navigation_only'
    assert db.loads(db.one('SELECT packet_json FROM project_understanding_cache WHERE cache_key=?',('legacy-cache',))['packet_json'])['version']==2
    review(env['pid'],True)
    assert db.one("SELECT COUNT(*) n FROM context_artifacts WHERE project_id=? AND source_kind='legacy_understanding'",(env['pid'],))['n']==1
    assert not db.one('SELECT * FROM project_fact_cards WHERE project_id=?',(env['pid'],))


def test_native_writer_reads_and_writes_same_question_cards(env):
    from app.writing_agent import memory as native,evidence
    task=running_task(env)
    model=evidence.for_model(evidence.get(env['pid'],env['eid'],remote=True))
    grounding={'snapshot_id':env['snapshot']['id'],'questions':[{'id':'entry','question':'入口条件？','evidence_ids':[env['eid']]}],
               'readings':[],'coverage':{},'hash':'initial'}
    data={'project':{},'thesis_core':{},'rules':[],'contract':{},'evidence':[model],'project_grounding':grounding}
    native.save(task,data,{}, {'project_observations':[{'question_id':'entry','status':'observed','summary':'源码具有授权条件。','evidence_ids':[env['eid']],'limitations':['未执行运行测试']} ]})
    restored=native.prepare(task,data,{})
    assert restored and restored['shared_mechanism_cache_hit']
    assert data['project_understanding']['semantic_support']=='not_granted'


def test_native_observations_reject_unread_evidence(env):
    from app.writing_agent import memory as native
    task=running_task(env)
    with pytest.raises(HTTPException):native.save(task,{'project_grounding':{'questions':[{'id':'entry'}]},'evidence':[]},{},
        {'project_observations':[{'question_id':'entry','status':'observed','summary':'unread','evidence_ids':['missing']}]})


def test_rebase_retains_unaffected_chapters_and_blocks_unresolved_requests(client):
    from test_writing_continuity import chapter
    pid=project(client);a=chapter(client,pid,'A','A。');b=chapter(client,pid,'B','B。')
    first=remember(pid,scope={'kind':'section','id':a},priority='required')
    task=tasks.enqueue(pid,'support_check',{})
    from app.ai_runtime.policy import frozen
    body={'generation_order':[a,b],'budget_limit':5,'ai_runtime':frozen(task)}
    result={'paper_sections':[{'section_id':a,'document':{}},{'section_id':b,'document':{}}],'complete':True}
    db.execute("UPDATE tasks SET kind='write_paper',status='failed',payload=?,result=? WHERE id=?",(db.dumps(body),db.dumps(result),task['id']))
    remember(pid,id=first['id'],expected_revision=1,text='A 章新的约束。',scope={'kind':'section','id':a},priority='required')
    plan=memory_rebase.rebase(pid,task['id'])
    assert plan['affected_section_ids']==[a] and plan['retained_section_ids']==[b]
    updated=memory_rebase.rebase(pid,task['id'],apply=True,expected_watermark=plan['new_watermark'])
    fresh=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert updated['model_requests']==0 and db.loads(fresh['result'])['paper_sections']==[{'section_id':b,'document':{}}]
    assert db.loads(fresh['payload'])['budget_limit']==5
    db.execute("INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,'outcome_unknown','fixture','openai','{}',?)",(db.uid(),task['id'],pid,db.now()))
    with pytest.raises(HTTPException) as caught:memory_rebase.rebase(pid,task['id'])
    assert caught.value.detail['code']=='MEMORY_REBASE_REMOTE_UNRESOLVED'


def test_recovery_keeps_more_than_six_workflows(env):
    from app import project_fact_memory
    from app.writing_agent import evidence
    task=running_task(env);model=evidence.for_model(evidence.get(env['pid'],env['eid'],remote=True))
    questions=[{'id':'Q'+str(i),'question':'调查问题'+str(i),'evidence_ids':[env['eid']]} for i in range(7)]
    grounding={'snapshot_id':env['snapshot']['id'],'questions':questions,'readings':[],'coverage':{}}
    for question in questions:
        flow={'name':question['id'],'steps':[{'description':'真实源码中的静态条件','evidence_ids':[env['eid']]}]}
        project_fact_memory.save(task,{},grounding,[model],{'observations':[{'question_id':question['id'],'status':'observed','summary':'静态观察','evidence_ids':[env['eid']]}],
            'workflows':[flow],'identity_gaps':[],'run_ids':[]})
    result=project_fact_memory.restore(task,{},grounding,[model])
    assert result['packet']['status']=='complete' and len(result['understanding']['workflows'])==7


def test_invalid_local_checkpoint_does_not_hide_persistent_candidate(client,monkeypatch):
    from app import project_understanding,paper_work_units
    pid=project(client);queries=[];one=db.one
    def lookup(sql,args=()):
        if 'SELECT packet_json FROM project_understanding_cache' in sql:
            queries.append(True);return {'packet_json':'{"version":4,"source":"persistent"}'}
        return one(sql,args)
    monkeypatch.setattr(db,'one',lookup)
    monkeypatch.setattr(paper_work_units,'load_output',lambda task:{'project_understanding_checkpoint':{'version':-1}})
    monkeypatch.setattr(project_understanding,'_restore_packet',lambda *args: {'accepted':True} if args[-1] else None)
    result=project_understanding._restore_checkpoint({'id':'diagnostic','project_id':pid,'kind':'write_paper'},
        {'id':'section'},{},{},{'snapshot_id':'snapshot'},'key',set())
    assert result=={'accepted':True} and queries==[True]


def test_protected_summary_anchors_keep_units_conditions_and_unfinished_state():
    import importlib.util
    from pathlib import Path
    source=Path(__file__).parents[1]/'services/deepagents_worker/context_policy.py'
    spec=importlib.util.spec_from_file_location('offline_summary_policy',source);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    message={'role':'tool','tool_call_id':'call1','content':json.dumps({'latency':12.5,'unit':'ms','conditions':['仅限单校样本'],
        'status':'planned','text':'尚未执行测试，不得声称通过。'},ensure_ascii=False)}
    anchors=module.anchors([message]);rendered=json.dumps(anchors,ensure_ascii=False)
    assert all(value in rendered for value in ('12.5','ms','planned','仅限单校样本','尚未执行测试'))
    assert all(hashlib.sha256(row['text'].encode()).hexdigest()==row['sha256'] for row in anchors)
