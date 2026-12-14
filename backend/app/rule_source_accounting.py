from .rule_snapshot import read_snapshot
"""Current original-unit accounting and conservative replay of saved classifications."""
from collections import defaultdict
from . import db, rule_pipeline as pipeline, source_payload
from .rule_extraction_coverage import assess, current_receipt, folded


def inputs(pid):
    sources = pipeline.source_scope(pid)
    work = defaultdict(list)
    for row in db.rows('SELECT * FROM rule_work_items WHERE project_id=? ORDER BY updated_at DESC',(pid,)):
        work[(row['source_id'], row['source_hash'])].append(row)
    return sources, work


@db.read_session()
@read_snapshot()
def report(pid, offset=0, limit=20, only_pending=True):
    from . import security
    security.require_project(pid)
    sources, work = inputs(pid)
    files = {r['id']: {'id':r['id'],'name':r['name'],'status':r['status'],'sources':0,'covered_sources':0,'pending_sources':0}
             for r in db.rows("SELECT id,name,status FROM files WHERE project_id=? AND role='rules' AND active=1 ORDER BY name",(pid,))}
    from .material_visual_coverage import unread_pages
    reading_gaps=[{**gap,'file_id':fid,'file_name':file['name']} for fid,file in files.items() for gap in unread_pages(fid)]
    records=[];covered=0;historical=0;missing_count=0
    for source in sources:
        rows=work.get((source['id'],source_payload.source_hash(source)),[])
        usable=[r for r in rows if r['state'] in pipeline.TERMINAL and current_receipt(r)]
        end=0
        for row in sorted(usable,key=lambda r:r['part_start']):
            if row['part_start']>end:break
            end=max(end,row['part_end'])
        complete=end>=len(source['text'])
        latest=usable[0] if complete else rows[0] if rows else None
        value=db.loads(latest['result'],{}) if latest else {}
        proof=value.get('coverage',{})
        missing=proof.get('missing_units',[]) if not complete else []
        if not complete and not missing:missing=pipeline.extraction_units(source)
        state='covered' if complete else 'remote_unknown' if any(r['state']=='unresolved_remote' for r in rows) else 'historical_unverified' if any(r['state'] in pipeline.TERMINAL for r in rows) else 'needs_resolution'
        historical+=int(state=='historical_unverified');covered+=int(complete);missing_count+=len(missing)
        item=files[source['file_id']];item['sources']+=1;item['covered_sources']+=int(complete);item['pending_sources']+=int(not complete)
        if not only_pending or not complete:
            records.append({'source_id':source['id'],'file_id':source['file_id'],'file_name':source['source_file'],
                'page':source.get('page_number'),'status':state,'complete':complete,'missing_units':missing,
                'dispositions':proof.get('dispositions',[]),'error':latest.get('error') if latest else None,
                'local_revalidation':value.get('local_revalidation',False),'method':source.get('method'),
                'original_image_review_required':source.get('method') in ('windows_ocr','ocr_complete','unverified_image_transcript'),
                'underlying_source_count':len(source.get('_legacy_source_ids',[]))})
    return {'schema':'rule-source-accounting-v1','summary':{'files':len(files),'sources':len(sources),
            'covered_sources':covered,'pending_sources':len(sources)-covered,'missing_units':missing_count,
            'historical_sources_without_proof':historical,'unread_visual_pages':len(reading_gaps),'unavailable_files':sum(f['status']!='ready' for f in files.values())},
            'files':list(files.values()),'reading_gaps':reading_gaps,'items':records[offset:offset+limit],'total':len(records),'offset':offset,'limit':limit,
            'semantic_satisfaction':False,'provider_calls':0}


