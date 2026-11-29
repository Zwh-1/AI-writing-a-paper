"""V2 acceptance uses isolated databases and deterministic transports, never paid calls."""
import hashlib,json,time
from pathlib import Path
from datetime import datetime,timezone
from email.utils import format_datetime
import httpx
import numpy as np
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from test_workbench import client,project,section,file,manual_package
from app import db,tasks,provider,security,optimization
from app import provider_request,provider_stream,retry_policy,task_scheduling
from app.ai_contracts.responses import validate,action


def optimized_task(pid,kind='write',payload=None):
    db.set_setting('optimization_enabled',True)
    return tasks.enqueue(pid,kind,payload or {})


def running(task):
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def test_freeze_opt_in_legacy_inheritance_and_forgery(client):
    from app.ai_runtime.policy import frozen,inherit_protocol,new_protocol
    pid=project(client);old=tasks.enqueue(pid,'write',{})
    assert frozen(old).get('optimization') is None
    db.set_setting('optimization_enabled',True)
    with inherit_protocol(old):assert new_protocol(pid).get('optimization') is None
    new=tasks.enqueue(pid,'write',{});assert frozen(new)['optimization']==optimization.DEFAULT
    bad=optimization.snapshot();bad['reading']['max_rounds']=600
    with pytest.raises(HTTPException):tasks.enqueue(pid,'write',{'ai_runtime':{'optimization':bad}})


@pytest.mark.parametrize('protocol', ['openai','responses'])
@pytest.mark.parametrize('streaming',[False,True])
def test_prepared_options_preserved(client,protocol,streaming):
    cfg={**provider.DEFAULT,'protocol':protocol,'model':'deepseek-v4','thinking_enabled':True,'reasoning_effort':'medium'}
    prepared=provider_request.prepare('system','user',cfg,streaming=streaming)
    assert prepared.body.get('reasoning_effort')=='medium' if protocol=='openai' else prepared.body['reasoning']['effort']=='medium'
    assert prepared.stage_limits['max_output_tokens']==cfg['max_output_tokens']
    if streaming and protocol=='openai':assert prepared.body['stream_options']['include_usage'] is True


@pytest.mark.parametrize('protocol',['openai','responses'])
def test_pool_native_transport_and_stage_limits(client,monkeypatch,protocol):
    from app import deepseek_pool
    from app.writing_agent import provider_adapter
    frozen={**provider.DEFAULT,'protocol':protocol,'agent_transport':True,'thinking_enabled':True,
        'reasoning_effort':'medium','max_output_tokens':512,'context_limit':16000,'timeout_seconds':20}
    ep={'id':'pool','name':'pool','base_url':'https://fixture.invalid','model':'deepseek-v4','protocol':protocol,'max_output_tokens':8192,'context_limit':128000,'timeout_seconds':600}
    seen=[]
    monkeypatch.setattr(deepseek_pool,'endpoint_key',lambda e:'test-key')
    monkeypatch.setattr(provider_adapter,'transport',lambda s,u,c,i=None:seen.append(provider.config()) or {'text':'ok'})
    with provider.request_scope(frozen,'test-key'):
        result,_,_=provider._pool_generate_once('system',db.dumps({'messages':[],'tools':[]}),None,ep)
    assert result['text']=='ok';assert seen[0]['agent_transport']
    assert [seen[0][k] for k in ('max_output_tokens','context_limit','timeout_seconds')]==[512,16000,20]


@pytest.mark.parametrize('value,expected',[('91',91.),('-5',0.),('bad',None),('nan',None)])
def test_retry_after_number(value,expected):assert retry_policy.parse_retry_after(value,now=100)==expected


def test_retry_after_date_jitter_actual_wait_and_cancellation(client):
    assert retry_policy.parse_retry_after(format_datetime(datetime.fromtimestamp(190,timezone.utc)),now=100)==90
    error=provider.ProviderError('429',retryable=True,retry_after=90)
    clock=[100.];waits=[]
    def wait(delay):waits.append(delay);clock[0]+=delay;return False
    decision=retry_policy.wait_before_retry(error,clock=lambda:clock[0],waiter=wait)
    assert clock[0]>=190 and max(waits)<=.5 and decision.not_before==190
    jitter=retry_policy.decide(provider.ProviderError('connect',retryable=True),3,now=10,random_value=.25)
    assert jitter.not_before==13
    with pytest.raises(InterruptedError):retry_policy.wait_before_retry(provider.ProviderError('429',retryable=True,retry_after=2),waiter=lambda _:True)


