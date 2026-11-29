"""Strict, three-valued applicability expressions; unknown never means true."""
from fastapi import HTTPException
from .rule_registry import canonical
FIELDS={'paper_type','section_kind','operation','language','document_kind','pipeline_stage','target_component','output_profile'}
META={'scope_note','source_conditions','aggregation'}

def validate(expr,depth=0):
    if expr is None or expr=={}:return
    if not isinstance(expr,dict) or depth>8:raise HTTPException(422,'规则条件必须是对象且嵌套不超过8层')
    unknown=set(expr)-META-{'all','any','field','op','value'}
    if unknown:raise HTTPException(422,'未知规则条件字段：'+','.join(sorted(unknown)))
    if 'scope_note' in expr and (not isinstance(expr['scope_note'],str) or len(expr['scope_note'])>1200):raise HTTPException(422,'适用说明无效')
    if 'source_conditions' in expr and (not isinstance(expr['source_conditions'],list) or any(not isinstance(s,str) or not s.strip() for s in expr['source_conditions'])):raise HTTPException(422,'原文条件必须为非空文字列表')
    if 'aggregation' in expr and expr['aggregation'] not in {'document','each_section','each_object'}:raise HTTPException(422,'规则累计范围无效')
    groups=set(expr)&{'all','any'}
    if groups:
        if len(groups)!=1 or set(expr)&{'field','op','value'}:raise HTTPException(422,'条件组不能混用all、any或叶节点')
        values=expr[next(iter(groups))]
        if not isinstance(values,list) or not 1<=len(values)<=30:raise HTTPException(422,'规则条件组需要1至30个条件')
        for part in values:
            if not isinstance(part,dict) or not part:raise HTTPException(422,'条件组不能包含空条件')
            validate(part,depth+1)
        return
    if not set(expr)-META:return
    if expr.get('field') not in FIELDS or expr.get('op') not in {'eq','ne','in','not_in'} or 'value' not in expr:raise HTTPException(422,'规则条件需要有效field、op和value')
    value=expr['value']
    values=value if expr['op'] in {'in','not_in'} else [value]
    if not isinstance(values,list) or not values or any(not isinstance(v,str) or not v.strip() or len(v)>200 for v in values):raise HTTPException(422,'规则条件值必须是非空文字或文字列表')

def state(expr,context):
    validate(expr)
    if not expr or not set(expr)-META:return True
    if 'all' in expr or 'any' in expr:
        key='all' if 'all' in expr else 'any';values=[state(p,context) for p in expr[key]]
        if key=='all':return False if False in values else None if None in values else True
        return True if True in values else None if None in values else False
    actual=context.get(expr['field'])
    if actual is None or actual=='':return None
    target=expr['value'];op=expr['op']
    if expr['field']=='section_kind':
        actual=canonical(actual);target=[canonical(v) for v in target] if isinstance(target,list) else canonical(target)
    if op=='eq':return actual==target
    if op=='ne':return actual!=target
    if op=='in':return actual in target
    return actual not in target

def matches(expr,context):return state(expr,context) is True
