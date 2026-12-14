"""Local Windows OCR. Recognition never marks a page as human reviewed."""
from services.pdfium_runtime import serialized as serialized_pdfium
import asyncio,io,os,re,json,hashlib,tempfile,unicodedata,subprocess,sys,time,threading
from pathlib import Path
from . import db
from .config import DATA
from .security import safe_object
from .parsers import tokens
from services.pdf_layout import split_ocr_lines,reading_order,text_issues,marginalia

def _recognize_tesseract(path,language):
    import csv,shutil
    executable=shutil.which('tesseract')
    if not executable:raise ValueError('请安装 Tesseract 与相应语言包，或选择云解析服务')
    language={'zh-Hans-CN':'chi_sim+eng','zh-Hant-TW':'chi_tra+eng','en-US':'eng','en':'eng'}.get(language,language)
    result=subprocess.run([executable,str(Path(path).resolve()),'stdout','-l',language,'tsv'],capture_output=True,timeout=120)
    if result.returncode:raise ValueError('Tesseract OCR 失败：'+result.stderr.decode(errors='replace')[-400:])
    grouped={}
    for row in csv.DictReader(io.StringIO(result.stdout.decode('utf-8',errors='replace')),delimiter='\t'):
        if not row.get('text','').strip() or float(row.get('conf','-1'))<0:continue
        key=(row['block_num'],row['par_num'],row['line_num']);grouped.setdefault(key,[]).append({'text':row['text'],'confidence':float(row['conf'])/100,'box':{'x':float(row['left']),'y':float(row['top']),'width':float(row['width']),'height':float(row['height'])}})
    lines=[{'text':' '.join(word['text'] for word in words),'raw_text':' '.join(word['text'] for word in words),'words':words} for words in grouped.values()]
    return {'text':'\n'.join(line['text'] for line in lines),'lines':lines,'language':language}

def _native_capabilities():
    if os.name!='nt':
        import shutil
        executable=shutil.which('tesseract')
        if not executable:return {'available':False,'reason':'本地OCR需要 Tesseract 或 Windows OCR'}
        result=subprocess.run([executable,'--list-langs'],capture_output=True,timeout=10)
        languages=[{'tag':name,'name':name} for name in result.stdout.decode(errors='replace').splitlines()[1:] if name.strip()]
        return {'available':bool(languages),'languages':languages,'engine':'Tesseract','external_requests':False}
    try:
        from winrt.windows.media.ocr import OcrEngine
        languages=[{'tag':x.language_tag,'name':x.display_name} for x in OcrEngine.available_recognizer_languages]
        return {'available':bool(languages),'languages':languages,'engine':'Windows.Media.Ocr','external_requests':False}
    except Exception as e:return {'available':False,'reason':type(e).__name__+': '+str(e)[:180]}

async def _recognize_path_native(path,language='zh-Hans-CN'):
    if os.name!='nt':return _recognize_tesseract(path,language)
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder,BitmapPixelFormat,BitmapAlphaMode
    from winrt.windows.storage import StorageFile,FileAccessMode
    engine=OcrEngine.try_create_from_language(Language(language)) if language else OcrEngine.try_create_from_user_profile_languages()
    if engine is None:raise ValueError('当前Windows没有所需OCR语言包，请选择已安装语言')
    file=await StorageFile.get_file_from_path_async(str(Path(path).resolve()));stream=await file.open_async(FileAccessMode.READ)
    try:
        decoder=await BitmapDecoder.create_async(stream)
        bitmap=await decoder.get_software_bitmap_converted_async(BitmapPixelFormat.BGRA8,BitmapAlphaMode.PREMULTIPLIED)
        try:
            result=await engine.recognize_async(bitmap)
            lines=[]
            for line in result.lines:
                words=[{'text':w.text,'box':{'x':w.bounding_rect.x,'y':w.bounding_rect.y,'width':w.bounding_rect.width,'height':w.bounding_rect.height}} for w in line.words]
                recognized=re.sub(r'(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff，。；：、（）])','',line.text)
                recognized=re.sub(r'(?<=[，。；：、（]) +(?=[\u4e00-\u9fff])','',recognized)
                lines.append({'text':recognized,'raw_text':line.text,'words':words})
            return {'text':'\n'.join(x['text'] for x in lines),'lines':lines,'language':engine.recognizer_language.language_tag}
        finally:bitmap.close()
    finally:stream.close()

