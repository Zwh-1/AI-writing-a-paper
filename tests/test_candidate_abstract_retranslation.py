from copy import deepcopy
from test_workbench import client  # noqa: F401
from test_paper_work_budget import work  # noqa: F401
from test_paper_candidate_editor import prepare,paragraph
from test_paper_candidate_text_editor import body
from app import db,documents,paper_writing
from app.writing_agent.common import digest,unblob


def test_editing_chinese_requires_native_english_regeneration_and_retains_all_costs(work,monkeypatch):
    c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('cn','原中文摘要。')])
    monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    out['paper_sections'][0]['kind']='abstract'
    english=deepcopy(out['paper_sections'][0]);english.update(section_id='english',kind='abstract_en',title='Abstract',
        document=documents.text_document('Original abstract.'),text='Original abstract.',
        manifest={'paper_translation':{'source_section_id':sid,'source_text_hash':digest(out['paper_sections'][0]['text']),'task_id':tid}})
    out['paper_sections'].append(english);out['paper_hash']=paper_writing.paper_hash(out)
    out['recovered_translation_run_ids']={'english':'previous-completed-native-run'}
    out['local_abstract_translations']={'english':{'source_text_hash':'old-source'}}
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(out),tid))
    new=deepcopy(out['paper_sections'][0]['document']);new['content'][0]['content'][0]['text']='修改后的中文摘要。'
    request=body(sid,out,new);request['acknowledge_abstract_retranslation']=True
    ledger=db.rows('SELECT * FROM generation_runs')
    r=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/edit-candidate-text',json=request)
    assert r.status_code==200,r.text
    saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    assert saved['complete'] is False and saved['paper_hash'] is None
    assert [s['kind'] for s in saved['paper_sections']]==['abstract']
    assert r.json()['translation_regeneration_required'] is True
    assert r.json()['removed_translation_section_ids']==['english']
    assert unblob(r.json()['previous_candidate_blob'])==out
    assert db.rows('SELECT * FROM generation_runs')==ledger
    assert saved['whole_paper_review_required'] is True
    assert 'english' not in saved['recovered_translation_run_ids']
    assert 'english' not in saved['local_abstract_translations']
