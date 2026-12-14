"""Deterministic, locally generated literature fixtures. No external documents."""
import io, time, json, os, re
from pathlib import Path
from copy import deepcopy
import pytest
from docx import Document
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from pypdf import PdfWriter
from test_workbench import client, project
from app import db, parsers, local_ocr, model_install, knowledge_service
from app import literature_library as lib, literature_operations as ops, literature_projection as projection
from test_literature_library import approval


def fixture(group, number):
    stream=io.BytesIO()
    marker=f'Beacon{number}X'
    if group in ('md','txt'):
        return group, f'# Section {number}\n\n{marker} result 7129.\n\nEnd of section.'.encode()
    if group=='docx':
        doc=Document();doc.add_heading('Sample heading',level=1);doc.add_paragraph(marker)
        table=doc.add_table(rows=2,cols=2);table.cell(0,0).merge(table.cell(0,1)).text='Measured'
        table.cell(1,0).text='Beta';table.cell(1,1).text=str(number);doc.save(stream)
        return group,stream.getvalue()
    if group=='damaged':return 'pdf',b'%PDF-1.4\nbroken'
    if group=='locked':
        writer=PdfWriter();writer.add_blank_page(600,800);writer.encrypt('fixture-secret');writer.write(stream)
        return 'pdf',stream.getvalue()
    pdf=canvas.Canvas(stream,pagesize=(600,800),invariant=True)
    for n in range(1,4):
        if group=='scan' and n==2:
            img=Image.new('RGB',(1000,200),'white')
            font=ImageFont.truetype('arial.ttf',52) if os.name=='nt' else ImageFont.truetype('DejaVuSans.ttf',52)
            ImageDraw.Draw(img).text((40,55),f'Sample result {number} units',fill='black',font=font)
            pdf.drawImage(ImageReader(img),45,560,width=500,height=100)
        else:
            pdf.drawString(40,735 if group=='text' else 702,f'{marker} evidence part {n}.')
            if group=='columns':
                for x,title in [(45,'Left'),(335,'Right')]:
                    for line in range(6):pdf.drawString(x,650-line*24,f'{title} measurement {n} row {line}.')
            if group=='table':
                pdf.drawString(40,690,'Table 1. Measurements'+(' (continued)' if n>1 else ''))
                for line in range(4):
                    for col in range(3):pdf.drawString(40+col*140,650-line*25, f'Value {n}{line}{col}')
                pdf.grid([35,175,315,455],[570,595,620,645,670])
            if group=='formula':
                for line in range(4):pdf.drawString(100,650-line*36,f'F = {number} x + {line}     ({n}.{line})')
        pdf.showPage()
    pdf.save();return 'pdf',stream.getvalue()


def test_controlled_literature_matrix(client, monkeypatch):
    monkeypatch.setattr(model_install,'status',lambda *a,**kw:{'ready':False})
    pid=project(client);lib.enable(pid)
    groups=['text']*4+['columns']*3+['scan']*3+['table']*2+['formula']*2+['docx']*2+['md','txt','damaged','locked']
    holdout=['text','md']
    results=[]; started=time.monotonic();kb=Path(db.DB_PATH).stat().st_size
    for i,group in enumerate(groups+holdout,1):
        start=time.monotonic();ext,data=fixture(group,i)
        record={'group':group,'id':i,'holdout':i>len(groups)};results.append(record)
        try:
            file,_=parsers.register_file(pid,f'{group}{i}.{ext}',data,'research','local_only')
            parsers.parse_file(file['id'],native_only=True)
        except Exception as exc:
            if group not in ('locked','damaged'):raise
            record['rejected']=str(exc)[:120];continue
        assert group not in ('locked','damaged')
        candidate=lib.create_candidate(pid,file['id']);key=candidate['parse']['id']
        record['initial_ms']=round(1000*(time.monotonic()-start))
        if group=='scan' and local_ocr.capabilities().get('available') and os.name=='nt':
            start=time.monotonic();run=ops.retry_page(pid,key,2,{**approval(candidate),'language':'en-GB'})
            key=run['parse_id'];record['ocr_ms']=round(1000*(time.monotonic()-start))
            record['ocr']=db.one('SELECT text FROM knowledge_units WHERE id=?',(run['unit_id'],))['text']
        view=projection.snapshot(pid,key);built=projection.build(view)
        assert projection.build(projection.snapshot(pid,key))['snapshot_hash']==built['snapshot_hash']
        assert not db.one('SELECT 1 FROM knowledge_heads WHERE file_id=?',(file['id'],))
        blocks=built['blocks'];record['kinds']=[b['kind'] for b in blocks]
        record['errors']=[e['code'] for e in built['quality']['errors']]
        record['mapped']=0;record['expected']=3 if ext=='pdf' else 1
        for page in range(1,record['expected']+1):
            snippets=[b for b in blocks if b['locator']['page']==page and b['physical_page_number']==(page if ext=='pdf' else None)]
            expected=f'Beacon{i}X'+(f' evidence part {page}' if ext=='pdf' else '')
            if group=='scan' and page==2:expected=f'Sample result {i} units'
            if any(expected in b['text'] and b['anchor'] in built['markdown'] for b in snippets):record['mapped']+=1
        if group=='columns':
            text=' '.join(b['text'] for b in blocks)
            record['order']=sum(text.find(f'Left measurement {n} row 5')<text.find(f'Right measurement {n} row 0') and f'Left measurement {n} row 5' in text for n in range(1,4))
        if group=='table':
            links=[link for b in blocks if b['kind']=='table' for link in b['locator'].get('context_links',[])]
            assert [link['page'] for link in links if link['relation']=='continued_from']==[1,2],links
            assert [link['page'] for link in links if link['relation']=='continued_by']==[2,3]
        if group=='formula':assert record['kinds'].count('formula')==12
        if group=='columns':assert record['order']==3
        if group=='docx':
            record['cells']=[b['locator'].get('cells') for b in blocks if b['kind']=='table']
            record['heading']=[b['heading_path'] for b in blocks if b['kind']=='heading']
            assert record['cells'][0][0]['colspan']==2 and [c['text'] for c in record['cells'][0]]==['Measured','Beta',str(i)]
            assert record['heading']==[['Sample heading']]
        if group in ('table','formula','text'):

            copy=deepcopy(view);copy['units']=[b for b in copy['units'] if b['locator']['page']!=2]
            assert 'missing_page' in [e['code'] for e in projection.quality(copy)['errors']]
            if group!='text':
                copy['machine_quality'].setdefault('page_states',{}).setdefault(copy['pages'][1]['id'],{})['visual_regions']=[{'kind':group},{'kind':'figure'}]
                assert {'missing_'+group,'missing_figure'}<={e['code'] for e in projection.quality(copy)['errors']}
        if group in ('text','md','txt'):
            lib.publish(pid,key,approval(candidate))
            start=time.monotonic();hits=knowledge_service.search(pid,f'Beacon{i}X',limit=5)['items']
            record['retrieval_ms']=round(1000*(time.monotonic()-start))
            record['top5']=any(h['file_id']==file['id'] for h in hits)
            assert len(hits)==len({h['knowledge_unit_id'] for h in hits}) and record['top5']
        print(json.dumps(record,ensure_ascii=False),flush=True)
    print('matrix',len(results),'elapsed',round(time.monotonic()-started,2),'db_delta',Path(db.DB_PATH).stat().st_size-kb)
    assert sum('rejected' in r for r in results)==2
    assert all(r['mapped']==r['expected'] for r in results if 'mapped' in r and (r['group']!='scan' or 'ocr' in r))