_CAPABILITY_CACHE = None

def _ocr_process(mode, payload=None, timeout=60):
    """WinRT stays in a short-lived process, separate from ONNX/native research libraries."""
    from . import security
    from .config import ROOT
    env={**os.environ,'PAPER_DATA_DIR':str(security.DATA)}
    env.pop('PAPER_API_KEY',None);env.pop('PAPER_API_KEY_FILE',None)
    flags={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}
    try:
        process=subprocess.run([sys.executable,'-I','-X','utf8',str(ROOT/'runner.py'),mode],input=json.dumps(payload or {},ensure_ascii=False),text=True,encoding='utf-8',capture_output=True,timeout=timeout,env=env,**flags)
    except subprocess.TimeoutExpired as error:raise ValueError('本地OCR子进程超时，已终止本次识别，可重试或人工转录') from error
    if process.returncode:
        raise ValueError(f'本地OCR子进程异常退出（{process.returncode}），主工作进程已保留；'+process.stderr[-350:])
    if len(process.stdout)>8*1024*1024:raise ValueError('本地OCR返回内容超过上限')
    try:value=json.loads(process.stdout)
    except ValueError as error:raise ValueError('本地OCR子进程未返回有效识别结果') from error
    if not isinstance(value,dict):raise ValueError('本地OCR结果类型无效')
    return value

def capabilities():
    global _CAPABILITY_CACHE
    if os.name!='nt':return _native_capabilities()
    if _CAPABILITY_CACHE and time.monotonic()-_CAPABILITY_CACHE[0]<60:return dict(_CAPABILITY_CACHE[1])
    try:value=_ocr_process('ocr-capabilities',timeout=20)
    except Exception as error:value={'available':False,'reason':str(error)[:350],'external_requests':False}
    value['execution']='separate_local_process';_CAPABILITY_CACHE=(time.monotonic(),value)
    return dict(value)

async def recognize_path(path,language='zh-Hans-CN'):
    return await asyncio.to_thread(_ocr_process,'ocr-image',{'path':str(Path(path).resolve()),'language':language})

OCR_VERSION = 5

def _normal(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))

def _recognize_image(path, asset_sha, language, force=False):
    if force:return _recognize_image_once(path,asset_sha,language,force=True)
    from .ai_runtime.fanout import singleflight
    from .ai_runtime.admission import _TASK
    task=_TASK.get() or {}
    key=('ocr',task.get('project_id'),asset_sha,language,OCR_VERSION,recognition_runtime(language)['fingerprint'])
    return singleflight(key,lambda:_recognize_image_once(path,asset_sha,language))


