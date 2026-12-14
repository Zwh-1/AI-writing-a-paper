"""HTTP API for versioned thesis word-count budgets."""
from fastapi import APIRouter
from . import paper_budget, security

router = APIRouter(tags=['paper-budget'])

@router.get('/projects/{pid}/budget')
def legacy_budget(pid: str):
    from .summary_billing import budget
    security.require_project(pid)
    return {**budget(pid), **get_budget(pid)}

@router.get('/projects/{pid}/word-budget')
def get_budget(pid: str):
    security.require_project(pid)
    return paper_budget.current(pid) or {'budget': None, 'counting_rule': None, 'sections': [], 'validation': None}

@router.post('/projects/{pid}/budget/revisions')
def create_budget(pid: str, body: dict):
    return paper_budget.create_draft(pid, body)

@router.put('/projects/{pid}/budget/revisions/{rid}')
def update_budget(pid: str, rid: str, body: dict):
    return paper_budget.update_draft(pid, rid, body)

@router.post('/projects/{pid}/budget/revisions/{rid}/validate')
def validate_budget(pid: str, rid: str):
    return paper_budget.validate(pid, rid)

@router.post('/projects/{pid}/budget/revisions/{rid}/suggest')
def suggest_budget(pid: str, rid: str, body: dict | None = None):
    return paper_budget.suggest(pid, rid, bool((body or {}).get('apply')))

@router.post('/projects/{pid}/budget/revisions/{rid}/confirm')
def confirm_budget(pid: str, rid: str, body: dict | None = None):
    return paper_budget.confirm(pid, rid, (body or {}).get('expected_hash'))

@router.get('/projects/{pid}/budget/revisions')
def budget_history(pid: str):
    return paper_budget.history(pid)

@router.get('/sections/{sid}/budget')
def section_budget(sid: str):
    from . import db
    row = db.one('SELECT project_id FROM sections WHERE id=?', (sid,))
    if not row:
        from fastapi import HTTPException
        raise HTTPException(404, '章节不存在')
    return paper_budget.section(row['project_id'], sid)

@router.put('/projects/{pid}/budget/counting-rules/{rid}')
def update_counting_rule(pid: str, rid: str, body: dict):
    return paper_budget.update_counting_rule(pid, rid, body)

@router.post('/projects/{pid}/budget/revisions/{rid}/transfers')
def transfer_budget(pid: str, rid: str, body: dict):
    return paper_budget.transfer(pid, rid, body)

@router.post('/projects/{pid}/budget/revisions/{rid}/restructure')
def reconcile_outline(pid: str, rid: str, body: dict):
    from .budget_outline import restructure
    return restructure(pid, rid, body)
