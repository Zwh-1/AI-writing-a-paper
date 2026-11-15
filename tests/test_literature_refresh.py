import pytest
from test_workbench import client,project,file
from app import db,provider,security,tasks,material_summary as summary,literature_refresh as refresh


@pytest.fixture
def library(client,monkeypatch):
    pid=project(client);original=file(client,pid,'研究问题是验证凭证。研究方法采用案例分析。适用条件仅为单用户。结果不含并发验证。')
    security.save_key('summary-test-key',summary.PROFILE)
    db.set_setting('material_summary_provider',{**summary.DEFAULT,'model':'deepseek-test','input_price':0,'output_price':0})
    return client,pid,original


def fake_model(monkeypatch,after=None):
    calls=[]
    def call(task,system,user,manifest,**kwargs):
        body=db.loads(user);calls.append(body)
        if after:after()
        if 'original_pages' in body:
            page=body['original_pages'][0];quote=page['text'][:60];number=page['page']
        else:
            point=body['partial_readings'][0]['key_points'][0];quote=point['quote'];number=point['pages'][0]
        point={'text':'研究方法为案例分析，适用范围仍需对照原件核对。','pages':[number],'quote':quote}
        return {'text':db.dumps({'overview':'文献研究凭证验证方法，并保留单用户适用条件。','key_points':[point],'topics':[{'title':'方法与适用条件','points':[point]}]})}
    monkeypatch.setattr(tasks,'model_call',call);return calls


def execute(pid,**extra):
    task=tasks.enqueue(pid,'literature_refresh',{'generation_id':db.uid(),'root_task_id':None,'file_ids':[f['id'] for f in refresh.files_for(pid)],'budget_limit':3,**extra})
    return task,refresh.process(task,db.loads(task['payload']))


def test_fresh_literature_content_replaces_unchanged_cached_summary(library,monkeypatch):
    c,pid,original=library;fid=original['id'];source_hash=summary.source(fid)[2]
    old={'overview':'旧RAG阶段总结','key_points':[{'text':'旧要点','pages':[1]}],'topics':[{'title':'旧主题','points':[{'text':'旧要点','pages':[1]}]}]}
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(fid,source_hash,summary.configuration_hash(summary.config()),db.dumps(old),'old-model',None,'2025-01-01'))
    assert summary.current_summary(db.one('SELECT * FROM material_summaries'),source_hash)
    calls=fake_model(monkeypatch);task,result=execute(pid)
    assert result['complete'] and result['updated']==1 and calls
    row=db.one('SELECT * FROM material_summaries');data=db.loads(row['data'])
    assert row['created_at']!='2025-01-01' and data['overview']!=old['overview']
    assert data['reading_profile']['method']==refresh.METHOD and data['reading_profile']['all_available_text_read']
    assert summary.status(fid)['stale'] is False
    assert db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(task['id'],))['payload'])['generation_id']==db.loads(task['payload'])['generation_id']
    assert refresh.status(pid)['updated']==1
    gen=db.loads(task['payload'])['generation_id']
    assert db.loads(db.setting(refresh.state_key(gen,'previous:'+fid))['data'])==old


def test_unchanged_readings_reused_across_generations_and_force_is_explicit(library,monkeypatch):
    c,pid,original=library;calls=fake_model(monkeypatch);task,result=execute(pid);before=len(calls)
    assert refresh.process(task,db.loads(task['payload']))['complete'] and len(calls)==before
    _,second=execute(pid)
    assert second['complete'] and len(calls)==before
    _,forced=execute(pid,force_refresh=True)
    assert forced['complete'] and len(calls)>before


def test_resume_checks_current_source_instead_of_only_generation_id(library,monkeypatch):
    c,pid,original=library;fake_model(monkeypatch);task,result=execute(pid)
    db.execute('UPDATE pages SET notes=? WHERE file_id=?',('新增原文核对备注',original['id']))
    assert summary.status(original['id'])['stale']
    result=refresh.process(task,db.loads(task['payload']))
    assert result['complete']
    row=db.one('SELECT * FROM material_summaries WHERE file_id=?',(original['id'],))
    assert row['input_hash']==summary.source(original['id'])[2] and not summary.status(original['id'])['stale']


def test_permission_change_keeps_previous_content(library,monkeypatch):
    c,pid,original=library;fid=original['id']
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(fid,summary.source(fid)[2],'old','{}','old',None,'2025-01-01'))
    old=db.one('SELECT * FROM material_summaries')
    fake_model(monkeypatch,lambda:db.execute("UPDATE files SET egress='local_only' WHERE id=?",(fid,)))
    _,result=execute(pid)
    assert not result['complete'] and result['unresolved']
    assert db.one('SELECT * FROM material_summaries')==old


def test_explicit_ranges_keep_every_original_character():
    page={'page':1,'title':'方法','text':'完整原文与限定条件。'*1000,'char_start':0,'char_end':11000,'scope':'complete_available_original_page_text'}
    page['char_end']=len(page['text'])
    groups=refresh.chunks_for('研究文献',[page],{'context_limit':8192,'max_output_tokens':512})
    ranges=[p for group in groups for p in group]
    assert ''.join(p['text'] for p in ranges)==page['text']
    assert ranges[0]['char_start']==0 and ranges[-1]['char_end']==len(page['text'])
    assert all(a['char_end']==b['char_start'] for a,b in zip(ranges,ranges[1:]))


