import qt_cleanup
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from factory_desktop.ui.projects import ProjectModel, ProjectProxy, project_rows
from factory_desktop.ui.window import MainWindow


def project(name, family='TIA', **changes):
    return dict({'id': name, 'name': name, 'path': 'C:/Источники/' + name,
                 'family': family, 'format': 'TIA_PORTAL' if family == 'TIA' else 'STEP7_CLASSIC',
                 'version': '17' if family == 'TIA' else 'CLASSIC_INSTALLED', 'ready': True}, **changes)


class ProjectsV04Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.window = MainWindow(Path(self.folder.name), auto_load=False)

    def tearDown(self):
        self.window.close()
        self.app.processEvents()
        self.folder.cleanup()

    def apply(self, projects, raws=()):
        self.window.apply_snapshot({'projects': projects, 'raws': list(raws), 'errors': [], 'warnings': [],
                                    'sources': [], 'jobs': []})

    def check(self, name):
        model = self.window.project_model
        index = next(i for i, row in enumerate(model.visible_rows) if row.get('id') == name)
        model.setData(model.index(index, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)

    def test_search_preserves_hidden_checks_environment_discards_incompatible(self):
        self.apply([project('Система_строиться.s7p', 'CLASSIC'), project('КМ2.ap17'), project('КМ10.ap17')])
        self.check('Система_строиться.s7p')
        self.check('КМ2.ap17')
        self.window.project_search.setText('ТЬСЯ')
        self.assertEqual(len(self.window.project_proxy.visible_projects()), 1)
        self.assertEqual(len(self.window.selected_projects()), 2)
        self.assertIn('скрыто поиском 1', self.window.project_selection_count.text())
        self.window.environment_filter.setCurrentText('TIA')
        self.assertEqual([row['id'] for row in self.window.selected_projects()], ['КМ2.ap17'])
        self.window.environment_filter.setCurrentText('Все')
        self.window.project_search.clear()
        self.assertEqual([row['id'] for row in self.window.selected_projects()], ['КМ2.ap17'])

    def test_sort_all_columns_both_directions_keeps_parent_and_components(self):
        self.apply([project('КМ100.ap17'), project('КМ10.ap17'),
                    project('КМ2.ap17', components=[{'name': 'PLC-A'}, {'name': 'HMI-B'}])])
        self.check('КМ2.ap17')
        model, proxy = self.window.project_model, self.window.project_proxy
        idx = next(i for i, row in enumerate(model.visible_rows) if row.get('id') == 'КМ2.ap17')
        self.window.project_table.set_expanded(proxy.mapFromSource(model.index(idx, 1)), True)
        for column in range(1, 5):
            for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                proxy.sort(column, order)
                records = [model.visible_rows[proxy.mapToSource(proxy.index(i, 1)).row()] for i in range(proxy.rowCount())]
                parent = next(i for i, row in enumerate(records) if row.get('id') == 'КМ2.ap17')
                self.assertEqual([r['display_name'] for r in records[parent+1:parent+3]], ['PLC-A', 'HMI-B'])
                for offset in (1, 2):
                    self.assertIsNone(model.data(proxy.mapToSource(proxy.index(parent+offset, 0)), Qt.ItemDataRole.CheckStateRole))
        self.assertEqual(len(self.window.selected_projects()), 1)
        proxy.sort(1, Qt.SortOrder.AscendingOrder)
        self.assertEqual([proxy.record(proxy.index(i, 1))['id'] for i in (0, 3, 4)],
                         ['КМ2.ap17', 'КМ10.ap17', 'КМ100.ap17'])

    def test_keyboard_expansion_and_collapse_preserve_current_project(self):
        self.apply([project('KM2.ap17', components=[{'name': 'PLC-A'}])])
        self.window.show()
        view = self.window.project_table
        view.setCurrentIndex(self.window.project_proxy.index(0, 1))
        QTest.keyClick(view, Qt.Key.Key_Left)
        self.assertEqual(self.window.project_model.rowCount(), 1)
        QTest.keyClick(view, Qt.Key.Key_Right)
        self.assertEqual(self.window.project_model.rowCount(), 2)
        self.assertTrue(view.currentIndex().isValid())
        QTest.keyClick(view, Qt.Key.Key_Right)
        self.assertEqual(self.window.project_model.rowCount(), 2)
        QTest.keyClick(view, Qt.Key.Key_Left)
        self.assertEqual(self.window.project_model.rowCount(), 1)

    def test_raw_history_is_independent_of_readiness_and_dates_compare_chronologically(self):
        p = project('КМ.ap17', ready=False, raw_count=2, raw_complete=False,
                    export_date='2026-11-20T10:00:00Z', components=[
                        {'id': 'PLC1', 'name': 'PLC 1', 'raw_count': 1, 'raw_complete': False,
                         'export_date': '2026-10-22T09:00:00Z'}])
        self.apply([p], [{'id': 'r', 'project_id': p['id'], 'name': 'OB1', 'acquired': '22.10.2026'}])
        row = self.window.project_model.rows[0]
        self.assertEqual(row['readiness_label'], 'Не готов')
        self.assertTrue(row['raw_label'].startswith('Частично'))
        self.assertIn('20.11.2026', row['raw_label'])
        model = self.window.project_model
        model.toggle_expanded(model.index(0, 1))
        self.assertIn('Частично', model.visible_rows[1]['raw_label'])
        self.assertIn('22.10.2026', model.visible_rows[1]['raw_label'])

    def test_unknown_preflight_does_not_become_blocked(self):
        self.apply([project('Неизвестно.ap17', ready=None)])
        self.assertEqual(self.window.project_model.rows[0]['readiness_label'], 'Не проверен')

    def test_same_name_different_paths_stay_separate_same_path_groups(self):
        first = project('same.ap17')
        second = dict(first, id='second', path='C:/Второй каталог/same.ap17')
        alias = dict(first, id='alias')
        rows = project_rows([first, second, alias])
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[0]['_members']) + len(rows[1]['_members']), 3)

    def test_refresh_retains_checks_and_saved_raw(self):
        p = project('KM2.ap17', raw_count=1, raw_complete=True, export_date='2026-11-20T08:00:00Z')
        self.apply([p])
        self.check(p['id'])
        self.apply([dict(p)])
        self.assertEqual(len(self.window.selected_projects()), 1)
        self.assertIn('20.11.2026', self.window.project_model.rows[0]['raw_label'])

    def test_native_scan_is_not_invoked_by_filter_expand_or_theme(self):
        with patch('factory_desktop.services.classic_catalog.load_catalog', side_effect=AssertionError('COM called')):
            self.apply([project('КМ2.ap17', components=[{'name': 'CPU'}])])
            self.window.project_model.toggle_expanded(self.window.project_model.index(0, 1))
            self.window.set_theme('dark')
            self.window.environment_filter.setCurrentText('Simatic Manager')

    def test_grouped_navigation_and_theme_motion_persist(self):
        window = self.window
        self.assertEqual([control.text() for control in window.nav.buttons.values()],
                         ['Проекты', 'Очередь выгрузки', 'Библиотека проектов', 'Поисковый индекс',
                          'Перенос (ZIP)', 'Настройки и среда'])
        self.assertEqual(window.pages.currentIndex(), 1)
        window.set_theme('dark')
        window.set_animations(False)
        reloaded = MainWindow(Path(self.folder.name), auto_load=False)
        try:
            self.assertEqual(reloaded.theme, 'dark')
            self.assertFalse(reloaded.settings['animations'])
            reloaded.nav.setCurrentRow(1)
            self.assertEqual(reloaded.pages.currentIndex(), 3)
        finally:
            reloaded.close()

    def test_checkbox_set_reaches_existing_queue_entry_point(self):
        self.apply([project('КМ2.ap17'), project('КМ10.ap17')])
        self.check('КМ10.ap17')
        self.window.project_search.setText('КМ2')
        with patch.object(self.window, 'queue_projects') as submit:
            self.window.prepare_request()
        self.assertEqual([row['id'] for row in submit.call_args.args[0]], ['КМ10.ap17'])

    def test_large_raw_snapshot_does_not_fill_hidden_verification_combo(self):
        p = project('Large.ap17')
        raws = [{'id': str(i), 'project_id': p['id'], 'name': 'DB'+str(i)} for i in range(10000)]
        self.apply([p], raws)
        self.assertEqual(self.window.check_raw.count(), 0)
        self.window.show_page(4)
        self.assertEqual(self.window.check_raw.count(), 10001)

    def test_quick_scan_reads_receipt_summary_without_enumerating_raw_files(self):
        from factory_desktop.services.project_browser import scan_projects
        source = Path(self.folder.name)/'Источники'
        source.mkdir()
        (source/'Проект.ap17').write_bytes(b'fixture')
        caps = {'classic': {'available': False}, 'tia': {'apis': {}, 'openness_member': False}}
        with patch('factory_desktop.services.tia_raw.catalog_tia_raw', side_effect=AssertionError('Full RAW enumeration')):
            with patch('factory_desktop.services.tia_raw.catalog_tia_summaries') as summaries:
                result = scan_projects(Path(self.folder.name)/'ws', [source], Path(self.folder.name)/'out',
                                       capabilities=caps, include_raw=False)
        summaries.assert_called_once()
        self.assertEqual(len(result['projects']), 1)
        self.assertTrue(result['tia_raw_deferred'])

    def test_mixed_classic_tia_selection_applies_classic_mode_only_to_classic(self):
        from coordinator.cli import demo_request
        from factory_desktop.services.coordinator_jobs import submit_projects
        seen = []
        def request(row, workspace, *, destination=None, classic_mode=None):
            seen.append((row['id'], classic_mode))
            return demo_request(len(seen))
        classic = project('PLC.s7p', 'CLASSIC', metadata={'classic_route': 'LEGACY_ORIGINAL'})
        tia = project('PLC.ap17')
        with patch('factory_desktop.services.coordinator_jobs.bound_project_request', side_effect=request):
            result = submit_projects([classic, tia], Path(self.folder.name)/'ws',
                                     destination=Path(self.folder.name)/'out', classic_mode='full')
        self.assertEqual(seen, [('PLC.s7p', 'full'), ('PLC.ap17', None)])
        from coordinator.files import read_json
        inbox = Path(self.folder.name)/'ws/state/jobs/batch_inbox'/ (result['batch_id']+'.json')
        self.assertEqual(len(read_json(inbox)['requests']), 2)

    def test_tia_component_summary_uses_pinned_inventory_and_known_owners(self):
        import json
        from coordinator.files import digest
        from factory_desktop.services.tia_raw import _receipt_components
        root = Path(self.folder.name)
        path = root/'inventory/objects.jsonl'
        path.parent.mkdir()
        rows = [
            {'object_id': 'hmi', 'controller_or_hmi_id': 'hmi', 'name': 'Панель оператора',
             'native_type': 'Siemens.Engineering.Hmi.HmiTarget', 'status': 'INVENTORIED_ONLY'},
            {'object_id': 'tag', 'controller_or_hmi_id': 'hmi', 'name': 'Tag1',
             'status': 'EXPORTED', 'raw_exports': ['tag.xml']},
            {'object_id': 'device', 'name': 'Устройство без программы', 'status': 'INVENTORIED_ONLY'},
        ]
        path.write_text('\n'.join(json.dumps(row) for row in rows), encoding='utf-8')
        ref = {'path': 'inventory/objects.jsonl', 'bytes': path.stat().st_size, 'sha256': digest(path)}
        receipt = {'result': {'files': [ref]}}
        status = {'state': 'PARTIAL', 'updated_utc': '2026-11-20T08:00:00Z', 'details': {}}
        components = _receipt_components(root, receipt, status)
        self.assertEqual(len(components), 1)
        self.assertEqual(components[0]['name'], 'Панель оператора')
        self.assertEqual(components[0]['raw_count'], 1)
        self.assertEqual(components[0]['kind'], 'HMI')
        path.write_text('changed', encoding='utf-8')
        with self.assertRaises(ValueError):
            _receipt_components(root, receipt, status)

    def test_unregistered_classic_file_is_visible_and_blocked(self):
        from coordinator.settings import set_classic_engine
        set_classic_engine(self.window.workspace, 'com_legacy')
        with patch('factory_desktop.services.classic_catalog.build_catalog',
                   return_value={'projects': [], 'raws': [], 'sources': [], 'scope': {}}):
            self.window.apply_snapshot({'mode': 'local', 'projects': [project('Не в COM.s7p', 'CLASSIC')],
                                       'raws': [], 'sources': [], 'warnings': [], 'errors': []})
        self.assertEqual(self.window.project_model.rowCount(), 1)
        row = self.window.project_model.rows[0]
        self.assertFalse(row['ready'])
        self.assertIn('COM', row['issues'])


if __name__ == '__main__':
    unittest.main()

