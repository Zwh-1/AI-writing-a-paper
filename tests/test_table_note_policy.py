"""Published rules govern automatic notes; manual notes remain explicit data."""
from copy import deepcopy
from pathlib import Path
import io
import pytest
from docx import Document
from fastapi import HTTPException
from app import db,documents,security,tasks,exports,table_note_policy as policy,chapter_visual_plans
from app.paper_visuals import TEMPLATES
from app.writing_visuals import compile_proposals
from app.writing_agent import drafting
from test_writing_agent import env
from test_workbench import client,project,section,manual_package,save


def rule(text,**extra):
    return {'id':'note-rule','statement':text,'modality':'mandatory','scope':'global',
            'operations':db.dumps(['generate','revise']),**extra}


def package(pid,rows):
    identity=db.uid();version=db.one('SELECT COALESCE(MAX(version),0)+1 n FROM rule_packages WHERE project_id=?',(pid,))['n']
    db.execute('INSERT INTO rule_packages VALUES(?,?,?,?,?,?)',(identity,pid,version,db.dumps(rows),'[]',db.now()))
    db.execute('UPDATE projects SET rule_package_id=? WHERE id=?',(identity,pid))
    return identity


@pytest.mark.parametrize('text',[
    '文中表格采用学术三线表，表内使用五号宋体。','表注使用五号宋体，置于表格下方。',
    '必要时可以添加表注。','如有表注，应使用五号宋体。','表格不得添加表注。',
    '不要求每张表必须有表注。','仅在必要时必须添加表注。',
])
def test_styles_examples_and_optional_notes_do_not_require_notes(text):
    assert not policy.from_rules([rule(text)])['auto_generate']


def test_only_a_mandatory_explicit_requirement_allows_automatic_notes():
    assert policy.from_rules([rule('每张表必须添加表注。')])['auto_generate']
    assert not policy.from_rules([rule('每张表必须添加表注。',modality='recommended')])['auto_generate']
    assert not policy.from_rules([rule('每张表必须添加表注。'),rule('不得添加表注。',id='forbid')])['auto_generate']


def test_scope_operation_and_frozen_package_are_respected(client):
    pid=project(client);sid=section(client,pid)
    old=package(pid,[rule('每张表必须添加表注。',scope='results',conditions={'field':'section_kind','op':'eq','value':'results'})])
    assert not policy.resolve(pid,sid)['auto_generate']
    db.execute("UPDATE sections SET kind='results' WHERE id=?",(sid,))
    assert policy.resolve(pid,sid)['auto_generate']
    assert not policy.resolve(pid,sid,operation='translate')['auto_generate']
    package(pid,[rule('表格使用三线表。')])
    assert not policy.resolve(pid,sid)['auto_generate']
    assert policy.resolve(pid,sid,package_id=old)['auto_generate']


def test_cross_project_package_is_rejected(client):
    first=project(client);second=project(client)
    identity=package(first,[rule('每张表必须添加表注。')])
    with pytest.raises(HTTPException):policy.resolve(second,package_id=identity)


def leased_task(env):
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid']})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def proposal():
    return {'after_paragraph':0,'evidence_ids':['source'],'explanation':'字段用于标识记录，组合约束用于避免同组重复。',
            'spec':{'kind':'three_line_table','title':'字段定义','headers':['字段','含义'],
                    'rows':[['id','标识']],'note':'自动添加的表注，样本数100。'}}


