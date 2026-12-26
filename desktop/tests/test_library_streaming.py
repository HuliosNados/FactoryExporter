"""Streaming contracts on temporary libraries; no installed data or Siemens access."""
import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from coordinator.pack_catalog import Catalog, initialise
from factory_desktop.services import pack_sources, pack_deletion
import test_pack_sources as source_fixtures


class LibraryStreamingBackendTests(unittest.TestCase):
    def fixture(self):
        fixture = source_fixtures.PackSourcesTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_bulk_snapshot_matches_old_api_with_primary_aliases_and_arrivals(self):
        f = self.fixture()
        f.add()
        catalog = initialise(f.root / 'out')
        pack_sources.register_saved_packs(catalog, f.scan())
        pid = catalog.list_projects()[0]['project_pack_id']
        catalog.register_project('Empty', 'TIA_PORTAL', {'empty': True})
        vid = catalog.list_versions(pid)[0]['version_id']
        with catalog._connection(True) as db:
            Catalog._record_import_arrivals(db, pid, new_project=True, version_ids=[vid])
        expected = [dict(p, versions=catalog.list_versions(p['project_pack_id']))
                    for p in catalog.list_projects()]
        with patch.object(catalog, 'list_versions', side_effect=AssertionError('N+1')):
            self.assertEqual(catalog.list_projects_with_versions(), expected)

    def test_progress_batches_count_skipped_queue_jobs_and_are_independent(self):
        f = self.fixture()
        for i in range(32):
            f.add(f'j{i:02}', source_path=f'C:/Sources/line{i}.ap17')
        f.db.execute("INSERT INTO jobs VALUES ('queued','QUEUED','{}','{}','z')")
        f.db.commit()
        for scan in (pack_sources.scan_saved_packs, pack_sources.scan_library_sources):
            events = []
            result = scan(f.root, f.root / 'out', on_progress=events.append)
            self.assertGreaterEqual(len(events), 3)
            self.assertEqual(events[-1]['done'], 33)
            self.assertEqual(events[-1]['total'], 33)
            self.assertEqual(len(events[-1]['partial_projects']), 32)
            self.assertTrue(any(0 < len(e['partial_projects']) < 32 for e in events))
            frozen = copy.deepcopy(events)
            result['projects'].clear()
            self.assertEqual(events, frozen)
            self.assertEqual([e['done'] for e in events], sorted(e['done'] for e in events))

    def test_progress_checks_cancellation_between_jobs(self):
        f = self.fixture()
        f.add()
        with patch.object(pack_sources, 'check_cancelled', side_effect=RuntimeError('cancelled')):
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                pack_sources.scan_saved_packs(f.root, f.root / 'out', on_progress=lambda _: None)

    def test_multiple_origin_queues_share_a_fixed_total(self):
        first, second = self.fixture(), self.fixture()
        first.add()
        second.add('other', source_path='C:/Sources/other.ap17')
        catalog = initialise(first.root / 'out')
        pack_sources.register_saved_packs(catalog, first.scan())
        pack_sources.register_saved_packs(catalog, second.scan())
        events = []
        result = pack_sources.scan_library_sources(first.root, first.root / 'out', catalog,
                                                   on_progress=events.append)
        self.assertEqual(len(result['projects']), 2)
        self.assertEqual({e['total'] for e in events}, {2})
        self.assertEqual([e['done'] for e in events], [1, 2])
        self.assertEqual(len(events[-1]['partial_projects']), 2)

    def test_one_queue_is_counted_once_when_library_and_receipt_targets_differ(self):
        f = self.fixture()
        f.add()
        catalog = initialise(f.root / 'out')
        pack_sources.register_saved_packs(catalog, f.scan())
        events = []
        result = pack_sources.scan_library_sources(f.root, f.root / 'moved', catalog,
                                                   on_progress=events.append)
        self.assertEqual(len(result['projects']), 1)
        self.assertEqual(events[-1]['done'], 1)
        self.assertEqual(events[-1]['total'], 1)

    def test_deletion_fast_paths_never_build_artifact_plan(self):
        f = self.fixture()
        f.add()
        catalog = initialise(f.root / 'out')
        pack_sources.register_saved_packs(catalog, f.scan())
        pid = catalog.list_projects()[0]['project_pack_id']
        vid = catalog.list_versions(pid)[0]['version_id']
        blocked = dict(active_blocked=True, active_index_id='active', inactive_index_count=0,
                       inactive_index_ids=[], all_indexed_version_ids={vid})
        with patch.object(pack_deletion, '_resolve_disk_plan', side_effect=AssertionError('disk walk')):
            with patch.object(pack_deletion, '_collect_index_references', return_value=blocked):
                self.assertTrue(pack_deletion.inspect_project_deletion(catalog, pid)['blocked'])
                self.assertTrue(pack_deletion.inspect_version_deletion(catalog, pid, vid)['blocked'])
            pack_deletion.execute_version_deletion(catalog, pid, vid, delete_files=False)
            pack_deletion.execute_project_deletion(catalog, pid, delete_files=False)
        self.assertEqual(catalog.list_projects(), [])

    def test_disk_execution_skips_only_measurement_and_removes_exclusive_receipt(self):
        f = self.fixture()
        f.add()
        catalog = initialise(f.root / 'out')
        pack_sources.register_saved_packs(catalog, f.scan())
        pid = catalog.list_projects()[0]['project_pack_id']
        receipt = next((catalog.root / 'Catalog/Receipts').glob('*.json'))
        size = receipt.stat().st_size
        with patch.object(pack_deletion, '_safe_measure', side_effect=AssertionError('redundant measurement')):
            result = pack_deletion.execute_project_deletion(catalog, pid, delete_files=True, workspace=f.root)
        self.assertFalse(receipt.exists())
        self.assertEqual(result['bytes_freed'], size)

    def test_blocked_inspection_does_not_enumerate_inactive_index_snapshots(self):
        f = self.fixture()
        f.add()
        catalog = initialise(f.root / 'out')
        pack_sources.register_saved_packs(catalog, f.scan())
        pid = catalog.list_projects()[0]['project_pack_id']
        vid = catalog.list_versions(pid)[0]['version_id']
        active = dict(index_id='active', selections=[dict(project_pack_id=pid, version_id=vid)])
        with patch.object(pack_deletion, 'get_active_index', return_value=active), \
             patch.object(pack_deletion, 'list_indexes', side_effect=AssertionError('inactive disk scan')):
            self.assertTrue(pack_deletion.inspect_project_deletion(catalog, pid)['blocked'])
            self.assertTrue(pack_deletion.inspect_version_deletion(catalog, pid, vid)['blocked'])


class LibraryStreamingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make(self, real_tasks=False):
        from factory_desktop.ui.engineering_browser import EngineeringBrowser
        from factory_desktop.workers.tasks import Tasks
        from test_pack_deletion_ui import ImmediateTasks
        f = source_fixtures.PackSourcesTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.add()
        catalog = initialise(f.root / 'out')
        pack_sources.register_saved_packs(catalog, f.scan())
        tasks = Tasks() if real_tasks else ImmediateTasks()
        w = EngineeringBrowser(f.root, tasks)
        self.addCleanup(w.close)
        w._root = str(catalog.root)
        w._catalog = catalog
        w.apply_catalog(pack_sources.merge_saved_catalog(catalog, f.scan()))
        return w, f, catalog

    def pump_until(self, predicate):
        for _ in range(250):
            self.app.processEvents()
            if predicate(): return
            # Release the Python GIL so the real worker can read its receipts.
            time.sleep(.01)
        self.fail('GUI condition timed out')

    def test_storage_actions_path_layout_themes_pdf_and_busy_state(self):
        from factory_desktop.ui.theme import stylesheet
        w, f, catalog = self.make()
        for theme in ('dark', 'light'):
            w.theme = theme
            w.setStyleSheet(stylesheet(theme))
            w.resize(980, 720)
            w.setFixedWidth(980)
            w.show()
            self.app.processEvents()
            self.assertFalse(w.storage_bar.isHidden())
            self.assertEqual(w.storage_path_label.toolTip(), str(catalog.root))
            buttons = [w.open_storage_button, w.choose_storage_button, w.relocate_storage_button]
            self.assertEqual([b.text() for b in buttons], ['Открыть папку', 'Выбрать…', 'Переезд…'])
            self.assertLessEqual(w.storage_bar.minimumSizeHint().width(), 980)
            for b in buttons:
                self.assertTrue(w.storage_bar.rect().contains(b.geometry()))
            self.assertGreater(w.storage_path_label.width(), 50)
        with patch('factory_desktop.ui.engineering_browser.QDesktopServices.openUrl', return_value=True) as opened:
            w.open_storage_button.click()
            self.assertEqual(opened.call_args.args[0].toLocalFile(), str(catalog.root).replace('\\', '/'))
        w.transfer.busy_changed.emit(True)
        self.assertFalse(w.choose_storage_button.isEnabled())
        self.assertFalse(w.relocate_storage_button.isEnabled())
        w.transfer.busy_changed.emit(False)
        self.assertTrue(w.choose_storage_button.isEnabled())
        w.documents._view_name = 'viewer'
        w.stack.setCurrentWidget(w.documents)
        w._page_changed()
        self.assertTrue(w.storage_bar.isHidden())
        w.show_catalogue()
        other = initialise(f.root / 'other')
        w._adopt_catalog(other, save=False)
        self.assertEqual(w.storage_path_label.toolTip(), str(other.root))

    def test_saved_snapshot_is_usable_while_scan_is_blocked_then_finishes(self):
        w, f, catalog = self.make(real_tasks=True)
        release = threading.Event()
        self.addCleanup(release.set)
        def delayed(*args, **kwargs):
            release.wait(5)
            return dict(projects=[], warnings=[])
        w._packs = {}
        with patch.object(pack_sources, 'scan_library_sources', side_effect=delayed):
            w.refresh(catalog.root)
            self.pump_until(lambda: bool(w._packs))
            self.assertFalse(w.scan_banner.isHidden())
            self.assertTrue(w.read_activity.isHidden())
            pid = next(iter(w._packs))
            w.open_project(pid)
            self.assertEqual(w._current, pid)
            release.set()
            self.pump_until(lambda: not w.tasks.active)
        self.assertTrue(w.scan_banner.isHidden())
        self.assertEqual(w._current, pid)

    def test_batches_preserve_search_selection_and_reject_stale_generation_epoch(self):
        from test_engineering_browser import Deferred
        w, f, catalog = self.make()
        w.tasks = Deferred()
        w.refresh(catalog.root)
        generation, epoch = w._generation, w._library_epoch
        f.add('new', source_path='C:/Sources/second.ap17')
        partial = f.scan()['projects']
        event = dict(kind='progress', generation=generation, library_epoch=epoch, catalog=catalog,
                     done=2, total=2, partial_projects=partial)
        w.catalogue.search.setText('Line')
        pid = next(iter(w._packs))
        w.catalogue.project_table.selectRow(0)
        w._scan_event(event)
        self.assertEqual(len(w._packs), 2)
        self.assertEqual(w.catalogue.search.text(), 'Line')
        self.assertEqual(w.catalogue.selected_route()[1], pid)
        with patch.object(w.catalogue, 'set_catalog', side_effect=AssertionError('unchanged batch redrawn')):
            w._scan_event(event)
        w._generation += 1
        w._scan_event(dict(event, partial_projects=[]))
        self.assertEqual(len(w._packs), 2)
        w._generation = generation
        w._library_epoch += 1
        w._scan_event(dict(event, partial_projects=[]))
        self.assertEqual(len(w._packs), 2)

    def test_local_deletion_preserves_marker_and_invalidates_queued_batches(self):
        w, f, catalog = self.make()
        f.add('second', stamp='2026-11-22T01:00:00+00:00')
        pack_sources.register_saved_packs(catalog, f.scan())
        w.apply_catalog(pack_sources.merge_saved_catalog(catalog, f.scan()))
        pid = next(iter(w._packs))
        versions = w._packs[pid]['versions']
        versions[1]['raw_marker'] = {'state': 'MATCH'}
        old_generation = w._generation
        with patch.object(w, 'refresh') as refresh:
            w._run_version_deletion(pid, versions[0], False)
            self.assertEqual(len(w._packs[pid]['versions']), 1)
            self.assertEqual(w._packs[pid]['versions'][0]['raw_marker'], {'state': 'MATCH'})
            w._run_project_deletion(pid, False)
            self.assertNotIn(pid, w._packs)
            self.assertEqual([call.kwargs for call in refresh.call_args_list], [{'force': True}, {'force': True}])
        w._scan_event(dict(kind='progress', generation=old_generation, library_epoch=w._library_epoch,
                           catalog=catalog, done=2, total=2, partial_projects=f.scan()['projects']))
        self.assertNotIn(pid, w._packs)
        self.assertTrue(w.scan_banner.isHidden())

    def test_first_open_streams_rows_before_final_result_and_failure_hides_banner(self):
        from factory_desktop.ui.engineering_browser import EngineeringBrowser
        from factory_desktop.workers.tasks import Tasks
        f = source_fixtures.PackSourcesTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        for i in range(31):
            f.add(f'j{i:02}', source_path=f'C:/Sources/line{i}.ap17')
        release = threading.Event()
        self.addCleanup(release.set)
        w = EngineeringBrowser(f.root, Tasks())
        self.addCleanup(w.close)
        real_scan = pack_sources.scan_library_sources
        def delayed(*args, **kwargs):
            callback = kwargs['on_progress']
            def progress(event):
                callback(event)
                if event['done'] == 15: release.wait(5)
            kwargs['on_progress'] = progress
            real_scan(*args, **kwargs)
            raise ValueError('receipt scan unavailable')
        with patch.object(pack_sources, 'scan_library_sources', side_effect=delayed):
            w.refresh(f.root / 'out')
            self.pump_until(lambda: len(w._packs) == 15)
            self.assertEqual(w.scan_count.text(), '15 / 31')
            self.assertFalse(w.scan_banner.isHidden())
            release.set()
            self.pump_until(lambda: not w.tasks.active)
        self.assertTrue(w.scan_banner.isHidden())
        self.assertEqual(len(w._packs), 31)
        self.assertIn('receipt scan unavailable', w.notice.text())

    def test_current_tombstones_filter_a_batch_even_without_generation_change(self):
        from test_engineering_browser import Deferred
        w, f, catalog = self.make()
        w.tasks = Deferred()
        w.refresh(catalog.root)
        event = dict(kind='progress', generation=w._generation, library_epoch=w._library_epoch,
                     catalog=catalog, done=1, total=1, partial_projects=f.scan()['projects'])
        catalog.delete_project(next(iter(w._packs)))
        w._scan_event(event)
        self.assertEqual(w._packs, {})

    def test_streaming_keeps_catalogue_scroll_and_open_system_membership_tab(self):
        from test_engineering_browser import Deferred
        w, f, catalog = self.make()
        w.resize(980, 600)
        w.show()
        pid = next(iter(w._packs))
        catalog.create_system('System', [pid])
        base = w._packs[pid]
        rows = [dict(base, project_pack_id=f'preview-{i}', display_name=f'Line {i}') for i in range(40)]
        w.apply_catalog(dict(projects=[base] + rows, warnings=[]))
        self.app.processEvents()
        w.catalogue.scroll.verticalScrollBar().setValue(450)
        w.apply_catalog(dict(projects=[base] + rows + [dict(base, project_pack_id='new')], warnings=[]))
        self.app.processEvents()
        self.assertEqual(w.catalogue.scroll.verticalScrollBar().value(), 450)
        w.open_project(pid)
        w.project_pack.tabs.setCurrentIndex(3)
        self.assertEqual(w.project_pack.section.text(), 'Членство в системах')
        w.tasks = Deferred()
        w.refresh(catalog.root)
        w._scan_event(dict(kind='progress', generation=w._generation, library_epoch=w._library_epoch,
                           catalog=catalog, done=1, total=1, partial_projects=f.scan()['projects']))
        self.assertEqual(w.project_pack.section.text(), 'Членство в системах')

    def test_system_create_edit_delete_uses_local_catalogue(self):
        w, f, catalog = self.make()
        pid = next(iter(w._packs))
        with patch.object(w, 'refresh', side_effect=AssertionError('full rescan')):
            w.create_system()
            w._editor.save_requested.emit(dict(display_name='System A', member_project_pack_ids=[pid]))
            system = catalog.list_systems()[0]
            self.assertEqual(len(w.catalogue.systems), 1)
            w.edit_system(system['system_id'])
            w._editor.save_requested.emit(dict(display_name='System B', member_project_pack_ids=[pid]))
            self.assertEqual(w.catalogue.systems[0]['display_name'], 'System B')
            w.delete_system(system['system_id'])
            w._removal.confirmed.emit()
            self.assertEqual(w.catalogue.systems, [])

    def test_system_edit_invalidates_a_queued_snapshot_with_old_systems(self):
        from test_engineering_browser import Deferred
        w, f, catalog = self.make()
        w.tasks = Deferred()
        w.refresh(catalog.root)
        stale = dict(kind='snapshot', generation=w._generation, library_epoch=w._library_epoch,
                     catalog=catalog, systems=[], scan=copy.deepcopy(w._scan))
        catalog.create_system('New system', list(w._packs))
        w._refresh_systems()
        w._scan_event(stale)
        self.assertEqual(w.catalogue.systems[0]['display_name'], 'New system')

    def test_scan_errors_hide_banner_and_keep_usable_saved_rows(self):
        from test_engineering_browser import Deferred
        w, f, catalog = self.make()
        w.tasks = Deferred()
        w.refresh(catalog.root)
        event = dict(kind='progress', generation=w._generation, library_epoch=w._library_epoch,
                     catalog=catalog, done=1, total=1, partial_projects=f.scan()['projects'])
        with patch.object(catalog, 'deleted_receipt_hashes', side_effect=ValueError('library unavailable')):
            w._scan_event(event)
        self.assertEqual(len(w._packs), 1)
        self.assertTrue(w.scan_banner.isHidden())
        w.refresh(catalog.root)
        w._library_epoch += 1
        w.notice.setText('Сохранено новое состояние')
        w.tasks.calls[-1][2]('stale failure')
        self.assertTrue(w.scan_banner.isHidden())
        self.assertEqual(w.notice.text(), 'Сохранено новое состояние')


if __name__ == '__main__':
    unittest.main()
