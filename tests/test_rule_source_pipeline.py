"""Real source contracts: profiles, objects, coverage, import fences and search."""
import json,io,zipfile,hashlib
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project,file,section,save
from app import db,rules,security
from app.rule_semantics import compile_rule,VERSION
from app.rule_document_profiles import profile,list_dependencies,digest
from app.rule_obligation_inventory import inventory,coverage,split_unit

def row(text,**kw):return {'id':'r','source_id':'s','statement':text,'scope':'global','category':'content','modality':'recommended','state':'machine_verified','checker':'manual','operations':'["generate","polish"]',**kw}

def test_v38_frozen_semantics_do_not_recompile_when_host_upgrades():
 old={'schema':'rules.semantic.v1','document_kind':'graduation_thesis','stages':['compose'],'target':'section'}
 assert compile_rule(row('其他内容',semantics=old))==old
 assert compile_rule(row('其他内容',semantics=old),force=True)['schema']==VERSION

@pytest.mark.parametrize('name,expected',[('实训3：文献整理与文献综述结构设计.pptx','literature_assignment'),('实训4：开题报告文献调研与论证-endnote.pptx','tool_tutorial'),('文献检索与利用C-第4章 开题报告与文献调研范1.pptx','proposal'),('文献检索与利用C-实训二：论文关键词分析与检索策略构建-2.pptx','retrieval_assignment'),('智评综合等级划分说明.pdf','assessment_rubric')])
def test_document_delivery_profiles_are_inherited(name,expected):
 assert compile_rule(row('需要有真实依据。'),{'source_file':name})['document_kind']==expected

def test_real_research_workflow_does_not_become_abstract_keywords():
 value=compile_rule(row('明确检索关键词，选择权威数据库，建立文献阅读清单。'),{'source_file':'文献综述流程.pptx'})
 assert value['kind']=='workflow' and value['stages']==['research'] and value['target']=='search_keywords'

def test_heading_numbering_is_formatting_not_topic_selection():
 value=compile_rule(row('现在我们统一是阿拉伯数字（空格）标题名'),{'source_file':'研究方法.pptx'})
 assert value['target']=='heading_numbering' and 'format' in value['stages'] and 'project_setup' not in value['stages']

def test_irrelevant_long_context_cannot_resolve_deictic_list():
 value=compile_rule(row('记住这四个层次，一层不能少。'),{'text':'其他无关长文本。'*100})
 assert value['requires_source_review'] and value['kind']=='unresolved_context'

def test_actual_four_members_are_source_anchored():
 ctx='背景\n交代场景\n\n问题\n说明不足\n\n技术\n说明方向\n\n目的\n说明综述目的'
 value=compile_rule(row('记住这四个层次，一层不能少。'),{'page_text':ctx,'source_file':'实训3：文献整理与文献综述结构设计.pptx'})
 assert not value['requires_source_review'] and len(value['context_dependencies'][0]['members'])==4
 assert value['document_kind']=='literature_assignment'

def test_missing_second_obligation_is_not_coverage_complete():
 text='文中表格必须采用三线表。正文引用必须使用右上标方括号。'
 assert not coverage(text,[{'quote':'文中表格必须采用三线表。'}])['complete']
 assert coverage(text,[{'quote':text,'purpose':'uncertain'}])['complete']
 from app.rule_rebuild import validate
 unit={'id':'u','text':text,'origin':'pptx_slide','locator':{'page':1}}
 result={'covered_unit_ids':['u'],'needs_context':[],'items':[{'unit_id':'u','quote':'文中表格必须采用三线表。','purpose':'recommendation','scope':'global','conditions':[],'reason':'第一条格式需要保留。'}]}
 with pytest.raises(ValueError,match='义务覆盖不完整'):validate(result,{'target_unit_ids':['u'],'units':[unit]})

