"""A queue entry refers to immutable, project-bound material, never to live heads."""
import hashlib
import json
import platform
import re
import zlib
from pathlib import Path
from importlib.metadata import version
from fastapi import HTTPException
from . import config, db, documents, security
from .manuscript_markdown import digest
from .manuscript_api import decision,features


def head(pid):
    project=security.require_project(pid)
    rows=db.rows("SELECT id,parent_id,position,title,kind,current_revision_id,goal,dependencies,target_words,stale FROM sections WHERE project_id=? AND state!='archived' ORDER BY position,id",(pid,))
    for s in rows:
        a=decision(s['id']);rid=s['current_revision_id']
        s['approval_id']=a.get('id');s['approved_revision_id']=a.get('revision_id') if a.get('action')=='approve' else None
        s['confirmed']=bool(rid and not s['stale'] and s['approved_revision_id']==rid and a['context_hash']==digest([rid,s['title'],s['goal'],s['target_words'],s['dependencies']]))
    settings={k:db.setting(k+':'+pid) for k in ('frontmatter','template','format','academic_standards','figure_policy')}
    outline=digest([project['outline_revision'],[{k:s[k] for k in ('id','parent_id','position','title','kind','goal','dependencies','target_words')} for s in rows]])
    bibliography=db.rows('SELECT id,revision,metadata FROM bibliography WHERE project_id=? ORDER BY id',(pid,))
    official=db.one('SELECT confirmed_revision_id FROM outline_heads WHERE project_id=?',(pid,)) or {}
    confirmed=official.get('confirmed_revision_id')
    return {'features':features(pid),'sections':rows,'outline_revision_id':confirmed or outline,'tree_hash':outline,'frontmatter':settings['frontmatter'],'template':settings['template'],
            'version':digest([pid,project['title'],project['rule_package_id'],confirmed,outline,rows,settings,bibliography])}


def engine():
    from .exports import renderer
    from .office_renderer import capabilities
    tool=renderer();caps=capabilities()
    fonts=Path('C:/Windows/Fonts')
    return {'converter_version':config.APP_VERSION,'docx':version('python-docx'),'platform':platform.platform(),
            'renderer':tool,'office':caps['registered_com'],'schema':'manuscript.delivery.v1',
            'implementation':digest([Path(__file__).with_name(name+'.py').read_bytes().hex() for name in ('exports','export_checks','delivery_guard','delivery_release','paper_format','math_office')]),
            'fonts':digest(sorted((p.name,p.stat().st_size,p.stat().st_mtime_ns) for p in fonts.iterdir() if p.is_file())) if fonts.exists() else None}


def check_inputs(frozen,strict):
    issues=[];assets={};used=set();target_ids=set();links=[];occurrences=[]
    for sid,rev in frozen['revisions'].items():
        doc=db.loads(rev['document'],{})
        for n in documents.nodes(doc):
            t=n['type'];a=n.get('attrs',{});key=a.get('nodeId')
            if t=='citation':occurrences.append((rev['id'],key,a.get('citationId')))
            if t=='crossReference':links.append((a.get('targetSectionId') or sid,a.get('targetId')))
            if t in ('table','figure'):
                target_ids.add((sid,key));vid=a.get('assetVersionId') or a.get('artifactId')
                if vid:
                    item=frozen['artifacts'].get(vid);sha=(item or {}).get('sha256');assets[vid]=sha;used.add(vid)
                    if not item or (t=='figure' and not sha):issues.append(f'{sid}/{key} 缺少资产 {vid}')
                    if sha:
                        path=security.safe_object(sha)
                        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=sha:issues.append(f'{sid}/{key} 资产损坏或缺失 {vid}')
                        elif t=='figure':
                            from PIL import Image
                            try:
                                with Image.open(path) as image:image.verify()
                            except (OSError,ValueError):issues.append(f'{sid}/{key} 图片无法解码')
                elif t=='figure':issues.append(f'{sid}/{key} 缺少图片标识')
                if t=='table':
                    spans={};widths=[]
                    for i,row in enumerate(n.get('content',[])):
                        col=0
                        for cell in row.get('content',[]):
                            while spans.get(col,0)>i:col+=1
                            attr=cell.get('attrs',{});w=attr.get('colspan') or 1
                            for x in range(col,col+w):spans[x]=i+(attr.get('rowspan') or 1)
                            col+=w
                        widths.append(sum(v>i for v in spans.values()))
                    if not widths or not widths[0] or len(set(widths))!=1 or max(spans.values(),default=0)>len(widths):issues.append(f'{sid}/{key} 表格列数或合并范围异常')
            if strict and t=='text' and re.search(r'【[^】]*(?:待补|待核实|占位|引用失效)|\b(?:TODO|FIXME)\b',n.get('text','')):issues.append(f'{sid} 存在占位内容')
            if strict and t in ('inlineFormula','formula'):
                from .math_office import convert
                from .ooxml_preserve import omml
                try:omml(a.get('omml') or convert(a.get('latex') or a.get('expression','')))
                except Exception:issues.append(f'{sid}/{key} 公式无法转换')
    for target in links:
        if target not in target_ids:issues.append('交叉引用失效 '+str(target))
    if strict:
        mapped={(c['revision_id'],c['node_id'],c['reference_id']) for c in frozen['citations']}
        if set(occurrences)!=mapped or len(occurrences)!=len(mapped):issues.append('正文引用与引用记录不一致')
        for finding in frozen['findings']:
            if finding['severity']=='blocker' and finding['result']!='pass' and finding['status']=='open':issues.append(finding['message'])
        if issues:raise HTTPException(409,{'code':'DELIVERY_BLOCKED','message':'定稿校验未通过','issues':issues})
    return assets,issues


