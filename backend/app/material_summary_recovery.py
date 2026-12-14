"""Read-only-model recovery of stored leaf points; original summaries keep their provenance."""
from . import db

VERSION='summary-original-point-recovery-v2-guidance-clues'


def current(fid,fingerprint):
    saved=db.setting('material_summary_point_recovery:'+fid,{})
    return saved if saved.get('schema')==VERSION and saved.get('source_hash')==fingerprint else None


def recover(fid):
    from . import material_summary,material_policy
    from .summary_grounding import annotate,source_points
    file,pages,fingerprint=material_summary.source(fid)
    allowed={p['page_number'] for p in pages}
    segments=[{'page':p['page_number'],'text':p['text'].strip(),'char_start':0,'structures':p.get('structures',[])} for p in pages]
    originals=db.rows('SELECT id,project_id,name FROM files WHERE sha256=? AND extension=? AND active=1 ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,id',(file['sha256'],file['extension'],fid))
    if len(originals)>1:
        import hashlib
        from . import security
        with security.safe_object(file['sha256']).open('rb') as content:
            if hashlib.file_digest(content,'sha256').hexdigest()!=file['sha256']:raise ValueError('原件哈希变化，未复用历史片段')
    candidates=[]
    for original in originals:
        rows=db.rows('SELECT cache_key,data FROM material_summary_parts WHERE file_id=? ORDER BY created_at,cache_key',(original['id'],))
        old=db.one('SELECT data FROM material_summaries WHERE file_id=?',(original['id'],))
        if old:rows.append({'cache_key':'stored_overall_summary','data':old['data']})
        for row in rows:
            value=db.loads(row['data'],{})
            for point in source_points([value]):candidates.append((point,row['cache_key'],original))
            cards=value.get('_research_cards',[])
            if isinstance(cards,dict):cards=cards.get('items',[])
            for card in cards:
                if isinstance(card.get('quote'),str):candidates.append(({'text':card['quote'],'quote':card['quote'],'pages':[card.get('page')]},row['cache_key'],original))
    recovered=[];skipped=0
    for point,key,original in candidates:
        if not isinstance(point.get('quote'),str) or not point['quote'].strip():skipped+=1;continue
        raw={'overview':'已保存片段回查','key_points':[point],'topics':[{'title':'历史片段','points':[point]}]}
        try:value=material_summary.validated(raw,allowed)
        except ValueError:skipped+=1;continue
        value=annotate(value,raw,segments,external=file['role'] in ('rules','example','research'),
                       guidance='writing_guidance' in material_policy.usages(file))
        found=value['key_points'][0]
        if found['evidence_status']!='quote_located':skipped+=1;continue
        if original['id']!=fid:
            found={**found,'claim_review_required':True,'evidence_note':'来自相同原件的其他项目历史片段；已定位引句，内容解释与本项目适用性需重新核对',
                   'historical_source':{'file_id':original['id'],'project_id':original['project_id'],'file_name':original['name'],'file_sha256':file['sha256'],'approval_transferred':False}}
        recovered.append({**found,'recovered_from_cache_key':key,'recovery_scope':'stored_point_relocated_not_new_semantic_review'})
    points=source_points([{'source_points':recovered}])
    clues=[]
    if set(material_policy.usages(file)) & {'writing_guidance','grading'}:
        from .rule_text_integrity import units
        from .rule_extraction_coverage import classification_issue
        for page in pages:
            for start,end,text in units(page['text'],file['extension']=='.pdf'):
                if not classification_issue(text,'knowledge',page['text']) and material_policy.source_kind(file)!='grading_criteria':continue
                origins=[u for u in page.get('structures',[]) if u['char_start']<end and u['char_end']>start]
                clues.append({'quote':text,'pages':[page['page_number']],'start_cp':start,'end_cp':end,
                    'source_origins':sorted({u.get('origin','unknown') for u in origins}),
                    'original_image_review_required':any(u.get('original_image_review_required') for u in origins),
                    'classification':'pending','semantic_support':'not_checked'})
    result={'schema':VERSION,'source_hash':fingerprint,'file_id':fid,'points':points,'point_count':len(points),
            'original_guidance_clues':clues,'guidance_clue_count':len(clues),
            'same_original_history_points':sum(bool(p.get('historical_source')) for p in points),
            'unlocated_or_unquoted_points':skipped,'new_model_requests':0,'semantic_review':False,
            'summary_rewritten':False,'recovered_at':db.now()}
    db.set_setting('material_summary_point_recovery:'+fid,result)
    db.audit(file['project_id'],'stored_summary_points_relocated',{'file_id':fid,'points':len(points),'unlocated':skipped,'new_model_requests':0})
    return result
