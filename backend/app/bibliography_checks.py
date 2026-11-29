"""Field-level bibliography checks retain both original and registry evidence."""
import re,unicodedata
from urllib.parse import quote as urlquote
from . import db,security

VERSION='bibliography-source-check-v1'

def normalize(value):return re.sub(r'[^\w\u4e00-\u9fff]','',unicodedata.normalize('NFKC',str(value))).casefold()

def check(pid,fid,use_public_metadata=False):
    from .content_view import file_units
    original,parse_id,units=file_units(pid,fid)
    front=[u for u in units if u['locator'].get('page',1)<=2 and u['origin'] in ('pdf_geometry_order','pdfium_text_order','native_extraction','ooxml_structure')]
    refs=db.rows('SELECT * FROM bibliography WHERE project_id=? AND file_id=? ORDER BY created_at',(pid,fid));result=[]
    for ref in refs:
        metadata=db.loads(ref['metadata'],{});fields={}
        for field in ('title','year','doi','authors'):
            values=metadata.get(field,[] if field=='authors' else '')
            values=values if isinstance(values,list) else [values]
            evidence=[];missing=[]
            for value in values:
                if not value or str(value).casefold() in ('et al.','et al','等'):continue
                found=[];requested=normalize(value)
                for u in front:
                    if requested and requested in normalize(u['text']):found.append({'unit_id':u['id'],'unit_hash':u['content_hash'],'page':u['locator'].get('page'),'matched_value':value,'quote':u['text']})
                if found:evidence.extend(found)
                else:missing.append(value)
            fields[field]={'status':'not_provided' if not any(values) else 'located_in_original' if evidence and not missing else 'partially_located' if evidence else 'needs_original_review','evidence':evidence,'unmatched_values':missing}
        receipt={'schema':VERSION,'reference_id':ref['id'],'reference_revision':ref['revision'],'file_hash':original['sha256'],'parse_id':parse_id,'fields':fields,'registry':{'state':'not_requested'},'human_approval':False,'checked_at':db.now()}
        previous=db.setting('bibliography_check:'+ref['id'],{})
        if not use_public_metadata and previous.get('reference_revision')==ref['revision'] and previous.get('file_hash')==original['sha256']:receipt['registry']=previous.get('registry',receipt['registry'])
        if use_public_metadata:
            if not security.file_allows_remote(fid,pid):raise ValueError('该原件或来源禁止向外部书目服务发送标识信息')
            doi=str(metadata.get('doi','')).strip()
            doi=re.sub(r'^https?://(?:dx\.)?doi\.org/','',doi,flags=re.I)
            if not re.fullmatch(r'10\.\d{4,9}/\S{1,280}',doi):receipt['registry']={'state':'needs_doi','note':'缺少可查询的DOI；未根据题名猜测唯一记录'}
            else:
                from .literature_connectors import http_client
                try:
                    with http_client('https://api.crossref.org',timeout=20) as client:
                        response=client.get('https://api.crossref.org/works/'+urlquote(doi,safe=''),headers={'User-Agent':'YantaiLiteratureWorkbench/1.1 (bibliography field verification)'})
                        if response.status_code==404:receipt['registry']={'state':'not_found_in_selected_registry'}
                        else:
                            response.raise_for_status();item=response.json()['message']
                            candidates={'doi':item.get('DOI',''),'title':(item.get('title') or [''])[0],'authors':[' '.join([a.get('family',''),a.get('given','')]).strip() for a in item.get('author',[])],'journal':(item.get('container-title') or [''])[0],'published_dates':{k:item[k].get('date-parts',[]) for k in ('published','published-print','published-online','issued') if isinstance(item.get(k),dict)}}
                            differences={key:{'current':metadata.get(key),'registry':candidates[key]} for key in ('doi','title','journal') if metadata.get(key) and normalize(metadata[key])!=normalize(candidates[key])}
                            receipt['registry']={'state':'differences_found' if differences else 'identifier_and_title_match','source':'Crossref member-deposited metadata','candidate':candidates,'differences':differences,'retrieved_at':db.now(),'automatic_adoption':False}
                except Exception as error:receipt['registry']={'state':'lookup_unavailable','error':security.redact(error)[:300]}
        db.set_setting('bibliography_check:'+ref['id'],receipt);result.append(receipt)
    return result
