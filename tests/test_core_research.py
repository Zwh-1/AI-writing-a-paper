"""Cross-workspace checks use original text and isolated project databases."""
from copy import deepcopy
from pathlib import Path
import pytest
from test_workbench import client, project, section, file, manual_package
from app import db, security, research_cards as cards, material_summary as summary
from app import knowledge_units as units, writing_retrieval as retrieval, rules, rule_precedence


def card(quote='采用案例分析方法。', kind='method', **extra):
    return {'kind':kind,'page':1,'quote':quote,'conditions':[], 'dimensions':{'method':'案例分析'},**extra}


def stored(pid, original, values):
    fid=original['id'];fingerprint=summary.source(fid)[2]
    extracted,gaps=cards.extract({'research_cards':values},[{'page':1,'text':db.one('SELECT text FROM pages WHERE file_id=?',(fid,))['text']}])
    assert not gaps
    data={'research_cards':cards.envelope(extracted,fingerprint,file_id=fid)}
    db.execute('INSERT OR REPLACE INTO material_summaries VALUES(?,?,?,?,?,?,?)',
        (fid,fingerprint,summary.configuration_hash(summary.config()),db.dumps(data),'fixture',None,db.now()))
    return data


def test_literal_cards_preserve_unicode_offsets_and_conditions():
    text='🧪只适用于单用户。采用案例分析方法。'
    values,gaps=cards.extract({'research_cards':[card(conditions=['只适用于单用户。'])]},[{'page':1,'text':text,'char_start':500}])
    assert not gaps and len(values)==1
    item=values[0]
    assert item['start_cp']==500+text.index('采用')
    assert item['end_cp']-item['start_cp']==len(item['quote'])
    assert item['condition_ranges'][0]['start_cp']==501
    assert item['semantic_support']=='not_checked'


@pytest.mark.parametrize('value',[
    card(page=True),card(page=2),card(quote='并未提供的原文。'),
    card(conditions=['不存在的适用条件']),card(dimensions={'method':'模型猜测'}),
    card(quote='采用案例分析方法。采用案例分析方法。'),card(kind='verified_fact'),
])
def test_card_extraction_rejects_fabricated_or_unprovided_content(value):
    result,gaps=cards.extract({'research_cards':[value]},[{'page':1,'text':'采用案例分析方法。'}])
    assert gaps
    if result:
        assert result[0]['quote']=='采用案例分析方法。'
        assert result[0]['status'] in ('context_incomplete','field_review_required')
        assert result[0]['semantic_support']=='not_checked'
        assert '模型猜测' not in result[0]['dimensions'].values()


def test_ambiguous_card_is_not_assigned_to_an_arbitrary_range():
    result,gaps=cards.extract({'research_cards':[card()]},[{'page':1,'text':'采用案例分析方法。采用案例分析方法。'}])
    assert not result and gaps


def test_pdf_card_line_wrapping_keeps_original_text_offsets_and_dimensions():
    text = '🧪Only for\nsmall samples. We use neural\nnetworks for detection.'
    item = card('We use neural networks for detection.', conditions=['Only for small samples.'],
                dimensions={'method': 'neural networks'})
    values, gaps = cards.extract({'research_cards': [item]}, [{'page': 1, 'text': text, 'char_start': 700}])
    assert not gaps and len(values) == 1
    value = values[0]
    assert value['quote'] == 'We use neural\nnetworks for detection.'
    assert text[value['start_cp'] - 700:value['end_cp'] - 700] == value['quote']
    assert value['conditions'] == ['Only for\nsmall samples.']
    assert value['condition_ranges'] == [{'page':1,'start_cp': 701, 'text': 'Only for\nsmall samples.'}]
    assert value['dimensions']['method'] == 'neural\nnetworks'


def test_card_whitespace_variants_are_ambiguous_across_supplied_segments():
    item = card('We use neural networks.', dimensions={})
    segments = [{'page': 1, 'text': 'We use neural networks.'},
                {'page': 1, 'text': 'We use neural\nnetworks.'}]
    values, gaps = cards.extract({'research_cards': [item]}, segments)
    assert not values and gaps
    values, gaps = cards.extract({'research_cards': [item]}, [{'page': 1, 'text': '\n'.join(p['text'] for p in segments)}])
    assert not values and gaps


def test_pdf_card_matching_does_not_join_across_omitted_characters():
    item = card('We use neural networks.', dimensions={})
    values, gaps = cards.extract({'research_cards': [item]}, [{'page': 1, 'text': 'We use neural and convolutional networks.'}])
    assert not values and gaps


