"""Explainable application plans, reviewed overrides and reversible migrations."""
from fastapi import APIRouter,HTTPException
import re
from collections import Counter
from . import db,security
from .rule_semantics import source_contexts,compile_rule,revision,raw_revision,semantic_basis_revision,digest
from .rule_registry import OPERATIONS,STAGES,LABELS
router=APIRouter()

def current(pid):
    project=security.require_project(pid)
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(project.get('rule_package_id'),pid)) if project.get('rule_package_id') else None
    return project,package

@router.get('/projects/{pid}/rules/health')
@db.read_session()
def health(pid):
    project,package=current(pid);retired=set(db.setting('retired_rule_ids:'+pid,[]))
    states=[r for r in db.rows('SELECT id,state FROM rules WHERE project_id=?',(pid,)) if r['id'] not in retired]
    rows=db.loads(package['rules'],[]) if package else [];sources=source_contexts(pid,rows)
    semantic=[{'rule_id':r['id'],'statement':r['statement'],'scope':r['scope'],'modality':r['modality'],'routing':compile_rule(r,sources.get(r.get('source_id')))} for r in rows]
    matrix=[]
    if package:
        from .rule_application_plan import build
        for section in db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived' ORDER BY position",(pid,)):
            row={'section_id':section['id'],'title':section['title'],'kind':section['kind']}
            for op in ('generate','polish'):
                plan=build(package,section,op,strict_sources=False,_project=project,_sources=sources)
                row[op]={'content_rules':sum(r['category']!='format' for r in plan['applicable']),'unknown':len(plan['unknown_applicability']),'revoked':len(plan['revoked'])}
            matrix.append(row)
    candidates=db.rows("SELECT r.id,r.statement,r.scope,r.state,r.source_id,s.file_id,f.name AS source_file,p.page_number,s.method,s.locator FROM rules r LEFT JOIN sources s ON s.id=r.source_id LEFT JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id WHERE r.project_id=? AND r.state IN ('reference_only','candidate') AND (r.statement LIKE '%文献%' OR r.statement LIKE '%上标%' OR r.statement LIKE '%句号%') ORDER BY r.created_at,r.id",(pid,))
    normative=[]
    for r in candidates:
        if r['id'] in retired:continue
        if re.search(r'不少于\s*\d+\s*篇|至少\s*\d+\s*篇.*外文|近.{1,3}年.*文献|右上标|引用.{0,30}(?:标点|句号|方括号)',r['statement']):
            normative.append({**r,'status':'needs_source_applicability_review','reason':'可能包含数量、比例或引用规范，尚未自动升级为要求'})
    return {'schema':'rules.health.v1','package_id':package['id'] if package else None,'package_version':package['version'] if package else None,
        'record_counts':dict(Counter(r['state'] for r in states)),'retired_count':len(retired),'published_rule_count':len(rows),'application_preview':matrix,
        'routing':semantic,'conditional_norms':normative[:100],'conditional_norm_count':len(normative),
        'human_rebase':db.setting('rule_rebuild_overlays:'+pid,{}),'coverage_statement':'页已读、规则已分类、采用已裁决和正文已满足分别记录；候选与参考数量不计为符合',
        'model_calls':0,'preview_is_actual_model_delivery':False,'semantic_adapter_version':next((r.get('semantics',{}).get('schema') for r in rows if r.get('semantics')),'rules.legacy.safe.v1')}

@router.post('/projects/{pid}/rules/application-plan')
def application_plan(pid,body:dict):
    project,package=current(pid)
    if not package:raise HTTPException(409,'请先发布规则包')
    sid=body.get('section_id');section=security.require_section(sid)
    if section['project_id']!=pid:raise HTTPException(404,'章节不属于当前项目')
    operation=body.get('operation','generate');stage=body.get('stage','compose')
    if operation not in OPERATIONS or stage not in STAGES:raise HTTPException(422,'规则操作或阶段无效')
    kind=body.get('document_kind','graduation_thesis')
    if kind not in __import__('app.rule_document_profiles',fromlist=['KINDS']).KINDS:raise HTTPException(422,'文档用途无效')
    from .rule_application_plan import build
    return build(package,section,operation,stage=stage,document_kind=kind,output_profile=body.get('output_profile'),strict_sources=False)

