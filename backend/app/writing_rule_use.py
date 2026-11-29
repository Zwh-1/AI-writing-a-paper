"""Preserve rule intent and route explicitly named composite chapter parts."""
from copy import deepcopy
from . import rule_engine


from .rule_registry import LABELS as PARTS,parts as section_parts


def application(rule, matched_parts=(), include_statement=False):
    value={key:deepcopy(rule.get(key)) for key in
           ('id','scope','modality','category','source_id','checker','value')}
    if include_statement:value['statement']=rule['statement']
    value['conditions']=deepcopy(rule.get('conditions') or {})
    value['applies_to']=deepcopy(rule.get('applies_to') or list(matched_parts))
    sem=rule.get('semantics') or {}
    value['target']=rule.get('bound_target') or sem.get('target','section')
    if rule.get('scope_anchor'):value['scope_anchor']=deepcopy(rule['scope_anchor'])
    value['operations']=deepcopy(sem.get('operations') or __import__('app.rule_semantics',fromlist=['decoded']).decoded(rule.get('operations'),[]))
    value['semantics']={key:deepcopy(sem[key]) for key in ('schema','kind','document_kind','stages','target','aggregation','polish_action','example_boundary','hash') if key in sem}
    value['obligations']=[{key:deepcopy(o[key]) for key in ('id','statement','source_span','target') if key in o} for o in rule.get('obligations',sem.get('obligations',[]))]
    if sem.get('context'):value['source_context']=deepcopy(sem['context'])
    if sem.get('context_bindings'):value['bound_contexts']=deepcopy(sem['context_bindings'])
    if sem.get('document_profile'):value['document_profile_ref']={k:sem['document_profile'][k] for k in ('hash','file_id','document_kind','identity_status') if k in sem['document_profile']}
    for key in ('context_dependencies','source_anomalies','quantity_qualifiers'):
        if sem.get(key):value[key]=deepcopy(sem[key])
    value['source_context_hash']=rule.get('source_context_hash')
    return value


def for_context(rules, *, include_statement=False):
    return [application(rule, include_statement=include_statement) for rule in rules]


def parse_reviews(value, applications, paragraphs):
    """A loaded ID is not compliance. Require located, explicit assessments."""
    expected={row['id']:row for row in applications};seen=set();reviews=[];findings=[]
    rows=value.get('rule_reviews')
    if not isinstance(rows,list):return [],[],False
    for row in rows:
        if not isinstance(row,dict) or row.get('rule_id') not in expected or row['rule_id'] in seen:
            raise ValueError('规则复核返回了未知或重复规则编号')
        seen.add(row['rule_id']);status=row.get('status');reason=row.get('reason')
        if status not in {'satisfied','violation','not_applicable','unknown'} or not isinstance(reason,str) or not reason.strip():
            raise ValueError('规则复核需要明确状态与依据')
        indices=row.get('paragraph_indices',[]);quote=row.get('quote','')
        if not isinstance(indices,list) or any(type(i) is not int or not 0<=i<len(paragraphs) for i in indices):
            raise ValueError('规则复核引用了未提供的段落')
        if status in {'satisfied','violation'} and (not indices or not isinstance(quote,str) or not quote.strip()
                or not any(quote in paragraphs[i].get('text','') for i in indices)):
            status='unknown'
        target=expected[row['rule_id']].get('target','section')
        if status=='not_applicable':
            basis=row.get('applicability_evidence')
            if not isinstance(basis,dict) or basis.get('target')!=target or basis.get('observation_scope')!='complete_candidate' or len(str(basis.get('reason','')).strip())<8:
                status='unknown'
            if target in ('section','body'):status='unknown'
        if status in ('satisfied','violation'):
            matching=[paragraphs[i].get('text','').strip() for i in indices if quote in paragraphs[i].get('text','')]
            if status=='satisfied':
                if not matching or len(quote.strip())<min(12,min(len(p) for p in matching)) or len(reason.strip())<8:status='unknown'
            else:
                minimum=min(2,min(len(p) for p in matching)) if matching else 2
                values=__import__('app.rule_semantics',fromlist=['decoded']).decoded(expected[row['rule_id']].get('value'),[])
                if expected[row['rule_id']].get('checker')=='forbidden_terms' and quote in values:minimum=1
                if not matching or len(quote.strip())<minimum or len(reason.strip())<4 or not any(c.isalnum() for c in quote):status='unknown'
        obligations=expected[row['rule_id']].get('obligations',[])
        if status=='satisfied' and len(obligations)>1:
            details=row.get('obligation_reviews',[])
            required={o['id'] for o in obligations}
            if not isinstance(details,list) or {d.get('obligation_id') for d in details if isinstance(d,dict)}!=required:status='unknown'
            elif any(d.get('status')!='satisfied' or not isinstance(d.get('quote'),str) or not any(d['quote'] in p.get('text','') for p in paragraphs) for d in details):status='unknown'
        record={**row,'status':status,'method':'model_assisted_rule_application','human_review':'pending','validation_contract':'rules.review.evidence.v2'}
        reviews.append(record)
        if status=='violation':
            index=next(i for i in indices if quote in paragraphs[i].get('text',''))
            findings.append({'kind':'rule_application','rule_id':row['rule_id'],'paragraph_index':index,
                             'message':reason,'excerpt':quote,'repair_query':reason,
                             'severity':'blocker' if expected[row['rule_id']].get('modality')=='mandatory' else 'warning',
                             'method':'model_assisted_rule_application'})
    complete=seen==set(expected) and all(row['status']!='unknown' for row in reviews)
    return reviews,findings,complete
