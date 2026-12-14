"""Shared search/read service: an index hit is a location, never a support verdict."""
import math
import time
from functools import lru_cache
from . import db, security, knowledge_units as units


@lru_cache(maxsize=1)
def _superseded_ids(raw):
    # Cache only immutable JSON decoding, keyed by the exact stored bytes.
    # Each check still reads the live setting and all access controls.
    return frozenset(db.loads(raw,{}))


def source_is_excluded(pid,source_id,*,include_superseded=True):
    from .read_validation import checked
    return checked(('source_excluded',pid,source_id,include_superseded),
                   lambda: _source_is_excluded(pid,source_id,include_superseded=include_superseded))


def _source_is_excluded(pid,source_id,*,include_superseded=True):
    if include_superseded:
        setting=db.one("SELECT value FROM settings WHERE key='document_observation_supersessions'")
        if setting and source_id in _superseded_ids(setting['value']):return True
    source=db.one("SELECT s.id,s.file_id,s.method,s.text,json_extract(s.locator,'$.unit_id') AS unit_id,p.page_number,p.review_state FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id WHERE s.id=? AND f.project_id=?",(source_id,pid))
    if not source:return False
    if source['review_state']=='not_applicable':return True
    selected=None
    if source['unit_id']:
        selected=db.one('SELECT review_state,origin FROM knowledge_units WHERE id=?',(source['unit_id'],))
        if selected and selected['review_state']=='excluded':return True
    rows=db.rows("SELECT u.id,u.text,u.origin,json_extract(u.locator,'$.source_id') AS source_id FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id JOIN knowledge_heads h ON h.parse_id=p.id WHERE p.project_id=? AND p.file_id=? AND u.review_state='excluded' AND json_extract(u.locator,'$.page')=?",(pid,source['file_id'],source['page_number']))
    native=('pdfium_text_order','pdf_geometry_order','native_extraction','ooxml_structure','pptx_slide')
    for row in rows:
        if row['source_id']==source_id or source['unit_id']==row['id']:return True
        source_origin=selected['origin'] if selected and source['method']=='document_rule_context' else source['method']
        same_stream=row['origin']==source_origin or source_origin in (*native,'native','native_supplement') and row['origin'] in native
        if same_stream and source['text'].strip() and row['text'].strip() and (row['text'].strip() in source['text'] or source['text'].strip() in row['text']):return True
    return False


def eligible(pid, remote=False, collection='all', file_ids=None):
    # Ranking needs the current unit and its locator, not every unit's complete
    # dispute history and claim reviews. Decorate only the originals actually read.
    from .material_policy import research_sql
    file_scope=' AND p.file_id IN (SELECT value FROM json_each(?))' if file_ids else ''
    args=(pid,db.dumps(file_ids)) if file_ids else (pid,)
    rows=db.rows("SELECT u.*,p.project_id,p.file_id,p.file_hash,p.input_hash,p.engine,p.strategy,f.name,f.extension,f.role,(SELECT COUNT(*) FROM knowledge_disputes d WHERE d.unit_id=u.id AND d.state='open') open_disputes FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id JOIN knowledge_heads h ON h.parse_id=p.id JOIN files f ON f.id=p.file_id WHERE p.project_id=? AND f.active=1 AND u.review_state!='excluded' AND "+research_sql()+file_scope+" ORDER BY u.id",args)
    current={};permitted={};excluded={};result=[]
    with units.cache_inputs():
        for row in rows:
            fid=row['file_id']
            if fid not in current:
                original=db.one('SELECT * FROM files WHERE id=?',(fid,));current[fid]=units.parse_current(row,original)
                permitted[fid]=not remote or security.file_allows_remote(fid,pid)
                excluded[fid]={r['page_number'] for r in db.rows("SELECT page_number FROM pages WHERE file_id=? AND review_state='not_applicable'",(fid,))}
            if not current[fid] or not permitted[fid] or collection=='reviewed' and (row['review_state']!='reviewed' or row['open_disputes']):continue
            locator=db.loads(row['locator'],{})
            pages={locator.get('page',1)}|{s.get('locator',{}).get('page') for s in locator.get('segments',[])}
            if pages&excluded[fid]:continue
            result.append({**row,'locator':locator,'current':True})
    return result


