"""Receipt-backed chapter reading before either whole-chapter or unit drafting."""
from copy import deepcopy
from fastapi import HTTPException
from . import db, documents, security, provider

SYSTEM=('为本次写作选择必须补读的论文章节。provided_sections登记写作输入已有的当前章和依赖章，其他章只有目录和导航。'
        '目录不是证据；无需补读时返回空数组。只返回JSON {"chapter_read_requests":['
        '{"section_id":"目录ID","revision_id":"目录版本","node_ids":[],"reason":"与本次任务的关系"}]}。'
        'node_ids为空表示完整章，否则读取指定完整段落；每轮最多3章，最多2轮。'
        '补读旧稿只用于连贯性，不能据此证明实测结果。不得请求目录以外的版本。')


def _provided(context):
    current=context.get('current_section_context')
    return [*context.get('related_sections',[]),*context.get('chapter_readings',[]),
            *([current] if isinstance(current,dict) else [])]


def _full_read(context, entry):
    return any(row.get('section_id')==entry['section_id'] and row.get('revision_id')==entry['revision_id']
               and isinstance(row.get('text'),str) and row.get('partial') is False
               and row.get('scope') in ('full_required_dependency','full_manuscript_section','requested_full_section')
               for row in _provided(context))


def _planning_context(context, section, catalogue):
    """Choose unread chapters from navigation; do not resend all source text."""
    def summary(row):
        return {key:deepcopy(row[key]) for key in ('section_id','revision_id','title','scope','partial') if key in row} | {
            'node_ids':[p['node_id'] for p in row.get('paragraphs',[]) if p.get('node_id')]}
    return {'operation':'plan_chapter_reading','section':context.get('section',section),
            'instruction':context.get('instruction',''),'paper_plan':context.get('paper_plan',[]),
            'section_catalogue':catalogue,
            'provided_sections':[summary(row) for row in _provided(context)],
            'chapter_readings':[summary(row) for row in context.get('chapter_readings',[])]}


def expand(pid, context, manifest, requests):
    """Only exact frozen catalogue versions and complete author blocks may enter."""
    if not isinstance(requests,list) or len(requests)>3:raise HTTPException(422,'每轮最多补读3章')
    catalogue={r['section_id']:r for r in context.get('section_catalogue',[])}
    additions=[]
    from .writing_agent.provenance import revision_permissions
    for request in requests:
        if not isinstance(request,dict) or set(request)-{'section_id','revision_id','node_ids','reason'}:
            raise HTTPException(422,'章节补读契约无效')
        sid=request.get('section_id');entry=catalogue.get(sid)
        if not entry or request.get('revision_id')!=entry['revision_id']:raise HTTPException(409,'补读章节不在冻结目录内')
        sec=security.require_section(sid)
        if sec['project_id']!=pid or sec['state']=='archived' or sec['current_revision_id']!=entry['revision_id']:
            raise HTTPException(409,'章节补读版本已变化')
        revision_permissions(pid,entry['revision_id'])
        ids=request.get('node_ids',[])
        if not isinstance(ids,list) or len(ids)>30 or any(not isinstance(n,str) for n in ids) or len(set(ids))!=len(ids):
            raise HTTPException(422,'补读段落标识无效')
        reason=request.get('reason','')
        if not isinstance(reason,str) or not reason.strip() or len(reason)>1000:raise HTTPException(422,'补读须说明原因')
        rev=documents.current(sec);blocks=db.loads(rev['document'],{}).get('content',[])
        selected=[{'paragraph_index':i,'node_id':n.get('attrs',{}).get('nodeId'),'text':documents.plain(n)}
                  for i,n in enumerate(blocks) if not ids or n.get('attrs',{}).get('nodeId') in ids]
        if ids and {p['node_id'] for p in selected}!=set(ids):raise HTTPException(409,'补读段落不属于指定版本')
        provided={**context,'chapter_readings':[*context.get('chapter_readings',[]),*additions]}
        if _full_read(provided,entry):continue
        if ids:
            covered={p['node_id'] for row in _provided(provided)
                     if row.get('section_id')==sid and row.get('revision_id')==rev['id']
                     for p in row.get('paragraphs',[])}
            selected=[row for row in selected if row['node_id'] not in covered]
            if not selected:continue
        additions.append({'section_id':sid,'revision_id':rev['id'],'title':sec['title'],
            'scope':'requested_whole_paragraphs' if ids else 'requested_full_section','paragraphs':selected,
            'text':'\n'.join(p['text'] for p in selected) if ids else rev['text'],
            'reason':reason,'partial':bool(ids),'evidence':False})
    # Atomic in memory: errors above cannot leave half of a round provided.
    for row in additions:
        context.setdefault('chapter_readings',[]).append(row)
        manifest.setdefault('chapter_readings',[]).append({k:deepcopy(v) for k,v in row.items() if k not in ('text','paragraphs') } |
            {'node_ids':[p['node_id'] for p in row['paragraphs']], 'content_hash':security.put_blob(row['text'].encode())})
        manifest.setdefault('related_revisions',{})[row['section_id']]=row['revision_id']
    summary=context.get('paper_context',{})
    summary['requested_read_section_ids']=sorted({r['section_id'] for r in context.get('chapter_readings',[])})
    manifest.setdefault('paper_context',{}).update(requested_read_section_ids=summary['requested_read_section_ids'],
        requested_readings=deepcopy(manifest.get('chapter_readings',[])))
    return additions


