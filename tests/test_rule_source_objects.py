import io,zipfile
from app.rule_source_objects import graph,blocks

def test_ppt_shapes_images_and_group_geometry_are_retained():
    xml='''<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:cSld><p:spTree><p:grpSp><p:nvGrpSpPr><p:cNvPr id="1" name="Group"/></p:nvGrpSpPr><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/></p:nvSpPr><p:spPr><a:xfrm><a:off x="10" y="20"/><a:ext cx="300" cy="40"/></a:xfrm></p:spPr><p:txBody><a:p><a:r><a:t>目录要求</a:t></a:r></a:p></p:txBody></p:sp><p:pic><p:nvPicPr><p:cNvPr id="3" name="Rules"/></p:nvPicPr><p:blipFill><a:blip r:embed="rId1"/></p:blipFill></p:pic></p:grpSp></p:spTree></p:cSld></p:sld>'''
    raw=io.BytesIO()
    with zipfile.ZipFile(raw,'w') as z:z.writestr('ppt/slides/slide1.xml',xml);z.writestr('ppt/media/image1.png',b'original image bytes')
    with zipfile.ZipFile(io.BytesIO(raw.getvalue())) as z:g=graph(z,'ppt/slides/slide1.xml',{'rId1':('ppt/media/image1.png','image')},'目录要求')
    assert len(g['nodes'])==3 and g['nodes'][1]['bbox']==[10,20,300,40]
    assert g['nodes'][1]['parent_group']=='ppt/slides/slide1.xml#1'
    assert g['nodes'][2]['images'][0]['sha256']
    assert blocks(g)[0]['start']==0 and blocks(g)[0]['end']==4
    assert g['entire_slide_visually_verified'] is False
