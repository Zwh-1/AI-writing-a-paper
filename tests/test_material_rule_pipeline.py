"""Contracts spanning original observations, retrieval and rule/summary accounting."""
import pytest
from test_workbench import client, project, file
from app import db, parsers, rule_pipeline, rule_source_search, material_summary, knowledge_units


def add_source(f,page,text,method='native'):
    identity=db.uid()
    db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,f['id'],page,'{}',text,text,'rule_candidate',method,0))
    db.execute('INSERT INTO source_fts VALUES(?,?)',(identity,parsers.tokens(text)))
    return identity


@pytest.mark.parametrize('query', ['目标 AND 格式 NOT 排除','目标 AND 格式 filetype:pdf'])
def test_guidance_restrictions_apply_before_candidate_truncation(client,monkeypatch,query):
    pid=project(client);bad=file(client,pid,'目标 格式 排除',role='rules')
    page=db.one('SELECT id FROM pages WHERE file_id=?',(bad['id'],))['id']
    with db.transaction():
        for i in range(90):add_source(bad,page,'目标 格式 排除 '+str(i))
    good=file(client,pid,'背景资料 '*3000+' 目标 格式。',role='rules')
    db.execute("UPDATE files SET extension='.pdf' WHERE id=?",(good['id'],))
    monkeypatch.setattr(rule_source_search,'semantic_candidates',lambda *a,**k:([],{}))
    result=rule_source_search.search(pid,query,10,rules_only=True)
    assert any(row['file_id']==good['id'] for row in result)


def test_different_claims_on_same_page_are_not_dropped_as_duplicates(client,monkeypatch):
    pid=project(client);f=file(client,pid,'摘要必须说明研究问题。',role='rules')
    page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    add_source(f,page,'摘要不得包含文献引用。')
    monkeypatch.setattr(rule_source_search,'semantic_candidates',lambda *a,**k:([],{}))
    hits=rule_source_search.search(pid,'摘要',10,rules_only=True)
    assert {h['text'] for h in hits}=={'摘要必须说明研究问题。','摘要不得包含文献引用。'}


def test_guidance_can_be_found_by_file_name_without_treating_title_as_evidence(client,monkeypatch):
    pid=project(client)
    f,_=parsers.register_file(pid,'专题参考文献规范.txt','依据 GB/T 7714 编排。'.encode(),role='rules');parsers.parse_file(f['id'])
    monkeypatch.setattr(rule_source_search,'semantic_candidates',lambda *a,**k:([],{}))
    hits=rule_source_search.search(pid,'专题参考文献规范',10,rules_only=True)
    assert hits and hits[0]['file_id']==f['id']
    assert 'document_title' in hits[0]['match_details']['channels']
    assert hits[0]['semantic_support']=='not_checked'


def test_summary_reads_image_observation_alongside_native_title(client):
    pid=project(client);f=file(client,pid,'研究方法',role='rules')
    page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    add_source(f,page,'图中说明：参考文献不得少于20篇，英文文献至少5篇。','windows_ocr')
    knowledge_units.build(pid,f['id'],allow_material=True)
    _,pages,_=material_summary.source(f['id'])
    assert any('英文文献至少5篇' in p['text'] for p in pages)
    assert any(u['origin']=='windows_ocr' for p in pages for u in p.get('structures',[]))


def test_excluded_page_notes_never_enter_summary_wire(client):
    pid=project(client);f=file(client,pid,'允许读取的正文。',role='rules')
    db.execute("UPDATE pages SET review_state='not_applicable',notes='EXCLUDED_NOTE_SECRET' WHERE file_id=?",(f['id'],))
    _,pages,_=material_summary.source(f['id'])
    assert not pages


def test_summary_fingerprint_changes_with_material_purpose(client):
    pid=project(client);f=file(client,pid,'原文内容保持完全相同。',role='research')
    first=material_summary.source(f['id'])[2]
    db.execute("UPDATE files SET role='example' WHERE id=?",(f['id'],))
    second=material_summary.source(f['id'])[2]
    assert first!=second


def test_explicit_obligation_cannot_disappear_into_knowledge_or_noise():
    sources=[{'id':'s','text':'参考文献至少20篇。'}]
    for kind in ('knowledge','heading','noise','example'):
        result={'rules':[],'dispositions':[{'source_id':'s','unit_id':'U1','kind':kind,'reason':'这里只作分类，不提取要求'}]}
        good,issues=rule_pipeline.validated_partial({'text':db.dumps(result)},sources,{'s':sources[0]})
        assert 's' in issues,(kind,good)


def test_actual_teaching_counterexample_keeps_its_classification():
    source={'id':'s','text':'错误示例：摘要必须编造数据。'}
    result={'rules':[],'dispositions':[{'source_id':'s','unit_id':'U1','kind':'counterexample','reason':'原文明示错误示例，保留为反例'}]}
    assert not rule_pipeline.validated_partial({'text':db.dumps(result)},[source],{'s':source})[1]


