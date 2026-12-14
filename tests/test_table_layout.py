from docx import Document
from docx.oxml.ns import qn
from docx.enum.text import WD_ALIGN_PARAGRAPH
from test_workbench import client


def _cell(value, kind='tableCell', **attrs):
    return {'type':kind,'attrs':attrs,'content':[{'type':'paragraph','content':[{'type':'text','text':value}]}]}


def _rows(count, text='数据'):
    rows=[{'type':'tableRow','content':[_cell('指标','tableHeader')]}]
    rows.extend({'type':'tableRow','content':[_cell(f'{text}{index}')]} for index in range(1,count+1))
    return rows


def test_column_widths_follow_content_and_preserve_explicit_weights():
    from app.paper_tables import table_column_weights

    rows=[
        {'content':[_cell('编号','tableHeader'),_cell('业务处理说明','tableHeader')]},
        {'content':[_cell('A1'),_cell('根据用户输入校验申请状态并记录处理结果')]},
        {'content':[_cell('A2'),_cell('检查关联对象是否满足当前操作条件')]},
    ]
    inferred=table_column_weights(rows,2)
    assert inferred[1]>inferred[0]
    assert table_column_weights(rows,2,[1,3])==[1.0,3.0]


def test_long_tables_get_safe_word_continuation_points_but_short_tables_do_not():
    from app.table_continuation import auto_break_rows,continuation_breaks,validate_breaks

    assert auto_break_rows(_rows(4),[80])==[]
    rows=_rows(70)
    rows[28]['content'][0]['attrs']['rowspan']=2
    rows[29]['content']=[]
    breaks=auto_break_rows(rows,[80])
    assert breaks
    _,positions=validate_breaks(rows,breaks)
    assert all(not (28<position<30) for position in positions)
    assert continuation_breaks(rows,[80],[])==[]


def test_very_tall_few_row_table_is_split_instead_of_waiting_for_a_row_count_threshold():
    from app.table_continuation import auto_break_rows,validate_breaks

    rows=_rows(4,'长文本'*100)
    breaks=auto_break_rows(rows,[25])
    assert breaks
    validate_breaks(rows,breaks)


def test_three_line_body_is_left_aligned_and_compact():
    from app.paper_tables import style_three_line

    doc=Document()
    table=doc.add_table(rows=2,cols=1)
    table.cell(0,0).text='字段'
    table.cell(1,0).text='根据用户输入校验申请状态'
    style_three_line(table)
    header=table.cell(0,0).paragraphs[0]
    body=table.cell(1,0).paragraphs[0]
    assert header.alignment==WD_ALIGN_PARAGRAPH.CENTER
    assert body.alignment==WD_ALIGN_PARAGRAPH.LEFT
    assert body.paragraph_format.space_before.pt==2
    assert body.paragraph_format.space_after.pt==2


def test_word_export_repeats_header_and_adds_continuation_captions(tmp_path):
    from app.table_continuation import auto_break_rows,split_word

    rows=_rows(70)
    breaks=auto_break_rows(rows,[80])
    doc=Document()
    doc.add_paragraph('表 1 数据表')
    table=doc.add_table(rows=len(rows),cols=1)
    for index,row in enumerate(rows):
        table.cell(index,0).text='表头' if index==0 else f'数据{index}'
    split_word(doc,table,rows,breaks,'表 1 数据表')
    output=tmp_path/'continued.docx'
    doc.save(output)
    loaded=Document(output)
    assert len(loaded.tables)==len(breaks)+1
    assert all(table.rows[0].cells[0].text=='表头' for table in loaded.tables)
    assert [paragraph.text for paragraph in loaded.paragraphs].count('表 1 数据表（续）')==len(breaks)


def test_full_thesis_word_export_uses_native_pagination_for_long_tables(client):
    from test_workbench import manual_package,project
    from app import exports

    pid=project(client)
    manual_package(client,pid)
    sid=client.post(f'/api/v1/projects/{pid}/sections',json={'title':'第四章 系统设计','kind':'system_design'}).json()['id']
    rows=_rows(70)
    document={'type':'doc','content':[{'type':'table','attrs':{'caption':'长表分页验收'},'content':rows}]}
    saved=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':None,'document':document})
    assert saved.status_code==200,saved.text

    result=exports.export_project(pid,{'pdf':False})
    loaded=Document(exports.DATA/'exports'/result['export_id']/'论文.docx')
    assert len(loaded.tables)==1
    assert not any('长表分页验收（续）' in paragraph.text for paragraph in loaded.paragraphs)
    assert loaded.tables[0].rows[0]._tr.trPr.find(qn('w:tblHeader')) is not None
    assert all(table.rows[0].cells[0].text=='指标' for table in loaded.tables)
    data=[row.cells[0].text for table in loaded.tables for row in table.rows[1:]]
    assert data==[f'数据{index}' for index in range(1,71)]


def test_submission_copy_uses_native_pagination_for_long_tables(tmp_path):
    from app import exports
    from app.export_submission import write_submission

    document={'type':'doc','content':[{'type':'table','attrs':{'caption':'检测版长表'},'content':_rows(70)}]}
    write_submission(tmp_path,{'title':'测试论文'},
        [{'section':{'id':'s','title':'系统设计','kind':'body'},'document':document}],
        {},{},{},{},[],{'latin_font':'Times New Roman','font':'宋体','font_size':12},
        'numeric',exports.bibliography_text)
    loaded=Document(tmp_path/'论文_检测提交版.docx')
    assert len(loaded.tables)==1
    assert not any('检测版长表（续）' in paragraph.text for paragraph in loaded.paragraphs)
    assert loaded.tables[0].rows[0]._tr.trPr.find(qn('w:tblHeader')) is not None
    data=[row.cells[0].text for table in loaded.tables for row in table.rows[1:]]
    assert data==[f'数据{index}' for index in range(1,71)]
