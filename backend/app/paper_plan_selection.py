"""Task selection, checked partial documents and non-destructive continuation."""
from copy import deepcopy
from . import db, documents
from .writing_agent.common import digest, fail


def seed(pid, plan, sid, identity=None):
    from .paper_plan_runtime import semantic_hash, validate_manifest, validate_execution_inputs
    if identity:
        row=db.one("SELECT * FROM paper_plan_execution WHERE id=? AND project_id=? AND plan_revision=? AND section_id=? AND state IN ('checked','partial_checked')",(identity,pid,plan['id'],sid))
        if not row:fail('PLAN_SEED_INVALID','续写检查点不属于当前项目、方案或小节',409)
    else:
        section=db.one('SELECT * FROM sections WHERE id=? AND project_id=?',(sid,pid))
        revision=documents.current(section) if section else None
        if not revision:return None
        row=db.one("SELECT * FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND section_id=? AND document_hash=? AND state IN ('checked','partial_checked') ORDER BY created_at DESC,rowid DESC LIMIT 1",(pid,plan['id'],sid,digest(db.loads(revision['document'],{}))))
    if not row:return None
    if row['semantic_hash']!=semantic_hash(plan,sid):fail('PLAN_SEED_INVALID','续写检查点的任务语义已变化',409)
    manifest=db.loads(row['manifest'],{})
    from .writing_agent.impact import check_manifest
    if check_manifest(pid,{**manifest,**manifest.get('writing_state',{})}):fail('PLAN_SEED_INVALID','续写来源、权限或输入版本已变化，需要先复核原候选',409)
    validate_manifest(pid,manifest);validate_execution_inputs(pid,manifest)
    return {**row,'document':db.loads(row['document'],{}),'manifest':manifest,'coverage':db.loads(row['coverage'],{})}


def select(task, section, plan, status, requested=None, seed_id=None):
    from .paper_plan_runtime import section_tasks
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload') or {}
    all_tasks=section_tasks(plan,section['id']);all_ids={t['id'] for t in all_tasks}
    requested=requested if requested is not None else body.get('paper_plan_task_ids')
    previous=seed(task['project_id'],plan,section['id'],seed_id or body.get('paper_plan_seed_execution'))
    completed={i['task_id'] for i in previous['coverage']['items'] if i['status']=='covered'} if previous else set()
    ready={t['id'] for t in status['tasks'] if t['section_id']==section['id'] and t['ready']}
    if requested is not None:
        if not isinstance(requested,list) or not requested or len(set(requested))!=len(requested) or set(requested)-all_ids:
            fail('PLAN_TASK_SELECTION_INVALID','请选择当前小节中唯一且存在的任务编号')
        wanted=set(requested)
    else:wanted=ready-completed if previous and (body.get('paper_plan_continue') or seed_id) else ready
    groups={}
    for t in all_tasks:groups.setdefault(t.get('atomic_group') or t['id'],set()).add(t['id'])
    for ids in groups.values():
        if wanted&ids:wanted|=ids
    blocked=[t for t in status['tasks'] if t['id'] in wanted and not t['ready']]
    if blocked or not wanted:
        fail('PLAN_MATERIAL_MISSING','选中任务的材料、准备项或上游产物未就绪；已完成任务和检查点保留',409,tasks=blocked or [t for t in status['tasks'] if t['section_id']==section['id'] and not t['ready']])
    return [t for t in all_tasks if t['id'] in wanted],previous


def merge_partial(section, doc, bindings, context, manifest):
    ref=manifest['paper_plan'];previous=context.get('_paper_plan_previous')
    if not ref.get('partial') and not previous:return doc,bindings
    from . import security
    old=previous['document'] if previous else db.loads((documents.current(security.require_section(section['id'])) or {}).get('document'),{})
    prior_bindings=deepcopy(previous['manifest'].get('paper_plan_task_bindings',{})) if previous else {}
    if previous:
        for item in previous['coverage']['items']:
            for nid in item['node_ids']:prior_bindings.setdefault(nid,[]).append(item['task_id'])
    selected=set(ref['task_ids']);replaced={nid for nid,ids in prior_bindings.items() if selected&set(ids)}
    # Blocks without an audited task binding remain author-owned and are preserved.
    old_blocks=[deepcopy(n) for n in old.get('content',[]) if n.get('attrs',{}).get('nodeId') not in replaced]
    new_blocks=[n for n in doc.get('content',[]) if n.get('attrs',{}).get('nodeId') in bindings]
    if not new_blocks:return doc,bindings
    old_ids={n.get('attrs',{}).get('nodeId') for n in old_blocks}
    extra=[n for n in doc.get('content',[]) if n.get('attrs',{}).get('nodeId') not in old_ids and n not in new_blocks]
    combined=old_blocks+new_blocks+extra
    kept={nid:ids for nid,ids in prior_bindings.items() if nid not in replaced}
    kept.update(bindings)
    order={t['id']:i for i,t in enumerate(context['paper_plan']['all_tasks'])}
    # Order only task blocks within their heading group; fixed author blocks keep positions.
    slots=[i for i,n in enumerate(combined) if n.get('attrs',{}).get('nodeId') in kept]
    values=sorted([combined[i] for i in slots],key=lambda n:min(order.get(tid,100000) for tid in kept[n['attrs']['nodeId']]))
    for i,n in zip(slots,values):combined[i]=n
    return documents.normalize({'type':'doc','content':combined}),kept

def review_inputs(context):
    """Review batches retain every original and upstream product required by the plan."""
    plan=context.get('paper_plan') or {}
    if not isinstance(plan,dict) or plan.get('compiler')!='paper.plan.compiler.v1':return {}
    ids={eid for r in plan.get('requirements',[]) for eid in r['evidence_ids']}
    actual={row['id']:row for row in context.get('project_evidence',context.get('evidence',[])) if row['id'] in ids}
    return {'paper_plan_originals':list(actual.values()),'paper_plan_upstream':context.get('paper_plan_upstream',[])}