def test_boolean_sql_uses_the_same_unicode_and_whitespace_semantics(client,monkeypatch):
    pid=project(client);f=file(client,pid,'Straße\n   摘要必须说明方法。',role='rules')
    monkeypatch.setattr(rule_source_search,'semantic_candidates',lambda *a,**k:([],{}))
    hits=rule_source_search.search(pid,'"STRASSE 摘要" AND 摘要',10,rules_only=True)
    assert hits and hits[0]['file_id']==f['id']


def test_bare_rule_heading_is_not_mistaken_for_an_omitted_obligation():
    source={'id':'s','text':'毕业论文基本要求'}
    result={'rules':[],'dispositions':[{'source_id':'s','unit_id':'U1','kind':'heading','reason':'仅为栏目标题'}]}
    assert not rule_pipeline.validated_partial({'text':db.dumps(result)},[source],{'s':source})[1]


def test_summary_does_not_hide_missing_numeric_conditions_in_a_valid_quote():
    from app.summary_grounding import annotate
    raw={'overview':'摘要','key_points':[{'text':'参考文献至少20篇。','pages':[1],'quote':'参考文献至少20篇，其中英文文献至少5篇。'}],
         'topics':[{'title':'引用','points':[{'text':'参考文献至少20篇。','pages':[1],'quote':'参考文献至少20篇，其中英文文献至少5篇。'}]}]}
    value=annotate(material_summary.validated(raw,{1}),raw,[{'page':1,'text':raw['key_points'][0]['quote']}],guidance=True)
    assert value['key_points'][0]['evidence_status']=='quote_located'
    assert value['key_points'][0]['claim_review_required']
    assert '条件' in value['key_points'][0]['evidence_note']


def test_summary_preserves_every_leaf_point_and_omitted_directive():
    from app.summary_grounding import source_points,guidance_coverage
    first={'key_points':[{'text':'图表按三线表整理。','pages':[1],'quote':'表格必须采用三线表。'}],'topics':[]}
    second={'key_points':[{'text':'只适用于中文摘要。','pages':[2],'quote':'仅用于中文摘要，英文摘要另行规定。'}],'topics':[]}
    points=source_points([first,second,first])
    assert len(points)==2 and '英文摘要另行规定' in points[1]['quote']
    proof=guidance_coverage(first,[{'page':1,'text':'表格必须采用三线表。参考文献至少20篇。','char_start':0}])
    assert not proof['complete'] and proof['unrepresented'][0]['text']=='参考文献至少20篇。'


def test_quote_does_not_claim_support_for_other_cited_pages_or_unchecked_images():
    from app.summary_grounding import annotate
    quote='参考文献至少20篇。'
    point={'text':quote,'quote':quote,'pages':[1,2]}
    raw={'overview':'规范','key_points':[point],'topics':[{'title':'引用','points':[point]}]}
    segments=[{'page':1,'text':quote,'structures':[{'char_start':0,'char_end':len(quote),'origin':'windows_ocr','original_image_review_required':True}]}]
    value=annotate(material_summary.validated(raw,{1,2}),raw,segments)
    assert value['key_points'][0]['verified_pages']==[1] and value['key_points'][0]['claim_review_required']
    assert value['key_points'][0]['source_origins']==['windows_ocr']


def test_rule_guidance_accepts_literal_prohibitions_instead_of_censoring_them():
    from app.rule_skill_summaries import _validate
    text='不得捏造实验结果，不得泄露个人信息。'
    value={'guidance':[{'text':text,'rule_ids':['r']}],'checks':[]}
    result=_validate(db.dumps(value),{'r'},[{'rule_id':'r','statement':text}])
    assert result['guidance'][0]['text']==text


def test_rule_statement_must_come_from_the_supplied_quote():
    source={'id':'s','text':'摘要必须说明方法。参考文献至少20篇。'}
    result={'rules':[{'source_id':'s','quote':'摘要必须说明方法。','statement':'参考文献至少20篇。','modality':'mandatory'}]}
    good,issues=rule_pipeline.validated_partial({'text':db.dumps(result)},[source],{'s':source})
    assert not good and 's' in issues


def test_whole_native_input_restores_a_requirement_crossing_legacy_windows(client):
    from app.rule_original_inputs import prepare
    pid=project(client)
    requirement='1. 摘要必须保留条件：'+('适用范围与要求，'*140)+'除英文摘要外，均不得省略方法与局限。'
    text='资料说明。\n'+requirement
    f=file(client,pid,text,role='rules')
    legacy=rule_pipeline.source_scope(pid,[f['id']]);assert len(legacy)>1
    prepared=prepare(pid,[f['id']]);assert prepared['created']==1
    sources=rule_pipeline.source_scope(pid,[f['id']]);assert len(sources)==1
    assert sources[0]['method']=='native_complete' and requirement in sources[0]['text']
    assert set(sources[0]['_legacy_source_ids'])=={r['id'] for r in legacy}
    assert rule_pipeline.source_scope(pid,[f['id']],[legacy[0]['id']])[0]['id']==sources[0]['id']
    assert prepare(pid,[f['id']])['created']==0
    result={'rules':[{'source_id':sources[0]['id'],'quote':requirement,'statement':requirement,'modality':'recommended'}],
        'dispositions':[{'source_id':sources[0]['id'],'unit_id':'U1','kind':'knowledge','reason':'资料导言'}]}
    good,issues=rule_pipeline.validated_partial({'text':db.dumps(result)},sources,{r['id']:r for r in sources})
    assert good and not issues


