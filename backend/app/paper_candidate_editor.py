"""Remove verified duplicate candidate blocks without granting quality approval."""
from copy import deepcopy
from fastapi import HTTPException
from . import db, documents

LINKS = ('evidenceIds','sourceIds','factIds','knowledgeUnitIds','documentReadingIds','claimVersionIds')


@db.atomic
def refresh_saved_checks(pid, tid, body):
    """Reclassify saved sections at an idle checkpoint, never their content."""
    from .paper_writing import require_task, paper_hash, checkpoint, validate_request
    from .writing_agent.common import blob
    from .local_result_recheck import recheck
    task=require_task(pid,tid);output=db.loads(task.get('result'),{})
    if (task['status'] not in ('failed','cancelled','budget_blocked','incomplete')
            or output.get('complete') or not output.get('paper_sections')
            or output.get('adoption') or output.get('superseded_by_task_id')):
        raise HTTPException(409,'仅暂停在检查点且尚未完成的候选可以重新核对已保存章节')
    if body.get('checkpoint_hash')!=paper_hash(output):
        raise HTTPException(409,'候选检查点已变化，未重新核对')
    if (db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,))
            or db.one("SELECT id FROM generation_runs WHERE task_id=? AND status IN ('pending','sent') LIMIT 1",(tid,))):
        raise HTTPException(409,'任务或模型请求仍在执行，未重新核对')
    validate_request(task)
    before=deepcopy(output);receipts=[];items=[]
    for item in output['paper_sections']:
        updated,receipt=recheck(item);items.append(updated)
        if receipt:receipts.append({'section_id':item['section_id'],**receipt})
    if not receipts:
        return {'changed':False,'checkpoint_hash':paper_hash(output),'model_request':False}
    archive=blob(before);output['paper_sections']=items
    output.setdefault('local_check_revisions',[]).append({'at':db.now(),
        'previous_candidate_blob':archive,'previous_checkpoint_hash':body['checkpoint_hash'],
        'incomplete_candidate':True,'receipts':receipts})
    output['paper_hash']=None
    output['whole_paper_review_required']=True
    output['whole_paper_review']={'status':'outdated','coverage_complete':False,
        'reason':'saved_local_checks_recomputed','paper_hash':None}
    checkpoint(tid,output)
    db.audit(pid,'whole_paper_saved_local_checks_recomputed',{'task_id':tid,
        'previous_candidate_blob':archive,'receipts':receipts,'human_review':'pending'})
    return {'changed':True,'checkpoint_hash':paper_hash(output),
        'previous_candidate_blob':archive,'receipts':receipts,'model_request':False,
        'review_state':'unverified','complete':False,'whole_paper_review_required':True}


def _links(node):
    return {key: {identity for n in documents.nodes(node) for identity in n.get('attrs', {}).get(key, [])} for key in LINKS}


def _same_table(a, b):
    def rows(node):
        return [[(cell.get('attrs', {}).get('colspan',1),cell.get('attrs', {}).get('rowspan',1),documents.plain(cell))
                 for cell in row.get('content', [])] for row in node.get('content', [])]
    return rows(a) == rows(b) and bool(rows(a))


