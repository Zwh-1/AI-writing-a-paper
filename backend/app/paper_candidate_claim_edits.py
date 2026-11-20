"""Explicit source-bound claim corrections retain provenance and invalidate support."""
from copy import deepcopy
from fastapi import HTTPException
from .writing_evidence_quality import text_hash


def correction(node, selections):
    """Compute the exact permitted replacement, without granting semantic support."""
    nid=node.get('attrs',{}).get('nodeId')
    chosen=[s for s in selections if isinstance(s,dict) and s.get('node_id')==nid]
    if not chosen:return None
    attrs=node.get('attrs',{});claims=attrs.get('claimEvidence')
    texts=[n for n in node.get('content',[]) if n.get('type')=='text']
    if (node.get('type')!='paragraph' or not texts or not isinstance(claims,list) or not claims
            or set(attrs)-{'nodeId','evidenceIds','sourceIds','knowledgeUnitIds','documentReadingIds','describesFigureId','claimEvidence'}):
        raise HTTPException(422,'此来源跨度需要按原正文结构重新标注，不能使用单文本修订入口')
    before=texts[0]['text'];by_id={c.get('local_id'):c for c in claims}
    if len(by_id)!=len(claims):raise HTTPException(422,'来源跨度标识不唯一')
    replacements={}
    for selected in chosen:
        identity=selected.get('local_id');claim=by_id.get(identity);new=selected.get('text')
        if (not claim or identity in replacements or not isinstance(new,str) or not new.strip() or len(new)>4000
                or selected.get('previous_text_hash')!=claim.get('text_hash')):
            raise HTTPException(409,'待修订的原论断版本不匹配')
        replacements[identity]=new
    ordered=sorted(claims,key=lambda c:c.get('start_cp',-1));end=0
    for claim in ordered:
        start,stop=claim.get('start_cp'),claim.get('end_cp')
        if (type(start) is not int or type(stop) is not int or not end<=start<stop<=len(before)
                or before[start:stop]!=claim.get('text') or text_hash(claim['text'])!=claim.get('text_hash')
                or claim.get('rendered_start_cp',start)!=start or claim.get('rendered_end_cp',stop)!=stop):
            raise HTTPException(409,'原来源跨度无法逐字定位，未修订')
        end=stop
    result=deepcopy(node);after=before
    for claim in reversed(ordered):
        if claim['local_id'] in replacements:
            after=after[:claim['start_cp']]+replacements[claim['local_id']]+after[claim['end_cp']:]
    next(n for n in result['content'] if n['type']=='text')['text']=after
    shift=0
    for claim in sorted(result['attrs']['claimEvidence'],key=lambda c:c['start_cp']):
        previous_length=claim['end_cp']-claim['start_cp'];claim['start_cp']+=shift
        if claim['local_id'] in replacements:
            claim['text']=replacements[claim['local_id']];claim['text_hash']=text_hash(claim['text'])
            claim['support']='not_checked'
            claim['method']='deterministic_mapping'
            for key in ('human_approval','quote_verified'):
                if key in claim:claim[key]=False
            if 'model_judgment' in claim:claim['model_judgment']='unknown'
        claim['end_cp']=claim['start_cp']+len(claim['text'])
        claim['rendered_start_cp']=claim['start_cp'];claim['rendered_end_cp']=claim['end_cp']
        shift+=len(claim['text'])-previous_length
    return result
