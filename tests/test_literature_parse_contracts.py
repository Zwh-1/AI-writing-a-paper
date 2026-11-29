"""Regression contracts for safe literature adoption, OCR and source-scoped reads."""
import io
from contextlib import contextmanager
import pytest
from PIL import Image
from reportlab.pdfgen import canvas
from test_workbench import client,project
from app import db,parsers,parsing_service as ps,knowledge_units as units,knowledge_service as ks,model_install,local_ocr,content_view,tasks

@pytest.fixture(autouse=True)
def no_optional_model(monkeypatch):
    monkeypatch.setattr(model_install,'status',lambda *a,**k:{'ready':False})

def pdf(pages=3):
    stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800))
    for n in range(pages):c.drawString(40,600,f'Original page {n+1} legacytoken');c.showPage()
    c.save();return stream.getvalue()

def original(pid,pages=3):
    f,_=parsers.register_file(pid,'audit.pdf',pdf(pages));parsers.parse_file(f['id'],native_only=True)
    return db.one('select * from files where id=?',(f['id'],))

def result(pid,f,blocks):
    return ps.save_result({'project_id':pid,'id':'offline-contract-test'},f,'surya-local',{'blocks':blocks},None)

def test_partial_result_cannot_replace_whole_document(client):
    pid=project(client);f=original(pid);before=units.build(pid,f['id'])
    rec=result(pid,f,[{'page':1,'type':'paragraph','text':'Only first page'}])
    assert rec['data']['status']=='partial' and rec['data']['coverage']['missing_pages']==[2,3]
    with pytest.raises(Exception):ps.adopt(pid,rec['id'],rec['revision'])
    assert db.one('select parse_id from knowledge_heads where file_id=?',(f['id'],))['parse_id']==before['id']
    assert ps.result_preview(pid,rec['id'])['can_adopt'] is False

def test_empty_body_and_phantom_page_rejected(client):
    pid=project(client);f=original(pid)
    for blocks in [[{'page':1,'type':'page_header','text':'Header only'}],[{'page':999,'type':'paragraph','text':'Phantom'}]]:
        with pytest.raises(ValueError):result(pid,f,blocks)
    assert db.one('select count(*) n from pages where file_id=?',(f['id'],))['n']==3

@pytest.mark.parametrize('fields',[{'bbox':[500,400,10,20]},{'bbox':[0,0,200,200],'page_size':[100,100]},{'confidence':1.8}])
def test_bad_geometry_rejected(fields):
    with pytest.raises(ValueError):ps.normalize_blocks({'blocks':[{'page':1,'type':'paragraph','text':'A',**fields}]})

def test_index_failure_does_not_block_adoption(client,monkeypatch):
    pid=project(client);f=original(pid,1)
    monkeypatch.setattr(ks,'index_units',lambda *a,**k:(_ for _ in ()).throw(RuntimeError('optional runtime unavailable')))
    rec=result(pid,f,[{'page':1,'type':'paragraph','text':'New valid body'}]);adopted=ps.adopt(pid,rec['id'],rec['revision'])
    assert db.one('select parse_id from knowledge_heads where file_id=?',(f['id'],))['parse_id']==adopted['parse_id']
    assert db.one('select status from tasks where id=?',(adopted['index_task_id'],))['status']=='queued'

def test_cloud_upload_retry_reuses_saved_job(client,monkeypatch):
    pid=project(client);f=original(pid,1);jobs=[]
    monkeypatch.setattr(ps,'settings',lambda *a,**k:{'provider':'mineru','providers':{'mineru':{'url':'https://example.org','model':'vlm'}}})
    monkeypatch.setattr(ps.store,'read_secret',lambda *a:'fixture');monkeypatch.setattr(ps,'public_url',lambda *a:None);monkeypatch.setattr(tasks,'event',lambda *a,**k:None)
    class Response:
        def raise_for_status(self):pass
        def json(self):return {'data':{'batch_id':jobs[-1],'file_urls':['https://example.org/upload']}}
    class Transport:
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def post(self,*a,**k):jobs.append('remote-'+str(len(jobs)+1));return Response()
        def put(self,*a,**k):raise TimeoutError('upload outcome unknown')
    monkeypatch.setattr(ps,'http_client',lambda *a,**k:Transport());tasks.STOP.clear()
    for n in range(2):
        with pytest.raises(TimeoutError):ps._parse({'project_id':pid,'id':'offline-contract-test'},{'file_id':f['id']})
    assert jobs==['remote-1']
    saved=ps.store.list_records(pid,'parse_result',f['id']);assert saved[0]['data']['job_id']=='remote-1'

