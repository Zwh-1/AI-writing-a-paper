"""Offline, opt-in performance comparisons. No external credentials or paid transports."""
import json, threading, time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from collections import defaultdict
from app import db,provider,transport_pool,writing_flow,writing_retrieval,request_execution,writing_stream
from app.ai_runtime.telemetry import distribution
from test_workbench import client
from test_writing_preview_chain import setup_write,emit
from test_writing_flow_safety import writing_project, _running, _basis, response


def stats(samples):
    print(json.dumps({k:distribution(v) for k,v in samples.items()}))


def test_loopback_pool(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        disable_nagle_algorithm=True
        def setup(self):
            super().setup();self.server.connections+=1
        def log_message(self,*args):pass
        def do_POST(self):
            self.server.requests+=1
            self.rfile.read(int(self.headers['content-length']))
            self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'ok')
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    cfg={'base_url':'http://127.0.0.1:'+str(server.server_port),'proxy_mode':'direct','model':'synthetic'}
    times=defaultdict(list);pool=transport_pool.ClientPool();monkeypatch.setattr(transport_pool,'process_clients',pool)
    try:
        for scope in ('task','process'):
            monkeypatch.setenv('PAPER_HTTP_POOL_SCOPE',scope);server.connections=server.requests=0
            for _ in range(30):
                started=time.perf_counter()
                with provider.request_scope(cfg,'synthetic-key'),provider.connection_pool(),provider.client(cfg) as connection:
                    assert connection.post(cfg['base_url']+'/completion',content=b'x'*1024).text=='ok'
                times[scope].append((time.perf_counter()-started)*1000)
            print(scope,'tcp',server.connections,'requests',server.requests)
            assert server.connections==(30 if scope=='task' else 1) and server.requests==30
    finally:
        pool.close();server.shutdown();server.server_close();thread.join()
    stats(times)


def test_retrieval_matrix():
    from test_writing_retrieval_performance import vector_row
    from app import retrieval
    import numpy as np
    rng=np.random.default_rng(123);rows=[vector_row(str(i),v) for i,v in enumerate(rng.normal(size=(1000,32)))]
    query=rng.normal(size=32).astype(np.float32);times=defaultdict(list)
    for i in range(30):
        for mode in ('cold','reuse'):
            start=time.perf_counter();ordered,matrix,hit=retrieval._normalized_matrix('local',str(i),rows,32)
            ids=[row['id'] for row in retrieval._dense_top_k(matrix,query,ordered,40)]
            times[mode].append((time.perf_counter()-start)*1000)
            if mode=='cold':assert not hit;expected=ids
            else:assert hit and ids==expected
    stats(times)


def test_review_reuse(writing_project,monkeypatch):
    e=writing_project;task=_running(e);context,manifest=_basis(e)
    bundle=writing_retrieval.prepare(e['pid'],e['sid'],'模块职责维护性');writing_flow._manifest_bundle(manifest,bundle)
    calls=[];times=defaultdict(list)
    def transport(*args,**kwargs):
        calls.append(1);return response({'coverage_complete':True,'findings':[]})
    monkeypatch.setattr(provider,'generate',transport)
    for i in range(5):
        for mode in ('review','reuse'):
            start=time.perf_counter()
            result=writing_flow._cached_call(task,'local-review',context,manifest,stage='semantic_review',index=i)
            times[mode].append((time.perf_counter()-start)*1000)
            if mode=='review':expected=result['text']
            else:assert result['cache_hit'] and result['text']==expected
    assert len(calls)==5
    stats(times)


def test_write_index(client):
    pid,sid,t=setup_write(client);times=defaultdict(list)
    rid=emit(t,sid,'draft',[])
    state={'task':t,'manifest':{'section_id':sid,'writing_stage':'draft'},'active':{'id':db.uid()},'id':db.uid(),'run_id':rid}
    token=request_execution._SCOPE.set(state)
    try:
        writing_stream.append('{"paragraphs":[{"text":"开始')
        for i in range(120):
            for mode in (('raw','index') if i%2 else ('index','raw')):
                start=time.perf_counter()
                with db.transaction() as c:
                    seq=state['seq']=state['seq']+1
                    c.execute('INSERT INTO stream_chunks VALUES(?,?,?,?,?)',(rid,seq,'片段'*16,'upstream_delta',db.now()))
                    if mode=='index':writing_stream.mark(state,'content_delta',seq=seq)
                times[mode].append((time.perf_counter()-start)*1000)
    finally:request_execution._SCOPE.reset(token)
    assert db.one('SELECT COUNT(*) n FROM writing_events WHERE run_id=? AND payload IS NULL AND kind=?',(rid,'content_delta'))['n']==120
    stats(times)