def apply_plan(task, section, context, manifest, requests, *, run_id=None, round_index=0,
               planning_source='chapter_reading'):
    rows=expand(task['project_id'],context,manifest,requests)
    from .tasks import _validate_model_source_inputs, _validate_model_presend
    _validate_model_source_inputs(task['project_id'],manifest)
    _validate_model_presend(task,manifest)
    trace=deepcopy(manifest.get('chapter_reading_trace',[]))
    trace.append({'round':round_index,'run_id':run_id,'requests':deepcopy(requests),
                  'loaded_sections':[row['section_id'] for row in rows],
                  'planning_source':planning_source})
    manifest['chapter_reading_trace']=trace
    context['chapter_reading_status']={'rounds':len(trace),'maximum_rounds':2,'scope':'actual_readings_only',
        'notice':'未读取目录仍待核对；不得声称全文已通读'}
    return rows


def prepare(task, section, state):
    context=state['context'];manifest=state['manifest']
    if not context.get('section_catalogue'):return state
    from .writing_flow import _cached_call, _stage_budget
    trace=deepcopy(manifest.get('chapter_reading_trace',[]))
    start_round=len(trace)
    if trace and not trace[-1].get('loaded_sections'):
        rounds=range(start_round,start_round)
    else:
        rounds=range(start_round,2)
    with provider.attempt_budget(2):
        for index in rounds:
            unread=[row for row in context['section_catalogue'] if not _full_read(context,row)]
            if not unread:
                if not trace:
                    from .tasks import _validate_model_source_inputs, _validate_model_presend
                    _validate_model_source_inputs(task['project_id'],manifest);_validate_model_presend(task,manifest)
                break
            reply=_cached_call(task,SYSTEM,_planning_context(context,section,unread),manifest,stage='chapter_read_plan',index=index)
            value=provider.parse_json(reply['text'])
            if not isinstance(value,dict) or 'chapter_read_requests' not in value:raise HTTPException(422,'章节阅读计划无效，原响应已保留')
            requests=value['chapter_read_requests']
            rows=apply_plan(task,section,context,manifest,requests,
                            run_id=reply.get('run_id'),round_index=index)
            trace=manifest['chapter_reading_trace']
            budget=_stage_budget(state['system'],context,manifest)
            if budget['input_upper_bound']+budget['reserved_output']+state['format_repair_input_reserve']>budget['context_limit']:
                raise HTTPException(422,{'code':'CHAPTER_READING_CONTEXT_EXCEEDED','message':'补读的完整原文超过写作预算，未裁剪原文或继续起草','reading_trace':trace})
            if not rows:break
    context['chapter_reading_status']={'rounds':len(trace),'maximum_rounds':2,'scope':'actual_readings_only',
        'notice':'未读取目录仍待核对；不得声称全文已通读'}
    return {**state,'context':context,'manifest':manifest}
