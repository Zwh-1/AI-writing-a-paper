"""Literal fallback guidance and host reads from the task's frozen skill files."""
from collections import defaultdict
from copy import deepcopy
from . import db
from .rule_semantics import digest

def deterministic_summary(rules,details):
    groups=defaultdict(list)
    for rule in rules:groups[rule['scope']].append(rule)
    chunks=[]
    for scope,rows in sorted(groups.items()):
        for start in range(0,len(rows),12):
            batch=rows[start:start+12]
            chunks.append({'scope':scope,'rule_ids':[r['id'] for r in batch],
                'guidance':[{'text':r['statement'],'rule_ids':[r['id']],'validation_method':'literal_original','modality':r['modality']} for r in batch],
                'checks':[]})
    return {'schema':'rule-literal-guide.v1','package_id':details.get('package_id'),'package_version':details.get('package_version'),
        'model':'host_deterministic_no_model_call','created_at':None,'rule_count':len(rules),'chunks':chunks,'kind':'literal_source_guide','human_review':'not_implied'}

def prepare(task,snapshot,manifest,budget):
    entry=next((r for r in snapshot['catalogue'] if r['id']=='project-thesis-rules'),None)
    sid=manifest.get('section_id') or db.loads(task.get('payload'),{}).get('section_id')
    if not entry or not sid or budget<300:return '',None
    section=db.one('SELECT * FROM sections WHERE id=? AND project_id=?',(sid,task['project_id']))
    if not section:return '',None
    identity=(manifest.get('rule_application_plan') or {}).get('package_id') or entry.get('project_bundle',{}).get('package_id')
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(identity,task['project_id'])) if identity else None
    if not package:return '',None
    from .rule_application_plan import build
    from .rule_registry import parts
    operation=manifest.get('operation') or db.loads(task.get('payload'),{}).get('operation') or ('translate' if section['kind']=='abstract_en' else 'generate')
    stage='review' if 'review' in str(manifest.get('writing_stage') or manifest.get('stage','')) else 'compose'
    plan=build(package,section,operation,stage=stage)
    allowed_rows={r['id']:r for r in plan['applicable']};allowed=set(allowed_rows);scopes={'global',*[p['kind'] for p in parts(section)]}
    from .skill_runtime import load
    paths=[r['path'] for r in entry.get('resources',[]) if r['path'].endswith('.json') and any(r['path'].startswith('references/'+prefix+'/'+scope+'-') for scope in scopes for prefix in ('writing-guide','effective'))]
    paths.sort(key=lambda p:(0 if '/writing-guide/' in p else 1,0 if '/global-' in p else 1,p))
    selected=[];reads=[];covered=set();used=0
    for path in paths:
        try:resource=load(snapshot,entry['id'],path)
        except __import__('fastapi').HTTPException as error:
            if error.status_code not in (403,409):raise
            reads.append({'path':path,'delivery':'not_delivered','reason':'来源或权限已变化；本次仅使用已通过独立检查的规则应用计划'})
            continue
        data=db.loads(resource['text'],{})
        items=data.get('items',[])
        loaded=[]
        for item in items:
            ids=set(item.get('rule_ids') or [item.get('rule_id') or item.get('id')])
            if not ids or not ids<=allowed or ids<=covered:continue
            literal=item.get('text') or item.get('statement')
            if not literal:continue
            if any(allowed_rows[identity].get('semantics',{}).get('example_boundary') for identity in ids):literal='\n'.join(allowed_rows[identity]['statement'] for identity in sorted(ids))
            text=db.dumps({'rule_ids':sorted(ids),'text':literal,'scope':item.get('scope'),'modality':item.get('modality') or item.get('modalities'),'conditions':item.get('conditions',{}),'origin':'frozen_skill_resource_not_current_project_evidence'})
            size=len((text+'\n').encode())
            if used+size+250>budget:continue
            selected.append(text);loaded.append({'rule_ids':sorted(ids),'selected_record_hash':digest(item)});covered.update(ids);used+=size
        if loaded:reads.append({'path':path,'hash':resource['content_hash'],'delivery':'host_selected_literal_records','records':loaded})
    if not selected:return '',{'status':'deferred','reason':'guide_budget','application_plan_hash':plan['hash'],'deferred_rule_ids':sorted(allowed)}
    block='\n\n本章冻结规则导读（宿主已实际读取；以原规则的对象、条件和强弱为准，示例不证明本项目事实）：\n'+'\n'.join(selected)
    return block,{'status':'loaded','skill_id':entry['id'],'version':entry['version'],'resources':reads,'application_plan_hash':plan['hash'],
        'covered_rule_ids':sorted(covered),'deferred_rule_ids':sorted(allowed-covered),'input_bytes':len(block.encode()),'block_hash':digest(block)}
