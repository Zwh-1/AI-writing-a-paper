"""Source-bound visual additions to a saved candidate; never adopt or certify."""
from copy import deepcopy
from fastapi import HTTPException
from . import db,documents
from .paper_candidate_text_editor import document_hash

@db.atomic
def append(pid,tid,body):
    from .paper_writing import require_task,paper_hash,validate_request,review,checkpoint
    from .writing_agent.common import blob,digest
    from .writing_visuals import compile_proposals,preview_data
    from .writing_review_context import restore
    task=require_task(pid,tid);output=db.loads(task.get('result'),{})
    request_key=body.get('request_id');request_hash=digest(body)
    if not isinstance(request_key,str) or not 8<=len(request_key)<=100:raise HTTPException(422,'补图请求需要稳定标识')
    prior=next((r for r in output.get('candidate_visual_edits',[]) if r['request_id']==request_key),None)
    if prior:
        if prior['request_hash']!=request_hash:raise HTTPException(409,'补图请求标识已用于其他输入')
        return {**prior['receipt'],'reused':True}
    if (task['status'] not in ('succeeded','incomplete','cancelled','budget_blocked','outcome_unknown') or not output.get('complete') or output.get('adoption') or output.get('superseded_by_task_id')):raise HTTPException(409,'仅空闲完整未采用候选可以补图')
    if task['status']=='outcome_unknown' and body.get('acknowledge_possible_duplicate_charge') is not True:raise HTTPException(422,'须明确保留远端未知请求与费用预留')
    if body.get('acknowledge_unverified_edit') is not True or body.get('paper_hash')!=output.get('paper_hash') or paper_hash(output)!=body.get('paper_hash'):raise HTTPException(409,'候选版本或待审状态未确认')
    if db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,)) or db.one("SELECT id FROM generation_runs WHERE project_id=? AND status IN ('pending','sent') LIMIT 1",(pid,)):raise HTTPException(409,'仍有在途任务，未补图')
    changes=body.get('sections');note=body.get('editorial_note','')
    if not isinstance(changes,list) or not changes or not isinstance(note,str) or not 12<=len(note)<=4000:raise HTTPException(422,'补图范围或依据无效')
    validate_request(task);before=deepcopy(output);seen=set();records=[]
    for change in changes:
        sid=change.get('section_id');item=next((s for s in output['paper_sections'] if s['section_id']==sid),None)
        if not item or sid in seen or item['kind'] in ('abstract','abstract_en'):raise HTTPException(422,'补图章节无效或重复')
        seen.add(sid)
        if change.get('document_hash')!=document_hash(item['document']):raise HTTPException(409,'章节版本已变化')
        proposals=change.get('visuals')
        if not isinstance(proposals,list) or not proposals:raise HTTPException(422,'每章补图列表不能为空')
        paragraphs=[n for n in item['document']['content'] if n['type']=='paragraph'];by_id={n['attrs']['nodeId']:n for n in paragraphs}
        locked={r['node_id'] for r in db.rows('SELECT node_id FROM locks WHERE section_id=?',(sid,))}
        validated=[];targets=set()
        for p in proposals:
            n=by_id.get(p.get('after_node_id'));ids=p.get('evidence_ids',[])
            if (not n or p.get('after_node_id') in targets or n['attrs']['nodeId'] in locked or n['attrs'].get('describesFigureId') or n['attrs'].get('claimEvidence') or not ids or not set(ids)<=set(n['attrs'].get('evidenceIds',[]))):raise HTTPException(422,'图表须定位未锁定的来源说明段，不改变已有图表或精确论断跨度')
            targets.add(p['after_node_id'])
            text=''.join(x.get('text','') for x in n.get('content',[]))
            validated.append({**p,'after_paragraph':paragraphs.index(n),'explanation':text,'explanation_in_paragraph':True,'place_before_explanation':True})
        provided,_=restore(pid,item['manifest'])
        try:content,created=compile_proposals(task,{'id':sid},validated,item['document']['content'],provided,manifest=item['manifest'],local_editorial=True)
        except ValueError as error:raise HTTPException(422,str(error)) from error
        item['document']=documents.normalize({'type':'doc','content':content});item['text']=documents.plain(item['document'])
        item['manifest']['created_visual_ids']=list(dict.fromkeys(item['manifest'].get('created_visual_ids',[])+created))
        item.setdefault('writing_quality',{}).update(status='needs_review',coverage_complete=False,editorial_document_changed=True)
        records.append({'section_id':sid,'created_visual_ids':created,'document_hash':document_hash(item['document'])})
    archive=blob(before);output['paper_hash']=paper_hash(output);output['text']='\n\n'.join(s['title']+'\n'+s['text'] for s in output['paper_sections'])
    output.update(preview_data(pid,{s['section_id']:s['document'] for s in output['paper_sections']}))
    output['whole_paper_review']={**output.get('whole_paper_review',{}),'status':'outdated','coverage_complete':False,'reason':'candidate_visual_edit'};output['whole_paper_review_required']=True
    receipt={'paper_hash':output['paper_hash'],'previous_candidate_blob':archive,'operations':records,'model_request':False,'ledgers_changed':False,'human_review':'pending','requires_native_resume':True}
    output.setdefault('candidate_visual_edits',[]).append({'request_id':request_key,'request_hash':request_hash,'editorial_note':note,'receipt':receipt,'at':db.now()})
    output['review']=review(output,db.loads(task['payload'],{}).get('snapshot',{}));checkpoint(tid,output)
    db.execute("UPDATE tasks SET status='incomplete',error=?,lease_until=NULL,updated_at=? WHERE id=?",('候选图表已补充；须从同一任务完成全文审查',db.now(),tid))
    db.audit(pid,'whole_paper_candidate_visuals_added',{'task_id':tid,**receipt})
    return receipt