def test_grouping_leaves_room_for_escaped_wire_and_loaded_skills(library):
    from app.provider_request import prepare
    from app.token_measurement import check
    cfg={**summary.config(),'context_limit':18000,'max_output_tokens':512}
    pages=[{'page':i+1,'title':'引句与换行','text':('"quoted"\\path\n'*40),'char_start':0} for i in range(20)]
    groups=refresh.chunks_for('含引号的原文',pages,cfg)
    assert len(groups)>1 and sum(len(g) for g in groups)==len(pages)
    for group in groups:
        system=refresh.SYSTEM+'\n'+('技能说明。'*100)
        check(prepare(system,db.dumps(refresh.frame('含引号的原文',group)),cfg,key='summary-test-key'),cfg)


def test_quote_location_is_not_forged_when_model_misquotes():
    point={'text':'模型候选','pages':[1],'quote':'不存在的千人实验'}
    data={'overview':'概括','key_points':[point],'topics':[{'title':'适用条件','points':[point]}]}
    checked=refresh.checked(data,{1},{1:'原文仅限单用户，未作并发验证。'})
    assert checked['key_points'][0]['evidence_status']=='needs_review'
    assert checked['key_points'][0]['quote']=='' and checked['quote_checks']['located']==0


def test_secondary_research_use_includes_sbtcert_style_original(client):
    from app import material_policy
    pid=project(client);original=file(client,pid,'学术凭证研究。',role='example')
    material_policy.set_usages(pid,original['id'],{'usages':['example','research'],'source_kind':'research_publication','note':'同时用于研究与示例'})
    assert [f['id'] for f in refresh.files_for(pid)]==[original['id']]


def test_missing_citation_is_quarantined_instead_of_inventing_a_page():
    good={'text':'仅限单用户。','pages':[1],'quote':'仅限单用户'}
    unsupported={'text':'千人实验通过。','pages':[],'quote':''}
    result=refresh.checked({'overview':'研究概括','key_points':[good,unsupported],'topics':[{'title':'范围','points':[good]}]},{1},{1:'原文仅限单用户。'})
    assert len(result['key_points'])==1 and result['reading_gaps'][0]['text']=='千人实验通过。'


def test_printed_page_number_can_be_resolved_only_from_a_real_quote():
    point={'text':'适用范围受限。','pages':[100],'quote':'仅限单用户'}
    result=refresh.checked({'overview':'研究概括','key_points':[point],'topics':[{'title':'范围','points':[point]}]},{2},{2:'条件：仅限单用户。'})
    assert result['key_points'][0]['pages']==[2] and result['key_points'][0]['evidence_status']=='quote_located'


def test_known_invalid_json_recovers_once_without_using_old_summary(library,monkeypatch):
    c,pid,original=library;calls=[]
    def fake(task,system,user,manifest,**kwargs):
        body=db.loads(user);calls.append(body)
        if 'validation_feedback' not in body:return {'text':'{"overview":"不完整"}{"extra":0}'}
        page=body['original_pages'][0];point={'text':'保留适用条件。','pages':[page['page']],'quote':page['text'][:40]}
        return {'text':db.dumps({'overview':'按原文核对范围。','key_points':[point],'topics':[{'title':'范围','points':[point]}]})}
    monkeypatch.setattr(tasks,'model_call',fake)
    _,result=execute(pid)
    assert result['complete'] and len(calls)==2 and calls[-1]['validation_feedback']


def test_completed_invalid_large_reading_splits_without_losing_text_or_cards(library,monkeypatch):
    c,pid,_=library;text=''.join(f'第{i}项原文证据与适用条件。' for i in range(70))
    original=file(c,pid,text);fid=original['id'];calls=[]
    def call(task,system,user,manifest,**kwargs):
        body=db.loads(user);calls.append(body)
        if 'original_pages' in body:
            part=body['original_pages'][0]
            if len(part['text'])>700:return {'text':'Request exceeded provider limit'}
            quote=part['text'][:60];point={'text':'分段提取并保留适用条件。','pages':[1],'quote':quote}
            extra={'research_cards':[{'kind':'method','page':1,'quote':quote,'conditions':[],'dimensions':{}}]}
        else:
            point=body['partial_readings'][0]['key_points'][0];extra={}
            assert all('_research_cards' not in item for item in body['partial_readings'])
        return {'text':db.dumps({'overview':'已合并完整原文范围。','key_points':[point],'topics':[{'title':'范围','points':[point]}],**extra})}
    monkeypatch.setattr(tasks,'model_call',call)
    task=tasks.enqueue(pid,'literature_refresh',{'generation_id':db.uid(),'root_task_id':None,'file_ids':[fid],'budget_limit':3})
    result=refresh.process(task,db.loads(task['payload']))
    assert result['complete']
    parts=[body['original_pages'][0] for body in calls if 'original_pages' in body and len(body['original_pages'][0]['text'])<=700]
    assert ''.join(p['text'] for p in parts)==text
    assert parts[0]['char_start']==0 and parts[-1]['char_end']==len(text)
    saved=db.loads(db.one('SELECT data FROM material_summaries WHERE file_id=?',(fid,))['data'])
    assert len(saved['research_cards']['items'])==2 and saved['covered_pages']==[1]
    before=len(calls);assert refresh.process(task,db.loads(task['payload']))['complete'] and len(calls)==before


def test_unknown_response_never_triggers_subdivision(library,monkeypatch):
    c,pid,original=library;calls=[]
    def call(*args,**kwargs):
        calls.append(1)
        raise provider.ProviderError('远端状态未核实',unknown=True)
    monkeypatch.setattr(tasks,'model_call',call)
    with pytest.raises(provider.ProviderError,match='远端状态未核实'):
        execute(pid)
    assert len(calls)==1
    assert not db.one('SELECT * FROM material_summaries WHERE file_id=?',(original['id'],))
