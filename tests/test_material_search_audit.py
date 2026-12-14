"""User-facing search must respect its scope, ranking and failure contract."""
import pytest
from app import db, parsers, retrieval, model_install
from test_workbench import client, project, file, section


def search(client, pid, **body):
    return client.post(f'/api/v1/projects/{pid}/search', json={'query':'模块维护','kind':'all', **body})


def test_original_search_respects_selected_files_before_limit(client):
    pid=project(client)
    selected=file(client,pid,'模块维护是指定资料的内容。')
    file(client,pid,'模块维护 模块维护 模块维护。',role='rules')
    response=search(client,pid,file_ids=[selected['id']],limit=1)
    assert response.status_code==200,response.text
    assert {hit['file_id'] for hit in response.json()}=={selected['id']}


def test_explicit_empty_scope_never_expands_to_whole_project(client):
    pid=project(client);file(client,pid)
    response=search(client,pid,file_ids=[])
    assert response.status_code==200 and response.json()==[]


def test_foreign_file_scope_is_rejected(client):
    pid=project(client);other=project(client,'其他项目');foreign=file(client,other)
    assert search(client,pid,file_ids=[foreign['id']]).status_code==404


@pytest.mark.parametrize('body',[{'query':None},{'query':[]},{'query':' '},{'query':'x'*5001},
    {'limit':False},{'limit':'oops'},{'limit':0},{'kind':'unknown'},{'file_ids':'bad'}, {'include_inactive':'yes'}])
def test_bad_search_arguments_return_422(client,body):
    pid=project(client)
    response=search(client,pid,**body)
    assert response.status_code==422,response.text


def test_disabled_originals_require_explicit_opt_in(client):
    pid=project(client);original=file(client,pid)
    client.patch('/api/v1/files/'+original['id'],json={'active':False})
    assert search(client,pid).json()==[]
    result=search(client,pid,include_inactive=True)
    assert result.status_code==200 and result.json()[0]['file_id']==original['id']


def test_semantic_failure_falls_back_to_keyword_results(client,monkeypatch):
    pid=project(client);original=file(client,pid)
    db.set_setting('retrieval:'+pid,{'enabled':True})
    def unavailable(*args,**kwargs):raise ValueError('local model unavailable')
    monkeypatch.setattr(retrieval,'hybrid',unavailable)
    response=search(client,pid)
    assert response.status_code==200,response.text
    assert response.json()[0]['file_id']==original['id']


def test_excluded_pages_do_not_appear_in_all_original_search(client):
    pid=project(client);original=file(client,pid)
    db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(original['id'],))
    assert search(client,pid).json()==[]


def test_multi_concept_match_precedes_repeated_partial_match(client):
    pid=project(client)
    expected=file(client,pid,'签名验证用于登录认证。')
    file(client,pid,'签名验证。'*60)
    result=search(client,pid,query='签名验证 登录认证').json()
    assert result and result[0]['file_id']==expected['id']


def test_literature_empty_scope_does_not_search_project(client,monkeypatch):
    from app import knowledge_service
    pid=project(client);file(client,pid)
    monkeypatch.setattr(model_install,'status',lambda name:{'ready':False})
    assert knowledge_service.search(pid,'模块维护',file_ids=[])['items']==[]


def test_writing_selected_file_is_scoped_before_recall_limit(client,monkeypatch):
    from app import writing_retrieval
    pid=project(client);sid=section(client,pid)
    selected=file(client,pid,'模块维护对应当前选择的资料。')
    seen=[]
    def lookup(pid,query,limit,**kwargs):
        seen.append(kwargs.get('file_ids'))
        return {'items':[],'warnings':[]}
    monkeypatch.setattr('app.knowledge_service.search',lookup)
    from app.resource_refs import make
    writing_retrieval.search(pid,sid,'模块维护',channels=['literature'],
        source_refs=[make(pid,'file',selected['id'])])
    assert seen==[[selected['id']]]


def test_empty_translation_alias_does_not_expand_unrelated_queries(client):
    pid=project(client);file(client,pid,'签名验证仅供测试。')
    db.execute('INSERT INTO terms(id,project_id,zh,en) VALUES(?,?,?,?)',(db.uid(),pid,'签名验证',''))
    assert search(client,pid,query='absentKeywordXYZ').json()==[]


