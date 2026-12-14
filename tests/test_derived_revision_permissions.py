"""Historical manuscript access is separate from fresh semantic evidence use."""
import pytest
from fastapi import HTTPException
from app import db,documents,security,paper_writing,resource_refs,document_reading,knowledge_units
from app.writing_agent import evidence,contracts,repository
from app.writing_agent.common import dependency,state,update_state
from app.writing_agent.provenance import revision_permissions
from test_writing_agent import env
from test_workbench import client
from test_project_retrieval_v2 import research
from test_document_reading import paper,open_paper


def replaced(env):
    item=research(env,'文献的原始观察，不能证明本项目测试通过。');sid=db.uid();fid=item['payload']['file_id']
    text='重新排版后的同一文献原文，仍需核对语义。'
    db.execute('INSERT INTO sources(id,file_id,locator,text,normalized,kind,method,verified) VALUES(?,?,?,?,?,?,?,?)',(sid,fid,'{"page":1}',text,text,'evidence','native',1))
    db.set_setting('document_observation_supersessions',{item['origin_id']:{'replacement_source_id':sid,'reason':'pdf_layout_reparse'}})
    return item,sid,fid


def body(env,ids):
    section=security.require_section(env['sid']);revision=documents.save(section,documents.text_document('已有正文，保留其历史来源。'),section['current_revision_id'])
    for eid in ids:
        item=evidence.get(env['pid'],eid)
        dependency(env['pid'],'evidence',eid,item['origin_version'],'revision',revision['id'],'1')
    return revision['id']


def typed_dependency(pid,sid,rid,kind,identity,version):
    db.execute('INSERT INTO dependencies(id,project_id,section_id,revision_id,upstream_type,upstream_id,upstream_version) VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,sid,rid,'knowledge:'+kind,identity,version))


def test_parser_replacement_allows_historical_text_but_not_fresh_observation(env):
    item,replacement,fid=replaced(env);rid=body(env,[item['id']])
    assert revision_permissions(env['pid'],rid)
    assert not evidence.allowed_remote(env['pid'],item['id'])
    with pytest.raises(HTTPException) as denied:evidence.get(env['pid'],item['id'],remote=True)
    assert denied.value.detail['code']=='SOURCE_REPLACED'


@pytest.mark.parametrize('change',['local_only','inactive','excluded_page','replacement_cycle','cross_file','unrecognized_reason','withdrawn_evidence'])
def test_historical_exception_cannot_bypass_real_restrictions(env,change):
    item,replacement,fid=replaced(env);rid=body(env,[item['id']]);assert revision_permissions(env['pid'],rid)
    if change=='local_only':db.execute("UPDATE files SET egress='local_only' WHERE id=?",(fid,))
    elif change=='inactive':db.execute('UPDATE files SET active=0 WHERE id=?',(fid,))
    elif change=='excluded_page':
        page=db.uid();db.execute("INSERT INTO pages(id,file_id,page_number,review_state) VALUES(?,?,1,'not_applicable')",(page,fid));db.execute('UPDATE sources SET page_id=? WHERE id IN (?,?)',(page,item['origin_id'],replacement))
    elif change=='replacement_cycle':
        mapping=db.setting('document_observation_supersessions',{});mapping[replacement]={'replacement_source_id':item['origin_id'],'reason':'pdf_layout_reparse'};db.set_setting('document_observation_supersessions',mapping)
    elif change=='cross_file':
        other=research(env,'另一文件');mapping=db.setting('document_observation_supersessions',{});mapping[item['origin_id']]['replacement_source_id']=other['origin_id'];db.set_setting('document_observation_supersessions',mapping)
    elif change=='unrecognized_reason':
        mapping=db.setting('document_observation_supersessions',{});mapping[item['origin_id']]['reason']='author_withdrew_source';db.set_setting('document_observation_supersessions',mapping)
    else:db.execute("UPDATE evidence_items SET validity='retracted' WHERE id=?",(item['id'],))
    with pytest.raises(HTTPException):revision_permissions(env['pid'],rid)


def test_parent_file_revocation_is_rechecked_on_each_historical_read(env):
    item,replacement,fid=replaced(env);rid=body(env,[item['id']]);assert revision_permissions(env['pid'],rid)
    parent=research(env,'原始导入包');parent_id=parent['payload']['file_id'];security.link_derivation(fid,parent_id,'import')
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(parent_id,))
    with pytest.raises(HTTPException):revision_permissions(env['pid'],rid)


