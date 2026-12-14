"""Pause only a verified local parser polling task for a guarded code reload."""
from datetime import datetime,timezone
import hashlib
import json
import sqlite3
import time
import urllib.request
from urllib.parse import urlsplit


def dumps(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def inspect(data,verify_remote=True):
    with sqlite3.connect((data/'workbench.sqlite3').as_uri()+'?mode=ro',uri=True) as c:
        c.row_factory=sqlite3.Row
        if c.execute("SELECT 1 FROM generation_runs WHERE status IN ('pending','sent') LIMIT 1").fetchone():raise RuntimeError('仍有在途模型请求，不能保存解析检查点更新')
        candidates=[]
        for raw in c.execute("SELECT * FROM tasks WHERE status='running' ORDER BY id"):
            task=dict(raw);payload=json.loads(task['payload'])
            if task['kind']!='parse' or not payload.get('advanced_parsing') or task['cancel_requested']:raise RuntimeError('当前运行任务不是可安全保存的本地解析查询，未停止进程')
            row=c.execute("SELECT * FROM studio_records WHERE kind='parse_result' AND project_id=? AND owner_id=? AND json_extract(data,'$.task_id')=? AND deleted_at IS NULL ORDER BY created_at DESC,rowid DESC LIMIT 1",(task['project_id'],payload['file_id'],task['id'])).fetchone()
            if not row:raise RuntimeError('缺少原解析作业记录，未停止进程')
            record=json.loads(row['data'])
            if record.get('provider')!='surya-local' or record.get('phase')!='processing' or not record.get('job_id'):raise RuntimeError('解析任务未处于已提交作业的查询阶段，未停止进程')
            saved=c.execute('SELECT protocol FROM ai_task_protocols WHERE task_id=?',(task['id'],)).fetchone()
            protocol=payload.get('ai_runtime') or (json.loads(saved['protocol']) if saved else {})
            cfg=protocol.get('cooperation',{}).get('parser_snapshot',{}).get('configuration')
            if not cfg:
                current=c.execute('SELECT value FROM settings WHERE key=?',('studio:parsing:'+task['project_id'],)).fetchone()
                cfg=json.loads(current['value']) if current else {'providers':{'surya-local':{'url':'http://127.0.0.1:8769'}}}
            provider=cfg.get('providers',{}).get('surya-local',{});base=provider.get('url','').rstrip('/');parts=urlsplit(base)
            if parts.scheme!='http' or parts.hostname not in ('127.0.0.1','localhost','::1') or parts.username or parts.path:raise RuntimeError('解析作业不是已验证的本机服务')
            original=c.execute('SELECT sha256 FROM files WHERE id=? AND project_id=?',(payload['file_id'],task['project_id'])).fetchone()
            fingerprint=hashlib.sha256(dumps(['surya-local',base,provider.get('model'),original['sha256']]).encode()).hexdigest()
            if record.get('provider_fingerprint')!=fingerprint or record.get('file_hash')!=original['sha256']:raise RuntimeError('解析原件或服务身份变化，未保存检查点')
            if verify_remote:
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(base+'/jobs/'+record['job_id'],timeout=5) as response:remote=json.load(response)
                if remote.get('job_id')!=record['job_id']:raise RuntimeError('原解析作业编号不匹配')
            candidates.append({'task_id':task['id'],'attempt':task['attempt'],'record_id':row['id'],'job_id':record['job_id'],'file_id':payload['file_id']})
        return candidates


def checkpoint(data,expected):
    current=inspect(data,verify_remote=False)
    if current!=expected:raise RuntimeError('解析执行状态已变化，未修改任务')
    c=sqlite3.connect(data/'workbench.sqlite3',timeout=10);c.row_factory=sqlite3.Row
    try:
        c.execute('BEGIN IMMEDIATE')
        if c.execute("SELECT 1 FROM generation_runs WHERE status IN ('pending','sent') LIMIT 1").fetchone():raise RuntimeError('出现了在途请求，未修改任务')
        for item in expected:
            stamp=datetime.now(timezone.utc).isoformat();tid=item['task_id']
            row=c.execute("SELECT * FROM tasks WHERE id=? AND status='running' AND attempt=?",(tid,item['attempt'])).fetchone()
            if not row:raise RuntimeError('任务执行代次已变化')
            c.execute("UPDATE tasks SET status='queued',execution_state='queued',lease_until=NULL,heartbeat=NULL,phase=?,updated_at=? WHERE id=? AND attempt=?",('服务更新：已保存原解析作业，等待继续查询',stamp,tid,item['attempt']))
            c.execute("UPDATE runtime_resource_leases SET state='unknown',updated_at=? WHERE task_id=? AND task_epoch=? AND state='active'",(time.time(),tid,item['attempt']))
            c.execute('UPDATE ai_task_execution SET next_eligible_at=NULL,updated_at=? WHERE task_id=?',(stamp,tid))
            c.execute('INSERT INTO task_events(task_id,event_type,payload,created_at) VALUES(?,?,?,?)',(tid,'progress',dumps({'phase':'服务更新：已保存原解析作业，等待继续查询','progress':row['progress'],'detail':{'job_id':item['job_id'],'resubmit':False}}),stamp))
        c.commit()
    except Exception:c.rollback();raise
    finally:c.close()
