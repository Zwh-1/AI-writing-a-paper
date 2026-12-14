"""No total quotas; large inputs become readable, source-bound visual parts."""
from collections import Counter
from copy import deepcopy
import math
import pytest
from app import chapter_materials,chapter_visual_plans as plans,visual_demand,writing_flow,db,security,tasks,documents,exports
from app.paper_visuals import validate_spec,TEMPLATES
from app.schemas import SectionCandidate
from app.writing_agent.models import Draft
from app.writing_agent import drafting
from app.visual_generation import preflight
from test_visual_demand import _rich,_section
from test_visual_generation_quality import materials as sql_materials
from test_writing_agent import env


def test_all_supplied_tables_survive_well_beyond_the_old_total_quota():
    m=_rich();base=m['database_tables'][0]
    m['database_tables']=[{**deepcopy(base),'id':'t'+str(i),'name':'record_'+str(i),'foreign_keys':[]} for i in range(80)]
    built=plans.build(_section(),m)
    tables=[p for p in built if p['spec']['kind']=='three_line_table']
    assert len(tables)>=80 and len(built)>80
    assert {row['id'] for row in m['database_tables']}<={i for p in tables for i in p['material_ids']}
    assert plans.figure_requirements({'visual_plans':built})['count_limit'] is None
    for p in built:validate_spec(p['spec'])


def test_diagram_selection_has_no_default_kind_ceiling():
    report=visual_demand.select(_section(),_rich())
    expected={kind for kind in visual_demand.BUILDERS if visual_demand.material_status(kind,_rich())[0] and kind!='structure'}
    assert expected<=set(report['kinds']) and len(report['kinds'])>8


def test_large_route_table_is_split_without_losing_or_rewriting_rows():
    m=chapter_materials.empty('snapshot')
    m['api_routes']=[{'id':str(i),'method':'POST','route':'/records/'+str(i),'evidence_ids':['e'+str(i)]} for i in range(237)]
    built=plans.build({'kind':'requirements'},m)
    tables=[p['spec'] for p in built if p['spec']['kind']=='three_line_table']
    assert [len(p['rows']) for p in tables]==[100,100,37]
    assert [row for spec in tables for row in spec['rows']]==[['POST','/records/'+str(i)] for i in range(237)]
    assert all(not spec['note'] for spec in tables)


def test_every_declared_foreign_key_survives_multi_diagram_er_layout():
    sql='CREATE TABLE parent(id INT PRIMARY KEY);'+''.join(
        f'CREATE TABLE child_{i}(id INT PRIMARY KEY, parent_id INT, FOREIGN KEY(parent_id) REFERENCES parent(id));' for i in range(20))
    m=sql_materials(sql);built=plans.build({'kind':'system_design'},m)
    diagrams=[p['spec'] for p in built if p['spec']['kind']=='er']
    assert len(diagrams)>1 and sum(len(p['edges']) for p in diagrams)==20
    names={node['label'] for spec in diagrams for node in spec['entities']}
    assert names=={'parent',*('child_'+str(i) for i in range(20))}
    for spec in diagrams:preflight(spec)


def test_conditions_from_different_source_files_get_distinct_figures():
    m=chapter_materials.empty('snapshot')
    m['domain_facts']=[{'id':str(i),'category':'branch','name':'条件'+str(i),'path':str(i)+'.ts',
                        'detail':{'kind':'decision','label':'条件'+str(i)},'evidence_ids':['e'+str(i)]} for i in range(31)]
    built=plans.build({'kind':'implementation'},m)
    diagrams=[p for p in built if p['spec']['kind']=='flowchart']
    assert len(diagrams)==31
    assert {i for p in diagrams for i in p['material_ids']}=={str(i) for i in range(31)}


