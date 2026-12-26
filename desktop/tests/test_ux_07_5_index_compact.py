"""Offscreen checks for snapshot controls and the first-build workflow."""

import unittest
from unittest.mock import patch

import qt_cleanup
import test_pack_index as index_fixtures
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionComboBox

from coordinator import pack_index
from factory_desktop.ui.engineering_browser import EngineeringBrowser
from factory_desktop.ui.index_browser import IndexBrowser
from factory_desktop.ui.theme import stylesheet
from test_engineering_browser import Deferred
from test_project_pack_navigation import pack


class CompactIndexTests(unittest.TestCase):
    """Use a temporary catalogue and deliver worker results on the Qt thread."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fixture = index_fixtures.IndexTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.tasks = Deferred()

    def browser(self):
        """Wire the browser to the synthetic catalogue and its one RAW object."""
        fixture = self.fixture
        browser = IndexBrowser(self.tasks, lambda: fixture.cat, lambda _: fixture.selection,
                               lambda *_: [fixture.obj])
        self.addCleanup(browser.close)
        return browser

    def drain(self):
        """Deliver deferred jobs and any follow-up reads triggered by them."""
        while self.tasks.calls:
            work, ready, _ = self.tasks.calls.pop(0)
            ready(work())
        self.app.processEvents()

    def test_header_and_explorer_fit_acceptance_sizes_in_both_themes(self):
        browser = self.browser()
        fixture = self.fixture
        snapshot = pack_index.build_index(fixture.cat, fixture.selection, [fixture.obj])
        other = pack_index.build_index(fixture.cat, fixture.selection, [fixture.obj])
        pack_index.activate_index(fixture.cat, snapshot['index_id'])
        browser.refresh()
        self.drain()
        for theme in ('dark', 'light'):
            browser.setStyleSheet(stylesheet(theme))
            for width, height in ((980, 680), (1440, 900)):
                for index_id, status in ((snapshot['index_id'], 'Подключён'), (other['index_id'], 'Другой снимок')):
                    with self.subTest(theme=theme, size=(width, height), status=status):
                        browser.snapshots.setCurrentIndex(browser.snapshots.findData(index_id))
                        self.drain()
                        self.assert_header_geometry(browser, width, height)
                        self.assertEqual(browser.active_info.text(), status)
                        self.assertEqual(browser.activate.isEnabled(), status == 'Другой снимок')

    def assert_header_geometry(self, browser, width, height):
        """Check both the controls' geometry and the selected date's text area."""
        browser.resize(width, height)
        browser.show()
        self.app.processEvents()
        self.assertLessEqual(browser.minimumSizeHint().width(), width)
        self.assertEqual(browser.size().toTuple(), (width, height))
        self.assertLessEqual(browser.split.y(), 110)
        # The former two panels allocated 417 px above the splitter at 1440 × 900.
        self.assertGreaterEqual(browser.split.height(), height - 417 + 240)
        self.assertGreaterEqual(browser.split.height(), 0.65 * height)
        controls = (browser.active_info, browser.snapshots, browser.activate,
                    browser.export_chat, browser.new_snapshot, browser.maintenance,
                    browser.search, browser.status)
        for control in controls:
            self.assertTrue(control.isVisible())
            self.assertTrue(control.parentWidget().rect().contains(control.geometry()))
            self.assertGreaterEqual(control.width(), control.minimumSizeHint().width())
        option = QStyleOptionComboBox()
        browser.snapshots.initStyleOption(option)
        field = browser.snapshots.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, browser.snapshots)
        self.assertGreaterEqual(field.width(), option.fontMetrics.horizontalAdvance(option.currentText))
        self.assertEqual(browser.export_chat.objectName(), 'primaryButton')
        self.assertNotEqual(browser.activate.objectName(), 'primaryButton')
        self.assertEqual(browser.active_info.objectName(), 'statusPill')

    def test_build_dialog_runs_a_first_build_and_dismisses_its_result(self):
        browser = self.browser()
        browser.set_available_projects(2)
        browser.show()
        browser.refresh()
        self.drain()
        self.assertEqual(browser.snapshots.count(), 0)
        explorer_height = browser.split.height()
        browser.new_snapshot.click()
        self.app.processEvents()
        self.assertTrue(browser.build_dialog.isVisible())
        self.assertTrue(browser.build_dialog.isModal())
        self.assertEqual(browser.split.height(), explorer_height)
        browser.set_selection_count(1, 1, 1, 0)
        self.assertEqual([metric.text() for metric in browser.selection_metrics], ['2', '1', '1'])
        browser.build.click()
        self.assertTrue(browser.build_dialog.isHidden())
        self.assertTrue(browser.build_panel.isVisible())
        self.assertTrue(browser.timer.isActive())
        self.assertTrue(browser.source_progress.isVisible())
        self.assertTrue(browser.bar.isHidden())
        self.drain()
        self.assertTrue(browser.build_panel.isHidden())
        self.assertFalse(browser.timer.isActive())
        self.assertTrue(browser.build_result_panel.isVisible())
        self.assertIn('Снимок готов', browser.build_result.text())
        self.assertTrue(browser.open_chat_folder.isHidden())
        self.assertEqual(browser.snapshots.count(), 1)
        self.assertIsNone(pack_index.get_active_index(self.fixture.cat))
        browser.dismiss_result.click()
        self.app.processEvents()
        self.assertTrue(browser.build_result_panel.isHidden())
        self.assertEqual(browser.split.height(), explorer_height)

    def test_selecting_another_snapshot_does_not_change_the_connected_snapshot(self):
        fixture = self.fixture
        first = pack_index.build_index(fixture.cat, fixture.selection, [fixture.obj])
        second = pack_index.build_index(fixture.cat, fixture.selection, [fixture.obj])
        browser = self.browser()
        browser.refresh(preferred=first['index_id'])
        self.drain()
        self.assertEqual(browser.active_info.text(), 'Не подключён')
        pack_index.activate_index(fixture.cat, first['index_id'])
        browser.refresh()
        self.drain()
        self.assertEqual(browser.active_info.property('tone'), 'ready')
        self.assertFalse(browser.remove.isEnabled())

        browser.snapshots.setCurrentIndex(browser.snapshots.findData(second['index_id']))
        self.drain()
        self.assertEqual(browser.active_info.text(), 'Другой снимок')
        self.assertTrue(browser.activate.isEnabled())
        self.assertTrue(browser.remove.isEnabled())
        menu = browser.maintenance.menu()
        self.assertEqual(menu.actions(), [browser.verify, browser.report, browser.rollback, browser.remove])
        browser.verify.trigger()
        self.drain()
        self.assertIn('Целостность', browser.status.text())
        self.assertEqual(pack_index.get_active_index(fixture.cat)['index_id'], first['index_id'])

    def test_source_selector_returns_to_wizard_in_an_empty_library(self):
        window = EngineeringBrowser(self.fixture.cat.root, self.tasks)
        self.addCleanup(window.close)
        window._packs = {'example': pack('example', 1)}
        window.show()
        window.show_library_index()
        browser = window.index_browser
        with patch('factory_desktop.ui.library_widgets.motion_enabled', return_value=False):
            self.drain()
            selector = window._index_selector
            selector.select_latest()
            selector.submit()
            self.app.processEvents()
            self.assertTrue(browser.build_dialog.isVisible())
            self.assertEqual([metric.text() for metric in browser.selection_metrics][1:], ['1', '1'])

            browser.choose_sources.click()
            self.drain()
            selector = window._index_selector
            self.assertIs(selector.parentWidget(), browser.build_dialog)
            self.assertEqual(selector.choices(), window._index_choices)
            selector.reject()
            self.assertTrue(browser.build_dialog.isVisible())
