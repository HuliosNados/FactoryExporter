"""Classic full-project requests, exact reviewed bindings and verified working copies."""
import csv
import hashlib
import ntpath
import os
import shutil
import uuid
from pathlib import Path
from .files import within,no_links,digest,read_json,atomic_json,canonical,source_path
from .contracts import validate_request
from .settings import load_settings
from .native_context import machine_fingerprint,source_manifest_pin
from .classic_overlay import ENGINE,verify_engine

PROJECT_SELECTION=[{'object_id':'CLASSIC_PROJECT_PHASE1','owner':'PROJECT_SCOPE','software':'STEP7_CLASSIC'}]


def classic_request(project,*,destination=None):
    path=source_path(project['path'])
    if path.suffix.lower()!='.s7p':raise ValueError('CLASSIC_S7P_REQUIRED')
    metadata=project.get('metadata',{})
    local=metadata.get('identity_scope')=='PROJECT_ONLY' and not project.get('asset_uuid')
    identity=({'scope':'PROJECT_ONLY','project_uuid':project['project_uuid']} if local else
        {'asset_uuid':project['asset_uuid'],'reviewed':str(project.get('identity_status','')).upper() in ('REVIEWED','REVIEWED_BINDING','VERIFIED_REVIEWED_BINDING'),
         'authoritative':metadata.get('authoritative') is True})
    doc={'schema':'factory-job-request-v3' if local or destination is not None else 'factory-job-request-v2','request_id':str(uuid.uuid4()),'operation':'create',
        'execution_kind':'NATIVE','profile':'DIAGNOSTIC_CORE','source':{'descriptor_id':project.get('descriptor_id') or project['id'],
            'path':str(path),'expected_sha256':project.get('source_hash') or digest(path),'format':'STEP7_CLASSIC',
            'exact_version':str(project.get('version') or 'CLASSIC_INSTALLED')},
        'identity':identity,'selection':PROJECT_SELECTION,'checkpoint':None}
    if destination is not None:doc['delivery']={'destination':str(Path(destination).absolute())}
    return validate_request(doc)


def source_manifest(request):
    from .native_execution import helpers
    core=helpers()[0];path=no_links(request['source']['path'])
    if path.suffix.lower()!='.s7p' or digest(path)!=request['source']['expected_sha256']:raise ValueError('CLASSIC_SOURCE_CHANGED')
    manifest=core.tree_manifest(path.parent,do_hash=True)
    if not manifest['complete']:raise ValueError('CLASSIC_CONTAINER_INCOMPLETE')
    # Free-space admission below accounts for actual container size.
    return manifest


def verify_copy(copy_root,manifest):
    for row in manifest['files']:
        path=within(copy_root,row['relative_path'])
        if path.stat().st_size!=row['size_bytes'] or digest(path)!=row['sha256']:raise ValueError('CLASSIC_WORKING_COPY_CHANGED')


