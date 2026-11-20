"""Synthetic local scaling observations. No model, network or user database."""
import argparse,json,os,runpy,tempfile,time,tracemalloc,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
cli=argparse.ArgumentParser();cli.add_argument('--output',type=Path,required=True);args=cli.parse_args()
args.output.parent.mkdir(parents=True,exist_ok=True)
os.environ['PAPER_DATA_DIR']=tempfile.mkdtemp(prefix='local-runtime-',dir=args.output.parent)
os.environ['PAPER_SESSION_DIR']=os.environ['PAPER_DATA_DIR']
runpy.run_path(str(ROOT/'runner.py'),run_name='local_benchmark_runtime')
from app import db,security,task_queries
from app.rule_job_progress import RuleJobProgress
from app.query_observer import observe
db.init();tracemalloc.start();measurements=[]
for count in (20,200,1000):
    pid=db.uid();tid=db.uid();stamp=db.now();fid=db.uid();keys={};chunks=[]
    with db.transaction():
        db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)',(pid,'合成本地基准',stamp,stamp))
        db.execute('INSERT INTO tasks(id,project_id,kind,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)',(tid,pid,'rules_ai','{}',stamp,stamp))
        sha=security.put_blob(b'synthetic benchmark original')
        db.execute('INSERT INTO files(id,project_id,name,sha256,extension,size,role,created_at) VALUES(?,?,?,?,?,?,?,?)',(fid,pid,'synthetic.txt',sha,'.txt',28,'rules',stamp))
        for index in range(count):
            sid=db.uid();key='item-'+str(index);keys[sid]=[key];chunks.append([{'item_key':key}])
            db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,fid,None,'{}','合成条款','合成条款','rule_candidate','native',0))
            db.execute('INSERT INTO rule_work_items(project_id,item_key,source_id,source_hash,part_start,part_end,version,updated_at) VALUES(?,?,?,?,?,?,?,?)',(pid,key,sid,sha,0,4,'synthetic',stamp))
            db.execute('INSERT INTO rule_job_items VALUES(?,?,?)',(tid,pid,key))
    started=time.perf_counter()
    with observe() as profile,db.read_session():
        progress=RuleJobProgress(pid,tid,keys,chunks,{'completed_empty','completed_with_rules'})
        for index in range(count):
            key='item-'+str(index)
            db.execute("UPDATE rule_work_items SET state='completed_empty',result='{}' WHERE project_id=? AND item_key=?",(pid,key))
            progress.refresh([key]);snapshot=progress.snapshot()
        assert snapshot['processed_source_units']==count
    measurements.append({'source_count':count,'elapsed_seconds':round(time.perf_counter()-started,4),'sql':profile,'traced_peak_bytes':tracemalloc.get_traced_memory()[1]})
result={'schema':'local.runtime.benchmark.v1','synthetic':True,'paid_requests':0,'real_model_performance':'not_measured',
        'python':sys.version.split()[0],'measurements':measurements,
        'acceptance':{'all_items_counted':True,'work_item_full_scans_per_run':1,'per_completed_item_refresh':'only changed keys'}}
args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(result,ensure_ascii=False,indent=2))
