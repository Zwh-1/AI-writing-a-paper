"""Staged rendering, artifact allowlists and hash-bound, append-only page review."""
import difflib
import hashlib
import io
import os
import re
import zipfile
from pathlib import Path
from fastapi import HTTPException
from . import config, db, security
from .delivery_snapshot import head, load, validate_files
from .manuscript_markdown import digest


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(folder):
    return {p.name:sha(p) for p in sorted(folder.iterdir()) if p.is_file() and not p.is_symlink() and not p.name.endswith(('.pending.pdf','.superseded.pdf'))}


def allowed(row,manifest,name):
    status=row['status'];files=manifest.get('allowed_files')
    if name!=Path(name).name or ':' in name or name.endswith(('.pending.pdf','.superseded.pdf')):return False
    if files is not None and name not in files:return False
    if status=='awaiting_review':return files is not None and (name in ('检查报告.json','逐页自动检查.json','论文.pdf','交付回执.json','手改差异.txt') or bool(re.fullmatch(r'page-\d{3,}\.png',name)))
    if status in ('ready','published','manual_copy'):
        if status=='published' and files is None:return False
        if files is None and manifest.get('mode')=='strict':return name in ('检查报告.json','检查报告.md','交付回执.json','规则交付失败.json')
        return True
    return status in ('cancelled','blocked','structure_failed','render_failed','qa_failed','conversion_failed') and name in ('规则交付失败.json','检查报告.json','逐页自动检查.json','失败报告.json')


def record(eid):
    row=db.one('SELECT * FROM exports WHERE id=?',(eid,))
    if not row or not re.fullmatch('[A-Za-z0-9_-]+',eid):raise HTTPException(404,'导出不存在')
    security.require_project(row['project_id'])
    manifest=db.loads(row['manifest'],{})
    return row,manifest,artifact_folder(config.DATA/'exports'/eid,manifest)


def artifact_folder(folder,manifest):
    subdir=manifest.get('publication_directory')
    if not subdir:return folder
    if folder.is_symlink() or not re.fullmatch(r'published-[0-9a-f]{32}',subdir):raise HTTPException(409,'发布目录无效')
    return folder/subdir


def download(eid,name):
    row,m,folder=record(eid);p=folder/name
    if not allowed(row,m,name) or folder.is_symlink() or p.is_symlink() or not p.is_file() or p.resolve().parent!=folder.resolve():raise HTTPException(404,'文件尚未发布或不存在')
    expected=m.get('allowed_files',{}).get(name)
    if expected and sha(p)!=expected:raise HTTPException(409,'文件已被替换，停止下载')
    return p


def reviews(eid):
    return {str(r['page']):{'decision':r['decision'],**db.loads(r['details'],{})} for r in db.rows("SELECT * FROM export_quality_reports WHERE export_id=? AND kind='page' ORDER BY rowid",(eid,))}


def event(eid,kind,decision,details,page=None):
    identity=db.uid()
    db.execute('INSERT INTO export_quality_reports VALUES(?,?,?,?,?,?,?)',(identity,eid,kind,page,decision,db.dumps(details),db.now()))
    return identity


def bundle(folder):
    target=folder/'论文交付包.zip';tmp=folder/'.package.tmp'
    with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
        for name in inventory(folder):
            if name not in (target.name,tmp.name) and not name.startswith('page-'):z.write(folder/name,name)
    os.replace(tmp,target)


def export_paths(prepared):
    eid=prepared.get('attempt_id') or db.uid()
    root='tmp' if prepared.get('attempt_id') else 'exports'
    folder=config.DATA/root/eid;folder.mkdir(parents=True,exist_ok=False)
    return eid,folder


def update(eid,status,error=None):
    db.execute('UPDATE export_attempts SET status=?,error=?,updated_at=? WHERE id=?',(status,error,db.now(),eid))


def ensure_active(tid):
    if not tid:return
    task=db.one('SELECT status,cancel_requested FROM tasks WHERE id=?',(tid,))
    if task and (task['cancel_requested'] or task['status']=='cancelled'):raise InterruptedError('用户已取消导出')


