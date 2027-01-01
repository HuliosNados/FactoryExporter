"""Explicit, immutable FTS5 snapshots. No RAW discovery or automatic activation."""
import hashlib,json,os,re,sqlite3,uuid
from contextlib import contextmanager
from collections import OrderedDict
from threading import Lock
from pathlib import Path
from xml.etree import ElementTree as ET
from .files import within,digest,read_json,source_path
from .pack_catalog import Catalog,CatalogError,_uuid,_now

SCHEMA='factory-copilot-index-v1'
_PLAIN_KINDS=frozenset(('TEXT','TXT','VBS','AWL','STL','SCL','CSV','TSV','JSON','JSONL','UDT','DB','PDF_TEXT','DOCUMENT'))
_PDF_PAGES=OrderedDict()
_PDF_LOCK=Lock()
_VERIFIED=OrderedDict()
_VERIFIED_LOCK=Lock()
_ACTIVE_READERS: dict[tuple[str, str], int] = {}
_ACTIVE_READERS_LOCK = Lock()


def _reader_root_key(catalog_or_root) -> str:
    root = catalog_or_root.root if hasattr(catalog_or_root, 'root') else catalog_or_root
    return str(Path(root).resolve()).casefold()


@contextmanager
def acquire_index_reader(catalog_or_root, index_id: str):
    """Register an active read-only reader (e.g. MCP session / GUI) in memory without disk writes."""
    key = (_reader_root_key(catalog_or_root), str(index_id))
    with _ACTIVE_READERS_LOCK:
        _ACTIVE_READERS[key] = _ACTIVE_READERS.get(key, 0) + 1
    try:
        yield
    finally:
        with _ACTIVE_READERS_LOCK:
            remaining = _ACTIVE_READERS.get(key, 0) - 1
            if remaining <= 0:
                _ACTIVE_READERS.pop(key, None)
            else:
                _ACTIVE_READERS[key] = remaining


def active_index_readers(catalog_or_root, index_id: str | None = None):
    """Return active in-process reader counts for one index_id or all indexes under a library root."""
    rkey = _reader_root_key(catalog_or_root)
    with _ACTIVE_READERS_LOCK:
        if index_id is not None:
            return _ACTIVE_READERS.get((rkey, str(index_id)), 0)
        return {idx: cnt for (rk, idx), cnt in _ACTIVE_READERS.items() if rk == rkey and cnt > 0}

def _signature(path):
    # Unsupported change identity never authorizes a metadata-only cache hit.
    try:from .file_identity import change_signature
    except ImportError:return None
    return change_signature(path)

def _hash(data):return hashlib.sha256(data).hexdigest()

def normalize_content(content,kind):
    data=content.encode('utf-8') if isinstance(content,str) else content
    if not isinstance(data,bytes):raise CatalogError('INDEX_CONTENT_BYTES_REQUIRED')
    encoding='utf-32' if data.startswith((b'\xff\xfe\x00\x00',b'\x00\x00\xfe\xff')) else 'utf-16' if data.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig'
    text=data.decode(encoding)
    if '\x00' in text:raise UnicodeError('INDEX_BINARY_CONTENT')
    scope='TEXT_BYTES_V1' if str(kind).upper() in _PLAIN_KINDS else 'RAW_BYTES_ONLY'
    if str(kind).upper()=='XML' and '<!DOCTYPE' not in text.upper() and '<!ENTITY' not in text.upper():
        try:
            root=ET.fromstring(text)
            if root.tag=='Document' and any(str(child.tag).startswith('SW.Blocks.') for child in root):
                text=ET.canonicalize(text,with_comments=True,strip_text=False);scope='SIEMENS_SW_BLOCKS_CANONICAL_V1'
        except ET.ParseError:pass
    return text,_hash(text.encode('utf-8')),scope

def _owner_key(value):
    pid=value.get('project_pack_id');sid=value.get('system_id')
    if (pid is None)==(sid is None):raise CatalogError('INDEX_EXACT_OWNER_REQUIRED')
    _uuid(sid if sid is not None else pid)
    return 'system:'+sid if sid is not None else pid

def _owner_fields(key):return {'system_id':key[7:]} if key.startswith('system:') else {'project_pack_id':key}


def verified_pdf_pages(catalog,revision_id,pages=None,*,project_pack_id=None,system_id=None):
    """Pinned PDFium text, one revision/page batch; no caller-provided text/OCR."""
    from .pack_documents import Documents
    from . import pdf_engine
    docs=Documents(catalog);revision=docs.get_revision(revision_id)
    owner=_owner_key(dict(project_pack_id=project_pack_id,system_id=system_id))
    if system_id is not None:
        catalog.get_system(system_id)
        if not any(link['system_id']==system_id for link in docs.list_system_links(revision['document_id'])):raise CatalogError('INDEX_DOCUMENT_NOT_LINKED')
    else:
        catalog.get_project(project_pack_id)
        if not any(link['project_pack_id']==project_pack_id for link in docs.list_links(revision['document_id'])):raise CatalogError('INDEX_DOCUMENT_NOT_LINKED')
    selected=None
    if pages is not None:
        try:requested=list(pages)
        except TypeError:raise CatalogError('INDEX_DOCUMENT_PAGES') from None
        if not requested or any(type(page) is not int or page<0 for page in requested):raise CatalogError('INDEX_DOCUMENT_PAGES')
        selected=tuple(sorted(set(requested)))
    path=docs.resolve_revision(revision_id)
    if not pdf_engine.available():raise CatalogError('INDEX_PDFIUM_REQUIRED')
    signature=_signature(path);key=(catalog.library_id,revision_id,revision['sha256'],str(path.resolve()),signature,selected)
    cached=None
    if signature is not None:
        with _PDF_LOCK:
            cached=_PDF_PAGES.get(key)
            if cached is not None:_PDF_PAGES.move_to_end(key)
    if cached is None:
        values=pdf_engine.extract_pages(path,selected)
        docs.resolve_revision(revision_id)
        if _signature(path)!=signature:raise CatalogError('INDEX_PDF_CHANGED_DURING_READ')
        cached=tuple((row['page_index'],row['text']) for row in values)
        size=sum(len(text.encode('utf-8')) for page,text in cached)
        if signature is not None and size<=32*1024**2:
            with _PDF_LOCK:
                _PDF_PAGES[key]=cached;_PDF_PAGES.move_to_end(key)
                while len(_PDF_PAGES)>8 or sum(sum(len(text.encode('utf-8')) for _,text in rows) for rows in _PDF_PAGES.values())>32*1024**2:_PDF_PAGES.popitem(last=False)
    return revision,[dict(page_index=page,page_number=page+1,text=text) for page,text in cached]


