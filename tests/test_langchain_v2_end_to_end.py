"""V2 whole writing and recovery against synthetic HTTP, never a paid service."""
import json
import sqlite3
import httpx
import pytest
from test_writing_flow_integration import writing_project,write,response
from test_workbench import client
from test_workbench import project,file
from test_writing_tool_runtime import env,pure_literature,running_task,envelope
from app import db,provider,tasks,security,request_execution,task_scheduling
from app.task_transitions import ownership

REAL_GENERATE=provider.generate


@pytest.mark.parametrize('tail',['malformed','disconnect','conflict'])
def test_known_chat_terminal_survives_bad_tail(client,monkeypatch,tail):
    from app import provider_stream
    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"delta":{"content":"kept"},"finish_reason":null}]}\n\n'
            yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            if tail=='disconnect':raise httpx.ConnectError('synthetic disconnect after terminal')
            if tail=='malformed':yield b'data: broken\n\n'
            else:
                yield b'data: {"choices":[{"delta":{"content":"ignored"},"finish_reason":"length"}]}\n\n'
                yield b'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":4}}\n\n'
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,headers={'content-type':'text/event-stream'},stream=Stream()))))
    with provider.request_scope({**provider.DEFAULT,'protocol':'openai'},'fixture-key'):result=provider_stream.generate('s','u')
    assert result['text']=='kept' and result['stream_outcome']['terminal_status']=='stop'
    assert result['stream_outcome']['warnings']
    if tail=='conflict':assert result['usage']['input_tokens']==10


def test_responses_terminal_only_contains_text(client,monkeypatch):
    from app import provider_stream
    data={'type':'response.completed','response':{'id':'fixture','output':[{'content':[{'type':'output_text','text':'final only'}]}]}}
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,headers={'content-type':'text/event-stream'},content=('data: '+json.dumps(data)+'\n\n').encode()))))
    with provider.request_scope({**provider.DEFAULT,'protocol':'responses'},'fixture-key'):result=provider_stream.generate('s','u')
    assert result['text']=='final only' and result['stream_outcome']['result_known']


def test_optimization_migration_from_mcp_rolls_back_and_retries(client,monkeypatch,tmp_path):
    from app.writing_agent import migrations
    database=tmp_path/'upgrade.sqlite3'
    with sqlite3.connect(database) as connection:
        connection.executescript(db.SCHEMA)
        with monkeypatch.context() as patch:
            patch.setattr(migrations,'FILES',tuple(x for x in migrations.FILES if x[0]<=20));patch.setattr(migrations,'CURRENT',20)
            migrations.upgrade(connection)
        assert connection.execute('PRAGMA user_version').fetchone()[0]==20
        original=migrations.statements
        def broken(content):
            yield from original(content)
            if 'ai_context_receipts' in content:yield 'INSERT INTO missing_table VALUES(1)'
        with monkeypatch.context() as patch:
            patch.setattr(migrations,'statements',broken)
            with pytest.raises(sqlite3.OperationalError):migrations.upgrade(connection)
        assert connection.execute('PRAGMA user_version').fetchone()[0]==20
        assert not connection.execute("SELECT name FROM sqlite_master WHERE name='ai_context_receipts'").fetchone()
        migrations.upgrade(connection);migrations.upgrade(connection)
        assert connection.execute('PRAGMA user_version').fetchone()[0]==migrations.CURRENT
        assert not connection.execute('PRAGMA foreign_key_check').fetchone()


def test_compiler_yields_after_committed_range_and_resumes_without_reextract(client,monkeypatch):
    from app import knowledge_compiler as compiler,knowledge_units
    from test_langchain_optimization import optimized_task,running
    pid=project(client);original=file(client,pid,'合成原文：结果仅在单用户条件下适用。')
    knowledge_units.build(pid,original['id']);task=running(optimized_task(pid,'graph_wiki_build'))
    extracted=compiler.extracted;calls=[]
    def extract(*args,**kwargs):calls.append(1);return extracted(*args,**kwargs)
    monkeypatch.setattr(compiler,'extracted',extract)
    def boundary(*args,**kwargs):raise task_scheduling.WorkUnitYield()
    monkeypatch.setattr(task_scheduling,'boundary',boundary)
    with ownership(task):
        with pytest.raises(task_scheduling.WorkUnitYield):compiler.compile_file(task,original['id'])
    completed=len(db.rows("SELECT * FROM knowledge_build_items WHERE status='completed'"));prior_calls=len(calls)
    assert completed and prior_calls
    monkeypatch.setattr(task_scheduling,'boundary',lambda *args,**kwargs:None)
    with ownership(task):result=compiler.compile_file(task,original['id'])
    assert result['assertion_ids'] and len(calls)==prior_calls


