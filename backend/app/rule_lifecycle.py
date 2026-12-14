"""Versioned edits and human decisions survive source regeneration."""
from fastapi import HTTPException
from . import db
from .rule_semantics import revision,digest,decoded

def expose(row):
    return {**row,'edit_revision':revision(row)}

def check_edit(row,body):
    expected=body.get('expected_revision') or body.get('edit_revision')
    if not expected:raise HTTPException(428,'修改规则须携带edit_revision，请重新加载当前规则')
    if expected and expected!=revision(row):raise HTTPException(409,{'code':'RULE_EDIT_CONFLICT','message':'规则或条件已被修改，请核对差异后保存','current':expose(row)})

def validate_scope(scope,pid=None):
    from .rule_registry import LABELS,canonical
    if canonical(scope) in LABELS:return
    if pid and isinstance(scope,str) and db.one('SELECT id FROM sections WHERE (id=? OR kind=?) AND project_id=?',(scope,scope,pid)):return
    raise HTTPException(422,'未知章节范围，请使用登记的章节类型或当前项目章节编号')

def record_human(before,after):
    if not after.get('source_id'):return
    source=db.one('SELECT s.file_id,s.page_id FROM sources s WHERE s.id=?',(after['source_id'],))
    if not source:return
    condition=db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(after['id'],))
    value={'rule_id':after['id'],'before':before,'after':after,'conditions':db.loads(condition['expression'],{}) if condition else {},
           'anchor':{**source,'statement':before.get('statement',after['statement'])},'semantic_decision':db.setting('rule_semantic_override:'+after['project_id']+':'+after['id']), 'revision':revision(after),'created_at':db.now(),'origin':'human_rule_edit'}
    db.set_setting('rule_human_overlay:'+after['project_id']+':'+after['id'],value)

def protected(pid,items):
    overlays={r['key'].rsplit(':',1)[-1]:db.loads(r['value'],{}) for r in db.rows('SELECT key,value FROM settings WHERE key LIKE ?',('rule_human_overlay:'+pid+':%',))}
    package=db.one('SELECT rules FROM rule_packages WHERE id=(SELECT rule_package_id FROM projects WHERE id=?)',(pid,))
    adopted_required={r['id'] for r in db.loads(package['rules'],[]) if r.get('modality')=='mandatory'} if package else set()
    return [r for r in items if r.get('source_id') and (r['state'] in {'confirmed','rejected'} or r['id'] in overlays or r['id'] in adopted_required)]

def retain_generation(pid,old,batches):
    keep=protected(pid,old);unresolved=[]
    uncertain_pages=set()
    for batch in batches:
        lookup={u['id']:u for u in batch.get('units',[])}
        for item in batch.get('items',[]):
            if item.get('purpose')=='uncertain' and item.get('unit_id') in lookup:
                uncertain_pages.add((batch['file_id'],lookup[item['unit_id']].get('locator',{}).get('page',1)))
    retained={r['id'] for r in keep}
    for rule in old:
        if rule['id'] in retained or rule.get('state')!='machine_verified' or not rule.get('source_id'):continue
        source=db.one('SELECT s.file_id,p.page_number FROM sources s LEFT JOIN pages p ON p.id=s.page_id WHERE s.id=?',(rule['source_id'],))
        if source and (source['file_id'],source.get('page_number')) in uncertain_pages:keep.append(rule);retained.add(rule['id'])
    units=[(b['file_id'],u) for b in batches for u in b.get('units',[])]
    for rule in keep:
        source=db.one('SELECT file_id,page_id FROM sources WHERE id=?',(rule['source_id'],))
        page=db.one('SELECT page_number FROM pages WHERE id=?',(source['page_id'],)) if source and source.get('page_id') else None
        candidates=[u for fid,u in units if source and fid==source['file_id'] and (not page or u.get('locator',{}).get('page')==page['page_number'])]
        compact=lambda s:''.join(s.split())
        if not any(compact(rule['statement']) in compact(u.get('text','')) for u in candidates):
            unresolved.append({'rule_id':rule['id'],'state':rule['state'],'modality':rule['modality'],'reason':'既有采用裁决未能逐字映射到新代次原件；已保留，需核对差异','revision':revision(rule)})
    db.set_setting('rule_rebuild_overlays:'+pid,{'retained_ids':[r['id'] for r in keep],'unresolved':unresolved,'created_at':db.now()})
    return keep
