"""Correctness contracts for the complete rule lifecycle remediation."""
import json,zipfile
from copy import deepcopy
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from test_workbench import client,project,section,save,file
from app import db,rules,rule_engine as engine,rule_precedence,rule_workspace,rule_governance
from app import rule_rebuild,writing_rule_use,writing_retrieval,paper_format,source_payload
from app.rule_semantics import revision,compile_rule

def add(c,p,**changes):
    response=c.post(f'/api/v1/projects/{p}/rules',json={'statement':'论文必须说明真实研究方法。',**changes})
    assert response.status_code==200,response.text
    return response.json()

def executable(**changes):
    return {'id':'r','scope':'global','checker':'word_min','rule_key':'word_count','value':'10','statement':'全文总字数至少10字。',
            'conditions':{},'operations':'["generate"]','modality':'mandatory',**changes}

def evaluate(rule,sections,refs=(),cites=()):
    with patch.object(db,'one',return_value={'paper_type':'software_system','rule_package_id':'pkg'}),patch.object(db,'rows',return_value=list(cites)),patch('app.documents.current',side_effect=lambda s:{'id':'rev-'+s['id'],'text':s.get('text',''),'document':'{"type":"doc","content":[]}'}):
        return engine.evaluate(rule,'audit',sections,list(refs),'generate')

@pytest.mark.parametrize('expr',[{'all':[{'field':'language','op':'eq','value':'zh'}],'any':[{'field':'language','op':'eq','value':'en'}]}, {'field':'language','op':'eq'}, [], False, {'field':'language','op':'in','value':[]}, {'field':'language','op':'eq','value':None}])
def test_invalid_condition_structures_are_rejected(expr):
    with pytest.raises(HTTPException):engine.validate_condition(expr)

def test_missing_context_is_unknown_even_for_negative_conditions():
    from app.rule_conditions import state
    for op in ('eq','ne','in','not_in'):
        expr={'field':'language','op':op,'value':['en'] if op.endswith('in') else 'en'}
        assert state(expr,{}) is None
        assert engine.condition_matches(expr,{}) is False

def test_document_word_total_and_per_section_are_distinct():
    sections=[{'id':'s1','kind':'body','text':'一二三四五六'}, {'id':'s2','kind':'body','text':'七八九十甲乙'}]
    result=evaluate(executable(),sections)
    assert len(result)==1 and result[0]['result']=='pass'
    result=evaluate(executable(statement='每一章至少10字。'),sections)
    assert len(result)==2 and all(r['result']=='fail' for r in result)

def test_checker_respects_operations_and_chapter_aliases():
    result=evaluate(executable(checker='forbidden_terms',rule_key='forbidden_terms',value='["禁词"]',operations='["compress"]'),[{'id':'s','kind':'body','text':'包含禁词。'}])
    assert result[0]['result']=='not_applicable'
    result=evaluate(executable(checker='required_sections',value='["literature_review","testing"]'),[{'id':'s1','kind':'literature','title':'相关技术与研究现状'},{'id':'s2','kind':'results','title':'系统测试'}])
    assert result[0]['result']=='pass'

def test_chinese_script_languages_are_not_foreign():
    refs=[{'id':'b','metadata':json.dumps({'title':'中文论文','language':'zh-Hans'})}]
    result=evaluate(executable(checker='reference_foreign_ratio',value='0.5'),[{'id':'s','kind':'body','current_revision_id':'v'}],refs,[{'reference_id':'b'}])
    assert result[0]['result']=='fail'

def test_compatible_minima_and_disjoint_language_sets_do_not_conflict():
    a=executable(checker='reference_min',rule_key='reference_min',value='15')
    assert not rule_precedence.incompatible(a,{**a,'id':'b','value':'20'})
    a=executable(checker='format_value',rule_key='format:font',value='{"key":"font","expected":"宋体"}',conditions={'field':'language','op':'in','value':['zh']})
    b={**a,'id':'b','value':'{"key":"font","expected":"Arial"}','conditions':{'field':'language','op':'in','value':['en']}}
    assert not rule_precedence.incompatible(a,b)

