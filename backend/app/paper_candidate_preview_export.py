"""Read-only native candidate snapshots for visibly unreviewed document previews."""
from copy import deepcopy
from fastapi import HTTPException
from . import db,documents,security

NOTE='候选预览：全文审查尚未完成'


def prepare(pid,options,*,reviewed=False):
    from .paper_writing import require_task,paper_hash,validate_request,invalid_checkpoint_candidates
    from .export_checks import freeze
    from .writing_agent.common import digest
    if (options.get('mode','draft')!='draft' or options.get('format','docx')!='docx'
            or options.get('include_submission_copy') is not False or options.get('preserve_template')):
        raise HTTPException(422,'候选预览仅允许带未审标识的草稿Word/PDF，不生成提交副本')
    security.require_project(pid)
    task=require_task(pid,options.get('reviewed_candidate_task_id') if reviewed else options.get('candidate_preview_task_id'))
    output=db.loads(task.get('result'),{});payload=db.loads(task['payload'],{})
    if (task['status'] in ('queued','running') or not output.get('complete') or output.get('adoption')
            or output.get('superseded_by_task_id')):
        raise HTTPException(409,'请先保存当前完整且未采用的候选再预览')
    review=output.get('whole_paper_review') or {}
    if not reviewed and review.get('status')=='completed' and review.get('coverage_complete'):
        raise HTTPException(409,'全文审查已完成，请按草稿采用后使用常规导出')
    if reviewed:
        from .paper_delivery_graph import validate_ready
        from .paper_review_checks import hard_blockers
        from .paper_review_identity import receipt_current
        validate_ready(output)
        from .paper_writing import review as current_review
        local_report=current_review(output,payload.get('snapshot',{}))
        if (task['status']!='succeeded' or review.get('status')!='completed'
                or review.get('coverage_complete') is not True
                or review.get('paper_hash')!=output.get('paper_hash') or hard_blockers(review)
                or any(row.get('severity') in ('error','blocker') for row in local_report.get('findings',[]))
                or not receipt_current(pid,review)):
            raise HTTPException(409,'模型审查回执未完整覆盖当前无硬阻塞候选，不能导出模型审查草稿')
    current=paper_hash(output)
    expected_hash=options.get('reviewed_candidate_hash') if reviewed else options.get('candidate_preview_hash')
    if current!=output.get('paper_hash') or current!=expected_hash:
        raise HTTPException(409,'候选版本已变化，未导出预览')
    expected={s['id']:s for s in payload.get('snapshot',{}).get('sections',[])}
    if (invalid_checkpoint_candidates(output,expected)
            or {s['section_id'] for s in output['paper_sections']}!=set(payload.get('generation_order',[]))):
        raise HTTPException(409,'候选章节契约或覆盖范围不完整')
    validate_request(task)
    frozen=freeze(pid);sections={s['id']:s for s in frozen['sections']}
    revisions={};cited=set();evidence_ids=set()
    for item in output['paper_sections']:
        sid=item['section_id']
        if sid not in sections:raise HTTPException(409,'候选章节已不在当前提纲中')
        doc=deepcopy(item['document']);rid='candidate:'+digest(doc)[:24]
        revisions[sid]={'id':rid,'section_id':sid,'parent_id':item.get('base_revision_id'),
            'document':db.dumps(doc),'text':item['text'],'kind':'model_reviewed_candidate_draft' if reviewed else 'unadopted_candidate_preview',
            'task_id':task['id'],'created_at':db.now()}
        sections[sid]['current_revision_id']=rid
        for n in documents.nodes(doc):
            attrs=n.get('attrs',{})
            if n['type']=='citation':cited.add(attrs.get('citationId'))
            evidence_ids.update(attrs.get('evidenceIds',[]))
        evidence_ids.update(item.get('manifest',{}).get('evidence_versions',{}))
    if cited-set(frozen['references']):raise HTTPException(409,'候选预览包含尚未解析的原生引用')
    frozen['sections']=[sections[s['section_id']] for s in sorted(output['paper_sections'],key=lambda s:(s['position'],s['section_id']))]
    frozen['revisions']=revisions
    # No adopted citation/revision records are invented or written. The normal
    # renderer resolves the candidate's native reference ids against the library.
    for key in ('citations','knowledge_links','citation_reading_links','reading_citation_reviews'):
        frozen[key]=[]
    note='模型审查草稿：仍需作者复核，未作人工批准' if reviewed else NOTE
    frozen['findings']=[{'revision_id':None,'result':'unknown','message':note}]
    frozen['project_evidence']={eid:row for eid in evidence_ids
        if (row:=db.one('SELECT * FROM evidence_items WHERE project_id=? AND id=?',(pid,eid)))}
    frozen['settings']['frontmatter:'+pid]={'cover_enabled':True,'declaration_enabled':False,'cover':None,'declaration':None}
    preview={'source_task_id':task['id'],'paper_hash':current,'unadopted':True,
        'whole_review_status':(output.get('whole_paper_review') or {}).get('status'),
        'whole_review_complete':reviewed,'human_review':'pending','model_requests_sent':0,
        'live_manuscript_changed':False,'required_cover_note':note}
    frozen['research_trace']={'candidate_preview':preview,
        'source_manifests':{s['section_id']:s.get('manifest',{}) for s in output['paper_sections']},
        'interpretation':'仅渲染已保存候选；模型审查与人工批准分别记录，不是正式提交副本'}
    frozen['graph_wiki']={'objects':[],'candidate_preview':True}
    from .academic_standards import report as bibliography_report
    standards=frozen['settings']['academic_standards:'+pid]
    bibliography=bibliography_report([frozen['references'][i] for i in cited],standards)
    from .paper_format import resolve
    formatting=resolve(pid,package=frozen['package'],settings=frozen['settings'].get('format:'+pid) or {},project=frozen['project'])
    writing_report={'sentence_mapping':[],'whole_paper_review':review,'human_review':'pending'} if reviewed else None
    return {'snapshot':frozen,'snapshot_id':digest([pid,current,frozen['settings']]),'mode':'draft',
        'writing_report':writing_report,'candidate_preview':preview,
        'checks':{'writing':preview,'bibliography':bibliography,'format_conflicts':formatting['conflicts'],
                  'visual_verification':'not_run','candidate_preview':True}}