def test_card_dimensions_cannot_join_separate_quote_and_condition():
    item = card('We use neural', conditions=['networks are excluded.'], dimensions={'method':'neural networks'})
    values, gaps = cards.extract({'research_cards': [item]}, [{'page':1,'text':'We use neural methods. Elsewhere, networks are excluded.'}])
    assert values and gaps and 'method' not in values[0]['dimensions']
    assert values[0]['status']=='field_review_required'


def test_matrix_tracks_source_versions_purpose_and_permission(client):
    pid=project(client);original=file(client,pid,'采用案例分析方法。')
    stored(pid,original,[card()])
    guidance=file(client,pid,'采用案例分析方法。仅供课堂练习。',role='example')
    stored(pid,guidance,[card()])
    result=cards.matrix(pid)
    assert [r['file_id'] for r in result['items']]==[original['id']]
    assert result['items'][0]['card_count']==1
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    assert cards.matrix(pid,remote=True)['items']==[]
    db.execute('UPDATE pages SET text=? WHERE file_id=?',('原文已修改。',original['id']))
    assert cards.matrix(pid)['items'][0]['status']=='needs_extraction'
    assert not db.rows('SELECT * FROM generation_runs')


def test_cards_are_bound_to_file_and_version(client):
    pid=project(client);a=file(client,pid,'采用案例分析方法。A');b=file(client,pid,'采用案例分析方法。B')
    first=stored(pid,a,[card()]);second=stored(pid,b,[card()])
    assert first['research_cards']['items'][0]['id']!=second['research_cards']['items'][0]['id']


def test_bundle_cards_require_read_original_and_survive_only_when_supplied(client):
    pid=project(client);sid=section(client,pid);original=file(client,pid,'采用案例分析方法。只适用于单用户。')
    parsed=units.build(pid,original['id']);stored(pid,original,[card(conditions=['只适用于单用户。'])])
    from app.resource_refs import make
    bundle=retrieval.read(pid,sid,[make(pid,'unit',parsed['units'][0]['id'])],'案例分析')
    assert bundle['research_brief']['cards']
    assert retrieval.for_model(bundle)['research_brief']['questions']
    reduced=retrieval.restrict(bundle,{})
    assert reduced['research_brief']['cards']==[]
    assert all(q['status']=='needs_original_reading' for q in reduced['research_brief']['questions'])
    assert retrieval.validate(pid,reduced)


def test_cards_never_promote_guidance_into_primary_evidence(client):
    pid=project(client);sid=section(client,pid);original=file(client,pid,'采用案例分析方法。',role='example')
    stored(pid,original,[card()])
    from app.resource_refs import make
    bundle=retrieval.read(pid,sid,[make(pid,'source',db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))['id'])],'案例分析')
    assert bundle['guidance'] and not bundle['research_brief']['cards']


def test_matrix_comparison_cannot_rank_missing_or_different_studies(client):
    pid=project(client)
    for suffix in ('甲','乙'):
        original=file(client,pid,'采用案例分析方法。准确率90%，仅供模拟测试。'+suffix)
        stored(pid,original,[card('准确率90%，仅供模拟测试。','result',dimensions={'metric':'准确率','value':'90','unit':'%'})])
    result=cards.matrix(pid)
    assert result['comparisons'][0]['status']=='not_directly_comparable'
    assert 'dataset' in result['comparisons'][0]['missing_dimensions']
    assert result['comparisons'][0]['automatic_ranking_allowed'] is False


def add_rule(client,pid,original,value):
    source=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))
    result=client.post(f'/api/v1/projects/{pid}/rules',json={'statement':f'参考文献至少{value}篇','source_id':source['id'],
        'checker':'reference_min','rule_key':'reference_min','value':value,'modality':'mandatory'})
    assert result.status_code==200,result.text
    db.execute("UPDATE rules SET state='confirmed' WHERE id=?",(result.json()['id'],))
    return db.one('SELECT * FROM rules WHERE id=?',(result.json()['id'],))


def ranked_policy(pid,a,b):
    return rule_precedence.save(pid,{'revision':0,'priorities':[
        {'file_id':a['id'],'priority':90,'reason':'本年度学校正式要求'},
        {'file_id':b['id'],'priority':30,'reason':'历史教学参考要求'}]})


