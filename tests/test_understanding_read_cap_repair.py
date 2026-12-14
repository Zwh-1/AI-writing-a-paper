from test_workbench import client
from test_writing_agent import env
from test_project_grounded_writing import synthetic_understanding,reply
from app import db,provider,tasks,project_understanding as understanding
from fastapi import HTTPException


def test_oversized_read_plan_uses_existing_bounded_repair_before_drafting(env,monkeypatch):
    # Exercise repair behavior after capacity preflight, using only this
    # isolated synthetic provider. Production limits and repair caps stay intact.
    db.set_setting('provider',{**provider.config(),'context_limit':64000})
    calls=[];checks=[]
    def ranges(pid,snapshot_id,requests):
        checks.append(requests)
        raise HTTPException(422,'项目本轮定向补读超过36000字节，已保留原请求；未截断源码。')
    monkeypatch.setattr(understanding,'_read_request_ranges',ranges)
    def transport(system,user,images=None):
        payload=db.loads(user);calls.append(payload)
        if payload.get('operation')=='understand_project':
            dossier={'questions':[{'id':q['id'],'evidence_ids':q['evidence_ids']} for q in payload['question_map']]}
            result=synthetic_understanding(dossier,payload['project_evidence'])
            if len(calls)==1:result['read_requests']=[{'question_id':payload['question_map'][0]['id'],'path':'gate.ts','line_start':1,'line_end':2}]
            return reply(result)
        if payload.get('operation')=='review_candidate_discourse':
            text=payload['candidate_paragraphs'][0]['text']
            return reply({'coverage_complete':True,'findings':[],'rule_reviews':[{'rule_id':r['id'],'status':'satisfied','paragraph_indices':[0],'quote':text,'reason':'保留边界。'} for r in payload['rule_applications']]})
        if payload.get('operation')=='verify_claim_batch':
            return reply({'claim_reviews':[],'point_reviews':[],'findings':[]})
        code=next(x for x in payload['project_evidence'] if x.get('origin_type')=='code')
        return reply({'paragraphs':[{'text':'这里只解释已实际读取的静态条件，不断言执行结果。','evidence_ids':[code['id']],
            'brief_points':[p['id'] for p in payload['writing_brief']['points']]}]})
    monkeypatch.setattr(provider,'generate',transport)
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'base_revision_id':None,'operation':'generate'})
    assert tasks.run_one()
    result=db.one('SELECT status,error FROM tasks WHERE id=?',(task['id'],))
    assert result['status']=='succeeded',result['error']
    understanding_calls=[p for p in calls if p.get('operation')=='understand_project']
    assert len(checks)==1 and len(understanding_calls)==2
    assert '36000' in understanding_calls[1]['request_parameters']['validation_error']
