"""Legacy chapter forms propose changes to the plan, never mutate projections."""
from copy import deepcopy
from . import db,security,paper_plans as plans
from .writing_agent.common import fail
FIELDS={'title','kind','goal','parent_id','target_words','dependencies','position'}


def propose_section(pid,sid,values,new=False):
    plan=plans.current(pid)
    if not plan:return None
    plans.validate_current(pid)
    original=security.require_section(sid) if not new else {'id':sid,'project_id':pid,'current_revision_id':None,'state':'empty',**values}
    if not new:
        changed={key:value for key,value in values.items() if key in FIELDS and value!=(db.loads(original[key],[]) if key=='dependencies' else original.get(key))}
        if not changed:
            if 'state' in values:db.execute('UPDATE sections SET state=? WHERE id=?',(values['state'],sid))
            return security.require_section(sid)
    else:changed={k:v for k,v in values.items() if k in FIELDS}
    content=deepcopy(plan['content']);nodes=content['nodes']
    if new:
        goal=str(values.get('goal') or '').strip()
        if not goal:fail('PLAN_GOAL_REQUIRED','新章节需要具体写作目标；保存后会先成为全文方案候选')
        identity='node-'+db.uid();tid='task-'+db.uid()
        owner={'id':identity,'section_id':sid,'title':values['title'],'kind':values.get('kind','body'),'parent_id':None,
               'heading_node_id':None,'new_section':True,'purpose':goal,'receives':[],'delivers':[],'scope_out':[],'task_ids':[tid]}
        nodes.append(owner)
        content['tasks'].append({'id':tid,'node_id':identity,'question':goal,'required_points':[goal],'analysis':[],
            'assertion':'description','evidence_requirement_ids':[],'visual_ids':[],'claim_ids':[],
            'acceptance':['具体回答该问题，说明依据、条件与限制'],'words_min':100,'words_max':350,'atomic_group':None})
    else:owner=next(n for n in nodes if n['section_id']==sid and not n['heading_node_id'])
    content=_apply(content,sid,changed,owner)
    candidate=plans.change(pid,plan['id'],content,plan['content_hash'],reason='从章节计划表单提交的调整')
    return {**original,'planning_change_pending':True,'plan_candidate_id':candidate['id'],'requested_plan_fields':changed}


def _apply(content,sid,changed,owner):
    nodes=content['nodes']
    if 'title' in changed:owner['title']=changed['title']
    if 'kind' in changed:owner['kind']=changed['kind']
    if 'goal' in changed:owner['purpose']=changed['goal']
    if 'parent_id' in changed:
        parent=changed['parent_id']
        matches=[n for n in nodes if n['section_id']==parent and not n['heading_node_id']] if parent else []
        if parent and len(matches)!=1:fail('PLAN_PARENT_INVALID','父章节不属于当前方案')
        owner['parent_id']=matches[0]['id'] if matches else None
    node_sections={n['id']:n['section_id'] for n in nodes}
    owned=[t for t in content['tasks'] if node_sections[t['node_id']]==sid]
    if 'target_words' in changed:
        target=changed['target_words']
        if not owned and target:fail('PLAN_CONTAINER_BUDGET','本级只汇总子节，请调整具体段落任务的篇幅')
        if target>30000*max(1,len(owned)):fail('PLAN_CAPACITY_EXCEEDED','请先拆分为明确的小节或段落任务')
        total=sum((t['words_min']+t['words_max'])/2 for t in owned) or 1
        for t in owned:
            share=((t['words_min']+t['words_max'])/2)/total;mean=max(1,round(target*share))
            t['words_min']=min(20000,round(mean*.7));t['words_max']=min(30000,max(1,round(mean*1.3)))
    if 'dependencies' in changed:
        ids={t['id'] for t in owned};by_task={t['id']:t for t in content['tasks']}
        content['edges']=[e for e in content['edges'] if not(e['relation']=='follows_output' and e['consumer'] in ids and node_sections[by_task[e['producer']]['node_id']]!=sid)]
        if changed['dependencies'] and not owned:fail('PLAN_CONTAINER_DEPENDENCY','请为实际写作小节设置产出依赖')
        for source in changed['dependencies']:
            producers=[t for t in content['tasks'] if node_sections[t['node_id']]==source]
            if not producers:fail('PLAN_DEPENDENCY_TYPE','依赖目录容器时，请选择实际产出正文的小节')
            content['edges'].append({'producer':producers[-1]['id'],'consumer':owned[0]['id'],'relation':'follows_output','consumed_fields':[]})
    if 'position' in changed:
        group=[n for n in nodes if n['section_id']==sid];other=[n for n in nodes if n['section_id']!=sid]
        at=min(len(other),max(0,changed['position']-1));content['nodes']=other[:at]+group+other[at:]
    return content


def propose_tree(pid,incoming):
    plan=plans.current(pid)
    if not plan:return None
    plans.validate_current(pid)
    content=deepcopy(plan['content'])
    original={s['id']:s for s in db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived'",(pid,))}
    ranks={row['id']:i for i,row in enumerate(sorted(incoming,key=lambda r:r['position']))}
    for row in incoming:
        old=original[row['id']]
        delta={key:value for key,value in row.items() if key in FIELDS-{'position'} and value!=(db.loads(old[key],[]) if key=='dependencies' else old.get(key))}
        if not delta:continue
        owner=next(n for n in content['nodes'] if n['section_id']==row['id'] and not n['heading_node_id'])
        content=_apply(content,row['id'],delta,owner)
    content['nodes']=sorted(content['nodes'],key=lambda n:ranks[n['section_id']])
    candidate=plans.change(pid,plan['id'],content,plan['content_hash'],reason='从层级与依赖表单提交的完整目录调整')
    return candidate
