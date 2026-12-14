"""LangChain delegates exactly once to the existing routed, metered transport."""
from .policy import frozen
from .telemetry import span
from functools import lru_cache


@lru_cache(maxsize=1)
def _runnable():
    from langchain_core.runnables import RunnableLambda
    def execute(value):
        return value['execute'](**value['arguments'])
    # The shared wrapper captures no task, transport, credentials or result.
    return RunnableLambda(execute, name='metered_model_execution')


def invoke(task, system, user, manifest, images, execute):
    config = frozen(task)
    from ..context_runtime import enrich as memory_context
    system,manifest=memory_context(task,system,user,manifest)
    from ..skill_runtime import enrich
    if not manifest.get('deepagent_prepared'):system,manifest=enrich(task,system,user,manifest)
    from ..task_agents import shared_context
    from ..ai_contracts import digest
    position={k:manifest[k] for k in ('writing_stage','stage','operation','writing_unit_index','batch_key','section_id','agent_slot_key') if k in manifest}
    system,manifest=shared_context(task,manifest,system,digest([system,user,images,position]))
    from ..writing_task_context import stage as record_stage
    manifest=record_stage(task,system,user,manifest)
    manifest={**manifest,'ai_execution_engine':config['engine'],'ai_quality_protocol':config['quality']}
    stage = manifest.get('writing_stage') or manifest.get('stage') or manifest.get('operation') or task['kind']
    def invoke_assigned(assigned):
        from ..memory_sources import record as record_source_inputs
        record_source_inputs(task,assigned)
        if config['engine'] == 'legacy':
            return execute(task, system, user, assigned, images)
        from .langsmith_tracing import trace_context
        with trace_context():
            return _runnable().invoke({'execute': execute, 'arguments': {'task': task, 'system': system, 'user': user,
                                'manifest': assigned, 'images': images}},
                               config={'max_concurrency': 1, 'callbacks': []})
    with span(task, stage, 'model_gateway', engine=config['engine'], input_characters=len(system)+len(user)):
        from ..task_agents import model
        from ..ai_contracts import digest
        result=model(task,manifest,invoke_assigned,request_hash=digest([system,user,images]))
        from ..context_runtime import returned
        returned(task,manifest)
        return result
