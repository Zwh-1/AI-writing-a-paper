"""Whole native-page rule inputs, separate from legacy navigation windows."""
import hashlib
from collections import defaultdict
from . import db,security

VERSION='rule-original-page-v1'
METHOD='native_complete'


def prepare(pid,file_ids=None,source_ids=None):
    from . import parsers
    from .source_payload import token_upper_bound
    from .search_query import file_scope
    file_ids=file_scope(pid,file_ids) if file_ids else None
    from services.parser_versions import native_contract
    parser_fingerprint=native_contract()['fingerprint']
    selected_pages=None
    if source_ids is not None:
        selected=db.rows('SELECT s.page_id,f.id AS file_id FROM sources s JOIN files f ON f.id=s.file_id WHERE f.project_id=? AND s.id IN (SELECT value FROM json_each(?))',(pid,db.dumps(source_ids)))
        selected_pages={r['page_id'] for r in selected}
        selected_files={r['file_id'] for r in selected}
        if file_ids is not None:selected_files &= set(file_ids)
        file_ids=list(selected_files)
        if not file_ids:return {'created':0,'blocked_pages':[]}
    files=db.rows("SELECT * FROM files WHERE project_id=? AND role='rules' AND active=1 AND status='ready'"+
                  (' AND id IN (SELECT value FROM json_each(?))' if file_ids is not None else ''),
                  (pid,*([db.dumps(file_ids)] if file_ids is not None else [])))
    created=0;blocked=[]
    for file in files:
        # Adopted layout/manual sources remain the authoritative view for that file.
        head=db.one('SELECT p.* FROM knowledge_heads h JOIN knowledge_parses p ON p.id=h.parse_id WHERE h.file_id=?',(file['id'],))
        if head and head['strategy']=='layout':
            from .knowledge_units import parse_current
            if parse_current(head,file) and db.one("SELECT id FROM sources WHERE file_id=? AND method='advanced_layout' AND json_extract(locator,'$.parse_id')=? LIMIT 1",(file['id'],head['id'])):continue
        pages={r['page_number']:r for r in db.rows("SELECT * FROM pages WHERE file_id=? AND review_state!='not_applicable'",(file['id'],))}
        # Small sources already contain their complete native text; avoid changing their identities.
        long_pages={r['page_number'] for r in pages.values() if len(r['text'])>1000 and (selected_pages is None or r['id'] in selected_pages)}
        ocr_result=prepare_observations(pid,file,selected_pages)
        created+=ocr_result['created'];blocked.extend(ocr_result['blocked_pages'])
        if not long_pages:continue
        with security.safe_object(file['sha256']).open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()!=file['sha256']:raise ValueError('原件哈希变化，未准备规则输入')
        # Only the current local parser reads original bytes; no OCR or model requests here.
        for original in parsers.parse_pages(security.safe_object(file['sha256']).read_bytes(),file['extension']):
            page=pages.get(original['number'])
            if original['number'] not in long_pages or not page:continue
            text=original['text']+('\n[备注]\n'+original['notes'] if original.get('notes') else '')
            if len(text)<=1000:continue
            from .provider import config
            cfg=config()
            if token_upper_bound('',text)+int(cfg.get('max_output_tokens',8192))>int(cfg.get('context_limit',100000)):
                blocked.append(page['id']);continue
            unknown=db.one("SELECT w.item_key FROM rule_work_items w JOIN sources s ON s.id=w.source_id WHERE w.project_id=? AND s.page_id=? AND w.state='unresolved_remote' LIMIT 1",(pid,page['id']))
            if unknown:blocked.append(page['id']);continue
            identity=hashlib.sha256(db.dumps([VERSION,parser_fingerprint,file['id'],page['id'],file['sha256'],text]).encode()).hexdigest()[:32]
            if db.one('SELECT id FROM sources WHERE id=?',(identity,)):continue
            loc={'kind':file['extension'].lstrip('.'),'page':page['page_number'],'char_start':0,'char_end':len(text),
                 'source_contract':VERSION,'parser_fingerprint':parser_fingerprint,'original_hash':file['sha256'],'read_scope':'complete_original_page','extraction_origin':'native_original'}
            indexed=parsers.tokens(text)
            with db.transaction() as connection:
                inserted=connection.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,file['id'],page['id'],db.dumps(loc),text,text,'rule_candidate',METHOD,0)).rowcount
                if inserted:connection.execute('INSERT INTO source_fts VALUES(?,?)',(identity,indexed))
            created+=int(bool(inserted))
    return {'created':created,'blocked_pages':blocked,'external_requests':False}


