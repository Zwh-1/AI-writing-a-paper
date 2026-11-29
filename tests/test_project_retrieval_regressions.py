"""User-visible retrieval failures across manual search and automatic reading."""
from copy import deepcopy
import json

import pytest
from fastapi import HTTPException

from app import db, project_retrieval, project_fact_memory, project_understanding, project_map
from app.writing_agent import repository, evidence
from test_writing_agent import env  # noqa: F401
from test_project_retrieval_v2 import capture


@pytest.mark.parametrize('directory',['external','logs'])
def test_business_directory_names_do_not_disappear_from_captured_sources(env,directory):
    path=f'src/{directory}/records.ts'
    snapshot=capture(env,{path:'export const visibleBusinessRecord = true;\n'})
    assert path in {row['relative_path'] for row in project_map.iter_files(env['pid'],snapshot['id'])}
    assert repository.search(env['pid'],snapshot['id'],'visibleBusinessRecord')[0]['path']==path


def test_search_preview_quotes_the_matching_range_instead_of_the_file_heading(env):
    snapshot=capture(env,{'src/deep.ts':'// unrelated introduction\n'*150+'export const matchingBusinessFact = true;\n'})
    results=project_retrieval.candidates(env['pid'],snapshot['id'],'matchingBusinessFact')
    assert results and 'matchingBusinessFact' in results[0]['preview_text']


def test_saved_source_reference_survives_rebuilding_only_derived_search_rows(env):
    from app import resource_refs, writing_retrieval
    original=project_retrieval.candidates(env['pid'],env['snapshot']['id'],'allowed',1)[0]
    db.execute('DELETE FROM project_search_files WHERE snapshot_id=?',(env['snapshot']['id'],))
    db.execute("UPDATE project_retrieval_indexes SET status='failed' WHERE snapshot_id=?",(env['snapshot']['id'],))
    project_retrieval.ensure(env['pid'],env['snapshot']['id'])
    assert resource_refs.validate(env['pid'],[original['source_ref']],remote=True)
    result=writing_retrieval.read(env['pid'],env['sid'],[original],'allowed')
    assert 'issuer && enabled' in result['context_patch']['project_evidence'][0]['payload']['text']


