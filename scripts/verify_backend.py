"""Isolated module checks with bounded runs, tail continuation and exact counts."""
import argparse,concurrent.futures,json,os,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]


def worker(selection,tag,output):
    sys.path.insert(0,str(ROOT/'tests'))
    os.environ['PAPER_TEST_OUTPUT_DIR']=str(output/'data')
    from isolated_runtime import prepare
    folder=prepare()
    import pytest
    journal=output/(tag+'.jsonl')
    class Journal:
        def emit(self,value):
            with journal.open('a',encoding='utf8') as stream:stream.write(json.dumps(value,ensure_ascii=False)+'\n')
        def pytest_collection_finish(self,session):self.emit({'type':'collection','nodeids':[item.nodeid for item in session.items]})
        def pytest_collectreport(self,report):
            if report.failed:self.emit({'type':'collection_error','nodeid':report.nodeid,'error':str(report.longrepr)})
        def pytest_runtest_logreport(self,report):
            self.emit({'type':'test','nodeid':report.nodeid,'when':report.when,'outcome':report.outcome,'duration':report.duration,
                       'error':str(report.longrepr) if report.failed else ''})
    selectors=json.loads(Path(selection).read_text(encoding='utf8'))
    return pytest.main([*selectors,'-q','--tb=short','-o','faulthandler_timeout=120','-o','cache_dir='+str(folder/'cache'),'--basetemp='+str(folder/'tmp'),'--junitxml='+str(output/(tag+'.xml'))],plugins=[Journal()])


def summarize(output):
    collected=set();latest={};collection_errors=[]
    for path in sorted(output.glob('run-*.jsonl'),key=lambda path:path.stat().st_mtime):
        tests={}
        for line in path.read_text(encoding='utf8').splitlines():
            try:event=json.loads(line)
            except ValueError:continue
            if event['type']=='collection':collected.update(event['nodeids'])
            elif event['type']=='collection_error':collection_errors.append({**event,'evidence':path.name})
            else:tests.setdefault(event['nodeid'],[]).append(event)
        for nodeid,phases in tests.items():
            outcome='failed' if any(p['outcome']=='failed' for p in phases) else 'skipped' if any(p['outcome']=='skipped' for p in phases) else 'passed' if any(p['when']=='call' and p['outcome']=='passed' for p in phases) and any(p['when']=='teardown' for p in phases) else 'unfinished'
            latest[nodeid]={'nodeid':nodeid,'outcome':outcome,'phases':phases,'evidence':path.name}
    for nodeid in collected-latest.keys():latest[nodeid]={'nodeid':nodeid,'outcome':'unobserved','phases':[]}
    counts={status:sum(item['outcome']==status for item in latest.values()) for status in ('passed','failed','skipped','unfinished','unobserved')}
    result={'collected':len(collected),'counts':counts,'collection_errors':collection_errors,
            'failures':[item for item in latest.values() if item['outcome']=='failed'],'tests':list(latest.values())}
    (output/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    return result


def verify(args):
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    modules=sorted(path.relative_to(ROOT).as_posix() for path in (ROOT/'tests').rglob('test_*.py'))
    started=time.monotonic();runs=[];ordinal=0
    def batch(selections):
        nonlocal ordinal
        work=[]
        for selection in selections:
            tag=f'run-{ordinal:04d}';ordinal+=1
            path=output/(tag+'-selection.json');path.write_text(json.dumps(selection),encoding='utf8');work.append((tag,path,selection))
        def run(item):
            tag,path,selection=item
            with (output/(tag+'.log')).open('w',encoding='utf8') as log:
                process=subprocess.Popen([sys.executable,'-X','utf8',str(Path(__file__).resolve()),'--worker',str(path),tag,str(output)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
                timeout=False
                try:code=process.wait(timeout=args.module_timeout)
                except subprocess.TimeoutExpired:process.kill();code=process.wait();timeout=True
            value={'tag':tag,'selection':selection,'exit_code':code,'timeout':timeout}
            print(json.dumps(value),flush=True);return value
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:runs.extend(pool.map(run,work))
    batch([[module] for module in modules])
    for _ in range(3):
        result=summarize(output)
        missing=[item['nodeid'] for item in result['tests'] if item['outcome'] in ('unfinished','unobserved')]
        if not missing:break
        batch([missing[index:index+3] for index in range(0,len(missing),3)])
    result=summarize(output)
    (output/'runs.json').write_text(json.dumps({'elapsed_seconds':time.monotonic()-started,'modules':len(modules),'runs':runs},ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({'collected':result['collected'],'counts':result['counts'],'collection_errors':result['collection_errors']},ensure_ascii=False),flush=True)
    return int(bool(result['collection_errors'] or any(result['counts'][key] for key in ('failed','unfinished','unobserved'))))


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--worker':raise SystemExit(worker(sys.argv[2],sys.argv[3],Path(sys.argv[4])))
    cli=argparse.ArgumentParser();cli.add_argument('--output',type=Path,required=True);cli.add_argument('--workers',type=int,default=4);cli.add_argument('--module-timeout',type=float,default=240)
    cli.add_argument('--summarize',action='store_true');args=cli.parse_args()
    if args.summarize:
        result=summarize(args.output);print(json.dumps({'collected':result['collected'],'counts':result['counts']}))
    else:raise SystemExit(verify(args))
