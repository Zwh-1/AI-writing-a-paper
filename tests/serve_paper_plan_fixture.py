"""Isolated UI corpus, synthetic model only; never opens production data."""
import os,sys,json,socket,threading,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
OUT=Path(os.environ.get('PAPER_PLAN_TEST_OUTPUT',str(ROOT/'.runtime/full-paper-plan-v2-20261128/browser')));OUT.mkdir(parents=True,exist_ok=True)
DATA=OUT/('data-'+uuid.uuid4().hex[:10]);DATA.mkdir()
sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
os.environ['PAPER_DATA_DIR']=str(DATA);os.environ['PAPER_PORT']=str(port)
sys.path.insert(0,str(ROOT/'backend'));sys.path.insert(0,str(ROOT/'tests'))
from app import db,security,provider,documents,tasks
from app import paper_plans as plans
from test_paper_plans import raw_plan
from app.main import app

db.init();pid=db.uid();sid=db.uid();now=db.now()
db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)',(pid,'全文方案验收 · 合成项目',now,now))
db.execute('INSERT INTO sections(id,project_id,title,kind,position) VALUES(?,?,?,?,?)',(sid,pid,'总体设计','system_design',1))
rid=db.uid();package=db.uid();rule={'id':rid,'source_id':None,'category':'content','scope':'global','operations':'["generate","revise","expand","compress","translate"]','statement':'按实际材料说明研究范围和限制，不虚构效果。','modality':'mandatory','conditions':{}}
db.execute('INSERT INTO rules(id,project_id,statement,modality,state,created_at) VALUES(?,?,?,?,?,?)',(rid,pid,rule['statement'],'mandatory','confirmed',now))
db.execute('INSERT INTO rule_packages VALUES(?,?,?,?,?,?)',(package,pid,1,db.dumps([rule]),'{}',now));db.execute('UPDATE projects SET rule_package_id=? WHERE id=?',(package,pid))
section=security.require_section(sid)
body=documents.normalize({'type':'doc','content':[{'type':'paragraph','content':[{'type':'text','text':'以下表格仅用于合成界面验收，不代表实际业务成果。'}]},
 {'type':'table','attrs':{'caption':'模块职责对照'},'content':[{'type':'tableRow','content':[{'type':'tableHeader','content':[{'type':'paragraph','content':[{'type':'text','text':'模块'}]}]},{'type':'tableHeader','content':[{'type':'paragraph','content':[{'type':'text','text':'职责'}]}]}]},
 {'type':'tableRow','content':[{'type':'tableCell','content':[{'type':'paragraph','content':[{'type':'text','text':'合成示例'}]}]},{'type':'tableCell','content':[{'type':'paragraph','content':[{'type':'text','text':'用于检查界面与状态'}]}]}]}]}]})
saved=documents.save(section,body,None);table_id=next(n['attrs']['nodeId'] for n in documents.nodes(db.loads(saved['document'],{})) if n['type']=='table')
value=raw_plan(sid);value['nodes'][0]['title']='总体设计';value['tasks'][0]['visual_ids']=['v1'];value['requirements']=[{'id':'r1','question':'补充角色与模块关系的原始材料','source_types':['material'],'required':False}];value['tasks'][0]['evidence_requirement_ids']=['r1']
value['visuals']=[{'id':'v1','anchor_task_id':'t1','title':'模块职责对照','kind':'table','purpose':'对照模块与职责，不陈述实测效果','content':['模块与职责'],'required':False,'completion_checks':['表格可读','解释与表格对应']}]
value['preparations']=[{'id':'m1','kind':'read','title':'补充角色与模块依据','requirement_ids':['r1'],'method':'检索并读取已导入原文','output':'明确的原文观察','completion_checks':['定位原文并保留条件']}]
if os.environ.get('PAPER_PLAN_COMPLETION_TEST')=='1':
 value['preparations'].append({'id':'decision-ui','kind':'decision','title':'确认合成验收范围','method':'作者核对静态样例范围','output':'范围裁决记录','completion_checks':['仅验收工作台流程，不作为业务结果'],'block_scope':'optional'})
plan=plans.create(pid,value);plans.record_review(pid,plan['id'],{'coverage_complete':True,'findings':[],'bindings':[{'requirement_id':'r1','status':'insufficient','evidence_ids':[],'reason':'合成案例尚无该原始材料'}],'summary':'仅用于验证规划流程的合成检查'})
db.set_setting('provider',{**provider.config(),'model':'ui-synthetic-only','context_limit':200000,'max_output_tokens':4096,'input_price':1.,'output_price':4.})
db.set_setting('expense_policy:'+pid,{'require_pricing_basis':False,'block_on_unresolved':False});db.set_setting('ai_cache_policy',{'new_task_prompt_layout':'legacy'});db.set_setting('research_policy:'+pid,{'depth':'standard'})
provider.get_key=lambda:'ui-synthetic-not-a-real-key';security.get_key=lambda *a,**k:'ui-synthetic-not-a-real-key'
def synthetic(system,user,images=None):
 data=db.loads(user,{})
 if data.get('schema',{}).get('title')!='SemanticReview':raise AssertionError('UI corpus forbids unexpected model request')
 result={'coverage_complete':True,'findings':[],'bindings':[{'requirement_id':r['id'],'status':'insufficient','evidence_ids':[],'reason':'未取得原文，不宣称已支持'} for r in data.get('requirements',[])],'summary':'合成模型检查任务分工；不证明真实论文质量'}
 return {'text':db.dumps(result),'usage':{},'cost':.001,'remote_id':'ui-synthetic','request_hash':'ui-synthetic'}
provider.generate=synthetic
# This isolated browser corpus exercises editing/queue behavior while other
# chats may edit the shared source tree. Production identity checks stay enabled
# and are independently verified against the running service and worker.
from app import runtime_identity
runtime_identity.assert_loaded_current=lambda *a,**k:None
(OUT/'fixture.json').write_text(db.dumps({'port':port,'pid':os.getpid(),'project_id':pid,'section_id':sid,'revision_id':saved['id'],'plan_revision':plan['id'],'table_node_id':table_id,'data_directory':str(DATA)}),encoding='utf-8')
threading.Thread(target=tasks.run_forever,daemon=True).start()
import uvicorn
uvicorn.run(app,host='127.0.0.1',port=port,log_level='warning',access_log=False)
