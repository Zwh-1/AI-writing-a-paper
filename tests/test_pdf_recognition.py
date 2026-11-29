"""PDF regressions: columns, furniture, visual regions and unreliable OCR."""
import importlib.util
import io
import os
from pathlib import Path

import pytest
from PIL import Image
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader

from test_workbench import client, project
from app import db, parsers, security, local_ocr, document_structure, parsing_service, tasks
from services.pdf_layout import reading_order, split_ocr_lines, text_issues, marginalia


def paper(pages=3, picture=False):
    stream=io.BytesIO()
    pdf=canvas.Canvas(stream,pagesize=(600,800))
    for page in range(pages):
        pdf.drawString(40,775,'Journal of PDF Research')
        pdf.drawString(40,735,'A full width heading that spans across both of the article columns')
        # Deliberately interleaved content-stream order reproduces the bug.
        for row in range(4):
            pdf.drawString(40,690-row*30,f'LEFT {row+1}: Column text in order.')
            pdf.drawString(330,690-row*30,f'RIGHT {row+1}: More article text.')
        pdf.drawString(40,400,'E = mc2')
        if picture:
            image=Image.new('RGB',(100,60),'navy')
            pdf.drawImage(ImageReader(image),40,220,width=100,height=60)
        pdf.drawString(40,20,f'Copyright PDF Research 2026 - {page+1}')
        pdf.drawString(300,10,str(page+1))
        pdf.showPage()
    pdf.save()
    return stream.getvalue()


def test_native_columns_and_repeated_margins():
    pages=list(parsers.parse_pages(paper(),'.pdf'))
    for page in pages:
        text=page['text']
        assert text.index('LEFT 4')<text.index('RIGHT 1')
        assert text.index('heading')<text.index('LEFT 1')
        assert 'Journal of' not in text and 'Copyright' not in text
        assert 'E = mc2' in text
        assert len(page['excluded_marginalia'])==3
        assert all(block['bbox'] for block in page['blocks'])


def test_structured_reading_uses_same_pdf_order(client):
    pid=project(client)
    original,_=parsers.register_file(pid,'columns.pdf',paper())
    pages=list(document_structure.pdf_pages(original))
    assert pages[0]['text'].index('LEFT 4')<pages[0]['text'].index('RIGHT 1')
    assert pages[0]['coordinate_system']=='pdf_points_top_left'
    assert 'Journal of' not in pages[0]['text']
    candidates=list(document_structure.candidates(pages[0],'paragraphs'))
    assert any(candidate['kind']=='formula' for candidate in candidates)
    assert any('formula_needs_original_review' in candidate['issues'] for candidate in candidates)


def test_native_images_have_bytes_and_locatable_figure(client):
    page=list(parsers.parse_pages(paper(1,picture=True),'.pdf'))[0]
    assert page['visual'] and page['images']
    assert security.safe_object(page['images'][0]['sha256']).read_bytes()
    figure=next(block for block in page['blocks'] if block['kind']=='figure')
    assert figure['bbox']==pytest.approx([40,520,140,580])
    assert '图片区域' in page['text'][figure['start']:figure['end']]


@pytest.mark.parametrize('text',['hello\ufffd','a\ue012b','(cid:123) text','bad\x00mapping'])
def test_unreliable_character_maps_are_reported(text):
    assert 'unreliable_character_mapping' in text_issues(text)


def line(text,x,y,width=150):
    return {'text':text,'words':[{'text':text,'box':{'x':x,'y':y,'width':width,'height':12}}]}


def test_ocr_splits_merged_columns_and_reads_down_each_column():
    lines=[]
    for index in range(4):
        lines.append({'text':f'L{index} R{index}','words':line(f'L{index}',40,80+index*20)['words']+line(f'R{index}',330,80+index*20)['words']})
    result=reading_order(split_ocr_lines(lines,600),600)
    assert [item['text'] for item in result]==['L0','L1','L2','L3','R0','R1','R2','R3']


