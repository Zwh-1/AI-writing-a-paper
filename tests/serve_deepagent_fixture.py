"""Disposable UI fixture. No real provider requests or paper data."""
import os,sys,tempfile,threading
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.runtime/python-deps'),str(ROOT/'.runtime/advanced-deps'),str(ROOT/'backend'),str(ROOT/'tests')]
if __name__=='__main__':
    import pytest,uvicorn
    from test_writing_agent import env
    import httpx
    from test_workbench import file
    from test_material_summary import value
    from app import db,tasks,documents,security,provider,material_summary
    from app.deepagent_runtime import runner,model_bridge
    import app.main as main
    directory=Path(tempfile.mkdtemp(prefix='research-ui-',dir=ROOT/'.runtime'));patch=pytest.MonkeyPatch()
    fixture=env.__wrapped__(directory,patch);e=next(fixture);port=int(os.environ.get('PAPER_DEEPAGENT_TEST_PORT','8897'))
    patch.setattr(main,'PORT',port);patch.setattr(runner,'DATA',directory)
    revision=documents.save(security.require_section(e['sid']),documents.text_document('隔离界面测试：该段只描述冻结源码的合取条件，不构成测试执行证据。'),None)
    document=db.loads(revision['document']) if isinstance(revision['document'],str) else revision['document']
    node_id=document['content'][0]['attrs']['nodeId']
    def complete(task,run,operation,payload,*args):
        import json
        reads=[json.loads(m['content']) for m in payload['messages'] if m['role']=='tool' and str(m.get('content','')).startswith('{')]
        passage=next((r['data']['passage_id'] for r in reads if isinstance(r,dict) and isinstance(r.get('data'),dict) and r['data'].get('passage_id')),None)
        if payload['role']!='coordinator' and not passage:
            return {'tool_calls':[{'id':'read-section','name':'read_research_section','arguments':db.dumps({'section_id':e['sid'],'node_id':node_id})}]}
        from app import agent_collaboration as shared
        from app.deepagent_runtime.collaboration import scope
        messages=shared.items(task,scope(run))
        if payload['role']=='evidence_critic' and not any(m['kind']=='conflict' for m in messages):
            return {'tool_calls':[{'id':'report-conflict','name':'send_agent_message','arguments':db.dumps({'kind':'conflict','recipient':'coordinator','body':'请主 agent 协调：静态观察缺少运行测量证据'})}]}
        if payload['role']=='coordinator' and shared.pending(messages):
            assert '请主 agent 协调' in db.dumps(payload['messages'])
            return {'tool_calls':[{'id':'resolve-conflict','name':'send_agent_message','arguments':db.dumps({'kind':'resolution','recipient':'evidence_critic','reply_to':shared.pending(messages)[0]['id'],'body':'协调结论：保留静态观察，将运行测量不足列为阻塞缺口'})}]}
        value={'summary':'隔离测试研究报告：源码观察与运行测量需区分。','questions':[{'id':'Q1','question':'现有描述能否证明测试已通过？','coverage':'missing','gap_ids':['G1']}],
            'contradictions':[{'statement':'合成矛盾：尚未提供测试通过证据'}],
            'gaps':[{'id':'G1','question_ids':['Q1'],'reason':'没有提供运行测量证据','blocking':True,'required_action':'作为限制保留'}]}
        if payload['role']=='coordinator':
            from app.deepagent_runtime import reading
            ops=db.rows("SELECT result_blob FROM deepagent_operations WHERE run_id=? AND kind='business_tool' AND state='completed'",(run['id'],))
            passage=reading.citations(ops)[0]['id']
        value['findings']=[{'id':'F1','statement':'合成发现仅限静态观察','support':'partial','passage_ids':[passage],'conditions':['缺少实际运行测量']}]
        return {'text':db.dumps(value),'message':{'role':'assistant','content':db.dumps(value)}}
    patch.setattr(model_bridge,'call_frame',complete)
    db.set_setting('material_summary_provider',{**material_summary.DEFAULT,'model':'deepseek-test','input_price':0,'output_price':0})
    patch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,
        json={'choices':[{'message':{'content':db.dumps(value())},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':10,'completion_tokens':10}}))))
    original=file(e['client'],e['pid'],'隔离界面验证：资料总结保留原文范围。')
    summary_task=tasks.enqueue(e['pid'],'material_summary',{'file_id':original['id']})
    tasks.run_one(summary_task['id'])
    saved=db.one('SELECT * FROM tasks WHERE id=?',(summary_task['id'],))
    assert saved['status']=='succeeded',saved['error']
    (ROOT/os.environ.get('PAPER_DEEPAGENT_TEST_FIXTURE','.runtime/deepagent-ui-fixture.json')).write_text(db.dumps({'port':port,'project_id':e['pid'],'section_id':e['sid'],
        'summary_task_id':summary_task['id'],'synthetic_model':True}),encoding='utf-8')
    worker=threading.Thread(target=tasks.run_forever,daemon=True);worker.start()
    try:uvicorn.run(main.app,host='127.0.0.1',port=port,log_level='warning',access_log=False)
    finally:
        tasks.STOP.set();worker.join(timeout=3)
        try:next(fixture)
        except StopIteration:pass
