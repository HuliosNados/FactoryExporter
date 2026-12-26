"""Synthetic catalog plus real immutable batch logic; never activates Siemens."""
import json
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

class ClassicOneClickTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'B'
        self.workspace.mkdir()
        self.destination = self.workspace.parent / 'exports'
        self.sources = self.root / 'originals'
        self.sources.mkdir()
        self.rows = [self.row('One'), self.row('Two')]
        self.catalog = patch('coordinator.classic_legacy.read_catalog', side_effect=lambda workspace: list(self.rows))
        self.catalog.start()
        self.addCleanup(self.catalog.stop)
        self.readiness = patch('coordinator.classic_legacy.load_legacy_readiness', return_value={'status': 'CURRENT_TEST_PROFILE'})
        self.prepare = self.readiness.start()
        self.addCleanup(self.readiness.stop)
        self.launch = patch('factory_desktop.services.coordinator_jobs.subprocess.Popen', return_value=SimpleNamespace(pid=987654))
        self.child = self.launch.start()
        self.addCleanup(self.launch.stop)

    def row(self, name, path=None):
        path = path or self.sources / name / 'project.s7p'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'SYNTHETIC_STEP7_ONLY')
        return {'Index': 1, 'Name': name, 'LogPath': str(path)}

    def export(self, sources=None, destination=None):
        self.assertIsNotNone(importlib.util.find_spec('factory_desktop.services.classic_oneclick'), 'One-click export service is missing')
        from factory_desktop.services.classic_oneclick import export_all_classic
        return export_all_classic(self.workspace, self.destination if destination is None else destination,
                                  [self.sources] if sources is None else sources)

    def envelope(self):
        paths = list((self.workspace / 'state/jobs/batch_inbox').glob('*.json'))
        self.assertEqual(len(paths), 1)
        return json.loads(paths[0].read_text(encoding='utf-8'))

    def assert_no_batch(self):
        self.assertFalse(list((self.workspace / 'state/jobs/batch_inbox').glob('*.json')))
        self.assertFalse((self.workspace / 'config/active_batch.json').exists())
        self.assertFalse(self.child.called)

    def test_explicit_action_builds_whole_original_batch_and_starts_its_uuid_scope(self):
        result = self.export()
        batch = self.envelope()
        self.assertEqual({row['source']['path'] for row in batch['requests']},
                         {str(self.sources / 'One/project.s7p'), str(self.sources / 'Two/project.s7p')})
        self.assertEqual({row['delivery']['destination'] for row in batch['requests']}, {str(self.destination)})
        self.assertEqual(result['jobs'], 2)
        command = self.child.call_args.args[0]
        self.assertEqual(command[command.index('--batch-id') + 1], batch['batch_id'])
        self.assertEqual(result['batch_id'], batch['batch_id'])
        self.assertFalse((self.workspace / 'work/classic').exists())

    def test_batch_keeps_plc_projects_when_com_also_lists_standalone_starter(self):
        standalone = self.row('Standalone')
        marker = Path(standalone['LogPath']).parent / 'u7/Project.mcp'
        marker.parent.mkdir()
        marker.write_bytes(b'STARTER fixture')
        self.rows.append(standalone)

        result = self.export()

        self.assertEqual(result['jobs'], 2)
        self.assertEqual({row['source']['path'] for row in self.envelope()['requests']},
                         {self.rows[0]['LogPath'], self.rows[1]['LogPath']})

    def test_old_copy_request_cannot_create_or_open_a_copy(self):
        import uuid
        from coordinator.classic_context import classic_request
        from coordinator.cli import adapter_for
        from factory_desktop.services.coordinator_jobs import bound_project_request

        project_uuid = str(uuid.uuid4())
        project = {'id': 'local_' + project_uuid, 'project_uuid': project_uuid,
                   'path': self.rows[0]['LogPath'], 'format': 'STEP7_CLASSIC',
                   'metadata': {'identity_scope': 'PROJECT_ONLY'}}
        with self.assertRaisesRegex(ValueError, 'CLASSIC_COM_SELECTION_REQUIRED'):
            bound_project_request(project, self.workspace, destination=self.destination)
        request = classic_request(project, destination=self.destination)
        adapter = adapter_for(self.workspace, request)
        self.assertFalse(adapter.preflight(request)['eligible'])
        with patch('coordinator.classic_execution.execute_classic') as old_route:
            with self.assertRaisesRegex(RuntimeError, 'CLASSIC_COM_SELECTION_REQUIRED'):
                adapter.execute(request, lambda **details: None, lambda: False)
        old_route.assert_not_called()
        self.assertFalse((self.workspace / 'work/classic').exists())

    def test_readiness_receives_exact_first_original_before_any_batch_exists(self):
        observed = []
        def check(workspace, request, **kwargs):
            observed.append((workspace, request['source']['path'], request['source']['com_log_path']))
            self.assert_no_batch()
        self.prepare.side_effect = check
        self.export()
        self.assertEqual(observed, [(self.workspace, str(self.sources / 'One/project.s7p'), str(self.sources / 'One/project.s7p'))])

    def test_scope_excludes_owned_copies_even_under_broad_configured_source(self):
        self.rows += [self.row('Same legitimate name', self.workspace / 'work/classic/cold/source_copy/old.s7p'),
                      self.row('Siemens example', self.root / 'examples/example.s7p')]
        result = self.export(sources=[self.sources, self.workspace])
        self.assertEqual(len(self.envelope()['requests']), 2)
        self.assertEqual(result['scope']['excluded_owned'], 1)
        self.assertEqual(result['scope']['excluded_outside'], 1)
        self.assertTrue(Path(self.rows[2]['LogPath']).exists())

    def test_scope_does_not_filter_names_and_accepts_configured_exact_source_file(self):
        self.rows[0]['Name'] = 'Siemens source_copy Example'
        result = self.export(sources=[self.rows[0]['LogPath']])
        self.assertEqual(result['jobs'], 1)
        self.assertEqual(self.envelope()['requests'][0]['source']['display_name'], 'Siemens source_copy Example')

    def test_missing_original_is_reported_and_prevents_partial_submission(self):
        Path(self.rows[1]['LogPath']).unlink()
        with self.assertRaisesRegex(ValueError, 'Two.*project.s7p'):
            self.export()
        self.assert_no_batch()
        self.assertFalse(self.prepare.called)

    def test_invalid_destination_is_reported_before_readiness_or_submission(self):
        with self.assertRaisesRegex(ValueError, 'DELIVERY_|Папка'):
            self.export(destination=self.sources / 'results')
        self.assert_no_batch()
        self.assertFalse(self.prepare.called)

    def test_empty_or_missing_configured_source_set_cannot_create_a_batch(self):
        with self.assertRaisesRegex(ValueError, 'исходн|SOURCE'):
            self.export(sources=[])
        self.assert_no_batch()
        with self.assertRaisesRegex(ValueError, 'исходн|SOURCE'):
            self.export(sources=[self.root / 'absent'])
        self.assert_no_batch()

    def test_com_failure_or_empty_catalog_never_submits(self):
        with patch('coordinator.classic_legacy.read_catalog', side_effect=ValueError('COM_CATALOG_INCOMPLETE')):
            with self.assertRaisesRegex(ValueError, 'COM_CATALOG_INCOMPLETE'):
                self.export()
        self.assert_no_batch()
        self.rows.clear()
        with self.assertRaisesRegex(ValueError, 'COM|проект'):
            self.export()
        self.assert_no_batch()

    def test_readiness_failure_never_submits(self):
        self.prepare.side_effect = ValueError('CURRENT_NATIVE_PROFILE_INVALID')
        with self.assertRaisesRegex(ValueError, 'CURRENT_NATIVE_PROFILE_INVALID'):
            self.export()
        self.assert_no_batch()

    def test_shared_readiness_pause_submits_the_selected_batch(self):
        from coordinator.adapters.base import NativeQueuePause
        self.prepare.side_effect = NativeQueuePause('CLASSIC_LEGACY_FRESH_READINESS_REQUIRED')
        result = self.export()
        self.assertEqual(result['batch_id'], self.envelope()['batch_id'])
        self.assertEqual(len(self.envelope()['requests']), 2)
        self.assertTrue(self.child.called)

    def test_reopened_active_batch_suppresses_second_submission_and_launch(self):
        first = self.export()
        before = self.envelope()
        with self.assertRaisesRegex(ValueError, 'BATCH.*ACTIVE|пакет'):
            self.export()
        self.assertEqual(self.envelope(), before)
        self.assertEqual(self.child.call_count, 1)
        self.assertEqual(first['batch_id'], before['batch_id'])

    def test_simultaneous_actions_cannot_both_prepare_and_submit(self):
        entered, release = threading.Event(), threading.Event()
        errors = []
        def hold(workspace, request, **kwargs):
            entered.set()
            if not release.wait(5): raise TimeoutError('test release')
        def first():
            try: self.export()
            except Exception as error: errors.append(error)
        self.prepare.side_effect = hold
        worker = threading.Thread(target=first)
        worker.start()
        self.assertTrue(entered.wait(5))
        try:
            with self.assertRaisesRegex(RuntimeError, 'BUSY|подгот'):
                self.export()
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(errors)
        self.assertEqual(len(self.envelope()['requests']), 2)


if __name__ == '__main__':
    unittest.main()