def test_large_classes_circuits_and_page_modules_preserve_all_registered_elements():
    m=chapter_materials.empty('snapshot')
    attrs=['field'+str(i) for i in range(29)];operations=['method'+str(i) for i in range(15)]
    inputs=['input'+str(i) for i in range(35)];outputs=['output'+str(i) for i in range(7)];components=['component'+str(i) for i in range(13)]
    m['domain_facts']=[{'id':'c','category':'class','name':'Record','path':'record.ts','evidence_ids':['class'],
                        'detail':{'attributes':attrs,'operations':operations}},
                       {'id':'k','category':'circuit','name':'Check','path':'check.circom','evidence_ids':['circuit'],
                        'detail':{'template':'Check','inputs':inputs,'outputs':outputs,'components':components}}]
    m['frontend_pages']=[{'id':'p','labels':['材料页面'],'route':'/records','evidence_ids':['page'],
                          'components':[{'name':'View'+str(i)} for i in range(25)]}]
    built=plans.build({'kind':'system_design'},m)
    classes=[p['spec'] for p in built if p['spec']['kind']=='class_diagram']
    assert len(classes)>=3
    assert set(attrs)=={v for spec in classes for node in spec['classes'] for v in node['attributes']}
    assert set(operations)=={v for spec in classes for node in spec['classes'] for v in node['operations']}
    circuits=[p['spec'] for p in built if p['spec']['kind']=='circuit']
    labels={n['label'] for spec in circuits for n in spec['nodes']}
    assert set(inputs+outputs+components)<=labels
    modules=[p['spec'] for p in built if p['spec']['kind']=='module']
    assert {'View'+str(i) for i in range(25)}<={n['label'] for spec in modules for n in spec['nodes']}
    assert all(sum(n['label']=='材料页面' for n in spec['nodes'])==1 for spec in modules)
    for spec in [*classes,*circuits,*modules]:preflight(spec)


def test_response_models_accept_more_than_twenty_proposals_and_forty_explanations():
    assert len(SectionCandidate.model_validate({'paragraphs':[{'text':'说明'}]*801,'visuals':[{}]*201}).visuals)==201
    assert len(Draft.model_validate({'paragraphs':[{'local_id':str(i),'text':'说明'} for i in range(90)]}).paragraphs)==90


def test_many_visuals_create_independent_cards_and_unbounded_unit_batches():
    base=validate_spec(TEMPLATES['three_line_table'])
    supplied=[{'id':'v'+str(i),'group':'database','spec':{**base,'title':'字段表'+str(i)},'material_ids':[],
               'evidence_ids':['e'+str(i)],'paragraph_task':'解释字段及约束。','terms':[]} for i in range(100)]
    cards=plans.attach_cards([{'id':'a','question':'数据模型','point_ids':['p']}],supplied)
    assert len(cards)==100 and all(len(c['visual_plan_ids'])==1 for c in cards)
    assert len({c['id'] for c in cards})==100
    context={'operation':'generate','chapter_materials':{'visual_plans':supplied},'argument_plan':{'paragraph_cards':cards}}
    section={'target_words':2000};policy={'enabled':True,'unit_threshold_words':10000,'unit_target_words':800}
    assert writing_flow.uses_argument_units(section,context,policy)
    total=writing_flow.argument_unit_count(section,context,policy)
    assert total==34
    seen=[]
    for i in range(total):
        unit=writing_flow._unit_request_context(section,context,cards,i,total,[])
        ids=unit['argument_unit']['visual_plan_ids'];assert len(ids)<=3;seen.extend(ids)
    assert len(seen)==len(set(seen))==100


def test_missing_table_plans_cannot_be_silently_dropped():
    m={'visual_plans':[{'id':'table','spec':validate_spec(TEMPLATES['three_line_table']),'evidence_ids':['e']}]}
    result=plans.candidate_problem({'paragraphs':[{'text':'只返回一段正文。'}]},
                                   {'operation':'generate','chapter_materials':m},require_figures=True)
    assert '表格覆盖不足' in result


def test_native_word_can_contain_more_than_twenty_tables_and_figures(env,monkeypatch):
    # This export test explicitly exercises the deterministic structured method.
    db.set_setting('image_generation_provider',{'default_method':'structured'})
    from docx import Document
    m=chapter_materials.empty('snapshot');rows=[]
    for i in range(42):
        spec=deepcopy(TEMPLATES['flowchart' if i%2 else 'three_line_table']);spec['title']='来源图表'+str(i)
        m['visual_plans'].append({'id':'p'+str(i),'group':'frontend','spec':validate_spec(spec),
                                  'material_ids':[],'evidence_ids':[env['eid']],'paragraph_task':'解释关系。','terms':[]})
        rows.append({'local_id':str(i),'text':'说明来源图表'+str(i)+'中的实际字段或处理节点。',
                     'visual_plan_ids':['p'+str(i)],'evidence_ids':[env['eid']]})
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid']})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    section=security.require_section(env['sid'])
    context={'operation':'generate','section':section,'chapter_materials':m,'evidence':[{'id':env['eid']}]}
    doc,draft=drafting.document({'paragraphs':rows},pid=env['pid'],context=context,evidence_ids=[env['eid']],
                                manifest={'operation':'generate'},task=task)
    counts=Counter(n['type'] for n in doc['content']);assert counts['figure']==counts['table']==21
    documents.save(section,doc,section['current_revision_id']);monkeypatch.setattr(exports,'renderer',lambda:None)
    output=exports.export_project(env['pid'],{'pdf':False})
    word=Document(exports.DATA/'exports'/output['export_id']/'论文.docx')
    assert len(word.inline_shapes)==21 and len(word.tables)>=21


