"""Explicit document categories and project/category main-document metadata.

Reads never create tables. Transfer maps UUIDs explicitly and preserves local choices.
"""
from .pack_catalog import Catalog,CatalogError,NotFound,_uuid,_now

SCHEMA='factory-document-preferences-v1'
CATEGORIES={'ELECTRICAL':'Электрика','DRIVES':'Приводы','PNEUMATICS':'Пневматика','HYDRAULICS':'Гидравлика','MANUAL':'Руководство','OTHER':'Другое'}
_DDL=[
 'CREATE TABLE IF NOT EXISTS doc_preference_schema(version INTEGER PRIMARY KEY)',
 'CREATE TABLE IF NOT EXISTS doc_categories(document_id TEXT PRIMARY KEY REFERENCES doc_documents(document_id),category TEXT NOT NULL,subcategory TEXT NOT NULL,updated_at TEXT NOT NULL)',
 '''CREATE TABLE IF NOT EXISTS doc_primary_documents(project_pack_id TEXT NOT NULL REFERENCES projects(project_pack_id),
 category TEXT NOT NULL,subcategory TEXT NOT NULL,document_id TEXT NOT NULL REFERENCES doc_documents(document_id),updated_at TEXT NOT NULL,
 PRIMARY KEY(project_pack_id,category,subcategory))''']

def _catalog(value):return value if isinstance(value,Catalog) else value.catalog if hasattr(value,'catalog') else Catalog(value)
def _table(db,name):return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None

def _ready(db):
    exists=_table(db,'doc_preference_schema')
    if not exists:
        if _table(db,'doc_categories') or _table(db,'doc_primary_documents'):raise CatalogError('DOCUMENT_PREFERENCES_FOREIGN_SCHEMA')
        return False
    if [row[0] for row in db.execute('SELECT version FROM doc_preference_schema')]!=[1]:raise CatalogError('DOCUMENT_PREFERENCES_SCHEMA_UNSUPPORTED')
    return True

def _ensure(db):
    if _ready(db):return
    for statement in _DDL:db.execute(statement)
    db.execute('INSERT INTO doc_preference_schema VALUES (1)')

def _scope(project_id=None,system_id=None):
    from .pack_documents import _owner
    entity,key,links,owner=_owner(project_id,system_id)
    return entity,key,links,owner,'doc_system_primary_documents' if system_id is not None else 'doc_primary_documents'

def _ensure_system(db):
    from .pack_documents import Documents
    if not Documents._system_schema_ready(db):raise CatalogError('DOCUMENT_SYSTEM_LINK_REQUIRED')
    _ensure(db)
    db.execute('''CREATE TABLE IF NOT EXISTS doc_system_primary_documents(system_id TEXT NOT NULL REFERENCES systems(system_id) ON DELETE CASCADE,
      category TEXT NOT NULL,subcategory TEXT NOT NULL,document_id TEXT NOT NULL REFERENCES doc_documents(document_id),updated_at TEXT NOT NULL,
      PRIMARY KEY(system_id,category,subcategory))''')

def _category(value):
    if value not in CATEGORIES:raise CatalogError('DOCUMENT_CATEGORY_INVALID')
    return value

def _subcategory(value):
    if not isinstance(value,str) or len(value)>128 or any(ord(c)<32 for c in value):raise CatalogError('DOCUMENT_SUBCATEGORY_INVALID')
    return value.strip()

def _document(db,did):
    _uuid(did)
    if not _table(db,'doc_documents'):raise NotFound('DOCUMENT_NOT_FOUND')
    return Catalog._required(db,'doc_documents','document_id',did)

def _category_db(db,did):
    _document(db,did)
    row=db.execute('SELECT category,subcategory FROM doc_categories WHERE document_id=?',(did,)).fetchone() if _ready(db) else None
    return dict(document_id=did,category=row[0] if row else 'OTHER',subcategory=row[1] if row else '')

def get_category(catalog,document_id):
    catalog=_catalog(catalog)
    with catalog._connection() as db:return _category_db(db,document_id)

