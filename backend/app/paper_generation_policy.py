"""New ordinary manuscripts use dependency-bound parallel drafting.

This protocol changes draft scheduling only. It does not opt into delivery
limits, change quality policy, or upgrade existing resumable tasks.
"""
VERSION='paper.generation.pipeline.v1'


def enabled(task):
    from .ai_runtime.policy import frozen
    from .paper_delivery_policy import policy
    runtime=frozen(task)
    flow=runtime.get('writing_flow_policy') or {}
    return (task.get('kind')=='write_paper' and runtime.get('paper_generation_version')==VERSION
            and policy(task) is None and flow.get('enabled') is True
            and flow.get('semantic_review') is True)


def scheduled(task):
    from .paper_delivery_policy import accelerated
    return enabled(task) or accelerated(task)


def defer_review(task):
    from .paper_delivery_policy import policy
    return task.get('kind')=='write_paper' and (enabled(task) or bool(policy(task)))


def draft_context(task,output,section_id,items,required):
    """Persist the real inputs before dispatch, so a resumed draft is identical."""
    from .writing_agent.common import blob,unblob,digest
    from . import db
    from .paper_writing import checkpoint,validate_item
    from fastapi import HTTPException
    body=db.loads(task['payload'],{})
    stamp=digest([body['snapshot_hash'],body.get('generation_intent_revision',0),
                  body.get('instruction'),body.get('revision_instruction')])
    records=output.setdefault('generation_inputs',{})
    previous=records.get(section_id)
    if previous and previous.get('input_stamp')==stamp:
        packet=unblob(previous['context_blob'])
        if (packet.get('version')!=VERSION or packet.get('task_id')!=task['id']
                or packet.get('section_id')!=section_id or packet.get('input_stamp')!=stamp):
            raise HTTPException(409,'起草上下文检查点与任务不一致')
        pinned={row['section_id']:row for row in packet['sections']}
        if not required<=set(pinned):raise HTTPException(409,'起草上下文缺少必要上游章节')
        for sid,row in pinned.items():
            validate_item(task['project_id'],row)
            if sid not in items or digest(items[sid]['document'])!=digest(row['document']):
                raise HTTPException(409,'起草使用的上游候选已变化，已保留原始响应，未另发请求')
        return pinned
    from .paper_plan_runtime import from_task
    planned=from_task(task) is not None
    selected={sid:row for sid,row in items.items()
              if (row.get('delivery_review') or {}).get('status') not in ('pending','incomplete') and (not planned or sid in required)}
    if not required<=set(selected):raise HTTPException(409,'必要上游章节尚未完成，不能派发起草')
    packet={'version':VERSION,'task_id':task['id'],'section_id':section_id,
            'input_stamp':stamp,'sections':list(selected.values())}
    records[section_id]={'input_stamp':stamp,'context_blob':blob(packet)}
    checkpoint(task['id'],output)
    return selected