def test_explicit_source_precedence_changes_publication_not_original_rules(client):
    pid=project(client);a=file(client,pid,'全篇字数100至120字。',role='rules');b=file(client,pid,'全篇字数150至200字。',role='rules')
    ra=add_range_rule(client,pid,a,100,120);rb=add_range_rule(client,pid,b,150,200)
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id IN (?,?)",(a['id'],b['id']))
    assert rules.conflicts(pid,True)
    result=ranked_policy(pid,a,b)
    assert result['resolutions'][0]['rule_id']==rb['id']
    assert not rules.conflicts(pid,True)
    published=rules.publish(pid);snapshot=db.loads(db.one('SELECT rules FROM rule_packages WHERE id=?',(published['id'],))['rules'])
    assert [r['id'] for r in snapshot]==[ra['id']]
    assert snapshot[0]['source_precedence']['overrides'][0]['rule_id']==rb['id']
    assert db.one('SELECT state FROM rules WHERE id=?',(rb['id'],))['state']=='confirmed'
    rule_precedence.save(pid,{'revision':1,'priorities':[]})
    assert rules.conflicts(pid,True)
    from app.rule_workspace import diagnostics
    assert diagnostics(pid)['dirty']
    assert len(db.loads(db.one('SELECT rules FROM rule_packages WHERE id=?',(published['id'],))['rules']))==1


def test_priority_ties_manual_rules_and_different_conditions_remain_unresolved(client):
    pid=project(client);a=file(client,pid,'全篇字数100至120字。',role='rules');b=file(client,pid,'全篇字数150至200字。',role='rules')
    ra=add_range_rule(client,pid,a,100,120);rb=add_range_rule(client,pid,b,150,200)
    ranked_policy(pid,a,b)
    ra['conditions']={'field':'paper_type','op':'eq','value':'本科'}
    kept,decisions=rule_precedence.resolve(pid,[ra,rb])
    assert len(kept)==2 and not decisions
    ra.pop('conditions');ra['source_id']=None
    assert len(rule_precedence.resolve(pid,[ra,rb])[0])==2
    ra['source_id']=db.one('SELECT id FROM sources WHERE file_id=?',(a['id'],))['id'];ra['state']='candidate'
    assert len(rule_precedence.resolve(pid,[ra,rb])[0])==2
    ra['state']='confirmed'
    rule_precedence.save(pid,{'revision':1,'priorities':[
        {'file_id':a['id'],'priority':30,'reason':'来源级别相同待裁决'},
        {'file_id':b['id'],'priority':30,'reason':'来源级别相同待裁决'}]})
    assert len(rule_precedence.resolve(pid,[ra,rb])[0])==2
    assert rules.conflicts(pid,True)


def test_priority_does_not_discard_requirements_outside_overlapping_operations(client):
    pid=project(client);a=file(client,pid,'参考文献至少20篇。',role='rules');b=file(client,pid,'参考文献至少10篇。',role='rules')
    ra=add_rule(client,pid,a,20);rb=add_rule(client,pid,b,10);ranked_policy(pid,a,b)
    ra['operations']=db.dumps(['generate']);rb['operations']=db.dumps(['generate','revise'])
    kept,decisions=rule_precedence.resolve(pid,[ra,rb])
    assert len(kept)==2 and not decisions


def test_policy_rejects_stale_edit_and_cross_project_source(client):
    pid=project(client);other=project(client);a=file(client,other,'其他规则',role='rules')
    base=f'/api/v1/projects/{pid}/core-research/rule-precedence'
    response=client.put(base,json={'revision':0,'priorities':[{'file_id':a['id'],'priority':90,'reason':'跨项目来源无效'}]})
    assert response.status_code==422
    assert client.put(base,json={'revision':0,'priorities':[]}).status_code==200
    assert client.put(base,json={'revision':0,'priorities':[]}).status_code==409


def test_readiness_and_prepare_are_project_scoped_and_local(client,monkeypatch):
    from app import model_install
    monkeypatch.setattr(model_install,'status',lambda *a,**k:{'ready':False})
    pid=project(client);sid=section(client,pid);other=project(client);wrong=section(client,other)
    base=f'/api/v1/projects/{pid}/core-research'
    data=client.get(base+'/readiness').json()
    assert data['runtime']['research_depth']=='standard' and data['suggested_generation_order']==[sid]
    assert data['sections'][0]['questions']
    assert client.post(base+'/prepare',json={'section_id':wrong}).status_code==404
    assert client.get(f'/api/v2/projects/{pid}/core-research/matrix').status_code==200
    assert not db.rows('SELECT * FROM generation_runs')
    db.execute('UPDATE sections SET dependencies=? WHERE id=?',(db.dumps([sid]),sid))
    data=client.get(base+'/readiness').json()
    assert data['gaps'] and data['suggested_generation_order']==[]


def test_summary_model_cards_flow_into_matrix_and_cache_without_a_second_call(client,monkeypatch):
    from app import tasks
    from test_material_summary import configured,value
    configured(monkeypatch);pid=project(client);original=file(client,pid,'采用案例分析方法。只适用于单用户。')
    calls=[]
    def respond(task,system,user,manifest,**kwargs):
        calls.append(user)
        return {'text':db.dumps({**value(),'research_cards':[card(conditions=['只适用于单用户。'])]})}
    monkeypatch.setattr(tasks,'model_call',respond)
    task=tasks.enqueue(pid,'material_summary',{'file_id':original['id']})
    summary.generate(task,{'file_id':original['id']})
    assert cards.matrix(pid)['items'][0]['card_count']==1
    db.execute('DELETE FROM material_summaries WHERE file_id=?',(original['id'],))
    summary.generate(task,{'file_id':original['id']})
    assert len(calls)==1 and cards.matrix(pid)['items'][0]['card_count']==1


