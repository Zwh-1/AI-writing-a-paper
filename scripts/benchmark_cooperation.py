"""Offline synthetic cooperation benchmark; does not measure OCR/model quality or latency."""
import argparse,hashlib,json,os,statistics,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
from isolated_runtime import prepare


def main():
    cli=argparse.ArgumentParser();cli.add_argument('--output',type=Path,required=True);cli.add_argument('--delay',type=float,default=.2);cli.add_argument('--units',type=int,default=6);cli.add_argument('--repetitions',type=int,default=3);args=cli.parse_args()
    if not 0<=args.delay<=5 or not 2<=args.units<=30 or not 1<=args.repetitions<=10:raise SystemExit('Invalid bounded benchmark parameters')
    folder=prepare()
    from fastapi.testclient import TestClient
    from app.main import app
    from app import db,tasks,security
    from app.ai_runtime import cooperation_policy,work_plan,fanout
    samples=[]
    with TestClient(app) as client:
        auth=client.post('/api/v1/session',json={'token':security.BOOTSTRAP_TOKEN});client.headers['X-CSRF-Token']=auth.json()['csrf']
        pid=client.post('/api/v1/projects',json={'title':'Offline cooperative benchmark'}).json()['id']
        def operation(index):time.sleep(args.delay);return {'index':index,'value':index*index}
        for repeat in range(args.repetitions):
            order=(False,True) if repeat%2==0 else (True,False)
            for enabled in order:
                cooperation_policy.settings({'enabled':enabled})
                for capability in ('summary','ocr','retrieval'):
                    before=time.perf_counter();operations={str(i):lambda i=i:operation(i) for i in range(args.units)}
                    if capability=='retrieval':result=fanout.run(pid,operations)
                    else:
                        task=tasks.enqueue(pid,'provider_probe',{});db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
                        result=work_plan.run(task,'benchmark',capability,operations)
                        db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],))
                    elapsed=time.perf_counter()-before
                    samples.append({'repeat':repeat,'capability':capability,'enabled':enabled,'seconds':elapsed,'result_hash':hashlib.sha256(db.dumps(result).encode()).hexdigest(),'units':len(result)})
    comparison=[]
    for capability in ('summary','ocr','retrieval'):
        rows=[row for row in samples if row['capability']==capability]
        baseline=statistics.median(row['seconds'] for row in rows if not row['enabled']);cooperative=statistics.median(row['seconds'] for row in rows if row['enabled'])
        if len({row['result_hash'] for row in rows})!=1:raise RuntimeError('Compared outputs differ')
        comparison.append({'capability':capability,'baseline_median_seconds':baseline,'cooperative_median_seconds':cooperative,'reduction_percent':100*(baseline-cooperative)/baseline,'identical_outputs':True})
    value={'scope':'offline_synthetic_delay_and_real_work_unit_storage','external_requests':0,'model_calls':0,'paid_calls':0,'delay_seconds':args.delay,'units':args.units,'repetitions':args.repetitions,'data_directory':str(folder),'comparison':comparison,'samples':samples,'limitations':['No real model/OCR/service performance measured','No quality acceptance implied','Synthetic delay is intentional; results measure overlap and local storage overhead']}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(value['comparison'],ensure_ascii=False))


if __name__=='__main__':main()
