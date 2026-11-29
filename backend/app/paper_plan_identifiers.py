from copy import deepcopy
from .writing_agent.common import digest,fail


def namespace(node,detail):
    """Model labels are temporary; persisted identities derive from task meaning."""
    value=deepcopy(detail);maps={};node_key=[node['section_id'],node.get('heading_node_id')]
    reqs={r['id']:r for r in value['requirements']};visuals={v['id']:v for v in value['visuals']}
    for kind,tag in (('requirements','r'),('tasks','t'),('visuals','v'),('preparations','p')):
        rows=value[kind]
        if len({r['id'] for r in rows})!=len(rows):fail('PLAN_DUPLICATE_ID','同一章节的临时编号重复，原始响应已保留',group=kind)
        mapping={}
        for row in rows:
            semantic={k:v for k,v in row.items() if k not in {'id','node_id','evidence_ids','evidence_requirement_ids','visual_ids','requirement_ids','anchor_task_id','artifact_id','existing_plan_id','claim_ids','atomic_group'}}
            refs=row.get('evidence_requirement_ids',row.get('requirement_ids',[]))
            semantic['required_questions']=[reqs[x]['question'] if x in reqs else x for x in refs]
            semantic['visual_titles']=[visuals[x]['title'] if x in visuals else x for x in row.get('visual_ids',[])]
            mapping[row['id']]=tag+'-'+digest([node_key,semantic])[:30]
        maps[kind]=mapping
    def mapped(group,identity):return maps[group].get(identity,identity)
    for task in value['tasks']:
        task['id']=mapped('tasks',task['id']);task['evidence_requirement_ids']=[mapped('requirements',x) for x in task['evidence_requirement_ids']]
        task['visual_ids']=[mapped('visuals',x) for x in task['visual_ids']]
        if task.get('atomic_group'):task['atomic_group']='a-'+digest([node_key,task['atomic_group']])[:30]
    for req in value['requirements']:req['id']=mapped('requirements',req['id'])
    for visual in value['visuals']:
        visual['id']=mapped('visuals',visual['id']);visual['anchor_task_id']=mapped('tasks',visual['anchor_task_id'])
        visual['requirement_ids']=[mapped('requirements',x) for x in visual['requirement_ids']]
    for prep in value['preparations']:
        prep['id']=mapped('preparations',prep['id']);prep['requirement_ids']=[mapped('requirements',x) for x in prep['requirement_ids']];prep['visual_ids']=[mapped('visuals',x) for x in prep['visual_ids']]
    for edge in value['edges']:
        edge['consumer']=mapped('tasks',edge['consumer'])
        possibilities={mapping[edge['producer']] for mapping in maps.values() if edge['producer'] in mapping}
        if len(possibilities)==1:edge['producer']=next(iter(possibilities))
        # Ambiguous proposals stay data for the global calibration, never executable edges.
    return value
