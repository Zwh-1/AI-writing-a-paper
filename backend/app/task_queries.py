"""Stable task history pagination shared by legacy and v2 entry points."""
import base64
import hashlib
from datetime import datetime,timedelta,timezone
from fastapi import HTTPException
from . import db,provider


def _decode(cursor,scope):
    try:
        if len(cursor)>1024:raise ValueError()
        value=db.loads(base64.urlsafe_b64decode(cursor+'='*(-len(cursor)%4)).decode('utf-8'))
        if not isinstance(value,dict) or value.get('scope')!=scope or not all(isinstance(value.get(k),str) and value[k] for k in ('created_at','id')):raise ValueError()
        return value
    except (ValueError,TypeError,UnicodeError):raise HTTPException(422,'任务分页游标无效或筛选范围已变化')


@db.read_session()
def page(project_id=None,summary=False,active_only=False,limit=100,cursor=None):
    scope=hashlib.sha256(db.dumps([project_id,summary,active_only]).encode()).hexdigest()[:24]
    clauses=[];args=[]
    if project_id:clauses.append('project_id=?');args.append(project_id)
    if summary and active_only:
        now=datetime.now(timezone.utc)
        clauses.append("(status IN ('queued','running') OR (status='outcome_unknown' AND updated_at>=?) OR (status IN ('failed','budget_blocked','incomplete') AND updated_at>=?))")
        args.extend([(now-timedelta(hours=24)).isoformat(),(now-timedelta(hours=6)).isoformat()])
    where=' WHERE '+' AND '.join(clauses) if clauses else ''
    total=db.one('SELECT COUNT(*) AS n FROM tasks'+where,tuple(args))['n']
    if cursor:
        last=_decode(cursor,scope)
        clauses.append('(created_at<? OR (created_at=? AND id<?))')
        args.extend([last['created_at'],last['created_at'],last['id']])
        where=' WHERE '+' AND '.join(clauses)
    fields=('id,project_id,kind,status,phase,progress,error,cancel_requested,attempt,created_at,updated_at,'
            "json_extract(payload,'$.acknowledged_at') AS acknowledged_at,json_extract(payload,'$.acknowledged_note') AS acknowledged_note") if summary else '*'
    rows=db.rows('SELECT '+fields+' FROM tasks'+where+' ORDER BY created_at DESC,id DESC LIMIT ?',(*args,limit+1))
    more=len(rows)>limit;rows=rows[:limit]
    if not summary:
        from .rule_review_receipts import receipt
    items=[{**row,'error':provider.readable_error(row['error']),
            **({'review_receipt':receipt(row)} if not summary and row['kind']=='rules_ai' else {})} for row in rows]
    next_cursor=None
    if more:
        last=rows[-1]
        next_cursor=base64.urlsafe_b64encode(db.dumps({'scope':scope,'created_at':last['created_at'],'id':last['id']}).encode()).decode().rstrip('=')
    return {'items':items,'total':total,'next_cursor':next_cursor,'has_more':more}
