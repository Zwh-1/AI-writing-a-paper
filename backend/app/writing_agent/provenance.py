"""Check original permissions before sending derived text."""
from .. import db,security,documents
from .common import digest,fail

_PARSER_REPLACEMENTS={'pdf_layout_reparse','pdf_ocr_layout_upgrade','pdf_margin_projection'}


def _file_access_stamp(pid,fid):
    # Permission stamps describe original files and their parents, not the
    # current parser head. A re-index alone must not revoke derived prose.
    if not security.file_allows_remote(fid,pid):
        fail('SOURCE_ACCESS_REVOKED','正文的原始文件或派生父文件禁止外发',403,file_id=fid)
    queue=[fid];seen=set();files=[];links=[]
    while queue:
        identity=queue.pop()
        if identity in seen:continue
        seen.add(identity)
        row=db.one('SELECT id,project_id,sha256,active,egress,role FROM files WHERE id=?',(identity,))
        if not row or row['project_id']!=pid or not row['active'] or row['egress']=='local_only':
            fail('SOURCE_ACCESS_REVOKED','正文的原始文件或派生父文件禁止外发',403,file_id=identity)
        files.append(row)
        for link in db.rows('SELECT parent_file_id FROM file_derivations WHERE child_file_id=?',(identity,)):
            links.append((identity,link['parent_file_id']));queue.append(link['parent_file_id'])
    return digest({'files':sorted(files,key=lambda row:row['id']),'parents':sorted(links)})


def _historical_unit_stamp(pid,identity,intent='research'):
    from .. import material_policy
    from ..knowledge_service import source_is_excluded
    unit=db.one('SELECT u.id,u.content_hash,u.review_state,u.locator,p.file_id,p.file_hash FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id WHERE u.id=? AND p.project_id=?',(identity,pid))
    if not unit:fail('SOURCE_ACCESS_REVOKED','历史正文的原文单元不存在',403,unit_id=identity)
    original=db.one('SELECT * FROM files WHERE id=? AND project_id=?',(unit['file_id'],pid))
    unit['material_use']=material_policy.source_context(original,intent) if original else {'allowed_for_intent':False}
    unit['disputes']=db.rows('SELECT state FROM knowledge_disputes WHERE unit_id=?',(identity,))
    unit['locator']=db.loads(unit['locator'],{})
    if (not original or not security.file_allows_remote(unit['file_id'],pid)
        or not unit['material_use']['allowed_for_intent'] or unit['review_state']=='excluded'
        or any(row['state']=='open' for row in unit['disputes'])):
        fail('SOURCE_ACCESS_REVOKED','历史正文的原文已排除、存在争议或禁止外发',403,unit_id=identity)
    if unit['file_hash']!=original['sha256']:
        fail('SOURCE_STALE','历史正文的原件内容已变化，需重新核对',409,unit_id=identity)
    locator=unit['locator'];pages={locator.get('page',1)}|{s.get('locator',{}).get('page') for s in locator.get('segments',[])}
    if any(row['page_number'] in pages for row in db.rows("SELECT page_number FROM pages WHERE file_id=? AND review_state='not_applicable'",(unit['file_id'],))):
        fail('SOURCE_ACCESS_REVOKED','历史正文的原页已排除',403,unit_id=identity)
    source_id=locator.get('source_id')
    if source_id and source_is_excluded(pid,source_id,include_superseded=False):
        fail('SOURCE_ACCESS_REVOKED','历史正文的原文范围已排除',403,unit_id=identity)
    return digest({'unit_id':identity,'unit_hash':unit['content_hash'],'file_access':_file_access_stamp(pid,unit['file_id']),
        'material_use':unit['material_use'],'review_state':unit['review_state'],'semantic_support':'not_inherited'})