@db.read_session()
@units.cache_inputs()
def search(pid, query, limit=10, remote=False, collection='all', include_units=True,file_ids=None,state='all'):
    started=time.perf_counter()
    from . import reference_knowledge, parsers, retrieval, model_install
    from fastapi import HTTPException
    if not isinstance(query,str) or not query.strip() or len(query)>5000 or type(limit) is not int or not 1<=limit<=30:raise HTTPException(422,'检索问题须为1至5000字，数量为1至30')
    if collection not in ('all', 'reviewed', 'originals'):
        from fastapi import HTTPException
        raise HTTPException(422, '知识库范围无效')
    if state not in ('all','pending','reviewed','disputed','excluded','stale'):raise HTTPException(422,'核对状态无效')
    security.require_project(pid)
    from .search_query import file_scope,excerpt
    file_ids=file_scope(pid,file_ids)
    if file_ids==[]:
        return {'items':[],'warnings':[],'collection':collection,'external_requests':False,'timings_ms':{'total':round((time.perf_counter()-started)*1000,3)}}
    available = eligible(pid, remote, collection, file_ids=file_ids)
    if state!='all':
        available=[row for row in available if (row['open_disputes']>0 if state=='disputed' else row['review_state']==state)]
    if state in ('excluded','stale'):
        return {'items':[],'warnings':['已排除或过期单元仅供目录核对，不参与可用证据检索'],'collection':collection,'external_requests':False}
    cfg = retrieval.config(pid)
    from .literature_library import enabled as is_managed
    managed_library=is_managed(pid)
    if managed_library:
        # The original FTS contains pre-correction text. Rank only published units.
        include_units=True
    combined=bool(available and include_units and (managed_library or collection!='originals'))
    by_id = {r['id']: r for r in available}
    # Skip the duplicate legacy lexical pass when current structured units have
    # a compatible dense index. The warning from that legacy-only path otherwise
    # falsely implies that the unit-level dense/rerank pipeline is unavailable.
    unit_vector_ready=False
    if combined and db.setting('reference_knowledge:'+pid,{}).get('semantic_enabled',True):
        try:
            if model_install.status(cfg['model'])['ready']:
                unit_model_keys=retrieval.compatible_model_keys(cfg['model'])
                unit_vector_ready=bool(db.one(
                    'SELECT 1 FROM knowledge_unit_vectors v '
                    'JOIN knowledge_unit_chunks ch ON ch.id=v.chunk_id AND ch.text_hash=v.text_hash '
                    'JOIN knowledge_units u ON u.id=v.unit_id '
                    'JOIN knowledge_parses p ON p.id=u.parse_id '
                    'JOIN knowledge_heads h ON h.parse_id=p.id '
                    'WHERE p.project_id=? AND v.model IN (SELECT value FROM json_each(?)) '
                    'AND u.id IN (SELECT value FROM json_each(?)) LIMIT 1',
                    (pid,db.dumps(unit_model_keys),db.dumps(list(by_id)))))
        except (ValueError,RuntimeError,ImportError):
            # Preserve the established lexical fallback when the local model is absent.
            unit_vector_ready=False
    use_unit_hybrid=bool(unit_vector_ready and collection!='originals')
    if managed_library or use_unit_hybrid:
        original={'items':[],'mode':'unit_dense_hybrid' if use_unit_hybrid else 'keyword','warnings':[],'external_requests':False}
    else:
        original=reference_knowledge.search_legacy(pid,query,min(100,max(limit,int(cfg['candidate_k']))) if combined else limit,remote,**({'file_ids':file_ids} if file_ids else {}),**({'rerank_override':'fusion'} if combined else {}))
    from .search_query import lexical_terms
    query_words=set(lexical_terms(query))
    raw = []
    for hit in original['items']:
        if file_ids and hit['file_id'] not in file_ids:continue
        if (remote or collection!='originals') and source_is_excluded(pid,hit['id']):continue
        related = [u for u in available if u['file_id'] == hit['file_id'] and u['locator'].get('page') == hit.get('page_number') and
                   (u['locator'].get('source_id') == hit['id'] or hit['text'].strip() in u['text'] or u['text'].strip() in hit['text'])]
        # A page source may span several units. Resolve to the unit matching
        # this question, and display exactly the text that its handle will read.
        candidate = min(related,key=lambda u:(
            -len(query_words & set(lexical_terms(u['text']))),
            u['origin'] != hit.get('method'),u['ordinal'],u['id'])) if related else None
        if managed_library and candidate is None:continue
        if collection!='originals' and candidate is None and any(u['file_id']==hit['file_id'] for u in available):
            continue
        if (collection == 'reviewed' or state!='all') and candidate is None:
            continue
        if candidate:
            hit={**hit,'text':candidate['text'],'locator':candidate['locator'],
                 'page_number':candidate['locator'].get('page',hit.get('page_number')),
                 'origin_source_id':hit['id'],'origin_source_locator':hit['locator']}
        raw.append({**hit, 'knowledge_unit_id': candidate['id'] if candidate else None, 'unit_hash': candidate['content_hash'] if candidate else None,
                    'unit_review_state': candidate['review_state'] if candidate else 'pending', 'semantic_support': 'not_checked'})
    if not include_units or (collection == 'originals' and not managed_library) or not available:
        return {**original, 'items': [{**hit,'preview_text':excerpt(hit['text'],query)} for hit in raw], 'collection': collection}
    from .search_query import expanded_terms
    terms = expanded_terms(pid,query)
    ranked = []
    if terms and by_id:
        match = ' OR '.join('"' + x.replace('"', '') + '"' for x in terms)
        candidates=db.rows('WITH ranked AS MATERIALIZED (SELECT ft.unit_id,p.file_id,bm25(knowledge_unit_fts) AS rank '
            'FROM knowledge_unit_fts ft JOIN knowledge_units u ON u.id=ft.unit_id JOIN knowledge_parses p ON p.id=u.parse_id '
            'JOIN knowledge_heads h ON h.parse_id=p.id WHERE knowledge_unit_fts MATCH ? AND p.project_id=? '
            'AND u.id IN (SELECT value FROM json_each(?))), numbered AS '
            '(SELECT *,row_number() OVER (PARTITION BY file_id ORDER BY rank,unit_id) AS position FROM ranked) '
            'SELECT * FROM numbered WHERE position<=30 ORDER BY position,rank,unit_id LIMIT 500',
            (match,pid,db.dumps(list(by_id))))
        from .search_ranking import rank as concept_rank
        ranked=concept_rank([{**r,'id':r['unit_id'],'text':by_id[r['unit_id']]['text'],'name':by_id[r['unit_id']]['name']} for r in candidates],query,100)
    scores = {r['unit_id']: 1 / (61 + i) for i, r in enumerate(ranked)}
    cfg = retrieval.config(pid)
    from .optimization import enabled
    v2=enabled('rerank');matched={}
    dense_pipeline={'status':'skipped','matrix_cache_hit':False}
    if by_id and db.setting('reference_knowledge:'+pid,{}).get('semantic_enabled',True) and model_install.status(cfg['model'])['ready']:
        namespace = retrieval.model_key(cfg['model'])
        vector_rows = [r for r in db.rows('SELECT v.*,ch.text_hash AS current_hash,ch.char_start,ch.char_end,p.id AS parse_id,p.file_id,p.file_hash,p.input_hash FROM knowledge_unit_vectors v JOIN knowledge_unit_chunks ch ON ch.id=v.chunk_id JOIN knowledge_units u ON u.id=v.unit_id JOIN knowledge_parses p ON p.id=u.parse_id WHERE p.project_id=? AND v.model IN (SELECT value FROM json_each(?)) ORDER BY (v.model=?) DESC', (pid, db.dumps(retrieval.compatible_model_keys(cfg['model'])),namespace)) if r['unit_id'] in by_id and r['text_hash'] == r['current_hash']]
        unique_vectors={}
        for row in vector_rows:unique_vectors.setdefault(row['chunk_id'],row)
        vector_rows=list(unique_vectors.values())
        if vector_rows:
            try:
                from . import ai_cache_policy
                enabled=ai_cache_policy.settings()['unit_matrix_cache_enabled']
                q = retrieval.query_embedding(query, cfg['model'])
                if v2:
                    hits,cache_hit=retrieval.unit_dense_hits(pid,namespace,vector_rows,q,cache_enabled=enabled)
                    matched={r['unit_id']:r['matched_chunks'] for r in hits}
                    dense=[(r['unit_id'],r['score']) for r in hits]
                else:dense,cache_hit=retrieval.unit_dense_scores(pid,namespace,vector_rows,q,cache_enabled=enabled)
                dense_pipeline={'status':'completed','matrix_cache_hit':cache_hit,'cache_enabled':enabled,
                                'scored_units':len(dense),'cache_scope':'project_model_chunk_versions_numeric_only'}
                for position, (uid, _) in enumerate(dense):
                    scores[uid] = scores.get(uid, 0) + 1 / (61 + position)
            except (ValueError,RuntimeError,ImportError) as error:
                dense_pipeline={'status':'failed','matrix_cache_hit':False}
                original.setdefault('warnings', []).append('结构单元向量检索未完成：' + str(error))
    references = {}
    for ref in db.rows('SELECT * FROM bibliography WHERE project_id=? ORDER BY created_at,id', (pid,)):
        references.setdefault(ref['file_id'], []).append(ref)
    found = []
    for uid in sorted(scores, key=lambda x: (-scores[x], x)):
        u = by_id[uid]; refs = references.get(u['file_id'], []); meta = db.loads(refs[0]['metadata'], {}) if refs else {}
        found.append({**u, 'heading_path':db.loads(u['heading_path'],[]), 'id': 'unit:' + uid, 'knowledge_unit_id': uid, 'unit_hash': u['content_hash'], 'page_number': u['locator'].get('page'),
                      'reference_ids': [r['id'] for r in refs], 'reference_title': meta.get('title', u['name']), 'reference_id': refs[0]['id'] if refs else None,
                      'text': u['text'], 'fusion_score': scores[uid], 'matched_chunks':matched.get(uid,[]), 'semantic_support': 'not_checked'})
    # Fuse ranks, preserving provenance instead of deduplicating similar-looking prose.
    merged={};fusion={}
    for position,hit in enumerate(found,1):
        key=hit['knowledge_unit_id'];merged[key]=hit;fusion[key]=hit['fusion_score']
    for position,hit in enumerate(raw,1):
        key=hit.get('knowledge_unit_id') or hit['id'];merged.setdefault(key,hit);fusion[key]=fusion.get(key,0)+1/(60+position)
    pool=min(100,max(limit,int(cfg['candidate_k'])))
    result=[{**merged[key],'fusion_rank':position} for position,key in enumerate(sorted(merged,key=lambda key:(-fusion[key],key))[:pool],1)]
    if dense_pipeline['status']!='completed' and original.get('mode')!='neural_keyword_rrf':
        from .search_ranking import rank as concept_rank
        result=concept_rank(result,query,len(result))
        result=[{**hit,'fusion_rank':i} for i,hit in enumerate(result,1)]
    pipeline={'fusion_candidates':len(result),'dense':dense_pipeline,'rerank':{'status':'skipped','type':'cross_encoder','scored':0}}
    if result and db.setting('reference_knowledge:'+pid,{}).get('rerank_enabled',True):
        if model_install.status(cfg['cross_encoder'])['ready']:
            rank_inputs=[];by_identifier={r['id']:r for r in result};words=[w.casefold() for w in terms if len(w)>1]
            for hit in result:
                text=hit['text'];uid=hit.get('knowledge_unit_id')
                if v2 and not uid:
                    # Legacy source embeddings represent the entire source
                    # including its location header; preserve that exact scope.
                    rank_inputs.append({**hit,'parent_id':hit['id'],'text':retrieval.embedding_text(hit),
                        'ranking_locator':{'source_id':hit['id'],'char_start':0,'char_end':len(text),'scope':'whole_source_embedding_input'}})
                    continue
                if uid:
                    chunks=db.rows('SELECT id,char_start,char_end,text FROM knowledge_unit_chunks WHERE unit_id=? ORDER BY char_start',(uid,))
                    if v2:
                        selected=[c for m in hit.get('matched_chunks',[]) for c in chunks if c['id']==m['chunk_id'] and c['char_start']==m['start_cp'] and c['char_end']==m['end_cp']]
                        if not selected:
                            selected=sorted([c for c in chunks if any(w in c['text'].casefold() for w in words)],
                                key=lambda c:(-sum(c['text'].casefold().count(w) for w in words),c['char_start'],c['id']))[:3]
                        if selected:
                            for c in selected:
                                rank_inputs.append({**hit,'id':hit['id']+'#'+c['id'],'text':c['text'],'parent_id':hit['id'],
                                    'ranking_locator':{'chunk_id':c['id'],'char_start':c['char_start'],'char_end':c['char_end'],'scope':'matched_index_excerpt','channel':'dense' if hit.get('matched_chunks') else 'lexical_window'}})
                            continue
                        if len(text)>240:
                            hit['rerank_status']='not_reranked_no_valid_excerpt';continue
                    elif chunks:
                        chunk=max(chunks,key=lambda c:sum(c['text'].casefold().count(w) for w in words));text=chunk['text']
                        hit['ranking_locator']={'chunk_id':chunk['id'],'char_start':chunk['char_start'],'char_end':chunk['char_end'],'scope':'index_excerpt_only'}
                rank_inputs.append({**hit,'text':text})
            try:
                scored=retrieval.cross_encoder_rerank(query,rank_inputs,cfg['cross_encoder'])
                if v2:
                    winners={}
                    for r in scored:
                        parent=r.get('parent_id',r['id'])
                        if parent not in winners or r['rerank_score']>winners[parent]['rerank_score']:winners[parent]=r
                    if len(winners)==len(result) and all(__import__('math').isfinite(r['rerank_score']) for r in winners.values()):
                        result=[{**hit,'rerank_score':winners[hit['id']]['rerank_score'],'ranking_locator':winners[hit['id']].get('ranking_locator')} for hit in result]
                        result.sort(key=lambda h:(-h['rerank_score'],h['fusion_rank'],h['id']))
                        for i,h in enumerate(result,1):h['rerank_rank']=i
                    else:pipeline['rerank']['downgrade']='incomparable_candidate_batch'
                else:result=[{**by_identifier[r['id']],'rerank_score':r['rerank_score'],'rerank_rank':r['rerank_rank'],'rerank_cache_hit':r.get('rerank_cache_hit',False)} for r in scored]
                pipeline['rerank']={'status':'completed','type':'cross_encoder','model':cfg['cross_encoder'],'scored':len(scored),'cache_hits':sum(bool(r.get('rerank_cache_hit')) for r in scored),'input_scope':'index_excerpt_parent_evidence_read_separately'}
            except Exception as error:
                pipeline['rerank']['status']='failed';original.setdefault('warnings',[]).append('证据单元重排未完成，保留融合排序：'+str(error))
        else:pipeline['rerank']['status']='unavailable'
    if remote:
        permitted={fid:security.file_allows_remote(fid,pid) for fid in {r['file_id'] for r in result}}
        result=[r for r in result if permitted[r['file_id']]]
    return {**original, 'items': [{**hit,'preview_text':excerpt(hit['text'],query)} for hit in result[:limit]], 'collection': collection, 'unit_candidates': len(found), 'unit_pipeline':pipeline,'unit_vector_index': 'local_versioned', 'semantic_support': 'not_checked','timings_ms':{**original.get('timings_ms',{}),'original_pipeline_total':original.get('timings_ms',{}).get('total'),'total':round((time.perf_counter()-started)*1000,3)}}


