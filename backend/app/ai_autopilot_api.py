from fastapi import APIRouter, Request
from . import security, db
from . import ai_autopilot as autopilot

router=APIRouter()

@router.get('/projects/{pid}/ai-autopilot')
def status(pid):
    security.require_project(pid)
    return autopilot.report(pid)

@router.post('/projects/{pid}/ai-autopilot')
def start(pid,body:dict):
    return autopilot.start(pid,body)

@router.post('/projects/{pid}/ai-autopilot/repair-exceptions')
def repair_exceptions(pid,body:dict):
    if body.get('original_review'):
        from .autopilot_original_review import start
        return start(pid,body)
    from .exception_repair import start
    return start(pid,body)

@router.put('/projects/{pid}/ai-autopilot')
def configure(pid,body:dict):
    security.require_project(pid)
    config=autopilot.policy(pid)
    if body.get('enabled') and not config.get('budget_limit'):raise ValueError('请先设置预算并启动一次AI托管')
    if 'enabled' in body:config['enabled']=bool(body['enabled'])
    db.set_setting('ai_autopilot_policy:'+pid,config)
    return config


@router.get('/projects/{pid}/ai-autopilot/tasks/{tid}/events')
async def events(pid: str, tid: str, request: Request, after: str = '0:0'):
    """Resumable text/event-stream with model deltas and queue diagnostics."""
    from .ai_autopilot_stream import response
    return await response(pid, tid, request, after)
