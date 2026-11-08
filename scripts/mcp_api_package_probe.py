"""Run against an unpacked release with that release's interpreter."""
import json,runpy,sys,threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
root=Path(sys.argv[1]).resolve(); report=Path(sys.argv[2]).resolve()
runpy.run_path(str(root/'runner.py'),run_name='api_package_probe_runtime')
from app import db,tasks
from app.mcp_integration import providers,registry,adapters,executor
from app.mcp_integration.api import enable_free_suite
from fastapi import HTTPException
db.init(); pid=db.uid(); db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)',(pid,'Packaged API synthetic probe',db.now(),db.now()))
calls=[]
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def do_POST(self):
        calls.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
        body=json.dumps({'sections':[{'title':'Actual packaged API candidate'}],'task_method_map':[]}).encode()
        self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
peer=ThreadingHTTPServer(('127.0.0.1',0),Handler);worker=threading.Thread(target=peer.serve_forever,daemon=True);worker.start()
try:
    origin=f'http://127.0.0.1:{peer.server_port}'
    config={'url':origin+'/execute','allowed_origins':[origin],'allow_private':True,'access_model':'free_api','subscription_required':False,'terms_ref':'synthetic-no-subscription','price_per_call':'0','max_cost':'0','currency':'CNY','pricing_ref':'synthetic-only'}
    providers.configure(pid,'M20',{'expected_revision':0,'mode':'api','config':config})
    task=enable_free_suite(pid);tasks.run_one(task['id']);row=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));assert row['status']=='succeeded',row.get('error')
    installed=db.loads(row['result'],{});binding=registry.binding(pid,installed['binding_id'])
    body={'binding_id':binding['id'],'expected_binding_revision':binding['revision'],'catalog_id':installed['catalog_id'],'arguments':{'questions':['Synthetic packaged question']},'purpose':'research','source_refs':[],'idempotency_key':'unpacked-api'}
    call=adapters.prepare(pid,'M20',body);tasks.run_one(call['task_id']);result=executor.get(pid,call['id']);assert result['outcome']=='succeeded',result
    assert result['result']['domain_data']['sections'][0]['title']=='Actual packaged API candidate'
    assert adapters.prepare(pid,'M20',body)['id']==call['id'] and len(calls)==1
    try:providers.configure(pid,'M40',{'expected_revision':0,'mode':'api','config':{**config,'access_model':'subscription','subscription_required':True}})
    except HTTPException as denied:assert denied.detail['code']=='SUBSCRIPTION_DEMO_ONLY'
    else:raise AssertionError('Subscription execution unexpectedly allowed')
    identity=json.loads((root/'build-info.json').read_text(encoding='utf-8'))
    record={'passed':True,'checks':['packaged_api_real_http_candidate','same_key_not_resent','subscription_live_rejected'],'build_identity':identity,'synthetic_api_calls':len(calls),'paid_vendor_calls':0,'user_material_uploaded':False}
    report.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps({'passed':True,'checks':3,'paid_vendor_calls':0}))
finally:peer.shutdown();peer.server_close();worker.join(3)
