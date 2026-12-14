import pytest
from test_ai_autopilot import client
from test_autopilot_original_review import setup
from app import db,ai_autopilot as a,rule_pipeline as pipeline,rule_source_corrections as c,visual_rule_repair as visual
from app.rule_extraction_coverage import assess,current_receipt


def prepare(client,monkeypatch):
 pid,f,ids,task,page,value=setup(client,monkeypatch);sha=page['image_sha256s'][0]
 db.execute('update sources set locator=? where file_id=?',(db.dumps({'asset_sha256':sha}),f['id']))
 raw=pipeline.source_scope(pid)[0];rule=db.one('select * from rules where id=?',(ids[0],))
 replacement=visual.excerpt_source(pid,a.rule_source(rule),{'asset_sha256':sha,'text':'摘要必须说明研究方法。','purpose':'conditional','coverage':'selected_complete_passages','compared_original':True,'human_approval':False,'source_issues':['cropped_original'],'reason':'实际核对原图后保留完整独立要求，其他裁切内容不推测补全。'})
 db.execute('update rules set source_id=? where id=?',(replacement['id'],rule['id']))
 rule=db.one('select * from rules where id=?',(rule['id'],));src=a.rule_source(rule)
 a.apply_rule(pid,rule,src,{'purpose':'conditional','quote':rule['statement'],'reason':'保留原图独立完整要求，限制为课程参考。','confidence':.99},rule['statement'],task['id'],None,'local')
 rec=a.receipt(pid,'rule',rule['id']);a.save_receipt(pid,'rule',rule['id'],{**rec,'decision_method':'assistant_visual_original_comparison'})
 return pid,raw,rule['id']


def test_correction_accounts_original_without_deleting_it_or_approving_crop(client,monkeypatch):
 pid,raw,rid=prepare(client,monkeypatch)
 before=db.one('select * from sources where id=?',(raw['id'],))
 c.record(pid,raw,'U1',[rid],'逐字比较同一原图，旧OCR句已由当前完整校正要求保留。',['cropped_original'])
 proof,issues=assess({},[raw],[])
 assert not issues and proof[raw['id']]['complete']
 correction=proof[raw['id']]['original_corrections'][0]
 assert not correction['human_approval'] and not correction['semantic_satisfaction']
 assert correction['limitations']==['cropped_original']
 assert db.one('select * from sources where id=?',(raw['id'],))==before
 assert not db.rows('select * from generation_runs')


@pytest.mark.parametrize('change',['rule','receipt','asset','source','unit'])
def test_changed_or_unbound_proof_cannot_complete_source(client,monkeypatch,change):
 pid,raw,rid=prepare(client,monkeypatch)
 c.record(pid,raw,'U1',[rid],'实际核对同一原图，完整保留当前校正的规范句。')
 if change=='rule':db.execute("update rules set statement='用户修改' where id=?",(rid,))
 elif change=='receipt':a.save_receipt(pid,'rule',rid,{'completed':False})
 elif change=='asset':db.execute("update sources set locator='{}' where id=?",(db.one('select source_id from rules where id=?',(rid,))['source_id'],))
 elif change=='source':raw={**raw,'text':'摘要必须说明不同内容。'}
 else:
  entries=db.setting(c.key(pid,raw['id']));entries[0]['unit_id']='U99';db.set_setting(c.key(pid,raw['id']),entries)
 proof,issues=assess({},[raw],[]);assert issues and not proof[raw['id']]['complete']


def test_no_mapping_does_not_relax_directive_guard(client,monkeypatch):
 pid,raw,rid=prepare(client,monkeypatch)
 proof,issues=assess({'dispositions':[{'source_id':raw['id'],'unit_id':'U1','kind':'noise','reason':'不能凭一个标签消除要求'}]},[raw],[])
 assert issues and not proof[raw['id']]['complete']
 with pytest.raises(ValueError):c.record(pid,raw,'U99',[rid],'不存在的单元不能被强制标成完成。')
 with pytest.raises(ValueError):c.record(pid,raw,'U1',['foreign'],'外来候选或不完整候选不能提供处理证明。')


def test_saved_receipt_invalidates_after_replacement_receipt_revoked(client,monkeypatch):
 pid,raw,rid=prepare(client,monkeypatch)
 c.record(pid,raw,'U1',[rid],'实际核对同一原图，完整保留当前校正的规范句。')
 proofs,issues=assess({},[raw],[]);row={'result':db.dumps({'coverage':proofs[raw['id']]})};assert current_receipt(row)
 a.save_receipt(pid,'rule',rid,{'completed':False});assert not current_receipt(row)


def test_model_correction_requires_completed_matching_original_run(client,monkeypatch):
 pid,raw,rid=prepare(client,monkeypatch);rule=db.one('select * from rules where id=?',(rid,));sid=rule['source_id'];source=a.rule_source(rule);loc=db.loads(source['locator']);runid=db.uid()
 loc.update(verification_method='model_visual_original_comparison',run_id=runid,original_review_key='immutable-original-key')
 db.execute('update sources set locator=? where id=?',(db.dumps(loc),sid));rule=db.one('select * from rules where id=?',(rid,));source=a.rule_source(rule)
 rec=a.receipt(pid,'rule',rid);a.save_receipt(pid,'rule',rid,{**rec,'fingerprint':a.rule_fingerprint(rule,source),'run_id':runid})
 assert c.rule_proof(pid,rid,raw) is None
 db.execute('insert into generation_runs(id,project_id,status,model,protocol,manifest,created_at) values(?,?,?,?,?,?,?)',(runid,pid,'completed','test-vision','openai',db.dumps({'purpose':'autopilot_original_review','original_review_key':'immutable-original-key'}),db.now()))
 c.record(pid,raw,'U1',[rid],'已保存原图响应与当前条款完整匹配，保留旧OCR记录。')
 proof,issues=assess({},[raw],[]);assert not issues
 row={'result':db.dumps({'coverage':proof[raw['id']]})};assert current_receipt(row)
 db.execute("update generation_runs set status='outcome_unknown' where id=?",(runid,))
 assert c.rule_proof(pid,rid,raw) is None and not current_receipt(row)


def test_retired_rule_cannot_satisfy_original_accounting(client,monkeypatch):
 pid,raw,rid=prepare(client,monkeypatch)
 c.record(pid,raw,'U1',[rid],'实际核对同一原图，并保留当前校正后的完整要求。')
 proofs,issues=assess({},[raw],[]);assert not issues
 row={'result':db.dumps({'coverage':proofs[raw['id']]})};assert current_receipt(row)
 db.set_setting('retired_rule_ids:'+pid,[rid])
 assert c.rule_proof(pid,rid,raw) is None and not current_receipt(row)