def test_real_source_collection_does_not_stop_after_four_database_tables(env):
    from app.writing_agent import repository
    from app.writing_agent.common import state,update_state
    paths=[]
    for i in range(33):
        relative=f'backend/db/schema_{i}.sql';paths.append(relative)
        path=env['root']/relative;path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(f'CREATE TABLE rows_{i}(id INT PRIMARY KEY, label VARCHAR(30));',encoding='utf-8')
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    update_state(env['pid'],state(env['pid'])['revision'],target_snapshot_id=snapshot['id'])
    m,provided=chapter_materials.collect(env['pid'],snapshot['id'],{'kind':'system_design'},paths,max_ranges=100,max_bytes=200000)
    assert len(m['database_tables'])==33
    assert len([p for p in m['visual_plans'] if p['spec']['kind']=='three_line_table'])==33
    assert all(set(p['evidence_ids'])<={row['id'] for row in provided} for p in m['visual_plans'])


def test_more_than_eight_actual_execution_records_survive():
    records=[{'id':'r'+str(i),'kind':'test_run','payload':{'title':'运行'+str(i),
              'observed':{'actual_execution':True,'command':['pytest'], 'exit_code':i%2,'scope':'本次命令'}}} for i in range(25)]
    m=chapter_materials.with_execution_records(chapter_materials.empty('s'),{'kind':'results'},records)
    assert len(m['execution_records'])==25
    table=next(p for p in m['visual_plans'] if p['group']=='execution')
    assert len(table['spec']['rows'])==25


def test_er_can_be_explicitly_requested_outside_a_fixed_chapter_kind():
    m=sql_materials('CREATE TABLE parent(id INT PRIMARY KEY);CREATE TABLE child(id INT PRIMARY KEY, p INT, FOREIGN KEY(p) REFERENCES parent(id));')
    built=plans.build({'kind':'requirements','goal':'只生成ER图'},m)
    assert [p['spec']['kind'] for p in built]==['er']


def test_all_supported_kinds_can_be_explicitly_requested_without_an_eight_kind_ceiling():
    m=_rich();m['database_tables']=sql_materials('CREATE TABLE parent(id INT PRIMARY KEY);CREATE TABLE child(id INT PRIMARY KEY, p INT, FOREIGN KEY(p) REFERENCES parent(id));')['database_tables']
    goal='生成'+ '、'.join(row['aliases'][0] for row in visual_demand.CATALOG)
    built=plans.build({'kind':'system_design','goal':goal},m)
    assert set(visual_demand.DIAGRAM_KINDS)<={p['spec']['kind'] for p in built}


def test_table_only_guidance_does_not_demand_unsupplied_pictures():
    m={'visual_plans':[{'id':'t','spec':validate_spec(TEMPLATES['three_line_table'])}]}
    guide=plans.figure_guidance(m)
    assert '表格计划1项' in guide and '不得只选表格' not in guide


def test_dense_diagrams_keep_readable_text_at_actual_thesis_placement_size():
    from app.visual_plan_batches import page_quality
    m=chapter_materials.empty('dense')
    fields=['field'+str(j)+'LongIdentifierValue'*3 for j in range(12)]
    methods=['method'+str(j)+'LongIdentifierValue'*3 for j in range(12)]
    class_name='VeryLongCredentialHistoryRepositoryWithAuthorizationBoundary'
    for i in range(6):m['domain_facts'].append({'id':'c'+str(i),'category':'class','name':class_name+str(i),
        'path':'classes.ts','evidence_ids':['e'],'detail':{'attributes':fields,'operations':methods}})
    m['domain_facts'].append({'id':'k','category':'circuit','name':'Check','path':'k.circom','evidence_ids':['e'],
        'detail':{'inputs':['input'+str(i) for i in range(8)],'outputs':['output'+str(i) for i in range(4)],
                  'components':['component'+str(i) for i in range(6)]}})
    built=plans.build({'kind':'system_design','goal':'类图与电路图'},m)
    relevant=[p['spec'] for p in built if p['spec']['kind'] in ('class_diagram','circuit')]
    assert len(relevant)>2
    assert all(page_quality(spec)['text_status']=='pass' for spec in relevant)
    actual_names={node['label'] for spec in relevant if spec['kind']=='class_diagram' for node in spec['classes']}
    assert actual_names=={class_name+str(i) for i in range(6)}
    assert set(fields)=={x for spec in relevant if spec['kind']=='class_diagram' for node in spec['classes'] for x in node['attributes']}
    assert set(methods)=={x for spec in relevant if spec['kind']=='class_diagram' for node in spec['classes'] for x in node['operations']}


