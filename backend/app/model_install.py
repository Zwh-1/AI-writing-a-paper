"""Download data-only ONNX models, verifying Git/LFS content hashes before activation."""
import concurrent.futures,hashlib,json,os,re,urllib.parse,time,threading,uuid
from pathlib import Path
import httpx
from .config import ROOT
SPECS={
 'BAAI/bge-small-zh-v1.5':('Qdrant/bge-small-zh-v1.5','model_optimized.onnx'),
 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2':('Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q','model_optimized.onnx'),
 'BAAI/bge-reranker-base':('Xenova/bge-reranker-base','onnx/model_quantized.onnx','onnx/model.onnx'),
 'Xenova/ms-marco-MiniLM-L-6-v2':('Xenova/ms-marco-MiniLM-L-6-v2','onnx/model.onnx'),
}
_VERIFIED={};_LOADED={};_VERIFY_LOCK=threading.RLock()

def base_directory(model):return ROOT/'.runtime/models/local'/hashlib.sha256(model.encode()).hexdigest()[:20]

def directory(model):
    base=base_directory(model)
    try:
        active=json.loads((base/'active.json').read_text(encoding='utf-8'))['version']
        if not isinstance(active,str) or not active.isalnum():raise ValueError('Invalid model version')
        return base/'versions'/active
    except (OSError,ValueError,KeyError):return base

def _staging_directory(model,revision):
    if not isinstance(revision,str) or not revision.isascii() or not revision.isalnum():
        raise ValueError('模型仓库修订号无效')
    return base_directory(model)/'staging'/revision

def _repository_info(repo,endpoint):
    cached=ROOT/'.runtime/neural-model-info-mirror.json'
    saved=json.loads(cached.read_text(encoding='utf-8')) if cached.exists() else {}
    if saved.get('id')==repo and saved.get('sha'):return saved
    from .network import proxy_for
    with httpx.Client(timeout=httpx.Timeout(60,connect=20),proxy=proxy_for(endpoint),trust_env=False,follow_redirects=True) as client:
        response=client.get(endpoint+'/api/models/'+repo+'?blobs=true')
        response.raise_for_status()
        info=response.json()
    if not isinstance(info,dict) or info.get('id') not in (None,repo):
        raise ValueError('模型仓库信息无效')
    return info

