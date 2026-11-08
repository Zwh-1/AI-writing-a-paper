"""Deterministic selection within an already frozen and authorized catalog."""
from .ai_contracts import digest,canonical
from fastapi import HTTPException


def name(tool):return (tool.get('function') or tool).get('name')


def select(task,purpose,frozen_catalog,question,required_tools=(),budget=24000):
    from .parsers import tokens
    words=set(tokens(question).split());required=set(required_tools)
    available={name(t):t for t in frozen_catalog}
    if required-set(available):raise HTTPException(409,{'code':'REQUIRED_TOOL_UNAVAILABLE','message':'必需工具不在当前授权目录内'})
    ranked=sorted(frozen_catalog,key=lambda t:(name(t) not in required,
        -len(words&set(tokens(canonical(t)).split())),name(t)))
    selected=[];deferred=[];used=0;reasons={}
    for tool in ranked:
        identity=name(tool);size=len(canonical(tool).encode())
        relevant=bool(words&set(tokens(canonical(tool)).split()))
        if used+size>budget:
            if identity in required:raise HTTPException(409,{'code':'TOOL_CATALOG_TOO_LARGE','message':'必需工具定义超过输入预算'})
            deferred.append({'name':identity,'reason':'budget'});continue
        if identity not in required and not relevant:
            deferred.append({'name':identity,'reason':'unrelated'});continue
        selected.append(tool);used+=size;reasons[identity]='required' if identity in required else 'question_relevance'
    receipt={'version':'task_catalog_v1','catalog_hash':digest(frozen_catalog),'schema_hash':digest(selected),'purpose':purpose,
        'selected_aliases':[name(t) for t in selected],'required':sorted(required),'reasons':reasons,'bytes':used,'deferred':deferred}
    if task:
        from .task_transitions import active_owner
        owner=active_owner()
        if owner and owner['id']==task['id']:
            from .context_receipts import save
            receipt['receipt_ref']=save(task,purpose,'tool_catalog',{'selection':receipt,'selected':selected,'catalog_hash':digest(frozen_catalog)},scope_key=digest([purpose,question,frozen_catalog]))
    return selected,receipt


def discover(catalog,query,limit=8):
    selected,receipt=select(None,'discovery',catalog,query,budget=16000)
    selected,overflow=selected[:max(1,min(8,limit))],selected[max(1,min(8,limit)):]
    receipt.update(selected_aliases=[name(t) for t in selected],schema_hash=digest(selected),bytes=sum(len(canonical(t).encode()) for t in selected))
    receipt['deferred'].extend({'name':name(t),'reason':'discovery_limit'} for t in overflow)
    receipt['reasons']={name(t):receipt['reasons'][name(t)] for t in selected}
    return selected,receipt
