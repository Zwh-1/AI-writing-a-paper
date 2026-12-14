"""Historical visual reuse must inspect bytes, sources, rules and pinned versions anew."""
from copy import deepcopy
import io
import pytest
from PIL import Image
from fastapi import HTTPException
from app import db,documents,security,visual_reuse as reuse,visual_generation as generation,visual_quality,writing_visuals
from app.paper_visuals import TEMPLATES
from app.paper_tables import table_node
from test_workbench import client,project,section,save,file


def asset(client,kind='three_line_table',source=True):
    pid=project(client);sid=section(client,pid);rev=save(client,sid,'账户标识用于校验身份，角色用于区分管理员和用户权限。').json()
    spec={'kind':'three_line_table','title':'账户字段定义','headers':['字段','用途'],'rows':[['account_id','账户标识'],['role','权限角色']]} if kind=='three_line_table' else deepcopy(TEMPLATES['flowchart'])
    result=generation.create(pid,{'spec':spec,'source_context':{'revision_ids':[rev['id']]} if source else {},
         'related_section_ids':[sid],'explanation':'账户标识用于身份校验，角色用于区分权限。'})
    return pid,sid,rev,result


def confirm(pid,sid,value):
    return reuse.approve(pid,value['asset_id'],{'asset_version_id':value['asset_version_id'],'section_id':sid,
        'fingerprint':value['fingerprint'],'confirmed':True,'note':'已对照当前正文和原始字段核对表格内容、关系与章节用途。'})


def test_legacy_has_no_receipt_is_checked_and_does_not_auto_pass(client):
    pid,sid,_,a=asset(client)
    meta=deepcopy(a['metadata']);meta.pop('visual_checks',None)
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(meta),a['id']))
    checked=reuse.inspect(pid,a['id'],section_id=sid,persist=True)
    assert checked['state']=='needs_review' and not checked['automatic_reuse_allowed']
    assert checked['paid_request'] is False and checked['check_id']
    assert any(row['code']=='three_line_table' for row in checked['checks'])


def test_review_enables_automatic_use_only_for_exact_sources_rules_and_target(client):
    pid,sid,_,a=asset(client)
    checked=reuse.inspect(pid,a['id'],a['asset_version_id'],sid)
    approved=confirm(pid,sid,checked)
    assert approved['state']=='passed' and approved['automatic_reuse_allowed']
    assert reuse.inspect(pid,a['id'],a['asset_version_id'],sid,remote=True)['automatic_reuse_allowed']
    other=section(client,pid)
    assert not reuse.inspect(pid,a['id'],a['asset_version_id'],other)['automatic_reuse_allowed']
    db.set_setting('format:'+pid,{'line_spacing':1.4})
    # Style/rule context changes must invalidate the approval, even if bytes remain identical.
    assert not reuse.inspect(pid,a['id'],a['asset_version_id'],sid)['automatic_reuse_allowed']


def test_missing_source_cannot_be_promoted_to_machine_verified(client):
    pid,sid,_,a=asset(client,source=False)
    result=confirm(pid,sid,reuse.inspect(pid,a['id'],a['asset_version_id'],sid))
    assert not result['automatic_reuse_allowed'] and result['state']=='needs_review'


def test_check_does_not_mutate_original_or_historical_metadata(client):
    pid,sid,_,a=asset(client)
    original=db.one('SELECT * FROM artifacts WHERE id=?',(a['id'],))
    frozen=db.one('SELECT * FROM asset_versions WHERE id=?',(a['asset_version_id'],))
    reuse.inspect(pid,a['id'],a['asset_version_id'],sid,persist=True)
    confirm(pid,sid,reuse.inspect(pid,a['id'],a['asset_version_id'],sid))
    assert db.one('SELECT * FROM artifacts WHERE id=?',(a['id'],))==original
    assert db.one('SELECT * FROM asset_versions WHERE id=?',(a['asset_version_id'],))==frozen


def test_file_tamper_is_found_even_with_an_old_pass(client):
    pid,sid,_,a=asset(client)
    security.safe_object(a['sha256']).write_bytes(b'not the original file')
    checked=reuse.inspect(pid,a['id'],a['asset_version_id'],sid)
    assert checked['state']=='failed'
    assert next(r for r in checked['checks'] if r['code']=='reuse_file')['state']=='fail'
    with pytest.raises(HTTPException):confirm(pid,sid,checked)


