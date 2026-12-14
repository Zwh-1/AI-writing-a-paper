"""End-to-end authoring and publication contracts. No production data or model calls."""
import io
import json
from copy import deepcopy
from pathlib import Path
from zipfile import ZipFile
import pytest
from fastapi import HTTPException
from test_workbench import client,project,section,manual_package,save
from app import db,documents,export_service,exports,delivery_snapshot as snapshots,delivery_release as delivery
from app import manuscript_markdown as md, export_checks


def paper(c):
    pid=project(c);manual_package(c,pid);sid=section(c,pid);r=save(c,sid,'第一段。\n第二段。');assert r.status_code==200,r.text
    return pid,sid,r.json()['id']


def test_markdown_revision_approval_conflict_and_stale_base(client):
    pid,sid,rid=paper(client);url=f'/api/v1/sections/{sid}/markdown';a=client.get(url).json()
    assert client.put(url,json=a).json()['unchanged']
    decision={'revision_id':rid,'previous_id':None,'action':'approve'}
    response=client.post(url.replace('/markdown','/approval-events'),json=decision);assert response.status_code==200,response.text
    assert snapshots.head(pid)['sections'][0]['confirmed']
    body={**a,'source':a['source'].replace('第一段。','改写**首段**。')}
    preview=client.post(url+'/preview',json=body);assert preview.status_code==200,preview.text
    assert len(preview.json()['changes'])==1 and documents.current({'current_revision_id':rid})['text'].startswith('第一')
    b=client.put(url,json=body);assert b.status_code==200,b.text
    assert b.json()['approval']['revision_id']==rid and not snapshots.head(pid)['sections'][0]['confirmed']
    assert client.put(url,json=body).status_code==409
    assert client.get(url+'?revision_id='+rid).json()['source']==a['source']
    assert client.put(url,json=b.json()).json()['unchanged']
    assert client.post(url+'/preview',json={**b.json(),'source':b.json()['source']+'\n\n[cite:missing]'}).status_code==422
    assert client.post(url+'/preview',json={**b.json(),'source':b.json()['source']+'\n\n'+b.json()['source']}).status_code==422
    assert client.post(f'/api/v1/projects/{pid}/exports',json={'mode':'strict'}).status_code==409


def test_roundtrip_supported_and_protected():
    doc=documents.normalize(documents.text_document('段落中的\n\n空行和 $50 与 [1]。'))
    doc['content'].append(md.node('figure',artifactId='pic',assetVersionId='v1',caption='原图'))
    doc['content'][0]['content']+=[md.node('footnote',noteText='两行\n脚注'),md.node('citation',citationId='ref'),md.node('crossReference',targetSectionId='s',targetId='pic')]
    source=md.serialize(doc);assert md.parse(source,doc)==doc
    with pytest.raises(HTTPException):md.parse(source.replace('v1','v2'),doc)
    with pytest.raises(HTTPException):md.parse(source+'\n\n<img src="test">',doc)
    sample='## 方法\n\n- 甲\n- 乙\n\n1. 一\n2. 二\n\n> **说明**\n\n| 名称 | 数量 |\n| --- | --- |\n| 样本 | 3 |\n\n公式 $x^2$\n\n$$\ny^2\n$$'
    data=md.parse(sample,md.node('doc',[]));assert md.parse(md.serialize(data),data)==data


def test_queue_freezes_and_deduplicates_by_snapshot(client,monkeypatch):
    pid,sid,rid=paper(client);url=f'/api/v1/projects/{pid}/exports';opts={'format':'markdown'}
    original=snapshots.head(pid)['version'];first=client.post(url,json={**opts,'expected_version':original});assert first.status_code==200,first.text
    a=first.json();assert a['id']==client.post(url,json=opts).json()['id']
    assert save(client,sid,'新的版本。',rid).status_code==200
    assert client.post(url,json={**opts,'expected_version':original}).status_code==409
    b=client.post(url,json=opts).json();assert a['snapshot_id']!=b['snapshot_id'] and a['id']!=b['id']
    for task,word in ((a,'第一段'),(b,'新的版本'),(a,'第一段')):
        result=export_service.generate(pid,db.loads(task['payload']),task['id']);eid=result['export_id']
        response=client.get(f'/api/v1/exports/{eid}/files/document.md');assert response.status_code==200 and word in response.text
        assert not (exports.DATA/'tmp'/eid).exists()
    assert db.one('SELECT count(*) n FROM generation_runs')['n']==0
    assert client.post(url,json={'_snapshot':a['snapshot_id']}).status_code==422


