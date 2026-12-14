"""Start installed local companions, independently of task/model execution."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parents[1]
HIDDEN={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}


def result(name, status, message, **values):
    return {'name':name,'status':status,'message':message,**values}


def command(args, timeout=45, **kwargs):
    return subprocess.run([str(v) for v in args],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=timeout,**HIDDEN,**kwargs)


def ps_service(name, label, root, shell, script, arguments, installed=True):
    if not installed or not (root/script).is_file():return result(name,'unavailable',label+'尚未安装')
    call=command([shell,'-NoLogo','-NoProfile','-NonInteractive','-File',root/script,*arguments],timeout=65,cwd=root)
    if call.returncode:raise RuntimeError((call.stderr or call.stdout or '启动失败')[-1000:])
    return result(name,'ready',label+'已启动并通过检查')


def redis(root,data,shell):
    cfg_path=data/'read-cache.json'
    cfg=json.loads(cfg_path.read_text(encoding='utf-8-sig')) if cfg_path.is_file() else {}
    if cfg and not cfg.get('managed_local'):
        return result('cache','external','读取缓存使用外部服务，保留现有配置')
    executable=shutil.which('redis-server.exe') or shutil.which('redis-server')
    for candidate in (root/'.runtime/redis/redis-server.exe',root/'.runtime/read-cache/redis-server.exe'):
        if not executable and candidate.is_file():executable=str(candidate)
    record=root/'.runtime/read-cache/process.json'
    if not executable and record.is_file():
        saved=json.loads(record.read_text(encoding='utf-8-sig'));candidate=saved.get('executable')
        if candidate and Path(candidate).is_file():executable=candidate
    arguments=['-Port',str(cfg.get('port',6380)),'-DataDirectory',str(data)]
    if executable:arguments+=['-RedisExecutable',executable]
    # The launcher may be provided by an installed distribution or a fixture.
    return ps_service('cache','读取缓存',root,shell,'启动读取缓存.ps1',arguments,installed=bool(executable))


def recorded_surya_url(root):
    path=Path(root)/'.runtime/surya.port'
    try:port=int(path.read_text(encoding='utf-8-sig').strip())
    except (OSError,ValueError):return ''
    return f'http://127.0.0.1:{port}' if 0<port<65536 else ''


def sync_parsing_address(root,url):
    """Point every project's local Surya setting at the address that actually started."""
    from urllib.parse import urlsplit
    from app import db
    db.init()
    changed=0
    for row in db.rows("SELECT key,value FROM settings WHERE key LIKE 'studio:parsing:%'"):
        cfg=db.loads(row['value'],{})
        provider=cfg.get('provider')
        data=(cfg.get('providers') or {}).get(provider) or {}
        if provider!='surya-local' or urlsplit(data.get('url','')).hostname not in ('127.0.0.1','localhost','::1'):continue
        if str(data.get('url','')).rstrip('/')==url:continue
        providers={**(cfg.get('providers') or {}),provider:{**data,'url':url}}
        db.set_setting(row['key'],{**cfg,'providers':providers});changed+=1
    if changed:db.audit(None,'startup_parsing_address_synced',{'url':url,'projects':changed})
    return changed


def surya(root,data,shell):
    value=ps_service('parsing','本地 Surya 解析',root,shell,'启动Surya解析.ps1',[],
        installed=(root/'.runtime/surya-venv/Scripts/python.exe').is_file())
    if value.get('status')!='ready':return value
    url=recorded_surya_url(root)
    if not url:return value
    try:synced=sync_parsing_address(root,url)
    except Exception as error:return {**value,'message':value['message']+f'（{url}，项目解析地址同步失败：{str(error)[-200:]}）','url':url,'projects':0}
    note=f'（{url}）' if not synced else f'（{url}，已同步 {synced} 个项目解析地址）'
    return {**value,'message':value['message']+note,'url':url,'projects':synced}