@pytest.mark.parametrize('before,after,expected',[('甲😀乙','甲丙乙',1),('abc','yabd',2),('','😀',1),('same','same',0),('kitten','sitting',3)])
def test_author_edit_codepoint_distance(before,after,expected):
    from app.quality_experiments import edit_distance
    assert edit_distance(before,after)==expected


def synthetic_writer(e,monkeypatch):
    from app import knowledge_units
    knowledge_units.build(e['pid'],e['file']['id'])
    sent=[]
    def answer(system,payload):
        if payload.get('operation')=='review_candidate_discourse' or 'claim_reviews' in system:
            return e['transport'](system,db.dumps(payload))
        unit=payload['knowledge_units'][0];uid=unit['unit_id']
        text='文献指出模块职责清晰有助于维护。'
        return response({'paragraphs':[{'text':text,'knowledge_unit_ids':[uid],
            'reference_ids':[e['ref']['id']],
            'claim_spans':[{'local_id':'c1','text':text,'knowledge_unit_ids':[uid],'role':'fact'}],
            'citation_intents':[{'claim_id':'c1','reference_id':e['ref']['id'],'knowledge_unit_ids':[uid]}]}]})
    def http(request):
        body=json.loads(request.content);system=body['messages'][0]['content'];payload=json.loads(body['messages'][-1]['content'])
        sent.append(payload);result=answer(system,payload)
        return httpx.Response(200,json={'id':'fixture-'+str(len(sent)),'model':'fixture-writing',
            'choices':[{'message':{'role':'assistant','content':result['text']},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':120,'completion_tokens':30,'total_tokens':150}})
    def client(cfg):
        return httpx.Client(transport=httpx.MockTransport(http),event_hooks={
            'request':[lambda request:request_execution.before_http(request,cfg,provider.get_key())],
            'response':[request_execution.response_received]})
    monkeypatch.setattr(provider,'generate',REAL_GENERATE);monkeypatch.setattr(provider,'client',client)
    return sent


def test_v2_whole_writing_http_reading_citation_and_delivery(writing_project,monkeypatch):
    e=writing_project;db.set_setting('optimization_enabled',True)
    sent=synthetic_writer(e,monkeypatch)
    task,result=write(e)
    assert result['evidence_bundle']['primary_evidence'] and sent[0]['reading_plan']['ranges']
    assert result['writing_quality']['semantic']['claims'][0]['support']=='supported'
    assert result['document']['content'][0]['content'][1]['type']=='citation'
    receipts=db.rows("SELECT * FROM ai_context_receipts WHERE task_id=? AND kind='input_delivery'",(task['id'],))
    assert receipts
    deliveries=[db.loads(security.safe_object(r['result_blob']).read_text(encoding='utf-8')) for r in receipts]
    assert any(d['reading_deliveries'] for d in deliveries),deliveries
    assert db.rows('SELECT * FROM provider_attempt_details WHERE task_id=?',(task['id'],))
    # A candidate is never silently inserted into the author's document.
    assert not db.rows('SELECT * FROM revisions')
    accepted=e['client'].post(f'/api/v1/sections/{e["sid"]}/accept',json={'task_id':task['id'],'base_revision_id':None})
    assert accepted.status_code==200,accepted.text


def test_paired_writing_freezes_configuration_and_excludes_unregistered_facts(writing_project,monkeypatch):
    from app import quality_experiments as q,resource_refs,content_view
    e=writing_project;pid=e['pid'];unit=content_view.file_units(pid,e['file']['id'])[2][0]
    source=resource_refs.make(pid,'unit',unit['id'])
    # This unrelated fact used to enter both requests without being registered.
    fact=e['client'].post(f'/api/v1/projects/{pid}/facts',json={'statement':'UNREGISTERED_FACT_SENTINEL','status':'confirmed'})
    assert fact.status_code==200,fact.text
    sent=synthetic_writer(e,monkeypatch)
    registered=q.register(pid,{'axis':'retrieval','budget_limit':1.,'cases':[{'case_id':'writing','task_kind':'writing',
        'section_id':e['sid'],'question':'模块职责与维护','source_refs':[source],'answerability':'answerable',
        'annotator':'synthetic_fixture','gold':[{'source_ref':source,'start_cp':0,'end_cp':len(unit['text'])}]}],
        'thresholds':{'minimum_cases':1,'citation_support_delta_floor':0.,'critical_omission_limit':0,
            'unsupported_claim_limit':0,'cost_ceiling':1.,'time_ceiling_seconds':60.}})
    queued=q.execute(pid,registered['id'])
    for item in queued['items']:assert tasks.run_one(item['task_id'])
    report=q.report(pid,registered['id'],False)
    assert all(item['status']=='succeeded' for item in report['items']),[(i['status'],db.one('SELECT error FROM tasks WHERE id=?',(i['task_id'],))) for i in report['items']]
    assert all('UNREGISTERED_FACT_SENTINEL' not in db.dumps(p) for p in sent)
    assert report['pairs'][0]['comparable'] and not report['quality_verified']
    assert all(item['evidence_metrics']['writing_input_evidence_recall']==1 for item in report['items'])
    item=report['items'][0]
    q.assess(pid,registered['id'],{'item_id':item['id'],'candidate_hash':item['candidate_hash'],'reviewer':'synthetic_fixture',
        'annotation':{'checked_citations':1,'supported_citations':1,'critical_omissions':0,'unsupported_claims':0,
            'author_final_text':'相关'+item['result']['text'],'author_edit_seconds':12.,
            'reasons':[{'source_ref':source,'start_cp':0,'end_cp':len(unit['text']),'reason':'合成标注，仅验证程序计算。'}]}})
    annotated=next(i for i in q.report(pid,registered['id'],False)['items'] if i['id']==item['id'])['annotation']
    assert annotated['author_edit_characters']==2 and annotated['author_edit_time_basis']=='human_recorded_seconds'
    db.set_setting('provider',{**provider.config(),'temperature':.21})
    changed=q.report(pid,registered['id'],False)
    assert not changed['pairs'][0]['comparable']


def test_native_malformed_arguments_recover_after_checkpoint_yield(env,monkeypatch):
    from app import writing_tool_runtime as runtime
    from app.writing_agent import profiles
    from app import documents
    pure_literature(env);db.set_setting('optimization_enabled',True)
    section=db.one('SELECT * FROM sections WHERE id=?',(env['sid'],))
    revision=documents.save(section,documents.text_document('恢复时仍保留的实际段落。'),None)
    profile=profiles.create(env['pid'],{'role':'draft','configuration':{'route':'primary','tool_mode':'native'}})
    task=running_task(env);seen=[]
    def generate(system,user,images=None):
        frame=json.loads(user);seen.append(frame)
        if len(seen)==1:args='{broken';callid='bad'
        elif len(seen)==2:
            assert any(m.get('role')=='tool' and 'recoverable_error' in m['content'] for m in frame['messages'])
            args=db.dumps({'section_id':env['sid'],'revision_id':revision['id']});callid='fixed'
        else:return {'text':db.dumps({'agent_transport':True,**envelope('unused'),'text':'完成','finish':'stop'}),'usage':{},'cost':0,'remote_id':'native-final','request_hash':'native-final'}
        call={'id':callid,'name':'read_section','arguments':args}
        message={'role':'assistant','content':None,'tool_calls':[{'id':callid,'type':'function','function':{'name':'read_section','arguments':args}}]}
        return {'text':db.dumps({'agent_transport':True,'text':'','tool_calls':[call],'message':message,'items':[],'finish':'tool_calls'}),'usage':{},'cost':0,'remote_id':'native-'+callid,'request_hash':'native-'+callid}
    monkeypatch.setattr(provider,'generate',generate)
    original=task_scheduling.boundary;yielded=[]
    def boundary(*args,**kwargs):
        if not yielded:yielded.append(True);raise task_scheduling.WorkUnitYield()
        return original(*args,**kwargs)
    monkeypatch.setattr(task_scheduling,'boundary',boundary)
    with ownership(task):
        with pytest.raises(task_scheduling.WorkUnitYield):runtime.collect(task,section,'读取章节原文',profile_id=profile['id'])
        result=runtime.collect(task,section,'读取章节原文',profile_id=profile['id'])
    assert result['status']=='completed' and len(seen)==3
    assert len(db.rows("SELECT * FROM tool_observations WHERE status='recoverable_error'"))==1
    assert len(db.rows("SELECT * FROM tool_observations WHERE tool_name='read_section'"))==2