def test_historical_author_dependency_recurses_without_promoting_old_sources(env):
    item,replacement,fid=replaced(env)
    old=contracts.save_contract(env['pid'],env['sid'],{'goal':'历史任务','evidence_ids':[item['id']]},state(env['pid'])['revision'],publish=False)
    author=evidence.create(env['pid'],{'kind':'author_statement','origin_type':'author','origin_id':old['id'],'text':'历史任务意图'})
    rid=body(env,[author['id']]);assert not evidence.allowed_remote(env['pid'],author['id']);assert revision_permissions(env['pid'],rid)
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(fid,))
    with pytest.raises(HTTPException):revision_permissions(env['pid'],rid)


def test_historical_artifact_dependencies_keep_egress_checks(env):
    item,replacement,fid=replaced(env);rid=body(env,[]);aid=db.uid()
    db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,env['pid'],'历史示意图','figure',None,db.dumps({'egress':'selected_content','evidence_ids':[item['id']]}),db.now()))
    revision=db.one('SELECT document FROM revisions WHERE id=?',(rid,));doc=db.loads(revision['document'],{});doc['content'].append({'type':'figure','attrs':{'artifactId':aid}});db.execute('UPDATE revisions SET document=? WHERE id=?',(db.dumps(doc),rid))
    assert revision_permissions(env['pid'],rid)
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(fid,))
    with pytest.raises(HTTPException):revision_permissions(env['pid'],rid)


def test_typed_old_snapshot_dependency_checks_original_binding_not_new_target(env):
    rid=body(env,[]);typed_dependency(env['pid'],env['sid'],rid,'evidence',env['eid'],evidence.get(env['pid'],env['eid'])['origin_version'])
    (env['root']/'new.ts').write_text('export const added = true;',encoding='utf-8')
    snapshot=repository.capture(env['pid'],env['binding']['id']);head=state(env['pid']);update_state(env['pid'],head['revision'],target_snapshot_id=snapshot['id'])
    with pytest.raises(HTTPException):resource_refs.version_of(env['pid'],'evidence',env['eid'],remote=True)
    assert revision_permissions(env['pid'],rid)
    db.execute("UPDATE repository_bindings SET egress_policy='local_only' WHERE id=?",(env['binding']['id'],))
    with pytest.raises(HTTPException):revision_permissions(env['pid'],rid)


def test_real_restriction_is_reported_before_whole_paper_is_started(env):
    item,replacement,fid=replaced(env);rid=body(env,[item['id']])
    assert paper_writing.preflight(env['pid'])['can_start']
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(fid,))
    check=paper_writing.preflight(env['pid']);assert not check['can_start']
    assert check['derived_sources_preflight'][0]['status']=='blocked'
    assert any('现有正文来源检查未通过' in text for text in check['blockers'])
    assert paper_writing.preflight(env['pid'],independent_regeneration=True)['derived_sources_preflight']==[]


def test_reparsed_reading_is_usable_only_as_historical_derived_text(paper):
    c,pid,sid,original,parsed=paper;opened=open_paper(paper);document_reading.read_range(pid,opened['id'],{'ordinal_start':1,'ordinal_end':1})
    reading=document_reading.context(pid,opened['id']);unit_id=reading['passages'][0]['unit_id'];file_ref=resource_refs.make(pid,'file',original['id'])
    section=security.require_section(sid);revision=documents.save(section,documents.text_document('已保存的派生段落。'),None)
    db.execute('INSERT INTO dependencies(id,project_id,section_id,revision_id,upstream_type,upstream_id,upstream_version) VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,sid,revision['id'],'document_reading',opened['id'],reading['version']))
    db.execute('INSERT INTO dependencies(id,project_id,section_id,revision_id,upstream_type,upstream_id,upstream_version) VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,sid,revision['id'],'knowledge_unit',unit_id,reading['passages'][0]['unit_hash']))
    typed_dependency(pid,sid,revision['id'],'unit',unit_id,reading['passages'][0]['unit_hash'])
    typed_dependency(pid,sid,revision['id'],'file',original['id'],file_ref['version'])
    knowledge_units.build(pid,original['id'],engine='legacy')
    with pytest.raises(HTTPException):document_reading.context(pid,opened['id'],remote=True)
    assert revision_permissions(pid,revision['id'])
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    with pytest.raises(HTTPException):revision_permissions(pid,revision['id'])


def test_supersession_decode_cache_observes_live_policy_changes(env):
    from app.knowledge_service import source_is_excluded
    item,replacement,fid=replaced(env)
    assert source_is_excluded(env['pid'],item['origin_id'])
    db.set_setting('document_observation_supersessions',{})
    assert not source_is_excluded(env['pid'],item['origin_id'])
    db.set_setting('document_observation_supersessions',{item['origin_id']:{'replacement_source_id':replacement,'reason':'pdf_layout_reparse'}})
    assert source_is_excluded(env['pid'],item['origin_id'])
    assert not source_is_excluded(env['pid'],item['origin_id'],include_superseded=False)