def test_word_direct_download_and_hand_edits(client,monkeypatch):
    from docx import Document
    monkeypatch.setattr(exports,'renderer',lambda:None)
    pid,sid,_=paper(client);result=export_service.generate(pid,{'format':'docx','include_toc':False,'section_ids':[sid]})
    eid=result['export_id'];folder=exports.DATA/'exports'/eid;base=f'/api/v1/exports/{eid}'
    assert client.get(base+'/files/论文.docx').status_code==200
    assert '交付回执.json' in ZipFile(folder/'论文交付包.zip').namelist()
    (folder/'extra.docx').write_bytes(b'hidden');assert client.get(base+'/files/extra.docx').status_code==404
    data=io.BytesIO();d=Document(folder/'论文.docx');d.add_paragraph('手工修订');d.save(data)
    response=client.post(base+'/word-edits',files={'file':('手改.docx',data.getvalue())},data={'reason':'复核'})
    assert response.status_code==200,response.text
    assert '手工修订' in response.json()['diff']
    (folder/'论文.docx').write_bytes(b'changed');assert client.get(base+'/files/论文.docx').status_code==409
    db.execute("UPDATE exports SET status='blocked' WHERE id=?",(eid,))
    assert client.get(base+'/files/论文交付包.zip').status_code==404
    assert all(a['name'].endswith('.json') for a in export_service.describe(db.one('SELECT * FROM exports WHERE id=?',(eid,)))['artifacts'])


def test_ordered_citations(client):
    pid,sid,rid=paper(client);refs=[client.post(f'/api/v1/projects/{pid}/references',json={'metadata':{'title':t,'authors':['示例'],'year':'2026'}}).json()['id'] for t in ['甲','乙']]
    doc=documents.text_document('保留引文。\n修改这里。');doc['content'][0]['content'] += [md.node('citation',citationId=r) for r in (refs[1],refs[0],refs[1])]
    rev=documents.save(db.one('SELECT * FROM sections WHERE id=?',(sid,)),doc,rid)
    frozen=export_checks.freeze(pid);order=export_checks.ordered_citations(frozen['sections'],frozen['revisions'],frozen['citations'][::-1]);assert [x['reference_id'] for x in order]==[refs[1],refs[0],refs[1]]
    old=order[0]['reference_snapshot'];db.execute('UPDATE bibliography SET metadata=? WHERE id=?',(db.dumps({'title':'新版'}),refs[1]))
    doc=db.loads(rev['document']);doc['content'][1]['content'][0]['text']='新内容。';r=documents.save(db.one('SELECT * FROM sections WHERE id=?',(sid,)),doc,rev['id'])
    assert db.one('SELECT reference_snapshot FROM citations WHERE revision_id=? AND reference_id=?',(r['id'],refs[1]))['reference_snapshot']==old


