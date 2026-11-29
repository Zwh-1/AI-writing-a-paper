"""Reuse complete, exact chapter reviews without moving their request charges."""
from copy import deepcopy

from .common import digest,unblob,fail
from .. import db

VERSION='paper.chapter.review.v1'


def validate(task,manifest):
    """Cache reuse is a new observation of current permissions and versions."""
    from .. import tasks
    from ..ai_runtime.receipts import owner
    from .impact import check_manifest
    owner(task)
    tasks._validate_model_source_inputs(task['project_id'],manifest)
    tasks._validate_model_presend(task,manifest)
    conflicts=check_manifest(task['project_id'],manifest)
    if conflicts:fail('INPUT_VERSION_CHANGED','章节核验依据或权限已变化',409,conflicts=conflicts)


def key(task,profile,system,payload,manifest):
    from .provider_adapter import prepare_system
    from .review_response import PaperVerification,CoverageResponse
    from ..ai_runtime.policy import frozen,payload as task_payload
    prepared,_=prepare_system(task,system,payload,manifest)
    body=task_payload(task);runtime=frozen(task)
    # Transport aliases, current task ids, attempt, paper hash and unrelated
    # chapters are audit/navigation identities, not this chapter's evidence.
    fields=('section_id','core_version_id','target_snapshot_id','project_snapshot_used',
        'rule_package_id','contract_version_id','contract_versions','related_revisions',
        'evidence_versions','permission_stamps','knowledge_unit_versions',
        'knowledge_read_scopes','document_reading_versions','fact_revisions','fact_versions',
        'source_read_scopes','source_ids','file_ids','paper_plan','paper_plan_coverage')
    return digest({'version':VERSION,'project_id':task['project_id'],
        **({'review_stage':'paper_cross_passages'} if manifest.get('stage')=='paper_cross_passages' else {}),
        'profile':profile['route_fingerprint'],'system':prepared,'payload':payload,
        'response_contracts':[PaperVerification.model_json_schema(),CoverageResponse.model_json_schema()],
        'inputs':{name:manifest[name] for name in fields if name in manifest
            and (name!='target_snapshot_id' or manifest.get('project_snapshot_used',True))},
        'runtime':{name:runtime.get(name) for name in
            ('quality','skills','memory','mcp','optimization','task_agents')},
        'guidance':{name:body.get(name) for name in
            ('skill_ids','prompt_layout_version','model_view_version',
             'verification_scope_version','revision_protocol_version')}})


def complete(pid,record,parsed):
    """Accept an explicit complete declaration or a validated coverage followup."""
    from .review_response import PaperFinding,PaperVerification,validate_receipts
    stage=record.get('review_stage','paper_chunk')
    if stage not in ('paper_chunk','paper_cross_passages'):return False
    follow_stage='paper_chunk_coverage' if stage=='paper_chunk' else 'paper_cross_coverage'
    if record.get('coverage_complete') is not True or parsed.get('coverage_complete') is not True:return False
    # An actual coverage followup can add findings to the initial response.
    # Validate each retained finding without reapplying a single-response count
    # limit to their lossless union.
    PaperVerification.model_validate({**parsed,'findings':[]})
    for finding in parsed.get('findings',[]):
        PaperFinding.model_validate({key:value for key,value in finding.items()
            if key not in ('section_ids','location_resolution')})
    receipt=record.get('coverage_receipt') or {}
    if receipt.get('declaration')=='source_batches':
        batches=receipt.get('batches') or []
        return bool(batches and len(batches)==receipt.get('source_batch_count') and
            all(complete(pid,{**record,'scope_id':batch['scope_id'],
                'coverage_receipt':batch['coverage_receipt']},parsed) for batch in batches))
    ids=[receipt.get('initial_run_id')]
    repair=receipt.get('severity_repair') or {}
    if repair:
        row=db.one('SELECT project_id,status,manifest FROM generation_runs WHERE id=?',(repair.get('run_id'),))
        if not row or row['project_id']!=pid or row['status']!='completed':return False
        metadata=db.loads(row['manifest'],{})
        if (metadata.get('stage')!=stage+'_severity_repair'
                or metadata.get('severity_repair_for')!=ids[0]
                or metadata.get('scope_id')!=record.get('scope_id')):return False
    if receipt.get('declaration')=='not_reported':
        follow=receipt.get('followup') or {}
        checked=validate_receipts({name:value for name,value in follow.items() if name!='run_id'},set(record.get('node_ids',[])))
        if checked['coverage_complete'] is not True:return False
        ids.append(follow.get('run_id'))
    elif receipt.get('declaration')!='reported_true':return False
    for repair in receipt.get('followup_severity_repairs',[]):
        if repair.get('coverage_run_id') not in ids[1:]:return False
        row=db.one('SELECT project_id,status,manifest FROM generation_runs WHERE id=?',(repair.get('run_id'),))
        if not row or row['project_id']!=pid or row['status']!='completed':return False
        metadata=db.loads(row['manifest'],{})
        if (metadata.get('stage')!=follow_stage+'_severity_repair'
                or metadata.get('severity_repair_for')!=repair['coverage_run_id']
                or metadata.get('scope_id')!=record.get('scope_id')
                or metadata.get('section_id') not in (None,record.get('section_id'))):return False
    if not ids or any(not identity for identity in ids):return False
    for index,identity in enumerate(ids):
        row=db.one('SELECT project_id,status,manifest FROM generation_runs WHERE id=?',(identity,))
        if not row or row['project_id']!=pid or row['status']!='completed':return False
        metadata=db.loads(row['manifest'],{})
        if metadata.get('stage')!=(stage if index==0 else follow_stage):return False
        if metadata.get('scope_id')!=record.get('scope_id'):return False
        if metadata.get('section_id') not in (None,record.get('section_id')):return False
    return True


