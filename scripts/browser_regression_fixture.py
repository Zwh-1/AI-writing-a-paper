"""Offline UI fixture. Every record and generated result is synthetic."""
import argparse,json,os,runpy,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
cli=argparse.ArgumentParser();cli.add_argument('--port',type=int,default=8918);cli.add_argument('--output',type=Path,required=True);cli.add_argument('--frontend',type=Path)
args=cli.parse_args();args.output.mkdir(parents=True,exist_ok=True)
os.environ['PAPER_PORT']=str(args.port)
os.environ['PAPER_DATA_DIR']=tempfile.mkdtemp(prefix='ui-fixture-',dir=args.output)
os.environ['PAPER_SESSION_DIR']=str(args.output/'sessions')
if args.frontend:os.environ['PAPER_FRONTEND_DIR']=str(args.frontend.resolve())
runpy.run_path(str(ROOT/'runner.py'),run_name='ui_fixture_runtime')
from app import db,documents,security,tasks
from app.main import app
db.init();pid=db.uid();sid=db.uid()
db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)',(pid,'离线界面回归项目',db.now(),db.now()))
for identity,title,position in ((sid,'审查第一章',1),(db.uid(),'审查第二章',2)):
    db.execute('INSERT INTO sections(id,project_id,title,kind,position,target_words) VALUES(?,?,?,?,?,?)',(identity,pid,title,'introduction',position,1000))
    documents.save(security.require_section(identity),documents.text_document('初始审查正文。'),None)
def no_model(*args,**kwargs):raise AssertionError('UI regression cannot dispatch model requests')
tasks.model_call=no_model
(args.output/'fixture.json').write_text(db.dumps({'pid':pid,'sid':sid,'port':args.port,'bootstrap_token':security.BOOTSTRAP_TOKEN}),encoding='utf-8')
import uvicorn
uvicorn.run(app,host='127.0.0.1',port=args.port,log_level='warning',access_log=False)