def test_publication_requires_all_pages_hash_and_valid_approval(client,monkeypatch):
    from reportlab.pdfgen import canvas
    from app import rule_export_validation
    pid,sid,rid=paper(client);url=f'/api/v1/sections/{sid}/approval-events'
    approved=client.post(url,json={'revision_id':rid,'previous_id':None,'action':'approve'}).json()['approval']
    # Simulate a completed upstream academic review and same-source layout engine.
    from app import figure_standards
    monkeypatch.setattr(figure_standards,'evaluate',lambda *a,**k:{'items':[]})
    real_prepare=export_service.prepare
    def isolated(pid,opts):
        result=real_prepare(pid,{**opts,'mode':'draft'});result['mode']='strict';return result
    monkeypatch.setattr(export_service,'prepare',isolated)
    monkeypatch.setattr(exports,'renderer',lambda:'office-com')
    def render(source,target,kind,updated_docx=None):
        if updated_docx:updated_docx.write_bytes(source.read_bytes())
        d=canvas.Canvas(str(target))
        for i in (1,2):d.drawString(80,710,'Page '+str(i));d.showPage()
        d.save();return {'engine':'isolated'}
    from app import office_renderer
    monkeypatch.setattr(office_renderer,'render_path',render)
    options={'format':'docx','mode':'strict','include_toc':False}
    result=export_service.generate(pid,options);eid=result['export_id'];base=f'/api/v1/exports/{eid}'
    assert result['status']=='awaiting_review';assert client.get(base+'/files/论文.docx').status_code==404
    assert result['checks']['visual_verification']=='automated_all_pages_checked'
    assert delivery.record(eid)[1]['visual_check']=='awaiting_review'
    body={k:result[k] for k in ('output_hash','pdf_hash')}
    assert client.post(base+'/publish',json=body).status_code==409
    # A flagged page needs an explicit note; review state remains attached to
    # this export's output/PDF hashes and cannot be carried to another export.
    row,manifest,_=delivery.record(eid)
    manifest['page_qa']['pages'][0]['warnings']=['合成验收警告']
    db.execute('UPDATE exports SET manifest=? WHERE id=?',(db.dumps(manifest),eid))
    assert client.post(base+'/page-reviews',json={**body,'page':1,'decision':'accept'}).status_code==422
    for page in [1,2]:
        assert client.post(base+'/page-reviews',json={**body,'page':page,'decision':'accept','note':'检查无异常'}).status_code==200
        if page==1:assert client.post(base+'/publish',json=body).status_code==409
    assert client.post(base+'/publish',json={**body,'pdf_hash':'wrong'}).status_code==409
    before=delivery.record(eid)[1]['allowed_files']
    with monkeypatch.context() as patch:
        patch.setattr(delivery,'bundle',lambda folder: (_ for _ in ()).throw(OSError('interrupted')))
        with pytest.raises(OSError):delivery.release(eid,body)
    assert delivery.inventory(delivery.record(eid)[2])==before
    assert client.get(base+'/files/论文交付包.zip').status_code==404
    assert client.post(base+'/publish',json=body).status_code==200
    assert delivery.record(eid)[1]['checks']['visual_verification']=='human_reviewed'
    with ZipFile(delivery.download(eid,'论文交付包.zip')) as z:
        assert json.loads(z.read('交付回执.json'))['status']=='published'
    assert client.get(base+'/files/论文.docx').status_code==200
    assert client.post(base+'/page-reviews',json={**body,'page':1,'decision':'repair'}).status_code==409
    next_result=export_service.generate(pid,options);second='/api/v1/exports/'+next_result['export_id']
    new={k:next_result[k] for k in body}
    for page in [1,2]:client.post(second+'/page-reviews',json={**new,'page':page,'decision':'accept'})
    assert client.post(url,json={'action':'revoke','revision_id':rid,'previous_id':approved['id']}).status_code==200
    assert client.post(second+'/publish',json=new).status_code==409


def test_failed_renderer_never_publishes(client,monkeypatch):
    pid,_,_=paper(client)
    def broken(pid,options,tid,prepared):
        eid,folder=delivery.export_paths(prepared);(folder/'论文.docx').write_bytes(b'partial');raise ValueError('test interruption')
    monkeypatch.setattr(exports,'export_project',broken)
    with pytest.raises(ValueError):export_service.generate(pid,{'format':'docx'})
    row=export_service.history(pid)[0];assert row['status']=='conversion_failed' and [x['name'] for x in row['artifacts']]==['失败报告.json']
    assert client.get(f"/api/v1/exports/{row['id']}/files/论文.docx").status_code==404


def test_code_fences_preserve_blank_lines_literal_references_and_word(client):
    from docx import Document
    pid,sid,_=paper(client)
    source='```python\nprint("[cite:a]")\n\n# <!-- note -->\n```'
    doc=md.parse(source,md.node('doc',[]))
    assert md.parse(md.serialize(doc),doc)==doc
    assert doc['content'][0]['attrs']['language']=='python'
    with pytest.raises(HTTPException):md.parse(source[:-3],doc)
    url=f'/api/v1/sections/{sid}/markdown';data=client.get(url).json();data['source']+='\n\n'+source
    r=client.put(url,json=data);assert r.status_code==200,r.text
    result=export_service.generate(pid,{'format':'docx','mode':'draft','pdf':False})
    word=Document(delivery.download(result['export_id'],'论文.docx'))
    assert any('print("[cite:a]")\n\n# <!-- note -->' in x.text for x in word.paragraphs)


