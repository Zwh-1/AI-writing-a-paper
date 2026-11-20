"""Edit candidate prose while preserving source structures and requiring a fresh review."""
import hashlib,math
from copy import deepcopy
from fastapi import HTTPException
from . import db,documents


def document_hash(doc):
    return hashlib.sha256(db.dumps(doc).encode()).hexdigest()


def _shape(node):
    if isinstance(node,list):return [_shape(n) for n in node]
    if not isinstance(node,dict):return node
    return {k:('' if k=='text' and node.get('type')=='text' else _shape(v)) for k,v in node.items()}


def _editable(node):
    return node.get('type')=='paragraph' and not set(node.get('attrs',{}))-{'nodeId','evidenceIds','sourceIds','knowledgeUnitIds','documentReadingIds'}


@db.atomic
def edit(pid,tid,body):
    from .paper_writing import require_task,paper_hash,validate_request,review,checkpoint
    from .writing_agent.common import blob
    from .paper_review_checks import word_count
    task=require_task(pid,tid);output=db.loads(task.get('result'),{})
    if (task['status'] not in ('succeeded','incomplete','cancelled','budget_blocked','outcome_unknown') or not output.get('complete') or output.get('adoption')
            or output.get('superseded_by_task_id')):
        raise HTTPException(409,'仅已完成、未采用且没有后续任务的最新候选可以编辑')
    if task['status']=='outcome_unknown' and body.get('acknowledge_possible_duplicate_charge') is not True:
        raise HTTPException(422,'远端审查结果未知；编辑须明确保留原请求费用预留，并在恢复时重新确认')
    if body.get('paper_hash')!=output.get('paper_hash') or paper_hash(output)!=body.get('paper_hash'):
        raise HTTPException(409,'候选版本已变化，未编辑')
    changes=body.get('sections');note=body.get('editorial_note')
    claim_edits=body.get('claim_span_edits',[])
    if not isinstance(claim_edits,list) or len(claim_edits)>30:
        raise HTTPException(422,'来源论断修订清单格式无效')
    if (not isinstance(changes,list) or not 1<=len(changes)<=30 or not isinstance(note,str)
            or not 12<=len(note.strip())<=4000 or body.get('acknowledge_unverified_edit') is not True):
        raise HTTPException(422,'请提供待审编辑和具体依据，不能将编辑当作人工或语义通过')
    if (db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,))
            or db.one("SELECT id FROM generation_runs WHERE project_id=? AND status IN ('pending','sent') LIMIT 1",(pid,))):
        raise HTTPException(409,'项目仍有在途任务，未修改候选')
    validate_request(task)
    before=deepcopy(output);seen=set();receipts=[];changed_abstracts={}
    expected={s['id']:s for s in db.loads(task['payload'],{}).get('snapshot',{}).get('sections',[])}
    for change in changes:
        sid=change.get('section_id');item=next((s for s in output['paper_sections'] if s['section_id']==sid),None)
        if (not item or sid in seen or item.get('kind')=='abstract_en'
                or item.get('kind')=='abstract' and body.get('acknowledge_abstract_retranslation') is not True):
            raise HTTPException(422,'章节不属于本次可编辑范围；摘要须保留中文版本与翻译绑定')
        seen.add(sid);old=item['document']
        if change.get('document_hash')!=document_hash(old):raise HTTPException(409,'章节正文版本已变化')
        try:new=documents.normalize(change['document'])
        except (KeyError,TypeError,ValueError) as error:raise HTTPException(422,'正文文档结构无效') from error
        blocks={n.get('attrs',{}).get('nodeId'):n for n in old.get('content',[])}
        new_blocks={n.get('attrs',{}).get('nodeId'):n for n in new.get('content',[])}
        if None in new_blocks or len(new_blocks)!=len(new.get('content',[])):
            raise HTTPException(422,'新增正文块必须有互不重复的标识')
        locked={r['node_id'] for r in db.rows('SELECT node_id FROM locks WHERE section_id=?',(sid,))}
        all_after={n.get('attrs',{}).get('nodeId'):n for n in documents.nodes(new) if n.get('attrs',{}).get('nodeId')}
        for n in documents.nodes(old):
            nid=n.get('attrs',{}).get('nodeId')
            if nid in locked and all_after.get(nid)!=n:raise HTTPException(409,'编辑会改变用户锁定节点')
        removed=set(blocks)-set(new_blocks)
        if removed and body.get('acknowledge_editorial_removal') is not True:
            raise HTTPException(422,'删除正文段落须明确选择并保留原候选档案')
        for nid,n in blocks.items():
            replacement=new_blocks.get(nid)
            if replacement==n:continue
            from .paper_candidate_claim_edits import correction
            corrected=correction(n,claim_edits)
            if corrected is not None:
                if replacement!=corrected:raise HTTPException(422,'修订必须保留原来源版本并精确更新论断跨度')
                if n.get('attrs',{}).get('describesFigureId'):
                    figure=blocks.get(n['attrs']['describesFigureId'])
                    if (nid not in body.get('bound_explanation_node_ids',[]) or not figure
                            or figure.get('type') not in ('table','figure')
                            or figure.get('attrs',{}).get('explanationNodeId')!=nid):
                        raise HTTPException(422,'来源论断说明必须显式关联原图表')
                continue
            bound=n.get('attrs',{}).get('describesFigureId');figure=blocks.get(bound)
            selected_bound=nid in body.get('bound_explanation_node_ids',[])
            bound_edit=(selected_bound and replacement is not None and figure is not None
                and figure.get('type') in ('table','figure')
                and figure.get('attrs',{}).get('explanationNodeId')==nid
                and n.get('type')=='paragraph'
                and not set(n.get('attrs',{}))-{'nodeId','evidenceIds','sourceIds','knowledgeUnitIds','documentReadingIds','describesFigureId'})
            if not (_editable(n) or bound_edit):raise HTTPException(422,'此入口不改变图表、带精确来源跨度的说明或其他结构块')
            if replacement is None:
                if any(c.get('type') not in ('text','hardBreak') for c in n.get('content',[])):
                    raise HTTPException(422,'删除段落包含引用或结构化内联节点')
            elif _shape(n)!=_shape(replacement):
                raise HTTPException(422,'编辑不能改变原有来源、引用、节点结构或段落类型')
        for nid,n in new_blocks.items():
            if nid in blocks:continue
            attrs=n.get('attrs',{})
            if (n.get('type')!='heading' or set(attrs)-{'nodeId','level'} or attrs.get('level') not in (2,3)
                    or not documents.plain(n).strip() or any(c.get('type')!='text' for c in n.get('content',[]))):
                raise HTTPException(422,'新增块仅限没有来源断言的二三级标题')
        for n in documents.nodes(new):
            if n.get('type')=='crossReference' and n.get('attrs',{}).get('targetId') in removed:
                raise HTTPException(422,'删除段落仍被交叉引用')
        text=documents.plain(new)
        target=expected.get(sid,{}).get('target_words')
        if not text.strip():raise HTTPException(422,'编辑后的正文为空')
        item['document']=new;item['text']=text
        if item.get('kind')=='abstract' and text!=documents.plain(old):
            changed_abstracts[sid]=documents.plain(old)
        item.setdefault('writing_quality',{}).update(status='needs_review',coverage_complete=False,editorial_document_changed=True)
        record={'section_id':sid,'previous_document_hash':document_hash(old),
            'document_hash':document_hash(new),'removed_plain_paragraph_ids':sorted(removed),'human_review':'pending','semantic_review':'pending'}
        # Generation-unit ceilings apply to candidate prose, not the rendered
        # document with retained tables, explanations and editorial headings.
        # Keep this measurement advisory; published scope/strength is checked
        # again by the mandatory whole-paper review. Unit guards stay intact.
        record.update(rendered_words=word_count(text),target_words=target)
        if target and record['rendered_words']>math.ceil(target*1.35):
            record['length_note']={'severity':'warning','scope':'rendered_document_including_tables_and_headings',
                                  'message':'完整排版字数高于章节目标，须结合原始规则的适用范围和强度审阅'}
        receipts.append(record)
    removed_translations=[]
    if changed_abstracts:
        from .writing_agent.common import digest
        for sid,old_text in changed_abstracts.items():
            matches=[s for s in output['paper_sections'] if s.get('kind')=='abstract_en'
                     and s.get('manifest',{}).get('paper_translation',{}).get('source_section_id')==sid]
            if len(matches)!=1:raise HTTPException(409,'原英文摘要的中文版本绑定不完整，未修改')
            old_translation=matches[0];binding=old_translation['manifest']['paper_translation']
            if binding.get('source_text_hash')!=digest(old_text) or binding.get('task_id')!=tid:
                raise HTTPException(409,'原英文摘要与中文版本不一致，未修改')
            removed_translations.append(old_translation['section_id'])
            output['paper_sections'].remove(old_translation)
            for key in ('recovered_translation_run_ids','local_abstract_translations'):
                if isinstance(output.get(key),dict):output[key].pop(old_translation['section_id'],None)
        output['complete']=False;output['completed_sections']=len(output['paper_sections'])
        if isinstance(output.get('section_checks'),list):
            output['section_checks']=[s for s in output['section_checks'] if s.get('section_id') not in removed_translations]
    archive=blob(before);output['paper_hash']=None if removed_translations else paper_hash(output)
    output['text']='\n\n'.join(s['title']+'\n'+s['text'] for s in output['paper_sections'])
    output['whole_paper_review']={**output.get('whole_paper_review',{}),'status':'outdated','coverage_complete':False,'reason':'candidate_text_edit'}
    output['whole_paper_review_required']=True
    output.setdefault('candidate_editorial_edits',[]).append({'at':db.now(),'previous_candidate_blob':archive,
        'editorial_note':note.strip(),'operations':receipts,'human_review':'pending','semantic_review':'pending'})
    output['review']=review(output,db.loads(task['payload'],{}).get('snapshot',{}));checkpoint(tid,output)
    db.execute("UPDATE tasks SET status='incomplete',error=?,lease_until=NULL,updated_at=? WHERE id=?",
        ('候选正文已修订；请从同一任务检查点继续完成全文审查',db.now(),tid))
    receipt={'paper_hash':output['paper_hash'],'previous_candidate_blob':archive,'operations':receipts,
        'model_request':False,'ledgers_changed':False,'review_state':'unverified','whole_paper_review_required':True,
        'requires_native_resume':True,'task_status':'incomplete',
        'translation_regeneration_required':bool(removed_translations),'removed_translation_section_ids':removed_translations}
    db.audit(pid,'whole_paper_candidate_text_edited',{'task_id':tid,**receipt})
    return receipt