def load(task,input_key,manifest,*,review_stage='paper_chunk'):
    identity=db.setting('paper_review_scope:'+input_key)
    row=db.one("SELECT * FROM writing_verification_runs WHERE id=? AND project_id=? AND stage=? AND status='completed'",
               (identity,task['project_id'],review_stage)) if isinstance(identity,str) else None
    if row:
        previous=unblob(row['input_manifest_blob'])
        if previous.get('chapter_review_cache')!={'version':VERSION,'input_key':input_key}:return None
        parsed=unblob(row['result_blob'])
        record={name:deepcopy(previous[name]) for name in
                ('scope_id','section_id','revision_id','node_ids','coverage_complete','coverage_receipt')}
        if review_stage!='paper_chunk':record['review_stage']=review_stage
        if not complete(task['project_id'],record,parsed):return None
        validate(task,manifest)
        record['reuse']={'verification_run_id':row['id'],'writing_task_id':previous.get('writing_task_id'),
            'input_key':input_key,'new_model_requests':0,'charge_attribution':'original_generation_runs'}
        ids=receipt_run_ids(record['coverage_receipt'])
        return {'record':record,'parsed':parsed,'gaps':[],'run_ids':ids}
    return None


def marker(pid,input_key,record,parsed):
    return {'chapter_review_cache':{'version':VERSION,'input_key':input_key}} if complete(pid,record,parsed) else {}


def save(task,input_key,manifest,record,parsed):
    from .verification import save_run
    cache=marker(task['project_id'],input_key,record,parsed)
    # A committed receipt and its exact lookup pointer appear together. A crash
    # cannot leave a completed cache entry undiscoverable by a subsequent task.
    with db.transaction():
        identity=save_run(task['project_id'],None,record.get('review_stage','paper_chunk'),{**manifest,**record,**cache},parsed)
        if cache:db.set_setting('paper_review_scope:'+input_key,identity)
    return identity


def receipt_run_ids(receipt):
    """Retain every actual request when reusing a multi-source review scope."""
    if receipt.get('declaration')=='source_batches':
        values=[identity for batch in receipt['batches']
                for identity in receipt_run_ids(batch['coverage_receipt'])]
    else:
        values=[receipt['initial_run_id']]
        if receipt.get('followup'):values.append(receipt['followup']['run_id'])
        if receipt.get('severity_repair'):values.append(receipt['severity_repair']['run_id'])
        values.extend(row['run_id'] for row in receipt.get('followup_severity_repairs',[]))
    return list(dict.fromkeys(values))
