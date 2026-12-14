"""Exercise the real PowerShell launcher against isolated, model-free processes."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
from datetime import datetime, timezone
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECK = "if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }"
PWSH = os.environ.get('PAPER_TEST_PWSH') or shutil.which('pwsh.exe')
PYTHON = ROOT / '.runtime/python/python.exe'
pytestmark = pytest.mark.skipif(os.name != 'nt' or not PWSH or not PYTHON.is_file(), reason='Checked Windows PowerShell and local Python runtime')

RUNNER = r'''
import json,os,time,sys,hashlib
from pathlib import Path
from http.server import HTTPServer,BaseHTTPRequestHandler
root=Path(__file__).resolve().parent
data=Path(os.environ.get('PAPER_DATA_DIR') or root/'data')
mode=sys.argv[1]
def fingerprint():
 patterns=('runner.py','*.ps1','scripts/*.ps1','backend/**/*.py','frontend/src/**/*.ts','frontend/src/**/*.tsx','frontend/src/**/*.css','prompts/**/*.txt')
 paths={p for pattern in patterns for p in root.glob(pattern) if p.is_file()}
 return hashlib.sha256(json.dumps([(p.relative_to(root).as_posix(),hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(paths)],ensure_ascii=False).encode()).hexdigest()
loaded=fingerprint()
with open(os.environ['PAPER_STARTUP_EVENTS'],'a',encoding='utf-8') as stream:stream.write(mode+'\n')
if mode=='seed':
 data.mkdir(exist_ok=True,parents=True);(data/'workbench.sqlite3').write_text('fixture-only',encoding='utf-8')
elif mode=='worker':
 (root/'.runtime/worker-build.json').write_text(json.dumps({'pid':os.getpid(),'source_fingerprint':loaded}),encoding='utf-8');time.sleep(120)
elif mode=='server':
 port=int(os.environ['PAPER_PORT'])
 class Handler(BaseHTTPRequestHandler):
  def reply(self,data):
   self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps(data).encode())
  def do_POST(self):
   self.rfile.read(int(self.headers.get('Content-Length',0)));self.reply({'csrf':'fixture-csrf'})
  def do_GET(self):
   if self.path=='/api/v1/runtime/status':
    source=fingerprint();override=(root/'.runtime/load-current').exists();server=source if override else loaded
    worker_file=root/'.runtime/worker-build.json';worker=json.loads(worker_file.read_text()) if worker_file.exists() else None
    worker_fp=source if override else worker['source_fingerprint'] if worker else None
    issues=[]
    if source!=server:issues.append('source_changed_since_start')
    if not worker:issues.append('worker_unavailable')
    elif worker_fp!=server:issues.append('server_worker_build_mismatch')
    active=(root/'.runtime/active-work').exists()
    self.reply({'server':{'pid':os.getpid(),'source_fingerprint':server},'source':{'source_fingerprint':source},'workers':[{'pid':worker['pid'],'source_fingerprint':worker_fp,'status':'healthy'}] if worker else [],'readiness':{'ready':not issues,'worker_ready':bool(worker),'issues':issues},'drain':{'active_tasks':int(active),'queued_tasks':0,'inflight_requests':0}})
   else:self.reply({'status':'ok'})
  def log_message(self,*args):pass
 server=HTTPServer(('127.0.0.1',port),Handler)
 (root/'.runtime'/f'session-{port}.json').write_text(json.dumps({'pid':os.getpid(),'port':port,'data_directory':str(data),'bootstrap_token':'fixture-local-only'}),encoding='utf-8')
 server.serve_forever()
'''


class Fixture:
    def __init__(self, root):
        self.root=root;self.children=[]
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0));self.port=probe.getsockname()[1]
        self.env={**os.environ,'PAPER_PYTHON':str(PYTHON),'PAPER_PORT':str(self.port),
                  'PAPER_STARTUP_EVENTS':str(root/'events.txt')}
        self.env.pop('PAPER_DATA_DIR',None)
        for folder in ('.runtime','scripts','data','backend/app'):(root/folder).mkdir(parents=True,exist_ok=True)
        for name in ('启动论文工作台.ps1','scripts/startup-runtime.ps1','scripts/startup-services.ps1','scripts/startup_local_services.py'):
            shutil.copy2(ROOT/name,root/name)
        (root/'runner.py').write_text(RUNNER,encoding='utf-8')
        (root/'backend/app/fixture.py').write_text('# fixture source\n',encoding='utf-8')
        (root/'data/workbench.sqlite3').write_text('fixture-only',encoding='utf-8')
        (root/'data/read-cache.json').write_text(json.dumps({'managed_local':True,'port':1}),encoding='utf-8')
        (root/'启动读取缓存.ps1').write_text("param([int]$Port,[string]$DataDirectory)\n"+CHECK+"\nAdd-Content -LiteralPath $env:PAPER_STARTUP_EVENTS -Value 'optional-start'\n$taskUntil=[DateTime]::UtcNow.AddSeconds(15)\nwhile (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'release-optional')) -and [DateTime]::UtcNow -lt $taskUntil) { Start-Sleep -Milliseconds 50 }\nAdd-Content -LiteralPath $env:PAPER_STARTUP_EVENTS -Value 'optional-finish'\n",encoding='utf-8')
        (root/'scripts/重载工作台.ps1').write_text("param([int]$Port,[string]$DataDirectory)\n"+CHECK+"\nAdd-Content -LiteralPath $env:PAPER_STARTUP_EVENTS -Value 'guarded-reload'\nNew-Item -ItemType File -Path (Join-Path (Split-Path -Parent $PSScriptRoot) '.runtime/load-current') -Force | Out-Null\n",encoding='utf-8')

    def events(self):
        path=self.root/'events.txt'
        return path.read_text(encoding='utf-8-sig').splitlines() if path.exists() else []

    def command(self,*extra):
        script=str(self.root/'启动论文工作台.ps1').replace("'","''")
        return [PWSH,'-NoLogo','-NoProfile','-NonInteractive','-Command',CHECK+f"\n& '{script}' -Port {self.port} -NoBrowser "+' '.join(extra)]

    def launch(self,*extra):
        started=time.monotonic()
        # A cold launch deliberately creates long-lived children. Their inherited
        # Windows handles must not make communicate() wait for fixture workers.
        out=self.root/'launcher.stdout';err=self.root/'launcher.stderr'
        with out.open('wb') as stdout,err.open('wb') as stderr:
            job=subprocess.Popen(self.command(*extra),cwd=self.root,env=self.env,stdout=stdout,stderr=stderr,creationflags=subprocess.CREATE_NO_WINDOW)
            try:job.wait(timeout=30)
            except subprocess.TimeoutExpired:job.kill();job.wait(timeout=3);raise
        result=subprocess.CompletedProcess(self.command(*extra),job.returncode,out.read_text(encoding='utf-8-sig',errors='replace'),err.read_text(encoding='utf-8-sig',errors='replace'))
        result.elapsed=time.monotonic()-started
        return result

    def state(self):
        return json.loads((self.root/f'.runtime/processes-{self.port}.json').read_text(encoding='utf-8-sig'))

    def existing(self):
        for mode in ('server','worker'):
            self.children.append(subprocess.Popen([str(PYTHON),'-X','utf8',str(self.root/'runner.py'),mode],cwd=self.root,env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW))
        self.ready()
        state={'server_pid':self.children[0].pid,'worker_pid':self.children[1].pid,
               'runner':str(self.root/'runner.py'),'data_directory':str(self.root/'data'),
               'started_at':datetime.now(timezone.utc).isoformat()}
        (self.root/f'.runtime/processes-{self.port}.json').write_text(json.dumps(state),encoding='utf-8')
        return state

    def ready(self):
        deadline=time.monotonic()+8
        peer=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.monotonic()<deadline:
            try:
                with peer.open(f'http://127.0.0.1:{self.port}/api/v1/health',timeout=.2):return
            except OSError:time.sleep(.02)
        raise AssertionError('Isolated fixture service did not start')

    def close(self):
        (self.root/'release-optional').touch()
        state_path=self.root/f'.runtime/processes-{self.port}.json'
        ids=set()
        if state_path.exists():
            state=json.loads(state_path.read_text(encoding='utf-8-sig'));ids.update([state.get('server_pid'),state.get('worker_pid')])
        optional=self.root/f'.runtime/startup-services-{self.port}.json'
        if optional.exists():ids.add(json.loads(optional.read_text(encoding='utf-8-sig')).get('pid'))
        ids.update(child.pid for child in self.children)
        source=CHECK+'\n$taskRoot='+"'"+str(self.root).replace("'","''")+"'\n"
        for pid in ids:
            if pid:
                source+=f"$taskChild=Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}' -ErrorAction SilentlyContinue\nif ($taskChild -and $taskChild.CommandLine -and $taskChild.CommandLine.Contains($taskRoot)) {{ Stop-Process -Id {int(pid)} -Force -ErrorAction SilentlyContinue }}\n"
        subprocess.run([PWSH,'-NoProfile','-NonInteractive','-Command',source],capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        for child in self.children:
            try:child.wait(timeout=3)
            except subprocess.TimeoutExpired:child.kill();child.wait(timeout=3)


@pytest.fixture
def fixture(tmp_path):
    root=tmp_path/'中文 启动工作台';root.mkdir()
    value=Fixture(root)
    try:yield value
    finally:value.close()


def test_warm_reuse_does_not_wait_for_optional_services_or_restart_processes(fixture):
    before=fixture.existing()
    result=fixture.launch()
    assert result.returncode==0,result.stderr
    assert fixture.state()==before
    receipt=json.loads((fixture.root/f'.runtime/startup-{fixture.port}.json').read_text(encoding='utf-8-sig'))
    assert receipt['mode']=='reuse' and not receipt['seed_executed']
    assert 'seed' not in fixture.events() and 'optional-finish' not in fixture.events()
    assert '#token=' not in result.stdout


def test_existing_database_cold_start_skips_material_seed(fixture):
    result=fixture.launch()
    assert result.returncode==0,result.stderr
    fixture.ready()
    assert fixture.events().count('server')==1 and fixture.events().count('worker')==1
    assert 'seed' not in fixture.events() and 'optional-finish' not in fixture.events()


def test_first_run_still_initializes_project_once(fixture):
    (fixture.root/'data/workbench.sqlite3').unlink()
    result=fixture.launch()
    assert result.returncode==0,result.stderr
    assert fixture.events().count('seed')==1


def test_different_data_directory_is_never_reused(fixture):
    before=fixture.existing()
    other=fixture.root/'other data';other.mkdir()
    result=fixture.launch('-DataDirectory',"'"+str(other)+"'")
    assert result.returncode!=0 and 'another or unverified data directory' in result.stderr
    assert fixture.state()==before and fixture.events().count('server')==1


def test_missing_worker_is_recovered_without_restarting_server(fixture):
    before=fixture.existing();fixture.children[1].terminate();fixture.children[1].wait(timeout=3)
    result=fixture.launch()
    assert result.returncode==0,result.stderr
    assert fixture.state()['server_pid']==before['server_pid']
    assert fixture.state()['worker_pid']!=before['worker_pid']
    assert fixture.events().count('worker')==2


def test_source_change_keeps_guarded_reload_path(fixture):
    fixture.existing();time.sleep(.05)
    (fixture.root/'backend/app/fixture.py').write_text('# changed source\n',encoding='utf-8')
    result=fixture.launch()
    assert result.returncode==0,result.stderr
    assert 'guarded-reload' in fixture.events()


def test_two_cold_launches_create_one_server_and_worker(fixture):
    (fixture.root/'data/workbench.sqlite3').unlink()
    jobs=[];streams=[]
    try:
        for index in range(2):
            out=(fixture.root/f'concurrent-{index}.out').open('wb')
            err=(fixture.root/f'concurrent-{index}.err').open('wb')
            streams.extend([out,err])
            jobs.append(subprocess.Popen(fixture.command(),cwd=fixture.root,env=fixture.env,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW))
        for job in jobs:
            job.wait(timeout=30)
            assert job.returncode==0
    finally:
        for job in jobs:
            if job.poll() is None:job.kill();job.wait(timeout=3)
        for stream in streams:stream.close()
    assert fixture.events().count('seed')==1
    assert fixture.events().count('server')==1
    assert fixture.events().count('worker')==1


def test_optional_failure_does_not_fail_the_workbench(fixture):
    before=fixture.existing()
    (fixture.root/'启动读取缓存.ps1').write_text("param([int]$Port,[string]$DataDirectory)\n"+CHECK+"\nthrow 'fixture optional failure'\n",encoding='utf-8')
    result=fixture.launch()
    assert result.returncode==0,result.stderr
    assert fixture.state()==before


def test_empty_database_is_still_initialized(fixture):
    (fixture.root/'data/workbench.sqlite3').write_bytes(b'')
    result=fixture.launch()
    assert result.returncode==0,result.stderr
    assert fixture.events().count('seed')==1


def test_explicit_skip_seed_is_preserved(fixture):
    (fixture.root/'data/workbench.sqlite3').unlink()
    result=fixture.launch('-SkipSeed')
    assert result.returncode==0,result.stderr
    assert 'seed' not in fixture.events()


@pytest.mark.parametrize('relative',['frontend/src/page.ts','prompts/write.txt','backend/app/fixture.py'])
def test_content_change_with_preserved_mtime_is_detected_by_runtime_identity(fixture,relative):
    target=fixture.root/relative;target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text('original',encoding='utf-8');fixture.existing();stamp=target.stat()
    target.write_text('modified',encoding='utf-8');os.utime(target,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    result=fixture.launch();assert result.returncode==0,result.stderr
    assert 'guarded-reload' in fixture.events()


def test_version_update_never_restarts_active_work(fixture):
    before=fixture.existing();(fixture.root/'.runtime/active-work').touch()
    (fixture.root/'backend/app/fixture.py').write_text('# new version',encoding='utf-8')
    result=fixture.launch();assert result.returncode!=0
    assert 'guarded-reload' not in fixture.events();assert fixture.state()==before
    assert fixture.events().count('server')==1 and fixture.events().count('worker')==1


def test_unverifiable_frontend_is_not_reported_as_ready(fixture):
    before=fixture.existing();(fixture.root/'frontend').mkdir(exist_ok=True)
    (fixture.root/'frontend/vite.config.ts').write_text('// fixture frontend without installed build dependencies',encoding='utf-8')
    result=fixture.launch()
    assert result.returncode!=0
    error=json.loads((fixture.root/f'.runtime/startup-error-{fixture.port}.json').read_text(encoding='utf-8-sig'))
    assert '前端构建依赖缺失' in error['error']
    assert fixture.state()==before and 'guarded-reload' not in fixture.events()
    assert 'Paper Workbench is ready' not in result.stdout
