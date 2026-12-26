"""Managed immutable PDF bytes and independent logical-document revisions.

Only explicit imports copy bytes. Link/primary operations are metadata-only;
OCR is never run. Header verification is not a claim of PDF readability.
"""
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import tempfile
import uuid

from .files import digest, no_links, within
from .pack_catalog import Catalog, CatalogError, IdentityConflict, NotFound, _name, _now, _uuid
from . import pdf_engine

MAX_PDF_BYTES=1024**3
_TABLES=[
 'CREATE TABLE IF NOT EXISTS doc_schema (version INTEGER PRIMARY KEY)',
 'CREATE TABLE IF NOT EXISTS doc_documents (document_id TEXT PRIMARY KEY,display_name TEXT NOT NULL,created_at TEXT NOT NULL)',
 '''CREATE TABLE IF NOT EXISTS doc_blobs (sha256 TEXT PRIMARY KEY,relative_path TEXT NOT NULL UNIQUE,
 size_bytes INTEGER NOT NULL,page_count INTEGER,pdf_validation TEXT NOT NULL)''',
 '''CREATE TABLE IF NOT EXISTS doc_revisions (revision_id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES doc_documents(document_id),
 sha256 TEXT NOT NULL REFERENCES doc_blobs(sha256),source_name TEXT NOT NULL,origin_path TEXT NOT NULL,
 created_at TEXT NOT NULL,UNIQUE(document_id,sha256))''',
 '''CREATE TABLE IF NOT EXISTS doc_links (project_pack_id TEXT NOT NULL REFERENCES projects(project_pack_id),
 document_id TEXT NOT NULL REFERENCES doc_documents(document_id),primary_revision_id TEXT REFERENCES doc_revisions(revision_id),
 PRIMARY KEY(project_pack_id,document_id))''',
 '''CREATE TABLE IF NOT EXISTS doc_index_refs (index_id TEXT NOT NULL,revision_id TEXT NOT NULL REFERENCES doc_revisions(revision_id),
 PRIMARY KEY(index_id,revision_id))''',
]
_SYSTEM_TABLES=[
 'CREATE TABLE IF NOT EXISTS doc_system_schema (version INTEGER PRIMARY KEY)',
 '''CREATE TABLE IF NOT EXISTS doc_system_links (system_id TEXT NOT NULL REFERENCES systems(system_id) ON DELETE CASCADE,
 document_id TEXT NOT NULL REFERENCES doc_documents(document_id),primary_revision_id TEXT REFERENCES doc_revisions(revision_id),
 PRIMARY KEY(system_id,document_id))''',
]


def _owner(project_id=None,system_id=None):
    if (project_id is None)==(system_id is None):raise CatalogError('DOCUMENT_EXACT_OWNER_REQUIRED')
    return ('systems','system_id','doc_system_links',_uuid(system_id)) if system_id is not None else ('projects','project_pack_id','doc_links',_uuid(project_id))


def _qt_available():
    try:return importlib.util.find_spec('PySide6.QtPdf') is not None
    except (ImportError,ValueError):return False


def _pdf_info(path):
    if pdf_engine.available():
        info=pdf_engine.pdf_info(path)
        return info['page_count'],info['pdf_validation']
    if not _qt_available():return None,'HEADER_ONLY'
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtPdf import QPdfDocument
    if QCoreApplication.instance() is None:return None,'HEADER_ONLY_NO_QT_APPLICATION'
    document=QPdfDocument(None)
    try:
        error=document.load(str(path))
        if error!=QPdfDocument.Error.None_:raise CatalogError('DOCUMENT_PDF_UNREADABLE: '+str(error))
        return document.pageCount(),'QTPDF_READABLE'
    finally:document.close()


