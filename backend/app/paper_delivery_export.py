"""Native model-reviewed draft export without fabricating human adoption."""
import time
from . import db, security
from .paper_delivery_policy import policy, check, payload


def _record(root, value):
    from .task_transitions import transition
    current=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(root['id'],root['project_id']))
    if not current or current['attempt']!=root['attempt']:return
    result=db.loads(current['result'],{}) or {}
    result['delivery_export']=value
    transition(current['id'],current['attempt'],current['status'],result=db.dumps(result))


def follow_up(task, result):
    if not policy(task):return
    if task['kind']=='write_paper':
        queue(task)
    elif task['kind']=='export' and payload(task).get('reviewed_candidate_task_id'):
        finish(task,result)


def queue(task):
    from . import tasks, export_service
    root=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    result=db.loads(root['result'],{}) or {}
    previous=result.get('delivery_export') or {}
    if previous.get('task_id') and previous.get('paper_hash')==result.get('paper_hash'):
        return previous
    options={'source_task_id':root['id'],'reviewed_candidate_task_id':root['id'],
        'reviewed_candidate_hash':result.get('paper_hash'),'mode':'draft','format':'docx',
        'pdf':True,'include_submission_copy':False,'preserve_template':False}
    try:
        check(root)
        export_service.prepare(root['project_id'],options)
        export=tasks.enqueue(root['project_id'],'export',options,
            'delivery-export:'+root['id']+':'+str(result.get('paper_hash')))
        value={'status':'queued','task_id':export['id'],'paper_hash':result['paper_hash'],
               'human_review':'pending','live_manuscript_changed':False}
    except Exception as error:
        value={'status':'blocked','reason':security.redact(error),'paper_hash':result.get('paper_hash'),
               'human_review':'pending','quality_gate_preserved':True}
    _record(root,value)
    return value


def check_pages(folder):
    """Check every PDF page's text geometry and render it; no human QA claim."""
    import pdfplumber
    target=folder/'论文.pdf'
    report={'pages':[],'human_visual_review':'pending','method':'all_page_geometry_and_raster'}
    with pdfplumber.open(target) as pdf:
        if not pdf.pages:raise ValueError('导出PDF没有页面')
        for index,page in enumerate(pdf.pages,1):
            outside=[char for char in page.chars if char.get('text','').strip() and
                (char['x0'] < -2 or char['top'] < -2 or char['x1'] > page.width+2 or char['bottom'] > page.height+2)]
            picture=page.to_image(resolution=90)
            picture.save(folder/f'page-{index:03d}.png')
            warnings=[];boxes=[];positions=set()
            if not page.images and not any(c.get('text','').strip() for c in page.chars):warnings.append('疑似空白页')
            for ch in page.chars:
                if not ch.get('text','').strip():continue
                key=round(ch['x0']),round(ch['top'])
                if key in positions and len(boxes)<24:boxes.append([ch['x0'],ch['top'],ch['x1'],ch['bottom']])
                positions.add(key)
            if boxes:warnings.append('文字位置重叠，请核对')
            if any(im['x0']<-2 or im['top']<-2 or im['x1']>page.width+2 or im['bottom']>page.height+2 for im in page.images):warnings.append('图片可能越界')
            lines=(page.extract_text() or '').splitlines()
            if lines and (lines[-1].startswith('表') or lines[0].startswith('图') and not page.images):warnings.append('请核对题注与图表是否分离')
            report['pages'].append({'page':index,'characters':len(page.chars),'warnings':warnings,'boxes':boxes,'width':page.width,'height':page.height,
                                    'fonts':sorted({c.get('fontname','') for c in page.chars}),
                                    'outside_page_characters':len(outside),'rendered':True})
    report['passed']=all(row['outside_page_characters']==0 for row in report['pages'])
    report['page_count']=len(report['pages'])
    return report


def finish(task,result):
    from .config import DATA
    from .writing_agent.common import digest
    root=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',
                (payload(task)['reviewed_candidate_task_id'],task['project_id']))
    value={'status':'files_ready','task_id':task['id'],'export_id':result.get('export_id'),
           'paper_hash':payload(task).get('reviewed_candidate_hash'),'human_review':'pending',
           'live_manuscript_changed':False}
    value['documents']=[row for row in result.get('artifacts',[])
                        if row.get('name','').lower().endswith(('.docx','.pdf'))]
    try:
        check(task)
        current=db.loads(root['result'],{}) or {}
        if current.get('paper_hash')!=value['paper_hash']:raise ValueError('导出后候选版本已变化')
        folder=DATA/'exports'/result['export_id']
        if not list(folder.glob('*.docx')) or not (folder/'论文.pdf').is_file():
            raise ValueError('原生Word/PDF尚未同时生成')
        conversion=db.loads((folder/'检查报告.json').read_text(encoding='utf-8'),{})
        if conversion.get('pdf_status') not in ('generated','generated_from_final_docx'):
            raise ValueError('PDF尚未由Word原生转换，未声明Word分页验收完成')
        qa=check_pages(folder)
        (folder/'逐页自动检查.json').write_text(db.dumps(qa),encoding='utf-8')
        if not qa['passed']:raise ValueError('逐页自动检查发现文字越界，文件已保留')
        check(task)
        row=db.one('SELECT manifest FROM exports WHERE id=?',(result['export_id'],))
        manifest=db.loads(row['manifest'],{})
        receipt=manifest['delivery_receipt']
        receipt['checks']['visual_verification']='automated_all_pages_checked'
        receipt['checks']['page_qa']=qa
        receipt['visual_verification']='automated_all_pages_checked'
        manifest['checks']=receipt['checks'];manifest['delivery_receipt']=receipt
        (folder/'交付回执.json').write_text(db.dumps(receipt),encoding='utf-8')
        if manifest.get('allowed_files'):
            from .delivery_release import inventory,bundle
            bundle(folder);manifest['allowed_files']=inventory(folder)
        db.execute('UPDATE exports SET manifest=? WHERE id=?',(db.dumps(manifest),result['export_id']))
        value.update(status='completed',completed_at=time.time(),page_count=qa['page_count'],
                     checks_hash=digest(qa),visual_verification='automated_all_pages_checked')
    except Exception as error:
        value.update(status='needs_attention',reason=security.redact(error))
    if root:_record(root,value)
    return value
