"""Real local MCP input continuation inside the production Deep Agents worker."""
import json
import pytest
from test_writing_agent import env
from test_recovery import fault_service
from app import db,tasks
from app.assistant_service import agent_snapshot
from app.deepagent_runtime import adapters,api,journal,model_bridge,runner
from app.deepagent_runtime.contracts import ResearchStop
from app.mcp_integration import catalog,inputs


def test_deep_research_waits_for_original_mcp_input_and_replays_child_result(env,monkeypatch,tmp_path):
    configured=fault_service(env['pid'],tmp_path)
    task=tasks.enqueue(env['pid'],'chat',{'research_depth':'deep'})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    tool=next(t for t in catalog.tools_for_task(task,'chat') if t['entry']['name']=='ask_label')
    class Adapter(adapters.ReadingAdapter):
        def __init__(self):
            super().__init__(task,{'question':'离线补充输入探针'},{'assistant_agent_snapshot':agent_snapshot(env['pid'],'academic')},env['profile'])
            self.catalog=[t for t in self.catalog if t['function']['name']==tool['alias']]
    calls=[]
    def generate(task,run,operation,payload,*args):
        calls.append(operation['id'])
        if payload['role']=='coordinator':return {'text':json.dumps({'summary':'合成研究完成'})}
        if not any(m['role']=='tool' for m in payload['messages']):
            return {'tool_calls':[{'id':'ask-original','name':tool['alias'],'arguments':'{}'}]}
        return {'text':json.dumps({'summary':'合成补充输入已读取，不作为论文证据'})}
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',generate)
    with pytest.raises(ResearchStop) as stopped:runner.run(task,Adapter(),mode='assistant_research')
    assert stopped.value.status=='awaiting_input'
    run=db.one('SELECT * FROM deepagent_runs WHERE task_id=?',(task['id'],));assert run['status']=='awaiting_input'
    operation=db.one("SELECT * FROM deepagent_operations WHERE run_id=? AND kind='business_tool'",(run['id'],))
    assert operation['mcp_call_id'] and operation['state']=='awaiting_input'
    original=db.one('SELECT * FROM mcp_calls WHERE id=?',(operation['mcp_call_id'],))
    budget=db.loads(original['budget_scope_json']);assert budget['research_run_id']==run['id']
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(task['id'],))
    answer={'input_responses':{'label':{'action':'accept','content':{'label':'离线研究'}}}}
    child=inputs.submit(env['pid'],original['id'],answer);assert tasks.run_one(child['task_id'])
    api.resume(env['pid'],run['id'])
    db.execute("UPDATE tasks SET status='running',attempt=2 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    result=runner.run(task,Adapter(),mode='assistant_research')
    assert result['run_id']==run['id'] and result['status']=='completed'
    assert len(calls)==5
    assert db.one('SELECT COUNT(*) n FROM mcp_calls')['n']==2
    scope=db.loads(db.one('SELECT budget_scope_json FROM mcp_calls WHERE id=?',(original['id'],))['budget_scope_json'])
    assert scope['research_operation_id']==operation['id']
    reads=db.rows("SELECT mcp_call_id,state FROM deepagent_operations WHERE run_id=? AND purpose=? ORDER BY rowid",(run['id'],tool['alias']))
    assert len(reads)==2 and reads[0]['mcp_call_id']==reads[1]['mcp_call_id']
    assert all(r['state']=='completed' for r in reads)
