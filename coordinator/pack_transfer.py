"""Checked, bounded RAW Project/System ZIP transfer; no Siemens operations.

Identity is UUID plus exact explicit registration provenance, never a name.
Selected PDF revisions travel with shared byte deduplication. Index data stays
separate, and all selection gaps are explicit in the manifest and import result.
"""
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import unicodedata
import uuid
import zipfile

from .files import atomic_json, canonical, digest, no_links, read_json, source_path, within
from .pack_catalog import Catalog, CatalogError, display_project_name, _json, _name, _now, _text, _uuid

SCHEMA='factory-exporter-transfer-v1'
MANIFEST='TRANSFER_MANIFEST.json'
MAX_MEMBERS=50000
MAX_MEMBER_BYTES=512*1024**2
MAX_TOTAL_BYTES=8*1024**3
MAX_MANIFEST_BYTES=16*1024**2


class TransferError(ValueError):pass
class TransferCancelled(TransferError):pass


def _cancel(cancel):
    if cancel is not None and cancel():raise TransferCancelled('TRANSFER_CANCELLED')


def _progress(callback,**values):
    if callback is not None:callback(**values)


def _catalog(value):return value if isinstance(value,Catalog) else Catalog(value)


def _path(value):
    if (not isinstance(value,str) or not value or '\\' in value or ':' in value
            or PurePosixPath(value).is_absolute() or value.endswith('/')
            or any(p in ('','.','..') or p.endswith((' ','.'))
                   or re.search(r'[<>"|?*\x00-\x1f]',p)
                   or re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)',p,re.I)
                   for p in value.split('/'))):
        raise TransferError('TRANSFER_UNSAFE_RELATIVE_PATH')
    return value


def _sha(value):
    if not isinstance(value,str) or re.fullmatch('[0-9a-f]{64}',value) is None:raise TransferError('TRANSFER_SHA256_INVALID')
    return value


def _size(value,limit=MAX_MEMBER_BYTES):
    if type(value) is not int or not 0<=value<=limit:raise TransferError('TRANSFER_SIZE_LIMIT')
    return value


