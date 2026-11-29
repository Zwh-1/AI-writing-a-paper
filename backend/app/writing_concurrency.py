"""New-task writing concurrency; historical requests retain their original inputs."""
from copy import deepcopy
from . import db

VERSION='writing.parallel.v1'


def enabled(task):
    if not task:return False
    from .ai_runtime.policy import frozen
    from .ai_runtime.cooperation_policy import for_task
    return frozen(task).get('writing_parallel_version')==VERSION and for_task(task)['enabled']


def limit(task):
    if not enabled(task):return 1
    from .ai_runtime.cooperation_policy import limit as maximum
    return maximum(task,'writing')


def annotation_batch(task,manifest):
    return (enabled(task) and manifest.get('stage')=='annotation'
        and manifest.get('writing_parallel_version')==VERSION
        and bool(manifest.get('writing_step_id')) and type(manifest.get('lease_epoch')) is int
        and type(manifest.get('annotation_batch')) is int
        and manifest['annotation_batch']>=0
        and bool(manifest.get('annotation_sentence_ids')))


def prepare_materials(task,literature,guidance):
    from .ai_runtime.parallel import run
    from .ai_runtime.admission import check
    def guarded(operation):
        check(task);result=operation();check(task);return result
    return run(task,{'literature':lambda:guarded(literature),'guidance':lambda:guarded(guidance)},
        coordinators=True,maximum=limit(task))


def generate_units(task,section,system,context,manifest,parser):
    # Only the accepted plan declares which actual output dependencies exist.
    plan=context.get('paper_plan') or {}
    if (not enabled(task) or context.get('operation')!='generate'
            or section.get('kind') in ('abstract','abstract_en','conclusion')
            or plan.get('compiler')!='paper.plan.compiler.v1'
            or 'draft_dependencies' not in plan):return None
    from threading import get_ident
    from . import provider
    from .ai_runtime.work_plan import CURRENT
    from .ai_runtime.parallel import _scope,_HELD
    owner=_scope(task)
    if (db.transaction_active() or provider._ATTEMPT_BUDGET.get() is not None or CURRENT.get() is not None
            or owner and _HELD.get()==(id(owner),get_ident())):
        return None
    from .paper_plan_runtime import task_groups
    groups=task_groups(context)
    if len(groups)<2:return None
    return _generate_graph(task,section,system,context,manifest,parser,groups,plan['draft_dependencies'])


