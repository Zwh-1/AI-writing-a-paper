"""Project policy and paid-work checkpoints survive an isolated archive roundtrip."""
import json,sqlite3,zipfile
from pathlib import Path
from test_workbench import client,project,file,section
from app import db,security,tasks,knowledge_transfer,writing_flow,paper_work_units
from app.project_state_registry import owner_kind


def test_archive_preserves_project_state_blobs_and_releases_only_execution_leases(client):
    pid=project(client);original=file(client,pid);sid=section(client,pid)
    task=tasks.enqueue(pid,'parse',{'file_id':original['id']})
    db.execute("UPDATE tasks SET status='running',attempt=3 WHERE id=?",(task['id'],))
    policy=writing_flow.save_settings(pid,{'context_mode':'hierarchical_v1','max_research_rounds':1})
    db.set_setting('project_rule_skill_summary:'+pid,{'schema':'rule-writing-guide.v1','chunks':[],'human_review':'pending'})
    db.set_setting('project_skill_bundles:'+pid,{'enabled':True,'schema':'project.skills.v1'})
    rid=db.uid()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
               (rid,task['id'],pid,'outcome_unknown','synthetic','openai','{}',1.25,db.now()))
    checkpoint=security.put_blob(db.dumps({'section_id':sid,'candidate':'保存的未审候选','human_approval':False}).encode())
    keys={}
    for index,state in enumerate(('running','completed','outcome_unknown')):
        key=paper_work_units.key(task,sid,'draft',str(index))
        value={'version':paper_work_units.VERSION,'project_id':pid,'task_id':task['id'],'section_id':sid,
               'kind':'draft','state':state,'lease_epoch':4,'parent_attempt':3,
               'checkpoint_ref':checkpoint,'output_ref':checkpoint,'request_ids':[rid] if state=='outcome_unknown' else []}
        db.set_setting(key,value);keys[state]=key
    other=project(client,'其他项目');foreign=tasks.enqueue(other,'parse',{'file_id':'synthetic'})
    db.set_setting('paper_work_unit:foreign',{'project_id':pid,'task_id':foreign['id'],'checkpoint_ref':checkpoint})
    archive=knowledge_transfer.export(pid)
    raw=Path(archive['path']).read_bytes()
    with zipfile.ZipFile(archive['path']) as zipped:
        manifest=json.loads(zipped.read('manifest.json'))
        assert manifest['settings']['writing_flow:'+pid]==policy
        assert 'project_rule_skill_summary:'+pid in manifest['settings']
        assert manifest['settings']['project_skill_bundles:'+pid]['enabled'] is True
        assert all(key in manifest['settings'] for key in keys.values())
        assert 'paper_work_unit:foreign' not in manifest['settings']
        assert 'provider' not in manifest['settings']
        assert 'objects/'+checkpoint in zipped.namelist()
        assert manifest['project_state_registry']['version']=='project.state.registry.v1'
    result=knowledge_transfer.restore(raw,{'expected_sha256':archive['sha256'],'mode':'isolated'})
    with sqlite3.connect(Path(result['restored_data_directory'])/'workbench.sqlite3') as restored:
        settings={key:json.loads(value) for key,value in restored.execute('SELECT key,value FROM settings')}
        assert settings['writing_flow:'+pid]==policy
        assert settings[keys['running']]['state']=='blocked'
        assert settings[keys['running']]['parent_attempt'] is None
        assert settings[keys['completed']]['state']=='completed'
        assert settings[keys['outcome_unknown']]['state']=='outcome_unknown'
        assert settings[keys['outcome_unknown']]['request_ids']==[rid]
        assert restored.execute('SELECT status,reserved FROM generation_runs WHERE id=?',(rid,)).fetchone()==('outcome_unknown',1.25)
        assert restored.execute('SELECT status FROM tasks WHERE id=?',(task['id'],)).fetchone()[0]=='incomplete'
    assert db.setting(keys['running'])['state']=='running'
    assert not result['human_approval_added']


def test_hashed_checkpoint_requires_an_owning_task_or_receipt():
    tables={'tasks':[{'id':'own','project_id':'p'}], 'generation_runs':[{'id':'run','project_id':'p'}]}
    assert owner_kind('paper_work_unit:hash','p',{'project_id':'p','task_id':'own'},tables)=='task_checkpoint'
    assert owner_kind('paper_work_unit:hash','p',{'project_id':'p','task_id':'foreign'},tables) is None
    assert owner_kind('paper_check_receipt_v2:hash','p',{'run_id':'run'},tables)=='review_receipt'
    assert owner_kind('provider','p',{'project_id':'p'},tables) is None
    assert owner_kind('sharing:p','p',True,tables) is None