def test_literature_card_is_limited_to_actual_original_group(client,monkeypatch):
    from app import tasks,literature_refresh as refresh
    pid=project(client);original=file(client,pid,'采用案例分析方法。\n\n只适用于单用户。')
    security.save_key('synthetic-summary-key',summary.PROFILE)
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:{'text':db.dumps({
        'overview':'仅支持当前原文范围。','key_points':[{'text':'案例分析方法。','pages':[1],'quote':'采用案例分析方法。'}],
        'topics':[{'title':'方法','points':[{'text':'案例分析。','pages':[1],'quote':'采用案例分析方法。'}]}],
        'research_cards':[card()]})})
    task=tasks.enqueue(pid,'literature_refresh',{'generation_id':db.uid()})
    # The whole-document text contains the quote, but this request does not.
    value=refresh.request(task,task['id'],'group-test',original['id'],'test',
        {'original_pages':[{'page':1,'text':'只适用于单用户。','char_start':10}]},
        {1},{1:'采用案例分析方法。只适用于单用户。'},summary.config(),'bounded')
    assert value['_research_cards']==[] and value['_card_gaps']


def test_complete_archive_preserves_cards_and_explicit_source_policy(client):
    from app import knowledge_transfer
    pid=project(client);original=file(client,pid,'采用案例分析方法。')
    stored(pid,original,[card()])
    a=file(client,pid,'参考文献至少20篇。',role='rules');b=file(client,pid,'参考文献至少10篇。',role='rules')
    ranked_policy(pid,a,b)
    artifact=knowledge_transfer.export(pid)
    manifest,tables=knowledge_transfer.validate(Path(artifact['path']).read_bytes())
    assert manifest['settings']['rule_source_precedence:'+pid]['priorities']==rule_precedence.policy(pid)['priorities']
    restored=db.loads(tables['material_summaries'][0]['data'])
    assert restored['research_cards']['schema']==cards.VERSION and restored['research_cards']['items']


def test_summary_notes_cannot_become_original_research_cards(client,monkeypatch):
    from app import tasks
    from test_material_summary import configured,value
    configured(monkeypatch);pid=project(client);original=file(client,pid,'本页原文只有研究问题。')
    db.execute('UPDATE pages SET notes=? WHERE file_id=?',('采用案例分析方法。',original['id']))
    monkeypatch.setattr(tasks,'model_call',lambda *args,**kwargs:{'text':db.dumps({**value(),'research_cards':[card()]})})
    task=tasks.enqueue(pid,'material_summary',{'file_id':original['id']})
    summary.generate(task,{'file_id':original['id']})
    result=summary.status(original['id'])['summary']['research_cards']
    assert not result['items'] and result['gaps']


def test_cross_generation_unknown_literature_call_is_never_automatically_resent(client,monkeypatch):
    from app import tasks,literature_refresh as refresh,provider
    pid=project(client);original=file(client,pid,'采用案例分析方法。')
    cfg=summary.config();content={'original_pages':[{'page':1,'text':'采用案例分析方法。','char_start':0}]}
    key=refresh.digest([refresh.METHOD,cards.VERSION,original['id'],summary.configuration_hash(cfg),content])
    prior=tasks.enqueue(pid,'literature_refresh',{'generation_id':'old'})
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
        (db.uid(),prior['id'],pid,'outcome_unknown',cfg['model'],'openai',db.dumps({'literature_content_key':key}),db.now()))
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('unknown request must not be resent'))
    new=tasks.enqueue(pid,'literature_refresh',{'generation_id':'new','force_refresh':True})
    with pytest.raises(provider.ProviderError) as error:
        refresh.request(new,new['id'],'new',original['id'],'test',content,{1},{1:'采用案例分析方法。'},cfg,'read')
    assert error.value.unknown


def add_range_rule(client,pid,original,minimum,maximum):
    source=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))
    response=client.post(f'/api/v1/projects/{pid}/rules',json={'statement':f'全篇字数{minimum}至{maximum}字。','source_id':source['id'],'checker':'word_range','rule_key':'word_range','value':{'min':minimum,'max':maximum},'modality':'mandatory'})
    assert response.status_code==200,response.text
    db.execute("UPDATE rules SET state='confirmed' WHERE id=?",(response.json()['id'],))
    return db.one('SELECT * FROM rules WHERE id=?',(response.json()['id'],))
