"""Read-only preparation produces revised candidates; experiments are explicit work."""
from copy import deepcopy
from . import db, security, paper_plans as plans
from .writing_agent.common import fail


def process(task):
    from . import parsers, tasks
    from .writing_agent import evidence
    from .paper_plan_generation import review
    pid=task['project_id'];body=db.loads(task['payload'],{});plan=plans.get(pid,body['plan_revision'])
    content=deepcopy(plan['content']);requirements={r['id']:r for r in content['requirements']}
    selected=set(body.get('preparation_ids') or [p['id'] for p in content['preparations']])
    unknown=selected-{p['id'] for p in content['preparations']}
    if unknown:fail('PLAN_PREPARATION_UNKNOWN','准备项不属于当前方案',preparation_ids=sorted(unknown))
    results=[];changed=False
    for index,prep in enumerate(p for p in content['preparations'] if p['id'] in selected):
        from .task_transitions import assert_current
        assert_current(task)
        result={'preparation_id':prep['id'],'state':'todo','evidence_ids':[],'candidates':[],'message':''}
        if prep['kind'] not in ('locate','read','organize'):
            result['message']='需要按指定环境取得真实产物；本准备操作不执行实验、采集截图或运行脚本。'
        else:
            for rid in prep['requirement_ids']:
                req=requirements[rid]
                if prep['kind']!='locate' and set(req['source_types'])&{'code','test_definition','execution','data','deployment'}:
                    impacted=next((t for t in content['tasks'] if rid in t['evidence_requirement_ids']),None)
                    owner=next((n for n in content['nodes'] if impacted and n['id']==impacted['node_id']),None)
                    collected=[]
                    if owner:
                        from .writing_live import prepare as prepare_live
                        section=security.require_section(owner['section_id'])
                        _,_,observations=prepare_live(pid,section,req['question'],task['id'])
                        collected.extend(observations)
                    if set(req['source_types'])&{'execution','data','deployment'}:
                        collected.extend(evidence.get(pid,r['id'],remote=True) for r in db.rows("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='artifact' AND validity='current' ORDER BY created_at DESC LIMIT 16",(pid,)) if evidence.allowed_remote(pid,r['id']))
                    from .paper_plan_runtime import _source_type
                    for item in collected:
                        if _source_type(item) not in req['source_types']:continue
                        req['evidence_ids']=list(dict.fromkeys([*req['evidence_ids'],item['id']]))
                        result['evidence_ids'].append(item['id']);changed=True
                hits=parsers.search(pid,req['question'],limit=8,remote=True)
                for hit in hits:
                    source_id=hit.get('id') or hit.get('source_id')
                    row=db.one('SELECT s.*,f.role,f.project_id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?',(source_id,pid))
                    if not row:continue
                    result['candidates'].append({'requirement_id':rid,'source_id':source_id,'file_id':row['file_id']})
                    if prep['kind']=='locate':continue
                    kind='literature' if 'literature' in req['source_types'] else 'material_observation'
                    item=evidence.create(pid,{'kind':kind,'origin_type':'source','origin_id':source_id,
                        'locator':{},'conditions':['本项仅完成原文读取，尚需核对语义与适用条件。']})
                    req['evidence_ids']=list(dict.fromkeys([*req['evidence_ids'],item['id']]))
                    result['evidence_ids'].append(item['id']);changed=True
            if result['evidence_ids']:
                result['state']='available';result['message']='已取得原文观察；正在新候选中核对支持性，未原地修改已采用方案。'
            elif result['candidates']:
                result['state']='insufficient';result['message']='已定位候选，尚未完成所需读取与核实。'
            else:
                result['state']='insufficient';result['message']='当前检索范围未找到符合要求的材料，不表示原文或系统不存在该内容。'
        db.execute('INSERT INTO paper_plan_preparation VALUES(?,?,?,?,?,?) ON CONFLICT(plan_revision,preparation_id) DO UPDATE SET state=excluded.state,result=excluded.result,updated_at=excluded.updated_at',
            (pid,plan['id'],prep['id'],result['state'],db.dumps(result),db.now()))
        results.append(result);tasks.event(task['id'],'准备材料：'+prep['title'],10+int(65*(index+1)/max(1,len(selected))))
    if not changed:return {'plan_revision':plan['id'],'preparations':results,'changed':False}
    candidate=plans.create(pid,content,mode=plan['mode'],parent=plan['id'],task_id=task['id'])
    checked=review(task,candidate)
    return {'plan_revision':checked['id'],'source_plan_revision':plan['id'],'preparations':results,'changed':True,'requires_accept':True}
