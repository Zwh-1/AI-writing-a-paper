"""Local reload guard: compare immutable request/budget evidence, never resume work."""
import argparse
import hashlib
import http.cookiejar
import json
from pathlib import Path
import sqlite3
import time
import urllib.request

ROOT=Path(__file__).resolve().parents[1]

# The worker's billing loop refreshes account-balance telemetry every few tens of
# seconds (account_usage / rules_billing_check:*). Those rows carry no request or
# budget evidence, so they are hashed separately and must never invalidate a
# snapshot taken before a reload: otherwise any update fails its own audit.
VOLATILE_SETTING_KEYS=('account_usage','account_usage_history')
VOLATILE_SETTING_PREFIXES=('rules_billing_check:',)


def volatile_setting(key):
    return key in VOLATILE_SETTING_KEYS or key.endswith('_account_usage') or key.startswith(VOLATILE_SETTING_PREFIXES)


def observe(data, allow_queued=False):
    with sqlite3.connect((data/'workbench.sqlite3').as_uri()+'?mode=ro',uri=True) as connection:
        connection.row_factory=sqlite3.Row
        ledger=hashlib.sha256();count=unknown=inflight=0
        for row in connection.execute('SELECT * FROM generation_runs ORDER BY id'):
            ledger.update(json.dumps(dict(row),sort_keys=True,ensure_ascii=False,separators=(',',':')).encode());ledger.update(b'\n')
            count+=1;unknown+=row['status']=='outcome_unknown';inflight+=row['status'] in ('pending','sent')
        settings=hashlib.sha256();volatile=hashlib.sha256()
        for row in connection.execute("SELECT * FROM settings WHERE key!='runtime_drain' ORDER BY key"):
            encoded=json.dumps(dict(row),sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
            stream=volatile if volatile_setting(row['key']) else settings
            stream.update(encoded);stream.update(b'\n')
        active=connection.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('queued','running')").fetchone()[0]
        running=connection.execute("SELECT COUNT(*) FROM tasks WHERE status='running'").fetchone()[0]
        queue=hashlib.sha256()
        for row in connection.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY id"):
            queue.update(json.dumps(dict(row),sort_keys=True,ensure_ascii=False,separators=(',',':')).encode());queue.update(b'\n')
        drain=connection.execute("SELECT value FROM settings WHERE key='runtime_drain'").fetchone()
    return {'data_directory':str(data),'ledger_count':count,'ledger_hash':ledger.hexdigest(),
        'settings_hash':settings.hexdigest(),'settings_volatile_hash':volatile.hexdigest(),'historical_unknowns':unknown,
        'active_tasks':active,'running_tasks':running,'queued_tasks':active-running,'queue_hash':queue.hexdigest(),
        'allow_queued':allow_queued,'inflight_requests':inflight,'can_reload':(running==0 if allow_queued else active==0) and inflight==0,
        'prior_drain':bool(json.loads(drain[0])) if drain else False}


def request(port,data,path,body=None):
    session=json.loads((ROOT/'.runtime'/f'session-{port}.json').read_text(encoding='utf-8-sig'))
    if Path(session['data_directory']).resolve()!=data:raise RuntimeError('运行服务的数据目录与指定目录不同')
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    base=f'http://127.0.0.1:{port}/api/v1'
    auth=urllib.request.Request(base+'/session',json.dumps({'token':session['bootstrap_token']}).encode(),headers={'Content-Type':'application/json'})
    with opener.open(auth,timeout=10) as response:csrf=json.load(response)['csrf']
    call=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,
        headers={'Content-Type':'application/json','X-CSRF-Token':csrf},method='PUT' if body is not None else 'GET')
    with opener.open(call,timeout=30) as response:return json.load(response)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=('snapshot','drain','checkpoint-parsers','restore-drain','verify'))
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--data',required=True)
    parser.add_argument('--receipt',required=True)
    parser.add_argument('--checkpoint-local-parsers',action='store_true')
    parser.add_argument('--allow-queued',action='store_true',help='Preserve queued inputs; running tasks and in-flight requests still block reload')
    args=parser.parse_args();data=Path(args.data).resolve();receipt=Path(args.receipt).resolve()
    if not receipt.is_relative_to((ROOT/'.runtime').resolve()):raise RuntimeError('更新回执须保存在本项目.runtime目录')
    if args.action=='snapshot':
        value=observe(data,args.allow_queued or args.checkpoint_local_parsers)
        if args.checkpoint_local_parsers:
            from runtime_parser_checkpoint import inspect as inspect_parsers
            value['parser_checkpoints']=inspect_parsers(data)
            value['can_reload']=value['inflight_requests']==0
        if not value['can_reload']:raise RuntimeError('仍有运行、排队任务或在途请求；本次未重启')
        # Verify the running service belongs to this database before any stop.
        runtime=request(args.port,data,'/runtime/status')
        value['server_pid']=runtime['server']['pid']
        receipt.parent.mkdir(parents=True,exist_ok=True)
        receipt.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
        return value
    before=json.loads(receipt.read_text(encoding='utf-8'))
    if before['data_directory']!=str(data):raise RuntimeError('更新回执的数据目录不一致')
    if args.action=='drain':
        request(args.port,data,'/runtime/drain',{'enabled':True})
        current=observe(data,before.get('allow_queued',False))
        if before.get('parser_checkpoints'):
            from runtime_parser_checkpoint import inspect as inspect_parsers
            current['can_reload']=inspect_parsers(data,verify_remote=False)==before['parser_checkpoints'] and current['inflight_requests']==0
        if not current['can_reload'] or current['queue_hash']!=before['queue_hash']:raise RuntimeError('排空后任务队列或执行状态变化，本次保留执行并停止更新')
        return current
    if args.action=='checkpoint-parsers':
        from runtime_parser_checkpoint import checkpoint
        checkpoint(data,before.get('parser_checkpoints',[]))
        current=observe(data,True)
        before.update(queue_hash=current['queue_hash'],active_tasks=current['active_tasks'],running_tasks=0,queued_tasks=current['queued_tasks'])
        receipt.write_text(json.dumps(before,ensure_ascii=False,indent=2),encoding='utf-8')
        return current
    if args.action=='restore-drain':
        return request(args.port,data,'/runtime/drain',{'enabled':before['prior_drain']})
    current=observe(data,before.get('allow_queued',False))
    drift=[key for key in ('ledger_hash','ledger_count','settings_hash','historical_unknowns','queue_hash') if current[key]!=before[key]]
    if drift:
        raise RuntimeError('更新前后的请求或预算配置证据不一致（'+'、'.join(drift)+'），保留排空状态等待检查')
    runtime=request(args.port,data,'/runtime/status')
    deadline=time.monotonic()+20
    while runtime['readiness']['issues'] or not runtime['readiness']['worker_ready']:
        if time.monotonic()>=deadline:break
        time.sleep(.25)
        runtime=request(args.port,data,'/runtime/status')
    if runtime['readiness']['issues'] or not runtime['readiness']['worker_ready']:
        raise RuntimeError('服务与工作进程尚未共同加载当前源码')
    if (ROOT/'frontend/vite.config.ts').is_file():
        frontend=ROOT/'frontend/dist/build-info.json'
        if not frontend.is_file() or json.loads(frontend.read_text(encoding='utf-8-sig')).get('source_fingerprint')!=runtime['source']['source_fingerprint']:
            raise RuntimeError('页面构建与当前源码不一致，请使用启动器重新同步；未解除排空')
    result={**current,'source_fingerprint':runtime['source']['source_fingerprint'],
            'build_id':runtime['server']['build_id'],'verified':True}
    receipt.with_suffix('.verified.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result


if __name__=='__main__':
    print(json.dumps(main(),ensure_ascii=True))
