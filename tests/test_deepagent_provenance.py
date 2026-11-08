"""Citation delivery, specialist ownership and checkpoint artifact verification."""
import json
import pytest
from test_writing_agent import env
from test_writing_tool_runtime import running_task
from test_deepagent_runtime import Adapter
from app import db,resource_refs,research_records
from app.deepagent_runtime import adapters,api,artifacts,journal,model_bridge,policy,runner
from app.deepagent_runtime.contracts import ResearchStop


def test_episode_reads_do_not_leak_and_notes_are_not_supported_evidence(env):
    task=running_task(env)
    note=research_records.save(env['pid'],'note',{'title':'未核实随记','text':'合成个人看法，不是实测'})
    ref=resource_refs.make(env['pid'],'note',note['id'])
    evidence=resource_refs.make(env['pid'],'evidence',env['eid'])
    adapter=adapters.ReadingAdapter(task,{'question':'核实随记'},{'resource_refs':[ref,evidence]},env['profile'])
    run=runner.ensure_run(task,adapter,'paper_research','one',policy.selected(task));adapter.run_id=run['id']
    packet={'execution_path':'root','operation_index':0,'resume_segment':0,'payload':{'name':'read_research_product','arguments':{'source_id':ref['id']}}}
    operation,_=journal.admit(task,run,packet,'business_tool',policy.DEFAULTS)
    journal.finish(task,run,operation,{'source_refs':[ref],'data':{'text':'合成个人看法'}},refs=[ref,evidence])
    assert adapter.provided_ids()[0]=={ref['id']}
    with pytest.raises(ValueError,match='不能单独升级'):
        runner.result_value(task,run,adapter,{'summary':'无依据断言','findings':[{'id':'F1','statement':'已证实性能改善','evidence_ids':[ref['id']],'support':'supported'}]})
    assert api.get_run(env['pid'],run['id'])['source_refs']==[ref]
    another=runner.ensure_run(task,adapter,'paper_research','two',policy.selected(task));adapter.run_id=another['id']
    assert adapter.provided_ids()==(set(),set())


def test_same_tool_ids_in_two_specialists_and_forged_artifact_rejected(env,monkeypatch):
    policy.save(env['pid'],{'depth':'deep'});task=running_task(env);adapter=Adapter(env);calls=[]
    def invoke(name,args,cid):adapter.reads.append(cid);return {'data':{'evidence_id':env['eid']}}
    adapter.invoke=invoke;adapter.provided_ids=lambda:({env['eid']},set())
    def generate(task,run,operation,payload,*args):
        calls.append(operation['id']);ids={m.get('tool_call_id') for m in payload['messages'] if m['role']=='tool'}
        def tool(name,identity,args):return {'tool_calls':[{'id':identity,'name':name,'arguments':json.dumps(args)}]}
        if payload['role']!='coordinator':
            return tool('search_fixture','call_1',{'query':'fixture'}) if not ids else {'text':'合成专家已核对原文，运行结果未知'}
        if not any(str(identity).startswith('managed_') for identity in ids):
            if 'delegate1' not in ids:return tool('task','delegate1',{'description':'第一组问题','subagent_type':'literature'})
            if 'delegate2' not in ids:return tool('task','delegate2',{'description':'第二组问题','subagent_type':'literature'})
        if 'file' not in ids:return tool('write_file','file',{'file_path':'/research/plan.md','content':'合成计划'})
        return {'text':json.dumps({'summary':'合成委派核查','findings':[{'id':'F1','statement':'仅为静态观察','evidence_ids':[env['eid']],'support':'supported'}]})}
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',generate)
    result=runner.run(task,adapter)
    assert len(adapter.reads)==2 and len(set(adapter.reads))==2
    detail=api.get_run(env['pid'],result['run_id'])
    reports=[e['report'] for e in detail['executions'] if e['execution_path']!='root']
    assert len(reports)==2 and all('运行结果未知' in text for text in reports)
    run=db.one('SELECT * FROM deepagent_runs WHERE id=?',(result['run_id'],))
    with pytest.raises(ResearchStop,match='不一致'):artifacts.publish(task,run,'/research/plan.md','伪造内容',[])