def docker(root,data,shell):
    if not (root/'backend/app/controlled_execution.py').is_file():return result('docker','unavailable','当前发行包没有容器执行组件')
    cli=shutil.which('docker.exe') or shutil.which('docker')
    desktop=Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'Docker/Docker/Docker Desktop.exe'
    fixed=desktop.parent/'resources/bin/docker.exe'
    if not cli and fixed.is_file():cli=str(fixed)
    if not cli:return result('docker','unavailable','尚未安装 Docker，容器执行功能不可用')
    def healthy():
        try:return command([cli,'info','--format','{{.ServerVersion}}'],timeout=4).returncode==0
        except subprocess.TimeoutExpired:return False
    if healthy():return result('docker','ready','Docker 容器引擎已就绪')
    if not desktop.is_file():return result('docker','failed','Docker 引擎未运行，且未找到 Docker Desktop 启动程序')
    startup=None
    if os.name=='nt':
        startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=0
    subprocess.Popen([str(desktop)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,startupinfo=startup,**HIDDEN)
    deadline=time.monotonic()+75
    while time.monotonic()<deadline:
        if healthy():return result('docker','ready','已自动启动 Docker Desktop，容器引擎已就绪')
        time.sleep(1)
    return result('docker','failed','Docker Desktop 已启动，但容器引擎未在 75 秒内就绪，请查看 Docker 日志')


def collaboration(root,data,shell,port):
    if not (root/'backend/app/service_control.py').is_file():return result('collaboration','unavailable','当前发行包没有协作网关组件')
    from app import db
    from app.service_control import start_collaboration
    db.init()
    value=start_collaboration(port)
    if value.get('status')=='starting':return result('collaboration','starting','协作网关已启动，正在初始化',**value)
    return result('collaboration','ready','本机协作网关已就绪',**value)


def execution(root,data,shell):
    if not (root/'backend/app/execution_service.py').is_file():return result('execution','unavailable','当前发行包没有隔离执行组件')
    from app import db,execution_service,research_records
    configs=db.rows("SELECT key,value FROM settings WHERE key LIKE 'studio:execution:%'")
    brokers={}
    for row in configs:
        cfg=db.loads(row['value'],{});parts=urlsplit(cfg.get('url',''))
        if cfg.get('provider')!='remote-http' or parts.hostname not in ('localhost','127.0.0.1','::1'):continue
        if parts.scheme!='http' or parts.path.rstrip('/') or not parts.port:
            return result('execution','failed','本机执行服务需要使用带端口的 HTTP 根地址')
        secret=research_records.read_secret('execution:'+row['key'].removeprefix('studio:execution:'))
        if len(secret or '')<24:return result('execution','failed','本机执行服务凭据缺失或少于 24 个字符')
        if parts.port in brokers and brokers[parts.port]!=secret:return result('execution','failed','同一执行端口配置了不同凭据，未覆盖现有服务')
        brokers[parts.port]=secret
    opened=[]
    for port,secret in brokers.items():
        url=f'http://127.0.0.1:{port}/health'
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def health():
            request=urllib.request.Request(url,headers={'Authorization':'Bearer '+secret})
            with opener.open(request,timeout=3) as response:return json.load(response)
        try:health();opened.append(port);continue
        except urllib.error.HTTPError as error:
            return result('execution','failed',f'执行端口 {port} 已被服务占用，但凭据或接口不匹配（HTTP {error.code}）')
        except (OSError,ValueError):pass
        env={k:v for k,v in os.environ.items() if k not in ('PAPER_API_KEY','PAPER_API_KEY_FILE','PAPER_GATEWAY_TOKEN')}
        env.update(PAPER_DATA_DIR=str(data),PAPER_EXECUTION_TOKEN=secret,PAPER_EXECUTION_PORT=str(port))
        with (data/'logs'/f'execution-{port}.out.log').open('ab') as stdout,(data/'logs'/f'execution-{port}.error.log').open('ab') as stderr:
            child=subprocess.Popen([sys.executable,'-I','-X','utf8',str(root/'runner.py'),'execution-server'],cwd=root,env=env,stdout=stdout,stderr=stderr,**HIDDEN)
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            if child.poll() is not None:raise RuntimeError('本机执行服务启动后退出，请查看执行日志')
            try:health();opened.append(port);break
            except (OSError,ValueError):time.sleep(.25)
        else:raise RuntimeError('本机执行服务未在 15 秒内响应健康检查')
    execution_service.controlled.capabilities(force=True,timeout_seconds=15)
    local=execution_service.local_health()
    if local['docker_engine'] and not local['image_ready']:
        cli=execution_service.controlled.docker_cli()
        image_check=command([cli,'image','inspect','yantai-execution:local','--format','{{.Id}}'],timeout=15)
        if image_check.returncode:
            built=command([cli,'build','-f',root/'deployment/execution.Dockerfile','-t','yantai-execution:local',root/'deployment'],timeout=1200,cwd=root)
            log=root/'.runtime/execution-image-build.log';log.write_text(built.stdout+'\n'+built.stderr,encoding='utf-8')
            if built.returncode and 'registry-1.docker.io' in built.stderr:
                # Reuse only mirrors already configured or used on this machine.
                repositories=command([cli,'image','ls','--format','{{.Repository}}'],timeout=10).stdout.splitlines()
                if any(name.startswith('docker.m.daocloud.io/') for name in repositories):
                    base='docker.m.daocloud.io/library/python:3.12-slim'
                    pulled=command([cli,'pull',base],timeout=300)
                    if pulled.returncode==0:
                        tagged=command([cli,'tag',base,'python:3.12-slim'],timeout=10)
                        if tagged.returncode==0:
                            built=command([cli,'build','-f',root/'deployment/execution.Dockerfile','-t','yantai-execution:local',root/'deployment'],timeout=1200,cwd=root)
                            log.write_text(built.stdout+'\n'+built.stderr,encoding='utf-8')
            if built.returncode:return result('execution','failed','自动准备隔离绘图镜像失败，请查看 '+str(log))
            image_check=command([cli,'image','inspect','yantai-execution:local','--format','{{.Id}}'],timeout=15)
        image=image_check.stdout.strip()
        if image_check.returncode or not image.startswith('sha256:'):raise RuntimeError('未取得隔离运行镜像的固定 ID')
        db.set_setting('studio_execution_image',image)
        db.audit(None,'startup_execution_image_prepared',{'image':image,'model_requests':False})
        local={**local,'ready':True,'image_ready':True,'message':'Python 绘图环境已就绪。'}
    status='ready' if local['ready'] else 'unavailable'
    return result('execution',status,local['message'],broker_ports=opened,**{'engine_ready':local['docker_engine'],'image_ready':local['image_ready']})


def run(root,data,shell,port,run_id):
    data=Path(data).resolve();root=Path(root).resolve();runtime=root/'.runtime';runtime.mkdir(exist_ok=True)
    os.environ['PAPER_DATA_DIR']=str(data)
    sys.path[:0]=[str(root),str(root/'backend'),str(root/'.runtime/python-deps'),str(root/'.runtime/advanced-deps')]
    report={'schema':'workbench.services.v1','run_id':run_id,'port':port,'data_directory':str(data),'status':'starting','services':[],
            'scope':'主程序、任务执行器由启动入口管理；本记录检查本机伴随服务。外部接口不会在此提交模型或解析作业。'}
    target=runtime/f'startup-services-{port}.status.json'
    def save():
        temporary=target.with_suffix('.tmp');temporary.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temporary,target)
    save()
    functions=[('cache',lambda:redis(root,data,shell)),('parsing',lambda:surya(root,data,shell)),
               ('docker',lambda:docker(root,data,shell)),('collaboration',lambda:collaboration(root,data,shell,min(65535,port+9)))]
    def guarded(name,fn):
        try:return fn()
        except Exception as error:return result(name,'failed',str(error)[-1200:])
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures={pool.submit(guarded,name,fn):name for name,fn in functions}
        for future in as_completed(futures):report['services'].append(future.result());save()
    report['services'].append(result('execution','preparing','正在检查并自动准备隔离执行环境，首次可能需要下载镜像'));save()
    report['services'][-1]=guarded('execution',lambda:execution(root,data,shell))
    report['status']='ready' if all(item['status'] in ('ready','external') for item in report['services']) else 'needs_attention'
    report['completed_at']=time.time();save()
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--data',required=True);parser.add_argument('--pwsh',required=True)
    parser.add_argument('--port',type=int,default=8765);parser.add_argument('--run-id',default='manual')
    args=parser.parse_args();value=run(ROOT,Path(args.data),args.pwsh,args.port,args.run_id)
    print(json.dumps(value,ensure_ascii=False))
