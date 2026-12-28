"""Strict data-only request protocol shared by Desktop and CLI."""
import copy
import re
import uuid
from pathlib import Path,PureWindowsPath
from typing import TypedDict
from .files import canonical

JobRequest = dict
Submission = dict
JobStatus = dict
JobResult = dict
TERMINAL = frozenset({'BLOCKED','SUCCEEDED','PARTIAL','FAILED','INTERRUPTED','CANCELLED'})
ACTIVE = frozenset({'PREPARING','RUNNING','VERIFYING'})
TIA_GENERATIONS = ('13', '14', '15', '15.1', '16', '17')
TIA_PROJECT_PROFILES = ('TIA_PROJECT', 'TIA_V17_PROJECT')
TIA_EXPORT_MODES = ('compact', 'full')
TIA_PROJECT_SELECTION = {'object_id': 'TIA_ENTIRE_PROJECT', 'owner': 'PROJECT_SCOPE', 'software': 'TIA_PORTAL'}
WINCC_FLEX_PROJECT_PROFILE = 'WINCC_FLEX_PROJECT'
WINCC_FLEX_PROJECT_SELECTION = {'object_id':'WINCC_FLEX_ENTIRE_PROJECT', 'owner':'PROJECT_SCOPE', 'software':'WINCC_FLEXIBLE'}
STARTER_PROJECT_PROFILE = 'STARTER_PROJECT'
STARTER_PROJECT_SELECTION = {'object_id': 'STARTER_ENTIRE_PROJECT', 'owner': 'PROJECT_SCOPE', 'software': 'STARTER'}


def tia_project_suffix(generation):
    return '.ap' + generation.replace('.', '_') if generation in TIA_GENERATIONS else None


def uid(value):
    if not isinstance(value,str) or str(uuid.UUID(value))!=value:raise ValueError('UUID_REQUIRED')
    return value


def sha(value):
    if not isinstance(value,str) or not re.fullmatch('[0-9a-f]{64}',value):raise ValueError('SOURCE_SHA256_REQUIRED')
    return value


def text(value):
    if not isinstance(value,str) or not value.strip() or len(value)>4096 or any(ord(c)<32 for c in value):raise ValueError('TEXT_REQUIRED')
    return value


def identity_key(request):
    """Return the scoped UUID without promoting a project UUID to physical identity."""
    identity=request['identity']
    return identity['project_uuid'] if identity.get('scope')=='PROJECT_ONLY' else identity['asset_uuid']