def test_legacy_bad_content_is_blocked_by_save_boundary(client):
    pid,sid,rev,a=asset(client)
    spec={'kind':'three_line_table','title':'占位记录','headers':['记录','数值','处理说明'],
          'rows':[[str(i),str(i),'校验实际输入后保存对应记录，不将其他行的数据搬入本行。'] for i in range(5)]}
    from app.paper_tables import table_document
    raw=table_document(spec);sha=security.put_blob(raw);meta={**a['metadata'],'spec':spec};meta.pop('visual_checks',None)
    db.execute('UPDATE artifacts SET sha256=?,metadata=? WHERE id=?',(sha,db.dumps(meta),a['id']))
    from app.asset_service import get
    bad=get(pid,a['id'])
    with pytest.raises(HTTPException):documents.save(security.require_section(sid),{'type':'doc','content':[bad['node']]},rev['id'])


def test_source_content_change_blocks_reuse_and_stale_confirmation(client):
    pid,sid,rev,a=asset(client);checked=reuse.inspect(pid,a['id'],a['asset_version_id'],sid)
    changed=db.loads(rev['document']);changed['content'][0]['content']=[{'type':'text','text':'原字段已经撤销，当前采用新的标识与权限设计。'}]
    documents.save(security.require_section(sid),changed,rev['id'])
    assert reuse.inspect(pid,a['id'],a['asset_version_id'],sid)['state']=='failed'
    with pytest.raises(HTTPException) as error:confirm(pid,sid,checked)
    assert error.value.status_code==409


def test_adding_an_unrelated_paragraph_does_not_falsely_revoke_original_source(client):
    pid,sid,rev,a=asset(client)
    changed=db.loads(rev['document']);changed['content'].extend(documents.text_document('额外介绍系统边界。')['content'])
    documents.save(security.require_section(sid),changed,rev['id'])
    checked=reuse.inspect(pid,a['id'],a['asset_version_id'],sid)
    assert not any(r['code']=='reuse_source' and r['state']=='fail' for r in checked['checks'])


def test_local_only_is_checked_locally_but_cannot_feed_auto_writer(client):
    pid,sid,_,a=asset(client)
    meta=deepcopy(a['metadata']);meta['egress']='local_only';db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(meta),a['id']))
    checked=reuse.inspect(pid,a['id'],section_id=sid)
    assert checked['state']!='failed'
    assert reuse.inspect(pid,a['id'],checked['asset_version_id'],sid,remote=True)['state']=='failed'


def test_current_style_change_is_checked_against_real_old_word_file(client):
    pid,sid,_,a=asset(client)
    # An explicit published current rule changes expected border thickness.
    statement='表内中文宋体五号，西文Times New Roman五号；顶线、底线宽度为2.25磅，栏目线宽度为1磅。'
    r=client.post(f'/api/v1/projects/{pid}/rules',json={'statement':statement,'scope':'global','category':'format','modality':'mandatory','state':'confirmed','conditions':{'scope_note':'仅针对论文表格'}})
    assert r.status_code==200,r.text
    assert client.post(f'/api/v1/projects/{pid}/rule-packages').status_code==200
    checked=reuse.inspect(pid,a['id'],a['asset_version_id'],sid)
    assert checked['state']=='failed'
    assert next(r for r in checked['checks'] if r['code']=='three_line_table')['state']=='fail'


@pytest.mark.parametrize('metadata',[[],{'source_refs':'broken'},{'source_revision_ids':[{}]},{'related_section_ids':1},{'visual_checks':{'after':'broken'}}])
def test_broken_legacy_metadata_produces_failure_instead_of_server_error(client,metadata):
    pid,sid,_,a=asset(client)
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(metadata),a['id']))
    checked=reuse.inspect(pid,a['id'],section_id=sid)
    assert checked['state']=='failed'


def test_api_ownership_and_fixed_version_contract(client):
    pid,sid,_,a=asset(client);other=project(client)
    assert client.post(f'/api/v1/projects/{other}/asset-library/{a["id"]}/reuse-check',json={}).status_code==404
    response=client.post(f'/api/v1/projects/{pid}/asset-library/{a["id"]}/reuse-check',json={'asset_version_id':a['asset_version_id'],'section_id':sid})
    assert response.status_code==200,response.text
    assert response.json()['asset_version_id']==a['asset_version_id']
    assert not db.rows('SELECT * FROM generation_runs')


