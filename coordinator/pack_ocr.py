"""Explicit manual OCR jobs and pinned derived text. Original PDF bytes stay untouched.

Tesseract is optional and never installed or invoked during ordinary PDF viewing.
"""
import hashlib,os,re,shutil,struct,subprocess,tempfile,time,uuid,zlib
from pathlib import Path
from .files import atomic_json,digest,no_links,publish_bytes,read_json,source_path,within
from .pack_catalog import CatalogError,_now,_uuid
from . import pdf_engine

SCHEMA='factory-manual-pdf-ocr-v1'
_SESSION=str(uuid.uuid4())

def find_tesseract():
    candidates=[shutil.which('tesseract')]
    for root in (os.environ.get('ProgramFiles'),os.environ.get('ProgramFiles(x86)'),os.environ.get('LOCALAPPDATA')):
        if root:
            candidates.append(str(Path(root)/'Tesseract-OCR/tesseract.exe'))
            candidates.append(str(Path(root)/'Programs/Tesseract-OCR/tesseract.exe'))
    for candidate in candidates:
        if not candidate:continue
        try:
            path=no_links(candidate)
            if path.is_file():return path
        except (OSError,ValueError):pass
    return None

def capabilities():
    engine=find_tesseract()
    return dict(available=engine is not None and pdf_engine.available(),engine='TESSERACT' if engine else None,
                engine_path=str(engine) if engine else None,renderer=pdf_engine.available(),automatic_ocr=False,
                status='ENGINE_FOUND_NOT_QUALIFIED' if engine else 'ENGINE_UNAVAILABLE')

def _check(cancel):
    if cancel and cancel():raise InterruptedError('OCR_CANCELLED')

def _png(value):
    if value.get('format')!='BGRX':raise CatalogError('OCR_RENDER_FORMAT_UNSUPPORTED')
    width,height,stride=value['width'],value['height'],value['stride'];pixels=value['pixels']
    if type(width) is not int or type(height) is not int or width<=0 or height<=0 or width*height>pdf_engine.MAX_RENDER_PIXELS or stride<width*4 or len(pixels)<stride*height:raise CatalogError('OCR_RASTER_INVALID')
    rows=[]
    for y in range(height):
        scan=pixels[y*stride:y*stride+width*4];rgb=bytearray(width*3)
        rgb[0::3]=scan[2::4];rgb[1::3]=scan[1::4];rgb[2::3]=scan[0::4];rows.append(b'\0'+rgb)
    def chunk(kind,data):return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data)&0xffffffff)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',width,height,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b''.join(rows),6))+chunk(b'IEND',b'')

def _recognize(engine,image,language,cancel):
    """No shell, hidden Windows child, cancellation checked while waiting."""
    output=image.with_suffix('');stderr=image.with_suffix('.stderr');stdout=image.with_suffix('.stdout')
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0
    with stderr.open('wb') as errors,stdout.open('wb') as messages:
        process=subprocess.Popen([str(engine),str(image),str(output),'-l',language,'--psm','3'],stdout=messages,stderr=errors,creationflags=flags)
        started=time.monotonic()
        try:
            while True:
                _check(cancel)
                if time.monotonic()-started>180:raise TimeoutError('Tesseract: превышено время распознавания страницы (180 с).')
                try:code=process.wait(timeout=.2);break
                except subprocess.TimeoutExpired:continue
        except BaseException:
            process.kill();process.wait(timeout=10);raise
    if code:
        detail=stderr.read_bytes()[:8192].decode('utf-8',errors='replace').strip()
        raise CatalogError('Tesseract: '+(detail or f'ошибка запуска {code}'))
    text=output.with_suffix('.txt')
    if not text.is_file():raise CatalogError('Tesseract не создал текст страницы.')
    if text.stat().st_size>16*1024**2:raise CatalogError('OCR_TEXT_LIMIT')
    return text.read_text(encoding='utf-8-sig')

def _folder(documents,job_id):
    _uuid(job_id)
    with documents.catalog._connection():pass
    return within(documents.root,'Documents/OCR/'+job_id)