def archived_classifications():
    files={r['id']:r for r in db.rows('SELECT id,project_id,sha256 FROM files')}
    result=defaultdict(list)
    for row in db.rows("SELECT key,value FROM settings WHERE key LIKE 'document_rule_rebuild:%:batch:%' ORDER BY rowid DESC"):
        batch=db.loads(row['value'],{});file=files.get(batch.get('file_id'))
        if not file or not batch.get('complete'):continue
        lookup={u['id']:u for u in batch.get('units',[])}
        for item in batch.get('items',[]):
            if item.get('purpose') not in ('knowledge','heading','noise','example','counterexample'):continue
            unit=lookup.get(item.get('unit_id'))
            if not unit:continue
            quote=item.get('quote') or (unit['text'] if item.get('quote_unit_id')==unit['id'] else '')
            if quote and folded(quote) in folded(unit['text']):
                result[(file['sha256'],unit.get('locator',{}).get('page'))].append({
                    'quote':folded(quote),'kind':item['purpose'],'reason':item.get('reason','历史原文分类'),
                    'archive_key':row['key'],'project_id':file['project_id']})
    return result


def repair(pid, archives=None):
    from . import security,provider
    security.require_project(pid)
    archives=archived_classifications() if archives is None else archives
    sources,work=inputs(pid)
    rules=defaultdict(list);retired=set(db.setting('retired_rule_ids:'+pid,[]))
    for rule in db.rows("SELECT r.*,s.file_id,s.page_id FROM rules r JOIN sources s ON s.id=r.source_id WHERE r.project_id=? AND r.state!='rejected'",(pid,)):
        if rule['id'] not in retired:rules[(rule['file_id'],rule['page_id'])].append(rule)
    summary={'project_id':pid,'sources':len(sources),'locally_revalidated':0,'complete_sources':0,'pending_sources':0,'unknown_sources_preserved':0,'provider_calls':0}
    for source in sources:
        rows=work.get((source['id'],source_payload.source_hash(source)),[])
        if any(r['state']=='unresolved_remote' for r in rows):
            summary['unknown_sources_preserved']+=1;summary['pending_sources']+=1;continue
        if any(r['state'] in pipeline.TERMINAL and current_receipt(r) for r in rows):
            summary['complete_sources']+=1;continue
        statements=[];rule_ids=[]
        for rule in rules.get((source['file_id'],source['page_id']),[]):
            literal=pipeline.exact_quote(source['text'],rule['statement'])
            if literal:
                statements.append((rule,source['id'],literal,literal));rule_ids.append(rule['id'])
        preliminary,_=assess({},[source],statements)
        dispositions=[];provenance=[]
        for unit in preliminary[source['id']]['missing_units']:
            matches=[a for a in archives.get((source['file_sha256'],source.get('page_number')),[]) if folded(unit['text']) in a['quote']]
            # Conflicting historic classifications stay unresolved instead of choosing whichever was newer.
            kinds={a['kind'] for a in matches}
            if len(kinds)==1:
                item=min(matches,key=lambda a:len(a['quote']))
                dispositions.append({'source_id':source['id'],'unit_id':unit['unit_id'],'kind':item['kind'],
                    'reason':'本地复核相同原件与原页的历史分类；'+item['reason']})
                provenance.append({'unit_id':unit['unit_id'],'archive_key':item['archive_key'],'source_project_id':item['project_id']})
            else:
                dispositions.append({'source_id':source['id'],'unit_id':unit['unit_id'],'kind':'uncertain',
                    'reason':'历史分类存在分歧，需重新阅读原文' if kinds else '没有足以覆盖该单元的历史条款或明确分类，需补充整理'})
        proofs,issues=assess({'dispositions':dispositions},[source],statements)
        complete=proofs[source['id']]['complete'];summary['complete_sources' if complete else 'pending_sources']+=1
        summary['locally_revalidated']+=1
        item=pipeline.batches([source],provider.config())[0][0]
        old=next((r for r in rows if r['item_key']==item['item_key']),None)
        previous=db.loads(old['result'],{}) if old else {}
        value={**previous,'coverage':proofs[source['id']],'source_hash':item['source_hash'],
               'local_revalidation':True,'ai_covered':False,'semantic_approval':False,
               'retained_rule_ids':rule_ids,'classification_provenance':provenance,'provider_calls':0}
        state=('completed_with_rules' if statements else 'completed_empty') if complete else 'needs_resolution'
        with db.transaction():
            db.execute('INSERT INTO rule_work_items(project_id,item_key,source_id,source_hash,part_start,part_end,version,state,result,error,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,item_key) DO UPDATE SET state=excluded.state,result=excluded.result,error=excluded.error,updated_at=excluded.updated_at',
                (pid,item['item_key'],source['id'],item['source_hash'],0,len(source['text']),pipeline.VERSION,state,db.dumps(value),issues.get(source['id']),db.now()))
    db.audit(pid,'historical_rule_source_accounting_repaired',summary)
    from .rule_governance import update_page_coverage
    update_page_coverage(pid)
    return summary