def _historical_reading_stamp(pid,identity):
    from .. import material_policy
    row=db.one('SELECT * FROM document_readings WHERE id=? AND project_id=?',(identity,pid))
    if not row:fail('SOURCE_ACCESS_REVOKED','历史阅读记录不存在',403,reading_id=identity)
    original=db.one('SELECT * FROM files WHERE id=? AND project_id=?',(row['file_id'],pid))
    if not original:fail('SOURCE_ACCESS_REVOKED','历史阅读原件不存在',403,reading_id=identity)
    profile=material_policy.source_context(original,row['intent'])
    passages=db.rows('SELECT * FROM document_reading_passages WHERE reading_id=? ORDER BY id',(identity,))
    if not profile['allowed_for_intent'] or not security.file_allows_remote(row['file_id'],pid):
        fail('SOURCE_ACCESS_REVOKED','历史阅读原件的用途或外发权限已撤回',403,reading_id=identity)
    stamps=[]
    for passage in passages:
        stamps.append(_historical_unit_stamp(pid,passage['unit_id'],row['intent']))
        unit=db.one('SELECT content_hash,text FROM knowledge_units WHERE id=?',(passage['unit_id'],))
        if not unit or unit['content_hash']!=passage['unit_hash'] or unit['text'][passage['char_start']:passage['char_end']]!=passage['text']:
            fail('SOURCE_STALE','历史阅读的原文范围已变化',409,reading_id=identity)
        if passage['source_use']!=profile['source_purpose']:
            fail('SOURCE_ACCESS_REVOKED','历史阅读原件的适用用途已变化',403,reading_id=identity)
    return digest({'reading_id':identity,'file_access':_file_access_stamp(pid,row['file_id']),
        'passages':stamps,'semantic_support':'not_inherited'})


def _derived_evidence_stamp(pid,eid,_ancestors=None):
    from ..read_validation import checked
    return checked(('derived_evidence',pid,eid,frozenset(_ancestors or ())),
                   lambda: _derived_evidence_stamp_uncached(pid,eid,_ancestors))


def _derived_evidence_stamp_uncached(pid,eid,_ancestors=None):
    """Authorize existing derived text without declaring old evidence current.

    Only a same-file parser replacement can use the historical source's egress
    grant. Fresh retrieval, explicit pins and semantic checks retain their gates.
    """
    from .common import owned
    from .evidence import allowed_remote,permission_stamp,author_dependencies
    ancestors=set(_ancestors or ())
    if eid in ancestors:fail('SOURCE_ACCESS_REVOKED','正文的证据派生关系存在循环',403,evidence_id=eid)
    ancestors.add(eid)
    item=owned('evidence',eid,pid)
    if item['validity'] not in ('current','historical'):
        fail('SOURCE_ACCESS_REVOKED','正文的证据已被撤回或失效',403,evidence_id=eid)
    if allowed_remote(pid,eid):return permission_stamp(pid,eid)
    if item['origin_type']=='author':
        ids,_=author_dependencies(pid,item['origin_id'])
        if ids:
            return digest({'author':permission_stamp(pid,eid),'origins':[
                _derived_evidence_stamp(pid,identity,ancestors) for identity in ids]})
    if item['origin_type']=='knowledge_unit':
        return _historical_unit_stamp(pid,item['origin_id'],db.loads(item['locator_json'],{}).get('intent','research'))
    if item['origin_type']=='document_reading':
        return _historical_reading_stamp(pid,item['origin_id'])
    if item['origin_type']=='source':
        from ..knowledge_service import source_is_excluded
        mapping=db.setting('document_observation_supersessions',{})
        source=db.one('SELECT s.file_id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?',(item['origin_id'],pid))
        if source and security.file_allows_remote(source['file_id'],pid):
            identity=item['origin_id'];seen=set();chain=[]
            while identity in mapping:
                if identity in seen:break
                seen.add(identity);change=mapping[identity]
                if change.get('reason') not in _PARSER_REPLACEMENTS:break
                if source_is_excluded(pid,identity,include_superseded=False):break
                replacement=change.get('replacement_source_id')
                target=db.one('SELECT file_id FROM sources WHERE id=?',(replacement,))
                if not target or target['file_id']!=source['file_id']:break
                chain.append({'source_id':identity,'replacement_source_id':replacement,'reason':change['reason']})
                identity=replacement
            else:
                if chain and not source_is_excluded(pid,identity):
                    from ..resource_refs import make
                    return digest({'historical_evidence':permission_stamp(pid,eid),
                        'parser_replacements':chain,'current_source':make(pid,'source',identity),
                        'semantic_support':'not_inherited'})
    fail('SOURCE_ACCESS_REVOKED','正文的代码/证据派生来源禁止外发',403,evidence_id=eid)