@router.put('/rules/{rid}/semantics')
@db.atomic
def save_semantics(rid,body:dict):
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not rule:raise HTTPException(404,'规则不存在')
    security.require_project(rule['project_id'])
    from .rule_lifecycle import check_edit
    check_edit(rule,body)
    allowed={'edit_revision','expected_revision','document_kind','stages','target','chapter_kinds','operations','aggregation','reason','context_bindings'}
    if set(body)-allowed:raise HTTPException(422,'未知规则语义字段')
    reason=body.get('reason','')
    if not isinstance(reason,str) or not 8<=len(reason.strip())<=1200:raise HTTPException(422,'请填写至少8字的原文适用裁决依据')
    if body.get('document_kind','graduation_thesis') not in __import__('app.rule_document_profiles',fromlist=['KINDS']).KINDS:raise HTTPException(422,'文档用途无效')
    for key,choices in (('stages',STAGES),('operations',OPERATIONS),('chapter_kinds',LABELS)):
        value=body.get(key)
        if value is not None and (not isinstance(value,list) or not value or any(v not in choices for v in value)):raise HTTPException(422,'规则语义范围无效：'+key)
    if 'aggregation' in body and body['aggregation'] not in {'document','each_section','each_object'}:raise HTTPException(422,'计数范围无效')
    targets={'section','document','document_layout','figure_layout','table_layout','table_note','keywords','research_process','project_or_title','proposal','paragraph','reference','search_keywords','heading_numbering','keyword_label','keyword_terms','table_caption','continued_table'}
    if 'target' in body and body['target'] not in targets:raise HTTPException(422,'规则对象无效')
    value={k:v for k,v in body.items() if k not in {'edit_revision','expected_revision'}}
    if 'context_bindings' in value:
        from .rule_source_management import validate_context_bindings
        value['context_bindings']=validate_context_bindings(rule,value['context_bindings'])
    value.update(basis_revision=semantic_basis_revision(rule),basis_source_context_hash=source_contexts(rule['project_id'],[rule]).get(rule.get('source_id'),{}).get('context_hash'),reviewed_at=db.now(),decision_origin='human_source_review')
    db.set_setting('rule_semantic_override:'+rule['project_id']+':'+rid,value)
    from .rule_lifecycle import record_human
    record_human(rule,rule)
    db.audit(rule['project_id'],'rule_semantic_adoption',{'rule_id':rid,'decision':value})
    return {'saved':True,'requires_republish':True,'decision':value}

@router.get('/projects/{pid}/rules/migration-preview')
def migration_preview(pid):
    from .rule_migration import preview
    return preview(pid)

@router.post('/projects/{pid}/rules/apply-migration')
def apply_migration(pid,body:dict):
    from .rule_migration import apply
    return apply(pid,body.get('expected_hash'))

@router.post('/projects/{pid}/rules/restore-migration')
def restore_migration(pid,body:dict):
    security.require_project(pid)
    from .rule_migration import restore
    return restore(pid,body.get('plan_hash'))


@router.put('/rules/{rid}/authority')
@db.atomic
def save_authority(rid,body:dict):
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not rule or not rule.get('source_id'):raise HTTPException(422,'原文权威设置需要绑定当前规则来源')
    security.require_project(rule['project_id'])
    from .rule_lifecycle import check_edit
    check_edit(rule,body)
    if body.get('authority') not in {'binding','course','reference'} or not isinstance(body.get('reason'),str) or len(body['reason'].strip())<8:raise HTTPException(422,'请选择来源性质并填写至少8字的原件适用依据')
    source=db.one('SELECT * FROM sources WHERE id=?',(rule['source_id'],))
    from .rule_semantics import digest
    settings=db.setting('rule_source_authority:'+rule['project_id'],{})
    value={'authority':body['authority'],'reason':body['reason'].strip(),'reviewed_at':db.now(),'origin':'human_source_adoption','source_id':source['id'],'rule_id':rid,'file_id':source['file_id'],'page_id':source.get('page_id'),'statement':rule['statement']}
    settings['rule:'+rid]=value;settings['rule-anchor:'+digest([source['file_id'],source.get('page_id'),rule['statement']])]=value
    db.set_setting('rule_source_authority:'+rule['project_id'],settings)
    # An authority change is not a fresh semantic review or a human confirmation.
    affected=db.rows("SELECT * FROM rules WHERE project_id=? AND source_id=? AND statement=? AND state IN ('confirmed','machine_verified','reference_only')",(rule['project_id'],source['id'],rule['statement']))
    for row in affected:
        db.execute("UPDATE rules SET state='candidate' WHERE id=?",(row['id'],))
        db.execute('UPDATE rule_decisions SET restored=1 WHERE rule_id=?',(row['id'],))
    db.audit(rule['project_id'],'rule_source_authority_adopted',{'rule_id':rid,'decision':value,'affected_rule_ids':[r['id'] for r in affected]})
    return {'saved':True,'requires_republish':True,'requires_rule_review':True,'decision':value}


