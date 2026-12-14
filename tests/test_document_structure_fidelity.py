"""Structure fidelity, context and source offsets, without model inference."""
import io
import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from app import document_structure as structure


def document(data,monkeypatch):
    from app import security
    class Blob:
        def read_bytes(self):return data
    monkeypatch.setattr(security,'safe_object',lambda sha:Blob())
    return list(structure.docx_pages({'sha256':'fixture'}))[0]


def save(doc):
    output=io.BytesIO();doc.save(output);return output.getvalue()


def test_custom_based_on_heading_retains_parent_and_level(monkeypatch):
    doc=Document();doc.add_heading('研究方法',1)
    style=doc.styles.add_style('Custom Research Subsection',WD_STYLE_TYPE.PARAGRAPH)
    style.base_style=doc.styles['Heading 2']
    doc.add_paragraph('样本适用范围',style);doc.add_paragraph('仅适用于单用户条件。')
    page=document(save(doc),monkeypatch)
    blocks=page['blocks']
    assert blocks[1]['kind']=='heading' and blocks[1]['level']==2
    assert blocks[2]['heading_path']==['研究方法','样本适用范围']


def test_explicit_outline_level_beats_body_style(monkeypatch):
    doc=Document();p=doc.add_paragraph('未编号的系统设计')
    level=OxmlElement('w:outlineLvl');level.set(qn('w:val'),'0');p._p.get_or_add_pPr().append(level)
    page=document(save(doc),monkeypatch)
    assert page['blocks'][0]['kind']=='heading'


def test_merged_table_has_one_anchor_cell_and_spans(monkeypatch):
    doc=Document();table=doc.add_table(rows=3,cols=3)
    table.cell(0,0).merge(table.cell(0,2)).text='共同表头'
    table.cell(1,0).merge(table.cell(2,0)).text='分组合并'
    table.cell(1,1).text='A';table.cell(1,2).text='12'
    table.cell(2,1).text='B';table.cell(2,2).text='24'
    page=document(save(doc),monkeypatch);block=page['blocks'][0]
    text=page['text'][block['start']:block['end']]
    assert text.count('共同表头')==text.count('分组合并')==1
    cells=block['cells']
    assert any(c['text']=='共同表头' and c['colspan']==3 for c in cells)
    assert any(c['text']=='分组合并' and c['rowspan']==2 for c in cells)
    assert all(text[c['start_cp']:c['end_cp']]==c['text'] for c in cells)


def test_hyperlinks_and_office_math_are_not_silently_lost(monkeypatch):
    doc=Document();p=doc.add_paragraph('参见')
    link=OxmlElement('w:hyperlink');run=OxmlElement('w:r');t=OxmlElement('w:t');t.text='限定条件原文';run.append(t);link.append(run);p._p.append(link)
    math=OxmlElement('m:oMath');mr=OxmlElement('m:r');mt=OxmlElement('m:t');mt.text='x=12';mr.append(mt);math.append(mr);p._p.append(math)
    page=document(save(doc),monkeypatch)
    assert '限定条件原文' in page['text'] and 'x=12' in page['text']
    assert page['blocks'][0]['formulas'][0]['omml']


def test_native_block_issues_and_heading_level_survive_unit_creation():
    page={'number':1,'text':'结构候选','origin':'ooxml_structure','blocks':[{'start':0,'end':4,'kind':'heading','level':2,'issues':['unresolved_cell_merge']} ]}
    unit=list(structure.candidates(page,'paragraphs'))[0]
    assert 'unresolved_cell_merge' in unit['issues'] and unit['locator']['level']==2


def pdf_bytes(pages):
    from reportlab.pdfgen import canvas
    output=io.BytesIO();c=canvas.Canvas(output,pagesize=(600,800))
    for lines in pages:
        c.setFont('Helvetica',10)
        for index,text in enumerate(lines):c.drawString(40,650-index*16,text)
        c.showPage()
    c.save();return output.getvalue()


def test_toc_role_does_not_leak_to_next_body_page():
    from app.pdf_extraction import extract_pdf
    pages=list(extract_pdf(pdf_bytes([['Contents','Chapter One ........ 2'],['This paragraph begins the actual body and keeps all the stated experimental conditions.']])))
    assert all(b.get('section_role')!='toc' for b in pages[1]['blocks'])


