"""Resume a priced, archived length failure only after native author acknowledgement."""
from . import db,security

POLICY='smaller_review_groups.v1'


def confirmed(task,section_id):
    from .ai_runtime.receipts import acknowledged_run_ids
    acknowledged=acknowledged_run_ids(task);result=[]
    if not acknowledged:return result
    for row in db.rows("SELECT id,status,cost,manifest FROM generation_runs WHERE task_id=? AND project_id=? AND status='completed_invalid' AND cost IS NOT NULL",(task['id'],task['project_id'])):
        meta=db.loads(row['manifest'],{})
        if (row['id'] not in acknowledged or meta.get('stage')!='paper_chunk'
                or meta.get('section_id')!=section_id or not meta.get('output_blob')
                or int(meta.get('task_attempt',0))>=task.get('attempt',0)):continue
        saved=db.loads(security.safe_object(meta['output_blob']).read_text(encoding='utf8'),{})
        if saved.get('finish')!='length':continue
        result.append({'run_id':row['id'],'scope_id':meta.get('scope_id')})
    return result


def permits(task,old,manifest):
    if (manifest.get('review_length_recovery_policy')!=POLICY
            or manifest.get('stage') not in ('paper_chunk','paper_chunk_coverage','paper_chunk_severity_repair')
            or old['id'] not in manifest.get('review_length_recovery_run_ids',[])):return False
    count=manifest.get('review_recovery_passage_count')
    total=manifest.get('review_recovery_original_count')
    if type(count) is not int or type(total) is not int or total<2 or not 0<count<=total//2:return False
    return any(r['run_id']==old['id'] for r in confirmed(task,manifest.get('section_id')))


def plan_groups(passages, possible, revision, failures, *, recover_changed_scope=False):
    """Split only exact failed scopes; keep completed sibling input keys stable.

    Rebuild the original plan and recursively replace the groups that really
    failed. Historical parent failures reproduce their original split, so a
    later child failure never changes the already reviewed sibling groups.
    """
    from .paper_review_sources import passage_groups
    from .writing_agent.common import digest
    failed={row['scope_id'] for row in failures if row.get('scope_id')}
    groups,unresolved=passage_groups(passages,possible)
    if recover_changed_scope and failed and not any(
            digest([revision,[row['node_id'] for row in group]]) in failed for group in groups):
        # A prose correction gives every group in this chapter a new revision.
        # Rebuild a reproducible smaller plan only for explicitly acknowledged,
        # priced length failures. The old receipt is never reused as coverage.
        recovered=[]
        for group in groups:
            if len(group)<2:
                recovered.append(group);continue
            maximum=max(1,min(6,len(group)//2))
            parts,missing=passage_groups(group,lambda values:len(values)<=maximum and possible(values))
            unresolved.extend(missing);recovered.extend(parts)
        groups=recovered
    def expand(group):
        scope=digest([revision,[row['node_id'] for row in group]])
        if scope not in failed or len(group)<2:return [group]
        maximum=max(1,min(6,len(group)//2))
        parts,missing=passage_groups(group,lambda values:len(values)<=maximum and possible(values))
        unresolved.extend(missing)
        return [leaf for part in parts for leaf in expand(part)]
    return [leaf for group in groups for leaf in expand(group)],unresolved
