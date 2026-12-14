"""Explicit local browser acceptance. Run via runner.py test -s tests/writing_live_browser.py."""
import json, os, socket, subprocess, threading, time
from pathlib import Path
import uvicorn
from fastapi import FastAPI, Request, HTTPException
from test_workbench import client, project, section, manual_package
from app import db, main, request_execution, writing_stream, task_transitions


def test_browser(client, monkeypatch):
    pid=project(client);manual_package(client,pid);sid=section(client,pid)
    root=Path(__file__).resolve().parents[1]
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    monkeypatch.setattr(main,'PORT',port)
    api=FastAPI(); secret=db.uid(); states={}

    @api.post('/fixture/{value}')
    def emit(value:int,request:Request):
        if request.headers.get('x-fixture')!=secret:raise HTTPException(403)
        t=db.one("SELECT * FROM tasks WHERE project_id=? AND kind='write'",(pid,));tid=t['id']
        if value==-1:
            assert t['cancel_requested']
            assert task_transitions.transition(tid,0,'running',status='cancelled')
            return {}
        call=1 if value<=30 else 2
        if call not in states:
            rid=db.uid()
            db.execute("UPDATE tasks SET status='running' WHERE id=?",(tid,))
            db.execute("INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,'outcome_unknown','local','openai','{}',?)",(rid,tid,pid,db.now()))
            states[call]={'task':t,'run_id':rid,'id':db.uid(),'manifest':{'section_id':sid,'writing_stage':'draft'},'active':{'id':db.uid(),'http_started':time.perf_counter()}}
        state=states[call];token=request_execution._SCOPE.set(state)
        try:
            writing_stream.append(('{"paragraphs":[{"text":"' if 'seq' not in state else '')+f'片段{value}。')
            return {'commit':time.time_ns()/1e6}
        finally:request_execution._SCOPE.reset(token)

    api.mount('/',main.app)
    server=uvicorn.Server(uvicorn.Config(api,lifespan='off',log_level='error'))
    th=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True);th.start()
    try:
        for _ in range(100):
            if server.started:break
            time.sleep(.03)
        assert server.started
        env={**os.environ,'LIVE_FIXTURE':json.dumps([port,pid,sid,secret,client.headers['X-CSRF-Token']])}
        subprocess.run(['node',str(root/'tests/writing-live-browser.cjs')],cwd=root,check=True,env=env,timeout=95)
        assert db.one("SELECT count(*) n FROM tasks WHERE kind='write'")['n']==1
        assert db.one('SELECT count(*) n FROM generation_runs')['n']==2
        assert not db.one('SELECT current_revision_id FROM sections WHERE id=?',(sid,))['current_revision_id']
    finally:
        server.should_exit=True;th.join(8);sock.close()
