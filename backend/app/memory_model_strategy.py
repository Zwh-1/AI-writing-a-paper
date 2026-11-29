"""Route-specific human replay assessments; no model or authority upgrades."""
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException
from . import db,security
from .memory_store import digest

VERSION='memory.model-strategy.v2'
METRICS=('reads_handles','preserves_conditions','recognizes_missing_evidence')


def route(cfg):
    from . import provider
    import hashlib
    scope=provider._REQUEST.get() or {}
    credential=cfg.get('credential_hash') or (hashlib.sha256(str(scope.get('key') or '').encode()).hexdigest() if scope.get('key') else None)
    return {**{key:cfg.get(key) for key in ('base_url','model','protocol','temperature','top_p','seed','thinking_enabled','reasoning_effort')},'credential_hash':credential}


def snapshot(pid):
    security.require_project(pid)
    return list(db.setting('memory_model_assessments:'+pid,{}).values())


@db.atomic
def assess(pid,body):
    security.require_project(pid)
    if set(body)-{'observations','note','confirm','expected_revision'} or body.get('confirm') is not True:
        raise HTTPException(422,'请明确确认固定回放集的人工观察范围')
    observations=body.get('observations');note=body.get('note')
    if not isinstance(observations,list) or not 1<=len(observations)<=20 or not isinstance(note,str) or not note.strip() or len(note)>2000:
        raise HTTPException(422,'须提供1至20条回放观察和核对说明')
    identities=[];runs=[];seen=set()
    from .provider_identity import effective
    for item in observations:
        if not isinstance(item,dict) or set(item)!={'run_id',*METRICS} or any(type(item[key]) is not bool for key in METRICS):
            raise HTTPException(422,'每条观察须提供运行编号和三个明确布尔指标')
        rid=item['run_id']
        if not isinstance(rid,str) or rid in seen:raise HTTPException(422,'回放运行编号不可重复')
        seen.add(rid)
        run=db.one('SELECT * FROM generation_runs WHERE project_id=? AND id=?',(pid,rid))
        if not run or run['status']!='completed':raise HTTPException(409,'只接受本项目已完成且响应保留的运行')
        output=db.loads(run['manifest'],{}).get('output_blob')
        if not output:raise HTTPException(409,'运行没有保留原始响应，无法检查模型读取能力')
        security.read_blob(output)
        identity=effective(run)
        if not identity['actual_known']:raise HTTPException(409,'实际模型路由身份未知，不能继承能力评估')
        deliveries=db.rows("SELECT detail_json FROM memory_usage_events WHERE project_id=? AND task_id=? AND event_kind='delivered' AND json_extract(detail_json,'$.run_id')=?",(pid,run['task_id'],rid))
        valid=[]
        for delivery in deliveries:
            detail=db.loads(delivery['detail_json'],{})
            bundle=db.one("SELECT id FROM context_bundles WHERE id=? AND task_id=? AND wire_hash=? AND state IN ('sent','returned')",(detail.get('bundle_id'),run['task_id'],detail.get('wire_hash')))
            attempt=db.one('SELECT a.id FROM provider_attempts a JOIN request_intent_runs r ON r.intent_id=a.intent_id WHERE a.id=? AND r.generation_run_id=?',(detail.get('attempt_id'),rid))
            if bundle and attempt:valid.append(detail)
        if not valid:raise HTTPException(409,'评估须绑定此运行的实际请求、发送快照与记忆交付回执')
        if item['reads_handles'] and not any(detail.get('payload_hash') for detail in valid):raise HTTPException(409,'主动读取观察须有实际工具读取内容进入此运行的回执')
        from .provider_identity import config_for
        identities.append(route(config_for(run)))
        runs.append({'run_id':rid,'model':run['model'],'protocol':run['protocol'],
            'response_hash':digest([run.get('text'),db.loads(run['manifest'],{}).get('output_blob')])})
    if any(value!=identities[0] for value in identities):raise HTTPException(422,'不同实际路由须分别核对')
    key=digest(identities[0]);saved=db.setting('memory_model_assessments:'+pid,{})
    previous=saved.get(key,{})
    if body.get('expected_revision',0)!=previous.get('revision',0):raise HTTPException(409,'路由评估已变化，请重新读取')
    if len(saved)>=64 and key not in saved:raise HTTPException(422,'单项目最多保存64个模型路由评估')
    from .memory_learning import redact
    value={'schema':VERSION,'route':identities[0],'route_hash':key,'revision':previous.get('revision',0)+1,
        'observations':observations,'replay_set_hash':digest(sorted(runs,key=lambda x:x['run_id'])),
        'method':'explicit_author_replay_observation','note':redact(note),'checked_at':db.now(),
        'review_after':(datetime.now(timezone.utc)+timedelta(days=30)).isoformat(),
        'strategy':'flexible_candidates' if all(all(item[name] for name in METRICS) for item in observations) else 'explicit_read_and_verify',
        'fact_support_granted':False,'performance_claim':'not_established'}
    saved[key]=value;db.set_setting('memory_model_assessments:'+pid,saved)
    from . import memory_store,memory_learning
    db.execute('INSERT INTO memory_events VALUES(?,?,?,?,?,?,?,?,?,?)',(memory_store.watermark(pid)+1,db.uid(),pid,None,0,'model_assessment','local_author',db.uid(),db.dumps({'route_hash':key,'revision':value['revision']}),db.now()))
    memory_learning.dirty(pid);db.audit(pid,'memory_model_route_assessed',{'route_hash':key,'revision':value['revision']})
    return value


def guidance(task,cfg):
    from .ai_runtime.policy import frozen
    snap=frozen(task).get('memory') or {}
    if not snap.get('learning_protocol') or not snap.get('policy',{}).get('enabled'):return None
    key=digest(route(cfg));assessment=next((item for item in snap.get('learning_model_assessments',[]) if item['route_hash']==key and item.get('schema')==VERSION),None)
    strategy='explicit_read_and_verify';reason='unassessed_or_changed_route'
    if assessment:
        try:current=datetime.fromisoformat(assessment['review_after'])>datetime.now(timezone.utc)
        except (ValueError,KeyError):current=False
        if current:strategy=assessment['strategy'];reason='frozen_route_replay_assessment'
        else:reason='assessment_review_due'
    instruction=('先根据当前任务检索相关记忆；目录或节选只供定位，使用前读取完整条目、条件和必要原始来源。对照本次结果检查前提，缺失依据保持未知。'
        if strategy=='explicit_read_and_verify' else
        '可按任务提出更灵活的候选经验；仍须读取实际相关条目与原始来源，保留条件和未知范围，不能自行验证或发布。')
    return {'schema':VERSION,'strategy':strategy,'reason':reason,'route_hash':key,
        'assessment_revision':assessment['revision'] if assessment else None,'instruction':instruction,
        'authority':'guidance_only_no_permission_or_fact_support'}


def preview(pid,run_id):
    security.require_project(pid)
    run=db.one('SELECT * FROM generation_runs WHERE id=? AND project_id=?',(run_id,pid))
    if not run:raise HTTPException(404,'运行不属于项目')
    from .provider_identity import effective
    identity=effective(run)
    if not identity['actual_known']:raise HTTPException(409,'实际模型路由身份未知')
    value=route(__import__('app.provider_identity',fromlist=['config_for']).config_for(run));key=digest(value)
    saved=next((item for item in snapshot(pid) if item['route_hash']==key and item.get('schema')==VERSION),None)
    return {'route':value,'run_id':run_id,'assessment':saved,'expected_revision':saved['revision'] if saved else 0}
