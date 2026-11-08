"""Launch an isolated API and real worker; execute only zero-budget local tasks."""
import argparse,json,os,re,subprocess,tempfile,time,urllib.request,http.cookiejar
from pathlib import Path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--port',type=int,default=8878)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();root=args.root.resolve()
    data=Path(tempfile.mkdtemp(prefix='langchain-v2-smoke-',dir=root/'.runtime'))
    environment={**os.environ,'PAPER_DATA_DIR':str(data),'PAPER_PORT':str(args.port),'PAPER_BIND':'127.0.0.1','PAPER_SESSION_DIR':str(data),
        'PAPER_PROVIDER_KEY':'','OPENAI_API_KEY':'','PAPER_API_KEY':'','PAPER_API_KEY_FILE':'','PAPER_GPT_API_KEY':'','PAPER_SUMMARY_API_KEY':'','PAPER_IMAGE_API_KEY':''}
    executable=root/'.runtime/python/python.exe';processes=[]
    base=f'http://127.0.0.1:{args.port}'
    opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()));csrf=None
    def request(path,body=None,method=None):
        headers={'Content-Type':'application/json'}
        if csrf:headers['X-CSRF-Token']=csrf
        req=urllib.request.Request(base+'/api/v1'+path,data=json.dumps(body).encode() if body is not None else None,method=method,headers=headers)
        with opener.open(req,timeout=10) as response:return json.load(response)
    def until(call,seconds=30):
        end=time.monotonic()+seconds;error=None
        while time.monotonic()<end:
            try:
                value=call()
                if value:return value
            except (OSError,ValueError) as failure:error=type(failure).__name__
            time.sleep(.2)
        raise RuntimeError('Isolated smoke timeout: '+str(error))
    try:
        for mode in ('server','worker'):
            processes.append(subprocess.Popen([str(executable),'-I','-X','utf8',str(root/'runner.py'),mode],cwd=root,env=environment,
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)))
        session=until(lambda:json.loads((data/f'session-{args.port}.json').read_text(encoding='utf-8')))
        csrf=request('/session',{'token':session['bootstrap_token']})['csrf']
        runtime=until(lambda:(value if (value:=request('/runtime/status'))['readiness']['ready'] else None))
        primary=runtime['server'];workers=runtime['workers']
        assert workers and all(w['source_fingerprint']==primary['source_fingerprint'] for w in workers if w['status']=='healthy')
        # Check the identity actually served to the page and embedded in its JS.
        # Matching API/worker hashes alone cannot detect a stale frontend build.
        with opener.open(base+'/',timeout=10) as response:
            page=response.read().decode('utf-8')
        entry_urls=re.findall(r'<script\b[^>]*\bsrc=[\"\'](/assets/[^\"\']+\.js)[\"\']',page)
        assert entry_urls,'Served page has no frontend JS entry'
        embedded=set()
        for asset_url in entry_urls:
            with opener.open(base+asset_url,timeout=10) as response:
                javascript=response.read().decode('utf-8')
            embedded.update(re.findall(r'[\"\']?source_fingerprint[\"\']?\s*:\s*[\"\']([0-9a-f]{64})',javascript))
        assert embedded=={primary['source_fingerprint']},'Frontend JS identity differs from the running API'
        project=request('/projects',{'title':'LangChain隔离启动验收','budget':0.});pid=project['id']
        section=request(f'/projects/{pid}/sections',{'title':'本地检索验收','kind':'literature'})
        request('/ai-runtime/optimization',{'enabled':True},'PUT')
        registered=request(f'/ai-runtime/projects/{pid}/quality-experiments',{'axis':'retrieval','budget_limit':0.,
            'cases':[{'case_id':'empty-local','task_kind':'retrieval','section_id':section['id'],'question':'隔离验收','source_refs':[],'answerability':'unlabelled'}],
            'thresholds':{'minimum_cases':1,'citation_support_delta_floor':0.,'critical_omission_limit':0,'unsupported_claim_limit':0,'cost_ceiling':0.,'time_ceiling_seconds':30.}})
        path=f'/ai-runtime/projects/{pid}/quality-experiments/{registered["id"]}'
        request(path+'/run',{})
        def completed_report():
            value=request(path+'?blind=false')
            return value if all(i['status']=='succeeded' for i in value['items']) else None
        report=until(completed_report)
        assert not report['quality_verified']
        traces=[request(f'/ai-runtime/projects/{pid}/tasks/{i["task_id"]}/trace') for i in report['items']]
        assert all(t['send_started']==0 for t in traces)
        value={'passed':True,'root':str(root),'isolated_data':str(data),'port':args.port,'source_fingerprint':primary['source_fingerprint'],
            'frontend_fingerprint':primary['frontend_fingerprint'],'database_schema_version':primary['database_schema_version'],
            'server_worker_identity_match':True,'frontend_server_identity_match':True,'local_tasks_succeeded':len(report['items']),'model_http_sends':0,
            'quality_verified':False,'capabilities':primary['capabilities'],'user_database_touched':False}
        args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(value,ensure_ascii=False))
    finally:
        for process in reversed(processes):
            if process.poll() is None:process.terminate()
        for process in processes:
            try:process.wait(timeout=10)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)


if __name__=='__main__':main()