@db.atomic
def refresh(pid,tid,body):
    """Re-render pinned native specs with current layout; keep text and history."""
    from .paper_writing import require_task,paper_hash,validate_request,review,checkpoint
    from .writing_agent.common import blob,digest
    from .writing_visuals import preview_data
    from .writing_review_context import restore
    from .asset_service import version
    from .visual_generation import create
    from .visual_delivery import quality
    from .exports import format_config
    task=require_task(pid,tid);output=db.loads(task.get('result'),{})
    key=body.get('request_id');fingerprint=digest(body)
    if not isinstance(key,str) or not 8<=len(key)<=100:raise HTTPException(422,'图表刷新需要稳定请求标识')
    prior=next((v for v in output.get('candidate_visual_refreshes',[]) if v['request_id']==key),None)
    if prior:
        if prior['request_hash']!=fingerprint:raise HTTPException(409,'刷新标识已用于其他输入')
        return {**prior['receipt'],'reused':True}
    if (task['status'] not in ('succeeded','incomplete','cancelled','budget_blocked','outcome_unknown') or not output.get('complete') or output.get('adoption') or output.get('superseded_by_task_id')):raise HTTPException(409,'仅空闲完整未采用候选可以刷新图表')
    if task['status']=='outcome_unknown' and body.get('acknowledge_possible_duplicate_charge') is not True:raise HTTPException(422,'须明确保留远端未知请求及费用预留')
    if body.get('acknowledge_unverified_edit') is not True or body.get('paper_hash')!=output.get('paper_hash') or paper_hash(output)!=body.get('paper_hash'):raise HTTPException(409,'候选版本或待审状态未确认')
    if db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,)) or db.one("SELECT id FROM generation_runs WHERE project_id=? AND status IN ('pending','sent') LIMIT 1",(pid,)):raise HTTPException(409,'仍有在途任务，未刷新图表')
    changes=body.get('sections');note=body.get('editorial_note','')
    if not isinstance(changes,list) or not changes or not isinstance(note,str) or not 12<=len(note)<=4000:raise HTTPException(422,'刷新范围或依据无效')
    validate_request(task);before=deepcopy(output);seen=set();records=[];fmt=format_config(pid)
    for change in changes:
        sid=change.get('section_id');item=next((s for s in output['paper_sections'] if s['section_id']==sid),None)
        if not item or sid in seen or change.get('document_hash')!=document_hash(item['document']):raise HTTPException(409,'章节版本无效、重复或已变化')
        seen.add(sid);ids=change.get('node_ids')
        if not isinstance(ids,list) or not ids or len(set(ids))!=len(ids):raise HTTPException(422,'每章应明确选择不重复的图表')
        nodes={n.get('attrs',{}).get('nodeId'):n for n in item['document']['content']}
        locked={r['node_id'] for r in db.rows('SELECT node_id FROM locks WHERE section_id=?',(sid,))}
        provided,_=restore(pid,item['manifest']);available={v['id'] for v in provided};created=[]
        for nid in ids:
            n=nodes.get(nid);attrs=(n or {}).get('attrs',{});explanation=nodes.get(attrs.get('explanationNodeId'));bound=(explanation or {}).get('attrs',{}).get('evidenceIds',[])
            if not n or n['type']!='figure' or nid in locked or attrs.get('explanationNodeId') in locked or not attrs.get('evidenceIds') or not set(attrs['evidenceIds'])<=set(bound)&available:raise HTTPException(422,'仅可刷新已有、未锁定且来源绑定完整的原生图')
            old=version(pid,attrs['artifactId'],attrs.get('assetVersionId'));meta=db.loads(old['metadata'],{})
            if meta.get('generator')!='paper-visuals-v1' or not isinstance(meta.get('spec'),dict) or meta['spec'].get('kind')=='three_line_table':raise HTTPException(422,'该图不具有可重绘的原生结构')
            request={'spec':meta['spec'],'delivery_spec':meta.get('delivery_spec'),'parent_artifact_id':attrs['artifactId'],'parent_asset_version_id':old['id'],
                'source_context':{'source_artifact_id':attrs['artifactId'],'source_asset_version_id':old['id']},'request_id':'refresh_'+digest([key,sid,nid])[:56],
                'figure_purpose':meta.get('figure_purpose','design_schematic'),'explanation':meta.get('explanation',''),'related_section_ids':meta.get('related_section_ids',[sid])}
            if meta.get('visual_scope') is not None:request['visual_scope']=meta['visual_scope']
            asset=create(pid,request);m=asset['metadata'];width=min(m['delivery_spec']['width_mm'],210-float(fmt['margin_left'])-float(fmt['margin_right']),(297-float(fmt['margin_top'])-float(fmt['margin_bottom'])-20)*m['width']/m['height']);q=quality(m,width)
            if q['resolution_status']!='pass' or q['text_status']!='pass':raise HTTPException(422,'重绘后仍不满足实际排版字高或分辨率，须拆分或简化该图')
            attrs.update(artifactId=asset['id'],assetVersionId=asset['asset_version_id']);created.append(asset['id'])
            records.append({'section_id':sid,'node_id':nid,'previous_asset_version_id':old['id'],'asset_version_id':asset['asset_version_id'],'quality':q})
        item['manifest']['created_visual_ids']=list(dict.fromkeys(item['manifest'].get('created_visual_ids',[])+created))
        item.setdefault('writing_quality',{}).update(status='needs_review',coverage_complete=False,editorial_document_changed=True)
    archive=blob(before);output['paper_hash']=paper_hash(output);output.update(preview_data(pid,{s['section_id']:s['document'] for s in output['paper_sections']}))
    output['whole_paper_review']={**output.get('whole_paper_review',{}),'status':'outdated','coverage_complete':False,'reason':'candidate_visual_layout_refresh'};output['whole_paper_review_required']=True
    receipt={'paper_hash':output['paper_hash'],'previous_candidate_blob':archive,'operations':records,'model_request':False,'ledgers_changed':False,'human_review':'pending','requires_native_resume':True}
    output.setdefault('candidate_visual_refreshes',[]).append({'request_id':key,'request_hash':fingerprint,'editorial_note':note,'receipt':receipt,'at':db.now()})
    output['review']=review(output,db.loads(task['payload'],{}).get('snapshot',{}));checkpoint(tid,output)
    db.execute("UPDATE tasks SET status='incomplete',error=?,lease_until=NULL,updated_at=? WHERE id=?",('候选图表布局已刷新；须从同一任务完成全文审查',db.now(),tid))
    db.audit(pid,'whole_paper_candidate_visuals_refreshed',{'task_id':tid,**receipt})
    return receipt
