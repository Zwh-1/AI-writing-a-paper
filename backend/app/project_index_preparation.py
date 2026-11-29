"""Warm immutable indexes before transactional previews and session creation."""
from functools import wraps
from . import db,security


def prepare(pid,section_id=None):
    security.require_project(pid)
    head=db.one('SELECT target_snapshot_id FROM writing_project_state WHERE project_id=?',(pid,))
    if section_id:
        section=db.one('SELECT * FROM sections WHERE id=? AND project_id=?',(section_id,pid))
        if section:
            from .section_evidence_policy import resolve
            versions=db.one('SELECT contract_heads_json FROM writing_project_state WHERE project_id=?',(pid,))
            cid=db.loads(versions['contract_heads_json'],{}).get(section_id) if versions else None
            contract=db.one('SELECT content_json FROM section_contract_versions WHERE id=? AND project_id=?',(cid,pid)) if cid else None
            policy=resolve(section,db.loads(contract['content_json'],{}) if contract else {})
            if policy['intent']=='literature' and not policy['code_required']:return None
    snapshot=head['target_snapshot_id'] if head else None
    if not snapshot:
        latest=db.one("SELECT id FROM repository_snapshots WHERE project_id=? AND state='ready' ORDER BY created_at DESC LIMIT 1",(pid,))
        snapshot=latest['id'] if latest else None
    if snapshot:
        from .project_map import ensure_snapshot
        ensure_snapshot(pid,snapshot)
    return snapshot


def before_transaction(function):
    @wraps(function)
    def wrapped(pid,*args,**kwargs):
        body=args[0] if args and isinstance(args[0],dict) else kwargs.get('body',{})
        prepare(pid,body.get('section_id') if isinstance(body,dict) else None)
        if not db.transaction_active():
            from .writing_agent.preparation import prepare_catalogue
            prepare_catalogue(pid)
        return function(pid,*args,**kwargs)
    return wrapped
