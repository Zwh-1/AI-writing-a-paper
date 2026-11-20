"""Merge review groups only when the frozen protocol and output budget allow it."""

VERSION = 'review.batch_packing.v1'
OUTPUT_OVERHEAD = 1024
ITEM_OUTPUT_RESERVE = {'semantic': 384, 'discourse': 224}


def enabled(task):
    from .ai_runtime.policy import frozen
    return frozen(task).get('review_batching_version') == VERSION


def size(task, kind, base, output_limit, point_count=0):
    from .paper_delivery_policy import policy, accelerated
    if accelerated(task):
        from .paper_review_compact import RESERVE
        from . import db
        density=db.setting('review_output_density_v2:'+task['id']+':'+kind,RESERVE[kind])
        reserve=max(RESERVE[kind],density if type(density) is int else RESERVE[kind])
        points = point_count * 96 if kind == 'discourse' else 0
        return min(base * 2, max(1, (int(output_limit)-OUTPUT_OVERHEAD-points)//reserve))
    if policy(task):
        capacity=max(1,(int(output_limit)-OUTPUT_OVERHEAD-point_count*192)//ITEM_OUTPUT_RESERVE[kind])
        return min(base*2,capacity)
    if not enabled(task):
        return base
    # At most two former groups per request. Input still goes through the
    # existing exact capacity check, which halves a group if it does not fit.
    groups = max(1, (int(output_limit) - OUTPUT_OVERHEAD - point_count * 192) //
                 (ITEM_OUTPUT_RESERVE[kind] * base))
    return base * min(2, groups)


def observe(task,kind,count,reply):
    """Only increase reservations for future plans; sent plans stay frozen."""
    from .paper_delivery_policy import accelerated
    if not accelerated(task) or not count:return
    usage=reply.get('usage') or {}
    measured=usage.get('output_tokens')
    if type(measured) not in (int,float) or measured<=0:return
    from . import db
    from .ai_runtime.receipts import owner
    from .paper_review_compact import RESERVE
    import math
    if not math.isfinite(measured):return
    key='review_output_density_v2:'+task['id']+':'+kind
    with db.transaction():
        owner(task)
        previous=db.setting(key,RESERVE[kind])
        db.set_setting(key,max(previous,RESERVE[kind],math.ceil(measured/count*1.2)))


def plan(task, kind, section_id, inputs, member_ids, output_limit):
    """Keep paid group boundaries across recovery and provider reconfiguration.

    Only planning metadata is reused. Source permissions and every cached
    model response still go through the ordinary request gates.
    """
    if not enabled(task):
        return None, None
    from . import db
    from .ai_request_cache import digest
    from fastapi import HTTPException
    key = 'review_batch_plan:' + digest([task['project_id'], task['id'], section_id, kind, inputs])
    saved = db.setting(key, None)
    stage = {'semantic': 'semantic_review', 'discourse': 'discourse_review'}[kind]
    if saved is None and db.one(
            "SELECT id FROM generation_runs WHERE task_id=? AND project_id=? AND json_valid(manifest) "
            "AND json_extract(manifest,'$.section_id')=? AND json_extract(manifest,'$.writing_stage')=? "
            "AND (json_extract(manifest,'$.review_batch_plan_key')=? "
            "OR json_extract(manifest,'$.review_batch_plan_key') IS NULL) LIMIT 1",
            (task['id'], task['project_id'], section_id, stage, key)):
        raise HTTPException(409, '已有核验请求但批次计划缺失；已保留原请求，不能自动重划并重复付费')
    if saved is not None:
        if (saved.get('member_ids') != member_ids or not saved.get('sizes')
                or any(type(n) is not int or n <= 0 for n in saved['sizes'])
                or sum(saved['sizes']) != max(1, len(member_ids))):
            raise HTTPException(409, '核验批次检查点不完整，保留原请求，不能自动重划')
    return key, saved


def save(task, key, member_ids, sizes, output_limit):
    if key is None:
        return
    from . import db
    from .ai_runtime.receipts import owner
    from fastapi import HTTPException
    packet = {'version': VERSION, 'member_ids': member_ids, 'sizes': sizes,
              'output_limit': output_limit,'project_id':task['project_id'],'task_id':task['id']}
    with db.transaction():
        owner(task)
        existing = db.setting(key, None)
        if existing is not None and {k:v for k,v in existing.items() if k not in ('project_id','task_id')} != {k:v for k,v in packet.items() if k not in ('project_id','task_id')}:
            raise HTTPException(409, '同一核验输入已有不同批次计划，未重复发送')
        if existing is None or 'project_id' not in existing:
            db.set_setting(key, packet)