def _logical(obj):
    return str(obj.get('logical_object_id') or obj.get('provenance',{}).get('relative_path') or obj['object_id']).replace('\\','/').casefold()


def _cache_key(obj):
    fragment=obj.get('provenance',{}).get('page_index') if obj.get('revision_id') else None
    dependencies=sorted((str(dep.get('logical_object_id') or dep['object_id']),dep['raw_sha256'],dep.get('relationship','CONFIRMED')) for dep in obj.get('dependencies',[]))
    return obj['raw_sha256'],str(obj['kind']).upper(),fragment,tuple(dependencies)


def _reusable(obj):
    return obj.get('normalization')!='RAW_BYTES_ONLY' or str(obj['kind']).upper() in _PLAIN_KINDS


@contextmanager
def _registry(catalog,write=False):
    with catalog._connection():pass
    folder=within(catalog.root,'Indexes')
    path=within(catalog.root,'Indexes/indexes.sqlite')
    ephemeral=not write and not path.is_file()
    if write:folder.mkdir(exist_ok=True)
    db=sqlite3.connect(':memory:' if ephemeral else path.as_uri()+('?mode=rw' if path.exists() and write else '?mode=rwc' if write else '?mode=ro'),uri=not ephemeral,timeout=10);db.row_factory=sqlite3.Row
    try:
        if write or ephemeral:
            db.execute('CREATE TABLE IF NOT EXISTS owner(library_id TEXT PRIMARY KEY,schema_version INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS snapshots(index_id TEXT PRIMARY KEY,manifest TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS activation(sequence INTEGER PRIMARY KEY AUTOINCREMENT,index_id TEXT,created_at TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS selection_meta(singleton INTEGER PRIMARY KEY CHECK(singleton=1),selection_version INTEGER NOT NULL DEFAULT 0,updated_at TEXT)')
            db.execute('INSERT OR IGNORE INTO selection_meta(singleton,selection_version,updated_at) VALUES (1,0,\'\')')
        owners=db.execute('SELECT * FROM owner').fetchall()
        if not owners and (write or ephemeral):db.execute('INSERT INTO owner VALUES (?,1)',(catalog.library_id,))
        elif len(owners)!=1 or tuple(owners[0])!=(catalog.library_id,1):raise CatalogError('INDEX_REGISTRY_OWNER')
        db.commit();db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield db;db.commit()
    except BaseException:db.rollback();raise
    finally:db.close()

def get_index(catalog,index_id):
    _uuid(index_id)
    with _registry(catalog) as db:row=db.execute('SELECT manifest FROM snapshots WHERE index_id=?',(index_id,)).fetchone()
    if row is None:raise CatalogError('INDEX_NOT_FOUND')
    value=json.loads(row[0])
    if value.get('schema')!=SCHEMA or value.get('library_id')!=catalog.library_id or value.get('relative_path')!=f'Indexes/{index_id}/index.sqlite':raise CatalogError('INDEX_MANIFEST_INVALID')
    return value

def list_indexes(catalog):
    with _registry(catalog) as db:return [json.loads(row[0]) for row in db.execute('SELECT manifest FROM snapshots ORDER BY rowid DESC')]