@db.atomic
def deduplicate(pid, tid, body):
    from .paper_writing import require_task, paper_hash, checkpoint, review
    from .writing_agent.common import blob
    task = require_task(pid, tid)
    output = db.loads(task.get('result'), {})
    if (task['status'] != 'succeeded' or not output.get('complete') or output.get('adoption')
            or output.get('superseded_by_task_id')):
        raise HTTPException(409, '仅已完成、未采用且无后续任务的候选可以编辑重复块')
    if body.get('paper_hash') != output.get('paper_hash') or paper_hash(output) != body.get('paper_hash'):
        raise HTTPException(409, '整篇候选内容已变化')
    operations = body.get('operations')
    note = body.get('editorial_note')
    if (not isinstance(operations, list) or not 1 <= len(operations) <= 30
            or not isinstance(note, str) or not 12 <= len(note.strip()) <= 4000):
        raise HTTPException(422, '请选择最多30组重复块并说明编辑依据')
    if db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1", (pid,)):
        raise HTTPException(409, '项目仍有执行任务，未修改候选')
    before = deepcopy(output)
    changed = set()
    receipts = []
    for op in operations:
        item = next((s for s in output['paper_sections'] if s['section_id'] == op.get('section_id')), None)
        if not item:
            raise HTTPException(422, '重复块不属于本篇候选')
        blocks = item['document']['content']
        by_id = {n.get('attrs', {}).get('nodeId'): n for n in blocks}
        keep_id, remove_id = op.get('keep_node_id'), op.get('remove_node_id')
        keep, remove = by_id.get(keep_id), by_id.get(remove_id)
        if not keep or not remove or keep_id == remove_id or keep['type'] != remove['type']:
            raise HTTPException(422, '重复块标识或类型无效')
        locked = {row['node_id'] for row in db.rows('SELECT node_id FROM locks WHERE section_id=?', (item['section_id'],))}
        removal = [remove]
        if keep['type'] == 'paragraph':
            if documents.plain(keep) != documents.plain(remove) or not documents.plain(remove).strip():
                raise HTTPException(422, '普通段落仅允许删除逐字相同的副本')
        elif keep['type'] == 'table':
            if not _same_table(keep, remove):
                raise HTTPException(422, '表格单元格、行列或合并关系不同，未删除')
            explanation = remove.get('attrs', {}).get('explanationNodeId')
            if explanation:
                other = by_id.get(explanation)
                retained = by_id.get(keep.get('attrs', {}).get('explanationNodeId'))
                if (not other or not retained or op.get('remove_explanation_node_id') != explanation
                        or body.get('acknowledge_editorial_removal') is not True
                        or other.get('attrs', {}).get('describesFigureId') != remove_id):
                    raise HTTPException(422, '重复表的说明需明确选择并保留对应来源说明')
                source, target = _links(other), _links(retained)
                if any(source[key] - target[key] for key in LINKS):
                    raise HTTPException(422, '待删除说明含保留说明没有的来源绑定')
                removal.append(other)
        else:
            raise HTTPException(422, '此入口只处理普通段落或完整原生表格的重复副本')
        source, target = _links(remove), _links(keep)
        if any(source[key] - target[key] for key in LINKS):
            raise HTTPException(422, '待删除块含保留块没有的来源绑定')
        deleted_ids = {n.get('attrs', {}).get('nodeId') for block in removal for n in documents.nodes(block)}
        if deleted_ids & locked:
            raise HTTPException(409, '重复块含用户锁定节点，未删除')
        for block in removal:
            blocks.remove(block)
        for node in documents.nodes(item['document']):
            if node['type'] == 'crossReference' and node.get('attrs', {}).get('targetId') == remove_id:
                if node.get('attrs', {}).get('nodeId') in locked:
                    raise HTTPException(409, '交叉引用已锁定，未改写')
                node['attrs']['targetId'] = keep_id
        item['text'] = documents.plain(item['document'])
        item.setdefault('writing_quality', {}).update(status='needs_review', coverage_complete=False)
        changed.add(item['section_id'])
        receipts.append({'section_id':item['section_id'],'kept_node_id':keep_id,'removed_node_ids':sorted(deleted_ids - {None})})
    archive = blob(before)
    edit = {'at':db.now(),'previous_candidate_blob':archive,'editorial_note':note.strip(),
            'operations':receipts,'human_review':'pending','semantic_review':'pending'}
    output.setdefault('candidate_editorial_edits', []).append(edit)
    output['text'] = '\n\n'.join(s['title']+'\n'+s['text'] for s in output['paper_sections'])
    output['paper_hash'] = paper_hash(output)
    output['whole_paper_review_required'] = True
    output['whole_paper_review'] = {'status':'outdated','coverage_complete':False,
                                   'paper_hash':output['paper_hash'],'reason':'candidate_editorial_edit'}
    output['review'] = review(output, db.loads(task['payload'], {})['snapshot'])
    checkpoint(tid, output)
    db.audit(pid, 'whole_paper_candidate_deduplicated', {'task_id':tid,'paper_hash':output['paper_hash'],**edit})
    return {'paper_hash':output['paper_hash'],'previous_candidate_blob':archive,'operations':receipts,
            'model_request':False,'review_state':'unverified','whole_paper_review_required':True}
