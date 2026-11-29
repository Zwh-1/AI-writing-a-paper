"""Reuse a completed report only for the same review inputs and current guards."""
from copy import deepcopy

from fastapi import HTTPException
from . import db, security
from .writing_agent.common import digest

VERSION = 'whole_paper.review_identity.v2'

# These describe the execution that produced a candidate, not the content of
# the next review. Source versions/ranges and the actual text remain in the key.
_EXECUTION_METADATA = frozenset({'writing_task_id','writing_quality_hash','candidate_format_attempt',
    'stable_block_cache_hit','project_understanding_cache_hit','prompt_preparation_profile',
    'stable_block_bytes','dynamic_block_bytes','context_budget','request_options'})


def candidate_input(row):
    value={key:deepcopy(row[key]) for key in ('section_id','title','document','text','revision_id','evidence_ids') if key in row}
    value['manifest']={key:deepcopy(item) for key,item in (row.get('manifest') or {}).items()
                       if key not in _EXECUTION_METADATA}
    semantic=(row.get('writing_quality') or {}).get('semantic',{})
    value['claim_checks']={key:semantic.get(key) for key in ('coverage_complete','status')}
    return value


def identity(task, candidate_sections, profile_id):
    from .ai_runtime.policy import frozen, payload
    from .writing_agent import profiles, prompts, review_response
    from .writing_agent.common import state, owned
    profile, _, _ = profiles.for_session(task['project_id'], profile_id)
    head = state(task['project_id'])
    project = security.require_project(task['project_id'])
    protocol = frozen(task)
    body = payload(task)
    from .paper_delivery_policy import policy as delivery_policy
    delivery=delivery_policy(task)
    from .writing_agent.contracts import require_remote_content
    if head['core_version_id']:
        core = owned('core', head['core_version_id'], task['project_id'])
        require_remote_content(task['project_id'], db.loads(core['content_json'], {}))
    for row in candidate_sections:
        contract_id = head['contracts'].get(row['section_id'])
        if contract_id:
            contract = owned('contract', contract_id, task['project_id'])
            require_remote_content(task['project_id'], db.loads(contract['content_json'], {}))
    package = db.one('SELECT rules FROM rule_packages WHERE id=? AND project_id=?',
                     (project['rule_package_id'], task['project_id']))
    if not package:
        raise HTTPException(409, '当前全文核验规则包不可用')
    for rule in db.loads(package['rules'], []):
        if (rule.get('category') != 'format' and rule.get('modality') in ('mandatory', 'recommended')
                and rule.get('source_id')):
            source = db.one('SELECT file_id FROM sources WHERE id=?', (rule['source_id'],))
            if not source or not security.file_allows_remote(source['file_id'], task['project_id']):
                raise HTTPException(403, '全文核验规则来源的外发权限已变化')
    sections = db.rows("SELECT id,title,kind,goal,position,parent_id,dependencies FROM sections "
                       "WHERE project_id=? AND state!='archived' ORDER BY position,id", (task['project_id'],))
    from .writing_review_context import restore
    originals = {row['section_id']: digest(restore(task['project_id'], row.get('manifest') or {})[0])
                 for row in candidate_sections}
    return digest({'schema': VERSION, 'project_id': task['project_id'],
        **({'delivery_policy_version':delivery['version']} if delivery else {}),
        'candidate_sections': [candidate_input(row) for row in candidate_sections], 'restored_originals': originals, 'outline': sections,
        'core_version_id': head['core_version_id'], 'target_snapshot_id': head['target_snapshot_id'],
        'contracts': {row['section_id']: head['contracts'].get(row['section_id']) for row in candidate_sections},
        'rule_package_id': project['rule_package_id'], 'profile': profile['route_fingerprint'],
        'review_protocol': {key: protocol.get(key) for key in ('quality', 'skills', 'optimization')},
        'task_guidance': {key: body.get(key) for key in
                          ('skill_ids', 'prompt_layout_version', 'model_view_version',
                           'verification_scope_version', 'revision_protocol_version')},
        'prompts': {key: value for key, value in vars(prompts).items()
                    if key.isupper() and isinstance(value, str)},
        'response_contract': review_response.PaperVerification.model_json_schema()})


def receipt_current(pid, prior):
    if not prior.get('run_ids'):
        return False
    verification = db.one("SELECT result_blob FROM writing_verification_runs "
        "WHERE id=? AND project_id=? AND stage='paper_review' AND status='completed'",
        (prior.get('verification_run_id'), pid))
    if not verification:
        return False
    from .writing_agent.common import unblob
    saved = unblob(verification['result_blob'])
    source_hash=saved.get('paper_hash')
    if not isinstance(source_hash,str):return False
    if prior.get('paper_hash')!=source_hash:
        binding=prior.get('reuse') or {}
        if (binding.get('source_paper_hash')!=source_hash or
                binding.get('bound_paper_hash')!=prior.get('paper_hash')):return False
    if any(prior.get(key) != saved.get(key) for key in
           ('coverage_complete', 'run_ids', 'findings', 'chunks',
            'coherence_coverage', 'evidence_coverage', 'cross_passage_checks', 'review_manifest')):
        return False
    for run_id in prior['run_ids']:
        run = db.one('SELECT status FROM generation_runs WHERE id=? AND project_id=?', (run_id, pid))
        if not run or run['status'] != 'completed':
            return False
    return True


def completed(task, output, input_hash):
    """A cache hit skips model work, never permissions or source integrity."""
    from .ai_runtime.policy import payload
    if payload(task).get('force_review') is True:
        return None
    prior = output.get('whole_paper_review') or {}
    if (prior.get('status') != 'completed' or prior.get('coverage_complete') is not True
            or not isinstance(output.get('paper_hash'),str)
            or prior.get('review_input_hash') != input_hash or not prior.get('review_manifest')
            or not receipt_current(task['project_id'], prior)):
        return None
    from .ai_runtime.receipts import owner, unresolved
    owner(task)
    unresolved(task)
    from .writing_agent.impact import check_manifest
    manifest = prior['review_manifest']
    if check_manifest(task['project_id'], manifest):
        raise HTTPException(409, '已保存全文审查所用依据或权限已变化，不能复用旧结论')
    from . import tasks
    tasks._validate_model_source_inputs(task['project_id'], manifest)
    tasks._validate_model_presend(task, manifest)
    result = deepcopy(prior)
    source_hash=(prior.get('reuse') or {}).get('source_paper_hash') or prior.get('paper_hash')
    result['paper_hash']=output['paper_hash']
    candidates=[{key:item.get(key) for key in
        ('section_id','title','document','text','manifest','revision_id','writing_quality')}
        for item in output.get('paper_sections',[])]
    result['candidate_hash']=digest([output['paper_hash'],candidates])
    result['reuse'] = {'reason': 'same_complete_review_inputs', 'http_requests': 0,
                      'source_paper_hash':source_hash,'bound_paper_hash':output['paper_hash'],
                      'source_run_ids': list(prior.get('run_ids', []))}
    db.audit(task['project_id'], 'whole_paper_review_reused', {
        'task_id': task['id'], 'paper_hash': output['paper_hash'],
        'review_input_hash': input_hash, 'source_run_ids': result['reuse']['source_run_ids'],
        'new_http_requests': 0})
    return result