def set_category(catalog,document_id,category,subcategory=''):
    catalog=_catalog(catalog);category=_category(category);subcategory=_subcategory(subcategory)
    with catalog._connection(True) as db:
        before=_category_db(db,document_id);_ensure(db)
        if (before['category'],before['subcategory'])!=(category,subcategory):
            db.execute('DELETE FROM doc_primary_documents WHERE document_id=?',(document_id,))
            if _table(db,'doc_system_primary_documents'):db.execute('DELETE FROM doc_system_primary_documents WHERE document_id=?',(document_id,))
        db.execute('INSERT INTO doc_categories VALUES (?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET category=excluded.category,subcategory=excluded.subcategory,updated_at=excluded.updated_at',(document_id,category,subcategory,_now()))
        catalog._audit(db,'SET_DOCUMENT_CATEGORY',document_id,dict(category=category,subcategory=subcategory,primary_revision_unchanged=True))
    return get_category(catalog,document_id)

def _primary_db(db,pid,category,subcategory,*,system_id=None):
    entity,key,links,owner,table=_scope(pid,system_id)
    if system_id is not None:
        from .pack_documents import Documents
        if not Documents._system_schema_ready(db):return None
    if not _ready(db) or not _table(db,links) or not _table(db,table):return None
    row=db.execute(f'''SELECT p.* FROM {table} p JOIN {links} l
      ON p.{key}=l.{key} AND p.document_id=l.document_id
      WHERE p.{key}=? AND p.category=? AND p.subcategory=?''',(owner,category,subcategory)).fetchone()
    if row:
        actual=_category_db(db,row['document_id'])
        if (actual['category'],actual['subcategory'])==(category,subcategory):return dict(row)
    return None

def get_primary_document(catalog,project_id=None,category='OTHER',subcategory='',*,system_id=None):
    catalog=_catalog(catalog);entity,key,links,owner,table=_scope(project_id,system_id);category=_category(category);subcategory=_subcategory(subcategory)
    with catalog._connection() as db:
        catalog._required(db,entity,key,owner)
        return _primary_db(db,project_id,category,subcategory,system_id=system_id)

def set_primary_document(catalog,project_id=None,document_id=None,category=None,subcategory=None,*,system_id=None):
    catalog=_catalog(catalog);entity,key,links,owner,table=_scope(project_id,system_id)
    with catalog._connection(True) as db:
        catalog._required(db,entity,key,owner)
        if document_id is not None:
            actual=_category_db(db,document_id)
            if not _table(db,links) or not db.execute(f'SELECT 1 FROM {links} WHERE {key}=? AND document_id=?',(owner,document_id)).fetchone():raise CatalogError('DOCUMENT_SYSTEM_LINK_REQUIRED' if system_id is not None else 'DOCUMENT_PROJECT_LINK_REQUIRED')
            category=actual['category'] if category is None else _category(category);subcategory=actual['subcategory'] if subcategory is None else _subcategory(subcategory)
            if (category,subcategory)!=(actual['category'],actual['subcategory']):raise CatalogError('DOCUMENT_PRIMARY_CATEGORY_MISMATCH')
        else:category=_category(category);subcategory=_subcategory(subcategory or '')
        _ensure_system(db) if system_id is not None else _ensure(db)
        if document_id is None:db.execute(f'DELETE FROM {table} WHERE {key}=? AND category=? AND subcategory=?',(owner,category,subcategory))
        else:db.execute(f'INSERT INTO {table} VALUES (?,?,?,?,?) ON CONFLICT({key},category,subcategory) DO UPDATE SET document_id=excluded.document_id,updated_at=excluded.updated_at',(owner,category,subcategory,document_id,_now()))
        catalog._audit(db,'SET_PRIMARY_SYSTEM_DOCUMENT' if system_id is not None else 'SET_PRIMARY_DOCUMENT',document_id or owner,{key:owner,'category':category,'subcategory':subcategory,'document_id':document_id,'primary_revision_unchanged':True})
    return get_primary_document(catalog,project_id,category,subcategory,system_id=system_id)

def clear_detached_primary(db,project_id,document_id,*,system_id=None):
    entity,key,links,owner,table=_scope(project_id,system_id)
    if _ready(db) and _table(db,table):return db.execute(f'DELETE FROM {table} WHERE {key}=? AND document_id=?',(owner,document_id)).rowcount
    return 0

