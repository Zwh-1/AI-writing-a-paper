"""Account for visually corrected OCR without deleting the original observation.

A reviewed mapping is processing evidence, never an endorsement of the old OCR
or proof that cropped, unseen content has been recovered.
"""
from . import db,source_payload
VERSION='original-unit-correction-v1'

def key(pid,sid):return 'original_unit_corrections:'+pid+':'+sid

def rule_proof(pid,identity,source):
    from . import ai_autopilot as auto
    from .visual_rule_repair import asset_ids
    rule=db.one('SELECT * FROM rules WHERE id=? AND project_id=?',(identity,pid))
    if not rule or identity in set(db.setting('retired_rule_ids:'+pid,[])):return None
    original=auto.rule_source(rule);receipt=auto.receipt(pid,'rule',identity)
    if not original or not original.get('active') or original['file_id']!=source['file_id'] or original['page_id']!=source['page_id']:return None
    if receipt.get('completed') is not True or receipt.get('fingerprint')!=auto.rule_fingerprint(rule,original):return None
    loc=db.loads(original.get('locator'),{})
    method=loc.get('verification_method')
    if method not in ('assistant_visual_original_comparison','model_visual_original_comparison') or loc.get('human_approval') is not False:return None
    if method=='model_visual_original_comparison':
        run=db.one("SELECT * FROM generation_runs WHERE id=? AND project_id=? AND status='completed'",(loc.get('run_id'),pid))
        meta=db.loads(run.get('manifest'),{}) if run else {}
        if not run or receipt.get('run_id')!=run['id'] or meta.get('purpose')!='autopilot_original_review' or meta.get('original_review_key')!=loc.get('original_review_key'):return None
    shared=asset_ids(source)&asset_ids(original)
    if not shared:return None
    return {'rule_id':identity,'rule_fingerprint':receipt['fingerprint'],'source_id':original['id'],
            'source_hash':source_payload.source_hash(original),'shared_original_assets':sorted(shared),
            'purpose':receipt.get('purpose'),'coverage':loc.get('transcription_scope'),'source_issues':loc.get('source_issues',[])}

def validate(source,entry):
    from .rule_pipeline import extraction_units
    if entry.get('schema')!=VERSION or entry.get('source_id')!=source['id'] or entry.get('source_hash')!=source_payload.source_hash(source):return False
    if entry.get('human_approval') is not False or entry.get('compared_original') is not True or entry.get('confidence',0)<.99 or not entry.get('reason'):return False
    unit=next((u for u in extraction_units(source) if u['unit_id']==entry.get('unit_id')),None)
    if not unit or unit['text']!=entry.get('original_unit_text'):return False
    proofs=entry.get('replacement_rules')
    if not proofs:return False
    pid=source.get('project_id')
    if not pid:
        f=db.one('SELECT project_id FROM files WHERE id=?',(source['file_id'],));pid=f['project_id'] if f else None
    return bool(pid and all(rule_proof(pid,p['rule_id'],source)==p for p in proofs))

def current(source):
    if not source.get('file_id') or not source.get('file_sha256'):return []
    f=db.one('SELECT project_id FROM files WHERE id=?',(source['file_id'],))
    if not f:return []
    entries=db.setting(key(f['project_id'],source['id']),[])
    return [e for e in entries if validate(source,e)]

@db.atomic
def record(pid,source,unit_id,rule_ids,reason,limitations=None):
    from .rule_pipeline import extraction_units,source_scope
    from . import security
    security.require_project(pid)
    live=next((s for s in source_scope(pid,source_ids=[source['id']]) if s['id']==source['id']),None)
    if not live or source_payload.source_hash(live)!=source_payload.source_hash(source):
        live=next((s for s in source_scope(pid) if s['id']==source['id']),None)
    if not live or source_payload.source_hash(live)!=source_payload.source_hash(source):raise ValueError('Original source changed')
    unit=next((u for u in extraction_units(live) if u['unit_id']==unit_id),None)
    if not unit or not isinstance(reason,str) or len(reason.strip())<12:raise ValueError('Exact unit and original comparison rationale required')
    proofs=[rule_proof(pid,r,live) for r in dict.fromkeys(rule_ids)]
    if not proofs or any(p is None for p in proofs):raise ValueError('Correction requires current, complete, visually checked rules from the same original image and page')
    entry={'schema':VERSION,'source_id':live['id'],'source_hash':source_payload.source_hash(live),'unit_id':unit_id,
           'original_unit_text':unit['text'],'replacement_rules':proofs,'reason':reason.strip(),'limitations':limitations or [],
           'human_approval':False,'compared_original':True,'confidence':.99,'semantic_satisfaction':False}
    if not validate(live,entry):raise ValueError('Invalid original correction proof')
    prior=db.setting(key(pid,live['id']),[]);entries=[e for e in prior if e['unit_id']!=unit_id]+[entry]
    db.set_setting(key(pid,live['id']),entries)
    db.audit(pid,'original_source_unit_correction_accounted',{'before':prior,'after':entries,'raw_ocr_retained':True,'new_provider_calls':0})
    return entry

def saved_valid(proof):
    entries=proof.get('original_corrections',[])
    if not entries:return True
    from . import ai_autopilot as auto
    for entry in entries:
        for p in entry.get('replacement_rules',[]):
            rule=db.one('SELECT * FROM rules WHERE id=?',(p.get('rule_id'),))
            if not rule or rule['id'] in set(db.setting('retired_rule_ids:'+rule['project_id'],[])):return False
            source=auto.rule_source(rule)
            if not source or not source.get('active') or auto.rule_fingerprint(rule,source)!=p.get('rule_fingerprint'):return False
            receipt=auto.receipt(rule['project_id'],'rule',rule['id'])
            if receipt.get('completed') is not True or receipt.get('fingerprint')!=p.get('rule_fingerprint') or receipt.get('purpose')!=p.get('purpose'):return False
            loc=db.loads(source.get('locator'),{})
            if loc.get('verification_method')=='model_visual_original_comparison':
                run=db.one("SELECT * FROM generation_runs WHERE id=? AND project_id=? AND status='completed'",(loc.get('run_id'),rule['project_id']))
                meta=db.loads(run.get('manifest'),{}) if run else {}
                if not run or receipt.get('run_id')!=run['id'] or meta.get('purpose')!='autopilot_original_review' or meta.get('original_review_key')!=loc.get('original_review_key'):return False
        if not entry.get('replacement_rules'):return False
    return True
