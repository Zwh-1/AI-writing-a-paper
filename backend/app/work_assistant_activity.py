"""Read-only handoff and source-change impact summaries over authoritative records."""
from fastapi import HTTPException
from pydantic import Field
from . import db, security, resource_refs
from .resource_contracts import WriteContract, Identifier
from .knowledge_lineage import digest
from . import work_assistant_store as store

class Checkpoint(WriteContract):
    section_id: Identifier | None = None
    note: str = Field(default='', max_length=4000)
    next_step: str = Field(default='', max_length=2000)

class ImpactReview(WriteContract):
    expected_stamp: str
    note: str = Field(min_length=1,max_length=4000)


def resume(pid,task_offset=0,task_limit=12):
    security.require_project(pid)
    # Include planned sections without revisions so an empty project is not
    # confused with a project that has no resumable context at all.
    latest=db.one("SELECT s.id,s.title,s.current_revision_id,r.created_at FROM sections s LEFT JOIN revisions r ON r.id=s.current_revision_id WHERE s.project_id=? AND s.state!='archived' ORDER BY CASE WHEN r.created_at IS NULL THEN 1 ELSE 0 END,r.created_at DESC,s.position DESC LIMIT 1",(pid,))
    checkpoint=store.get(pid,'checkpoint','latest')
    checkpoint_section_available=False
    if checkpoint and checkpoint.get('section_id'):
        row=db.one("SELECT id,title,current_revision_id FROM sections WHERE id=? AND project_id=? AND state!='archived'",(checkpoint['section_id'],pid))
        if row:
            latest={**row,'created_at':checkpoint['updated_at']}
            checkpoint_section_available=True
    task_filter="project_id=? AND status IN ('queued','running','failed','incomplete','budget_blocked','outcome_unknown') AND json_extract(payload,'$.acknowledged_at') IS NULL"
    task_counts=db.rows("SELECT status,COUNT(*) AS count FROM tasks WHERE "+task_filter+" GROUP BY status",(pid,))
    by_status={row['status']:row['count'] for row in task_counts}
    task_total=sum(by_status.values())
    tasks=db.rows("SELECT id,kind,status,phase,error,updated_at FROM tasks WHERE "+task_filter+" ORDER BY CASE status WHEN 'outcome_unknown' THEN 0 WHEN 'running' THEN 1 WHEN 'budget_blocked' THEN 2 ELSE 3 END,updated_at DESC LIMIT ? OFFSET ?",(pid,task_limit,task_offset))
    from .provider import readable_error
    for task in tasks:task['error']=readable_error(task['error']) if task['error'] else None
    mentor=db.rows("SELECT id,comment,status,section_id FROM mentor_tasks WHERE project_id=? AND status NOT IN ('rechecked','dismissed') ORDER BY created_at DESC LIMIT 8",(pid,))
    revisions=db.rows('SELECT s.id AS section_id,s.title,r.id AS revision_id,r.kind,r.created_at FROM revisions r JOIN sections s ON s.id=r.section_id WHERE s.project_id=? ORDER BY r.created_at DESC,r.rowid DESC LIMIT 12',(pid,))
    events=db.rows('SELECT id,action,created_at FROM audit WHERE project_id=? ORDER BY id DESC LIMIT 12',(pid,))
    unknown=db.one("SELECT id FROM tasks WHERE "+task_filter+" AND status='outcome_unknown' ORDER BY updated_at DESC LIMIT 1",(pid,))
    # A possibly-sent remote request is always the highest-priority action;
    # a saved handoff remains available as secondary context below.
    if unknown:next_step={'label':'先核对远端结果未知的任务','page':'tasks','task_id':unknown['id']}
    elif checkpoint and checkpoint.get('next_step') and (not checkpoint.get('section_id') or checkpoint_section_available):next_step={'label':checkpoint['next_step'],'page':'editor' if latest else 'outline','section_id':latest['id'] if latest else None}
    elif mentor:next_step={'label':'处理尚未确认的导师意见','view':'mentor'}
    elif latest and latest.get('current_revision_id'):next_step={'label':'继续编辑并核对当前章节','page':'editor','section_id':latest['id']}
    elif latest:next_step={'label':'规划当前章节','page':'outline','section_id':latest['id']}
    else:next_step={'label':'建立章节提纲','page':'outline'}
    return {'section':latest,'checkpoint':checkpoint,'checkpoint_section_available':checkpoint_section_available,
            'tasks':tasks,'task_summary':{'total_count':task_total,'preview_count':len(tasks),'has_more':task_total>task_offset+len(tasks),'offset':task_offset,'page_size':task_limit,'by_status':by_status},
            'mentor_tasks':mentor,'revisions':revisions,'events':events,'next_step':next_step,'generated_at':db.now()}

