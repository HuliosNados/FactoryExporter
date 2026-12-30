"""Unit and Qt offscreen tests for Projects tab UX improvements (dark & light, 980px)."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QLabel

from factory_desktop.services.project_browser import scan_projects, save_browser_config
from factory_desktop.services.project_sources import add_source, scan_configured_sources
from factory_desktop.ui.project_dialogs import NotReadyProjectsDialog, group_not_ready_by_reason
from factory_desktop.ui.projects import project_rows, short_readiness_reason
from factory_desktop.ui.ui_kit import KitIcon
from factory_desktop.ui.window import MainWindow


class ReadinessReasonTests(unittest.TestCase):
    def test_short_readiness_reason_maps_typical_blockers_and_counts_extras(self):
        cases = [
            ('Не выбрана папка выгрузки', 'Не выбрана папка выгрузки'),
            ('Папка выгрузки недоступна или пересекается с исходниками: OVERLAP', 'Недоступна папка выгрузки'),
            ('Siemens TIA Portal не открывает этот каталог: длина 162 символов при пределе 143 (имя файла не считается).', 'Путь > 143 симв.'),
            ('Не найден файл данных проекта System/PEData.plf', 'Нет System/PEData.plf'),
            ('Не установлен TIA Portal V15.1 с Openness', 'Нет TIA V15.1 + Openness'),
            ('В текущем сеансе Windows нет допуска Siemens TIA Openness', 'Нет допуска TIA Openness'),
            ('Проверьте среду TIA Portal V17 в этом разделе', 'Проверьте среду TIA V17'),
            ('Нет точного соответствия в сохранённом списке COM. Добавьте проект...', 'Нет в списке COM'),
            ('Нет STEP7 / Simatic Manager или не зарегистрирован COM', 'Нет STEP 7 / COM'),
            ('Не найдена папка контейнера STEP7: Global', 'Неполный контейнер STEP 7'),
            ('Не найден источник: C:/Projects/Missing', 'Источник недоступен'),
            ('Архив TIA Portal (.zap15_1): распакуйте проект через Project → Retrieve в TIA Portal V15.1 в папку с файлом .ap15_1 (путь до 143 символов) и нажмите «Обновить».', 'Архив TIA (.zap) — распакуйте'),
            ('Для TIA Portal V18 не подключён маршрут выгрузки (поддерживаются распакованные проекты TIA Portal V13–V17).', 'Версия не поддерживается'),
            ('Нужна явная проверка native-контекста для этого исходника', 'Нужна проверка native-контекста'),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(short_readiness_reason({'ready': False, 'issues': raw}), expected)

        # Ready projects and empty issues produce no short reason.
        self.assertEqual(short_readiness_reason({'ready': True, 'issues': 'Не выбрана папка выгрузки'}), '')
        self.assertEqual(short_readiness_reason({'readiness_label': 'Готов', 'issues': 'anything'}), '')
        self.assertEqual(short_readiness_reason({'ready': False, 'issues': ''}), '')

        # Multiple unique issues append compact +N tail; duplicates are ignored.
        multi = (
            'Не выбрана папка выгрузки\n'
            'Не выбрана папка выгрузки\n'
            'Не найден файл данных проекта System/PEData.plf\n'
            'Не установлен TIA Portal V17 с Openness'
        )
        self.assertEqual(
            short_readiness_reason({'ready': False, 'issues': multi}),
            'Не выбрана папка выгрузки · +2',
        )

    def test_short_readiness_reason_updates_dynamically_as_blockers_are_resolved(self):
        base = {
            'id': 'p1', 'name': 'Line01', 'path': 'C:/Sources/Line01.s7p',
            'family': 'CLASSIC', 'format': 'STEP7_CLASSIC', 'version': 'CLASSIC_INSTALLED',
        }
        step1 = project_rows([dict(base, ready=False, issues='Не выбрана папка выгрузки\nНет точного соответствия в сохранённом списке COM.')])[0]
        self.assertEqual(step1['readiness_reason_short'], 'Не выбрана папка выгрузки · +1')

        # Destination chosen -> first blocker disappears, next blocker surfaces immediately.
        step2 = project_rows([dict(base, ready=False, issues='Нет точного соответствия в сохранённом списке COM.')])[0]
        self.assertEqual(step2['readiness_reason_short'], 'Нет в списке COM')

        # COM refreshed -> ready -> subtitle disappears completely.
        step3 = project_rows([dict(base, ready=True, issues='')])[0]
        self.assertEqual(step3['readiness_label'], 'Готов')
        self.assertEqual(step3['readiness_reason_short'], '')


class GroupedNotReadyDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_group_not_ready_by_reason_sorts_dedups_and_disambiguates_paths(self):
        unavailable = [
            {'id': 'a', 'display_name': '19-630.ap15_1', 'path': 'C:/PlantA/Line1/19-630.ap15_1',
             'issues': 'Не выбрана папка выгрузки\nНе установлен TIA Portal V15.1 с Openness'},
            {'id': 'b', 'display_name': '19-630.ap15_1', 'path': 'C:/PlantA/Line2/19-630.ap15_1',
             'issues': 'Не выбрана папка выгрузки'},
            # Duplicate of 'b' must be deduplicated within the same reason group.
            {'id': 'b', 'display_name': '19-630.ap15_1', 'path': 'C:/PlantA/Line2/19-630.ap15_1',
             'issues': 'Не выбрана папка выгрузки'},
            {'id': 'c', 'display_name': '2-630.ap17', 'path': 'C:/PlantA/Line3/2-630.ap17',
             'issues': 'Не выбрана папка выгрузки'},
            {'id': 'd', 'display_name': 'Mystery.s7p', 'path': 'C:/PlantA/Line4/Mystery.s7p',
             'issues': ''},
        ]
        groups = group_not_ready_by_reason(unavailable)
        self.assertEqual([g['reason'] for g in groups], [
            'Не выбрана папка выгрузки',
            'Не установлен TIA Portal V15.1 с Openness',
            'Причина не определена',
        ])
        self.assertEqual([g['count'] for g in groups], [3, 1, 1])

        top_projects = groups[0]['projects']
        # Natural sort: 2-630 before 19-630.
        self.assertEqual([p['display_name'] for p in top_projects],
                         ['2-630.ap17', '19-630.ap15_1', '19-630.ap15_1'])
        self.assertEqual(top_projects[0]['parent_hint'], '')
        self.assertEqual(top_projects[1]['parent_hint'], '…\\Line1')
        self.assertEqual(top_projects[2]['parent_hint'], '…\\Line2')

    def test_group_disambiguates_identical_immediate_parent_with_two_segments(self):
        unavailable = [
            {'id': '1', 'display_name': 'PLC.ap17', 'path': 'C:/Area1/Common/PLC.ap17', 'issues': 'Нет допуска'},
            {'id': '2', 'display_name': 'PLC.ap17', 'path': 'C:/Area2/Common/PLC.ap17', 'issues': 'Нет допуска'},
        ]
        groups = group_not_ready_by_reason(unavailable)
        self.assertEqual([p['parent_hint'] for p in groups[0]['projects']],
                         ['…\\Area1\\Common', '…\\Area2\\Common'])

    def test_dialog_states_themes_and_large_list_at_980px(self):
        with tempfile.TemporaryDirectory() as folder:
            w = MainWindow(Path(folder), auto_load=False)
            w.set_animations(False)
            w.resize(980, 680)
            w.show_page(1)
            w.show()
            self.app.processEvents()
            try:
                many = [
                    {'id': f'u{i}', 'display_name': f'Machine_{i}.ap17',
                     'path': f'C:/Sources/Zone{i % 5}/Machine_{i}.ap17',
                     'issues': 'Не выбрана папка выгрузки' if i % 2 == 0 else 'Нет допуска TIA Openness'}
                    for i in range(55)
                ]
                for theme in ('dark', 'light'):
                    w.set_theme(theme)
                    # Case 1: N == 0 ready -> primary button disabled.
                    dlg0 = NotReadyProjectsDialog([], many, w)
                    dlg0.show()
                    self.app.processEvents()
                    self.assertFalse(dlg0.add_ready_button.isEnabled())
                    self.assertEqual(dlg0.add_ready_button.text(), 'Добавить готовые · 0')
                    self.assertEqual(len(dlg0.reason_cards), 2)
                    self.assertIn('Готово: 0 · Не готово: 55 · Причин: 2', dlg0.summary_label.text())
                    self.assertLessEqual(dlg0.width(), w.width())
                    self.assertLessEqual(dlg0.height(), w.height())
                    # Verify paint in current theme doesn't fail.
                    self.assertFalse(dlg0.grab().isNull())
                    dlg0.reject()
                    dlg0.close()

                    # Case 2: N > 0 ready -> primary button enabled and accepts dialog.
                    ready = [{'id': 'r1', 'display_name': 'OK_1.ap17'}, {'id': 'r2', 'display_name': 'OK_2.ap17'}]
                    dlg = NotReadyProjectsDialog(ready, many[:4], w)
                    dlg.show()
                    self.app.processEvents()
                    self.assertTrue(dlg.add_ready_button.isEnabled())
                    self.assertEqual(dlg.add_ready_button.text(), 'Добавить готовые · 2')
                    dlg.add_ready_button.click()
                    self.app.processEvents()
                    self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
                    dlg.close()
            finally:
                w.close()


class StreamingAndProjectsTabUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        self.src = self.root / 'sources'
        self.src.mkdir()
        self.dest = self.root / 'exports'

    def test_scan_projects_and_configured_sources_stream_cached_and_batches(self):
        for i in range(16):
            folder = self.src / f'P{i:02d}'
            folder.mkdir()
            (folder / f'Proj_{i:02d}.ap17').write_bytes(b'synthetic-tia')
        caps = {'classic': {'available': False, 'static_ready': False},
                'tia': {'portal_available': False, 'apis': {}, 'openness_member': False}}

        # Direct scan_projects progress callback emits multiple batches ending at 16/16.
        direct_events = []
        result = scan_projects(self.ws, [self.src], self.dest, capabilities=caps,
                               include_raw=False, on_progress=direct_events.append)
        self.assertEqual(len(result['projects']), 16)
        scanning_direct = [e for e in direct_events if e['phase'] == 'scanning']
        self.assertGreaterEqual(len(scanning_direct), 2)
        self.assertEqual((scanning_direct[-1]['done'], scanning_direct[-1]['total']), (16, 16))
        self.assertEqual(len(scanning_direct[-1]['projects']), 16)

        # Seed project_sources cache, then verify second scan emits phase='cached' first.
        config = add_source(self.ws, self.src)
        config['destination'] = str(self.dest)
        scan_configured_sources(self.ws, config, capabilities=caps)

        cfg_events = []
        combined = scan_configured_sources(self.ws, config, capabilities=caps, on_progress=cfg_events.append)
        self.assertEqual(len(combined['projects']), 16)
        self.assertEqual(cfg_events[0]['phase'], 'cached')
        self.assertEqual(cfg_events[0]['found'], 16)
        self.assertTrue(any(e['phase'] == 'scanning' and e['done'] == 16 for e in cfg_events))

        # Cancellation interrupts streaming scan cleanly.
        with patch('factory_desktop.services.project_browser.check_cancelled', side_effect=RuntimeError('cancelled')):
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                scan_projects(self.ws, [self.src], self.dest, capabilities=caps,
                              include_raw=False, on_progress=lambda _: None)

    def test_window_streaming_preserves_checks_classic_ready_and_discards_stale_revisions(self):
        classic_file = self.src / 'PLC1' / 'plc1.s7p'
        classic_file.parent.mkdir()
        classic_file.write_bytes(b'synthetic-s7p')
        (classic_file.parent / 'Global').mkdir()
        (classic_file.parent / 'ombstx').mkdir()
        tia_a = self.src / 'A.ap17'
        tia_b = self.src / 'B.ap17'
        tia_a.write_bytes(b'a')
        tia_b.write_bytes(b'b')
        save_browser_config(self.ws, [self.src], self.dest)

        w = MainWindow(self.ws, auto_load=False)
        w.set_animations(False)
        w.resize(980, 680)
        w.show_page(1)
        w.show()
        self.app.processEvents()
        try:
            # Preload saved COM catalog for classic_file so it is ready.
            w.classic_catalog_ready(([{'Index': 1, 'Name': 'plc1', 'LogPath': str(classic_file)}], {}))
            # Check A.ap17 before streaming begins.
            initial_a = {'id': 'local_a', 'name': 'A', 'path': str(tia_a), 'family': 'TIA',
                         'format': 'TIA_PORTAL', 'version': '17', 'ready': False, 'issues': 'Не установлен TIA Portal V17 с Openness'}
            w.apply_snapshot({'mode': 'local', 'projects': [initial_a], 'raws': []})
            idx_a = next(i for i, r in enumerate(w.project_model.visible_rows) if r.get('path') == str(tia_a))
            w.project_model.setData(w.project_model.index(idx_a, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
            self.assertEqual(len(w.selected_projects()), 1)

            # Simulate active streaming scan with queued events.
            w._browser_revision = 5
            w._project_scan_generation = 7
            w._project_scan_active = (5, 7)
            w.project_scan_banner.show()

            # Batch 1 contains only classic_file + tia_b (A not yet arrived) -> A check must NOT be dropped,
            # and classic_file must NOT flicker to "Не готов" because saved COM rows are merged!
            classic_row = {'id': 'local_c', 'name': 'plc1', 'path': str(classic_file), 'family': 'CLASSIC',
                           'format': 'STEP7_CLASSIC', 'version': 'CLASSIC_INSTALLED', 'ready': True, 'issues': ''}
            row_b = {'id': 'local_b', 'name': 'B', 'path': str(tia_b), 'family': 'TIA',
                     'format': 'TIA_PORTAL', 'version': '17', 'ready': False, 'issues': 'Нет допуска TIA Openness'}
            w.project_scan_event.emit({
                'revision': 5, 'generation': 7, 'phase': 'scanning', 'found': 3, 'done': 2, 'total': 3,
                'mode': 'local', 'projects': [classic_row, row_b],
                'capabilities': {'classic': {'available': True, 'static_ready': True}},
            })
            self.app.processEvents()
            self.assertTrue(w.project_scan_banner.isVisible())
            self.assertEqual(w.project_scan_count.text(), '2 / 3')
            classic_in_table = next(r for r in w.project_model.rows if r.get('family') == 'CLASSIC')
            self.assertEqual(classic_in_table['readiness_label'], 'Готов')

            # Batch 2 brings back A -> A is still checked!
            w.project_scan_event.emit({
                'revision': 5, 'generation': 7, 'phase': 'scanning', 'found': 3, 'done': 3, 'total': 3,
                'mode': 'local', 'projects': [classic_row, row_b, initial_a],
                'capabilities': {'classic': {'available': True, 'static_ready': True}},
            })
            self.app.processEvents()
            self.assertEqual([r['path'] for r in w.selected_projects()], [str(tia_a)])

            # Stale revision event must be completely discarded.
            w.project_scan_event.emit({
                'revision': 4, 'generation': 7, 'phase': 'scanning', 'found': 1, 'done': 1, 'total': 1,
                'mode': 'local', 'projects': [], 'capabilities': {},
            })
            self.app.processEvents()
            self.assertEqual(len(w.project_model.rows), 3)

            # Final apply hides the scan banner.
            w.apply_snapshot({'mode': 'local', 'projects': [classic_row, row_b, initial_a], 'raws': []})
            self.assertTrue(w.project_scan_banner.isHidden())
        finally:
            w.close()

    def test_storage_bar_com_button_sync_and_layout_at_980px_both_themes(self):
        from coordinator.settings import set_classic_engine
        set_classic_engine(self.ws, 'com_legacy')
        save_browser_config(self.ws, [self.src], self.dest)
        w = MainWindow(self.ws, auto_load=False)
        w.set_animations(False)
        w.resize(980, 680)
        w.show_page(1)
        w.show()
        self.app.processEvents()
        try:
            # Part 1: kitStorageBar styling + folder icon + compat widgets.
            self.assertIsInstance(w.source_controls, QFrame)
            self.assertEqual(w.source_controls.objectName(), 'kitStorageBar')
            self.assertIsInstance(w.source_icon, KitIcon)
            self.assertEqual(w.source_icon.kind, 'folder')
            self.assertEqual(w.add_source_button.objectName(), 'smallGhost')
            self.assertEqual(w.projects_refresh_button.objectName(), 'smallGhost')
            self.assertTrue(w.source_label.isHidden())
            self.assertTrue(w.source_paths_edit.isHidden())
            self.assertIn(str(self.src), w.source_picker.choice.toolTip())

            # Part 3: row height & readiness column width support 2-line delegate cleanly.
            self.assertGreaterEqual(w.project_table.verticalHeader().defaultSectionSize(), 46)
            self.assertGreaterEqual(w.project_table.columnWidth(2), 220)

            # Part 5: COM refresh button on Projects tab synced with Settings button.
            self.assertTrue(w.projects_classic_catalog_button.isVisible())
            self.assertEqual(w.projects_classic_catalog_button.text(), 'Обновить COM')
            self.assertIn('Обновить COM', w._classic_catalog_summary({}))
            self.assertNotIn('в настройках', w._classic_catalog_summary({}))

            with patch.object(w.tasks, 'start') as start:
                w.projects_classic_catalog_button.click()
                start.assert_called_once()
                self.assertFalse(w.projects_classic_catalog_button.isEnabled())
                self.assertFalse(w.classic_catalog_button.isEnabled())
                self.assertEqual(w.projects_classic_catalog_button.text(), 'Обновление COM…')
                self.assertEqual(w.classic_catalog_button.text(), 'Обновление COM…')
                ready_cb, failed_cb = start.call_args.args[1], start.call_args.args[2]
                ready_cb(([], {}))
                self.assertTrue(w.projects_classic_catalog_button.isEnabled())
                self.assertTrue(w.classic_catalog_button.isEnabled())
                self.assertEqual(w.projects_classic_catalog_button.text(), 'Обновить COM')
                self.assertEqual(w.classic_catalog_button.text(), 'Обновить список COM')

                # Failure also re-enables both buttons cleanly.
                w.projects_classic_catalog_button.click()
                failed_cb('RuntimeError: TEST_FAIL')
                self.assertTrue(w.projects_classic_catalog_button.isEnabled())
                self.assertTrue(w.classic_catalog_button.isEnabled())
                self.assertEqual(w.projects_classic_catalog_button.text(), 'Обновить COM')

            # Render Projects tab with blocked + ready projects at 980px in both dark and light themes.
            w.apply_snapshot({
                'mode': 'local',
                'projects': [
                    {'id': 'b1', 'name': 'Blocked.ap15_1', 'path': str(self.src / 'Blocked.ap15_1'),
                     'family': 'TIA', 'format': 'TIA_PORTAL', 'version': '15.1', 'ready': False,
                     'issues': 'Не выбрана папка выгрузки\nНе установлен TIA Portal V15.1 с Openness'},
                    {'id': 'r1', 'name': 'Ready.ap17', 'path': str(self.src / 'Ready.ap17'),
                     'family': 'TIA', 'format': 'TIA_PORTAL', 'version': '17', 'ready': True, 'issues': ''},
                ],
                'raws': [],
            })
            for theme in ('dark', 'light'):
                w.set_theme(theme)
                self.app.processEvents()
                # Ensure key controls fit within the 980px window without overflowing right edge.
                win_right = w.rect().right()
                for widget in (w.source_controls, w.project_search, w.environment_filter,
                               w.projects_classic_catalog_button, w.project_count):
                    bottom_right = widget.mapTo(w, widget.rect().bottomRight())
                    self.assertLessEqual(bottom_right.x(), win_right + 1, f'{widget.objectName()} clipped in {theme}')
                self.assertFalse(w.grab().isNull())
        finally:
            w.close()


if __name__ == '__main__':
    unittest.main()