def test_overlapping_global_local_impossible_constraints_block_publication(client):
    p=project(client)
    add(client,p,statement='每个适用章节最多10字。',checker='word_max',value=10)
    add(client,p,statement='摘要至少100字。',scope='abstract',checker='word_min',value=100)
    assert rules.conflicts(p,mandatory_only=True)
    with pytest.raises(HTTPException):rules.publish(p)

def test_conflict_choice_keeps_compatible_stricter_requirement(client):
    p=project(client);a=add(client,p,statement='正文至少100字。',checker='word_min',value=100)
    add(client,p,statement='正文至多50字。',checker='word_max',value=50)
    c=add(client,p,statement='正文至少200字。',checker='word_min',value=200)
    response=client.post(f'/api/v1/projects/{p}/rules/resolve-conflict',json={'rule_id':a['id']})
    assert response.status_code==200,response.text
    assert db.one('SELECT state FROM rules WHERE id=?',(c['id'],))['state']=='confirmed'

def test_unknown_scope_rejected_but_requirements_supported(client):
    p=project(client)
    assert client.post(f'/api/v1/projects/{p}/rules',json={'statement':'规则内容','scope':'intro_typo'}).status_code==422
    from app.rule_applicability import expression
    assert expression('requirements')['value']==['requirements']

def test_auto_review_does_not_merge_different_conditions_or_retired_rows(client):
    p=project(client)
    a=add(client,p,conditions={'field':'language','op':'eq','value':'zh'})
    add(client,p,conditions={'field':'language','op':'eq','value':'en'})
    assert rule_governance.review_project(p)['merged']==0
    db.set_setting('retired_rule_ids:'+p,[a['id']])
    assert rule_governance.review_project(p)['merged']==0
    result=client.get(f'/api/v1/projects/{p}/rule-execution')
    assert result.status_code==200
    assert a['id'] not in {r['id'] for r in result.json()['rules']}

def test_source_page_revocation_blocks_old_package(client):
    p=project(client);f=file(client,p,'摘要必须说明研究方法。',role='rules')
    source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
    add(client,p,statement='摘要必须说明研究方法。',source_id=source['id'],scope='abstract')
    pkg=rules.publish(p);package=db.one('SELECT * FROM rule_packages WHERE id=?',(pkg['id'],))
    db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(f['id'],))
    with pytest.raises(HTTPException):rules.applicable(package,{'id':'s','kind':'abstract','title':'摘要'},'generate')

def test_read_coverage_requires_a_disposition_for_every_unit():
    batch={'target_unit_ids':['u'],'units':[{'id':'u','text':'摘要必须包含研究方法、结果与关键词。'}]}
    with pytest.raises(ValueError):rule_rebuild.validate({'covered_unit_ids':['u'],'items':[]},batch)

def test_rebuild_preserves_source_linked_human_decision(client):
    p=project(client);f=file(client,p,'摘要必须说明研究方法。',role='rules');source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
    r=add(client,p,statement='摘要必须说明研究方法。',source_id=source['id'])
    result=rule_rebuild.adopt(p,'rebuild',[{'file_id':f['id'],'units':[{'id':'u','text':source['text'],'locator':{'page':1}}],'items':[{'unit_id':'u','purpose':'heading','quote':source['text'],'conditions':[],'reason':'测试分类结果','confidence':.99}]}],{'auto_publish':False})
    assert r['id'] not in db.setting('retired_rule_ids:'+p,[])
    assert r['id'] in result['retained_human_rule_ids']

