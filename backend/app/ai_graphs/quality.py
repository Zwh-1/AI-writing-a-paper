"""Recoverable quality actions with the existing receipt and request ledger."""
from .chapter import run
from ..ai_runtime.policy import frozen


def action(task,section,name,inputs,operation):
    if frozen(task).get('graph_version') not in ('chapter.graph.v2','chapter.graph.v3','chapter.graph.v4'):return operation()
    def validate(state):
        from ..tasks import _validate_model_source_inputs,_validate_model_presend
        _validate_model_source_inputs(task['project_id'],state['inputs'].get('manifest',{}))
        _validate_model_presend(task,state['inputs'].get('manifest',{}))
    result=run(task,section,{'inputs':inputs},[(name,lambda state:{**state,'output':operation()})],validate,namespace='quality:'+name)
    return result['output']


def initial(task,section,paragraphs,context,manifest):
    from copy import deepcopy
    from .. import writing_flow as flow
    from ..ai_runtime.parallel import run as parallel
    from ..writing_concurrency import enabled as writing_parallel,limit as writing_limit
    if writing_parallel(task):
        inputs={'paragraphs':paragraphs,'context':context,'manifest':manifest}
        def validate(state):
            from ..tasks import _validate_model_source_inputs,_validate_model_presend
            _validate_model_source_inputs(task['project_id'],manifest);_validate_model_presend(task,manifest)
        def stage(name,operation,initial):
            return run(task,section,deepcopy(initial),[(name,operation)],validate,
                namespace='quality:writing-parallel.v1:'+name)
        def source_review():
            local=stage('source_and_numeric_checks',lambda state:{**state,'local':flow._local_quality(
                task,paragraphs,deepcopy(context),deepcopy(manifest))},inputs)
            reviewed=stage('claim_support_review',lambda state:{**state,'semantic':flow._semantic(
                task,section,paragraphs,deepcopy(context),deepcopy(manifest),state['local'])},local)
            return {'local':local['local'],'semantic':reviewed['semantic']}
        checks=parallel(task,{
            'source_review':source_review,
            'discourse':lambda:stage('discourse_review',lambda state:{**state,'result':flow._discourse(
                task,section,paragraphs,deepcopy(context),deepcopy(manifest))},inputs)['result'],
            'originality':lambda:stage('originality_review',lambda state:{**state,'result':flow._originality(
                task['project_id'],section,paragraphs,deepcopy(context),task)},inputs)['result']},
            coordinators=True,maximum=writing_limit(task))
        from ..paper_review_compact import merge_task_coverage
        merge_task_coverage(task,checks['source_review']['semantic'],checks['discourse'])
        return {**checks['source_review'],'discourse':checks['discourse'],'originality':checks['originality']}
    if frozen(task).get('graph_version') not in ('chapter.graph.v2','chapter.graph.v3','chapter.graph.v4'):
        local=flow._local_quality(task,paragraphs,context,manifest)
        checks=parallel(task,{'semantic':lambda:flow._semantic(task,section,paragraphs,deepcopy(context),deepcopy(manifest),local),
                              'discourse':lambda:flow._discourse(task,section,paragraphs,deepcopy(context),deepcopy(manifest))},coordinators=True)
        from ..paper_review_compact import merge_task_coverage
        merge_task_coverage(task,checks['semantic'],checks['discourse'])
        return {'local':local,**checks,'originality':flow._originality(task['project_id'],section,paragraphs,context,task)}
    def validate(state):
        from ..tasks import _validate_model_source_inputs,_validate_model_presend
        _validate_model_source_inputs(task['project_id'],manifest);_validate_model_presend(task,manifest)
    inputs={'paragraphs':paragraphs,'context':context,'manifest':manifest}
    # Independent graphs retain individual receipts without carrying a sibling's
    # growing state. All nested batches share the same bounded HTTP slots.
    def stage(name,operation,initial):
        return run(task,section,initial,[(name,operation)],validate,
                   namespace='quality:independent:v2:'+name)
    result=stage('source_and_numeric_checks',
        lambda state:{**state,'local':flow._local_quality(task,paragraphs,context,manifest)},inputs)
    def semantic(state):return {**state,'semantic':flow._semantic(task,section,paragraphs,deepcopy(context),deepcopy(manifest),state['local'])}
    def discourse(state):return {**state,'discourse':flow._discourse(task,section,paragraphs,deepcopy(context),deepcopy(manifest))}
    def originality(state):return {**state,'originality':flow._originality(task['project_id'],section,paragraphs,context,task)}
    checks=parallel(task,{
        'semantic':lambda:stage('claim_support_review',semantic,result)['semantic'],
        'discourse':lambda:stage('discourse_review',discourse,inputs)['discourse']},coordinators=True)
    result={**result,**checks}
    from ..paper_review_compact import merge_task_coverage
    merge_task_coverage(task,result['semantic'],result['discourse'])
    result=stage('originality_review',originality,result)
    return {key:result[key] for key in ('local','semantic','discourse','originality')}