def test_spanning_heading_between_column_sections():
    items=[{'text':text,'bbox':box} for text,box in [
        ('title',[40,10,570,30]),('L1',[40,50,200,60]),('R1',[330,50,500,60]),
        ('L2',[40,80,200,90]),('R2',[330,80,500,90]),('middle',[40,110,570,130]),
        ('L3',[40,150,200,160]),('R3',[330,150,500,160]),('L4',[40,180,200,190]),('R4',[330,180,500,190])]]
    assert [item['text'] for item in reading_order(items,600)]==['title','L1','L2','R1','R2','middle','L3','L4','R3','R4']


def test_single_column_and_body_numbers_are_not_removed():
    lines=[line('Unique heading',40,15),line('2026',40,300),line('Body text',40,340)]
    assert marginalia([{'lines':lines,'height':800}])==[set()]
    assert [item['text'] for item in reading_order(lines,600)]==['Unique heading','2026','Body text']


def test_numbered_list_is_not_mistaken_for_two_columns():
    items=[]
    for index in range(4):
        items.extend([line(str(index+1),60,100+index*30,width=10),line('List body text',150,100+index*30,width=350)])
    result=reading_order(items,600)
    assert [item['text'] for item in result]==['1','List body text','2','List body text','3','List body text','4','List body text']


def test_native_table_cells_are_not_reordered_as_columns():
    stream=io.BytesIO();pdf=canvas.Canvas(stream,pagesize=(600,800))
    for x in (40,250,500):pdf.line(x,400,x,500)
    for y in (400,450,500):pdf.line(40,y,500,y)
    pdf.drawString(50,470,'Name');pdf.drawString(260,470,'Value')
    pdf.drawString(50,420,'Sample');pdf.drawString(260,420,'42')
    pdf.save()
    page=list(parsers.parse_pages(stream.getvalue(),'.pdf'))[0]
    assert 'Name | Value\nSample | 42' in page['text']


def test_wrapped_native_lines_remain_a_single_paragraph():
    stream=io.BytesIO();pdf=canvas.Canvas(stream,pagesize=(600,800))
    pdf.drawString(40,650,'A paragraph continues across')
    pdf.drawString(40,635,'two physical lines in the same column.')
    pdf.save()
    page=list(parsers.parse_pages(stream.getvalue(),'.pdf'))[0]
    assert len(page['blocks'])==1
    assert 'across\ntwo physical' in page['text']


def test_ocr_garbage_is_not_cached_as_success(client,monkeypatch):
    async def recognize(*args,**kwargs):return {'lines':[line('bad\ufffdmapping',5,20)]}
    monkeypatch.setattr(local_ocr,'recognize_path',recognize)
    stream=io.BytesIO();Image.new('RGB',(600,800),'white').save(stream,format='PNG')
    asset=security.put_blob(stream.getvalue())
    result=local_ocr._recognize_image(security.safe_object(asset),asset,'en-US')
    assert result['issues'] and 'bad\ufffdmapping' in result['raw_text']
    assert not list((security.DATA/'ocr-cache').glob('*.json'))


def test_pdf_garbage_is_reported_as_partial_and_kept_for_review(client,monkeypatch):
    from app.pdf_extraction import extract_pdf
    from app import pdf_extraction,material_quality
    monkeypatch.setattr(pdf_extraction,'_lines',lambda page:[{'text':'\ue001\ue002\ufffd','bbox':[40,100,200,120]}])
    page=list(extract_pdf(paper(1)))[0]
    assert page['visual'] and 'unreliable_character_mapping' in page['issues']
    pid=project(client);original,_=parsers.register_file(pid,'bad.pdf',paper(1))
    monkeypatch.setattr(local_ocr,'capabilities',lambda:{'available':True})
    monkeypatch.setattr(local_ocr,'_recognize_image',lambda path,sha,language:{'text':'bad\ufffdOCR','asset_sha256':sha,'lines':[],
        'image_size':[600,800],'issues':['unreliable_character_mapping']})
    result=parsers.parse_file(original['id'])
    assert result['quality']['state']=='partial'
    source=db.one("SELECT * FROM sources WHERE method='windows_ocr'")
    assert 'bad\ufffdOCR' in source['text'] and source['verified']==0
    report=material_quality.summary(db.one('SELECT * FROM files WHERE id=?',(original['id'],)),include_pages=True)
    assert report['page_states'][0]['errors'] and report['page_states'][0]['warnings']