def _recognize_image_once(path, asset_sha, language, force=False):
    """Tile large images instead of shrinking fine print; cache only successful local OCR."""
    from PIL import Image
    from . import security
    cache_dir=security.DATA/'ocr-cache';cache_dir.mkdir(parents=True,exist_ok=True)
    runtime=recognition_runtime(language)
    cache_key=hashlib.sha256(f'{asset_sha}:{language}:{OCR_VERSION}:{runtime["fingerprint"]}'.encode()).hexdigest()
    cache_path=cache_dir/(cache_key+'.json')
    if cache_path.is_file() and not force:
        try:
            cached=json.loads(cache_path.read_text(encoding='utf-8'))
            if cached.get('asset_sha256')==asset_sha and cached.get('ocr_version')==OCR_VERSION and cached.get('text','').strip() and cached.get('runtime',{}).get('fingerprint')==runtime['fingerprint']:return {**cached,'cached':True}
        except (ValueError,OSError):pass
    with Image.open(path) as original:
        if original.width*original.height>50_000_000:raise ValueError('图片超过5000万像素，需人工拆分后识别')
        image=original.convert('RGB');width,height=image.size
    if width*height<256 or min(width,height)<8:
        return {'asset_sha256':asset_sha,'ocr_version':OCR_VERSION,'text':'','lines':[],'language':language,'skipped':'图片尺寸不足以可靠识别','image_size':[width,height],'tiles':0}
    # Upscale small text; keep larger source pixels and use overlapping crops.
    scale=min(2.0,2000/max(width,height)) if max(width,height)<1600 else 1.0
    if scale!=1:image=image.resize((round(width*scale),round(height*scale)),Image.Resampling.LANCZOS)
    edge=2200;overlap=160;regions=[]
    def starts(length):
        if length<=edge:return [0]
        values=list(range(0,length-edge+1,edge-overlap))
        if values[-1]!=length-edge:values.append(length-edge)
        return values
    for y in starts(image.height):
        for x in starts(image.width):regions.append((x,y,min(x+edge,image.width),min(y+edge,image.height)))
    if len(regions)>64:raise ValueError('图片需要超过64个识别分块，请拆分后重试')
    lines=[];seen_words=[];raw_observations=[]
    for region in regions:
        handle=tempfile.NamedTemporaryFile(prefix='ocr-',suffix='.png',dir=security.DATA/'tmp',delete=False);temporary=Path(handle.name);handle.close()
        try:
            with image.crop(region) as crop:crop.save(temporary)
            result=asyncio.run(recognize_path(temporary,language))
        finally:temporary.unlink(missing_ok=True)
        raw_observations.append({'tile':list(region),'result':result})
        for line in result['lines']:
            adjusted=[]
            for word in line.get('words',[]):
                box=word['box'];adjusted.append({**word,'box':{'x':(box['x']+region[0])/scale,'y':(box['y']+region[1])/scale,'width':box['width']/scale,'height':box['height']/scale}})
            original_count=len(adjusted)
            adjusted=[word for word in adjusted if not any(same_word(word,old) for old in seen_words)]
            if original_count and not adjusted:continue
            seen_words.extend(adjusted)
            current={**line,'words':adjusted,'tile_origin':[region[0]/scale,region[1]/scale]}
            if len(adjusted)!=original_count:
                current['text']=' '.join(word['text'] for word in adjusted)
                current['raw_text']=line.get('raw_text',line['text'])
            if adjusted:
                current['x']=min(w['box']['x'] for w in adjusted);current['y']=min(w['box']['y'] for w in adjusted)
                # Only remove the same text in the same geometric location, never repeated table values.
                duplicate=any(_normal(old['text'])==_normal(current['text']) and abs(old.get('x',-9999)-current['x'])<20 and abs(old.get('y',-9999)-current['y'])<15 for old in lines)
                if duplicate:continue
            lines.append(current)
    image.close()
    raw_lines=lines
    lines=reading_order(split_ocr_lines(lines,width),width)
    text='\n'.join(line['text'] for line in lines)
    issues=text_issues(text)
    confidences=[word['confidence'] for line in lines for word in line.get('words',[]) if isinstance(word.get('confidence'),(int,float))]
    if confidences and sum(confidences)/len(confidences)<.6:issues.append('low_ocr_confidence')
    result={'asset_sha256':asset_sha,'ocr_version':OCR_VERSION,'text':text,'raw_text':'\n'.join(line['text'] for line in raw_lines),'lines':lines,'language':language,'image_size':[width,height],'tiles':len(regions),'external_requests':False,'issues':issues,'reading_order':'geometric_columns','runtime':runtime,'tile_observations':raw_observations}
    if issues or not text.strip():return result
    temp=cache_path.with_name(cache_path.name+'.'+db.uid()+'.tmp')
    try:
        temp.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8');os.replace(temp,cache_path)
    finally:temp.unlink(missing_ok=True)
    return result