def test_large_unit_split_is_lossless_and_parent_bound():
 unit={'id':'u','hash':'original','text':('必须保留完整句子。\n\n'*800),'locator':{'page':8}}
 children=split_unit(unit,200)
 assert len(children)>1 and ''.join(c['text'] for c in children)==unit['text']
 assert all(c['parent_unit_id']=='u' and len(c['text'])<=200 for c in children)

def test_approximate_ratios_remain_anomaly_not_precise_check():
 ctx='34%\n29%\n29%\n17%\n比例仅供参考，可根据实际内容微调。'
 value=compile_rule(row('总字数350字左右。'),{'page_text':ctx})
 assert value['source_anomalies'][0]['observed']==109 and 'compiled_check' not in value

@pytest.mark.parametrize('text,target',[('【关键词】标签使用小四号黑体。','keyword_label'),('关键词词条使用楷体，以中文分号分隔。','keyword_terms'),('表序和表题位于表格上方，使用宋体小五号，行距22pt。','table_caption'),('表头应重复，并标注续表。','continued_table')])
def test_layout_objects_are_not_conflated(text,target):assert compile_rule(row(text),{'text':text})['target']==target

def test_local_search_prioritizes_original_and_collapses_observations(client):
 from app.rule_source_search import search
 p=project(client);original=file(client,p,'中文摘要约300至400字，英文摘要约300个实词。',role='rules')
 derived=file(client,p,'中文摘要约300至400字，英文摘要约300个实词。更多旧整理说明。',role='rules')
 db.execute('UPDATE files SET name=? WHERE id=?',('重读整理_摘要.md',derived['id']))
 source=db.one('SELECT * FROM sources WHERE file_id=?',(original['id'],));sid=db.uid()
 db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,source['file_id'],source['page_id'],source['locator'],source['text'],source['normalized'],source['kind'],'document_rule_context',0))
 from app.parsers import tokens
 db.execute('INSERT INTO source_fts VALUES(?,?)',(sid,tokens(source['text'])))
 hits=search(p,'中文摘要 英文摘要 实词',10)
 assert hits[0]['file_id']==original['id']
 assert len([x for x in hits if x['file_id']==original['id']])==1 and hits[0]['evidence_cluster']['observation_count']==2

def test_search_explicit_boolean_and_withdrawal(client):
 from app.rule_source_search import search
 p=project(client);a=file(client,p,'论文图表需要三线表。',role='rules');file(client,p,'论文图表需要三线表，另有参考样例。',role='rules')
 hits=search(p,'图表 AND 三线表 NOT 参考',10)
 assert hits and all('参考' not in x['text'] for x in hits)
 db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(a['id'],))
 assert not search(p,'图表 AND 三线表 NOT 参考',10)

def audit(p,f,text):
 return {'schema':'source-grounded-rule-audit.v1','project_id':p,'rules':[{'id':'F1','statement':text,'nature':'guidance','chapter_kinds':['global'],
 'source':{'origin':'native','file_sha256':f['sha256'],'page':1},'document_kind':'graduation_thesis'}]}

def test_import_is_previewed_candidate_only_and_idempotent(client):
 p=project(client);f=file(client,p,'论文必须报告真实测试结果。',role='rules');package=audit(p,f,'论文必须报告真实测试结果。')
 preview=client.post(f'/api/v1/projects/{p}/rules/audit-import/preview',json={'package':package});assert preview.status_code==200,preview.text
 before=db.rows('SELECT * FROM rules WHERE project_id=?',(p,))
 assert client.post(f'/api/v1/projects/{p}/rules/audit-import/apply',json={'package':package,'expected_hash':'old'}).status_code==409
 assert db.rows('SELECT * FROM rules WHERE project_id=?',(p,))==before
 response=client.post(f'/api/v1/projects/{p}/rules/audit-import/apply',json={'package':package,'expected_hash':preview.json()['hash']});assert response.status_code==200,response.text
 value=response.json();r=db.one('SELECT * FROM rules WHERE id=?',(value['created_rule_ids'][0],))
 assert r['state']=='candidate' and r['modality']=='pending' and not db.one('SELECT rule_package_id FROM projects WHERE id=?',(p,))['rule_package_id']
 repeat=client.post(f'/api/v1/projects/{p}/rules/audit-import/apply',json={'package':package,'expected_hash':preview.json()['hash']})
 assert repeat.json()['idempotent_replay'] and not db.rows('SELECT * FROM generation_runs')

