"""Persistent Surya CLI job service with a layout/recognition normalization contract."""
import json,os,secrets,subprocess,tempfile,threading,uuid,shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from fastapi import FastAPI,File,UploadFile,Header,HTTPException
from fastapi.responses import FileResponse
from services.pdf_layout import reading_order,text_issues

ROOT=Path(os.environ.get('SURYA_DATA_ROOT','/data/surya')).resolve();ROOT.mkdir(parents=True,exist_ok=True)
TOKEN=os.environ.get('PAPER_PARSE_TOKEN','');WORKERS=int(os.environ.get('SURYA_WORKERS','1'))
if not 1<=WORKERS<=8:raise ValueError('SURYA_WORKERS must be between 1 and 8; verify GPU capacity before increasing it')
pool=ThreadPoolExecutor(max_workers=WORKERS);_COUNTS={'queued':0,'active':0};_COUNT_LOCK=threading.Lock()
app=FastAPI(title='Yantai Surya layout provider')

def auth(value):
    if TOKEN and not secrets.compare_digest(value or '','Bearer '+TOKEN):raise HTTPException(401,'Invalid parsing credential')
def folder(identity):
    if len(identity)!=32 or any(char not in '0123456789abcdef' for char in identity):raise HTTPException(404,'Job not found')
    return ROOT/identity
def write(identity,value):
    target=folder(identity)/'job.json';temporary=target.with_suffix('.tmp');temporary.write_text(json.dumps(value),encoding='utf-8');os.replace(temporary,target)

def normalize_results(layout,ocr):
    def bbox(item):
        if item.get('bbox'):return item['bbox']
        points=item.get('polygon',[])
        return [min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)] if points else None
    if len(layout)!=len(ocr):raise ValueError('版面和文字结果页数不一致，不能按数组位置补造页码')
    blocks=[]
    for index,page in enumerate(layout):
        start=len(blocks)
        recognised=ocr[index].get('text_lines',[]) if index<len(ocr) else [];regions=page.get('bboxes',page.get('boxes',[]));assigned=set()
        # Without explicit model positions, input array order is not a reading order.
        if regions and not all('position' in region for region in regions):
            regions=reading_order(regions,page.get('image_bbox',[0,0,0,0])[2] or None)
        ordered=sorted(enumerate(regions),key=lambda item:item[1].get('position',item[0]))
        for order,region in ordered:
            box=bbox(region)
            if box is None:continue
            lines=[]
            for number,line in enumerate(recognised):
                bounds=bbox(line)
                if number not in assigned and bounds and box[0]<=(bounds[0]+bounds[2])/2<=box[2] and box[1]<=(bounds[1]+bounds[3])/2<=box[3]:lines.append({**line,'bbox':bounds});assigned.add(number)
            label=region.get('label','paragraph')
            ordered_lines=sorted(lines,key=lambda item:(item['bbox'][1],item['bbox'][0])) if 'table' in str(label).lower() else reading_order(lines,page.get('image_bbox',[0,0,0,0])[2] or None)
            text='\n'.join(item.get('text','') for item in ordered_lines)
            structure=None
            if 'table' in str(label).lower():
                from services.document_tables import ocr_table
                structure=ocr_table(ordered_lines,box)
                if structure:text=structure['text']
            visual=str(label).lower() in ('picture','figure','image','equation','formula','math','textinlinemath')
            if text.strip() or visual:blocks.append({'page':index+1,'type':label,'text':text,'bbox':box,'order':region.get('position',order),'coordinate_system':'image_pixels_top_left','page_size':page.get('image_bbox',[0,0,0,0])[2:],'confidence':region.get('confidence'),'table_structure':structure,'cells':structure['cells'] if structure else [],'issues':text_issues(text)+(['formula_needs_original_review'] if str(label).lower() in ('equation','formula','math','textinlinemath') else [])})
        for number,line in enumerate(recognised):
            if number not in assigned and line.get('text','').strip():blocks.append({'page':index+1,'type':'paragraph','text':line['text'],'bbox':bbox(line),'order':len(regions)+number,'coordinate_system':'image_pixels_top_left','confidence':line.get('confidence')})
        if not regions or not all('position' in region for region in regions):
            ordered_blocks=reading_order(blocks[start:],page.get('image_bbox',[0,0,0,0])[2] or None)
            blocks[start:]=[{**block,'order':order} for order,block in enumerate(ordered_blocks)]
    for index,page in enumerate(ocr[len(layout):],len(layout)):
        for order,line in enumerate(page.get('text_lines',[])):
            if line.get('text','').strip():blocks.append({'page':index+1,'type':'paragraph','text':line['text'],'bbox':bbox(line),'order':order,'coordinate_system':'image_pixels_top_left'})
    return blocks

