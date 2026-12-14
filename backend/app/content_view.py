"""Current document content view; originals and historical identities are never overwritten."""
from . import db
from .source_access import require_file


def current_rule_sources(pid,sources):
    """Use the adopted layout for new rule work, retaining historical sources."""
    from .knowledge_units import parse_current
    heads={}
    for fid in {row['file_id'] for row in sources}:
        head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE h.file_id=? AND p.project_id=?',(fid,pid))
        if head and head['strategy']=='layout' and parse_current(head) and db.one("SELECT id FROM sources WHERE file_id=? AND method='advanced_layout' AND json_extract(locator,'$.parse_id')=?",(fid,head['id'])):heads[fid]=head['id']
    result=[]
    for row in sources:
        current=heads.get(row['file_id'])
        if current:
            if row['method']=='advanced_layout' and db.loads(row['locator'],{}).get('parse_id')==current:
                result.append({**row,'page_text':row['text']})
        elif row['method']!='advanced_layout':result.append(row)
    return result

def file_units(pid,fid,remote=False):
    original=require_file(pid,fid,remote)
    from . import knowledge_units, literature_library
    if literature_library.managed(original):
        selected=literature_library.published_parse(pid,fid)
        return original,selected['id'],selected_units(fid,selected['id'])
    head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE h.file_id=?',(fid,))
    if head and not knowledge_units.parse_current(head,original) and str(head['engine']).startswith(('studio:','manual:')):
        rebase_selected(pid,original,head)
        head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE h.file_id=?',(fid,))
    if not head or not knowledge_units.parse_current(head,original) or str(head['engine']).startswith('native-') and head['engine']!=knowledge_units.structure.ENGINE:
        knowledge_units.build(pid,fid,allow_material=True)
        head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE h.file_id=?',(fid,))
    return original,head['id'],selected_units(fid,head['id'])

def selected_units(fid,parse_id):
    rows=db.rows('SELECT * FROM knowledge_units WHERE parse_id=? ORDER BY ordinal',(parse_id,))
    excluded={row['page_number'] for row in db.rows("SELECT page_number FROM pages WHERE file_id=? AND review_state='not_applicable'",(fid,))}
    units=[]
    for row in rows:
        locator=db.loads(row['locator'],{});pages={locator.get('page',1)}|{item.get('locator',{}).get('page') for item in locator.get('segments',[])}
        if row['review_state']!='excluded' and not pages&excluded:units.append({**row,'locator':locator,'heading_path':db.loads(row['heading_path'],[])})
    return units


def summary_pages(original, original_pages, *, refresh=True):
    """Use adopted layout text while preserving physical page identities for previews."""
    head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE p.file_id=?',(original['id'],))
    from . import literature_library
    if literature_library.managed(original):
        head=literature_library.published_parse(original['project_id'],original['id'])
    if not head and not refresh:
        from .document_observations import observations
        result=[];superseded=db.setting('document_observation_supersessions',{})
        for page in original_pages:
            rows=db.rows("SELECT * FROM sources WHERE file_id=? AND page_id=? AND method NOT IN ('native','native_supplement','native_complete','ocr_complete','document_rule_context','advanced_layout')",(original['id'],page['id']))
            text=page['text'];extras=[]
            for observed in observations(rows,superseded,preserve_unverified=True):
                if ''.join(observed['text'].split()) not in ''.join(text.split()):extras.append(observed['text'])
            result.append({**page,'text':'\n\n'.join([text,*extras])})
        return result,None
    from .knowledge_units import parse_current
    if refresh:
        _,parse_id,units=file_units(original['project_id'],original['id'])
        head=db.one('SELECT * FROM knowledge_parses WHERE id=?',(parse_id,))
    else:parse_id=head['id'];units=selected_units(original['id'],parse_id)
    by_page={}
    for unit in units:
        number=unit['locator'].get('page',1)
        # Native text often contains only a slide heading; retain distinct image observations.
        existing=by_page.get(number,[])
        if any(''.join(unit['text'].split())==''.join(text.split()) for text in existing):continue
        by_page.setdefault(number,[]).append(unit['text'])
    metadata={row['page_number']:row for row in original_pages}
    result=[{**metadata.get(number,{'id':None,'page_number':number,'title':'','notes':''}),
        'text':'\n\n'.join(texts),'content_parse_id':parse_id} for number,texts in sorted({**{number:[] for number in metadata},**by_page}.items())]
    from .summary_structure import describe
    from .document_structure import ENGINE
    for page in result:
        selected=[];seen_text=set()
        for unit in units:
            if unit['locator'].get('page',1)!=page['page_number']:continue
            signature=''.join(unit['text'].split())
            if signature in seen_text:continue
            seen_text.add(signature);selected.append(unit)
        if selected and (head['engine']==ENGINE or head['engine'].startswith(('studio:','manual:')) or any(unit['locator'].get('block_id') or unit['locator'].get('table_structure') for unit in selected)):page['structures']=describe(selected)
    return result,parse_id


