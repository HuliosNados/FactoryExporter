"""Offscreen acceptance checks for the shared shell and settings workspace."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QLabel, QListWidget, QPushButton, QStackedWidget

from coordinator import pack_index
from factory_desktop.ui.window import MainWindow
from test_engineering_browser import Deferred
import test_pack_index as index_fixtures
from test_project_pack_navigation import pack


class SettingsShellTests(unittest.TestCase):
    """Operate the actual widgets against a synthetic workspace."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.w = MainWindow(Path(workspace.name), auto_load=False)
        self.addCleanup(self.w.close)
        self.w.set_animations(False)
        self.w.resize(980, 680)
        self.w.show()
        self.app.processEvents()

    def test_library_workspaces_share_one_header_and_gain_height(self):
        w = self.w
        b = w.engineering_browser
        self.assertEqual([heading.text() for heading in w.nav.findChildren(QLabel, 'shellGroup')],
                         ['ВЫГРУЗКА', 'ИНЖЕНЕРНАЯ БИБЛИОТЕКА', 'СИСТЕМА'])
        self.assertEqual(w.nav.parentWidget().width(), 228)
        w.show_page(2)
        # Measure the same stack viewport as the original shell at each size.
        baselines = {(980, 680): (373, 326, 326, 343), (1440, 900): (593, 561, 561, 578)}
        for theme in ('dark', 'light'):
            w.set_theme(theme)
            for size, before in baselines.items():
                w.resize(*size)
                for page, previous in zip((b.catalogue, b.raw_browser, b.documents, b.index_browser), before):
                    with self.subTest(theme=theme, size=size, page=page.objectName()):
                        b.stack.setCurrentWidget(page)
                        self.app.processEvents()
                        self.assertEqual(w.size().toTuple(), size)
                        self.assertEqual(w.shell_header.height(), 44)
                        self.assertGreaterEqual(b.stack.height() - previous, 120)
                        self.assertTrue(b.library_nav.isHidden())
                        self.assertTrue(b.storage_bar.isHidden())
                        self.assertTrue(b.navigation.isHidden())
                        for control in (w.title, b.storage_menu_button, w.refresh_button):
                            self.assertTrue(control.isVisible())
                            self.assertTrue(w.shell_header.rect().contains(control.geometry()))
                        self.assertEqual(b.tools.isVisible(), page is b.raw_browser)
                b.stack.setCurrentWidget(b.documents)
                b.documents._show_view('viewer')
                self.app.processEvents()
                self.assertTrue(w.shell_back.isVisible())
                self.assertFalse(b.documents.back_button.isVisible())
                QTest.mouseClick(w.shell_back, Qt.MouseButton.LeftButton)
                self.assertEqual(b.documents._view_name, 'catalog')

    def test_sidebar_routes_badges_and_legacy_pages(self):
        w = self.w
        b = w.engineering_browser
        b.apply_catalog(dict(projects=[pack('synthetic', 0)], warnings=[]))
        w.apply_snapshot(dict(projects=[dict(id='p', name='Проект', format='TIA')]))
        self.assertEqual(w.nav.badges[0].text(), '1')
        self.assertEqual(w.nav.badges[2].text(), '1')
        self.assertFalse(w.nav.badges[1].isVisible())
        w.live_jobs = [dict(state='QUEUED'), dict(state='RUNNING'), dict(state='SUCCEEDED')]
        w._render_bottom_status()
        self.assertEqual(w.nav.badges[1].text(), '2')
        self.assertTrue(w.nav.badges[1].isVisible())
        with patch.object(b, '_prompt_empty_index'):
            for row, label, page, library_page in (
                (0, 'Проекты', 1, None), (1, 'Очередь выгрузки', 3, None),
                (2, 'Библиотека проектов', 2, b.catalogue),
                (4, 'Поисковый индекс', 2, b.index_browser), (5, 'Перенос (ZIP)', 2, b.transfer),
                (3, 'Настройки и среда', 7, None),
            ):
                with self.subTest(label=label):
                    item = w.nav.buttons[row]
                    self.assertEqual(item.text(), label)
                    self.assertTrue(item.isVisible())
                    QTest.mouseClick(item, Qt.MouseButton.LeftButton)
                    self.assertTrue(item.isChecked())
                    self.assertEqual(w.nav.currentRow(), row)
                    self.assertEqual(w.pages.currentIndex(), page)
                    if library_page is not None:
                        self.assertIs(b.stack.currentWidget(), library_page)
        for page in (1, 2, 3, 4, 6, 7):
            w.show_page(page)
            self.assertEqual(w.pages.currentIndex(), page)
        w.jump_to_current_job()
        self.assertEqual(w.nav.currentRow(), 1)
        self.assertEqual(w.pages.currentIndex(), 3)

    def test_settings_sections_share_the_live_verification_and_log(self):
        w = self.w
        with patch.object(w.tasks, 'start', side_effect=AssertionError('Unexpected background probe')):
            w.show_page(7)
            self.assertIsInstance(w.settings_sections, QListWidget)
            self.assertIsInstance(w.settings_stack, QStackedWidget)
            for row, label, page, control in (
                (0, 'Общие и вид', 7, w.theme_combo),
                (1, 'Каталоги и источники', 7, w.output_directory_edit),
                (2, 'Среда Siemens и ОЗУ', 7, w.classic_check_button),
                (3, 'Резервные копии', 7, w.backup_folder_button),
                (4, 'Журнал и диагностика', 6, w.error_table),
                (5, 'Проверка результатов', 4, w.verify_button),
            ):
                item = w.settings_sections.item(row)
                self.assertEqual(item.text(), label)
                QTest.mouseClick(w.settings_sections.viewport(), Qt.MouseButton.LeftButton,
                                 pos=w.settings_sections.visualItemRect(item).center())
                self.app.processEvents()
                self.assertEqual(w.settings_stack.currentIndex(), row)
                self.assertEqual(w.pages.currentIndex(), page)
                self.assertTrue(control.isVisible())
                self.assertEqual(w.nav.currentRow(), 3)
            w.show_page(6)
            w.log('Синтетическое событие')
            self.assertTrue(w.log_view.isVisible())
            self.assertIn('Синтетическое событие', w.log_view.toPlainText())
            w.show_page(4)
            self.assertTrue(w.check_raw.isVisible())
            self.assertEqual(w.check_result.toPlainText(), 'Проверка ещё не выполнялась.')
            w.settings_sections.setCurrentRow(2)
            for pill in (w.classic_environment_pill, w.tia_environment_pill, w.ram_environment_pill):
                self.assertTrue(pill.isVisible())
                self.assertEqual(pill.objectName(), 'statusPill')

    def test_status_uses_cached_ram_and_keeps_live_controls(self):
        w = self.w
        with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(5 * 1024**3 // 2, 8 * 1024**3)) as ram:
            w.shell_ram_timer.timeout.emit()
            w.show_page(7)
            w.settings_sections.setCurrentRow(2)
            w.set_theme('light')
            ram.assert_called_once()
        self.assertEqual(w.ram_status_label.text(), 'ОЗУ: 2,5 ГБ')
        self.assertIn('8,0 ГБ', w.ram_environment_pill.text())
        self.assertEqual(w.index_status_label.text(), 'Индекс: не подключён')
        w._export_status = 'Синтетический проект ' * 9 + ' | /Project/Devices[0]/Items[2]'
        w._export_running = True
        w._render_bottom_status()
        self.app.processEvents()
        self.assertEqual(w.size().toTuple(), (980, 680))
        self.assertLessEqual(w.statusBar().height(), 40)
        self.assertTrue(w.stop_live_button.isVisible())
        self.assertTrue(w.ram_status_label.isVisible() and w.index_status_label.isVisible())
        self.assertFalse(w.worker_status_label.wordWrap())
        self.assertNotIn('Items[', w.worker_status_label.text())
        self.assertIn('color:#077d71', w.worker_status_label.text())
        w.worker_status_label.linkActivated.emit('current')
        self.assertEqual(w.pages.currentIndex(), 3)

    def test_settings_sections_use_cards_and_fit_at_both_sizes_and_themes(self):
        w = self.w
        with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(128 * 1024**3, 256 * 1024**3)):
            w._refresh_shell_ram()
        with patch.object(w.tasks, 'start', side_effect=AssertionError('Unexpected background probe')) as start:
            for theme in ('dark', 'light'):
                w.set_theme(theme)
                for size in ((980, 680), (1440, 900)):
                    w.resize(*size)
                    w.show_page(7)
                    for section in range(6):
                        with self.subTest(theme=theme, size=size, section=section):
                            w.settings_sections.setCurrentRow(section)
                            self.app.processEvents()
                            page = w.settings_stack.currentWidget()
                            self.assertEqual(w.size().toTuple(), size)
                            title = page.findChild(QLabel, 'settingsSectionTitle')
                            self.assertTrue(title.isVisible())
                            self.assertEqual(title.text(), w.settings_sections.item(section).text())
                            if section < 4:
                                self.assertEqual(page.horizontalScrollBar().maximum(), 0)
                            if section in (0, 1, 3):
                                cards = page.findChildren(QFrame, 'settingsCard')
                                self.assertEqual(len(cards), 3 if section == 0 else 2)
                                self.assertTrue(all(card.isVisible() for card in cards))
                                if section == 1:
                                    self.assertEqual(w.source_removal_policy_combo.x(), w.source_auto_scan_combo.x())
                                    self.assertEqual(w.source_removal_policy_combo.width(), w.source_auto_scan_combo.width())
                                    source_labels = [lbl.text() for lbl in cards[1].findChildren(QLabel)
                                                     if lbl.text() == 'Источники проектов']
                                    self.assertEqual(len(source_labels), 1)
                                elif section == 3:
                                    btn_widths = {btn.width() for btn in page.findChildren(QPushButton)}
                                    self.assertEqual(len(btn_widths), 1)
                            elif section == 2:
                                grid = page.findChild(QGridLayout, 'settingsDiagnosticsGrid')
                                self.assertIsInstance(grid, QGridLayout)
                                self.assertEqual((grid.rowCount(), grid.columnCount()), (2, 2))
                                self.assertEqual((grid.columnStretch(0), grid.columnStretch(1)), (1, 1))
                                for position, pill in (
                                    ((0, 0), w.classic_environment_pill), ((0, 1), w.tia_environment_pill),
                                    ((1, 0), w.ram_environment_pill),
                                ):
                                    self.assertIs(grid.itemAtPosition(*position).widget(), pill.parentWidget())
                                    self.assertTrue(pill.isVisible())
                                    self.assertEqual(pill.objectName(), 'statusPill')
                                    self.assertGreaterEqual(pill.contentsRect().width(),
                                                            pill.fontMetrics().horizontalAdvance(pill.text()))
                                    self.assertTrue(page.rect().contains(pill.mapTo(page, pill.rect().bottomRight())))
                                left, right = (grid.itemAtPosition(0, col).widget() for col in range(2))
                                self.assertLessEqual(abs(left.width() - right.width()), 1)
                                starter_card = w.starter_environment_pill.parentWidget()
                                flex_card = w.winccflex_environment_pill.parentWidget()
                                self.assertLessEqual(abs(starter_card.width() - flex_card.width()), 1)
                                self.assertEqual(starter_card.y(), flex_card.y())
                                classic = w.classic_environment_pill
                                tia = w.tia_environment_pill
                                self.assertEqual(classic.mapTo(page, classic.rect().topLeft()).y(),
                                                 tia.mapTo(page, tia.rect().topLeft()).y())
                            elif section == 5:
                                card = page.findChild(QFrame, 'settingsCard')
                                self.assertTrue(card.isAncestorOf(w.check_project))
                                self.assertTrue(card.isAncestorOf(w.check_raw))
                                actions = {btn.text(): btn for btn in page.findChildren(QPushButton)}
                                export = actions['Экспорт результата проверки']
                                verify = actions['Проверить подключённый индекс Consumer']
                                self.assertEqual(export.y(), verify.y())
                                self.assertLess(export.geometry().right(), verify.x())
                                for action in (export, verify):
                                    self.assertLess(action.width(), page.width() * 0.6)
                                    self.assertTrue(page.rect().contains(action.geometry()))
                    self.assertFalse(w.grab().isNull())
            start.assert_not_called()

    def test_index_status_follows_library_and_snapshot_updates(self):
        fixture = index_fixtures.IndexTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        b = self.w.engineering_browser
        b.tasks = b.index_browser.tasks = Deferred()
        snapshot = pack_index.build_index(fixture.cat, fixture.selection, [fixture.obj])
        b.refresh(fixture.cat.root)
        # A sidebar jump can precede the first background scan result.
        b.show_library_index()
        self.drain_library(b)
        self.assertEqual(b.index_browser.snapshots.count(), 1)
        self.assertEqual(self.w.index_status_label.text(), 'Индекс: не подключён')
        self.assertIn(str(fixture.cat.root), b.storage_menu_button.toolTip())
        actions = b.storage_menu_button.menu().actions()
        self.assertEqual([action.text() for action in actions], ['Открыть папку', 'Выбрать…', 'Переезд…'])
        self.assertTrue(all(action.isEnabled() for action in actions))
        b.transfer.busy_changed.emit(True)
        self.assertEqual([action.isEnabled() for action in actions], [True, False, False])
        b.transfer.busy_changed.emit(False)
        pack_index.activate_index(fixture.cat, snapshot['index_id'])
        b.index_browser.refresh()
        self.drain_library(b)
        self.assertEqual(self.w.index_status_label.text(), 'Индекс: подключён')
        b.show_catalogue()
        b.refresh('')
        self.drain_library(b)
        self.assertEqual(self.w.index_status_label.text(), 'Индекс: не подключён')
        b.refresh(fixture.cat.root)
        self.drain_library(b)
        self.assertEqual(self.w.index_status_label.text(), 'Индекс: подключён')

    def drain_library(self, browser):
        """Deliver synthetic library results and any follow-up snapshot reads."""
        while browser.tasks.calls:
            work, ready, _ = browser.tasks.calls.pop(0)
            ready(work())
        self.app.processEvents()