def read_source(pid, source_id, remote=False, max_chars=16000):
    from . import reference_knowledge
    if source_id.startswith('unit:'):
        uid = source_id[5:]; item = units.get(pid, uid, remote)
        return {**item, **units.read(pid, uid, remote=remote, max_chars=max_chars), 'id': source_id, 'knowledge_unit_id': uid}
    if remote and source_is_excluded(pid,source_id):
        from fastapi import HTTPException
        raise HTTPException(403,'该原始索引涉及已排除单元，请使用明确可用的结构单元，不能以旧片段绕过排除')
    item = reference_knowledge.get_chunk(pid, source_id, remote)
    candidates = [u for u in eligible(pid, remote) if u['file_id'] == item['file_id'] and u['locator'].get('page') == item.get('page_number') and
                  (u['locator'].get('source_id') == source_id or item['text'].strip() in u['text'] or u['text'].strip() in item['text'])]
    if candidates:
        preferred = next((u for u in candidates if u['origin'] == item.get('method')), candidates[0])
        reading=units.read(pid, preferred['id'], remote=remote, max_chars=max_chars)
        observed={p['id'] for p in reading.get('passages',[])}
        alternatives=[u['id'] for u in candidates]
        reading['mapping_candidates']=alternatives
        reading['mapping_ambiguous']=len(alternatives)>1
        reading['unread_candidate_ids']=[uid for uid in alternatives if uid not in observed]
        return {**item, **reading, 'id': source_id, 'knowledge_unit_id': preferred['id']}
    if len(item['text'])>max_chars:
        return {k:v for k,v in {**item,'status':'needs_narrower_range','complete':False,'knowledge_unit_id':None,'action':'旧版来源过长，请先建立结构化版本后分步读取'}.items() if k not in ('text','normalized')}
    return {**item, 'status': 'read', 'complete': False, 'scope': 'legacy_fragment_only', 'issues': ['structure_not_built'], 'semantic_support': 'not_checked', 'knowledge_unit_id': None}