def test_import_rejects_forged_quote_and_foreign_original(client):
 p=project(client);f=file(client,p,'真实原件内容。',role='rules');body=audit(p,f,'伪造不存在的要求。')
 assert client.post(f'/api/v1/projects/{p}/rules/audit-import/preview',json={'package':body}).status_code==422
 other=project(client);foreign=audit(other,f,'真实原件内容。')
 assert client.post(f'/api/v1/projects/{other}/rules/audit-import/preview',json={'package':foreign}).status_code==409

def test_profile_review_requires_cas_and_never_promotes_authority(client):
 p=project(client);f=file(client,p,'课程文档内容。',role='rules');url=f'/api/v1/projects/{p}/files/{f["id"]}/rule-profile'
 w=client.get(f'/api/v1/projects/{p}/rules/source-workspace').json();revision=w['files'][0]['profile_revision']
 body={'expected_revision':revision,'document_kind':'proposal','identity_status':'reviewed_scope','reason':'已对照原件确认这里只适用于开题。'}
 assert client.put(url,json=body).status_code==200
 assert client.put(url,json=body).status_code==409
 value=client.get(f'/api/v1/projects/{p}/rules/source-workspace').json()['files'][0]['profile']
 assert value['document_kind']=='proposal' and value['authority']=='course'


def test_boolean_lesson_does_not_parse_not_as_a_negative_filter():
 from app.rule_source_search import query_spec
 spec=query_spec('AND OR NOT 布尔检索 同义词')
 assert spec['operator_lesson'] and not spec['excluded'] and not spec['required_groups']


def test_same_import_preserves_multiple_interpretations_without_duplicate_rules(client):
 p=project(client);f=file(client,p,'论文必须报告实际结果。',role='rules');package=audit(p,f,'论文必须报告实际结果。')
 second=deepcopy(package['rules'][0]);second['id']='F2';second['target_component']='result';package['rules'].append(second)
 plan=client.post(f'/api/v1/projects/{p}/rules/audit-import/preview',json={'package':package}).json()
 assert plan['new_candidates']==1
 r=client.post(f'/api/v1/projects/{p}/rules/audit-import/apply',json={'package':package,'expected_hash':plan['hash']}).json()
 assert len(r['created_rule_ids'])==1
 value=db.setting('rule_audit_interpretation:'+p+':'+r['created_rule_ids'][0])
 assert len(value['all_proposals'])==2


def test_rendered_chapter_pages_are_not_character_estimates():
 from app.rule_rendered_checks import count_pages
 sections=[{'id':'a','title':'第四章 系统设计','kind':'system_design'},{'id':'b','title':'第五章 系统实现','kind':'implementation'}]
 texts=['目录\n4 系统设计 .... 1','4 系统设计\n正文','下一页正文','下一页正文','下一页正文','5 系统实现\n正文']
 assert count_pages(texts,sections)['a']['count']==4
 assert count_pages(['4 系统设计\n重复','4 系统设计\n重复','5 系统实现'],sections)=={}
 from app.rule_engine import infer
 assert infer('设计章节必须可写满4页以上。','system_design')['checker']=='rendered_page_min'


