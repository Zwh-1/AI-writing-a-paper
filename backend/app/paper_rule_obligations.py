"""Compile strictly equal rule applications to one semantic obligation."""
from copy import deepcopy
from .writing_agent.common import digest


def compile(task,applications):
    from .paper_delivery_policy import accelerated
    if not accelerated(task):return applications,{row['id']:[row['id']] for row in applications}
    grouped={};members={}
    for row in applications:
        # Source, scope, strength, conditions and applicability all participate.
        normalized={key:deepcopy(value) for key,value in row.items() if key!='id'}
        for child in normalized.get('obligations',[]):
            child.pop('id',None);child.pop('parent_rule_id',None)
        if isinstance(normalized.get('semantics'),dict):normalized['semantics'].pop('hash',None)
        identity=digest(normalized)
        if identity not in grouped:
            grouped[identity]=deepcopy(row)
            members[row['id']]=[]
        members[grouped[identity]['id']].append(row['id'])
    return list(grouped.values()),members


def expand(reviews,findings,members):
    expanded=[];issues=[]
    for row in reviews:
        for identity in members[row['rule_id']]:
            expanded.append({**deepcopy(row),'rule_id':identity,
                **({'equivalent_obligation_rule_id':row['rule_id']} if len(members[row['rule_id']])>1 else {})})
    for finding in findings:
        identities=members.get(finding.get('rule_id'),[finding.get('rule_id')])
        for identity in identities:
            issues.append({**deepcopy(finding),**({'rule_id':identity} if identity else {})})
    return expanded,issues
