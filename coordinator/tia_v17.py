"""Reviewed V17 project admission and the local Openness installation profile."""

import csv
import hashlib
import ntpath
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path

from .contracts import TIA_GENERATIONS, TIA_PROJECT_SELECTION, tia_project_suffix, validate_request
from .files import atomic_json, canonical, digest, no_links, read_json, source_path, within
from .native_context import (C3_WORKSPACE, PACKAGE, machine_fingerprint,
                             require_effective_openness_token, source_manifest_pin, source_manifest_matches)

PROFILE = 'TIA_V17_PROJECT'
SELECTION = {'object_id': 'TIA_V17_ENTIRE_PROJECT', 'owner': 'PROJECT_SCOPE', 'software': 'TIA_PORTAL'}
DLL_NAMES = ('Siemens.Engineering.dll', 'Siemens.Engineering.Hmi.dll')
API_FOLDERS = {'13': 'V13 SP1', '14': 'V14 SP1', '15': 'V15', '15.1': 'V15.1', '16': 'V16', '17': 'V17'}
API_ASSEMBLIES = {'13': '1.2.0.0', '14': '14.0.1.0', '15': '15.0.0.0',
                  '15.1': '15.1.0.0', '16': '16.0.0.0', '17': '17.0.0.0'}


def portal_folder(generation):
    return 'Portal V' + generation.replace('.', '_')


def environment_file(generation):
    if generation not in TIA_GENERATIONS:
        raise ValueError('TIA_GENERATION_UNSUPPORTED')
    return 'config/tia_v' + generation.replace('.', '_') + '.json'


def discover_api_directories(roots):
    found = {}
    for root in sorted(set(roots), key=lambda path: str(path).casefold()):
        for generation, api in API_FOLDERS.items():
            expected = portal_folder(generation)
            direct=root/'PublicAPI'/api
            portal = root if all((direct/dll).is_file() for dll in DLL_NAMES) else root / expected
            directory = portal / 'PublicAPI' / api
            if ((portal / 'Bin/Siemens.Automation.Portal.exe').is_file()
                    and all((directory / dll).is_file() for dll in DLL_NAMES)):
                found.setdefault(generation, directory)
    return found