def export_preferences(catalog,project_ids=None,document_ids=None,*,system_ids=()):
    catalog=_catalog(catalog)
    with catalog._connection() as db:
        projects=None if project_ids is None else {_uuid(pid) for pid in project_ids};documents=None if document_ids is None else {_uuid(did) for did in document_ids}
        output=dict(schema=SCHEMA,document_categories=[],primary_documents=[])
        systems={_uuid(sid) for sid in system_ids}
        if systems:output['system_primary_documents']=[]
        if not _ready(db):return output
        for row in db.execute('SELECT document_id,category,subcategory FROM doc_categories ORDER BY document_id'):
            if documents is None or row['document_id'] in documents:output['document_categories'].append(dict(row))
        for row in db.execute('SELECT project_pack_id,category,subcategory,document_id FROM doc_primary_documents ORDER BY project_pack_id,category,subcategory'):
            if projects is not None and row['project_pack_id'] not in projects:continue
            if documents is not None and row['document_id'] not in documents:continue
            if _primary_db(db,row['project_pack_id'],row['category'],row['subcategory']):output['primary_documents'].append(dict(row))
        if systems and _table(db,'doc_system_primary_documents'):
            for row in db.execute('SELECT system_id,category,subcategory,document_id FROM doc_system_primary_documents ORDER BY system_id,category,subcategory'):
                if row['system_id'] not in systems or documents is not None and row['document_id'] not in documents:continue
                if _primary_db(db,None,row['category'],row['subcategory'],system_id=row['system_id']):output['system_primary_documents'].append(dict(row))
        return output

def import_preferences(catalog,preferences,project_map=None,document_map=None,overwrite=False,*,system_map=None):
    catalog=_catalog(catalog)
    if not isinstance(preferences,dict) or preferences.get('schema')!=SCHEMA:raise CatalogError('DOCUMENT_PREFERENCE_IMPORT_SCHEMA')
    categories=preferences.get('document_categories',[]);primaries=preferences.get('primary_documents',[]);system_primaries=preferences.get('system_primary_documents',[])
    if not isinstance(categories,list) or not isinstance(primaries,list) or not isinstance(system_primaries,list):raise CatalogError('DOCUMENT_PREFERENCE_IMPORT_ROWS')
    report=dict(categories_imported=0,primary_imported=0,skipped=[])
    def mapped(value,mapping):
        _uuid(value)
        return value if mapping is None else mapping.get(value)
    with catalog._connection(True) as db:
        prepared=[];main=[];system_main=[]
        for row in categories:
            did=mapped(row['document_id'],document_map)
            if did is None:continue
            _document(db,did);prepared.append((did,_category(row['category']),_subcategory(row.get('subcategory',''))))
        for row in primaries:
            pid=mapped(row['project_pack_id'],project_map);did=mapped(row['document_id'],document_map)
            if pid is None or did is None:continue
            catalog._required(db,'projects','project_pack_id',_uuid(pid));_document(db,did)
            main.append((pid,did,_category(row['category']),_subcategory(row.get('subcategory',''))))
        for row in system_primaries:
            sid=mapped(row['system_id'],system_map);did=mapped(row['document_id'],document_map)
            if sid is None or did is None:continue
            catalog._required(db,'systems','system_id',_uuid(sid));_document(db,did)
            system_main.append((sid,did,_category(row['category']),_subcategory(row.get('subcategory',''))))
        if not prepared and not main and not system_main:return report
        _ensure(db)
        if system_main:_ensure_system(db)
        for did,category,sub in prepared:
            present=db.execute('SELECT 1 FROM doc_categories WHERE document_id=?',(did,)).fetchone()
            if present and not overwrite:continue
            if present:
                db.execute('DELETE FROM doc_primary_documents WHERE document_id=?',(did,))
                if _table(db,'doc_system_primary_documents'):db.execute('DELETE FROM doc_system_primary_documents WHERE document_id=?',(did,))
            db.execute('INSERT INTO doc_categories VALUES (?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET category=excluded.category,subcategory=excluded.subcategory,updated_at=excluded.updated_at',(did,category,sub,_now()));report['categories_imported']+=1
        for pid,did,category,sub in main:
            actual=_category_db(db,did)
            if (actual['category'],actual['subcategory'])!=(category,sub):report['skipped'].append(dict(document_id=did,reason='CATEGORY_MISMATCH'));continue
            if not db.execute('SELECT 1 FROM doc_links WHERE project_pack_id=? AND document_id=?',(pid,did)).fetchone():report['skipped'].append(dict(document_id=did,reason='DOCUMENT_NOT_LINKED'));continue
            prior=db.execute('SELECT 1 FROM doc_primary_documents WHERE project_pack_id=? AND category=? AND subcategory=?',(pid,category,sub)).fetchone()
            if prior and not overwrite:continue
            db.execute('INSERT INTO doc_primary_documents VALUES (?,?,?,?,?) ON CONFLICT(project_pack_id,category,subcategory) DO UPDATE SET document_id=excluded.document_id,updated_at=excluded.updated_at',(pid,category,sub,did,_now()));report['primary_imported']+=1
        for sid,did,category,sub in system_main:
            actual=_category_db(db,did)
            if (actual['category'],actual['subcategory'])!=(category,sub):report['skipped'].append(dict(document_id=did,reason='CATEGORY_MISMATCH'));continue
            if not _table(db,'doc_system_links') or not db.execute('SELECT 1 FROM doc_system_links WHERE system_id=? AND document_id=?',(sid,did)).fetchone():report['skipped'].append(dict(document_id=did,reason='DOCUMENT_NOT_LINKED'));continue
            prior=db.execute('SELECT 1 FROM doc_system_primary_documents WHERE system_id=? AND category=? AND subcategory=?',(sid,category,sub)).fetchone()
            if prior and not overwrite:continue
            db.execute('INSERT INTO doc_system_primary_documents VALUES (?,?,?,?,?) ON CONFLICT(system_id,category,subcategory) DO UPDATE SET document_id=excluded.document_id,updated_at=excluded.updated_at',(sid,category,sub,did,_now()));report['primary_imported']+=1
        if report['categories_imported'] or report['primary_imported']:catalog._audit(db,'IMPORT_DOCUMENT_PREFERENCES',catalog.library_id,dict(categories_imported=report['categories_imported'],primary_imported=report['primary_imported']))
    return report