def test_empty_ocr_is_retried_and_engine_changes_invalidate_cache(client,monkeypatch,tmp_path):
    image=tmp_path/'image.png';Image.new('RGB',(200,100),'white').save(image);calls=[]
    async def recognize(path,language):
        calls.append(1);return {'lines':[] if len(calls)==1 else [{'text':'Recovered text','words':[]}]}
    monkeypatch.setattr(local_ocr,'recognize_path',recognize)
    assert local_ocr._recognize_image(image,'a'*64,'en-US')['text']==''
    assert local_ocr._recognize_image(image,'a'*64,'en-US')['text']=='Recovered text'
    assert len(calls)==2
    async def replacement(path,language):return {'lines':[{'text':'New engine result','words':[]}]}
    monkeypatch.setattr(local_ocr,'recognize_path',replacement)
    assert local_ocr._recognize_image(image,'a'*64,'en-US')['text']=='New engine result'

def test_overlapping_tiles_merge_words_without_dropping_continuation(client,monkeypatch,tmp_path):
    image=tmp_path/'wide.png';Image.new('RGB',(3000,100),'white').save(image);calls=[]
    async def recognize(path,language):
        calls.append(1);words=[('common',2000 if len(calls)==1 else 1200),('tail',2060 if len(calls)==1 else 1260)]
        if len(calls)>1:words.append(('continuation',1450))
        return {'lines':[{'text':' '.join(w for w,x in words),'words':[{'text':w,'box':{'x':x,'y':20,'width':50,'height':15}} for w,x in words]}]}
    monkeypatch.setattr(local_ocr,'recognize_path',recognize);r=local_ocr._recognize_image(image,'b'*64,'en-US')
    assert r['text'].count('common')==1 and 'continuation' in r['text']

def test_excluded_ocr_does_not_hide_native_source(client):
    pid=project(client);f=original(pid,1);p=units.build(pid,f['id']);text='Incorrect OCR';uid=db.uid()
    db.execute('insert into knowledge_units(id,parse_id,ordinal,kind,text,content_hash,locator,heading_path,origin,issues,review_state) values(?,?,?,?,?,?,?,?,?,?,?)',(uid,p['id'],999,'paragraph',text,units.digest(text),'{"page":1}','[]','windows_ocr','[]','excluded'))
    db.set_setting('reference_knowledge:'+pid,{'semantic_enabled':False,'rerank_enabled':False})
    assert ks.search(pid,'legacytoken',5,include_units=False)['items']

def test_current_native_head_used_by_summary(client):
    pid=project(client);f=original(pid,1);db.execute('update pages set text=? where file_id=?',('obsolete extraction',f['id']));p=units.build(pid,f['id'])
    view,identity=content_view.summary_pages(f,db.rows('select * from pages where file_id=?',(f['id'],)))
    assert identity==p['id'] and 'legacytoken' in view[0]['text'] and 'obsolete' not in view[0]['text']

def test_fts_filters_excluded_before_limit(client):
    pid=project(client);f=original(pid,1);rec=result(pid,f,[{'page':1,'type':'paragraph','text':'scopedneedle '+('padding '*300)}]);ps.adopt(pid,rec['id'],rec['revision'])
    head=db.one('select parse_id from knowledge_heads where file_id=?',(f['id'],))['parse_id']
    with db.transaction():
        for i in range(501):
            uid=db.uid();db.execute('insert into knowledge_units(id,parse_id,ordinal,kind,text,content_hash,locator,heading_path,origin,issues,review_state) values(?,?,?,?,?,?,?,?,?,?,?)',(uid,head,i+2,'paragraph','scopedneedle',units.digest('scopedneedle'),'{}','[]','audit','[]','excluded'));db.execute('insert into knowledge_unit_fts values(?,?)',(uid,'scopedneedle'))
    db.set_setting('reference_knowledge:'+pid,{'semantic_enabled':False,'rerank_enabled':False})
    assert ks.search(pid,'scopedneedle',5,file_ids=[f['id']])['items']

