"""Register an explicitly local, unverified pending draft for the native pipeline."""
import hashlib
from copy import deepcopy
from fastapi import HTTPException
from . import db,security


def recovery_input(pid,tid,rid,sid):
    run=db.one('SELECT * FROM generation_runs WHERE id=? AND project_id=? AND task_id=?',(rid,pid,tid))
    meta=db.loads((run or {}).get('manifest'),{})
    if (not run or run['status'] not in ('completed_invalid','outcome_unknown','completed')
            or meta.get('section_id')!=sid or meta.get('writing_stage')!='draft'):
        raise HTTPException(409,'本地草稿必须绑定同一待写章节的已发起草稿请求')
    row=db.one('SELECT d.prepared_blob,d.prepared_hash FROM provider_attempt_details d '
        'JOIN provider_attempts a ON a.id=d.attempt_id JOIN request_intent_runs i ON i.intent_id=a.intent_id '
        'WHERE i.generation_run_id=? ORDER BY a.ordinal DESC LIMIT 1',(rid,))
    if not row:raise HTTPException(409,'原草稿请求缺少可校验的完整输入')
    raw=security.safe_object(row['prepared_blob']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=row['prepared_hash']:
        raise HTTPException(409,'原草稿请求输入哈希不一致')
    prepared=db.loads(raw.decode('utf-8'),{})
    users=[m.get('content') for m in prepared.get('body',{}).get('messages',[]) if m.get('role')=='user']
    if len(users)!=1 or not isinstance(users[0],str):raise HTTPException(409,'本地草稿入口仅支持完整文本写作请求')
    from .writing_request import expand_model_context
    context=expand_model_context(db.loads(users[0],{}))
    if context.get('section',{}).get('id')!=sid:raise HTTPException(409,'实际请求章节与待写章节不一致')
    return meta,context


@db.atomic
def register(pid,tid,body):
    from .paper_writing import require_task,paper_hash,validate_request,checkpoint
    from .writing_agent.common import blob,digest
    from .writing_flow import _cached_input_manifest,_unit_quality_problem
    from .tasks import candidate_for_context
    task=require_task(pid,tid);output=db.loads(task.get('result'),{});payload=db.loads(task['payload'],{})
    if (task['status'] not in ('failed','cancelled','incomplete','budget_blocked','outcome_unknown')
            or output.get('complete') or output.get('adoption') or output.get('superseded_by_task_id')):
        raise HTTPException(409,'仅当前未完成且未执行的整篇候选可以登记本地待审草稿')
    if body.get('checkpoint_hash')!=paper_hash(output):raise HTTPException(409,'候选检查点已变化')
    if (body.get('acknowledge_local_draft') is not True or not isinstance(body.get('note'),str)
            or not 12<=len(body['note'].strip())<=4000):
        raise HTTPException(422,'请明确本地草稿来源和待核验状态')
    if (db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,))
            or db.one("SELECT id FROM generation_runs WHERE task_id=? AND status IN ('pending','sent') LIMIT 1",(tid,))):
        raise HTTPException(409,'仍有本地任务或请求在执行，未登记草稿')
    completed={s['section_id'] for s in output.get('paper_sections',[])}
    sid=next((s for s in payload.get('generation_order',[]) if s not in completed),None)
    section=next((s for s in payload.get('snapshot',{}).get('sections',[]) if s['id']==sid),None)
    if (not section or body.get('section_id')!=sid or section.get('kind')=='abstract_en'):
        raise HTTPException(409,'只能登记当前待写章节；英文摘要须走原中文版本绑定翻译')
    manifest,context=recovery_input(pid,tid,body.get('source_run_id'),sid)
    candidate,_,problem=candidate_for_context(db.dumps(body.get('candidate')),context)
    if candidate is None:raise HTTPException(422,problem)
    problem=_unit_quality_problem(candidate,int(section.get('target_words') or 1500),[],context)
    if problem:raise HTTPException(422,problem)
    validate_request(task)
    sha=blob(candidate);records=output.get('local_argument_unit_recoveries',{}).get(sid,{})
    if records:
        if set(records)=={'0'} and records['0'].get('candidate_blob')==sha:
            return {'candidate_blob':sha,'idempotent':True,'model_request':False,'review_state':'unverified'}
        raise HTTPException(409,'已有不同的本地草稿记录，未覆盖')
    prior=blob(deepcopy(output))
    records=output.setdefault('local_argument_unit_recoveries',{}).setdefault(sid,{})
    records['0']={'schema':'writing.local_argument_unit.v1','task_id':tid,'section_id':sid,
        'candidate_blob':sha,'unit_index':0,'total':1,'target_words':int(section.get('target_words') or 1500),
        'input_manifest':_cached_input_manifest(manifest),'expected_prefix_hash':digest([]),
        'provenance':{'origin':'codex_recovery_draft','note':body['note'].strip(),
                      'bound_source_request':body['source_run_id'],'previous_candidate_blob':prior},
        'external_api_response':False,'human_review':'pending','semantic_review':'pending','derived_source_run_ids':[]}
    checkpoint(tid,output)
    receipt={'task_id':tid,'section_id':sid,'candidate_blob':sha,'previous_candidate_blob':prior,
        'source_run_id':body['source_run_id'],'model_request':False,'ledgers_changed':False,
        'external_api_response':False,'review_state':'unverified','human_review':'pending',
        'semantic_review':'pending','requires_native_resume':True}
    db.audit(pid,'whole_paper_local_draft_registered',receipt)
    return receipt