def test_frontmatter_version_restore_preview_and_ownership(client,monkeypatch):
    from test_paper_frontmatter import upload,docx
    from app import office_renderer
    from reportlab.pdfgen import canvas
    pid=project(client);other=project(client)
    a=upload(client,pid,'cover',docx('原版')).json()['cover'];b=upload(client,pid,'cover',docx('新版')).json()['cover']
    url=f'/api/v1/projects/{pid}/frontmatter/cover/versions';v=url+'/'+a['sha256']
    assert [x['sha256'] for x in client.get(url).json()]==[b['sha256'],a['sha256']]
    assert client.get(v.replace(pid,other)+'/download').status_code==404
    assert client.get(v.replace('cover','declaration')+'/download').status_code==404
    assert client.post(v+'/select',json={'expected_sha256':None}).status_code==409
    assert client.post(v+'/select',json={'expected_sha256':b['sha256']}).json()['cover']==a
    def render(source,target,kind):
        d=canvas.Canvas(str(target));d.drawString(80,500,'cover');d.showPage();d.save()
    monkeypatch.setattr(office_renderer,'render_path',render)
    assert client.get(v+'/preview').content.startswith(b'\x89PNG')
    assert client.get(v+'/download').status_code==200


def test_unchanged_native_footnote_in_protected_table():
    doc=md.parse('| 甲 | 乙 |\n| --- | --- |\n| A | B |',md.node('doc',[]))
    cell=doc['content'][0]['content'][1]['content'][0]['content'][0]
    cell['content'].append(md.node('footnote',noteText='说明'))
    assert md.parse(md.serialize(doc),doc)==doc


def test_project_switches_preview_and_sync(client):
    from app import sync_bundle
    pid,sid,rid=paper(client);path=f'/api/v1/sections/{sid}/markdown';root=f'/api/v1/projects/{pid}'
    data=client.get(path).json();data['source']+='\n\n| A | B |\n| --- | --- |\n| 1 | 2 |'
    preview=client.post(path+'/preview',json=data).json();assert len(preview['figures'])==1 and preview['word_delta']>0
    assert client.put(path,json=data).status_code==200
    db.set_setting('sharing:'+pid,True)
    packet=sync_bundle.make(pid);sync_bundle.validate(packet)
    assert len(packet['tables']['revision_markdown'])==1 and 'section_approval_events' not in packet['tables']
    sync_bundle.apply(packet)
    packet['tables']['revision_markdown'][0]['source']='fake'
    with pytest.raises(ValueError):sync_bundle.validate(packet)
    assert client.patch(root+'/manuscript-features',json={'editing':False,'publication':False}).status_code==200
    v=client.get(path).json();assert not v['editable']
    assert client.put(path,json=v).status_code==409
    assert client.post(path+'/preview',json=v).status_code==200
    assert client.post(root+'/exports',json={'mode':'strict'}).status_code==409
    assert save(client,sid,'保留富文本编辑',v['base_revision_id']).status_code==200
    result=export_service.generate(pid,{'format':'markdown'})
    assert '保留富文本编辑' in delivery.download(result['export_id'],'document.md').read_text('utf8')


def test_cancelled_snapshot_and_backup_restore(client):
    import sqlite3
    pid,sid,rid=paper(client);task=client.post(f'/api/v1/projects/{pid}/exports',json={'format':'markdown'}).json()
    db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):export_service.generate(pid,db.loads(task['payload']),task['id'])
    attempt=db.one('SELECT * FROM export_attempts WHERE task_id=?',(task['id'],));assert attempt['status']=='cancelled'
    with pytest.raises(HTTPException):delivery.download(attempt['id'],'document.md')
    result=export_service.generate(pid,{'format':'markdown'});eid=result['export_id']
    backup=exports.backup();copy=exports.restore_backup((exports.DATA/'backups'/backup['filename']).read_bytes())
    folder=Path(copy['restored_data_directory']);dbcopy=sqlite3.connect(folder/'workbench.sqlite3')
    try:
        assert dbcopy.execute('SELECT count(*) FROM export_snapshots WHERE id=?',(result['snapshot_id'],)).fetchone()[0]==1
        assert delivery.sha(folder/'exports'/eid/'document.md')==result['output_hash']
    finally:dbcopy.close()



