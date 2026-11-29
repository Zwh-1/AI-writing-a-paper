"""Deterministic task-spec compiler for the main task entry points."""
from copy import deepcopy
from .task_runtime.task_graph import SPEC_VERSION, VERSION, digest


def _unit(key, kind, *, required=True, acceptance=None, contract=None, budget=None):
    return {'key':key,'kind':kind,'required':required,'acceptance':acceptance or {},'contract':contract or {},'budget':budget or {}}


def _chain(units):
    return [{'producer':before['key'],'consumer':after['key'],'relation':'needs_result','consumed_fields':['output'],'required':after.get('required',True),'join_policy':'all_required'} for before,after in zip(units,units[1:])]


def compile_task(project_id, kind, payload, task_id):
    body=deepcopy(payload or {})
    units=[];obligations=[]
    if kind in ('write','agent_step'):
        units=[_unit('prepare_inputs','prepare',acceptance={'checks':['snapshot_current','rules_loaded']}),_unit('generate_candidate','write',acceptance={'checks':['candidate_nonempty','locked_nodes_preserved']}),_unit('verify_candidate','verify',acceptance={'checks':['coverage','evidence','citations']})]
        obligations=[{'id':'candidate','question':'形成可审查的正文候选','required':True,'acceptance_checks':['candidate_nonempty','coverage']}]
    elif kind=='write_paper':
        units=[_unit('freeze_plan','prepare',acceptance={'checks':['plan_current','sources_current']}),_unit('draft_sections','write',acceptance={'checks':['all_required_sections']}),_unit('review_delivery','verify',acceptance={'checks':['section_review','task_coverage']}),_unit('save_candidate','publish_candidate',acceptance={'checks':['candidate_saved']})]
        obligations=[{'id':'paper_delivery','question':'完成计划要求的论文交付候选','required':True,'acceptance_checks':['all_required_sections','task_coverage']}]
    elif kind in ('parse','ocr','ocr_local','ocr_local_batch'):
        units=[_unit('read_input','read',acceptance={'checks':['file_owned','input_current']}),_unit('parse_content','transform',acceptance={'checks':['parser_output_valid']}),_unit('review_parse','verify',required=False,acceptance={'checks':['human_review_if_needed']})]
    elif kind in ('knowledge_answer','knowledge_query','knowledge_synthesize','knowledge_assess','knowledge_semantic_check'):
        units=[_unit('plan_query','locate',acceptance={'checks':['scope_frozen']}),_unit('read_sources','read',acceptance={'checks':['originals_read']}),_unit('compose_result','reason',acceptance={'checks':['claims_have_sources']}),_unit('human_review','verify',required=False,acceptance={'checks':['semantic_quality']})]
        obligations=[{'id':'answer_support','question':'回答中的关键论断具备实际原文支持','required':True,'acceptance_checks':['originals_read','claims_have_sources']}]
    elif kind in ('advanced_execute','advanced_http_test','advanced_screenshot','advanced_statistics'):
        units=[_unit('execute_measurement','measure',acceptance={'checks':['execution_recorded']}),_unit('interpret_measurement','verify',required=False,acceptance={'checks':['human_interpretation']})]
        obligations=[{'id':'measurement','question':'测量结果已记录并解释','required':True,'acceptance_checks':['execution_recorded','human_interpretation']}]
    elif kind in ('mcp_call','mcp_free_operation'):
        units=[_unit('authorize_call','authorize',acceptance={'checks':['binding_current','intent_if_write']}),_unit('execute_call','tool',acceptance={'checks':['remote_outcome_known']}),_unit('commit_result','verify',acceptance={'checks':['result_normalized','sources_registered']})]
    elif kind in ('visual','paper_image','paper_visual'):
        units=[_unit('prepare_visual_brief','prepare',acceptance={'checks':['source_scope_current']}),_unit('generate_visual','transform',acceptance={'checks':['asset_saved']}),_unit('verify_visual_grounding','verify',required=False,acceptance={'checks':['grounding_review']})]
    elif kind in ('export','knowledge_export','knowledge_bundle_export'):
        units=[_unit('prepare_export','prepare',acceptance={'checks':['versions_current']}),_unit('render_export','transform',acceptance={'checks':['render_completed']}),_unit('verify_export','verify',acceptance={'checks':['format_checks']})]
    elif kind=='studio' and body.get('action')=='chat':
        units=[_unit('prepare_context','prepare',acceptance={'checks':['history_frozen','permissions_current']}),_unit('read_materials','read',required=bool(body.get('file_ids') or body.get('use_knowledge')),acceptance={'checks':['originals_read']}),_unit('compose_reply','reason',acceptance={'checks':['reply_contract','citations_valid']})]
    else:
        units=[_unit('execute_operation','transform',acceptance={'checks':['operation_completed']})]
    spec={'schema_version':SPEC_VERSION,'compiler_version':VERSION,'project_id':project_id,'objective':str(body.get('instruction') or body.get('query') or body.get('action') or kind),'deliverables':[kind],'scope':{'project_id':project_id},'obligations':obligations,'side_effects':{'allow_project_write':kind in ('write','write_paper','visual','paper_visual','paper_image','export'),'allow_external_write':kind in ('mcp_call','mcp_free_operation'),'allow_execution':kind in ('advanced_execute','advanced_http_test'),'allow_publish':kind in ('export','knowledge_export','knowledge_bundle_export')},'budget':{'task_kind':kind},'units':units}
    spec['edges']=_chain(units)
    spec['input_hash']=digest({'kind':kind,'payload':body,'units':units,'edges':spec['edges']})
    return spec
