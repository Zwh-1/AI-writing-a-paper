"""Evidence identity regressions for formulas and Word auxiliary parts."""
import io,zipfile
import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from reportlab.pdfgen import canvas
from test_workbench import client,project
from test_literature_parse_contracts import pdf
from app import parsers,db,knowledge_units,security
from app.docx_reading import extra_blocks
from app.parse_contracts import rendition,coverage


def test_docx_footnote_survives_and_converted_pages_have_distinct_identity(client):
    doc=Document();paragraph=doc.add_paragraph('Body sentence with a note.');run=paragraph.add_run();reference=OxmlElement('w:footnoteReference');reference.set(qn('w:id'),'1');run._r.append(reference)
    raw=io.BytesIO();doc.save(raw);result=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw.getvalue())) as src,zipfile.ZipFile(result,'w') as dst:
        for item in src.infolist():dst.writestr(item,src.read(item.filename))
        dst.writestr('word/footnotes.xml','<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:footnote w:id="1"><w:p><w:r><w:t>Unique footnote evidence 42</w:t></w:r></w:p></w:footnote></w:footnotes>')
    data=result.getvalue();extra=extra_blocks(data)
    assert extra[0]['note_id']=='1' and extra[0]['part']=='word/footnotes.xml'
    pid=project(client);f,_=parsers.register_file(pid,'notes.docx',data);parsers.parse_file(f['id'],native_only=True)
    parsed=knowledge_units.build(pid,f['id']);units=[knowledge_units.get(pid,u['id']) for u in parsed['units']]
    assert any('Unique footnote evidence 42' in u['text'] and u['locator'].get('part')=='word/footnotes.xml' for u in units)
    before=rendition(f);assert before['physical'] is False
    (security.DATA/'previews'/(f['sha256']+'-office.pdf')).write_bytes(pdf(2))
    after=rendition(f);assert after['physical'] and after['pages']==2 and after['id']!=before['id']
    with pytest.raises(ValueError,match='超出真实原件'):coverage(f,[{'page':3,'text':'Invented converted page','excluded_from_body':False}])


def test_formula_retains_script_glyph_positions():
    stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800))
    c.setFont('Helvetica',12);c.drawString(40,700,'n');c.setFont('Helvetica',8);c.drawString(47,696,'A')
    c.setFont('Helvetica',12);c.drawString(57,700,' = x');c.setFont('Helvetica',8);c.drawString(80,706,'2');c.save()
    page=list(parsers.parse_pages(stream.getvalue(),'.pdf'))[0]
    formulas=[block for block in page['blocks'] if block['kind']=='formula'];assert formulas
    glyphs=[g for block in formulas for g in block['glyphs']]
    assert any(g['text']=='A' and g['script']=='subscript' for g in glyphs)
    assert any(g['text']=='2' and g['script']=='superscript' for g in glyphs)
    assert all(len(g['bbox'])==4 for g in glyphs)
