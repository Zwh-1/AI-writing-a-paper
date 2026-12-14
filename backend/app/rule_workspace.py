"""Rule review workspace and publication diagnostics shared by UI and publish gate."""
from . import db
from fastapi import HTTPException

MODALITIES={'mandatory','recommended','pending','example','counterexample'}
STATES={'candidate','confirmed','machine_verified','reference_only','rejected'}
CATEGORIES={'content','format','reference','structure'}

def validate_rule(body):
    for key,values,label in (('state',STATES,'状态'),('modality',MODALITIES,'性质'),('category',CATEGORIES,'类别')):
        if key in body and body[key] not in values:raise HTTPException(422,'规则'+label+'无效')
    if 'statement' in body and (not isinstance(body['statement'],str) or not body['statement'].strip() or len(body['statement'])>12000):raise HTTPException(422,'规则内容应为1至12000字的文字')
    if 'scope' in body and (not isinstance(body['scope'],str) or not body['scope'].strip() or len(body['scope'])>200):raise HTTPException(422,'适用范围不能为空或超过200字')

from .rule_snapshot import read_snapshot

@db.read_session()
@read_snapshot()
def entries(pid):
    items=db.rows('''SELECT r.*,s.text AS origin_text,s.locator AS origin_locator,s.method AS origin_method,coalesce(u.origin,s.method) AS context_origin,p.text AS origin_page_text,p.notes AS origin_page_notes,p.images AS context_images,f.id AS source_file_id,f.name AS source_file,f.sha256 AS source_file_hash,f.egress AS source_egress,f.status AS source_status,f.active AS source_active,f.role AS source_role,sp.kind AS source_kind,p.id AS source_page_id,p.page_number,p.review_state AS source_review_state,rc.expression AS condition_expression
        FROM rules r LEFT JOIN sources s ON s.id=r.source_id LEFT JOIN knowledge_units u ON u.id=json_extract(s.locator,'$.unit_id') LEFT JOIN files f ON f.id=s.file_id LEFT JOIN file_source_profiles sp ON sp.file_id=f.id LEFT JOIN pages p ON p.id=s.page_id LEFT JOIN rule_conditions rc ON rc.rule_id=r.id WHERE r.project_id=? ORDER BY r.created_at,r.id''',(pid,))
    from .rule_generations import visible
    items=visible(pid,items)
    from .rule_comparison import enrich
    enrich(pid,items)
    from .rule_governance import current_decisions
    decisions=current_decisions(pid,[r['id'] for r in items])
    from .rule_text_integrity import inspect_rule,summary
    source_authorities=db.setting('rule_source_authority:'+pid,{})
    source_policy=db.setting('rule_source_policy:'+pid,{})
    for r in items:
        r['_revision_source']={'id':r.get('source_id'),'file_id':r.get('source_file_id'),'page_id':r.get('source_page_id'),'text':r.get('origin_text')}
        locator=db.loads(r.pop('origin_locator'),{})
        if locator.get('kind')=='visual_rule_excerpt':
            limited=locator.get('transcription_scope')!='complete_image_text'
            r['source_observation']={'coverage':locator.get('transcription_scope'),'scope_limited':limited,'asset_sha256':locator.get('evidence_asset_sha256'),
                'label':'已核对所列图像摘录，非整图转录' if limited else '已对照原图转录全部文字','note':locator.get('review_note_not_source_text'),'human_approval':False}
        original={'text':r.pop('origin_text') or '', 'method':r.pop('origin_method'),'page_text':r.pop('origin_page_text') or '', 'source_file':r.get('source_file') or ''}
        r['text_integrity']=summary(inspect_rule(r,original)) if r['source_id'] else {'needs_attention':False,'status':'manual'}
        r['conditions']=db.loads(r.get('condition_expression'),{})
        from .rule_semantics import compile_rule
        r['routing']=None  # compiled once below using the batched, complete source context
        r['conditions']=db.loads(r.pop('condition_expression'),{})
        r['machine_review']=decisions.get(r['id'])
        if r['state']=='candidate':
            reasons=(r['machine_review'] or {}).get('reasons',[])
            reason=reasons[0] if reasons else r['decision_note'].split('待核对：')[-1] if '待核对：' in r['decision_note'] else r['decision_note'] or '尚无可靠的用途判定'
            kind='source_quality' if r['context_origin']=='windows_ocr' or any(word in reason for word in ('OCR','乱码','图片转录','识别残缺')) else 'context' if r['text_integrity']['needs_attention'] or any(word in reason for word in ('完整性','无法逐字定位','上下文','跨页')) else 'classification'
            r['candidate_issue']={'kind':kind,'label':{'source_quality':'原图转录待核对','context':'原文上下文待补齐','classification':'用途判定待复核'}[kind],'reason':reason}
    from .rule_semantics import revision,source_contexts
    revision_sources=source_contexts(pid,items)
    adoptions={r['key'].rsplit(':',1)[-1]:db.loads(r['value'],{}) for r in db.rows('SELECT key,value FROM settings WHERE key LIKE ?',('rule_semantic_override:'+pid+':%',))}
    rebase_ids={r['rule_id'] for r in db.setting('rule_rebuild_overlays:'+pid,{}).get('unresolved',[])}
    overlays={r['key'].rsplit(':',1)[-1]:db.loads(r['value'],{}) for r in db.rows('SELECT key,value FROM settings WHERE key LIKE ?',('rule_human_overlay:'+pid+':%',))}
    for r in items:
        r['human_rebase_required']=r['id'] in rebase_ids
        r['edit_revision']=revision(r,r['conditions'],adoption=adoptions.get(r['id']),authorities=source_authorities,file_policy=source_policy,source=revision_sources.get(r.get('source_id')))
        r.pop('_revision_source',None)
        overlay=overlays.get(r['id'])
        r['human_review']={'checked_at':overlay.get('created_at'),'origin':overlay.get('origin'),'stale':overlay.get('revision')!=r['edit_revision']} if overlay else None
        r['adoption']={'publishable':r['state'] in ('confirmed','machine_verified') and r['modality'] in ('mandatory','recommended'),
                       'state_ok':r['state'] in ('confirmed','machine_verified'),'modality_ok':r['modality'] in ('mandatory','recommended')}
        r['source_context_hash']=revision_sources.get(r.get('source_id'),{}).get('context_hash')
        r['classification_purpose']=(r.get('comparison_context') or {}).get('purpose')
        r['adopted_semantics']=adoptions.get(r['id'])
        from .rule_semantics import compile_rule,semantic_basis_revision
        candidate=dict(r);decision=r['adopted_semantics']
        if decision and decision.get('basis_revision')==semantic_basis_revision(r,r['conditions']) and decision.get('basis_source_context_hash')==r['source_context_hash']:candidate['semantic_override']=decision
        r['routing']=compile_rule(candidate,revision_sources.get(r.get('source_id')))
        r['source_authority']=(r['routing'] or {}).get('authority')
    return items