def verify_index(catalog,index_id):
    manifest=get_index(catalog,index_id)
    document_pins={};verified_revisions=set()
    for source in manifest.get('document_sources',[]):
        _owner_key(source);_uuid(source['revision_id'])
        if source['revision_id'] in document_pins and document_pins[source['revision_id']]!=(source['sha256'],source['document_id']):raise CatalogError('INDEX_DOCUMENT_SOURCE_CONFLICT')
        document_pins[source['revision_id']]=(source['sha256'],source['document_id'])
    for choice in manifest['selections']:
        owner=_owner_key(choice)
        if choice.get('version_id'):
            if choice.get('system_id') is not None:raise CatalogError('INDEX_SYSTEM_RAW_FORBIDDEN')
            version=catalog.get_version(choice['version_id'])
            if version['project_pack_id']!=choice['project_pack_id'] or version['integrity']!='VERIFIED':raise CatalogError('INDEX_SOURCE_VERSION_CHANGED')
            _pins(catalog,version)
        elif choice.get('revision_id'):
            if choice['revision_id'] in verified_revisions:continue
            from .pack_documents import Documents
            docs=Documents(catalog)
            if 'document_sources' in manifest or choice.get('system_id') is not None:
                revision=docs.get_revision(choice['revision_id']);expected=document_pins.get(choice['revision_id'])
                if expected!=(revision['sha256'],revision['document_id']):raise CatalogError('INDEX_DOCUMENT_SOURCE_CHANGED')
            docs.resolve_revision(choice['revision_id'])
            verified_revisions.add(choice['revision_id'])
    path=within(catalog.root,manifest['relative_path'])
    signature=_signature(path)
    cache_key=(catalog.library_id,str(path.resolve()),manifest['sha256'],signature)
    # Catalog ownership and all current source receipt/PDF pins were checked
    # above even on a snapshot-cache hit.
    if signature is not None:
        with _VERIFIED_LOCK:
            if cache_key in _VERIFIED:
                _VERIFIED.move_to_end(cache_key);return True
    if path.stat().st_size!=manifest['bytes'] or digest(path)!=manifest['sha256']:raise CatalogError('INDEX_BYTES_CHANGED')
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    try:
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise CatalogError('INDEX_CORRUPT')
        if db.execute('SELECT COUNT(*) FROM objects').fetchone()[0]!=manifest['object_count']:raise CatalogError('INDEX_OBJECT_COUNT')
    finally:db.close()
    if _signature(path)!=signature:raise CatalogError('INDEX_CHANGED_DURING_VERIFY')
    if signature is not None:
        with _VERIFIED_LOCK:
            _VERIFIED[cache_key]=True;_VERIFIED.move_to_end(cache_key)
            while len(_VERIFIED)>16:_VERIFIED.popitem(last=False)
    return True

def _read_selection_version(db) -> int:
    try:
        row = db.execute('SELECT selection_version FROM selection_meta WHERE singleton=1').fetchone()
        return int(row[0]) if row is not None else 0
    except sqlite3.OperationalError:
        return 0


def get_selection_version(catalog) -> int:
    """Return monotonic counter incremented on explicit manual source-selection changes."""
    with _registry(catalog) as db:
        return _read_selection_version(db)


def bump_selection_version(catalog) -> int:
    """Atomically increment selection_version when the user explicitly changes index source choices."""
    with _registry(catalog, True) as db:
        db.execute(
            'UPDATE selection_meta SET selection_version = selection_version + 1, updated_at = ? WHERE singleton = 1',
            (_now(),),
        )
        return _read_selection_version(db)


def get_active_index_state(catalog) -> dict:
    """Read active ``(sequence, index_id, selection_version, manifest)`` in one consistent transaction."""
    with _registry(catalog) as db:
        sel_ver = _read_selection_version(db)
        row = db.execute('SELECT sequence, index_id, created_at FROM activation ORDER BY sequence DESC LIMIT 1').fetchone()
        if row is None:
            return {
                'sequence': None,
                'index_id': None,
                'created_at': None,
                'selection_version': sel_ver,
                'manifest': None,
            }
        snap = db.execute('SELECT manifest FROM snapshots WHERE index_id=?', (row['index_id'],)).fetchone()
        if snap is None:
            raise CatalogError('INDEX_NOT_FOUND')
        manifest = json.loads(snap[0])
        if manifest.get('schema') != SCHEMA or manifest.get('library_id') != catalog.library_id or manifest.get('relative_path') != f"Indexes/{row['index_id']}/index.sqlite":
            raise CatalogError('INDEX_MANIFEST_INVALID')
        return {
            'sequence': int(row['sequence']),
            'index_id': row['index_id'],
            'created_at': row['created_at'],
            'selection_version': sel_ver,
            'manifest': manifest,
        }


def get_active_index(catalog):
    with _registry(catalog) as db:row=db.execute('SELECT index_id FROM activation ORDER BY sequence DESC LIMIT 1').fetchone()
    return get_index(catalog,row[0]) if row else None

def activate_index(catalog,index_id):
    verify_index(catalog,index_id)
    with _registry(catalog,True) as db:
        if db.execute('SELECT 1 FROM snapshots WHERE index_id=?',(index_id,)).fetchone() is None:raise CatalogError('INDEX_NOT_FOUND')
        db.execute('INSERT INTO activation(index_id,created_at) VALUES (?,?)',(index_id,_now()))
    return get_index(catalog,index_id)


def activate_index_if_unchanged(
    catalog,
    index_id,
    *,
    expected_sequence: int | None,
    expected_index_id: str | None,
    expected_selection_version: int | None = None,
) -> dict:
    """Conditionally activate ``index_id`` in one short transaction iff no manual switch occurred.

    Protects against Scenario I01 (including ``A -> C -> A`` where ``index_id`` returned to ``A``
    but ``activation.sequence`` advanced, and manual source-selection changes during build).
    """
    verify_index(catalog, index_id)
    with _registry(catalog, True) as db:
        snap = db.execute('SELECT manifest FROM snapshots WHERE index_id=?', (index_id,)).fetchone()
        if snap is None:
            raise CatalogError('INDEX_NOT_FOUND')
        cur_sel_ver = _read_selection_version(db)
        cur_row = db.execute('SELECT sequence, index_id FROM activation ORDER BY sequence DESC LIMIT 1').fetchone()
        cur_seq = int(cur_row['sequence']) if cur_row is not None else None
        cur_id = cur_row['index_id'] if cur_row is not None else None

        if cur_seq != expected_sequence or cur_id != expected_index_id:
            return {
                'activated': False,
                'reason': 'ACTIVATION_SEQUENCE_CHANGED',
                'expected_sequence': expected_sequence,
                'expected_index_id': expected_index_id,
                'current_sequence': cur_seq,
                'current_index_id': cur_id,
                'current_selection_version': cur_sel_ver,
                'manifest': json.loads(snap[0]),
            }
        if expected_selection_version is not None and cur_sel_ver != expected_selection_version:
            return {
                'activated': False,
                'reason': 'SELECTION_VERSION_CHANGED',
                'expected_sequence': expected_sequence,
                'expected_index_id': expected_index_id,
                'current_sequence': cur_seq,
                'current_index_id': cur_id,
                'expected_selection_version': expected_selection_version,
                'current_selection_version': cur_sel_ver,
                'manifest': json.loads(snap[0]),
            }
        cursor = db.execute('INSERT INTO activation(index_id,created_at) VALUES (?,?)', (index_id, _now()))
        new_seq = int(cursor.lastrowid)
        manifest = json.loads(snap[0])
    return {
        'activated': True,
        'reason': 'ACTIVATED',
        'sequence': new_seq,
        'index_id': index_id,
        'current_selection_version': cur_sel_ver,
        'manifest': manifest,
    }