def test_whole_native_input_does_not_bypass_legacy_unknown_request(client):
    from app.rule_original_inputs import prepare
    from app.source_payload import source_hash
    pid=project(client);f=file(client,pid,'摘要必须说明方法，'+('限定条件，'*220)+'不得省略。',role='rules')
    source=rule_pipeline.source_scope(pid,[f['id']])[0]
    db.execute('INSERT INTO rule_work_items(project_id,item_key,source_id,source_hash,part_start,part_end,version,state,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (pid,'unknown',source['id'],source_hash(source),0,len(source['text']),rule_pipeline.VERSION,'unresolved_remote',db.now()))
    assert prepare(pid,[f['id']])['created']==0
    assert not db.rows("SELECT id FROM sources WHERE file_id=? AND method='native_complete'",(f['id'],))


def test_query_to_rule_extraction_uses_the_complete_original_not_the_hit_window(client,monkeypatch):
    from app import tasks
    pid=project(client)
    requirement='1. 摘要必须保留条件：'+('适用范围与要求，'*140)+'除英文摘要外，均不得省略方法与局限。'
    f=file(client,pid,'资料说明。\n'+requirement,role='rules')
    legacy=rule_pipeline.source_scope(pid,[f['id']]);selected=legacy[0]['id'];seen=[]
    def model(task,system,user,manifest,**kwargs):
        sources=db.loads(user)['sources'];seen.extend(sources)
        values=[];dispositions=[]
        for source in sources:
            for unit in source['units']:
                if unit['text']==requirement:values.append({'source_id':source['source_id'],'unit_id':unit['unit_id'],'modality':'recommended','scope':'abstract'})
                else:dispositions.append({'source_id':source['source_id'],'unit_id':unit['unit_id'],'kind':'knowledge','reason':'资料导言'})
        return {'text':db.dumps({'rules':values,'dispositions':dispositions}),'provider_snapshot':{'model':'synthetic'}}
    monkeypatch.setattr(tasks,'model_call',model)
    task=tasks.enqueue(pid,'rules_ai',{'automatic':True,'source_ids':[selected],'file_ids':[f['id']],
        'source_limit':10,'budget_limit':5,'semantic_review':False,'unit_evidence':True,'auto_publish':False})
    assert tasks.run_one(task['id'])
    saved=client.get('/api/v1/tasks/'+task['id']).json()
    assert saved['status']=='succeeded' and saved['result']['complete'],saved
    assert any(unit['text']==requirement for source in seen for unit in source['units'])
    assert db.one('SELECT * FROM rules WHERE project_id=?',(pid,))['statement']==requirement


def test_summary_merge_retains_leaf_details_even_if_the_abstract_omits_them(client,monkeypatch):
    from test_material_summary import configured
    from app import tasks
    configured(monkeypatch)
    pid=project(client);a='摘要必须说明研究方法。';b='参考文献至少20篇，其中英文文献至少5篇。'
    f=file(client,pid,a+b,role='rules')
    monkeypatch.setattr(material_summary,'bounded_page_chunks',lambda *args,**kwargs:[
        [{'page':1,'title':'规范','text':a,'char_start':0}],
        [{'page':1,'title':'规范','text':b,'char_start':len(a)}]])
    def model(task,system,user,manifest,**kwargs):
        content=db.loads(user);quote=content['material_pages'][0]['text'] if 'material_pages' in content else a
        point={'text':quote,'quote':quote,'pages':[1]}
        return {'text':db.dumps({'overview':'完整资料归纳','key_points':[point],'topics':[{'title':'规范','points':[point]}]}),'provider_snapshot':{'model':'synthetic'}}
    monkeypatch.setattr(tasks,'model_call',model)
    task=tasks.enqueue(pid,'material_summary',{'file_id':f['id']});assert tasks.run_one(task['id'])
    saved=client.get('/api/v1/tasks/'+task['id']).json();assert saved['status']=='succeeded',saved
    result=db.loads(db.one('SELECT data FROM material_summaries WHERE file_id=?',(f['id'],))['data'])
    assert result['key_points'][0]['text']==a
    assert {p['text'] for p in result['source_points']}=={a,b}
    exported=client.get('/api/v1/files/'+f['id']+'/summary/markdown')
    assert '全部分段要点与原文' in exported.text and b in exported.text


def test_derived_rule_context_cannot_displace_original_evidence(client,monkeypatch):
    pid=project(client);f=file(client,pid,'摘要必须说明方法。',role='rules')
    page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    add_source(f,page,'RULE_DERIVED_ONLY 不能冒充原文。','document_rule_context')
    monkeypatch.setattr(rule_source_search,'semantic_candidates',lambda *a,**k:([],{}))
    assert not rule_source_search.search(pid,'RULE_DERIVED_ONLY',10,rules_only=True)


def test_rebuild_context_units_are_not_adopted_as_extra_targets():
    from app import rule_rebuild
    batch={'target_unit_ids':['target'],'units':[{'id':'target','text':'摘要必须说明方法。'}, {'id':'context','text':'参考文献至少20篇。'}]}
    value={'covered_unit_ids':['target'],'items':[{'unit_id':'target','quote':'摘要必须说明方法。','purpose':'recommendation','reason':'完整要求','conditions':[],'confidence':.99},
        {'unit_id':'context','quote':'参考文献至少20篇。','purpose':'recommendation','reason':'上下文要求','conditions':[],'confidence':.99}]}
    with pytest.raises(ValueError,match='补读上下文'):rule_rebuild.validate(value,batch)


def test_rebuild_non_rule_label_does_not_erase_an_explicit_requirement():
    from app import rule_rebuild
    batch={'target_unit_ids':['u'],'units':[{'id':'u','text':'参考文献至少20篇。'}]}
    value={'covered_unit_ids':['u'],'items':[{'unit_id':'u','quote':'参考文献至少20篇。','purpose':'knowledge','reason':'模型误判为知识','conditions':[],'confidence':.99}]}
    result,_=rule_rebuild.validate(value,batch)
    assert result[0]['purpose']=='uncertain' and result[0]['classification_issue']


def test_legitimate_markdown_guidance_is_not_classified_as_derived_by_extension(client,monkeypatch):
    pid=project(client);f,_=parsers.register_file(pid,'学院写作要求.md','摘要必须说明研究方法。'.encode(),role='rules');parsers.parse_file(f['id'])
    monkeypatch.setattr(rule_source_search,'semantic_candidates',lambda *a,**k:([],{}))
    hit=rule_source_search.search(pid,'摘要',10,rules_only=True)[0]
    assert hit['originality']=='original' and hit['ranking_basis']['originality_penalty']==0


def test_rule_guide_batches_and_original_id_references_preserve_every_rule():
    from app import rule_skill_summaries as guides,provider
    rules=[{'id':str(i),'scope':'global','statement':'摘要必须保留方法、条件和例外，第'+str(i)+'条。','modality':'recommended'} for i in range(30)]
    chunks=guides._payload('unused',rules,dict(provider.DEFAULT))
    assert all(len(c['rules'])<=12 for c in chunks)
    assert {r['rule_id'] for c in chunks for r in c['rules']}=={r['id'] for r in rules}
    result=guides._validate(db.dumps({'guidance':[{'rule_ids':['r'],'use_original':True}],'checks':[]}),{'r'},[{'rule_id':'r','statement':'仅用于中文摘要，不得省略条件。'}])
    assert result['guidance'][0]['text']=='仅用于中文摘要，不得省略条件。'
    assert result['guidance'][0]['validation_method']=='original_rule_ids'


def test_later_example_heading_cannot_reclassify_an_earlier_requirement():
    from app.rule_extraction_coverage import classification_issue
    context='摘要必须说明方法。\n\n错误示例：以下文本写法不合格。'
    assert classification_issue('摘要必须说明方法。','example',context)


@pytest.mark.parametrize('query',['目标 AND filetype:pdf','filetype:pdf AND 目标'])
def test_explicit_and_can_connect_document_filters(client,monkeypatch,query):
    pid=project(client);f=file(client,pid,'目标明确。',role='rules');db.execute("UPDATE files SET extension='.pdf' WHERE id=?",(f['id'],))
    monkeypatch.setattr(rule_source_search,'semantic_candidates',lambda *a,**k:([],{}))
    assert rule_source_search.search(pid,query,10,rules_only=True)[0]['file_id']==f['id']


def test_concurrent_original_preparation_does_not_duplicate_fts_rows(client,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.rule_original_inputs import prepare
    pid=project(client);f=file(client,pid,'摘要必须说明方法，'+('限定条件，'*220)+'不得省略。',role='rules')
    barrier=Barrier(2);original=db.one
    def synchronize(sql,args=()):
        if sql=='SELECT id FROM sources WHERE id=?':barrier.wait(timeout=10);return None
        return original(sql,args)
    monkeypatch.setattr(db,'one',synchronize)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results=list(workers.map(lambda _:prepare(pid,[f['id']]),range(2)))
    assert sorted(r['created'] for r in results)==[0,1]
    source=original("SELECT id FROM sources WHERE file_id=? AND method='native_complete'",(f['id'],))
    assert original('SELECT count(*) n FROM source_fts WHERE source_id=?',(source['id'],))['n']==1


def test_complete_ocr_restores_engine_text_but_keeps_original_review_required(client):
    from app.rule_original_inputs import prepare
    from app.rule_source_context import requires_original_comparison
    pid=project(client);f=file(client,pid,'图片中的要求',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    text='参考文献至少20篇，其中英文文献至少5篇，不得省略引用出处。';sid=add_source(f,page,text[:15],'windows_ocr')
    loc={'kind':'windows_ocr','page':1,'asset_sha256':'a'*64,'char_start':0,'ocr_version':2,'origin':{'kind':'embedded_image'},'recognition':[{'text':text,'asset_sha256':'a'*64}]}
    db.execute('UPDATE sources SET locator=? WHERE id=?',(db.dumps(loc),sid))
    assert prepare(pid,[f['id']])['created']==1
    sources=rule_pipeline.source_scope(pid,[f['id']]);complete=next(s for s in sources if s['method']=='ocr_complete')
    assert complete['text']==text and sid in complete['_legacy_source_ids'] and requires_original_comparison(complete)
    from app.source_payload import outgoing
    assert outgoing(complete)['unverified_image_observation']
    assert 'recognition' not in db.dumps(outgoing(complete))


def test_missing_ocr_slices_are_not_silently_bridged(client):
    from app.rule_original_inputs import prepare
    pid=project(client);f=file(client,pid,'图片中的要求',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    for start,text in [(0,'第一段原文。'),(100,'中间缺失后的原文。')]:
        sid=add_source(f,page,text,'windows_ocr')
        db.execute('UPDATE sources SET locator=? WHERE id=?',(db.dumps({'kind':'windows_ocr','page':1,'asset_sha256':'a'*64,'char_start':start,'ocr_version':2,'origin':{'kind':'embedded_image'}}),sid))
    result=prepare(pid,[f['id']]);assert result['created']==0 and page in result['blocked_pages']


def test_summary_builds_missing_structure_before_reading_native_and_image_text(client):
    pid=project(client);f=file(client,pid,'页面标题',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    add_source(f,page,'图片补充：英文文献至少5篇。','windows_ocr')
    assert not db.one('SELECT * FROM knowledge_heads WHERE file_id=?',(f['id'],))
    _,pages,_=material_summary.source(f['id'])
    assert any('英文文献至少5篇' in p['text'] for p in pages)
    assert db.one('SELECT * FROM knowledge_heads WHERE file_id=?',(f['id'],))


def test_old_summary_leaf_quotes_can_be_recovered_without_forging_a_fresh_summary(client):
    from app.material_summary_recovery import recover
    pid=project(client);text='参考文献至少20篇，其中英文文献至少5篇。';f=file(client,pid,text,role='rules')
    point={'text':text,'quote':text,'pages':[1]}
    data={'overview':'旧总结','key_points':[point],'topics':[{'title':'引用','points':[point]}]}
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(f['id'],'old-source','old-provider',db.dumps(data),'old-model',None,db.now()))
    db.execute('INSERT INTO material_summary_parts VALUES(?,?,?,?)',(f['id'],'old-part',db.dumps(data),db.now()))
    result=recover(f['id']);assert result['point_count']==1 and result['new_model_requests']==0 and not result['summary_rewritten']
    original=db.one('SELECT * FROM material_summaries WHERE file_id=?',(f['id'],))
    assert original['input_hash']=='old-source' and original['provider_hash']=='old-provider'
    state=material_summary.status(f['id']);assert state['stale'] and state['source_point_recovery']['point_count']==1
    exported=client.get('/api/v1/files/'+f['id']+'/summary/markdown')
    assert '历史分段原文回查' in exported.text and '此总结已过期' in exported.text and text in exported.text


def test_unknown_legacy_request_is_not_hidden_by_an_already_prepared_parent(client):
    from app.rule_original_inputs import prepare
    from app.source_payload import source_hash
    pid=project(client);f=file(client,pid,'摘要必须说明方法，'+('限定条件，'*220)+'不得省略。',role='rules')
    old=rule_pipeline.source_scope(pid,[f['id']])[0];prepare(pid,[f['id']])
    db.execute('INSERT INTO rule_work_items(project_id,item_key,source_id,source_hash,part_start,part_end,version,state,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (pid,'late-unknown',old['id'],source_hash(old),0,len(old['text']),rule_pipeline.VERSION,'unresolved_remote',db.now()))
    sources=rule_pipeline.source_scope(pid,[f['id']])
    assert any(s['id']==old['id'] for s in sources) and all(s['method']!='native_complete' for s in sources)


def test_reconstructed_ocr_refresh_keeps_only_the_current_observation(client):
    from app.rule_original_inputs import prepare
    pid=project(client);f=file(client,pid,'页面标题',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    sid=add_source(f,page,'参考文献','windows_ocr')
    def update(text):
        db.execute('UPDATE sources SET locator=? WHERE id=?',(db.dumps({'kind':'windows_ocr','page':1,'asset_sha256':'a'*64,'char_start':0,'ocr_version':2,'origin':{'kind':'embedded_image'},'recognition':[{'text':text,'asset_sha256':'a'*64}]}),sid))
    update('参考文献至少20篇。');prepare(pid,[f['id']])
    update('参考文献至少30篇。');prepare(pid,[f['id']])
    complete=[s for s in rule_pipeline.source_scope(pid,[f['id']]) if s['method']=='ocr_complete']
    assert len(complete)==1 and complete[0]['text']=='参考文献至少30篇。'


def test_unchecked_ocr_cannot_be_promoted_by_a_text_model_decision(client):
    from app import ai_autopilot
    pid=project(client);f=file(client,pid,'页面标题',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    sid=add_source(f,page,'参考文献至少20篇。','windows_ocr');rid=db.uid()
    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,created_at) VALUES(?,?,?,?,?,?)',(rid,pid,sid,'参考文献至少20篇。','pending',db.now()))
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,));source=ai_autopilot.rule_source(rule)
    with pytest.raises(ValueError,match='原图文字'):
        ai_autopilot.apply_rule(pid,rule,source,{'purpose':'recommendation','quote':rule['statement'],'reason':'模型判断为建议','confidence':.99},rule['statement'],'task','run','synthetic')
    assert db.one('SELECT state FROM rules WHERE id=?',(rid,))['state']=='candidate'


def test_registered_grading_text_is_not_enabled_as_a_global_norm(client):
    from app import material_policy,rule_governance
    pid=project(client);f=file(client,pid,'参考文献至少20篇。',role='rules');source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],));rid=db.uid()
    material_policy.set_usages(pid,f['id'],{'usages':['writing_guidance','grading'],'source_kind':'grading_criteria','note':'原件是有等级条件的评分依据'})
    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,created_at) VALUES(?,?,?,?,?,?)',(rid,pid,source['id'],source['text'],'pending',db.now()))
    rule_governance.review_project(pid)
    assert db.one('SELECT state FROM rules WHERE id=?',(rid,))['state']=='reference_only'


