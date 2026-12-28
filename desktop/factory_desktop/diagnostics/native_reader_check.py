"""Exercise the shipped NativeReader queue and library with two local Classic fixtures."""

import os
from pathlib import Path
import sys
import tempfile

from coordinator.classic_legacy import _output_files
from coordinator.classic_native_reader import native_reader_request
from coordinator.cli import adapter_for
from coordinator.files import atomic_json, no_links, read_json, source_path, validate_source_workspace, within
from coordinator.managed_queue import append_requests, run_loop, start
from coordinator.pack_catalog import initialise
from coordinator.store import JobStore
from factory_desktop.services.pack_sources import register_saved_packs, scan_saved_packs
from factory_desktop.services.pack_version import load_saved_version
from factory_desktop.version import VERSION


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _temp_parent():
    """Keep recursive Windows cleanup working when descendants exceed MAX_PATH."""
    path = str(Path(tempfile.gettempdir()).resolve())
    if os.name == 'nt':
        return '\\\\?\\UNC\\' + path[2:] if path.startswith('\\\\') else '\\\\?\\' + path
    return path


def _check(root, projects, expected, report):
    """Run the operator queue, then reopen the two verified versions after merging."""
    workspace = root / 'w'
    library = initialise(root / 'r')
    requests = [native_reader_request({'path': project}, destination=library.root)
                for project in projects]
    append_requests(workspace, requests)
    start(workspace)
    outcome = run_loop(workspace, lambda request: adapter_for(workspace, request))
    _require(outcome['status'] == 'OPERATOR_QUEUE_IDLE', f"Queue did not finish: {outcome['status']}")

    receipts = {}
    with JobStore(workspace) as store:
        for index, (request, wanted) in enumerate(zip(requests, expected), start=1):
            status = store.status(request['request_id'])
            details = status['details']
            label = f'Project {index}'
            _require(status['state'] == 'SUCCEEDED' and status['sealed'] and status['native_verified'],
                     f"{label}: {status['state']}: {details.get('error') or details.get('admission')}")
            ref = details['receipt']
            receipt = read_json(within(workspace, ref['path']), 64 * 1024 * 1024,
                                expected_sha256=ref['sha256'])
            result = receipt['result']
            _require(result['classic_engine'] == 'native_reader' and result['native_calls'] == 0
                     and result['source_unchanged'] and result['remaining'] == result['missing'] == 0
                     and details['delivery_status'] == 'DIRECT_OUTPUT_VERIFIED',
                     f'{label}: offline export verification failed')
            _require(result['exported'] == wanted,
                     f"{label}: expected {wanted} exported blocks, got {result['exported']}")
            raw_files = result['raw_files']
            _require(sum(Path(item['path']).suffix == '.awl' and Path(item['path']).parent.name == 'blocks'
                         for item in raw_files) == wanted,
                     f'{label}: wrong number of AWL files in the RAW manifest')
            _require(any(Path(item['path']).name == 'NATIVE_READER_CLASSIC_V1.json' for item in raw_files),
                     f'{label}: missing structured NativeReader export')
            receipts[ref['sha256']] = (index, wanted, result)
            report['exports'].append({
                'project': index, 'blocks': wanted, 'protected': result['protected'],
                'binding_mode': result['binding_mode'], 'raw_files': len(raw_files),
            })

    scan = scan_saved_packs(workspace, library.root, marker_library=library.root)
    _require(not scan['warnings'], f"Project Pack discovery warnings: {scan['warnings']}")
    _require(len(register_saved_packs(library, scan, link_systems=False)) == 2,
             'Expected two Project Packs before merging')
    owners = {version['receipt_sha256']: pack['project_pack_id']
              for pack in library.list_projects()
              for version in library.list_versions(pack['project_pack_id'])}
    first, second = receipts
    merged = library.merge_projects(owners[second], owners[first])
    _require(merged['moved_count'] == 1, 'Expected exactly one moved RAW version')
    # A library refresh must resolve the merged aliases without recreating a pack.
    pack, = register_saved_packs(library, scan, link_systems=False)
    versions = library.list_versions(pack['project_pack_id'])
    _require(len(versions) == 2 and {version['receipt_sha256'] for version in versions} == set(receipts),
             'Merged Project Pack does not contain both original versions')
    for version in versions:
        index, wanted, result = receipts[version['receipt_sha256']]
        record = load_saved_version(workspace, pack, version, (), library.root)
        _require(len(record['raws']) == wanted, f'Project {index}: could not reopen all exported blocks')
        _require(_output_files(result['output_path']) == result['raw_files'],
                 f'Project {index}: RAW member set or contents changed after merge')
    report['merged_versions'] = len(versions)
    report['raw_files_verified'] = sum(item['raw_files'] for item in report['exports'])


def run(output, projects, expected):
    """Return a release-check exit code and write fresh evidence outside the fixtures."""
    output = no_links(output)
    if output.exists():
        raise FileExistsError(output)
    projects = tuple(map(source_path, projects))
    temp_parent = _temp_parent()
    for project in projects:
        validate_source_workspace(output.parent, project)
        validate_source_workspace(temp_parent, project)
    report = {
        'schema': 'factory-portable-native-reader-check-v1',
        'version': VERSION, 'frozen': bool(getattr(sys, 'frozen', False)),
        'passed': False, 'exports': [],
    }
    try:
        _require(len(set(projects)) == 2 and len(expected) == 2 and all(count > 0 for count in expected),
                 'Use two distinct STEP 7 Classic projects and two positive block counts')
        with tempfile.TemporaryDirectory(prefix='fe-nr-', dir=temp_parent) as directory:
            _check(no_links(directory), projects, expected, report)
        report['passed'] = True
    except Exception as error:
        report['error'] = f'{type(error).__name__}: {error}'
    atomic_json(output, report, immutable=True)
    return 0 if report['passed'] else 1