def test_narrow_columns_and_three_column_order_are_preserved():
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from services.pdf_layout import reading_order
    stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800))
    for i,y in enumerate([650,620,590],1):
        for x,label in [(40,'LEFT'),(320,'RIGHT')]:
            value=f'{label}{i} alpha beta gamma delta epsilon';t=c.beginText(x,y);t.setFont('Helvetica',10);t.setHorizScale(268/stringWidth(value,'Helvetica',10)*100);t.textLine(value);c.drawText(t)
    c.showPage();c.save();text=list(parsers.parse_pages(stream.getvalue(),'.pdf'))[0]['text']
    assert text.index('LEFT3')<text.index('RIGHT1')
    lines=[{'text':f'{col}{row}','bbox':[x,50+row*25,x+130,62+row*25]} for row in range(1,4) for col,x in [('A',30),('B',225),('C',420)]]
    assert [r['text'] for r in reading_order(lines,600)]==[f'{col}{row}' for col in 'ABC' for row in range(1,4)]


def test_three_line_table_keeps_cells_and_headers():
    stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800));c.setFont('Helvetica',12);c.drawString(40,615,'Table 1')
    for y in [600,580,500]:c.line(40,y,540,y)
    for y,left,right in [(585,'Method','Time ms'),(560,'A','11.25'),(540,'B','34.70'),(520,'C','394.95')]:c.drawString(50,y,left);c.drawString(300,y,right)
    c.showPage();c.save();page=list(parsers.parse_pages(stream.getvalue(),'.pdf'))[0];tables=[b for b in page['blocks'] if b['kind']=='table']
    assert len(tables)==1 and tables[0]['table_structure']['columns']==2
    assert len(tables[0]['cells'])==8 and tables[0]['table_structure']['header_rows']==[0]


def test_html_merge_and_canonical_pixel_geometry(client):
    body='<table><tr><th rowspan="2">Method</th><th>Time ms</th></tr><tr><td>11.25</td></tr></table>'
    block=ps.normalize_blocks({'blocks':[{'page':1,'type':'table','table_body':body,'bbox':[0,0,1200,800],'page_size':[1200,1600],'coordinate_system':'image_pixels_top_left'}]})[0]
    assert block['cells'][0]['rowspan']==2 and '11.25' in block['text']
    pid=project(client);f=original(pid,1);rec=ps.save_result({'project_id':pid,'id':'geometry'},f,'surya-local',{'blocks':[block]},None);ps.adopt(pid,rec['id'],rec['revision'])
    locator=db.loads(db.one('select locator from knowledge_units')['locator'])
    assert locator['bbox']==[0,0,600,400] and locator['coordinate_system']=='pdf_points_top_left'


def test_vectors_have_a_renderable_coverage_asset(client):
    from app import document_coverage
    pid=project(client);stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800));c.drawString(40,700,'Vector diagram');c.rect(40,100,100,200);c.rect(200,100,100,300);c.showPage();c.save()
    f,_=parsers.register_file(pid,'vectors.pdf',stream.getvalue());parsers.parse_file(f['id'],native_only=True);report=document_coverage.file_report(pid,f['id'])
    assert report['asset_occurrences']>0 and not report['all_image_text_compared']
    asset=report['assets'][0];response=client.get(asset['image_url']);assert response.status_code==200 and response.content.startswith(b'\x89PNG')


def test_candidate_image_preview_does_not_require_adoption(client):
    import zipfile
    pid=project(client);f=original(pid,1);image=io.BytesIO();Image.new('RGB',(100,60),'navy').save(image,format='PNG');bundle=io.BytesIO()
    with zipfile.ZipFile(bundle,'w') as archive:archive.writestr('images/plot.png',image.getvalue())
    task={'project_id':pid,'id':'image-import'}
    with zipfile.ZipFile(bundle) as archive:assets=ps.import_result_assets(archive,f,task)
    rec=ps.save_result(task,f,'mineru',{'blocks':[{'page':1,'type':'image','img_path':'images/plot.png'},{'page':1,'type':'paragraph','text':'A real article body.'}],'_assets':assets},None)
    sha=assets['images/plot.png']['sha256'];response=client.get(f'/api/v1/projects/{pid}/core-research/parse-results/{rec["id"]}/images/{sha}')
    assert response.status_code==200 and response.content.startswith(b'\x89PNG')
    assert client.get(f'/api/v1/projects/{pid}/core-research/parse-results/{rec["id"]}/images/'+('f'*64)).status_code==404


