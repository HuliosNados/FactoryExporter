"""Explicit payload reads for transfer/index; catalogue search never calls this."""
import csv,hashlib,io,json,ntpath,os,re,stat
from collections import defaultdict
from pathlib import Path, PurePosixPath, PureWindowsPath
from coordinator.files import within,no_links,source_path,digest,read_json,relative_posix,shared_read
from coordinator.classic_legacy import path_key
from coordinator.delivery import validate_destination


def _check_leaf_no_reparse(path: Path) -> None:
    """Reject a symlink or Windows reparse tag on one path segment."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError('REPARSE_PATH')


def _make_fast_within(root: Path):
    """Per-call directory-cached equivalent of ``within(root, relative)``.

    Verifies every ancestor directory with ``lstat()`` at most once per call and
    checks every leaf file with ``lstat()``, preserving strict symlink/junction
    and boundary guarantees without repeating parent walks thousands of times.
    """
    root_resolved = source_path(root)
    verified_dirs: set[Path] = {root_resolved}

    def check(relative: str) -> Path:
        value = str(relative)
        parts = PurePosixPath(value).parts
        if (not value or '\\' in value or ':' in value or not parts or
                PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute() or
                any(p in ('.', '..') or p.endswith((' ', '.')) or any(ord(c) < 32 for c in p) for p in parts)):
            raise ValueError('PATH_BOUNDARY')
        candidate = root_resolved / value
        pending: list[Path] = []
        cur = candidate.parent
        while cur not in verified_dirs:
            if cur == cur.parent:
                raise ValueError('PATH_BOUNDARY')
            pending.append(cur)
            cur = cur.parent
        for d in reversed(pending):
            _check_leaf_no_reparse(d)
            verified_dirs.add(d)
        _check_leaf_no_reparse(candidate)
        return candidate

    return root_resolved, check


def _read_pinned_json(path,pin,message):
    """Decode the same receipt or manifest bytes that passed the hash check."""
    if not isinstance(pin,str):raise ValueError(message)
    try:
        return read_json(path,64*1024*1024,expected_sha256=pin)
    except ValueError as error:
        if str(error)=='JSON_SHA256_MISMATCH':raise ValueError(message) from error
        raise


def receipt_for_version(catalog,version,*,files=None):
    ref=version['metadata'].get('receipt_reference')
    if not ref or ref['sha256']!=version['receipt_sha256']:raise ValueError('Нет проверенной копии квитанции. Зарегистрируйте версию в библиотеке.')
    path=within(catalog.root,ref['path'])
    if files is not None:files.watch(path)
    receipt=_read_pinned_json(path,ref['sha256'],'Копия квитанции изменилась')
    if (receipt.get('schema')!='factory-job-receipt-v2' or receipt.get('execution_kind')!='NATIVE'
            or receipt.get('audit',{}).get('verified') is not True):raise ValueError('Квитанция не подтверждена')
    return receipt,path


def portable_manifest(catalog,version,*,files=None):
    locator=version['locator'];path=within(catalog.root,locator['manifest_path'])
    if files is not None:files.watch(path)
    manifest=_read_pinned_json(path,locator['manifest_sha256'],'Опись переносимой версии изменилась')
    if manifest.get('schema')!='factory-portable-raw-v1' or manifest.get('version_id')!=version['version_id']:
        raise ValueError('Опись принадлежит другой версии')
    return path,manifest


def resolve_payloads(catalog,version,workspace,*,files=None,member_filter=None):
    """Yield pinned files; all candidates stay within an explicitly trusted root."""
    from factory_desktop.workers.cancellation import check_cancelled
    locator=version['locator']
    if locator['kind']=='portable_bundle':
        manifest_path,manifest=portable_manifest(catalog,version,files=files)
        # Older bundles can have only the manifest. When the catalogue also
        # pins a receipt copy, a cached preview is bound to that copy as well.
        reference=version['metadata'].get('receipt_reference')
        if files is not None and reference:
            path=within(catalog.root,reference['path']);files.watch(path)
            if reference['sha256']!=version['receipt_sha256'] or digest(path)!=reference['sha256']:
                raise ValueError('Копия квитанции изменилась')
        _, check_manifest = _make_fast_within(manifest_path.parent)
        for ref in manifest['files']:
            check_cancelled()
            if member_filter is not None and not member_filter(ref.get('original_member') or ref.get('relative_path') or ref.get('path') or ''):
                continue
            source=check_manifest(ref['path'])
            yield dict(ref,source=source)
        return
    from .pack_workspace import legacy_owner,classic_path_map
    from coordinator.pack_catalog import Catalog
    owner=legacy_owner(workspace,version,Catalog(catalog.root) if files is None else catalog,files)
    workspace=owner.workspace;receipt=owner.receipt;receipt_path=owner.receipt_path
    if version['metadata'].get('receipt_reference')!=owner.receipt_reference:
        receipt,receipt_path=receipt_for_version(catalog,version,files=files)
    request=receipt['request'];result=receipt['result']
    if request['source']['format']=='STEP7_CLASSIC':
        output=no_links(result['output_path']).resolve()
        destination=validate_destination(request['delivery']['destination'],workspace,request['source']['path'])
        output=within(destination,relative_posix(output,destination))
        refs=result['raw_files'];path_map=classic_path_map(catalog.root,receipt,files=files)
        if result.get('direct_output') is not True or result.get('source_mode')!='ORIGINAL':raise ValueError('Неподдерживаемая историческая выгрузка Classic')
        output_resolved, check_output = _make_fast_within(output)
        out_prefix = str(output_resolved).replace('\\', '/').rstrip('/') + '/'
        out_prefix_cf = out_prefix.casefold() if os.name == 'nt' else out_prefix
        for ref in refs:
            check_cancelled()
            raw_path = ref['path']
            if member_filter is not None and not member_filter(raw_path):
                continue
            norm_raw = raw_path.replace('\\', '/')
            norm_cmp = norm_raw.casefold() if os.name == 'nt' else norm_raw
            if norm_cmp.startswith(out_prefix_cf) and '/..' not in norm_raw and '/../' not in norm_raw:
                relative = norm_raw[len(out_prefix):]
                try:
                    source = check_output(relative)
                except ValueError:
                    source=no_links(raw_path).resolve();relative=relative_posix(source,output);source=within(output,relative)
            else:
                source=no_links(raw_path).resolve();relative=relative_posix(source,output);source=within(output,relative)
            if path_map:source=path_map(source)
            yield dict(relative_path=relative,source=source,sha256=ref['sha256'],bytes=ref['bytes'],original_member=raw_path)
    else:
        _, check_ws = _make_fast_within(workspace)
        for ref in result['files']:
            check_cancelled()
            if member_filter is not None and not member_filter(ref['path']):
                continue
            source=check_ws(ref['path'])
            yield dict(relative_path=ref['path'],source=source,sha256=ref['sha256'],bytes=ref['bytes'],original_member=ref['path'])
    if member_filter is None or member_filter('RECEIPT.json'):
        yield dict(relative_path='RECEIPT.json',source=receipt_path,sha256=version['receipt_sha256'],bytes=receipt_path.stat().st_size,original_member='RECEIPT.json')


def payload_index(library_root,workspace,version_id,*,selected=None,portable=False):
    """Return membership indexes for one registered version and its pinned files."""
    from .pack_workspace import cached_version

    def build(catalog,version,files):
        expected='portable_bundle' if portable else 'workspace_legacy'
        if version['locator'].get('kind')!=expected:raise ValueError('Ссылка версии RAW изменилась.')
        relative,source={},{}
        for ref in resolve_payloads(catalog,version,workspace,files=files):
            member=ref['relative_path']
            relative[member]=None if member in relative else ref
            source[path_key(ref['source'])]=ref
        return relative,source

    kind='portable_payloads' if portable else 'legacy_payloads'
    return cached_version(library_root,workspace,version_id,kind,build,selected=selected)


def _index_bytes(ref):
    path=ref['source'];limit=64*1024*1024
    if type(ref['bytes']) is not int or not 0<=ref['bytes']<=limit:raise ValueError('Файл больше предела текстового индексирования 64 МБ: '+path.name)
    with shared_read(path) as stream:data=stream.read(limit+1)
    if len(data)!=ref['bytes'] or hashlib.sha256(data).hexdigest()!=ref['sha256']:raise ValueError('RAW изменился: '+str(path))
    return data



def _verify_unindexed(ref):
    """A non-text member is still part of the exact selected RAW snapshot."""
    from factory_desktop.workers.cancellation import check_cancelled
    size=0;hasher=hashlib.sha256();path=ref['source']
    with shared_read(path) as stream:
        while True:
            check_cancelled();chunk=stream.read(1024*1024)
            if not chunk:break
            size+=len(chunk);hasher.update(chunk)
            if size>ref['bytes']:raise ValueError('RAW изменился: '+str(path))
    if size!=ref['bytes'] or hasher.hexdigest()!=ref['sha256']:raise ValueError('RAW изменился: '+str(path))


def _relative_key(value):
    if not isinstance(value,str) or not value:return ''
    parts=value.replace('\\','/').split('/')
    if any(part in ('.','..') for part in parts):return ''
    if parts[0].casefold()=='controllers':parts.insert(0,'source')
    return '/'.join(parts).casefold()


def _block_number(value):
    match=re.fullmatch(r'(S?FB|S?FC|OB|DB|SDB|UDT|VAT)\s*0*(\d+)',str(value).strip(),re.I)
    return match[1].upper()+str(int(match[2])) if match else None


def _block_scope(relative):
    parts=_relative_key(relative).split('/')
    if len(parts)!=7 or parts[0]!='source' or parts[1]!='controllers' or parts[3]!='programs' or parts[5]!='blocks':return None
    file=Path(parts[-1]);block=_block_number(file.stem)
    if file.suffix not in ('.awl','.stl') or block is None:return None
    return parts[2],parts[4],block


def _logical_ref(ref):
    relative=ref['relative_path'].replace('\\','/')
    # TIA and STARTER receipt prefixes identify runs; keep stable logical member paths.
    if relative.startswith('state/jobs/tia_v17/') and '/raw/' in relative:return 'raw/'+relative.split('/raw/',1)[1]
    if relative.startswith('state/jobs/winccflex/'):
        parts=relative.split('/',4)
        if len(parts)==5:return 'winccflex/'+parts[4]
    if relative.startswith('state/jobs/starter/'):
        parts=relative.split('/',4)
        if len(parts)==5:return 'starter/'+parts[4]
    return _relative_key(relative)


def _classic_call_edges(refs):
    """Only a pinned derived CSV and unique same-program native block pins."""
    from coordinator.pack_index import normalize_content
    sources=defaultdict(list);targets=defaultdict(list);result=defaultdict(list);tables={}
    for ref in refs:
        scope=_block_scope(ref['relative_path'])
        if scope is None:continue
        targets[scope].append(ref)
        for alias in {_relative_key(ref['relative_path']),_relative_key(ref.get('original_member',''))}: 
            if alias:sources[alias].append(ref)
    for ref in refs:
        if _relative_key(ref['relative_path'])!='derived/program_structure.csv':continue
        data=_index_bytes(ref);tables[ref['relative_path']]=data
        try:
            text=normalize_content(data,'CSV')[0];reader=csv.DictReader(io.StringIO(text,newline=''),strict=True)
            if not reader.fieldnames or 'SourceFile' not in reader.fieldnames or not {'TargetRaw','Target'}.intersection(reader.fieldnames):continue
            if len(set(reader.fieldnames))!=len(reader.fieldnames):continue
            seen=set();table_edges=defaultdict(list)
            for ordinal,row in enumerate(reader,2):
                from factory_desktop.workers.cancellation import check_cancelled
                check_cancelled()
                calltype=(row.get('CallType') or '').strip().upper()
                if calltype and calltype not in ('CALL','UC','CC'):continue
                raw=(row.get('TargetRaw') or '').strip()
                if any(mark in raw for mark in ('#','[',']')):continue
                target_raw=_block_number(raw);target_normal=_block_number(row.get('Target') or '')
                if raw and not target_raw:continue
                if target_raw and target_normal and target_raw!=target_normal:continue
                target=target_raw or target_normal
                if not target or not re.fullmatch(r'S?F[BC]\d+',target):continue
                caller_refs=sources.get(_relative_key(row.get('SourceFile')),())
                if len(caller_refs)!=1:continue
                caller=caller_refs[0];scope=_block_scope(caller['relative_path'])
                if row.get('Caller') and _block_number(row['Caller'])!=scope[2]:continue
                candidates=targets.get((scope[0],scope[1],target),())
                if len(candidates)!=1:continue
                callee=candidates[0];caller_id=caller.get('original_member') or caller['relative_path'];callee_id=callee.get('original_member') or callee['relative_path']
                key=caller_id,callee_id
                if key in seen:continue
                seen.add(key)
                table_edges[caller_id].append(dict(object_id=callee_id,logical_object_id=_logical_ref(callee),raw_sha256=callee['sha256'],relationship='STATIC_CALL',confirmed=True,
                    provenance=dict(member=ref.get('original_member') or ref['relative_path'],sha256=ref['sha256'],csv_record=ordinal,source_file=row['SourceFile'],call_type=calltype or 'UNSPECIFIED_STATIC_TARGET',target=target)))
        except (UnicodeError,csv.Error):continue
        for caller_id,edges in table_edges.items():result[caller_id].extend(edges)
    return result,tables


_TIA_TELEMETRY_UNINDEXED = frozenset({
    'events.jsonl', 'raw_audit.json', 'os_before.json', 'os_after.json',
    'source_before.json', 'source_after.json', 'watchdog_cleanup.json',
    'gaps.jsonl', 'errors.jsonl', 'request.json', 'worker_result.json',
    'project_metadata.json', 'bulk_session_result.json', 'bulk_object_projection.json',
    'xml_export_attempts.jsonl', 'input_source_copy.json', 'traversal_policy.json',
    'portal_lifecycle.json', 'portal_ownership.json', 'guardian.json',
    'api_contract.json', 'memory_samples.jsonl', 'own_job_processes.jsonl',
})


def _is_tia_telemetry_member(environment, ref):
    if environment != 'TIA_PORTAL':
        return False
    member = ref.get('original_member') or ref.get('relative_path') or ''
    name = Path(member).name.casefold()
    if name in _TIA_TELEMETRY_UNINDEXED:
        return True
    # Portable manifests flatten payload names as `000007_events.jsonl`.
    stripped = re.sub(r'^\d{6}_', '', Path(ref.get('relative_path') or '').name.casefold())
    return stripped in _TIA_TELEMETRY_UNINDEXED


def index_objects(catalog,selections,workspace):
    suffixes={'.vbs','.awl','.stl','.scl','.xml','.aml','.csv','.tsv','.json','.jsonl','.txt','.udt','.db'}
    for choice in selections:
        if choice.get('revision_id'):
            from coordinator.pack_index import verified_pdf_pages,_owner_key,_owner_fields
            owner=_owner_fields(_owner_key(choice))
            revision,pages=verified_pdf_pages(catalog,choice['revision_id'],choice.get('pages'),**owner)
            for page in pages:
                yield dict(object_id=f"pdf:{revision['revision_id']}:page:{page['page_number']}",**owner,revision_id=revision['revision_id'],raw_sha256=revision['sha256'],kind='PDF_TEXT',content=page['text'],dependencies=[],
                    provenance=dict(document_id=revision['document_id'],revision_id=revision['revision_id'],page_index=page['page_index'],page_number=page['page_number'],name=revision['source_name']+' · '+str(page['page_number']),member=revision['relative_path'],status='EMBEDDED_TEXT' if page['text'].strip() else 'NO_EMBEDDED_TEXT'))
            continue
        if not choice.get('version_id'):continue
        version=catalog.get_version(choice['version_id'])
        if version['project_pack_id']!=choice['project_pack_id']:raise ValueError('Версия принадлежит другому проекту.')
        project_env=catalog.get_project(choice['project_pack_id']).get('environment')
        refs=list(resolve_payloads(catalog,version,workspace));edges,tables=_classic_call_edges(refs) if project_env=='STEP7_CLASSIC' else ({},{})
        owners = {}
        if project_env == 'TIA_PORTAL':
            from coordinator.signal_trace import tia_owners, tia_owner
            for item in refs:
                if Path(item['relative_path']).name == 'objects.jsonl':
                    payload = Path(item['source']).read_bytes()
                    if hashlib.sha256(payload).hexdigest() == item['sha256']:
                        owners.update(tia_owners(payload))
        for ref in refs:
            from factory_desktop.workers.cancellation import check_cancelled
            check_cancelled()
            if (ref['relative_path']=='RECEIPT.json'
                    or (Path(ref['relative_path']).suffix.lower() not in suffixes
                        and not (project_env == 'STEP7_CLASSIC'
                                 and Path(ref['relative_path']).name.upper() == 'SYMBOL_TABLE.ASC'))
                    or _is_tia_telemetry_member(project_env, ref)):
                _verify_unindexed(ref);continue
            data=tables.get(ref['relative_path'])
            if data is None:data=_index_bytes(ref)
            member=ref.get('original_member') or ref['relative_path']
            yield dict(object_id=member,logical_object_id=_logical_ref(ref),project_pack_id=choice['project_pack_id'],version_id=choice['version_id'],raw_sha256=ref['sha256'],
                kind=Path(ref['relative_path']).suffix.lstrip('.').upper(),content=data,provenance={'member':member,'relative_path':ref['relative_path'],'name':Path(ref['relative_path']).name,**({'signal_owner':tia_owner(member,owners)} if owners else {})},dependencies=edges.get(member,[]))


def portable_records(catalog,pack,version):
    manifest_path,manifest=portable_manifest(catalog,version);rows=[]
    for ref in manifest['files']:
        relative=ref['relative_path']
        if relative=='RECEIPT.json':continue
        path=within(manifest_path.parent,ref['path'])
        parts=Path(relative).parts;owner='/'.join(parts[:-1]) or 'Файлы проекта'
        rows.append(dict(id=version['version_id']+':'+relative,project_id=pack['project_pack_id'],project_name=pack['display_name'],
            name=Path(relative).stem,path=str(path),owner=owner,sha256=ref['sha256'],size=ref['bytes'],size_bytes=ref['bytes'],acquired=version['exported_at'][:10],
            trust='VERIFIED',metadata={'pack_library_root':str(catalog.root),'pack_version_id':version['version_id'],
                'pack_member':relative,'pack_original_member':ref.get('original_member',relative),'evidence_status':'VERIFIED'}))
    return dict(projects=[dict(id=pack['project_pack_id'],name=pack['display_name'],format=pack['environment'],path='',machine='')],raws=rows,artifacts={})


def verify_portable_member(raw):
    """Check selected membership and return the pin for the caller's full read."""
    meta=raw['metadata']
    refs,_=payload_index(meta['pack_library_root'],None,meta['pack_version_id'],portable=True)
    ref=refs.get(meta['pack_member'])
    if ref is None:raise ValueError('Файл не найден в выбранной версии')
    path=no_links(ref['source'])
    if path_key(str(path))!=path_key(raw['path']) or ref['sha256']!=raw['sha256']:raise ValueError('Ссылка файла изменилась')
    return path,ref['sha256'],ref['bytes']