@db.atomic
def hold_before_first_review(pid,tid,expected_hash,*,allow_checkpointed_review=False):
    """Fence an idle complete candidate for editing before any review is sent."""
    from .paper_writing import require_task,paper_hash,checkpoint
    from .writing_agent.common import blob
    task=require_task(pid,tid);output=db.loads(task.get('result'),{});payload=db.loads(task['payload'],{})
    if (task['status']!='running' or not output.get('complete') or output.get('adoption')
            or output.get('superseded_by_task_id') or output.get('paper_hash')!=expected_hash
            or paper_hash(output)!=expected_hash):
        return {'held':False,'reason':'not_at_complete_running_checkpoint'}
    if {s['section_id'] for s in output['paper_sections']}!=set(payload.get('generation_order',[])):
        return {'held':False,'reason':'section_coverage_incomplete'}
    reviews=db.rows("SELECT id,status,cost FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.paper_hash')=? AND status NOT IN ('rejected','failed_before_send')",(tid,expected_hash))
    if reviews:
        known=set((output.get('whole_paper_review') or {}).get('run_ids',[]))
        if not allow_checkpointed_review:return {'held':False,'reason':'review_already_started'}
        if any(r['status']!='completed' or r['cost'] is None or r['id'] not in known for r in reviews):
            return {'held':False,'reason':'review_requests_not_at_checkpoint'}
    if db.one("SELECT id FROM generation_runs WHERE task_id=? AND status IN ('pending','sent') LIMIT 1",(tid,)):
        return {'held':False,'reason':'model_request_in_flight'}
    previous=blob(deepcopy(output))
    note={'at':db.now(),'paper_hash':expected_hash,'previous_candidate_blob':previous,
          'reason':'apply_source_corrections_at_completed_review_boundary' if reviews else 'apply_source_corrections_before_first_whole_review',
          'model_request_interrupted':False,'human_review':'pending','semantic_review':'pending'}
    output['editorial_checkpoint']=note
    checkpoint(tid,output)
    db.execute("UPDATE tasks SET status='incomplete',cancel_requested=1,lease_until=NULL,error=?,updated_at=? WHERE id=? AND attempt=? AND status='running'",
        ('完整候选已保存，待写入源码修订后从原任务继续全文审查',db.now(),tid,task['attempt']))
    db.audit(pid,'whole_paper_editorial_checkpoint_held',{'task_id':tid,**note})
    return {'held':True,'task_id':tid,**note,'ledgers_changed':False,'requires_native_resume':True}