def run(pid,options,tid,render):
    from .delivery_snapshot import capture
    from .export_service import describe
    if '_snapshot' not in options:
        with db.transaction():options=capture(pid,options)
    sid=options['_snapshot'];prepared,options=load(pid,sid);eid=db.uid();prepared['attempt_id']=eid
    folder=config.DATA/'tmp'/eid;dest=config.DATA/'exports'/eid;stamp=db.now()
    with db.transaction():
        number=db.one('SELECT count(*) AS n FROM export_attempts WHERE snapshot_id=?',(sid,))['n']+1
        db.execute('INSERT INTO export_attempts VALUES(?,?,?,?,?,?,?,?,?)',(eid,pid,sid,tid,number,'rendering',None,stamp,stamp))
    failure='conversion_failed'
    try:
        ensure_active(tid)
        validate_files(prepared)
        result=render(pid,options,tid,prepared);row=db.one('SELECT * FROM exports WHERE id=?',(eid,))
        m=db.loads(row['manifest'],{});receipt=m['delivery_receipt'];m['lineage']=prepared['lineage'];m['attempt']=number
        m['section_ids']=options.get('section_ids');receipt['lineage']=prepared['lineage'];status='ready'
        update(eid,'checking');failure='structure_failed'
        primary=folder/row['filename'];m['output_hash']=sha(primary);receipt['output_hash']=m['output_hash']
        if m['export_format']=='docx':
            m['primary_docx']=primary.name;report=db.loads((folder/'检查报告.json').read_text('utf8'),{}) if (folder/'检查报告.json').is_file() else {'visual_check':'not_run'}
            strict=m['mode']=='strict'
            if strict and (not report.get('submission_ready_copy',{}).get('generated') or report['docx_property_checks']['artifact_sha256']!=m['output_hash']):raise ValueError('最终 Word 规范化或结构校验失败')
            if strict:
                from .docx_references import navigation_report
                nav=navigation_report(primary)
                if nav['dangling_targets'] or nav['duplicate_bookmarks'] or nav['citation_links']!=len(prepared['snapshot']['citations']):raise ValueError('最终引用与书签数量或目标不符合正文')
                failure='render_failed'
                if report.get('pdf_source_sha256')!=m['output_hash'] or not (folder/'论文.pdf').is_file():raise ValueError('目标 Word 未获得同源分页结果，无法发布')
                failure='qa_failed';qa=page_qa(folder);m['page_qa']=qa
                if not qa['passed']:raise ValueError('逐页检查存在越界或缺页，请修复后再生成')
                m['pdf_hash']=sha(folder/'论文.pdf');status='awaiting_review'
                receipt.update(visual_verification='automated_all_pages_checked',pdf_hash=m['pdf_hash'])
                m['quality_report_id']=event(eid,'automatic','passed',qa);m['visual_check']='awaiting_review'
                m['checks'].update(visual_verification='automated_all_pages_checked',page_qa=qa)
        receipt['status']=status;receipt['quality_report_id']=m.get('quality_report_id')
        (folder/'交付回执.json').write_text(db.dumps(receipt),'utf8')
        if m['export_format']=='docx':
            (folder/'版本清单.json').write_text(db.dumps(m),'utf8');bundle(folder)
        m['allowed_files']=inventory(folder)
        os.replace(folder,dest)
        with db.transaction():
            ensure_active(tid)
            db.execute('UPDATE exports SET manifest=?,status=? WHERE id=?',(db.dumps(m),status,eid));update(eid,status)
        result.update({k:v for k,v in describe({**row,'manifest':db.dumps(m),'status':status}).items() if k not in ('id','manifest')})
        result['files']=[x['name'] for x in result['artifacts']];return result
    except Exception as exc:
        if isinstance(exc,InterruptedError):failure='cancelled'
        error=security.redact(str(exc))[:1200]
        if db.one("SELECT id FROM exports WHERE id=? AND status='blocked'",(eid,)):failure='structure_failed'
        folder.mkdir(parents=True,exist_ok=True) if not dest.exists() else None
        target=dest if dest.exists() else folder
        (target/'失败报告.json').write_text(db.dumps({'stage':failure,'snapshot_id':sid,'error':error}),'utf8')
        if target==folder:os.replace(folder,dest)
        with db.transaction():
            meta={'snapshot_id':sid,'mode':prepared['mode'],'error':error,'lineage':prepared['lineage'],'allowed_files':inventory(dest)}
            db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,manifest=excluded.manifest',(eid,pid,db.dumps(meta),'',failure,stamp));update(eid,failure,error)
        raise


