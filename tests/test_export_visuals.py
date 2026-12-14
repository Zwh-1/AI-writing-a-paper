"""Regressions from the November 29 thesis, including Word field refresh."""
from copy import deepcopy
import io
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PIL import Image
from app import db
from app.export_visuals import normalize_notes, representation, placed_width
from app.visual_delivery import quality
from app.paper_tables import table_node, table_column_weights


def test_caption_cleanup_preserves_the_sequence_field_and_its_text_runs():
    from app.visual_balance import normalize_captions
    doc=Document();p=doc.add_paragraph('表 ')
    for kind in ('begin','separate'):
        item=OxmlElement('w:fldChar');item.set(qn('w:fldCharType'),kind);p.add_run()._r.append(item)
    p.add_run('10')
    item=OxmlElement('w:fldChar');item.set(qn('w:fldCharType'),'end');p.add_run()._r.append(item)
    p.add_run(' 测试设计与执行状态')
    assert normalize_captions(doc.element)==1
    texts=list(p._p.iter(qn('w:t')))
    assert [t.text for t in texts]==['表 ','10',' 测试用例与判定']
    texts[1].text='11'  # What Word does when updating the SEQ field.
    assert p.text=='表 11 测试用例与判定'
    assert normalize_captions(doc.element)==0


def test_export_removes_inherited_auto_note_without_mutating_source():
    spec={'kind':'three_line_table','title':'字段设计','headers':['字段','含义'],'rows':[['id','标识']],'note':'自动说明'}
    node=table_node(spec,'asset');node['attrs']['assetVersionId']='pinned'
    source={'type':'doc','content':[node]};original=deepcopy(source)
    assets={'pinned':{'id':'asset','metadata':{'generator':'paper-visuals-v1','spec':spec,'writing_task_id':'old-task'}}}
    exported,changes=normalize_notes(source,{'id':'section'},None,{'id':'project'},assets)
    assert exported['content'][0]['attrs']['note']==''
    assert changes[0]['asset_version_id']=='pinned' and source==original
    assets['pinned']['metadata']['spec']={**spec,'note':'older source note'}
    exported,changes=normalize_notes(source,{'id':'section'},None,{'id':'project'},assets)
    assert exported==source and not changes  # A manual edit must survive.


def test_rebuild_uses_frozen_spec_and_produces_matching_cropped_vector():
    from lxml import etree
    asset={'id':'old','sha256':'source-hash','metadata':{'generator':'paper-visuals-v1','renderer_version':4,
        'spec':{'kind':'module','title':'唯一题注','nodes':[{'id':'a','label':'授权入口'},{'id':'b','label':'身份检查'}],
                'edges':[{'source':'a','target':'b'}]}}}
    before=deepcopy(asset);rendered=representation(asset)
    image=Image.open(io.BytesIO(rendered['png']));root=etree.fromstring(rendered['svg'])
    _,_,w,h=map(float,root.get('viewBox').split())
    assert abs(image.width/image.height-w/h)<.01
    assert '唯一题注' not in rendered['svg'].decode()
    assert asset==before and rendered['provenance']['source_renderer_version']==4
    width=placed_width(rendered['metadata'],image.size,150,227)
    assert quality(rendered['metadata'],width)['text_status']=='pass'
    assert quality(rendered['metadata'],width)['resolution_status']=='pass'
    for meta in [{'generator':'images'}, {'generator':'paper-visuals-v1','spec':asset['metadata']['spec'],'visual_representation':'raster'}]:
        assert representation({'metadata':meta}) is None


def test_long_identifiers_get_width_without_expanding_dash_only_columns():
    spec={'title':'字段','headers':['字段','类型','默认值','说明'],'rows':[
        ['id','INT','—','—'],['userId','VARCHAR(36)','—','—'],['studentAccountAddress','VARCHAR(42) CHARACTER SET ascii','—','—']]}
    weights=table_column_weights(table_node(spec)['content'],4)
    assert weights[0]>weights[3]*2 and weights[1]>weights[3]*2
    assert table_column_weights(table_node(spec)['content'],4,[4,3,2,1])==[4,3,2,1]