@pytest.mark.parametrize('error',[provider.ProviderError('unknown',unknown=True),provider.ProviderError('partial',response_result={'text':'a'}),provider.ProviderError('denied')])
def test_retry_forbids_replay(error):assert retry_policy.decide(error).action=='stop'


@pytest.mark.parametrize('terminal',['completed','incomplete','failed','error'])
@pytest.mark.parametrize('with_usage',[False,True])
def test_stream_known_terminal_keeps_usage_and_partial(client,monkeypatch,terminal,with_usage):
    cfg={**provider.DEFAULT,'protocol':'responses','model':'deepseek-v4'}
    info={'id':'remote-1','status':terminal}
    if with_usage:info['usage']={'input_tokens':19,'output_tokens':7}
    wire='data: '+json.dumps({'type':'response.output_text.delta','delta':'甲😀乙'})+'\n\n'
    wire+='data: '+json.dumps({'type':'response.'+terminal if terminal!='error' else 'error','response':info})+'\n\n'
    sent=[]
    def handler(request):sent.append(request);return httpx.Response(200,headers={'content-type':'text/event-stream'},content=wire.encode())
    monkeypatch.setattr(provider,'client',lambda c:httpx.Client(transport=httpx.MockTransport(handler)))
    with provider.request_scope(cfg,'test-key'):
        if terminal=='completed':result=provider_stream.generate('system','question')
        else:
            with pytest.raises(provider.ProviderError) as raised:provider_stream.generate('system','question')
            assert not raised.value.unknown;result=raised.value.response_result
    assert result['text']=='甲😀乙' and result['remote_id']=='remote-1' and len(sent)==1
    assert result['usage']['input_tokens']==19 if with_usage else result['usage'].get('input_tokens') is None
    assert result['stream_outcome']['terminal_status']==terminal


