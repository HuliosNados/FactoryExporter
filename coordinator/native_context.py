"""Explicit new-machine binding for the preserved C3; no campaign globals or compiler."""
import csv
import hashlib
import ntpath
import os
import platform
import struct
import subprocess
from datetime import datetime,timezone
from pathlib import Path
from .files import canonical,digest,no_links,within,read_json
from .settings import load_settings

WORKER_SHA='7f7591670398dbaf0d3d6d56005947c27f62d0113d8f8d20083fe10b0c0d4e40'
C3_WORKSPACE=os.environ.get('FACTORY_WORKSPACE',str(Path.home()/'FactoryExporter'))
PACKAGE=Path(__file__).resolve().parents[1]


def validate_c3_workspace(workspace):
    """Accept an absolute user-selected root instead of one laboratory location."""
    if not Path(workspace).is_absolute():raise ValueError('ABSOLUTE_WORKSPACE_REQUIRED')
    no_links(workspace)


def native_job_relative(attempt):
    if not isinstance(attempt,str) or len(attempt)!=12 or any(c not in '0123456789abcdef' for c in attempt):raise ValueError('NATIVE_ATTEMPT_ID')
    return 'KT4_TIA_LAB/runs/n'+attempt


def machine_fingerprint():
    if os.name!='nt':raise RuntimeError('WINDOWS_REQUIRED')
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\Microsoft\Cryptography') as key:
        machine=winreg.QueryValueEx(key,'MachineGuid')[0]
    return hashlib.sha256((platform.node()+'\0'+machine).encode()).hexdigest()


def require_effective_openness_token():
    if os.name!='nt' or struct.calcsize('P')!=8:raise RuntimeError('WINDOWS_X64_PYTHON_REQUIRED')
    command="$ErrorActionPreference='Stop'; $a=New-Object System.Security.Principal.NTAccount('Siemens TIA Openness'); $s=$a.Translate([System.Security.Principal.SecurityIdentifier]); $p=New-Object System.Security.Principal.WindowsPrincipal([System.Security.Principal.WindowsIdentity]::GetCurrent()); if(-not $p.IsInRole($s)){exit 2}"
    powershell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        result=subprocess.run([str(powershell),'-NoProfile','-NonInteractive','-Command',command],
                              capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError,subprocess.SubprocessError) as error:
        raise RuntimeError('OPENNESS_TOKEN_CHECK_UNAVAILABLE') from error
    if result.returncode!=0:raise ValueError('OPENNESS_EFFECTIVE_GROUP_MEMBERSHIP_REQUIRED')


def bridge_fingerprint():
    """Record current Python bridge code in evidence without binding admission to it."""
    files=[PACKAGE/'coordinator/native_context.py',PACKAGE/'coordinator/native_execution.py',PACKAGE/'coordinator/adapters/tia.py']
    files+=list((PACKAGE/'native/KT4_TIA_LAB/tools').glob('*.py'))
    return hashlib.sha256(canonical({p.relative_to(PACKAGE).as_posix():digest(p) for p in files})).hexdigest()


def source_manifest_pin(manifest):
    """Identify content across copies; timestamps/attributes remain observations."""
    if manifest.get('complete') is not True:raise ValueError('FULL_SOURCE_MANIFEST_REQUIRED')
    fields=('relative_path','size_bytes','sha256')
    rows=[{k:r[k] for k in fields} for r in manifest['files']]
    return hashlib.sha256(canonical({'files':sorted(rows,key=lambda r:r['relative_path']),
        'directories':sorted(manifest.get('directories',[]))})).hexdigest()


def source_manifest_matches(manifest,pin):
    """Accept current content pins and unchanged historical metadata-based pins."""
    if pin==source_manifest_pin(manifest):return True
    fields=('relative_path','size_bytes','mtime_ns','file_attributes','sha256')
    rows=[{k:r[k] for k in fields} for r in manifest['files']]
    historical=hashlib.sha256(canonical({'files':sorted(rows,key=lambda r:r['relative_path']),
        'directories':sorted(manifest.get('directories',[]))})).hexdigest()
    return pin==historical