def prepare_writing(pid, query, sid, limit=8, budget_bytes=None):
    from .knowledge_router import prepare_writing as prepare
    return prepare(pid,query,sid,limit,budget_bytes=budget_bytes)


def for_model(read):
    result={k:v for k,v in read.items() if k not in ('passages','disputes')}
    result['passage_locations']=[{k:v for k,v in passage.items() if k!='text'} for passage in read.get('passages',[])]
    result['disputes']=[{k:d[k] for k in ('kind','note','state','resolution') if k in d} for d in read.get('disputes',[])]
    return result


def build_project(pid, payload, progress=None):
    from .material_policy import research_sql
    files = [units.file_record(pid, payload['file_id'])] if payload.get('file_id') else db.rows("SELECT f.* FROM files f WHERE f.project_id=? AND "+research_sql(inventory=True)+" AND f.active=1 ORDER BY f.id", (pid,))
    from .task_transitions import active_owner
    owner=active_owner();task=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],)) if owner else None
    execution=db.one('SELECT work_cursor_blob FROM ai_task_execution WHERE task_id=?',(task['id'],)) if task else None
    saved=db.loads((execution or {}).get('work_cursor_blob'),{})
    saved=saved if saved.get('kind')=='build_project' else {}
    results = saved.get('results',[]); failures = saved.get('failures',[])
    completed={r['file_id'] for r in results}
    for index, original in enumerate(files):
        if original['id'] in completed:continue
        if progress:
            progress(original['name'], int(5 + 75 * index / max(1, len(files))))
        try:
            head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE h.file_id=?',(original['id'],))
            if payload.get('preserve_head') and head and units.parse_current(head,original):
                from .literature_evidence import compile_document
                compile_document(pid,original['id'])
                results.append({'file_id':original['id'],'parse_id':head['id'],'preserved_current_head':True});continue
            from . import literature_library
            if literature_library.managed(original):
                review = literature_library.create_candidate(pid,original['id'])
                results.append({'file_id':original['id'],'parse_id':review['parse']['id'],'candidate':True})
                continue
            result = units.build(pid, original['id'], payload.get('strategy', 'paragraphs'), payload.get('engine', units.structure.ENGINE), payload.get('activate', True))
            from .literature_evidence import compile_document
            record=compile_document(pid,original['id'])
            results.append({'file_id':original['id'],'parse_id':result['id'],'units':len(result['units']),'native_cards':len(record['cards'])})
        except Exception as error:
            from .task_scheduling import WorkUnitYield
            if isinstance(error,(WorkUnitYield,InterruptedError)):raise
            failures.append({'file_id': original['id'], 'name': original['name'], 'error': str(error)[:500]})
        if task:
            from .task_scheduling import boundary
            boundary(task,{'kind':'build_project','results':results,'failures':failures})
    index = index_units(pid, progress,file_ids=[f['id'] for f in files])
    return {'files': results, 'failures': failures, 'index': index, 'external_requests': False, 'semantic_quality_verified': False}