def test_raw_rule_edit_requires_fresh_compare_and_swap(client):
    p=project(client);r=add(client,p)
    url='/api/v1/rules/'+r['id']
    assert client.request('PATCH',url,json={'statement':'缺少版本的修改。'}).status_code==428
    first=client.request('PATCH',url,json={'edit_revision':r['edit_revision'],'statement':'第一位编辑核对的新规则。'})
    assert first.status_code==200,first.text
    stale=client.request('PATCH',url,json={'edit_revision':r['edit_revision'],'statement':r['statement'],'scope':'abstract'})
    assert stale.status_code==409
    assert db.one('SELECT statement FROM rules WHERE id=?',(r['id'],))['statement']=='第一位编辑核对的新规则。'

def test_old_manual_finding_cannot_certify_new_document(client):
    from app import reviews
    p=project(client);r=add(client,p);rules.publish(p);s=section(client,p)
    assert save(client,s,'这是第一版正文。').status_code==200
    reviews.run(p)
    finding=db.one("SELECT * FROM findings WHERE rule_id=? AND section_id=? AND method='human'",(r['id'],s))
    assert save(client,s,'完全不同的新版本正文。',finding['revision_id']).status_code==200
    response=client.post('/api/v1/findings/'+finding['id']+'/review',json={'result':'pass','note':'旧版本页面核对通过'})
    assert response.status_code==409

def test_token_witness_and_unexplained_exemption_remain_unknown():
    apps=[{'id':'r','modality':'mandatory','scope':'global','target':'section','statement':'必须给出三个关键词。'}]
    for row in ({'status':'satisfied','paragraph_indices':[0],'quote':'本','reason':'已完成检查。'},{'status':'not_applicable','reason':'不适用'}):
        result,findings,complete=writing_rule_use.parse_reviews({'rule_reviews':[{'rule_id':'r',**row}]},apps,[{'text':'本文介绍了系统实现。'}])
        assert not complete and result[0]['status']=='unknown' and not findings

def test_valid_located_review_and_local_object_exemption_work():
    text='本系统使用关系数据库存储业务记录。'
    apps=[{'id':'r','modality':'mandatory','scope':'global','target':'section','statement':'说明实际存储方式。'}]
    row={'rule_id':'r','status':'satisfied','paragraph_indices':[0],'quote':text,'reason':'该原句明确说明关系数据库存储方式。'}
    assert writing_rule_use.parse_reviews({'rule_reviews':[row]},apps,[{'text':text}])[2]
    apps[0]['target']='table_layout'
    row={'rule_id':'r','status':'not_applicable','reason':'全文没有本条所针对的数据表对象。','applicability_evidence':{'target':'table_layout','observation_scope':'complete_candidate','reason':'候选仅有纯文字段落，没有任何数据表对象。'}}
    assert writing_rule_use.parse_reviews({'rule_reviews':[row]},apps,[{'text':text}])[2]

def test_format_scope_operations_and_mandatory_priority():
    r=executable(checker='manual',rule_key='',value='null',statement='论文正文内容使用黑体小四号。',operations='["compress"]')
    project={'paper_type':'software_system','rule_package_id':'pkg'}
    result=paper_format.resolve('p',package={'rules':db.dumps([r])},settings={},project=project)
    assert result['config']['font']=='宋体'
    r['operations']='["generate"]'
    result=paper_format.resolve('p',package={'rules':db.dumps([r])},settings={'font':'宋体'},project=project)
    assert result['config']['font']=='黑体' and result['configuration_overrides']

def test_source_context_and_locator_change_rule_fingerprint():
    from app.ai_autopilot import rule_signature
    r=executable(statement='摘要必须说明研究方法。');a={'id':'s','text':r['statement'],'method':'native','file_sha256':'h','file_id':'f','role':'rules','active':1,'egress':'selected_content','page_text':'正式要求','locator':'{}'}
    b={**a,'page_text':'错误示例','locator':'{"kind":"counterexample"}'}
    assert rule_signature(r,a,None,{})!=rule_signature(r,b,None,{})

