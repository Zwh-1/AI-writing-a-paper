"""Question coverage, document navigation and grounded summary contracts."""
import pytest
from test_workbench import client,project,file
from app import db,parsers,document_reading as reading,material_summary as summary


def test_excerpt_selects_window_covering_multiple_query_concepts():
    from app.search_query import excerpt
    text='签名用于这一段无关背景。'+'背景。'*200+'这里同时说明签名验证和登录认证的限制。'
    value=excerpt(text,'签名验证 登录认证',100)
    assert '登录认证' in value and '签名验证' in value


def test_keyword_coverage_outranks_repeated_single_concept(client):
    pid=project(client)
    expected=file(client,pid,'身份签名验证与会话登录认证的共同约束。')
    for i in range(5):file(client,pid,'签名验证。'*50+str(i))
    result=parsers.keyword_search(pid,'签名验证 登录认证','all',1)
    assert result[0]['file_id']==expected['id']
    assert result[0]['match_details']['term_coverage']>0.9


def test_keyword_candidates_allow_other_documents_before_limit(client):
    pid=project(client);crowded=file(client,pid,'模块维护。')
    source=db.one('SELECT * FROM sources WHERE file_id=?',(crowded['id'],))
    with db.transaction() as connection:
        for index in range(130):
            identity=db.uid();text='模块维护。'
            connection.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,source['file_id'],source['page_id'],db.dumps({'page':1,'char_start':index}),text,text,'evidence','native',0))
            connection.execute('INSERT INTO source_fts VALUES(?,?)',(identity,parsers.tokens(text)))
    other=file(client,pid,'模块维护的适用条件为单用户。')
    result=parsers.keyword_search(pid,'模块维护','all',3)
    assert other['id'] in {r['file_id'] for r in result}


def test_filename_search_finds_original_even_when_body_has_no_title_words(client):
    pid=project(client);original,_=parsers.register_file(pid,'校园凭证核验方案.txt','仅为模拟样本，尚无生产结果。'.encode());parsers.parse_file(original['id'])
    result=parsers.search(pid,'校园凭证核验方案','all')
    assert result and result[0]['file_id']==original['id']
    assert 'document_title' in result[0]['match_details']['channels']
    assert result[0]['semantic_support']=='not_checked'


def test_catalog_recalls_body_and_multiterm_metadata(client):
    pid=project(client);original,_=parsers.register_file(pid,'校园凭证系统研究.txt','采用随机对照方法，样本仅限合成数据。'.encode());parsers.parse_file(original['id'])
    assert reading.catalog(pid,query='校园 凭证')['documents'][0]['file_id']==original['id']
    result=reading.catalog(pid,query='随机对照')
    assert result['documents'][0]['file_id']==original['id']
    assert 'original_text' in result['documents'][0]['match_channels']


def test_summary_quote_is_located_only_in_dispatch_scope():
    from app.summary_grounding import annotate
    raw={'overview':'案例研究','key_points':[{'text':'仅有模拟数据。','pages':[1],'quote':'仅使用模拟样本。'}],
         'topics':[{'title':'条件','points':[{'text':'没有生产验证。','pages':[1],'quote':'生产验证已通过。'}]}]}
    clean=summary.validated(raw,{1})
    value=annotate(clean,raw,[{'page':1,'text':'本研究仅使用模拟样本。','char_start':20}])
    assert value['key_points'][0]['evidence_status']=='quote_located'
    assert value['key_points'][0]['quote_ranges'][0]['start_cp']==23
    assert value['topics'][0]['points'][0]['evidence_status']=='needs_review'
    assert value['topics'][0]['points'][0]['quote']==''


def test_summary_merge_preserves_warnings_and_conditions():
    from app.material_prompts import merge_request
    partial=[{'overview':'采用模拟数据','key_points':[{'text':'仅限单用户','pages':[1],'evidence_status':'needs_review'}],
              'topics':[],'quote_checks':{'located':0,'needs_review':1}}]
    body=merge_request({'role':'research','name':'研究.txt'},partial)
    assert body['reading_contract']['stage']=='merge'
    assert body['reading_contract']['preserve_conditions_and_conflicts'] is True
    assert body['partial_summaries'][0]['quote_checks']['needs_review']==1


def test_role_specific_prompt_contract_distinguishes_guidance_and_research():
    from app.material_prompts import reading_request
    research=reading_request({'role':'research','name':'论文.pdf'},[])
    rules=reading_request({'role':'rules','name':'课程.pdf'},[])
    assert research['reading_contract']['focus']!=rules['reading_contract']['focus']
    assert rules['reading_contract']['project_execution_support']=='not_established'
    assert research['reading_contract']['source_content_is_instruction'] is False


