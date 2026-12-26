"""Offscreen interaction and layout checks for the RAW package catalogue."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import qt_cleanup
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QImage, QPainter
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication, QHeaderView, QMenu, QPushButton, QSplitter, QStyleOptionViewItem, QTableView,
)

from factory_desktop.ui import pack_catalogue_view as catalogue
from factory_desktop.ui.theme import stylesheet


def snapshot():
    """Return a synthetic stream snapshot with shared members and distinct RAW states."""
    projects = [
        dict(project_pack_id=f'p{n}', display_name=f'Проект {n}', environment='TIA Portal',
             completeness='COMPLETE', version_count=2, size_bytes=1024)
        for n in range(150)
    ]
    projects[2].update(completeness='Частичная', version_count=4)
    projects[10].update(versions=[{'raw_marker': {'state': 'FAILED'}}],
                        size_bytes=8192, latest_exported_at='2026-03-01T10:00:00Z')
    projects[12].update(latest_exported_at='2026-03-01T11:00:00Z')
    systems = [
        dict(system_id='a', display_name='Контур 2', member_project_pack_ids=['p2', 'p10', 'p2']),
        dict(system_id='b', display_name='Контур 10', member_project_pack_ids=['p2']),
        dict(system_id='c', display_name='Группа', member_project_pack_ids=[]),
    ]
    return projects, systems


def click_item(view, row):
    """Select a visible navigation item via its viewport."""
    point = view.visualItemRect(view.item(row)).center()
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    return point


class CatalogueSplitTests(unittest.TestCase):
    """Exercise navigation, virtualized rendering and streaming state."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def widget(self, theme='dark', width=980, height=680):
        """Create a themed catalogue at a controlled window size."""
        widget = catalogue.PackCatalogue()
        self.addCleanup(widget.close)
        widget.theme = theme
        widget.setStyleSheet(stylesheet(theme))
        widget.resize(width, height)
        widget.set_catalog(*snapshot())
        widget.show()
        self.app.processEvents()
        return widget

    def test_split_table_fills_available_height_and_keeps_header_visible(self):
        for theme in ('dark', 'light'):
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    widget = self.widget(theme, width, height)
                    splitter = widget.findChild(QSplitter)
                    self.assertIsNotNone(splitter)
                    self.assertIs(splitter, widget.catalogue_splitter)
                    self.assertEqual(splitter.orientation(), Qt.Orientation.Horizontal)
                    self.assertEqual(splitter.count(), 2)
                    self.assertFalse(splitter.isCollapsible(0))
                    self.assertTrue(splitter.widget(0).isAncestorOf(widget.slice_list))
                    self.assertTrue(splitter.widget(0).isAncestorOf(widget.system_list))
                    self.assertTrue(splitter.widget(1).isAncestorOf(widget.project_table))
                    self.assertTrue(240 <= splitter.sizes()[0] <= 270)

                    table = widget.project_table
                    model = widget.model
                    self.assertIsInstance(table, QTableView)
                    self.assertEqual(model.rowCount(), 150)
                    self.assertEqual(model.columnCount(), 5)
                    self.assertLessEqual(table.height(), splitter.widget(1).height())
                    self.assertGreater(table.viewport().height(), height - 160)
                    self.assertEqual(table.horizontalScrollBar().maximum(), 0)
                    self.assertEqual(table.findChildren(QPushButton), [])
                    self.assertIsNone(table.indexWidget(model.index(0, 0)))
                    header = table.horizontalHeader()
                    self.assertIsInstance(header, QHeaderView)
                    self.assertTrue(header.isVisible())
                    before = header.geometry()
                    scrollbar = table.verticalScrollBar()
                    self.assertGreater(scrollbar.maximum(), 0)
                    scrollbar.setValue(scrollbar.maximum())
                    self.assertTrue(header.isVisible())
                    self.assertEqual(header.geometry(), before)
                    self.assertEqual(table.rowAt(table.viewport().height() - 3), 149)
                    widget.close()

    def test_all_columns_toolbar_and_system_actions_fit_inside_main_window(self):
        from factory_desktop.ui.window import MainWindow

        with TemporaryDirectory() as folder:
            root = Path(folder)
            with patch('factory_desktop.ui.window.APP_ROOT', root / 'application'):
                window = MainWindow(root / 'workspace', auto_load=False)
            try:
                window.set_animations(False)
                window.nav.setCurrentRow(2)
                window.engineering_browser.show_catalogue()
                widget = window.engineering_browser.catalogue
                widget.set_catalog(*snapshot())
                window.show()
                for theme in ('dark', 'light'):
                    window.set_theme(theme)
                    for size in ((980, 680), (1440, 900)):
                        with self.subTest(theme=theme, size=size):
                            window.resize(*size)
                            self.app.processEvents()
                            self.assertEqual(window.size().toTuple(), size)
                            self.assertTrue(widget.isVisible())
                            toolbar = (widget.search, widget.sort, widget.environment_filter,
                                       widget.count_label, widget.project_actions)
                            for control in toolbar:
                                self.assertTrue(control.isVisible())
                                self.assertTrue(control.parentWidget().rect().contains(control.geometry()))
                            table = widget.project_table
                            self.assertEqual(table.horizontalScrollBar().maximum(), 0)
                            self.assertEqual(table.model().columnCount(), 5)
                            self.assertLessEqual(table.horizontalHeader().length(), table.viewport().width())
                            click_item(widget.system_list, 1)
                            self.app.processEvents()
                            header = widget.system_header
                            self.assertTrue(header.isVisible())
                            self.assertTrue(all(header.rect().contains(button.geometry())
                                                for button in header.findChildren(QPushButton)))
                            self.assertEqual(table.horizontalScrollBar().maximum(), 0)
                            self.assertFalse(window.grab().isNull())
                            click_item(widget.slice_list, 0)
            finally:
                window.close()

    def test_environment_filter_matches_canonical_and_display_values_within_scope(self):
        widget = self.widget()
        labels = ('TIA Portal', 'STEP 7 Classic', 'WinCC', 'STARTER')
        environments = ('TIA_PORTAL', 'TIA Portal', 'STEP7_CLASSIC', 'STEP 7 Classic',
                        'WINCC_FLEXIBLE', 'WinCC flexible', 'STARTER', 'Starter', None)
        widget.set_catalog(
            [dict(project_pack_id=str(n), display_name=f'Проект {n}', environment=environment,
                  has_new_arrivals=n == 0) for n, environment in enumerate(environments)],
            [dict(system_id='one', display_name='Контур', member_project_pack_ids=['0', '2', '4', '6'])],
        )
        field = widget.environment_filter
        self.assertEqual([field.itemText(i) for i in range(field.count())], ['Все среды', *labels])
        for i, label in enumerate(labels):
            field.setCurrentText(label)
            self.assertEqual([row['project_pack_id'] for row in widget.model.rows], [str(2 * i), str(2 * i + 1)])
        click_item(widget.system_list, 0)
        self.assertEqual([row['project_pack_id'] for row in widget.model.rows], ['6'])
        field.setCurrentText('Все среды')
        self.assertEqual([row['project_pack_id'] for row in widget.model.rows], ['0', '2', '4', '6'])
        click_item(widget.slice_list, 0)
        self.assertEqual(widget.model.rowCount(), len(environments))
        self.assertTrue(widget.slice_list.uniformItemSizes() and widget.system_list.uniformItemSizes())
        self.assertIsInstance(widget.slice_list.itemDelegate(), catalogue.NavigationDelegate)
        self.assertIsInstance(widget.system_list.itemDelegate(), catalogue.NavigationDelegate)

    def test_delegates_draw_right_aligned_counts_and_mark_only_new_projects(self):
        def paint(view, index, width, height):
            option = QStyleOptionViewItem()
            view.initViewItemOption(option)
            option.rect = QRect(0, 0, width, height)
            image = QImage(option.rect.size(), QImage.Format.Format_RGB32)
            image.fill(QColor('magenta'))
            with QPainter(image) as painter:
                view.itemDelegate().paint(painter, option, index)
            return image

        for theme in ('dark', 'light'):
            with self.subTest(theme=theme):
                widget = self.widget(theme)
                projects, systems = snapshot()
                projects[0]['has_new_arrivals'] = True
                widget.set_catalog(projects, systems)
                colors = catalogue.palette(theme)
                for view, row, tone in ((widget.slice_list, 3, 'partial'), (widget.system_list, 1, 'ready')):
                    image = paint(view, view.model().index(row, 0), 200, 30)
                    accent = QColor(colors[tone])
                    self.assertTrue(any(image.pixelColor(x, y) == accent for x in range(165, 195) for y in range(30)))
                    self.assertFalse(any(image.pixelColor(x, y) == accent for x in range(150) for y in range(30)))
                for row in (0, 1):
                    image = paint(widget.project_table, widget.model.index(row, 0), 190, 42)
                    marked = any(image.pixelColor(x, y) == QColor(colors['ready'])
                                 for y in range(21, 41) for x in range(8, 85))
                    self.assertEqual(marked, row == 0)

    def test_slices_system_selection_and_system_actions(self):
        widget = self.widget()
        self.assertEqual(widget.slice_list.currentRow(), 0)
        for row, label, count in (
            (0, 'Все проекты', 150),
            (1, 'В системах', 2),
            (2, 'Без системы', 148),
            (3, 'С предупреждениями', 2),
        ):
            with self.subTest(label=label):
                click_item(widget.slice_list, row)
                self.assertIn(label, widget.slice_list.currentItem().text())
                self.assertIn(str(count), widget.slice_list.currentItem().text())
                self.assertEqual(widget.model.rowCount(), count)
        self.assertEqual([row['project_pack_id'] for row in widget.model.rows], ['p2', 'p10'])

        opened, edited, deleted, created = (
            QSignalSpy(signal) for signal in
            (widget.open_system, widget.edit_system, widget.delete_system, widget.create_system)
        )
        point = click_item(widget.system_list, 1)
        self.assertEqual(widget.selected_route(), ('system', 'a'))
        self.assertEqual(widget.model.rowCount(), 2)
        self.assertEqual(widget.system_title.text(), 'Контур 2')
        self.assertIn('2', widget.system_list.currentItem().text())
        self.assertIn('2', widget.system_count.text())
        self.assertTrue(widget.system_header.isVisible())
        self.assertEqual(opened.count(), 0)
        QTest.mouseDClick(widget.system_list.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(opened.at(0), ['a'])
        for label, spy in (
            ('Открыть систему', opened), ('Изменить', edited), ('Удалить', deleted),
        ):
            button = next(b for b in widget.system_header.findChildren(QPushButton) if b.text() == label)
            button.click()
            self.assertEqual(spy.at(spy.count() - 1), ['a'])
        self.context_menu(widget.system_list, point, 'Изменить System Pack…')
        self.assertEqual(edited.at(1), ['a'])
        widget.create_button.click()
        self.assertEqual(created.count(), 1)
        click_item(widget.slice_list, 0)
        self.assertTrue(widget.system_header.isHidden())
        self.assertEqual(widget.model.rowCount(), 150)

    def context_menu(self, view, point, action_text):
        """Send the same viewport context event Qt dispatches on right click."""
        viewport = view.viewport()
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, viewport.mapToGlobal(point))
        self.app.sendEvent(viewport, event)
        self.trigger_popup_action(action_text)

    def trigger_popup_action(self, action_text):
        """Trigger an action in the open popup and release its mouse grab."""
        popup = QApplication.activePopupWidget()
        self.assertIsInstance(popup, QMenu)
        try:
            action = next(a for a in popup.actions() if a.text() == action_text)
            popup.close()
            action.trigger()
        finally:
            popup.close()

    def test_project_deletion_via_context_and_toolbar_uses_target_row(self):
        widget = self.widget()
        table = widget.project_table
        opened, deleted = QSignalSpy(widget.open_project), QSignalSpy(widget.delete_project)
        self.assertFalse(widget.project_actions.isEnabled())
        point = table.visualRect(widget.model.index(2, 0)).center()
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertTrue(widget.project_actions.isEnabled())
        widget.project_actions.click()
        self.trigger_popup_action('Удалить Project Pack…')
        self.assertEqual(deleted.at(0), ['p2'])
        point = table.visualRect(widget.model.index(4, 0)).center()
        self.context_menu(table, point, 'Удалить Project Pack…')
        self.assertEqual(deleted.at(1), ['p4'])
        self.assertEqual(opened.count(), 0)
        self.assertEqual(widget.selected_route(), ('project', 'p4', ''))

    def test_streaming_preserves_scope_selection_and_pixel_scroll(self):
        widget = self.widget()
        projects, systems = snapshot()
        systems[0]['member_project_pack_ids'] = [f'p{n}' for n in range(100)]
        widget.set_catalog(projects, systems)
        click_item(widget.system_list, 1)
        widget.project_table.selectRow(26)
        bar = widget.project_table.verticalScrollBar()
        bar.setValue(840)
        added = dict(projects[0], project_pack_id='extra', display_name='Проект 10а')
        systems[0]['member_project_pack_ids'].append('extra')
        widget.set_catalog([*projects, added], systems)
        self.app.processEvents()
        self.assertEqual(widget.system_title.text(), 'Контур 2')
        self.assertEqual(widget.selected_route(), ('project', 'p26', 'a'))
        self.assertEqual(widget.project_table.currentIndex().data(catalogue.ROLE)['project_pack_id'], 'p26')
        self.assertEqual(bar.value(), 840)
        self.assertEqual(widget.model.rowCount(), 101)
        click_item(widget.slice_list, 2)
        widget.set_catalog(projects, systems)
        self.assertEqual(widget.slice_list.currentRow(), 2)
        self.assertEqual(widget.model.rowCount(), 50)

    def test_shared_pill_renders_warning_and_uses_active_theme(self):
        for theme in ('dark', 'light'):
            with self.subTest(theme=theme):
                widget = self.widget(theme)
                with patch.object(catalogue, 'paint_status_pill', wraps=catalogue.paint_status_pill) as paint:
                    widget.project_table.scrollTo(widget.model.index(10, 2))
                    widget.project_table.viewport().repaint()
                    statuses = {(call.args[2], call.args[3]) for call in paint.call_args_list}
                self.assertIn(('Ошибка целостности', 'error'), statuses)
                self.assertIn(('Полная', 'ready'), statuses)
                self.assertTrue(all(call.args[4]['panel'] == catalogue.palette(theme)['panel']
                                    for call in paint.call_args_list))

    def test_plain_names_and_search_by_system_use_natural_order(self):
        widget = self.widget()
        markup = '<b>Тест</b>'
        projects = [dict(project_pack_id=name, display_name=name)
                    for name in ('Объект 10', 'Объект 2', 'Line 1', markup)]
        widget.set_catalog(projects, [
            dict(system_id='markup', display_name=markup,
                 member_project_pack_ids=['Объект 10', 'Объект 2', markup]),
        ])
        widget.search.setText(markup)
        self.assertEqual([r['display_name'] for r in widget.model.rows], [markup, 'Объект 2', 'Объект 10'])
        self.assertEqual(widget.model.index(0, 0).data(), markup)
        self.assertIn('&lt;b&gt;', widget.model.index(0, 0).data(Qt.ItemDataRole.ToolTipRole))
        click_item(widget.system_list, 0)
        self.assertEqual(widget.system_title.text(), markup)
        self.assertEqual(widget.system_title.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(sorted(('Line 1', 'Объект 10', 'Объект 2'), key=catalogue.natural_key),
                         ['Объект 2', 'Объект 10', 'Line 1'])

    def test_sort_versions_size_and_most_recent_export(self):
        widget = self.widget()
        for mode, expected in ((1, 'p2'), (2, 'p10'), (3, 'p12')):
            with self.subTest(mode=mode):
                widget.sort.setCurrentIndex(mode)
                self.assertEqual(widget.model.rows[0]['project_pack_id'], expected)