def test_dense_module_labels_are_kept_and_split_until_readable():
    from app.visual_plan_batches import page_quality
    labels=['模块'+('权限验证与材料边界'*5)+str(i) for i in range(24)]
    m=chapter_materials.empty('long-labels')
    m['frontend_pages']=[{'id':'p','labels':['材料申请与凭证管理'],'route':'/credentials','evidence_ids':['e'],
                          'components':[{'name':label} for label in labels]}]
    built=plans.build({'kind':'system_design','goal':'只生成功能模块图'},m)
    modules=[p['spec'] for p in built if p['spec']['kind']=='module']
    assert modules and set(labels)<={n['label'] for spec in modules for n in spec['nodes']}
    assert all(page_quality(spec)['text_status']=='pass' for spec in modules)


def test_architecture_boxes_fit_long_labels_without_shrinking_text():
    from app.visual_plan_batches import page_quality
    m=sql_materials('CREATE TABLE records(id INT PRIMARY KEY);')
    labels=['页面'+('材料校验'*6)+str(i) for i in range(3)]
    m['frontend_pages']=[{'id':'p'+str(i),'labels':[label],'components':[],'evidence_ids':['page']} for i,label in enumerate(labels)]
    m['api_routes']=[{'id':'r','method':'POST','route':'/records','evidence_ids':['api']}]
    built=plans.build({'kind':'system_design','goal':'只生成架构图'},m)
    diagrams=[p['spec'] for p in built if p['spec']['kind']=='architecture']
    assert diagrams and all(page_quality(spec)['text_status']=='pass' for spec in diagrams)
    assert set(labels)<={node['label'] for spec in diagrams for layer in spec['layers'] for node in layer['components']}


def test_large_visual_argument_plans_can_be_saved_and_keep_existing_bindings(env):
    from app import writing_argument
    from fastapi import HTTPException
    spec=validate_spec(TEMPLATES['three_line_table'])
    supplied=[{'id':'p'+str(i),'group':'database','spec':spec,'material_ids':[],
               'evidence_ids':['e'],'paragraph_task':'解释字段。','terms':[]} for i in range(100)]
    cards=plans.attach_cards([{'id':'a'*80,'question':'数据模型','point_ids':['point']}],supplied)
    assert len(cards)==100 and all(len(card['id'])<=80 for card in cards)
    current={'hash':'current','basis_hash':'basis','paragraph_cards':cards,'claims':[]}
    saved=writing_argument.save(env['pid'],env['sid'],current,{'base_hash':'current','paragraph_cards':deepcopy(cards)})
    assert len(saved['paragraph_cards'])==100
    before={card['id']:card['visual_plan_ids'] for card in saved['paragraph_cards']}
    edited=deepcopy(saved['paragraph_cards'])
    for card in edited:card['question']='修改后的分析重点'
    attached=plans.attach_cards(edited,supplied)
    assert {card['id']:card['visual_plan_ids'] for card in attached}==before
    invalid=deepcopy(cards);invalid[0]['visual_plan_ids']=['unknown']
    with pytest.raises(HTTPException):writing_argument.save(env['pid'],env['sid'],current,{'base_hash':'current','paragraph_cards':invalid})


def test_all_builtin_diagram_styles_have_readable_default_text():
    from app.visual_plan_batches import page_quality
    for kind,spec in TEMPLATES.items():
        if kind!='three_line_table':
            measured=page_quality(spec)
            assert measured['text_status']=='pass',(kind,measured)


def test_native_paper_plan_protocol_does_not_reintroduce_visual_count_quotas():
    from app.paper_plan_models import PlanDocument,WritingTask,PreparationTask
    assert 'maxItems' not in PlanDocument.model_json_schema()['properties']['visuals']
    assert 'maxItems' not in WritingTask.model_json_schema()['properties']['visual_ids']
    assert 'maxItems' not in PreparationTask.model_json_schema()['properties']['visual_ids']
