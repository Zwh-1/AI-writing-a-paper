"""Version synchronization uses content identities and live worker processes."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime,timezone

import pytest
from app import runtime_identity as identity
from test_workbench import client
from test_runtime_diagnostics import source_tree

ROOT=Path(__file__).resolve().parents[1]

def load_script(name):
    spec=importlib.util.spec_from_file_location('version_test_'+name,ROOT/'scripts'/name)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


def test_dead_process_is_not_healthy_even_with_a_fresh_heartbeat(client):
    process=subprocess.Popen([sys.executable,'-c','pass'],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));process.wait(timeout=10)
    folder=identity.heartbeat_directory();folder.mkdir(parents=True,exist_ok=True)
    now=datetime.now(timezone.utc).isoformat()
    (folder/(str(process.pid)+'.json')).write_text(json.dumps({'pid':process.pid,'loaded_at':now,'heartbeat_at':now,'source_fingerprint':'old','build_id':'old'}),'utf-8')
    rows=identity.workers();assert rows[0]['status']=='stale' and rows[0]['process_alive'] is False


def test_dead_old_build_does_not_block_a_live_current_worker(client,monkeypatch):
    now=datetime.now(timezone.utc).isoformat();folder=identity.heartbeat_directory();folder.mkdir(parents=True,exist_ok=True)
    dead=0
    (folder/'dead.json').write_text(json.dumps({'pid':dead,'loaded_at':now,'heartbeat_at':now,'source_fingerprint':'old'}),'utf-8')
    (folder/'current.json').write_text(json.dumps({'pid':os.getpid(),'loaded_at':now,'heartbeat_at':now,'source_fingerprint':'current'}),'utf-8')
    frozen={'source_fingerprint':'current','capabilities':[]}
    monkeypatch.setattr(identity,'loaded',lambda role='server':dict(frozen));monkeypatch.setattr(identity,'build_manifest',lambda **kw:dict(frozen));monkeypatch.setattr(identity,'packaged_manifest',lambda:None)
    assert identity.status()['readiness']['ready']


@pytest.mark.skipif(os.name!='nt',reason='Windows PID creation identity')
def test_pid_reuse_cannot_make_an_older_heartbeat_healthy():
    assert not identity._worker_process_alive(os.getpid(),'1970-01-01T00:00:00+00:00')


def test_reload_verification_waits_for_matching_versions_not_just_any_worker(tmp_path,monkeypatch):
    guard=load_script('runtime_reload_guard.py');monkeypatch.setattr(guard,'ROOT',tmp_path)
    data=tmp_path/'data';data.mkdir();receipt=tmp_path/'.runtime/reload.json';receipt.parent.mkdir()
    before={'data_directory':str(data),'ledger_hash':'ledger','ledger_count':0,'settings_hash':'settings','historical_unknowns':0,'prior_drain':False,'can_reload':True}
    receipt.write_text(json.dumps(before),'utf-8');monkeypatch.setattr(guard,'observe',lambda data:dict(before));monkeypatch.setattr(guard.time,'sleep',lambda seconds:None)
    calls=[]
    def request(*args,**kwargs):
        calls.append(args)
        return {'readiness':{'worker_ready':True,'issues':['server_worker_build_mismatch'] if len(calls)==1 else []},'source':{'source_fingerprint':'new'},'server':{'build_id':'new'}}
    monkeypatch.setattr(guard,'request',request);monkeypatch.setattr(sys,'argv',['guard','verify','--data',str(data),'--receipt',str(receipt)])
    assert guard.main()['verified'] and len(calls)==2


def test_frontend_identity_rejects_source_changes_during_build(tmp_path):
    root=source_tree(tmp_path);script=load_script('build_runtime_manifest.py')
    before=script.write_manifest(root,root/'.runtime/prebuild.json',frontend=True)
    file=root/'frontend/src/app.ts';stamp=file.stat();file.write_text('export const a=2;','utf-8');os.utime(file,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    with pytest.raises(ValueError,match='source identity does not match'):
        script.write_manifest(root,root/'.runtime/verified.json',reuse_source=True)
    assert json.loads((root/'frontend/public/build-info.json').read_text('utf-8'))['source_fingerprint']==before['source_fingerprint']


@pytest.mark.parametrize('relative',['frontend/src/app.ts','prompts/writing.txt','scripts/startup-runtime.ps1'])
def test_canonical_identity_detects_all_launcher_inputs_without_relying_on_mtime(tmp_path,relative):
    root=source_tree(tmp_path);target=root/relative;target.parent.mkdir(parents=True,exist_ok=True);target.write_text('before','utf-8');before=identity.build_manifest(root,include_frontend=False);stamp=target.stat()
    target.write_text('after','utf-8');os.utime(target,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    assert identity.build_manifest(root,include_frontend=False)['source_fingerprint']!=before['source_fingerprint']


def test_reload_verification_rejects_an_old_frontend_build(tmp_path,monkeypatch):
    guard=load_script('runtime_reload_guard.py');monkeypatch.setattr(guard,'ROOT',tmp_path)
    data=tmp_path/'data';data.mkdir();receipt=tmp_path/'.runtime/reload.json';receipt.parent.mkdir()
    before={'data_directory':str(data),'ledger_hash':'ledger','ledger_count':0,'settings_hash':'settings','historical_unknowns':0,'prior_drain':False,'can_reload':True}
    receipt.write_text(json.dumps(before),'utf-8');monkeypatch.setattr(guard,'observe',lambda data:dict(before))
    frontend=tmp_path/'frontend';(frontend/'dist').mkdir(parents=True);(frontend/'vite.config.ts').write_text('// fixture','utf-8');(frontend/'dist/build-info.json').write_text('{"source_fingerprint":"old"}','utf-8')
    monkeypatch.setattr(guard,'request',lambda *args,**kwargs:{'readiness':{'worker_ready':True,'issues':[]},'source':{'source_fingerprint':'new'},'server':{'build_id':'new'}})
    monkeypatch.setattr(sys,'argv',['guard','verify','--data',str(data),'--receipt',str(receipt)])
    with pytest.raises(RuntimeError,match='页面构建与当前源码不一致'):guard.main()
    assert not receipt.with_suffix('.verified.json').exists()