def test_pdf_list_items_remain_distinct_from_adjacent_paragraphs():
    from app.pdf_extraction import extract_pdf
    page=list(extract_pdf(pdf_bytes([['- only synthetic records were used.','- no production deployment was measured.']])))[0]
    blocks=[b for b in page['blocks'] if b['kind']=='paragraph']
    assert len(blocks)==2 and all(b.get('block_role')=='list_item' for b in blocks)


def test_caption_and_note_relationships_reach_unit_locator(monkeypatch):
    doc=Document();doc.add_heading('实验结果',1);doc.add_paragraph('表 1 模拟验证结果',style='Caption')
    table=doc.add_table(rows=2,cols=2);table.cell(0,0).text='对象';table.cell(0,1).text='数量';table.cell(1,0).text='模拟记录';table.cell(1,1).text='12'
    doc.add_paragraph('注：仅为单用户合成数据，不代表生产测试。')
    page=document(save(doc),monkeypatch)
    units=list(structure.candidates(page,'paragraphs'));unit=next(u for u in units if u['kind']=='table')
    assert unit['locator']['table_structure']['caption']=='表 1 模拟验证结果'
    assert any(r['relation']=='note' for r in unit['locator']['context_links'])
    assert unit['locator']['section_role']=='results'


def test_markdown_sections_and_fenced_code_keep_boundaries(monkeypatch):
    from app import security,db
    data='# 研究方法\n\n仅为模拟数据。\n\n## 适用范围\n\n```python\nx = 1\n\ny = 2\n```\n\n限制条件必须保留。'
    class Blob:
        def read_bytes(self):return data.encode()
    monkeypatch.setattr(security,'safe_object',lambda sha:Blob())
    monkeypatch.setattr(db,'rows',lambda *a,**kw:[])
    monkeypatch.setattr(db,'setting',lambda *a,**kw:{})
    pages=structure.extract({'id':'fixture','sha256':'fixture','extension':'.md','name':'方法.md'})
    units=[u for page in pages for u in structure.candidates(page,'paragraphs')]
    code=[u for u in units if 'x = 1' in u['text']]
    assert len(code)==1 and 'y = 2' in code[0]['text']
    assert units[-1]['heading_path']==['研究方法','适用范围']


def test_cross_page_continuation_is_linked_without_merging_source_text():
    from app.document_context import enrich
    pages=[{'number':1,'text':'The measured result is valid only under','origin':'pdf_geometry_order','blocks':[{'start':0,'end':38,'kind':'paragraph'}]},
           {'number':2,'text':'the single-user condition.','origin':'pdf_geometry_order','blocks':[{'start':0,'end':26,'kind':'paragraph'}]}]
    original=[p['text'] for p in pages]
    enrich(pages)
    assert [p['text'] for p in pages]==original
    assert any(r['relation']=='possible_continuation' for r in pages[0]['blocks'][0]['context_links'])


def test_comment_zero_and_footnote_zero_are_retained_as_separate_sources():
    from app.docx_reading import extra_blocks
    import zipfile
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as z:
        z.writestr('word/comments.xml','<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:comment w:id="0"><w:p><w:r><w:t>首条批注需要核对</w:t></w:r></w:p></w:comment></w:comments>')
        z.writestr('word/footnotes.xml','<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:footnote w:id="0"><w:p><w:r><w:t>完整限定条件</w:t></w:r></w:p></w:footnote></w:footnotes>')
    result=extra_blocks(stream.getvalue())
    assert len(result)==2 and result[0]['section_role']=='annotation'


def test_word_list_style_declares_numbering(monkeypatch):
    doc=Document();doc.add_paragraph('仅使用模拟数据',style='List Bullet')
    page=document(save(doc),monkeypatch)
    assert page['blocks'][0]['block_role']=='list_item' and page['blocks'][0]['list_structure']['num_id']


