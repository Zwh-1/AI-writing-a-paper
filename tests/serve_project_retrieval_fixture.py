"""Isolated UI acceptance fixture. No worker, credentials or model transport."""
import json
import os
import socket
import sys
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
OUTPUT=ROOT/'.runtime/project-retrieval-redesign-20261121/browser'
OUTPUT.mkdir(parents=True,exist_ok=True)
data=Path(tempfile.mkdtemp(prefix='data-',dir=OUTPUT))
sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
os.environ.update(PAPER_DATA_DIR=str(data),PAPER_PORT=str(port),PAPER_SESSION_DIR=str(data/'session'))
sys.path[:0]=[str(ROOT),str(ROOT/'backend')]

from app import db,parsers,provider,security
from app.writing_agent import repository,evidence,contracts
from app.writing_agent.common import state
from app.main import app

db.init();pid=db.uid();stamp=db.now()
db.execute('INSERT INTO projects(id,title,brief,created_at,updated_at) VALUES(?,?,?,?,?)',
    (pid,'毕业设计检索改造 · 隔离验收',db.dumps({'question':'如何依据项目原文区分设计、实现和执行结果？'}),stamp,stamp))
rid=db.uid()
db.execute('INSERT INTO rules(id,project_id,statement,modality,state,created_at) VALUES(?,?,?,?,?,?)',
    (rid,pid,'按章节与主张核对原文；缺少实际执行记录时不得声称测试已通过。','mandatory','confirmed',stamp))
package=db.uid();rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
db.execute('INSERT INTO rule_packages VALUES(?,?,?,?,?,?)',(package,pid,1,db.dumps([rule]),'[]',stamp))
db.execute('UPDATE projects SET rule_package_id=? WHERE id=?',(package,pid))
repo=data/'frozen-source';(repo/'src').mkdir(parents=True)
(repo/'README.md').write_text('# 凭证管理演示\n用于隔离检索验收；没有真实执行或部署结果。\n',encoding='utf-8')
(repo/'src/credentials.ts').write_text('// generic header\n'*130+
    '// 管理员审批凭证后允许撤销；这里只定义静态条件。\n'
    'export function approveCredential(role: string){ return role === "admin"; }\n'
    'export function revokeCredential(active: boolean){ return active === true; }\n',encoding='utf-8')
(repo/'src/large.ts').write_text('export const largeDefinition = "'+'中文😀'*2000+'";\n',encoding='utf-8')
binding=repository.bind(pid,{'root':str(repo),'egress':'selected_content','source_kind':'frozen_copy'})
snapshot=repository.capture(pid,binding['id'])
original_code=(repo/'src/credentials.ts').read_text(encoding='utf-8')
(repo/'src/credentials.ts').write_text(original_code+'\nexport const alternateSnapshotOnly = true;\n',encoding='utf-8')
alternate_snapshot=repository.capture(pid,binding['id'])
(repo/'src/credentials.ts').write_text(original_code,encoding='utf-8')
original,_=parsers.register_file(pid,'撤销机制研究.txt','本文对比凭证撤销方法、条件和局限。研究观点不能证明本项目已经实现。'.encode(),role='research')
parsers.parse_file(original['id']);source=db.one('SELECT id FROM sources WHERE file_id=? LIMIT 1',(original['id'],))
paper=evidence.create(pid,{'kind':'literature','origin_type':'source','origin_id':source['id']})
db.execute('INSERT INTO bibliography(id,project_id,metadata,file_id,verification,created_at) VALUES(?,?,?,?,?,?)',
    (db.uid(),pid,db.dumps({'title':'撤销机制研究（合成原文）','authors':['隔离验收'],'year':'2026'}),original['id'],'unverified',stamp))
sections=[]
for index,(kind,title,goal) in enumerate([
    ('literature','第二章 相关技术与研究现状','比较凭证撤销方法、适用条件与局限'),
    ('implementation','第五章 系统实现','依据源码解释审批与撤销条件'),
    ('results','第六章 系统测试与结果分析','区分测试定义与实际执行记录'),
]):
    sid=db.uid();sections.append(sid)
    db.execute('INSERT INTO sections(id,project_id,title,kind,position,goal) VALUES(?,?,?,?,?,?)',(sid,pid,title,kind,index,goal))
    contracts.save_contract(pid,sid,{'goal':goal,'evidence_ids':[paper['id']] if kind=='literature' else []},state(pid)['revision'])
core=contracts.save_core(pid,{'research_question':'如何根据项目证据限定论文主张？'})
contracts.publish_core(pid,core['id'],state(pid)['revision'])
db.set_setting('provider',{**provider.DEFAULT,'base_url':'https://example.invalid/v1','model':'isolated-no-model'})
def no_model(*args,**kwargs):raise AssertionError('UI acceptance fixture must not call a model')
provider.generate=no_model
(OUTPUT/'fixture.json').write_text(json.dumps({'port':port,'project_id':pid,'section_ids':sections,
    'snapshot_id':snapshot['id'],'alternate_snapshot_id':alternate_snapshot['id'],'binding_id':binding['id'],'data':str(data),
    'bootstrap_token':security.BOOTSTRAP_TOKEN},ensure_ascii=False),encoding='utf-8')
print(json.dumps({'port':port,'project_id':pid,'snapshot_id':snapshot['id']},ensure_ascii=False),flush=True)
import uvicorn
uvicorn.run(app,host='127.0.0.1',port=port,log_level='warning')