def get_job(documents,job_id):
    folder=_folder(documents,job_id);job=read_json(within(folder,'job.json'),4*1024**2)
    if not isinstance(job,dict) or job.get('schema')!=SCHEMA or job.get('job_id')!=job_id or job.get('library_id')!=documents.catalog.library_id:raise CatalogError('OCR_JOB_CONTEXT_INVALID')
    _uuid(job['revision_id'])
    if job.get('status') in ('QUEUED','RUNNING') and job.get('owner_session')!=_SESSION:
        job.update(recorded_status=job['status'],status='STATE_UNCONFIRMED',message='Это задание создано другим сеансом. Его текущее состояние не подтверждено; автоматическое продолжение не запускалось.')
    return job

def list_jobs(documents,revision_id=None):
    if revision_id is not None:_uuid(revision_id)
    with documents.catalog._connection():pass
    folder=within(documents.root,'Documents/OCR')
    if not folder.exists():return []
    result=[]
    for entry in folder.iterdir():
        try:_uuid(entry.name)
        except ValueError:continue
        job=get_job(documents,entry.name)
        if revision_id is None or job['revision_id']==revision_id:result.append(job)
    return sorted(result,key=lambda job:job['created_at'],reverse=True)

def read_result(documents,job_id,*,expected_job_sha256=None):
    if expected_job_sha256 is not None and digest(within(_folder(documents,job_id),'job.json'))!=expected_job_sha256:raise CatalogError('OCR_JOB_CHANGED')
    job=get_job(documents,job_id);ref=job.get('result_reference')
    revision=documents.get_revision(job['revision_id']);documents.resolve_revision(job['revision_id'])
    if revision['sha256']!=job['source_sha256']:raise CatalogError('OCR_SOURCE_PIN_CHANGED')
    if not ref:
        pages=[]
        for member in job.get('page_references',[]):
            expected=f"Documents/OCR/{job_id}/Pages/{member['page_index']+1:06d}.txt"
            if member.get('path')!=expected:raise CatalogError('OCR_PAGE_REFERENCE_INVALID')
            path=within(documents.root,expected)
            if path.stat().st_size!=member['bytes'] or digest(path)!=member['sha256']:raise CatalogError('OCR_PAGE_CHANGED')
            pages.append(dict(page_index=member['page_index'],page_number=member['page_index']+1,text=path.read_text(encoding='utf-8')))
        if not pages:raise CatalogError('OCR_RESULT_NOT_AVAILABLE')
        return dict(schema='factory-derived-ocr-text-v1',job_id=job_id,revision_id=job['revision_id'],source_sha256=job['source_sha256'],status=job['status'],language=job['language'],engine=job['engine'],pages=pages,derivation='EXPLICIT_TESSERACT_OCR',source_integrity='VERIFIED_SOURCE_NOW')
    expected='Documents/OCR/'+job_id+'/result.json'
    if ref.get('path')!=expected:raise CatalogError('OCR_RESULT_PATH_INVALID')
    path=within(documents.root,expected)
    if path.stat().st_size!=ref['bytes'] or digest(path)!=ref['sha256']:raise CatalogError('OCR_RESULT_CHANGED')
    result=read_json(path,64*1024**2)
    if result.get('schema')!='factory-derived-ocr-text-v1' or result.get('job_id')!=job_id or result.get('revision_id')!=job['revision_id'] or result.get('source_sha256')!=job['source_sha256']:raise CatalogError('OCR_RESULT_CONTEXT_INVALID')
    for page in result.get('pages',[]):
        if type(page.get('page_index')) is not int or not 0<=page['page_index']<(revision.get('page_count') or 0) or page.get('page_number')!=page['page_index']+1 or not isinstance(page.get('text'),str):raise CatalogError('OCR_RESULT_PAGE_INVALID')
        if hashlib.sha256(page['text'].encode('utf-8')).hexdigest()!=page.get('text_sha256'):raise CatalogError('OCR_RESULT_TEXT_CHANGED')
    return result