def test_ninety_five_percent_target_is_not_full_completion():
    from app.ai_autopilot import fully_accounted
    value={'materials':{'total':100,'automatic_completed':99},'rules':{'total':100,'automatic_completed':100},'extraction':{'total':100,'automatic_completed':100,'coverage_complete':True}}
    assert not fully_accounted(value)
    value['materials']['automatic_completed']=100
    assert fully_accounted(value)


def test_changed_purpose_during_extraction_fences_the_old_response(client,monkeypatch):
    from app import tasks,material_policy
    pid=project(client);f=file(client,pid,'参考文献至少20篇。',role='rules')
    def model(task,system,user,manifest,**kwargs):
        material_policy.set_usages(pid,f['id'],{'usages':['writing_guidance','grading'],'source_kind':'grading_criteria','note':'运行期间核对为评分来源'})
        source=db.loads(user)['sources'][0]
        return {'text':db.dumps({'rules':[{'source_id':source['source_id'],'quote':'参考文献至少20篇。','statement':'参考文献至少20篇。','modality':'mandatory'}]})}
    monkeypatch.setattr(tasks,'model_call',model)
    task=tasks.enqueue(pid,'rules_ai',{'automatic':False,'file_ids':[f['id']],'source_limit':40})
    assert tasks.run_one(task['id'])
    saved=client.get('/api/v1/tasks/'+task['id']).json()
    assert saved['status']=='failed' and not db.rows('SELECT * FROM rules WHERE project_id=?',(pid,))


