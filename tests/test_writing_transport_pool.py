"""Credential, proxy and lifecycle isolation without remote traffic."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from app import provider, transport_pool as tp


class Stub:
    def __init__(self,**options):self.closed=0;self.options=options
    def close(self):self.closed+=1


def test_retirement_waits_for_last_borrow_and_idle_replacement(monkeypatch):
    clock=[1];monkeypatch.setattr(tp.time,'monotonic',lambda:clock[0])
    pool=tp.ClientPool(maximum=1,idle=10)
    def borrow(key):return pool.borrow(key,Stub,key,lambda *_:None)
    with borrow('a') as a:
        with borrow('a') as second:assert a is second
        with borrow('b') as b:assert not a.closed and not b.closed and tp.request_guard.get()=='b'
        assert not a.closed and tp.request_guard.get()=='a'
    assert a.closed==1 and tp.request_guard.get() is None
    clock[0]+=11
    with borrow('b') as fresh:
        assert b.closed==1 and fresh is not b
        pool.close();assert not fresh.closed
    assert fresh.closed==1 and not pool.entries


def test_proxy_configuration_and_account_isolation(monkeypatch):
    pool=tp.ClientPool();proxy=[None];monkeypatch.setenv('PAPER_HTTP_POOL_SCOPE','process')
    monkeypatch.setattr(tp,'process_clients',pool);monkeypatch.setattr(provider.httpx,'Client',Stub)
    monkeypatch.setattr(provider,'proxy_for',lambda _:proxy[0])
    def take(key='A',model='test'):
        cfg={'base_url':'https://example.invalid','model':model}
        with provider.connection_pool(),provider.request_scope(cfg,key),provider.client(cfg) as conn:
            assert tp.request_guard.get()==(cfg,key)
            return conn
    a=take();assert take() is a
    b=take('B');c=take(model='changed');proxy[0]='http://127.0.0.1:3128';d=take()
    assert len({a,b,c,d})==4 and d.options['proxy']==proxy[0]
    pool.close();assert all(v.closed==1 for v in [a,b,c,d])


def test_parallel_leases_keep_request_guard_thread_local():
    pool=tp.ClientPool();barrier=Barrier(4)
    def work(i):
        with pool.borrow('same',Stub,i,lambda *_:None) as client:
            barrier.wait(timeout=5);assert tp.request_guard.get()==i
            return client
    with ThreadPoolExecutor(4) as executor:assert len(set(executor.map(work,range(4))))==1
    pool.close()