@db.read_session()
@read_snapshot()
def diagnostics(pid,items=None,*,approved_source_retirements=()):
    from . import rules
    items=entries(pid) if items is None else items
    files=db.rows("SELECT f.id,f.name,f.status,f.error,f.egress,COUNT(p.id) AS pages,SUM(CASE WHEN p.review_state='reviewed' THEN 1 ELSE 0 END) AS reviewed,SUM(CASE WHEN p.review_state='not_applicable' THEN 1 ELSE 0 END) AS excluded FROM files f LEFT JOIN pages p ON p.file_id=f.id WHERE f.project_id=? AND f.role='rules' AND f.active=1 GROUP BY f.id ORDER BY f.created_at,f.id",(pid,))
    pending_pages=db.rows("SELECT p.id,p.file_id,p.page_number,p.title,f.name,f.extension,f.role FROM pages p JOIN files f ON f.id=p.file_id WHERE f.project_id=? AND f.role='rules' AND f.active=1 AND p.review_state NOT IN ('reviewed','not_applicable') ORDER BY f.created_at,p.page_number",(pid,))
    from .rule_governance import page_covered
    pending_pages=[p for p in pending_pages if not page_covered(db.one('SELECT * FROM pages WHERE id=?',(p['id'],)))]
    from .rule_governance import machine_validity
    publishable=[r for r in items if r['state'] in ('confirmed','machine_verified') and r['modality'] in ('mandatory','recommended')]
    from .rule_precedence import resolve
    publishable,source_resolutions=resolve(pid,publishable)
    machine_rules=[r for r in publishable if r['state']=='machine_verified']
    validity=machine_validity(pid,machine_rules)
    stale_machine=[r for r in machine_rules if not validity[r['id']]]
    invalid=[r for r in publishable if r['source_id'] and (not r['source_active'] or r['source_role']!='rules' or r['source_review_state']=='not_applicable')]
    from .rule_semantics import adopted_overrides
    publishable,stale_adoptions=adopted_overrides(pid,publishable)
    blockers=[]
    if stale_adoptions:blockers.append({'code':'RULE_ADOPTION_STALE','message':'条款变化后，原适用裁决尚需复核','items':stale_adoptions})
    overlays=db.setting('rule_rebuild_overlays:'+pid,{})
    unresolved_human=[r for r in overlays.get('unresolved',[]) if r.get('state')=='confirmed' or r.get('modality')=='mandatory']
    if unresolved_human:blockers.append({'code':'RULE_HUMAN_REBASE_REQUIRED','message':'既有人工或强制规则与新原文的差异尚未核对，已保留原裁决','items':unresolved_human})
    unresolved=[r for r in items if r['state']=='candidate' and r.get('machine_review') and r['machine_review']['outcome']=='conflict']
    if unresolved:blockers.append({'code':'RULE_AUTOMATIC_CONFLICTS','message':f'{len(unresolved)}条强制要求存在已隔离冲突，请按冲突组选择适用来源','rule_ids':[r['id'] for r in unresolved]})
    if stale_machine:blockers.append({'code':'RULE_MACHINE_REVIEW_STALE','message':f'{len(stale_machine)}条机器审核依据已变更，请运行自动审核更新','rule_ids':[r['id'] for r in stale_machine]})
    unfinished=[f for f in files if f['status']!='ready']
    if unfinished:blockers.append({'code':'RULE_PARSE_INCOMPLETE','message':f'还有{len(unfinished)}份规则材料未完成解析','files':unfinished})
    if pending_pages:blockers.append({'code':'RULE_COVERAGE_INCOMPLETE','message':f'还有{len(pending_pages)}页规则材料未核对','pages':pending_pages})
    if publishable:
        from .paper_format import resolve as resolve_format
        formatting=resolve_format(pid,package={'rules':db.dumps(publishable)},project=db.one('SELECT * FROM projects WHERE id=?',(pid,)),settings=db.setting('format:'+pid,{}) or {})
        if formatting['conflicts']:blockers.append({'code':'RULE_FORMAT_CONFLICTS','message':'已确认的格式属性存在不相容要求，请逐字段裁决','items':formatting['conflicts']})
    known_scopes=set(__import__('app.rule_registry',fromlist=['LABELS']).LABELS)
    section_scopes=db.rows('SELECT id,kind FROM sections WHERE project_id=?',(pid,))
    known_scopes.update(s['id'] for s in section_scopes);known_scopes.update(s['kind'] for s in section_scopes)
    invalid_scopes=[r['id'] for r in publishable if __import__('app.rule_registry',fromlist=['canonical']).canonical(r['scope']) not in known_scopes]
    if invalid_scopes:blockers.append({'code':'RULE_SCOPE_UNKNOWN','message':'存在未登记或不属于当前项目的规则章节范围','rule_ids':invalid_scopes})
    if not publishable:blockers.append({'code':'RULE_CONFIRMATION_REQUIRED','message':'自动审核通过或人工确认适用要求后即可发布'})
    if invalid:blockers.append({'code':'RULE_SOURCE_INACTIVE','message':f'{len(invalid)}条已确认规则来自已移出范围或已排除的材料页，请复核或排除这些条款','rule_ids':[r['id'] for r in invalid]})
    from .rule_duplicates import detect
    confirmed_duplicates=detect(publishable)
    if confirmed_duplicates:blockers.append({'code':'RULE_DUPLICATES','message':f'已确认规则中有{len(confirmed_duplicates)}组重复，请先归并再处理冲突','groups':len(confirmed_duplicates)})
    hard=rules.conflicts(pid,mandatory_only=True,items=items)
    if hard:blockers.append({'code':'RULE_CONFLICT','message':f'已确认强制规则仍有{len(hard)}组冲突，请先解决','conflicts':hard})
    package=db.one('SELECT * FROM rule_packages WHERE id=(SELECT rule_package_id FROM projects WHERE id=?)',(pid,))
    if package:
        previous_required=[r for r in db.loads(package['rules'],[]) if r.get('modality')=='mandatory']
        current_all={r['id']:r for r in db.rows('SELECT id,state,source_id FROM rules WHERE project_id=?',(pid,))}
        unresolved_required=[]
        for old in previous_required:
            current=current_all.get(old['id'])
            if old['id'] in approved_source_retirements and current and current.get('source_id'):continue
            if current and current['state']=='rejected':continue
            if any(r['modality']=='mandatory' and (r['id']==old['id'] or (r['statement']==old['statement'] and r['scope']==old['scope'] and r.get('conditions',{})==old.get('conditions',{}))) for r in publishable):continue
            if current and current['state']=='confirmed' and any(r['id']==old['id'] for r in publishable):continue
            unresolved_required.append(old['id'])
        if unresolved_required:blockers.append({'code':'RULE_REQUIRED_ADOPTION_PENDING','message':'已采用的强制要求尚未完成新裁决，不能因自动重建或待审状态而消失','rule_ids':unresolved_required})
    def signature(r):return {k:db.loads(r.get(k),[]) if k=='operations' else db.loads(r.get(k)) if k=='value' else r.get(k) for k in ('id','statement','state','category','modality','scope','checker','rule_key','value','operations','conditions','source_id','decision_note','source_precedence','semantic_override')}
    manifest=db.rows("SELECT id,sha256,egress FROM files WHERE project_id=? AND role='rules' AND active=1 ORDER BY id",(pid,))
    from .rule_semantics import VERSION as semantics_version,source_contexts
    saved_rules=db.loads(package['rules'],[]) if package else []
    contexts=source_contexts(pid,saved_rules)
    semantics_stale=any(r.get('semantics',{}).get('schema')!=semantics_version or r.get('source_context_hash')!=contexts.get(r.get('source_id'),{}).get('context_hash') or (bool(r.get('source_id')) and bool(r.get('semantics',{}).get('document_profile')) and r['semantics']['document_profile']['hash']!=contexts.get(r['source_id'],{}).get('document_profile',{}).get('hash')) for r in saved_rules)
    dirty=bool(package) and (semantics_stale or sorted([signature(r) for r in publishable],key=lambda r:r['id'])!=sorted([signature(r) for r in db.loads(package['rules'],[])],key=lambda r:r['id']) or sorted(db.loads(package['source_manifest'],[]),key=lambda r:r['id'])!=manifest)
    return {'files':files,'pending_pages':pending_pages,'blockers':blockers,'can_publish':not blockers,'dirty':dirty,'publishable_count':len(publishable),'counts':{state:sum(r['state']==state for r in items) for state in STATES},'package_rule_count':len(db.loads(package['rules'],[])) if package else 0}

