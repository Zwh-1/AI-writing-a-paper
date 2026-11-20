"""Reuse only exact model check inputs and explicit complete response receipts."""
from . import db
from .writing_agent.common import digest, blob, unblob
from copy import deepcopy

FIELDS=('source_ids','file_ids','evidence_versions','fact_revisions','fact_versions',
        'source_read_scopes','knowledge_read_scopes','knowledge_unit_versions',
        'document_reading_versions','permission_stamps','related_revisions',
        'rule_package_id','rule_text_hash','project_snapshot_used','target_snapshot_id')


def _key(task,system,request,manifest,stage):
    from .paper_delivery_policy import accelerated
    if not accelerated(task):return None
    from .provider import config
    from .ai_runtime.policy import frozen
    scoped=deepcopy(request)
    # Unprovided prose is navigation metadata, never part of a checked scope.
    # Keep every provided byte, source range, premise and target identity.
    if stage=='semantic_review' and scoped.get('verification_scope',{}).get('schema')=='claim_window_v2':
        for name in ('omitted_sections','omitted_paragraph_count','hash'):
            scoped['verification_scope'].pop(name,None)
    return 'paper_check_receipt_v2:'+digest([task['project_id'],task['id'],stage,
        system,scoped,{name:manifest.get(name) for name in FIELDS},config(),frozen(task)])


def load(task,system,request,manifest,stage):
    key=_key(task,system,request,manifest,stage)
    saved=db.setting(key,None) if key else None
    if not saved:return None
    run=db.one('SELECT project_id,status,manifest FROM generation_runs WHERE id=?',(saved['run_id'],))
    if not run or run['project_id']!=task['project_id'] or run['status']!='completed':return None
    previous=db.loads(run['manifest'],{})
    if previous.get('writing_stage') not in {stage,stage.replace('_review','_format_repair')}:return None
    from .tasks import _validate_model_source_inputs,_validate_model_presend
    _validate_model_source_inputs(task['project_id'],manifest)
    _validate_model_presend(task,manifest)
    reply=unblob(saved['reply_ref'])
    if reply.get('run_id')!=saved['run_id']:raise ValueError('检查义务回执的请求身份不一致')
    return reply


def save(task,system,request,manifest,stage,reply):
    key=_key(task,system,request,manifest,stage)
    if not key or not reply.get('run_id'):return
    from .ai_runtime.receipts import owner
    with db.transaction():
        owner(task)
        db.set_setting(key,{'version':'paper.check.obligation.v2','stage':stage,
                            'run_id':reply['run_id'],'reply_ref':blob(reply)})