def freeze_visual_checks(pid,f):
    from .figure_standards import evaluate, DEFAULT
    from .visual_reuse import inspect
    from .paper_format import resolve
    from .citation_placement import normalize_document_citations
    from .export_visuals import normalize_notes
    from .rule_registry import bind_ancestors
    policy=resolve(pid,package=f['package'],settings=f['settings'].get('format:'+pid) or {},project=f['project'])
    settings={**DEFAULT,**(f['settings'].get('figure_policy:'+pid) or {}),**policy.get('components',{}).get('figure_policy',{})}
    settings['_format_hash']=hashlib.sha256(db.dumps({'format':f['settings'].get('format:'+pid) or {},'template':f['settings'].get('template:'+pid)}).encode()).hexdigest()
    selected=[];checks={}
    for s in f['sections']:
        rev=f['revisions'].get(s['id'])
        if not rev:continue
        doc=normalize_document_citations(db.loads(rev['document'],{}))
        doc,_=normalize_notes(doc,bind_ancestors(s,sections=f['sections']),f['package'],f['project'],f['artifacts'])
        selected.append({'section':s,'revision':rev,'document':doc})
        for n in documents.nodes(doc):
            if n['type'] not in ('figure','table'):continue
            a=n['attrs'];asset=f['artifacts'].get(a.get('assetVersionId') or a.get('artifactId'))
            if asset:checks[s['id']+':'+a['nodeId']]=inspect(pid,asset['id'],a.get('assetVersionId'),s['id'])
    f['visual_reuse']=checks;f['figure_report']=evaluate(pid,selected,f['artifacts'],settings)