def test_distinct_keywords_and_caption_survive_final_native_export(client):
 from app import exports
 p=project(client)
 for statement,scope in [('【关键词】标签使用小四号黑体加方括号。','abstract'),('关键词词条使用小四号楷体，以中文分号分隔。','abstract'),('表序和表题位于表格上方，居中对齐，字体为宋体小五号，行间距为22pt。','global')]:
  assert client.post(f'/api/v1/projects/{p}/rules',json={'statement':statement,'scope':scope,'category':'format','modality':'mandatory','state':'confirmed'}).status_code==200
 rules.publish(p)
 a=client.post(f'/api/v1/projects/{p}/sections',json={'title':'摘要','kind':'abstract'}).json()['id']
 assert save(client,a,'【关键词】区块链；凭证').status_code==200
 b=section(client,p)
 doc={'type':'doc','content':[{'type':'paragraph','content':[{'type':'text','text':'表格之前的说明。'}]},{'type':'table','attrs':{'caption':'数据结构'},'content':[{'type':'tableRow','content':[{'type':'tableHeader','content':[{'type':'paragraph','content':[{'type':'text','text':'字段'}]}]}]},{'type':'tableRow','content':[{'type':'tableCell','content':[{'type':'paragraph','content':[{'type':'text','text':'编号'}]}]}]}]}]}
 assert client.put(f'/api/v1/sections/{b}/content',json={'document':doc,'base_revision_id':None}).status_code==200
 value=exports.export_project(p,{'mode':'draft','pdf':False,'include_submission_copy':False})
 report=json.loads((exports.DATA/'exports'/value['export_id']/'检查报告.json').read_text(encoding='utf-8'))
 assert report['effective_component_styles']['table_caption']['font_size']==9
 assert report['effective_component_styles']['table_caption']['line_spacing_points']==22
 assert report['effective_component_styles']['abstract_keyword_terms']['font']=='楷体'
 assert report['docx_property_checks']['effective_properties']['fail']==0


def test_image_excerpt_verification_keeps_adoption_and_page_coverage_separate(client):
 from app.rule_semantics import revision
 p=project(client);f=file(client,p,'原图所在页面。',role='rules');sha=security.put_blob(b'original image bytes');page=db.one('SELECT * FROM pages WHERE file_id=?',(f['id'],))
 db.execute('UPDATE pages SET images=? WHERE id=?',(db.dumps([{'sha256':sha}]),page['id']))
 package={'schema':'source-grounded-rule-audit.v1','project_id':p,'rules':[{'id':'I1','statement':'表格必须采用三线表。','nature':'guidance','chapter_kinds':['global'],'source':{'origin':'image','file_sha256':f['sha256'],'page':1,'image_sha256':sha}}]}
 plan=client.post(f'/api/v1/projects/{p}/rules/audit-import/preview',json={'package':package}).json()
 imported=client.post(f'/api/v1/projects/{p}/rules/audit-import/apply',json={'package':package,'expected_hash':plan['hash']}).json();rid=imported['created_rule_ids'][0];rule=db.one('SELECT * FROM rules WHERE id=?',(rid,));old=rule['source_id']
 body={'edit_revision':revision(rule),'image_sha256':sha,'quote':rule['statement'],'original_compared':True,'reason':'逐字对照这张原图确认此段转录准确。'}
 response=client.post(f'/api/v1/rules/{rid}/verify-original',json=body);assert response.status_code==200,response.text
 current=db.one('SELECT * FROM rules WHERE id=?',(rid,));source=db.one('SELECT * FROM sources WHERE id=?',(current['source_id'],))
 assert current['state']=='candidate' and current['modality']=='pending' and source['method']=='manual' and source['verified']==1
 assert current['source_id']!=old and db.one('SELECT id FROM sources WHERE id=?',(old,))
 assert not response.json()['whole_image_verified'] and db.one('SELECT review_state FROM pages WHERE id=?',(page['id'],))['review_state']==page['review_state']
 assert client.post(f'/api/v1/rules/{rid}/verify-original',json=body).status_code==409