def prepare_copy(workspace,request,emit,stop_requested):
    """Prepare verified work files outside the original project container."""
    from .files import validate_source_workspace
    validate_source_workspace(workspace,request['source']['path'])
    from .backup import copy_verified
    from .adapters.base import StopRequested
    emit(phase='SOURCE_VERIFY',processed=None,total=None)
    before=source_manifest(request);pin=source_manifest_pin(before)
    options=load_settings(workspace).resource_limits
    maximum=options.get('classic_copy_max_bytes')
    if maximum and sum(r['size_bytes'] for r in before['files'])>maximum:raise ValueError('CLASSIC_COPY_SIZE_LIMIT')
    base=within(workspace,'work/classic/c'+hashlib.sha256(canonical([request['source']['path'],pin])).hexdigest()[:16])
    root=base/'source_copy';proof=base/'COPY.json'
    if proof.exists():
        ctx=read_json(proof,64*1024*1024)
        if ctx['source_manifest_sha256']!=pin:raise ValueError('CLASSIC_COPY_CONTEXT_CHANGED')
        verify_copy(root,before);return ctx
    if stop_requested():raise StopRequested('STOP_BEFORE_CLASSIC_COPY')
    base.mkdir(parents=True,exist_ok=True)
    needed=sum(r['size_bytes'] for r in before['files'])
    if shutil.disk_usage(base).free<needed+options.get('disk_reserve_bytes',256*1024**2):raise OSError('CLASSIC_DISK_RESERVE')
    root.mkdir(exist_ok=True)
    for directory in before.get('directories',[]):
        if directory!='.':within(root,directory).mkdir(parents=True,exist_ok=True)
    emit(phase='SOURCE_COPY',processed=0,total=len(before['files']),progress_unit='файлов проекта')
    for i,row in enumerate(before['files']):
        if stop_requested():raise StopRequested('STOP_DURING_CLASSIC_COPY')
        source=within(Path(before['root']),row['relative_path']);target=within(root,row['relative_path'])
        if target.exists():
            if target.stat().st_size!=row['size_bytes'] or digest(target)!=row['sha256']:raise ValueError('CLASSIC_PARTIAL_COPY_CHANGED')
        else:
            copy_verified(source,target,row['sha256'],row['size_bytes']);os.utime(target,ns=(target.stat().st_atime_ns,row['mtime_ns']))
        emit(processed=i+1,total=len(before['files']))
    from .native_execution import helpers
    if not helpers()[0].verify_source(before,'PROJECT')['source_unchanged']:raise ValueError('CLASSIC_SOURCE_CHANGED_DURING_COPY')
    ctx={'schema':'factory-classic-copy-v1','source_manifest_sha256':pin,'source_manifest':before,
        'source_path':request['source']['path'],'copy_path':str(root/Path(request['source']['path']).name)}
    atomic_json(proof,ctx,immutable=True);return ctx


def registration():
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    import winreg
    flags=winreg.KEY_READ|winreg.KEY_WOW64_32KEY
    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,r'Simatic.Simatic.1\CLSID',0,flags) as key:clsid=winreg.QueryValueEx(key,None)[0]
    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,'CLSID\\'+clsid+r'\InprocServer32',0,flags) as key:dll=Path(winreg.QueryValueEx(key,None)[0])
    return {'clsid':clsid,'dll_path':str(no_links(dll)),'dll_sha256':digest(dll)}


def validate_identity(workspace,request):
    if request['identity'].get('scope')=='PROJECT_ONLY':
        validate_request(request) # v3 project scope cannot grant TIA or physical admission
        return
    config=read_json(within(workspace,'config/classic/identity.json'))
    def table(name):
        ref=config[name];path=within(workspace,ref['path'])
        if digest(path)!=ref['sha256']:raise ValueError('CLASSIC_IDENTITY_PIN_CHANGED')
        with path.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
    assets=table('registry');bindings=table('bindings');asset=request['identity']['asset_uuid'];source=request['source']
    if len([r for r in assets if r['AssetUuid']==asset and r['Status']=='ACTIVE'])!=1:raise ValueError('CLASSIC_ACTIVE_ASSET_REQUIRED')
    matches=[r for r in bindings if r['AssetUuid']==asset and r['ProjectKey']==source['descriptor_id'] and
        ntpath.normcase(ntpath.normpath(r['ProjectPath']))==ntpath.normcase(ntpath.normpath(source['path'])) and r['BindingStatus']=='REVIEWED']
    if len(matches)!=1:raise ValueError('CLASSIC_EXACT_REVIEWED_BINDING_REQUIRED')


def load_classic(workspace,request):
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    if not load_settings(workspace).classic_enabled:raise ValueError('CLASSIC_NATIVE_DISABLED')
    if request['selection']!=PROJECT_SELECTION or request['operation']!='create' or request['source'].get('format')!='STEP7_CLASSIC':raise ValueError('CLASSIC_FULL_PROJECT_REQUEST_REQUIRED')
    verify_engine();profile=read_json(within(workspace,'config/classic/readiness.json'))
    from .classic_readiness import validate_environment
    validate_environment(workspace,profile,registration(),machine_fingerprint())
    from .classic_readiness import native_observation
    qualified,warning=native_observation(workspace,profile)
    profile['native_export_qualified']=qualified
    if warning:profile['diagnostic_warning']=warning
    validate_identity(workspace,request)
    return profile
