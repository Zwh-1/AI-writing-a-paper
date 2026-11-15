from pathlib import Path
from ..config import ROOT
from .contracts import digest
import hashlib,json,time
from functools import lru_cache

SDK_VERSION='0.7.34'
def _stamp(path):
    stat=path.stat()
    # Some Windows volumes coalesce timestamps for rapid same-size writes.
    # Hash recently written files until that timestamp window has settled.
    recent=hashlib.sha256(path.read_bytes()).hexdigest() if stat.st_mtime>=time.time()-2 else None
    return (stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns,recent)

@lru_cache(maxsize=4)
def _fingerprint(files):
    return digest({str(Path(p).relative_to(ROOT)):hashlib.sha256(Path(p).read_bytes()).hexdigest() for p,_ in files})

def fingerprint():
    files=[ROOT/'deployment/requirements-deepagents.lock.txt',ROOT/'.runtime/deepagents-manifest.json',*sorted((ROOT/'services/deepagents_worker').glob('*.py')),*sorted((ROOT/'backend/app/deepagent_runtime').glob('*.py'))]
    files.extend(ROOT/'backend/app'/name for name in ('tasks.py','worker_io.py','worker_process_tree.py','db.py','provider_request.py','writing_tool_runtime.py','assistant_service.py',
        'research_cards.py','writing_retrieval.py','rule_precedence.py','rules.py',
        'writing_agent/provider_adapter.py','writing_agent/tools.py','ai_runtime/policy.py','task_agents.py','task_agent_registry.py','agent_collaboration.py',
        'mcp_integration/bridge.py','mcp_integration/executor.py','mcp_integration/billing.py',
        'mcp_integration/client.py','mcp_integration/connections.py','mcp_integration/io.py','mcp_integration/auth.py','mcp_integration/legacy_inputs.py'))
    return _fingerprint(tuple((str(p),_stamp(p)) for p in files if p.is_file()))

def status(pid=None):
    directory=ROOT/'.runtime/deepagents-deps'
    metadata=directory/f'deepagents-{SDK_VERSION}.dist-info/METADATA'
    manifest=ROOT/'.runtime/deepagents-manifest.json'
    try:
        value=json.loads(manifest.read_text(encoding='utf-8'))
        signature=(str(manifest),_stamp(manifest),_stamp(ROOT/'deployment/requirements-deepagents.lock.txt'),tuple((p,_stamp(directory/p)) for p in sorted(value['files'])))
        verified=_verify(signature)
    except (OSError,ValueError,KeyError):verified=False
    quality=quality_status(pid) if pid else {'quality_verified':False,'quality_status':'project_evaluation_required'}
    return {'installed':metadata.is_file(),'dependency_integrity_verified':verified,'sdk_version':SDK_VERSION,'isolated':True,'engine_fingerprint':fingerprint(),
        'supported_protocols':['chat_completions'],'streaming':False,**quality}

def quality_status(pid):
    from .. import db
    from ..quality_experiments import _load,report
    for row in db.rows('SELECT id,policy_blob FROM quality_experiments WHERE project_id=? ORDER BY rowid DESC',(pid,)):
        if _load(row['policy_blob']).get('axis')!='research_depth':continue
        result=report(pid,row['id'],blind=False)
        return {'quality_verified':result['quality_verified'],'quality_status':'verified' if result['quality_verified'] else 'review_required',
            'quality_experiment_id':row['id'],'human_evaluation_complete':result['human_evaluation_complete']}
    return {'quality_verified':False,'quality_status':'not_evaluated','human_evaluation_complete':False}

@lru_cache(maxsize=2)
def _verify(stamp):
    try:
        value=json.loads((ROOT/'.runtime/deepagents-manifest.json').read_text(encoding='utf-8'))
        if value['sdk']!=SDK_VERSION or value['lock_hash']!=hashlib.sha256((ROOT/'deployment/requirements-deepagents.lock.txt').read_bytes()).hexdigest():return False
        directory=(ROOT/'.runtime/deepagents-deps').resolve()
        for relative,expected in value['files'].items():
            path=(directory/relative).resolve()
            if not path.is_relative_to(directory) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:return False
        return bool(value['files'])
    except (OSError,ValueError,KeyError):return False
