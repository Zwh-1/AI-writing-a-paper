"""Current diagnostic views retain old findings without granting source support."""
from copy import deepcopy
from fastapi import HTTPException
from . import db,documents,security
from .local_result_recheck import recheck
from .writing_agent.common import digest,unblob


def predecessors(output):
    return [section for edit in output.get('candidate_editorial_edits', [])
            for section in unblob(edit['previous_candidate_blob']).get('paper_sections', [])]


def binding(item):
    return {'section_id':item['section_id'],'document_hash':digest(item['document']),
            'quality_hash':digest(item.get('writing_quality') or {})}


def current(output):
    """Recompute deterministic classifications; require exact archived overlay binding."""
    prior=predecessors(output) if output.get('candidate_editorial_edits') else []
    results={};receipts=[]
    for item in output.get('paper_sections', []):
        working=deepcopy(item);working.setdefault('manifest',{})
        updated,receipt=recheck(working,editorial_predecessors=prior)
        findings=deepcopy((updated.get('writing_quality') or {}).get('findings', []))
        if receipt:receipts.append({**binding(item),**receipt})
        for saved in output.get('local_diagnostic_projections', []):
            if (saved.get('method')!='obsolete_mapping_annotation' or saved.get('binding')!=binding(item)):
                continue
            row=saved.get('finding')
            if (row in findings and row.get('kind')=='claim_mapping_invalid'
                    and row.get('method')=='deterministic_evidence_contract'):
                findings.remove(row);receipts.append(deepcopy(saved))
        results[item['section_id']]=findings
    return results,receipts


def obsolete_mapping(task,output,run_id,finding_id):
    """Retire only a failed annotation whose exact archived paragraph was replaced."""
    import hashlib,json
    run=db.one('SELECT * FROM generation_runs WHERE id=? AND task_id=? AND project_id=?',
               (run_id,task['id'],task['project_id']))
    if not run or run['status']!='completed':raise HTTPException(422,'原始候选请求未确认完成')
    meta=db.loads(run['manifest'],{});blob=meta.get('output_blob')
    raw=security.safe_object(blob).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=blob:raise HTTPException(409,'原始候选响应哈希不符')
    value=json.loads(raw);sid=meta.get('section_id')
    item=next((s for s in output['paper_sections'] if s['section_id']==sid),None)
    row=next((r for r in (item or {}).get('writing_quality',{}).get('findings',[])
              if r.get('id')==finding_id),None)
    if (not row or row.get('kind')!='claim_mapping_invalid'
            or row.get('method')!='deterministic_evidence_contract'
            or row.get('message')!='主张定位或已读依据无效：主张原句必须在正文中唯一出现；重复原句请提供精确范围'):
        raise HTTPException(422,'仅可核对明确的旧原句定位错误')
    index=row.get('paragraph_index');paras=value.get('paragraphs',[])
    if type(index)is not int or not 0<=index<len(paras):raise HTTPException(422,'原始段落定位缺失')
    original=paras[index];spans=[s for s in original.get('claim_spans',[]) if s.get('local_id')==row.get('claim_id')]
    if len(spans)!=1 or not spans[0].get('text') or original['text'].count(spans[0]['text'])==1:
        raise HTTPException(422,'原始响应没有对应的失败论断定位')
    anchors=[]
    for prior in predecessors(output):
        if prior['section_id']!=sid or row not in prior.get('writing_quality',{}).get('findings',[]):continue
        anchors.extend(n for n in documents.nodes(prior['document'])
                       if n['type']=='paragraph' and documents.plain(n)==original['text'])
    ids={n.get('attrs',{}).get('nodeId') for n in anchors}
    if len(ids)!=1 or None in ids:raise HTTPException(422,'旧诊断未精确锚定归档段落')
    nid=next(iter(ids));nodes=list(documents.nodes(item['document']))
    matches=[n for n in nodes if n.get('attrs',{}).get('nodeId')==nid]
    if len(matches)!=1 or documents.plain(matches[0])==original['text']:
        raise HTTPException(422,'对应原段尚未被替换')
    if any(s.get('local_id')==row['claim_id'] for n in nodes for s in n.get('attrs',{}).get('claimEvidence',[])):
        raise HTTPException(422,'当前正文仍保留该论断映射，不可注销')
    return {'method':'obsolete_mapping_annotation','binding':binding(item),'finding':deepcopy(row),
            'source_run_id':run_id,'source_output_blob':blob,'original_paragraph_hash':digest(original),
            'replacement_node_id':nid,'semantic_support_unchanged':True,'coverage_unchanged':True,
            'source_support_granted':False,'new_model_requests':0}
