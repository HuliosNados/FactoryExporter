"""Verified external output publication; original receipts are never rewritten."""
import hashlib,os,re,shutil,tempfile
from pathlib import Path,PureWindowsPath
from .files import no_links,within,digest,read_json,atomic_json,canonical
from .backup import copy_verified

_WINDOWS_RESERVED_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
})


def _safe_folder_stem(raw, limit=32):
    """Sanitize a project display name into a short Windows-safe folder prefix."""
    text = str(raw or '').strip()
    # Keep Unicode letters/digits (including Cyrillic and Latin), dot, dash, underscore.
    cleaned = re.sub(r'[^\w.-]+', '_', text, flags=re.UNICODE)
    cleaned = re.sub(r'_+', '_', cleaned).strip('._- ')
    if not cleaned:
        return 'export'
    cleaned = cleaned[:limit].rstrip('._- ')
    if not cleaned or cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        return 'export'
    return cleaned


def _delivery_env_tag(source):
    """Return a concise environment badge for the delivery folder name."""
    fmt = str((source or {}).get('format') or '').upper()
    if fmt == 'WINCC_FLEXIBLE':
        return 'WinCCFlex'
    if fmt == 'STARTER':
        return 'STARTER'
    if fmt == 'STEP7_CLASSIC':
        return 'Classic'
    if fmt == 'TIA_PORTAL':
        ver_raw = str((source or {}).get('exact_version') or (source or {}).get('version') or '')
        match = re.search(r'(\d+)', ver_raw)
        return f'TIA{match.group(1)}' if match else 'TIA'
    return 'RAW'


def delivery_folder_name(receipt):
    """Build a human-readable, compact delivery folder name for a verified receipt.

    Format: ``<ProjectStem>_<EnvTag>_<8-hex-job-id>`` (capped around 50 chars) so
    operators immediately see which project and tool produced each folder while
    keeping Windows paths short and unambiguous.
    """
    source = (receipt.get('request') or {}).get('source') or {}
    raw_name = source.get('display_name') or ''
    if not raw_name and source.get('path'):
        raw_name = PureWindowsPath(str(source['path'])).stem or Path(str(source['path'])).stem
    stem = _safe_folder_stem(raw_name, limit=32)
    env_tag = _delivery_env_tag(source)
    short_id = re.sub(r'[^A-Za-z0-9]', '', str(receipt.get('job_id') or ''))[:8] or '00000000'
    return f'{stem}_{env_tag}_{short_id}'


def find_delivery_dir(root, job_id, receipt=None):
    """Locate a delivered job directory supporting both readable and legacy names.

    Checks the readable ``<Project>_<Env>_<8hex>`` name first (when ``receipt`` is
    provided), then the historical ``export_<job_id>`` name, and finally scans
    direct subdirectories whose ``MANIFEST.json`` matches ``job_id``.
    """
    try:
        base = no_links(Path(root)).resolve()
    except (OSError, ValueError):
        return None
    if not base.is_dir():
        return None

    def _matches_job(folder):
        try:
            manifest = within(folder, 'MANIFEST.json')
            if not manifest.is_file():
                return True if folder.name == f'export_{job_id}' else False
            doc = read_json(manifest, 8 * 1024 * 1024)
            return isinstance(doc, dict) and doc.get('job_id') == job_id
        except (OSError, ValueError, TypeError):
            return False

    candidates = []
    if isinstance(receipt, dict):
        readable = delivery_folder_name(receipt)
        candidates.append(readable)
        candidates.append(f'{readable}_{job_id}')
    candidates.append(f'export_{job_id}')

    seen = set()
    for name in candidates:
        if name in seen:
            continue
        seen.add(name)
        try:
            candidate = within(base, name)
        except ValueError:
            continue
        if candidate.is_dir() and _matches_job(candidate):
            return candidate

    short_id = re.sub(r'[^A-Za-z0-9]', '', str(job_id or ''))[:8]
    if short_id:
        suffix = f'_{short_id}'
        try:
            for entry in base.iterdir():
                if not entry.is_dir() or entry.is_symlink() or entry.name in seen:
                    continue
                if entry.name.endswith(suffix) or entry.name.endswith(f'_{job_id}'):
                    if _matches_job(entry):
                        return entry
        except OSError:
            pass
    return None