def _json_pairs(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise TransferError('TRANSFER_DUPLICATE_JSON_KEY')
        result[key]=value
    return result


def _portable_files(catalog,version):
    locator=version['locator']
    if locator.get('kind')!='portable_bundle':raise TransferError('TRANSFER_LEGACY_RESOLVER_REQUIRED')
    path=within(catalog.root,locator['manifest_path']);doc=read_json(path,MAX_MANIFEST_BYTES)
    if doc.get('schema')!='factory-portable-raw-v1' or doc.get('version_id')!=version['version_id']:
        raise TransferError('TRANSFER_PORTABLE_MANIFEST_CONTEXT')
    if locator.get('manifest_sha256') and digest(path)!=locator['manifest_sha256']:
        raise TransferError('TRANSFER_PORTABLE_MANIFEST_CHANGED')
    return [dict(relative_path=item['relative_path'],source=within(path.parent,item['path']),
                 sha256=item['sha256'],bytes=item['bytes'],
                 **({'original_member':item['original_member']} if 'original_member' in item else {})) for item in doc['files']]


def _export_documents(catalog,selected,all_history,revision_ids=None,selections=None,system_ids=(),system_selections=None):
    documents=[];sources=[];warnings=[];seen=set()
    explicit=None if revision_ids is None else {_uuid(rid) for rid in revision_ids};found=set()
    scoped=None;found_pairs=set();selected_systems=set(system_ids);system_scoped=None;found_system_pairs=set()
    if selections is not None:
        if not isinstance(selections,dict) or explicit is not None:raise TransferError('TRANSFER_DOCUMENT_SELECTION_AMBIGUOUS')
        scoped={_uuid(pid):{_uuid(rid) for rid in ids} for pid,ids in selections.items()}
        if not set(scoped).issubset(selected):raise TransferError('TRANSFER_FOREIGN_DOCUMENT_PROJECT_SELECTION')
    if system_selections is not None:
        if not isinstance(system_selections,dict) or explicit is not None:raise TransferError('TRANSFER_DOCUMENT_SELECTION_AMBIGUOUS')
        system_scoped={_uuid(sid):{_uuid(rid) for rid in ids} for sid,ids in system_selections.items()}
        if not set(system_scoped).issubset(selected_systems):raise TransferError('TRANSFER_FOREIGN_DOCUMENT_SYSTEM_SELECTION')
    with catalog._connection() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='doc_links'").fetchone() is None:
            if explicit or scoped and any(scoped.values()) or system_scoped and any(system_scoped.values()):raise TransferError('TRANSFER_FOREIGN_DOCUMENT_REVISION_SELECTION')
            return documents,sources,warnings
        links=[dict(row) for row in db.execute('SELECT * FROM doc_links') if row['project_pack_id'] in selected]
        from .pack_documents import Documents
        system_links=[dict(row) for row in db.execute('SELECT * FROM doc_system_links') if row['system_id'] in selected_systems] if Documents._system_schema_ready(db) else []
        for did in sorted({link['document_id'] for link in links+system_links}):
            doc_links=[link for link in links if link['document_id']==did]
            doc_system_links=[link for link in system_links if link['document_id']==did]
            row=catalog._required(db,'doc_documents','document_id',did)
            available=[dict(r) for r in db.execute('''SELECT r.*,b.relative_path,b.size_bytes,b.page_count,b.pdf_validation
                  FROM doc_revisions r JOIN doc_blobs b USING(sha256) WHERE document_id=? ORDER BY created_at,revision_id''',(did,))]
            available_ids={r['revision_id'] for r in available}
            def chosen(link,key,mapping):
                if mapping is not None:return available_ids&mapping.get(link[key],set())
                if explicit is not None:return available_ids&explicit
                return available_ids if all_history else {link['primary_revision_id']}&available_ids
            project_choices=[(link,chosen(link,'project_pack_id',scoped)) for link in doc_links]
            system_choices=[(link,chosen(link,'system_id',system_scoped)) for link in doc_system_links]
            if explicit is None and not all_history:
                for owner_key,choices,mapping in (('project_pack_id',project_choices,scoped),('system_id',system_choices,system_scoped)):
                    if mapping is None:
                        warnings.extend('PDF_WITHOUT_SELECTED_PRIMARY:'+did+':'+owner_key+':'+link[owner_key] for link,ids in choices if not ids)
            wanted=set().union(*(ids for link,ids in project_choices+system_choices))
            revisions=[r for r in available if r['revision_id'] in wanted]
            if not revisions:
                continue
            selected_ids={r['revision_id'] for r in revisions};found.update(selected_ids)
            outgoing_links=[]
            for link,for_project in project_choices:
                if not for_project:continue
                found_pairs.update((link['project_pack_id'],rid) for rid in for_project)
                outgoing_links.append(dict(link,primary_revision_id=link['primary_revision_id'] if link['primary_revision_id'] in for_project else None,
                                           selected_revision_ids=sorted(for_project)))
            outgoing_system_links=[]
            for link,for_system in system_choices:
                if not for_system:continue
                found_system_pairs.update((link['system_id'],rid) for rid in for_system)
                outgoing_system_links.append(dict(link,primary_revision_id=link['primary_revision_id'] if link['primary_revision_id'] in for_system else None,
                                                  selected_revision_ids=sorted(for_system)))
            outgoing=dict(row);outgoing.update(revisions=[],links=outgoing_links)
            if outgoing_system_links:outgoing['system_links']=outgoing_system_links
            for revision in revisions:
                source=within(catalog.root,revision['relative_path']);pin=_sha(revision['sha256']);length=_size(revision['size_bytes'])
                if source.stat().st_size!=length or digest(source)!=pin:raise TransferError('TRANSFER_PDF_BYTES_CHANGED')
                arc='documents/'+pin+'.pdf'
                outgoing['revisions'].append({key:revision[key] for key in ('revision_id','sha256','source_name','created_at')}|
                                             dict(archive_path=arc,bytes=length))
                if pin not in seen:
                    owner=outgoing_links[0]['project_pack_id'] if outgoing_links else 'system:'+outgoing_system_links[0]['system_id']
                    sources.append((source,arc,pin,length,owner));seen.add(pin)
            documents.append(outgoing)
    if explicit is not None and found!=explicit:raise TransferError('TRANSFER_FOREIGN_DOCUMENT_REVISION_SELECTION')
    if scoped is not None and found_pairs!={(pid,rid) for pid,ids in scoped.items() for rid in ids}:
        raise TransferError('TRANSFER_FOREIGN_DOCUMENT_REVISION_SELECTION')
    if system_scoped is not None and found_system_pairs!={(sid,rid) for sid,ids in system_scoped.items() for rid in ids}:
        raise TransferError('TRANSFER_FOREIGN_DOCUMENT_REVISION_SELECTION')
    return documents,sources,warnings


def export_packs(catalog,archive,project_ids,version_ids=None,system_ids=None,resolver=None,cancel=None,progress=None,
                 document_revision_ids=None,include_raw=True,include_documents=True,document_selections=None,system_document_selections=None):
    catalog=_catalog(catalog);archive=no_links(archive)
    if type(include_raw) is not bool or type(include_documents) is not bool or not (include_raw or include_documents):
        raise TransferError('TRANSFER_CONTENT_SELECTION_REQUIRED')
    if not include_documents and (document_revision_ids or document_selections or system_document_selections):raise TransferError('TRANSFER_DOCUMENTS_DISABLED')
    if archive.exists():raise TransferError('TRANSFER_ARCHIVE_ALREADY_EXISTS')
    selected={_uuid(pid) for pid in project_ids};systems=[]
    for sid in system_ids or ():
        system=catalog.get_system(_uuid(sid));systems.append(system);selected.update(system['member_project_pack_ids'])
    if not selected and not systems:raise TransferError('TRANSFER_NO_PROJECTS_SELECTED')
    all_history=version_ids in ('all','all_history') if isinstance(version_ids,str) else False
    explicit=None if version_ids is None or all_history else {_uuid(vid) for vid in version_ids}
    found=set();projects=[];sources=[]
    for pid in sorted(selected):
        _cancel(cancel);project=catalog.get_project(pid);versions=catalog.list_versions(pid)
        if not include_raw:chosen=[]
        elif all_history:chosen=versions
        elif explicit is not None:chosen=[v for v in versions if v['version_id'] in explicit]
        else:chosen=[v for v in versions if v['version_id']==project['primary_version_id']]
        if include_raw and not chosen and explicit is None:raise TransferError('TRANSFER_SELECTED_PROJECT_HAS_NO_SELECTED_VERSION')
        outgoing={key:project[key] for key in ('project_pack_id','display_name','environment','source_identity')}
        outgoing['primary_version_id']=project['primary_version_id'] if any(v['version_id']==project['primary_version_id'] for v in chosen) else None
        outgoing['versions']=[]
        outgoing['raw_selected']=bool(chosen)
        for version in chosen:
            found.add(version['version_id'])
            refs=_portable_files(catalog,version) if version['locator'].get('kind')=='portable_bundle' else resolver(version) if resolver else _portable_files(catalog,version)
            if not isinstance(refs,list) or not refs:raise TransferError('TRANSFER_EMPTY_VERSION_PAYLOAD')
            output={key:version[key] for key in ('version_id','receipt_sha256','exported_at','size_bytes','integrity','completeness','metadata')}
            output['files']=[];names=set()
            for item in refs:
                logical=_path(item['relative_path']);key=unicodedata.normalize('NFC',logical).casefold()
                if key in names:raise TransferError('TRANSFER_PAYLOAD_PATH_COLLISION')
                names.add(key);source=no_links(item['source'])
                pin=_sha(item['sha256']);length=_size(item['bytes'])
                if not source.is_file() or source.stat().st_size!=length:raise TransferError('TRANSFER_SOURCE_SIZE_CHANGED: '+str(source)+'; версия '+version['version_id'])
                arc='payload/'+version['version_id']+'/'+logical
                output['files'].append(dict(relative_path=logical,archive_path=arc,sha256=pin,bytes=length,
                    **({'original_member':_text(item['original_member'],'ORIGINAL_MEMBER',16384)} if 'original_member' in item else {})))
                sources.append((source,arc,pin,length,pid))
            outgoing['versions'].append(output)
        projects.append(outgoing)
    if include_raw and explicit is not None and found!=explicit:raise TransferError('TRANSFER_FOREIGN_VERSION_SELECTION')
    documents,pdf_sources,pdf_warnings=_export_documents(catalog,selected,all_history,document_revision_ids,document_selections,
        [s['system_id'] for s in systems],system_document_selections) if include_documents else ([],[],[])
    from .document_preferences import export_preferences
    preferences=export_preferences(catalog,selected,[doc['document_id'] for doc in documents],system_ids=[s['system_id'] for s in systems])
    outgoing_document_links={(link['project_pack_id'],doc['document_id']) for doc in documents for link in doc['links']}
    preferences['primary_documents']=[row for row in preferences['primary_documents'] if (row['project_pack_id'],row['document_id']) in outgoing_document_links]
    outgoing_system_links={(link['system_id'],doc['document_id']) for doc in documents for link in doc.get('system_links',[])}
    if 'system_primary_documents' in preferences:
        preferences['system_primary_documents']=[row for row in preferences['system_primary_documents'] if (row['system_id'],row['document_id']) in outgoing_system_links]
    sources.extend(pdf_sources)
    if not sources:raise TransferError('TRANSFER_NO_SELECTED_CONTENT')
    document_projects={link['project_pack_id'] for document in documents for link in document['links']}
    metadata_projects={pid for s in systems if any(sid==s['system_id'] for sid,did in outgoing_system_links) for pid in s['member_project_pack_ids']}
    if any(not project['versions'] and project['project_pack_id'] not in document_projects|metadata_projects for project in projects):
        raise TransferError('TRANSFER_SELECTED_PROJECT_HAS_NO_CONTENT')
    manifest=dict(schema=SCHEMA,archive_id=str(uuid.uuid4()),origin_library_id=catalog.library_id,created_at=_now(),selection_complete=not pdf_warnings,
                  projects=projects,systems=systems,indexes_included=False,raw_included=any(project['versions'] for project in projects),raw_requested=include_raw,documents_requested=include_documents,
                  documents_included=bool(documents),documents=documents,
                  document_preferences=preferences,
                  document_selection='NONE' if not include_documents else 'PER_OWNER_EXPLICIT' if system_document_selections is not None else 'PER_PROJECT_EXPLICIT' if document_selections is not None else 'EXPLICIT' if document_revision_ids is not None else 'ALL_HISTORY' if all_history else 'OWNER_PRIMARY_REVISIONS' if systems else 'PROJECT_PRIMARY_REVISIONS',
                  warnings=pdf_warnings+['COPILOT_INDEX_NOT_INCLUDED'])
    if len(sources)+1>MAX_MEMBERS or sum(ref[3] for ref in sources)>MAX_TOTAL_BYTES:raise TransferError('TRANSFER_SIZE_LIMIT')
    data=canonical(manifest)+b'\n'
    if len(data)>MAX_MANIFEST_BYTES:raise TransferError('TRANSFER_MANIFEST_SIZE_LIMIT')
    archive.parent.mkdir(parents=True,exist_ok=True);no_links(archive)
    fd,temporary=tempfile.mkstemp(prefix='.transfer-',suffix='.part',dir=archive.parent);os.close(fd)
    try:
        with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_DEFLATED,allowZip64=True) as bundle:
            bundle.writestr(MANIFEST,data)
            grouped={project['project_pack_id']:[] for project in projects}
            for ref in sources:grouped.setdefault(ref[4],[]).append(ref)
            for number,(owner,refs) in enumerate(grouped.items()):
                pid=None if owner.startswith('system:') else owner
                context=dict(project_id=pid,**({'system_id':owner[7:]} if pid is None else {}))
                total=sum(ref[3] for ref in refs);current=0
                for source,arc,pin,length,_ in refs:
                    _cancel(cancel);hasher=hashlib.sha256();copied=0
                    with source.open('rb') as stream,bundle.open(arc,'w',force_zip64=True) as output:
                        while True:
                            _cancel(cancel);chunk=stream.read(1024*1024)
                            if not chunk:break
                            copied+=len(chunk);current+=len(chunk)
                            if copied>length:raise TransferError('TRANSFER_SOURCE_CHANGED: '+str(source)+'; '+arc)
                            hasher.update(chunk);output.write(chunk)
                            _progress(progress,stage='EXPORT',**context,overall_done=number,overall_total=len(grouped),current_bytes=current,current_total_bytes=total)
                    if copied!=length or hasher.hexdigest()!=pin:raise TransferError('TRANSFER_SOURCE_CHANGED: '+str(source)+'; '+arc)
                _progress(progress,stage='EXPORT',**context,overall_done=number+1,overall_total=len(grouped),current_bytes=current,current_total_bytes=total)
        _cancel(cancel)
        checked=inspect_archive(temporary,cancel,progress)
        os.link(temporary,archive)
        return dict(archive_path=str(archive),archive_sha256=checked['archive_sha256'],project_count=len(projects),
                    version_count=sum(len(p['versions']) for p in projects),warnings=manifest['warnings'])
    finally:Path(temporary).unlink(missing_ok=True)


