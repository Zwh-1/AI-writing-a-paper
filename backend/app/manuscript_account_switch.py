"""A bounded, explicit provider switch preserves every original unknown fee hold."""
import hashlib,json
from fastapi import HTTPException
from . import db,security,provider_identity,budget_usage,paper_work_budget
from .writing_agent.common import blob,digest


def target(cfg,credential_hash):
    return {'base_url':provider_identity.base(cfg.get('base_url')),'model':cfg.get('model'),
            'protocol':cfg.get('protocol'),'currency':cfg.get('currency'),'credential_hash':credential_hash}


def signature(run):
    return digest([run['id'],run['task_id'],run['status'],run['cost'],run['reserved'],
                   provider_identity.effective(run)])


def boundary(pid,task,payload):
    from .expense_evidence import _bounded_revision_ancestors
    scopes=[(task['id'],payload)]
    ancestors=_bounded_revision_ancestors(pid,payload.get('revision_source_task_id'),
        payload.get('source_paper_hash'),payload.get('budget_limit'),task['id'])
    if payload.get('revision_source_task_id') and not ancestors:
        raise HTTPException(409,'跨连接继续必须保留有效的同一论文预算链')
    scopes.extend(ancestors)
    root,ids=paper_work_budget.family(pid,{**task,'payload':db.dumps(payload)})
    limit=paper_work_budget.ceiling(pid,root['id'],db.loads(root['payload'],{})['budget_limit'])
    if (budget_usage.charge_tasks(pid,ids)>limit+1e-9
            or budget_usage.charge_tasks(pid,[i for i in ids if i!=task['id']])+payload['budget_limit']>limit+1e-9):
        raise HTTPException(409,'旧预留和新任务额度超出同一论文已授权总上限')
    return scopes,root['id'],limit


def register(pid,task,payload,cfg,key,note):
    from .summary_billing import key_hash
    if not isinstance(key,str) or not key:
        raise HTTPException(422,'目标连接尚未配置有效凭据')
    if not isinstance(note,str) or not 12<=len(note.strip())<=4000:
        raise HTTPException(422,'跨连接继续须记录保留旧费用预留的明确授权依据')
    if (db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,))
            or db.one("SELECT id FROM generation_runs WHERE project_id=? AND status IN ('pending','sent') LIMIT 1",(pid,))):
        raise HTTPException(409,'仍有在途请求或任务，不能登记跨连接继续')
    scopes,root,limit=boundary(pid,task,payload);snapshots={}
    for identity,scope in scopes:
        approved=set(scope.get('acknowledged_run_ids',[]))
        for run in db.rows("SELECT * FROM generation_runs WHERE project_id=? AND task_id=? AND cost IS NULL AND status IN ('outcome_unknown','completed_invalid')",(pid,identity)):
            actual=provider_identity.effective(run)
            if (run['id'] in approved and actual['actual_known'] and actual['effective']['currency']==cfg.get('currency')
                    and type(run['reserved']) in (int,float) and run['reserved']>0):
                snapshots[run['id']]=signature(run)
    record={'schema':'manuscript.account_switch_ack.v1','project_id':pid,'task_id':task['id'],
            'target':target(cfg,key_hash(key)),'scope_ids':sorted(i for i,_ in scopes),'root_task_id':root,
            'family_limit':limit,'child_limit':payload['budget_limit'],'request_snapshots':snapshots,
            'authorization_note':note.strip(),'created_at':db.now(),'fee_settlement':False,'reservations_released':False}
    identity=blob(record)
    db.audit(pid,'manuscript_account_switch_acknowledged',{'task_id':task['id'],'record_blob':identity,
        'root_task_id':root,'family_limit':limit,'unknown_requests_preserved':len(snapshots),
        'fee_settlement':False,'reservations_released':False})
    return identity


def acknowledged(pid,task,payload,cfg,credential_hash):
    identity=payload.get('account_switch_ack_blob')
    if not identity:return set()
    try:
        raw=security.safe_object(identity).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=identity:return set()
        record=json.loads(raw)
        scopes,root,limit=boundary(pid,task,payload)
        if (record.get('schema')!='manuscript.account_switch_ack.v1' or record.get('project_id')!=pid
                or record.get('task_id')!=task['id'] or record.get('target')!=target(cfg,credential_hash)
                or record.get('root_task_id')!=root or record.get('family_limit')!=limit
                or record.get('child_limit')!=payload['budget_limit']
                or record.get('scope_ids')!=sorted(i for i,_ in scopes)
                or record.get('fee_settlement') is not False or record.get('reservations_released') is not False):
            return set()
        allowed={rid for _,scope in scopes for rid in scope.get('acknowledged_run_ids',[])}
        result=set()
        for rid,snapshot in record.get('request_snapshots',{}).items():
            run=db.one('SELECT * FROM generation_runs WHERE id=? AND project_id=?',(rid,pid))
            if (rid in allowed and run and run['cost'] is None and run['status'] in ('outcome_unknown','completed_invalid')
                    and signature(run)==snapshot):result.add(rid)
        return result
    except (HTTPException,ValueError,KeyError,TypeError,OSError):
        return set()
