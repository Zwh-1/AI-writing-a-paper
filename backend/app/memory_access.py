"""One task-aware boundary for memory selection, tools, topics and send checks."""
from dataclasses import dataclass
from fastapi import HTTPException
from . import db,security

@dataclass(frozen=True)
class MemoryAccessDecision:
    allowed: bool
    reason: str


def task_body(task):
    value=(task or {}).get('payload') or {}
    return db.loads(value,{}) if isinstance(value,str) else value


def section_for(task,section_id=None):
    body=task_body(task)
    if section_id:return section_id
    if body.get('section_id'):return body['section_id']
    if task and task.get('id'):
        row=db.one('SELECT s.section_id FROM writing_sessions s JOIN writing_steps st ON st.session_id=s.id WHERE st.task_id=?',(task['id'],))
        if row:return row['section_id']
    return None


def decide(pid,row,*,task=None,section_id=None,operation=None,remote=True,frozen_check=True,purpose='use',conversation_id=None):
    from . import memory_store,memory_learning,resource_refs,project_memory
    security.require_project(pid)
    if row.get('project_id',pid)!=pid or task and task.get('project_id',pid)!=pid:return MemoryAccessDecision(False,'wrong_project')
    data=row['data'];body=task_body(task)
    if body.get('independent_regeneration') is True:return MemoryAccessDecision(False,'independent_regeneration')
    if not memory_store.valid(data):return MemoryAccessDecision(False,'invalid')
    from .ai_runtime.policy import frozen
    snap=(frozen(task).get('memory') or {}) if task else None
    if snap is not None and snap.get('learning_protocol'):
        if not snap.get('policy',{}).get('enabled'):return MemoryAccessDecision(False,'memory_disabled')
        if data['memory_kind'] in ('procedural_experience','episode') and not snap.get('learning_policy',{}).get('enabled',True):
            return MemoryAccessDecision(False,'learning_disabled')
        if frozen_check:
            versions={item['id']:item['revision'] for item in project_memory.snapshot_entries(snap)}
            if versions.get(row['id'])!=row['revision']:return MemoryAccessDecision(False,'outside_frozen_roster')
    if memory_learning.suppressed(pid,data):return MemoryAccessDecision(False,'suppressed')
    if purpose=='use':
        sid=section_for(task,section_id)
        if not memory_store.applicable(data,sid,task,conversation_id or body.get('conversation_id')):return MemoryAccessDecision(False,'scope_mismatch')
        availability=memory_learning.applicability(pid,row,task,operation)
        if availability!='applicable':return MemoryAccessDecision(False,availability)
        current=project_memory.state(pid,row,remote)
        if current!='current':return MemoryAccessDecision(False,current)
        if data['memory_kind']=='episode':return MemoryAccessDecision(False,'history_not_execution_advice')
    try:
        resource_refs.version_of(pid,'note',row['id'],remote=remote)
        resource_refs.validate(pid,data.get('source_refs',[]),remote=remote)
    except HTTPException:return MemoryAccessDecision(False,'source_unavailable')
    return MemoryAccessDecision(True,'applicable')


def require(pid,row,**kwargs):
    decision=decide(pid,row,**kwargs)
    if not decision.allowed:
        raise HTTPException(409,{'code':'MEMORY_ACCESS_DENIED','reason':decision.reason,'memory_id':row['id'],'message':'记忆不适用于本任务或来源、版本及策略已变化'})
    return decision
