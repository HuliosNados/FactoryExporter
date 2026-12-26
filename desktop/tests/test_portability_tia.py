"""Project-only TIA admission and workspace-relative worker installation."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

from coordinator import tia_v17
from coordinator.adapters.tia_v17 import TiaV17Adapter
from coordinator.files import atomic_json, digest
from factory_desktop.services.project_browser import scan_projects


class TiaPortabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.source = self.root / 'project/p.ap17'
        self.source.parent.mkdir()
        self.source.write_bytes(b'SYNTHETIC descriptor')
        (self.source.parent / 'System').mkdir()
        (self.source.parent / 'System/PEData.plf').write_bytes(b'SYNTHETIC project data')

    def project(self):
        project_uuid = str(uuid.uuid4())
        return dict(id='local_' + project_uuid, project_uuid=project_uuid, name='Synthetic',
                    version='17', path=str(self.source), source_hash=digest(self.source),
                    identity_status='PROJECT_ONLY', metadata={'identity_scope': 'PROJECT_ONLY'})

    def test_unregistered_project_can_be_exported_without_factory_tables(self):
        try:
            request = tia_v17.project_request_v17(self.project(), self.workspace)
            actual = TiaV17Adapter(self.workspace)._source(request)
        except (ValueError, KeyError) as error:
            self.fail('Project-only TIA export still requires a factory registry: ' + str(error))
        self.assertEqual(actual, self.source)
        self.assertEqual(request['identity']['scope'], 'PROJECT_ONLY')
        self.assertNotIn('asset_uuid', request['identity'])

    def test_project_browser_offers_unregistered_project_when_environment_is_ready(self):
        capabilities = dict(classic={}, tia=dict(apis={'17': 'synthetic API'},
            openness_member=True, project_ready={'17': True}))
        snapshot = scan_projects(self.workspace, [self.source], self.root / 'exports', capabilities=capabilities)
        self.assertEqual(len(snapshot['projects']), 1)
        row = snapshot['projects'][0]
        self.assertTrue(row['ready'], row.get('reasons', row))
        self.assertEqual(row['identity_status'], 'PROJECT_ONLY')

    def test_worker_package_installs_inside_the_selected_workspace(self):
        package = self.root / 'package'
        package.mkdir()
        worker = package / 'TiaWorker.exe'
        worker.write_bytes(b'SYNTHETIC current worker')
        atomic_json(package / 'BUILD.json', dict(schema='factory-tia-direct-worker-v1',
            protocol_version=2, capabilities=['workspace_paths', 'project_only'],
            sha256=digest(worker), bytes=worker.stat().st_size, base_worker_sha256='different-current-source'))
        with patch.object(tia_v17, 'direct_worker_package', return_value=package):
            try:
                installed, pin = tia_v17.prepare_direct_worker('17', workspace=self.workspace)
            except (TypeError, ValueError) as error:
                self.fail('Worker installation still depends on the historical package: ' + str(error))
        self.assertTrue(installed.is_relative_to(self.workspace))
        self.assertEqual(installed.read_bytes(), worker.read_bytes())
        self.assertEqual(pin, digest(worker))
        installed.write_bytes(b'changed executable')
        with patch.object(tia_v17, 'direct_worker_package', return_value=package), self.assertRaises(ValueError):
            tia_v17.prepare_direct_worker('17', workspace=self.workspace)

    def test_v17_can_use_the_default_all_generations_source_build(self):
        package_root=self.root/'application';common=package_root/'dependencies/TIA_DIRECT_ALL'
        atomic_json(common/'BUILD.json',{'schema':'factory-tia-direct-worker-v1','protocol_version':2})
        with patch.object(tia_v17,'PACKAGE',package_root):
            self.assertEqual(tia_v17.direct_worker_package('17'),common)

    def test_api_installation_root_name_does_not_determine_compatibility(self):
        portal=self.root/'custom installation name';api=portal/'PublicAPI/V17';api.mkdir(parents=True)
        for name in tia_v17.DLL_NAMES:(api/name).write_bytes(b'SYNTHETIC API')
        (portal/'Bin').mkdir();(portal/'Bin/Siemens.Automation.Portal.exe').write_bytes(b'SYNTHETIC portal')
        found=tia_v17.discover_api_directories([portal])
        self.assertEqual(found.get('17'),api)
        try:observed=tia_v17.api_files(api,'17')
        except ValueError as error:self.fail('A custom installation root name was rejected: '+str(error))
        self.assertEqual(observed['portal']['path'],str(portal/'Bin/Siemens.Automation.Portal.exe'))

    def test_missing_or_moved_environment_profile_is_reprobed_automatically(self):
        portal=self.root/'current install';api=portal/'PublicAPI/V17';api.mkdir(parents=True)
        for name in tia_v17.DLL_NAMES:(api/name).write_bytes(b'SYNTHETIC current API')
        (portal/'Bin').mkdir();(portal/'Bin/Siemens.Automation.Portal.exe').write_bytes(b'SYNTHETIC portal')
        with patch.object(tia_v17,'discover_api_directories',return_value={'17':api}), \
             patch.object(tia_v17,'machine_fingerprint',return_value='new-computer'), \
             patch.object(tia_v17,'require_effective_openness_token',return_value=None):
            for previous in (None,{'schema':'factory-tia-v17-environment-v1','machine':'old-computer',
                    'api':{tia_v17.DLL_NAMES[0]:{'path':str(self.root/'old-missing/api.dll')}}}):
                if previous:atomic_json(self.workspace/tia_v17.environment_file('17'),previous)
                try:observed=tia_v17.environment_api(self.workspace,'17')
                except (ValueError,OSError) as error:self.fail('A moved environment still requires manual requalification: '+str(error))
                self.assertEqual(observed[tia_v17.DLL_NAMES[0]]['path'],str(api/tia_v17.DLL_NAMES[0]))

    def test_workspace_inside_original_is_rejected_before_worker_installation(self):
        request=tia_v17.project_request_v17(self.project(),self.workspace)
        bad_workspace=self.source.parent/'inside-original'
        import coordinator.adapters.tia_v17 as adapter_module
        with patch.object(adapter_module,'load_environment',side_effect=AssertionError('Worker installation must not start')):
            try:verdict=TiaV17Adapter(bad_workspace).preflight(request)
            except AssertionError as error:self.fail(str(error))
        self.assertFalse(verdict['eligible'])
        self.assertIn('WORKSPACE_INSIDE_SOURCE_CONTAINER',';'.join(verdict['reasons']))
        self.assertFalse(bad_workspace.exists())


@unittest.skipUnless(os.name == 'nt', 'Windows .NET compiler required')
class PortableWorkerContractTests(unittest.TestCase):
    def test_current_sources_build_and_validate_requests_without_loading_siemens(self):
        """Compile only into temporary fixtures; exercise real worker boundaries."""
        compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        if not compiler.is_file(): self.skipTest('Windows .NET compiler unavailable')
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            package = root / 'worker'
            result = subprocess.run([sys.executable, '-B', 'tools/build_tia_direct_worker.py', '--output', str(package)],
                capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, (result.stderr + result.stdout).decode('utf-8', 'replace'))
            worker = package / 'TiaWorker.exe'
            info = subprocess.run([str(worker), '--capabilities'], capture_output=True, timeout=10)
            import json
            self.assertEqual(info.returncode, 0, info.stderr)
            self.assertEqual(json.loads(info.stdout)['protocol_version'], 2)
            source = root / 'project.ap17'
            source.write_bytes(b'SYNTHETIC')
            workspace = root / 'workspace'
            request_file = workspace / 'KT4_TIA_LAB/runs/n123/request.json'
            request = dict(workspace_root=str(workspace), source_mode='ORIGINAL', source_path=str(source),
                descriptor_sha256=digest(source), descriptor_id='local_synthetic', kind='PROJECT',
                expected_version='17', portal_generation='17', engineering_dll_path=str(root / 'unused.dll'),
                max_native_objects=100, max_navigation_depth=10)
            atomic_json(request_file, request)
            valid = subprocess.run([str(worker), '--request', str(request_file), '--validate-request'],
                capture_output=True, timeout=10)
            self.assertEqual(valid.returncode, 0, valid.stderr + valid.stdout)
            request['workspace_root'] = str(root / 'different-workspace')
            atomic_json(request_file, request)
            invalid = subprocess.run([str(worker), '--request', str(request_file), '--validate-request'],
                capture_output=True, timeout=10)
            self.assertNotEqual(invalid.returncode, 0)
            lifecycle = request_file.parent / 'portal_lifecycle.json'
            if lifecycle.exists():
                proof = json.loads(lifecycle.read_text(encoding='utf-8-sig'))
                self.assertFalse(proof.get('portal_start_attempted'))
                self.assertFalse(proof.get('portal_constructed'))

    def test_prepare_direct_worker_auto_builds_protocol_2_into_workspace_and_caches(self):
        """Missing or legacy protocol-1 bundled packages auto-build into workspace on Windows."""
        import json
        from coordinator import tia_worker_build
        compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        if not compiler.is_file():
            self.skipTest('Windows .NET compiler unavailable')
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            workspace = root / 'workspace'
            workspace.mkdir()
            legacy_pkg = root / 'legacy_pkg'
            legacy_pkg.mkdir()
            legacy_exe = legacy_pkg / 'TiaWorker.exe'
            legacy_exe.write_bytes(b'old protocol 1 binary')
            atomic_json(legacy_pkg / 'BUILD.json', dict(
                schema='factory-tia-direct-worker-v1',
                protocol_version=1,
                sha256=digest(legacy_exe),
                bytes=legacy_exe.stat().st_size,
            ))

            # Works when bundled package is missing OR only has old protocol_version=1
            for pkg in (root / 'missing_pkg', legacy_pkg):
                with self.subTest(pkg=pkg.name), patch.object(tia_v17, 'direct_worker_package', return_value=pkg):
                    worker, sha = tia_v17.prepare_direct_worker('17', workspace=workspace)
                    self.assertTrue(worker.is_relative_to(workspace / 'OpennessWorkers'))
                    self.assertTrue(worker.parent.name.startswith('Built_'))
                    self.assertEqual(digest(worker), sha)

            # Verify built binary reports protocol_version == 2
            info = subprocess.run([str(worker), '--capabilities'], capture_output=True, timeout=10)
            self.assertEqual(info.returncode, 0, info.stderr)
            self.assertEqual(json.loads(info.stdout)['protocol_version'], 2)

            # Second call reuses cached build without invoking csc.exe
            with patch.object(tia_v17, 'direct_worker_package', return_value=root / 'missing_pkg'), \
                 patch.object(tia_worker_build.subprocess, 'run', side_effect=AssertionError('Cache hit must not recompile')):
                worker2, sha2 = tia_v17.prepare_direct_worker('17', workspace=workspace)
            self.assertEqual((worker2, sha2), (worker, sha))

            # Tampering with cached worker fails closed
            worker.write_bytes(b'tampered')
            with patch.object(tia_v17, 'direct_worker_package', return_value=root / 'missing_pkg'), \
                 self.assertRaisesRegex(ValueError, 'TIA_V17_DIRECT_WORKER_CHANGED'):
                tia_v17.prepare_direct_worker('17', workspace=workspace)

    def test_auto_build_reports_compiler_missing_when_csc_absent(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            workspace = root / 'workspace'
            workspace.mkdir()
            empty_windir = root / 'empty_windows'
            empty_windir.mkdir()
            with patch.object(tia_v17, 'direct_worker_package', return_value=root / 'missing_pkg'), \
                 patch.dict(os.environ, {'WINDIR': str(empty_windir), 'SystemRoot': str(empty_windir)}):
                ok, reason = tia_v17.direct_worker_available('17')
                self.assertFalse(ok)
                self.assertIn('TIA_WORKER_COMPILER_MISSING', reason)
                with self.assertRaisesRegex(ValueError, 'TIA_WORKER_COMPILER_MISSING'):
                    tia_v17.prepare_direct_worker('17', workspace=workspace)