def test_rule_search_and_read_keep_operation_scope_and_qualifiers(client,monkeypatch):
    from app import optimization,resource_refs
    p=project(client);s=section(client,p)
    a=add(client,p,statement='生成专用规则。',operations=['generate'])
    b=add(client,p,statement='压缩专用规则。',operations=['compress'])
    add(client,p,statement='摘要翻译专用建议。',scope='abstract',modality='recommended',operations=['translate'])
    pkg=rules.publish(p);monkeypatch.setattr(optimization,'enabled',lambda *a,**k:False)
    result=writing_retrieval.search(p,s,'规则',channels=['rules'],remote=False,operation='compress')
    ids={r.get('rule_id') for r in result['items']}
    assert b['id'] in ids and a['id'] not in ids
    ref=resource_refs.make(p,'rule_package',pkg['id'],remote=False)
    result=writing_retrieval.read(p,s,[{'source_ref':ref}],'规则',operation='generate',remote=False)
    assert {r['rule_id'] for r in result['constraints']}=={a['id']}
    assert result['constraints'][0]['rule_application']['modality']=='mandatory'

def test_strict_export_blocks_known_mandatory_failure(client,monkeypatch):
    from app import export_service
    import app.writing_agent.paper_review as paper_review
    p=project(client);s=section(client,p);add(client,p,statement='正文最多1字。',checker='word_max',value=1);rules.publish(p)
    assert save(client,s,'这份正文明显超过一个字。').status_code==200
    monkeypatch.setattr(paper_review,'export_report',lambda *a,**k:{'unresolved':[]})
    with pytest.raises(HTTPException) as error:export_service.prepare(p,{'mode':'strict'})
    assert error.value.detail['code']=='RULE_COMPLIANCE_BLOCKED'

def test_latex_export_compiles_page_rule_not_fixed_template(client):
    from app import research_delivery,config
    p=project(client);s=section(client,p)
    add(client,p,statement='页面使用A4，页边距上下2.5厘米、左右3厘米。',category='format');rules.publish(p)
    assert save(client,s,'实际正文内容。').status_code==200
    result=research_delivery.latex_project(p,{'mode':'draft'})
    with zipfile.ZipFile(config.DATA/'exports'/result['export_id']/'latex-project.zip') as archive:
        text=archive.read('main.tex').decode();capabilities=json.loads(archive.read('rule-capabilities.json'))
    assert 'left=30mm' in text and 'right=30mm' in text and r'\geometry{margin=25mm}' not in text
    assert capabilities['compiled'] is False

def test_summary_requires_source_and_falls_back_to_literal_original():
    from app.rule_skill_summaries import _validate
    raw=json.dumps({'guidance':[{'text':'摘要至少900字。','rule_ids':['r']}],'checks':[]})
    with pytest.raises(ValueError):_validate(raw,{'r'})
    result=_validate(raw,{'r'},[{'rule_id':'r','statement':'摘要应说明研究方法。'}])
    assert result['guidance'][0]['text']=='摘要应说明研究方法。'
    assert result['guidance'][0]['validation_method']=='original_fallback_unverified_paraphrase'

def test_literal_guide_available_without_paid_summary(client):
    from app import project_skill_bundles as bundles,skill_runtime,tasks
    p=project(client);r=add(client,p);rules.publish(p);s=section(client,p);bundles.enable(p)
    value=bundles.build(p)[0]
    assert value['manifest']['guidance_available'] and value['manifest']['guidance_kind']=='literal_original'
    assert value['manifest']['ai_summary_status']=='literal_fallback'
    task=tasks.enqueue(p,'write',{'section_id':s,'operation':'generate','base_revision_id':None})
    system,manifest=skill_runtime.enrich(task,'system','',{'stage':'draft','section_id':s})
    assert manifest['rule_guidance']['status']=='loaded' and manifest['rule_guidance']['resources']
    assert r['statement'] in system