def test_concurrent_registration_creates_one_evidence_and_one_reading_receipt(env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    snapshot=capture(env,{'src/concurrent.ts':'export const concurrentlyRegistered = true;\n'})
    raw=repository.read(env['pid'],snapshot['id'],'src/concurrent.ts',1,1,True)
    barrier=Barrier(6)
    def register(_):
        barrier.wait(timeout=10)
        return project_retrieval.observe(env['pid'],snapshot['id'],'src/concurrent.ts',raw)
    with ThreadPoolExecutor(max_workers=6) as pool:rows=list(pool.map(register,range(6)))
    assert len({item['id'] for item,receipt in rows})==1
    assert len({receipt['reading_receipt_id'] for item,receipt in rows})==1
    assert db.one("SELECT COUNT(*) AS n FROM evidence_items WHERE origin_id=? AND json_extract(locator_json,'$.path')='src/concurrent.ts'",(snapshot['id'],))['n']==1


def test_exact_symbol_search_returns_its_definition_even_when_header_mentions_it_repeatedly(env):
    snapshot=capture(env,{'src/service.ts':'// locate meaningfulAction meaningfulAction meaningfulAction\n'*100+
        '\n'.join('export const placeholder'+str(i)+' = 0;' for i in range(100))+
        '\nexport function meaningfulAction(){ return "actual condition"; }\n'})
    result=repository.search(env['pid'],snapshot['id'],'meaningfulAction')[0]
    assert 'actual condition' in result['text']
    assert result['line_start']>100


def test_qualified_symbol_query_reads_the_function_instead_of_only_the_container(env):
    snapshot=capture(env,{'contracts/InvoiceService.sol':'contract InvoiceService {\n'+'// container notes\n'*150+
        'function approveInvoice() external pure returns (bool) { return true; }\n}\n'})
    result=repository.search(env['pid'],snapshot['id'],'InvoiceService.approveInvoice')[0]
    assert 'function approveInvoice' in result['text']
    assert result['line_start']>100


def test_database_transaction_query_prefers_database_logic_to_notification_copy(env):
    snapshot=capture(env,{'backend/db/database/transaction.ts':
        'export async function transaction(connection){ await connection.beginTransaction(); try { await connection.commit(); } catch(error){ await connection.rollback(); } }\n',
        'backend/notifications/messages.ts':'export const labels = ["申请提交与回滚后通知用户"];\n'*80})
    results=repository.search(env['pid'],snapshot['id'],'数据库事务怎样提交与回滚')
    assert results[0]['path']=='backend/db/database/transaction.ts'


@pytest.mark.parametrize('query',['   ',None,'a'*10001],ids=['blank','nontext','oversized'])
def test_invalid_query_does_not_start_a_persistent_index_build(env,monkeypatch,query):
    monkeypatch.setattr(project_retrieval,'ensure',lambda *a:pytest.fail('invalid query must be rejected before indexing'))
    with pytest.raises(HTTPException) as error:
        project_retrieval.matching_files(env['pid'],env['snapshot']['id'],query)
    assert error.value.status_code==422


def test_automatic_followup_can_read_a_bounded_part_of_a_very_long_unicode_line(env):
    text='// '+'中文😀'*10000+'\n'
    snapshot=capture(env,{'src/large.ts':text})
    request={'question_id':'business','path':'src/large.ts','line_start':1,'line_end':1,'char_start':6002,'char_end':7002}
    rows=project_understanding._read_request_ranges(env['pid'],snapshot['id'],[request])
    actual=''.join(repository.read(env['pid'],snapshot['id'],r['path'],r['line_start'],r['line_end'],True,
        char_start=r['char_start'],char_end=r['char_end'])['text'] for r in rows)
    assert actual==text[6002:7002]
    assert sum(len(repository.read(env['pid'],snapshot['id'],r['path'],r['line_start'],r['line_end'],True,
        char_start=r['char_start'],char_end=r['char_end'])['text'].encode()) for r in rows)<6000


def _card(env,status='observed'):
    item=evidence.get(env['pid'],env['eid'],remote=True)
    model={**evidence.for_model(item),'origin_type':'code','origin_id':env['snapshot']['id']}
    question={'id':'permissions','question':'实际授权条件是什么？','evidence_ids':[item['id']]}
    grounding={'snapshot_id':env['snapshot']['id'],'questions':[question],'readings':[], 'coverage':{'read_bytes':0}}
    task={'id':'card-task','project_id':env['pid'],'payload':'{}'}
    context={'project':{'title':'same'},'project_evidence':[model]}
    observation={'question_id':'permissions','status':status,'summary':'只观察到部分条件。','evidence_ids':[item['id']],'limitations':['后续分支待读'] if status=='partial' else []}
    project_fact_memory.save(task,context,grounding,[model],{'observations':[observation],'workflows':[],'run_ids':[]})
    return task,context,grounding,[model]


def test_partial_fact_card_does_not_complete_the_next_investigation(env):
    task,context,grounding,originals=_card(env,'partial')
    restored=project_fact_memory.restore(task,context,grounding,originals)
    assert restored is None or restored['packet']['status']!='complete'


def test_new_question_evidence_is_not_hidden_by_an_older_completed_fact_card(env):
    task,context,grounding,originals=_card(env)
    second=evidence.create(env['pid'],{'kind':'code_observation','origin_type':'code','origin_id':env['snapshot']['id'],
        'locator':{'path':'gate.ts','line_start':1,'line_end':1},'conditions':['新增的核对要求']})
    assert second['id']!=env['eid']
    model={**evidence.for_model(second),'origin_type':'code','origin_id':env['snapshot']['id']}
    grounding['questions'][0]['evidence_ids'].append(second['id']);originals.append(model);context['project_evidence'].append(model)
    restored=project_fact_memory.restore(task,context,grounding,originals)
    assert restored is None or 'permissions' in restored.get('missing_question_ids',[])


@pytest.mark.parametrize('body',[[],{'register':'yes'}, {'line_start':False}])
def test_invalid_read_request_is_a_client_error_without_evidence_writes(env,body):
    before=db.one('SELECT COUNT(*) AS n FROM evidence_items')['n']
    data={**body,'path':'gate.ts'} if isinstance(body,dict) else body
    response=env['client'].post(f"/api/v1/projects/{env['pid']}/snapshots/{env['snapshot']['id']}/read-range",json=data)
    assert response.status_code==422
    assert db.one('SELECT COUNT(*) AS n FROM evidence_items')['n']==before


def test_retrieval_budget_is_part_of_understanding_request_and_checkpoint_identity(env):
    task,context,grounding,originals=_card(env)
    section={'id':env['sid'],'kind':'system_design'}
    first=project_understanding._base_request(task,section,context,grounding,originals)
    key=project_understanding._checkpoint_key(task,section,context,{},grounding,first)
    db.set_setting('project_retrieval:'+env['pid'],{'max_read_rounds':0,'max_followup_bytes':6000})
    second=project_understanding._base_request(task,section,context,grounding,originals)
    assert second['retrieval_budget']['max_read_rounds']==0
    assert project_understanding._checkpoint_key(task,section,context,{},grounding,second)!=key


def test_diagnostic_trace_ids_do_not_invalidate_identical_understanding_inputs(env):
    task,context,grounding,originals=_card(env)
    section={'id':env['sid'],'kind':'system_design'}
    grounding.update(hash='same-source-identity',retrieval_trace_id='first-navigation')
    request=project_understanding._base_request(task,section,context,grounding,originals)
    key=project_understanding._checkpoint_key(task,section,context,{},grounding,request)
    grounding['retrieval_trace_id']='second-navigation'
    assert project_understanding._checkpoint_key(task,section,context,{},grounding,request)==key


def _prepare_context(env,monkeypatch,context,grounding,requests=()):
    from app import writing_flow
    context.update(operation='generate',section={'id':env['sid'],'kind':'system_design'},project_grounding=grounding)
    grounding['readings']=[{'evidence_id':env['eid'],'path':'gate.ts','line_start':1,'line_end':1}]
    calls=[]
    def call(task,system,request,manifest,**kwargs):
        calls.append(deepcopy(request))
        return {'text':json.dumps({'observations':[{'question_id':q['id'],'status':'observed','summary':'保留实际读取的授权条件。',
            'evidence_ids':q['evidence_ids'],'limitations':[]} for q in request['question_map']],
            'workflows':[],'identity_gaps':[],'read_requests':list(requests)},ensure_ascii=False),'run_id':None}
    monkeypatch.setattr(writing_flow,'_cached_call',call)
    monkeypatch.setattr(writing_flow,'_stage_fits',lambda *args:True)
    return calls


def test_explicit_reinvestigation_does_not_return_an_existing_context_hash(env,monkeypatch):
    from app import tasks
    _,context,grounding,_=_card(env)
    calls=_prepare_context(env,monkeypatch,context,grounding)
    context['project_understanding']={'hash':'old-context'}
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'force_project_understanding':True})
    project_understanding.prepare(task,context['section'],context,{'project_understanding_hash':'old-context'},'writer')
    assert len(calls)==1
    assert context['project_understanding']['hash']!='old-context'


