"""Local UI fixture: synthetic originals, real APIs, and no model requests."""
import os
import runpy
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
OUTPUT=ROOT/'.runtime/core-research-browser'
OUTPUT.mkdir(parents=True,exist_ok=True)
os.environ['PAPER_DATA_DIR']=tempfile.mkdtemp(prefix='data-',dir=OUTPUT)
os.environ['PAPER_SESSION_DIR']=str(OUTPUT)
os.environ['PAPER_PORT']='8897'
runpy.run_path(str(ROOT/'runner.py'),run_name='runtime_setup')
from app import db,parsers,security,material_summary as summary,research_cards,knowledge_units,model_install,tasks
from app.main import add_section,add_rule
from app import reference_service

db.init();pid=db.uid();stamp=db.now()
db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)',(pid,'核心能力联动验证',stamp,stamp))
db.set_setting('research_policy:'+pid,{'depth':'standard'})
sections=[add_section(pid,{'title':title,'kind':kind}) for title,kind in [('文献综述','literature_review'),('研究方法','methodology')]]
original,_=parsers.register_file(pid,'合成案例研究.txt','研究问题是如何验证证据范围。采用案例分析方法。数据包含十二条合成记录。结果仅供模拟测试。只适用于单用户。'.encode(),'research')
parsers.parse_file(original['id']);knowledge_units.build(pid,original['id'])
reference_service.upsert_external(pid,{'title':'合成案例研究','authors':['验收作者'],'year':'2026'},original['id'])
text=db.one('SELECT text FROM pages WHERE file_id=?',(original['id'],))['text']
points=[{'text':'案例分析仅用于单用户合成记录。','pages':[1]}]
raw={'research_cards':[
    {'kind':'method','page':1,'quote':'采用案例分析方法。','conditions':['只适用于单用户。'],'dimensions':{'method':'案例分析'}},
    {'kind':'dataset','page':1,'quote':'数据包含十二条合成记录。','conditions':[],'dimensions':{'dataset':'十二条合成记录'}},
    {'kind':'limitation','page':1,'quote':'只适用于单用户。','conditions':[],'dimensions':{}},
]}
cards,gaps=research_cards.extract(raw,[{'page':1,'text':text}]);assert not gaps
fingerprint=summary.source(original['id'])[2]
data={'overview':'本材料为界面验收的合成案例，不能用于证明真实项目成果。','key_points':points,'topics':[{'title':'方法与范围','points':points}],
      'research_cards':research_cards.envelope(cards,fingerprint,file_id=original['id'])}
db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(original['id'],fingerprint,summary.configuration_hash(summary.config()),db.dumps(data),'synthetic',None,stamp))
for name,value in [('学校正式规范.txt',20),('历史课程指导.txt',10)]:
    original_rule,_=parsers.register_file(pid,name,f'参考文献至少{value}篇。'.encode(),'rules');parsers.parse_file(original_rule['id'])
    source=db.one('SELECT id FROM sources WHERE file_id=?',(original_rule['id'],))
    rule=add_rule(pid,{'statement':f'参考文献至少{value}篇。','source_id':source['id'],'modality':'mandatory','checker':'reference_min','rule_key':'reference_min','value':value})
    db.execute("UPDATE rules SET state='confirmed' WHERE id=?",(rule['id'],))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(original_rule['id'],))

def reject(*args,**kwargs):raise AssertionError('UI fixture must not call a model')
tasks.model_call=reject
model_install.status=lambda *args,**kwargs:{'ready':False}
(OUTPUT/'fixture.json').write_text(db.dumps({'pid':pid,'port':8897,'file_id':original['id']}),encoding='utf-8')
import uvicorn
uvicorn.run('app.main:app',host='127.0.0.1',port=8897,log_level='warning',access_log=False)