def test_advanced_rebase_preserves_selection_and_new_observations(client):
    pid=project(client);f=original(pid,1);rec=result(pid,f,[{'page':1,'type':'paragraph','text':'Advanced original body'}]);first=ps.adopt(pid,rec['id'],rec['revision'])
    pg=db.one('select id from pages where file_id=?',(f['id'],));sid=db.uid();text='A separately reviewed observation.'
    db.execute('insert into sources values(?,?,?,?,?,?,?,?,?)',(sid,f['id'],pg['id'],db.dumps({'page':1}),text,text,'evidence','visual_transcription',0))
    _,head,read=content_view.file_units(pid,f['id'])
    assert head!=first['parse_id'] and any(u['text']=='Advanced original body' for u in read) and any(u['text']==text for u in read)
    assert db.one('select engine from knowledge_parses where id=?',(head,))['engine'].startswith('studio:')


def test_manual_corrected_text_survives_additional_observation(client):
    pid=project(client);f=original(pid,1);first=units.build(pid,f['id']);u=units.get(pid,first['units'][0]['id'])
    corrected=units.revise(pid,u['id'],{'expected_hash':u['content_hash'],'text':'User corrected original text.','reviewer':'fixture reviewer','note':'Corrected against the actual original document.'})
    pg=db.one('select id from pages where file_id=?',(f['id'],));sid=db.uid();db.execute('insert into sources values(?,?,?,?,?,?,?,?,?)',(sid,f['id'],pg['id'],'{"page":1}','Additional observation.','Additional observation.','evidence','visual_transcription',0))
    _,head,read=content_view.file_units(pid,f['id']);assert any(r['text']=='User corrected original text.' for r in read)
    view,selected=content_view.summary_pages(f,db.rows('select * from pages where file_id=?',(f['id'],)));assert 'User corrected' in view[0]['text']
    assert db.one('select engine from knowledge_parses where id=?',(head,))['engine'].startswith('manual:')

def test_page_review_receipt_does_not_approve_a_changed_extraction(client):
    pid=project(client);f=original(pid,1);parsed=units.build(pid,f['id']);page=client.get('/api/v1/files/'+f['id']+'/pages').json()[0]
    reviewed=client.patch('/api/v1/pages/'+page['id'],json={'review_state':'reviewed','expected_text_hash':page['current_text_hash']})
    assert reviewed.status_code==200 and reviewed.json()['current_review_state']=='reviewed'
    u=units.get(pid,parsed['units'][0]['id']);units.revise(pid,u['id'],{'expected_hash':u['content_hash'],'text':'Changed extracted original.','reviewer':'fixture reviewer','note':'Compared with the actual original page.'})
    changed=client.get('/api/v1/files/'+f['id']+'/pages').json()[0]
    assert changed['historical_review_state']=='reviewed' and changed['current_review_state']=='unreviewed'
    confirmed=client.patch('/api/v1/pages/'+page['id'],json={'review_state':'reviewed','expected_text_hash':changed['current_text_hash']})
    assert confirmed.json()['current_review_state']=='reviewed'


def test_maintenance_defers_derived_jobs_without_failing_source_parse(client):
    pid=project(client);f=original(pid,1)
    db.set_setting('graph_wiki_enabled:'+pid,True);db.set_setting('knowledge_auto_refresh:'+pid,True);db.set_setting('runtime_drain',True)
    db.execute('update pages set text=text||? where file_id=?',(' changed historical extraction',f['id']))
    parsers.parse_file(f['id'],repair=True,native_only=True)
    assert db.one('select status from files where id=?',(f['id'],))['status']=='ready'
    from app.knowledge_lineage import changed
    changed(pid,'file',f['id'],'Changed original observation in the maintenance test')
    assert db.setting('knowledge_refresh_deferred:'+pid+':'+f['id'])['state']=='deferred_during_maintenance'

def test_ocr_narrow_gutter_is_not_merged_into_sentences():
    from services.pdf_layout import split_ocr_lines,reading_order
    lines=[]
    for i in range(3):
        words=[{'text':f'L{i}','box':{'x':175,'y':50+i*25,'width':130,'height':12}},{'text':f'R{i}','box':{'x':320,'y':50+i*25,'width':130,'height':12}}]
        lines.append({'text':f'L{i} R{i}','words':words})
    assert [r['text'] for r in reading_order(split_ocr_lines(lines,600),600)]==['L0','L1','L2','R0','R1','R2']


