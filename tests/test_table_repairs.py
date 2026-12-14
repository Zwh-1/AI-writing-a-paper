"""Table semantics, borders, merged headers and native Word pagination regressions."""
import copy
import io
import pytest
from docx import Document
from docx.oxml.ns import qn
from app import db,documents,visual_actions,visual_generation,table_integrity,tasks
from app.paper_tables import style_three_line,header_row_count,keep_note_with_table,table_document
from app.table_continuation import split_word,continuation_breaks
from app.paper_visuals import validate_spec
from test_workbench import client,project,section,save
from test_table_layout import _rows
from test_visual_generation_quality import materials


def edge(tc,side):
    return tc.get_or_add_tcPr().find(qn('w:tcBorders')).find(qn('w:'+side))


def test_merged_multiline_header_uses_real_cells_and_last_header_separator():
    doc=Document();table=doc.add_table(rows=4,cols=3)
    table.cell(0,0).merge(table.cell(0,1)).text='性能指标'
    table.cell(0,2).merge(table.cell(1,2)).text='结果说明'
    for r in range(2,4):
        for c in range(3):table.cell(r,c).text=f'数据{r}{c}'
    style_three_line(table,2.25,1,header_rows=2)
    rows=table._tbl.tr_lst
    assert all(edge(tc,'top').get(qn('w:sz'))=='18' for tc in rows[0].tc_lst)
    assert all(edge(tc,'bottom').get(qn('w:val'))=='nil' for tc in rows[0].tc_lst)
    assert all(edge(tc,'bottom').get(qn('w:sz'))=='8' for tc in rows[1].tc_lst)
    assert all(edge(tc,'bottom').get(qn('w:sz'))=='18' for tc in rows[-1].tc_lst)
    assert [row.trPr.find(qn('w:tblHeader')) is not None for row in rows]==[True,True,False,False]


def test_short_tables_do_not_chain_every_body_row_or_drag_notes():
    table=Document().add_table(rows=5,cols=2)
    style_three_line(table)
    assert all(p.paragraph_format.keep_with_next is False for row in table.rows[1:] for cell in row.cells for p in cell.paragraphs)
    keep_note_with_table(table)
    assert all(p.paragraph_format.keep_with_next is False for row in table.rows[1:-1] for cell in row.cells for p in cell.paragraphs)
    assert table.rows[-1].cells[0].paragraphs[0].paragraph_format.keep_with_next is True


def test_tall_rows_can_split_while_ordinary_rows_remain_intact():
    table=Document().add_table(rows=3,cols=1)
    table.cell(1,0).text='普通数据'
    table.cell(2,0).text='长内容'*2000
    style_three_line(table)
    assert table.rows[1]._tr.trPr.find(qn('w:cantSplit')) is not None
    assert table.rows[2]._tr.trPr.find(qn('w:cantSplit')) is None


def test_only_contiguous_complete_header_rows_repeat():
    rows=_rows(3)
    rows[2]['content'][0]['type']='tableHeader'
    assert header_row_count(rows)==1
    assert continuation_breaks(rows,[100])==[]


def test_explicit_continuations_restyle_every_fragment_and_preserve_values():
    source=_rows(70);doc=Document();table=doc.add_table(rows=71,cols=1)
    for i,row in enumerate(table.rows):row.cells[0].text='指标' if i==0 else f'数据{i}'
    style_three_line(table,2.25,1)
    split_word(doc,table,source,[25,45],'表 1 分页数据')
    assert len(doc.tables)==3
    for fragment in doc.tables:
        assert edge(fragment._tbl.tr_lst[-1].tc_lst[0],'bottom').get(qn('w:sz'))=='18'
        assert edge(fragment._tbl.tr_lst[0].tc_lst[0],'bottom').get(qn('w:sz'))=='8'
    assert [row.cells[0].text for table in doc.tables for row in table.rows[1:]]==[f'数据{i}' for i in range(1,71)]
    assert all(p.paragraph_format.page_break_before for p in doc.paragraphs if '（续）' in p.text)
    assert not doc.element.xpath('.//w:br[@w:type="page"]')


