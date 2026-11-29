"""Independent rule gate; another review cannot waive a known hard failure."""
from fastapi import HTTPException
from . import db,documents
from .rule_semantics import digest

def model_receipts(frozen):
    satisfied=set()
    for sid,revision in frozen.get('revisions',{}).items():
        if not revision.get('task_id'):continue
        task=db.one('SELECT result FROM tasks WHERE id=? AND project_id=?',(revision['task_id'],frozen['project']['id']))
        result=db.loads(task['result'],{}) if task else {}
        candidates=result.get('sections',[]) if isinstance(result,dict) else []
        if result.get('section_id'):candidates=[result,*candidates]
        for candidate in candidates:
            if candidate.get('section_id')!=sid:continue
            meta=candidate.get('manifest') or {}
            if meta.get('rule_package_id')!=frozen['project'].get('rule_package_id'):continue
            document=candidate.get('document')
            if not document or documents.plain(document)!=revision.get('text',''):continue
            quality=candidate.get('writing_quality') or {}
            for row in quality.get('discourse',{}).get('rule_reviews',[]):
                if row.get('status') in {'satisfied','not_applicable'} and row.get('reason') and row.get('validation_contract')=='rules.review.evidence.v2':
                    satisfied.add((row['rule_id'],sid))
    return satisfied

def preflight(frozen,strict=False):
    package=frozen.get('package');rules={r['id']:r for r in (db.loads(package['rules'],[]) if package else [])}
    supplied=model_receipts(frozen);fail=[];unknown=[];deferred=[]
    for f in frozen.get('findings',[]):
        rule=rules.get(f.get('rule_id'))
        if not rule or rule.get('modality')!='mandatory':continue
        if f['result']=='fail':fail.append(f)
        elif f['result']=='unknown':
            if rule.get('category')=='format' or rule.get('checker')=='rendered_page_min' or (rule.get('semantics') or {}).get('compiled_check',{}).get('checker')=='rendered_page_min':deferred.append({'rule_id':rule['id'],'reason':'在最终文档中检查实际属性'})
            elif (rule['id'],f.get('section_id')) not in supplied:unknown.append(f)
    report={'schema':'rules.compliance.v1','package_id':package['id'] if package else None,'violations':fail,'unknown':unknown,'deferred_to_final_artifact':deferred,'complete':not fail and not unknown,'scope':'current_snapshot_applicable_mandatory_rules'}
    report['hash']=digest(report)
    if strict and (fail or unknown):raise HTTPException(409,{'code':'RULE_COMPLIANCE_BLOCKED','message':'当前版本仍有强制规则失败或缺少有效核对依据','report':report})
    return report

def output_capabilities(format_,formatting,package=None):
    components=formatting.get('components',{})
    if format_=='docx':supported=set(components)-{'table_continuation','figure_policy'};state='requires_final_ooxml_and_render_check'
    elif format_=='latex':supported={'body','heading_1','heading_2','heading_3','table_body'};state='source_generated_not_compiled'
    elif format_=='markdown':supported=set();state='semantic_export_layout_not_applicable'
    else:supported=set();state='separate_output_profile'
    items=[{'component':name,'status':'requires_rendered_boundary' if format_=='docx' and name in {'table_continuation','figure_policy'} else 'supported' if name in supported else 'not_applicable' if format_=='markdown' else 'unsupported','rule_ids':list(dict.fromkeys(formatting.get('component_sources',{}).get(name,{}).values()))} for name in components]
    manual=[{**r,'status':'unknown','reason':'未能确定编译为输出属性，需按原文核对'} for r in formatting.get('manual_rules',[])]
    return {'format':format_,'status':state,'components':items,'manual':manual,'compiled':False if format_=='latex' else None,'package_id':package.get('id') if package else None}