def test_unknown_whole_page_is_not_resent_as_its_old_component_windows(client):
    from app.rule_original_inputs import prepare
    from app.source_payload import source_hash
    pid=project(client);f=file(client,pid,'摘要必须说明方法，'+('限定条件，'*220)+'不得省略。',role='rules')
    prepare(pid,[f['id']]);parent=rule_pipeline.source_scope(pid,[f['id']])[0]
    db.execute('INSERT INTO rule_work_items(project_id,item_key,source_id,source_hash,part_start,part_end,version,state,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (pid,'parent-unknown',parent['id'],source_hash(parent),0,len(parent['text']),rule_pipeline.VERSION,'unresolved_remote',db.now()))
    sources=rule_pipeline.source_scope(pid,[f['id']])
    assert {s['id'] for s in sources}=={parent['id']}


def test_local_extraction_keeps_checked_visual_passages_and_short_format_values(client):
    from app import rules
    pid=project(client);f=file(client,pid,'页面标题',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    raw=add_source(f,page,'原识别错误文字','windows_ocr')
    corrected=add_source(f,page,'参考文献不得少于20篇。','assistant_visual_excerpt')
    db.set_setting('document_observation_supersessions',{raw:{'replacement_source_id':corrected,'reason':'verified_excerpt'}})
    f2=file(client,pid,'正文小四号',role='rules')
    result=rules.extract(pid)
    statements={r['statement'] for r in db.rows('SELECT statement FROM rules WHERE project_id=?',(pid,))}
    assert '参考文献不得少于20篇。' in statements and '正文小四号' in statements
    assert result['provider_calls']==0 and rules.extract(pid)['added']==0


def test_wrapped_chinese_directive_is_detected_without_rewriting_its_quote():
    from app.rule_extraction_coverage import classification_issue
    from app.rule_engine import infer
    raw='参考文献不\n少于\t20\n篇。'
    assert classification_issue(raw,'knowledge')
    assert infer(raw)['checker']=='reference_min' and infer(raw)['value']==20


def test_original_guidance_clues_survive_when_legacy_summaries_have_no_quotes(client):
    from app.material_summary_recovery import recover
    pid=project(client);f=file(client,pid,'参考文献至少20篇，其中英文文献至少5篇。',role='rules')
    result=recover(f['id'])
    assert result['point_count']==0 and result['guidance_clue_count']==1
    assert result['original_guidance_clues'][0]['quote']=='参考文献至少20篇，其中英文文献至少5篇。'
    assert result['original_guidance_clues'][0]['classification']=='pending'


def test_retired_candidates_do_not_silently_swallow_new_extraction(client):
    from app.rule_duplicates import source_duplicate
    pid=project(client);f=file(client,pid,'参考文献至少20篇。',role='rules');source=db.one('SELECT id FROM sources WHERE file_id=?',(f['id'],));rid=db.uid()
    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,created_at) VALUES(?,?,?,?,?,?)',(rid,pid,source['id'],'参考文献至少20篇。','pending',db.now()))
    assert source_duplicate(pid,source['id'],'参考文献至少20篇。')
    db.set_setting('retired_rule_ids:'+pid,[rid]);assert not source_duplicate(pid,source['id'],'参考文献至少20篇。')
    db.execute("UPDATE rules SET state='rejected' WHERE id=?",(rid,))
    assert source_duplicate(pid,source['id'],'参考文献至少20篇。')


def test_raw_clues_can_be_exported_without_creating_a_fake_overall_summary(client):
    from app.material_summary_recovery import recover
    pid=project(client);text='参考文献至少20篇。';f=file(client,pid,text,role='rules')
    recover(f['id'])
    response=client.get('/api/v1/files/'+f['id']+'/summary/markdown')
    assert response.status_code==200 and '尚未生成综合总结' in response.text and text in response.text
    assert not db.one('SELECT * FROM material_summaries WHERE file_id=?',(f['id'],))


def test_native_title_cannot_hide_an_unread_visual_page(client,monkeypatch):
    from app.material_visual_coverage import unread_pages
    from app import material_quality,rule_rebuild,tasks,provider
    pid=project(client);f=file(client,pid,'页面标题',role='rules');page=db.one('SELECT * FROM pages WHERE file_id=?',(f['id'],))
    db.execute('UPDATE pages SET has_visual=1 WHERE id=?',(page['id'],))
    quality=db.setting(material_quality.key(f['id']),{});quality['page_states'][page['id']]['ocr_state']='pending';material_quality.save(f['id'],quality)
    assert unread_pages(f['id'])[0]['page']==1
    _,pages,_=material_summary.source(f['id']);assert pages[0]['reading_gaps']
    values=rule_rebuild.document_units(pid,db.one('SELECT * FROM files WHERE id=?',(f['id'],)))
    assert any(u['locator'].get('original_gap') for u in values)
    task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':1});gap=next(u for u in values if u['locator'].get('original_gap'))
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('Gap notices must never be sent as original text'))
    batch={'file_id':f['id'],'target_unit_ids':[gap['id']],'units':[gap]}
    result=rule_rebuild.request_batch(task,task['id'],batch,values,provider.config(),task['id'])
    assert result['semantic_unresolved'] and result['items'][0]['purpose']=='uncertain'


