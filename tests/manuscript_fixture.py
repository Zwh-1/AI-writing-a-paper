import os,sys,socket,threading,json,time,io
from pathlib import Path
import tempfile
root=Path.cwd();target=Path(tempfile.mkdtemp(prefix='08-sample-',dir=root/'.runtime'))
os.environ.update(PAPER_DATA_DIR=str(target),PAPER_SESSION_DIR=str(target/'session'),PAPER_FRONTEND_DIR=os.environ.get('PAPER_FRONTEND_DIR',str(root/'.runtime/08-web')))
with socket.socket() as sock:sock.bind(('127.0.0.1',0));os.environ['PAPER_PORT']=str(sock.getsockname()[1])
from app import db,documents,config,security,tasks,export_service,delivery_release
from app.main import app,add_section,create_project
from app.manuscript_markdown import node,parse
from PIL import Image,ImageDraw
import uvicorn
db.init();p=create_project({'title':'正文与分页验收样本'});pid=p['id'];db.set_setting('paper_plan_required:'+pid,False)
s=add_section(pid,{'title':'第一章 系统设计与多语言排版的案例分析及实现方法','kind':'body'});sid=s['id']
plain='本章使用本地合成数据检验 Word 与 Markdown 编辑。\n\n独立段落用于验证并发修改。'
if 'office' in sys.argv:
 plain+='\n\n## 中文与 English 混排\n\n模型中的参数 $x^2$ 由下式表示[^fn]。\n\n$$\ny=\\frac{x^2}{2}\n$$\n\n[^fn]: 本页脚注用于检验分页。\n\n| 序号 | 样本说明 | 验证结果 |\n| --- | --- | --- |\n'+'\n'.join('| '+str(i)+' | 中英文段落与分页样本 '+str(i)+' | 已核对 |' for i in range(1,48))
doc=parse(plain,node('doc',[]))
if 'office' in sys.argv:
 doc['content'][-1]['attrs']['caption']='多页表格样本'
 for i in range(2):
  img=Image.new('RGB',(800,270),'white');draw=ImageDraw.Draw(img)
  for x in range(8):draw.rectangle((x*95+20,240-(x+1)*22,90+x*95,240),fill=['#157167','#344a80'][i])
  b=io.BytesIO();img.save(b,format='PNG');sha=security.put_blob(b.getvalue());aid=db.uid()
  db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,pid,'样图','figure',sha,'{}',db.now()))
  doc['content'].append(node('figure',artifactId=aid,caption='图形分页示例'+str(i+1)))
rev=documents.save(s,doc,None)
if 'office' in sys.argv:
 t=time.monotonic();result=export_service.generate(pid,{'format':'docx','mode':'draft','pdf':True,'include_submission_copy':False});folder=target/'exports'/result['export_id'];report=json.loads((folder/'检查报告.json').read_text('utf8'));print(folder,report.get('pdf_status'),report.get('pdf_error'),flush=True)
 if not result['pdf']:sys.exit(1)
 qa=delivery_release.page_qa(folder);print('timing',time.monotonic()-t,'qa',qa['page_count'],qa['passed'],[x['warnings'] for x in qa['pages']],flush=True)
 pages=sorted(folder.glob('page-*.png'));contact=Image.new('RGB',(360*3,515*((len(pages)+2)//3)),'#bbb')
 for i,img in enumerate(pages):
  im=Image.open(img);im.thumbnail((356,511));contact.paste(im,(i%3*360,i//3*515))
 contact.save(root/'.runtime/08-pages.png');sys.exit(0)
Path(os.environ['MANUSCRIPT_TEST_FIXTURE']).write_text(json.dumps({'pid':pid,'sid':sid,'origin':'http://127.0.0.1:'+str(config.PORT),'token':security.BOOTSTRAP_TOKEN}),'utf8')
threading.Thread(target=tasks.run_forever,daemon=True).start();uvicorn.run(app,host='127.0.0.1',port=config.PORT,log_level='warning',access_log=False)
