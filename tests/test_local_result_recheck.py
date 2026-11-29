from copy import deepcopy
import pytest
from app import documents
from app.local_result_recheck import recheck
from test_workbench import client
from test_paper_writing import finish
from test_paper_review_coverage import manuscript,base_manuscript
from app import db, paper_writing


def candidate(text, finding_text=None, method='deterministic_evidence_contract'):
    finding = {'kind': 'result_evidence_level', 'text': finding_text or text, 'method': method}
    return {'document': documents.text_document(text), 'text': text,
            'manifest': {'writing_quality_blockers': [deepcopy(finding)]},
            'writing_quality': {'findings': [deepcopy(finding)], 'coverage_complete': False,
                                'semantic': {'status': 'checked', 'findings': ['unresolved source']}}}


def test_negated_execution_is_rechecked_without_editing_text_or_semantic_verdict():
    old = candidate('这些记录不说明其已在运行环境中通过测试。')
    before = deepcopy(old)
    updated, receipt = recheck(old)
    assert old == before
    assert updated['document'] == old['document'] and updated['text'] == old['text']
    assert receipt['resolved_findings'] == old['writing_quality']['findings']
    assert not updated['manifest']['writing_quality_blockers']
    assert updated['writing_quality']['semantic'] == old['writing_quality']['semantic']
    assert updated['writing_quality']['coverage_complete'] is False


def test_coordinated_architecture_proof_noun_is_rechecked_without_changing_prose():
    text = '后续仍需补齐记录。高语晗把证明生成与验证放在服务层、把状态与证明存储放在区块链核心层。'
    old = candidate(text)
    before = deepcopy(old)
    updated, receipt = recheck(old)
    assert old == before
    assert updated['document'] == before['document'] and updated['text'] == text
    assert receipt['resolved_findings'] == old['writing_quality']['findings']
    assert updated['writing_quality']['semantic'] == before['writing_quality']['semantic']
    assert updated['writing_quality']['coverage_complete'] is False


@pytest.mark.parametrize('text',[
    '链上验证承担另一组职责：确认证明属于哪条电路。',
    '该测试替换了证明库，只覆盖包装层。',
    '验证通过后写入 usedNullifiers，能拒绝同一 nullifierHash 的再次提交。',
])
def test_static_proof_objects_and_conditional_writes_keep_semantic_verdicts(text):
    old=candidate(text);before=deepcopy(old)
    updated,receipt=recheck(old)
    assert receipt and receipt['version']=='local.result.classification.v4'
    assert updated['document']==before['document'] and old==before
    assert updated['writing_quality']['semantic']==before['writing_quality']['semantic']
    assert updated['writing_quality']['coverage_complete'] is False


@pytest.mark.parametrize('item', [
    candidate('测试已经通过全部用例。'),
    candidate('不说明测试通过，但已经通过全部用例。'),
    candidate('静态源码说明。', finding_text='这些记录不说明运行通过。'),
    candidate('这些记录不说明运行通过。', method='model_assisted'),
])
def test_actual_results_unanchored_findings_and_model_findings_are_retained(item):
    before = deepcopy(item)
    updated, receipt = recheck(item)
    assert receipt is None
    assert updated == before and item == before


@pytest.mark.parametrize('mode', ['valid', 'wrong_section', 'unanchored', 'model', 'actual_result'])
def test_editorial_result_findings_require_archived_anchor_and_current_reclassification(mode):
    prior = candidate('配对验证通过后才登记空值标识。', method='model_assisted' if mode=='model' else 'deterministic_evidence_contract')
    prior['section_id'] = 'original-section'
    current = deepcopy(prior)
    current['document'] = documents.text_document('测试已经通过全部用例。' if mode=='actual_result' else '函数在验证器返回 true 时登记该消费标识。')
    current['text'] = documents.plain(current['document'])
    current['writing_quality']['editorial_document_changed'] = True
    if mode=='wrong_section':prior['section_id']='other-section'
    if mode=='unanchored':prior['document']=documents.text_document('未定位的其他段落。')
    before=deepcopy(current)
    updated,receipt=recheck(current,editorial_predecessors=[prior])
    assert current==before and updated['document']==before['document']
    assert updated['writing_quality']['semantic']==before['writing_quality']['semantic']
    assert updated['writing_quality']['coverage_complete'] is False
    assert bool(receipt) is (mode=='valid')
    if mode=='valid':
        assert receipt['superseded_editorial_findings']==before['writing_quality']['findings']
    else:
        assert updated==before


@pytest.mark.parametrize('matching', [True, False])
def test_native_citation_projection_must_match_ids_order_and_complete_body(matching):
    text = '研究内容包括存证与验证、基于零知识证明的隐私方法。'
    item = candidate(text, finding_text=text + '[cite:' + ('actual-book' if matching else 'other-book') + ']')
    item['document']['content'][0]['content'].append(
        {'type': 'citation', 'attrs': {'citationId': 'actual-book'}})
    item['text'] = documents.plain(item['document'])
    before = deepcopy(item)
    updated, receipt = recheck(item)
    assert updated['document'] == before['document'] and updated['text'] == before['text']
    assert bool(receipt) is matching
    assert bool(updated['writing_quality']['findings']) is not matching