def _process(identity):
    target=folder(identity)
    try:
        write(identity,{'job_id':identity,'status':'processing'})
        for tool in ('surya_layout','surya_ocr'):
            output=target/tool;output.mkdir(exist_ok=True)
            executable=shutil.which(tool)
            if not executable:raise RuntimeError(tool+' is not installed; run 准备Surya解析.ps1')
            result=subprocess.run([executable,str(target/'document.pdf'),'--output_dir',str(output)],capture_output=True,timeout=3600,**({'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}))
            (target/(tool+'.stdout.log')).write_bytes(result.stdout)
            (target/(tool+'.stderr.log')).write_bytes(result.stderr)
            if result.returncode:raise RuntimeError(tool+' failed: '+result.stderr.decode(errors='replace')[-1000:])
        def read_result(tool):
            files=list((target/tool).rglob('results.json'))
            if not files:raise ValueError(tool+' returned no results.json')
            value=json.loads(files[0].read_text(encoding='utf-8'));return next(iter(value.values())) if isinstance(value,dict) else value
        layout=read_result('surya_layout');ocr=read_result('surya_ocr');blocks=normalize_results(layout,ocr)
        value={'blocks':blocks,'engine':'surya-cli','human_reviewed':False};(target/'result.json').write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8');write(identity,{'job_id':identity,'status':'completed'})
    except Exception as error:write(identity,{'job_id':identity,'status':'failed','error':str(error)[:1500]})

def process(identity):
    with _COUNT_LOCK:_COUNTS['queued']-=1;_COUNTS['active']+=1
    try:return _process(identity)
    finally:
        with _COUNT_LOCK:_COUNTS['active']-=1


@app.get('/health')
def health():
    layout=bool(shutil.which('surya_layout'));ocr=bool(shutil.which('surya_ocr'))
    models=True
    if os.environ.get('SURYA_REQUIRE_MODELS')=='1':
        from services.surya_runtime import CHECKPOINTS
        cache=Path(os.environ.get('MODEL_CACHE_DIR',''))
        for checkpoint in CHECKPOINTS:
            try:
                manifest=json.loads((cache/checkpoint/'manifest.json').read_text(encoding='utf-8'))
                if not all((cache/checkpoint/name).is_file() and (cache/checkpoint/name).stat().st_size for name in manifest['files']):models=False
            except (OSError,ValueError,KeyError):models=False
    with _COUNT_LOCK:capacity={'workers':WORKERS,**_COUNTS,'scope':'service_process'}
    return {'capacity':capacity,'ready':layout and ocr and models,'engine':'surya-cli','layout_available':layout,'ocr_available':ocr,'models_ready':models}
@app.post('/parse')
async def parse(file:UploadFile=File(...),authorization:str=Header(default='')):
    auth(authorization);raw=await file.read(120*1024*1024+1)
    if len(raw)>120*1024*1024 or not raw.lstrip().startswith(b'%PDF-'):raise HTTPException(422,'A PDF up to 120MB is required')
    identity=uuid.uuid4().hex;target=folder(identity);target.mkdir();(target/'document.pdf').write_bytes(raw);write(identity,{'job_id':identity,'status':'queued'})
    with _COUNT_LOCK:_COUNTS['queued']+=1
    try:pool.submit(process,identity)
    except Exception:
        with _COUNT_LOCK:_COUNTS['queued']-=1
        raise
    return {'job_id':identity,'status':'queued'}
@app.get('/jobs/{identity}')
def status(identity:str,authorization:str=Header(default='')):
    auth(authorization);path=folder(identity)/'job.json'
    if not path.exists():raise HTTPException(404,'Job not found')
    return json.loads(path.read_text(encoding='utf-8'))
@app.get('/jobs/{identity}/result')
def result(identity:str,authorization:str=Header(default='')):
    auth(authorization);path=folder(identity)/'result.json'
    if not path.exists():raise HTTPException(409,'Result not ready')
    return FileResponse(path,media_type='application/json')