def page_ocr(page_id,language=None,force=False,defer_sync=False):
    from . import security,material_quality
    page=db.one('SELECT p.*,f.project_id,f.sha256,f.extension,f.role FROM pages p JOIN files f ON f.id=p.file_id WHERE p.id=?',(page_id,))
    if not page:raise ValueError('页面不存在')
    file=db.one('SELECT * FROM files WHERE id=?',(page['file_id'],))
    from .literature_library import managed
    if managed(file) and db.one('SELECT 1 FROM knowledge_heads WHERE file_id=?',(file['id'],)):
        raise ValueError('请从文献预处理的候选版本重试本页，已发布原文保持不变')
    if page['review_state'] in ('reviewed','not_applicable'):
        return {'page_id':page_id,'text':'','source_ids':[],'skipped':'保留人工核对或排除状态','diagnostic':{'ocr_state':'reviewed' if page['review_state']=='reviewed' else 'excluded','errors':[]},'external_requests':False}
    language=recognition_language(file,language)
    images=db.loads(page['images'],[]);assets=[];temporary=[];errors=[];warnings=[]
    recognition_not_required=False
    if page['extension']=='.pdf':
        assets,temporary,recognition_not_required=pdf_ocr_assets(page,force=force)
    else:
        for image in images:
            assets.append((safe_object(image['sha256']),image['sha256'],{'kind':'embedded_image','name':image.get('name'),'source_part':image.get('source_part'),'inherited':image.get('inherited',False)}))
    recognized=[]
    try:
        for path,asset_sha,origin in assets:
            try:
                result=_recognize_image(path,asset_sha,language,force=True) if force else _recognize_image(path,asset_sha,language)
                if origin.get('chart_geometry',{}).get('bars'):result=recognize_chart(path,asset_sha,language,origin,result,force=force)
                recognized.append({**result,'origin':origin})
            except InterruptedError:raise
            except Exception as error:errors.append(f"{origin.get('name') or origin['kind']}：{str(error)[:220]}")
        if errors and page['extension']=='.pptx':
            # Unsupported EMF/WMF/SVG assets can be read via the rendered original slide.
            try:
                from .office_renderer import render_file,page_image
                render_file(file);path=page_image(file,page['page_number'])
                asset_sha=hashlib.sha256(f"slide:{page['sha256']}:{page['page_number']}:office".encode()).hexdigest()
                recognized.append({**_recognize_image(path,asset_sha,language),'origin':{'kind':'office_slide','page':page['page_number']}})
                warnings=errors;errors=[]
            except Exception as error:errors.append('整页渲染补识别失败：'+str(error)[:250])
    finally:
        for path in temporary:path.unlink(missing_ok=True)
    if not assets and not recognized and page['has_visual'] and not recognition_not_required:
        errors.append('页面标记含视觉内容，但没有可识别图片；请查看原件或人工转录')
    with commit_lock(file['id']):
        source_ids=[];all_text=[];new_parts=[]
        kind='rule_candidate' if page['role']=='rules' else 'example' if page['role']=='example' else 'commentary' if page['role'] in ('draft','supervisor') else 'evidence'
        with db.transaction() as c:
            current=db.one('SELECT f.sha256,f.active,p.review_state FROM files f JOIN pages p ON p.file_id=f.id WHERE p.id=?',(page_id,))
            if not current or not current['active'] or current['sha256']!=file['sha256']:raise ValueError('OCR原件已变化，未写回识别结果')
            if current['review_state'] in ('reviewed','not_applicable'):
                return {'page_id':page_id,'text':'','source_ids':[],'skipped':'保留执行期间新增的人工核对','diagnostic':{'ocr_state':'reviewed' if current['review_state']=='reviewed' else 'excluded','errors':[]},'external_requests':False}
            for result in recognized:
                result.setdefault('runtime',recognition_runtime(language))
                all_text.append(result['text'])
                if result.get('issues'):errors.append('识别文本质量不足，需对照原页核对：'+','.join(result['issues']))
                # Store the complete image observation. A line repeated in native
                # text still has its own position and cannot be dropped from OCR.
                candidate=result['text']
                added=False
                for start,fragment in [(0,candidate)]:
                    if not fragment.strip():continue
                    from .document_observations import current_source_sql
                    old=c.execute("SELECT s.id FROM sources s WHERE s.page_id=? AND s.method='windows_ocr' AND (s.text=? OR json_extract(s.locator,'$.recognition[0].unfiltered_text')=?) AND json_extract(s.locator,'$.asset_sha256')=? AND json_extract(s.locator,'$.ocr_version')=? AND json_extract(s.locator,'$.recognition[0].runtime.fingerprint')=? AND "+current_source_sql(),(page_id,fragment,fragment,result['asset_sha256'],OCR_VERSION,result['runtime']['fingerprint'])).fetchone()
                    if old:source_ids.append(old['id']);continue
                    sid=db.uid();locator={'kind':'windows_ocr','page':page['page_number'],'asset_sha256':result['asset_sha256'],'ocr_version':OCR_VERSION,'char_start':start,'char_end':len(candidate),'storage_scope':'complete_image_observation','origin':result['origin'],'recognition':[result]}
                    c.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,page['file_id'],page_id,db.dumps(locator),fragment,fragment,kind,'windows_ocr',0));c.execute('INSERT INTO source_fts VALUES(?,?)',(sid,tokens(fragment)));source_ids.append(sid);added=True
                    if page['extension']=='.pdf':
                        mapping=db.setting('document_observation_supersessions',{})
                        old_rows=c.execute("SELECT id,text,locator FROM sources WHERE page_id=? AND method='windows_ocr' AND verified=0 AND id!=? AND json_extract(locator,'$.asset_sha256')=?",(page_id,sid,result['asset_sha256'])).fetchall()
                        for prior in old_rows:
                            old_locator=db.loads(prior['locator'],{})
                            if prior['id'] in mapping:continue
                            if not force and old_locator.get('ocr_version')==OCR_VERSION and (old_locator.get('recognition') or [{}])[0].get('runtime',{}).get('fingerprint')==result.get('runtime',{}).get('fingerprint'):continue
                            mapping[prior['id']]={'replacement_source_id':sid,'reason':'pdf_ocr_layout_upgrade'}
                            # Historical page text and user annotations are never globally rewritten.
                        db.set_setting('document_observation_supersessions',mapping)
                if added:new_parts.append(candidate)
            if new_parts:
                c.execute("UPDATE pages SET text=text||?,review_state='unreviewed' WHERE id=?",('\n[本地OCR候选，需对照原页核对]\n'+'\n\n'.join(new_parts),page_id))
        text='\n\n'.join(x for x in all_text if x.strip())
        if page['extension']=='.pdf':warnings.append('普通 OCR 仅提供文字候选，图片含义、公式上下标和二维结构需对照原页或使用高级解析')
        diagnostic={'ocr_state':'not_needed' if recognition_not_required else 'partial' if errors and recognized else 'failed' if errors else 'complete' if text else 'no_text','ocr_chars':len(text),'asset_count':len(assets),'recognized_assets':len(recognized),'errors':errors,'warnings':warnings,'language':language,'ocr_version':OCR_VERSION,'runtime':recognition_runtime(language),'completed_at':db.now()}
        with db.transaction():
            record=db.setting(material_quality.key(file['id']),{'sha256':file['sha256'],'page_states':{}})
            record.setdefault('page_states',{}).setdefault(page_id,{}).update(diagnostic);material_quality.save(file['id'],record)
        if page['extension']=='.pdf' and not defer_sync:
            clean_pdf_ocr_margins(file['id'])
            mapping=db.setting('document_observation_supersessions',{})
            current_ids=[]
            for identity in source_ids:
                seen=set()
                while identity in mapping and identity not in seen:
                    seen.add(identity);identity=mapping[identity]['replacement_source_id']
                current_ids.append(identity)
            source_ids=current_ids
            text='\n\n'.join(row['text'] for identity in current_ids if (row:=db.one('SELECT text FROM sources WHERE id=?',(identity,))))
        from .reference_knowledge import sync_document
        if not defer_sync:sync_document(file['id'])
        return {'page_id':page_id,'text':text,'source_ids':source_ids,'engine':recognition_runtime(language)['engine'],'external_requests':False,'requires_human_review':True,'language':language,'diagnostic':diagnostic}