@pytest.mark.parametrize('wire',['data: {bad}\n\n','data: {"type":"response.output_text.delta","delta":"partial"}\n\n'])
def test_stream_without_terminal_is_unknown(client,monkeypatch,wire):
    monkeypatch.setattr(provider,'client',lambda c:httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/event-stream'},content=wire.encode()))))
    with provider.request_scope({**provider.DEFAULT,'protocol':'responses'},'test-key'):
        with pytest.raises(provider.ProviderError) as raised:provider_stream.generate('system','question')
    assert raised.value.unknown and raised.value.response_result is None


@pytest.mark.parametrize('changed',['content','missing','manifest','force'])
def test_asset_disk_verification(client,tmp_path,monkeypatch,changed):
    from app import model_install
    folder=tmp_path/'model';folder.mkdir();path=folder/'model.onnx';path.write_bytes(b'abcdef')
    manifest={'files':{'model.onnx':hashlib.sha256(b'abcdef').hexdigest()}}
    (folder/'verified-model.json').write_text(json.dumps(manifest))
    monkeypatch.setattr(model_install,'directory',lambda model:folder)
    first=model_install.status('fixture');assert first['ready'],first['error']
    if changed in ('content','force'):path.write_bytes(b'abcdxx')
    elif changed=='missing':path.unlink()
    else:(folder/'verified-model.json').write_text('{broken')
    second=model_install.status('fixture',force=changed=='force')
    assert not second['ready'] and second['fingerprint'] is None


def test_dense_chunk_location_unicode_and_numeric_cache(client):
    from app.retrieval import unit_dense_hits,unit_dense_scores
    rows=[]
    for cid,score,start in [('tail',[1,0],701),('head',[0,1],0),('mid',[.8,.2],350)]:
        rows.append({'chunk_id':cid,'unit_id':'u','dimension':2,'vector':np.array(score,np.float32).tobytes(),
            'text_hash':'hash'+cid,'current_hash':'hash'+cid,'parse_id':'p','file_hash':'f','char_start':start,'char_end':start+240})
    hits,cold=unit_dense_hits('pid','model',rows,[1,0]);again,warm=unit_dense_hits('pid','model',list(reversed(rows)),[1,0])
    assert hits==again and warm and hits[0]['matched_chunks'][0]['chunk_id']=='tail'
    assert hits[0]['matched_chunks'][0]['start_cp']==701
    legacy,_=unit_dense_scores('pid','model',rows,[1,0]);assert legacy[0][0]=='u'


def test_v2_ranking_ignores_preview_keyword_stuffing(client,monkeypatch):
    from app import writing_retrieval as retrieval,knowledge_service
    pid=project(client);sid=section(client,pid);f=file(client,pid)
    from app.content_view import file_units
    _,_,units=file_units(pid,f['id']);u=units[0]
    db.set_setting('optimization_enabled',True)
    fake=[{'id':'semantic','name':'semantic','file_id':f['id'],'text':'same meaning without literal word','fusion_rank':1},
          {'id':'stuffed','name':'stuffed','file_id':f['id'],'text':'性能 '*80,'fusion_rank':2}]
    monkeypatch.setattr(knowledge_service,'search',lambda *a,**kw:{'items':fake})
    monkeypatch.setattr(retrieval,'_ref',lambda p,k,i,r,**kw:{'type':k,'id':i,'version':'v'})
    result=retrieval.search(pid,sid,'性能',limit=2,channels=['literature'])
    assert [h['id'] for h in result['items']]==['semantic','stuffed']
    assert result['items'][0]['channel_ranks']=={'literature':1}


def test_receipt_ranges_permissions_and_blob_integrity(client):
    from app import knowledge_units,reading_context,context_receipts
    from app.task_transitions import ownership
    pid=project(client);f=file(client,pid,'😀甲乙丙丁条件：仅适用于本样本。');_,_,units=__import__('app.content_view',fromlist=['file_units']).file_units(pid,f['id'])
    task=running(optimized_task(pid))
    with ownership(task):result=knowledge_units.read(pid,units[0]['id'],True,start=1,end=5,before=0,after=0)
    ref=result['reading_receipt_ref'];row,value=context_receipts.load(pid,ref)
    assert value['provided_passages'][0]['start_cp']==1 and value['document_text_complete'] is None
    assert value['semantic_support']=='unverified'
    other=project(client)
    with pytest.raises(HTTPException):context_receipts.load(other,ref)
    client.patch('/api/v1/files/'+f['id'],json={'egress':'local_only'})
    from app.ai_runtime.trace import receipt
    with pytest.raises(HTTPException):receipt(pid,task['id'],ref)


def test_memory_relevance_required_and_conflict_budget(client):
    from app.project_memory import save_memory,task_context
    pid=project(client)
    unrelated=save_memory(pid,{'kind':'working_hypothesis','subject':'猫','text':'猫的饮食推测'})
    important=save_memory(pid,{'kind':'author_decision','subject':'性能','text':'明确只报告实际测量','priority':'required'})
    task=optimized_task(pid)
    result=task_context(pid,'数据库事务',task=task)
    assert [r['id'] for r in result['items']]==[important['id']]
    assert any(r['id']==unrelated['id'] and r['reason']=='unrelated' for r in result['deferred'])
    save_memory(pid,{'kind':'author_decision','subject':'性能','text':'未解决冲突'+('长'*5000)})
    db.set_setting('memory_policy:'+pid,{'enabled':True,'max_input_bytes':1000,'recent_messages':16,'history_input_bytes':16000})
    newer=optimized_task(pid)
    # An unresolved required conflict is reported as a conflict, not as a
    # budget overflow: raising the budget would not make the choice for anyone.
    with pytest.raises(HTTPException,match='REQUIRED_MEMORY_CONFLICT'):task_context(pid,'数据库事务',task=newer)
    # A single oversized required decision still has to name the budget limit.
    solo=project(client,'预算论文')
    save_memory(solo,{'kind':'author_decision','subject':'篇幅','text':'单独超出预算'+('长'*5000),'priority':'required'})
    db.set_setting('memory_policy:'+solo,{'enabled':True,'max_input_bytes':1000,'recent_messages':16,'history_input_bytes':16000})
    with pytest.raises(HTTPException,match='REQUIRED_MEMORY_BUDGET_EXCEEDED'):task_context(solo,'数据库事务',task=optimized_task(solo))


def test_history_over_500_stable_paging_and_revision_guard(client):
    from app import research_records as store,conversation_history
    pid=project(client);cid=store.save(pid,'conversation',{'title':'fixture'})['id']
    with db.transaction():
        for i in range(530):
            stamp=f'2026-11-08T00:{i//60:02d}:{i%60:02d}+00:00'
            db.execute('INSERT INTO studio_records(id,project_id,kind,owner_id,data,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                (f'm{i:04d}',pid,'message',cid,db.dumps({'role':'user','text':f'原话{i}'}),stamp,stamp))
    task=optimized_task(pid,'studio',{'action':'chat','conversation_id':cid})
    collected=[];cursor=None
    while True:
        result=conversation_history.page(task,cid,cursor);collected.extend(result['messages']);cursor=result['next_cursor']
        if cursor is None:break
    assert len(collected)==530 and len({m['id'] for m in collected})==530
    changed=collected[0];db.execute('UPDATE studio_records SET revision=revision+1 WHERE id=?',(changed['id'],))
    with pytest.raises(HTTPException):conversation_history.page(task,cid)


def base64_cursor(task,cid,message):
    import base64
    from app.conversation_history import catalog
    from app.ai_contracts import digest
    values=catalog(task,cid);ref=next(r for r in values['messages'] if r['id']==message['id'])
    return base64.urlsafe_b64encode(db.dumps({'project_id':task['project_id'],'conversation_id':cid,'catalog_hash':digest(values),'before':[ref['created_at'],ref['id']]}).encode()).decode()


@pytest.mark.parametrize('value',[{'text':'x','citations':[],'extra':True},{'text':12,'citations':[]},{'text':'x','citations':[12]}])
def test_response_contract_strict(value):
    with pytest.raises(ValidationError):validate('assistant.reply.v1',value)


def test_actions_shared_count_error_feedback_and_no_permission_swallow():
    from app import assistant_actions as engine
    checkpoint={};call={'id':'one','name':'read','arguments':{'start':True}}
    assert engine.admit(checkpoint,call,2);assert not engine.admit(checkpoint,call,2)
    with pytest.raises(HTTPException):engine.admit(checkpoint,{**call,'arguments':{'start':1}},2)
    result=engine.recoverable(checkpoint,call,HTTPException(422,{'code':'INVALID_TOOL_ARGUMENTS'}));assert result['outcome']=='recoverable_error'
    assert engine.recoverable(checkpoint,{**call,'id':'two'},HTTPException(422,{'code':'INVALID_TOOL_ARGUMENTS'}))['outcome']=='recoverable_error'
    with pytest.raises(HTTPException):engine.recoverable({},call,HTTPException(403,{'code':'SOURCE_ACCESS_REVOKED'}))
    for i in range(6):engine.response(checkpoint,str(i));engine.response(checkpoint,str(i))
    with pytest.raises(HTTPException):engine.response(checkpoint,'seventh')


def test_tool_selection_required_and_full_schema_hash(client):
    from app.tool_selection import select
    catalog=[{'name':'search','description':'检索','parameters':{'type':'object'}},{'name':'read','description':'原文读取','parameters':{'type':'object'}},
        {'name':'irrelevant','description':'weather forecast','parameters':{'type':'object'}}]
    chosen,receipt=select(None,'chat',catalog,'原文',{'search','read'},1000)
    assert {x['name'] for x in chosen}=={'search','read'} and receipt['deferred']
    with pytest.raises(HTTPException):select(None,'chat',catalog,'原文',{'search','read'},10)
    altered=[*catalog[:-1],{**catalog[-1],'parameters':{'type':'array'}}]
    assert select(None,'chat',altered,'原文',{'search','read'},1000)[1]['catalog_hash']!=receipt['catalog_hash']


def test_wire_measurement_covers_tools_schema_images_and_actual_limit(client):
    from app.token_measurement import check,measure
    cfg={**provider.DEFAULT,'agent_transport':True,'context_limit':16000,'max_output_tokens':512}
    prepared=provider_request.prepare('system',db.dumps({'messages':[{'role':'user','content':'hi'}],'tools':[{'type':'function','function':{'name':'large','parameters':{'description':'x'*17000}}}]}),cfg)
    with pytest.raises(ValueError):check(prepared,cfg)
    image=provider_request.prepare('s','u',provider.DEFAULT,[{'mime':'image/png','data':'AAAA'}])
    assert measure(image,provider.DEFAULT).image_reserve>0


def test_scheduler_fairness_frozen_deadline_and_fenced_yield(client,monkeypatch):
    pid=project(client);db.set_setting('optimization_enabled',True);db.set_setting('task_execution_policy',{'total_timeout_seconds':300})
    background=tasks.enqueue(pid,'quality_case',{})
    interactive=[tasks.enqueue(pid,'write',{}) for _ in range(4)]
    monkeypatch.setattr(task_scheduling,'_BURST',0);chosen=[]
    with db.transaction() as connection:
        for _ in range(4):
            row=task_scheduling.choose(connection);chosen.append(row['id']);connection.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(row['id'],))
    assert chosen[:3]==[t['id'] for t in interactive[:3]] and chosen[3]==background['id']
    task=running(interactive[-1]);deadline=db.one('SELECT task_deadline_at FROM ai_task_execution WHERE task_id=?',(task['id'],))['task_deadline_at']
    assert task_scheduling.fenced_yield(task,time.time()+50)
    assert db.one('SELECT task_deadline_at FROM ai_task_execution WHERE task_id=?',(task['id'],))['task_deadline_at']==deadline
    assert not task_scheduling.fenced_yield({**task,'attempt':0})
    with pytest.raises(TimeoutError):task_scheduling.check_deadline(task,not_before=deadline+1)


def test_registered_quality_experiment_is_unpaid_and_execute_is_idempotent(client):
    from app import quality_experiments
    pid=project(client);sid=section(client,pid);manual_package(client,pid)
    spec={'cases':[{'case_id':'c1','task_kind':'retrieval','section_id':sid,'question':'无法回答的问题','source_refs':[],
        'answerability':'unlabelled'}],'axis':'retrieval','budget_limit':0.,'thresholds':{'minimum_cases':1,
        'citation_support_delta_floor':0.,'critical_omission_limit':0,'unsupported_claim_limit':0,'cost_ceiling':0.,'time_ceiling_seconds':60.}}
    registered=quality_experiments.register(pid,spec)
    assert len(registered['items'])==2 and not db.rows('SELECT * FROM generation_runs')
    assert not any(item['task_id'] for item in registered['items'])
    first=quality_experiments.execute(pid,registered['id']);again=quality_experiments.execute(pid,registered['id'])
    assert [x['task_id'] for x in first['items']]==[x['task_id'] for x in again['items']]
    assert not first['quality_verified'];assert not db.rows('PRAGMA foreign_key_check')


def test_receipt_trace_pagination_and_cross_project(client):
    from app.context_receipts import save
    from app.ai_runtime.trace import view,receipt
    pid=project(client);task=running(optimized_task(pid))
    ids=[save(task,'stage','test',{'n':i},scope_key=str(i)) for i in range(4)]
    page=view(pid,task['id'],limit=2);assert page['next_cursor'] and page['total']==4
    assert len(view(pid,task['id'],page['next_cursor'],limit=2)['items'])==2
    assert receipt(pid,task['id'],ids[0])['value']=={'n':0}
    with pytest.raises(HTTPException):view(project(client),task['id'])
    db.execute("UPDATE tasks SET status='queued' WHERE id=?",(task['id'],))
    with pytest.raises(InterruptedError):save(task,'stage','test',{'n':5},scope_key='yielded')