def test_pdfium_parallel_render_and_text_are_stable():
    from concurrent.futures import ThreadPoolExecutor
    from services.pdfium_runtime import render_page,page_count,page_text
    raw=pdf(3)
    def read(i):
        assert page_count(raw)==3
        number=i%3;image,size=render_page(raw,number,scale=.5)
        try:assert size==[600,800] and image.size==(300,400)
        finally:image.close()
        assert 'Original page '+str(number+1) in page_text(raw,number)
    with ThreadPoolExecutor(max_workers=6) as pool:list(pool.map(read,range(48)))


def test_batch_ocr_keeps_all_concurrent_page_diagnostics(client,monkeypatch,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from app import material_quality,reference_knowledge
    pid=project(client);f=original(pid,3)
    pages=db.rows('select * from pages where file_id=? order by page_number',(f['id'],))
    monkeypatch.setattr(local_ocr,'recognition_language',lambda *a:'en-GB')
    monkeypatch.setattr(local_ocr,'pdf_ocr_assets',lambda page,**k:([(tmp_path,str(page['page_number']),{'kind':'pdf_page'})],[],False))
    monkeypatch.setattr(local_ocr,'_recognize_image',lambda path,sha,language,**k:{'text':'Observed page '+sha,'issues':[],'asset_sha256':sha})
    calls=[];monkeypatch.setattr(reference_knowledge,'sync_document',lambda fid:calls.append(fid))
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=list(pool.map(lambda page:local_ocr.page_ocr(page['id'],defer_sync=True),pages))
    assert calls==[] and len({r['source_ids'][0] for r in results})==3
    states=db.setting(material_quality.key(f['id']))['page_states']
    assert all(states[page['id']]['ocr_state']=='complete' for page in pages)
    assert all(states[page['id']]['ocr_chars']>0 for page in pages)
    local_ocr.finalize_batch(f['id'])
    assert calls==[f['id']]


def test_toc_keys_handle_split_titles_and_private_font_decoration():
    from app.pdf_extraction import _toc_page,_heading_text,_classify
    rows=[{'text':text,'bbox':[x,20+i*20,x+70,32+i*20]} for i,(text,x) in enumerate([('目',50),('录\ue5ce',50),('第一章 绪论',50),('1',500),('参考文献\ue5ce',50),('78',500)])]
    assert _toc_page(rows,600)
    continued=[{'text':str(i),'bbox':[500,20*i,540,20*i+12]} for i in range(1,6)]
    assert _toc_page(continued,600)
    assert _heading_text('\ue5ce 第一章\ue5d2')=='第一章'
    assert _classify({'text':'\ue5ce 第二章 相关技术','font_size':12},12)=='heading'
    assert not _toc_page([{'text':'第一章 绪论','bbox':[40,40,300,60]},{'text':'正文内容','bbox':[40,100,500,120]}],600)


def test_reparse_preserves_user_page_notes_and_historical_review(client):
    pid=project(client);f=original(pid,1)
    page=db.one('select * from pages where file_id=?',(f['id'],))
    db.execute("update pages set notes=?,review_state='reviewed' where id=?",('User margin note must survive re-extraction.',page['id']))
    parsers.parse_file(f['id'],repair=True,native_only=True)
    after=db.one('select * from pages where id=?',(page['id'],))
    assert after['notes']=='User margin note must survive re-extraction.'
    assert after['review_state']=='reviewed'


def test_summary_status_does_not_reparse_stale_document(client,monkeypatch):
    from app import material_summary as summary
    pid=project(client);f=original(pid,1);parsed=units.build(pid,f['id'])
    stamp=summary.source(f['id'])[2]
    db.execute('insert into material_summaries values(?,?,?,?,?,?,?)',(f['id'],stamp,summary.configuration_hash(summary.config()),db.dumps({'overview':'Historical generated summary.'}),'fixture',None,db.now()))
    db.execute('update knowledge_parses set engine=? where id=?',('native-structure-obsolete',parsed['id']))
    monkeypatch.setattr(units,'build',lambda *a,**k:pytest.fail('A status read must not rebuild a file'))
    result=summary.status(f['id'])
    assert result['migration_required'] and result['stale'] and result['current_research_cards'] is None
    assert summary.batch_status(pid)['files'][0]['stale']
    assert db.one('select parse_id from knowledge_heads where file_id=?',(f['id'],))['parse_id']==parsed['id']


def test_new_visual_requirement_invalidates_legacy_not_needed_state(client):
    from test_pdf_recognition import paper
    from app import material_quality
    pid=project(client);f,_=parsers.register_file(pid,'new-visual.pdf',paper(1,picture=True));parsers.parse_file(f['id'],native_only=True)
    page=db.one('select * from pages where file_id=?',(f['id'],));record=db.setting(material_quality.key(f['id']))
    assert any(r['kind']=='figure' for r in record['page_states'][page['id']]['visual_regions'])
    record['page_states'][page['id']]['ocr_state']='not_needed';material_quality.save(f['id'],record)
    q=material_quality.summary(db.one('select * from files where id=?',(f['id'],)),True)
    assert q['ocr_pending_pages']==1 and q['page_states'][0]['ocr_requirement_changed'] and q['repair_needed']
    parsers.parse_file(f['id'],repair=True,native_only=True)
    assert db.setting(material_quality.key(f['id']))['page_states'][page['id']]['ocr_state']=='pending'


def test_missing_page_with_only_top_edge_text_is_not_blank(client):
    pid=project(client);stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800))
    for number in range(1,4):
        c.drawString(40,780 if number==2 else 500,'Unique original claim '+str(number)+' must remain covered.');c.showPage()
    c.save();f,_=parsers.register_file(pid,'edge-body.pdf',stream.getvalue());parsers.parse_file(f['id'],native_only=True)
    rec=result(pid,f,[{'page':1,'text':'First original page.'},{'page':3,'text':'Third original page.'}])
    assert rec['data']['status']=='partial' and rec['data']['coverage']['missing_pages']==[2]
    assert ps.result_preview(pid,rec['id'])['can_adopt'] is False


