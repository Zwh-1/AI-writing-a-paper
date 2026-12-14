from copy import deepcopy
from .. import documents,db
from .models import Draft
from .common import fail

def document(data,current=None,targets=None,locks=None,references=None,evidence_ids=None,*,pid=None,context=None,manifest=None,task=None):
    # A known source ID can be classified without altering one character of
    # prose. Unknown IDs still fail, and independent annotation must verify it.
    normalized=Draft.model_validate(data).model_dump();permitted_evidence=set(evidence_ids or []);books={r['id'] for r in references or []};corrections=[]
    for paragraph in normalized.get('paragraphs',[]):
        refs=paragraph.get('reference_ids',[])
        if not isinstance(refs,list):continue
        misplaced=[r for r in refs if r in permitted_evidence and r not in books]
        if misplaced:
            paragraph['reference_ids']=[r for r in refs if r not in misplaced];paragraph['evidence_ids']=list(dict.fromkeys([*paragraph.get('evidence_ids',[]),*misplaced]))
            corrections.append({'local_id':paragraph.get('local_id'),'kind':'known_evidence_ids_classified_separately_from_bibliography','evidence_ids':misplaced,'prose_changed':False,'semantic_support':'not_granted'})
    from ..citation_placement import candidate_location_problem, legacy_citation_content
    location_problem=candidate_location_problem(normalized)
    if location_problem:fail('CITATION_LOCATION_REQUIRED',location_problem)
    draft=Draft.model_validate(normalized).model_dump();draft['field_corrections']=corrections;ids=[p['local_id'] for p in draft['paragraphs']]
    if context and context.get('chapter_materials'):
        from ..chapter_visual_plans import candidate_problem
        full_generation=not targets and (manifest or {}).get('operation',context.get('operation'))=='generate'
        problem=candidate_problem(draft,context,require_figures=full_generation)
        if problem:fail('INVALID_PROJECT_VISUAL_LINK',problem)
    if len(set(ids))!=len(ids):fail('INVALID_DRAFT','候选段落标识重复')
    permitted={r['id']:r for r in references or []};content=[];proposals=[];quality_findings=[]
    if context:
        from ..section_evidence_policy import claim_findings
        quality_findings.extend(claim_findings(draft['paragraphs'],context))
    for p in draft['paragraphs']:
        if set(p['evidence_ids'])-permitted_evidence:fail('INVALID_EVIDENCE','候选关联了未提供的来源编号')
        if set(p['reference_ids'])-set(permitted):fail('INVALID_REFERENCE','候选引用了未提供原文依据的书目')
        if p.get('claim_spans') or p.get('citation_intents'):
            if pid is None or context is None:fail('PRECISE_CONTEXT_REQUIRED','精确引用需要实际发送上下文及项目身份，不能退回段尾引用')
            from ..writing_evidence_quality import compile_paragraph
            result=compile_paragraph(pid,p,context,manifest)
            content.append(result['node']);proposals.extend(result['citation_proposals']);quality_findings.extend(result['findings'])
            continue
        children=[{'type':'text','text':p['text']}];source_ids=[];unit_ids=[];reading_ids=[]
        for ref in dict.fromkeys(p['reference_ids']):
            children.append({'type':'citation','attrs':{'nodeId':db.uid(),'citationId':ref}});source_ids.extend(permitted[ref]['source_ids'])
            unit_ids.extend(permitted[ref].get('knowledge_unit_ids',[]))
            reading_ids.extend(permitted[ref].get('document_reading_ids',[]))
        children=legacy_citation_content(p['text'],children[1:])
        attrs={'nodeId':db.uid()}
        if p['evidence_ids']:attrs['evidenceIds']=p['evidence_ids']
        if source_ids:attrs['sourceIds']=list(dict.fromkeys(source_ids))
        if unit_ids:attrs['knowledgeUnitIds']=list(dict.fromkeys(unit_ids))
        if reading_ids:attrs['documentReadingIds']=list(dict.fromkeys(reading_ids))
        content.append({'type':'paragraph','attrs':attrs,'content':children})
    new_paragraph_ids=[node['attrs']['nodeId'] for node in content]
    old=(current or {}).get('content',[]);targets=set(targets or []);locks=set(locks or [])
    if targets:
        positions=[i for i,n in enumerate(old) if n.get('attrs',{}).get('nodeId') in targets]
        if not positions or len(positions)!=len(targets) or positions!=list(range(min(positions),max(positions)+1)):fail('INVALID_SELECTION','定向修改需要当前连续段落')
        if any(n['type']!='paragraph' or n.get('attrs',{}).get('nodeId') in locks or documents.visual_paragraph(n) for n in old[min(positions):max(positions)+1]):fail('LOCKED','选区包含锁定、图文关联、交叉引用或非段落内容，请使用润写或手动编辑',409)
        content=old[:min(positions)]+content+old[max(positions)+1:]
    else:
        for i,n in enumerate(old):
            if n['type']!='paragraph' or n.get('attrs',{}).get('nodeId') in locks or documents.visual_paragraph(n):content.insert(min(i,len(content)),n)
    draft['citation_proposals']=proposals
    draft['evidence_quality_findings']=quality_findings
    draft['missing_materials']=list(dict.fromkeys([*draft['missing_materials'],*[finding['message'] for finding in quality_findings]]))
    if any(row.get('visual_plan_ids') for row in draft['paragraphs']):
        if not task or pid is None or context is None:fail('VISUAL_TASK_REQUIRED','项目图表计划必须在受控写作任务中编译')
        from ..chapter_visual_plans import proposals as planned_proposals
        from ..writing_visuals import compile_proposals
        actual={row['id']:row for row in context.get('evidence',[]) if isinstance(row,dict) and row.get('id') in permitted_evidence}
        observed=[actual.get(eid,{'id':eid}) for eid in permitted_evidence]
        content,created=compile_proposals(task,context['section'],planned_proposals(draft,context,new_paragraph_ids),content,observed,manifest=manifest)
        draft['created_visual_ids']=created
        # The complete picture coverage is validated before publishing any assets.
        planned={row['id'] for row in (context.get('chapter_materials') or {}).get('visual_plans',[])}
        used={pid for row in draft['paragraphs'] for pid in row.get('visual_plan_ids',[])}
        draft['unused_visual_plan_ids']=sorted(planned-used)
    result=documents.normalize({'type':'doc','content':content})
    if task and (manifest or {}).get('paper_plan'):
        from ..paper_plan_runtime import review_document,arrange_document
        result=arrange_document(task,context['section'],result,draft,new_paragraph_ids,manifest,context)
        review_document(task,context['section'],result,context,manifest)
    if (manifest or {}).get('selection_scope'):
        from ..writing_task_context import verify_candidate
        verify_candidate(result,current,manifest['selection_scope'])
    return result,draft