def test_markdown_table_preserves_header_cell_offsets_and_escaped_pipe():
    from app.text_structure import blocks
    text='| 对象 | 数量 |\n| --- | ---: |\n| A\\|B | 12 |\n'
    result=blocks(text,True)
    assert len(result)==1 and result[0]['kind']=='table'
    assert result[0]['table_structure']['header_rows']==[0]
    for cell in result[0]['cells']:assert text[cell['start_cp']:cell['end_cp']]==cell['text']
    assert any(c['text']=='A\\|B' for c in result[0]['cells'])


def test_long_text_splits_at_complete_blocks_with_no_loss():
    from app.text_structure import pages
    text='第一段条件必须保留。'*1100+'\n\n'+'第二段结论。'*1100
    result=list(pages(text,target=12000))
    assert ''.join(p['text'] for p in result)==text and len(result)==2
    assert result[0]['text'].endswith('\n\n')


from test_workbench import client,project


def test_table_read_exposes_heading_and_required_caption_and_note_handles(client):
    from app import parsers,knowledge_units,document_reading
    pid=project(client);doc=Document();doc.add_heading('实验结果',1);doc.add_paragraph('表 1 测试结果',style='Caption')
    table=doc.add_table(rows=2,cols=2);table.cell(0,0).text='样本';table.cell(0,1).text='数量';table.cell(1,0).text='合成数据';table.cell(1,1).text='12'
    doc.add_paragraph('注：仅适用于单用户，不代表生产实测。')
    original,_=parsers.register_file(pid,'结构保真.docx',save(doc));parsers.parse_file(original['id'])
    parsed=knowledge_units.build(pid,original['id']);unit=next(u for u in parsed['units'] if u['kind']=='table')
    reading=document_reading.create(pid,{'file_id':original['id'],'question':'测试数据适用什么范围？'})
    result=document_reading.read_range(pid,reading['id'],{'ordinal_start':unit['ordinal'],'ordinal_end':unit['ordinal']})
    assert result['passages'][0]['heading_path']==['实验结果']
    assert {'caption','note'} <= {c['relation'] for c in result['context_requirements']}
    assert all(c['status']=='requires_explicit_read' for c in result['context_requirements'])


def test_partial_table_locator_keeps_requested_cell_only_and_points_to_header():
    from app.document_context import read_locator
    locator={'table_structure':{'header_rows':[0]},'cells':[
        {'row':0,'column':0,'text':'Header','start_cp':0,'end_cp':6},
        {'row':1,'column':0,'text':'long-value'*1000,'start_cp':7,'end_cp':10007}]}
    result=read_locator(locator,10,30,10007)
    assert len(result['cells'])==1 and len(result['cells'][0]['excerpt'])==20
    assert result['required_context_ranges']==[{'start_cp':0,'end_cp':6,'relation':'table_header'}]
    assert len(locator['cells'][1]['text'])==10000


def test_unit_read_context_references_respect_excluded_notes(client):
    from app import parsers,knowledge_units,db
    pid=project(client);doc=Document();doc.add_paragraph('表 1 数据',style='Caption')
    t=doc.add_table(rows=1,cols=1);t.cell(0,0).text='仅为模拟样本'
    doc.add_paragraph('注：包含必须核对的限制。')
    original,_=parsers.register_file(pid,'表注上下文.docx',save(doc));parsers.parse_file(original['id'])
    parsed=knowledge_units.build(pid,original['id']);table=next(u for u in parsed['units'] if u['kind']=='table')
    note=next(u for u in parsed['units'] if u['ordinal']>table['ordinal'])
    db.execute("UPDATE knowledge_units SET review_state='excluded' WHERE id=?",(note['id'],))
    result=knowledge_units.read(pid,table['id'],remote=True,before=0,after=0)
    required=next(r for r in result['context_requirements'] if r['relation']=='note')
    assert required['available'] is False and 'cells' not in required['locator']
    assert all('限制' not in str(r) for r in result['context_requirements'])


def test_pdf_figure_labels_retain_geometric_figure_context():
    from app.document_context import enrich
    text='Fig. 1 Architecture\nInput\nOutput\n[diagram]'
    page={'number':1,'origin':'pdf_geometry_order','text':text,'blocks':[
        {'start':0,'end':20,'kind':'caption','bbox':[10,100,100,110]},
        {'start':20,'end':26,'kind':'paragraph','bbox':[200,120,240,130],'containing_figure_bbox':[150,100,500,500],'block_role':'figure_label'},
        {'start':26,'end':33,'kind':'paragraph','bbox':[300,200,350,210],'containing_figure_bbox':[150,100,500,500],'block_role':'figure_label'},
        {'start':33,'end':42,'kind':'figure','bbox':[150,100,500,500]}]}
    enrich([page])
    assert any(link['relation']=='figure_context' for link in page['blocks'][1]['context_links'])
    assert any(link['relation']=='caption' for link in page['blocks'][-1]['context_links'])