def validate_destination(destination,workspace,source_path=None):
    target=no_links(Path(destination).resolve());root=no_links(Path(workspace).resolve())
    if target.is_relative_to(root) or root.is_relative_to(target):raise ValueError('DELIVERY_WORKSPACE_OVERLAP')
    if source_path and Path(source_path).is_absolute():
        source=no_links(Path(source_path).resolve());container=source if source.is_dir() else source.parent
        if target.is_relative_to(container) or container.is_relative_to(target):raise ValueError('DELIVERY_SOURCE_OVERLAP')
    if target.exists() and not target.is_dir():raise ValueError('DELIVERY_DESTINATION_NOT_DIRECTORY')
    return target

def verify_delivery(root,manifest_sha256):
    root=no_links(root);manifest=within(root,'MANIFEST.json')
    if digest(manifest)!=manifest_sha256:raise ValueError('DELIVERY_MANIFEST_CHANGED')
    doc=read_json(manifest,64*1024*1024)
    if doc.get('schema')!='factory-output-delivery-v1':raise ValueError('DELIVERY_SCHEMA')
    if digest(within(root,'RECEIPT.json'))!=doc['receipt_sha256']:raise ValueError('DELIVERY_RECEIPT_CHANGED')
    receipt=read_json(within(root,'RECEIPT.json'),64*1024*1024)
    for key,value in [('job_id',receipt['job_id']),('execution_kind',receipt['execution_kind']),('source_path',receipt['request']['source']['path']),('identity',receipt['request']['identity'])]:
        if doc.get(key)!=value:raise ValueError('DELIVERY_RECEIPT_METADATA_MISMATCH')
    expected={r['path']:(r['sha256'],r['bytes']) for r in receipt['result']['files']}
    origins={r['origin_workspace_path']:(r['sha256'],r['bytes']) for r in doc['files']}
    if len(origins)!=len(doc['files']) or origins!=expected or len(expected)!=len(receipt['result']['files']):raise ValueError('DELIVERY_RECEIPT_MEMBER_MISMATCH')
    names={r['path'] for r in doc['files']}
    if len(names)!=len(doc['files']):raise ValueError('DELIVERY_DUPLICATE_MEMBER')
    if {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}!=names|{'MANIFEST.json','RECEIPT.json'}:raise ValueError('DELIVERY_MEMBER_SET')
    for row in doc['files']:
        p=within(root,row['path'])
        if p.stat().st_size!=row['bytes'] or digest(p)!=row['sha256']:raise ValueError('DELIVERY_FILE_CHANGED')
    return doc