@db.atomic
def save_checkpoint(pid,body):
    security.require_project(pid)
    if body.section_id:store.section(pid,body.section_id)
    value={**body.model_dump(),'updated_at':db.now()}
    store.put(pid,'checkpoint','latest',value)
    db.audit(pid,'assistant_checkpoint_saved',{'section_id':body.section_id})
    return value


def dependency_state(pid,kind,identity,version):
    try:
        if kind.startswith('knowledge:'):
            current=resource_refs.version_of(pid,kind.partition(':')[2],identity)
        elif kind=='file':current=store.original(pid,identity)['sha256']
        elif kind=='source':
            # Legacy source dependencies store the source ID, not a content digest.
            resource_refs.version_of(pid,'source',identity)
            current=identity
        elif kind in ('fact','reference'):
            table='facts' if kind=='fact' else 'bibliography'
            row=db.one('SELECT revision FROM '+table+' WHERE id=? AND project_id=?',(identity,pid))
            if not row:return False,'来源已不存在'
            current=str(row['revision'])
        elif kind=='evidence':
            from .writing_agent import evidence
            item=evidence.get(pid,identity)
            if not item['version_current'] or item['validity']!='current':return False,'证据原始版本已变化'
            if item['origin_type']=='source':resource_refs.version_of(pid,'source',item['origin_id'])
            if item['origin_type']=='code':
                selected=db.one('SELECT target_snapshot_id FROM writing_project_state WHERE project_id=?',(pid,))
                if selected and selected['target_snapshot_id'] and item['origin_id']!=selected['target_snapshot_id']:return False,'代码依据来自此前选择的项目快照'
            current=item['origin_version']
        elif kind=='document_reading':
            from .document_reading import context
            reading=context(pid,identity)
            if not reading['current']:return False,'阅读记录已过期'
            current=reading['version']
        elif kind=='knowledge_unit':
            row=db.one('SELECT u.content_hash FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id WHERE u.id=? AND p.project_id=?',(identity,pid))
            if not row:return False,'原文单元已不存在'
            current=row['content_hash']
        elif kind=='rule_package':current=db.one('SELECT rule_package_id FROM projects WHERE id=?',(pid,))['rule_package_id']
        else:current=resource_refs.version_of(pid,kind,identity)
        return str(current)==str(version),None
    except HTTPException as error:
        if error.status_code>=500:raise
        return False,'来源已停用、失效或无法定位'


def impacts(pid):
    security.require_project(pid)
    sections=db.rows("SELECT id,title,current_revision_id,stale,stale_reason FROM sections WHERE project_id=? AND state!='archived'",(pid,))
    items=[]
    for section in sections:
        deps=db.rows('SELECT * FROM dependencies WHERE project_id=? AND section_id=? AND revision_id=?',(pid,section['id'],section['current_revision_id']))
        changed=[]
        for dep in deps:
            current,reason=dependency_state(pid,dep['upstream_type'],dep['upstream_id'],dep['upstream_version'])
            if not current:changed.append({'type':dep['upstream_type'],'id':dep['upstream_id'],'reason':reason or '来源版本与正文引用版本不同'})
        if not section['stale'] and not changed:continue
        fingerprint=digest([section,changed])
        review=store.get(pid,'impact_review',section['id'],{})
        items.append({'id':section['id'],'section_id':section['id'],'title':section['title'],
                      'reason':section['stale_reason'] or '引用来源需要复查','sources':changed,
                      'stamp':fingerprint,'reviewed':review.get('stamp')==fingerprint,'review':review})
    # Changed files and code snapshots remain navigation hints, never substitute for provenance.
    versions=db.rows('SELECT id,name,sha256,created_at FROM files WHERE project_id=? AND active=1 ORDER BY created_at DESC,id LIMIT 200',(pid,))
    groups={}
    for row in versions:groups.setdefault(row['name'],[]).append(row)
    versions=[{'name':name,'versions':rows} for name,rows in groups.items() if len({r['sha256'] for r in rows})>1]
    snapshots=db.rows('SELECT id,binding_id,head_commit,state,created_at FROM repository_snapshots WHERE project_id=? ORDER BY created_at DESC LIMIT 12',(pid,))
    return {'items':items,'file_versions':versions,'snapshots':snapshots,'open':sum(not i['reviewed'] for i in items)}


@db.atomic
def review_impact(pid,sid,body):
    security.require_project(pid)
    row=next((r for r in impacts(pid)['items'] if r['id']==sid),None)
    if not row:raise HTTPException(404,'当前没有这项影响提示')
    if row['stamp']!=body.expected_stamp:raise HTTPException(409,'章节或来源已变化，请重新查看影响范围')
    if not body.note.strip():raise HTTPException(422,'请填写复查说明')
    value={'stamp':row['stamp'],'note':body.note,'reviewed_at':db.now()}
    store.put(pid,'impact_review',sid,value)
    db.audit(pid,'assistant_impact_reviewed',{'section_id':sid,'stamp':row['stamp']})
    return value