def test_automatic_table_has_no_note_in_native_nodes_asset_or_word(env,monkeypatch):
    task=leased_task(env)
    original=proposal();original['evidence_ids']=[env['eid']]
    content=documents.text_document('字段用于标识记录。')['content']
    output,ids=compile_proposals(task,security.require_section(env['sid']),[original],content,[{'id':env['eid']}],local_editorial=False)
    node=next(node for node in output if node['type']=='table')
    assert node['attrs']['note']=='' and original['spec']['note']
    metadata=db.loads(db.one('SELECT metadata FROM artifacts WHERE id=?',(ids[0],))['metadata'])
    assert metadata['spec']['note']==''
    assert metadata['table_note_policy']['suppressed_note']==original['spec']['note']
    assert metadata['explanation']==original['explanation']
    section=security.require_section(env['sid']);documents.save(section,{'type':'doc','content':output},section['current_revision_id'])
    monkeypatch.setattr(exports,'renderer',lambda:None)
    result=exports.export_project(env['pid'],{'pdf':False})
    folder=exports.DATA/'exports'/result['export_id']
    word=Document(folder/'论文.docx')
    assert word.tables and not any(p.text.startswith('注：') for p in word.paragraphs)
    assert original['spec']['note'] not in (folder/'论文.md').read_text(encoding='utf-8')
    asset=security.safe_object(db.one('SELECT sha256 FROM artifacts WHERE id=?',(ids[0],))['sha256'])
    assert not any(p.text.startswith('注：') for p in Document(asset).paragraphs)


def test_published_note_requirement_is_kept_when_compiling(env):
    identity=package(env['pid'],[rule('每张表必须添加表注。')])
    task=leased_task(env)
    output,ids=compile_proposals(task,security.require_section(env['sid']),[proposal()],documents.text_document('解释字段。')['content'],
                               [{'id':'source'}],manifest={'rule_package_id':identity})
    metadata=db.loads(db.one('SELECT metadata FROM artifacts WHERE id=?',(ids[0],))['metadata'])
    assert metadata['table_note_policy']['required_rule_ids']==['note-rule']
    assert next(n for n in output if n['type']=='table')['attrs']['note']==proposal()['spec']['note']


def test_standalone_note_paragraph_cannot_bypass_the_policy():
    candidate={'paragraphs':[{'text':'注：只展示关键字段。'}],
               'visuals':[{'spec':{'kind':'three_line_table'}}]}
    assert '禁止' in policy.candidate_problem(candidate,{'table_note_policy':{'auto_generate':False}})
    assert not policy.candidate_problem(candidate,{'table_note_policy':{'auto_generate':True}})
    candidate['paragraphs'][0]['text']='字段id用于唯一标识记录。'
    assert not policy.candidate_problem(candidate,{'table_note_policy':{'auto_generate':False}})


def test_note_normalization_does_not_change_cells_or_manual_input():
    spec=proposal()['spec'];before=deepcopy(spec)
    clean,suppressed=policy.normalize(spec,{'auto_generate':False})
    assert spec==before and clean['headers']==spec['headers'] and clean['rows']==spec['rows']
    assert clean['note']=='' and suppressed==spec['note']
    assert policy.normalize(spec,{'auto_generate':True})[0]==spec


def test_manually_supplied_table_note_is_still_preserved(client):
    pid=project(client);spec=proposal()['spec']
    response=client.post(f'/api/v1/projects/{pid}/paper-visuals',json={'spec':spec})
    assert response.status_code==200,response.text
    assert response.json()['metadata']['spec']['note']==spec['note']
    assert response.json()['node']['attrs']['note']==spec['note']


def test_ai_table_edit_suppresses_notes_without_changing_numeric_cells(client,monkeypatch):
    from app import visual_actions
    pid=project(client);manual_package(client,pid);spec=proposal()['spec']
    spec['rows']=[['id','100']]
    response=client.post(f'/api/v1/projects/{pid}/paper-visuals',json={'spec':spec})
    assert response.status_code==200,response.text
    asset=response.json();calls=[]
    def generate(task,system,user,manifest):
        calls.append(system)
        assert 'note必须为空' in system
        return {'text':db.dumps({'spec':spec,'missing_materials':[]})}
    monkeypatch.setattr(tasks,'model_call',generate)
    body={'source_artifact_id':asset['id'],'source_asset_version_id':asset['asset_version_id'],
          'method':'structured','instruction':'只调整表格排版，保留原有字段与数值。'}
    preview=client.post(f'/api/v1/projects/{pid}/visual-actions/prepare',json=body)
    assert preview.status_code==200,preview.text
    task=client.post(f'/api/v1/projects/{pid}/visual-actions/tasks',json={**body,'brief_hash':preview.json()['brief_hash'],'request_id':db.uid()})
    assert task.status_code==200,task.text
    result=visual_actions.execute(task.json())
    assert len(calls)==1 and result['spec']['note']==''
    assert result['spec']['rows']==spec['rows']
    assert result['asset']['node']['attrs']['note']==''
    assert result['asset']['metadata']['generation_quality']['table_note_policy']['suppressed_note']==spec['note']


