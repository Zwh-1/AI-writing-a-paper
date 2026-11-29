"""Pictures must survive planning, candidate validation, compilation and export."""
from collections import Counter
from copy import deepcopy
import pytest
from fastapi import HTTPException
from app import chapter_visual_plans as plans,db,security,tasks,documents,exports
from app.paper_visuals import TEMPLATES,validate_spec
from app.writing_agent import drafting
from test_writing_agent import env
from test_visual_demand import _rich,_section


def materials():
    specs=[TEMPLATES[kind] for kind in ('flowchart','module','architecture','three_line_table')]
    return {'visual_plans':[{'id':'plan-'+spec['kind'],'spec':validate_spec(deepcopy(spec)),
                            'evidence_ids':['source'],'material_ids':[],
                            'group':'frontend','paragraph_task':'解释实际节点关系。','terms':[]}
                           for spec in specs]}


def paragraph(plan):
    return {'local_id':plan['id'],'text':plan['spec']['title']+'说明节点之间的关系及其对应处理。',
            'visual_plan_ids':[plan['id']],'evidence_ids':plan['evidence_ids']}


@pytest.mark.parametrize('selection',[[],[3],[0],[0,3]])
def test_tables_or_one_picture_cannot_satisfy_multiple_picture_plans(selection):
    m=materials();candidate={'paragraphs':[paragraph(m['visual_plans'][i]) for i in selection] or [{'text':'仅有文字。'}]}
    problem=plans.candidate_problem(candidate,{'operation':'generate','chapter_materials':m},require_figures=True)
    assert '图片覆盖不足' in problem and '表格不计为图片' in problem


def test_picture_requirements_do_not_apply_to_text_only_or_selected_revision():
    m=materials();candidate={'paragraphs':[{'text':'定向修订原有一段。'}]}
    for options in ({'operation':'revise'},{'scope':'selected_paragraphs'},
                    {'instruction':'本次仅输出文字，不生成图表'}):
        assert not plans.candidate_problem(candidate,{'chapter_materials':m,**options},require_figures=True)


def test_direct_source_bound_picture_proposals_are_counted_but_captions_are_not():
    m=materials();context={'operation':'generate','chapter_materials':m}
    candidate={'paragraphs':[{'text':'图1、图2与图3展示关系。'}]}
    assert plans.candidate_problem(candidate,context,require_figures=True)
    candidate['visuals']=[{'spec':row['spec'],'after_paragraph':0,'explanation':'说明具体关系。','evidence_ids':['source']}
                          for row in m['visual_plans']]
    assert not plans.candidate_problem(candidate,context,require_figures=True)
    candidate['visuals'][1]['evidence_ids']=[]
    assert plans.candidate_problem(candidate,context,require_figures=True)


def test_many_database_tables_cannot_push_diagrams_out_of_the_plan():
    m=_rich();base=m['database_tables'][0]
    m['database_tables']=[{**deepcopy(base),'id':'table-'+str(i),'name':'records_'+str(i),'foreign_keys':[]}
                          for i in range(20)]
    built=plans.build(_section(),m);counts=Counter(row['spec']['kind'] for row in built)
    pictures=[row for row in built if row['spec']['kind']!='three_line_table']
    assert len(built)>20 and len(pictures)>=5
    assert counts['three_line_table']>=20
    assert len({row['spec']['kind'] for row in pictures})>=5
    assert all(row['evidence_ids'] for row in pictures)


def test_picture_tasks_are_spread_across_matching_paragraph_cards():
    m=materials();cards=[{'question':'前端页面结构一'},{'question':'前端模块结构二'}]
    attached=plans.attach_cards(cards,m['visual_plans'])
    assert len(attached)==4
    assert all(len(card['visual_plan_ids'])==1 for card in attached)


def test_unit_coverage_uses_only_the_filtered_plans():
    m=materials();m['visual_plans']=m['visual_plans'][1:2]
    candidate={'paragraphs':[paragraph(m['visual_plans'][0])]}
    assert not plans.candidate_problem(candidate,{'chapter_materials':m,'argument_unit':{'index':2}},require_figures=True)


def test_agent_rejects_missing_pictures_before_creating_any_assets(env):
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid']});m=materials()
    context={'section':security.require_section(env['sid']),'chapter_materials':m,'evidence':[{'id':'source'}]}
    before=db.one('SELECT count(*) n FROM artifacts')['n']
    with pytest.raises(HTTPException,match='图片覆盖不足'):
        drafting.document({'paragraphs':[paragraph(m['visual_plans'][3])]},pid=env['pid'],context=context,
                          evidence_ids=['source'],manifest={'operation':'generate'},task=task)
    assert db.one('SELECT count(*) n FROM artifacts')['n']==before