def test_partial_summary_failure_preserves_readable_successful_parts(client,monkeypatch):
    from test_material_summary import configured
    from app import tasks,provider
    configured(monkeypatch);pid=project(client);a='摘要必须说明研究方法。';b='参考文献至少20篇。';f=file(client,pid,a+b,role='rules')
    db.set_setting('cooperation_policy',{'enabled':False})
    monkeypatch.setattr(material_summary,'bounded_page_chunks',lambda *args,**kwargs:[
        [{'page':1,'title':'规范','text':a,'char_start':0}],[{'page':1,'title':'规范','text':b,'char_start':len(a)}]])
    def model(task,system,user,manifest,**kwargs):
        quote=db.loads(user)['material_pages'][0]['text']
        if quote==b:raise provider.ProviderError('known failure before send',unknown=False)
        point={'text':quote,'quote':quote,'pages':[1]}
        return {'text':db.dumps({'overview':'分段结果','key_points':[point],'topics':[{'title':'原文','points':[point]}]})}
    monkeypatch.setattr(tasks,'model_call',model)
    task=tasks.enqueue(pid,'material_summary',{'file_id':f['id']});assert tasks.run_one(task['id'])
    state=material_summary.status(f['id'])
    assert state['summary'] is None and state['source_point_recovery']['point_count']==1
    assert state['source_point_recovery']['points'][0]['quote']==a