def index_units(pid, progress=None,file_ids=None):
    from . import retrieval, model_install
    cfg = retrieval.config(pid)
    if not model_install.status(cfg['model'])['ready']:
        return {'indexed': 0, 'mode': 'full_text', 'warning': '本地模型未就绪；未下载模型，结构化全文检索可用'}
    namespace = retrieval.model_key(cfg['model']); all_units = eligible(pid)
    if file_ids is not None:all_units=[u for u in all_units if u['file_id'] in set(file_ids)]
    current = {(r['chunk_id'],r['text_hash']) for r in db.rows('SELECT chunk_id,text_hash FROM knowledge_unit_vectors WHERE model IN (SELECT value FROM json_each(?))', (db.dumps(retrieval.compatible_model_keys(cfg['model'])),))}
    active_ids={u['id'] for u in all_units}
    chunks=db.rows('SELECT ch.* FROM knowledge_unit_chunks ch JOIN knowledge_units u ON u.id=ch.unit_id JOIN knowledge_parses p ON p.id=u.parse_id WHERE p.project_id=?',(pid,))
    changed = [u for u in chunks if u['unit_id'] in active_ids and (u['id'],u['text_hash']) not in current]
    for start in range(0, len(changed), 16):
        if progress:
            progress('建立本地结构单元索引', 80 + int(18 * start / max(1, len(changed))))
        batch = changed[start:start + 16]
        try:vectors = retrieval.embed([u['text'] for u in batch], cfg['model'])
        except (ImportError,RuntimeError,ValueError) as error:
            return {'indexed':start,'mode':'full_text','state':'degraded','warning':'可选向量运行时不可用，全文检索仍可用：'+str(error)[:300]}
        with db.transaction():
            for u, vector in zip(batch, vectors):
                db.execute('INSERT OR REPLACE INTO knowledge_unit_vectors VALUES(?,?,?,?,?,?)', (u['unit_id'],u['id'], namespace, u['text_hash'], len(vector), vector.tobytes()))
        from .task_transitions import active_owner
        owner=active_owner()
        if owner:
            from .task_scheduling import boundary
            boundary(db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],)),{'indexed_chunk':batch[-1]['id']})
    return {'indexed': len(changed), 'model': cfg['model'], 'mode': 'local_dense_and_full_text'}