def test_database_tables_keep_all_fields_and_inline_composite_constraints():
    from app.chapter_visual_plans import build
    sql='CREATE TABLE parent(a INT,b INT,PRIMARY KEY(a,b)); CREATE TABLE child(id INT PRIMARY KEY,x INT,y INT,'+','.join(f'value_{i} INT DEFAULT 0' for i in range(35))+', UNIQUE KEY xy(x,y),FOREIGN KEY(x,y) REFERENCES parent(a,b));'
    value=materials(sql)
    plans=build({'kind':'system_design'},value)
    specs=[p['spec'] for p in plans if p['spec']['kind']=='three_line_table' and p['spec']['title'].startswith('child')]
    rows=[row for spec in specs for row in spec['rows']]
    assert len(rows)==38
    assert [r[0] for r in rows][-1]=='value_34'
    assert all(r[3]=='0' for r in rows if r[0].startswith('value_'))
    assert '联合唯一（x, y）' in rows[1][2]
    assert '引用 parent（a, b）' in rows[1][2]
    assert all(not spec['note'] for spec in specs)


@pytest.mark.parametrize('value',['8','94%','通过','成功'])
def test_unsupported_single_digits_percentages_and_outcomes_are_blocked(value):
    spec={'kind':'three_line_table','title':'实测结果','headers':['指标','实际结果'],'rows':[['任务处理',value]]}
    report=table_integrity.assess(spec,['实际提供的样本数18，比例95%。'])
    assert report['state']=='failed'
    with pytest.raises(ValueError,match='表格数据检查未通过'):table_integrity.require_supported(report)


def test_source_numeric_match_keeps_semantics_unverified_and_preserves_zero():
    spec={'kind':'three_line_table','title':'结果','headers':['指标','数值'],'rows':[['失败次数','0'],['比例','95.00%']]}
    report=table_integrity.assess(spec,['失败次数为0；比例为95%。'])
    table_integrity.require_supported(report)
    assert report['numeric_check']=='passed' and report['semantic_check']=='not_assessed'
    assert report['automatic_acceptance'] is False


def test_duplicate_headers_and_placeholder_rows_are_rejected():
    with pytest.raises(ValueError,match='表头名称不能重复'):
        validate_spec({'kind':'three_line_table','title':'数据','headers':['数值','数值'],'rows':[['1','2']]})
    report=table_integrity.assess({'headers':['指标','值'],'rows':[['未提供','—']]})
    assert report['state']=='failed'


def test_model_table_values_are_checked_before_asset_creation(client,monkeypatch):
    pid=project(client);sid=section(client,pid);rev=save(client,sid,'实测样本量18，成功率95%。').json()
    body={'section_id':sid,'node_id':db.loads(rev['document'])['content'][0]['attrs']['nodeId'],'kind':'three_line_table','instruction':'整理给定实测数据','method':'structured'}
    prepared=visual_actions.prepare(pid,body)
    queued=client.post(f'/api/v1/projects/{pid}/visual-actions/tasks',json={**body,'brief_hash':prepared['brief_hash']}).json()
    calls=[]
    def model(*args,**kwargs):
        calls.append(1)
        return {'text':db.dumps({'spec':{'kind':'three_line_table','title':'实测结果','headers':['指标','数值'],'rows':[['样本量','8'],['成功率','94%']]},'missing_materials':[]})}
    monkeypatch.setattr(tasks,'model_call',model)
    with pytest.raises(ValueError,match='表格数据检查未通过'):visual_actions.execute(queued)
    assert len(calls)==1 and not db.rows('SELECT * FROM artifacts WHERE project_id=?',(pid,))