def validate_context(request,context):
    if context.get('schema')!='factory-native-context-v1':raise ValueError('NATIVE_CONTEXT_SCHEMA')
    source=request['source']
    if request['profile']!='DIAGNOSTIC_CORE':raise ValueError('NATIVE_PROFILE_NOT_IMPLEMENTED')
    if source.get('exact_version') not in ('14','15','15.1','16','17'):raise ValueError('NATIVE_GENERATION_ROUTE_QUALIFICATION_PENDING')
    for left,right in [('descriptor_id','descriptor_id'),('source_sha256','expected_sha256')]:
        if context[left]!=source[right]:raise ValueError('NATIVE_SOURCE_CONTEXT_MISMATCH')
    if context.get('container_manifest_sha256')!=source.get('container_manifest_sha256'):raise ValueError('FULL_CONTAINER_CONTEXT_MISMATCH')
    if context['asset_uuid']!=request['identity']['asset_uuid']:raise ValueError('PHYSICAL_OWNER_CONTEXT_MISMATCH')
    if ntpath.normcase(context['full_path'])!=ntpath.normcase(source['path']):raise ValueError('SOURCE_PATH_CONTEXT_MISMATCH')
    if context['exact_version']!=source.get('exact_version') or context['api']['generation']!=context['exact_version']:
        raise ValueError('EXACT_VERSION_CONTEXT_MISMATCH')
    if source.get('format')!='TIA_PORTAL' or context['kind'] not in ('PROJECT','ARCHIVE'):raise ValueError('TIA_PROJECT_CONTEXT_REQUIRED')
    for selection in request['selection']:
        row=context['objects'].get(selection['object_id'])
        if not row or row.get('object_id')!=selection['object_id']:raise ValueError('UNKNOWN_NATIVE_OBJECT')
        if 'controller_or_hmi_id' not in row or 'program_instance_id' not in row:raise ValueError('OWNER_CONTEXT_INCOMPLETE')
        if (row['controller_or_hmi_id'],row['program_instance_id'])!=(selection['owner'],selection['software']):raise ValueError('NATIVE_OWNER_OR_SOFTWARE_MISMATCH')
        if not row.get('campaign_route') or not row.get('native_type'):raise ValueError('NATIVE_ROUTE_MISSING')
    return context


def compose_worker_request(request,context,copy_path):
    validate_context(request,context);api=context['api'];dll=api['engineering_dll'];hmi=api.get('hmi_dll')
    tasks=[]
    for selected in request['selection']:
        row=context['objects'][selected['object_id']]
        tasks.append({'action':'EXPORT','route':row['campaign_route'],'expected_object_id':row['object_id'],
            'expected_native_type':row['native_type'],'expected_parent_id':row.get('parent_id'),'expected_name':row.get('name'),
            'expected_controller_or_hmi_id':row['controller_or_hmi_id'],'expected_program_instance_id':row['program_instance_id']})
    return {'descriptor_id':context['descriptor_id'],'descriptor_sha256':context['source_sha256'],
        'copy_path':str(copy_path),'kind':context['kind'],'copy_open_mode':'PRIMARY','traversal_scope':'SOFTWARE',
        'software_topic':'ALL','expected_version':context['exact_version'],'portal_generation':api['generation'],
        'api_id':api['api_id'],'engineering_dll_path':dll['path'],'engineering_dll_sha256':dll['sha256'],
        'assembly_version':dll['assembly_version'],'hmi_dll_path':hmi['path'] if hmi else None,
        'hmi_dll_sha256':hmi['sha256'] if hmi else None,'hmi_assembly_version':hmi['assembly_version'] if hmi else None,
        'max_native_objects':20000,'max_navigation_depth':96,'max_objects_per_navigator':24,
        'campaign':{'descriptor_id':context['descriptor_id'],'source_sha256':context['source_sha256'],
            'mode':'EXPORT','tasks':tasks,'bulk_first':True,'bulk_operation_limit':8192,'bulk_checkpoint_every':16,
            'known_task_keys':[],'skip_export_ids':[],'page_size':24,'task_limit':8192,'export_limit':8192}}


def _reference(workspace,ref):
    path=within(workspace,ref['path'])
    if digest(path)!=ref['sha256']:raise ValueError('NATIVE_REFERENCE_CHANGED')
    return path


