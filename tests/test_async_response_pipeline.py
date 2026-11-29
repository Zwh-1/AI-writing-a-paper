"""Nested endpoints and both JSON response stages keep the event loop available."""
import asyncio,threading
from datetime import datetime,timezone
import httpx,pytest
from fastapi import FastAPI,APIRouter,Response,BackgroundTasks
from test_workbench import client  # noqa: F401
from app import http_io
from app.api.v2.middleware import ApiContractMiddleware


def test_effective_included_routes_are_protected_per_app(client):
    router=APIRouter()
    @router.get('/payload')
    def payload():return {'scope':'nested'}
    apps=[]
    for prefix in ('/api/v1/first','/api/v1/second'):
        app=FastAPI();app.include_router(router,prefix=prefix);coverage=http_io.install(app)
        assert coverage['sync_routes']==coverage['protected_routes']==1
        http_io.install(app);assert app.state.http_io_coverage['protected_routes']==1
        apps.append((app,prefix))
    async def check():
        for app,prefix in apps:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as peer:
                r=await peer.get(prefix+'/payload');assert r.json()=={'scope':'nested'}
    asyncio.run(check())


def test_sync_response_encoding_does_not_block_health(client,monkeypatch):
    app=FastAPI();router=APIRouter();entered=threading.Event();release=threading.Event();done=threading.Event()
    @router.get('/payload')
    def payload():return {'large_response':True,'at':datetime(2026,11,27)}
    @app.get('/api/v1/health')
    def health():return {'ok':True}
    app.include_router(router,prefix='/api/v1')
    original=http_io.jsonable_encoder
    def encode(value,**kwargs):
        if isinstance(value,dict) and value.get('large_response'):
            entered.set()
            try:assert release.wait(5)
            finally:done.set()
        return original(value,**kwargs)
    monkeypatch.setattr(http_io,'jsonable_encoder',encode);http_io.install(app)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as peer:
            pending=asyncio.create_task(peer.get('/api/v1/payload'))
            try:
                while not entered.is_set():await asyncio.sleep(.005)
                r=await asyncio.wait_for(peer.get('/api/v1/health'),1)
                assert r.status_code==200 and not done.is_set()
            finally:release.set();await pending
    asyncio.run(check())


def test_preencoded_result_retains_status_cookies_background_and_datetime(client):
    app=FastAPI();completed=[]
    @app.post('/api/v1/save',status_code=202)
    def save(response:Response,background:BackgroundTasks):
        response.status_code=201;response.headers['X-Saved']='yes'
        response.set_cookie('first','a');response.set_cookie('second','b')
        background.add_task(completed.append,'done')
        return {'at':datetime(2026,11,27,tzinfo=timezone.utc),'value':None}
    @app.delete('/api/v1/remove',status_code=204)
    def remove():return None
    http_io.install(app)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as peer:
            r=await peer.post('/api/v1/save')
            assert r.status_code==201 and r.headers['x-saved']=='yes'
            assert len(r.headers.get_list('set-cookie'))==2
            assert r.json()=={'at':'2026-11-27T00:00:00+00:00','value':None}
            r=await peer.delete('/api/v1/remove');assert r.status_code==204 and r.content==b''
    asyncio.run(check());assert completed==['done']


def test_v2_contract_encoding_uses_dedicated_worker(client,monkeypatch):
    from app.api.v2 import middleware
    entered=threading.Event();release=threading.Event();done=threading.Event()
    app=FastAPI()
    @app.get('/api/v1/payload')
    def payload():return {'large':True}
    @app.get('/api/v1/health')
    def health():return {'ok':True}
    class Registry:
        service='test'
        def resolve(self,path,method):return None,path.replace('/api/v2','/api/v1')
        def rewrite_links(self,value):return value
    original=middleware._encode_contract
    def encode(*args):
        entered.set()
        try:assert release.wait(5);return original(*args)
        finally:done.set()
    monkeypatch.setattr(middleware,'_encode_contract',encode)
    app.add_middleware(ApiContractMiddleware,registry=Registry());http_io.install(app)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as peer:
            pending=asyncio.create_task(peer.get('/api/v2/payload'))
            try:
                while not entered.is_set():await asyncio.sleep(.005)
                r=await asyncio.wait_for(peer.get('/api/v1/health'),1)
                assert r.status_code==200 and not done.is_set()
            finally:release.set();r=await pending
            assert r.json()['data']=={'large':True} and r.headers['x-api-version']=='v2'
    asyncio.run(check())