def test_compilation_uses_the_frozen_package_instead_of_a_new_requirement(env):
    frozen=package(env['pid'],[rule('文中表格采用三线表。')])
    package(env['pid'],[rule('每张表必须添加表注。')])
    task=leased_task(env)
    output,ids=compile_proposals(task,security.require_section(env['sid']),[proposal()],documents.text_document('解释字段。')['content'],
                                [{'id':'source'}],manifest={'rule_package_id':frozen})
    assert next(n for n in output if n['type']=='table')['attrs']['note']==''
    metadata=db.loads(db.one('SELECT metadata FROM artifacts WHERE id=?',(ids[0],))['metadata'])
    assert metadata['table_note_policy']['rule_package_id']==frozen


def test_constraints_move_to_writing_instructions_instead_of_becoming_table_notes():
    from test_visual_generation_quality import materials
    m=materials('CREATE TABLE records(a INT NOT NULL, b INT NOT NULL, UNIQUE KEY pair_key(a,b));')
    first=chapter_visual_plans.build({'kind':'system_design'},m)[0]
    assert first['spec']['note']=='' and '联合唯一（a, b）' in first['paragraph_task']
    m['table_note_policy']={'auto_generate':True}
    allowed=chapter_visual_plans.build({'kind':'system_design'},m)[0]
    assert '联合唯一（a, b）' in allowed['spec']['note']


@pytest.mark.parametrize('text',['**注：**关键字段。','（注：关键字段。）','表注：关键字段。','附注：关键字段。','备注：关键字段。','注1：关键字段。'])
def test_markdown_or_note_labels_cannot_bypass_the_table_note_policy(text):
    candidate={'paragraphs':[{'text':text,'visual_plan_ids':['table']}],
               'visuals':[]}
    context={'table_note_policy':{'auto_generate':False},'chapter_materials':{'visual_plans':[
        {'id':'table','spec':{'kind':'three_line_table'}}]}}
    assert policy.candidate_problem(candidate,context)


def test_local_table_templates_and_flow_conversion_do_not_supply_default_notes():
    from app.additional_visuals import flow_table
    from app.paper_visuals import validate_spec
    assert TEMPLATES['three_line_table']['note']==''
    assert flow_table(validate_spec(TEMPLATES['data_flow']))['note']==''


def test_table_explanation_help_does_not_tell_the_author_to_add_a_note(client):
    pid=project(client)
    result=client.post(f'/api/v1/projects/{pid}/paper-visuals/explanation-draft',json={'spec':TEMPLATES['three_line_table']})
    assert result.status_code==422
    assert '正文分析' in result.text and '请填写表注' not in result.text


def test_raw_table_explanation_cannot_be_used_to_emit_an_automatic_note():
    candidate={'paragraphs':[{'text':'说明字段的业务含义。'}],
               'visuals':[{'spec':proposal()['spec'],'explanation':'注：这里只列出部分字段。'}]}
    assert policy.candidate_problem(candidate,{'table_note_policy':{'auto_generate':False}})


def test_note_style_explanation_is_rejected_before_any_table_is_published(env):
    task=leased_task(env);value=proposal();value['explanation']='注：这里只列出部分字段。'
    before=db.one('SELECT count(*) n FROM artifacts')['n']
    with pytest.raises(ValueError,match='禁止'):
        compile_proposals(task,security.require_section(env['sid']),[value],documents.text_document('字段说明。')['content'],[{'id':'source'}])
    assert db.one('SELECT count(*) n FROM artifacts')['n']==before