def test_migration_keeps_raw_rule_and_old_package_and_is_idempotent(client):
    from app.rule_migration import preview,apply,restore
    p=project(client);r=add(client,p);old=rules.publish(p);before=db.one('SELECT * FROM rules WHERE id=?',(r['id'],))
    plan=preview(p);result=apply(p,plan['hash'])
    assert db.one('SELECT * FROM rules WHERE id=?',(r['id'],))==before
    assert db.one('SELECT id FROM rule_packages WHERE id=?',(old['id'],))
    assert result['package']['id']==old['id']
    assert restore(p,plan['hash'])['history_preserved']



def test_effective_docx_checks_find_direct_format_overrides(tmp_path):
    from docx import Document
    from docx.shared import Mm,Pt,RGBColor
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from app.export_checks import check_docx
    fmt={**paper_format.DEFAULT,'font_color':'000000'}
    doc=Document();s=doc.sections[0];s.page_width=Mm(210);s.page_height=Mm(297)
    for side in ('top','bottom','left','right'):setattr(s,side+'_margin',Mm(fmt['margin_'+side]))
    normal=doc.styles['Normal'];normal.font.name=fmt['latin_font'];normal.font.size=Pt(12)
    normal.element.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),fmt['font']);normal.paragraph_format.line_spacing=1.5
    ind=OxmlElement('w:ind');ind.set(qn('w:firstLineChars'),'200');normal.element.get_or_add_pPr().append(ind)
    para=doc.add_paragraph();run=para.add_run('错误的正文 wrong');run.font.size=Pt(40);run.font.name='Arial';run.font.color.rgb=RGBColor(255,0,0);para.paragraph_format.line_spacing=3
    path=tmp_path/'actual.docx';doc.save(path);report=check_docx(path,fmt)
    assert report['fail']>=3
    assert any(r['key']=='font_color' and r['result']=='fail' for r in report['effective_properties']['checks'])

def test_semantic_adoption_is_versioned_and_does_not_mutate_old_package(client):
    p=project(client);s=section(client,p);r=add(client,p);first=rules.publish(p)
    before=db.one('SELECT rules FROM rule_packages WHERE id=?',(first['id'],))['rules']
    response=client.put('/api/v1/rules/'+r['id']+'/semantics',json={'edit_revision':r['edit_revision'],'document_kind':'proposal','stages':['compose'],'reason':'原件明确属于开题报告，本次纠正文档用途。'})
    assert response.status_code==200,response.text
    assert rule_workspace.diagnostics(p)['dirty']
    second=rules.publish(p)
    assert db.one('SELECT rules FROM rule_packages WHERE id=?',(first['id'],))['rules']==before
    old=db.one('SELECT * FROM rule_packages WHERE id=?',(first['id'],));new=db.one('SELECT * FROM rule_packages WHERE id=?',(second['id'],))
    sec=db.one('SELECT * FROM sections WHERE id=?',(s,))
    assert rules.applicable(old,sec,'generate')
    assert not rules.applicable(new,sec,'generate')
    assert rules.applicable(new,sec,'generate',document_kind='proposal')

def test_literal_example_spans_never_become_normative_delivery():
    r=executable(id='r',checker='manual',statement='用一句话定义实际技术。 示例：本系统用于版权存证。\n说明本项目中的用途。',scope='methodology',state='machine_verified',modality='recommended',source_id='source')
    sem=compile_rule(r,{'text':r['statement'],'source_file':'课程课件'})
    from app.rule_semantics import effective
    row=effective(r,sem)
    assert row['original_statement']==r['statement']
    assert '版权存证' not in row['statement']
    assert all(r['statement'][o['source_span']['char_start']:o['source_span']['char_end']]==o['statement'] for o in sem['obligations'])

