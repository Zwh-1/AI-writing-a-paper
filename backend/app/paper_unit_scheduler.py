"""Continuous draft/review queue with one publisher and durable unit state."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED, CancelledError
from contextvars import copy_context
from copy import deepcopy
from time import monotonic
from . import db, documents, security
from .writing_agent.common import digest


def run(task, output, payload):
    from . import tasks, paper_writing as paper, paper_delivery_graph as graph
    from .paper_work_units import execute, checkpoint_seed, key
    from .paper_delivery_policy import check
    from .ai_runtime.parallel import session, _scope
    from .ai_runtime.policy import frozen
    maximum=frozen(task)['max_parallel_checks']
    pending={};errors=[];started=monotonic();draining=False
    telemetry=output.setdefault('delivery_pipeline',{'version':'paper.pipeline.v2','units':{},'completed_units':0})
    sections={row['id']:security.require_section(row['id']) for row in payload['snapshot']['sections']}
    order=payload['generation_order']

    def current():return {row['section_id']:row for row in output['paper_sections']}

    def reviewed(item):return (item.get('delivery_review') or {}).get('status') not in ('pending','incomplete')

    def progress(message):
        items=current()
        checked=sum(reviewed(item) for item in items.values())
        telemetry.update(drafted_sections=len(items),reviewed_sections=checked,total_sections=len(order))
        percentage=5+int(85*(len(items)+checked)/max(1,2*len(order)))
        tasks.event(task['id'],message,min(90,percentage),
                    {'drafted_sections':len(items),'reviewed_sections':checked,'total_sections':len(order)})

    def dependencies(sid):
        needed=graph.dependencies(task,sid)
        kind=sections[sid]['kind']
        if kind in ('abstract','abstract_en'):
            needed|={identity for identity,row in sections.items() if row['kind']=='conclusion'}
        if kind=='abstract_en':
            from .abstract_translation import chinese_abstract
            needed.add(chinese_abstract(task['project_id'],sections[sid])['id'])
        return needed

    def invoke(sid,kind,identity,seed,item):
        # Copied contexts must not share SQLite sessions or a mutable timing book.
        read_token=db.detach_read_session()
        timing_token=paper._WORKFLOW_TIMINGS.set(None)
        try:
            def operation():
                check(task)
                if kind=='review':return graph._review(task,item)
                section=sections[sid]
                paper.validate_request(task)
                if section['kind']=='abstract_en':
                    from .abstract_translation import chinese_abstract
                    source=chinese_abstract(task['project_id'],section)
                    return paper.translate_candidate(task,section,item[source['id']],payload['instruction'])
                return tasks.writing(task,{'section_id':sid,'base_revision_id':section['current_revision_id'],
                    'rule_package_id':payload['snapshot']['rule_package_id'],
                    'operation':'revise' if payload.get('revision_source_task_id') else 'generate',
                    'instruction':payload['instruction'],'target_node_ids':[]})
            def validate(value):
                if not isinstance(value,dict) or not value.get('document') or not documents.plain(value['document']).strip():
                    raise ValueError('单元未形成有效正文，已保留其检查点与原始响应')
                paper.validate_item(task['project_id'],value)
            with db.read_session():
                return execute(task,sid,kind,identity,seed,operation,validate)
        finally:
            paper._WORKFLOW_TIMINGS.reset(timing_token)
            db.restore_read_session(read_token)

    def publish(sid,kind,identity,value,elapsed):
        check(task)
        section=sections[sid]
        value.update(title=section['title'],kind=section['kind'],position=section['position'])
        existing=current()
        existing[sid]=value
        output['paper_sections']=list(existing.values())
        output['section_checks']=[row for row in output.get('section_checks',[]) if row['section_id']!=sid]
        output['section_checks'].append(paper.section_check(section,value))
        output['completed_sections']=len(existing)
        output['revised_sections']=sum(identity in payload.get('revision_section_ids',[]) for identity in existing)
        # Restrict attribution to this section; concurrent siblings are not its usage.
        rows=db.rows("SELECT id,usage,cost FROM generation_runs WHERE task_id=? AND "
            "json_valid(manifest) AND json_extract(manifest,'$.section_id')=?",(task['id'],sid))
        runs={row['id'] for row in rows}
        output['completed_run_ids']=list(dict.fromkeys([*output.get('completed_run_ids',[]),*sorted(runs)]))
        timing=output.setdefault('section_timings',{}).setdefault(sid,{})
        timing[kind+'_elapsed_seconds']=round(elapsed,3)
        timing.update(request_count=len(rows),known_cost=sum(row['cost'] or 0 for row in rows),
                      unpriced_request_count=sum(row['cost'] is None for row in rows))
        telemetry['units'][sid+':'+kind]={'state':'completed','unit_key':key(task,sid,kind,identity),
                                       'input_hash':identity,'elapsed_seconds':round(elapsed,3)}
        telemetry['completed_units']+=1
        telemetry['elapsed_seconds']=round(monotonic()-started,3)
        output.pop('invalid_output',None)
        progress('并行写作：已保存 '+str(len(existing))+' 章，已完成 '+
                 str(sum(reviewed(item) for item in existing.values()))+' 章章节检查')
        paper.checkpoint(task['id'],output)

    with session(task), ThreadPoolExecutor(max_workers=maximum,thread_name_prefix='paper-unit') as pool:
        while True:
            check(task)
            from .task_scheduling import waiting_at_boundary, boundary
            draining=draining or waiting_at_boundary(task)
            items=current();active={(row[0],row[1]) for row in pending.values()}
            candidates=[]
            for sid in order:
                if sid in items and not reviewed(items[sid]) and (sid,'review') not in active:
                    candidates.append((sid,'review'))
            for sid in order:
                if sid in items or (sid,'draft') in active:continue
                needed=dependencies(sid)
                if all(identity in items and reviewed(items[identity]) for identity in needed):
                    candidates.append((sid,'draft'))
            if not errors and not draining:
                for sid,kind in candidates[:max(0,maximum-len(pending))]:
                    item=deepcopy(items[sid] if kind=='review' else items)
                    identity=digest([payload['snapshot_hash'],payload.get('generation_intent_revision',0),
                        sections[sid],payload['instruction'],payload.get('revision_instruction'),
                        digest(item['document']) if kind=='review' else
                        {identity:digest(items[identity]['document']) for identity in sorted(dependencies(sid))}])
                    seed=checkpoint_seed(output,sid)
                    future=pool.submit(copy_context().run,invoke,sid,kind,identity,seed,item)
                    pending[future]=(sid,kind,identity,monotonic())
                    telemetry['units'][sid+':'+kind]={'state':'running','unit_key':key(task,sid,kind,identity),
                                                     'input_hash':identity}
                    progress(('正在起草：' if kind=='draft' else '正在检查：')+sections[sid]['title'])
            if not pending:
                if errors:break
                if all(sid in items and reviewed(items[sid]) for sid in order):return
                if draining:
                    paper.checkpoint(task['id'],output)
                    boundary(task,{'completed_sections':len(items),'pipeline':'paper.pipeline.v2'})
                raise ValueError('写作单元依赖尚未满足，已保留结果，未把未审查内容计为完成')
            completed,_=wait(pending,return_when=FIRST_COMPLETED,timeout=.25)
            for future in completed:
                sid,kind,identity,stamp=pending.pop(future)
                try:
                    value=future.result()
                    publish(sid,kind,identity,value,monotonic()-stamp)
                    if kind=='review' and not reviewed(value):
                        raise ValueError('章节必要审查尚未完整，已保存单元与有效回执，不能重复循环或宣称交付')
                except CancelledError:continue
                except BaseException as error:
                    errors.append(error)
                    unit_key=key(task,sid,kind,identity)
                    header=db.setting(unit_key,{})
                    telemetry['units'][sid+':'+kind]={'state':header.get('state','blocked'),
                        'unit_key':unit_key,'input_hash':identity,'checkpoint_ref':header.get('checkpoint_ref'),
                        'error_type':type(error).__name__}
                    if header.get('checkpoint_ref'):
                        from .writing_agent.common import unblob
                        recovery=unblob(header['checkpoint_ref'])
                        for marker in ('writing_flow_checkpoint','writing_candidate_checkpoint',
                                       'pending_chapter_candidate','invalid_output'):
                            if marker in recovery and marker not in output:output[marker]=recovery[marker]
                    try:paper.checkpoint(task['id'],output)
                    except InterruptedError:pass
                    _scope(task)['stopped'].set()
                    for other in pending:other.cancel()
    if errors:
        from .ai_runtime.receipts import unacknowledged_runs
        unknown=next((error for error in errors if getattr(error,'unknown',False)),None)
        if unknown:raise unknown
        if unacknowledged_runs(task):
            from .provider import ProviderError
            raise ProviderError('流水线仍有未确认请求，已保留全部费用预留与单元结果',unknown=True) from errors[0]
        raise errors[0]
