"""Owned, relocatable engineering-library metadata; never opens RAW or PDF.

Registration UUIDs identify catalog entities, not physical machines or guessed
cross-computer project equivalence. Legacy keys are provenance aliases only.
Every operation uses its own SQLite connection and commits audit with metadata.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unicodedata
import uuid

from .files import atomic_json, canonical, no_links, read_json, within

MARKER='.factory-exporter-library.json'
DATABASE='Catalog/library.sqlite'
SCHEMA='factory-exporter-library-v1'
APPLICATION_ID=0x46454C31


class CatalogError(ValueError):
    """The selected catalog or requested metadata operation is not valid."""


class NameConflict(CatalogError):pass
class IdentityConflict(CatalogError):pass
class NotFound(CatalogError):pass


def _now():return datetime.now(timezone.utc).isoformat()


def _uuid(value):
    try:
        if not isinstance(value,str) or str(uuid.UUID(value))!=value:raise ValueError()
    except (ValueError,TypeError,AttributeError):raise CatalogError('CATALOG_UUID_REQUIRED') from None
    return value


def _text(value,label,limit=4096):
    if not isinstance(value,str) or not value.strip() or len(value)>limit or any(ord(c)<32 for c in value):
        raise CatalogError('CATALOG_'+label+'_REQUIRED')
    return value


def _name(value):
    value=unicodedata.normalize('NFC',_text(value,'NAME',255))
    if (len(value.encode('utf-16-le'))//2>255 or value.endswith((' ','.'))
            or re.search(r'[<>:"/\\|?*]',value) or value in ('.','..')
            or re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)',value,re.I)):
        raise CatalogError('CATALOG_WINDOWS_NAME_INVALID')
    return value


def display_project_name(value):
    """Display labels are not filesystem names and never define identity."""
    return unicodedata.normalize('NFC',_text(value,'PROJECT_DISPLAY_NAME',512))


def _json(value,label,limit=65536):
    if not isinstance(value,dict):raise CatalogError('CATALOG_'+label+'_OBJECT_REQUIRED')
    try:data=canonical(value)
    except (TypeError,ValueError,OverflowError):raise CatalogError('CATALOG_'+label+'_JSON_INVALID') from None
    if len(data)>limit:raise CatalogError('CATALOG_'+label+'_SIZE_LIMIT')
    return data.decode('utf-8')


def _marker(root):
    try:
        root=no_links(root)
        if not root.is_dir():raise CatalogError('CATALOG_ROOT_UNAVAILABLE')
        document=read_json(within(root,MARKER),16384)
        if (not isinstance(document,dict) or document.get('schema')!=SCHEMA
                or type(document.get('schema_version')) is not int or document['schema_version']!=1
                or document.get('catalog')!=DATABASE):
            raise CatalogError('CATALOG_MARKER_INVALID')
        _uuid(document.get('library_id'))
        if not within(root,DATABASE).is_file():raise CatalogError('CATALOG_DATABASE_MISSING')
        return document
    except (OSError,ValueError,TypeError) as error:
        if isinstance(error,CatalogError):raise
        raise CatalogError('CATALOG_ROOT_INVALID: '+str(error)) from error


_DDL='''
CREATE TABLE library_info (library_id TEXT PRIMARY KEY, schema_version INTEGER NOT NULL);
CREATE TABLE projects (project_pack_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
 environment TEXT NOT NULL, source_identity TEXT NOT NULL, created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, primary_version_id TEXT,
 UNIQUE(environment,source_identity));
CREATE TABLE legacy_aliases (alias TEXT PRIMARY KEY, project_pack_id TEXT NOT NULL
 REFERENCES projects(project_pack_id), provenance TEXT NOT NULL);
CREATE TABLE versions (version_id TEXT PRIMARY KEY, project_pack_id TEXT NOT NULL
 REFERENCES projects(project_pack_id), receipt_sha256 TEXT NOT NULL, locator TEXT NOT NULL,
 exported_at TEXT NOT NULL, size_bytes INTEGER NOT NULL CHECK(size_bytes>=0),
 integrity TEXT NOT NULL, completeness TEXT NOT NULL, metadata TEXT NOT NULL,
 created_at TEXT NOT NULL, UNIQUE(project_pack_id,receipt_sha256));
CREATE INDEX versions_project ON versions(project_pack_id,exported_at);
CREATE TABLE systems (system_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
 name_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE system_members (system_id TEXT NOT NULL REFERENCES systems(system_id) ON DELETE CASCADE,
 project_pack_id TEXT NOT NULL REFERENCES projects(project_pack_id),
 PRIMARY KEY(system_id,project_pack_id));
CREATE TABLE audit (sequence INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT NOT NULL UNIQUE,
 operation TEXT NOT NULL, entity_id TEXT NOT NULL, occurred_at TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deleted_receipts (receipt_sha256 TEXT PRIMARY KEY,
 project_pack_id TEXT NOT NULL, version_id TEXT NOT NULL, deleted_at TEXT NOT NULL, reason TEXT NOT NULL);
'''


def initialise(root,allow_existing=False):
    """Explicitly create an owned catalog; adoption of a nonempty root is opt-in.

    The marker is published last. Existing owned roots are validated and reused;
    incomplete/foreign catalog files are never repaired or overwritten silently.
    """
    root=no_links(root)
    if within(root,MARKER).exists():return Catalog(root)
    if root.exists() and (not root.is_dir() or (any(root.iterdir()) and not allow_existing)):
        raise CatalogError('CATALOG_EXISTING_ROOT_REQUIRES_EXPLICIT_ADOPTION')
    _name(root.name)
    database=within(root,DATABASE)
    if database.exists() or (database.parent.exists() and any(database.parent.iterdir())):
        raise CatalogError('CATALOG_FOREIGN_OR_INCOMPLETE_DATABASE')
    library_id=str(uuid.uuid4());published=False
    root.mkdir(parents=True,exist_ok=True);database.parent.mkdir(exist_ok=True)
    fd,temporary=tempfile.mkstemp(prefix='.initialise-',suffix='.sqlite',dir=database.parent)
    os.close(fd)
    try:
        connection=sqlite3.connect(temporary)
        try:
            connection.executescript(_DDL)
            connection.execute('INSERT INTO library_info VALUES (?,1)',(library_id,))
            connection.execute('PRAGMA application_id='+str(APPLICATION_ID))
            connection.execute('PRAGMA user_version=1')
            connection.commit()
        finally:connection.close()
        os.link(temporary,database);published=True
        atomic_json(within(root,MARKER),dict(schema=SCHEMA,schema_version=1,library_id=library_id,
                                          catalog=DATABASE,created_at=_now()),immutable=True)
    except BaseException:
        if published and not within(root,MARKER).exists():database.unlink(missing_ok=True)
        raise
    finally:Path(temporary).unlink(missing_ok=True)
    return Catalog(root)


class Catalog:
    """A root handle with no shared connection, safe for GUI worker threads."""
    def __init__(self,root):
        self.root=no_links(root).resolve()
        self.library_id=_marker(self.root)['library_id']
        with self._connection() as db:
            if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise CatalogError('CATALOG_CORRUPT')
            if db.execute('PRAGMA foreign_key_check').fetchone() is not None:raise CatalogError('CATALOG_BROKEN_LINKS')

    @contextmanager
    def _connection(self,write=False):
        db=None
        try:
            marker=_marker(self.root)
            if marker['library_id']!=self.library_id:raise CatalogError('CATALOG_LIBRARY_CHANGED')
            path=within(self.root,DATABASE)
            db=sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=10,isolation_level=None)
            db.row_factory=sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            owned=db.execute('SELECT library_id,schema_version FROM library_info').fetchall()
            if (len(owned)!=1 or tuple(owned[0])!=(self.library_id,1)
                    or db.execute('PRAGMA application_id').fetchone()[0]!=APPLICATION_ID
                    or db.execute('PRAGMA user_version').fetchone()[0]!=1):
                raise CatalogError('CATALOG_DATABASE_OWNERSHIP')
            yield db
            db.commit()
        except sqlite3.Error as error:
            if db is not None:db.rollback()
            raise CatalogError('CATALOG_DATABASE_ERROR: '+str(error)) from error
        except BaseException:
            if db is not None:db.rollback()
            raise
        finally:
            if db is not None:db.close()

    @staticmethod
    def _audit(db,operation,identifier,details):
        db.execute('INSERT INTO audit(operation_id,operation,entity_id,occurred_at,details) VALUES (?,?,?,?,?)',
                   (str(uuid.uuid4()),operation,identifier,_now(),_json(details,'AUDIT')))

    @staticmethod
    def _required(db,table,key,value):
        # All identifiers here are module-owned constants, never caller input.
        row=db.execute(f'SELECT * FROM {table} WHERE {key}=?',(value,)).fetchone()
        if row is None:raise NotFound('CATALOG_ENTITY_NOT_FOUND: '+value)
        return row

    @staticmethod
    def _project(db,row):
        value=dict(row);pid=value['project_pack_id'];value['source_identity']=json.loads(value['source_identity'])
        value['identity_provenance']='EXPLICIT_REGISTRATION'
        value['legacy_aliases']=[r[0] for r in db.execute('SELECT alias FROM legacy_aliases WHERE project_pack_id=? ORDER BY alias',(pid,))]
        summary=db.execute('SELECT COUNT(*),COALESCE(SUM(size_bytes),0),MAX(exported_at) FROM versions WHERE project_pack_id=?',(pid,)).fetchone()
        value.update(version_count=summary[0],size_bytes=summary[1],latest_exported_at=summary[2],
                     integrity='UNKNOWN',completeness='UNKNOWN')
        if value['primary_version_id']:
            primary=db.execute('SELECT integrity,completeness FROM versions WHERE version_id=? AND project_pack_id=?',
                               (value['primary_version_id'],pid)).fetchone()
            if primary is None:raise CatalogError('CATALOG_PRIMARY_VERSION_BROKEN')
            value.update(integrity=primary[0],completeness=primary[1])
        arrivals=Catalog._arrivals(db,pid)
        unseen=[item for item in arrivals if item['seen_at'] is None]
        value.update(new_project=any(item['kind']=='PROJECT' for item in unseen),
                     unseen_version_count=sum(item['kind']=='VERSION' for item in unseen),
                     has_new_arrivals=bool(unseen),arrival_at=max((item['imported_at'] for item in arrivals),default=None))
        return value

    def register_project(self,name,environment,source_identity,project_pack_id=None,legacy_alias=None):
        name=display_project_name(name);environment=_text(environment,'ENVIRONMENT',128)
        identity=_json(source_identity,'SOURCE_IDENTITY')
        if not source_identity:raise CatalogError('CATALOG_EXPLICIT_SOURCE_IDENTITY_REQUIRED')
        if project_pack_id is not None:_uuid(project_pack_id)
        if legacy_alias is not None:_text(legacy_alias,'LEGACY_ALIAS',8192)
        with self._connection(True) as db:
            row=db.execute('SELECT * FROM projects WHERE environment=? AND source_identity=?',(environment,identity)).fetchone()
            if row is not None and project_pack_id is not None and row['project_pack_id']!=project_pack_id:
                raise IdentityConflict('CATALOG_IDENTITY_ALREADY_REGISTERED')
            pid=row['project_pack_id'] if row is not None else project_pack_id or str(uuid.uuid4())
            if row is None:
                if db.execute('SELECT 1 FROM projects WHERE project_pack_id=?',(pid,)).fetchone():
                    raise IdentityConflict('CATALOG_UUID_IDENTITY_CONFLICT')
                now=_now()
                db.execute('INSERT INTO projects VALUES (?,?,?,?,?,?,NULL)',(pid,name,environment,identity,now,now))
                self._audit(db,'REGISTER_PROJECT',pid,dict(identity_provenance='EXPLICIT_REGISTRATION'))
            if legacy_alias is not None:
                prior=db.execute('SELECT project_pack_id FROM legacy_aliases WHERE alias=?',(legacy_alias,)).fetchone()
                if prior is not None and prior[0]!=pid:raise IdentityConflict('CATALOG_LEGACY_ALIAS_CONFLICT')
                if prior is None:
                    db.execute('INSERT INTO legacy_aliases VALUES (?,?,?)',(legacy_alias,pid,'LEGACY_LOOKUP_ONLY'))
                    self._audit(db,'ADD_LEGACY_ALIAS',pid,dict(alias=legacy_alias,provenance='LEGACY_LOOKUP_ONLY'))
            return self._project(db,self._required(db,'projects','project_pack_id',pid))

    def get_project(self,project_pack_id):
        with self._connection() as db:return self._project(db,self._required(db,'projects','project_pack_id',_uuid(project_pack_id)))

    def list_projects(self):
        with self._connection() as db:
            return [self._project(db,row) for row in db.execute('SELECT * FROM projects ORDER BY created_at,project_pack_id').fetchall()]

    def list_projects_with_versions(self):
        """Return the list_projects/list_versions contract from one read snapshot.

        Three bulk queries read the core tables; optional import arrival metadata
        takes one table-existence check and one query. No per-project SQL or
        filesystem reads are performed, including for primary-version summaries.
        """
        with self._connection() as db:
            projects=[dict(r) for r in db.execute('SELECT * FROM projects ORDER BY created_at,project_pack_id')]
            versions=[dict(r) for r in db.execute('SELECT * FROM versions ORDER BY exported_at DESC,version_id')]
            aliases={};arrivals={};grouped={}
            for row in db.execute('SELECT project_pack_id,alias FROM legacy_aliases ORDER BY alias'):
                aliases.setdefault(row[0],[]).append(row[1])
            if self._has_table(db,'catalog_arrivals'):
                for row in db.execute('SELECT * FROM catalog_arrivals'):
                    arrivals.setdefault(row['project_pack_id'],[]).append(dict(row))
            primary={p['project_pack_id']:p['primary_version_id'] for p in projects}
            arrival_versions={a['entity_id']:a for rows in arrivals.values() for a in rows if a['kind']=='VERSION'}
            for v in versions:
                v['locator']=json.loads(v['locator']);v['metadata']=json.loads(v['metadata'])
                v['is_primary']=primary.get(v['project_pack_id'])==v['version_id']
                arrival=arrival_versions.get(v['version_id'])
                v['is_new']=arrival is not None and arrival['seen_at'] is None
                v['imported_at']=arrival['imported_at'] if arrival else None
                grouped.setdefault(v['project_pack_id'],[]).append(v)
            for p in projects:
                pid=p['project_pack_id'];items=grouped.get(pid,[]);seen=arrivals.get(pid,[])
                unseen=[a for a in seen if a['seen_at'] is None]
                p['source_identity']=json.loads(p['source_identity'])
                p.update(identity_provenance='EXPLICIT_REGISTRATION',legacy_aliases=aliases.get(pid,[]),
                         versions=items,version_count=len(items),size_bytes=sum(v['size_bytes'] for v in items),
                         latest_exported_at=max((v['exported_at'] for v in items),default=None),
                         integrity='UNKNOWN',completeness='UNKNOWN',
                         new_project=any(a['kind']=='PROJECT' for a in unseen),
                         unseen_version_count=sum(a['kind']=='VERSION' for a in unseen),
                         has_new_arrivals=bool(unseen),arrival_at=max((a['imported_at'] for a in seen),default=None))
                if p['primary_version_id']:
                    current=next((v for v in items if v['is_primary']),None)
                    if current is None:raise CatalogError('CATALOG_PRIMARY_VERSION_BROKEN')
                    p.update(integrity=current['integrity'],completeness=current['completeness'])
            return projects

    def find_project_by_legacy_alias(self,alias):
        _text(alias,'LEGACY_ALIAS',8192)
        with self._connection() as db:
            row=db.execute('SELECT p.* FROM projects p JOIN legacy_aliases a USING(project_pack_id) WHERE a.alias=?',(alias,)).fetchone()
            return self._project(db,row) if row is not None else None

    def add_legacy_alias(self,project_id,alias,provenance='LEGACY_LOOKUP_ONLY'):
        """Bind an additional lookup alias to an existing Project Pack (fail-closed on conflict)."""
        _uuid(project_id);_text(alias,'LEGACY_ALIAS',8192);_text(provenance,'PROVENANCE',128)
        with self._connection(True) as db:
            self._required(db,'projects','project_pack_id',project_id)
            prior=db.execute('SELECT project_pack_id FROM legacy_aliases WHERE alias=?',(alias,)).fetchone()
            if prior is not None:
                if prior[0]!=project_id:raise IdentityConflict('CATALOG_LEGACY_ALIAS_CONFLICT')
                return False
            db.execute('INSERT INTO legacy_aliases VALUES (?,?,?)',(alias,project_id,provenance))
            self._audit(db,'ADD_LEGACY_ALIAS',project_id,dict(alias=alias,provenance=provenance))
            return True

    def add_version(self,project_id,receipt_sha256,locator,exported_at,size_bytes,integrity,completeness,
                    make_primary=True,version_id=None,metadata=None):
        _uuid(project_id)
        if not isinstance(receipt_sha256,str) or re.fullmatch('[0-9a-f]{64}',receipt_sha256) is None:
            raise CatalogError('CATALOG_RECEIPT_SHA256_REQUIRED')
        locator_json=_json(locator,'LOCATOR');metadata_json=_json({} if metadata is None else metadata,'METADATA',1024*1024)
        def check_paths(value):
            if isinstance(value,dict):
                for key,item in value.items():
                    if key in ('path','relative_path') or key.endswith('_path'):
                        if not isinstance(item,str):raise CatalogError('CATALOG_RELATIVE_PATH_REQUIRED')
                        within(self.root,item)
                    else:check_paths(item)
            elif isinstance(value,list):
                for item in value:check_paths(item)
        check_paths(locator)
        try:
            parsed=datetime.fromisoformat(exported_at.replace('Z','+00:00'))
            if parsed.tzinfo is None:raise ValueError()
            exported_at=parsed.astimezone(timezone.utc).isoformat()
        except (ValueError,TypeError,AttributeError):raise CatalogError('CATALOG_EXPORT_DATE_INVALID') from None
        if type(size_bytes) is not int or size_bytes<0 or size_bytes>9223372036854775807:
            raise CatalogError('CATALOG_SIZE_INVALID')
        if integrity not in ('VERIFIED','UNKNOWN','FAILED','MISSING') or completeness not in ('COMPLETE','PARTIAL','UNKNOWN'):
            raise CatalogError('CATALOG_VERSION_STATUS_INVALID')
        if type(make_primary) is not bool:raise CatalogError('CATALOG_PRIMARY_FLAG_INVALID')
        if version_id is not None:_uuid(version_id)
        with self._connection(True) as db:
            self._required(db,'projects','project_pack_id',project_id)
            existing=db.execute('SELECT * FROM versions WHERE project_pack_id=? AND receipt_sha256=?',(project_id,receipt_sha256)).fetchone()
            if existing is not None:
                if version_id is not None and existing['version_id']!=version_id:raise IdentityConflict('CATALOG_RECEIPT_ALREADY_REGISTERED')
                return self._version(db,existing)
            vid=version_id or str(uuid.uuid4())
            if db.execute('SELECT 1 FROM versions WHERE version_id=?',(vid,)).fetchone():raise IdentityConflict('CATALOG_VERSION_UUID_CONFLICT')
            db.execute('INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (vid,project_id,receipt_sha256,locator_json,exported_at,size_bytes,integrity,completeness,metadata_json,_now()))
            if make_primary:db.execute('UPDATE projects SET primary_version_id=?,updated_at=? WHERE project_pack_id=?',(vid,_now(),project_id))
            self._audit(db,'ADD_VERSION',vid,dict(project_pack_id=project_id,receipt_sha256=receipt_sha256,make_primary=make_primary))
            return self._version(db,self._required(db,'versions','version_id',vid))

    @staticmethod
    def _version(db,row):
        value=dict(row);value['locator']=json.loads(value['locator']);value['metadata']=json.loads(value['metadata'])
        primary=db.execute('SELECT primary_version_id FROM projects WHERE project_pack_id=?',(value['project_pack_id'],)).fetchone()
        value['is_primary']=primary is not None and primary[0]==value['version_id']
        arrival=next((item for item in Catalog._arrivals(db,value['project_pack_id']) if item['entity_id']==value['version_id']),None)
        value['is_new']=arrival is not None and arrival['seen_at'] is None
        value['imported_at']=arrival['imported_at'] if arrival else None
        return value

    @staticmethod
    def _arrivals(db,project_id):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_arrivals'").fetchone() is None:return []
        return [dict(row) for row in db.execute('SELECT * FROM catalog_arrivals WHERE project_pack_id=?',(project_id,))]

    @staticmethod
    def _record_import_arrivals(db,project_id,new_project=False,version_ids=()):
        db.execute('''CREATE TABLE IF NOT EXISTS catalog_arrivals (
          project_pack_id TEXT NOT NULL REFERENCES projects(project_pack_id),entity_id TEXT NOT NULL,
          kind TEXT NOT NULL,imported_at TEXT NOT NULL,seen_at TEXT,
          PRIMARY KEY(project_pack_id,entity_id))''')
        Catalog._required(db,'projects','project_pack_id',project_id)
        entries=[('PROJECT','PROJECT')] if new_project else []
        for vid in version_ids:
            version=Catalog._required(db,'versions','version_id',_uuid(vid))
            if version['project_pack_id']!=project_id:raise IdentityConflict('CATALOG_FOREIGN_ARRIVAL_VERSION')
            entries.append((vid,'VERSION'))
        db.executemany('INSERT OR IGNORE INTO catalog_arrivals VALUES (?,?,?,?,NULL)',
                       [(project_id,eid,kind,_now()) for eid,kind in entries])

    def mark_project_opened(self,project_id,version_id=None):
        _uuid(project_id)
        with self._connection(True) as db:
            self._required(db,'projects','project_pack_id',project_id)
            if version_id is not None:
                version=self._required(db,'versions','version_id',_uuid(version_id))
                if version['project_pack_id']!=project_id:raise IdentityConflict('CATALOG_FOREIGN_OPEN_VERSION')
            if self._arrivals(db,project_id):
                clause='' if version_id is None else " AND entity_id IN ('PROJECT',?)"
                args=(_now(),project_id) if version_id is None else (_now(),project_id,version_id)
                changed=db.execute('UPDATE catalog_arrivals SET seen_at=? WHERE project_pack_id=? AND seen_at IS NULL'+clause,args).rowcount
                if changed:self._audit(db,'OPEN_IMPORTED_PROJECT',project_id,dict(version_id=version_id,cleared=changed))
            return self._project(db,self._required(db,'projects','project_pack_id',project_id))

    def mark_version_opened(self,version_id):
        version=self.get_version(_uuid(version_id))
        self.mark_project_opened(version['project_pack_id'],version_id)
        return self.get_version(version_id)

    def list_versions(self,project_id):
        with self._connection() as db:
            self._required(db,'projects','project_pack_id',_uuid(project_id))
            return [self._version(db,row) for row in db.execute('SELECT * FROM versions WHERE project_pack_id=? ORDER BY exported_at DESC,version_id',(project_id,)).fetchall()]

    def get_version(self,version_id):
        with self._connection() as db:return self._version(db,self._required(db,'versions','version_id',_uuid(version_id)))

    @staticmethod
    def _has_table(db,name):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None

    @staticmethod
    def _ensure_deleted_receipts(db):
        """Lazily create tombstone storage on pre-existing v1 libraries."""
        db.execute('''CREATE TABLE IF NOT EXISTS deleted_receipts (
          receipt_sha256 TEXT PRIMARY KEY, project_pack_id TEXT NOT NULL,
          version_id TEXT NOT NULL, deleted_at TEXT NOT NULL, reason TEXT NOT NULL)''')

    def deleted_receipt_hashes(self):
        """Return suppressed receipt SHA-256 hashes without mutating read-only legacy DBs."""
        with self._connection() as db:
            if not self._has_table(db,'deleted_receipts'):return set()
            return {row[0] for row in db.execute('SELECT receipt_sha256 FROM deleted_receipts')}

    def delete_version(self,project_pack_id,version_id,reason='USER_DELETE_VERSION'):
        """Delete one RAW version, record a receipt tombstone, and clear primary if affected.

        Never silently promotes another version to primary. Commits metadata,
        tombstone, and audit entry in a single SQLite write transaction.
        """
        _uuid(project_pack_id);_uuid(version_id);reason=_text(reason,'REASON',256)
        with self._connection(True) as db:
            project=self._required(db,'projects','project_pack_id',project_pack_id)
            version_row=self._required(db,'versions','version_id',version_id)
            if version_row['project_pack_id']!=project_pack_id:raise IdentityConflict('CATALOG_FOREIGN_DELETE_VERSION')
            version=self._version(db,version_row)
            self._ensure_deleted_receipts(db)
            now=_now()
            db.execute('INSERT OR REPLACE INTO deleted_receipts(receipt_sha256,project_pack_id,version_id,deleted_at,reason) VALUES (?,?,?,?,?)',
                       (version['receipt_sha256'],project_pack_id,version_id,now,reason))
            was_primary=project['primary_version_id']==version_id
            if was_primary:
                db.execute('UPDATE projects SET primary_version_id=NULL,updated_at=? WHERE project_pack_id=?',(now,project_pack_id))
            else:
                db.execute('UPDATE projects SET updated_at=? WHERE project_pack_id=?',(now,project_pack_id))
            if self._has_table(db,'catalog_arrivals'):
                db.execute('DELETE FROM catalog_arrivals WHERE project_pack_id=? AND entity_id=?',(project_pack_id,version_id))
            db.execute('DELETE FROM versions WHERE version_id=? AND project_pack_id=?',(version_id,project_pack_id))
            self._audit(db,'DELETE_VERSION',version_id,dict(project_pack_id=project_pack_id,
                        receipt_sha256=version['receipt_sha256'],was_primary=was_primary,reason=reason))
            return version

    def delete_project(self,project_pack_id,reason='USER_DELETE_PROJECT'):
        """Delete a Project Pack and all its versions, recording receipt tombstones.

        Cleans project membership and link rows (`system_members`, `doc_links`,
        `doc_primary_documents`, `legacy_aliases`, `catalog_arrivals`), while
        leaving `doc_documents`, `doc_revisions`, `doc_blobs`, and systems intact.
        """
        _uuid(project_pack_id);reason=_text(reason,'REASON',256)
        with self._connection(True) as db:
            project_row=self._required(db,'projects','project_pack_id',project_pack_id)
            project=self._project(db,project_row)
            versions=[self._version(db,row) for row in db.execute(
                'SELECT * FROM versions WHERE project_pack_id=? ORDER BY exported_at DESC,version_id',(project_pack_id,)).fetchall()]
            self._ensure_deleted_receipts(db)
            now=_now()
            if versions:
                db.executemany('INSERT OR REPLACE INTO deleted_receipts(receipt_sha256,project_pack_id,version_id,deleted_at,reason) VALUES (?,?,?,?,?)',
                               [(v['receipt_sha256'],project_pack_id,v['version_id'],now,reason) for v in versions])
            db.execute('DELETE FROM system_members WHERE project_pack_id=?',(project_pack_id,))
            db.execute('DELETE FROM legacy_aliases WHERE project_pack_id=?',(project_pack_id,))
            if self._has_table(db,'catalog_arrivals'):
                db.execute('DELETE FROM catalog_arrivals WHERE project_pack_id=?',(project_pack_id,))
            if self._has_table(db,'doc_primary_documents'):
                db.execute('DELETE FROM doc_primary_documents WHERE project_pack_id=?',(project_pack_id,))
            if self._has_table(db,'doc_links'):
                db.execute('DELETE FROM doc_links WHERE project_pack_id=?',(project_pack_id,))
            db.execute('DELETE FROM versions WHERE project_pack_id=?',(project_pack_id,))
            db.execute('DELETE FROM projects WHERE project_pack_id=?',(project_pack_id,))
            self._audit(db,'DELETE_PROJECT',project_pack_id,dict(
                display_name=project['display_name'],environment=project['environment'],
                version_ids=[v['version_id'] for v in versions],
                receipt_sha256s=[v['receipt_sha256'] for v in versions],reason=reason))
            return dict(project,versions=versions)

    def merge_projects(self,source_project_id,target_project_id):
        """Merge all RAW versions, aliases, systems, and PDF links from source into target.

        Physical RAW bytes on disk are never copied, moved, or deleted. Fails closed
        when environments differ or when the source Project Pack is referenced by the
        currently active Search Index snapshot.
        """
        source_id=_uuid(source_project_id);target_id=_uuid(target_project_id)
        if source_id==target_id:raise IdentityConflict('CATALOG_MERGE_SAME_PROJECT')
        from .pack_index import get_active_index
        active=get_active_index(self)
        if active:
            active_pids=set()
            for field in ('selections','requested_selections','retained_source_selections','raw_source_coverage','document_sources'):
                for item in active.get(field) or ():
                    if item.get('project_pack_id'):active_pids.add(item['project_pack_id'])
            for item in (active.get('navigation') or {}).get('projects') or ():
                if item.get('project_pack_id'):active_pids.add(item['project_pack_id'])
            if source_id in active_pids:
                raise CatalogError('CATALOG_MERGE_BLOCKED_BY_ACTIVE_INDEX')
        with self._connection(True) as db:
            source=self._project(db,self._required(db,'projects','project_pack_id',source_id))
            target=self._project(db,self._required(db,'projects','project_pack_id',target_id))
            if source['environment']!=target['environment']:
                raise IdentityConflict('CATALOG_MERGE_ENVIRONMENT_MISMATCH')
            source_versions=[self._version(db,r) for r in db.execute('SELECT * FROM versions WHERE project_pack_id=? ORDER BY exported_at,version_id',(source_id,)).fetchall()]
            target_shas={r[0] for r in db.execute('SELECT receipt_sha256 FROM versions WHERE project_pack_id=?',(target_id,)).fetchall()}
            moved_versions=[];skipped_duplicates=[]
            for v in source_versions:
                if v['receipt_sha256'] in target_shas:
                    db.execute('DELETE FROM versions WHERE version_id=?',(v['version_id'],))
                    skipped_duplicates.append(v['version_id'])
                else:
                    db.execute('UPDATE versions SET project_pack_id=? WHERE version_id=?',(target_id,v['version_id']))
                    target_shas.add(v['receipt_sha256'])
                    moved_versions.append(v['version_id'])
            if not target.get('primary_version_id') and moved_versions:
                chosen=source.get('primary_version_id') if source.get('primary_version_id') in moved_versions else moved_versions[-1]
                db.execute('UPDATE projects SET primary_version_id=? WHERE project_pack_id=?',(chosen,target_id))
            moved_aliases=[r[0] for r in db.execute('SELECT alias FROM legacy_aliases WHERE project_pack_id=?',(source_id,)).fetchall()]
            db.execute('UPDATE legacy_aliases SET project_pack_id=? WHERE project_pack_id=?',(target_id,source_id))
            db.execute('INSERT OR IGNORE INTO system_members(system_id,project_pack_id) SELECT system_id,? FROM system_members WHERE project_pack_id=?',(target_id,source_id))
            db.execute('DELETE FROM system_members WHERE project_pack_id=?',(source_id,))
            if self._has_table(db,'doc_links'):
                db.execute('INSERT OR IGNORE INTO doc_links(project_pack_id,document_id,primary_revision_id) SELECT ?,document_id,primary_revision_id FROM doc_links WHERE project_pack_id=?',(target_id,source_id))
                db.execute('DELETE FROM doc_links WHERE project_pack_id=?',(source_id,))
            if self._has_table(db,'doc_primary_documents'):
                db.execute('INSERT OR IGNORE INTO doc_primary_documents(project_pack_id,category,subcategory,document_id,updated_at) SELECT ?,category,subcategory,document_id,updated_at FROM doc_primary_documents WHERE project_pack_id=?',(target_id,source_id))
                db.execute('DELETE FROM doc_primary_documents WHERE project_pack_id=?',(source_id,))
            if self._has_table(db,'catalog_arrivals'):
                if moved_versions:
                    placeholders=','.join('?' for _ in moved_versions)
                    db.execute(f"INSERT OR IGNORE INTO catalog_arrivals(project_pack_id,entity_id,kind,imported_at,seen_at) SELECT ?,entity_id,kind,imported_at,seen_at FROM catalog_arrivals WHERE project_pack_id=? AND kind='VERSION' AND entity_id IN ({placeholders})",(target_id,source_id,*moved_versions))
                db.execute('DELETE FROM catalog_arrivals WHERE project_pack_id=?',(source_id,))
            now=_now()
            db.execute('UPDATE projects SET updated_at=? WHERE project_pack_id=?',(now,target_id))
            db.execute('DELETE FROM projects WHERE project_pack_id=?',(source_id,))
            self._audit(db,'MERGE_PROJECT',target_id,dict(
                source_project_pack_id=source_id,
                source_display_name=source['display_name'],
                target_display_name=target['display_name'],
                moved_version_ids=moved_versions,
                skipped_duplicate_version_ids=skipped_duplicates,
                moved_aliases=moved_aliases,
            ))
            merged=self._project(db,self._required(db,'projects','project_pack_id',target_id))
            return dict(
                target=merged,
                source_display_name=source['display_name'],
                target_display_name=target['display_name'],
                moved_count=len(moved_versions),
                duplicate_count=len(skipped_duplicates),
            )

    def set_primary_version(self,project_id,version_id):
        _uuid(project_id);_uuid(version_id)
        with self._connection(True) as db:
            project=self._required(db,'projects','project_pack_id',project_id)
            version=self._required(db,'versions','version_id',version_id)
            if version['project_pack_id']!=project_id:raise IdentityConflict('CATALOG_FOREIGN_PRIMARY_VERSION')
            if project['primary_version_id']!=version_id:
                db.execute('UPDATE projects SET primary_version_id=?,updated_at=? WHERE project_pack_id=?',(version_id,_now(),project_id))
                self._audit(db,'SET_PRIMARY_VERSION',project_id,dict(version_id=version_id))
            return self._project(db,self._required(db,'projects','project_pack_id',project_id))

    @staticmethod
    def _system(db,row):
        value=dict(row);value.pop('name_key',None);value['schema_version']=1
        value['member_project_pack_ids']=[r[0] for r in db.execute('SELECT project_pack_id FROM system_members WHERE system_id=? ORDER BY project_pack_id',(value['system_id'],))]
        return value

    def _save_system(self,system_id,name,member_ids,create):
        name=_name(name)
        if not isinstance(member_ids,(list,tuple,set)):raise CatalogError('CATALOG_MEMBERS_REQUIRED')
        members=sorted({_uuid(pid) for pid in member_ids})
        if create and not members:raise CatalogError('CATALOG_NEW_SYSTEM_NEEDS_MEMBER')
        with self._connection(True) as db:
            if not create:self._required(db,'systems','system_id',system_id)
            duplicate=db.execute('SELECT system_id FROM systems WHERE name_key=?',(name.casefold(),)).fetchone()
            if duplicate is not None and duplicate[0]!=system_id:raise NameConflict('CATALOG_SYSTEM_NAME_CONFLICT')
            for pid in members:self._required(db,'projects','project_pack_id',pid)
            now=_now()
            if create:db.execute('INSERT INTO systems VALUES (?,?,?,?,?)',(system_id,name,name.casefold(),now,now))
            else:
                db.execute('UPDATE systems SET display_name=?,name_key=?,updated_at=? WHERE system_id=?',(name,name.casefold(),now,system_id))
                db.execute('DELETE FROM system_members WHERE system_id=?',(system_id,))
            db.executemany('INSERT INTO system_members VALUES (?,?)',[(system_id,pid) for pid in members])
            self._audit(db,'CREATE_SYSTEM' if create else 'UPDATE_SYSTEM',system_id,dict(display_name=name,member_project_pack_ids=members))
            return self._system(db,self._required(db,'systems','system_id',system_id))

    def create_system(self,name,member_ids):return self._save_system(str(uuid.uuid4()),name,member_ids,True)

    def ensure_auto_system(self,system_id,name,member_ids,*,provenance='AUTO_S7P_CLASSIC_STARTER'):
        """Create or verify a provenance-backed automatic System Pack without clobbering user edits.

        Invariants:
        - If the user previously deleted this automatic system (recorded in ``audit`` as
          ``DELETE_SYSTEM`` for ``system_id``), never silently recreate it.
        - If any existing System Pack already contains every project in ``member_ids``,
          return that system untouched instead of creating a duplicate.
        - If ``name`` collides with an unrelated System Pack, append a clean disambiguator.
        """
        _uuid(system_id)
        if not isinstance(member_ids,(list,tuple,set)):raise CatalogError('CATALOG_MEMBERS_REQUIRED')
        members=sorted({_uuid(pid) for pid in member_ids})
        if not members:raise CatalogError('CATALOG_NEW_SYSTEM_NEEDS_MEMBER')
        member_set=set(members)
        with self._connection(True) as db:
            # Respect explicit operator deletion of this auto-linked system.
            deleted=db.execute("SELECT 1 FROM audit WHERE operation='DELETE_SYSTEM' AND entity_id=? LIMIT 1",(system_id,)).fetchone()
            if deleted is not None:return None
            # All requested members must already exist in this catalog.
            for pid in members:self._required(db,'projects','project_pack_id',pid)
            # Do not duplicate if any existing system already links all these members.
            for row in db.execute('SELECT * FROM systems ORDER BY created_at,system_id').fetchall():
                existing=self._system(db,row)
                if member_set<=set(existing['member_project_pack_ids']):
                    return existing
            # If the deterministic auto system exists (e.g. edited manually), leave manual edits alone.
            prior_row=db.execute('SELECT * FROM systems WHERE system_id=?',(system_id,)).fetchone()
            if prior_row is not None:
                manual_edit=db.execute("SELECT 1 FROM audit WHERE operation='UPDATE_SYSTEM' AND entity_id=? LIMIT 1",(system_id,)).fetchone()
                if manual_edit is not None:
                    return self._system(db,prior_row)
                existing_members=set(self._system(db,prior_row)['member_project_pack_ids'])
                merged=sorted(existing_members|member_set)
                now=_now()
                db.execute('UPDATE systems SET updated_at=? WHERE system_id=?',(now,system_id))
                db.execute('DELETE FROM system_members WHERE system_id=?',(system_id,))
                db.executemany('INSERT INTO system_members VALUES (?,?)',[(system_id,pid) for pid in merged])
                self._audit(db,'AUTO_LINK_SYSTEM',system_id,dict(display_name=prior_row['display_name'],member_project_pack_ids=merged,provenance=provenance))
                return self._system(db,self._required(db,'systems','system_id',system_id))
            # Pick a valid, conflict-free display name.
            raw_base=re.sub(r'[<>:"/\\|?*]+','_',str(name or '').strip()).strip(' .') or f'System_{system_id[:8]}'
            candidates=(raw_base[:220],f'{raw_base[:195]} (PLC + STARTER)',f'{raw_base[:200]}_{system_id[:8]}')
            chosen=None
            for candidate in candidates:
                try:
                    valid=_name(candidate)
                except CatalogError:
                    continue
                if db.execute('SELECT 1 FROM systems WHERE name_key=?',(valid.casefold(),)).fetchone() is None:
                    chosen=valid;break
            if chosen is None:
                chosen=_name(f'System_{system_id[:8]}')
            now=_now()
            db.execute('INSERT INTO systems VALUES (?,?,?,?,?)',(system_id,chosen,chosen.casefold(),now,now))
            db.executemany('INSERT INTO system_members VALUES (?,?)',[(system_id,pid) for pid in members])
            self._audit(db,'AUTO_LINK_SYSTEM',system_id,dict(display_name=chosen,member_project_pack_ids=members,provenance=provenance))
            return self._system(db,self._required(db,'systems','system_id',system_id))

    def update_system(self,system_id,name,member_ids):return self._save_system(_uuid(system_id),name,member_ids,False)

    def delete_system(self,system_id):
        _uuid(system_id)
        with self._connection(True) as db:
            system=self._system(db,self._required(db,'systems','system_id',system_id))
            db.execute('DELETE FROM systems WHERE system_id=?',(system_id,))
            self._audit(db,'DELETE_SYSTEM',system_id,system)
            return system

    def list_systems(self):
        with self._connection() as db:
            return [self._system(db,row) for row in db.execute('SELECT * FROM systems ORDER BY created_at,system_id').fetchall()]

    def get_system(self,system_id):
        with self._connection() as db:return self._system(db,self._required(db,'systems','system_id',_uuid(system_id)))

    def list_audit(self):
        with self._connection() as db:
            result=[]
            for row in db.execute('SELECT * FROM audit ORDER BY sequence'):
                item=dict(row);item['details']=json.loads(item['details']);result.append(item)
            return result
