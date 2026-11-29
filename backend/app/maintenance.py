"""Project maintenance is independent of a server reload's temporary drain flag."""
import time
from fastapi import HTTPException
from . import db

def project_active(pid):
    if pid is None:return False
    value=db.setting('project_maintenance:'+pid,{})
    if isinstance(value,bool):return value
    return bool(value.get('active') and value.get('expires_at',0)>time.time()) if isinstance(value,dict) else False

def require_task_admission(pid):
    if project_active(pid):raise HTTPException(409,'该项目正在进行原文解析迁移，暂不接受新任务；既有检查点和费用预留保持不变')