def test_profile_change_invalidates_editor_and_marks_package_dirty(client):
 from app.rule_semantics import revision
 from app.rule_workspace import diagnostics
 p=project(client);f=file(client,p,'引言必须说明研究背景。',role='rules')
 source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],));db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
 rid=client.post(f'/api/v1/projects/{p}/rules',json={'statement':source['text'],'source_id':source['id'],'state':'confirmed','modality':'recommended'}).json()['id']
 package=rules.publish(p);rule=db.one('SELECT * FROM rules WHERE id=?',(rid,));before=revision(rule)
 db.execute('UPDATE files SET name=? WHERE id=?',('实训3：文献整理与文献综述结构设计.pptx',f['id']))
 assert revision(rule)!=before and diagnostics(p)['dirty']
 assert db.loads(db.one('SELECT rules FROM rule_packages WHERE id=?',(package['id'],))['rules'])[0]['semantics']['document_kind']=='graduation_thesis'


def test_explicit_context_binding_is_delivered_and_revoked_after_page_change(client):
 from app.rule_semantics import revision,source_contexts,source_issue
 from app.writing_rule_use import application
 p=project(client);f=file(client,p,'每一段话都要服务于这条主线。',role='rules');g=file(client,p,'背景连接现实问题，说明技术选择，最后阐明研究目的。',role='rules')
 for original in (f,g):db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(original['id'],))
 a=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],));b=db.one('SELECT * FROM sources WHERE file_id=?',(g['id'],))
 rid=client.post(f'/api/v1/projects/{p}/rules',json={'statement':a['text'],'source_id':a['id'],'state':'confirmed','modality':'recommended','scope':'introduction'}).json()['id'];rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
 body={'edit_revision':revision(rule),'document_kind':'graduation_thesis','stages':['compose','review','plan'],'reason':'对照原件明确这里的主线是背景、问题、技术与研究目的。','context_bindings':[{'source_id':b['id'],'quote':b['text']}]}
 response=client.put(f'/api/v1/rules/{rid}/semantics',json=body);assert response.status_code==200,response.text
 package=rules.publish(p);frozen=db.loads(db.one('SELECT rules FROM rule_packages WHERE id=?',(package['id'],))['rules'])[0]
 assert frozen['semantics']['kind']=='constraint' and application(frozen,include_statement=True)['bound_contexts'][0]['quote']==b['text']
 contexts=source_contexts(p,[frozen]);assert source_issue(frozen,contexts[frozen['source_id']]) is None
 db.execute("UPDATE pages SET review_state='not_applicable' WHERE id=?",(b['page_id'],))
 assert source_issue(frozen,source_contexts(p,[frozen])[frozen['source_id']])
 from app.writing_agent.impact import check_manifest
 assert check_manifest(p,{'rule_package_id':package['id']})


def test_compound_reference_counts_are_checked_as_independent_obligations():
 from unittest.mock import patch
 from app.rule_semantics import effective
 from app.rule_engine import evaluate
 text='参考文献不少于20篇，其中至少2篇外文文献。'
 r=row(text,modality='mandatory',scope='reference',conditions={});sem=compile_rule(r,{'source_file':'论文规范.pptx'})
 assert {x['checker'] for x in sem['compiled_checks']}=={'reference_min','reference_foreign_min'}
 refs=[{'id':str(i),'metadata':json.dumps({'title':'文献'+str(i),'language':'zh'})} for i in range(20)]
 with patch.object(db,'one',return_value={'paper_type':'software_system'}),patch.object(db,'rows',return_value=[]):
  found=evaluate(effective(r,sem),'synthetic',[],refs)
 assert len(found)==1 and found[0]['result']=='fail' and len(found[0]['evidence']['obligations'])==2


def test_explicit_proposal_requirement_beats_a_generic_course_file_profile():
 sem=compile_rule(row('开题报告的每个部分都需要文献支撑。'),{'source_file':'文献与毕业论文写作概述.pptx'})
 assert sem['document_kind']=='proposal' and sem['target']=='proposal'