def rollback_index(catalog,index_id=None):
    if index_id is None:
        active=get_active_index(catalog)
        with _registry(catalog) as db:row=db.execute('SELECT a.index_id FROM activation a JOIN snapshots s USING(index_id) WHERE a.index_id<>? ORDER BY sequence DESC LIMIT 1',((active or {}).get('index_id',''),)).fetchone()
        if row is None:raise CatalogError('INDEX_NO_ROLLBACK_TARGET')
        index_id=row[0]
    return activate_index(catalog,index_id)

def remove_index(catalog,index_id):
    manifest=get_index(catalog,index_id)
    if active_index_readers(catalog, index_id) > 0:
        raise CatalogError('INDEX_READER_ACTIVE')
    path=within(catalog.root,manifest['relative_path'])
    with _registry(catalog,True) as db:
        row=db.execute('SELECT index_id FROM activation ORDER BY sequence DESC LIMIT 1').fetchone()
        if row and row[0]==index_id:raise CatalogError('INDEX_ACTIVE_DELETE_FORBIDDEN')
        if active_index_readers(catalog, index_id) > 0:
            raise CatalogError('INDEX_READER_ACTIVE')
        if path.exists():
            try:
                path.unlink()
            except PermissionError as exc:
                raise CatalogError('INDEX_READER_ACTIVE') from exc
        db.execute('DELETE FROM snapshots WHERE index_id=?',(index_id,))
        db.execute('DELETE FROM activation WHERE index_id=?',(index_id,))
    try:path.parent.rmdir()
    except OSError:pass
    if manifest.get('document_revisions'):
        from .pack_documents import Documents
        docs=Documents(catalog)
        for revision in manifest['document_revisions']:docs.release_index_revision(index_id,revision)


def prune_old_indexes(
    catalog,
    *,
    keep_snapshots: int = 3,
    protect_ids=(),
    reader_probe=None,
) -> dict:
    """Safely prune stale inactive snapshots while protecting active, rollback, and reader-bound indexes."""
    keep_n = max(2, int(keep_snapshots))
    snapshots = list_indexes(catalog)
    active = get_active_index(catalog)
    active_id = active['index_id'] if active else None

    protected = set(str(x) for x in protect_ids if x)
    if active_id:
        protected.add(active_id)
    # Always preserve the latest rollback target alongside the active index.
    with _registry(catalog) as db:
        rb = db.execute(
            'SELECT a.index_id FROM activation a JOIN snapshots s USING(index_id) WHERE a.index_id<>? ORDER BY sequence DESC LIMIT 1',
            (active_id or '',),
        ).fetchone()
        if rb is not None:
            protected.add(rb['index_id'])
    # Preserve the newest `keep_n` snapshots.
    for item in snapshots[:keep_n]:
        protected.add(item['index_id'])

    deleted: list[str] = []
    kept: list[str] = []
    skipped_active_reader: list[str] = []

    for item in snapshots:
        idx_id = item['index_id']
        if idx_id in protected:
            kept.append(idx_id)
            continue
        if active_index_readers(catalog, idx_id) > 0:
            skipped_active_reader.append(idx_id)
            kept.append(idx_id)
            continue
        if callable(reader_probe) and reader_probe(idx_id):
            skipped_active_reader.append(idx_id)
            kept.append(idx_id)
            continue
        try:
            remove_index(catalog, idx_id)
            deleted.append(idx_id)
        except CatalogError as exc:
            if 'INDEX_READER_ACTIVE' in str(exc):
                skipped_active_reader.append(idx_id)
            kept.append(idx_id)

    return {
        'deleted': deleted,
        'kept': kept,
        'skipped_active_reader': skipped_active_reader,
    }


def _pins(catalog,version):
    metadata=version['metadata'];pins={};loose=set(metadata.get('raw_sha256s',()))
    entries=list(metadata.get('files',()))+list(metadata.get('raw_files',()))
    ref=metadata.get('receipt_reference')
    if ref:
        if ref.get('sha256')!=version['receipt_sha256'] or ref.get('path')!=f"Catalog/Receipts/{version['receipt_sha256']}.json":raise CatalogError('INDEX_RECEIPT_REFERENCE')
        path=within(catalog.root,ref['path'])
        if digest(path)!=ref['sha256']:raise CatalogError('INDEX_RECEIPT_CHANGED')
        receipt=read_json(path,128*1024**2)
        if receipt.get('schema')!='factory-job-receipt-v2':raise CatalogError('INDEX_RECEIPT_SCHEMA')
        entries+=list(receipt.get('result',{}).get('files',()))+list(receipt.get('result',{}).get('raw_files',()))
    for entry in entries:
        sha=entry.get('sha256');member=entry.get('path') or entry.get('relative_path')
        if member and sha:pins[str(member)]=sha
    return pins,loose


