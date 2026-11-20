"""Compile existing evidence boundaries before drafting; no extra model call."""
from copy import deepcopy
from .writing_agent.common import digest


def attach(task,section,context,manifest):
    from .paper_delivery_policy import accelerated
    if not accelerated(task):return
    evidence={row['id']:row for row in context.get('project_evidence',[])}
    observations=[]
    for row in context.get('project_understanding',{}).get('observations',[]):
        ids=row.get('evidence_ids',[])
        observations.append({'question_id':row['question_id'],'status':row['status'],
            'mechanism':row.get('summary',''),'evidence_ids':deepcopy(ids),
            'limitations':deepcopy(row.get('limitations',[])),
            'missing_evidence_ids':[eid for eid in ids if eid not in evidence]})
    result={'version':'paper.argument.contract.v2','section_id':section['id'],
        'task_points':deepcopy(context.get('writing_brief',{}).get('points',[])),
        'observations':observations,'source_versions':deepcopy(manifest.get('evidence_versions',{})),
        'policy':'按实际命题、前提、来源与限制组织正文。代码路径只支持静态机制；'
            '测试定义不支持执行通过，计划不支持已完成，未确认用量不支持最终费用。'
            '保留否定、条件、单位及表述强度；缺证时明确缺口，不承诺材料未支持的效果。'
            '本契约是写作边界，仍须对最终正文独立核验，不能视为已审查或新增事实。'}
    result['hash']=digest(result)
    context['argument_contract']=result
    manifest['argument_contract_hash']=result['hash']