def test_migration_applies_only_operation_ids_shown_by_preview(client,monkeypatch):
 from app import rule_migration
 p=project(client);client.post(f'/api/v1/projects/{p}/rules',json={'statement':'开题报告的每个部分都需要文献支撑。','state':'confirmed','modality':'recommended'})
 rules.publish(p);calls=[]
 monkeypatch.setattr(rule_migration,'migrate_default_operations',lambda pid,allowed_rule_ids=None:calls.append(allowed_rule_ids) or [])
 plan=rule_migration.preview(p);rule_migration.apply(p,plan['hash'])
 assert calls==[set()]


def test_obligation_inventory_also_covers_the_actual_coursewording_xu_shuoming():
 text='每个函数需说明输入参数与返回值。事件机制需说明触发条件。'
 proof=coverage(text,[{'quote':'每个函数需说明输入参数与返回值。'}])
 assert not proof['complete'] and proof['candidate_count']==2


@pytest.mark.parametrize('query,yes,no',[('甲 AND (乙 OR 丙) NOT 丁','甲与丙','甲与丙丁'),('甲 OR 乙 AND 丙','仅甲','只有乙'),('"AND OR NOT" AND 规则','AND OR NOT是规则','AND OR是规则')])
def test_grouped_boolean_search_keeps_precedence_and_quoted_operator_literals(query,yes,no):
 from app.rule_query import parse,matches
 node=parse(query);assert matches(node,yes) and not matches(node,no)

def test_negative_document_kind_does_not_select_the_excluded_kind():
 from app.rule_source_search import query_spec
 assert query_spec('毕业论文 NOT 开题报告')['document_kind']=='graduation_thesis'
 assert query_spec('"filetype:pdf"')['filetypes']==[]


def test_guidance_semantic_pool_finds_nonlexical_original_with_scope(client,monkeypatch):
 from app import retrieval,model_install
 from app.rule_source_search import search
 p=project(client);native=file(client,p,'摘要分成目的、方法、结果和结论。',role='rules')
 other=file(client,p,'普通文献内容。',role='research')
 source=db.one('SELECT s.*,p.page_number,p.review_state FROM sources s LEFT JOIN pages p ON p.id=s.page_id WHERE s.file_id=?',(native['id'],))
 calls=[]
 monkeypatch.setattr(retrieval,'config',lambda pid:{'enabled':True,'model':'installed-local'})
 monkeypatch.setattr(model_install,'status',lambda model:{'ready':True})
 def hybrid(pid,query,kind,limit,**options):
  calls.append((pid,query,kind,options))
  return {'items':[source],'pipeline':{'dense':{'status':'completed'}},'warnings':[]}
 monkeypatch.setattr(retrieval,'hybrid',hybrid)
 hits=search(p,'结构层次',10,rules_only=True)
 assert len(hits)==1 and hits[0]['file_id']==native['id']
 assert calls[0][2]=='all' and calls[0][3]['file_ids']==[native['id']]
 assert other['id'] not in calls[0][3]['file_ids']
 assert hits[0]['retrieval_pipeline']['mode']=='local_hybrid'
 assert hits[0]['retrieval_pipeline']['external_requests'] is False
 assert hits[0]['ranking_basis']['local_semantic_boost']>0
 # Explicit Boolean exclusions still constrain a semantic-only candidate.
 assert not search(p,'结构层次 NOT 目的',10,rules_only=True)
 db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(native['id'],))
 assert not search(p,'结构层次',10,rules_only=True)


def test_guidance_unready_model_or_failed_index_preserves_keyword_results(client,monkeypatch):
 from app import retrieval,model_install
 from app.rule_source_search import search
 p=project(client);f=file(client,p,'摘要应给出完整结论。',role='rules')
 monkeypatch.setattr(retrieval,'config',lambda pid:{'enabled':True,'model':'installed-local'})
 monkeypatch.setattr(model_install,'status',lambda model:{'ready':False})
 def unexpected(*args,**kwargs):raise AssertionError('unready model must not be invoked')
 monkeypatch.setattr(retrieval,'hybrid',unexpected)
 hits=search(p,'摘要',10,rules_only=True)
 assert hits[0]['file_id']==f['id'] and hits[0]['retrieval_pipeline']['dense_status']=='model_not_ready'
 monkeypatch.setattr(model_install,'status',lambda model:{'ready':True})
 def failed(*args,**kwargs):raise ValueError('index unavailable')
 monkeypatch.setattr(retrieval,'hybrid',failed)
 hits=search(p,'摘要',10,rules_only=True)
 assert hits[0]['file_id']==f['id'] and hits[0]['retrieval_pipeline']['warnings']==['index unavailable']