def test_source_authority_does_not_promote_whole_file(client):
    p=project(client);f=file(client,p,'论文必须说明方法。\n摘要建议说明结果。',role='rules')
    sources=db.rows('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    r=add(client,p,statement='论文必须说明方法。',source_id=sources[0]['id'])
    response=client.put('/api/v1/rules/'+r['id']+'/authority',json={'edit_revision':r['edit_revision'],'authority':'binding','reason':'已对照这条原件及正式适用范围确认。'})
    assert response.status_code==200,response.text
    assert db.setting('rule_source_policy:'+p,{})=={}
    assert rule_governance.authority(p,sources[0],rule=r)=='binding'
    assert rule_governance.authority(p,sources[0])=='course'
    assert db.one('SELECT modality FROM rules WHERE id=?',(r['id'],))['modality']=='mandatory'

def test_rebase_has_explicit_resolution_without_history_loss(client):
    p=project(client);f=file(client,p,'旧版原件明确要求。',role='rules');source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
    r=add(client,p,statement='旧版原件明确要求。',source_id=source['id'])
    rule_rebuild.adopt(p,'changed',[{'file_id':f['id'],'units':[{'id':'u','text':'新版原件的不同条文。','locator':{'page':1}}],'items':[{'unit_id':'u','purpose':'heading','quote':'新版原件的不同条文。','conditions':[],'reason':'保留完整原件导航','confidence':.99}]}],{'auto_publish':False})
    assert db.setting('rule_rebuild_overlays:'+p)['unresolved']
    response=client.post('/api/v1/rules/'+r['id']+'/rebase',json={'edit_revision':r['edit_revision'],'action':'retain_as_author','reason':'明确作为我新增的写作要求保留，不再冒充新版原件。'})
    assert response.status_code==200,response.text
    assert db.one('SELECT source_id FROM rules WHERE id=?',(r['id'],))['source_id'] is None
    assert not db.setting('rule_rebuild_overlays:'+p)['unresolved']
    assert db.one('SELECT id FROM sources WHERE id=?',(source['id'],))

def test_frozen_source_context_is_readable_after_page_changes(client):
    p=project(client);f=file(client,p,'摘要应说明方法。',role='rules');source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
    add(client,p,statement='摘要应说明方法。',source_id=source['id']);pkg=rules.publish(p)
    db.execute('UPDATE pages SET text=? WHERE file_id=?',('修改后的页面语境。',f['id']))
    response=client.get(f"/api/v1/projects/{p}/rule-packages/{pkg['id']}/source-context/{source['id']}")
    assert response.status_code==200,response.text
    assert response.json()['source']['text']=='摘要应说明方法。'
    assert response.json()['current_source_check_required']

def test_health_reports_preview_and_conditional_norms_honestly(client):
    p=project(client);add(client,p);rules.publish(p);section(client,p)
    response=client.get(f'/api/v1/projects/{p}/rules/health')
    assert response.status_code==200,response.text
    value=response.json();assert value['model_calls']==0 and value['preview_is_actual_model_delivery'] is False
    assert value['application_preview'][0]['polish']['content_rules']>0

def test_native_candidate_counters_do_not_turn_recommendations_into_blockers(client):
    from app.rule_candidate_checks import check
    from app import documents
    p=project(client);s=section(client,p);sec=db.one('SELECT * FROM sections WHERE id=?',(s,))
    r=add(client,p,statement='本节至少100字。',checker='word_min',value=100,modality='recommended');pkg=rules.publish(p)
    apps=writing_rule_use.for_context(rules.applicable(db.one('SELECT * FROM rule_packages WHERE id=?',(pkg['id'],)),sec,'generate'),include_statement=True)
    result=check(p,sec,documents.text_document('很短的正文。'),apps)
    assert result['passed'] and result['findings'][0]['severity']=='warning'

def test_keyword_bounds_and_section_order_are_executable():
    sec={'id':'s','kind':'abstract','text':'摘要正文。\n【关键词】区块链；学生档案；隐私保护'}
    result=evaluate(executable(checker='keyword_min',value='3',statement='关键词至少3个。'),[sec])
    assert result[0]['result']=='pass'
    result=evaluate(executable(checker='section_order',value='["requirements","system_design"]'),[{'id':'a','kind':'system_design','title':'系统设计'},{'id':'b','kind':'requirements','title':'需求分析'}])
    assert result[0]['result']=='fail'



def test_legacy_generated_default_migration_is_explicit_and_append_only(client):
    from app.rule_migration import preview,apply
    from app import rule_governance
    p=project(client);f=file(client,p,'论文必须说明实际研究方法。',role='rules')
    source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    db.execute("UPDATE sources SET method='document_rule_context',locator=? WHERE id=?",(db.dumps({'kind':'document_rule_context','extraction_origin':'pptx_slide'}),source['id']))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
    r=add(client,p,statement='论文必须说明实际研究方法。',source_id=source['id'],state='candidate',modality='pending',decision_note='按完整原件重新生成；规范依据完整。')
    old_ops=['generate','revise','expand','compress','translate']
    db.execute('UPDATE rules SET operations=? WHERE id=?',(db.dumps(old_ops),r['id']))
    rule_governance.review_project(p)
    assert db.one('SELECT state FROM rules WHERE id=?',(r['id'],))['state']=='machine_verified'
    first=rules.publish(p);before=db.one('SELECT rules FROM rule_packages WHERE id=?',(first['id'],))['rules']
    plan=preview(p);result=apply(p,plan['hash'])
    assert result['operation_updates'] and result['raw_statements_edited'] is False
    assert 'polish' in db.loads(db.one('SELECT operations FROM rules WHERE id=?',(r['id'],))['operations'])
    assert db.one('SELECT rules FROM rule_packages WHERE id=?',(first['id'],))['rules']==before
    decisions=db.rows('SELECT * FROM rule_decisions WHERE rule_id=? ORDER BY id',(r['id'],))
    assert len(decisions)>=2 and 'polish' not in db.loads(db.loads(decisions[0]['after_row'])['operations'])

def test_side_metadata_and_original_context_are_part_of_editor_cas(client):
    p=project(client);r=add(client,p)
    body={'edit_revision':r['edit_revision'],'stages':['compose'],'document_kind':'proposal','reason':'依据原件重新确定该条适用于开题材料。'}
    assert client.put('/api/v1/rules/'+r['id']+'/semantics',json=body).status_code==200
    assert client.put('/api/v1/rules/'+r['id']+'/semantics',json={**body,'document_kind':'graduation_thesis'}).status_code==409

def test_keyword_interval_conflicts_and_order_cycles_are_detected():
    from app.rule_constraints import incompatible
    assert incompatible(executable(checker='keyword_min',value='5'),executable(checker='keyword_max',value='3'))
    assert incompatible(executable(checker='section_order',value='["requirements","system_design"]'),executable(checker='section_order',value='["system_design","requirements"]'))



def test_short_precise_violation_is_not_confused_with_a_token_positive_witness():
    rows=[{'rule_id':'r','status':'violation','paragraph_indices':[0],'quote':'错误','reason':'该用词与给定条件不一致。'}]
    reviews,findings,complete=writing_rule_use.parse_reviews({'rule_reviews':rows},[{'id':'r','modality':'mandatory'}],[{'text':'这是明确的错误表述。'}])
    assert complete and findings[0]['severity']=='blocker'

def test_unknown_advisory_remains_visible_without_becoming_a_mandatory_gate():
    from app.writing_quality_stages import _parse_discourse_response
    raw=db.dumps({'coverage_complete':True,'findings':[],'rule_reviews':[{'rule_id':'r','status':'unknown','reason':'本建议的局部对象需要进一步来源核对。'}]})
    result=_parse_discourse_response(raw,[{'text':'当前候选段落。'}],[{'id':'r','modality':'recommended'}])
    assert result['coverage_complete'] and result['rule_coverage_complete'] is False and result['advisory_unknown']==1



def test_declared_child_scope_inherits_parent_without_repeating_chapter_budget(client):
    p=project(client)
    parent=client.post(f'/api/v1/projects/{p}/sections',json={'title':'系统设计','kind':'system_design'}).json()['id']
    child=client.post(f'/api/v1/projects/{p}/sections',json={'title':'数据库结构','kind':'body','parent_id':parent}).json()['id']
    r=add(client,p,scope='system_design',checker='word_min',value=100,statement='本章至少100字。');pkg=rules.publish(p)
    sec=db.one('SELECT * FROM sections WHERE id=?',(child,));package=db.one('SELECT * FROM rule_packages WHERE id=?',(pkg['id'],))
    chosen=rules.applicable(package,sec,'generate')
    assert chosen and chosen[0]['scope_anchor']['section_id']==parent
    apps=writing_rule_use.for_context(chosen,include_statement=True)
    assert apps[0]['target']=='document'
    from app import documents,reviews
    assert save(client,child,'实际设计内容。'*30).status_code==200
    report=reviews.run(p)
    rows=[f for f in report['findings'] if f['rule_id']==r['id']]
    assert len(rows)==1 and rows[0]['section_id']==parent and rows[0]['result']=='pass'



@pytest.mark.parametrize('text',['5、6、9同步要进行查重。6、9同步要进行aigc率检测。','提交前必须完整通读一遍，专门检查格式。','学生选题、学生提交任务书及开题报告、学生申请答辩。'])
def test_delivery_and_project_process_tasks_do_not_enter_prose_rules(text):
    sem=compile_rule(executable(checker='manual',statement=text,modality='recommended'))
    assert 'compose' not in sem['stages'] and sem['kind']=='workflow'


def test_native_docx_export_carries_frozen_rule_sources_and_final_hash(client):
    import hashlib
    from app import exports
    p=project(client);f=file(client,p,'摘要应说明方法。',role='rules')
    source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
    add(client,p,statement='摘要应说明方法。',source_id=source['id']);pkg=rules.publish(p)
    s=section(client,p);assert save(client,s,'论文讨论真实的研究方法与实现过程。').status_code==200
    result=exports.export_project(p,{'mode':'draft','pdf':False,'include_submission_copy':False})
    folder=exports.DATA/'exports'/result['export_id']
    assert (folder/'规则来源冻结快照.json').is_file()
    manifest=json.loads((folder/'版本清单.json').read_text(encoding='utf-8'))
    report=json.loads((folder/'检查报告.json').read_text(encoding='utf-8'))
    filename=db.one('SELECT filename FROM exports WHERE id=?',(result['export_id'],))['filename']
    final_hash=hashlib.sha256((folder/filename).read_bytes()).hexdigest()
    assert manifest['rule_package']['id']==pkg['id']
    assert report['docx_property_checks']['artifact_sha256']==final_hash
    assert manifest['artifact_hashes'][filename]==final_hash


def test_docx_object_checks_keep_keyword_labels_toc_titles_and_table_notes_distinct(tmp_path):
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE
    from docx.shared import Pt
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from app.rule_docx_checks import check
    doc=Document();toc=doc.add_paragraph('目录',style='TOC Heading');toc.runs[0].font.size=Pt(15)
    keywords=doc.add_paragraph();label=keywords.add_run('【关键词】');label.font.name='黑体';label._r.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),'黑体')
    terms=keywords.add_run('区块链；凭证');terms.font.name='楷体';terms._r.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),'楷体')
    style=doc.styles.add_style('Paper Table Note',WD_STYLE_TYPE.PARAGRAPH);style.base_style=doc.styles['Normal'];doc.add_paragraph('注：这里是表格注释。',style=style)
    field=doc.add_paragraph('系统设计　页码待更新');inst=OxmlElement('w:instrText');inst.text=r' TOC \o "1-3" ';field.add_run()._r.append(inst)
    path=tmp_path/'objects.docx';doc.save(path)
    result=check(path,{'first_line_chars':2,'component_styles':{'toc_title':{'font_size':15},'toc_3':{'font_size':12},'abstract_keywords':{'font':'黑体','label_only':True}}})
    assert result['fail']==0 and result['unknown']==1
    assert any(row['key']=='font' and row['result']=='pass' for row in result['checks'])