def build_index(catalog,selections,objects,previous_index_id=None,cancel=None,progress=None):
    """``objects`` is an explicit source-reader iterator, not a discovery instruction.

    Bytes must match a selected version's pinned member. Document text is explicit
    derived text with a separately verified immutable PDF revision, never OCR.
    """
    if not isinstance(catalog,Catalog):catalog=Catalog(catalog)
    selections=[dict(choice) for choice in selections];requested_selections=[dict(choice) for choice in selections]
    selected={};selected_versions={};documents={};document_pages={};document_seen=set();selected_systems={}
    for choice in selections:
        pid=_owner_key(choice)
        if choice.get('system_id') is not None:selected_systems[choice['system_id']]=catalog.get_system(choice['system_id'])
        else:catalog.get_project(pid)
        if choice.get('version_id'):
            if choice.get('system_id') is not None:raise CatalogError('INDEX_SYSTEM_RAW_FORBIDDEN')
            version=catalog.get_version(choice['version_id'])
            if version['project_pack_id']!=pid or version['integrity']!='VERIFIED':raise CatalogError('INDEX_VERSION_NOT_VERIFIED')
            selected[(pid,version['version_id'])]=_pins(catalog,version);selected_versions[(pid,version['version_id'])]=version
        elif choice.get('revision_id'):
            revision,pages=verified_pdf_pages(catalog,choice['revision_id'],choice.get('pages'),**_owner_fields(pid))
            documents[(pid,choice['revision_id'])]=revision;document_pages[(pid,choice['revision_id'])]={page['page_index']:page['text'] for page in pages}
        else:raise CatalogError('INDEX_EXACT_SELECTION_REQUIRED')
    if not selected and not documents:raise CatalogError('INDEX_SELECTION_REQUIRED')
    previous={}
    if previous_index_id:
        verify_index(catalog,previous_index_id);old=get_index(catalog,previous_index_id)
        db=sqlite3.connect(within(catalog.root,old['relative_path']).as_uri()+'?mode=ro',uri=True)
        try:previous={tuple(json.loads(key)):json.loads(payload) for key,payload in db.execute('SELECT object_key,payload FROM objects')}
        finally:db.close()
    def check():
        if cancel and cancel():raise InterruptedError('INDEX_CANCELLED')
    cache={_cache_key(obj):obj for obj in previous.values() if _reusable(obj) and (not obj.get('revision_id') or obj.get('source_derivation')=='VERIFIED_PDFIUM_EMBEDDED_TEXT')}
    check();prepared={};observed_sources={};seen_objects=set();unreadable_document_pages=set();skipped=[]
    for obj in (objects() if callable(objects) else objects):
        check();obj=dict(obj);pid=_owner_key(obj);vid=obj.get('version_id') or obj.get('revision_id')
        if obj.get('system_id') is not None:obj.pop('project_pack_id',None)
        else:obj.pop('system_id',None)
        _uuid(vid)
        if not isinstance(obj.get('object_id'),str) or not obj['object_id'] or len(obj['object_id'])>65536:raise CatalogError('INDEX_OBJECT_ID')
        key=(pid,vid,obj['object_id'])
        if bool(obj.get('version_id'))==bool(obj.get('revision_id')):raise CatalogError('INDEX_EXACT_OBJECT_SOURCE')
        if key in seen_objects:raise CatalogError('INDEX_DUPLICATE_OBJECT')
        seen_objects.add(key)
        if not isinstance(obj['object_id'],str) or not obj['object_id']:raise CatalogError('INDEX_OBJECT_ID')
        provenance=obj.get('provenance')
        if not isinstance(provenance,dict) or not provenance:raise CatalogError('INDEX_SOURCE_PROVENANCE_REQUIRED')
        raw_sha=obj['raw_sha256']
        if not isinstance(raw_sha,str) or re.fullmatch('[0-9a-f]{64}',raw_sha) is None:raise CatalogError('INDEX_RAW_SHA256')
        raw=obj['content'].encode('utf-8') if isinstance(obj['content'],str) else obj['content']
        if not isinstance(raw,bytes):raise CatalogError('INDEX_CONTENT_BYTES_REQUIRED')
        if obj.get('version_id') and (pid,vid) in selected:
            pins,loose=selected[(pid,vid)]
            if raw_sha not in loose and pins.get(provenance.get('member'))!=raw_sha:raise CatalogError('INDEX_SOURCE_PIN_MISSING')
            if _hash(raw)!=raw_sha:raise CatalogError('INDEX_SOURCE_BYTES_CHANGED')
            observed_sources[key]={name:value for name,value in obj.items() if name!='content'}
        elif obj.get('revision_id') and (pid,vid) in documents:
            revision=documents[(pid,vid)];page=provenance.get('page_index')
            if raw_sha!=revision['sha256']:raise CatalogError('INDEX_DOCUMENT_PIN')
            if (obj.get('revision_id')!=vid or obj.get('version_id') or obj['kind']!='PDF_TEXT' or type(page) is not int
                    or page not in document_pages[(pid,vid)] or provenance.get('page_number')!=page+1
                    or provenance.get('revision_id')!=vid or provenance.get('document_id')!=revision['document_id']
                    or provenance.get('member')!=revision['relative_path']):raise CatalogError('INDEX_DOCUMENT_PAGE_PROVENANCE')
            try:text=obj['content'] if isinstance(obj['content'],str) else raw.decode('utf-8')
            except UnicodeError:raise CatalogError('INDEX_DOCUMENT_TEXT_ENCODING') from None
            if text!=document_pages[(pid,vid)][page]:raise CatalogError('INDEX_DOCUMENT_TEXT_NOT_VERIFIED')
            if (pid,vid,page) in document_seen:raise CatalogError('INDEX_DUPLICATE_DOCUMENT_PAGE')
            document_seen.add((pid,vid,page));obj['source_derivation']='VERIFIED_PDFIUM_EMBEDDED_TEXT'
            if '\x00' in text:unreadable_document_pages.add((pid,vid,page));continue
            if not text.strip():continue
        else:raise CatalogError('INDEX_FOREIGN_SELECTION')
        dependencies=obj.get('dependencies',[])
        if not isinstance(dependencies,list) or any(not isinstance(d,dict) or not isinstance(d.get('object_id'),str) or re.fullmatch('[0-9a-f]{64}',str(d.get('raw_sha256',''))) is None for d in dependencies):raise CatalogError('INDEX_CONFIRMED_DEPENDENCIES_REQUIRED')
        cached=cache.get(_cache_key(obj))
        if obj.get('revision_id') and cached and cached['text']!=text:cached=None
        try:
            if obj.get('revision_id'):
                semantic=_hash(text.encode('utf-8'));scope='PDFIUM_PAGE_TEXT_V1'
            else:text,semantic,scope=(cached['text'],cached['semantic_sha256'],cached['normalization']) if cached else normalize_content(raw,obj['kind'])
            if str(obj['kind']).upper() in _PLAIN_KINDS and scope=='RAW_BYTES_ONLY':scope='TEXT_BYTES_V1'
        except UnicodeError as error:
            skipped.append(dict(object_id=obj['object_id'],version_id=vid,reason=str(error),**_owner_fields(pid)));continue
        obj.pop('content');obj.update(text=text,semantic_sha256=semantic,normalization=scope,source_status='AVAILABLE',dependencies=dependencies)
        prepared[key]=obj
    document_gaps=[]
    for (pid,rid),pages in document_pages.items():
        for page,text in pages.items():
            reason='UNREADABLE_EMBEDDED_TEXT' if (pid,rid,page) in unreadable_document_pages else 'NO_EMBEDDED_TEXT' if not text.strip() else 'SELECTED_PAGE_NOT_SUPPLIED' if (pid,rid,page) not in document_seen else None
            if reason:document_gaps.append(dict(revision_id=rid,page_index=page,page_number=page+1,status=reason,**_owner_fields(pid)))
    latest={}
    for (pid,vid),version in selected_versions.items():
        if pid not in latest or (version['exported_at'],vid)>(latest[pid]['exported_at'],latest[pid]['version_id']):latest[pid]=version
    incoming=observed_sources;incoming_logical={};previous_logical={}
    for key,obj in incoming.items():
        if obj.get('version_id'):incoming_logical.setdefault((key[0],_logical(obj)),[]).append((key,obj))
    for key,obj in previous.items():
        if obj.get('version_id'):previous_logical.setdefault((key[0],_logical(obj)),[]).append((key,obj))
    def parent_now(key,dependency):
        exact=(key[0],dependency.get('version_id',key[1]),dependency['object_id'])
        if exact in incoming:return exact,incoming[exact]
        logical=str(dependency.get('logical_object_id') or dependency['object_id']).replace('\\','/').casefold()
        candidates=incoming_logical.get((key[0],logical),[])
        desired=key[1] if key[:2] in selected_versions else None
        if desired is not None:candidates=[pair for pair in candidates if pair[0][1]==desired]
        return candidates[0] if len(candidates)==1 else (None,None)
    def changed_parents(key,obj):
        evidence=[];deps=list(obj.get('dependencies',[]))
        prior=previous.get(key)
        if prior is None:
            candidates=previous_logical.get((key[0],_logical(obj)),[])
            if len(candidates)==1:prior=candidates[0][1]
        if prior:deps+=prior.get('dependencies',[])
        seen=set()
        for dep in deps:
            observed_key,observed=parent_now(key,dep)
            if observed is not None and observed['raw_sha256']!=dep['raw_sha256']:
                identity=(observed_key,dep['raw_sha256'])
                if identity in seen:continue
                seen.add(identity);evidence.append(dict(confirmed_dependency=dep,observed_project_pack_id=observed_key[0],observed_version_id=observed_key[1],observed_object_id=observed_key[2],observed_raw_sha256=observed['raw_sha256']))
        return evidence
    reused=invalidated=retained=0;retained_source_selections=[];removed_objects=[]
    for key,obj in prepared.items():
        evidence=changed_parents(key,obj);obj['dependency_status']='CHANGED_CONFIRMED_PARENT' if evidence else 'NO_CONFIRMED_CHANGE'
        if evidence:obj['dependency_invalidation_evidence']=evidence
        before=cache.get(_cache_key(obj));reuse=bool(before and _reusable(obj) and before['semantic_sha256']==obj['semantic_sha256'] and not evidence)
        obj['processing']='REUSED' if reuse else 'REPROCESSED';reused+=reuse;invalidated+=bool(evidence)
    retained_versions={};retained_proofs=set()
    def previous_version(vid):
        if vid not in retained_versions:retained_versions[vid]=catalog.get_version(vid)
        return retained_versions[vid]
    for key,obj in previous.items():
        if key in prepared:continue
        # PDF pages are exact explicit selections, never RAW partial-version carryover.
        keep=bool(obj.get('version_id')) and key[:2] in selected
        current=latest.get(key[0]) if obj.get('version_id') else None
        if not keep and current and (key[0],_logical(obj)) not in incoming_logical:
            old_version=previous_version(key[1])
            eligible=[version for (pid,vid),version in selected_versions.items() if pid==key[0] and version['exported_at']>=old_version['exported_at']]
            if eligible:
                if any(version['completeness'] in ('PARTIAL','UNKNOWN') for version in eligible):keep=True
                elif all(version['completeness']=='COMPLETE' for version in eligible):removed_objects.append(dict(object_id=obj['object_id'],project_pack_id=key[0],version_id=key[1],logical_object_id=_logical(obj),raw_sha256=obj['raw_sha256'],provenance=obj['provenance'],status='ABSENT_FROM_COMPLETE_SELECTION',compared_version_id=current['version_id']))
        if keep:
            evidence=changed_parents(key,obj);obj.update(source_status='MISSING_NOT_DELETED',processing='RETAINED',dependency_status='CHANGED_CONFIRMED_PARENT' if evidence else 'NO_CONFIRMED_CHANGE')
            if evidence:obj['dependency_invalidation_evidence']=evidence
            prepared[key]=obj;retained+=1;invalidated+=bool(evidence)
            if obj.get('version_id') and key[:2] not in selected:
                if key[:2] not in retained_proofs:_pins(catalog,previous_version(key[1]));retained_proofs.add(key[:2])
                retained_choice=dict(project_pack_id=key[0],version_id=key[1],retained_source=True)
                if not any(choice.get('project_pack_id')==key[0] and choice.get('version_id')==key[1] for choice in retained_source_selections):retained_source_selections.append(retained_choice)
    selections+=retained_source_selections
    check();index_id=str(uuid.uuid4());folder=within(catalog.root,'Indexes/'+index_id);folder.mkdir(parents=True)
    temporary=within(folder,'building.sqlite');target=within(folder,'index.sqlite');protected=[];published=False
    try:
        db=sqlite3.connect(temporary)
        try:
            db.executescript('CREATE TABLE objects(object_key TEXT PRIMARY KEY,payload TEXT NOT NULL); CREATE VIRTUAL TABLE contents USING fts5(object_key UNINDEXED,object_id,text);')
            for n,(key,obj) in enumerate(prepared.items(),1):
                check();encoded=json.dumps(key);db.execute('INSERT INTO objects VALUES (?,?)',(encoded,json.dumps(obj,ensure_ascii=False)))
                db.execute('INSERT INTO contents(object_key,object_id,text) VALUES (?,?,?)',(encoded,obj['object_id'],obj['text']))
                if progress:progress({'processed':n,'total':len(prepared)})
            db.commit()
        finally:db.close()
        check();os.rename(temporary,target)
        manifest=dict(schema=SCHEMA,index_id=index_id,library_id=catalog.library_id,created_at=_now(),relative_path=target.relative_to(source_path(catalog.root)).as_posix(),sha256=digest(target),bytes=target.stat().st_size,object_count=len(prepared),selections=selections,previous_index_id=previous_index_id,reused=reused,reprocessed=len(prepared)-reused-retained,invalidated_dependencies=invalidated,retained_missing=retained,skipped_objects=skipped,document_gaps=document_gaps,requested_selections=requested_selections,retained_source_selections=retained_source_selections,removed_objects=removed_objects,coverage_status='GAPS_PRESENT' if document_gaps or skipped or retained else 'SELECTED_SOURCES_INDEXED',document_revisions=sorted({key[1] for key in documents}),activation='MANUAL_ONLY')
        manifest['document_sources']=[dict(revision_id=rid,document_id=revision['document_id'],sha256=revision['sha256'],**_owner_fields(owner)) for (owner,rid),revision in sorted(documents.items())]
        project_ids={choice['project_pack_id'] for choice in selections if choice.get('project_pack_id') is not None}
        system_ids={choice['system_id'] for choice in selections if choice.get('system_id') is not None}
        system_records={row['system_id']:row for row in catalog.list_systems()};system_records.update(selected_systems)
        systems=[system for system in system_records.values() if system['system_id'] in system_ids or project_ids.intersection(system['member_project_pack_ids'])]
        manifest['navigation']=dict(projects=[dict(project_pack_id=pid,display_name=catalog.get_project(pid)['display_name'],environment=catalog.get_project(pid)['environment'],
            system_ids=[system['system_id'] for system in systems if pid in system['member_project_pack_ids']]) for pid in sorted(project_ids)],
            systems=[dict(system_id=system['system_id'],display_name=system['display_name'],selected_member_project_pack_ids=[pid for pid in system['member_project_pack_ids'] if pid in project_ids],selected_document_revision_ids=sorted({choice['revision_id'] for choice in selections if choice.get('system_id')==system['system_id'] and choice.get('revision_id')})) for system in systems])
        manifest['raw_source_coverage']=[dict(project_pack_id=choice['project_pack_id'],version_id=choice['version_id'],exported_at=catalog.get_version(choice['version_id'])['exported_at'],completeness=catalog.get_version(choice['version_id'])['completeness']) for choice in selections if choice.get('version_id')]
        if manifest['document_revisions']:
            from .pack_documents import Documents
            docs=Documents(catalog)
        for revision in manifest['document_revisions']:
            docs.protect_index_revision(index_id,revision);protected.append(revision)
        with _registry(catalog,True) as registry:registry.execute('INSERT INTO snapshots VALUES (?,?)',(index_id,json.dumps(manifest,ensure_ascii=False)))
        published=True;return manifest
    finally:
        if not published:
            for revision in protected:docs.release_index_revision(index_id,revision)
            temporary.unlink(missing_ok=True);target.unlink(missing_ok=True)
            try:folder.rmdir()
            except OSError:pass


