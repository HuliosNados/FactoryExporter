"""Source discovery tests use synthetic containers and temporary workspaces only."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory_desktop.services import project_browser as browser


class ProjectSourcesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'workspace'

    def service(self):
        from factory_desktop.services import project_sources
        return project_sources

    def source(self, name):
        folder = self.root / name
        folder.mkdir()
        (folder / 'test.ap17').write_bytes(b'synthetic')
        return folder.resolve()

    def test_empty_defaults_and_preferences_survive_legacy_save(self):
        config = browser.load_browser_config(self.workspace)
        self.assertEqual(config['sources'], [])
        self.assertEqual(config.get('removal_policy'), 'ask')
        self.assertEqual(config.get('auto_scan_minutes'), 30)
        service = self.service()
        service.save_source_preferences(self.workspace, 'keep', 0)
        browser.save_browser_config(self.workspace, [], '')
        self.assertEqual(browser.load_browser_config(self.workspace)['removal_policy'], 'keep')
        self.assertEqual(browser.load_browser_config(self.workspace)['auto_scan_minutes'], 0)

    def test_limits_dedup_and_unlink_leave_files_intact(self):
        service = self.service()
        folders = [self.source(str(i)) for i in range(6)]
        for folder in folders[:5]:
            service.add_source(self.workspace, folder)
        config = service.add_source(self.workspace, str(folders[0]).upper())
        self.assertEqual(len(config['sources']), 5)
        with self.assertRaises(ValueError):
            service.add_source(self.workspace, folders[5])
        config = service.remove_source(self.workspace, folders[0])
        self.assertEqual(len(config['sources']), 4)
        self.assertEqual((folders[0] / 'test.ap17').read_bytes(), b'synthetic')

    def test_source_identity_and_most_specific_membership(self):
        service = self.service()
        parent = self.source('parent')
        child = parent / 'child'
        child.mkdir()
        self.assertEqual(service.source_id(parent), service.source_id(str(parent).upper() + '/.'))
        self.assertEqual(service.source_for_project(child / 'project.ap17', [parent, child]), str(child))
        self.assertEqual(service.source_for_project(str(parent) + 'other/project.ap17', [parent]), '')

    def test_incremental_cache_background_missing_and_manual_pruning(self):
        service = self.service()
        first, second = self.source('first'), self.source('second')
        config = service.add_source(self.workspace, first)
        with patch('factory_desktop.services.environment.probe_environment', side_effect=AssertionError('implicit probe')):
            initial = service.scan_configured_sources(self.workspace, config)
            self.assertEqual(len(initial['projects']), 1)
            config = service.add_source(self.workspace, second)
            (first / 'later.ap17').write_bytes(b'later')
            combined = service.scan_configured_sources(self.workspace, config, only_sources=[second])
            self.assertEqual(len(combined['projects']), 2)
            (second / 'test.ap17').unlink()
            second.rmdir()
            background = service.scan_configured_sources(self.workspace, config, background=True)
            self.assertEqual(len(background['projects']), 3)
            self.assertTrue(any(s['status'] == 'MISSING' for s in background['sources']))
            missing = next(r for r in background['projects'] if r['source_path'] == str(second))
            self.assertFalse(missing['ready'])
            self.assertEqual(missing['source_state'], 'Не найден')
            manual = service.scan_configured_sources(self.workspace, config)
            self.assertEqual(len(manual['projects']), 2)
            self.assertEqual(manual['raws'], [])
        self.assertTrue((self.workspace / 'cache/project_sources.json').is_file())

    def test_invalid_preferences_do_not_write_config(self):
        service = self.service()
        for policy, interval in [('delete', 30), ('ask', 1), ('ask', True)]:
            with self.assertRaises(ValueError):
                service.save_source_preferences(self.workspace, policy, interval)
        self.assertFalse((self.workspace / 'config/project_browser.json').exists())

    def test_injected_capabilities_never_trigger_archive_native_preflight(self):
        service = self.service()
        folder = self.source('archives')
        (folder / 'archive.zap17').write_bytes(b'synthetic archive')
        config = service.add_source(self.workspace, folder)
        config['destination'] = str(self.root / 'exports')
        caps = {'classic': {'available': True, 'static_ready': True, 'native_qualified': True},
                'tia': {'portal_available': True, 'apis': {'17': 'fixture.dll'},
                        'openness_member': True, 'fixed_workspace': True}}
        with patch('factory_desktop.services.coordinator_jobs.bound_project_request',
                   side_effect=AssertionError('implicit native preflight')):
            result = service.scan_configured_sources(self.workspace, config, capabilities=caps)
        self.assertTrue(result['capabilities']['classic']['static_ready'])

    def test_output_inside_another_source_never_creates_source_directories(self):
        service = self.service()
        first, second = self.source('first'), self.source('second')
        service.add_source(self.workspace, first)
        config = service.add_source(self.workspace, second)
        output = second / 'exports'
        config['destination'] = str(output)
        service.scan_configured_sources(self.workspace, config)
        self.assertFalse(output.exists())

    def test_picker_selection_and_removal_signals(self):
        from PySide6.QtWidgets import QApplication, QToolButton
        from factory_desktop.ui.source_picker import SourcePicker
        app = QApplication.instance() or QApplication([])
        picker = SourcePicker()
        self.addCleanup(picker.deleteLater)
        changes, removals = [], []
        picker.current_changed.connect(changes.append)
        picker.remove_requested.connect(removals.append)
        picker.set_sources(['C:/first', 'C:/second'])
        self.assertEqual(picker.current_path(), 'C:/first')
        self.assertTrue(picker.accessibleName())
        picker.set_sources(['C:/first', 'C:/second'], current='C:/second')
        self.assertEqual(picker.current_path(), 'C:/second')
        picker.findChild(QToolButton, 'removeSourceButton').click()
        self.assertEqual(removals, ['C:/second'])
        picker.set_sources([])
        self.assertEqual(picker.current_path(), '')
        self.assertFalse(picker.findChild(QToolButton, 'removeSourceButton').isEnabled())
        app.processEvents()


if __name__ == '__main__':
    unittest.main()