@db.atomic
def clean_pdf_ocr_margins(file_id):
    """Project page furniture out of PDF body text; keep full OCR and source IDs.

    New sources supersede machine candidates. Reviewed pages and verified
    sources are never rewritten, and their historical text stays addressable.
    """
    from .document_observations import current_source_sql
    rows=db.rows("SELECT s.*,p.page_number,p.review_state FROM sources s JOIN pages p ON p.id=s.page_id WHERE s.file_id=? AND s.method='windows_ocr' AND "+current_source_sql()+" ORDER BY p.page_number",(file_id,))
    entries=[]
    for row in rows:
        loc=db.loads(row['locator'],{})
        recognition=loc.get('recognition',[])
        if len(recognition)!=1:continue
        result=recognition[0]
        if result.get('origin',{}).get('kind')!='pdf_page' or not result.get('image_size'):continue
        entries.append((row,loc,result))
    pages=[{'number':row['page_number'],'lines':result.get('lines',[])+result.get('excluded_marginalia',[]),'height':result['image_size'][1]} for row,_,result in entries]
    removed=marginalia(pages)
    mapping=db.setting('document_observation_supersessions',{})
    changed=False
    for (row,loc,result),indices in zip(entries,removed):
        indices={index for index in indices if index<len(result.get('lines',[]))}
        if not indices or row['verified'] or row['review_state']!='unreviewed':continue
        lines=[line for index,line in enumerate(result.get('lines',[])) if index not in indices]
        text='\n'.join(line['text'] for line in lines)
        if text==row['text']:continue
        identity=db.uid()
        updated={**result,'text':text,'raw_text':result.get('raw_text',result['text']),'unfiltered_text':result['text'],
                 'body_text':text,'lines':lines,'excluded_marginalia':[result['lines'][index] for index in sorted(indices)]}
        locator={**loc,'recognition':[updated],'char_start':0,'char_end':len(text),'projection_kind':'pdf_body','raw_source_id':row['id']}
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,row['file_id'],row['page_id'],db.dumps(locator),text,text,row['kind'],'windows_ocr',0))
        if text.strip():db.execute('INSERT INTO source_fts VALUES(?,?)',(identity,tokens(text)))
        mapping[row['id']]={'replacement_source_id':identity,'reason':'pdf_margin_projection'}
        # The canonical observation is the replacement source; raw page history is retained.
        changed=True
    if changed:db.set_setting('document_observation_supersessions',mapping)