def test_guidance_semantic_scope_rechecks_remote_permission(client,monkeypatch):
 from app import retrieval,model_install
 from app.rule_source_search import search
 p=project(client);f=file(client,p,'摘要应给出完整结论。',role='rules')
 db.execute("UPDATE files SET egress='local_only' WHERE id=?",(f['id'],))
 monkeypatch.setattr(retrieval,'config',lambda pid:{'enabled':True,'model':'installed-local'})
 monkeypatch.setattr(model_install,'status',lambda model:{'ready':True})
 def unexpected(*args,**kwargs):raise AssertionError('forbidden file must not enter the semantic pool')
 monkeypatch.setattr(retrieval,'hybrid',unexpected)
 assert not search(p,'摘要',10,remote=True,rules_only=True)


def test_cost_stages_projects_fields_and_preserves_unknown_billing(client):
 from app.rule_source_management import cost_stages
 p=project(client)
 def insert(manifest,cost,reserved,status='completed'):
  identity=db.uid()
  db.execute('INSERT INTO generation_runs(id,project_id,status,model,protocol,manifest,cost,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
   (identity,p,status,'fixture','responses',manifest,cost,reserved,db.now()))
 insert(db.dumps({'purpose':'rule_document_rebuild','cost_stage':'rule_repair','context':'x'*100000}),1.5,0)
 insert(db.dumps({'operation':'rule_skill_summary'}),None,2,'outcome_unknown')
 insert(db.dumps({'stage':'rule_legacy'}),.25,0)
 insert(db.dumps({'document_rule_version':'v4'}),.75,0)
 insert(db.dumps({'purpose':'write_paper','context':'x'*100000}),99,0)
 insert('invalid historical json',None,4)
 before=db.rows('SELECT * FROM generation_runs ORDER BY id')
 result=cost_stages(p);stages={r['stage']:r for r in result['stages']}
 assert stages['rule_repair']['known_cost']==1.5
 assert stages['rule_guide']['unpriced_requests']==1 and stages['rule_guide']['reserved']==2
 assert stages['rule_guide']['statuses']=={'outcome_unknown':1}
 assert stages['historical_unclassified_rule_work']['known_cost']==.25
 assert stages['rule_interpretation']['known_cost']==.75
 assert len(stages)==4 and result['inventory_pass']['provider_calls']==0
 assert db.rows('SELECT * FROM generation_runs ORDER BY id')==before


def test_guidance_usage_filter_precedes_candidate_truncation(client):
 from app.rule_source_search import search
 from app.parsers import tokens
 p=project(client);paper=file(client,p,'摘要。',role='research')
 original=db.one('SELECT * FROM sources WHERE file_id=?',(paper['id'],))
 for _ in range(55):
  identity=db.uid()
  db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,original['file_id'],original['page_id'],original['locator'],original['text'],original['normalized'],original['kind'],original['method'],0))
  db.execute('INSERT INTO source_fts VALUES(?,?)',(identity,tokens(original['text'])))
 guide=file(client,p,'摘要应说明研究结果。'+('其他教学说明。'*100),role='rules')
 hits=search(p,'摘要',1)
 assert len(hits)==1 and hits[0]['file_id']==guide['id']
 # A research original can explicitly gain a guidance use without changing role.
 db.execute('INSERT INTO file_usage_additions VALUES(?,?,?,?)',(paper['id'],'writing_guidance','本测试明确采用作写作指导',db.now()))
 assert search(p,'摘要',1)[0]['file_id']==paper['id']
