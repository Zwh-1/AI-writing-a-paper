"""Regressions for the user's screenshot: geometry alone is not paper acceptance."""
import copy
import io
import json
import pytest
from docx import Document
from app import table_integrity,visual_quality,visual_generation,security,db,exports,documents
from app.paper_tables import table_document,table_node
from test_workbench import client,project,section,save,manual_package


def bad_table():
    return {'kind':'three_line_table','title':'记录数据','headers':['记录标识','数值','处理说明'],
            'rows':[[f'R{i:03}',str(i*10),'校验实际输入后保存对应记录，不将其他行的数据搬入本行。'] for i in range(20,25)],'note':''}


def test_screenshot_content_fails_even_if_all_numbers_match_current_table():
    spec=bad_table();result=table_integrity.assess(spec,current=spec)
    assert result['numeric_check']=='passed'
    assert result['state']=='failed'
    codes={item['code'] for item in result['content_quality']['findings']}
    assert {'table_instruction_in_cell','table_repeated_description','table_ambiguous_measurement'}<=codes
    with pytest.raises(ValueError,match='生成指令'):table_integrity.require_supported(result)


def test_valid_repeated_categories_are_not_rejected():
    spec={'headers':['记录','状态'],'rows':[[str(i),'通过'] for i in range(10)]}
    assert table_integrity.content_quality(spec)['state']=='no_heuristic_findings'


def test_long_repeated_source_descriptions_require_review_without_deleting_data():
    spec={'headers':['记录','说明'],'rows':[[str(i),'应用服务按既定业务流程完成状态核验和权限检查。'] for i in range(5)]}
    before=copy.deepcopy(spec);result=table_integrity.content_quality(spec)
    assert result['state']=='needs_review' and not result['failure_count']
    assert spec==before


def test_real_business_constraints_are_not_mistaken_for_generation_instructions():
    spec={'headers':['字段','约束说明'],'rows':[['audit_log','日志字段不得截断，原始记录必须完整保留。']]}
    assert table_integrity.content_quality(spec)['state']=='no_heuristic_findings'


def test_meaningful_metric_header_does_not_get_generic_number_warning():
    spec={'headers':['样本编号','响应耗时（ms）'],'rows':[[str(i),str(i*10)] for i in range(10)]}
    assert table_integrity.content_quality(spec)['state']=='no_heuristic_findings'


def test_actual_generated_word_candidate_exposes_content_failure(client):
    pid=project(client);spec=bad_table()
    asset=visual_generation.create(pid,{'spec':spec,'explanation':'记录数据核对。'})
    checks=asset['metadata']['visual_checks']['after']
    assert checks['state']=='failed'
    assert any(item['code']=='table_instruction_in_cell' and item['state']=='fail' for item in checks['checks'])
    with pytest.raises(Exception,match='检查未通过'):visual_quality.assert_adoptable(asset['metadata'],asset['sha256'])


def test_final_docx_content_check_reports_screenshot_pattern(tmp_path):
    output=tmp_path/'table.docx';output.write_bytes(table_document(bad_table()))
    report=table_integrity.check_docx_content(output)
    assert report['failed_tables']==1 and report['items'][0]['failure_count']==5
    assert report['automatic_acceptance'] is False


def test_export_records_content_failures_and_strict_mode_rejects_them(client,monkeypatch):
    pid=project(client);manual_package(client,pid);sid=section(client,pid)
    node=table_node(bad_table())
    documents.save(security.require_section(sid),{'type':'doc','content':[node]},None)
    monkeypatch.setattr(exports,'renderer',lambda:None)
    result=exports.export_project(pid,{'pdf':False,'include_submission_copy':False})
    report=json.loads((exports.DATA/'exports'/result['export_id']/'检查报告.json').read_text(encoding='utf-8'))
    assert report['table_content_quality']['failed_tables']==1
    from app.export_service import prepare
    frozen=prepare(pid,{'mode':'draft'})
    # Isolate the final content gate; provenance/figure gates have their own tests.
    from app import figure_standards
    monkeypatch.setattr(figure_standards,'evaluate',lambda *args,**kwargs:{'items':[]})
    with pytest.raises(ValueError,match='表格内容质量'):
        exports.export_project(pid,{'mode':'strict','pdf':False,'include_submission_copy':False,'allow_partial_bibliography':True},prepared=frozen)
    blocked=db.one("SELECT manifest FROM exports WHERE project_id=? AND status='blocked'",(pid,))
    assert db.loads(blocked['manifest'])['table_content_quality']['failed_tables']==1

def test_legacy_receipts_cannot_bypass_current_table_content_checks():
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        visual_quality.assert_adoptable({'spec':bad_table()},'0'*64)
    assert error.value.detail['code']=='VISUAL_OUTPUT_CHECK_FAILED'

def test_specific_business_constraint_is_not_rejected_for_sharing_a_phrase():
    spec={'headers':['模块','处理说明'],'rows':[['隔离更新','按主键更新目标记录，不将其他行的数据搬入本行。']]}
    assert table_integrity.content_quality(spec)['state']=='no_heuristic_findings'

def test_long_bad_column_does_not_hide_its_other_quality_findings():
    spec=bad_table();spec['rows']=spec['rows']*20
    result=table_integrity.content_quality(spec)
    assert result['failure_count']==100
    assert len(result['findings'])==3
    assert {f['code'] for f in result['findings']}=={'table_instruction_in_cell','table_repeated_description','table_ambiguous_measurement'}