def test_saturated_nested_business_routes_leave_health_status_and_control_slots(client,monkeypatch):
    app=FastAPI();router=APIRouter();lock=threading.Lock();entered=threading.Event();release=threading.Event();count=0
    monkeypatch.setitem(http_io.CAPACITIES,'business',2)
    @router.get('/slow')
    def slow():
        nonlocal count
        with lock:
            count+=1
            if count==2:entered.set()
        assert release.wait(5)
        return {'ok':True}
    @router.get('/health')
    def health():return {'ok':True}
    @router.get('/tasks')
    def status():return []
    @router.put('/runtime/drain')
    def drain():return {'enabled':True}
    app.include_router(router,prefix='/api/v1');http_io.install(app)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as peer:
            jobs=[asyncio.create_task(peer.get('/api/v1/slow')) for _ in range(3)]
            try:
                while not entered.is_set():await asyncio.sleep(.005)
                values=await asyncio.wait_for(asyncio.gather(peer.get('/api/v1/health'),peer.get('/api/v1/tasks'),peer.put('/api/v1/runtime/drain')),1)
                assert all(r.status_code==200 for r in values) and count==2
            finally:release.set();await asyncio.gather(*jobs)
    asyncio.run(check())


def test_collaboration_auth_wait_does_not_block_its_health(client,monkeypatch):
    from app import collaboration
    from fastapi import HTTPException
    entered=threading.Event();release=threading.Event();done=threading.Event()
    def principal(request):
        entered.set()
        try:assert release.wait(5);raise HTTPException(401,'fixture auth failure')
        finally:done.set()
    monkeypatch.setattr(collaboration,'principal',principal)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=collaboration.app),base_url='http://testserver') as peer:
            pending=asyncio.create_task(peer.get('/collab/v1/users'))
            try:
                while not entered.is_set():await asyncio.sleep(.005)
                r=await asyncio.wait_for(peer.get('/health'),1)
                assert r.status_code==200 and not done.is_set()
            finally:release.set();r=await pending
            assert r.status_code==401
    asyncio.run(check())


def test_fast_source_gate_skips_git_but_keeps_content_hash_checks(tmp_path,monkeypatch):
    from app import runtime_identity as identity
    root=tmp_path/'source';(root/'backend').mkdir(parents=True)
    code=root/'backend/example.py';code.write_text('value=1','utf-8')
    first=identity.build_manifest(root,include_frontend=False,include_git=False)
    def git(*args,**kwargs):raise AssertionError('source gate must not invoke Git')
    monkeypatch.setattr(identity.subprocess,'run',git)
    second=identity.build_manifest(root,include_frontend=False,include_git=False)
    assert first['source_fingerprint']==second['source_fingerprint']
    stat=code.stat();code.write_text('value=2','utf-8')
    __import__('os').utime(code,ns=(stat.st_atime_ns,stat.st_mtime_ns))
    third=identity.build_manifest(root,include_frontend=False,include_git=False)
    assert third['source_fingerprint']!=first['source_fingerprint']


def test_plain_json_fast_path_keeps_recursive_sqlalchemy_filtering(client,monkeypatch):
    app=FastAPI()
    @app.get('/api/v1/plain')
    def plain():return {'text':'中文','items':[1,None,True,{'ok':2}]}
    @app.get('/api/v1/filtered')
    def filtered():return {'nested':{'_sa_secret':'hidden','ok':1}}
    http_io.install(app);original=http_io.jsonable_encoder;calls=[]
    def encode(value,**kwargs):calls.append(value);return original(value,**kwargs)
    monkeypatch.setattr(http_io,'jsonable_encoder',encode)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as peer:
            r=await peer.get('/api/v1/plain');assert r.json()==plain() and not calls
            r=await peer.get('/api/v1/filtered');assert r.json()=={'nested':{'ok':1}} and calls
    asyncio.run(check())