def test_image_reading_gaps_also_block_automatic_full_completion(client,monkeypatch):
    from test_ai_autopilot import seed
    from app import ai_autopilot,material_quality
    pid,f,_=seed(client,monkeypatch);page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    db.execute('UPDATE pages SET has_visual=1 WHERE id=?',(page,))
    quality=db.setting(material_quality.key(f['id']),{});quality['page_states'][page]['ocr_state']='pending';material_quality.save(f['id'],quality)
    report=ai_autopilot.report(pid)
    assert report['extraction']['unread_visual_pages']==1 and not report['extraction']['coverage_complete']
    assert not ai_autopilot.fully_accounted(report)


def test_wrapped_formal_requirement_retains_its_strength_and_bound(client):
    from app import rule_governance
    pid=project(client);text='参考文献必\n须不\n少于20\n篇。';f=file(client,pid,text,role='rules');source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],));rid=db.uid()
    db.set_setting('rule_source_policy:'+pid,{f['id']:'binding'})
    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,created_at) VALUES(?,?,?,?,?,?)',(rid,pid,source['id'],text,'pending',db.now()))
    rule_governance.review_project(pid)
    r=db.one('SELECT * FROM rules WHERE id=?',(rid,));assert r['modality']=='mandatory' and r['checker']=='reference_min' and db.loads(r['value'])==20