def run_ocr(documents,revision_id,pages=None,language='eng',cancel=None,progress=None):
    """Only call after explicit user confirmation. Return durable truthful status.

    ``pages`` are zero-based; None explicitly requests the complete PDF. Page text
    remains a derived sidecar and does not change document primaries or indexes.
    """
    if not isinstance(language,str) or re.fullmatch(r'[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*',language) is None:raise CatalogError('OCR_LANGUAGE_INVALID')
    if pages is not None:
        pages=list(pages)
        if any(type(page) is not int for page in pages):raise CatalogError('OCR_PAGES_INVALID')
        pages=list(dict.fromkeys(pages))
    revision=documents.get_revision(revision_id);source=documents.resolve_revision(revision_id)
    job_id=str(uuid.uuid4());folder=_folder(documents,job_id);folder.mkdir(parents=True,exist_ok=False)
    job=dict(schema=SCHEMA,job_id=job_id,library_id=documents.catalog.library_id,revision_id=revision_id,
             document_id=revision['document_id'],source_sha256=revision['sha256'],created_at=_now(),finished_at=None,
             status='QUEUED',owner_session=_SESSION,requested_pages=pages,language=language,page_references=[],completed_pages=0,message='OCR запрошен пользователем.',engine=None)
    def save():atomic_json(within(folder,'job.json'),job)
    def notify():
        save()
        if progress:progress(dict(job))
    values=[];notify()
    try:
        _check(cancel);engine=find_tesseract()
        if engine is None:
            job.update(status='ENGINE_UNAVAILABLE',message='Tesseract OCR не найден. Движок не установлен автоматически; PDF сохранён без изменений.');return job
        job['engine']=dict(name='TESSERACT',path=str(engine))
        if not pdf_engine.available():
            job.update(status='RENDERER_UNAVAILABLE',message='Для OCR недоступен PDFium. PDF сохранён без изменений.');return job
        info=pdf_engine.pdf_info(source);selected=list(range(info['page_count'])) if pages is None else pages
        if not selected or any(not 0<=page<info['page_count'] for page in selected):raise CatalogError('OCR_PAGE_OUT_OF_RANGE')
        job.update(status='RUNNING',selected_pages=selected,total_pages=len(selected),started_at=_now(),message='Распознавание страниц отдельным процессом Tesseract.');notify()
        with tempfile.TemporaryDirectory(prefix='.render-',dir=folder) as temporary:
            for page in selected:
                _check(cancel);source=documents.resolve_revision(revision_id)
                value=pdf_engine.render_page(source,page,scale=2.0);image=Path(temporary)/f'page-{page+1:06d}.png';image.write_bytes(_png(value))
                text=_recognize(engine,image,language,cancel);_check(cancel)
                values.append(dict(page_index=page,page_number=page+1,text=text,text_sha256=hashlib.sha256(text.encode('utf-8')).hexdigest()))
                page_text=text.encode('utf-8');page_path=within(folder,f'Pages/{page+1:06d}.txt');publish_bytes(page_path,page_text,immutable=True)
                job['page_references'].append(dict(page_index=page,path=page_path.relative_to(source_path(documents.root)).as_posix(),sha256=hashlib.sha256(page_text).hexdigest(),bytes=len(page_text)))
                job.update(completed_pages=len(values),message=f'Распознано {len(values)} из {len(selected)} страниц.');notify()
        _check(cancel);documents.resolve_revision(revision_id)
        job.update(status='COMPLETED' if any(page['text'].strip() for page in values) else 'COMPLETED_NO_TEXT',message='OCR завершён. Производный текст сохранён отдельно; оригинальный PDF не изменён.')
    except InterruptedError:job.update(status='CANCELLED',message='OCR отменён. Оригинальный PDF не изменён.')
    except Exception as error:job.update(status='FAILED',message='OCR не выполнен: '+str(error))
    finally:
        if values:
            result=dict(schema='factory-derived-ocr-text-v1',job_id=job_id,revision_id=revision_id,source_sha256=revision['sha256'],
                        status=job['status'],language=language,engine=job['engine'],pages=values,derivation='EXPLICIT_TESSERACT_OCR',original_pdf_write_requested=False,source_integrity='VERIFIED_AT_COMPLETION' if job['status'] in ('COMPLETED','COMPLETED_NO_TEXT') else 'NOT_REVALIDATED_AT_COMPLETION')
            target=within(folder,'result.json');atomic_json(target,result,immutable=True)
            job['result_reference']=dict(path=target.relative_to(source_path(documents.root)).as_posix(),sha256=digest(target),bytes=target.stat().st_size)
        job['finished_at']=_now();notify()
    return job
