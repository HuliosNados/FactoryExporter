"""Checked in-memory Classic path projection for an explicitly selected bundle.

Original Windows paths are lexical provenance only: no old drive, project,
workspace or output is opened. Immutable CSV/RAW/receipt bytes are never changed.
"""
import json
import ntpath
from datetime import datetime
from pathlib import PureWindowsPath

from coordinator.classic_legacy import path_key
from coordinator.classic_native_reader import is_classic_direct_request
from coordinator.contracts import sha, uid
from coordinator.files import canonical, within
from factory_desktop.workers.cancellation import check_cancelled
from .classic_history import _read_pinned, _program_folder, RECEIPT_LIMIT


def _pairs(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError('PORTABLE_CLASSIC_DUPLICATE_JSON_KEY')
        result[key]=value
    return result


def _pinned_json(path,pin,limit):
    value=json.loads(_read_pinned(path,pin,limit).decode('utf-8-sig'),object_pairs_hook=_pairs)
    if not isinstance(value,dict):raise ValueError('PORTABLE_CLASSIC_JSON_OBJECT_REQUIRED')
    return value


def _old_path(value):
    """Parse Windows provenance without any filesystem call or dot collapsing."""
    if not isinstance(value,str) or not value or any(ord(c)<32 for c in value):
        raise ValueError('PORTABLE_CLASSIC_ORIGINAL_PATH_INVALID')
    value=value.replace('/','\\')
    if value.startswith('\\\\?\\UNC\\'):value='\\\\'+value[8:]
    elif value.startswith('\\\\?\\'):value=value[4:]
    if value.startswith('\\\\.\\'):raise ValueError('PORTABLE_CLASSIC_PATH_NAMESPACE')
    drive,tail=ntpath.splitdrive(value)
    if (not drive or not tail.startswith('\\') or any(part in ('.','..') or ':' in part
            or part.endswith((' ','.')) for part in tail.split('\\') if part)):
        raise ValueError('PORTABLE_CLASSIC_ORIGINAL_PATH_INVALID')
    path=PureWindowsPath(value)
    if not path.is_absolute():raise ValueError('PORTABLE_CLASSIC_ORIGINAL_PATH_NOT_ABSOLUTE')
    return path


def _relative_original(value,output):
    try:relative=_old_path(value).relative_to(output)
    except ValueError as error:raise ValueError('PORTABLE_CLASSIC_FOREIGN_OUTPUT_PREFIX') from error
    if not relative.parts:raise ValueError('PORTABLE_CLASSIC_FILE_REQUIRED')
    return relative.as_posix()


def project_record(pack,version):
    """Small display record; source paths remain informational, never read."""
    source=(version.get('metadata') or {}).get('legacy_source') or {}
    return dict(id=pack['project_pack_id'],name=pack['display_name'],format='STEP7_CLASSIC',
                version=source.get('exact_version') or 'CLASSIC_INSTALLED',path='',machine='',
                metadata=dict(pack_version_id=version['version_id'],identity_scope='REGISTERED_PROJECT_PACK'))


def _portable_prior(catalog,pack,version,files):
    """Return a conventional prior plus CSV/adaptation hooks for lazy readers.

    Manifest and both receipt copies are re-pinned at construction. Complete
    one-to-one metadata membership is checked without reading all RAW contents;
    existing readers verify each member's bytes when the component is requested.
    """
    check_cancelled()
    saved=catalog.get_version(version['version_id'])
    if (saved['project_pack_id']!=pack['project_pack_id'] or version['project_pack_id']!=pack['project_pack_id']
            or saved['receipt_sha256']!=version['receipt_sha256'] or canonical(saved['locator'])!=canonical(version['locator'])
            or saved['metadata'].get('receipt_reference')!=version['metadata'].get('receipt_reference')
            or version['locator'].get('kind')!='portable_bundle'):
        raise ValueError('PORTABLE_CLASSIC_SELECTED_VERSION_CONTEXT')
    locator=version['locator'];manifest_path=within(catalog.root,locator['manifest_path'])
    if files is not None:files.watch(manifest_path)
    manifest=_pinned_json(manifest_path,locator['manifest_sha256'],RECEIPT_LIMIT)
    if manifest.get('schema')!='factory-portable-raw-v1' or manifest.get('version_id')!=version['version_id']:
        raise ValueError('PORTABLE_CLASSIC_MANIFEST_CONTEXT')
    reference=version['metadata']['receipt_reference']
    if reference['sha256']!=version['receipt_sha256']:raise ValueError('PORTABLE_CLASSIC_RECEIPT_REFERENCE')
    receipt_path=within(catalog.root,reference['path'])
    if files is not None:files.watch(receipt_path)
    receipt=_pinned_json(receipt_path,version['receipt_sha256'],RECEIPT_LIMIT)
    request=receipt['request'];result=receipt['result']
    if (receipt.get('schema')!='factory-job-receipt-v2' or receipt.get('execution_kind')!='NATIVE'
            or receipt.get('audit',{}).get('kind')!='NATIVE' or receipt.get('audit',{}).get('verified') is not True
            or receipt.get('job_id')!=request.get('request_id') or not is_classic_direct_request(request)
            or result.get('schema')!='factory-classic-legacy-result-v1' or result.get('direct_output') is not True
            or result.get('source_mode')!='ORIGINAL' or result.get('source_unchanged') is not True
            or result.get('cleanup_proven') is not True or path_key(result['source_path'])!=path_key(request['source']['path'])):
        raise ValueError('PORTABLE_CLASSIC_RECEIPT_CONTEXT')
    receipt_job=uid(receipt['job_id']);old_output=_old_path(result['output_path'])
    destination=_old_path(request['delivery']['destination'])
    if old_output==destination or not old_output.is_relative_to(destination):
        raise ValueError('PORTABLE_CLASSIC_OUTPUT_CONTEXT')
    original={}
    for item in result['raw_files']:
        check_cancelled();relative=_relative_original(item['path'],old_output);key=path_key(item['path'])
        sha(item['sha256'])
        if key in original or type(item['bytes']) is not int or item['bytes']<0:
            raise ValueError('PORTABLE_CLASSIC_RECEIPT_MEMBER_SET')
        original[key]=(item,relative)
    output=within(manifest_path.parent,'payload');members={};logical={};seen=set();receipt_refs=[]
    for ref in manifest['files']:
        check_cancelled();relative=ref['relative_path'];path=within(manifest_path.parent,ref['path'])
        if ref['path']!='payload/'+relative or path_key(path) in members:
            raise ValueError('PORTABLE_CLASSIC_STORED_FILE_MAP')
        if relative=='RECEIPT.json':
            if ref.get('original_member')!='RECEIPT.json':raise ValueError('PORTABLE_CLASSIC_INCLUDED_RECEIPT')
            receipt_refs.append(ref)
            if ref['sha256']!=version['receipt_sha256']:raise ValueError('PORTABLE_CLASSIC_INCLUDED_RECEIPT')
            if files is not None:files.watch(path)
            data=_read_pinned(path,ref['sha256'],RECEIPT_LIMIT)
            if len(data)!=ref['bytes']:raise ValueError('PORTABLE_CLASSIC_INCLUDED_RECEIPT_SIZE')
            continue
        origin=_old_path(ref['original_member']);key=path_key(origin)
        if key in seen or key not in original:raise ValueError('PORTABLE_CLASSIC_UNPROVEN_ORIGINAL_MEMBER')
        expected,original_relative=original[key]
        if (path_key(relative)!=path_key(original_relative) or _relative_original(str(origin),old_output)!=original_relative
                or ref['sha256']!=expected['sha256'] or ref['bytes']!=expected['bytes']
                or type(ref['bytes']) is not int or path_key(path)!=path_key(within(output,relative))):
            raise ValueError('PORTABLE_CLASSIC_MEMBER_PIN_OR_PATH')
        seen.add(key)
        info=dict(path=str(path),sha256=expected['sha256'],bytes=expected['bytes'],original_member=ref['original_member'],relative_path=relative)
        members[path_key(path)]=info;logical[path_key(relative)]=info
    if seen!=set(original) or len(receipt_refs)!=1:
        raise ValueError('PORTABLE_CLASSIC_INCOMPLETE_MEMBER_MAP')

    def read_member(relative,limit):
        check_cancelled();path=within(output,relative);member=members[path_key(path)]
        data=_read_pinned(path,member['sha256'],limit)
        if len(data)!=member['bytes']:raise ValueError('PORTABLE_CLASSIC_MEMBER_SIZE_CHANGED')
        return data

    if files is not None:files.watch(within(output,'STEP7_EXPORT_COMPLETE.json'))
    marker=json.loads(read_member('STEP7_EXPORT_COMPLETE.json',256*1024).decode('utf-8-sig'),object_pairs_hook=_pairs)
    if (not isinstance(marker,dict) or marker.get('RunId')!=result['run_id']
            or marker.get('RunStartedUtc')!=result['run_started_utc']
            or path_key(marker.get('ProjectPath',''))!=path_key(request['source']['path'])):
        raise ValueError('PORTABLE_CLASSIC_COMPLETE_MARKER_CONTEXT')
    total,exported,protected,remaining=(marker.get('ExpectedUserBlocks'),result.get('exported'),result.get('protected'),result.get('remaining'))
    if (not all(type(n) is int and n>=0 for n in (total,exported,protected,remaining))
            or marker.get('BlocksOk')!=exported or marker.get('BlocksProtected')!=protected
            or total<exported+protected+remaining):
        raise ValueError('PORTABLE_CLASSIC_BLOCK_SUMMARY')
    summary=dict(total=total,exported=exported,protected=protected,remaining=remaining,unavailable=total-exported-protected-remaining)
    if type(marker.get('BlocksFailed')) is int and marker['BlocksFailed']>=0:summary['errors']=marker['BlocksFailed']
    try:
        stamp=datetime.fromisoformat(marker['RunStartedUtc'].replace('Z','+00:00'))
        date=stamp.astimezone().strftime('%d.%m.%Y') if stamp.tzinfo is not None else None
    except (ValueError,AttributeError):date=None

    def remap(relative,row):
        """Copy selected filesystem fields, retaining all engineering evidence."""
        check_cancelled();mapped=dict(row)
        if relative=='BLOCK_EXPORT_STATUS.csv' and str(row.get('Status') or '').startswith('OK_') and row.get('File'):
            original_relative=_relative_original(row['File'],old_output)
            member=logical.get(path_key(original_relative))
            if member is None or path_key(row['File'])!=path_key(member['original_member']):
                raise ValueError('PORTABLE_CLASSIC_BLOCK_FILE_NOT_PINNED')
            mapped['File']=member['path']
        elif relative=='STEP7_PROGRAM_INSTANCES.csv':
            _,_,folder=_program_folder(old_output,row)
            if row.get('SourceDirectory'):
                if path_key(_relative_original(row['SourceDirectory'],old_output))!=path_key(folder):
                    raise ValueError('PORTABLE_CLASSIC_PROGRAM_DIRECTORY_CONTEXT')
                mapped['SourceDirectory']=str(within(output,folder))
            if row.get('SymbolFile'):
                symbol=folder+'/SYMBOL_TABLE.asc'
                if path_key(_relative_original(row['SymbolFile'],old_output))!=path_key(symbol):
                    raise ValueError('PORTABLE_CLASSIC_SYMBOL_FILE_CONTEXT')
                # A pinned row can explicitly name a missing symbol table. Map
                # its canonical location, but membership still gates every read.
                mapped['SymbolFile']=str(within(output,symbol))
        return mapped

    def adapt(rows):
        converted=[]
        for raw in rows:
            check_cancelled();member=members[path_key(raw['path'])]
            if member['sha256']!=raw['sha256'] or member['bytes']!=raw['size']:
                raise ValueError('PORTABLE_CLASSIC_BLOCK_RECORD_CONTEXT')
            metadata={key:value for key,value in raw['metadata'].items() if not key.startswith('classic_receipt_')}
            metadata.update(pack_library_root=str(catalog.root),pack_version_id=version['version_id'],pack_member=member['relative_path'],
                            pack_original_member=member['original_member'],evidence_status='VERIFIED')
            converted.append(dict(raw,id=version['version_id']+':'+member['relative_path'],metadata=metadata,trust='VERIFIED'))
        return converted

    return dict(job_id=version['version_id'],receipt_job_id=receipt_job,updated_utc=version['exported_at'],export_date=date,
                receipt_sha256=version['receipt_sha256'],summary=summary,output=output,members=members,
                original_output=str(old_output),remap_csv_row=remap,adapt_raws=adapt,read_member=read_member)


def portable_prior(catalog,pack,version,*,files=None):
    """Validate selected evidence, translating malformed structures to ValueError."""
    try:return _portable_prior(catalog,pack,version,files)
    except (KeyError,TypeError,AttributeError,UnicodeError,RecursionError) as error:
        raise ValueError('PORTABLE_CLASSIC_EVIDENCE_INVALID: '+str(error)) from error


def adapt_raws(catalog,version,raws):
    pack=catalog.get_project(version['project_pack_id'])
    return portable_prior(catalog,pack,version)['adapt_raws'](raws)


def load_portable_classic(catalog,pack,version):
    """Compatibility full-tree reader; lazy callers reuse portable_prior hooks."""
    from .classic_history import _block_rows
    from .raw_artifacts import artifacts_for_prior
    prior=portable_prior(catalog,pack,version);project=project_record(pack,version)
    raws=prior['adapt_raws'](_block_rows(prior,project))
    return dict(projects=[project],raws=raws,artifacts={project['id']:artifacts_for_prior(prior,project,raws)})
