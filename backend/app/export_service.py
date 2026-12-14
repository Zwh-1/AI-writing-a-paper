"""Shared export policy, immutable input snapshot and explicit output artifacts."""
import hashlib
import mimetypes
from urllib.parse import quote
from fastapi import HTTPException
from . import db, security


def prepare(pid, options):
    if options.get('reviewed_candidate_task_id'):
        from .paper_candidate_preview_export import prepare as candidate_draft
        return candidate_draft(pid,options,reviewed=True)
    if options.get('candidate_preview_task_id'):
        from .paper_candidate_preview_export import prepare as candidate_preview
        return candidate_preview(pid,options)
    from . import reviews
    from .export_checks import freeze
    mode = options.get('mode', options.get('writing_policy', 'draft'))
    if mode not in ('draft', 'strict'):
        raise HTTPException(422, '导出模式无效')
    security.require_project(pid)
    reviews.run(pid)
    with db.transaction():
        frozen = freeze(pid)
        from .citation_audit import freeze as citation_freeze
        citation_report=citation_freeze(pid,mode=='strict')
        if citation_report:frozen['citation_audit']=citation_report
        from .paper_plan_runtime import export_status
        frozen['paper_plan_report']=export_status(pid,frozen,strict=mode=='strict')
        from .paper_frontmatter import resolve as frontmatter_policy, selected as frontmatter_originals
        try:
            policy = frontmatter_policy(frozen['settings'].get('frontmatter:' + pid))
            originals = frontmatter_originals(policy)
            if options.get('preserve_template') and (not policy['cover_enabled'] or originals):
                raise ValueError('完整模板模式保留模板自带的封面与声明；使用独立文件或关闭封面时，请取消“保留模板”后导出')
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        from .academic_standards import report as bibliography_report
        standards=frozen['settings']['academic_standards:'+pid]
        cited_ids={row['reference_id'] for row in frozen['citations']}
        reference_report=bibliography_report([row for key,row in frozen['references'].items() if key in cited_ids],standards)
        if mode=='strict' and (reference_report['unresolved_conflicts'] or standards['bibliography_version']!='legacy' and reference_report['errors']):
            raise HTTPException(409,{'code':'ACADEMIC_STANDARD_ISSUES','message':'正式导出前请处理规范冲突和已引用书目缺项','report':reference_report})
        report = None
        if mode == 'strict' or db.one('SELECT id FROM thesis_core_versions WHERE project_id=? LIMIT 1', (pid,)):
            from .writing_agent.paper_review import export_report
            report = export_report(pid, mode == 'strict')
        from .rule_compliance import preflight as rule_gate
        rule_report=rule_gate(frozen,strict=mode=='strict')
        from .paper_format import resolve
        formatting = resolve(pid, package=frozen['package'], settings=frozen['settings'].get('format:' + pid) or {}, project=frozen['project'])
        if mode == 'strict' and formatting['conflicts']:
            raise HTTPException(409, '已发布排版规则存在冲突，请先处理后正式导出')
    identity = hashlib.sha256(db.dumps({'project': pid, 'revisions': frozen['revisions'], 'references': frozen['references'], 'citation_audit':frozen.get('citation_audit'),
        'artifacts': frozen['artifacts'], 'rules': frozen['package'], 'settings': frozen['settings'],
        'file_versions':frozen['file_versions'],'research_trace':frozen.get('research_trace',{})}).encode()).hexdigest()
    return {'snapshot': frozen, 'snapshot_id': identity, 'mode': mode, 'writing_report': report,
            'checks': {'rules':rule_report,'writing': report, 'bibliography':reference_report, 'format_conflicts': formatting['conflicts'], 'visual_verification': 'not_run'}}


def artifacts(identity,internal_folder=None):
    from .config import DATA
    from .delivery_release import allowed,artifact_folder
    row=db.one('SELECT * FROM exports WHERE id=?',(identity,))
    if not row:return []
    manifest=db.loads(row['manifest'],{})
    folder = internal_folder or artifact_folder(DATA / 'exports' / identity,manifest)
    if not folder.is_dir():
        return []
    result = []
    for path in sorted(folder.iterdir()):
        if internal_folder is None and not allowed(row,manifest,path.name):continue
        if path.is_symlink() or not path.is_file() or path.name.endswith(('.pending.pdf','.superseded.pdf')):
            continue
        role = 'archive' if path.suffix == '.zip' else 'report' if any(word in path.name for word in ('报告', '清单', '回执', 'warnings', 'manifest', '映射', 'trace')) else 'source' if path.suffix in ('.tex', '.bib') else 'document'
        if path.name.startswith('page-'):role='page'
        expected=manifest.get('allowed_files',{}).get(path.name)
        actual=hashlib.sha256(path.read_bytes()).hexdigest()
        if expected and actual!=expected:continue
        result.append({'name': path.name, 'role': role, 'media_type': mimetypes.guess_type(path.name)[0] or 'application/octet-stream',
            'download_url': f'/api/v1/exports/{identity}/files/{quote(path.name)}', 'sha256': actual})
    return result


