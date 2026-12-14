"""Isolated acceptance server: synthetic records, no worker and no paid calls."""
import io
import json
import os
import sys
import tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'backend'),str(ROOT/'tests')]

if __name__=='__main__':
    import pytest
    import uvicorn
    from PIL import Image,ImageDraw
    from test_workbench import client,project,file,save
    from app import db,parsers,provider,work_assistant_gaps as gaps,work_assistant_mentor as mentor
    import app.main as main
    port=int(os.environ.get('PAPER_ASSISTANT_TEST_PORT','18895'))
    folder=ROOT/'.runtime/work-assistant-20261205'
    folder.mkdir(parents=True,exist_ok=True)
    directory=Path(tempfile.mkdtemp(prefix='work-assistant-',dir=ROOT/'.runtime'))
    patch=pytest.MonkeyPatch()
    fixture=client.__wrapped__(directory,patch);c=next(fixture)
    pid=project(c,'论文工作助理验收项目（隔离）')
    sections=[]
    for title,kind in [('第三章 系统设计','system_design'),('第四章 系统实现','system_design'),('第五章 测试与分析','system_design')]:
        response=c.post(f'/api/v1/projects/{pid}/sections',json={'title':title,'kind':kind,'goal':'说明该章节实际依据和适用范围'})
        assert response.status_code==200,response.text
        sections.append(response.json()['id'])
    bases=[save(c,sid,'这是用于页面验收的合成正文，章节保留原始依据。').json()['id'] for sid in sections]
    originals=[]
    for name,text,role in [('学校格式规范.txt','学校规范与格式要求：参考文献应按学校规则排版。','research'),('分层架构研究.txt','摘要：分层架构支持职责划分。关键词：模块、职责。参考文献与研究条件需核对。','research'),('导师返修意见.txt','1. 补充系统架构说明\n2. 测试结果须注明环境和测量方法','supervisor')]:
        response=c.post(f'/api/v1/projects/{pid}/files',files={'file':(name,text.encode(),'text/plain')},data={'role':role})
        assert response.status_code==200,response.text
        original=response.json()['file'];parsers.parse_file(original['id'],native_only=True)
        db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(response.json()['task']['id'],))
        originals.append(original)
    picture=Image.new('RGB',(720,420),'#edf5ef');draw=ImageDraw.Draw(picture)
    draw.rectangle((30,30,690,80),fill='#237965');draw.text((55,49),'SYNTHETIC SYSTEM SCREENSHOT',fill='white')
    for y,label in [(130,'Architecture / Modules'),(200,'Login / Evidence'),(270,'Measurements / Review')]:
        draw.rounded_rectangle((45,y,675,y+50),radius=8,fill='white');draw.text((65,y+18),label,fill='#314b3b')
    png=folder/'synthetic-system.png';picture.save(png)
    response=c.post(f'/api/v1/projects/{pid}/files',files={'file':('系统首页.png',png.read_bytes(),'image/png')},data={'role':'data'})
    screenshot=response.json()['file'];parsers.parse_file(screenshot['id'],native_only=True)
    db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(response.json()['task']['id'],))
    gaps.create(pid,gaps.GapCreate(title='登录接口原始测试记录',section_id=sections[2],kind='execution',criteria='包含代码版本、测试环境、测量方法和原始结果'))
    gaps.create(pid,gaps.GapCreate(title='系统首页截图',section_id=sections[1],kind='screenshot',criteria='提供当前版本的系统首页原图'))
    mentor.ingest(pid,mentor.Import(text='补充系统架构职责和适用范围',section_id=sections[0],criteria='明确模块边界和对应材料'))
    save(c,sections[0],'这是用于页面验收的合成正文。\n补充说明：模块按职责划分，具体效果尚需测量，不能从静态设计推断。',bases[0])
    db.execute("UPDATE sections SET stale=1,stale_reason='学校格式规范出现新版本，请核对第五章表格与引用。' WHERE id=?",(sections[2],))
    source=db.one('SELECT * FROM sources WHERE file_id=?',(originals[1]['id'],))
    revision=db.one('SELECT current_revision_id FROM sections WHERE id=?',(sections[0],))['current_revision_id']
    db.execute('INSERT INTO dependencies VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,'source',source['id'],source['id'],sections[0],revision))
    from app import work_assistant_activity as activity
    activity.save_checkpoint(pid,activity.Checkpoint(section_id=sections[0],note='架构说明已经补充，导师意见等待核对。',next_step='核对架构说明，再补充系统截图'))
    patch.setattr(provider,'generate',lambda *a,**k:(_ for _ in ()).throw(AssertionError('Acceptance fixture cannot call a model')))
    patch.setattr(main,'PORT',port)
    (folder/'fixture.json').write_text(json.dumps({'port':port,'project_id':pid,'section_id':sections[0],
        'screenshot_id':screenshot['id'],'data_directory':str(directory),'isolated':True,'model_requests':0},ensure_ascii=False),encoding='utf-8')
    try:uvicorn.run(main.app,host='127.0.0.1',port=port,log_level='warning',access_log=False)
    finally:
        try:next(fixture)
        except StopIteration:pass
        patch.undo()
