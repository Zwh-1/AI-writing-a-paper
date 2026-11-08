"""Versioned business DTOs and explicit provider field mapping for M01–M53.

Contract validation is independent of provider availability or human acceptance.
An adapter stages data; final manuscript adoption remains in existing workflows.
"""
import base64
from copy import deepcopy
from .. import db, security
from .contracts import fail, validate_arguments, digest

VERSION = 'mcp.business.v1'
S = {'type': 'string', 'maxLength': 20000}
ID = {'type': 'string', 'minLength': 1, 'maxLength': 2000}
O = {'type': 'object'}
L = {'type': 'array', 'items': O, 'maxItems': 200}
STRINGS = {'type': 'array', 'items': ID, 'maxItems': 100}
REF = {'type': 'object', 'required': ['type', 'id', 'version'], 'properties': {'type': ID, 'id': ID, 'version': ID}}
FILE = {'type': 'object', 'required': ['name', 'content_base64'], 'properties': {'name': ID, 'content_base64': S, 'mime_type': ID, 'remote_id': ID, 'version': ID, 'url': ID, 'sha256': ID}}
FILE['properties']['content_base64'] = {'type': 'string', 'maxLength': 45000000}
FILES = {'type': 'array', 'items': FILE, 'maxItems': 20}
REFERENCES = {'type': 'array', 'items': {'type': 'object', 'required': ['title'], 'properties': {'title': ID, 'doi': S, 'year': {'type': ['integer', 'string', 'null']}, 'authors': {'type': 'array'}, 'id': ID}}, 'maxItems': 100}


def schema(fields, required):
    return {'type': 'object', 'properties': fields, 'required': required, 'additionalProperties': False}


def contract(inputs, required, outputs, output_required):
    return {'input_schema': schema(inputs, required), 'output_schema': {'type': 'object', 'properties': outputs, 'required': output_required, 'additionalProperties': True}}


