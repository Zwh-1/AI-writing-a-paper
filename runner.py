import sys,os
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'.runtime'/'python-deps'))
sys.path.insert(0,str(ROOT/'.runtime'/'advanced-deps'))
sys.path.insert(0,str(ROOT/'backend'))


def test_arguments(arguments):
    """An explicit pytest selection must not also collect the entire suite."""
    arguments=list(arguments)
    selected=('--pyargs' in arguments or '--' in arguments or any(
        not value.startswith('-') and (
            value.partition('::')[0].endswith('.py') or
            (ROOT/value.partition('::')[0]).exists() or
            Path(value.partition('::')[0]).exists())
        for value in arguments))
    return ['-q',*arguments] if selected else [str(ROOT/'tests'),'-q',*arguments]


if __name__=='__main__':
    mode=sys.argv[1] if len(sys.argv)>1 else 'server'
    if mode=='mcp-server':
        from app.mcp_integration.server import run
        import argparse
        cli=argparse.ArgumentParser(description='Project-scoped MCP stdio server')
        cli.add_argument('project_id');cli.add_argument('--free-suite',action='store_true');cli.add_argument('--grant-id')
        options=cli.parse_args(sys.argv[2:])
        run(options.project_id,free_suite=options.free_suite,grant_id=options.grant_id)
    elif mode=='mcp-http':
        from app.mcp_integration.server import run_http
        run_http(sys.argv[2:])
    elif mode=='server':
        import uvicorn
        from app.config import HOST,PORT
        uvicorn.run('app.main:app',host=HOST,port=PORT,log_level='warning',access_log=False)
    elif mode=='execution-server':
        import uvicorn
        uvicorn.run('services.execution_service:app',host='127.0.0.1',port=int(os.environ.get('PAPER_EXECUTION_PORT','8770')),log_level='warning',access_log=False)
    elif mode=='collaboration-server':
        import uvicorn
        uvicorn.run('app.collaboration:app',host=os.environ.get('PAPER_COLLAB_BIND','127.0.0.1'),port=int(os.environ.get('PAPER_COLLAB_PORT','8774')),log_level='warning',access_log=False,forwarded_allow_ips=os.environ.get('PAPER_PROXY_IPS','127.0.0.1'))
    elif mode=='collaboration-admin':
        from app import db
        from app.collaboration import create_user
        db.init()
        username=sys.argv[2] if len(sys.argv)>2 else 'admin'
        password=sys.stdin.readline().rstrip('\r\n')
        print(db.dumps(create_user(username,password,True)))
    elif mode=='neural-download':
        from app.retrieval import model_instance,DEFAULT_MODEL
        model_instance(sys.argv[2] if len(sys.argv)>2 else DEFAULT_MODEL,download=True)
        print('Local neural model is ready.')
    elif mode=='portable-resources':
        from app.portable_resources import prepare
        raise SystemExit(1 if prepare()['state']=='failed' else 0)
    elif mode=='portable-resources-start':
        import json
        from app.portable_resources import start_background
        print(json.dumps(start_background(),ensure_ascii=False))
    elif mode=='remote-ai-budget':
        from app import db
        import math
        db.init();amount=float(sys.argv[2])
        if not math.isfinite(amount) or not 0<=amount<=1000000:raise ValueError('Invalid remote AI budget')
        db.set_setting('remote_ai_global_budget',amount);print('Remote AI budget updated.')
    elif mode=='ocr-capabilities':
        import json
        from app.local_ocr import _native_capabilities
        print(json.dumps(_native_capabilities(),ensure_ascii=False))
    elif mode=='ocr-image':
        import asyncio,json
        from app.local_ocr import _recognize_path_native
        value=json.loads(sys.stdin.read(1024*1024))
        print(json.dumps(asyncio.run(_recognize_path_native(value['path'],value.get('language','zh-Hans-CN'))),ensure_ascii=False))
    elif mode=='worker':
        from app.worker_supervisor import supervise
        raise SystemExit(supervise())
    elif mode=='project-skills':
        import argparse,json
        from app import project_skill_bundles,rule_skill_summaries,tasks,db
        cli=argparse.ArgumentParser(description='Export project writing skills locally')
        cli.add_argument('project_id');cli.add_argument('destination');cli.add_argument('--enable',action='store_true')
        cli.add_argument('--summarize-rules',action='store_true',help='Generate a current AI writing guide before export; model requests may incur cost')
        options=cli.parse_args(sys.argv[2:])
        if options.summarize_rules:
            import time
            summary_task={'status':'succeeded','error':None}
            if not rule_skill_summaries.status(options.project_id)['summary_current']:
                summary_task_id=rule_skill_summaries.enqueue(options.project_id)['task_id']
                deadline=time.monotonic()+1800
                while True:
                    summary_task=db.one('SELECT id,status,error FROM tasks WHERE id=?',(summary_task_id,))
                    if not summary_task:raise SystemExit('Rule guide generation task no longer exists')
                    if summary_task['status'] not in ('queued','running'):break
                    if tasks.run_one(summary_task_id):continue
                    if time.monotonic()>=deadline:
                        raise SystemExit('Timed out waiting for the rule guide task; it remains queued or running')
                    time.sleep(0.25)
            if summary_task['status']!='succeeded':raise SystemExit('Rule guide generation did not complete: '+str(summary_task['error'] or summary_task['status']))
            if not rule_skill_summaries.status(options.project_id)['summary_current']:
                raise SystemExit('The rule package changed; the current guide was not generated, so no skill was exported')
        result=project_skill_bundles.export(options.project_id,options.destination,require_rule_summary=options.summarize_rules)
        if options.enable:project_skill_bundles.enable(options.project_id)
        print(json.dumps(result,ensure_ascii=False))
    elif mode=='worker-child':
        from app.worker_supervisor import run_child
        raise SystemExit(run_child())
    elif mode=='test':
        import pytest
        raise SystemExit(pytest.main(test_arguments(sys.argv[2:])))
    elif mode=='seed':
        from app import db,parsers,tasks,material_quality
        db.init()
        projects=db.rows('SELECT * FROM projects ORDER BY created_at')
        if projects: pid=projects[0]['id']
        else:
            pid=db.uid();stamp=db.now();db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)',(pid,'我的毕业论文',stamp,stamp))
        source=ROOT.parent/'格式';added=0
        if source.exists():
            for path in sorted(source.iterdir()):
                if path.is_file() and path.suffix.lower() in parsers.SUPPORTED:
                    role='rules' if path.suffix.lower()=='.pptx' or '说明' in path.name else 'example'
                    f,new=parsers.register_file(pid,path.name,path.read_bytes(),role)
                    if new or f['status']!='ready' or material_quality.summary(f)['repair_needed']: tasks.enqueue(pid,'parse',{'file_id':f['id']});added+=1
        if added:tasks.enqueue(pid,'extract_rules',{})
        print(db.dumps({'project_id':pid,'queued_files':added}))