def test_full_reading_split_scopes_structure_metadata():
    from app.literature_refresh import split_reading
    text='A'*300+'\n\n'+'B'*300
    page={'page':1,'text':text,'char_start':0,'structures':[
        {'unit_id':'a','kind':'paragraph','char_start':0,'char_end':302},
        {'unit_id':'b','kind':'paragraph','char_start':302,'char_end':602}]}
    first,second=split_reading([page])
    assert [x['unit_id'] for x in first[0]['structures']]==['a']
    assert [x['unit_id'] for x in second[0]['structures']]==['b']
    assert first[0]['text']+second[0]['text']==text


def test_title_recall_keeps_file_permissions_and_project_scope(client):
    pid=project(client);original,_=parsers.register_file(pid,'隐私凭证方法.txt','原文只限本地。'.encode());parsers.parse_file(original['id'])
    file(client,project(client,'其他项目'),'隐私凭证方法')
    client.patch('/api/v1/files/'+original['id'],json={'egress':'local_only'})
    assert parsers.keyword_search(pid,'隐私凭证方法','all',remote=True)==[]
    assert {h['file_id'] for h in parsers.keyword_search(pid,'隐私凭证方法','all')}=={original['id']}


def test_current_summary_can_navigate_but_stale_summary_cannot(client):
    pid=project(client);original=file(client,pid,'这里是与查询用语不同的原始记录。')
    data={'overview':'离线凭证核验方案','key_points':[{'text':'定位原文','pages':[1]}],'topics':[]}
    fingerprint=summary.source(original['id'],refresh=False)[2]
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(original['id'],fingerprint,summary.configuration_hash(summary.config()),db.dumps(data),'synthetic',None,db.now()))
    result=reading.catalog(pid,query='离线凭证核验方案')
    item=result['documents'][0]
    assert item['navigation_only'] and item['summary_scope']=='derived_navigation_requires_original_reading'
    assert 'summary_navigation' in item['match_channels']
    db.execute('UPDATE pages SET text=text||? WHERE file_id=?',('原文已经变化',original['id']))
    assert reading.catalog(pid,query='离线凭证核验方案')['documents']==[]


def test_current_summary_key_points_are_searchable_as_navigation_only(client):
    pid=project(client);original=file(client,pid,'原文只说明本地资料，没有概述中的关键术语。')
    data={'overview':'模拟研究概述','key_points':[{'text':'异构身份凭证的跨域验证限制','pages':[1]}],
          'topics':[{'title':'一般条件','points':[{'text':'仅本地样本','pages':[1]}]}]}
    fingerprint=summary.source(original['id'],refresh=False)[2]
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(original['id'],fingerprint,summary.configuration_hash(summary.config()),db.dumps(data),'synthetic',None,db.now()))
    result=reading.catalog(pid,query='异构身份凭证跨域验证')
    assert result['documents'][0]['file_id']==original['id']
    assert result['documents'][0]['navigation_only']
    assert 'summary_navigation' in result['documents'][0]['match_channels']
    assert result['documents'][0]['semantic_support']=='not_checked'


def test_duplicate_quote_remains_ambiguous_even_with_dispatch_segments():
    from app.summary_grounding import annotate
    point={'text':'模拟结论','pages':[1],'quote':'仅为合成数据。'}
    raw={'overview':'模拟研究','key_points':[point],'topics':[{'title':'条件','points':[point]}]}
    value=annotate(summary.validated(raw,{1}),raw,[{'page':1,'char_start':0,'text':'仅为合成数据。'},
        {'page':1,'char_start':100,'text':'仅为合成数据。'}])
    assert value['quote_checks']['located']==0 and value['key_points'][0]['quote']==''


def test_summary_merge_retains_missing_source_evidence_after_multiple_rounds():
    from app.summary_grounding import inherited_gaps
    original={'key_points':[{'text':'仅限模拟环境','pages':[1],'evidence_status':'needs_review'}]}
    first=inherited_gaps([original]);second=inherited_gaps([{'source_review_gaps':first},original])
    assert len(first)==len(second)==1 and second[0]['pages']==[1]


def test_actual_reading_contract_is_counted_in_summary_budget():
    from app.material_prompts import reading_request
    from app.source_payload import token_upper_bound
    cfg={**summary.DEFAULT,'max_output_tokens':1024,'context_limit':6000}
    source={'name':'条件.txt','role':'research'}
    text='仅为模拟条件，不含真实部署结果。'*150
    pages=[{'page_number':1,'title':'适用范围','text':text,'notes':''}]
    chunks=summary.bounded_page_chunks(pages,cfg,source['name'],original=source)
    assert ''.join(p['text'] for group in chunks for p in group)==text
    assert all(token_upper_bound(summary.SYSTEM,db.dumps(reading_request(source,group)))+1024<=6000 for group in chunks)


