"""Freeze the exact outline and plan used by a writing task; retain old results as candidates."""
from fastapi import APIRouter,HTTPException
from . import db,security,outline_checks
router=APIRouter()


def running_plan(pid,revision=None,remote=False):
    from .task_transitions import active_owner
    owner=active_owner()
    if not owner or owner['project_id']!=pid:return None
    task=db.one('SELECT kind,payload FROM tasks WHERE id=? AND project_id=?',(owner['id'],pid))
    if not task or task['kind'] not in ('write_paper','write','agent_step'):return None
    body=db.loads(task['payload'],{});rid=body.get('paper_plan_revision')
    if not rid or revision and revision!=rid:return None
    from .paper_plans import get
    plan=get(pid,rid);snap=db.one('SELECT * FROM writing_execution_snapshots WHERE task_id=? AND project_id=?',(owner['id'],pid))
    if snap and snap['state']=='frozen':
        frozen=db.loads(snap['frozen_json'],{});plan['outline_revision_id']=frozen.get('outline_revision_id');return plan
    if plan.get('outline_revision_id'):raise HTTPException(409,{'code':'EXECUTION_FROZEN_VERSION','message':'在途任务缺少有效的冻结目录快照','task_id':owner['id']})
    return plan


def freeze(task,body):
    from .paper_writing import _static_state
    from .paper_plans import get,basis
    pid=task['project_id'];plan_id=body.get('paper_plan_revision');author=body.get('outline_revision_id')
    if not plan_id:return None
    plan=get(pid,plan_id)
    if not plan.get('outline_revision_id'):return None
    if author!=plan['outline_revision_id']:raise HTTPException(409,{'code':'EXECUTION_FROZEN_VERSION','message':'写作任务目录版本与全文方案不一致'})
    state=_static_state(pid);sections={s['id']:s['current_revision_id'] for s in state['sections']}
    expected=body.get('snapshot') or {};frozen={'outline_revision_id':author,'plan_revision_id':plan_id,'requirement_snapshot_id':plan.get('requirement_snapshot_id'),
        'project_outline_counter':state['outline_revision'],'section_revisions':sections,'snapshot_hash':body.get('snapshot_hash'),
        'source_versions':{'snapshot_id':plan['basis'].get('target_snapshot_id'),'core_version_id':plan['basis'].get('core_version_id'),'rule_package_id':plan['basis'].get('rule_package_id'),'lineage':plan['lineage']},
        'permissions':{'files':plan['lineage'].get('file_versions',{}),'evidence':plan['lineage'].get('permission_stamps',{})},'expected_outline_revision':expected.get('outline_revision')}
    frozen['input_hash']=__import__('app.writing_agent.common',fromlist=['digest']).digest(frozen);identity=db.uid()
    existing=db.one('SELECT * FROM writing_execution_snapshots WHERE task_id=? AND project_id=?',(task['id'],pid))
    if existing:
        if existing['input_hash']!=frozen['input_hash']:raise HTTPException(409,'在途任务冻结输入已变化')
        return existing
    db.execute('INSERT INTO writing_execution_snapshots(id,project_id,task_id,outline_revision_id,plan_revision_id,requirement_snapshot_id,project_outline_counter,section_revisions_json,source_versions_json,input_hash,state,created_at,frozen_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (identity,pid,task['id'],author,plan_id,plan['requirement_snapshot_id'],state['outline_revision'],db.dumps(sections),db.dumps(frozen['source_versions']),frozen['input_hash'],'frozen',db.now(),db.dumps(frozen)))
    return db.one('SELECT * FROM writing_execution_snapshots WHERE id=?',(identity,))


def adopt_compatibility(pid,task,item):
    body=db.loads(task['payload'],{});rid=body.get('outline_revision_id');snap=db.one('SELECT * FROM writing_execution_snapshots WHERE task_id=?',(task['id'],))
    author=db.one('SELECT id FROM outline_heads WHERE project_id=? AND projected_revision_id=?',(pid,rid)) if rid else None
    current=db.one('SELECT r.* FROM outline_heads h JOIN outline_revisions r ON r.id=h.projected_revision_id WHERE h.project_id=?',(pid,))
    if not current:return {'state':'compatible','reasons':[],'source_outline_revision_id':rid,'current_outline_revision_id':None}
    frozen=db.loads(snap['frozen_json'],{}) if snap else {}
    old_outline=db.one('SELECT content_json FROM outline_revisions WHERE id=? AND project_id=?',(rid,pid)) if rid else None
    old_data=db.loads(old_outline['content_json'],{}) if old_outline else {}
    old_root=next((n for n in old_data.get('nodes',[]) if n.get('section_id')==item.get('section_id') and n.get('binding_type')=='section_root'),None)
    current_data=db.loads(current['content_json'],{});new_root=next((n for n in current_data.get('nodes',[]) if n.get('section_id')==item.get('section_id') and n.get('binding_type')=='section_root'),None)
    if not new_root:return {'state':'needs_migration','reasons':['原章节已归档或拆分，需逐节点映射到当前章/小节'],'source_outline_revision_id':rid,'current_outline_revision_id':current['id']}
    if old_root and new_root:
        relevant=('title','purpose','required_claims','evidence_requirements','scope_out','research_question_ids')
        delta=[k for k in relevant if old_root.get(k)!=new_root.get(k)]
        if delta:return {'state':'needs_rewrite','reasons':['章节职责或证据边界变化：'+', '.join(delta)],'source_outline_revision_id':rid,'current_outline_revision_id':current['id']}
    if not author:return {'state':'needs_migration','reasons':['旧任务未绑定作者提纲'],'source_outline_revision_id':rid,'current_outline_revision_id':current['id']}
    sec=security.require_section(item['section_id']);base=db.loads(snap['section_revisions_json'],{}) if snap else {};oldrev=item.get('base_revision_id',base.get(sec['id']))
    if sec['current_revision_id']!=oldrev:return {'state':'needs_migration','reasons':['正文基准已变化，禁止自动覆盖'],'source_outline_revision_id':rid,'current_outline_revision_id':current['id']}
    plan=item.get('manifest',{}).get('paper_plan',{});bound=db.one('SELECT outline_revision_id FROM paper_plan_revisions WHERE id=?',(plan.get('revision_id'),)) if plan.get('revision_id') else None
    return {'state':'compatible','reasons':[],'source_outline_revision_id':rid,'current_outline_revision_id':current['id'],'section_id':sec['id'],'base_revision_id':oldrev,'snapshot_id':snap['id'] if snap else None,'source_node_ids':[n.get('attrs',{}).get('nodeId') for n in item.get('document',{}).get('content',[]) if n.get('attrs',{}).get('nodeId')],'target_node_ids':[n.get('attrs',{}).get('nodeId') for n in item.get('document',{}).get('content',[]) if n.get('attrs',{}).get('nodeId')]}


@router.post('/projects/{pid}/paper-writing/{tid}/compatibility')
def compatibility(pid:str,tid:str):
    from .paper_writing import require_task
    task=require_task(pid,tid);out=db.loads(task['result'],{});rows=[]
    for item in out.get('paper_sections',[]):
        value=adopt_compatibility(pid,task,item);rows.append({'section_id':item['section_id'],**value})
    return {'task_id':tid,'state':'compatible' if rows and all(x['state']=='compatible' for x in rows) else 'needs_migration','sections':rows,'result_saved_as_candidate':True}


@router.post('/projects/{pid}/paper-writing/{tid}/adopt-compatible')
@db.atomic
def adopt(pid:str,tid:str,body:dict):
    from .paper_writing import require_task
    task=require_task(pid,tid);out=db.loads(task['result'],{})
    if body.get('confirm_compatibility') is not True:raise HTTPException(422,'需要显式确认兼容报告')
    item=next((x for x in out.get('paper_sections',[]) if x['section_id']==body.get('section_id')),None)
    if not item:raise HTTPException(404,'候选章节不存在')
    check=adopt_compatibility(pid,task,item)
    if check['state']!='compatible' or body.get('base_revision_id')!=check['base_revision_id'] or body.get('snapshot_id')!=check['snapshot_id']:raise HTTPException(409,{'code':'EXECUTION_FROZEN_VERSION','message':'候选已不兼容当前正文','compatibility':check})
    document=item['document'];base=item['base_revision_id'];section=security.require_section(item['section_id'])
    from . import documents
    from .outline_projection import root as outline_root
    from . import outline_workspace as ow
    current=ow.content(ow.linked(pid,'projected'));mapping=body.get('node_mapping',{})
    required_source_ids=set(check.get('source_node_ids',[]))
    source_ids={n.get('attrs',{}).get('nodeId') for block in document.get('content',[]) for n in documents.nodes(block) if n.get('attrs',{}).get('nodeId')}
    if not required_source_ids.issubset(set(mapping)) or set(mapping)-source_ids or len(set(mapping.values()))!=len(mapping):raise HTTPException(422,{'code':'OUTLINE_MIGRATION_INCOMPLETE','message':'每个候选顶层正文节点须有唯一的目标 nodeId','source_node_ids':sorted(x for x in source_ids if x)})
    targets={n['id']:n for n in current['nodes']}
    for source_id,target_id in mapping.items():
        if target_id not in targets:raise HTTPException(422,'迁入目标不属于当前提纲')
    candidate={'type':'doc','content':[]}
    for block in document.get('content',[]):
        copied=__import__('copy').deepcopy(block);nid=copied.get('attrs',{}).get('nodeId')
        if nid in mapping:
            copied['attrs']['nodeId']=mapping[nid];owner=targets[mapping[nid]]
            if copied['type']=='heading' and owner.get('heading_node_id')!=mapping[nid]:raise HTTPException(422,'标题目标必须绑定相同正文 nodeId')
        candidate['content'].append(copied)
    from .writing_agent import adoption
    manifest={**item.get('manifest',{}),'paper_plan':item.get('manifest',{}).get('paper_plan')}
    result=adoption.commit_document(pid,section,candidate,manifest,{'base_revision_id':base,'placement':'replace_section','accept_policy':'draft'},kind='outline_compatible_adoption',task_id=tid)
    return {**result,'outline_node_mapping':mapping,'adopted_source_node_ids':sorted(source_ids)}


@router.post('/projects/{pid}/paper-writing/{tid}/cancel-snapshot')
def cancel_snapshot(pid:str,tid:str):
    row=db.one('SELECT * FROM writing_execution_snapshots WHERE project_id=? AND task_id=?',(pid,tid))
    if not row:raise HTTPException(404,'执行快照不存在')
    db.execute("UPDATE writing_execution_snapshots SET state='cancelled' WHERE id=?",(row['id'],));return {'id':row['id'],'state':'cancelled'}