class Documents:
    def __init__(self,root):
        self.catalog=root if isinstance(root,Catalog) else Catalog(root)
        self.root=self.catalog.root
        with self.catalog._connection() as db:self._ready=self._schema_ready(db)

    @staticmethod
    def _schema_ready(db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='doc_schema'").fetchone() is None:return False
        if [row[0] for row in db.execute('SELECT version FROM doc_schema')]!=[1]:raise CatalogError('DOCUMENT_SCHEMA_UNSUPPORTED')
        return True

    def _ensure_schema(self):
        with self.catalog._connection() as db:
            if self._schema_ready(db):return
        with self.catalog._connection(True) as db:
            for statement in _TABLES:db.execute(statement)
            versions=[row[0] for row in db.execute('SELECT version FROM doc_schema')]
            if not versions:db.execute('INSERT INTO doc_schema VALUES (1)')
            elif versions!=[1]:raise CatalogError('DOCUMENT_SCHEMA_UNSUPPORTED')
        self._ready=True

    @staticmethod
    def _system_schema_ready(db):
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='doc_system_schema'").fetchone()
        if exists is None:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='doc_system_links'").fetchone():raise CatalogError('DOCUMENT_SYSTEM_FOREIGN_SCHEMA')
            return False
        if [row[0] for row in db.execute('SELECT version FROM doc_system_schema')]!=[1]:raise CatalogError('DOCUMENT_SYSTEM_SCHEMA_UNSUPPORTED')
        return True

    def _ensure_system_schema(self):
        self._ensure_schema()
        with self.catalog._connection() as db:
            if self._system_schema_ready(db):return
        with self.catalog._connection(True) as db:
            for statement in _SYSTEM_TABLES:db.execute(statement)
            if not db.execute('SELECT 1 FROM doc_system_schema').fetchone():db.execute('INSERT INTO doc_system_schema VALUES (1)')

    def repair(self):
        """Explicitly restore owned quarantine state; never called by pure reads."""
        self._ensure_schema()
        with self.catalog._connection(True) as db:
            # Only explicit repair restores referenced bytes from quarantine.
            # Unreferenced quarantine remains available for manual diagnosis.
            for blob in db.execute('SELECT sha256,relative_path FROM doc_blobs'):
                tomb=within(self.root,'Documents/.trash/'+blob['sha256']+'.pdf')
                target=self._blob_path(blob['sha256'],blob['relative_path'])
                if not target.exists() and tomb.is_file():
                    if digest(tomb)!=blob['sha256']:raise CatalogError('DOCUMENT_QUARANTINE_INTEGRITY')
                    os.rename(tomb,target)

        return dict(status='REPAIRED')

    @staticmethod
    def capabilities():
        from .pack_ocr import capabilities
        ocr=capabilities()
        return dict(qt_pdf=_qt_available(),pdfium=pdf_engine.available(),ocr=ocr['available'],ocr_status=ocr['status'],ocr_engine=ocr['engine'],ocr_engine_path=ocr['engine_path'],automatic_ocr=False)

    def _blob_path(self,sha,relative):
        if not isinstance(sha,str) or re.fullmatch('[0-9a-f]{64}',sha) is None:
            raise CatalogError('DOCUMENT_SHA_INVALID')
        expected='Documents/objects/'+sha[:2]+'/'+sha+'.pdf'
        if relative!=expected:raise CatalogError('DOCUMENT_BLOB_PATH_INVALID')
        return within(self.root,relative)

    @staticmethod
    def _revision(db,rid):
        row=db.execute('''SELECT r.*,b.relative_path,b.size_bytes,b.page_count,b.pdf_validation
                          FROM doc_revisions r JOIN doc_blobs b USING(sha256) WHERE revision_id=?''',(rid,)).fetchone()
        if row is None:raise NotFound('DOCUMENT_REVISION_NOT_FOUND')
        value=dict(row);readable=value['pdf_validation']=='QTPDF_READABLE';parsed=value['pdf_validation']=='PDFIUM_PARSEABLE'
        value.update(verification_scope='BYTE_SHA256_AND_PDFIUM_PARSE' if parsed else
                     'BYTE_SHA256_AND_QTPDF_READABILITY' if readable else 'BYTE_SHA256_AND_PDF_HEADER',
                     pdf_readability='PARSEABLE' if parsed else 'READABLE' if readable else 'UNKNOWN')
        return value

    def _check_blob(self,revision):
        path=self._blob_path(revision['sha256'],revision['relative_path'])
        if not path.is_file() or path.stat().st_size!=revision['size_bytes'] or digest(path)!=revision['sha256']:
            raise CatalogError('DOCUMENT_BYTES_MISSING_OR_CHANGED')
        return path

    def _cleanup_unregistered(self,sha,relative):
        with self.catalog._connection(True) as db:
            if db.execute('SELECT 1 FROM doc_blobs WHERE sha256=?',(sha,)).fetchone() is None:
                path=self._blob_path(sha,relative)
                if path.is_file() and digest(path)==sha:path.unlink()

    def import_pdf(self,source,display_name=None,document_id=None,project_ids=(),system_ids=()):
        self._ensure_schema()
        source=no_links(source)
        if not source.is_file():raise CatalogError('DOCUMENT_SOURCE_MISSING')
        name=_name(source.stem if display_name is None else display_name)
        if document_id is not None:_uuid(document_id)
        if not isinstance(project_ids,(list,tuple,set)):raise CatalogError('DOCUMENT_PROJECTS_REQUIRED')
        projects=sorted({_uuid(pid) for pid in project_ids})
        if not isinstance(system_ids,(list,tuple,set)):raise CatalogError('DOCUMENT_SYSTEMS_REQUIRED')
        systems=sorted({_uuid(sid) for sid in system_ids})
        if systems:self._ensure_system_schema()
        # Validate root and links before even creating a staging directory.
        with self.catalog._connection() as db:
            for pid in projects:self.catalog._required(db,'projects','project_pack_id',pid)
            for sid in systems:self.catalog._required(db,'systems','system_id',sid)
            if document_id is not None:self.catalog._required(db,'doc_documents','document_id',document_id)
        before=source.stat()
        if not 0<before.st_size<=MAX_PDF_BYTES:raise CatalogError('DOCUMENT_SIZE_LIMIT')
        staging=within(self.root,'Documents/.staging');staging.mkdir(parents=True,exist_ok=True)
        fd,temporary=tempfile.mkstemp(prefix='pdf-',suffix='.part',dir=staging)
        sha=relative=None;published=False
        try:
            hasher=hashlib.sha256();size=0;header=b''
            with os.fdopen(fd,'wb') as output,source.open('rb') as stream:
                while True:
                    chunk=stream.read(1024*1024)
                    if not chunk:break
                    if not header:header=chunk[:1024]
                    size+=len(chunk)
                    if size>MAX_PDF_BYTES:raise CatalogError('DOCUMENT_SIZE_LIMIT')
                    hasher.update(chunk);output.write(chunk)
                output.flush();os.fsync(output.fileno())
            after=source.stat()
            if ((before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_ino)
                    !=(after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_ino)):
                raise CatalogError('DOCUMENT_SOURCE_CHANGED_DURING_COPY')
            if b'%PDF-' not in header:raise CatalogError('DOCUMENT_PDF_HEADER_MISSING')
            sha=hasher.hexdigest()
            if digest(temporary)!=sha:raise CatalogError('DOCUMENT_STAGING_INTEGRITY')
            pages,validation=_pdf_info(temporary)
            relative='Documents/objects/'+sha[:2]+'/'+sha+'.pdf';target=self._blob_path(sha,relative)
            with self.catalog._connection(True) as db:
                for pid in projects:self.catalog._required(db,'projects','project_pack_id',pid)
                for sid in systems:self.catalog._required(db,'systems','system_id',sid)
                did=document_id or str(uuid.uuid4())
                if document_id is None:
                    db.execute('INSERT INTO doc_documents VALUES (?,?,?)',(did,name,_now()))
                else:self.catalog._required(db,'doc_documents','document_id',did)
                blob=db.execute('SELECT * FROM doc_blobs WHERE sha256=?',(sha,)).fetchone()
                if blob is not None:self._check_blob(dict(blob))
                else:db.execute('INSERT INTO doc_blobs VALUES (?,?,?,?,?)',(sha,relative,size,pages,validation))
                prior=db.execute('SELECT revision_id FROM doc_revisions WHERE document_id=? AND sha256=?',(did,sha)).fetchone()
                if prior is None:
                    rid=str(uuid.uuid4())
                    db.execute('INSERT INTO doc_revisions VALUES (?,?,?,?,?,?)',(rid,did,sha,source.name,str(source),_now()))
                    self.catalog._audit(db,'IMPORT_PDF_REVISION',rid,dict(document_id=did,sha256=sha,source_name=source.name))
                else:rid=prior[0]
                for pid in projects:
                    added=db.execute('INSERT OR IGNORE INTO doc_links VALUES (?,?,NULL)',(pid,did)).rowcount
                    if added:self.catalog._audit(db,'ATTACH_DOCUMENT',did,dict(project_pack_id=pid))
                for sid in systems:
                    added=db.execute('INSERT OR IGNORE INTO doc_system_links VALUES (?,?,NULL)',(sid,did)).rowcount
                    if added:self.catalog._audit(db,'ATTACH_SYSTEM_DOCUMENT',did,dict(system_id=sid))
                target.parent.mkdir(parents=True,exist_ok=True);no_links(target)
                if target.exists():
                    if target.stat().st_size!=size or digest(target)!=sha:raise CatalogError('DOCUMENT_IMMUTABLE_CONTENT_CONFLICT')
                else:
                    os.link(temporary,target);published=True
                result=self._revision(db,rid)
            return result
        except BaseException:
            if published:self._cleanup_unregistered(sha,relative)
            raise
        finally:Path(temporary).unlink(missing_ok=True)

    def get_category(self,document_id):
        from .document_preferences import get_category
        return get_category(self.catalog,document_id)

    def set_category(self,document_id,category,subcategory=''):
        from .document_preferences import set_category
        return set_category(self.catalog,document_id,category,subcategory)

    def get_primary_document(self,project_id=None,category='OTHER',subcategory='',*,system_id=None):
        from .document_preferences import get_primary_document
        return get_primary_document(self.catalog,project_id,category,subcategory,system_id=system_id)

    def set_primary_document(self,project_id=None,document_id=None,category=None,subcategory=None,*,system_id=None):
        from .document_preferences import set_primary_document
        return set_primary_document(self.catalog,project_id,document_id,category,subcategory,system_id=system_id)

    def index_attention(self,project_id=None,*,system_id=None):
        from .document_preferences import index_attention
        return index_attention(self.catalog,project_id,system_id=system_id)

    def list_documents(self,project_id=None,*,system_id=None):
        scope=_owner(project_id,system_id) if project_id is not None or system_id is not None else None
        with self.catalog._connection() as db:
            if scope:self.catalog._required(db,scope[0],scope[1],scope[3])
            if not self._schema_ready(db):return []
            if system_id is not None and not self._system_schema_ready(db):return []
            where=f' WHERE d.document_id IN (SELECT document_id FROM {scope[2]} WHERE {scope[1]}=?)' if scope else ''
            rows=db.execute('SELECT d.* FROM doc_documents d'+where+' ORDER BY created_at,document_id',
                            (scope[3],) if scope else ()).fetchall()
            result=[]
            for row in rows:
                item=dict(row)
                count=db.execute('SELECT COUNT(*),COALESCE(SUM(b.size_bytes),0) FROM doc_revisions r JOIN doc_blobs b USING(sha256) WHERE document_id=?',(row['document_id'],)).fetchone()
                item.update(revision_count=count[0],size_bytes=count[1]);result.append(item)
            return result

    def list_revisions(self,document_id):
        with self.catalog._connection() as db:
            if not self._schema_ready(db):raise NotFound('DOCUMENT_NOT_FOUND')
            self.catalog._required(db,'doc_documents','document_id',_uuid(document_id))
            return [self._revision(db,row[0]) for row in db.execute('SELECT revision_id FROM doc_revisions WHERE document_id=? ORDER BY created_at,revision_id',(document_id,)).fetchall()]

    def get_revision(self,revision_id):
        with self.catalog._connection() as db:
            if not self._schema_ready(db):raise NotFound('DOCUMENT_REVISION_NOT_FOUND')
            return self._revision(db,_uuid(revision_id))

    def resolve_revision(self,revision_id):
        with self.catalog._connection() as db:
            if not self._schema_ready(db):raise NotFound('DOCUMENT_REVISION_NOT_FOUND')
            return self._check_blob(self._revision(db,_uuid(revision_id)))

    def attach(self,project_id=None,document_id=None,*,system_id=None):
        entity,key,table,owner=_owner(project_id,system_id);_uuid(document_id)
        self._ensure_system_schema() if system_id is not None else self._ensure_schema()
        with self.catalog._connection(True) as db:
            self.catalog._required(db,entity,key,owner)
            self.catalog._required(db,'doc_documents','document_id',document_id)
            if db.execute(f'INSERT OR IGNORE INTO {table} VALUES (?,?,NULL)',(owner,document_id)).rowcount:
                self.catalog._audit(db,'ATTACH_SYSTEM_DOCUMENT' if system_id is not None else 'ATTACH_DOCUMENT',document_id,{key:owner})

    def detach(self,project_id=None,document_id=None,*,system_id=None):
        entity,key,table,owner=_owner(project_id,system_id);_uuid(document_id)
        self._ensure_system_schema() if system_id is not None else self._ensure_schema()
        with self.catalog._connection(True) as db:
            self.catalog._required(db,entity,key,owner)
            self.catalog._required(db,'doc_documents','document_id',document_id)
            from .document_preferences import clear_detached_primary
            clear_detached_primary(db,project_id,document_id,system_id=system_id)
            if db.execute(f'DELETE FROM {table} WHERE {key}=? AND document_id=?',(owner,document_id)).rowcount:
                self.catalog._audit(db,'DETACH_SYSTEM_DOCUMENT' if system_id is not None else 'DETACH_DOCUMENT',document_id,{key:owner})

    def list_links(self,document_id):
        with self.catalog._connection() as db:
            if not self._schema_ready(db):return []
            self.catalog._required(db,'doc_documents','document_id',_uuid(document_id))
            return [dict(row) for row in db.execute('SELECT * FROM doc_links WHERE document_id=? ORDER BY project_pack_id',(document_id,))]

    def list_system_links(self,document_id):
        _uuid(document_id)
        with self.catalog._connection() as db:
            if not self._schema_ready(db):return []
            self.catalog._required(db,'doc_documents','document_id',document_id)
            if not self._system_schema_ready(db):return []
            return [dict(row) for row in db.execute('SELECT * FROM doc_system_links WHERE document_id=? ORDER BY system_id',(document_id,))]

    def set_primary_revision(self,project_id=None,document_id=None,revision_id=None,*,system_id=None):
        entity,key,table,owner=_owner(project_id,system_id);_uuid(document_id);_uuid(revision_id)
        self._ensure_system_schema() if system_id is not None else self._ensure_schema()
        with self.catalog._connection(True) as db:
            revision=self._revision(db,revision_id)
            if revision['document_id']!=document_id:raise IdentityConflict('DOCUMENT_FOREIGN_PRIMARY_REVISION')
            self._check_blob(revision)
            if not db.execute(f'UPDATE {table} SET primary_revision_id=? WHERE {key}=? AND document_id=?',(revision_id,owner,document_id)).rowcount:
                raise CatalogError('DOCUMENT_SYSTEM_LINK_REQUIRED' if system_id is not None else 'DOCUMENT_PROJECT_LINK_REQUIRED')
            self.catalog._audit(db,'SET_PRIMARY_SYSTEM_PDF_REVISION' if system_id is not None else 'SET_PRIMARY_PDF_REVISION',document_id,{key:owner,'revision_id':revision_id})

    def protect_index_revision(self,index_id,revision_id):
        self._ensure_schema()
        _uuid(index_id);_uuid(revision_id)
        with self.catalog._connection(True) as db:
            self._check_blob(self._revision(db,revision_id))
            if db.execute('INSERT OR IGNORE INTO doc_index_refs VALUES (?,?)',(index_id,revision_id)).rowcount:
                self.catalog._audit(db,'PROTECT_PDF_INDEX_SOURCE',revision_id,dict(index_id=index_id))

    def release_index_revision(self,index_id,revision_id):
        self._ensure_schema()
        _uuid(index_id);_uuid(revision_id)
        with self.catalog._connection(True) as db:
            if db.execute('DELETE FROM doc_index_refs WHERE index_id=? AND revision_id=?',(index_id,revision_id)).rowcount:
                self.catalog._audit(db,'RELEASE_PDF_INDEX_SOURCE',revision_id,dict(index_id=index_id))

    def delete_revision(self,revision_id,confirm=False):
        self._ensure_schema()
        _uuid(revision_id)
        if confirm is not True:raise CatalogError('DOCUMENT_DELETE_CONFIRMATION_REQUIRED')
        quarantine=original=None;committed=False;deleted=False
        try:
            with self.catalog._connection(True) as db:
                revision=self._revision(db,revision_id);sha=revision['sha256']
                references=db.execute('''SELECT 1 FROM doc_revisions r WHERE r.sha256=? AND
                    (EXISTS(SELECT 1 FROM doc_links l WHERE l.document_id=r.document_id)
                     OR EXISTS(SELECT 1 FROM doc_index_refs i WHERE i.revision_id=r.revision_id)) LIMIT 1''',(sha,)).fetchone()
                if references is not None:raise CatalogError('DOCUMENT_DELETE_PROTECTED_BY_REFERENCE')
                if self._system_schema_ready(db) and db.execute('''SELECT 1 FROM doc_revisions r JOIN doc_system_links l USING(document_id) WHERE r.sha256=? LIMIT 1''',(sha,)).fetchone():
                    raise CatalogError('DOCUMENT_DELETE_PROTECTED_BY_REFERENCE')
                shared=db.execute('SELECT COUNT(*) FROM doc_revisions WHERE sha256=?',(sha,)).fetchone()[0]>1
                original=self._check_blob(revision)
                if not shared:
                    quarantine=within(self.root,'Documents/.trash/'+sha+'.pdf')
                    quarantine.parent.mkdir(parents=True,exist_ok=True)
                    if quarantine.exists():raise CatalogError('DOCUMENT_PENDING_DELETE_EXISTS')
                    os.rename(original,quarantine);deleted=True
                db.execute('DELETE FROM doc_revisions WHERE revision_id=?',(revision_id,))
                if not shared:db.execute('DELETE FROM doc_blobs WHERE sha256=?',(sha,))
                self.catalog._audit(db,'DELETE_PDF_REVISION',revision_id,dict(document_id=revision['document_id'],sha256=sha,bytes_deleted=deleted))
            committed=True
        finally:
            if quarantine is not None and quarantine.exists():
                if committed:quarantine.unlink()
                elif original is not None and not original.exists():os.rename(quarantine,original)
        return dict(revision_id=revision_id,bytes_deleted=deleted)

    def extract_text(self,revision_id,pages=None):
        path=self.resolve_revision(revision_id)
        result=dict(revision_id=revision_id,status='UNAVAILABLE_QTPDF',pages=[],ocr_status='NOT_REQUESTED')
        if pdf_engine.available():
            text=pdf_engine.extract_pages(path,pages)
            return {**result,'status':'EXTRACTED' if any(p['text'].strip() for p in text) else 'NO_EMBEDDED_TEXT',
                    'pages':text,'engine':'PDFIUM'}
        if not _qt_available():return result
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtPdf import QPdfDocument
        if QCoreApplication.instance() is None:return {**result,'status':'UNAVAILABLE_QT_APPLICATION'}
        document=QPdfDocument(None)
        try:
            error=document.load(str(path))
            if error!=QPdfDocument.Error.None_:return {**result,'status':'PDF_UNREADABLE'}
            selected=list(range(document.pageCount())) if pages is None else list(pages)
            if any(type(page) is not int or not 0<=page<document.pageCount() for page in selected):raise CatalogError('DOCUMENT_PAGE_OUT_OF_RANGE')
            text=[dict(page_index=page,page_number=page+1,text=document.getAllText(page).text()) for page in selected]
            return {**result,'status':'EXTRACTED' if any(p['text'].strip() for p in text) else 'NO_EMBEDDED_TEXT','pages':text}
        finally:document.close()

    def search_text(self,query,*,revision_id=None,project_id=None,system_id=None,unattached=False,include_ocr=True,limit=500,cancel=None,progress=None):
        """Literal text search; prior manual OCR is read, never requested here."""
        if not isinstance(query,str) or not query.strip():raise CatalogError('DOCUMENT_SEARCH_QUERY_REQUIRED')
        if type(limit) is not int or not 1<=limit<=2000:raise CatalogError('DOCUMENT_SEARCH_LIMIT_INVALID')
        query=query.strip();hits=[];gaps=[]
        scope=_owner(project_id,system_id) if project_id is not None or system_id is not None else None
        if revision_id is not None:
            revisions=[self.get_revision(revision_id)]
            if scope:
                linked=self.list_system_links(revisions[0]['document_id']) if system_id is not None else self.list_links(revisions[0]['document_id'])
                if not any(row[scope[1]]==scope[3] for row in linked):raise CatalogError('DOCUMENT_SEARCH_SCOPE_MISMATCH')
        else:
            revisions=[r for d in self.list_documents(project_id,system_id=system_id)
                       if not unattached or not (self.list_links(d['document_id']) or self.list_system_links(d['document_id']))
                       for r in self.list_revisions(d['document_id'])]
        stats=dict(pages_scanned=0,total_pages=sum(r.get('page_count') or 0 for r in revisions),text_pages=0,empty_pages=0,ocr_pages_checked=0)
        def result(*,cancelled=False,truncated=False):
            return dict(hits=hits,gaps=gaps,truncated=truncated,automatic_ocr=False,cancelled=cancelled,
                        status='CANCELLED' if cancelled else 'PARTIAL' if gaps or truncated else 'COMPLETE',**stats)
        def notify(page_hits=(),**fields):
            if progress:progress(dict(stats,hits=len(hits),page_hits=list(page_hits),automatic_ocr=False,**fields))
        from . import pack_ocr
        jobs=pack_ocr.list_jobs(self) if include_ocr else []
        for revision in revisions:
            if cancel and cancel():return result(cancelled=True)
            rid=revision['revision_id']
            with self.catalog._connection() as db:name=self.catalog._required(db,'doc_documents','document_id',revision['document_id'])['display_name']
            base=dict(revision_id=rid,document_id=revision['document_id'],display_name=name,source_name=revision['source_name'],source_sha256=revision['sha256'],query=query)
            if scope:base[scope[1]]=scope[3]
            try:
                path=self.resolve_revision(rid)
                if pdf_engine.available():pages=pdf_engine.search_pages(path,query,cancel=cancel)
                else:
                    extracted=self.extract_text(rid).get('pages',[])
                    def fallback():
                        for page in extracted:
                            start=page['text'].casefold().find(query.casefold())
                            yield dict(page,page_count=len(extracted),text_present=bool(page['text'].strip()),
                                hit=None if start<0 else dict(rectangles=[],coordinate_space=None,snippet=page['text'][max(0,start-45):start+len(query)+100]))
                    pages=fallback()
                known=revision.get('page_count') or 0
                for page in pages:
                    if cancel and cancel():return result(cancelled=True)
                    if page['page_count']!=known:stats['total_pages']+=page['page_count']-known;known=page['page_count']
                    stats['pages_scanned']+=1;stats['text_pages']+=bool(page['text_present']);stats['empty_pages']+=not page['text_present']
                    added=[]
                    if page['hit']:
                        hit=dict(base,page_index=page['page_index'],page_number=page['page_number'],source='EMBEDDED_TEXT',**page['hit']);hits.append(hit);added.append(hit)
                    notify(added,revision_id=rid,page_index=page['page_index'])
                    if cancel and cancel():return result(cancelled=True)
                    if len(hits)>=limit:return result(truncated=True)
            except InterruptedError:return result(cancelled=True)
            except (ValueError,OSError) as error:gaps.append(dict(revision_id=rid,message=str(error)))
            for job in jobs:
                if cancel and cancel():return result(cancelled=True)
                if job['revision_id']!=rid or not (job.get('result_reference') or job.get('page_references')):continue
                try:
                    job_sha=digest(within(self.root,f"Documents/OCR/{job['job_id']}/job.json"));ocr_result=pack_ocr.read_result(self,job['job_id'],expected_job_sha256=job_sha)
                    for page in ocr_result['pages']:
                        if cancel and cancel():return result(cancelled=True)
                        stats['ocr_pages_checked']+=1
                        start=page['text'].casefold().find(query.casefold())
                        added=[]
                        if start>=0:
                            hit=dict(base,page_index=page['page_index'],page_number=page['page_number'],source='MANUAL_OCR',job_id=job['job_id'],job_sha256=job_sha,rectangles=[],coordinate_space=None,snippet=page['text'][max(0,start-45):start+len(query)+100]);hits.append(hit);added.append(hit)
                        notify(added,revision_id=rid,page_index=page['page_index'])
                        if cancel and cancel():return result(cancelled=True)
                        if len(hits)>=limit:return result(truncated=True)
                except (ValueError,OSError,KeyError) as error:gaps.append(dict(revision_id=rid,job_id=job['job_id'],message=str(error)))
                notify(revision_id=rid)
        return result()

    def verify_search_hit(self,hit):
        revision=self.get_revision(hit['revision_id']);self.resolve_revision(hit['revision_id'])
        if revision['sha256']!=hit['source_sha256'] or revision['document_id']!=hit['document_id']:raise CatalogError('DOCUMENT_SEARCH_SOURCE_CHANGED')
        if hit['source']=='MANUAL_OCR':
            from .pack_ocr import read_result
            result=read_result(self,hit['job_id'],expected_job_sha256=hit['job_sha256'])
            if result['revision_id']!=hit['revision_id']:raise CatalogError('DOCUMENT_SEARCH_OCR_CONTEXT_CHANGED')
        return revision

    def highlight_rectangles(self,hit,*,scale=1.0,rotation=0):
        """Map actual PDFium text rectangles using the same renderer geometry."""
        self.verify_search_hit(hit)
        if hit.get('coordinate_space')!='PDF_POINTS' or not hit.get('rectangles') or not pdf_engine.available():return []
        if rotation not in (0,90,180,270) or not 0<scale<=4:raise CatalogError('DOCUMENT_HIGHLIGHT_PARAMETERS_INVALID')
        import ctypes,math
        import pypdfium2.raw as raw
        with pdf_engine._document(self.resolve_revision(hit['revision_id'])) as document:
            page=document[hit['page_index']]
            try:
                width,height=[math.ceil(v*scale) for v in page.get_size()]
                if rotation in (90,270):width,height=height,width
                result=[]
                for left,bottom,right,top in hit['rectangles']:
                    points=[]
                    for x,y in ((left,bottom),(left,top),(right,bottom),(right,top)):
                        dx=ctypes.c_int();dy=ctypes.c_int()
                        raw.FPDF_PageToDevice(page,0,0,width,height,rotation//90,x,y,ctypes.byref(dx),ctypes.byref(dy));points.append((dx.value,dy.value))
                    result.append((min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)))
                return result
            finally:page.close()
