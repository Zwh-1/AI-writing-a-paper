import pytest
from test_workbench import client,project,file
from app import db,research_cards,knowledge_units,document_coverage
from app.literature_evidence import compile_document,assess

def test_invalid_field_keeps_original_navigation():
    cards,gaps=research_cards.extract({'research_cards':[{'kind':'method','page':1,'quote':'采用案例分析方法。','dimensions':{'method':'伪造的方法'}}]},[{'page':1,'text':'采用案例分析方法。'}])
    assert cards and gaps and cards[0]['dimensions']=={} and cards[0]['field_states']['method']=='invalid_original'
    assert cards[0]['semantic_support']=='not_checked'

def test_cross_page_conditions_keep_distinct_locations():
    cards,gaps=research_cards.extract({'research_cards':[{'kind':'result','page':2,'quote':'准确率达到90%。','conditions':[{'page':1,'quote':'仅在模拟环境中测试。'}],'dimensions':{'metric':'准确率','value':'90'}}]},[{'page':1,'text':'仅在模拟环境中测试。'},{'page':2,'text':'准确率达到90%。'}])
    assert not gaps and cards[0]['condition_ranges'][0]['page']==1

def test_missing_condition_never_becomes_unconditional_support():
    cards,gaps=research_cards.extract({'research_cards':[{'kind':'result','page':1,'quote':'准确率达到90%。','conditions':['未经提供的限定']}]},[{'page':1,'text':'准确率达到90%。'}])
    assert gaps and cards[0]['status']=='context_incomplete'

@pytest.mark.parametrize('claim,quote,expected',[('本系统准确率99%。','文献报告准确率90%。','unsupported'),('算法已经支持大规模部署。','未来计划支持大规模部署。','partial'),('准确率99%。','准确率90%。','unsupported'),('方法保护全部个人数据。','该方法不能保护非统计个人数据。','partial')])
def test_claim_scope_and_numeric_guards(claim,quote,expected):
    result=assess(claim,quote);assert result['support']==expected and result['automatic_acceptance_allowed'] is False

def test_source_records_capture_count_conflicts_and_support_zero_summary(client):
    pid=project(client);original=file(client,pid,'Dataset includes 72 ID cards and 32 passports. Evaluation uses 103 genuine ID documents. We propose an authentication method. Results improve validation accuracy. Only simulated users were evaluated.')
    record=compile_document(pid,original['id'])
    assert record['cards'] and any(c['field']=='documents' for c in record['conflicts'])
    cards=research_cards.current(pid,original['id']);assert cards and cards['items'] and cards['parse_id']==record['parse_id']

def test_automated_assessment_is_version_bound_and_not_human_approval(client):
    pid=project(client);original=file(client,pid,'实验仅在模拟数据上达到90%准确率。');parsed=knowledge_units.build(pid,original['id']);u=knowledge_units.get(pid,parsed['units'][0]['id'])
    response=client.post(f'/api/v1/projects/{pid}/evidence-knowledge/units/{u["id"]}/assess-claim',json={'claim':'本系统准确率99%。','quote':u['text'],'expected_hash':u['content_hash']})
    assert response.status_code==200,response.text
    assert response.json()['support']=='unsupported' and not response.json()['human_approval']
    assert db.one('select method from knowledge_claim_checks')['method']!='human'

def test_research_project_coverage_has_explicit_scope(client):
    pid=project(client);file(client,pid,'A research article.');file(client,pid,'A rule.','rules')
    assert document_coverage.project_report(pid)['file_count']==1
    assert document_coverage.project_report(pid,intent='guidance')['file_count']==1


def test_source_bound_ocr_recovers_bad_font_without_automatic_approval(client):
    from app import parsers,local_ocr,material_quality
    from test_literature_parse_contracts import original
    pid=project(client);f=original(pid,1)
    page=db.one('select * from pages where file_id=?',(f['id'],))
    text='Results: accuracy 90% under simulated conditions.';sid=db.uid()
    db.execute('insert into sources values(?,?,?,?,?,?,?,?,?)',(sid,f['id'],page['id'],db.dumps({'page':1,'asset_sha256':'fixture'}),text,text,'evidence','windows_ocr',0))
    quality=db.setting(material_quality.key(f['id']));quality['page_states'][page['id']].update(native_issues=['unreliable_character_mapping'],ocr_state='partial');material_quality.save(f['id'],quality)
    parsed=knowledge_units.build(pid,f['id']);before=compile_document(pid,f['id'])
    assert not any(c['origin']=='windows_ocr' for c in before['cards'])
    quality['page_states'][page['id']]['ocr_state']='complete';material_quality.save(f['id'],quality)
    record=compile_document(pid,f['id']);assert record['signature']!=before['signature']
    assert any(c['origin']=='windows_ocr' and c['quote']==text for c in record['cards'])
    assert all(c['semantic_support']=='not_checked' for c in record['cards'])


def test_chart_records_respect_ocr_unit_and_whole_page_exclusion(client):
    pid=project(client);f=file(client,pid,'We propose a method. Results improve accuracy.')
    page=db.one('select * from pages where file_id=?',(f['id'],));sid=db.uid();text='Chart observation value 7'
    loc={'page':1,'asset_sha256':'fixture','ocr_version':5,'char_start':0,'recognition':[{'chart_observations':[{'value':7,'value_raw':'7','unit':'byte'}]}]}
    db.execute('insert into sources values(?,?,?,?,?,?,?,?,?)',(sid,f['id'],page['id'],db.dumps(loc),text,text,'evidence','windows_ocr',0))
    parsed=knowledge_units.build(pid,f['id']);record=compile_document(pid,f['id'])
    assert len(record['chart_observations'])==1
    target=db.one("select id from knowledge_units where parse_id=? and origin='windows_ocr'",(parsed['id'],))
    db.execute("update knowledge_units set review_state='excluded' where id=?",(target['id'],))
    after=compile_document(pid,f['id']);assert not after['chart_observations'] and after['cards']
    db.execute("update pages set review_state='not_applicable' where id=?",(page['id'],))
    after=compile_document(pid,f['id']);assert not after['chart_observations'] and not after['cards']