def index_attention(catalog,project_id=None,*,system_id=None):
    catalog=_catalog(catalog);entity,key,links,owner,primary_table=_scope(project_id,system_id)
    from .files import within
    if not within(catalog.root,'Indexes/indexes.sqlite').is_file():return dict(status='NO_ACTIVE_INDEX',index_id=None,reasons=[],scope='EXACT_PDF_REVISION_MEMBERSHIP')
    try:
        from .pack_index import get_active_index
        active=get_active_index(catalog)
        if not active:return dict(status='NO_ACTIVE_INDEX',index_id=None,reasons=[],scope='EXACT_PDF_REVISION_MEMBERSHIP')
        with catalog._connection() as db:
            catalog._required(db,entity,key,owner)
            indexed={}
            for choice in active.get('selections',[]):
                if choice.get(key)!=owner or not choice.get('revision_id'):continue
                row=db.execute('SELECT document_id FROM doc_revisions WHERE revision_id=?',(choice['revision_id'],)).fetchone()
                if row is None:raise CatalogError('INDEX_DOCUMENT_SOURCE_MISSING')
                indexed.setdefault(row[0],set()).add(choice['revision_id'])
            reasons=[]
            if _table(db,links):
                for row in db.execute(f'SELECT document_id,primary_revision_id FROM {links} WHERE {key}=?',(owner,)):
                    chosen=row['primary_revision_id'];sources=indexed.get(row['document_id'],set())
                    if chosen and sources and chosen not in sources:reasons.append(dict(reason='PRIMARY_REVISION_DIFFERS',document_id=row['document_id'],preferred_revision_id=chosen,indexed_revision_ids=sorted(sources)))
            if _ready(db) and _table(db,primary_table):
                for row in db.execute(f'SELECT category,subcategory,document_id FROM {primary_table} WHERE {key}=?',(owner,)):
                    primary=_primary_db(db,project_id,row['category'],row['subcategory'],system_id=system_id)
                    if not primary:continue
                    category_sources={did for did in indexed if (_category_db(db,did)['category'],_category_db(db,did)['subcategory'])==(row['category'],row['subcategory'])}
                    if category_sources and row['document_id'] not in category_sources:reasons.append(dict(reason='PRIMARY_DOCUMENT_DIFFERS',category=row['category'],subcategory=row['subcategory'],preferred_document_id=row['document_id'],indexed_document_ids=sorted(category_sources)))
        return dict(status='STALE' if reasons else 'CURRENT',index_id=active['index_id'],reasons=reasons,scope='EXACT_PDF_REVISION_MEMBERSHIP')
    except (ValueError,OSError,KeyError) as error:return dict(status='UNKNOWN',index_id=None,reasons=[],message=str(error),scope='EXACT_PDF_REVISION_MEMBERSHIP')