def restore_archived_candidates(pid):
    """Restore literal missing clauses as pending candidates; never copy adoption or authority."""
    from . import security
    from .rule_text_integrity import inspect_rule
    security.require_project(pid)
    sources=pipeline.source_scope(pid)
    grouped=defaultdict(list)
    for source in sources:grouped[(source['file_sha256'],source.get('page_number'))].append(source)
    existing=defaultdict(set)
    for row in db.rows('SELECT r.statement,s.file_id,p.page_number FROM rules r JOIN sources s ON s.id=r.source_id LEFT JOIN pages p ON p.id=s.page_id WHERE r.project_id=?',(pid,)):
        existing[(row['file_id'],row['page_number'])].add(folded(row['statement']))
    files={r['id']:r for r in db.rows('SELECT id,sha256 FROM files')}
    added=[];skipped=0
    for row in db.rows("SELECT key,value FROM settings WHERE key LIKE 'document_rule_rebuild:%:batch:%' ORDER BY rowid DESC"):
        batch=db.loads(row['value'],{});file=files.get(batch.get('file_id'))
        if not file or not batch.get('complete'):continue
        units={u['id']:u for u in batch.get('units',[])}
        for item in batch.get('items',[]):
            if item.get('purpose') not in ('requirement','recommendation','conditional'):continue
            unit=units.get(item.get('unit_id'))
            if not unit:continue
            quote=item.get('quote') or (unit['text'] if item.get('quote_unit_id')==unit['id'] else '')
            if not quote or pipeline.exact_quote(unit['text'],quote) is None:continue
            options=grouped.get((file['sha256'],unit.get('locator',{}).get('page')),[])
            for source in options:
                key=(source['file_id'],source.get('page_number'))
                if folded(quote) in existing[key]:break
                literal=pipeline.exact_quote(source['text'],quote)
                if not literal or inspect_rule({'statement':literal},source)['needs_attention']:continue
                identity=db.uid()
                note='本地恢复相同原件与原页的历史模型候选；尚未重新审核或采用。历史用途：'+item['purpose']+'；'+str(item.get('reason',''))+'；原文：'+literal
                with db.transaction():
                    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,state,scope,decision_note,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                        (identity,pid,source['id'],literal,'pending','candidate',item.get('scope','global'),note,db.now()))
                    db.set_setting('rule_candidate_archive:'+pid+':'+identity,{'archive_key':row['key'],'unit_id':unit['id'],
                        'run_id':item.get('_run_id') or batch.get('run_id'),'file_sha256':file['sha256'],'page':source.get('page_number'),
                        'purpose':item['purpose'],'conditions':item.get('conditions',[]),'authority_transferred':False,'approval_transferred':False})
                existing[key].add(folded(quote));added.append(identity);break
    result={'project_id':pid,'added_pending_candidates':len(added),'candidate_ids':added,'provider_calls':0,'adopted':0}
    db.audit(pid,'literal_archived_rule_candidates_recovered',result)
    return result