def test_physical_widths_keep_short_chinese_columns_readable():
    from app.paper_tables import table_column_widths
    node=table_node({'title':'字段','headers':['字段','数据类型','约束','默认值','说明'],
        'rows':[['studentAccountAddress','VARCHAR(42) CHARACTER SET ascii','非空 / 外键','CURRENT_TIMESTAMP(3)','该链信誉分缓存']]})
    widths=table_column_widths(node['content'],5,150,font_size=10.5)
    assert min(widths)>=15 and abs(sum(widths)-150)<.01
    assert widths[0]>25 and widths[1]>25
    doc=Document();table=doc.add_table(rows=2,cols=2)
    from app.paper_tables import style_three_line
    style_three_line(table)
    assert all(p.paragraph_format.keep_with_next for c in table.rows[0].cells for p in c.paragraphs)
    assert not any(p.paragraph_format.keep_with_next for c in table.rows[1].cells for p in c.paragraphs)


def test_native_export_rebuilds_legacy_figures_and_suppresses_legacy_notes(env,monkeypatch):
    from app import documents,exports,security
    from app.paper_visuals import create_visual,TEMPLATES
    from pathlib import Path
    import json,zipfile
    source=create_visual(env['pid'],{'spec':TEMPLATES['flowchart']})
    raw=db.one('SELECT * FROM artifacts WHERE id=?',(source['id'],))
    metadata=db.loads(raw['metadata']);metadata['renderer_version']=4
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(metadata),source['id']))
    db.execute('UPDATE asset_versions SET metadata=? WHERE id=?',(db.dumps(metadata),source['node']['attrs']['assetVersionId']))
    spec={'kind':'three_line_table','title':'字段说明','headers':['字段','含义'],'rows':[['id','标识']],'note':'旧的自动表注'}
    table=create_visual(env['pid'],{'spec':spec});raw_table=db.one('SELECT * FROM artifacts WHERE id=?',(table['id'],))
    table_metadata=db.loads(raw_table['metadata']);table_metadata['writing_task_id']='legacy'
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(table_metadata),table['id']))
    db.execute('UPDATE asset_versions SET metadata=? WHERE id=?',(db.dumps(table_metadata),table['node']['attrs']['assetVersionId']))
    section=security.require_section(env['sid'])
    rev=documents.save(section,{'type':'doc','content':[source['node'],table['node']]},section['current_revision_id'])
    monkeypatch.setattr(exports,'renderer',lambda:None)
    result=exports.export_project(env['pid'],{'pdf':False});folder=exports.DATA/'exports'/result['export_id']
    report=json.loads((folder/'检查报告.json').read_text(encoding='utf8'))
    assert report['figure_delivery'][0]['representation']['source_renderer_version']==4
    assert report['figure_delivery'][0]['text_status']=='pass'
    assert len(report['table_note_policy']['suppressed'])==1
    assert not any(p.text.startswith('注：') for p in Document(folder/'论文.docx').paragraphs)
    assert '旧的自动表注' not in (folder/'论文.md').read_text(encoding='utf8')
    original=db.one('SELECT * FROM revisions WHERE id=?',(rev['id'],))
    assert '旧的自动表注' in original['document']
    assert db.loads(db.one('SELECT metadata FROM artifacts WHERE id=?',(source['id'],))['metadata'])['renderer_version']==4

from test_writing_agent import env
from test_workbench import client

def test_technical_cells_wrap_at_identifiers_without_losing_characters():
    from app.paper_tables import wrap_technical_cell
    doc=Document();p=doc.add_paragraph("ENUM('ACADEMIC','COMPETITION','VOLUNTEER','SKILL','RESEARCH')")
    original=p.text
    wrap_technical_cell(p,45,10.5)
    assert p.text.replace('\n','')==original
    assert any('COMPETITION' in line for line in p.text.splitlines())
    assert any('VOLUNTEER' in line for line in p.text.splitlines())
    p=doc.add_paragraph('VARCHAR(42) CHARACTER SET ascii')
    original=p.text;wrap_technical_cell(p,32,10.5)
    assert p.text.replace('\n','')==original and 'CHARACTER' in [line.strip() for line in p.text.splitlines()]