def publish_verified_output(receipt,destination,*,workspace,defer_sha_recheck=False):
    if (receipt.get('schema')!='factory-job-receipt-v2' or receipt.get('audit',{}).get('verified') is not True
            or receipt['audit'].get('kind')!=receipt.get('execution_kind')
            or receipt['result'].get('source_unchanged') is not True or receipt['result'].get('cleanup_proven') is not True):
        raise ValueError('DELIVERY_VERIFIED_RECEIPT_REQUIRED')
    from .contracts import validate_request
    validate_request(receipt['request'])
    source_path=receipt['request']['source']['path']
    if receipt['execution_kind']=='NATIVE' and not (Path(source_path).is_absolute() or PureWindowsPath(source_path).is_absolute()):raise ValueError('DELIVERY_NATIVE_SOURCE_ABSOLUTE_REQUIRED')
    root=validate_destination(destination,workspace,receipt['request']['source']['path'])
    from .contracts import uid
    uid(receipt['job_id'])
    if receipt['job_id']!=receipt['request']['request_id']:raise ValueError('DELIVERY_JOB_MISMATCH')
    pin=hashlib.sha256(canonical(receipt)+b'\n').hexdigest()
    files=receipt['result']['files']
    if len(files)>200000:raise ValueError('DELIVERY_FILE_BOUND')

    # Keep historical export_<job_id> deliveries idempotent when already present.
    legacy_target=root/('export_'+receipt['job_id'])
    if legacy_target.exists():
        seal=digest(legacy_target/'MANIFEST.json');doc=verify_delivery(legacy_target,seal)
        if doc['receipt_sha256']!=pin:raise ValueError('DELIVERY_PRIOR_RECEIPT_CHANGED')
        return {'status':'VERIFIED','path':str(legacy_target),'manifest_sha256':seal,'files':len(files),'receipt_sha256':pin}

    readable_name=delivery_folder_name(receipt)
    target=root/readable_name
    if target.exists():
        existing_manifest=target/'MANIFEST.json'
        same_job=False
        if existing_manifest.is_file():
            try:
                existing_doc=read_json(existing_manifest,64*1024*1024)
                same_job=isinstance(existing_doc,dict) and existing_doc.get('job_id')==receipt['job_id']
            except (OSError,ValueError):
                same_job=True
        else:
            same_job=True
        if same_job:
            seal=digest(existing_manifest);doc=verify_delivery(target,seal)
            if doc['receipt_sha256']!=pin:raise ValueError('DELIVERY_PRIOR_RECEIPT_CHANGED')
            return {'status':'VERIFIED','path':str(target),'manifest_sha256':seal,'files':len(files),'receipt_sha256':pin}
        # Rare 8-hex prefix collision with another job: disambiguate with full job_id.
        target=root/f"{readable_name}_{receipt['job_id']}"
        if target.exists():
            seal=digest(target/'MANIFEST.json');doc=verify_delivery(target,seal)
            if doc['receipt_sha256']!=pin:raise ValueError('DELIVERY_PRIOR_RECEIPT_CHANGED')
            return {'status':'VERIFIED','path':str(target),'manifest_sha256':seal,'files':len(files),'receipt_sha256':pin}

    root.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(root).free<sum(r['bytes'] for r in files)+64*1024*1024:raise OSError('DELIVERY_DISK_RESERVE')
    staging=Path(tempfile.mkdtemp(prefix='.export_',dir=root))
    try:
        rows=[]
        for index,row in enumerate(files):
            source=within(workspace,row['path']);stem=re.sub(r'[^A-Za-z0-9._-]','_',source.stem)[:80]
            relative=f'payload/{index:06d}_{stem}{source.suffix[:12]}'
            copy_verified(source,within(staging,relative),row['sha256'],row['bytes'])
            rows.append({'path':relative,'origin_workspace_path':row['path'],'sha256':row['sha256'],'bytes':row['bytes']})
        atomic_json(staging/'RECEIPT.json',receipt)
        doc={'schema':'factory-output-delivery-v1','job_id':receipt['job_id'],'execution_kind':receipt['execution_kind'],
             'receipt_sha256':pin,'source_path':receipt['request']['source']['path'],'identity':receipt['request']['identity'],'files':rows}
        atomic_json(staging/'MANIFEST.json',doc);seal=digest(staging/'MANIFEST.json')
        if not defer_sha_recheck:
            verify_delivery(staging,seal)
        staging.rename(target)
        return {
            'status': 'SAVED_SHA_DEFERRED' if defer_sha_recheck else 'VERIFIED',
            'sha_recheck_deferred': bool(defer_sha_recheck),
            'path': str(target),
            'manifest_sha256': seal,
            'files': len(files),
            'receipt_sha256': pin,
        }
    finally:
        if staging.exists():shutil.rmtree(staging)


def verify_job_delivery(workspace, job_id):
    """Run deferred SHA-256 verification or retry failed delivery without re-running Siemens."""
    from .store import JobStore
    with JobStore(workspace, job_id=job_id) as store:
        status = store.status(job_id)
        request = store.request(job_id)
        details = status.get('details') or {}
        ref = details.get('receipt')
        if not ref or not status.get('sealed'):
            raise ValueError('DELIVERY_VERIFIED_RECEIPT_REQUIRED')
        receipt_path = within(workspace, ref['path'])
        if digest(receipt_path) != ref['sha256']:
            raise ValueError('DELIVERY_RECEIPT_CHANGED')
        receipt = read_json(receipt_path, 64 * 1024 * 1024)
        delivery = details.get('delivery') or {}
        summary = dict(details.get('verification_summary') or {})
        if delivery.get('path') and delivery.get('manifest_sha256') and Path(delivery['path']).is_dir():
            verify_delivery(Path(delivery['path']), delivery['manifest_sha256'])
            updated = {**delivery, 'status': 'VERIFIED', 'sha_recheck_deferred': False}
        elif request.get('delivery'):
            updated = publish_verified_output(receipt, request['delivery']['destination'], workspace=workspace, defer_sha_recheck=False)
        else:
            raise ValueError('DELIVERY_DESTINATION_NOT_CONFIGURED')
        summary.update(source_protection='ENFORCED', sha_recheck_status='VERIFIED')
        store.progress(
            job_id,
            delivery_status='VERIFIED',
            delivery=updated,
            delivery_error=None,
            delivery_for_receipt_sha256=ref['sha256'],
            verification_summary=summary,
        )
        return updated