def test_portable_package_includes_shared_pdf_layout(tmp_path):
    path=Path(__file__).resolve().parents[1]/'scripts/package.py'
    spec=importlib.util.spec_from_file_location('pdf_regression_package',path)
    package=importlib.util.module_from_spec(spec);spec.loader.exec_module(package)
    shared=tmp_path/'services/pdf_layout.py';shared.parent.mkdir();shared.write_text('# layout',encoding='utf-8')
    assert shared in list(package.selected_files('portable',root=tmp_path))


def test_ocr_projection_chain_does_not_resurrect_obsolete_text():
    from app.document_observations import observations
    sources=[{'id':identity,'text':text,'file_id':'file','page_id':'page','method':'windows_ocr',
              'locator':db.dumps({'asset_sha256':'asset','char_start':0,'ocr_version':version,'recognition':[{'text':text}]})}
             for identity,text,version in [('raw','Header old text',2),('body','old text',2),('new','correct column text',3)]]
    mapping={'raw':{'replacement_source_id':'body','reason':'pdf_margin_projection'},
             'body':{'replacement_source_id':'new','reason':'pdf_ocr_layout_upgrade'}}
    result=observations(sources,mapping,preserve_unverified=True)
    assert len(result)==1 and result[0]['text']=='correct column text'


def test_pdf_ocr_margins_preserve_raw_history_and_manual_review(client):
    from app.document_observations import observations,current_source_sql
    pid=project(client);original,_=parsers.register_file(pid,'scan.pdf',paper())
    parsers.parse_file(original['id'],native_only=True)
    old_ids=[]
    for page in db.rows('SELECT * FROM pages ORDER BY page_number'):
        lines=[line('Repeated scan header',40,10),line('Scanned body '+str(page['page_number']),40,150),line(str(page['page_number']),300,780)]
        text='\n'.join(item['text'] for item in lines)
        result={'text':text,'lines':lines,'image_size':[600,800],'origin':{'kind':'pdf_page'},'asset_sha256':str(page['page_number'])}
        loc={'recognition':[result],'asset_sha256':str(page['page_number']),'ocr_version':3,'char_start':0}
        identity=db.uid();old_ids.append(identity)
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,original['id'],page['id'],db.dumps(loc),text,text,'evidence','windows_ocr',0))
        db.execute('UPDATE pages SET text=text||? WHERE id=?',('\n'+text,page['id']))
        if page['page_number']==3:db.execute("UPDATE pages SET review_state='reviewed' WHERE id=?",(page['id'],))
    local_ocr.clean_pdf_ocr_margins(original['id'])
    current=db.rows("SELECT s.* FROM sources s WHERE s.method='windows_ocr' AND "+current_source_sql())
    assert len(current)==3
    assert sum('Repeated scan header' in source['text'] for source in current)==1
    assert all(db.one('SELECT id FROM sources WHERE id=?',(identity,)) for identity in old_ids)
    replacement=next(source for source in current if db.loads(source['locator']).get('projection_kind'))
    assert 'Repeated scan header' in db.loads(replacement['locator'])['recognition'][0]['raw_text']
    values=observations(db.rows("SELECT * FROM sources WHERE method='windows_ocr'"),db.setting('document_observation_supersessions'),preserve_unverified=True)
    assert len(values)==3
    count=db.one('SELECT COUNT(*) AS n FROM sources')['n'];local_ocr.clean_pdf_ocr_margins(original['id'])
    assert db.one('SELECT COUNT(*) AS n FROM sources')['n']==count