def page_qa(folder):
    from .paper_delivery_export import check_pages
    qa=check_pages(folder);qa.update(docx_hash=sha(folder/'论文.docx'),pdf_hash=sha(folder/'论文.pdf'))
    (folder/'逐页自动检查.json').write_text(db.dumps(qa),'utf8');return qa


def pending(eid,body):
    row,m,folder=record(eid)
    if row['status']!='awaiting_review':raise HTTPException(409,'当前成果不在待复核状态')
    if body.get('output_hash')!=m.get('output_hash') or body.get('pdf_hash')!=m.get('pdf_hash'):raise HTTPException(409,'复核对象版本不一致')
    if folder.is_symlink() or any(not p.is_file() or p.is_symlink() for p in [folder/m['primary_docx'],folder/'论文.pdf']):raise HTTPException(409,'待复核文件缺失，请重新生成')
    if not m['page_qa']['passed'] or sha(folder/m['primary_docx'])!=m['output_hash'] or sha(folder/'论文.pdf')!=m['pdf_hash']:raise HTTPException(409,'文件已变更，需重新检查')
    return row,m,folder


@db.atomic
def page_review(eid,body):
    row,m,folder=pending(eid,body);page=body.get('page');action=body.get('decision')
    if type(page)!=int or not 1<=page<=m['page_qa']['page_count'] or action not in ('accept','repair'):raise HTTPException(422,'页码或复核结论无效')
    download(eid,f'page-{page:03d}.png')
    note=str(body.get('note','')).strip()[:2000]
    if (action=='repair' or m['page_qa']['pages'][page-1].get('warnings')) and not note:raise HTTPException(422,'请记录本页问题或风险复核意见')
    event(eid,'page',action,{'actor':str(body.get('actor') or '本机作者')[:100],'note':note,'output_hash':m['output_hash'],'pdf_hash':m['pdf_hash']},page)
    return reviews(eid)


