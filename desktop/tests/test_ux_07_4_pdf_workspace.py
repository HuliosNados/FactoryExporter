"""Offscreen acceptance checks for the compact PDF viewer and its sidebar."""

import unittest
from unittest.mock import patch

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QPushButton, QTabWidget

from factory_desktop.ui.document_browser import DocumentBrowser
from factory_desktop.ui.theme import stylesheet
from test_document_browser import Deferred
from test_document_library_ui import Docs
from test_pdf_search_ui import HIT


class RevisionDocs(Docs):
    """Provide two synthetic revisions through the existing catalogue API."""

    def list_revisions(self, key):
        older = dict(document_id=key, revision_id=key+'-old',
                     source_name='previous.pdf', created_at='2026-01-01', page_count=3)
        current = dict(super().list_revisions(key)[0], page_count=1143)
        return [older, current]


class PdfWorkspaceTests(unittest.TestCase):
    """Exercise the viewer in both application themes at the acceptance sizes."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def open_viewer(self, theme='dark', width=980, height=680):
        """Show a browser with catalogue data and defer PDF and search workers."""
        tasks = Deferred()
        widget = DocumentBrowser(tasks, RevisionDocs)
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        widget.theme = theme
        widget.setStyleSheet(stylesheet(theme))
        widget.resize(width, height)
        widget.refresh('synthetic')
        work, ready, _ = tasks.calls[-1]
        ready(work())
        widget.show()
        widget.activateWindow()
        widget.open_item(widget.tree.topLevelItem(0))
        _, ready, _ = tasks.calls[-1]
        ready(dict(pixels=bytes(240*300*4), width=240, height=300, stride=240*4,
                   format='BGRX', page_size=(240, 300), page_count=1143))
        self.app.processEvents()
        return widget, tasks

    def sidebar(self, widget):
        """Return the tab widget occupying the left slot of the PDF splitter."""
        sidebar = widget.page_splitter.widget(0)
        self.assertIsInstance(sidebar, QTabWidget)
        return sidebar

    def test_one_compact_toolbar_with_visible_ocr(self):
        for theme in ('dark', 'light'):
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    widget, _ = self.open_viewer(theme, width, height)
                    toolbar = widget.page.parentWidget()
                    self.assertLessEqual(widget.minimumSizeHint().width(), width)
                    self.assertEqual(widget.size().toTuple(), (width, height))
                    self.assertGreaterEqual(toolbar.height(), 38)
                    self.assertLessEqual(toolbar.height(), 42)
                    controls = (widget.thumbnails_toggle, widget.search_toggle, widget.page,
                                widget.pages, widget.zoom, widget.zoom_mode, widget.ocr)
                    for caption in ('‹', '›', '−', '+', '↻', '⋯'):
                        button = next((child for child in toolbar.findChildren(QPushButton)
                                       if child.text() == caption), None)
                        self.assertIsNotNone(button)
                        controls += (button,)
                    for control in controls:
                        self.assertTrue(control.isVisible())
                        self.assertIs(control.parentWidget(), toolbar)
                        self.assertTrue(toolbar.rect().contains(control.geometry()))
                    self.assertIn('OCR', widget.ocr.text())
                    self.assertEqual(widget.pages.text(), '/ 1143')
                    widget.close()

    def test_search_progress_and_results_use_sidebar_without_reducing_viewport_height(self):
        for theme in ('dark', 'light'):
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    widget, tasks = self.open_viewer(theme, width, height)
                    sidebar = self.sidebar(widget)
                    self.assertTrue(sidebar.isAncestorOf(widget.search_controls))
                    self.assertTrue(sidebar.isAncestorOf(widget.search_info))
                    self.assertTrue(sidebar.isAncestorOf(widget.results))
                    viewport_height = widget.scroll.viewport().height()
                    widget.search_toggle.click()
                    self.app.processEvents()
                    self.assertLessEqual(widget.search_controls.y(), 12)
                    widget.search.setText('X3:14')
                    widget.find_text()
                    _, ready, _ = tasks.calls[-1]
                    widget.search_progress.emit(dict(
                        ui_scope=widget._scope(), ui_serial=widget._search_serial,
                        pages_scanned=2, total_pages=1143, hits=0, page_hits=[],
                    ))
                    self.app.processEvents()
                    self.assertTrue(widget.search_controls.isVisible())
                    self.assertTrue(widget.search_info.isVisible())
                    self.assertFalse(widget.results.isVisible())
                    self.assertLessEqual(widget.search_controls.y(), 12)
                    self.assertLess(widget.search_info.y(), 110)
                    self.assertLess(widget.search_info.geometry().bottom(), 180)
                    self.assertEqual(widget.size().toTuple(), (width, height))
                    self.assertEqual(widget.scroll.viewport().height(), viewport_height)

                    # The next hit reveals the search tab even after browsing thumbnails.
                    sidebar.setCurrentWidget(widget.thumbnails)
                    widget.search_progress.emit(dict(
                        ui_scope=widget._scope(), ui_serial=widget._search_serial,
                        pages_scanned=3, total_pages=1143, hits=1, page_hits=[HIT],
                    ))
                    self.app.processEvents()
                    self.assertTrue(widget.results.isVisible())
                    self.assertEqual(widget.results.topLevelItemCount(), 1)
                    self.assertEqual(widget.scroll.viewport().height(), viewport_height)
                    sidebar.setCurrentIndex(2)
                    ready(dict(hits=[HIT], gaps=[], truncated=False,
                               pages_scanned=1143, total_pages=1143, text_pages=1143))
                    self.app.processEvents()
                    self.assertTrue(widget.results.isVisible())
                    self.assertGreater(widget.results.height(), 150)
                    self.assertEqual(widget.scroll.viewport().height(), viewport_height)
                    widget.find_text()
                    tasks.calls[-1][1](dict(hits=[], gaps=[], truncated=False,
                                            pages_scanned=1143, total_pages=1143, text_pages=1143))
                    self.app.processEvents()
                    self.assertFalse(widget.results.isVisible())
                    self.assertLess(widget.search_info.geometry().bottom(), 180)
                    widget.close()

    def test_long_search_snippets_get_two_lines_and_keep_the_full_context(self):
        """Make room for a second line while retaining the whole snippet for hover."""
        snippet = 'Синтетическое примечание об объекте X3:14. ' * 4
        for theme in ('dark', 'light'):
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    widget, tasks = self.open_viewer(theme, width, height)
                    widget.search.setText('X3:14')
                    widget.find_text()
                    tasks.calls[-1][1](dict(hits=[dict(HIT, snippet=snippet)], gaps=[], truncated=False,
                                            pages_scanned=1143, total_pages=1143, text_pages=1143))
                    self.app.processEvents()
                    results = widget.results
                    self.assertTrue(results.wordWrap())
                    self.assertFalse(results.uniformRowHeights())
                    item = results.topLevelItem(0)
                    self.assertEqual(item.toolTip(2), snippet)
                    row_height = results.visualItemRect(item).height()
                    metrics = results.fontMetrics()
                    self.assertGreaterEqual(row_height, metrics.height() + metrics.lineSpacing())
                    self.assertLessEqual(row_height, metrics.height() + metrics.lineSpacing() + 12)
                    widget.close()

    def test_sidebar_tabs_and_toolbar_toggle_in_both_directions(self):
        widget, _ = self.open_viewer()
        sidebar = self.sidebar(widget)
        self.assertEqual([sidebar.tabText(i) for i in range(sidebar.count())],
                         ['Поиск', 'Миниатюры', 'Редакции'])
        self.assertTrue(widget.thumbnails_toggle.isChecked())

        widget.search_toggle.click()
        self.assertTrue(widget.search.hasFocus())
        self.assertTrue(widget.search_controls.isVisible())
        self.assertFalse(widget.thumbnails_toggle.isChecked())
        widget.search_toggle.click()
        self.app.processEvents()
        self.assertFalse(sidebar.isVisible())
        self.assertFalse(widget.search_controls.isVisible())
        self.assertEqual(widget.page_splitter.sizes(), [0, widget.page_splitter.width()])

        widget.thumbnails_toggle.click()
        self.assertIs(sidebar.currentWidget(), widget.thumbnails)
        widget.thumbnails_toggle.click()
        self.assertFalse(sidebar.isVisible())
        QTest.keyClick(widget.zoom, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertTrue(widget.search_toggle.isChecked())
        self.assertTrue(widget.search.hasFocus())

        sidebar.setCurrentIndex(2)
        self.assertTrue(sidebar.isVisible())
        self.assertFalse(widget.search_toggle.isChecked())
        self.assertFalse(widget.thumbnails_toggle.isChecked())
        sidebar.setCurrentWidget(widget.thumbnails)
        self.assertTrue(widget.thumbnails_toggle.isChecked())
        sidebar.setCurrentIndex(0)
        self.assertTrue(widget.search_toggle.isChecked())

    def test_sidebar_preserves_viewport_height_when_manual_zoom_requires_scrolling(self):
        widget, _ = self.open_viewer()
        widget.thumbnails_toggle.click()
        widget.zoom.setValue(1.25)
        self.app.processEvents()
        image = QPixmap(widget.scroll.viewport().width()-8, 300)
        image.fill(Qt.GlobalColor.white)
        widget.image.setPixmap(image)
        widget.image.resize(image.size())
        self.app.processEvents()
        viewport_height = widget.scroll.viewport().height()
        self.assertEqual(widget.scroll.horizontalScrollBar().maximum(), 0)
        widget.search_toggle.click()
        self.app.processEvents()
        self.assertGreater(widget.scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(widget.scroll.viewport().height(), viewport_height)

    def test_revision_tab_switches_pdf_and_stays_open(self):
        widget, _ = self.open_viewer()
        sidebar = self.sidebar(widget)
        sidebar.setCurrentIndex(2)
        revisions = sidebar.currentWidget().findChild(QListWidget)
        self.assertEqual(revisions.count(), 2)
        self.assertIn('linked.pdf', revisions.currentItem().text())
        older = next(revisions.item(i) for i in range(revisions.count())
                     if 'previous.pdf' in revisions.item(i).text())
        revisions.itemActivated.emit(older)
        self.assertEqual(widget.document_title.text(), 'previous.pdf')
        self.assertTrue(revisions.isVisible())
        self.assertIn('previous.pdf', revisions.currentItem().text())

    def test_revision_tab_can_open_from_menu_when_sidebar_is_collapsed(self):
        widget, _ = self.open_viewer()
        widget.thumbnails_toggle.click()
        menu = widget.document_menu()
        action = next(a for a in menu.actions() if a.text() == 'Редакции в боковой панели')
        action.trigger()
        sidebar = self.sidebar(widget)
        self.assertTrue(sidebar.isVisible())
        self.assertEqual(sidebar.tabText(sidebar.currentIndex()), 'Редакции')

    def test_ocr_status_and_stop_fit_in_the_same_toolbar(self):
        widget, tasks = self.open_viewer()
        toolbar = widget.ocr.parentWidget()
        with patch('factory_desktop.ui.document_browser.QInputDialog.getItem',
                   return_value=('Текущая страница', True)), patch(
                       'factory_desktop.ui.document_browser.QInputDialog.getText',
                       return_value=('eng', True)):
            widget.ocr.click()
        _, ready, _ = tasks.calls[-1]
        self.app.processEvents()
        self.assertEqual(widget.ocr.property('tone'), 'running')
        self.assertTrue(widget.ocr_cancel.isVisible())
        self.assertTrue(toolbar.rect().contains(widget.ocr_cancel.geometry()))
        self.assertEqual(widget.width(), 980)
        self.assertEqual(toolbar.height(), 40)
        widget.ocr_cancel.click()
        self.assertTrue(widget._ocr_cancel.is_set())
        ready(dict(status='CANCELLED', message='OCR отменён.'))
        self.assertEqual(widget.ocr.property('tone'), 'neutral')
        self.assertFalse(widget.ocr_cancel.isVisible())

    def test_explicit_collapse_invalidates_pending_search(self):
        widget, tasks = self.open_viewer()
        sidebar = self.sidebar(widget)
        widget.search.setText('X3:14')
        widget.find_text()
        _, ready, _ = tasks.calls[-1]
        widget.search_toggle.click()
        ready(dict(hits=[HIT], gaps=[], truncated=False))
        self.app.processEvents()
        self.assertFalse(sidebar.isVisible())
        self.assertEqual(widget.results.topLevelItemCount(), 0)

    def test_sidebar_close_button_fits_without_clipping_and_single_pdf_hides_document_column(self):
        for theme in ('dark', 'light'):
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    widget, tasks = self.open_viewer(theme, width, height)
                    sidebar = self.sidebar(widget)
                    close = sidebar.cornerWidget(Qt.Corner.TopRightCorner)
                    self.assertIsNotNone(close)
                    self.assertTrue(close.isVisible())
                    self.assertTrue(sidebar.rect().contains(close.geometry()))
                    self.assertLess(sidebar.tabBar().geometry().right(), close.geometry().left())

                    widget.search_toggle.click()
                    widget.search_scope.setCurrentIndex(0)
                    widget.search.setText('X3:14')
                    widget.find_text()
                    tasks.calls[-1][1](dict(hits=[HIT], gaps=[], truncated=False,
                                            pages_scanned=10, total_pages=10, text_pages=10))
                    self.assertTrue(widget.results.isColumnHidden(0))
                    self.assertFalse(widget.results.isColumnHidden(1))
                    self.assertFalse(widget.results.isColumnHidden(2))

                    widget.search_scope.setCurrentIndex(1)
                    widget.find_text()
                    tasks.calls[-1][1](dict(hits=[HIT], gaps=[], truncated=False,
                                            pages_scanned=10, total_pages=10, text_pages=10))
                    self.assertFalse(widget.results.isColumnHidden(0))
                    widget.close()