def test_followup_budget_rejects_extra_chunks_before_registering_them(env,monkeypatch):
    from app import tasks
    snapshot=capture(env,{'src/oversized.ts':'// '+'x'*7000+'\n'})
    first=repository.search(env['pid'],snapshot['id'],'allowed')[0]
    item,receipt=project_retrieval.observe(env['pid'],snapshot['id'],first['path'],first)
    context={'project':{'title':'same'},'project_evidence':[{**evidence.for_model(item),'origin_type':'code','origin_id':snapshot['id']}]}
    grounding={'snapshot_id':snapshot['id'],'questions':[{'id':'permissions','question':'授权条件是什么？','evidence_ids':[item['id']]}],
        'readings':[receipt],'coverage':{'read_bytes':receipt['byte_count']},'candidate_files':['src/oversized.ts']}
    calls=_prepare_context(env,monkeypatch,context,grounding,[{'question_id':'permissions','path':'src/oversized.ts','line_start':1,'line_end':1}])
    grounding['readings']=[receipt]
    db.set_setting('project_retrieval:'+env['pid'],{'max_followup_bytes':6000})
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid']})
    project_understanding.prepare(task,context['section'],context,{},'writer')
    rows=db.rows("SELECT * FROM evidence_items WHERE origin_id=? AND json_extract(locator_json,'$.path')='src/oversized.ts'",(snapshot['id'],))
    assert len(rows)==1
    assert len(calls)==1
    assert context['project_grounding']['coverage']['supplemental_read_bytes']<=6000
    assert context['project_understanding']['unresolved_read_requests']


@pytest.mark.parametrize('accelerated',[False,True])
def test_partial_paper_mechanism_caches_do_not_bypass_fresh_understanding(env,monkeypatch,accelerated):
    from app import paper_evidence_plan,paper_delivery_policy
    task,context,grounding,originals=_card(env,'partial')
    monkeypatch.setattr(paper_evidence_plan,'policy',lambda task:True)
    monkeypatch.setattr(paper_delivery_policy,'accelerated',lambda task:accelerated)
    observation={'question_id':'permissions','status':'partial','summary':'还需继续读取。','evidence_ids':[env['eid']],'limitations':['分支未读']}
    paper_evidence_plan.save(task,context,grounding,originals,{'observations':[observation],'workflows':[],'run_ids':[]})
    assert paper_evidence_plan.restore(task,context,grounding,originals) is None