def excluded_source_ids(pid,sources):
    """Batch the same source/unit exclusion relation for complete rule snapshots."""
    if not sources:return set()
    locations={s['id']:db.loads(s.get('locator'),{}) for s in sources};unit_ids=list({v.get('unit_id') for v in locations.values() if v.get('unit_id')});selected={}
    for offset in range(0,len(unit_ids),400):
        batch=unit_ids[offset:offset+400];marks=','.join('?' for _ in batch)
        selected.update({u['id']:u for u in db.rows('SELECT u.id,u.origin,u.review_state FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id WHERE p.project_id=? AND u.id IN ('+marks+')',(pid,*batch))})
    excluded=db.rows("SELECT u.*,p.file_id FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id JOIN knowledge_heads h ON h.parse_id=p.id WHERE p.project_id=? AND u.review_state='excluded'",(pid,))
    native={'pdfium_text_order','pdf_geometry_order','native_extraction','ooxml_structure','pptx_slide','native','native_supplement'};result=set()
    for source in sources:
        loc=locations[source['id']];unit=selected.get(loc.get('unit_id'))
        if unit and unit['review_state']=='excluded':result.add(source['id']);continue
        origin=unit['origin'] if unit and source.get('method')=='document_rule_context' else source.get('method')
        for current in excluded:
            place=db.loads(current['locator'],{})
            if current['file_id']!=source['file_id'] or place.get('page')!=source.get('page_number'):continue
            same=origin==current['origin'] or origin in native and current['origin'] in native
            if place.get('source_id')==source['id'] or same and source['text'].strip() and current['text'].strip() and (source['text'].strip() in current['text'] or current['text'].strip() in source['text']):result.add(source['id']);break
    return result
