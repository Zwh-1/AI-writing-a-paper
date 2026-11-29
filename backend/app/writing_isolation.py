"""Original-only inputs for independent regeneration; history stays stored."""
from . import db

VERSION='independent.regeneration.v2.originals_only'


def enabled(task=None,project_id=None):
    if task is None:
        from .task_transitions import active_owner
        owner=active_owner()
        if not owner or project_id is not None and owner['project_id']!=project_id:return False
        task=db.one('SELECT payload FROM tasks WHERE id=?',(owner['id'],))
    raw=(task or {}).get('payload')
    value=db.loads(raw,{}) if isinstance(raw,str) else raw or {}
    return value.get('independent_regeneration') is True


def original_evidence(item):
    payload=item.get('payload') or {}
    if payload.get('source_role')=='draft':return False
    if payload.get('file_id'):
        original=db.one('SELECT role FROM files WHERE id=?',(payload['file_id'],))
        if original and original['role']=='draft':return False
    if item.get('origin_type') in {'code','source','knowledge_unit','document_reading','author'}:return True
    return item.get('origin_type')=='artifact' and item.get('kind') in {'test_run','data_result','deployment'}