@router.post('/rules/{rid}/rebase')
@db.atomic
def resolve_rebase(rid,body:dict):
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not rule:raise HTTPException(404,'规则不存在')
    security.require_project(rule['project_id'])
    from .rule_lifecycle import check_edit,record_human
    check_edit(rule,body)
    if body.get('action') not in {'retain_as_author','replace_source','reject'} or not isinstance(body.get('reason'),str) or len(body['reason'].strip())<8:raise HTTPException(422,'请选择裁决方式并填写至少8字的差异依据')
    if body['action']=='replace_source':
        source=db.one('SELECT s.* FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=? AND f.active=1 AND f.status=?',(body.get('source_id'),rule['project_id'],'ready'))
        if not source or body.get('original_compared') is not True or ''.join(rule['statement'].split()) not in ''.join(source['text'].split()):raise HTTPException(422,'需要核对新原件，规则原句须可定位到所选来源')
        db.execute("UPDATE rules SET source_id=?,state='confirmed',decision_note=? WHERE id=?",(source['id'],body['reason'],rid))
    elif body['action']=='retain_as_author':db.execute("UPDATE rules SET source_id=NULL,state='confirmed',decision_note=? WHERE id=?",('人工差异裁决：作为用户新增要求保留；'+body['reason'],rid))
    else:db.execute("UPDATE rules SET state='rejected',decision_note=? WHERE id=?",(body['reason'],rid))
    state=db.setting('rule_rebuild_overlays:'+rule['project_id'],{})
    state['unresolved']=[r for r in state.get('unresolved',[]) if r['rule_id']!=rid]
    db.set_setting('rule_rebuild_overlays:'+rule['project_id'],state)
    after=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    decision=db.setting('rule_semantic_override:'+rule['project_id']+':'+rid)
    if decision and decision.get('basis_revision')==semantic_basis_revision(rule):
        decision={**decision,'basis_revision':semantic_basis_revision(after),'basis_source_context_hash':source_contexts(rule['project_id'],[after]).get(after.get('source_id'),{}).get('context_hash'),'reviewed_at':db.now(),'rebase_reason':body['reason']}
        db.set_setting('rule_semantic_override:'+rule['project_id']+':'+rid,decision)
    record_human(rule,after)
    db.audit(rule['project_id'],'rule_human_rebase_resolved',{'before':rule,'after':after,'action':body['action'],'reason':body['reason'],'original_compared':body.get('original_compared',False)})
    return {'saved':True,'requires_republish':True,'rule':after}


@router.post('/rules/{rid}/reset-semantics')
@db.atomic
def reset_semantics(rid,body:dict):
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not rule:raise HTTPException(404,'规则不存在')
    security.require_project(rule['project_id'])
    from .rule_lifecycle import check_edit
    check_edit(rule,body)
    previous=db.setting('rule_semantic_override:'+rule['project_id']+':'+rid)
    db.execute('DELETE FROM settings WHERE key=?',('rule_semantic_override:'+rule['project_id']+':'+rid,))
    db.audit(rule['project_id'],'rule_semantic_adoption_withdrawn',{'rule_id':rid,'previous':previous,'reason':'用户明确撤回派生适用裁决，使用当前规则字段'})
    return {'saved':True,'requires_republish':True}


@router.get('/rules/{rid}/rebase-candidates')
def rebase_candidates(rid):
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not rule or not rule.get('source_id'):raise HTTPException(404,'规则原文不存在')
    security.require_project(rule['project_id'])
    original=db.one('SELECT file_id,page_id FROM sources WHERE id=?',(rule['source_id'],))
    rows=db.rows("SELECT s.id,s.text,s.method,p.page_number FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id WHERE s.file_id=? AND s.page_id IS ? AND f.active=1 AND f.status='ready' ORDER BY s.rowid DESC LIMIT 100",(original['file_id'],original['page_id']))
    return {'items':[{'id':r['id'],'preview':r['text'][:180],'label':'第'+str(r.get('page_number') or '?')+'页 · '+r['method']} for r in rows],'automatic_adoption':False}


@router.get('/projects/{pid}/rule-packages/{package_id}/source-context/{source_id}')
def frozen_source_context(pid,package_id,source_id):
    security.require_project(pid)
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(package_id,pid))
    if not package:raise HTTPException(404,'规则包不存在')
    refs=[r.get('source_context_ref') for r in db.loads(package['rules'],[]) if r.get('source_id')==source_id and r.get('source_context_ref')]
    if not refs:raise HTTPException(404,'旧包未保存此原文语境快照，请查看历史来源和原件')
    snapshot=db.loads(security.safe_object(refs[0]['blob']).read_text(encoding='utf-8'),{})
    if snapshot.get('project_id')!=pid:raise HTTPException(409,'原文快照归属不一致')
    return {'package_id':package_id,'source':snapshot['sources'].get(source_id),'scope':'historical_frozen_source_context_not_permission_to_execute','current_source_check_required':True}