def describe(row):
    manifest = db.loads(row['manifest'], {})
    format_ = manifest.get('export_format') or ('latex' if row['filename'] == 'latex-project.zip' else 'markdown' if row['filename'] == 'document.md' else 'docx')
    from .delivery_release import reviews
    return {**row, 'page_reviews':reviews(row['id']) if manifest.get('page_qa') else {},
            **{k:manifest.get(k) for k in ('lineage','output_hash','pdf_hash','page_qa','parent_export_id','reason','error','section_ids','published_at','primary_docx')},
            'historical_incomplete':not bool(manifest.get('lineage')), 'format': format_, 'mode': manifest.get('mode', 'draft'), 'snapshot_id': manifest.get('snapshot_id'),
            'delivery_receipt': manifest.get('delivery_receipt'),
            'checks': manifest.get('checks', {'visual_verification': manifest.get('visual_check', 'not_run')}), 'artifacts': artifacts(row['id'])}


def history(pid):
    security.require_project(pid)
    return [describe(row) for row in db.rows('SELECT * FROM exports WHERE project_id=? ORDER BY created_at DESC,id', (pid,))]


def generate(pid, options, task_id=None):
    from .delivery_release import run
    return run(pid,options,task_id,_render)


def _render(pid, options, task_id, prepared):
    if options.get('reviewed_candidate_task_id'):
        if options.get('mode','draft')!='draft' or options.get('include_submission_copy',False):
            raise HTTPException(422,'模型审查草稿不能作为人工批准或提交副本导出')
        options={**options,'mode':'draft','include_submission_copy':False,'preserve_template':False,
                 'cover_note':'模型审查草稿：仍需作者复核，未作人工批准'}
    if options.get('candidate_preview_task_id'):
        from .paper_candidate_preview_export import NOTE
        if options.get('mode','draft')!='draft' or options.get('include_submission_copy',False):
            raise HTTPException(422,'候选预览不能作为已审稿或提交副本导出')
        options={**options,'mode':'draft','include_submission_copy':False,'preserve_template':False,'cover_note':NOTE}
    format_ = options.get('format', 'docx')
    if format_ not in ('docx', 'latex', 'markdown'):
        raise HTTPException(422, '导出格式无效')
    if format_ == 'docx':
        from .exports import export_project
        result = export_project(pid, options, task_id, prepared=prepared)
    elif format_ == 'latex':
        from .research_delivery import latex_project
        result = latex_project(pid, options, prepared=prepared)
    else:
        result = markdown(pid, prepared)
    row = db.one('SELECT * FROM exports WHERE id=?', (result['export_id'],))
    manifest = db.loads(row['manifest'], {})
    manifest.update(export_format=format_, mode=prepared['mode'], snapshot_id=prepared['snapshot_id'], checks=prepared['checks'])
    if prepared.get('candidate_preview'):manifest['candidate_preview']=prepared['candidate_preview']
    from .ai_contracts import digest
    from .config import DATA
    folder=DATA/'tmp'/row['id']
    if row['id']!=prepared['attempt_id']:
        # Adapters may allocate their own ID. Move their artifact to staging and
        # expose only the attempt identity, never an unchecked adapter path.
        if row['project_id']!=pid or not prepared.get('candidate_preview'):raise ValueError('渲染器返回了错误的交付标识')
        old=row['id'];folder=DATA/'tmp'/prepared['attempt_id']
        (DATA/'exports'/old).rename(folder)
        db.execute("UPDATE exports SET id=?,status='staging' WHERE id=? AND project_id=?",(prepared['attempt_id'],old,pid))
        row['id']=result['export_id']=prepared['attempt_id']
    receipt={'schema':'paper.delivery.v1','export_id':row['id'],'snapshot_id':prepared['snapshot_id'],
        'sections':[{'section_id':sid,'revision_id':revision['id']} for sid,revision in prepared['snapshot']['revisions'].items()],
        'candidate_preview':prepared.get('candidate_preview'),
        'mode':prepared['mode'],'human_approval_implied':False,
        'review_report_hash':digest(prepared.get('writing_report')) if prepared.get('writing_report') else None,
        'checks':prepared['checks'],'visual_verification':prepared['checks'].get('visual_verification','not_run'),
        'artifacts':[{key:item[key] for key in ('name','sha256','media_type')} for item in artifacts(row['id'],folder) if item['role'] in ('document','source')],
        'created_at':db.now()}
    manifest['delivery_receipt']=receipt
    from .config import DATA
    (folder/'交付回执.json').write_text(db.dumps(receipt),encoding='utf-8')
    db.execute('UPDATE exports SET manifest=? WHERE id=?', (db.dumps(manifest), row['id']))
    return {**result, **{key: value for key, value in describe({**row, 'manifest': db.dumps(manifest)}).items() if key in ('format', 'mode', 'snapshot_id', 'checks', 'artifacts','delivery_receipt')}}


