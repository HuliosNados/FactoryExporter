"""Synthetic acceptance of STARTER project admission, receipts and Copilot UX."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from coordinator import mcp_server, pack_index
from coordinator.contracts import STARTER_PROJECT_PROFILE
from coordinator.files import atomic_json, digest, read_json
from coordinator.pack_catalog import initialise
from coordinator.store import JobStore
from factory_desktop.services import operator_jobs, starter_raw
from factory_desktop.services.classic_catalog import build_catalog
from factory_desktop.services.job_diagnostics import diagnose_job, explain_job
from factory_desktop.services.pack_payloads import index_objects
from factory_desktop.services.pack_sources import register_saved_packs, scan_saved_packs
from factory_desktop.services.project_browser import scan_projects
from factory_desktop.services.project_sources import scan_configured_sources
from factory_desktop.ui.chat_export_dialog import estimate_chat_export_plan
from factory_desktop.ui.index_browser import IndexBrowser
from factory_desktop.ui.window import MainWindow

from test_starter_stage1_detection import _create_plc_station_and_blocks, _create_starter_database
from test_starter_stage3_catalog_and_viewer import _seed_classic_receipt, _seed_starter_receipt

_APP = QApplication.instance() or QApplication([])
_CAPS = {'classic': {'available': False}, 'starter': {'available': True, 'static_ready': True}}


class StarterProjectsTests(unittest.TestCase):
    """Run the same project through discovery, COM projection and queue admission."""

    def setUp(self):
        """Create a small integrated container and independent output paths."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = self.root / 'workspace'
        self.output = self.root / 'output'
        folder = self.root / 'input'
        _create_starter_database(folder)
        _create_plc_station_and_blocks(folder)
        self.source = folder / 'Integr.s7p'
        self.source.write_bytes(b'fixture')
        self.config = {'sources': [str(self.source)], 'destination': str(self.output), 'mode': 'local'}

    def scan(self, caps=_CAPS):
        """Discover the standalone filesystem row without any Siemens calls."""
        return scan_projects(self.workspace, [self.source], self.output, capabilities=caps,
                             include_raw=False)

    def test_selected_and_filtered_drives_queue_without_classic_com(self):
        """The GUI and operator admission agree for all three export scopes."""
        from coordinator.settings import set_classic_engine
        set_classic_engine(self.workspace, 'com_legacy')
        window = MainWindow(self.workspace, auto_load=False)
        self.addCleanup(window.close)
        window.browser_config.update(self.config)
        window.apply_snapshot(self.scan())
        row = window.project_model.rows[0]
        self.assertFalse(row['ready'])
        self.assertTrue(row['metadata'].get('starter_ready'))
        self.assertIn('«Только приводы»', row['issues'])
        window.project_model.setData(window.project_model.index(0, 0), Qt.CheckState.Checked,
                                     Qt.ItemDataRole.CheckStateRole)
        self.assertTrue(window.starter_scope.isEnabled())
        window.environment_filter.setCurrentText('Simatic Manager')
        window.starter_scope.setCurrentIndex(window.starter_scope.findData('starter_only'))
        self.assertTrue(window.export_filtered_button.isEnabled())
        with (patch.object(window.tasks, 'start') as start,
              patch.object(window, 'refresh_classic_catalog') as refresh_com,
              patch('factory_desktop.ui.window.NotReadyProjectsDialog') as dialog):
            window.queue_projects(window.selected_projects())
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0]()['added'], 1)
            start.reset_mock()
            window.queue_filtered_projects()
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0]()['duplicates'], 1)
            dialog.assert_not_called()
            refresh_com.assert_not_called()
        with JobStore(self.workspace) as store:
            requests = [store.request(row[0]) for row in store.db.execute('SELECT id FROM jobs')]
        self.assertEqual([request['profile'] for request in requests], [STARTER_PROJECT_PROFILE])

        for scope in ('plc_only', 'plc_and_starter'):
            with self.subTest(scope=scope):
                window.starter_scope.setCurrentIndex(window.starter_scope.findData(scope))
                with (patch.object(window.tasks, 'start') as start,
                      patch('factory_desktop.ui.window.NotReadyProjectsDialog') as dialog):
                    dialog.return_value.exec.return_value = QDialog.DialogCode.Rejected
                    window.queue_projects(window.selected_projects())
                    dialog.assert_called_once()
                    start.assert_not_called()
                project = {**row, 'metadata': {**row['metadata'], 'starter_scope': scope}}
                with self.assertRaises(ValueError):
                    operator_jobs.add_projects(self.workspace, [project], destination=self.output)

    def test_starter_only_blocks_unready_environment_and_broken_source(self):
        """A missing or empty descriptor and failed STARTER checks all block admission."""
        for caps, data in (({**_CAPS, 'starter': {'available': True, 'static_ready': False}}, b'fixture'),
                           (_CAPS, b''), (_CAPS, None)):
            with self.subTest(caps=caps, data=data):
                project = self.scan(caps)['projects'][0]
                if data is None:
                    self.source.unlink()
                else:
                    self.source.write_bytes(data)
                project['metadata']['starter_scope'] = 'starter_only'
                with self.assertRaises(ValueError):
                    operator_jobs.add_projects(self.workspace, [project], destination=self.output)
        self.source.touch()
        row = self.scan()['projects'][0]
        self.assertFalse(row['metadata'].get('starter_ready'))

    def test_scoped_admission_with_classic_ready_and_starter_blocked(self):
        """A usable COM route still allows PLC-only export when STARTER is unready."""
        caps = {**_CAPS, 'starter': {'available': False}, 'classic': {'available': True}}
        com = [{'Index': 1, 'Name': 'Integr', 'LogPath': str(self.source)}]
        row = build_catalog(self.workspace, com, self.output, capabilities=caps)['projects'][0]
        self.assertTrue(row['ready'])
        self.assertFalse(row['metadata']['starter_ready'])
        self.assertFalse(operator_jobs.project_queue_issue(row, 'plc_only'))
        self.assertIn('STARTER', operator_jobs.project_queue_issue(row, 'plc_and_starter'))

    def test_starter_summary_projects_and_classic_precedence(self):
        """Both discovery paths see verified STARTER RAW and Classic fields win."""
        standalone_dir = self.root / 'solo'
        _create_starter_database(standalone_dir)
        standalone = standalone_dir / 'Solo.s7p'
        standalone.write_bytes(b'solo')
        stamp = '2026-12-08T12:00:00+00:00'
        for source in (self.source, standalone):
            receipt = _seed_starter_receipt(self.workspace, self.output, source, stamp=stamp)
            job_id = receipt['job_id']
            with JobStore(self.workspace) as store:
                status = store.status(job_id)
            status['details'].pop('starter_job_path', None)
            atomic_json(self.workspace / f'state/jobs/status/{job_id}.json', status)
        config = {**self.config, 'sources': [str(self.source), str(standalone)]}
        discovered = scan_configured_sources(self.workspace, config, capabilities=_CAPS)['projects']
        rows = {Path(row['path']).stem: row for row in discovered}
        self.assertGreater(rows['Solo']['raw_count'], 0)
        self.assertEqual(rows['Solo']['export_date'], stamp)
        self.assertEqual(rows['Integr']['raw_count'], rows['Integr']['starter_raw_count'])
        self.assertGreater(rows['Integr']['raw_count'], 0)
        com = [{'Index': 1, 'Name': 'Integr', 'LogPath': str(self.source)}]
        row = build_catalog(self.workspace, com, self.output, capabilities=_CAPS)['projects'][0]
        self.assertEqual(row['starter_export_date'], stamp)

        row.update(raw_count=42, export_date='classic-date', raw_export_state='PARTIAL')
        starter_raw.catalog_starter_summaries(self.workspace, [row])
        self.assertEqual((row['raw_count'], row['export_date'], row['raw_export_state']),
                         (42, 'classic-date', 'PARTIAL'))

        # Reject the unverified audit even if the status points to exactly these bytes.
        path = self.workspace / status['details']['receipt']['path']
        unverified = read_json(path)
        unverified['audit']['verified'] = False
        atomic_json(path, unverified)
        status['details']['receipt']['sha256'] = digest(path)
        atomic_json(self.workspace / f'state/jobs/status/{status["job_id"]}.json', status)
        fresh = scan_projects(self.workspace, [standalone], self.output, capabilities=_CAPS)['projects'][0]
        self.assertEqual(fresh['raw_count'], 0)

    def test_starter_catalog_skips_unrelated_receipts_before_read(self):
        """Skip unrelated jobs without reading or hashing their sealed receipts."""
        row = self.scan()['projects'][0]
        relative = 'state/jobs/receipts/fixture.json'
        path = self.workspace / relative
        atomic_json(path, {'request': {'profile': 'CLASSIC_PROJECT'}})
        receipt = {'path': relative, 'sha256': digest(path)}
        for execution_kind, details in (
            ('NATIVE', {'classic_legacy_job_path': 'fixture'}),
            ('NATIVE', {'classic_job_path': 'fixture'}),
            ('NATIVE', {'tia_native_run': 'fixture'}),
            ('SIMULATED', {}),
        ):
            with self.subTest(execution_kind=execution_kind, details=details):
                status = {'sealed': True, 'execution_kind': execution_kind,
                          'details': {'receipt': receipt, **details}}
                with (patch.object(starter_raw, 'list_status', return_value=[status]),
                      patch.object(starter_raw, 'read_json', wraps=starter_raw.read_json) as read):
                    starter_raw.catalog_starter_summaries(self.workspace, [row])
                read.assert_not_called()


