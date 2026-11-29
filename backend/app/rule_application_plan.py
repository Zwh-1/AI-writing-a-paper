"""One applicability contract for prose, tools, review and export."""
from copy import deepcopy
from fastapi import HTTPException
from . import db,rule_semantics as semantic
from .rule_registry import canonical,parts,scope_matches,bind_ancestors
from .rule_conditions import state
VERSION='rules.application.v1'

def build(package,section,operation='generate',*,stage='compose',document_kind='graduation_thesis',output_profile=None,strict_sources=True,_project=None,_sources=None):
    pid=package['project_id'];project=_project or db.one('SELECT * FROM projects WHERE id=?',(pid,))
    if not project:raise HTTPException(404,'规则包所属项目不存在')
    section=bind_ancestors(section,pid=pid);declared_parts=parts(section)
    rows=db.loads(package['rules'],[]);sources=_sources if _sources is not None else semantic.source_contexts(pid,rows)
    plan={'schema':VERSION,'project_id':pid,'package_id':package.get('id') or 'inline:'+semantic.digest([pid,rows]),'section_id':section.get('id'),
          'operation':operation,'stage':stage,'document_kind':document_kind,'applicable':[],
          'not_applicable':[],'unknown_applicability':[],'revoked':[],'deferred':[],
          'semantic_version':next(iter({r.get('semantics',{}).get('schema') for r in rows if r.get('semantics')}), 'rules.legacy.safe.v1')}
    for original in rows:
        if original.get('modality') not in {'mandatory','recommended'}:continue
        sem=semantic.compile_rule(original,sources.get(original.get('source_id'))) if original.get('semantics') else semantic.legacy_profile(original)
        row=semantic.effective(original,sem)
        def skip(reason,unknown=False):
            plan['unknown_applicability' if unknown else 'not_applicable'].append({'rule_id':row['id'],'reason':reason,'modality':row['modality'],'target':sem['target']})
        if operation not in sem['operations']:skip('当前编辑操作不适用');continue
        if stage not in sem['stages']:skip('条款属于其他工作阶段：'+','.join(sem['stages']));continue
        if sem['document_kind']!=document_kind:skip('条款属于'+sem['document_kind']);continue
        matched=[];unknown=False
        for part in declared_parts:
            if not scope_matches(row['scope'],section,part['kind']):continue
            if row['scope'] in section.get('ancestor_ids',[]) and part.get('section_id')!=row['scope']:continue
            allowed=sem.get('chapter_kinds') or []
            if allowed and 'global' not in allowed and not any(scope_matches(kind,section,part['kind']) for kind in allowed):continue
            context={'paper_type':project['paper_type'],'section_kind':part['kind'],'operation':operation,
                     'language':'en' if canonical(section.get('kind'))=='abstract_en' else 'zh',
                     'document_kind':document_kind,'pipeline_stage':stage,'target_component':sem['target'],'output_profile':output_profile}
            value=state(row.get('conditions',{}),context)
            if value is True:matched.append(part)
            elif value is None:unknown=True
        if not matched:skip('适用条件信息不足' if unknown else '当前章节或条件不适用',unknown);continue
        reason=semantic.source_issue(original,sources.get(original.get('source_id')))
        if reason:
            plan['revoked'].append({'rule_id':row['id'],'reason':reason});continue
        if sem.get('requires_source_review') and sem['kind'] in {'unresolved_context','unverified_observation'}:skip('缺少执行条款所需完整对象语境',True);continue
        inherited=[p for p in matched if p.get('inherited')]
        chapter_metric=row.get('checker') in {'word_min','word_max','word_range','heading_min','figure_min','table_min'} and not __import__('re').search(r'每(?:一)?节|本节|小节',row.get('statement',''))
        if inherited and chapter_metric:
            row['bound_target']='document';row['scope_anchor']={'section_id':inherited[0]['section_id'],'level':'chapter_subtree','reason':'本章总量在父章与全部子节汇总核对，不要求每个子节重复满足'}
        plan['applicable'].append({**row,'applies_to':matched,'application_reason':'章节、操作、阶段、对象和来源匹配',
            'source_context_hash':sources.get(row.get('source_id'),{}).get('context_hash'),
            'obligations':deepcopy(sem['obligations'])})
    if strict_sources and plan['revoked']:raise HTTPException(409,{'code':'RULE_SOURCE_REVOKED','message':'规则原件或适用语境已变化，请更新规则包','items':plan['revoked']})
    unknown_required=[r for r in plan['unknown_applicability'] if r.get('modality')=='mandatory']
    if strict_sources and unknown_required:raise HTTPException(422,{'code':'RULE_APPLICABILITY_UNKNOWN','message':'强制条款的适用条件信息不足，不能默认为不适用','items':unknown_required})
    plan['loaded_rule_ids']=[r['id'] for r in plan['applicable']]
    plan['hash']=semantic.digest(plan)
    return plan

def for_model(plan):
    from .writing_rule_use import for_context
    return for_context(plan['applicable'],include_statement=True)


def manifest(plan,include_exclusions=False):
    result={key:deepcopy(plan[key]) for key in ('schema','package_id','section_id','stage','operation','document_kind','loaded_rule_ids','semantic_version','hash')}
    result['counts']={key:len(plan[key]) for key in ('applicable','not_applicable','unknown_applicability','deferred')}
    if include_exclusions:
        for key in ('not_applicable','unknown_applicability','deferred'):result[key]=deepcopy(plan[key])
    return result