def status(model,force=False,cancel=None,_folder=None):
    folder=_folder or directory(model);p=folder/'verified-model.json'
    try:manifest=json.loads(p.read_text(encoding='utf-8')) if p.is_file() else None
    except (ValueError,OSError):manifest=None
    artifacts=False;receipt=None;error=None
    try:
        if not isinstance(manifest,dict) or not isinstance(manifest.get('files'),dict) or not manifest['files']:raise ValueError('模型清单缺失或损坏')
        signature=[]
        for name,expected in sorted(manifest['files'].items()):
            path=folder/name
            if not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():raise ValueError('模型文件缺失或路径无效：'+name)
            stat=path.stat();signature.append((name,expected,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns,stat.st_ino))
            # Small metadata/tokenizer files are cheap to re-read and Windows may
            # coalesce their modification timestamps during rapid replacement.
            if stat.st_size<=1024*1024 and hashlib.sha256(path.read_bytes()).hexdigest()!=expected:raise ValueError('模型文件SHA-256不匹配：'+name)
        artifacts=True;key=(str(folder),hashlib.sha256(p.read_bytes()).hexdigest(),tuple(signature))
        with _VERIFY_LOCK:
            receipt=None if force else _VERIFIED.get(key)
            if receipt is None:
                files={}
                for name,expected,*metadata in signature:
                    path=folder/name;hasher=hashlib.sha256()
                    with path.open('rb') as stream:
                        before=os.fstat(stream.fileno())
                        for chunk in iter(lambda:stream.read(1024*1024),b''):
                            if cancel and cancel():raise InterruptedError('模型校验已取消')
                            hasher.update(chunk)
                        after=os.fstat(stream.fileno())
                    # Windows stat(path) and fstat(handle) can expose different
                    # timestamp precision. Compare each API against itself.
                    current=path.stat()
                    if (before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_ino) or list(metadata)!=[current.st_size,current.st_mtime_ns,current.st_ctime_ns,current.st_ino]:raise ValueError('模型校验期间文件发生变化')
                    if hasher.hexdigest()!=expected:raise ValueError('模型文件SHA-256不匹配：'+name)
                    files[name]={'sha256':hasher.hexdigest(),'size':after.st_size,'mtime_ns':after.st_mtime_ns}
                receipt={'schema_version':'disk.assets.v1','manifest_hash':key[1],'files':files,'verified_at':time.time(),'installation_version':folder.name}
                # Fingerprint is content-based; mtime is only an invalidation signal.
                receipt['fingerprint']=hashlib.sha256(json.dumps([key[1],manifest['files']],sort_keys=True).encode()).hexdigest()[:20]
                for old in [k for k in _VERIFIED if k[0]==str(folder)]:_VERIFIED.pop(old,None)
                _VERIFIED[key]=receipt
                try:
                    temporary=folder/('asset-receipt-'+uuid.uuid4().hex+'.tmp')
                    temporary.write_text(json.dumps(receipt,ensure_ascii=False),encoding='utf-8');os.replace(temporary,folder/'asset-receipt.json')
                except OSError:pass
    except (ValueError,OSError) as e:error=str(e)
    return {'ready':receipt is not None,'model':model,'path':str(folder),'fingerprint':receipt['fingerprint'] if receipt else None,
        'manifest':manifest,'manifest_present':manifest is not None,'artifacts_present':artifacts,'verified_on_disk':receipt is not None,'verification':receipt,'error':error,
        'loaded_instances':_LOADED.get(model,[])}
def download(model,endpoint='https://hf-mirror.com'):
    from filelock import FileLock
    if model not in SPECS:raise ValueError('当前下载器仅支持已登记的模型')
    base=base_directory(model);base.mkdir(parents=True,exist_ok=True)
    with FileLock(base/'download.lock',timeout=1800):
        repo=SPECS[model][0];info=_repository_info(repo,endpoint);revision=info.get('sha')
        stage=_staging_directory(model,revision)
        versions=base/'versions';versions.mkdir(parents=True,exist_ok=True)
        # A crash after staging is promoted but before active.json is replaced is
        # recoverable without another network transfer.
        for installed in sorted(versions.iterdir()):
            if not installed.is_dir():continue
            try:existing=json.loads((installed/'verified-model.json').read_text(encoding='utf-8'))
            except (OSError,ValueError):continue
            if existing.get('repository_revision')!=revision or not status(model,force=True,_folder=installed)['ready']:continue
            version=installed.name
            manifest=existing
            break
        else:
            if not status(model,force=True,_folder=stage)['ready']:
                _download(model,endpoint,stage,info=info)
            checked=status(model,force=True,_folder=stage)
            if not checked['ready']:raise ValueError('新模型版本磁盘校验失败，未激活')
            manifest=checked['manifest']
            target=versions/revision
            if target.exists():
                suffix=hashlib.sha256(json.dumps(manifest['files'],sort_keys=True).encode()).hexdigest()[:12]
                target=versions/(revision+suffix)
            if target.exists():raise ValueError('模型版本目录已存在，未覆盖现有文件')
            os.replace(stage,target)
            version=target.name
        temporary=base/('active-'+uuid.uuid4().hex+'.tmp')
        temporary.write_text(json.dumps({'version':version}),encoding='utf-8')
        os.replace(temporary,base/'active.json')
        status(model,force=True)
        return manifest

