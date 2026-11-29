import base64,hashlib,json,os,subprocess,sys,tempfile
from functools import lru_cache
from .. import db,security
from ..config import ROOT
from . import journal
from .contracts import virtual_path,digest,ResearchStop

@lru_cache(maxsize=8)
def snapshot_hashes(run_id,checkpoint_blob,engine):
    from .checkpoint_storage import load
    image=load(checkpoint_blob,96*1024*1024)
    packet={'run_id':run_id,'resume_segment':0,'checkpoint_sequence':0,'checkpoint_snapshot_bytes':96*1024*1024,
        'tools':[],'input':{},'system':'只读取已确认研究产物，不运行模型或工具。','has_code':False,'verify_only':True}
    environment={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','PATH','COMSPEC','PATHEXT','SYSTEMDRIVE')}
    with tempfile.TemporaryDirectory(prefix='verified-research-checkpoint-') as folder:
        from pathlib import Path
        path=Path(folder)/'checkpoint.sqlite3';path.write_bytes(image);packet['checkpoint_file']=str(path)
        result=subprocess.run([sys.executable,'-I','-X','utf8',str(ROOT/'services/deepagents_worker/main.py')],input=(db.dumps(packet)+'\n').encode(),
            capture_output=True,env=environment,timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode or len(result.stdout)>1024*1024:raise ResearchStop('failed','无法从已确认检查点重读研究产物')
    return json.loads(result.stdout)['files']

def publish(task,run,path,content,refs):
    virtual_path(path)
    archive=path.startswith(('/conversation_history/','/large_tool_results/'))
    if not path.startswith('/research/') and not archive:return None
    if not isinstance(content,str) or len(content.encode('utf-8'))>(24 if archive else 2)*1024*1024:raise ResearchStop('limited','研究产物超过大小上限')
    checkpoint=db.one('SELECT checkpoint_blob,engine_fingerprint FROM deepagent_runs WHERE id=?',(run['id'],))
    if not checkpoint or not checkpoint['checkpoint_blob'] or snapshot_hashes(run['id'],checkpoint['checkpoint_blob'],checkpoint['engine_fingerprint']).get(path)!=hashlib.sha256(content.encode('utf-8')).hexdigest():
        raise ResearchStop('failed','研究产物与宿主已确认检查点不一致')
    stamp=digest(content)
    with db.transaction():
        journal.fence(task,run)
        old=db.one('SELECT * FROM deepagent_artifacts WHERE run_id=? AND path=? ORDER BY revision DESC LIMIT 1',(run['id'],path))
        if old and old['content_hash']==stamp:return old['id']
        ex=journal.execution(run,'root');identity=db.uid()
        classification='navigation' if archive else 'research_plan' if path.endswith('plan.md') else 'gap_report' if path.endswith('gaps.json') else 'research_report' if path.endswith('report.md') else 'derived_analysis'
        value={'text':content,'archive_kind':'conversation_history' if path.startswith('/conversation_history/') else 'large_tool_result'} if archive else {'text':content}
        db.execute('INSERT INTO deepagent_artifacts VALUES(?,?,?,?,?,?,?,?,?,?,?)',(identity,run['project_id'],run['id'],ex['id'],path,(old['revision']+1) if old else 1,journal.blob(value),stamp,classification,db.dumps(refs),db.now()))
        return identity