# Every row defines real DTO fields, not just a display title or a planned file.
CONTRACTS = {
 'M01': contract({'approved_root_id': ID, 'query': S, 'glob': S, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, ['approved_root_id'], {'files': FILES, 'missing': STRINGS}, ['files']),
 'M02': contract({'connection_ref': ID, 'folder_scope': ID, 'query': S, 'file_version': S}, ['connection_ref', 'folder_scope'], {'files': FILES, 'provider_id': ID}, ['files', 'provider_id']),
 'M03': contract({'approved_origin': ID, 'query': S, 'url': S, 'capture_mode': S}, ['approved_origin'], {'files': FILES, 'url': ID, 'captured_at': ID, 'locator': O}, ['files', 'url', 'captured_at']),
 'M04': contract({'file_ref': REF, 'provider_profile': S, 'parse_options': O}, ['file_ref'], {'pages': L, 'coverage': O, 'issues': L}, ['pages', 'coverage', 'issues']),
 'M05': contract({'file_ref': REF, 'conversion_kind': ID, 'object_selection': STRINGS}, ['file_ref', 'conversion_kind'], {'files': FILES, 'objects': L, 'source_map': L, 'continuation_candidates': L}, ['files', 'objects', 'source_map']),
 'M06': contract({'issuer_scope': ID, 'institution': S, 'degree': S, 'standard_id': S, 'effective_date': S}, ['issuer_scope'], {'files': FILES, 'version': ID, 'effective_date': S, 'rule_candidates': L, 'changes': L}, ['files', 'version', 'rule_candidates']),
 'M07': contract({'institution': ID, 'degree': S, 'template_kind': ID, 'version': S}, ['institution', 'template_kind'], {'files': FILES, 'applicability': O, 'preview': O}, ['files', 'applicability']),
 'M08': contract({'conflict_ids': STRINGS, 'source_refs': {'type': 'array', 'items': REF}, 'requested_version_ranges': L}, ['conflict_ids', 'source_refs'], {'comparisons': L, 'version_diffs': L, 'explanations': L}, ['comparisons', 'version_diffs']),
 'M09': contract({'research_question': ID, 'queries': STRINGS, 'year_range': O, 'discipline': S, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, ['research_question'], {'items': REFERENCES, 'source': ID}, ['items', 'source']),
 'M10': contract({'seed_reference_ref': REF, 'direction': {'enum': ['citing', 'cited_by', 'related']}, 'depth': {'type': 'integer', 'minimum': 1, 'maximum': 3}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, ['seed_reference_ref', 'direction'], {'items': REFERENCES, 'relations': L, 'paths': L}, ['items', 'relations']),
 'M11': contract({'reference_ref': REF, 'doi': S, 'title': S, 'fields': STRINGS, 'expected_revision': {'type': 'integer', 'minimum': 1}}, [], {'items': REFERENCES, 'differences': L, 'metadata_source': ID, 'checked_at': ID}, ['items', 'differences', 'metadata_source', 'checked_at']),
 'M12': contract({'reference_ref': REF, 'allowed_access_profile': ID, 'requested_attachment': S}, ['reference_ref', 'allowed_access_profile'], {'files': FILES, 'missing': STRINGS, 'access_source': ID}, ['files', 'missing', 'access_source']),
 'M13': contract({'library_scope': ID, 'collection_id': S, 'query': S, 'include_annotations': {'type': 'boolean'}}, ['library_scope'], {'items': REFERENCES, 'collections': L, 'annotations': L, 'remote_version': ID}, ['items', 'remote_version']),
 'M14': contract({'question': ID, 'reference_refs': {'type': 'array', 'items': REF}, 'topics': STRINGS, 'read_budget': O}, ['question', 'reference_refs'], {'passages': L, 'findings': L, 'unresolved': STRINGS}, ['passages', 'findings']),
 'M15': contract({'term': ID, 'discipline': S, 'language_pair': S, 'project_glossary_ref': O}, ['term'], {'entries': L, 'source_version': ID, 'conflicts': L}, ['entries', 'source_version', 'conflicts']),
 'M16': contract({'question': ID, 'namespace_scope': STRINGS, 'top_k': {'type': 'integer', 'minimum': 1, 'maximum': 40}, 'filters': O, 'variant': {'enum': ['A', 'B', 'C', 'D']}}, ['question', 'namespace_scope'], {'hits': L, 'read_scope': ID}, ['hits', 'read_scope']),
 'M17': contract({'entity_query': ID, 'namespace': ID, 'predicate_allowlist': STRINGS, 'depth': {'type': 'integer', 'minimum': 1, 'maximum': 3}}, ['entity_query', 'namespace'], {'entities': L, 'relations': L, 'provider_id': ID}, ['entities', 'relations', 'provider_id']),
 'M18': contract({'page_scope': ID, 'query': S, 'version': S, 'merge_base': S}, ['page_scope'], {'pages': L, 'merge_preview': O, 'conflicts': L}, ['pages', 'conflicts']),
 'M19': contract({'brief_ref': O, 'research_question': ID, 'scope': S, 'available_materials': L}, ['research_question'], {'recommendations': L, 'material_availability': L, 'risks': STRINGS}, ['recommendations', 'risks']),
 'M20': contract({'outline_ref': O, 'questions': STRINGS, 'method_refs': L, 'rules_ref': O}, ['questions'], {'sections': L, 'task_method_map': L, 'source_refs': L}, ['sections', 'task_method_map']),
 'M21': contract({'section_contract_ref': O, 'gap_list': STRINGS, 'allowed_sources': L, 'budget': O}, ['section_contract_ref', 'gap_list'], {'materials': L, 'evidence_refs': L, 'unresolved': STRINGS}, ['materials', 'evidence_refs', 'unresolved']),
 'M22': contract({'paper_task_ref': O, 'section_gap_map': O, 'source_snapshot': O}, ['paper_task_ref'], {'sections': L, 'consistency_findings': L, 'candidates': L}, ['sections', 'consistency_findings']),
 'M23': contract({'selection_ref': O, 'operation': ID, 'instruction': S, 'rule_refs': L, 'term_refs': L}, ['selection_ref', 'operation'], {'proposal': O, 'diff': L, 'validation': O}, ['proposal', 'diff', 'validation']),
 'M24': contract({'conversation_ref': O, 'agent_snapshot': O, 'question': ID, 'allowed_capabilities': STRINGS}, ['conversation_ref', 'question'], {'messages': L, 'calls': L, 'answer': S, 'citations': L, 'proposal': O}, ['answer', 'calls', 'citations']),
 'M25': contract({'notebook_scope': ID, 'annotation_refs': L, 'sync_base': O, 'section_ref': O}, ['notebook_scope'], {'notes': L, 'annotations': L, 'conflicts': L}, ['notes', 'conflicts']),
 'M26': contract({'query': ID, 'conversation_scope': STRINGS, 'memory_kind': S, 'budget': O}, ['query', 'conversation_scope'], {'episodes': L, 'decisions': L, 'conflicts': L}, ['episodes', 'conflicts']),
 'M27': contract({'template_id': ID, 'arguments': O, 'skill_selection': STRINGS, 'stage': ID}, ['template_id', 'stage'], {'guidance': S, 'resources': L, 'content_hash': ID, 'permissions': O}, ['guidance', 'content_hash', 'permissions']),
 'M28': contract({'formula_ref': O, 'expression': ID, 'assumptions': STRINGS, 'units': O, 'operation': ID}, ['expression', 'operation'], {'steps': L, 'conditions': STRINGS, 'result': O, 'reproduction': O}, ['steps', 'conditions', 'result', 'reproduction']),
 'M29': contract({'diagram_spec': O, 'source_refs': L, 'render_format': ID, 'delivery_spec': O}, ['diagram_spec', 'render_format'], {'files': FILES, 'source': S, 'checks': O, 'renderer': ID}, ['files', 'source', 'checks', 'renderer']),
 'M30': contract({'image_brief_ref': O, 'reference_asset_refs': L, 'edit_mask': O, 'provider': ID}, ['image_brief_ref', 'provider'], {'files': FILES, 'request': O, 'model': ID, 'alignment': O, 'cost_receipt': O}, ['files', 'request', 'model', 'alignment']),
 'M31': contract({'scene_ref': O, 'asset_query': S, 'format': ID, 'target_section': O}, ['format'], {'scenes': L, 'files': FILES, 'editable': {'type': 'boolean'}, 'source_version': ID}, ['source_version', 'editable']),
 'M32': contract({'dataset_scope': ID, 'approved_query_id': ID, 'parameters': O, 'as_of': S}, ['dataset_scope', 'approved_query_id'], {'files': FILES, 'columns': L, 'units': O, 'query_receipt': O, 'captured_at': ID}, ['files', 'columns', 'query_receipt', 'captured_at']),
 'M33': contract({'run_ids': STRINGS, 'dataset_ids': STRINGS, 'metric_names': STRINGS, 'artifact_selection': STRINGS}, [], {'runs': L, 'datasets': L, 'environment': O, 'artifacts': FILES}, ['runs', 'datasets', 'environment']),
 'M34': contract({'code_or_recipe_ref': O, 'input_refs': L, 'environment': O, 'timeout': {'type': 'integer', 'minimum': 1, 'maximum': 120}, 'limits': O}, ['code_or_recipe_ref', 'environment'], {'remote_job_id': ID, 'stdout': S, 'stderr': S, 'exit_code': {'type': ['integer', 'null']}, 'environment': O, 'files': FILES}, ['remote_job_id', 'exit_code', 'environment', 'stdout', 'stderr']),
 'M35': contract({'repo_scope': ID, 'commit_ref': ID, 'paths': STRINGS, 'query': S}, ['repo_scope', 'commit_ref'], {'files': FILES, 'commit': ID, 'coverage': O}, ['files', 'commit', 'coverage']),
 'M36': contract({'repo_scope': ID, 'commit_ref': ID, 'pipeline_id': S, 'run_id': ID, 'artifact_types': STRINGS}, ['repo_scope', 'commit_ref', 'run_id'], {'run_id': ID, 'commit': ID, 'status': ID, 'logs': L, 'coverage': O, 'files': FILES}, ['run_id', 'commit', 'status', 'logs', 'coverage']),
 'M37': contract({'approved_origin': ID, 'scenario_id': ID, 'session_profile': O, 'expected_checks': L}, ['approved_origin', 'scenario_id'], {'steps': L, 'url': ID, 'captured_at': ID, 'checks': L, 'files': FILES}, ['steps', 'url', 'captured_at', 'checks', 'files']),
 'M38': contract({'data_snapshot_ref': O, 'method': ID, 'columns': STRINGS, 'missing_strategy': ID, 'seed': {'type': 'integer'}}, ['data_snapshot_ref', 'method', 'columns', 'missing_strategy'], {'result': O, 'recipe': O, 'units': O, 'files': FILES, 'verification': O}, ['result', 'recipe', 'verification']),
 'M39': contract({'document_version': ID, 'comment_scope': ID, 'mentor_task_refs': L}, ['document_version', 'comment_scope'], {'comments': L, 'document_version': ID, 'revision_candidates': L}, ['comments', 'document_version']),
 'M40': contract({'manuscript_snapshot': O, 'check_kind': ID, 'authorized_account': ID, 'budget': O}, ['manuscript_snapshot', 'check_kind', 'authorized_account'], {'files': FILES, 'findings': L, 'service': ID, 'scope': O, 'checked_at': ID}, ['files', 'findings', 'service', 'scope', 'checked_at']),
 'M41': contract({'reference_refs': L, 'status_sources': STRINGS, 'checked_at': S}, ['reference_refs', 'status_sources'], {'statuses': L, 'notices': L, 'checked_at': ID}, ['statuses', 'notices', 'checked_at']),
 'M42': contract({'frozen_export_ref': O, 'engine_profile': ID, 'formats': STRINGS, 'checks': L}, ['frozen_export_ref', 'engine_profile', 'formats'], {'files': FILES, 'engine': O, 'layout_findings': L, 'input_hash': ID}, ['files', 'engine', 'layout_findings', 'input_hash']),
 'M43': contract({'tex_project_ref': O, 'main_file': ID, 'engine': ID, 'dependency_profile': O}, ['tex_project_ref', 'main_file', 'engine'], {'files': FILES, 'log': S, 'exit_code': {'type': 'integer'}, 'citation_diagnostics': L, 'environment': O}, ['files', 'log', 'exit_code', 'citation_diagnostics', 'environment']),
 'M44': contract({'style_id': ID, 'style_version': ID, 'reference_refs': L, 'citation_order': STRINGS}, ['style_id', 'reference_refs'], {'style': O, 'previews': L, 'missing_fields': L, 'consistency': O, 'files': FILES}, ['style', 'previews', 'missing_fields']),
 'M45': contract({'export_ref': O, 'target_scope': ID, 'expected_remote_version': S, 'intent_ref': ID}, ['export_ref', 'target_scope', 'intent_ref'], {'remote_id': ID, 'url': ID, 'version': ID, 'sha256': ID, 'receipt': O}, ['remote_id', 'version', 'sha256', 'receipt']),
 'M46': contract({'project_membership': O, 'discussion_scope': ID, 'base_version': S, 'intent': O}, ['project_membership', 'discussion_scope'], {'discussions': L, 'change_candidates': L, 'identity_map': O, 'conflicts': L}, ['discussions', 'identity_map', 'conflicts']),
 'M47': contract({'backup_bundle_ref': O, 'storage_scope': ID, 'etag': S, 'encryption_profile': O, 'intent': O}, ['backup_bundle_ref', 'storage_scope', 'encryption_profile'], {'remote_version': ID, 'manifest': O, 'encrypted': {'const': True}, 'receipt': O}, ['remote_version', 'manifest', 'encrypted', 'receipt']),
 'M48': contract({'mentor_task_ref': O, 'external_board_scope': ID, 'due_date': S, 'sync_base': O, 'intent': O}, ['external_board_scope'], {'tasks': L, 'relations': L, 'conflicts': L}, ['tasks', 'relations', 'conflicts']),
 'M49': contract({'automation_task_ref': O, 'stage_policy': O, 'bindings': STRINGS, 'limits': O}, ['automation_task_ref', 'stage_policy', 'limits'], {'calls': L, 'coverage': O, 'failures': L, 'unresolved': STRINGS}, ['calls', 'coverage', 'unresolved']),
 'M50': contract({'account_scope': ID, 'call_refs': STRINGS, 'attempt_refs': STRINGS, 'pricing_refs': L, 'receipt_refs': L, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200}, 'offset': {'type': 'integer', 'minimum': 0, 'maximum': 1000000}}, ['account_scope'], {'entries': L, 'currency': {'enum': ['CNY', 'USD']}, 'basis': O, 'unknown': L}, ['entries', 'currency', 'basis', 'unknown']),
 'M51': contract({'project_scope': ID, 'task_scope': STRINGS, 'call_scope': STRINGS, 'time_range': O, 'metric_selection': STRINGS}, ['project_scope'], {'states': L, 'timings': L, 'failures': L, 'redacted': {'const': True}}, ['states', 'timings', 'failures', 'redacted']),
 'M52': contract({'external_catalog_scope': ID, 'query': S, 'artifact_refs': L, 'reuse_target': S}, ['external_catalog_scope'], {'items': L, 'versions': L, 'derivations': L}, ['items', 'versions', 'derivations']),
 'M53': contract({'webpage_ref': O, 'guide_ref': O, 'source_refs': L, 'preview_profile': O, 'checks': L}, [], {'files': FILES, 'manifest': O, 'checks': L, 'screenshots': FILES}, ['files', 'manifest', 'checks']),
}


def get(identity):
    if identity not in CONTRACTS: fail('UNKNOWN_BUSINESS', '未知MCP业务编号')
    return {'id': identity, 'adapter_version': VERSION, **deepcopy(CONTRACTS[identity])}


def mapped_request(pid, identity, body):
    from . import registry, executor
    spec = get(identity); data = dict(body)
    binding = registry.binding(pid, data['binding_id'])
    operation = binding['policy']['business_operations'].get(identity)
    if not operation: fail('PROVIDER_MAPPING_REQUIRED', '该业务尚未配置实际提供方操作', 409)
    arguments = data.get('arguments', {})
    validate_arguments(spec['input_schema'], arguments)
    from .domains import collect_refs
    from .policy import source_check
    local_refs = collect_refs(pid, arguments)
    source_check(pid, local_refs, remote=True)
    data['source_refs'] = list({digest(ref): ref for ref in [*data.get('source_refs', []), *local_refs]}.values())
    mapping = binding['policy']['business_argument_maps'].get(identity, {})
    mapped = {mapping.get(key, key): value for key, value in arguments.items()}
    if len(mapped) != len(arguments): fail('INVALID_FIELD_MAPPING', '多个业务字段映射到同一远端参数')
    return {**data, 'business_id': identity, 'operation': {'kind': 'tool', 'name': operation}, 'arguments': mapped}


def prepare(pid, identity, body):
    from . import executor
    return executor.prepare(pid, mapped_request(pid, identity, body))


def normalize(identity, data, result, maximum):
    spec = get(identity)
    if not isinstance(data, dict): fail('DOMAIN_RESULT_INVALID', '业务提供方必须返回结构化数据')
    validate_arguments(spec['output_schema'], data)
    clean = deepcopy(data)
    if data.get('demo'):
        result.update(demo=True, verification={'kind': 'demonstration_only', 'human_confirmed': False, 'full_text_read': False})
    for key in ('files', 'artifacts', 'screenshots'):
        if spec['output_schema']['properties'].get(key) != FILES: continue
        for item in clean.get(key, []):
            encoded = item.get('content_base64')
            if encoded is None: continue
            if len(encoded) > maximum * 1.4: fail('RESULT_TOO_LARGE', '业务附件超过已批准额度')
            try: raw = base64.b64decode(encoded, validate=True)
            except (ValueError, TypeError): fail('DOMAIN_RESULT_INVALID', '附件base64无效')
            if len(raw) > maximum: fail('RESULT_TOO_LARGE', '业务附件超过已批准额度')
            sha = security.put_blob(raw)
            if item.get('sha256') and item['sha256'] != sha: fail('CONTENT_HASH_MISMATCH', '提供方附件哈希不匹配')
            item.pop('content_base64'); item['blob_sha256'] = sha
            result['content'].append({'kind': 'attachment', 'blob_sha256': sha, 'mime_type': item.get('mime_type'), 'name': item['name']})
    result.update(business_id=identity, adapter_version=VERSION, domain_data=clean,
                  adoption_targets=['note'] + (['references'] if identity in ('M09', 'M10', 'M11', 'M13') else []) + (['file', 'asset'] if clean.get('files') or clean.get('artifacts') else []))
    from .domain_adoption import TARGETS
    if not data.get('demo'): result['adoption_targets'] += TARGETS.get(identity, [])
    else: result['adoption_targets'] = ['note']
    return result


def import_data(result, kind, index=0):
    data = result.get('domain_data', result.get('structured_data'))
    if not result.get('business_id'): return data
    if kind not in result.get('adoption_targets', []): fail('DOMAIN_IMPORT_DENIED', '该业务不支持此导入用途')
    if kind in ('file', 'asset'):
        candidates = data.get('files', data.get('artifacts', []))
        if type(index) is not int or not 0 <= index < len(candidates): fail('INVALID_RESULT_ITEM', '附件选择无效')
        return candidates[index]
    return data