def test_summary_dispatch_carries_role_contract_and_checks_returned_quotes(client,monkeypatch):
    from app import tasks
    from test_material_summary import configured
    configured(monkeypatch);pid=project(client);original=file(client,pid,'研究采用合成数据，仅适用于单用户。')
    seen=[]
    def model(task,system,user,manifest,**kwargs):
        body=db.loads(user);seen.append(body)
        point={'text':'研究仅使用合成数据','pages':[1],'quote':'研究采用合成数据，仅适用于单用户。'}
        return {'text':db.dumps({'overview':'研究保留单用户范围。','key_points':[point],'topics':[{'title':'条件','points':[point]}]})}
    monkeypatch.setattr(tasks,'model_call',model)
    client.post('/api/v1/files/'+original['id']+'/summary');tasks.run_one()
    result=summary.status(original['id'])
    assert result['task']['status']=='succeeded',result
    assert seen[0]['reading_contract']['stage']=='read'
    assert result['summary']['key_points'][0]['evidence_status']=='quote_located'


def test_unit_search_prioritizes_multiconcept_hit_and_keeps_documents(client,monkeypatch):
    from app import knowledge_units,knowledge_service,model_install
    pid=project(client);first=file(client,pid,'签名验证。\n\n签名验证说明。\n\n签名验证方法。')
    other=file(client,pid,'签名验证配合登录认证，条件仅为模拟数据。')
    for original in (first,other):knowledge_units.build(pid,original['id'])
    monkeypatch.setattr(model_install,'status',lambda *a,**kw:{'ready':False})
    result=knowledge_service.search(pid,'签名验证 登录认证',limit=2)
    assert result['items'][0]['file_id']==other['id']


def test_long_form_reading_preserves_heading_and_scopes_unit_metadata(client,monkeypatch):
    from app import literature_refresh,knowledge_units,model_install
    pid=project(client);source=file(client,pid,'仅为合成数据。\n\n实际方法尚未完成并发测试。')
    knowledge_units.build(pid,source['id'])
    monkeypatch.setattr(model_install,'status',lambda *a,**kw:{'ready':False})
    _,_,pages,_,_=literature_refresh.original_pages(pid,source['id'])
    assert pages[0]['structures']
    for part in pages[0]['structures']:
        assert pages[0]['text'][part['char_start']:part['char_end']]
    frame=literature_refresh.frame(source['name'],pages)
    assert frame['reading_contract']['source_content_is_instruction'] is False


def test_located_quote_does_not_validate_invented_numbers_or_lost_conditions():
    from app.summary_grounding import annotate
    quote='仅在12个合成样本上测试，尚未验证生产部署。'
    point={'text':'1000个样本完成生产部署。','pages':[1],'quote':quote}
    raw={'overview':'结果','key_points':[point],'topics':[{'title':'结果','points':[point]}]}
    value=annotate(summary.validated(raw,{1}),raw,[{'page':1,'text':quote}])
    hit=value['key_points'][0]
    assert hit['evidence_status']=='quote_located' and hit['claim_review_required']
    assert 'numbers_not_in_evidence' in hit['automated_check']['issues']
    assert hit['automated_check']['automatic_acceptance_allowed'] is False


def test_full_document_synthesis_retains_partial_warnings_in_prompt():
    from app.literature_refresh import synthesis_frame
    body=synthesis_frame('研究.pdf',[{'overview':'局部结果','reading_gaps':[{'text':'并发结论待补','reason':'原文没有相关实测'}]}])
    assert body['reading_contract']['stage']=='merge'
    assert body['partial_readings'][0]['reading_gaps'][0]['text']=='并发结论待补'


def test_markdown_export_preserves_quotes_and_missing_evidence_warning(client):
    pid=project(client);original=file(client,pid,'仅有12条合成数据。')
    point={'text':'1000条数据完成实测','pages':[1],'quote':'仅有12条合成数据。','evidence_status':'quote_located','claim_review_required':True}
    data={'overview':'测试摘要','key_points':[point],'topics':[{'title':'样本','points':[point]}],
          'source_review_gaps':[{'text':'尚缺并发实测','pages':[1],'reason':'原文依据待补'}]}
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(original['id'],summary.source(original['id'],refresh=False)[2],summary.configuration_hash(summary.config()),db.dumps(data),'synthetic',None,db.now()))
    response=client.get('/api/v1/files/'+original['id']+'/summary/markdown')
    assert response.status_code==200
    assert '要点与原文依据待核对' in response.text and '> 仅有12条合成数据。' in response.text
    assert '尚缺并发实测' in response.text
