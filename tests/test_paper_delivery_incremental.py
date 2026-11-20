"""Only changed actual claim windows need another metered synthetic request."""
from copy import deepcopy
from test_workbench import client,project
from test_writing_flow_integration import writing_project
from test_five_format_attempts import _semantic_setup
from app import db,provider,writing_flow,paper_delivery_policy as delivery


def test_unchanged_claim_batches_reuse_exact_receipts_after_local_edit(writing_project):
    env=writing_project
    task,section,context,manifest,paragraph,local=_semantic_setup(env)
    body={**db.loads(task['payload']),'delivery_mode':'one_day','budget_limit':10}
    body=delivery.freeze(task['project_id'],'write_paper',body,task['id'],task['created_at'])
    # Keep the historical 13-claim batching contract explicit. Fresh V2 tasks
    # use larger frozen scopes and have separate incremental coverage tests.
    body['delivery_policy'].pop('acceleration_version',None)
    task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    db.set_setting('provider',{**provider.config(),'max_output_tokens':16384,'context_limit':300000})
    paragraphs=[deepcopy(paragraph) for _ in range(9)]
    template=local['claim_checks'][0]
    local['claim_checks']=[{**deepcopy(template),'claim_id':f'claim-{i}',
        'paragraph_index':0 if i<13 else 4 if i<26 else 8} for i in range(27)]
    before=writing_flow._semantic(task,section,paragraphs,context,manifest,local)
    assert before['coverage_complete']
    sent=lambda:[request for _,request in env['sent'] if request.get('operation')=='verify_claim_batch']
    assert len(sent())==3
    paragraphs[0]['text']+=' 这里只补充表达范围。'
    after=writing_flow._semantic(task,section,paragraphs,context,manifest,local)
    assert after['coverage_complete']
    assert len(sent())==4
    assert len(after['claims'])==27
    assert all(row['quote_verified'] for row in after['claims'])
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='writing_response_cache_reused'")['n']>=2