def test_standalone_table_width_matches_its_actual_page_text_width():
    spec={'kind':'three_line_table','title':'可编辑数据','headers':['字段','说明'],'rows':[['record_id','实际记录标识']]}
    doc=Document(io.BytesIO(table_document(spec,{'outer_rule_points':2.25,'header_rule_points':1,'font_size':10.5})))
    section=doc.sections[0]
    assert abs(sum(c.width.mm for c in doc.tables[0].columns)-(section.page_width.mm-section.left_margin.mm-section.right_margin.mm))<.1

def test_final_normalization_preserves_multiline_headers_and_pagination():
    from app.visual_balance import enforce_three_line_tables
    doc=Document();doc.add_paragraph('表 1 多行表头')
    table=doc.add_table(rows=4,cols=3)
    table.cell(0,0).merge(table.cell(1,0)).text='标识'
    table.cell(0,1).merge(table.cell(0,2)).text='实际数据'
    style_three_line(table,2.25,1,header_rows=2)
    assert enforce_three_line_tables(doc,2.25,1)==1
    assert all(edge(tc,'bottom').get(qn('w:sz'))=='8' for tc in table._tbl.tr_lst[1].tc_lst)
    assert all(edge(tc,'bottom').get(qn('w:val'))=='nil' for tc in table._tbl.tr_lst[0].tc_lst)
    assert all(p.paragraph_format.keep_with_next is False for r in table.rows[2:] for c in r.cells for p in c.paragraphs)

def test_data_receipt_is_bound_to_the_current_cells():
    from app.visual_quality import output_check
    spec=validate_spec({'kind':'three_line_table','title':'观测','headers':['指标','数值'],'rows':[['次数','0']]})
    receipt=table_integrity.assess(spec,['次数为0。'])
    modified=copy.deepcopy(spec);modified['rows'][0][1]='8'
    result=output_check({'spec':modified,'table_data_checks':receipt})
    assert result['state']=='failed'
    assert next(c for c in result['checks'] if c['code']=='table_data_sources')['state']=='fail'


def test_continuation_page_edges_are_not_overridden_by_body_cells():
    table=Document().add_table(rows=4,cols=2)
    style_three_line(table,2.25,1)
    for row in table._tbl.tr_lst[1:-1]:
        assert all(tc.tcPr.find(qn('w:tcBorders')).find(qn('w:bottom')) is None for tc in row.tc_lst)


def test_rule_checks_use_last_header_row_and_handle_missing_line(tmp_path):
    from app.rule_docx_checks import check
    doc=Document();doc.add_paragraph('表 1 多行表头')
    table=doc.add_table(rows=4,cols=2)
    style_three_line(table,2.25,1,header_rows=2)
    path=tmp_path/'rule-checks.docx';doc.save(path)
    fmt={'component_styles':{'table_body':{'outer_rule_points':2.25,'header_rule_points':1}}}
    result=check(path,fmt)
    assert all(c['result']=='pass' for c in result['checks'] if c['key']=='table.header.points')
    for tc in table._tbl.tr_lst[1].tc_lst:
        bottom=edge(tc,'bottom');bottom.set(qn('w:val'),'nil');bottom.attrib.pop(qn('w:sz'),None)
    doc.save(path)
    result=check(path,fmt)
    assert any(c['result']=='fail' for c in result['checks'] if c['key']=='table.header.points')

def test_final_normalization_preserves_explicit_cell_alignment():
    from app.visual_balance import enforce_three_line_tables
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt
    doc=Document();doc.add_paragraph('表 1 明确的单元格布局');table=doc.add_table(rows=3,cols=2)
    style_three_line(table)
    paragraph=table.cell(1,1).paragraphs[0];paragraph.alignment=WD_ALIGN_PARAGRAPH.RIGHT;paragraph.paragraph_format.line_spacing=Pt(18)
    enforce_three_line_tables(doc)
    assert paragraph.alignment==WD_ALIGN_PARAGRAPH.RIGHT and paragraph.paragraph_format.line_spacing.pt==18