def markdown(pid, prepared):
    from .config import DATA
    from .export_checks import markdown_document
    from .documents import nodes
    from .delivery_release import export_paths
    frozen=prepared['snapshot'];export_id,folder=export_paths(prepared)
    from .figure_standards import DEFAULT,inventory
    snapshots=[{'section':s,'revision':frozen['revisions'][s['id']],
        'document':db.loads(frozen['revisions'][s['id']]['document'],{})}
        for s in frozen['sections'] if s['id'] in frozen['revisions']]
    policy={**DEFAULT,**(frozen['settings'].get('figure_policy:'+pid) or {})}
    policy['_format_hash']=hashlib.sha256(db.dumps({'format':frozen['settings'].get('format:'+pid) or {},
        'template':frozen['settings'].get('template:'+pid)}).encode()).hexdigest()
    figure_rows=inventory(pid,policy,snapshots,frozen['artifacts'],section_plan=frozen['sections'])
    by_id={s['id']:s for s in frozen['sections']}
    parts = ['# ' + frozen['project']['title']]
    for section in frozen['sections']:
        depth=2;parent=section.get('parent_id');seen={section['id']}
        while parent in by_id and parent not in seen:
            seen.add(parent);depth+=1;parent=by_id[parent].get('parent_id')
        parts.append('#'*min(depth,6)+' '+section['title'])
        revision = frozen['revisions'].get(section['id'])
        if revision:
            parts.append(markdown_document(db.loads(revision['document'], {}),figure_rows,section['id']))
    from .bibliography_format import render as render_reference
    used_refs=list(dict.fromkeys(row['reference_id'] for row in frozen['citations']))
    for index,reference_id in enumerate(used_refs,1):
        parts=[part.replace('[cite:'+reference_id+']','['+str(index)+']') for part in parts]
    if used_refs:
        parts.append('## 参考文献')
        parts.extend('['+str(index)+'] '+render_reference(db.loads(frozen['references'][identity]['metadata'],{}),
            frozen['settings']['academic_standards:'+pid]['bibliography_version'])['text'] for index,identity in enumerate(used_refs,1))
    (folder / 'document.md').write_text('\n\n'.join(parts), encoding='utf-8')
    from PIL import Image
    used={node['attrs'].get('assetVersionId') or node['attrs'].get('artifactId')
        for revision in frozen['revisions'].values() for node in nodes(db.loads(revision['document'],{}))
        if node.get('type')=='figure' and node.get('attrs',{}).get('artifactId')}
    for resource_id in used:
        artifact=frozen['artifacts'].get(resource_id)
        if not artifact or not artifact['sha256']:raise HTTPException(409,'正文图片版本缺少资源')
        with Image.open(security.safe_object(artifact['sha256'])) as picture:
            picture.convert('RGB').save(folder/('图-'+resource_id+'.png'),format='PNG')
    (folder / 'knowledge-trace.json').write_text(db.dumps({'knowledge':frozen.get('graph_wiki', {}),'research':frozen.get('research_trace',{})}), encoding='utf-8')
    (folder / 'academic-standards.json').write_text(db.dumps(prepared['checks']['bibliography']),encoding='utf-8')
    db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)', (export_id, pid, db.dumps({'mode': prepared['mode']}), 'document.md', 'staging' if prepared.get('attempt_id') else 'ready', db.now()))
    return {'export_id': export_id, 'download': f'/api/v1/exports/{export_id}/files/document.md'}