def load_binding(workspace,request,*,require_qualification=True):
    settings=load_settings(workspace)
    if os.name!='nt':raise RuntimeError('WINDOWS_REQUIRED_FOR_NATIVE_ACCEPTANCE')
    validate_c3_workspace(settings.workspace)
    if not settings.native_enabled:raise ValueError('NATIVE_DISABLED')
    require_effective_openness_token()
    if not settings.environment_profile or not settings.campaign_profile:raise ValueError('NATIVE_PROFILES_MISSING')
    environment=read_json(settings.environment_profile);campaign=read_json(settings.campaign_profile)
    if environment.get('schema')!='factory-native-environment-v1' or campaign.get('schema')!='factory-native-campaign-v1':raise ValueError('NATIVE_PROFILE_SCHEMA')
    deadline=datetime.fromisoformat(campaign['valid_until_utc'])
    # Campaign deadlines belong to historical lab evidence, not current work.
    if deadline.tzinfo is None:raise ValueError('NATIVE_CAMPAIGN_TIMEZONE_REQUIRED')
    if campaign['environment_sha256']!=digest(settings.environment_profile):raise ValueError('ENVIRONMENT_PIN_CHANGED')
    fingerprint=machine_fingerprint()
    if require_qualification and environment['machine_fingerprint']!=fingerprint:raise ValueError('NEW_WINDOWS_BINDING_REQUIRED')
    context=read_json(_reference(settings.workspace,campaign['contexts'][request['source']['descriptor_id']]),16*1024*1024)
    validate_context(request,context)
    with _reference(settings.workspace,campaign['identity_registry']).open(encoding='utf-8-sig',newline='') as f:
        assets=list(csv.DictReader(f))
    if len([r for r in assets if r['AssetUuid']==context['asset_uuid'] and r['Status']=='ACTIVE'])!=1:raise ValueError('AUTHORITATIVE_ASSET_REQUIRED')
    with _reference(settings.workspace,campaign['identity_bindings']).open(encoding='utf-8-sig',newline='') as f:
        bindings=list(csv.DictReader(f))
    admitted=[r for r in bindings if r['AssetUuid']==context['asset_uuid'] and r['ProjectKey']==context['project_key']
        and r['BindingStatus']=='REVIEWED' and ntpath.normcase(r['ProjectPath'])==ntpath.normcase(context['full_path'])]
    if len(admitted)!=1:raise ValueError('EXACT_REVIEWED_SOURCE_BINDING_REQUIRED')
    worker=environment['worker'];exe=no_links(worker['path'])
    if not exe.resolve().is_relative_to(settings.workspace):raise ValueError('WORKER_OUTSIDE_WORKSPACE')
    stat=exe.stat()
    if digest(exe)!=worker['sha256']:
        raise ValueError('EXACT_C3_WORKER_REQUIRED')
    for dll in [context['api']['engineering_dll'],context['api'].get('hmi_dll')]:
        if dll and digest(no_links(dll['path']))!=dll['sha256']:raise ValueError('EXACT_API_BYTES_CHANGED')
    if require_qualification:
        ref=campaign.get('qualifications',{}).get(context['descriptor_id']) or campaign.get('qualification')
        if not ref:raise ValueError('SOURCE_SPECIFIC_NATIVE_CANARY_MISSING')
        q=read_json(_reference(settings.workspace,ref))
        if (q.get('schema')!='factory-native-qualification-v1' or q.get('status')!='PASS_BOUNDED_NATIVE_CANARY' or q.get('machine_fingerprint')!=fingerprint or
            q.get('environment_sha256')!=campaign['environment_sha256']):
            raise ValueError('FRESH_NATIVE_CANARY_REQUIRED')
        context_ref=campaign['contexts'][request['source']['descriptor_id']]
        if q.get('context_sha256')!=context_ref['sha256']:raise ValueError('CANARY_FOR_DIFFERENT_SOURCE_CONTEXT')
        if q.get('valid_until_utc')!=campaign['valid_until_utc']:raise ValueError('CANARY_DEADLINE_CHANGED')
        proof=read_json(_reference(settings.workspace,q['execution_proof']))
        if not (proof.get('source_unchanged') is True and proof.get('cleanup_proven') is True and
                proof.get('qualification') is True and proof.get('open_only_proven') is True and
                proof.get('worker_exit')==0 and proof.get('worker_sha256')==WORKER_SHA and proof.get('native_calls')==1):
            raise ValueError('NATIVE_CANARY_PROOF_NOT_ACCEPTED')
    limits=dict(environment['limits']);limits.pop('native_session_deadline_utc',None)
    return {'context':context,'environment':environment,'campaign':campaign,'limits':limits,
        'worker':exe,'machine_fingerprint':fingerprint,'workspace':settings.workspace}
