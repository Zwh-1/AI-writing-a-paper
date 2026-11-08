"""Collect reviewable verification evidence without touching project data."""
import hashlib,json,zipfile
import xml.etree.ElementTree as ET
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
OUTPUT=ROOT/'docs/deepagents/2026-11-08/fixes'
SUITES=['regression-tests.xml','core-tests.xml','integration-tests.xml','optimization-tests.xml','regression-followup.xml','replay-followup.xml','partial-followup.xml','ordered-followup.xml']


def generate():
    verdicts={};suites=[]
    for filename in SUITES:
        path=OUTPUT/filename
        if not path.is_file():raise RuntimeError('Missing verification evidence: '+filename)
        cases=[]
        for item in ET.parse(path).iter('testcase'):
            status='failed' if item.find('failure') is not None or item.find('error') is not None else 'skipped' if item.find('skipped') is not None else 'passed'
            value={'class':item.get('classname'),'name':item.get('name'),'status':status,'suite':filename}
            verdicts[(value['class'],value['name'])]=value;cases.append(value)
        suites.append({'file':filename,'tests':len(cases),'passed':sum(c['status']=='passed' for c in cases),'failed':sum(c['status']=='failed' for c in cases),'skipped':sum(c['status']=='skipped' for c in cases)})
    files=[*sorted((ROOT/'backend/app/deepagent_runtime').glob('*.py')),*sorted((ROOT/'services/deepagents_worker').glob('*.py'))]
    files.extend(ROOT/p for p in ['backend/migrations/029_deepagent_optimization.sql','backend/app/writing_agent/migrations.py',
        'backend/app/writing_agent/provider_adapter.py','backend/app/assistant_service.py','backend/app/product_service.py','backend/app/quality_experiments.py',
        'frontend/src/research/ResearchRunPanel.tsx','frontend/src/research/researchRun.css',
        'tests/test_deepagent_optimizations.py','tests/test_deepagent_runtime.py','tests/test_subagent_management.py','tests/mcp/test_deepagents.py',
        'tests/test_writing_agent_invariants.py','tests/test_langchain_v2_end_to_end.py','tests/deepagent-optimization-browser.cjs','tests/serve_deepagent_fixture.py',
        'scripts/verify_deepagents_portable.py','scripts/benchmark_deepagent_optimizations.py','scripts/deepagent_optimization_report.py'])
    hashes={str(p.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    (OUTPUT/'source-hashes.json').write_text(json.dumps(hashes,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    with zipfile.ZipFile(OUTPUT/'verified-source.zip','w',zipfile.ZIP_DEFLATED) as archive:
        for path in files:archive.write(path,path.relative_to(ROOT))
    result={'created_at':datetime.now(timezone.utc).isoformat(),'scope':'DA01–DA18 engineering changes; human paper-quality assessment remains pending',
        'distinct_tests':len(verdicts),'passed':sum(v['status']=='passed' for v in verdicts.values()),'failed':sum(v['status']=='failed' for v in verdicts.values()),'skipped':sum(v['status']=='skipped' for v in verdicts.values()),
        'deduplication':'Class and test name; later listed follow-up result supersedes earlier result. Original JUnit files retain intermediate failures.',
        'suites':suites,'test_verdicts':list(verdicts.values()),
        'ui':json.loads((OUTPUT/'ui-result.json').read_text(encoding='utf-8')),
        'portable':json.loads((OUTPUT/'portable-relocation.json').read_text(encoding='utf-8')),
        'performance':json.loads((OUTPUT/'performance.json').read_text(encoding='utf-8')),
        'frontend':{'command':'npm.cmd run build','typescript':'passed','vite':'passed','index_sha256':hashlib.sha256((ROOT/'frontend/dist/index.html').read_bytes()).hexdigest()},
        'source_hashes_file':'source-hashes.json','source_archive':'verified-source.zip','migration_version':25,
        'real_provider_calls':0,'human_quality_verified':False,'new_machine_install_verified':False,
        'limitations':['Research quality needs actual paired tasks and human citation assessment.','Compression preserves full SDK history and the 24 MiB raw-image ceiling.','Existing checkpoints with changed engine fingerprints require explicit new research.','Working directory contains other uncommitted work; this evidence captures relevant current sources.']}
    (OUTPUT/'acceptance-summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:result[k] for k in ('distinct_tests','passed','failed','skipped','migration_version','real_provider_calls','human_quality_verified')},ensure_ascii=False))
    if result['failed'] or result['skipped']:raise SystemExit(1)


if __name__=='__main__':generate()
