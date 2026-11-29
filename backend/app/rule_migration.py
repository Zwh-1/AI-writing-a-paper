"""Reversible semantic publication; never edits an immutable historical package."""
from copy import deepcopy
from . import db,security
from .rule_semantics import source_contexts,compile_rule,decoded,digest
from .rule_registry import canonical
from fastapi import HTTPException

def legacy_default_candidate(pid,row,source,project):
    from .rule_registry import OPERATIONS,LABELS
    if row.get('state')!='machine_verified' or not source:return False
    if set(decoded(row.get('operations'),[]))!=set(OPERATIONS)-{'polish'}:return False
    if decoded(source.get('locator'),{}).get('kind')!='document_rule_context' or '按完整原件重新生成' not in row.get('decision_note',''):return False
    sem=compile_rule(row,source)
    if sem['kind']!='constraint' or 'compose' not in sem['stages'] or sem['document_kind']!='graduation_thesis':return False
    origin=decoded(source.get('locator'),{}).get('extraction_origin')
    if origin in {'windows_ocr','unverified_image_transcript','visual_transcription'}:return False
    edited=db.one("SELECT 1 AS found FROM audit WHERE project_id=? AND action IN ('edit_rule','rule_execution_changed') AND (json_extract(detail,'$.id')=? OR json_extract(detail,'$.rule_id')=?) AND json_type(detail,'$.changes.operations') IS NOT NULL LIMIT 1",(pid,row['id'],row['id']))
    if edited:return False
    from .rule_conditions import state
    cond=decoded(row.get('conditions'),{})
    return any(state(cond,{'paper_type':project['paper_type'],'section_kind':kind,'language':'en' if kind=='abstract_en' else 'zh','operation':'polish','document_kind':'graduation_thesis','pipeline_stage':'compose','target_component':sem['target'],'output_profile':'docx'}) is True for kind in LABELS if kind!='global')

@db.atomic
def migrate_default_operations(pid,allowed_rule_ids=None):
    from . import ai_autopilot as auto,rule_governance
    from .rule_generations import visible
    rows=visible(pid,db.rows("SELECT r.*,rc.expression AS condition_expression FROM rules r LEFT JOIN rule_conditions rc ON rc.rule_id=r.id WHERE r.project_id=? AND r.state='machine_verified'",(pid,)))
    sources=source_contexts(pid,rows);project=security.require_project(pid);updates=[]
    for item in rows:
        if allowed_rule_ids is not None and item['id'] not in allowed_rule_ids:continue
        condition=item.pop('condition_expression',None);rule=deepcopy(item);rule['conditions']=db.loads(condition,{})
        if not legacy_default_candidate(pid,rule,sources.get(rule.get('source_id')),project):continue
        if not rule_governance.machine_valid(item):continue
        before=db.one('SELECT * FROM rules WHERE id=?',(item['id'],))
        operations=[*decoded(before['operations'],[]),'polish']
        db.execute('UPDATE rules SET operations=? WHERE id=?',(db.dumps(operations),before['id']))
        after=db.one('SELECT * FROM rules WHERE id=?',(before['id'],));source=auto.rule_source(after)
        rule_governance.record(pid,before,after,source,'machine_verified',['旧自动重建SQL操作默认值兼容迁移；原句、范围、强弱和条件不变；润色仅保留已有内容或报告问题，不是重新模型审核'])
        receipt=auto.receipt(pid,'rule',after['id'])
        auto.save_receipt(pid,'rule',after['id'],{**receipt,'fingerprint':auto.rule_fingerprint(after,source),
            'completed':receipt.get('completed',True),'ai_covered':receipt.get('ai_covered',False),'state':receipt.get('state','completed'),
            'decision_method':receipt.get('decision_method','host_default_operation_compatibility'),'basis_migration':'legacy_generated_operation_default','semantic_rejudgement':False})
        updates.append({'rule_id':after['id'],'before':decoded(before['operations'],[]),'after':operations})
    if updates:db.audit(pid,'rule_default_operations_migrated',{'updates':updates,'model_calls':0,'explicit_operation_edits_excluded':True})
    return updates