def test_annotation_only_missing_page_is_not_proven_blank(client):
    from pypdf import PdfReader,PdfWriter
    from pypdf.generic import DictionaryObject,NameObject,ArrayObject,FloatObject,TextStringObject
    pid=project(client);reader=PdfReader(io.BytesIO(pdf(3)));writer=PdfWriter()
    for page in reader.pages:writer.add_page(page)
    page=writer.pages[1];page.pop('/Contents',None)
    note=DictionaryObject({NameObject('/Type'):NameObject('/Annot'),NameObject('/Subtype'):NameObject('/Text'),NameObject('/Rect'):ArrayObject([FloatObject(v) for v in (40,400,300,500)]),NameObject('/Contents'):TextStringObject('Unique original annotation evidence.')})
    page[NameObject('/Annots')]=ArrayObject([writer._add_object(note)]);stream=io.BytesIO();writer.write(stream)
    f,_=parsers.register_file(pid,'annotation-only.pdf',stream.getvalue());parsers.parse_file(f['id'],native_only=True)
    rec=result(pid,f,[{'page':1,'text':'First original page.'},{'page':3,'text':'Third original page.'}])
    assert rec['data']['status']=='partial' and rec['data']['coverage']['missing_pages']==[2]


def test_true_white_rendered_page_has_independent_blank_state(client):
    from app.parse_contracts import coverage
    pid=project(client);stream=io.BytesIO();c=canvas.Canvas(stream,pagesize=(600,800));c.showPage();c.save()
    f,_=parsers.register_file(pid,'white.pdf',stream.getvalue())
    ledger=coverage(f,[]);assert ledger['complete'] and ledger['verified_blank_pages']==[1]
    assert ledger['page_states']==[{'page':1,'state':'blank'}]


@pytest.mark.parametrize('failure',['paused','after_insert'])
def test_optional_index_enqueue_failure_keeps_adopted_text(client,monkeypatch,failure):
    pid=project(client);f=original(pid,1);rec=result(pid,f,[{'page':1,'text':'Valid adopted original body.'}]);identity=db.uid();inserted=[]
    if failure=='paused':db.set_setting('runtime_drain',True)
    else:
        def broken(*args,**kwargs):
            db.execute('insert into tasks(id,project_id,kind,payload,status,created_at,updated_at) values(?,?,?,?,?,?,?)',(identity,pid,'evidence_knowledge_build','{}','queued',db.now(),db.now()))
            inserted.append(True);raise RuntimeError('Optional index scheduler unavailable')
        monkeypatch.setattr(tasks,'enqueue',broken)
    adopted=ps.adopt(pid,rec['id'],rec['revision'])
    assert adopted['index_task_id'] is None and adopted['indexing']['state']=='deferred'
    assert db.one('select parse_id from knowledge_heads where file_id=?',(f['id'],))['parse_id']==adopted['parse_id']
    assert db.one('select id from knowledge_units where parse_id=?',(adopted['parse_id'],))
    assert not db.one('select id from tasks where id=?',(identity,))
    if failure=='after_insert':assert inserted==[True]