@db.read_session()
@read_snapshot()
def workspace(pid):
    from . import rules,rule_engine,rule_duplicates
    items=entries(pid);duplicates=rule_duplicates.detect(items);merges=rule_duplicates.history(pid)
    from .duplicate_lineage import flattened
    lookup={r['id']:r for r in items}
    for merge in merges:
        if merge['restored'] or merge['canonical_id'] not in lookup:continue
        canonical=lookup[merge['canonical_id']]
        canonical['merged_sources']=flattened(pid,canonical['id'],items,merges)
    pending=[r['candidate_issue'] for r in items if r.get('candidate_issue')]
    from .document_coverage import project_report
    return {'rules':items,'document_coverage':project_report(pid,intent='guidance'),'text_overlaps':rule_duplicates.text_overlaps(items),
        'pending_diagnostics':{'total':len(pending),'by_kind':{kind:sum(r['kind']==kind for r in pending) for kind in ('source_quality','context','classification')}},
        'duplicates':duplicates,'duplicate_extra_count':sum(g['extra_count'] for g in duplicates),
        'duplicate_merges':[{'id':m['id'],'canonical_id':m['canonical_id'],'canonical_statement':m['canonical_statement'],'count':len(m['before']),
            'restored':m['restored'],'created_at':m['created_at'],'review_id':m.get('review_id'),
            'review_kind':m.get('review_kind'),'retained_occurrences':(m.get('adoption_preview') or {}).get('retained_rule_occurrences'),
            'retained_source_positions':(m.get('adoption_preview') or {}).get('distinct_source_occurrences')} for m in merges[:20]],
        'conflicts':rules.conflicts(pid,items=items),'package':db.one('SELECT * FROM rule_packages WHERE id=(SELECT rule_package_id FROM projects WHERE id=?)',(pid,)),
        'readiness':diagnostics(pid,items),'checkers':sorted(rule_engine.CHECKERS),'format_keys':sorted(rule_engine.FORMAT_KEYS)}