def capture(pid,options):
    from .export_service import prepare
    if '_snapshot' in options:raise HTTPException(422,'不能直接指定服务端快照')
    opts=dict(options);expected=opts.pop('expected_version',None);current=head(pid)
    if expected is not None and expected!=current['version']:raise HTTPException(409,'正文、提纲或设置已变更，请刷新后再导出')
    strict=opts.get('mode',opts.get('writing_policy','draft'))=='strict';scope=opts.get('section_ids')
    if scope is not None and (strict or opts.get('format','docx')!='docx' or not isinstance(scope,list) or not scope or not all(isinstance(v,str) for v in scope) or not set(scope)<={s['id'] for s in current['sections'] if s['current_revision_id']}):raise HTTPException(422,'局部试排仅允许选择已有正文的草稿 Word 章节')
    if scope:opts.update(include_submission_copy=False,cover_note='局部试排，非全篇定稿')
    if strict and opts.get('format','docx')=='docx':
        if not current['features']['publication']:raise HTTPException(409,'本项目暂未开放定稿发布')
        missing=[s['title'] for s in current['sections'] if not s['confirmed']]
        if not current['sections'] or missing:raise HTTPException(409,'请确认当前版本的全部章节 '+ '、'.join(missing))
        opts.update(pdf=True,submission_ready=True);opts.setdefault('include_submission_copy',False)
    if not strict:opts['submission_ready']=False
    prepared=prepare(pid,opts);f=prepared['snapshot'];opts['mode']=prepared['mode']
    assets,issues=check_inputs(f,strict);prepared['checks']['resource_issues']=issues
    if opts.get('format','docx')=='docx':freeze_visual_checks(pid,f)
    adopted={}
    for x in f['citations']:
        rid=x['reference_id'];snap=x['reference_snapshot']
        if opts.get('reference_metadata')=='adopted' and adopted.setdefault(rid,snap)!=snap:raise HTTPException(409,'同一书目有不同采用版本，请核对后选择当前书目信息')
    if opts.get('reference_metadata')=='adopted':
        for rid,meta in adopted.items():f['references'][rid]['metadata']=meta
    rev_ids=[(s['id'],s['current_revision_id']) for s in f['sections']]
    manifest={'project_id':pid,'sections':rev_ids,'head':current,'outline_revision_id':current['outline_revision_id'],
              'approvals':{s['id']:s['approval_id'] for s in current['sections']},'paper_hash':opts.get('candidate_preview_hash') or opts.get('reviewed_candidate_hash')}
    tools=engine();settings=f['settings']
    manifest['pinned_objects']=[*assets.values(),settings.get('template:'+pid),settings.get('frontmatter:'+pid)]
    mid=digest(manifest)
    used_assets={f['artifacts'][a]['id'] for a in assets if a in f['artifacts']}
    f['artifacts']={k:v for k,v in f['artifacts'].items() if k in assets or k in used_assets}
    lineage={'manuscript_revision_id':mid,'outline_revision_id':manifest['outline_revision_id'],'bibliography_revision_id':digest(f['references']),
             'asset_manifest_hash':digest(assets),'assets':assets,'template_id':settings.get('template:'+pid),'template_version':settings.get('template:'+pid),
             'frontmatter':settings.get('frontmatter:'+pid),'approval_events':manifest['approvals'],'tools':tools,'settings':opts,'head_version':current['version'],'tree_hash':current['tree_hash'],'section_titles':{s['id']:s['title'] for s in f['sections']},
             'evidence_hash':digest(f['project_evidence']),'sections':rev_ids,'reference_order':list(dict.fromkeys(c['reference_id'] for c in f['citations']))}
    from .manuscript_counts import snapshot_report
    length=snapshot_report(f,f['project'].get('current_budget_revision_id'),scope)
    if length:
        prepared['checks']['word_budget']=length
        lineage.update(budget_revision_id=length['budget_revision_id'],counting_rule_id=length['counting_rule_id'])
    if f.get('citation_audit'):lineage['citation_plan_revision_id']=f['citation_audit']['plan_id']
    stable={k:v for k,v in f.items() if k not in ('created_at','findings','project')}
    stable['project']={k:v for k,v in f['project'].items() if k!='updated_at'}
    stable['findings']=[{k:v for k,v in x.items() if k not in ('created_at','id')} for x in f['findings']]
    sid=digest([lineage,stable,prepared.get('writing_report')]);prepared.update(snapshot_id=sid,lineage=lineage)
    raw=zlib.compress(db.dumps(prepared).encode('utf8'),3)
    db.execute('INSERT OR IGNORE INTO manuscript_revisions VALUES(?,?,?,?)',(mid,pid,db.dumps(manifest),db.now()))
    db.execute('INSERT OR IGNORE INTO export_snapshots VALUES(?,?,?,?,?,?,?)',(sid,pid,mid,db.dumps(opts),raw,hashlib.sha256(raw).hexdigest(),db.now()))
    return {**opts,'_snapshot':sid}


def load(pid,sid):
    row=db.one('SELECT * FROM export_snapshots WHERE project_id=? AND id=?',(pid,sid))
    if not row or hashlib.sha256(row['payload']).hexdigest()!=row['payload_hash']:raise HTTPException(409,'原快照缺失或损坏，已停止重放')
    prepared=json.loads(zlib.decompress(row['payload']))
    if prepared['snapshot_id']!=sid or prepared['snapshot']['project']['id']!=pid:raise HTTPException(409,'快照归属不一致')
    return prepared,prepared['lineage']['settings'].copy()


def validate_files(prepared):
    line=prepared['lineage'];front=line.get('frontmatter') or {}
    if line['tools']!=engine():raise ValueError('排版程序或字体环境已变更，请创建新快照')
    for sha in [*line['assets'].values(),line.get('template_id'),*((front.get(k) or {}).get('sha256') for k in ('cover','declaration') if front.get(k+'_enabled'))]:
        if sha:
            path=security.safe_object(sha)
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=sha:raise ValueError('版本对象缺失或损坏 '+sha)