def test_incomplete_ocr_slices_remain_a_visual_reading_gap(client):
    from app.material_visual_coverage import unread_pages
    pid=project(client);f=file(client,pid,'图片标题',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    db.execute('UPDATE pages SET has_visual=1 WHERE id=?',(page,))
    for start,text in [(0,'第一段原文。'),(100,'有缺口的第二段。')]:
        sid=add_source(f,page,text,'windows_ocr')
        db.execute('UPDATE sources SET locator=? WHERE id=?',(db.dumps({'page':1,'asset_sha256':'a'*64,'char_start':start,'ocr_version':2}),sid))
    assert unread_pages(f['id']) and unread_pages(f['id'])[0]['page_id']==page
    from app import material_quality
    quality=db.setting(material_quality.key(f['id']),{})
    quality['page_states'][page]['ocr_state']='no_text';material_quality.save(f['id'],quality)
    assert unread_pages(f['id'])[0]['observation_issues']
    db.execute("UPDATE pages SET review_state='reviewed' WHERE id=?",(page,))
    assert not unread_pages(f['id'])


def test_direct_unverified_image_observation_requires_original_comparison(client):
    from app.rule_source_context import requires_original_comparison
    pid=project(client);f=file(client,pid,'原图观察',role='rules');page=db.one('SELECT id FROM pages WHERE file_id=?',(f['id'],))['id']
    sid=add_source(f,page,'正文至少10000字。','unverified_image_transcript')
    assert requires_original_comparison(db.one('SELECT * FROM sources WHERE id=?',(sid,)))


def test_same_original_history_can_be_relocated_without_copying_summary_or_adoption(client):
    from app.material_summary_recovery import recover
    old=project(client);pid=project(client);text='参考文献至少20篇，其中英文文献至少5篇。'
    donor=file(client,old,text,role='rules');target=file(client,pid,text,role='rules')
    point={'text':text,'quote':text,'pages':[1]};data={'overview':'旧项目总结','key_points':[point],'topics':[]}
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(donor['id'],'old-input','old-provider',db.dumps(data),'old-model',None,db.now()))
    result=recover(target['id'])
    assert result['point_count']==result['same_original_history_points']==1
    restored=result['points'][0];assert restored['historical_source']['file_id']==donor['id'] and restored['claim_review_required']
    assert not restored['historical_source']['approval_transferred'] and not result['semantic_review']
    assert not db.one('SELECT * FROM material_summaries WHERE file_id=?',(target['id'],))
    assert not db.rows('SELECT id FROM rules WHERE project_id=?',(pid,))
    exported=client.get('/api/v1/files/'+target['id']+'/summary/markdown')
    assert exported.status_code==200 and '采用结论未转移' in exported.text
    other=file(client,pid,text+'不同版本。',role='rules')
    assert recover(other['id'])['point_count']==0
    db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(target['id'],))
    assert recover(target['id'])['point_count']==0
