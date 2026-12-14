import importlib.util
import json
from pathlib import Path
import pytest
from test_workbench import client

spec=importlib.util.spec_from_file_location('startup_local_services',Path(__file__).resolve().parents[1]/'scripts/startup_local_services.py')
services=importlib.util.module_from_spec(spec);spec.loader.exec_module(services)


def test_starts_every_companion_even_when_one_fails_and_records_health(tmp_path,monkeypatch):
    data=tmp_path/'data';data.mkdir();monkeypatch.setenv('PAPER_DATA_DIR',str(data))
    called=[]
    for name in ('redis','surya','docker','collaboration','execution'):
        def run(*args,name=name):
            called.append(name)
            if name=='surya':raise RuntimeError('synthetic parser port conflict')
            return services.result(name,'ready','synthetic healthy')
        monkeypatch.setattr(services,name,run)
    report=services.run(tmp_path,data,'pwsh.exe',8765,'synthetic')
    assert set(called)=={'redis','surya','docker','collaboration','execution'}
    assert called.index('execution')>called.index('docker')
    assert report['status']=='needs_attention'
    assert next(v for v in report['services'] if v['name']=='parsing' or v['name']=='surya')['message']=='synthetic parser port conflict'
    saved=json.loads((tmp_path/'.runtime/startup-services-8765.status.json').read_text(encoding='utf-8'))
    assert saved==report and len(saved['services'])==5


def test_managed_redis_uses_saved_port_and_checked_powershell(tmp_path,monkeypatch):
    data=tmp_path/'data';data.mkdir();(data/'read-cache.json').write_text('{"managed_local":true,"port":6387}')
    (tmp_path/'启动读取缓存.ps1').touch();monkeypatch.setattr(services.shutil,'which',lambda name:'redis-server.exe')
    calls=[]
    class Result:returncode=0
    monkeypatch.setattr(services,'command',lambda args,**kwargs:calls.append(args) or Result())
    assert services.redis(tmp_path,data,'C:/PowerShell/pwsh.exe')['status']=='ready'
    assert calls[0][:4]==['C:/PowerShell/pwsh.exe','-NoLogo','-NoProfile','-NonInteractive']
    assert calls[0][calls[0].index('-Port')+1]=='6387'


def test_external_redis_is_not_overwritten(tmp_path):
    data=tmp_path/'data';data.mkdir();cfg=data/'read-cache.json';cfg.write_text('{"redis_url":"redis://external:6379/0"}')
    assert services.redis(tmp_path,data,'pwsh.exe')['status']=='external'
    assert 'external:6379' in cfg.read_text()


def test_execution_prepares_missing_image_and_records_fixed_id(client,monkeypatch,tmp_path):
    from app import db,execution_service
    count=0;calls=[]
    monkeypatch.setattr(execution_service.controlled,'docker_cli',lambda:'docker.exe')
    monkeypatch.setattr(execution_service.controlled,'capabilities',lambda **kwargs:{'docker_engine':True})
    monkeypatch.setattr(execution_service,'local_health',lambda:{'ready':bool(db.setting('studio_execution_image')),'docker_engine':True,'image_ready':bool(db.setting('studio_execution_image')),'message':'synthetic image'})
    def command(args,**kwargs):
        nonlocal count
        calls.append(args)
        class Result:returncode=0;stdout='';stderr=''
        value=Result()
        if args[1:3]==['image','inspect']:
            count+=1;value.returncode=1 if count==1 else 0;value.stdout='' if count==1 else 'sha256:synthetic'
        return value
    monkeypatch.setattr(services,'command',command);(tmp_path/'.runtime').mkdir()
    (tmp_path/'backend/app').mkdir(parents=True);(tmp_path/'backend/app/execution_service.py').touch()
    assert services.execution(tmp_path,db.DB_PATH.parent,'pwsh.exe')['status']=='ready'
    assert db.setting('studio_execution_image')=='sha256:synthetic'
    assert sum(args[1]=='build' for args in calls)==1