def installed_api_directories():
    """Find current installations from Windows metadata and conventional roots."""
    roots={Path(os.environ[key])/'Siemens/Automation' for key in ('ProgramFiles','ProgramFiles(x86)') if os.environ.get(key)}
    if os.name=='nt':
        import winreg
        for flags in (winreg.KEY_WOW64_32KEY,winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',0,winreg.KEY_READ|flags) as key:
                    for index in range(winreg.QueryInfoKey(key)[0]):
                        try:
                            with winreg.OpenKey(key,winreg.EnumKey(key,index)) as item:
                                name=winreg.QueryValueEx(item,'DisplayName')[0]
                                if 'TIA Portal' in name or ('SIMATIC' in name and 'STEP 7' in name):
                                    location=winreg.QueryValueEx(item,'InstallLocation')[0]
                                    if location:roots.add(Path(location))
                        except OSError:continue
            except OSError:continue
    return discover_api_directories(roots)


def _binding_path_key(value):
    """Canonicalize an existing local path (e.g. Windows 8.3 alias) without following links."""
    if not value:
        return ''
    try:
        candidate = Path(value)
        if candidate.exists():
            return ntpath.normcase(ntpath.normpath(str(no_links(candidate).resolve())))
    except (OSError, ValueError):
        pass
    return ntpath.normcase(ntpath.normpath(str(value)))


def reviewed_source(workspace, source, descriptor, asset):
    identity = read_json(within(workspace, 'config/classic/identity.json'))
    tables = {}
    for name in ('registry', 'bindings'):
        ref = identity[name]
        path = within(workspace, ref['path'])
        if digest(path) != ref['sha256']:
            raise ValueError('TIA_V17_IDENTITY_PIN_CHANGED')
        with path.open(encoding='utf-8-sig', newline='') as stream:
            tables[name] = list(csv.DictReader(stream))
    assets = [r for r in tables['registry'] if r['AssetUuid'] == asset and r['Status'] == 'ACTIVE']
    key = _binding_path_key(source)
    alias = None
    direct_bindings = [r for r in tables['bindings'] if r['BindingStatus'] == 'REVIEWED'
                       and _binding_path_key(r['ProjectPath']) == key]
    if not direct_bindings:
        from .tia_source_copies import verified_copy_aliases
        copies = [row for row in verified_copy_aliases(workspace,strict=False)
                  if _binding_path_key(row['copy_path']) == key
                  and (row['descriptor_id'], row['asset_uuid']) == (descriptor, asset)]
        if len(copies) == 1:
            alias = copies[0]
            key = _binding_path_key(alias['original_path'])
    bindings = [r for r in tables['bindings'] if r['BindingStatus'] == 'REVIEWED'
                and _binding_path_key(r['ProjectPath']) == key]
    if (len(assets) != 1 or len(bindings) != 1 or
            (bindings[0]['AssetUuid'], bindings[0]['ProjectKey']) != (asset, descriptor)):
        raise ValueError('TIA_V17_REVIEWED_SOURCE_REQUIRED')
    return alias


def validate_container(source, generation='17'):
    source = source_path(source)
    data = no_links(source.parent / 'System/PEData.plf')
    suffix = tia_project_suffix(generation)
    if source.suffix.lower() != suffix or not source.is_file() or not data.is_file():
        raise ValueError('TIA_V17_PROJECT_CONTAINER_REQUIRED')
    if sum(p.is_file() for p in source.parent.glob('*' + suffix)) != 1:
        raise ValueError('TIA_V17_AMBIGUOUS_PROJECT_CONTAINER')
    return source


def direct_source_manifest(source, *, ignore_created_device_folders=False):
    from .native_execution import helpers
    source = Path(source)
    manifest = helpers()[0].tree_manifest(source.parent, do_hash=True)
    sidecars = {source.with_suffix('.info').name.casefold()}
    if ignore_created_device_folders:
        sidecars.add('im/hmi/devicefolders.dat')
    def portal_sidecar(relative):
        name = relative.casefold()
        return (name in sidecars or re.fullmatch(r'system/~pedata\.[0-9]+', name) is not None
                or name.startswith('im/searchindex/'))

    for problem in manifest['errors']:
        path = Path(problem['path'])
        if (problem['code'] != 'READ_FAILED' or not path.is_relative_to(source.parent)
                or not portal_sidecar(path.relative_to(source.parent).as_posix())):
            raise ValueError('TIA_V17_SOURCE_MANIFEST_INCOMPLETE: ' + str(problem))
    excluded, files = [], []
    for row in manifest['files']:
        if portal_sidecar(row['relative_path']):
            excluded.append(row['relative_path'])
        else:
            files.append((row['relative_path'], row['size_bytes'], row['sha256']))
    manifest['observed_portal_sidecars'] = sorted(excluded)
    manifest['direct_source_sha256'] = hashlib.sha256(canonical(sorted(files))).hexdigest()
    return manifest


def direct_source_matches(before, pin):
    return (pin == before.get('direct_source_sha256')
            or (before.get('complete') is True and source_manifest_matches(before,pin)))


def direct_open_payload(source):
    source = source_path(source)
    if not source.is_file():
        raise ValueError('TIA_PROJECT_SOURCE_NOT_FOUND: ' + str(source))
    length = len(str(source.parent.resolve()).encode('utf-16-le')) // 2
    if length > 143:
        raise ValueError('TIA_PROJECT_PATH_TOO_LONG: каталог проекта содержит '
                         f'{length} символов при пределе Siemens 143. '
                         'Siemens также отказал в открытии через имена 8.3 и временный диск. '
                         'Нужно более короткое обычное расположение исходного проекта; '
                         'экспортер исходники не перемещал.')
    return {'source_path': str(source), 'source_mode': 'ORIGINAL', 'copy_open_mode': 'PRIMARY'}


def direct_path_matches(source, payload, native_path=None):
    """Bind an existing short-name route to the exact admitted container."""
    from .tia_paths import same_source_path
    return (payload.get('source_mode') == 'ORIGINAL' and 'copy_path' not in payload
            and payload.get('source_original_path', str(source)) == str(source)
            and same_source_path(payload.get('source_path'), source)
            and (native_path is None or same_source_path(native_path, source)))


def verify_direct_source(before, source):
    generated = (Path(source).suffix.casefold() in ('.ap15', '.ap15_1')
                 and all(row['relative_path'].casefold() != 'im/hmi/devicefolders.dat' for row in before['files']))
    for attempt in range(7):
        try:
            after = direct_source_manifest(source, ignore_created_device_folders=generated)
        except (OSError, ValueError) as error:
            if attempt == 6:
                return {'source_unchanged': False, 'error': str(error)}
            time.sleep(0.5)
        else:
            unchanged = before['direct_source_sha256'] == after['direct_source_sha256']
            return {'source_unchanged': unchanged, 'after': after, 'portal_sidecars_excluded': True}


def project_request_v17(project, workspace, destination=None, *, tia_mode=None):
    """Admit a local project; reviewed physical attachment remains optional."""
    generation = str(project.get('version', '17'))
    source = validate_container(project['path'], generation)
    if project.get('identity_status')=='REVIEWED' and project.get('asset_uuid'):
        descriptor,asset=project['descriptor_id'],project['asset_uuid']
        reviewed_source(workspace,source,descriptor,asset)
        identity={'asset_uuid':asset,'reviewed':True,'authoritative':True}
    else:
        project_uuid=project.get('project_uuid') or str(uuid.uuid5(uuid.NAMESPACE_URL,
            'factory-exporter-local-project:'+ntpath.normcase(str(source))))
        identity={'scope':'PROJECT_ONLY','project_uuid':project_uuid}
        descriptor='local_'+project_uuid
    source_hash = digest(source)
    if project['source_hash'] != source_hash:
        raise ValueError('TIA_V17_SOURCE_CHANGED_REFRESH')
    manifest = direct_source_manifest(source)
    container_hash = manifest['direct_source_sha256']
    descriptor_row = next(row for row in manifest['files'] if row['relative_path'] == source.name)
    if descriptor_row['sha256'] != source_hash:
        raise ValueError('TIA_V17_SOURCE_CHANGED_REFRESH')
    name = project.get('name') or source.stem
    machine = (project.get('machine') or '').strip()
    if (machine
            and machine.casefold() not in ('unknown', 'самостоятельный проект', 'локальный проект')
            and not name.casefold().startswith(machine.casefold())):
        name = f'{machine} · {name}'
    doc = {'schema': 'factory-job-request-v3', 'request_id': str(uuid.uuid4()), 'operation': 'create',
           'execution_kind': 'NATIVE', 'profile': PROFILE if generation == '17' else 'TIA_PROJECT', 'checkpoint': None,
           'selection': [dict(SELECTION if generation == '17' else TIA_PROJECT_SELECTION)], 'identity': identity,
           'source': {'format': 'TIA_PORTAL', 'exact_version': generation, 'descriptor_id': descriptor,
                      'display_name': name, 'path': str(source),
                      'expected_sha256': source_hash, 'container_manifest_sha256': container_hash}}
    if tia_mode is not None:
        doc['source']['tia_mode'] = tia_mode
    if destination is not None:
        doc['delivery'] = {'destination': str(Path(destination).absolute())}
    return validate_request(doc)


def worker_path(workspace=None):
    """Use the current versioned worker for both direct and copy-based requests."""
    return prepare_direct_worker('17',workspace=workspace)[0]


def prepare_worker(workspace=None):
    """Compatibility entry point for callers that previously installed C3."""
    return worker_path(workspace)


def direct_worker_package(generation):
    """Use the common current-source build, retaining the old V17 package layout."""
    common=within(PACKAGE,'dependencies/TIA_DIRECT_ALL')
    if (common/'BUILD.json').is_file():return common
    return within(PACKAGE,'dependencies/TIA_DIRECT') if generation=='17' else common


def direct_worker_pin(generation='17'):
    """Read the selected build's integrity and protocol, independent of C3 ancestry."""
    build = read_json(within(direct_worker_package(generation), 'BUILD.json'))
    if (build.get('schema') != 'factory-tia-direct-worker-v1'
            or not isinstance(build.get('sha256'), str) or len(build['sha256']) != 64
            or any(c not in '0123456789abcdef' for c in build['sha256'])
            or type(build.get('bytes')) is not int or build['bytes']<=0):
        raise ValueError('TIA_V17_DIRECT_WORKER_MANIFEST')
    return build


def _bundled_worker_ready(generation='17'):
    """Return ``(package_dir, build_manifest)`` when a protocol-2 bundled worker exists."""
    package = direct_worker_package(generation)
    manifest_path = package / 'BUILD.json'
    exe_path = package / 'TiaWorker.exe'
    if not manifest_path.is_file() or not exe_path.is_file():
        return None
    build = direct_worker_pin(generation)
    if build.get('protocol_version', 1) != 2:
        return None
    return package, build


def direct_worker_available(generation='17'):
    """Read-only readiness check: bundled protocol-2 worker OR source auto-build."""
    try:
        if _bundled_worker_ready(generation) is not None:
            return True, ''
    except (OSError, ValueError):
        pass
    from .tia_worker_build import can_build_direct_worker
    return can_build_direct_worker(PACKAGE)


def prepare_direct_worker(generation='17', *, workspace=None):
    """Install a verified protocol-2 direct worker below the selected writable workspace.

    Prefers a pre-built bundled worker package (used in portable frozen builds).
    When running from source on Windows without a protocol-2 bundled worker,
    compiles ``TiaWorker.exe`` from the versioned C# sources directly into
    ``<workspace>/OpennessWorkers/Built_<key[:16]>/`` and reuses the cached build.
    """
    package = direct_worker_package(generation)
    manifest_path = package / 'BUILD.json'
    exe_path = package / 'TiaWorker.exe'
    bundled = None
    bundled_error = None
    if manifest_path.is_file():
        build = direct_worker_pin(generation)
        if build.get('protocol_version', 1) == 2 and exe_path.is_file():
            bundled = (package, build)
        elif build.get('protocol_version', 1) != 2:
            bundled_error = ValueError('TIA_WORKER_REBUILD_REQUIRED: tools/build_tia_direct_worker.py')
        else:
            bundled_error = FileNotFoundError(str(exe_path))

    if bundled is not None:
        pkg, build = bundled
        bundled_exe = within(pkg, 'TiaWorker.exe')
        worker = within(Path(workspace or C3_WORKSPACE), 'OpennessWorkers/Direct_' + build['sha256'][:16] + '/TiaWorker.exe')
        if not worker.exists():
            from .backup import copy_verified
            candidate = worker.with_name('install-' + uuid.uuid4().hex + '.exe')
            try:
                copy_verified(bundled_exe, candidate, build['sha256'], build['bytes'])
                try:
                    os.rename(candidate, worker)
                except FileExistsError:
                    pass
            finally:
                candidate.unlink(missing_ok=True)
        if worker.stat().st_size != build['bytes'] or digest(worker) != build['sha256']:
            raise ValueError('TIA_V17_DIRECT_WORKER_CHANGED')
        return worker, build['sha256']

    if not getattr(sys, 'frozen', False) and os.name == 'nt':
        from .tia_worker_build import build_direct_worker, worker_source_key
        cache_key, _, _, _ = worker_source_key(PACKAGE)
        target_dir = within(Path(workspace or C3_WORKSPACE), 'OpennessWorkers/Built_' + cache_key[:16])
        build = build_direct_worker(target_dir, package_root=PACKAGE, allow_existing_valid=True)
        worker = within(target_dir, 'TiaWorker.exe')
        if worker.stat().st_size != build['bytes'] or digest(worker) != build['sha256']:
            raise ValueError('TIA_V17_DIRECT_WORKER_CHANGED')
        return worker, build['sha256']

    if bundled_error is not None:
        raise bundled_error
    raise ValueError('TIA_WORKER_REBUILD_REQUIRED: tools/build_tia_direct_worker.py')


def api_files(api_dir, generation='17'):
    directory = source_path(api_dir)
    if (directory.name.casefold() != API_FOLDERS[generation].casefold()
            or directory.parent.name.casefold() != 'publicapi'):
        raise ValueError('TIA_EXACT_API_DIRECTORY_REQUIRED: V' + generation)
    portal = no_links(directory.parent.parent / 'Bin/Siemens.Automation.Portal.exe')
    return {name: {'path': str(path), 'sha256': digest(path)} for name, path in
            [('portal', portal), *[(dll, within(directory, dll)) for dll in DLL_NAMES]]}


def configure_environment(workspace, api_dir, generation='17'):
    require_effective_openness_token()
    api = api_files(api_dir, generation)
    worker = prepare_direct_worker(generation,workspace=workspace)[0]
    profile = {'schema': 'factory-tia-v17-environment-v1', 'machine': machine_fingerprint(),
               'worker_sha256': digest(worker), 'worker_protocol_version':2, 'api': api}
    atomic_json(within(workspace, environment_file(generation)), profile)
    status = 'WINDOWS_STATIC_V17_CHECKS_PASS' if generation == '17' else 'WINDOWS_STATIC_CHECKS_PASS'
    return {'status': status, 'generation': generation, 'native_calls': 0, 'worker': str(worker)}


def configure_environments(workspace, api_paths):
    ready, issues = [], {}
    for generation in TIA_GENERATIONS:
        if generation not in api_paths:
            issues[generation] = 'Точная установка Openness не найдена'
            continue
        try:
            configure_environment(workspace, Path(api_paths[generation]).parent, generation)
            ready.append(generation)
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            issues[generation] = str(error)
    return {'ready': ready, 'issues': issues}


def environment_api(workspace, generation='17', *, check_token=True):
    if os.name != 'nt':
        raise ValueError('WINDOWS_REQUIRED_FOR_NATIVE_ACCEPTANCE')
    if check_token:require_effective_openness_token()
    path = within(workspace, environment_file(generation))
    profile = read_json(path) if path.is_file() else {}
    if profile and profile.get('schema') != 'factory-tia-v17-environment-v1':
        raise ValueError('TIA_V17_ENVIRONMENT_CHANGED')
    engineering=source_path(profile['api'][DLL_NAMES[0]]['path']) if profile.get('api') else None
    if engineering is None or not engineering.is_file():
        directory=installed_api_directories().get(generation)
        if directory is None:raise ValueError('TIA_API_NOT_INSTALLED: V'+generation)
    else:directory=engineering.parent
    # Service-pack updates and machine moves cause a fresh observation, not a
    # prohibition based on old API bytes. The worker validates these current bytes.
    current=api_files(directory,generation)
    observed={**profile,'schema':'factory-tia-v17-environment-v1','machine':machine_fingerprint(),'api':current}
    if observed!=profile:atomic_json(path,observed)
    return current


def load_environment(workspace, *, direct=False, generation='17'):
    api = environment_api(workspace, generation)
    worker = prepare_direct_worker(generation,workspace=workspace) if direct else worker_path(workspace)
    return worker, api
