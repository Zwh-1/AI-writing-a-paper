"""Compare effective import precedence with active pinned requirements."""
import argparse,importlib.metadata as metadata,json,os,runpy,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
cli=argparse.ArgumentParser();cli.add_argument('--output',type=Path);cli.add_argument('--strict',action='store_true');args=cli.parse_args()
os.environ.setdefault('PAPER_DATA_DIR',tempfile.mkdtemp(prefix='yantai-dependency-check-'))
runpy.run_path(str(ROOT/'runner.py'),run_name='dependency_runtime')
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.markers import default_environment
installed={}
for dist in metadata.distributions():
    name=dist.metadata.get('Name')
    if name:installed.setdefault(canonicalize_name(name),dist)
environment={**default_environment(),'extra':''};conflicts=[];mismatches=[]
for name,dist in installed.items():
    for raw in dist.requires or []:
        requirement=Requirement(raw)
        if requirement.marker and not requirement.marker.evaluate(environment):continue
        target=installed.get(canonicalize_name(requirement.name))
        if not target or requirement.specifier and not requirement.specifier.contains(target.version,prereleases=True):
            conflicts.append({'package':name,'requires':raw,'installed':target.version if target else None})
for filename in ('deployment/requirements.workbench.txt','requirements-ai.lock.txt'):
    for line in (ROOT/filename).read_text(encoding='utf8').splitlines():
        if not line.strip() or line.startswith('#'):continue
        requirement=Requirement(line)
        if requirement.marker and not requirement.marker.evaluate(environment):continue
        target=installed.get(canonicalize_name(requirement.name))
        if not target or not requirement.specifier.contains(target.version,prereleases=True):
            mismatches.append({'lock':filename,'requirement':line,'installed':target.version if target else None})
result={'effective_distributions':len(installed),'dependency_conflicts':conflicts,'lock_mismatches':mismatches}
if args.output:args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps(result,ensure_ascii=False,indent=2))
raise SystemExit(1 if args.strict and (conflicts or mismatches) else 0)
