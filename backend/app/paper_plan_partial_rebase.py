"""Rebase only checked, semantically unchanged tasks; retain the original audit chain."""
from copy import deepcopy
from fastapi import HTTPException
from . import db, documents, paper_plans as plans
from .writing_agent.common import digest


def reuse(pid, old_plan, new_plan):
    from .paper_plan_runtime import section_tasks,semantic_hash,validate_execution_inputs
    from .paper_plan_upstream import task_meaning
    from .writing_live import versions
    from .writing_agent.impact import check_manifest
    try:plans.validate_lineage(pid,old_plan['lineage'],remote=True)
    except HTTPException:return 0
    latest={};count=0
    for row in db.rows("SELECT * FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND state IN ('checked','partial_checked') ORDER BY created_at DESC,rowid DESC",(pid,old_plan['id'])):latest.setdefault(row['section_id'],row)
    old_ids={t['id'] for t in old_plan['content']['tasks']}
    for sid,row in latest.items():
        if new_plan.get('outline_revision_id'):
            actual=db.one('SELECT r.document FROM revisions r JOIN sections s ON s.current_revision_id=r.id WHERE s.id=? AND s.project_id=?',(sid,pid))
            if not actual or digest(db.loads(actual['document'],{}))!=row['document_hash']:continue
        if new_plan.get('outline_revision_id'):
            actual=db.one('SELECT r.document FROM revisions r JOIN sections s ON s.current_revision_id=r.id WHERE s.id=? AND s.project_id=?',(sid,pid))
            if not actual or digest(db.loads(actual['document'],{}))!=row['document_hash']:continue
        tasks=section_tasks(new_plan,sid)
        if not tasks:continue
        ids={t['id'] for t in tasks};report=db.loads(row['coverage'],{})
        healthy={i['task_id'] for i in report.get('items',[]) if i['status']=='covered' and i['task_id'] in ids&old_ids and task_meaning(old_plan,i['task_id'])==task_meaning(new_plan,i['task_id'])}
        if not healthy:continue
        meaning=semantic_hash(new_plan,sid)
        if db.one('SELECT id FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND section_id=? AND document_hash=?',(pid,new_plan['id'],sid,row['document_hash'])):continue
        manifest=deepcopy(db.loads(row['manifest'],{}));ref=manifest['paper_plan']
        ref.update(revision_id=new_plan['id'],semantic_hash=meaning,task_ids=sorted(healthy),partial=healthy!=ids)
        state=manifest.get('writing_state')
        for value in (manifest,state):
            if value is not None:
                value['core_version_id']=new_plan['adopted_output']['scope'].get('core_version_id')
                value['contract_version_id']=new_plan['adopted_output']['contract_heads'].get(sid)
                if value.get('paper_plan'):value['paper_plan']=deepcopy(ref)
                if 'live_input_versions' in value:value['live_input_versions']=versions(pid)
        if check_manifest(pid,{**manifest,**(state or {})}):continue
        try:validate_execution_inputs(pid,manifest)
        except HTTPException:continue
        identity=db.uid();report.update(items=[i for i in report['items'] if i['task_id'] in healthy],plan_revision=new_plan['id'],semantic_hash=meaning,
            task_semantic_hashes={tid:task_meaning(new_plan,tid) for tid in healthy},inherited_from_execution=row['id'],rebase_scope='checked_unchanged_tasks_only')
        manifest['paper_plan_coverage']={'execution_id':identity,'document_hash':row['document_hash'],'covered':True,'complete':healthy==ids,'task_ids':sorted(healthy),'plan_revision':new_plan['id']}
        db.execute('INSERT INTO paper_plan_execution VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(identity,pid,new_plan['id'],row['task_id'],sid,meaning,row['document_hash'],row['document'],db.dumps(manifest),db.dumps(report),'checked' if healthy==ids else 'partial_checked',db.now()))
        db.execute('INSERT INTO paper_plan_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,new_plan['id'],'partial_rebased',db.dumps({'source_execution':row['id'],'execution_id':identity,'preserved_task_ids':sorted(healthy)}),db.now()))
        count+=1
    return count