def test_native_refresh_archives_old_candidate_and_requires_fresh_whole_review(manuscript):
    env = manuscript
    tid, output = finish(env)
    item = next(section for section in output['paper_sections'] if section['kind'] == 'introduction')
    replacement = candidate('这些记录不说明其已在运行环境中通过测试。')
    item.update(document=replacement['document'], text=replacement['text'],
                writing_quality=replacement['writing_quality'])
    item['manifest'].update(replacement['manifest'])
    output['paper_hash'] = paper_writing.paper_hash(output)
    paper_writing.checkpoint(tid, output)
    previous = deepcopy(output)
    endpoint = f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/refresh-local-checks'
    wrong = env['client'].post(endpoint, json={'paper_hash': 'obsolete'})
    assert wrong.status_code == 409
    response = env['client'].post(endpoint, json={'paper_hash': output['paper_hash']})
    assert response.status_code == 200, response.text
    assert response.json()['changed'] is True
    current = db.loads(db.one('SELECT result FROM tasks WHERE id=?', (tid,))['result'])
    assert current['paper_hash'] != previous['paper_hash']
    assert [s['document'] for s in current['paper_sections']] == [s['document'] for s in previous['paper_sections']]
    assert current['whole_paper_review_required'] is True
    assert current['whole_paper_review']['status'] == 'outdated'
    from app.writing_agent.common import unblob
    archived = unblob(current['local_check_revisions'][-1]['previous_candidate_blob'])
    assert archived == previous
    accepted = env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/accept',
                                 json={'reviewed': True, 'accept_policy': 'draft', 'paper_hash': current['paper_hash']})
    assert accepted.status_code == 409
    assert db.one('SELECT status FROM tasks WHERE id=?',(tid,))['status']=='incomplete'


def test_native_refresh_reads_editorial_archive_and_keeps_known_semantic_blockers(manuscript):
    from app.writing_agent.common import blob, unblob
    env=manuscript;tid,output=finish(env)
    item=next(s for s in output['paper_sections'] if s['kind']=='introduction')
    prior=candidate('配对验证通过后才登记空值标识。')
    prior['section_id']=item['section_id']
    item.update(document=documents.text_document('函数在验证器返回 true 时登记该消费标识。'),
                text='函数在验证器返回 true 时登记该消费标识。',writing_quality=deepcopy(prior['writing_quality']))
    item['writing_quality']['editorial_document_changed']=True
    item['manifest'].update(deepcopy(prior['manifest']))
    archived=blob({'paper_sections':[prior]})
    output['candidate_editorial_edits']=[{'previous_candidate_blob':archived}]
    known={'id':'actual-semantic-blocker','severity':'blocker','kind':'argument','node_id':None}
    output['whole_paper_review']={'status':'completed','buckets':{'hard_blocker':[known]},'findings':[known]}
    output['paper_hash']=paper_writing.paper_hash(output)
    paper_writing.checkpoint(tid,output)
    ledger=db.rows('SELECT * FROM generation_runs')
    response=env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/refresh-local-checks',
                              json={'paper_hash':output['paper_hash']})
    assert response.status_code==200,response.text
    result=response.json();assert result['changed']
    current=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    assert [s['document'] for s in current['paper_sections']]==[s['document'] for s in output['paper_sections']]
    assert current['whole_paper_review']['status']=='outdated'
    assert current['whole_paper_review']['buckets']['hard_blocker']==[known]
    assert unblob(current['local_check_revisions'][-1]['previous_candidate_blob'])==output
    assert result['receipts'][0]['superseded_editorial_findings']==prior['writing_quality']['findings']
    assert db.rows('SELECT * FROM generation_runs')==ledger


@pytest.mark.parametrize('mode',['valid','wrong_hash','running','already_complete'])
def test_saved_local_refresh_preserves_incomplete_checkpoint_and_semantic_judgements(manuscript,mode):
    env=manuscript;tid,output=finish(env)
    item=next(s for s in output['paper_sections'] if s['kind']=='introduction')
    replacement=candidate('链上验证承担另一组职责：确认证明属于哪条电路。')
    item.update(document=replacement['document'],text=replacement['text'],writing_quality=replacement['writing_quality'])
    item['manifest'].update(replacement['manifest'])
    output['complete']=mode=='already_complete';output['paper_hash']=None
    paper_writing.checkpoint(tid,output)
    db.execute('UPDATE tasks SET status=? WHERE id=?',('running' if mode=='running' else 'cancelled',tid))
    before=deepcopy(output);ledger=db.rows('SELECT * FROM generation_runs')
    response=env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/refresh-saved-local-checks',
        json={'checkpoint_hash':'wrong' if mode=='wrong_hash' else paper_writing.paper_hash(output)})
    current=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    if mode!='valid':
        assert response.status_code==409 and current==before
    else:
        assert response.status_code==200,response.text
        assert current['complete'] is False and current['paper_hash'] is None
        assert [s['document'] for s in current['paper_sections']]==[s['document'] for s in before['paper_sections']]
        updated=next(s for s in current['paper_sections'] if s['section_id']==item['section_id'])
        assert updated['writing_quality']['semantic']==item['writing_quality']['semantic']
        assert updated['writing_quality']['coverage_complete'] is False
        assert not updated['writing_quality']['findings']
        assert current['whole_paper_review']['status']=='outdated'
        from app.writing_agent.common import unblob
        assert unblob(response.json()['previous_candidate_blob'])==before
    assert db.rows('SELECT * FROM generation_runs')==ledger