def search_index(catalog,index_id,query,limit=50,*,include_text=True):
    if not isinstance(query,str) or not query.strip():return []
    if type(limit) is not int or not 1<=limit<=500:raise CatalogError('INDEX_SEARCH_LIMIT')
    verify_index(catalog,index_id);manifest=get_index(catalog,index_id)
    # Quote user tokens: the UI accepts text, not executable FTS syntax.
    tokens=re.findall(r'\w+',query,flags=re.UNICODE)
    if not tokens:return []
    expression=' AND '.join('"'+token.replace('"','""')+'"' for token in tokens)
    db=sqlite3.connect(within(catalog.root,manifest['relative_path']).as_uri()+'?mode=ro',uri=True)
    try:
        projection='o.payload' if include_text else "json_set(json_remove(o.payload,'$.text'),'$.text_excerpt',substr(json_extract(o.payload,'$.text'),1,4000))"
        return [dict(json.loads(payload),index_id=index_id) for payload, in db.execute('SELECT '+projection+' FROM contents c JOIN objects o USING(object_key) WHERE contents MATCH ? ORDER BY rank LIMIT ?',(expression,limit))]
    finally:db.close()


def browse_index(catalog,index_id,*,project_pack_id=None,system_id=None,query='',offset=0,limit=100):
    """Read a bounded metadata page from one verified immutable snapshot.

    Text stays in SQLite until get_index_object is explicitly requested. Counts
    cover every matching project, including matches beyond the current page.
    limit=0 is a metadata-only hierarchy overview, without object payloads.
    """
    if type(offset) is not int or offset<0 or type(limit) is not int or not 0<=limit<=500:
        raise CatalogError('INDEX_BROWSE_PAGE')
    if not isinstance(query,str):raise CatalogError('INDEX_SEARCH_QUERY')
    owner=_owner_key(dict(project_pack_id=project_pack_id,system_id=system_id)) if project_pack_id is not None or system_id is not None else None
    verify_index(catalog,index_id);manifest=get_index(catalog,index_id)
    tokens=re.findall(r'\w+',query,flags=re.UNICODE)
    searching=bool(query.strip())
    if searching and not tokens:
        return dict(index_id=index_id,objects=[],total=0,project_counts={},system_counts={},offset=offset,next_offset=None)
    joined='contents c JOIN objects o USING(object_key)' if searching else 'objects o'
    conditions=['contents MATCH ?'] if searching else []
    args=[' AND '.join('"'+token.replace('"','""')+'"' for token in tokens)] if searching else []
    where=' WHERE '+' AND '.join(conditions) if conditions else ''
    db=sqlite3.connect(within(catalog.root,manifest['relative_path']).as_uri()+'?mode=ro',uri=True)
    try:
        counts=dict(db.execute("SELECT json_extract(o.object_key,'$[0]'),COUNT(*) FROM "+joined+where+" GROUP BY json_extract(o.object_key,'$[0]')",args))
        total=counts.get(owner,0) if owner is not None else sum(counts.values())
        if owner is not None:
            conditions.append("json_extract(o.object_key,'$[0]')=?");args.append(owner)
        where=' WHERE '+' AND '.join(conditions) if conditions else ''
        rows=[]
        if limit:
            sql="SELECT json_remove(o.payload,'$.text','$.text_excerpt') FROM "+joined+where+" ORDER BY json_extract(o.object_key,'$[0]'),json_extract(o.object_key,'$[2]'),o.object_key LIMIT ? OFFSET ?"
            rows=[dict(json.loads(payload),index_id=index_id) for payload, in db.execute(sql,[*args,limit,offset])]
        next_offset=offset+len(rows) if rows and offset+len(rows)<total else None
        return dict(index_id=index_id,objects=rows,total=total,project_counts={key:value for key,value in counts.items() if not key.startswith('system:')},system_counts={key[7:]:value for key,value in counts.items() if key.startswith('system:')},offset=offset,next_offset=next_offset)
    finally:db.close()


def get_index_object(catalog,index_id,project_pack_id,version_id,object_id,*,system_id=None):
    """Read only the exact selected object's text; never a current-version fallback."""
    owner=_owner_key(dict(project_pack_id=project_pack_id,system_id=system_id));_uuid(version_id)
    if not isinstance(object_id,str) or not object_id or len(object_id)>65536:raise CatalogError('INDEX_OBJECT_ID')
    verify_index(catalog,index_id);manifest=get_index(catalog,index_id)
    db=sqlite3.connect(within(catalog.root,manifest['relative_path']).as_uri()+'?mode=ro',uri=True)
    try:row=db.execute('SELECT payload FROM objects WHERE object_key=?',(json.dumps((owner,version_id,object_id)),)).fetchone()
    finally:db.close()
    if row is None:raise CatalogError('INDEX_OBJECT_NOT_FOUND')
    return dict(json.loads(row[0]),index_id=index_id)

# Small explicit aliases for callers that name actions rather than snapshots.
rollback=rollback_index
remove=remove_index