def _inspect(path,cancel=None,progress=None):
    _cancel(cancel);path=no_links(path);before=path.stat();hasher=hashlib.sha256();read=0
    with path.open('rb') as source:
        while True:
            _cancel(cancel);chunk=source.read(1024*1024)
            if not chunk:break
            hasher.update(chunk);read+=len(chunk)
            _progress(progress,stage='VERIFY',project_id='',overall_done=0,overall_total=0,current_bytes=read,current_total_bytes=before.st_size)
    archive_sha=hasher.hexdigest()
    try:
        with zipfile.ZipFile(path) as bundle:
            infos=bundle.infolist()
            if not 0<len(infos)<=MAX_MEMBERS:raise TransferError('TRANSFER_MEMBER_COUNT_LIMIT')
            names={};folded=set();total=0
            for info in infos:
                _cancel(cancel)
                name=_path(info.filename);key=unicodedata.normalize('NFC',name).casefold()
                if name in names or key in folded:raise TransferError('TRANSFER_DUPLICATE_OR_CASE_COLLISION')
                if stat.S_IFMT(info.external_attr>>16)==stat.S_IFLNK or info.external_attr&0x400 or info.flag_bits&1:
                    raise TransferError('TRANSFER_LINK_OR_ENCRYPTED_ENTRY')
                if info.compress_type not in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED):raise TransferError('TRANSFER_COMPRESSION_UNSUPPORTED')
                _size(info.file_size,MAX_MANIFEST_BYTES if name==MANIFEST else MAX_MEMBER_BYTES)
                total+=info.file_size
                if total>MAX_TOTAL_BYTES:raise TransferError('TRANSFER_SIZE_LIMIT')
                names[name]=info;folded.add(key)
            if MANIFEST not in names:raise TransferError('TRANSFER_MANIFEST_MISSING')
            manifest=json.loads(bundle.read(MANIFEST).decode('utf-8-sig'),object_pairs_hook=_json_pairs,
                                parse_constant=lambda _:(_ for _ in ()).throw(TransferError('TRANSFER_NONFINITE_JSON')))
            if (not isinstance(manifest,dict) or manifest.get('schema')!=SCHEMA
                    or manifest.get('indexes_included') is not False or type(manifest.get('documents_included')) is not bool):
                raise TransferError('TRANSFER_SCHEMA_UNSUPPORTED')
            if type(manifest.get('raw_included',True)) is not bool:raise TransferError('TRANSFER_RAW_SELECTION_INVALID')
            _uuid(manifest['archive_id']);_uuid(manifest['origin_library_id'])
            projects=manifest['projects'];systems=manifest['systems']
            if not isinstance(projects,list) or not isinstance(systems,list) or not projects and not systems:raise TransferError('TRANSFER_PROJECT_SET')
            pids=set();vids=set();expected={MANIFEST};payload_total=0
            for number,project in enumerate(projects):
                if not isinstance(project,dict):raise TransferError('TRANSFER_PROJECT_INVALID')
                pid=_uuid(project['project_pack_id']);display_project_name(project['display_name']);_text(project['environment'],'ENVIRONMENT',128)
                if pid in pids:raise TransferError('TRANSFER_DUPLICATE_PROJECT')
                pids.add(pid)
                if not isinstance(project['source_identity'],dict) or not project['source_identity']:raise TransferError('TRANSFER_SOURCE_IDENTITY_MISSING')
                _json(project['source_identity'],'SOURCE_IDENTITY')
                versions=project['versions'];project_vids=set()
                if not isinstance(versions,list) or not versions and manifest.get('raw_included',True) and project.get('raw_selected') is not False:
                    raise TransferError('TRANSFER_VERSION_SET')
                if 'raw_selected' in project and project['raw_selected'] is not bool(versions):raise TransferError('TRANSFER_PROJECT_RAW_SELECTION_INVALID')
                if versions and manifest.get('raw_included',True) is False:raise TransferError('TRANSFER_DISABLED_RAW_PRESENT')
                for version in versions:
                    vid=_uuid(version['version_id']);_sha(version['receipt_sha256']);_json(version['metadata'],'VERSION_METADATA',1024*1024)
                    if vid in vids:raise TransferError('TRANSFER_DUPLICATE_VERSION')
                    vids.add(vid);project_vids.add(vid)
                    if version['integrity'] not in ('VERIFIED','UNKNOWN','FAILED','MISSING') or version['completeness'] not in ('COMPLETE','PARTIAL','UNKNOWN'):
                        raise TransferError('TRANSFER_VERSION_STATUS')
                    _size(version['size_bytes'],MAX_TOTAL_BYTES)
                    date=datetime.fromisoformat(version['exported_at'].replace('Z','+00:00'))
                    if date.tzinfo is None:raise TransferError('TRANSFER_EXPORT_DATE_INVALID')
                    files=version['files'];logical_names=set()
                    if not isinstance(files,list) or not files:raise TransferError('TRANSFER_PAYLOAD_SET')
                    for item in files:
                        logical=_path(item['relative_path']);arc=_path(item['archive_path']);pin=_sha(item['sha256']);length=_size(item['bytes'])
                        if 'original_member' in item:_text(item['original_member'],'ORIGINAL_MEMBER',16384)
                        key=unicodedata.normalize('NFC',logical).casefold()
                        if key in logical_names or arc!='payload/'+vid+'/'+logical or arc in expected or arc not in names:
                            raise TransferError('TRANSFER_PAYLOAD_MEMBERSHIP')
                        logical_names.add(key);expected.add(arc)
                        if names[arc].file_size!=length:raise TransferError('TRANSFER_PAYLOAD_SIZE_CHANGED')
                        hasher=hashlib.sha256();read=0
                        with bundle.open(names[arc]) as stream:
                            while True:
                                _cancel(cancel);chunk=stream.read(1024*1024)
                                if not chunk:break
                                read+=len(chunk)
                                if read>length:raise TransferError('TRANSFER_PAYLOAD_SIZE_CHANGED')
                                hasher.update(chunk)
                                _progress(progress,stage='VERIFY',project_id=pid,overall_done=number,overall_total=len(projects),current_bytes=read,current_total_bytes=length)
                        if read!=length or hasher.hexdigest()!=pin:raise TransferError('TRANSFER_PAYLOAD_HASH_CHANGED')
                        payload_total+=length
                if project.get('primary_version_id') is not None and project['primary_version_id'] not in project_vids:
                    raise TransferError('TRANSFER_PRIMARY_VERSION_CONTEXT')
            sids=set()
            for system in systems:
                sid=_uuid(system['system_id']);_name(system['display_name']);members=system['member_project_pack_ids']
                if sid in sids or not isinstance(members,list) or any(pid not in pids for pid in members):raise TransferError('TRANSFER_SYSTEM_MEMBERSHIP')
                sids.add(sid)
            documents=manifest.get('documents',[]);dids=set();rids=set();pdf_pins={};document_systems=set()
            if not isinstance(documents,list) or bool(documents)!=manifest['documents_included']:raise TransferError('TRANSFER_DOCUMENT_SET')
            for document in documents:
                did=_uuid(document['document_id']);_name(document['display_name'])
                if did in dids:raise TransferError('TRANSFER_DUPLICATE_DOCUMENT')
                dids.add(did);doc_rids=set()
                for revision in document['revisions']:
                    rid=_uuid(revision['revision_id']);pin=_sha(revision['sha256']);length=_size(revision['bytes']);arc=_path(revision['archive_path'])
                    if rid in rids or arc!='documents/'+pin+'.pdf' or arc not in names or names[arc].file_size!=length:
                        raise TransferError('TRANSFER_PDF_MEMBERSHIP')
                    rids.add(rid);doc_rids.add(rid)
                    if arc in pdf_pins:
                        if pdf_pins[arc]!=(pin,length):raise TransferError('TRANSFER_PDF_PIN_CONFLICT')
                    else:
                        expected.add(arc);pdf_pins[arc]=(pin,length);hasher=hashlib.sha256();read=0
                        with bundle.open(names[arc]) as stream:
                            while True:
                                _cancel(cancel);chunk=stream.read(1024*1024)
                                if not chunk:break
                                read+=len(chunk)
                                if read>length:raise TransferError('TRANSFER_PDF_SIZE_CHANGED')
                                hasher.update(chunk)
                        if read!=length or hasher.hexdigest()!=pin:raise TransferError('TRANSFER_PDF_HASH_CHANGED')
                        payload_total+=length
                if not doc_rids:raise TransferError('TRANSFER_EMPTY_DOCUMENT')
                linked=set()
                for link in document['links']:
                    if link['project_pack_id'] not in pids or link['project_pack_id'] in linked or link['document_id']!=did:
                        raise TransferError('TRANSFER_DOCUMENT_LINK')
                    linked.add(link['project_pack_id'])
                    if link['primary_revision_id'] is not None and link['primary_revision_id'] not in doc_rids:
                        raise TransferError('TRANSFER_PDF_PRIMARY_CONTEXT')
                    if 'selected_revision_ids' in link:
                        selected_revisions=link['selected_revision_ids']
                        if not isinstance(selected_revisions,list) or not selected_revisions or not set(selected_revisions).issubset(doc_rids):
                            raise TransferError('TRANSFER_PDF_PROJECT_REVISION_SCOPE')
                        if link['primary_revision_id'] is not None and link['primary_revision_id'] not in selected_revisions:
                            raise TransferError('TRANSFER_PDF_PRIMARY_CONTEXT')
                linked_systems=set();system_links=document.get('system_links',[])
                if not isinstance(system_links,list):raise TransferError('TRANSFER_DOCUMENT_SYSTEM_LINK')
                for link in system_links:
                    sid=_uuid(link['system_id'])
                    if sid not in sids or sid in linked_systems or link['document_id']!=did:raise TransferError('TRANSFER_DOCUMENT_SYSTEM_LINK')
                    linked_systems.add(sid);document_systems.add(sid)
                    if link['primary_revision_id'] is not None and link['primary_revision_id'] not in doc_rids:raise TransferError('TRANSFER_PDF_PRIMARY_CONTEXT')
                    if 'selected_revision_ids' in link:
                        selected_revisions=link['selected_revision_ids']
                        if not isinstance(selected_revisions,list) or not selected_revisions or not set(selected_revisions).issubset(doc_rids):raise TransferError('TRANSFER_PDF_SYSTEM_REVISION_SCOPE')
                        if link['primary_revision_id'] is not None and link['primary_revision_id'] not in selected_revisions:raise TransferError('TRANSFER_PDF_PRIMARY_CONTEXT')
                if not linked and not linked_systems:raise TransferError('TRANSFER_UNATTACHED_DOCUMENT')
            linked_projects={link['project_pack_id'] for doc in documents for link in doc['links']}
            metadata_projects={pid for system in systems if system['system_id'] in document_systems for pid in system['member_project_pack_ids']}
            if any(not project['versions'] and project['project_pack_id'] not in linked_projects|metadata_projects for project in projects):
                raise TransferError('TRANSFER_EMPTY_PROJECT_CONTENT')
            preferences=manifest.get('document_preferences')
            if preferences is not None:
                from .document_preferences import SCHEMA as PREFS_SCHEMA,_category,_subcategory
                if not isinstance(preferences,dict) or preferences.get('schema')!=PREFS_SCHEMA:raise TransferError('TRANSFER_DOCUMENT_PREFERENCES_SCHEMA')
                categories=preferences.get('document_categories');primaries=preferences.get('primary_documents')
                if not isinstance(categories,list) or not isinstance(primaries,list):raise TransferError('TRANSFER_DOCUMENT_PREFERENCES_ROWS')
                seen_categories=set();seen_primaries=set()
                links={(link['project_pack_id'],doc['document_id']) for doc in documents for link in doc['links']}
                for row in categories:
                    did=_uuid(row['document_id']);_category(row['category']);_subcategory(row.get('subcategory',''))
                    if did not in dids or did in seen_categories:raise TransferError('TRANSFER_DOCUMENT_CATEGORY_CONTEXT')
                    seen_categories.add(did)
                for row in primaries:
                    pid=_uuid(row['project_pack_id']);did=_uuid(row['document_id']);category=_category(row['category']);sub=_subcategory(row.get('subcategory',''))
                    key=(pid,category,sub)
                    if (pid,did) not in links or key in seen_primaries:raise TransferError('TRANSFER_PRIMARY_DOCUMENT_CONTEXT')
                    seen_primaries.add(key)
                system_primaries=preferences.get('system_primary_documents',[])
                if not isinstance(system_primaries,list):raise TransferError('TRANSFER_DOCUMENT_PREFERENCES_ROWS')
                system_links={(link['system_id'],doc['document_id']) for doc in documents for link in doc.get('system_links',[])};seen_system_primaries=set()
                for row in system_primaries:
                    sid=_uuid(row['system_id']);did=_uuid(row['document_id']);category=_category(row['category']);sub=_subcategory(row.get('subcategory',''))
                    key=(sid,category,sub)
                    if (sid,did) not in system_links or key in seen_system_primaries:raise TransferError('TRANSFER_PRIMARY_SYSTEM_DOCUMENT_CONTEXT')
                    seen_system_primaries.add(key)
            if expected!=set(names):raise TransferError('TRANSFER_UNDECLARED_MEMBERS')
            if expected=={MANIFEST}:raise TransferError('TRANSFER_NO_SELECTED_CONTENT')
        after=path.stat()
        if (before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_ino):
            raise TransferError('TRANSFER_ARCHIVE_CHANGED_DURING_VERIFICATION')
        return dict(verified=True,manifest=manifest,archive_sha256=archive_sha,archive_bytes=after.st_size,
                    total_payload_bytes=payload_total,project_count=len(projects),version_count=len(vids),conflicts_status='NOT_COMPARED_TO_LIBRARY')
    except (zipfile.BadZipFile,KeyError,TypeError,AttributeError,UnicodeError,RecursionError,json.JSONDecodeError) as error:
        raise TransferError('TRANSFER_ARCHIVE_INVALID: '+str(error)) from error