@db.read_session()
def revision_permissions(pid,rid,_visited=None):
    visited=set() if _visited is None else _visited
    if rid in visited:return digest({'previously_checked_revision':rid})
    visited.add(rid)
    r=db.one('SELECT r.* FROM revisions r JOIN sections s ON s.id=r.section_id WHERE r.id=? AND s.project_id=?',(rid,pid))
    if not r:fail('SOURCE_ACCESS_REVOKED','派生正文版本不存在',403)
    files=set();stamps=[]
    def source(sid):
        row=db.one('SELECT file_id FROM sources WHERE id=?',(sid,))
        if not row or not security.file_allows_remote(row['file_id'],pid):fail('SOURCE_ACCESS_REVOKED','正文的原始资料禁止外发',403)
        files.add(row['file_id'])
    def artifact(aid):
        a=db.one('SELECT * FROM artifacts WHERE id=? AND project_id=?',(aid,pid))
        if not a:fail('SOURCE_ACCESS_REVOKED','正文中的研究产物不存在',403)
        meta=db.loads(a['metadata'],{})
        from ..resource_refs import validate
        validate(pid,meta.get('source_refs',[]),remote=True)
        if meta.get('egress','local_only')=='local_only':fail('SOURCE_ACCESS_REVOKED','正文中的研究产物禁止外发',403)
        if meta.get('source_file_id'):
            if not security.file_allows_remote(meta['source_file_id'],pid):fail('SOURCE_ACCESS_REVOKED','研究产物原件禁止外发',403)
            files.add(meta['source_file_id'])
        for sid in meta.get('source_ids',[]):source(sid)
        for eid in meta.get('evidence_ids',[]):
            stamps.append(_derived_evidence_stamp(pid,eid))
        for source_revision in meta.get('source_revision_ids',[]):
            stamps.append(revision_permissions(pid,source_revision,visited))
    for dep in db.rows('SELECT * FROM dependencies WHERE revision_id=?',(rid,)):
        if dep['upstream_type'].startswith('knowledge:'):
            from ..resource_refs import validate
            ref={'type':dep['upstream_type'][len('knowledge:'):],'id':dep['upstream_id'],'version':dep['upstream_version']}
            if ref['type']=='evidence':stamps.append(_derived_evidence_stamp(pid,ref['id']))
            elif ref['type']=='unit':stamps.append(_historical_unit_stamp(pid,ref['id']))
            elif ref['type']=='file':stamps.append(_file_access_stamp(pid,ref['id']))
            else:validate(pid,[ref],remote=True);stamps.append(ref)
        if dep['upstream_type']=='document_reading':
            stamps.append(_historical_reading_stamp(pid,dep['upstream_id']))
        if dep['upstream_type']=='source':source(dep['upstream_id'])
        if dep['upstream_type']=='knowledge_unit':
            stamps.append(_historical_unit_stamp(pid,dep['upstream_id']))
        if dep['upstream_type']=='fact':
            f=db.one('SELECT * FROM facts WHERE id=? AND project_id=?',(dep['upstream_id'],pid));version=str(dep['upstream_version'])
            if not f:fail('SOURCE_ACCESS_REVOKED','正文依据事实不存在',403)
            if str(f['revision'])!=version:
                history=[db.loads(x['content'],{}) for x in db.rows('SELECT content FROM fact_revisions WHERE fact_id=?',(f['id'],))]
                f=next((x for x in history if str(x.get('revision'))==version),None)
                if not f:fail('SOURCE_ACCESS_REVOKED','无法确认历史事实的原始权限',403)
            ids=db.loads(f.get('source_ids'),[]) if isinstance(f.get('source_ids'),str) else f.get('source_ids',[])
            for sid in ids:source(sid)
            if f.get('artifact_id'):artifact(f['artifact_id'])
    for cite in db.rows('SELECT source_ids FROM citations WHERE revision_id=?',(rid,)):
        for sid in db.loads(cite['source_ids'],[]):source(sid)
    for n in documents.nodes(db.loads(r['document'],{})):
        if n.get('type')=='figure' or n.get('type')=='table' and n.get('attrs',{}).get('artifactId'):artifact(n.get('attrs',{}).get('artifactId'))
    for d in db.rows("SELECT upstream_id FROM object_dependencies WHERE project_id=? AND downstream_type='revision' AND downstream_id=? AND upstream_type='evidence'",(pid,rid)):
        stamps.append(_derived_evidence_stamp(pid,d['upstream_id']))
    for fid in sorted(files):stamps.append(digest(db.one('SELECT sha256,active,egress FROM files WHERE id=?',(fid,))))
    return digest(stamps)