def test_markdown_citation_inspector_is_revision_and_project_scoped(client):
    pid,sid,rid=paper(client)
    ref=client.post(f'/api/v1/projects/{pid}/references',json={'metadata':{'title':'原始采用书目','authors':['作者'],'year':'2024'}}).json()['id']
    doc=documents.text_document('有出处的主张。');cite=md.node('citation',citationId=ref);doc['content'][0]['content'].append(cite)
    revision=documents.save(db.one('SELECT * FROM sections WHERE id=?',(sid,)),doc,rid)
    url=f'/api/v1/sections/{sid}/markdown/citations/{md.identity(cite)}'
    detail=client.get(url,params={'revision_id':revision['id']});assert detail.status_code==200,detail.text
    assert detail.json()['reference_id']==ref and detail.json()['current']['title']=='原始采用书目'
    assert client.get(url,params={'revision_id':rid}).status_code==409
    other=section(client,project(client))
    assert client.get(f'/api/v1/sections/{other}/markdown/citations/{md.identity(cite)}',params={'revision_id':revision['id']}).status_code==404


def test_frozen_markdown_export_keeps_revision_and_citation_when_live_inputs_change(client):
    pid,sid,base_revision=paper(client)
    budget=client.post(f'/api/v1/projects/{pid}/budget/revisions',json={'total_min':1200,'total_target':1500,'total_max':2100,'reserve':0})
    assert budget.status_code==200,budget.text
    budget_payload=budget.json();budget_id=budget_payload['budget']['id']
    confirmed=client.post(f'/api/v1/projects/{pid}/budget/revisions/{budget_id}/confirm')
    assert confirmed.status_code==200,confirmed.text
    reference=client.post(f'/api/v1/projects/{pid}/references',json={'metadata':{'title':'冻结时标题','authors':['作者'],'year':'2024'}}).json()['id']
    current=db.one('SELECT * FROM sections WHERE id=?',(sid,))
    current_revision=documents.current(current)
    document=db.loads(current_revision['document'])
    document['content'][0]['content'].append(md.node('citation',citationId=reference))
    cited=documents.save(current,document,base_revision)
    queued=client.post(f'/api/v1/projects/{pid}/exports',json={'format':'markdown','mode':'draft'})
    assert queued.status_code==200,queued.text
    export=queued.json()
    frozen,_=snapshots.load(pid,export['snapshot_id'])
    assert frozen['checks']['word_budget']['budget_revision_id']==budget_id
    assert frozen['checks']['word_budget']['school_requirement_status']=='pending'
    assert frozen['checks']['word_budget']['school_compliance_claim_supported'] is False
    frozen_ref=next(item for item in frozen['snapshot']['citations'] if item['reference_id']==reference)
    assert db.loads(frozen_ref['reference_snapshot'],{})['title']=='冻结时标题'
    # Mutate both live manuscript and bibliography after freezing. Neither can
    # silently rewrite the already queued delivery snapshot.
    db.execute('UPDATE bibliography SET metadata=? WHERE id=?',(db.dumps({'title':'现在的标题','authors':['另一个作者']}),reference))
    latest=db.loads(cited['document']);latest['content'][0]['content'][0]['text']='实时修改，不应进入已冻结导出。'
    documents.save(db.one('SELECT * FROM sections WHERE id=?',(sid,)),latest,cited['id'])
    frozen_again,_=snapshots.load(pid,export['snapshot_id'])
    assert frozen_again['snapshot_id']==export['snapshot_id']
    assert frozen_again['snapshot']['revisions'][sid]['id']==cited['id']
    assert db.loads(next(item for item in frozen_again['snapshot']['citations'] if item['reference_id']==reference)['reference_snapshot'],{})['title']=='冻结时标题'
    result=export_service.generate(pid,db.loads(export['payload']),export['id'])
    assert result['snapshot_id']==export['snapshot_id']
    assert client.get(f"/api/v1/exports/{result['export_id']}/files/document.md").status_code==200
