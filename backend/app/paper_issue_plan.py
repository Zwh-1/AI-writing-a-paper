"""Deduplicate exact findings and retain their original review provenance."""
from copy import deepcopy
from . import db
from .writing_agent.common import digest
from .paper_delivery_policy import policy

SEVERITY={'info':0,'warning':1,'error':2,'blocker':3}


def coalesce(task,section,findings):
    if not policy(task):return findings
    grouped={}
    for finding in findings:
        from .paper_delivery_policy import accelerated,payload
        kind=finding.get('kind','')
        stable=accelerated(task) and (finding.get('defect_code') or
            kind.startswith('source_support_') and finding.get('claim_id') or
            kind=='rule_application' and finding.get('rule_id') or
            kind=='task_point_incomplete' and finding.get('point_id'))
        wording=(None if stable else [' '.join(str(finding.get('message','')).split()),finding.get('repair_query')])
        identity=digest([section['id'],finding.get('kind'),finding.get('paragraph_index'),
            finding.get('node_id'),finding.get('claim_id'),finding.get('rule_id'),
            finding.get('point_id'),finding.get('defect_code'),finding.get('conditions'),
            finding.get('source_versions'),payload(task).get('snapshot_hash') if stable else None,wording])
        if not accelerated(task):
            identity=digest([section['id'],finding.get('kind'),finding.get('paragraph_index'),
                finding.get('node_id'),finding.get('claim_id'),finding.get('rule_id'),
                ' '.join(str(finding.get('message','')).split()),finding.get('repair_query')])
        if identity not in grouped:
            grouped[identity]={**deepcopy(finding),'delivery_issue_id':identity,
                               'original_findings':[deepcopy(finding)]}
        else:
            value=grouped[identity]
            value['original_findings'].append(deepcopy(finding))
            if SEVERITY.get(finding.get('severity'),1)>SEVERITY.get(value.get('severity'),1):
                value['severity']=finding['severity']
            if finding.get('repairable') is False:value['repairable']=False
    return list(grouped.values())


def record(task,section,candidate,findings,checks_complete):
    if not policy(task):return
    key='paper_issue_plan:'+task['id']
    current={row['delivery_issue_id']:deepcopy(row) for row in coalesce(task,section,findings)}
    with db.transaction():
        from .task_transitions import assert_current
        live=assert_current(task)
        if live['status']!='running':raise InterruptedError('旧执行者不能更新整篇问题清单')
        book=db.setting(key,{'schema':'paper.issue.plan.v1','sections':{}})
        previous=book['sections'].get(section['id'],{})
        records=previous.get('issues',{})
        for identity,value in records.items():
            if identity not in current and checks_complete:
                value['state']='not_reported_in_complete_current_checks'
        for identity,value in current.items():
            records[identity]={**value,'state':'open','candidate_hash':digest(candidate)}
        book['sections'][section['id']]={'candidate_hash':digest(candidate),'issues':records,
            'checks_complete':bool(checks_complete),'quality_passed':False,
            'policy':'问题清单用于组织修订；不能代替审查回执、通过声明或人工批准。'}
        db.set_setting(key,book)