def _generate_graph(task,section,system,context,manifest,parser,groups,edges):
    from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED,CancelledError
    from contextvars import copy_context
    from . import provider,security,tasks,writing_flow as flow
    from .ai_runtime import work_plan,admission
    from .ai_runtime.parallel import session,_raise_errors
    from .writing_agent.common import digest
    from .writing_tool_runtime import ensure_scope,save_scope
    total=len(groups);positions={item['id']:index for index,group in enumerate(groups) for item in group}
    dependencies={index:set() for index in range(total)}
    for edge in edges:
        if not isinstance(edge,dict) or not {'producer','consumer'}<=set(edge):raise ValueError('正文单元依赖快照无效')
        if edge['consumer'] in positions and edge['producer'] in positions:
            consumer,producer=positions[edge['consumer']],positions[edge['producer']]
            if consumer!=producer:dependencies[consumer].add(producer)
    ancestors={}
    def parents(index,path=()):
        if index in path:raise ValueError('正文单元依赖存在循环，未发送模型请求')
        if index not in ancestors:
            ancestors[index]=set(dependencies[index])
            for parent in dependencies[index]:ancestors[index].update(parents(parent,(*path,index)))
        return ancestors[index]
    for index in range(total):parents(index)
    source_manifest={key:deepcopy(value) for key,value in manifest.items()
        if key not in ('argument_units','local_argument_unit_recoveries')}
    stamp=digest([VERSION,system,flow.stable_input(context),flow._unit_scope_manifest(source_manifest)])
    scope=ensure_scope(task,section,context.get('operation','generate'),flow._unit_scope_manifest(source_manifest),
        stage='parallel_argument_units',input_key=stamp)
    saved=scope.get('output') or {'schema':VERSION,'units':[],'completed_units':{}}
    cards=(context.get('argument_plan') or {}).get('paragraph_cards',[])
    unit_inputs={str(index):{'label':'正文任务组 '+str(index+1),'input_hash':stamp,
        'index':index,'task_ids':[item['id'] for item in group]} for index,group in enumerate(groups)}
    graph_scope='writing:'+section['id']+':'+stamp[:20]
    # Prepare once on the coordinator, before workers can race to create a spec.
    rows=work_plan._prepare(task,graph_scope,'writing',{name:None for name in unit_inputs},unit_inputs,{})
    unit_ids={index:rows[str(index)]['id'] for index in range(total)}
    completed={};pending={};errors=[];maximum=limit(task)
    def validate():
        admission.check(task)
        tasks._validate_model_source_inputs(task['project_id'],manifest)
        tasks._validate_model_presend(task,manifest)
    def execute(index,previous):
        read_token=db.detach_read_session();request_token=provider._REQUEST.set(deepcopy(provider._REQUEST.get()))
        local_context=deepcopy(context);local_manifest=deepcopy(source_manifest)
        try:
            def generate():
                validate()
                child=ensure_scope(task,section,context.get('operation','generate'),flow._unit_scope_manifest(local_manifest),
                    stage='parallel_argument_unit',input_key=digest([stamp,index,previous]))
                state=child.get('output') or {'units':[],'schema':VERSION}
                if state.get('units') and state['units'][0].get('index')!=index:raise ValueError('正文单元检查点与索引不一致')
                target=sum((item['words_min']+item['words_max'])//2 for item in groups[index])
                flow._generate_argument_unit(task,section,system,local_context,local_manifest,parser,cards,index,total,
                    target,previous,child,state,position=0,progress=False)
                save_scope(task,child,state,status='completed')
                return deepcopy(state['units'][0])
            name=str(index)
            return work_plan.run(task,graph_scope,'writing',{name:generate},inputs={name:unit_inputs[name]},
                dependencies={name:[unit_ids[parent] for parent in sorted(dependencies[index])]},
                replay=False,guard=validate)[name]
        finally:
            provider._REQUEST.reset(request_token);db.restore_read_session(read_token)
    validate();tasks.event(task['id'],'按全文计划分担独立正文任务',40)
    with session(task):
        with ThreadPoolExecutor(max_workers=maximum,thread_name_prefix='writing-unit') as pool:
            while len(completed)<total:
                running=set(pending.values())
                if not errors:
                    ready=[index for index in range(total) if index not in completed and index not in running
                        and dependencies[index]<=completed.keys()]
                    for index in ready[:max(0,maximum-len(pending))]:
                        previous=[paragraph for parent in sorted(ancestors[index])
                            for paragraph in completed[parent]['candidate']['paragraphs']]
                        pending[pool.submit(copy_context().run,execute,index,deepcopy(previous))]=index
                if not pending:
                    if errors:break
                    raise ValueError('正文单元依赖未满足，已保留已生成候选')
                done,_=wait(pending,return_when=FIRST_COMPLETED,timeout=.2)
                for future in done:
                    index=pending.pop(future)
                    try:
                        entry=future.result();validate();completed[index]=entry
                        saved.setdefault('completed_units',{})[str(index)]=deepcopy(entry)
                        saved['dependencies']={str(key):sorted(value) for key,value in dependencies.items()}
                        save_scope(task,scope,saved)
                        tasks.event(task['id'],'已保存正文任务组 '+str(len(completed))+'/'+str(total),40+35*len(completed)/total)
                    except CancelledError:continue
                    except BaseException as error:
                        errors.append(error)
                        for sibling in pending:sibling.cancel()
                if errors and not pending:break
    if errors:_raise_errors(task,errors)
    paragraphs=[];visuals=[];missing=[];unresolved=[];requests=[];entries=[]
    for index in range(total):
        entry=completed[index];candidate=entry['candidate']
        target=sum((item['words_min']+item['words_max'])//2 for item in groups[index])
        unit_context=flow._unit_request_context(section,context,cards,index,total,paragraphs)
        problem=flow._unit_quality_problem(candidate,target,paragraphs,unit_context)
        if problem:
            saved['merge_blocker']={'index':index,'error':problem,'candidate_retained':True}
            save_scope(task,scope,saved,status='needs_review')
            raise ValueError('并行正文合并未通过，全部单元已保留，未自动重新计费：'+problem)
        offset=len(paragraphs)
        visuals.extend({**visual,'after_paragraph':int(visual.get('after_paragraph',0))+offset} for visual in candidate.get('visuals',[]))
        paragraphs.extend(candidate['paragraphs']);entries.append(entry)
        missing.extend(candidate.get('missing_materials',[]));unresolved.extend(candidate.get('unresolved_claims',[]))
        requests.extend(candidate.get('retrieval_requests',[]))
    saved.update(units=entries,completed_units={str(index):entry for index,entry in completed.items()})
    saved.pop('merge_blocker',None);save_scope(task,scope,saved,status='completed')
    manifest['argument_units']={'count':total,'step_id':scope['step_id'],'checkpointed':True,'scheduler':VERSION,
        'maximum_parallel':maximum,'dependencies':saved['dependencies']}
    local_units=[{key:deepcopy(unit[key]) for key in ('index','local_recovery_blob','provenance','derived_source_run_ids')}
        for unit in entries if unit.get('local_recovery_blob')]
    if local_units:manifest['local_argument_unit_recoveries']={'units':local_units,'status':'unverified',
        'external_api_response':False,'human_review':'pending','semantic_review':'pending'}
    return {'text':db.dumps({'paragraphs':paragraphs,'missing_materials':list(dict.fromkeys(missing)),
        'visuals':visuals,'retrieval_requests':requests[:8],'unresolved_claims':list(dict.fromkeys(unresolved))}),'unit_count':total}
