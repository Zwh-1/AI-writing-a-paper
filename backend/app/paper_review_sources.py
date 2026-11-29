"""Lossless source batches for reviews whose full originals exceed context."""
from copy import deepcopy
from .writing_agent.common import digest

NOTE = ('本批正文完整，来源原文按预算分批提供；仅核对当前批提供的来源与正文，'
        '其他来源将由独立批次检查。不得因本批未提供其他来源就断言正文缺证或来源不存在；'
        '也不得把本批检查推广为全部外部事实已证实。coverage_complete仅表示本批实际范围读完。')


def batches(payload, fits):
    if fits(payload):return [payload]
    originals=deepcopy(payload.get('evidence') or [])
    by_id={item['id']:item for item in originals}
    # Exact shared code text must remain readable when its owner falls in a
    # different batch. Materialize only the previously verified identical lines.
    for item in originals:
        source=item.get('payload') or {};reference=source.get('exact_text_reference')
        if not reference:continue
        owner=(by_id.get(reference.get('evidence_id')) or {}).get('payload') or {}
        if not isinstance(owner.get('text'),str):return None
        start=reference['line_start']-owner['line_start'];end=reference['line_end']-owner['line_start']+1
        if start<0 or end<=start:return None
        text=''.join(owner['text'].splitlines(keepends=True)[start:end])
        if digest(text)!=reference.get('text_hash'):return None
        source['text']=text;source.pop('exact_text_reference')
    base={**payload,'evidence':[],
          'source_scope':{'mode':'lossless_original_batches','instruction':NOTE,
                          'original_ids':[e['id'] for e in originals],'batch_index':9999,'batch_count':9999}}
    if not fits(base) or not originals:return None
    def frame(items):return {**base,'evidence':items}
    parts=[]
    for original in originals:
        if fits(frame([original])):
            parts.append(original);continue
        source=original.get('payload') or {};text=source.get('text')
        if not isinstance(text,str) or not text:return None
        cursor=0
        while cursor<len(text):
            def piece(end):
                part=deepcopy(original)
                part['payload']['text']=text[cursor:end]
                part['payload']['review_original_range']={
                    'text_hash':digest(text),'char_start':cursor,'char_end':end,
                    'total_chars':len(text),'range_is_complete_original':False}
                return part
            lo=cursor+1;hi=len(text);best=cursor
            while lo<=hi:
                mid=(lo+hi)//2
                if fits(frame([piece(mid)])):best=mid;lo=mid+1
                else:hi=mid-1
            if best==cursor:return None
            # Prefer a real paragraph boundary, preserving every character.
            if best<len(text):
                boundary=text.rfind('\n',cursor,best)
                if boundary>cursor+(best-cursor)//2:best=boundary+1
            parts.append(piece(best));cursor=best
    groups=[];current=[]
    for part in parts:
        if fits(frame([*current,part])):current.append(part)
        else:
            if current:groups.append(current)
            current=[part]
    if current:groups.append(current)
    result=[]
    for index,group in enumerate(groups):
        item=frame(group)
        item['source_scope']={**base['source_scope'],'batch_index':index,'batch_count':len(groups)}
        # Batch metadata itself must also fit; leave a real unresolved scope otherwise.
        if not fits(item):return None
        result.append(item)
    return result



def passage_groups(passages, possible):
    """Plan full contiguous chapter first, then bounded overlapping groups.

    Testing every growing prefix repeatedly re-serializes all source originals.
    A fitting whole chapter has exactly the same coverage as that greedy path.
    """
    if passages and possible(passages):
        return [passages], []
    group=[];groups=[];unresolved=[]
    for passage in passages:
        if possible([*group,passage]):
            group.append(passage)
            continue
        if group:
            groups.append(group)
            overlap=group[-1:]
            group=overlap if possible([*overlap,passage]) else []
        if possible([*group,passage]):
            group.append(passage)
        else:
            unresolved.append(passage)
    if group:groups.append(group)
    return groups,unresolved


def prepared_input_estimate(task, system, payload, manifest, cfg):
    """Budget the same prompt, aliases and layout used by agent transport."""
    from .writing_agent import provider_adapter,packing
    from . import prompt_layout
    from .token_measurement import input_estimate
    prompt,metadata=provider_adapter.prepare_system(task,system,payload,manifest)
    metadata={**metadata,'prompt_layout_version':prompt_layout.version(task)}
    prompt,frame=packing.frame(payload,metadata,prompt,cfg)
    if metadata.get('prepared_collaboration_receipt_id'):
        from .agent_collaboration import deliver_snapshot
        prompt=deliver_snapshot(task,prompt,metadata['prepared_collaboration_receipt_id'])
    from . import db
    return input_estimate(prompt,db.dumps(frame),
        cfg={**cfg,'agent_transport':True})