def preview(pid):
    project=security.require_project(pid)
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(project.get('rule_package_id'),pid)) if project.get('rule_package_id') else None
    rows=db.loads(package['rules'],[]) if package else []
    sources=source_contexts(pid,rows);changes=[]
    for row in rows:
        sem=compile_rule(row,sources.get(row.get('source_id')),force=True);old_ops=decoded(row.get('operations'),[])
        restore_polish=legacy_default_candidate(pid,row,sources.get(row.get('source_id')),project)
        if restore_polish:sem={**sem,'operations':[*old_ops,'polish']}
        reasons=[]
        if sem['document_kind']!='graduation_thesis':reasons.append('文档用途：'+sem['document_kind'])
        if 'compose' not in sem['stages']:reasons.append('阶段：'+','.join(sem['stages']))
        if sem['chapter_kinds'] and sem['chapter_kinds']!=[canonical(row['scope'])]:reasons.append('章节归属：'+','.join(sem['chapter_kinds']))
        if sem['operations']!=old_ops:reasons.append('恢复已确认由重建旧默认值遗漏的润色操作；仅保留已有内容或报告')
        if sem['category']!=row.get('category'):reasons.append('对象通道：'+sem['category'])
        if sem.get('requires_source_review'):reasons.append('原文对象/上下文待复核')
        if sem.get('compiled_check'):reasons.append('编译明确的确定性约束')
        changes.append({'rule_id':row['id'],'statement':row['statement'],'before':{'scope':row['scope'],'operations':old_ops,'category':row.get('category'),**{k:row.get('semantics',{}).get(k) for k in ('schema','document_kind','stages','target','chapter_kinds','aggregation')}},'after':{k:sem[k] for k in ('document_kind','stages','target','chapter_kinds','operations','category','aggregation')},'reasons':reasons,'source_context_hash':sources.get(row.get('source_id'),{}).get('context_hash'),'raw_statement_preserved':True})
    live_rows=db.rows('SELECT r.*,rc.expression AS condition_expression FROM rules r LEFT JOIN rule_conditions rc ON rc.rule_id=r.id WHERE r.project_id=? ORDER BY r.id',(pid,))
    live_hash=digest(live_rows)
    result={'live_rule_hash':live_hash,'schema':'rules.migration.v1','project_id':pid,'previous_package_id':package['id'] if package else None,'previous_package_version':package['version'] if package else None,'changes':changes,'raw_rule_count':len(rows),'raw_statements_preserved':True,'operation_defaults_require_provenance':True,'changed_routing_count':sum(bool(c['reasons']) for c in changes),'source_contexts':{k:v['context_hash'] for k,v in sources.items()}}
    result['hash']=digest(result);return result

@db.atomic
def upgrade_receipts(pid):
    from . import ai_autopilot as auto,rule_governance
    from .rule_generations import visible
    changed=[];policy=rule_governance.source_policy(pid)
    rows=visible(pid,db.rows("SELECT * FROM rules WHERE project_id=? AND state='machine_verified'",(pid,)))
    for rule in rows:
        receipt=auto.receipt(pid,'rule',rule['id'])
        if not receipt.get('fingerprint') or receipt.get('signature_version')=='rule.source_context.v2':continue
        source=auto.rule_source(rule)
        condition=db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(rule['id'],))
        if not source or receipt['fingerprint']!=auto.legacy_rule_signature(rule,source,condition,policy):continue
        original=deepcopy(receipt)
        current={**receipt,'fingerprint':auto.rule_signature(rule,source,condition,policy),'signature_version':'rule.source_context.v2','basis_migration':'legacy_decision_preserved_current_context_stamped_not_rejudged'}
        auto.save_receipt(pid,'rule',rule['id'],current)
        changed.append({'rule_id':rule['id'],'before':original,'after_fingerprint':current['fingerprint']})
    if changed:db.audit(pid,'rule_context_signature_migration',{'schema':'rule.source_context.v2','items':changed,'model_calls':0,'semantic_rejudgement':False})
    return changed

@db.atomic
def apply(pid,expected_hash,*,publish=True):
    plan=preview(pid)
    if plan['hash']!=expected_hash:raise HTTPException(409,'规则或原件已变化，请重新读取迁移差异')
    upgrade_receipts(pid)
    operation_ids={c['rule_id'] for c in plan['changes'] if 'polish' not in c['before']['operations'] and 'polish' in c['after']['operations']}
    operation_updates=migrate_default_operations(pid,operation_ids)
    from . import rules
    previous=plan['previous_package_id']
    result={'plan_hash':plan['hash'],'previous_package_id':previous,'previous_adapter_version':next((r.get('semantics',{}).get('schema') for r in db.loads(db.one('SELECT rules FROM rule_packages WHERE id=?',(previous,))['rules'],[]) if r.get('semantics')), 'rules.legacy.safe.v1') if previous else None,'raw_rule_count':plan['raw_rule_count'],'raw_rules_edited':bool(operation_updates),'operation_updates':operation_updates,'raw_statements_edited':False,'created_at':db.now()}
    if publish:
        from .rule_workspace import diagnostics
        from .rule_pipeline import publish_if_changed
        result['package']=publish_if_changed(pid,diagnostics(pid))
    db.set_setting('rule_migration:'+pid+':'+plan['hash'],{'plan':plan,'result':result})
    db.audit(pid,'rule_semantics_migration',result)
    return result

@db.atomic
def restore(pid,plan_hash):
    record=db.setting('rule_migration:'+pid+':'+plan_hash)
    if not record:raise HTTPException(404,'迁移记录不存在')
    result=record['result'];project=security.require_project(pid)
    if project.get('rule_package_id')!=result.get('package',{}).get('id'):raise HTTPException(409,'生效规则包已再次变化，不能覆盖后续发布')
    old=result.get('previous_package_id')
    if old and not db.one('SELECT id FROM rule_packages WHERE id=? AND project_id=?',(old,pid)):raise HTTPException(409,'原包不存在')
    db.execute('UPDATE projects SET rule_package_id=?,updated_at=? WHERE id=?',(old,db.now(),pid))
    from .writing_agent.impact import changed
    changed(pid,'rule_package',old or '', '已回退规则生效指针，历史与新版本均保留')
    db.audit(pid,'rule_semantics_migration_restored',{'plan_hash':plan_hash,'package_id':old})
    return {'package_id':old,'adapter_version':result.get('previous_adapter_version'),'history_preserved':True,'current_safety_gates_retained':True}
