"""Persist drafts first, review independent sections with the shared HTTP limit."""
from copy import deepcopy
from time import monotonic
from fastapi import HTTPException
from . import db
from .writing_agent.common import blob, unblob, digest
from .paper_delivery_policy import policy, check


def save_draft(task, section, state, compiler_inputs, result):
    inputs = deepcopy(compiler_inputs)
    inputs['targets'] = sorted(inputs.get('targets', []))
    packet = {'version': 'paper.delivery.section.v1', 'task_id': task['id'],
              'project_id': task['project_id'], 'section_id': section['id'],
              'section': section, 'state': state, 'compiler_inputs': inputs,
              'document_hash': digest(result['document'])}
    return {**result, 'delivery_review': {'status': 'pending', 'state_blob': blob(packet),
        'document_hash': packet['document_hash'], 'quality_passed': False}}


def _review(task, item):
    from . import tasks, writing_flow, paper_writing
    check(task)
    packet = unblob(item['delivery_review']['state_blob'])
    if (packet.get('version') != 'paper.delivery.section.v1'
            or packet.get('task_id') != task['id'] or packet.get('project_id') != task['project_id']
            or packet.get('section_id') != item['section_id']
            or packet.get('document_hash') != digest(item['document'])
            or item['delivery_review'].get('document_hash') != packet['document_hash']):
        raise HTTPException(409, '延后审查检查点与当前候选不一致，未重写或丢弃原稿')
    section = packet['section']; state = packet['state']
    context = state['context']; manifest = state['manifest']
    tasks._validate_model_source_inputs(task['project_id'], manifest)
    tasks._validate_model_presend(task, manifest)
    original = deepcopy(state['data'])
    started = monotonic()
    revised, context, manifest, quality, bundle = writing_flow.finish(
        task, section, original, state['system'], context, manifest,
        lambda text: tasks.candidate_for_context(text, context), bundle=state.get('evidence_bundle'))
    state.update(data=revised, context=context, manifest=manifest,
                 writing_quality=quality, evidence_bundle=bundle)
    if revised == original:
        result = {**deepcopy(item), 'manifest': manifest, 'writing_quality': quality,
                  'evidence_bundle': bundle}
    else:
        result = tasks._compile_writing_result(task, {
            'section_id': section['id'], 'base_revision_id': item.get('base_revision_id'),
            'operation': context.get('operation', 'generate')}, section, state, packet['compiler_inputs'])
        result.update({key: item[key] for key in ('title', 'kind', 'position') if key in item})
    complete = (quality.get('semantic', {}).get('coverage_complete') is True
                and quality.get('discourse', {}).get('coverage_complete') is True)
    from .paper_delivery_policy import accelerated
    if accelerated(task):
        complete=complete and quality.get('semantic',{}).get('task_coverage',{}).get('complete') is True
    result['delivery_review'] = {'status': 'reviewed' if complete else 'incomplete',
        'state_blob': blob({**packet, 'state': state, 'document_hash':digest(result['document'])}),
        'document_hash': digest(result['document']), 'quality_passed': False,
        'scope': 'section_fact_and_discourse_checks; final_whole_paper_review_required',
        'elapsed_seconds': round(monotonic()-started, 3)}
    from .paper_plan_runtime import ensure_candidate
    return ensure_candidate(task,result,section,context)


def dependencies(task, section_id):
    from .paper_plan_runtime import from_task,dependencies as plan_dependencies
    plan=from_task(task)
    if plan:return plan_dependencies(plan,section_id)
    from .paper_delivery_policy import payload
    sections = payload(task).get('snapshot', {}).get('sections', [])
    by_id = {row['id']: row for row in sections}
    current = by_id[section_id]
    if current['kind'] in ('abstract', 'abstract_en', 'conclusion'):
        return {row['id'] for row in sections
                if row['kind'] not in ('abstract', 'abstract_en', 'conclusion')}
    result = set(db.loads(current.get('dependencies'), []))
    frontier = set(result)
    while frontier:
        new = {sid for identity in frontier if identity in by_id
               for sid in db.loads(by_id[identity].get('dependencies'), [])} - result
        result.update(new); frontier = new
    return result


def flush(task, output, required=None):
    """Only the coordinator publishes results; healthy siblings survive failures."""
    if not policy(task):
        return
    check(task)
    pending = [deepcopy(item) for item in output.get('paper_sections', [])
               if (item.get('delivery_review') or {}).get('status') == 'pending'
               and (required is None or item['section_id'] in required)]
    if not pending:
        return
    from . import paper_writing, tasks
    from .ai_runtime.parallel import run
    previous_runs={row['id'] for row in db.rows('SELECT id FROM generation_runs WHERE task_id=?',(task['id'],))}
    tasks.event(task['id'], f'并行核验已保存的 {len(pending)} 个独立章节候选', 75)

    def publish(sid, result):
        check(task)
        output['paper_sections'] = [result if item['section_id'] == sid else item
                                    for item in output['paper_sections']]
        section = next(row for row in db.loads(task['payload'])['snapshot']['sections'] if row['id'] == sid)
        checks = [row for row in output.get('section_checks', []) if row['section_id'] != sid]
        output['section_checks'] = [*checks, paper_writing.section_check(section, result)]
        timings=output.setdefault('section_timings',{}).setdefault(sid,{})
        timings['last_quality_review_elapsed_seconds']=result['delivery_review']['elapsed_seconds']
        timings['review_request_records']=sum(row['id'] not in previous_runs for row in db.rows(
            "SELECT id FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.section_id')=?",(task['id'],sid)))
        output['completed_run_ids'] = list(dict.fromkeys([*output.get('completed_run_ids', []),
            *[row['id'] for row in db.rows('SELECT id FROM generation_runs WHERE task_id=?', (task['id'],))]]))
        # Preserve durable partial-stage diagnostics written by another branch.
        live = db.one('SELECT result FROM tasks WHERE id=?', (task['id'],))
        stored = db.loads(live['result'], {}) or {}
        for key in ('writing_flow_checkpoint', 'writing_candidate_checkpoint','pending_chapter_candidate'):
            if key in stored:
                output[key] = stored[key]
        if (output.get('pending_chapter_candidate') or {}).get('section_id')==sid:
            output.pop('pending_chapter_candidate',None)
        paper_writing.checkpoint(task['id'], output)

    run(task, {row['section_id']: (lambda row=row: _review(task, row)) for row in pending},
        coordinators=True, on_result=publish)


def validate_ready(output):
    missing = [row['section_id'] for row in output.get('paper_sections', [])
               if (row.get('delivery_review') or {}).get('status') in ('pending', 'incomplete')]
    if missing:
        raise HTTPException(409, {'code': 'DELIVERY_SECTION_REVIEW_INCOMPLETE',
            'message': '章节核验尚未完整，已保留候选和有效回执；不能将待审稿计为交付完成',
            'section_ids': missing})
