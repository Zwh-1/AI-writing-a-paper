"""Selected course typography must survive the real publication/export path."""
from docx import Document
from docx.oxml.ns import qn

from test_workbench import client, project
from app import db, documents, exports
from app.format_rule_styles import compile_rule


def test_reference_heading_and_table_requirements_have_separate_targets():
    rule={'scope':'reference','statement':'参考文献标题使用三号宋体加粗，居中，段前、段后各0.5行，固定行距22pt。',
          'conditions':{'scope_note':'仅针对参考文献标题'}}
    assert compile_rule(rule)['reference_heading']=={'font':'宋体','font_size':16,'bold':True,'alignment':'center',
        'space_before_lines':.5,'space_after_lines':.5,'line_spacing_points':22}
    rule={'scope':'global','statement':'表内中文宋体五号，西文Times New Roman五号；顶线、底线宽度为2.25磅，栏目线宽度为1磅。',
          'conditions':{'scope_note':'仅针对论文表格'}}
    values=compile_rule(rule)['table_body']
    assert values['font_size']==10.5 and values['outer_rule_points']==2.25 and values['header_rule_points']==1
    assert 'body' not in compile_rule(rule)


def test_published_course_format_controls_real_export(client):
    pid=project(client)
    rules=[
        ('global','正文内容中文宋体小四号，西文Times New Roman小四号，首行缩进2字符，固定行距22pt。',''),
        ('global','全文文字颜色为黑色。','仅针对全文文字颜色'),
        ('global','每章标题使用大纲级别一级，居中对齐，小三号宋体加粗。',''),
        ('global','二级标题使用四号宋体加粗，左对齐。\n三级标题使用小四号宋体加粗，左对齐。','仅针对正文二三级标题'),
        ('abstract','中文摘要内容使用小四号楷体，首行缩进2字符，固定行距22pt。','仅针对中文摘要正文'),
        ('abstract_en','英文摘要内容使用小四号Times New Roman，首行缩进2字符，固定行距22pt。','仅针对英文摘要正文'),
        ('abstract_en','20. Keywords 使用小四号Times New Roman加方括号。英文关键词标签。','仅针对英文关键词标签'),
        ('reference','参考文献标题使用三号宋体加粗，居中，固定行距22pt。','仅针对参考文献标题'),
        ('reference','参考文献条目中文宋体五号，西文Times New Roman五号，首行缩进2字符，固定行距18pt。','仅针对参考文献条目'),
        ('global','表内中文宋体五号，西文Times New Roman五号；顶线、底线宽度为2.25磅，栏目线宽度为1磅。','仅针对论文表格'),
    ]
    for scope,statement,note in rules:
        r=client.post(f'/api/v1/projects/{pid}/rules',json={'statement':statement,'scope':scope,'category':'format',
            'modality':'mandatory','state':'confirmed','conditions':{'field':'paper_type','op':'eq','value':'software_system','scope_note':note}})
        assert r.status_code==200,r.text
    r=client.post(f'/api/v1/projects/{pid}/rule-packages');assert r.status_code==200,r.text
    sid=client.post(f'/api/v1/projects/{pid}/sections',json={'title':'系统设计','kind':'system_design'}).json()['id']
    rid=client.post(f'/api/v1/projects/{pid}/references',json={'metadata':{'title':'原文题名','authors':['作者'],'year':'2024'}}).json()['id']
    data=documents.text_document('真实正文')
    data['content'][0]['content'].append({'type':'citation','attrs':{'citationId':rid}})
    data['content'].append({'type':'heading','attrs':{'level':2},'content':[{'type':'text','text':'二级标题没有手工加粗标记'}]})
    data['content'].append({'type':'heading','attrs':{'level':3},'content':[{'type':'text','text':'三级标题没有手工加粗标记'}]})
    data['content'].append({'type':'table','attrs':{'tableStyle':'three-line','caption':'实际字段'},'content':[
        {'type':'tableRow','content':[{'type':'tableHeader','content':[{'type':'paragraph','content':[{'type':'text','text':'字段'}]}]}]},
        {'type':'tableRow','content':[{'type':'tableCell','content':[{'type':'paragraph','content':[{'type':'text','text':'学生编号'}]}]}]},
    ]})
    r=client.put(f'/api/v1/sections/{sid}/content',json={'document':data,'base_revision_id':None});assert r.status_code==200,r.text
    for kind,title,text in [('abstract','摘要','中文摘要正文'),('abstract_en','Abstract','Keywords: soulbound token')]:
        section=client.post(f'/api/v1/projects/{pid}/sections',json={'title':title,'kind':kind}).json()['id']
        r=client.put(f'/api/v1/sections/{section}/content',json={'document':documents.text_document(text),'base_revision_id':None})
        assert r.status_code==200,r.text
    result=exports.export_project(pid,{'include_toc':False})
    doc=Document(exports.DATA/'exports'/result['export_id']/'论文.docx')
    assert doc.styles['Normal'].font.size.pt==12 and doc.styles['Normal'].paragraph_format.line_spacing.pt==22
    assert doc.styles['Heading 1'].font.size.pt==15
    assert doc.styles['Heading 1'].element.rPr.rFonts.get(qn('w:eastAsia'))=='宋体'
    for par in doc.paragraphs:
        if par.style.name in ('Heading 2','Heading 3'):assert par.runs[0].bold is True
    abstract=next(p for p in doc.paragraphs if p.text=='中文摘要正文')
    assert abstract.runs[0]._r.rPr.rFonts.get(qn('w:eastAsia'))=='楷体'
    english=next(p for p in doc.paragraphs if 'soulbound token' in p.text)
    assert english.text.startswith('【Keywords】') and '关键词' not in english.text
    heading=next(p for p in doc.paragraphs if p.text=='参考文献')
    assert heading.runs[0].font.size.pt==16
    reference=next(p for p in doc.paragraphs if p.text.startswith('[1]'))
    assert reference.runs[0].font.size.pt==10.5 and reference.paragraph_format.line_spacing.pt==18
    table=doc.tables[0]
    assert table.cell(1,0).paragraphs[0].runs[0].font.size.pt==10.5
    assert table._tbl.tblPr.find(qn('w:tblBorders')).find(qn('w:top')).get(qn('w:sz'))=='18'
    assert table.cell(0,0)._tc.tcPr.find(qn('w:tcBorders')).find(qn('w:bottom')).get(qn('w:sz'))=='8'
    for color in doc.element.iter(qn('w:color')):assert color.get(qn('w:val'))=='000000' and len(color.attrib)==1