@db.atomic
def rebase_selected(pid,original,head):
    from fastapi import HTTPException
    from . import knowledge_units as units
    if head['file_hash']!=original['sha256']:raise HTTPException(409,'人工或高级解析的原件已变化，请重新核对，未替换为机器原文')
    selected=db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?',(original['id'],))
    if not selected or selected['parse_id']!=head['id']:return
    if head['engine'].startswith('studio:'):
        from . import parsing_service,research_records
        record=next((r for r in research_records.list_records(pid,'parse_result',original['id']) if 'studio:'+r['data'].get('provider','')+':'+r['data'].get('blob_sha256','')[:16]==head['engine'].split(':layout-structure-',1)[0]),None)
        if not record:raise HTTPException(409,'缺少高级解析原始结果，保留旧版本并等待复核')
        return parsing_service.adopt(pid,record['id'],record['revision'],expected_head_id=head['id'])
    stamp=units.input_stamp(original);existing=db.one('SELECT id FROM knowledge_parses WHERE file_id=? AND input_hash=? AND engine=? AND strategy=?',(original['id'],stamp,head['engine'],head['strategy']))
    if existing:return units.activate_parse(pid,existing['id'])
    identity=db.uid();db.execute('INSERT INTO knowledge_parses(id,project_id,file_id,file_hash,input_hash,engine,strategy,created_at) VALUES(?,?,?,?,?,?,?,?)',(identity,pid,original['id'],original['sha256'],stamp,head['engine'],head['strategy'],db.now()))
    from .parsers import tokens
    from .document_observations import observations
    ordinal=0
    for old in db.rows('SELECT * FROM knowledge_units WHERE parse_id=? ORDER BY ordinal',(head['id'],)):
        if old['origin'] in ('windows_ocr','visual_transcription','assistant_visual_excerpt','manual_transcription','manual','manual_transcript'):continue
        ordinal+=1;uid=db.uid();loc=db.loads(old['locator'],{});loc['previous_unit_id']=old['id']
        db.execute('INSERT INTO knowledge_units VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(uid,identity,ordinal,old['kind'],old['text'],old['content_hash'],db.dumps(loc),old['heading_path'],old['origin'],old['issues'],old['review_state'],old['id']))
        db.execute('INSERT INTO knowledge_unit_fts VALUES(?,?)',(uid,tokens(old['text'])));units.index_chunks(uid,old['text'])
    for page in db.rows('SELECT id,page_number FROM pages WHERE file_id=?',(original['id'],)):
        sources=db.rows("SELECT * FROM sources WHERE page_id=? AND method NOT IN ('native','native_supplement','document_rule_context','advanced_layout')",(page['id'],))
        for observation in observations(sources,db.setting('document_observation_supersessions',{}),preserve_unverified=True):
            ordinal+=1;uid=db.uid();loc={**observation['locator'],'page':page['page_number'],'source_id':observation['source_ids'][0],'context_stream':observation['origin']+':'+observation['source_ids'][0]}
            db.execute('INSERT INTO knowledge_units(id,parse_id,ordinal,kind,text,content_hash,locator,heading_path,origin,issues) VALUES(?,?,?,?,?,?,?,?,?,?)',(uid,identity,ordinal,'image_observation',observation['text'],units.digest(observation['text']),db.dumps(loc),'[]',observation['origin'],db.dumps(observation['issues'])))
            db.execute('INSERT INTO knowledge_unit_fts VALUES(?,?)',(uid,tokens(observation['text'])));units.index_chunks(uid,observation['text'])
    return units.activate_parse(pid,identity)


def page_views(original,rows):
    canonical,parse_id=summary_pages(original,rows)
    import hashlib
    originals={r['page_number']:r for r in rows}
    mapping={}
    for r in canonical:
        text_hash=hashlib.sha256(r['text'].encode()).hexdigest();raw=originals.get(r['page_number'],{});receipt=db.setting('page_current_review:'+str(raw.get('id')),{});state=raw.get('review_state','unreviewed')
        reviewed=bool(state=='reviewed' and (r['text']==raw.get('text') or receipt.get('file_hash')==original['sha256'] and receipt.get('parse_id')==parse_id and receipt.get('text_hash')==text_hash))
        mapping[r['page_number']]={'current_text':r['text'],'current_text_hash':text_hash,'current_parse_id':parse_id,'current_review_state':'reviewed' if reviewed else 'not_applicable' if state=='not_applicable' else 'unreviewed','historical_review_state':state,'independent_observations':[]}
    if parse_id:
        _,_,units=file_units(original['project_id'],original['id'])
        for unit in units:
            if unit['origin'] not in ('windows_ocr','visual_transcription','assistant_visual_excerpt','manual_transcription','unverified_image_transcript','manual','manual_transcript'):continue
            page=unit['locator'].get('page',1)
            if page in mapping:mapping[page]['independent_observations'].append({'unit_id':unit['id'],'origin':unit['origin'],'text':unit['text'],'review_state':unit['review_state'],'semantic_support':'claim_specific_check_required'})
    return mapping


def record_current_review(file_id,expected_hashes):
    if not isinstance(expected_hashes,dict) or not expected_hashes:return 0
    original=db.one('SELECT * FROM files WHERE id=? AND active=1',(file_id,))
    if not original:return 0
    rows=db.rows('SELECT * FROM pages WHERE file_id=? ORDER BY page_number',(file_id,));views=page_views(original,rows);count=0
    for row in rows:
        view=views.get(row['page_number'],{})
        if row['review_state']=='reviewed' and expected_hashes.get(row['id'])==view.get('current_text_hash'):
            db.set_setting('page_current_review:'+row['id'],{'file_hash':original['sha256'],'parse_id':view.get('current_parse_id'),'text_hash':view['current_text_hash'],'scope':'current_extraction_text_only','semantic_support':'not_established','reviewed_at':db.now()});count+=1
    return count