@db.atomic
def release(eid,body):
    row,m,folder=pending(eid,body);pid=row['project_id'];decisions=reviews(eid)
    for page in range(1,m['page_qa']['page_count']+1):
        d=decisions.get(str(page),{})
        if d.get('decision')!='accept' or d.get('output_hash')!=m['output_hash'] or d.get('pdf_hash')!=m['pdf_hash']:raise HTTPException(409,f'第 {page} 页尚未通过人工复核')
    if inventory(folder)!=m['allowed_files']:raise HTTPException(409,'交付目录发生变化，请重新生成')
    from .manuscript_api import features
    if not features(pid)['publication']:raise HTTPException(409,'本项目暂未开放定稿发布')
    frozen,_=load(pid,m['snapshot_id']);line=frozen['lineage']
    try:validate_files(frozen)
    except (ValueError,OSError) as exc:raise HTTPException(409,'定稿依赖已改变，请重新生成') from exc
    from .citation_audit import validate_frozen
    validate_frozen(pid,frozen['snapshot'])
    current=head(pid)
    if current['tree_hash']!=line['tree_hash'] or current['outline_revision_id']!=line['outline_revision_id'] or {s['id']:s['approval_id'] for s in current['sections']}!=line['approval_events']:raise HTTPException(409,'目录或作者确认已经变化')
    for key,value in frozen['snapshot']['project_evidence'].items():
        if db.one('SELECT * FROM evidence_items WHERE project_id=? AND id=?',(pid,key))!=value:raise HTTPException(409,'关键证据版本变化，请重新复核')
    if security.require_project(pid)['rule_package_id']!=frozen['snapshot']['project']['rule_package_id']:raise HTTPException(409,'适用规则包已变化')
    if any(s['stale'] and s['current_revision_id']==s['approved_revision_id'] for s in current['sections']):raise HTTPException(409,'当前依据已失效')
    m['published_at']=db.now();m['visual_check']='human_reviewed';m['page_reviews']=decisions
    m['checks']['visual_verification']='human_reviewed';m['delivery_receipt'].update(status='published',visual_verification='human_reviewed',page_reviews=decisions,published_at=m['published_at'])
    event(eid,'publish','published',{'actor':str(body.get('actor') or '本机作者'),'output_hash':m['output_hash']})
    # The transaction publishes only the pointer. A failed attempt never rewrites reviewed files.
    import shutil
    stage=folder/('published-'+db.uid());stage.mkdir()
    for name,expected in m['allowed_files'].items():
        if name in ('交付回执.json','论文交付包.zip','版本清单.json'):continue
        shutil.copyfile(folder/name,stage/name)
        if sha(stage/name)!=expected:raise HTTPException(409,'生成发布副本时原件发生变化')
    (stage/'交付回执.json').write_text(db.dumps(m['delivery_receipt']),'utf8')
    (stage/'版本清单.json').write_text(db.dumps({k:v for k,v in m.items() if k!='allowed_files'}),'utf8')
    bundle(stage)
    m.update(allowed_files=inventory(stage),publication_directory=stage.name)
    db.execute("UPDATE exports SET status='published',manifest=? WHERE id=? AND status='awaiting_review'",(db.dumps(m),eid));update(eid,'published')
    db.audit(pid,'manuscript_published',{'export_id':eid,'snapshot_id':m['snapshot_id'],'output_hash':m['output_hash']})
    return {'status':'published','export_id':eid,'output_hash':m['output_hash']}


def hand_edit(eid,file,reason,actor):
    from .paper_frontmatter import validate_docx,MAX_BYTES
    from docx import Document
    row,m,_=record(eid)
    if not reason.strip() or not row['filename'].endswith('.docx'):raise HTTPException(422,'请选择 Word 原稿并说明修改原因')
    original=download(eid,row['filename']);raw=file.file.read(MAX_BYTES+1)
    try:
        validate_docx(raw);before=Document(original);after=Document(io.BytesIO(raw))
    except Exception as exc:raise HTTPException(422,'手改文件校验未通过 '+str(exc)[:220]) from exc
    def lines(doc):return [p.text+'\n' for p in doc.paragraphs]+[' | '.join(c.text for c in r.cells)+'\n' for t in doc.tables for r in t.rows]
    diff=''.join(difflib.unified_diff(lines(before),lines(after),'导出原稿','Word 手改件'))
    new=db.uid();folder=config.DATA/'exports'/new;folder.mkdir();name='手改稿.docx';(folder/name).write_bytes(raw)
    (folder/'手改差异.txt').write_text('请人工复核图表、公式、脚注、批注和分节。\n'+diff,'utf8')
    meta={'mode':'draft','parent_export_id':eid,'parent_hash':sha(original),'output_hash':sha(folder/name),'reason':reason[:2000],'actor':actor[:100],
          'allowed_files':inventory(folder),'manual_review':'pending','snapshot_id':m.get('snapshot_id')}
    db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)',(new,row['project_id'],db.dumps(meta),name,'manual_copy',db.now()))
    return {'export_id':new,'status':'manual_copy','diff':diff[:24000]}


def recover_interrupted():
    """Keep incomplete files for diagnosis. Never promote an abandoned attempt."""
    with db.transaction():
        rows=db.rows("""SELECT a.* FROM export_attempts a LEFT JOIN tasks t ON a.task_id=t.id
            WHERE a.status IN ('rendering','checking') AND (t.id IS NULL OR t.status NOT IN ('running','queued'))""")
        for a in rows:
            eid=a['id'];message='导出中断，临时文件已隔离。请按原快照重试。'
            update(eid,'conversion_failed',message)
            db.execute("UPDATE exports SET status='conversion_failed' WHERE id=? AND status='staging'",(eid,))
        return len(rows)