def validate_request(document: dict) -> JobRequest:
    if not isinstance(document,dict):raise ValueError('REQUEST_OBJECT_REQUIRED')
    allowed={'schema','request_id','operation','execution_kind','profile','source','identity','selection','checkpoint'}
    modern=document.get('schema')=='factory-job-request-v3'
    if (set(document)-allowed-({'delivery'} if modern else set()) or not allowed.issubset(document)
            or len(canonical(document))>256*1024):raise ValueError('REQUEST_FIELDS_OR_SIZE')
    d=copy.deepcopy(document)
    if d['schema'] not in ('factory-job-request-v2','factory-job-request-v3'):raise ValueError('REQUEST_SCHEMA')
    if 'delivery' in d:
        delivery=d['delivery']
        if not isinstance(delivery,dict) or set(delivery)!={'destination'}:raise ValueError('DELIVERY_FIELDS')
        text(delivery['destination'])
        if not Path(delivery['destination']).is_absolute():raise ValueError('DELIVERY_DESTINATION_ABSOLUTE_REQUIRED')
    uid(d['request_id'])
    if d['operation'] not in ('create','continue','rebuild'):raise ValueError('OPERATION_UNSUPPORTED')
    if d['execution_kind'] not in ('SIMULATED','NATIVE','OFFLINE'):raise ValueError('EXECUTION_KIND')
    if d['profile'] not in ('DIAGNOSTIC_CORE','INVENTORY',*TIA_PROJECT_PROFILES,STARTER_PROJECT_PROFILE,WINCC_FLEX_PROJECT_PROFILE):raise ValueError('PROFILE_UNSUPPORTED')
    source=d['source'];identity=d['identity']
    if not isinstance(source,dict) or set(source)-{'descriptor_id','path','expected_sha256','container_manifest_sha256','format','exact_version','display_name','com_log_path','classic_mode','classic_engine','tia_mode'}:raise ValueError('SOURCE_FIELDS')
    for k in ['descriptor_id','path']:text(source.get(k))
    if modern and d['execution_kind']=='NATIVE' and not (Path(source['path']).is_absolute() or PureWindowsPath(source['path']).is_absolute()):raise ValueError('NATIVE_SOURCE_ABSOLUTE_REQUIRED')
    sha(source.get('expected_sha256'))
    if 'display_name' in source:
        if not modern or len(text(source['display_name']))>512:raise ValueError('SOURCE_DISPLAY_NAME')
    if source.get('container_manifest_sha256'):sha(source['container_manifest_sha256'])
    if not isinstance(identity,dict):raise ValueError('IDENTITY_FIELDS')
    if identity.get('scope')=='PROJECT_ONLY':
        if (not modern or source.get('format') not in ('STEP7_CLASSIC','TIA_PORTAL','STARTER','WINCC_FLEXIBLE') or d['execution_kind']!='NATIVE'
                or set(identity)!={'scope','project_uuid'}):raise ValueError('PROJECT_ONLY_CLASSIC_V3_REQUIRED')
        uid(identity['project_uuid'])
        if source['descriptor_id']!='local_'+identity['project_uuid']:raise ValueError('PROJECT_ONLY_DESCRIPTOR_MISMATCH')
        if source.get('format')=='TIA_PORTAL' and d['profile'] not in TIA_PROJECT_PROFILES:
            raise ValueError('PROJECT_ONLY_TIA_PROJECT_REQUIRED')
        if source.get('format')=='STARTER' and d['profile']!=STARTER_PROJECT_PROFILE:
            raise ValueError('PROJECT_ONLY_STARTER_PROJECT_REQUIRED')
    else:
        if set(identity)!={'asset_uuid','authoritative','reviewed'}:raise ValueError('IDENTITY_FIELDS')
        uid(identity['asset_uuid'])
        if identity['authoritative'] is not True or identity['reviewed'] is not True:raise ValueError('IDENTITY_NOT_REVIEWED')
    tasks=d['selection']
    if not isinstance(tasks,list) or not 1<=len(tasks)<=4096:raise ValueError('SELECTION_REQUIRED')
    v17=[{'object_id':'TIA_V17_ENTIRE_PROJECT','owner':'PROJECT_SCOPE','software':'TIA_PORTAL'}]
    if d['profile'] in TIA_PROJECT_PROFILES or tasks in (v17, [TIA_PROJECT_SELECTION]):
        legacy_v17 = d['profile'] == 'TIA_V17_PROJECT'
        generation = source.get('exact_version')
        expected_tasks = v17 if legacy_v17 else [TIA_PROJECT_SELECTION]
        if (d['profile'] not in TIA_PROJECT_PROFILES or tasks != expected_tasks or not modern
                or d['execution_kind'] != 'NATIVE' or d['operation'] != 'create'
                or source.get('format') != 'TIA_PORTAL'
                or (legacy_v17 and generation != '17')
                or PureWindowsPath(source['path']).suffix.lower() != tia_project_suffix(generation)
                or not source.get('container_manifest_sha256')):
            raise ValueError('TIA_V17_PROJECT_REQUEST_REQUIRED' if legacy_v17 else 'TIA_PROJECT_REQUEST_REQUIRED')
        if 'tia_mode' in source and source['tia_mode'] not in TIA_EXPORT_MODES:
            raise ValueError('TIA_EXPORT_MODE')
    elif 'tia_mode' in source:
        raise ValueError('TIA_EXPORT_MODE')
    if (d['profile'] == WINCC_FLEX_PROJECT_PROFILE or source.get('format') == 'WINCC_FLEXIBLE'
            or any(isinstance(t, dict) and t.get('software') == 'WINCC_FLEXIBLE' for t in tasks)):
        if (d['profile'] != WINCC_FLEX_PROJECT_PROFILE or tasks != [WINCC_FLEX_PROJECT_SELECTION]
                or not modern or d['execution_kind'] != 'NATIVE' or d['operation'] != 'create'
                or source.get('format') != 'WINCC_FLEXIBLE'
                or PureWindowsPath(source['path']).suffix.lower() not in ('.hmi', '.s7p')
                or not source.get('container_manifest_sha256') or not d.get('delivery')):
            raise ValueError('WINCCFLEX_PROJECT_REQUEST_REQUIRED')
    if d['profile'] == STARTER_PROJECT_PROFILE or tasks == [STARTER_PROJECT_SELECTION]:
        if (d['profile'] != STARTER_PROJECT_PROFILE or tasks != [STARTER_PROJECT_SELECTION]
                or not modern or d['execution_kind'] != 'NATIVE' or d['operation'] != 'create'
                or source.get('format') != 'STARTER'
                or PureWindowsPath(source['path']).suffix.lower() != '.s7p'
                or not source.get('container_manifest_sha256')
                or 'delivery' not in d):
            raise ValueError('STARTER_PROJECT_REQUEST_REQUIRED')
    legacy=[{'object_id':'CLASSIC_PROJECT_LEGACY_FULL','owner':'PROJECT_SCOPE','software':'STEP7_CLASSIC'}]
    native_classic=[{'object_id':'CLASSIC_PROJECT_NATIVE_READER','owner':'PROJECT_SCOPE','software':'STEP7_CLASSIC'}]
    if any(isinstance(row,dict) and row.get('object_id')=='CLASSIC_PROJECT_NATIVE_READER' for row in tasks):
        if (tasks!=native_classic or d['execution_kind']!='NATIVE' or source.get('format')!='STEP7_CLASSIC'
                or d['operation']!='create' or not modern or 'delivery' not in d):
            raise ValueError('CLASSIC_NATIVE_ROUTE_REQUIRED')
        if source.get('classic_engine')!='native_reader':
            raise ValueError('CLASSIC_ENGINE_REQUIRED')
        if 'com_log_path' in source:
            raise ValueError('CLASSIC_NATIVE_NO_COM_PATH')
        if source.get('classic_mode', 'full') != 'full':
            raise ValueError('CLASSIC_NATIVE_FULL_EXPORT_REQUIRED')
    elif any(isinstance(row,dict) and row.get('object_id')=='CLASSIC_PROJECT_LEGACY_FULL' for row in tasks):
        if (tasks!=legacy or d['execution_kind']!='NATIVE' or source.get('format')!='STEP7_CLASSIC'
                or d['operation'] not in ('create','continue') or not modern or 'delivery' not in d):
            raise ValueError('CLASSIC_LEGACY_ROUTE_REQUIRED')
        log_path=text(source.get('com_log_path'))
        if not (Path(log_path).is_absolute() or PureWindowsPath(log_path).is_absolute()):raise ValueError('CLASSIC_LEGACY_COM_PATH_REQUIRED')
        if 'classic_mode' in source and source['classic_mode'] not in ('full','incremental'):
            raise ValueError('CLASSIC_EXPORT_MODE')
        if 'classic_engine' in source and source['classic_engine']!='com_legacy':
            raise ValueError('CLASSIC_ENGINE_MISMATCH')
    elif 'com_log_path' in source or 'classic_mode' in source or 'classic_engine' in source:raise ValueError('CLASSIC_LEGACY_ROUTE_REQUIRED')
    seen=set()
    for row in tasks:
        if not isinstance(row,dict) or set(row)!={'object_id','owner','software'}:raise ValueError('SELECTION_FIELDS')
        key=tuple(text(row[k]) for k in ('owner','software','object_id'))
        if key in seen:raise ValueError('DUPLICATE_SELECTION')
        seen.add(key)
    checkpoint=d['checkpoint']
    if d['operation']=='continue':
        if not isinstance(checkpoint,dict) or set(checkpoint)!={'job_id','receipt_sha256'}:raise ValueError('CHECKPOINT_REQUIRED')
        uid(checkpoint['job_id']);sha(checkpoint['receipt_sha256'])
    elif checkpoint is not None:raise ValueError('CHECKPOINT_NOT_ALLOWED')
    if d['operation']=='rebuild' and d['execution_kind']!='OFFLINE':raise ValueError('REBUILD_OFFLINE_ONLY')
    return d