def test_advanced_preserves_images_formula_and_excludes_headers(client):
    payload={'blocks':[
        {'type':'PageHeader','page':1,'text':'Journal header','bbox':[0,0,600,20]},
        {'type':'image','page':1,'img_path':'images/figure.png','bbox':[40,100,300,300]},
        {'type':'equation','page':1,'text':'wrong OCR','latex':'E = mc^{2}','bbox':[40,320,300,350]},
        {'type':'paragraph','page':1,'text':'Article body.'},
        {'type':'PageFooter','page':1,'text':'1'}]}
    blocks=parsing_service.normalize_blocks(payload)
    assert len(blocks)==5 and blocks[1]['type']=='figure'
    assert blocks[2]['text']=='E = mc^{2}'
    assert blocks[0]['excluded_from_body'] and blocks[-1]['excluded_from_body']
    assert parsing_service.normalize_blocks({'blocks':blocks})==blocks
    pid=project(client);original,_=parsers.register_file(pid,'visual.pdf',paper(1),'rules')
    task=tasks.enqueue(pid,'studio_parse',{'file_id':original['id']})
    record=parsing_service.save_result(task,original,'surya-local',payload,None)
    adopted=parsing_service.adopt(pid,record['id'],record['revision'])
    units=db.rows('SELECT * FROM knowledge_units WHERE parse_id=?',(adopted['parse_id'],))
    assert len(units)==3
    assert all('Journal header' not in item['text'] for item in units)
    assert any(item['kind']=='figure' for item in units)
    assert 'Journal header' not in db.one("SELECT text FROM sources WHERE method='advanced_layout'")['text']


def test_surya_keeps_empty_picture_and_equation_regions(tmp_path,monkeypatch):
    monkeypatch.setenv('SURYA_DATA_ROOT',str(tmp_path/'surya'))
    path=Path(__file__).resolve().parents[1]/'services/surya_service.py'
    spec=importlib.util.spec_from_file_location('pdf_regression_surya',path)
    service=importlib.util.module_from_spec(spec);spec.loader.exec_module(service)
    result=service.normalize_results([{'image_bbox':[0,0,600,800],'bboxes':[
        {'label':'Picture','bbox':[40,100,200,200]}, {'label':'Equation','bbox':[40,250,200,280]}]}],[{'text_lines':[]}])
    assert len(result)==2 and result[0]['type']=='Picture' and result[1]['type']=='Equation'
    assert len(parsing_service.normalize_blocks({'blocks':result}))==2


def test_legacy_pdf_reparse_switches_search_and_keeps_annotations(client):
    from app.document_observations import current_source_sql
    pid=project(client);original,_=parsers.register_file(pid,'legacy.pdf',paper(1))
    old_text='OBSOLETE_HEADER\nLEFT 1 RIGHT 1\nLEFT 2 RIGHT 2\n'
    page=db.uid();sid=db.uid()
    db.execute('INSERT INTO pages(id,file_id,page_number,text) VALUES(?,?,?,?)',(page,original['id'],1,old_text+'User annotation to retain.'))
    db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,original['id'],page,db.dumps({'char_start':0}),old_text,old_text,'evidence','native',0))
    parsers.parse_file(original['id'],repair=True,native_only=True)
    text=db.one('SELECT text FROM pages WHERE id=?',(page,))['text']
    assert 'OBSOLETE_HEADER' not in text and text.endswith('User annotation to retain.')
    assert text.index('LEFT 4')<text.index('RIGHT 1')
    assert db.one('SELECT text FROM sources WHERE id=?',(sid,))['text']==old_text
    assert sid not in {row['id'] for row in db.rows('SELECT s.id FROM sources s WHERE '+current_source_sql())}
    count=db.one('SELECT COUNT(*) AS n FROM sources')['n']
    parsers.parse_file(original['id'],repair=True,native_only=True)
    assert db.one('SELECT COUNT(*) AS n FROM sources')['n']==count


