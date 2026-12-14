"""Fresh, local-only inspection of a pinned historical visual before reuse."""
from copy import deepcopy
import hashlib
import re
from fastapi import HTTPException
from . import db,security

VERSION='visual.reuse.v1'
MAX_READ=80_000_000


def _error(error):
    detail=getattr(error,'detail',str(error))
    return str(detail.get('message') or detail.get('detail') or detail) if isinstance(detail,dict) else str(detail)


def _semantic(node):
    if node.get('type')=='crossReference':return ''
    if node.get('type')=='text':return node.get('text','')
    text=''.join(_semantic(child) for child in node.get('content',[]))
    return re.sub(r'[（(]见[）)]','',text)


def _revision(pid,rid,remote,scope=None):
    from . import documents
    old=db.one('SELECT r.*,s.current_revision_id,s.state FROM revisions r JOIN sections s ON s.id=r.section_id WHERE r.id=? AND s.project_id=?',(rid,pid))
    if not old or old['state']=='archived':raise HTTPException(409,'来源正文不存在或已归档')
    current=db.one('SELECT * FROM revisions WHERE id=?',(old['current_revision_id'],))
    if not current:raise HTTPException(409,'来源章节没有当前正文')
    old_doc=db.loads(old['document'],{});now_doc=db.loads(current['document'],{})
    if current['id']!=rid:
        by_id={n.get('attrs',{}).get('nodeId'):n for n in now_doc.get('content',[])}
        scoped_ids=None
        if isinstance(scope,dict) and scope.get('revision_id')==rid:
            passages=scope.get('passages')
            if not isinstance(passages,list) or not passages or any(not isinstance(p,dict) or not isinstance(p.get('node_id'),str) for p in passages):
                raise HTTPException(409,'历史图表的局部来源记录损坏')
            scoped_ids={p['node_id'] for p in passages}
            old_ids={n.get('attrs',{}).get('nodeId') for n in old_doc.get('content',[])}
            if not scoped_ids<=old_ids:raise HTTPException(409,'历史图表的局部来源节点缺失')
        for node in old_doc.get('content',[]):
            if node.get('attrs',{}).get('describesFigureId'):continue
            if scoped_ids is not None and node.get('attrs',{}).get('nodeId') not in scoped_ids:continue
            match=by_id.get(node.get('attrs',{}).get('nodeId'))
            if not match or _semantic(match)!=_semantic(node):raise HTTPException(409,'图表所依据的正文内容已变化')
    files=[]
    from .knowledge_service import source_is_excluded
    for doc in (old_doc,now_doc):
        for node in documents.nodes(doc):
            for source_id in node.get('attrs',{}).get('sourceIds',[]):
                row=db.one('SELECT f.* FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?',(source_id,pid))
                if not row or not row['active'] or source_is_excluded(pid,source_id):raise HTTPException(409,'正文来源已失效或被排除')
                files.append([row['id'],row['sha256'],row['active'],row['egress']])
    if remote:
        from .writing_agent.provenance import revision_permissions
        revision_permissions(pid,rid);revision_permissions(pid,current['id'])
    return {'revision_id':rid,'current_revision_id':current['id'],'current_hash':hashlib.sha256(current['document'].encode()).hexdigest(),'files':files},old['text']