def prepare_observations(pid,file,selected_pages=None):
    from .document_observations import observations
    from .parsers import tokens
    rows=db.rows("SELECT s.*,p.page_number,p.review_state FROM sources s JOIN pages p ON p.id=s.page_id WHERE s.file_id=? AND s.method='windows_ocr' AND p.review_state!='not_applicable'",(file['id'],))
    groups=defaultdict(list)
    for row in rows:
        if selected_pages is None or row['page_id'] in selected_pages:groups[row['page_id']].append(row)
    superseded=db.setting('document_observation_supersessions',{});created=0;blocked=[]
    for page_id,rows in groups.items():
        if db.one("SELECT w.item_key FROM rule_work_items w JOIN sources s ON s.id=w.source_id WHERE w.project_id=? AND s.page_id=? AND w.state='unresolved_remote' LIMIT 1",(pid,page_id)):
            blocked.append(page_id);continue
        by_id={r['id']:r for r in rows};current_ids=set()
        for observation in observations(rows,superseded,preserve_unverified=True):
            ids=observation['source_ids'];text=observation['text']
            structural_issues=set(observation['issues'])-{'ocr_requires_original_comparison','retained_beyond_verified_excerpt'}
            if structural_issues or not all(i in by_id for i in ids):
                blocked.append(page_id);continue
            if len(ids)==1 and by_id[ids[0]]['text']==text:continue
            identity=hashlib.sha256(db.dumps([VERSION,'ocr',file['id'],page_id,file['sha256'],ids,text]).encode()).hexdigest()[:32]
            loc={**observation['locator'],'page':rows[0]['page_number'],'source_contract':VERSION,
                 'original_hash':file['sha256'],'extraction_origin':observation['origin'],'original_source_ids':ids,'source_issues':observation['issues'],
                 'original_image_review_required':True,'read_scope':'complete_saved_observation_not_original_image'}
            current_ids.add(identity)
            indexed=tokens(text)
            with db.transaction() as connection:
                inserted=connection.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,file['id'],page_id,db.dumps(loc),text,text,'rule_candidate','ocr_complete',0)).rowcount
                if inserted:connection.execute('INSERT INTO source_fts VALUES(?,?)',(identity,indexed))
                previous=connection.execute("SELECT id,locator FROM sources WHERE file_id=? AND page_id=? AND method='ocr_complete' AND id!=?",(file['id'],page_id,identity)).fetchall()
                updated=db.setting('document_observation_supersessions',{})
                for old in previous:
                    old_loc=db.loads(old['locator'],{})
                    if set(old_loc.get('original_source_ids',[]))==set(ids):updated[old['id']]={'replacement_source_id':identity,'reason':'complete_observation_input_refresh'}
                if previous:db.set_setting('document_observation_supersessions',updated)
            created+=int(bool(inserted))
        # A formerly coherent OCR view cannot remain current after conflicts or missing slices appear.
        with db.transaction() as connection:
            previous=connection.execute("SELECT id FROM sources WHERE file_id=? AND page_id=? AND method='ocr_complete'",(file['id'],page_id)).fetchall()
            updated=db.setting('document_observation_supersessions',{})
            for old in previous:
                if old['id'] in current_ids:updated.pop(old['id'],None)
                else:updated[old['id']]={'replacement_source_id':next(iter(current_ids)) if len(current_ids)==1 else None,'reason':'complete_observation_input_refresh'}
            if previous:db.set_setting('document_observation_supersessions',updated)
    return {'created':created,'blocked_pages':list(dict.fromkeys(blocked))}


def prefer(sources):
    """Keep original IDs as aliases; distinct observations and manual text stay separate."""
    from .rule_pipeline import exact_quote
    from services.parser_versions import native_contract
    parser_fingerprint=native_contract()['fingerprint']
    unknown={}
    if sources and sources[0].get('project_id'):
        for row in db.rows("SELECT s.page_id,w.source_id FROM rule_work_items w JOIN sources s ON s.id=w.source_id WHERE w.project_id=? AND w.state='unresolved_remote'",(sources[0]['project_id'],)):
            unknown.setdefault(row['page_id'],set()).add(row['source_id'])
    frozen=[s for s in sources if s.get('page_id') in unknown and s['method'] in (METHOD,'ocr_complete') and s['id'] in unknown[s['page_id']]]
    sources=[s for s in sources if s['method'] not in (METHOD,'ocr_complete') or s.get('page_id') not in unknown]
    sources=[s for s in sources if not any(parent.get('page_id')==s.get('page_id') and ((parent['method']==METHOD and s['method'] in ('native','native_supplement') and exact_quote(parent['text'],s['text']) is not None) or (parent['method']=='ocr_complete' and s['id'] in db.loads(parent['locator'],{}).get('original_source_ids',[]))) for parent in frozen)]
    full=defaultdict(list)
    for source in sources:
        loc=db.loads(source.get('locator'),{})
        if source['method'] in (METHOD,'ocr_complete') and loc.get('source_contract')==VERSION and (source['method']=='ocr_complete' or loc.get('parser_fingerprint')==parser_fingerprint) and loc.get('original_hash')==source.get('file_sha256'):
            source={**source,'_legacy_source_ids':db.loads(source['locator'],{}).get('original_source_ids',[]) if source['method']=='ocr_complete' and source.get('page_id') not in unknown else []};full[(source['file_id'],source.get('page_id'))].append(source)
    output=[{**s,'_legacy_source_ids':[]} for s in frozen]
    for source in sources:
        candidates=full.get((source['file_id'],source.get('page_id')),[])
        if source['method'] in (METHOD,'ocr_complete'):
            # Old canonical versions are historical navigation, never mixed into fresh input.
            continue
        match=next((row for row in candidates if ((row['method']==METHOD and source['method'] in ('native','native_supplement')) or (row['method']=='ocr_complete' and source['id'] in db.loads(row['locator'],{}).get('original_source_ids',[]))) and exact_quote(row['text'],source['text']) is not None),None)
        if match:match['_legacy_source_ids'].append(source['id'])
        else:output.append(source)
    output.extend(row for rows in full.values() for row in rows)
    return sorted(output,key=lambda r:(r['file_id'],r.get('page_number') or 0,r['id']))