def test_reviewed_pdf_text_is_preserved_on_reparse(client):
    pid=project(client);original,_=parsers.register_file(pid,'reviewed.pdf',paper(1))
    page=db.uid()
    db.execute("INSERT INTO pages(id,file_id,page_number,text,review_state) VALUES(?,?,?,?,'reviewed')",(page,original['id'],1,'Human verified text.'))
    parsers.parse_file(original['id'],repair=True,native_only=True)
    row=db.one('SELECT text,review_state FROM pages WHERE id=?',(page,))
    assert row=={'text':'Human verified text.','review_state':'reviewed'}


def test_pdf_ocr_reparse_is_idempotent_after_margin_filter(client,monkeypatch):
    from app.document_observations import current_source_sql
    pid=project(client);original,_=parsers.register_file(pid,'scan.pdf',paper())
    parsers.parse_file(original['id'],native_only=True)
    # This fixture supplies whole-page OCR coordinates, not formula-region coordinates.
    from app import material_quality
    quality=db.setting(material_quality.key(original['id']))
    for state in quality['page_states'].values():state['visual_regions']=[]
    material_quality.save(original['id'],quality)
    def recognize(path,sha,language):
        lines=[line('Scanned header',40,10),line('Scanned paragraph',40,180)]
        return {'text':'\n'.join(item['text'] for item in lines),'lines':lines,'asset_sha256':sha,'ocr_version':local_ocr.OCR_VERSION,'image_size':[600,800]}
    monkeypatch.setattr(local_ocr,'_recognize_image',recognize)
    pages=db.rows('SELECT id FROM pages')
    for page in pages:local_ocr.page_ocr(page['id'])
    local_ocr.clean_pdf_ocr_margins(original['id'])
    count=db.one('SELECT COUNT(*) AS n FROM sources')['n']
    for page in pages:local_ocr.page_ocr(page['id'])
    local_ocr.clean_pdf_ocr_margins(original['id'])
    assert db.one('SELECT COUNT(*) AS n FROM sources')['n']==count
    rows=db.rows("SELECT s.* FROM sources s WHERE s.method='windows_ocr' AND "+current_source_sql())
    assert len(rows)==3 and all('Scanned header' not in row['text'] for row in rows)


@pytest.mark.skipif(os.name!='nt',reason='Requires Windows OCR')
@pytest.mark.parametrize('language_prefix',['en','zh-Hans'])
def test_real_windows_ocr_reads_raster_columns(client,language_prefix):
    from PIL import ImageDraw,ImageFont
    capabilities=local_ocr.capabilities()
    language=next((item['tag'] for item in capabilities.get('languages',[]) if item['tag'].startswith(language_prefix)),None)
    if not language:pytest.skip('Required Windows OCR language is not installed')
    image=Image.new('RGB',(1200,1600),'white');draw=ImageDraw.Draw(image)
    chinese=language_prefix.startswith('zh')
    font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc' if chinese else 'C:/Windows/Fonts/arial.ttf',32)
    for index,word in enumerate(('ONE','TWO','THREE','FOUR')):
        number='一二三四'[index]
        draw.text((80,250+index*90),'左栏第'+number+'段' if chinese else 'LEFT '+word,font=font,fill='black')
        draw.text((680,250+index*90),'右栏第'+number+'段' if chinese else 'RIGHT '+word,font=font,fill='black')
    stream=io.BytesIO();image.save(stream,format='PNG');asset=security.put_blob(stream.getvalue())
    result=local_ocr._recognize_image(security.safe_object(asset),asset,language)
    assert result['text'].index('左栏第四段' if chinese else 'LEFT FOUR')<result['text'].index('右栏第一段' if chinese else 'RIGHT ONE')
    assert result['issues']==[] and result['raw_text']