def inspect(pid,aid,version_id=None,section_id=None,*,remote=False,persist=False):
    from .asset_service import snapshot,version
    from .visual_quality import output_check,check,report
    from .visual_generation import digest
    from .paper_format import resolve
    security.require_project(pid)
    if version_id is not None and (not isinstance(version_id,str) or not version_id):raise HTTPException(422,'固定版本标识无效')
    if section_id is not None and (not isinstance(section_id,str) or not section_id):raise HTTPException(422,'目标章节标识无效')
    head=db.one('SELECT * FROM artifacts WHERE id=? AND project_id=?',(aid,pid))
    if not head:raise HTTPException(404,'图表不属于当前项目')
    selected=version(pid,aid,version_id) if version_id else snapshot(pid,aid)
    if selected['kind'] not in ('figure','table'):raise HTTPException(422,'此资产不是图片或表格')
    meta=db.loads(selected['metadata'],{});head_meta=db.loads(head['metadata'],{})
    section=security.require_section(section_id) if section_id else None
    if section and (section['project_id']!=pid or section['state']=='archived'):raise HTTPException(404,'目标章节不属于当前项目')
    fmt=resolve(pid,section=section)
    project=security.require_project(pid)
    package=db.one('SELECT rules FROM rule_packages WHERE id=? AND project_id=?',(project['rule_package_id'],pid))
    rows=[];dependencies=[];texts=[];known=False;raw=None;actual_sha=None
    if not isinstance(meta,dict):
        meta={};rows.append(check('reuse_metadata','fail','固定版本的元数据损坏，无法可靠复用'))
    if not isinstance(head_meta,dict):
        head_meta={};rows.append(check('reuse_metadata','fail','当前资产元数据损坏'))
    receipts=meta.get('visual_checks')
    if receipts is not None and (not isinstance(receipts,dict) or receipts.get('after') is not None and not isinstance(receipts.get('after'),dict)):
        rows.append(check('reuse_metadata','fail','历史图表检查记录损坏，请修复后重新检查'))
    sha=selected.get('sha256')
    try:
        path=security.safe_object(sha)
        if not path.is_file():raise ValueError('图表实际文件缺失')
        hasher=hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b''):hasher.update(chunk)
        actual_sha=hasher.hexdigest()
        if actual_sha!=sha:raise ValueError('图表文件哈希与固定版本不符')
        rows.append(check('reuse_file','pass','已读取并核对固定版本的实际文件和哈希'))
        if path.stat().st_size<=MAX_READ:raw=path.read_bytes()
        else:rows.append(check('reuse_large_file','unknown','文件超出本地解码检查范围，需单独核对'))
    except Exception as error:rows.append(check('reuse_file','fail',_error(error)))
    effective=deepcopy(meta)
    if selected['kind']=='table':effective['table_format']=fmt.get('components',{}).get('table_body',{})
    elif not effective.get('spec'):effective['spec']={'kind':'image','title':selected['name']}
    if raw is not None:
        try:
            local=output_check(effective,raw,sha)
            rows.extend(local['checks'])
        except Exception as error:rows.append(check('reuse_metadata','fail','图表结构或检查元数据损坏：'+_error(error)))
        if selected['kind']=='figure':
            from PIL import Image
            import io
            try:
                with Image.open(io.BytesIO(raw)) as image:size=image.size
                requested=meta.get('requested_size')
                if isinstance(requested,str) and re.fullmatch(r'\d+x\d+',requested):
                    required=tuple(map(int,requested.split('x')))
                    rows.append(check('reuse_requested_size','pass' if all(a>=b for a,b in zip(size,required)) else 'fail','已按实际像素重新检查原请求尺寸',actual=size,requested=required))
                if not meta.get('logical_width'):
                    rows.append(check('reuse_readability','unknown','已检查图片文件；文字清晰度、连线与实际放置尺寸仍需视觉核对',actual=size))
            except Exception:pass  # output_check already records the decode failure
    rows.append(check('reuse_old_receipt','pass','旧版检查记录仅供参考；本次按当前程序、实际文件和规则重新检查'))
    from .visual_quality import binding
    previous=(meta.get('visual_checks') or {}).get('after',{}) if isinstance(meta.get('visual_checks'),dict) else {}
    if isinstance(previous,dict) and previous.get('binding')==binding(meta,sha):
        old_rows=previous.get('checks',[])
        for item in old_rows if isinstance(old_rows,list) else []:
            if isinstance(item,dict) and item.get('code')=='independent_review' and item.get('state')=='fail':
                rows.append(check('reuse_prior_semantic_failure','fail','此固定版本的独立语义检查曾明确失败，请修正后生成新版本',findings=item.get('details',{})))
    if head_meta.get('studio_deleted') or meta.get('studio_deleted'):rows.append(check('reuse_deleted','fail','资产已标记删除，不能复用'))
    if remote and (head_meta.get('egress','local_only')!='selected_content' or meta.get('egress','local_only')!='selected_content'):
        rows.append(check('reuse_egress','fail','当前资产或所选历史版本禁止外发，不能送入自动写作'))
    def source(label,callback):
        nonlocal known
        try:
            stamp,text=callback();dependencies.append([label,stamp]);known=True
            if text:texts.append(text)
            rows.append(check('reuse_source','pass',label+'：当前来源有效'))
        except Exception as error:
            dependencies.append([label,{'error':_error(error)}]);rows.append(check('reuse_source','fail',label+'：'+_error(error)))
    def identities(field):
        values=meta.get(field,[])
        if not isinstance(values,list) or any(not isinstance(value,str) or not value for value in values):
            rows.append(check('reuse_metadata','fail','历史图表来源标识无效：'+field));return []
        return list(dict.fromkeys(values))
    for rid in identities('source_revision_ids'):
        source('正文来源 '+str(rid),lambda rid=rid:_revision(pid,rid,remote,meta.get('visual_scope')))
    from .resource_refs import validate,version_of
    refs=meta.get('source_refs',[])
    if not isinstance(refs,list):rows.append(check('reuse_metadata','fail','历史图表来源列表无效'));refs=[]
    for ref in refs:
        if not isinstance(ref,dict):rows.append(check('reuse_metadata','fail','历史图表关联来源格式无效'));continue
        def reference(ref=ref):
            validate(pid,[ref],remote=remote)
            text=''
            if ref['type']=='source':text=(db.one('SELECT text FROM sources WHERE id=?',(ref['id'],)) or {}).get('text','')
            return {'ref':ref,'version':version_of(pid,ref['type'],ref['id'],remote)},text
        source('关联来源 '+str(ref.get('type')),reference)
    for eid in identities('evidence_ids'):
        def evidence(eid=eid):
            from .writing_agent.evidence import get
            item=get(pid,eid,remote=remote)
            if not item['version_current'] or item['validity'] not in ('current','historical'):raise HTTPException(409,'项目证据已过期或撤回')
            return {'id':eid,'version':item['origin_version'],'validity':item['validity']},item.get('payload',{}).get('text','')
        source('项目证据 '+str(eid),evidence)
    if meta.get('source_file_id'):
        def original():
            file=db.one('SELECT * FROM files WHERE id=? AND project_id=?',(meta['source_file_id'],pid))
            if not file or not file['active'] or not security.safe_object(file['sha256']).is_file():raise HTTPException(409,'原始文件已停用或缺失')
            if remote and not security.file_allows_remote(file['id'],pid):raise HTTPException(403,'原始文件禁止外发')
            return {'file_id':file['id'],'sha256':file['sha256'],'egress':file['egress']},''
        source('原始文件',original)
    if not known:rows.append(check('reuse_source_missing','unknown','缺少可追溯的当前来源，不能自动复用；不能用历史通过记录代替来源'))
    old_target=meta.get('visual_target') or {}
    if not isinstance(old_target,dict):old_target={};rows.append(check('reuse_metadata','fail','历史图表目标信息损坏'))
    target={'section_id':section_id,'title':section['title'],'goal':section.get('goal',''),'revision_id':section['current_revision_id']} if section else None
    related=meta.get('related_section_ids') or []
    if not isinstance(related,list):related=[];rows.append(check('reuse_metadata','fail','关联章节信息无效'))
    fit=bool(section and (section_id in related or old_target.get('section_id')==section_id))
    rows.append(check('reuse_target','pass' if fit else 'unknown','目标章节已关联，仍需结合当前段落核对' if fit else '尚未确认历史图表与本次目标章节的适用性'))
    if selected['kind']=='table' and not texts:rows.append(check('reuse_numeric_basis','unknown','本地检查未取得完整的数值依据，字段、数值和单位需要对照原件复核'))
    fingerprint=digest({'checker':VERSION,'asset':{k:selected[k] for k in ('id','sha256','metadata','name','kind')},'head_metadata':head['metadata'],
        'actual_sha256':actual_sha,'sources':dependencies,'rule_package_id':project['rule_package_id'],'rules':package['rules'] if package else None,
        'format':{'components':fmt.get('components'),'config':fmt.get('config'),'version':fmt.get('version')},'target':target})
    approval=db.one("SELECT id,content FROM project_revisions WHERE project_id=? AND kind='visual_reuse_approval' AND json_extract(content,'$.fingerprint')=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(pid,fingerprint))
    if approval and known and section:
        rows=[row for row in rows if not (row['state']=='unknown' and row['code'] in ('visual_semantics','source_semantics','reuse_target','reuse_readability','reuse_numeric_basis'))]
        rows.append(check('reuse_human_review','pass','已记录对此固定版本、当前来源和目标章节的人工核对',approval_id=approval['id']))
    result=report('before_reuse',rows,fingerprint)
    result.update(checker_version=VERSION,asset_id=aid,asset_version_id=selected['id'],sha256=sha,target=target,
        fingerprint=fingerprint,automatic_reuse_allowed=result['state']=='passed' and known and bool(section),
        manual_use_allowed=result['state']!='failed',paid_request=False,original_unchanged=True)
    if persist:
        identity=db.uid()
        db.execute('INSERT INTO project_revisions VALUES(?,?,?,?,?)',(identity,pid,'visual_reuse_check',db.dumps(result),db.now()))
        result['check_id']=identity
    return result


def require(pid,aid,version_id=None,section_id=None,*,automatic=False,remote=False):
    result=inspect(pid,aid,version_id,section_id,remote=remote)
    if result['state']=='failed' or automatic and not result['automatic_reuse_allowed']:
        raise HTTPException(422,{'code':'VISUAL_REUSE_CHECK_FAILED','message':'历史图表复用检查未通过或仍需人工复核，请先检查当前固定版本','checks':result})
    return result


def approve(pid,aid,body):
    if body.get('confirmed') is not True or not isinstance(body.get('note'),str) or not 6<=len(body['note'].strip())<=3000:
        raise HTTPException(422,'请核对实际图表、来源及目标章节，并填写具体核对依据')
    if not body.get('asset_version_id') or not body.get('fingerprint'):raise HTTPException(422,'请先检查并指定固定版本')
    result=inspect(pid,aid,body['asset_version_id'],body.get('section_id'))
    if result['fingerprint']!=body['fingerprint']:raise HTTPException(409,'图表、来源、规则或目标章节已变化，请重新检查')
    if result['state']=='failed':raise HTTPException(422,{'code':'VISUAL_REUSE_CHECK_FAILED','message':'明确失败项不能通过人工确认绕过','checks':result})
    with db.transaction():
        identity=db.uid();record={'fingerprint':result['fingerprint'],'asset_version_id':result['asset_version_id'],
            'section_id':body.get('section_id'),'confirmed':True,'note':str(body['note']).strip()[:3000]}
        db.execute('INSERT INTO project_revisions VALUES(?,?,?,?,?)',(identity,pid,'visual_reuse_approval',db.dumps(record),db.now()))
    return inspect(pid,aid,result['asset_version_id'],body.get('section_id'),persist=True)
