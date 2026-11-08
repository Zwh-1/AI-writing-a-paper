"""Stable message pagination over the task's immutable conversation catalog."""
import base64,json
from fastapi import HTTPException
from . import db,research_records as store
from .ai_contracts import digest,canonical


def freeze(task,cid):
    store.get(task['project_id'],cid,'conversation')
    rows=db.rows("SELECT id,revision,created_at FROM studio_records WHERE project_id=? AND kind='message' AND owner_id=? AND deleted_at IS NULL ORDER BY created_at,id",(task['project_id'],cid))
    value={'project_id':task['project_id'],'conversation_id':cid,'messages':rows}
    from .context_receipts import save
    return save(task,'freeze','conversation_catalog',value,scope_key=cid)


def catalog(task,cid):
    from .context_receipts import load
    row=db.one("SELECT id FROM ai_context_receipts WHERE task_id=? AND kind='conversation_catalog' AND scope_key=? ORDER BY created_at LIMIT 1",(task['id'],cid))
    if not row:raise HTTPException(409,'任务缺少冻结的会话目录，不能读取后加消息')
    return load(task['project_id'],row['id'])[1]


def page(task,cid,cursor=None,limit=50):
    if type(limit) is not int or not 1<=limit<=50:raise HTTPException(422,'历史消息每页最多50条')
    value=catalog(task,cid);identity=digest(value);at=len(value['messages'])
    if cursor:
        try:
            decoded=json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
            if decoded['catalog_hash']!=identity or decoded['project_id']!=task['project_id'] or decoded['conversation_id']!=cid:raise ValueError()
            position=tuple(decoded['before']);at=next(i for i,r in enumerate(value['messages']) if (r['created_at'],r['id'])==position)
        except (ValueError,KeyError,StopIteration,TypeError):raise HTTPException(409,'历史游标与会话快照不符')
    selected=value['messages'][max(0,at-limit):at];result=[]
    from .assistant_service import message_permissions
    for ref in selected:
        row=store.get(task['project_id'],ref['id'],'message')
        if row['owner_id']!=cid or row['revision']!=ref['revision']:raise HTTPException(409,'历史消息版本或归属已变化')
        message_permissions(task['project_id'],row['data'])
        result.append({'id':row['id'],'revision':row['revision'],'role':row['data']['role'],'text':row['data']['text'],
            'source_refs':row['data'].get('source_refs',[])})
    next_cursor=base64.urlsafe_b64encode(canonical({'project_id':task['project_id'],'conversation_id':cid,'catalog_hash':identity,
        'before':[selected[0]['created_at'],selected[0]['id']]}).encode()).decode() if selected and at>limit else None
    return {'messages':result,'next_cursor':next_cursor,'catalog_hash':identity,'complete':next_cursor is None,'evidence':False}
