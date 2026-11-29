"""Typed, versioned preparation receipts. Author decisions never become run results."""
from . import db, security
from .writing_agent.common import digest, fail


def signature(plan, prep):
    return digest({'preparation':prep,'requirements':[r for r in plan['content']['requirements'] if r['id'] in prep['requirement_ids']],
        'visuals':[v for v in plan['content']['visuals'] if v['id'] in prep['visual_ids']]})


def ready(pid, plan, prep, statuses=None):
    from .paper_plan_runtime import requirement_status, _source_type
    reqs={r['id']:r for r in plan['content']['requirements']}
    statuses=statuses or {rid:requirement_status(pid,plan,reqs[rid]) for rid in prep['requirement_ids']}
    if any(not statuses[rid]['ready'] for rid in prep['requirement_ids']):return False
    if prep['kind']=='experiment' and not any(_source_type(item) in ('execution','data','deployment') for rid in prep['requirement_ids'] for item in statuses[rid]['observations']):return False
    if prep['visual_ids']:
        visuals={v['id']:v for v in plan['content']['visuals']}
        if any(not visuals[vid]['artifact_id'] or not db.one('SELECT id FROM artifacts WHERE id=? AND project_id=?',(visuals[vid]['artifact_id'],pid)) for vid in prep['visual_ids']):return False
    row=db.one('SELECT * FROM paper_plan_preparation WHERE project_id=? AND plan_revision=? AND preparation_id=?',(pid,plan['id'],prep['id']))
    receipt=db.loads((row or {}).get('result'),{})
    manual=bool(row and row['state']=='available' and receipt.get('preparation_hash')==signature(plan,prep) and receipt.get('output'))
    if prep['kind']=='decision':return manual and receipt.get('origin')=='author_decision'
    if prep['kind'] in ('experiment','screenshot','visual'):
        return bool(prep['requirement_ids'] or prep['visual_ids']) and (manual or bool(prep['requirement_ids']))
    return bool(prep['requirement_ids'] or prep['visual_ids'] or manual)


@db.atomic
def complete(pid, revision, identity, body):
    from . import paper_plans as plans
    plan=plans.get(pid,revision)
    prep=next((p for p in plan['content']['preparations'] if p['id']==identity),None)
    if not prep:fail('PLAN_PREPARATION_UNKNOWN','准备项不属于当前方案',404)
    if body.get('confirmed') is not True:fail('PLAN_PREPARATION_CONFIRM_REQUIRED','请核对完成标准并确认实际产物')
    output=body.get('output','')
    if not isinstance(output,str) or not output.strip() or len(output)>6000:fail('PLAN_PREPARATION_OUTPUT_REQUIRED','请填写可核对的产物或裁决说明，最多6000字')
    environment=body.get('environment',{})
    if not isinstance(environment,dict) or any(environment.get(k)!=v for k,v in prep['environment'].items()):fail('PLAN_PREPARATION_SCOPE','实际环境与准备要求不一致')
    previous=db.one('SELECT state,result FROM paper_plan_preparation WHERE project_id=? AND plan_revision=? AND preparation_id=?',(pid,revision,identity))
    receipt={'output':output.strip(),'origin':'author_decision' if prep['kind']=='decision' else 'author_preparation_receipt',
        'environment':environment,'preparation_hash':signature(plan,prep),'completion_checks':prep['completion_checks'],'checked_at':db.now()}
    db.execute('INSERT INTO paper_plan_preparation VALUES(?,?,?,?,?,?) ON CONFLICT(plan_revision,preparation_id) DO UPDATE SET state=excluded.state,result=excluded.result,updated_at=excluded.updated_at',
        (pid,revision,identity,'available',db.dumps(receipt),db.now()))
    if not ready(pid,plan,prep):fail('PLAN_PREPARATION_EVIDENCE_REQUIRED','当前准备项仍缺实际依据、资产或支持核对，不能仅凭人工确认升级为完成',409)
    if not previous or db.loads(previous['result'],{}).get('preparation_hash')!=receipt['preparation_hash']:
        from .paper_plan_governance import original
        scope=original(pid,plan).get('planning_budget_scope_id')
        if scope:
            progress=db.setting('paper_plan_progress:'+scope,{})
            if progress:progress.update(stalled=0,reason='新增通过完成条件核对的准备产物');db.set_setting('paper_plan_progress:'+scope,progress)
    db.execute('INSERT INTO paper_plan_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,revision,'preparation_completed',db.dumps({'preparation_id':identity,**receipt}),db.now()))
    return {'preparation_id':identity,'state':'available','receipt':receipt}


def inherit(pid, old, new):
    old_preps={p['id']:p for p in old['content']['preparations']}
    for prep in new['content']['preparations']:
        previous=old_preps.get(prep['id'])
        if not previous or signature(old,previous)!=signature(new,prep):continue
        row=db.one('SELECT * FROM paper_plan_preparation WHERE project_id=? AND plan_revision=? AND preparation_id=?',(pid,old['id'],prep['id']))
        if row:db.execute('INSERT OR IGNORE INTO paper_plan_preparation VALUES(?,?,?,?,?,?)',(pid,new['id'],prep['id'],row['state'],row['result'],row['updated_at']))