def test_pdf_like_table_locator_does_not_duplicate_full_table_payload():
    page={'number':1,'origin':'pdf_geometry_order','text':'A | 12','blocks':[
        {'start':0,'end':6,'kind':'table','table_structure':{'text':'A | 12','cells':[{'text':'A'}],'rows':1},'cells':[{'text':'A'}]}]}
    unit=list(structure.candidates(page,'paragraphs'))[0]
    assert 'text' not in unit['locator']['table_structure'] and 'cells' not in unit['locator']['table_structure']


def test_pdf_indented_first_line_joins_its_continuation_but_next_paragraph_does_not():
    from reportlab.pdfgen import canvas
    from app.pdf_extraction import extract_pdf
    stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800));c.setFont('Helvetica',10)
    c.drawString(54,650,'The first paragraph begins with an indent and')
    c.drawString(40,636,'continues with its original limitation.')
    c.drawString(54,622,'A distinct indented paragraph starts here.')
    c.showPage();c.save();page=list(extract_pdf(stream.getvalue()))[0]
    paragraphs=[page['text'][b['start']:b['end']] for b in page['blocks'] if b['kind']=='paragraph']
    assert len(paragraphs)==2 and 'continues' in paragraphs[0] and 'distinct' in paragraphs[1]


def test_bold_labels_inside_a_pdf_figure_do_not_become_document_sections():
    from reportlab.pdfgen import canvas
    from app.pdf_extraction import extract_pdf
    stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800))
    c.rect(100,300,350,250);c.setFont('Helvetica-Bold',14);c.drawString(130,480,'Data collection')
    c.setFont('Helvetica',10);c.drawString(100,270,'Fig. 1 Workflow')
    c.drawString(40,230,'The following body paragraph describes the actual method.')
    c.showPage();c.save();page=list(extract_pdf(stream.getvalue()))[0]
    labels=[b for b in page['blocks'] if b.get('block_role')=='figure_label']
    assert labels and all(b['kind']!='heading' for b in labels)
    body=next(b for b in page['blocks'] if 'following body' in page['text'][b['start']:b['end']])
    assert not any('Data collection' in h for h in body['heading_path'])


def test_summary_input_preserves_structured_units_and_table_context(client):
    from app import parsers,knowledge_units,material_summary
    pid=project(client);doc=Document();doc.add_heading('研究方法',1);doc.add_paragraph('仅适用于模拟环境。')
    table=doc.add_table(rows=2,cols=2);table.cell(0,0).merge(table.cell(0,1)).text='数据范围';table.cell(1,0).text='合成样本';table.cell(1,1).text='12'
    original,_=parsers.register_file(pid,'总结结构.docx',save(doc));parsers.parse_file(original['id']);knowledge_units.build(pid,original['id'])
    _,pages,_=material_summary.source(original['id'])
    assert pages[0]['structures']
    payload=material_summary.bounded_page_chunks(pages,material_summary.DEFAULT,original['name'])
    units=[u for chunk in payload for part in chunk for u in part.get('structures',[])]
    assert any(u['kind']=='table' and u['table']['merged_cells'] for u in units)
    assert any(u['heading_path']==['研究方法'] for u in units)
    assert ''.join(part['text'] for chunk in payload for part in chunk)==pages[0]['text'].strip()