def inspect_archive(path,cancel=None,progress=None):return _inspect(path,cancel,progress)


def _journal(catalog,archive_sha,policy,pid,target_id=None,status=None,details=None):
    with catalog._connection(True) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS transfer_journal (archive_sha256 TEXT NOT NULL,policy TEXT NOT NULL,
         origin_project_id TEXT NOT NULL,target_project_id TEXT NOT NULL,status TEXT NOT NULL,updated_at TEXT NOT NULL,
         details TEXT NOT NULL,PRIMARY KEY(archive_sha256,policy,origin_project_id))''')
        row=db.execute('SELECT * FROM transfer_journal WHERE archive_sha256=? AND policy=? AND origin_project_id=?',(archive_sha,policy,pid)).fetchone()
        if row is not None and status is None:return dict(row)
        if target_id is not None:
            db.execute('INSERT OR REPLACE INTO transfer_journal VALUES (?,?,?,?,?,?,?)',
                       (archive_sha,policy,pid,target_id,status or 'STAGING',_now(),_json(details or {},'TRANSFER_JOURNAL')))
        return dict(row) if row is not None else None


def _published_manifest(catalog,local_id,files):
    folder=within(catalog.root,'RAW/versions/'+local_id);manifest_path=within(folder,'MANIFEST.json')
    if not manifest_path.is_file():raise TransferError('TRANSFER_EXISTING_PUBLICATION_INCOMPLETE')
    doc=read_json(manifest_path,MAX_MANIFEST_BYTES)
    if doc.get('schema')!='factory-portable-raw-v1' or doc.get('version_id')!=local_id or doc.get('files')!=files:
        raise TransferError('TRANSFER_IMMUTABLE_PUBLICATION_CONFLICT')
    for item in files:
        member=within(folder,item['path'])
        if not member.is_file() or member.stat().st_size!=item['bytes'] or digest(member)!=item['sha256']:
            raise TransferError('TRANSFER_PUBLISHED_BYTES_CHANGED')
    return manifest_path


def _import_documents(catalog,bundle,manifest,report,allow_documents,cancel,progress):
    if not manifest.get('documents'):return
    from .pack_documents import Documents, _pdf_info
    service=Documents(catalog);service._ensure_schema()
    if any(document.get('system_links') for document in manifest['documents']):service._ensure_system_schema()
    for document in manifest['documents']:
        did=document['document_id']
        links=[link for link in document['links'] if link['project_pack_id'] in report['project_map'] and link['project_pack_id'] in allow_documents]
        system_links=[link for link in document.get('system_links',[]) if link['system_id'] in report['system_map']]
        if not links and not system_links:continue
        # A skipped owner must not import revisions selected only for that owner.
        allowed_revisions=set().union(*(set(link.get('selected_revision_ids',[r['revision_id'] for r in document['revisions']])) for link in links+system_links))
        try:
            _cancel(cancel);staging=within(catalog.root,'Documents/.transfer-staging');staging.mkdir(parents=True,exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='pdf-',dir=staging) as stage:
                stage=no_links(stage);prepared=[]
                for revision in document['revisions']:
                    if revision['revision_id'] not in allowed_revisions:continue
                    _cancel(cancel);pin=revision['sha256'];path=within(stage,pin+'.pdf');hasher=hashlib.sha256();read=0
                    with bundle.open(revision['archive_path']) as source,path.open('xb') as output:
                        while True:
                            _cancel(cancel);chunk=source.read(1024*1024)
                            if not chunk:break
                            read+=len(chunk)
                            if read>revision['bytes']:raise TransferError('TRANSFER_PDF_SIZE_CHANGED')
                            hasher.update(chunk);output.write(chunk)
                        output.flush();os.fsync(output.fileno())
                    if read!=revision['bytes'] or hasher.hexdigest()!=pin:raise TransferError('TRANSFER_PDF_HASH_CHANGED')
                    with path.open('rb') as source:
                        if b'%PDF-' not in source.read(1024):raise TransferError('TRANSFER_PDF_HEADER_MISSING')
                    pages,validation=_pdf_info(path);prepared.append((revision,path,pages,validation))
                _cancel(cancel)
                added_revisions=0
                with catalog._connection(True) as db:
                    if db.execute('SELECT 1 FROM doc_documents WHERE document_id=?',(did,)).fetchone() is None:
                        db.execute('INSERT INTO doc_documents VALUES (?,?,?)',(did,document['display_name'],_now()))
                    revision_map={}
                    for revision,path,pages,validation in prepared:
                        pin=revision['sha256'];relative='Documents/objects/'+pin[:2]+'/'+pin+'.pdf';target=service._blob_path(pin,relative)
                        blob=db.execute('SELECT * FROM doc_blobs WHERE sha256=?',(pin,)).fetchone()
                        if blob is not None:service._check_blob(dict(blob))
                        else:
                            target.parent.mkdir(parents=True,exist_ok=True)
                            if target.exists():
                                if target.stat().st_size!=revision['bytes'] or digest(target)!=pin:raise TransferError('TRANSFER_PDF_IMMUTABLE_CONFLICT')
                            else:os.link(path,target)
                            db.execute('INSERT INTO doc_blobs VALUES (?,?,?,?,?)',(pin,relative,revision['bytes'],pages,validation))
                        prior=db.execute('SELECT revision_id FROM doc_revisions WHERE document_id=? AND sha256=?',(did,pin)).fetchone()
                        if prior is not None:rid=prior[0]
                        else:
                            rid=revision['revision_id']
                            if db.execute('SELECT 1 FROM doc_revisions WHERE revision_id=?',(rid,)).fetchone():raise TransferError('TRANSFER_PDF_REVISION_UUID_CONFLICT')
                            db.execute('INSERT INTO doc_revisions VALUES (?,?,?,?,?,?)',(rid,did,pin,revision['source_name'],
                                        'transfer:'+report['archive_sha256'],revision['created_at']))
                            added_revisions+=1
                        revision_map[revision['revision_id']]=rid
                    for link in links:
                        target_pid=report['project_map'][link['project_pack_id']]
                        # Preserve every existing project-specific PDF choice.
                        db.execute('INSERT OR IGNORE INTO doc_links VALUES (?,?,?)',
                                   (target_pid,did,revision_map.get(link['primary_revision_id'])))
                    for link in system_links:
                        target_sid=report['system_map'][link['system_id']]
                        db.execute('INSERT OR IGNORE INTO doc_system_links VALUES (?,?,?)',
                                   (target_sid,did,revision_map.get(link['primary_revision_id'])))
                    catalog._audit(db,'IMPORT_DOCUMENT_PACK',did,dict(archive_sha256=report['archive_sha256'],project_pack_ids=[report['project_map'][l['project_pack_id']] for l in links],
                        system_ids=[report['system_map'][l['system_id']] for l in system_links]))
            report['imported_documents']+=1
            report['added_document_revisions']+=added_revisions
            report['document_map'][did]=did
            _progress(progress,stage='DOCUMENTS_REGISTERED',overall_done=len(manifest['projects']),overall_total=len(manifest['projects']),current_bytes=0,current_total_bytes=0)
        except TransferCancelled:report['cancelled']=True;break
        except (ValueError,OSError,KeyError,zipfile.BadZipFile) as error:report['errors'].append(dict(document_id=did,message=str(error)))


def _import_systems(catalog,manifest,report,selected_policy,cancel):
    """Publish exact logical groups before their direct document links.

    Existing local labels/membership and primary choices are never overwritten.
    No member receives a system PDF link implicitly.
    """
    for system in manifest['systems']:
        try:
            _cancel(cancel)
            members=[report['project_map'][pid] for pid in system['member_project_pack_ids']]
            fork=any(selected_policy(pid)=='separate' for pid in system['member_project_pack_ids'])
            sid=system['system_id'] if not fork else str(uuid.uuid5(uuid.UUID(catalog.library_id),report['archive_sha256']+'|system|'+system['system_id']))
            with catalog._connection(True) as db:
                if db.execute('SELECT 1 FROM systems WHERE system_id=?',(sid,)).fetchone() is None:
                    name=system['display_name']
                    if db.execute('SELECT 1 FROM systems WHERE name_key=?',(name.casefold(),)).fetchone():name=name[:230]+' · '+sid[:8]
                    now=_now();db.execute('INSERT INTO systems VALUES (?,?,?,?,?)',(sid,name,name.casefold(),now,now))
                    db.executemany('INSERT INTO system_members VALUES (?,?)',[(sid,pid) for pid in sorted(set(members))])
                    catalog._audit(db,'IMPORT_SYSTEM_PACK',sid,dict(archive_sha256=report['archive_sha256'],member_project_pack_ids=members))
                    report['imported_systems']+=1
            report['system_map'][system['system_id']]=sid
        except TransferCancelled:report['cancelled']=True;break
        except (ValueError,OSError,KeyError) as error:report['errors'].append(dict(system_id=system['system_id'],message=str(error)))


def import_packs(catalog,archive,policy='skip',cancel=None,progress=None,expected_archive_sha256=None):
    catalog=_catalog(catalog)
    policies=('skip','replace_primary','separate','history')
    if isinstance(policy,dict):
        for key,value in policy.items():
            _uuid(key)
            if value not in policies:raise TransferError('TRANSFER_POLICY_INVALID')
    elif policy not in policies:raise TransferError('TRANSFER_POLICY_INVALID')
    selected_policy=lambda pid:policy.get(pid,'skip') if isinstance(policy,dict) else policy
    report=dict(imported_projects=0,added_versions=0,skipped_projects=0,errors=[],cancelled=False,project_map={},warnings=[],
                imported_documents=0,added_document_revisions=0,document_map={},system_map={},imported_systems=0)
    try:inspection=_inspect(archive,cancel,progress)
    except TransferCancelled:return {**report,'cancelled':True,'status':'CANCELLED'}
    manifest=inspection['manifest'];archive_sha=inspection['archive_sha256'];projects=manifest['projects']
    if expected_archive_sha256 is not None and archive_sha!=_sha(expected_archive_sha256):
        raise TransferError('TRANSFER_ARCHIVE_CHANGED_SINCE_REVIEW')
    report['archive_sha256']=archive_sha;allow_documents=set()
    report['warnings']=manifest.get('warnings',[])
    with zipfile.ZipFile(no_links(archive)) as bundle:
        for number,project in enumerate(projects):
            pid=project['project_pack_id'];target_id=pid;project_policy=selected_policy(pid)
            try:
                _cancel(cancel);previous=_journal(catalog,archive_sha,project_policy,pid)
                target_id=previous['target_project_id'] if previous else str(uuid.uuid4()) if project_policy=='separate' else pid
                identity=({'kind':'transfer_fork','archive_sha256':archive_sha,'origin_project_pack_id':pid,
                           'origin_source_identity':project['source_identity']} if project_policy=='separate' else project['source_identity'])
                existing=next((p for p in catalog.list_projects() if p['project_pack_id']==target_id),None)
                if existing is not None and (existing['environment']!=project['environment'] or canonical(existing['source_identity'])!=canonical(identity)):
                    raise TransferError('TRANSFER_PROJECT_UUID_IDENTITY_CONFLICT')
                if existing is not None and (project_policy=='skip' or previous and previous['status']=='COMPLETE'):
                    if project_policy!='skip' or previous and previous['status']=='COMPLETE':allow_documents.add(pid)
                    report['skipped_projects']+=1;report['project_map'][pid]=target_id;continue
                _journal(catalog,archive_sha,project_policy,pid,target_id,'STAGING')
                known={v['receipt_sha256']:v for v in catalog.list_versions(target_id)} if existing else {}
                project_current=0;project_total=sum(item['bytes'] for version in project['versions'] if version['receipt_sha256'] not in known for item in version['files'])
                plans=[];version_map={}
                staging_root=within(catalog.root,'Catalog/.transfer-staging');staging_root.mkdir(parents=True,exist_ok=True)
                with tempfile.TemporaryDirectory(prefix='import-',dir=staging_root) as stage:
                    stage=no_links(stage)
                    for version in project['versions']:
                        _cancel(cancel);remote_id=version['version_id']
                        if version['receipt_sha256'] in known:
                            version_map[remote_id]=known[version['receipt_sha256']]['version_id'];continue
                        local_id=(str(uuid.uuid5(uuid.UUID(catalog.library_id),archive_sha+'|'+target_id+'|'+remote_id))
                                  if project_policy=='separate' else remote_id)
                        version_map[remote_id]=local_id;folder=within(stage,local_id);folder.mkdir()
                        files=[];current=0;total=sum(i['bytes'] for i in version['files'])
                        for item in version['files']:
                            _cancel(cancel);stored='payload/'+item['relative_path'];destination=within(folder,stored)
                            destination.parent.mkdir(parents=True,exist_ok=True);hasher=hashlib.sha256();copied=0
                            with bundle.open(item['archive_path']) as source,destination.open('xb') as output:
                                while True:
                                    _cancel(cancel);chunk=source.read(1024*1024)
                                    if not chunk:break
                                    copied+=len(chunk)
                                    if copied>item['bytes']:raise TransferError('TRANSFER_PAYLOAD_SIZE_CHANGED')
                                    hasher.update(chunk);output.write(chunk);current+=len(chunk);project_current+=len(chunk)
                                    _progress(progress,stage='COPY',project_id=pid,overall_done=number,overall_total=len(projects),current_bytes=project_current,current_total_bytes=project_total)
                                output.flush();os.fsync(output.fileno())
                            if copied!=item['bytes'] or hasher.hexdigest()!=item['sha256']:raise TransferError('TRANSFER_PAYLOAD_HASH_CHANGED')
                            files.append(dict(relative_path=item['relative_path'],path=stored,sha256=item['sha256'],bytes=item['bytes'],
                              **({'original_member':item['original_member']} if 'original_member' in item else {})))
                        atomic_json(within(folder,'MANIFEST.json'),dict(schema='factory-portable-raw-v1',version_id=local_id,files=files),immutable=True)
                        _cancel(cancel);target=within(catalog.root,'RAW/versions/'+local_id);target.parent.mkdir(parents=True,exist_ok=True)
                        if target.exists():published=_published_manifest(catalog,local_id,files)
                        else:
                            os.rename(folder,target);published=_published_manifest(catalog,local_id,files)
                        plans.append((version,local_id,published,files))
                    _cancel(cancel)
                    with catalog._connection(True) as db:
                        current=db.execute('SELECT * FROM projects WHERE project_pack_id=?',(target_id,)).fetchone()
                        created=current is None
                        if created:
                            now=_now();db.execute('INSERT INTO projects VALUES (?,?,?,?,?,?,NULL)',
                              (target_id,project['display_name'],project['environment'],_json(identity,'SOURCE_IDENTITY'),now,now))
                        elif current['source_identity']!=_json(identity,'SOURCE_IDENTITY') or current['environment']!=project['environment']:
                            raise TransferError('TRANSFER_PROJECT_UUID_IDENTITY_CONFLICT')
                        added=0;new_version_ids=[]
                        for version,local_id,published,files in plans:
                            if db.execute('SELECT 1 FROM versions WHERE version_id=?',(local_id,)).fetchone():
                                raise TransferError('TRANSFER_VERSION_UUID_CONFLICT')
                            metadata={**version['metadata'],'transfer_provenance':dict(archive_sha256=archive_sha,
                                      origin_library_id=manifest['origin_library_id'],origin_project_pack_id=pid,
                                      origin_version_id=version['version_id'],source_size_bytes=version['size_bytes'])}
                            metadata.pop('receipt_reference',None)
                            receipts=[item for item in files if Path(item['relative_path']).name.casefold()=='receipt.json'
                                      and item['sha256']==version['receipt_sha256']]
                            if len(receipts)>1:raise TransferError('TRANSFER_RECEIPT_AMBIGUOUS')
                            if receipts:
                                receipt=receipts[0];source=within(published.parent,receipt['path'])
                                relative_receipt='Catalog/Receipts/'+version['receipt_sha256']+'.json'
                                owned=within(catalog.root,relative_receipt);owned.parent.mkdir(parents=True,exist_ok=True)
                                if owned.exists():
                                    if owned.stat().st_size!=receipt['bytes'] or digest(owned)!=receipt['sha256']:
                                        raise TransferError('TRANSFER_RECEIPT_IMMUTABLE_CONFLICT')
                                else:os.link(source,owned)
                                metadata['receipt_reference']=dict(path=relative_receipt,sha256=receipt['sha256'])
                            locator=dict(kind='portable_bundle',manifest_path=published.relative_to(source_path(catalog.root)).as_posix(),manifest_sha256=digest(published))
                            db.execute('INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?)',(local_id,target_id,version['receipt_sha256'],
                              _json(locator,'LOCATOR'),datetime.fromisoformat(version['exported_at'].replace('Z','+00:00')).astimezone(timezone.utc).isoformat(),sum(i['bytes'] for i in files),version['integrity'],
                              version['completeness'],_json(metadata,'METADATA',1024*1024),_now()));added+=1;new_version_ids.append(local_id)
                        catalog._record_import_arrivals(db,target_id,created,new_version_ids)
                        primary=version_map.get(project.get('primary_version_id'))
                        if primary and (created or project_policy=='replace_primary'):
                            db.execute('UPDATE projects SET primary_version_id=?,updated_at=? WHERE project_pack_id=?',(primary,_now(),target_id))
                        catalog._audit(db,'IMPORT_PROJECT_PACK',target_id,dict(archive_sha256=archive_sha,policy=project_policy,added_versions=added))
                        db.execute('UPDATE transfer_journal SET status=?,updated_at=?,details=? WHERE archive_sha256=? AND policy=? AND origin_project_id=?',
                           ('COMPLETE',_now(),_json(dict(version_map=version_map),'TRANSFER_JOURNAL'),archive_sha,project_policy,pid))
                report['imported_projects']+=1;report['added_versions']+=added;report['project_map'][pid]=target_id;allow_documents.add(pid)
                _progress(progress,stage='REGISTERED',project_id=pid,overall_done=number+1,overall_total=len(projects),current_bytes=0,current_total_bytes=0)
            except TransferCancelled:
                report['cancelled']=True;break
            except (OSError,ValueError,KeyError,zipfile.BadZipFile) as error:
                report['errors'].append(dict(project_pack_id=pid,message=str(error)))
                _journal(catalog,archive_sha,project_policy,pid,target_id,'FAILED',dict(message=str(error)))
        if not report['cancelled']:_import_systems(catalog,manifest,report,selected_policy,cancel)
        if not report['cancelled']:_import_documents(catalog,bundle,manifest,report,allow_documents,cancel,progress)
    if not report['cancelled']:
        if manifest.get('document_preferences'):
            from .document_preferences import import_preferences
            try:report['document_preferences']=import_preferences(catalog,manifest['document_preferences'],report['project_map'],report['document_map'],overwrite=False,system_map=report['system_map'])
            except (ValueError,OSError,KeyError) as error:report['errors'].append(dict(scope='DOCUMENT_PREFERENCES',message=str(error)))
    report['status']='CANCELLED' if report['cancelled'] else 'PARTIAL' if report['errors'] or manifest.get('selection_complete') is False else 'COMPLETE'
    return report