def test_automatic_insertion_is_pinned_and_rechecked(client):
    pid,sid,rev,a=asset(client)
    confirm(pid,sid,reuse.inspect(pid,a['id'],a['asset_version_id'],sid))
    paragraph=documents.normalize(documents.text_document('该表说明账户字段与用途。'))['content'][0]
    allowed=[{'id':a['id'],'asset_version_id':a['asset_version_id'],'caption':'账户字段定义','purpose':'design_schematic'}]
    inserted=writing_visuals.insert_existing(pid,[a['id']],allowed,paragraph,sid)
    assert inserted[0]['attrs']['assetVersionId']==a['asset_version_id']
    # New bytes with a new version cannot silently change what the frozen input means.
    raw=db.one('SELECT metadata FROM artifacts WHERE id=?',(a['id'],));meta=db.loads(raw['metadata']);meta['explanation']='新版本另有用途。'
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(meta),a['id']))
    with pytest.raises(HTTPException):writing_visuals.insert_existing(pid,[a['id']],allowed,deepcopy(paragraph),sid)


def test_old_bound_semantic_failure_cannot_be_confirmed_away(client):
    pid,sid,_,a=asset(client)
    meta=deepcopy(a['metadata'])
    meta['visual_checks']['after']={'binding':visual_quality.binding(meta,a['sha256']),'checks':[{'code':'independent_review','state':'fail','message':'来源中的字段含义相反'}]}
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(meta),a['id']))
    checked=reuse.inspect(pid,a['id'],section_id=sid)
    assert any(row['code']=='reuse_prior_semantic_failure' for row in checked['checks'])
    with pytest.raises(HTTPException):confirm(pid,sid,checked)


@pytest.mark.parametrize('image_bytes',[b'not a real picture',None])
def test_actual_historical_picture_is_decoded_and_size_checked(client,image_bytes):
    pid,sid,_,a=asset(client,'flowchart')
    if image_bytes is None:
        stream=io.BytesIO();Image.new('RGB',(48,32),'white').save(stream,format='PNG');image_bytes=stream.getvalue()
    sha=security.put_blob(image_bytes);meta=deepcopy(a['metadata']);meta.update(generator='paper-image-v1',requested_size='2048x1152')
    db.execute('UPDATE artifacts SET sha256=?,metadata=? WHERE id=?',(sha,db.dumps(meta),a['id']))
    checked=reuse.inspect(pid,a['id'],section_id=sid)
    assert checked['state']=='failed' and not checked['manual_use_allowed']


def test_available_visuals_excludes_unchecked_then_includes_reviewed_fixed_version(client):
    from app import writing_live
    pid,sid,_,a=asset(client)
    context,_,_=writing_live.prepare(pid,security.require_section(sid),'账户字段')
    assert context['available_visuals']==[]
    confirm(pid,sid,reuse.inspect(pid,a['id'],a['asset_version_id'],sid))
    context,_,_=writing_live.prepare(pid,security.require_section(sid),'账户字段')
    assert context['available_visuals'][0]['asset_version_id']==a['asset_version_id']
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',('[]',a['id']))
    context,_,_=writing_live.prepare(pid,security.require_section(sid),'账户字段')
    assert context['available_visuals']==[]


def test_reuse_api_rejects_stale_confirmation(client):
    pid,sid,_,a=asset(client)
    checked=reuse.inspect(pid,a['id'],a['asset_version_id'],sid)
    db.set_setting('format:'+pid,{'line_spacing':1.7})
    response=client.post(f'/api/v1/projects/{pid}/asset-library/{a["id"]}/reuse-confirm',json={
        'asset_version_id':a['asset_version_id'],'section_id':sid,'fingerprint':checked['fingerprint'],
        'confirmed':True,'note':'已核对原始字段与目标章节。'})
    assert response.status_code==409


def test_writing_cannot_reuse_a_newly_reapproved_context_with_old_supplied_check(client):
    pid,sid,_,a=asset(client)
    checked=reuse.inspect(pid,a['id'],a['asset_version_id'],sid)
    confirm(pid,sid,checked)
    allowed=[{'id':a['id'],'asset_version_id':a['asset_version_id'],'reuse_fingerprint':checked['fingerprint'],'caption':'账户字段','purpose':'design_schematic'}]
    db.set_setting('format:'+pid,{'line_spacing':1.8})
    confirm(pid,sid,reuse.inspect(pid,a['id'],a['asset_version_id'],sid))
    paragraph=documents.normalize(documents.text_document('账户字段说明。'))['content'][0]
    with pytest.raises(ValueError,match='重新准备'):writing_visuals.insert_existing(pid,[a['id']],allowed,paragraph,sid)
    assert 'describesFigureId' not in paragraph['attrs']