def test_summary_subdivision_scopes_metadata_and_retains_every_character():
    from app import material_summary as summary,db
    from app.source_payload import token_upper_bound
    text='仅为模拟条件，不能视为生产结果。'*180
    pages=[{'page_number':1,'title':'实验条件','text':text,'notes':'','structures':[
        {'unit_id':str(i),'kind':'paragraph','char_start':i*180,'char_end':min(len(text),(i+1)*180),'heading_path':['实验条件']}
        for i in range((len(text)+179)//180)]}]
    cfg={**summary.DEFAULT,'context_limit':6000,'max_output_tokens':1024}
    chunks=summary.bounded_page_chunks(pages,cfg,'条件.txt')
    assert ''.join(p['text'] for group in chunks for p in group)==text
    for group in chunks:
        assert token_upper_bound(summary.SYSTEM,db.dumps({'name':'条件.txt','material_pages':group}))+1024<=6000
        for part in group:
            assert all(unit['char_start']<part['char_start']+len(part['text']) and unit['char_end']>part['char_start'] for unit in part['structures'])


def test_caption_inheriting_heading_style_does_not_change_following_section(monkeypatch):
    doc=Document();doc.styles['Caption'].base_style=doc.styles['Heading 1']
    doc.add_heading('研究方法',1);doc.add_paragraph('表 1 数据集',style='Caption');doc.add_paragraph('仅为模拟数据。')
    page=document(save(doc),monkeypatch)
    assert page['blocks'][1]['kind']=='caption' and page['blocks'][-1]['heading_path']==['研究方法']


def test_false_ooxml_header_flag_is_not_a_declared_header(monkeypatch):
    doc=Document();table=doc.add_table(rows=1,cols=1);table.cell(0,0).text='普通数据行'
    flag=OxmlElement('w:tblHeader');flag.set(qn('w:val'),'0');table.rows[0]._tr.get_or_add_trPr().append(flag)
    page=document(save(doc),monkeypatch)
    assert page['blocks'][0]['table_structure']['header_rows']==[]


def test_review_confirmation_alone_does_not_invalidate_summary_source(client):
    from app import parsers,knowledge_units,material_summary,db
    pid=project(client);doc=Document();doc.add_heading('研究方法',1);doc.add_paragraph('仅为模拟数据的限定条件。')
    original,_=parsers.register_file(pid,'独立核对状态.docx',save(doc));parsers.parse_file(original['id']);parsed=knowledge_units.build(pid,original['id'])
    before=material_summary.source(original['id'])[2]
    db.execute("UPDATE knowledge_units SET review_state='reviewed' WHERE parse_id=?",(parsed['id'],))
    assert material_summary.source(original['id'])[2]==before


def test_provider_layout_adoption_preserves_nested_headings_and_context(client,monkeypatch):
    from app import db,parsing_service as ps,knowledge_units,material_summary,model_install
    from test_literature_parse_contracts import original,result
    monkeypatch.setattr(model_install,'status',lambda *a,**kw:{'ready':False})
    pid=project(client);source=original(pid,1)
    rec=result(pid,source,[{'page':1,'type':'heading','text':'1 Methods','level':1},
        {'page':1,'type':'heading','text':'1.1 Conditions','level':2},
        {'page':1,'type':'table_caption','text':'Table 1 Synthetic sample'},
        {'page':1,'type':'table','table_body':'<table><tr><th>Case</th><th>Count</th></tr><tr><td>Single user</td><td>12</td></tr></table>'},
        {'page':1,'type':'paragraph','text':'Note: synthetic data only.'}])
    adopted=ps.adopt(pid,rec['id'],rec['revision'])
    table=next(u for u in knowledge_units.parse_detail(pid,adopted['parse_id'])['units'] if u['kind']=='table')
    value=knowledge_units.get(pid,table['id'])
    assert value['heading_path']==['1 Methods','1.1 Conditions']
    assert {'caption','note'}<={l['relation'] for l in value['locator']['context_links']}
    pages=material_summary.source(source['id'])[1]
    assert any(u['kind']=='table' and u['table']['header_cells'] for u in pages[0]['structures'])
    from app.layout_structure import legacy_engine
    db.execute('UPDATE knowledge_parses SET engine=? WHERE id=?',(legacy_engine(rec),adopted['parse_id']))
    preview=ps.result_preview(pid,rec['id'])
    assert preview['adopted'] and preview['structure_upgrade_available']
    upgraded=ps.adopt(pid,rec['id'],rec['revision'])
    assert upgraded['parse_id']!=adopted['parse_id'] and db.one('SELECT id FROM knowledge_parses WHERE id=?',(adopted['parse_id'],))