def _download(model,endpoint,target_folder=None,*,info=None):
    if model not in SPECS:raise ValueError('当前下载器仅支持已登记的模型')
    if endpoint not in ('https://hf-mirror.com','https://huggingface.co'):raise ValueError('模型下载地址未登记')
    spec=SPECS[model];repo,model_file=spec[:2];local_file=spec[2] if len(spec)>2 else model_file;folder=target_folder or directory(model);folder.mkdir(parents=True,exist_ok=True)
    info=info or _repository_info(repo,endpoint)
    required={'README.md','LICENSE','LICENSE.txt','config.json','tokenizer.json','tokenizer_config.json','special_tokens_map.json',model_file,'vocab.txt'}
    entries=[item for item in info.get('siblings',[]) if item['rfilename'] in required]
    if model_file not in {item['rfilename'] for item in entries}:raise ValueError('模型仓库缺少已登记的ONNX文件')
    def fetch(item):
        import time,re
        name=item['rfilename'];target=folder/(local_file if name==model_file else name);target.parent.mkdir(parents=True,exist_ok=True);part=target.with_suffix(target.suffix+'.part');expected=int(item.get('size',0))
        if not 0<expected<=600*1024*1024:raise ValueError('模型文件大小无效或超出下载上限')
        if target.exists() and verify(target,item):return target.relative_to(folder).as_posix(),hashlib.sha256(target.read_bytes()).hexdigest()
        if part.exists() and part.stat().st_size>=expected:
            if part.stat().st_size==expected and verify(part,item):
                os.replace(part,target);return target.relative_to(folder).as_posix(),hashlib.sha256(target.read_bytes()).hexdigest()
            part.unlink()
        from .network import proxy_for
        url=endpoint+'/'+repo+'/resolve/'+info['sha']+'/'+urllib.parse.quote(name,safe='/')
        failures=0
        while not part.exists() or part.stat().st_size<expected:
            offset=part.stat().st_size if part.exists() else 0;end=min(expected-1,offset+8*1024*1024-1)
            try:
                with httpx.Client(timeout=httpx.Timeout(90,connect=20),proxy=proxy_for(endpoint),trust_env=False,follow_redirects=True) as c:
                    with c.stream('GET',url,headers={'Range':f'bytes={offset}-{end}','Accept-Encoding':'identity'}) as response:
                        response.raise_for_status()
                        if response.status_code==206:
                            match=re.match(r'bytes (\d+)-(\d+)/(\d+)',response.headers.get('content-range',''))
                            if not match or int(match.group(1))!=offset or int(match.group(3))!=expected:raise ValueError('模型分段响应范围不匹配')
                            mode='ab' if offset else 'wb'
                        elif response.status_code==200:mode='wb';offset=0
                        else:raise ValueError('模型下载响应状态无效')
                        size=offset
                        with part.open(mode) as out:
                            for chunk in response.iter_raw(256*1024):
                                size+=len(chunk)
                                if size>expected:raise ValueError('模型响应超过声明大小')
                                out.write(chunk)
                failures=0
            except httpx.HTTPError:
                failures+=1
                if failures>=3:raise
                time.sleep(1)
        if not verify(part,item):
            part.unlink(missing_ok=True)
            raise ValueError('模型文件Git/LFS哈希校验失败：'+name)
        os.replace(part,target);return target.relative_to(folder).as_posix(),hashlib.sha256(target.read_bytes()).hexdigest()
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:hashes=dict(pool.map(fetch,entries))
    manifest={'model':model,'repository':repo,'repository_revision':info['sha'],'download_endpoint':endpoint,'license':info.get('cardData',{}).get('license'),'model_file':local_file,'remote_model_file':model_file,'files':hashes,'paper_content_sent':False,'api_key_used':False}
    temporary=folder/'verified-model.json.tmp';temporary.write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temporary,folder/'verified-model.json');return manifest

def verify(path,item):
    data=path.read_bytes()
    if len(data)!=int(item.get('size',len(data))):return False
    if item.get('lfs'):return hashlib.sha256(data).hexdigest()==item['lfs']['sha256']
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==item.get('blobId')
