import shutil,os,sys,subprocess,time,tempfile,json
from pathlib import Path
root=Path.cwd(); frozen=Path(tempfile.mkdtemp(prefix='08-isolated-',dir=root/'.runtime'))
for d in ['backend','services','prompts','scripts','skills','skill-templates','frontend/src']:
 shutil.copytree(root/d,frozen/d,ignore=shutil.ignore_patterns('__pycache__','node_modules','.venv','.git'))
for name in ['runner.py','frontend/package.json','requirements.lock.txt']:shutil.copy2(root/name,frozen/name)
os.environ['PYTHONPATH']=os.pathsep.join(str(p) for p in [frozen/'backend',frozen,root/'.runtime/advanced-deps',root/'.runtime/python-deps'])
os.environ['PAPER_DATA_DIR']=str(frozen/'sandbox')
subprocess.run([sys.executable,'-B','-c',f'from app.runtime_identity import ROOT; print(ROOT); assert ROOT=={str(frozen)!r} or str(ROOT)=={str(frozen)!r}'],check=True)
f=frozen/'fixture.json';start=0;os.environ['MANUSCRIPT_TEST_FIXTURE']=str(f)
p=subprocess.Popen([sys.executable,'-B','tests/manuscript_fixture.py'])
try:
 for i in range(150):
  if p.poll()!=None:raise RuntimeError(p.returncode)
  if f.exists() and f.stat().st_mtime>start:break
  time.sleep(.3)
 else:raise TimeoutError()
 time.sleep(2);subprocess.run(['node','tests/manuscript-browser.cjs'],check=True,timeout=200)
finally:
 p.terminate();p.wait();f.unlink(missing_ok=True)
