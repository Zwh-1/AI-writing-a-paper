"""Shared planning authorization, progress limits and conservative preflight estimates."""
from . import db, security, provider
from .writing_agent.common import fail, digest


def original(pid, plan):
    seen=set()
    while plan:
        if plan['id'] in seen:fail('PLAN_LINEAGE_CYCLE','规划版本链存在循环',409)
        seen.add(plan['id'])
        if plan.get('task_id'):
            row=db.one('SELECT payload FROM tasks WHERE id=? AND project_id=?',(plan['task_id'],pid))
            payload=db.loads((row or {}).get('payload'),{})
            if payload.get('planning_budget_scope_id'):return payload
        from .paper_plans import get
        plan=get(pid,plan['parent_id']) if plan.get('parent_id') else None
    return {}


def check_progress(scope,pid=None,recovery=False):
    if not scope:return
    progress=db.setting('paper_plan_progress:'+scope,{})
    if progress.get('stalled',0)>=progress.get('limit',3):
        if recovery and pid:
            from .writing_agent import evidence
            current={r['id'] for r in db.rows("SELECT id FROM evidence_items WHERE project_id=? AND validity='current'",(pid,)) if evidence.allowed_remote(pid,r['id']) and evidence.get(pid,r['id'])['version_current']}
            seen=set(progress.get('recovery_evidence_seen',[]))|set(progress.get('metrics',{}).get('available_evidence_ids',[]))
            if current-seen:
                progress['recovery_evidence_seen']=sorted(current|seen);db.set_setting('paper_plan_progress:'+scope,progress);return
        fail('PLAN_NO_PROGRESS','同一规划范围连续未新增有效依据、消解核心问题或形成可采用方案；请先补材料或完成裁决',409,progress=progress)


def record_progress(task, plan):
    body=db.loads(task['payload'],{});scope=body.get('planning_budget_scope_id')
    if not scope:return
    review=plan['validation'].get('semantic',{})
    supported={b['requirement_id'] for b in review.get('bindings',[]) if b['status']=='supports'}
    blockers=len(plan['content']['unresolved_core'])+sum(f.get('severity')=='blocker' for f in review.get('findings',[]))
    admissible=bool(review.get('coverage_complete') and blockers==0)
    evidence_ids=sorted({eid for r in plan['content']['requirements'] for eid in r['evidence_ids']})
    metrics={'available_evidence_ids':sorted(plan['lineage'].get('evidence_versions',{})),'supported':len(supported),'blockers':blockers,'admissible':admissible,'evidence_ids':evidence_ids}
    with db.transaction():
        old=db.setting('paper_plan_progress:'+scope,{})
        if old.get('plan_revision')==plan['id']:return
        before=old.get('metrics')
        improved=before is None or len(set(evidence_ids)-set(before['evidence_ids']))>0 or len(supported)>before['supported'] or blockers<before['blockers'] or admissible and not before['admissible']
        result={'recovery_evidence_seen':old.get('recovery_evidence_seen',[]),'metrics':metrics,'stalled':0 if improved else old.get('stalled',0)+1,'limit':int(body.get('max_no_progress',3)),
            'plan_revision':plan['id'],'reason':'已增加依据或消解规划问题' if improved else '未新增有效依据或消解问题，措辞变化不重置额度','updated_at':db.now()}
        db.set_setting('paper_plan_progress:'+scope,result)


def estimate(pid, content=None):
    """No requests. Bounds describe assumptions, never promise actual charges."""
    security.require_project(pid)
    cfg=provider.config();nodes=len((content or {}).get('nodes',[])) or db.one("SELECT COUNT(*) n FROM sections WHERE project_id=? AND state!='archived'",(pid,))['n'] or 1
    steps=2*nodes+3
    source_chars=db.one('SELECT COALESCE(SUM(length(text)),0) n FROM sources WHERE file_id IN (SELECT id FROM files WHERE project_id=? AND active=1)',(pid,))['n']
    selected_chars=min(65000,source_chars)
    low_input=max(4000,selected_chars//2)*steps;high_input=max(12000,selected_chars+18000)*steps
    low_output=min(2048,cfg.get('max_output_tokens',4096))*steps;high_output=cfg.get('max_output_tokens',4096)*steps
    prices=[cfg.get('input_price'),cfg.get('output_price')]
    priced=all(type(v) in (int,float) and v>=0 for v in prices)
    costs={'low':round((low_input*prices[0]+low_output*prices[1])/1_000_000,6),'high':round((high_input*prices[0]+high_output*prices[1])/1_000_000,6)} if priced else None
    return {'steps':{'normal':steps,'with_one_format_repair_per_step':steps*2},'input_tokens':{'low':low_input,'high':high_input},'output_tokens':{'low':low_output,'high':high_output},
        'cost_range':costs,'currency':cfg.get('currency','USD'),'pricing_known':priced,
        'assumptions':['按现有目录估算结构、逐节细化、关系校准、逐节审查和全局审查','字符与token保守区间；新增小节、补读及格式修复可能增加请求','费用使用当前配置单价，最终以请求账本及核对账单为准；不提升授权上限']}


def impact(old, new):
    before=old['content'];after=new['content'];actions=[]
    if before==after:return [{'kind':'arrangement','message':'内容未变化，可复用仍有效的检查'}]
    if before['requirements']!=after['requirements'] or before['preparations']!=after['preparations']:
        actions.append({'kind':'materials','message':'依据绑定或准备条件变化，需重新取材或核对实际产物'})
    if before['tasks']!=after['tasks'] or before['research_question']!=after['research_question'] or before['work_scope']!=after['work_scope']:
        actions.append({'kind':'rewrite','message':'任务或研究范围变化，检查受影响任务并建立局部正文候选'})
    if before['edges']!=after['edges'] or before['terminology']!=after['terminology'] or before['abstract_plan']!=after['abstract_plan'] or before['visuals']!=after['visuals']:
        actions.append({'kind':'review','message':'依赖、术语、摘要方向或图表变化，重检相关内容与交叉关系'})
    if before['nodes']!=after['nodes']:
        semantic=lambda c:[{k:v for k,v in n.items() if k!='title'} for n in c['nodes']]
        actions.append({'kind':'arrangement' if semantic(before)==semantic(after) else 'review','message':'检查目录、标题与内容归属；纯展示变更只需重新编排'})
    return actions