def test_writing_preview_shows_late_match(client):
    from app.writing_retrieval import _preview
    text='无关背景。'*100+'需要核对的模块维护约束。'
    hit=_preview('project',{'id':'source','type':'source'},'测试',text,'literature',False,query='模块维护')
    assert '模块维护' in hit['preview_text']


def test_hybrid_explicit_empty_scope_never_loads_model(client,monkeypatch):
    pid=project(client);file(client,pid)
    monkeypatch.setattr(retrieval,'query_embedding',lambda *a:pytest.fail('empty scope must not load models'))
    assert retrieval.hybrid(pid,'模块维护',file_ids=[])['items']==[]


def test_registered_visual_transcription_is_searchable_and_idempotent(client):
    from app import security, exception_repair
    pid=project(client);original=file(client,pid,'不包含目标词的原页。',role='rules')
    sha=security.put_blob(b'synthetic image for source registration')
    db.execute('UPDATE pages SET images=? WHERE file_id=?',(db.dumps([{'sha256':sha}]),original['id']))
    for _ in range(2):
        exception_repair.register_visual_units(pid,sha,[{'text':'跨流转录独特词保留完整约束。'}])
    results=parsers.keyword_search(pid,'跨流转录独特词',kind='all')
    assert any(hit['method']=='visual_transcription' for hit in results)
    ids=[hit['id'] for hit in results if hit['method']=='visual_transcription']
    assert len(ids)==len(set(ids))==1


def test_natural_question_does_not_recall_only_grammatical_overlap(client):
    pid=project(client);file(client,pid,'这里的内容是完全无关的资料。')
    assert search(client,pid,query='未知术语XYZ的要求是什么？').json()==[]


def test_search_terms_keep_late_entity_in_long_question(client):
    pid=project(client);expected=file(client,pid,'独特实体ZZOnlyLate必须准确定位。')
    query=' '.join('unrelatedword'+str(i) for i in range(50))+' 独特实体ZZOnlyLate'
    results=search(client,pid,query=query).json()
    assert results and results[0]['file_id']==expected['id']


def test_evidence_search_filters_review_state_before_ranking(client,monkeypatch):
    from app import knowledge_units,knowledge_service
    pid=project(client);original=file(client,pid,'状态检索甲。\n\n状态检索乙。')
    knowledge_units.build(pid,original['id'])
    rows=db.rows('SELECT u.id FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id WHERE p.file_id=? ORDER BY u.ordinal',(original['id'],))
    assert len(rows)>=2
    db.execute("UPDATE knowledge_units SET review_state='reviewed' WHERE id=?",(rows[0]['id'],))
    monkeypatch.setattr(model_install,'status',lambda name:{'ready':False})
    result=knowledge_service.search(pid,'状态检索',state='reviewed')
    assert result['items'] and {r['knowledge_unit_id'] for r in result['items']}=={rows[0]['id']}


def test_whole_page_hit_maps_to_matching_unit_and_matching_text(client,monkeypatch):
    from app import knowledge_units,knowledge_service
    pid=project(client);original=file(client,pid,'模块维护适用于单用户。\n\n签名验证用于登录认证。')
    knowledge_units.build(pid,original['id'])
    monkeypatch.setattr(model_install,'status',lambda name:{'ready':False})
    result=knowledge_service.search(pid,'签名验证')
    assert result['items']
    for hit in result['items']:
        uid=hit.get('knowledge_unit_id')
        if uid:
            unit=knowledge_units.get(pid,uid)
            assert '签名验证' in unit['text']
            assert hit['text']==unit['text']