class StarterDiagnosticAndIndexTests(unittest.TestCase):
    """Verify diagnosis, discovery aliases and preview against synthetic exports."""

    def test_all_starter_guidance_and_phases(self):
        """STARTER codes win even when the exception text contains a Classic pattern."""
        rules = {
            'starter_environment': ('Проверить среду STARTER', (
                'ENVIRONMENT_CHECK_REQUIRED', 'REGISTRATION_CHANGED', 'MACHINE_CHANGED',
                'BRIDGE_CHANGED', 'BRIDGE_RESOURCE_MISSING')),
            'starter_com_registration': ('Simotion.Application', (
                'COM_NOT_REGISTERED', 'INPROC_DLL_NOT_REGISTERED', 'COM_DLL_MISSING',
                'POWERSHELL_X86_MISSING', 'X86_REQUIRED')),
            'starter_source_changed': ('Проекты', ('SOURCE_CHANGED', 'CONTAINER_CHANGED',
                                                    'SOURCE_CHANGED_DURING_EXPORT',
                                                    'AUDIT_SOURCE_UNCHANGED_REQUIRED')),
            'starter_cleanup': ('review-starter-cleanup', ('CLEANUP_UNPROVEN', 'AUDIT_CLEANUP_UNPROVEN')),
            'starter_memory': ('ОЗУ', ('MEMORY_HEADROOM_REQUIRED',)),
            'starter_timeout': ('таймаут', ('TOTAL_TIMEOUT',)),
            'starter_no_devices': ('привод', ('NO_DEVICES_EXPORTED', 'AUDIT_ZERO_DEVICES')),
            'starter_worker': ('архив', ('WORKER_FAILED',)),
        }
        for category, (advice, codes) in rules.items():
            for suffix in codes:
                with self.subTest(code=suffix):
                    code = 'STARTER_' + suffix
                    status = {'state': 'FAILED', 'details': {
                        'error': code + ': class not registered; cleanup unproven'}}
                    result = diagnose_job(status)
                    self.assertEqual((result['category'], result['error_code']), (category, code))
                    self.assertIn(advice, ' '.join(result['checklist']))
                    if category == 'starter_cleanup':
                        text = ' '.join(result['checklist'])
                        self.assertIn('u7wdrfax.exe', text)
                        self.assertIn('u7bt04ax.exe', text)
                        self.assertNotIn('STEP 7', text)
                        summary, action = explain_job(status)
                        self.assertIn('STARTER', summary)
                        self.assertIn(advice, action)
                        self.assertNotIn('STEP 7', summary + action)
        for phase in ('SOURCE', 'COPY', 'CONNECTING', 'OPENING', 'XML_EXPORT',
                      'COM_ENRICH', 'CLOSING', 'PARSING'):
            token = 'STARTER_' + phase
            result = diagnose_job({'state': 'FAILED', 'details': {
                'phase': token, 'error_code': 'STARTER_TOTAL_TIMEOUT'}})
            self.assertIn('STARTER', result['stage'])
            self.assertNotEqual(result['stage'], token)

    def test_visual_group_recognises_starter_provenance(self):
        """Known names, logical IDs and Windows-style paths are drive artifacts."""
        for member in ('raw\\starter\\XML_main.xml', 'TOPOLOGY.json', 'DRIVE_PARAMS.csv',
                       'BICO_LINKS.csv', 'STARTER_SUMMARY.json', 'STARTER_EXPORT_STATUS.json',
                       'ISymbol.xml', 'ISATopologyNavigate.xml'):
            with self.subTest(member=member):
                self.assertEqual(IndexBrowser._visual_group({'provenance': {'member': member}}),
                                 'Drive')
        self.assertEqual(IndexBrowser._visual_group({'object_id': 'starter/device.xml'}), 'Drive')

    def test_starter_pack_mcp_and_chat_preview(self):
        """Search an actual built index and compare the preview with exported files."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        workspace, library = root / 'workspace', root / 'library'
        source = root / 'input' / 'Synth.s7p'
        source.parent.mkdir()
        source.write_bytes(b'fixture')
        _seed_starter_receipt(workspace, library, source)
        _seed_classic_receipt(workspace, library, source)
        catalog = initialise(library, allow_existing=True)
        register_saved_packs(catalog, scan_saved_packs(workspace, library))
        selections = [{'project_pack_id': pack['project_pack_id'],
                       'version_id': pack['versions'][0]['version_id']}
                      for pack in catalog.list_projects_with_versions()]
        manifest = pack_index.build_index(catalog, selections, list(index_objects(catalog, selections, workspace)))
        pack_index.activate_index(catalog, manifest['index_id'])
        service = mcp_server.FactoryExporterService(mcp_server.LibraryResolver(library_path=library))
        for alias, expected in (('starter', 'BICO_LINKS.csv'), ('drives', 'DRIVE_PARAMS.csv'),
                                ('drive_params', 'DRIVE_PARAMS.csv'), ('bico', 'BICO_LINKS.csv'),
                                ('topology', 'TOPOLOGY.json')):
            with self.subTest(alias=alias):
                items = service.find_siemens_objects({'siemens_type': alias, 'name_filter': expected})['items']
                self.assertTrue(items)
                self.assertTrue(all(row['starter_artifact'].endswith(expected) for row in items))
        hits = service.search_index({'query': 'MainDrive', 'kind': 'CSV'})['hits']
        self.assertTrue(any((hit['logical_object_id'] or '').casefold().endswith('bico_links.csv') for hit in hits))

        from coordinator.ai_pack import export_ai_pack, list_snapshot_chat_targets
        targets = list_snapshot_chat_targets(catalog)
        target = next(item for item in targets['projects'] if item['environment'] == 'STARTER')
        preview = estimate_chat_export_plan(target, mode='full', attach_pdfs=False)
        export = export_ai_pack(catalog, root / 'chat', projects=[target['id']], mode='full')
        for name in ('00_ИНСТРУКЦИЯ_И_ПРОМПТ.md', '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md', '05b_ПРИВОДА_STARTER.md'):
            self.assertIn(name, '\n'.join(preview['structure_lines']))
            self.assertTrue((Path(export['destination']) / name).is_file())
        self.assertNotIn('03_ЛОГИКА_ПЛК.md', '\n'.join(preview['structure_lines']))
        self.assertNotIn('HMI_', '\n'.join(preview['structure_lines']))
        system = estimate_chat_export_plan(targets['systems'][0], mode='full', attach_pdfs=False)
        self.assertIn('05b_ПРИВОДА_STARTER.md', '\n'.join(system['structure_lines']))
