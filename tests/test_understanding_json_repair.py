"""Returned invalid JSON uses the existing repair allowance, never a transport retry."""
import pytest
from test_workbench import client  # noqa: F401
from test_writing_agent import env  # noqa: F401
from test_project_grounded_writing import synthetic_understanding,reply
from app import db,provider,tasks,project_understanding as understanding


@pytest.mark.parametrize('always_invalid',[False,True])
def test_returned_invalid_json_uses_only_the_bounded_understanding_repair(env,monkeypatch,always_invalid):
    # Exercise repair behavior after capacity preflight, using only this
    # isolated synthetic provider. Production limits and repair caps stay intact.
    db.set_setting('provider',{**provider.config(),'context_limit':64000})
    calls=[]
    def transport(system,user,images=None):
        payload=db.loads(user);calls.append(payload)
        if payload.get('operation')=='understand_project':
            number=sum(p.get('operation')=='understand_project' for p in calls)
            if number==1 or always_invalid:
                result=reply({});result['text']='{"observations":[{"summary":"broken JSON';return result
            dossier={'questions':[{'id':q['id'],'evidence_ids':q['evidence_ids']} for q in payload['question_map']]}
            return reply(synthetic_understanding(dossier,payload['project_evidence']))
        if payload.get('operation')=='review_candidate_discourse':
            text=payload['candidate_paragraphs'][0]['text']
            return reply({'coverage_complete':True,'findings':[],'rule_reviews':[
                {'rule_id':r['id'],'status':'satisfied','paragraph_indices':[0],
                 'quote':text,'reason':'明确保留静态依据边界。'} for r in payload['rule_applications']]})
        if payload.get('operation')=='verify_claim_batch':
            return reply({'claim_reviews':[],'point_reviews':[],'findings':[]})
        code=next(row for row in payload['project_evidence'] if row.get('origin_type')=='code')
        return reply({'paragraphs':[{'text':'这里只解释已实际读取的静态条件，不断言执行结果。',
            'evidence_ids':[code['id']],'brief_points':[p['id'] for p in payload['writing_brief']['points']]}]})
    monkeypatch.setattr(provider,'generate',transport)
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'base_revision_id':None,'operation':'generate'})
    assert tasks.run_one()
    result=db.one('SELECT status,error FROM tasks WHERE id=?',(task['id'],))
    requests=[p for p in calls if p.get('operation')=='understand_project']
    assert len(requests)==2
    assert requests[1]['request_parameters']['format_attempt']==2
    assert 'JSON' in requests[1]['request_parameters']['validation_error']
    if always_invalid:
        assert result['status']=='failed' and '未通过契约' in result['error']
        assert len(calls)==2  # No chapter drafted from the invalid response.
    else:assert result['status']=='succeeded',result['error']
    runs=db.rows("SELECT status,manifest FROM generation_runs WHERE task_id=? "
                 "AND json_extract(manifest,'$.writing_stage') IN ('project_understanding','project_understanding_format_repair')",(task['id'],))
    assert len(runs)==2 and all(r['status']=='completed' for r in runs)
    assert all(db.loads(r['manifest']).get('output_blob') for r in runs)


@pytest.mark.parametrize('mode',['unknown','partial','transport_phase'])
def test_understanding_parser_never_converts_uncertain_provider_failures(monkeypatch,mode):
    error=provider.ProviderError('original failure',unknown=mode=='unknown',
        response_result={} if mode=='partial' else None)
    if mode=='transport_phase':error.failure_phase='connect_before_http'
    def fail(text):raise error
    monkeypatch.setattr(provider,'parse_json',fail)
    with pytest.raises(provider.ProviderError) as raised:
        understanding.parse('text',{'questions':[]},[])
    assert raised.value is error


def test_insufficient_context_capacity_stops_before_any_model_request(env,monkeypatch):
    db.set_setting('provider',{**provider.config(),'context_limit':12000})
    monkeypatch.setattr(provider,'generate',lambda *a,**kw:pytest.fail('capacity rejection must precede provider calls'))
    before=db.rows('SELECT * FROM generation_runs')
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'base_revision_id':None,'operation':'generate'})
    assert tasks.run_one()
    result=db.one('SELECT status,error FROM tasks WHERE id=?',(task['id'],))
    assert result['status']=='failed' and 'WRITING_CONTEXT_BUDGET_EXCEEDED' in result['error']
    assert db.rows('SELECT * FROM generation_runs')==before