def same_word(left,right):
    if _normal(left['text'])!=_normal(right['text']):return False
    a,b=left['box'],right['box']; tolerance=max(2,min(a['height'],b['height'])*.35)
    return abs(a['x']-b['x'])<=tolerance and abs(a['y']-b['y'])<=tolerance and abs(a['width']-b['width'])<=max(tolerance,a['width']*.25)


_RUNTIME_IDENTITIES={}

def recognition_runtime(language):
    from services.chart_geometry import associate_labels
    key=(language,recognize_path,_recognize_image,_recognize_image_once,recognize_chart,associate_labels,OCR_VERSION)
    if key in _RUNTIME_IDENTITIES:return dict(_RUNTIME_IDENTITIES[key])
    import platform,inspect,importlib.metadata
    engine='Windows.Media.Ocr' if os.name=='nt' else 'Tesseract'
    try:implementation='\n'.join(inspect.getsource(f) for f in (recognize_path,_recognize_path_native,_recognize_image,_recognize_image_once,same_word,reading_order,split_ocr_lines,recognize_chart,associate_labels))
    except (OSError,TypeError):implementation=repr(getattr(recognize_path,'__code__',recognize_path))
    versions={}
    for name in ('pypdfium2','Pillow','winrt-Windows.Media.Ocr'):
        try:versions[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:pass
    value={'engine':engine,'os':platform.version(),'language':language,'implementation':hashlib.sha256(implementation.encode()).hexdigest(),'dependencies':versions}
    result={**value,'fingerprint':hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest(),'model_identity_scope':'system_build_and_recognizer_implementation','force_refresh_available':True}
    if len(_RUNTIME_IDENTITIES)>128:_RUNTIME_IDENTITIES.clear()
    _RUNTIME_IDENTITIES[key]=result
    return dict(result)


def recognition_language(file,requested=None):
    configured=db.setting('ocr_language:'+file['id'])
    metadata=db.one('SELECT metadata FROM bibliography WHERE file_id=? ORDER BY created_at LIMIT 1',(file['id'],))
    code=db.loads((metadata or {}).get('metadata'),{}).get('language')
    selected=requested or configured or ('en-US' if code=='en' else 'zh-Hans-CN')
    available=capabilities().get('languages',[])
    tags=[row['tag'] for row in available]
    if not tags or selected in tags:return selected
    equivalent=next((tag for tag in tags if tag.lower().split('-')[0]==selected.lower().split('-')[0]),None)
    if equivalent:return equivalent
    if requested or configured:raise ValueError('所选OCR语言未安装：'+selected)
    return tags[0]


@serialized_pdfium
def pdf_ocr_assets(page,force=False):
    import pypdfium2 as pdfium
    from . import security,material_quality
    state=db.setting(material_quality.key(page['file_id']),{}).get('page_states',{}).get(page['id'],{})
    known=state.get('visual_regions',[])
    regions=[r for r in known if r['kind'] in ('figure','formula') or force and r['kind']=='table']
    if not force and known and not regions and not state.get('native_issues'):return [],[],True
    if not regions or state.get('native_issues'):regions=[{'kind':'page','bbox':None}]
    document=pdfium.PdfDocument(str(safe_object(page['sha256'])));assets=[];temporary=[]
    try:
        p=document[page['page_number']-1];bitmap=p.render(scale=200/72)
        try:
            image=bitmap.to_pil().convert('RGB');width,height=p.get_width(),p.get_height()
            for region in regions:
                box=region.get('bbox');crop=image
                if box:
                    bounds=(max(0,int(box[0]/width*image.width)),max(0,int(box[1]/height*image.height)),min(image.width,int(box[2]/width*image.width)+1),min(image.height,int(box[3]/height*image.height)+1))
                    if bounds[2]<=bounds[0] or bounds[3]<=bounds[1]:continue
                    crop=image.crop(bounds)
                path=security.DATA/'tmp'/('ocr-pdf-'+db.uid()+'.png');crop.save(path);temporary.append(path)
                origin={'kind':'pdf_region' if box else 'pdf_page','page':page['page_number'],'bbox':box,'page_size':[width,height],'region_kind':region['kind'],'image_sha256':security.put_blob(path.read_bytes()),'coordinate_system':'pdf_points_top_left','chart_geometry':region.get('figure_structure',{}).get('geometry',{})}
                sha=hashlib.sha256(db.dumps([page['sha256'],page['page_number'],region['kind'],box]).encode()).hexdigest() if box else hashlib.sha256(f"pdf:{page['sha256']}:{page['page_number']}:200dpi".encode()).hexdigest()
                assets.append((path,sha,origin))
                if box:crop.close()
            image.close()
        finally:bitmap.close();p.close()
    finally:document.close()
    return assets,temporary,False


def recognize_chart(path,asset_sha,language,origin,base,force=False):
    from PIL import Image
    from services.chart_geometry import associate_labels
    from . import security
    tags=[l['tag'] for l in capabilities().get('languages',[])];numeric_language=next((t for t in tags if t.lower().startswith('en')),language)
    with Image.open(path) as original:
        rotated=original.rotate(270,expand=True).convert('L').point(lambda p:0 if p<140 else 255).convert('RGB')
    target=security.DATA/'tmp'/('chart-label-'+db.uid()+'.png');rotated.save(target);rotated.close()
    try:
        sha=hashlib.sha256(target.read_bytes()).hexdigest();numeric=_recognize_image(target,sha,numeric_language,force=force)
        observations=associate_labels(origin['chart_geometry'],numeric,base,origin)
        axis_result=_recognize_image(target,sha,language,force=force) if language!=numeric_language else numeric
        # Read horizontal parameters separately from rotated bar values.
        axis_path=security.DATA/'tmp'/('chart-axis-'+db.uid()+'.png')
        try:
            with Image.open(path) as chart:
                strip=chart.crop((0,int(chart.height*.78),chart.width,chart.height))
                enlarged=strip.resize((strip.width*3,strip.height*3),Image.Resampling.LANCZOS)
                enlarged.save(axis_path);strip.close();enlarged.close()
            axis_sha=hashlib.sha256(axis_path.read_bytes()).hexdigest()
            horizontal_axis=_recognize_image(axis_path,axis_sha,numeric_language,force=force)
        finally:axis_path.unlink(missing_ok=True)
        context=' '.join([base['text'],numeric['text'],axis_result['text'],horizontal_axis['text']]);compact=re.sub(r'\s+','',context)
        unit='byte' if '字节' in compact or re.search(r'bytes?',context,re.I) else 'ms' if re.search(r'\bms\b|毫秒',context,re.I) else 'not_extracted'
        parameters={}
        for parameter in ('q','n'):
            match=re.search(parameter+r'\s*=\s*(\d+)',context,re.I)
            if match:parameters[parameter]=int(match[1])
        for observation in observations:observation.update(unit=unit,parameters=parameters,axis_evidence=context)
        return {**base,'text':base['text']+'\n[旋转原图文字观察]\n'+numeric['text']+('\n[轴标签转录候选]\n'+axis_result['text'] if axis_result is not numeric else ''),'chart_observations':observations,
            'visual_variants':[{'rotation':0,'crop':'bottom_22_percent','scale':3,'language':numeric_language,'result':horizontal_axis},{'rotation':270,'contrast_threshold':140,'language':numeric_language,'result':numeric},{'rotation':270,'contrast_threshold':140,'language':language,'result':axis_result}],
            'issues':list(dict.fromkeys(base.get('issues',[])+([] if len(observations)==len(origin['chart_geometry']['bars']) and all(o['geometry_consistent'] for o in observations) else ['chart_labels_require_original_review'])))}
    finally:target.unlink(missing_ok=True)


_COMMIT_LOCKS={}
_COMMIT_LOCK_GUARD=threading.Lock()
def commit_lock(file_id):
    with _COMMIT_LOCK_GUARD:return _COMMIT_LOCKS.setdefault(file_id,threading.RLock())

def finalize_batch(file_id):
    with commit_lock(file_id):
        original=db.one('SELECT extension FROM files WHERE id=?',(file_id,))
        if original and original['extension']=='.pdf':clean_pdf_ocr_margins(file_id)
        from .reference_knowledge import sync_document
        sync_document(file_id)


def run_batch(task,pages,language=None,force=False,*,on_result=None,scope='ocr'):
    """Shared page pipeline for imports and explicit batches; caller finalizes once."""
    from .ai_runtime.work_plan import run as cooperate
    operations={};inputs={};originals={}
    for page in pages:
        file=db.one('SELECT f.* FROM files f JOIN pages p ON p.file_id=f.id WHERE p.id=?',(page['id'],))
        if not file:raise ValueError('OCR页面不存在')
        originals[file['id']]=file['sha256']
        def invoke(page=page):
            try:
                if task:
                    from .task_agents import call
                    return call(task,'ocr:'+page['id'],'识别页面',lambda:page_ocr(page['id'],language,force=force,defer_sync=True),execution='local_worker')
                return page_ocr(page['id'],language,force=force,defer_sync=True)
            except (InterruptedError,TimeoutError):raise
            except Exception as error:
                from .task_scheduling import WorkUnitYield
                if isinstance(error,WorkUnitYield):raise
                return {'page_id':page['id'],'error':str(error)[:300],'diagnostic':{'ocr_state':'failed','errors':[str(error)[:400]]}}
        operations[page['id']]=invoke
        inputs[page['id']]={'file_id':file['id'],'sha256':file['sha256'],'page_id':page['id'],'language':language,'force':force,'runtime':recognition_runtime(language or recognition_language(file))['fingerprint']}
    def guard():
        for identity,sha in originals.items():
            live=db.one('SELECT sha256,active FROM files WHERE id=?',(identity,))
            if not live or not live['active'] or live['sha256']!=sha:raise ValueError('OCR原件已变化，未采用旧结果')
    if task:return cooperate(task,scope,'ocr',operations,inputs=inputs,guard=guard,on_result=on_result,replay=False)
    result={}
    for name,operation in operations.items():
        guard();value=operation();result[name]=value
        if on_result:on_result(name,value)
    return result