def test_agent_compiles_several_picture_kinds_and_a_table_into_the_document(env,monkeypatch):
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid']});m=materials()
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    for row in m['visual_plans']:row['evidence_ids']=[env['eid']]
    context={'section':security.require_section(env['sid']),'chapter_materials':m,'evidence':[{'id':env['eid']}]}
    candidate={'paragraphs':[paragraph(row) for row in m['visual_plans']]}
    doc,draft=drafting.document(candidate,pid=env['pid'],context=context,evidence_ids=[env['eid']],
                                manifest={'operation':'generate'},task=task)
    assert Counter(n['type'] for n in doc['content'])['figure']==3
    assert Counter(n['type'] for n in doc['content'])['table']==1
    figures=[n for n in doc['content'] if n['type']=='figure']
    assert {n['attrs']['diagramType'] for n in figures}=={'flowchart','module','architecture'}
    assert len(draft['created_visual_ids'])==4
    assert all(n['attrs'].get('explanationNodeId') for n in figures)

    # Verify actual Word pictures, not only plan IDs or captions in JSON.
    from docx import Document
    section=security.require_section(env['sid'])
    documents.save(section,doc,section['current_revision_id'])
    monkeypatch.setattr(exports,'renderer',lambda:None)
    result=exports.export_project(env['pid'],{'pdf':False})
    exported=Document(exports.DATA/'exports'/result['export_id']/'论文.docx')
    assert len(exported.inline_shapes)==3 and len(exported.tables)>=1


def test_main_writer_repairs_a_table_only_response_with_picture_requirements(env,monkeypatch):
    from app import writing_flow,writing_task_pipeline
    m=materials();context={'operation':'generate','chapter_materials':m}
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid']})
    section=security.require_section(env['sid']);requests=[]
    monkeypatch.setattr(writing_flow,'task_settings',lambda *a:{'enabled':False})
    monkeypatch.setattr(writing_flow,'generate',lambda *a:{'text':'table-only'})
    missing={'paragraphs':[paragraph(m['visual_plans'][3])]}
    complete={'paragraphs':[paragraph(row) for row in m['visual_plans']]}
    monkeypatch.setattr(tasks,'candidate_for_context',lambda text,ctx:(deepcopy(missing if text=='table-only' else complete),text,''))
    monkeypatch.setattr(tasks,'record_candidate_validation',lambda *a:None)
    def repair(task,system,context,manifest,**kwargs):
        requests.append((system,manifest))
        assert '图片覆盖不足' in system+str(context.get('request_parameters',{}))
        assert '图片覆盖不足' in manifest['candidate_validation_error']
        return {'text':'complete'}
    monkeypatch.setattr(writing_flow,'_cached_call',repair)
    result=writing_task_pipeline._chapter_draft(task,section,{'context':context,'manifest':{},'system':'写作要求'})
    assert len(requests)==1 and result['data']==complete
    assert result['manifest']['candidate_validation']['attempts'][0]['valid'] is False
    assert result['manifest']['candidate_validation']['attempts'][1]['valid'] is True


def test_unit_keeps_the_authors_explicit_text_only_scope():
    candidate={'paragraphs':[{'text':'只解释本段。'}]}
    context={'operation':'generate','chapter_materials':materials(),'instruction':'只写当前单元',
             'chapter_background':{'instruction':'本次仅输出文字，不生成图表'}}
    assert not plans.candidate_problem(candidate,context,require_figures=True)


def test_filtered_materials_recompute_picture_requirements():
    from app import chapter_materials
    m=chapter_materials.empty('fixture');m.update(materials())
    filtered=chapter_materials.available(m,[])
    assert not filtered.get('picture_requirements')
    assert not filtered['visual_plans']


def test_named_diagram_demands_open_the_matching_material_lanes():
    section={'kind':'implementation','title':'实现机制','goal':'绘制合约交互图、电路设计图与类图'}
    assert {'api','database'}<=plans.target_groups(section)
    assert plans.target_groups({'kind':'system_design','goal':'解释操作的合取授权条件'})==set()


def test_table_and_figure_counts_have_no_ratio_ceiling():
    from app.visual_balance import node_balance_findings
    rows=[{'kind':'figure','chapter':4,'diagram_type':kind} for kind in ('module','architecture')]
    rows.extend({'kind':'table','chapter':4} for _ in range(3))
    assert not any(row['code']=='VISUAL_BALANCE_RATIO' for row in node_balance_findings(rows,[]))
    assert not any(row['code']=='VISUAL_BALANCE_RATIO' for row in node_balance_findings(rows[:-1],[]))


def test_picture_reservation_preserves_test_design_and_actual_execution_tables():
    m=_rich();m['domain_facts']=[];m['frontend_pages']=[];m['api_routes']=[];m['database_tables']=[]
    m['execution_records']=[{'id':'run','name':'实际执行记录','command':'pytest','outcome':'exit_code=0',
                            'scope':'只适用于本次运行','evidence_ids':['run-evidence']}]
    built=plans.build(_section('results'),m)
    assert sum(row['spec']['kind']=='three_line_table' for row in built)==2
    assert any(row['group']=='execution' for row in built)
    assert any(row['spec']['kind']!='three_line_table' for row in built)


def test_absent_chapter_goals_keep_the_default_material_scope():
    assert plans.target_groups({'kind':'system_design','goal':None})==plans.target_groups({'kind':'system_design'})