@pytest.mark.parametrize('kind',['source','unit'])
def test_ranked_writing_retains_explicit_paragraph_handles(client,monkeypatch,kind):
    from app import knowledge_units,writing_retrieval,resource_refs,optimization
    pid=project(client);sid=section(client,pid)
    original=file(client,pid,'明确选定的作者原文约束。')
    parsed=knowledge_units.build(pid,original['id'])
    identity=(db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))['id']
              if kind=='source' else parsed['units'][0]['id'])
    monkeypatch.setattr(model_install,'status',lambda name:{'ready':False})
    monkeypatch.setattr(optimization,'enabled',lambda key:key=='retrieval')
    result=writing_retrieval.search(pid,sid,'不匹配的检索词XYZ',channels=['literature'],
        source_refs=[resource_refs.make(pid,kind,identity)])
    assert result['items'] and result['items'][0]['source_ref']['id']==identity


def test_legacy_vector_namespace_requires_verified_identical_model_files(monkeypatch):
    import hashlib,json
    manifest={'files':{'model.onnx':'abc','tokenizer.json':'def'}}
    status={'ready':True,'fingerprint':'new-receipt','verified_on_disk':True,'manifest':manifest}
    monkeypatch.setattr(model_install,'status',lambda name:status)
    legacy=hashlib.sha256(json.dumps(manifest['files'],sort_keys=True).encode()).hexdigest()[:20]
    assert retrieval.compatible_model_keys('local-model')==[
        'local-model:new-receipt:v2-metadata','local-model:'+legacy+':v2-metadata']
    status['verified_on_disk']=False
    assert retrieval.compatible_model_keys('local-model')==['local-model:new-receipt:v2-metadata']
    status['verified_on_disk']=True;manifest['files']['model.onnx']='changed-content'
    assert 'local-model:'+legacy+':v2-metadata' not in retrieval.compatible_model_keys('local-model')


def test_legacy_identical_vectors_work_without_reembedding_or_duplicate_hits(client,monkeypatch):
    import hashlib,json
    from test_reference_knowledge import fake_neural
    fake_neural(monkeypatch)
    pid=project(client);original=file(client,pid,'credential identity current source')
    retrieval.build_index(pid)
    files={'model.onnx':'verified-weight-hash'}
    legacy=hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()[:20]
    legacy_key=retrieval.DEFAULT_MODEL+':'+legacy+':v2-metadata'
    current_key=retrieval.DEFAULT_MODEL+':current-receipt:v2-metadata'
    db.execute('UPDATE neural_vectors SET model=?',(legacy_key,))
    monkeypatch.setattr(model_install,'status',lambda name:{'ready':True,'fingerprint':'current-receipt','verified_on_disk':True,'manifest':{'files':files}})
    monkeypatch.setattr(retrieval,'model_instance',lambda *a,**kw:None)
    assert retrieval.build_index(pid)['indexed']==0
    result=retrieval.hybrid(pid,'credential identity','all',force=True)
    assert result['pipeline']['dense']['indexed']==1
    db.execute('INSERT INTO neural_vectors SELECT source_id,?,text_hash,dimension,vector,created_at FROM neural_vectors WHERE model=?',(current_key,legacy_key))
    repeated=retrieval.hybrid(pid,'credential identity','all',force=True)
    assert repeated['pipeline']['dense']['indexed']==1 and len(repeated['items'])==1


def test_legacy_unit_vectors_remain_searchable_and_incremental(client,monkeypatch):
    import hashlib,json
    from app import knowledge_units,knowledge_service
    from test_reference_knowledge import fake_neural
    fake_neural(monkeypatch)
    pid=project(client);original=file(client,pid,'credential identity original unit')
    knowledge_units.build(pid,original['id'])
    assert knowledge_service.index_units(pid)['indexed']>0
    files={'model.onnx':'verified-unit-weight'}
    old=hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()[:20]
    db.execute('UPDATE knowledge_unit_vectors SET model=?',(retrieval.DEFAULT_MODEL+':'+old+':v2-metadata',))
    monkeypatch.setattr(model_install,'status',lambda name:{'ready':True,'fingerprint':'current-unit-receipt','verified_on_disk':True,'manifest':{'files':files}})
    assert knowledge_service.index_units(pid)['indexed']==0
    result=knowledge_service.search(pid,'credential identity')
    assert result['unit_pipeline']['dense']['status']=='completed'
    assert result['items'][0]['knowledge_unit_id']
    overview=knowledge_units.overview(pid)
    assert overview['indexed_windows']==overview['search_windows']>0
