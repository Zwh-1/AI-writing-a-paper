"""Rule transport adapters retain provenance across task engines."""
from . import db
from .rule_registry import LABELS
from .rule_application_plan import build,for_model
from .rule_semantics import source_contexts,source_issue
from fastapi import HTTPException

def stage_rules(pid,package,*,stage='plan',sections=None):
    sections=sections or db.rows("SELECT id,title,kind FROM sections WHERE project_id=? AND state!='archived'",(pid,)) or [{'id':'','kind':kind,'title':''} for kind in LABELS if kind!='global']
    result={}
    project=db.one('SELECT * FROM projects WHERE id=?',(pid,));contexts=source_contexts(pid,db.loads(package['rules'],[]))
    for section in sections:
        plan=build(package,section,'translate' if section['kind']=='abstract_en' else 'generate',stage=stage,_project=project,_sources=contexts)
        for rule in for_model(plan):
            if stage=='plan' and rule.get('category')=='format':continue
            if rule['id'] not in result:result[rule['id']]=rule
            else:
                previous=result[rule['id']]['applies_to']
                previous.extend(part for part in rule.get('applies_to',[]) if part not in previous)
    return list(result.values())

def validate_manifest(pid,manifest):
    package_id=manifest.get('rule_package_id') or manifest.get('rule_application_plan',{}).get('package_id')
    if not package_id:return
    if package_id in db.setting('rule_package_execution_exclusions:'+pid,{}):raise HTTPException(409,'该过渡规则包已标记编译问题，仅保留历史对照，请使用当前生效版本')
    if manifest.get('writing_state',{}).get('rule_package_id') not in (None,package_id):raise HTTPException(409,'实际规则包与写作状态快照不一致，未发送请求')
    if manifest.get('rule_application_plan',{}).get('package_id') not in (None,package_id):raise HTTPException(409,'规则应用计划与实际包版本不一致')
    if manifest.get('writing_state'):
        current=db.one('SELECT rule_package_id FROM projects WHERE id=?',(pid,))
        if not current or current['rule_package_id']!=package_id:raise HTTPException(409,'当前生效规则包已变化，保留旧结果，未发送新请求')
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(package_id,pid))
    if not package:raise HTTPException(409,'请求引用的规则包不存在或不属于当前项目')
    expected=set(manifest.get('loaded_rule_ids') or manifest.get('required_rule_ids') or [])
    rows=db.loads(package['rules'],[])
    if expected and not expected<={r['id'] for r in rows}:raise HTTPException(409,'请求规则编号不属于冻结规则包')
    selected=[r for r in rows if not expected or r['id'] in expected]
    contexts=source_contexts(pid,selected)
    invalid=[{'rule_id':r['id'],'reason':reason} for r in selected if (reason:=source_issue(r,contexts.get(r.get('source_id'))))]
    if invalid:raise HTTPException(409,{'code':'RULE_SOURCE_REVOKED','message':'规则原件、上下文或适用身份已变化，未发送旧要求','items':invalid})
