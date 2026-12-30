"""Synthetic offscreen coverage of the Siemens project workspace."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSplitter,
    QStyle, QStyleOptionViewItem,
)

from factory_desktop.ui.projects import project_rows
from factory_desktop.ui.tables import RECORD_ROLE
from factory_desktop.ui import theme as theme_ui
from factory_desktop.ui.theme import palette, status_pill_tokens
from factory_desktop.ui.window import MainWindow


class ProjectsInspectorTests(unittest.TestCase):
    """Exercise the actual page and replace only external task entry points."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        with patch('factory_desktop.ui.window.APP_ROOT', root / 'application'):
            self.window = MainWindow(root / 'workspace', auto_load=False)
        self.addCleanup(self.window.close)
        self.window.set_animations(False)
        self.window.resize(980, 680)
        self.window.show_page(1)
        self.window.show()
        self.app.processEvents()

    def load(self, projects, sources=(), raws=()):
        """Display synthetic rows without running a scan or COM."""
        self.window.browser_config['sources'] = list(sources)
        self.window.update_path_controls()
        self.window.project_model.replace(project_rows(projects, raws))
        self.window.filter_projects()
        self.app.processEvents()

    def select(self, id_):
        """Focus the visible parent row identified by the synthetic ID."""
        self.window.project_table.setCurrentIndex(self.index_for(id_, 1))

    def index_for(self, id_, column):
        """Find a visible table index for either status painting or focus."""
        proxy = self.window.project_proxy
        return next(proxy.index(i, column) for i in range(proxy.rowCount())
                    if proxy.index(i, column).data(RECORD_ROLE).get('id') == id_)

    def visible(self):
        """Return visible parent IDs in model order."""
        return [row['id'] for row in self.window.project_proxy.visible_projects()]

    def test_checked_boxes_have_white_marks_in_both_themes(self):
        """Render the project checkbox and the partially and fully marked header."""
        self.load([{'id': 'a', 'name': 'First'}, {'id': 'b', 'name': 'Second'}])
        table = self.window.project_table
        delegate = table.itemDelegate()
        header = table.horizontalHeader()
        box = QRect(0, 0, 32, 32)
        assets = Path(theme_ui.__file__).with_name('assets')

        def render(draw):
            image = QImage(32, 32, QImage.Format.Format_RGB32)
            image.fill(QColor('black'))
            with QPainter(image) as painter:
                draw(painter)
            return image

        for theme, fill, asset in (('dark', '#008f86', 'checkmark.svg'),
                                   ('light', '#00675F', 'checkmark_light.svg')):
            with self.subTest(theme=theme):
                self.window.set_theme(theme)
                self.assertIn('stroke="#FFFFFF" stroke-width="2.4"', (assets / asset).read_text(encoding='utf-8'))
                row = render(lambda painter: delegate._paint_check(painter, box, 'a', {'a'}, palette(theme)))
                keys = [project['_key'] for project in self.window.project_proxy.visible_projects()]
                self.assertEqual(len(keys), 2)
                self.window.project_model.checked = {keys[0]}
                partial = render(lambda painter: header.paintSection(painter, box, 0))
                self.window.project_model.checked = set(keys)
                full = render(lambda painter: header.paintSection(painter, box, 0))

                for image in (row, partial, full):
                    pixels = {image.pixelColor(x, y).name() for x in range(10, 21) for y in range(10, 21)}
                    self.assertIn('#ffffff', pixels)
                    self.assertIn(fill.lower(), pixels)
                    self.assertNotIn('#05222a', pixels)
                self.assertNotEqual(partial, full)

    def test_chips_combine_with_search_and_environment_without_losing_checks(self):
        w = self.window
        folder = 'C:/Fixture/Area'
        file = 'C:/Fixture/Area/Nested/Panel.ap17'
        self.load([
            dict(id='classic', family='CLASSIC', path=folder + '/Panel.s7p', ready=True),
            dict(id='ready', family='TIA', path=folder + '/Panel.ap17', ready=True, raw_complete=True,
                 components=[dict(name='CPU')]),
            dict(id='blocked', family='TIA', path=file, source_path=file.upper(), ready=False),
            dict(id='partial', family='TIA', path=folder + '/Station.ap17', readiness_code='PARTIAL', raw_count=1),
            dict(id='missing', family='TIA', path=folder + '/Missing.ap17', ready=False,
                 source_state='Не найден'),
            dict(id='other', family='TIA', path='C:/Fixture/Area2/Station.ap17', ready=None),
        ], [folder, file], [{'project_id': 'ready'}])
        filters = {chip.property('filterKey'): chip for chip in w.project_readiness_group.buttons()}
        source_chips = {chip.toolTip(): chip for chip in w.source_picker.source_chips.values()}
        self.assertTrue(filters['Все'].isChecked())
        w.project_table.set_expanded(self.index_for('ready', 1), True)
        self.assertEqual(w.project_proxy.rowCount(), 7)
        w.toggle_all_projects(0)
        checks = w.project_model.checked.copy()
        self.assertEqual(len(checks), 6)

        # A removal-menu selection changes the removal target and leaves the view alone.
        menu_row = w.source_picker.menu.actions()[1].defaultWidget()
        menu_row.findChild(QPushButton, 'sourceMenuItem').click()
        self.assertEqual(w.source_picker.current_path(), file)
        self.assertEqual(w.project_proxy.rowCount(), 7)
        self.assertIn(folder, w.source_picker.choice.toolTip())
        self.assertIn(file, w.source_picker.choice.toolTip())

        for label, expected in (
            ('Готовы', {'classic', 'ready'}),
            ('Не готовы', {'blocked', 'partial', 'missing', 'other'}),
            ('Без RAW', {'classic', 'blocked', 'missing', 'other'}),
            ('Все', {'classic', 'ready', 'blocked', 'partial', 'missing', 'other'}),
        ):
            filters[label].click()
            self.assertEqual(set(self.visible()), expected)
            self.assertEqual(w.project_proxy.rowCount(), len(expected) + ('ready' in expected))
            self.assertEqual(w.project_model.checked, checks)

        source_chips[folder].click()
        self.assertEqual(set(self.visible()), {'classic', 'ready', 'partial', 'missing'})
        self.assertEqual(w.source_picker.current_path(), file)
        filters['Готовы'].click()
        w.project_search.setText('panel')
        self.assertEqual(set(self.visible()), {'classic', 'ready'})
        self.assertEqual(w.project_model.checked, checks)
        w.environment_filter.setCurrentText('TIA')
        self.assertEqual(self.visible(), ['ready'])
        self.assertEqual(w.project_proxy.rowCount(), 2)
        self.assertEqual(len(w.project_model.checked), 5)
        w.toggle_all_projects(0)
        self.assertEqual({row['id'] for row in w.selected_projects()}, {'blocked', 'partial', 'missing', 'other'})
        self.assertTrue(w.project_model.expanded)
        w.toggle_all_projects(0)

        filters['Все'].click()
        source_chips[file].click()
        self.assertEqual(self.visible(), ['blocked'])
        source_chips[file].click()
        self.assertEqual(set(self.visible()), {'blocked', 'ready'})
        source_chips[file].click()
        w.source_picker.all_sources_chip.click()
        self.assertEqual(set(self.visible()), {'blocked', 'ready'})
        source_chips[file].click()
        w.browser_config['sources'] = [folder]
        w.update_path_controls()
        self.assertEqual(set(self.visible()), {'blocked', 'ready'})

    def test_chip_counts_follow_scope_and_count_only_parent_projects(self):
        w = self.window
        folder = 'C:/Fixture/Area'
        other = 'C:/Fixture/Other'
        self.load([
            dict(id='ready', family='TIA', path=folder + '/Panel.ap17', ready=True, raw_count=1,
                 components=[dict(name='CPU')]),
            dict(id='classic', family='CLASSIC', path=folder + '/Panel.s7p', ready=True),
            dict(id='blocked', family='TIA', path=other + '/Panel.ap17', ready=False),
        ], [folder, other])
        filters = {chip.property('filterKey'): chip for chip in w.project_readiness_group.buttons()}

        def check_counts(all_, ready, unavailable, without_raw):
            self.assertEqual({key: chip.text() for key, chip in filters.items()}, {
                'Все': f'Все ({all_})', 'Готовы': f'Готовы ({ready})',
                'Не готовы': f'Не готовы ({unavailable})', 'Без RAW': f'Без RAW ({without_raw})',
            })

        w.project_table.set_expanded(self.index_for('ready', 1), True)
        check_counts(3, 2, 1, 2)
        filters['Готовы'].click()
        check_counts(3, 2, 1, 2)
        w.source_picker.source_chips[folder].click()
        check_counts(2, 2, 0, 1)
        w.environment_filter.setCurrentText('TIA')
        w.project_search.setText(r'Fixture\Area')
        self.assertEqual(self.visible(), ['ready'])
        check_counts(1, 1, 0, 0)
        w.project_search.setText('other')
        check_counts(0, 0, 0, 0)
        w.source_picker.all_sources_chip.click()
        check_counts(1, 0, 1, 1)
        filters['Не готовы'].click()
        self.assertEqual(self.visible(), ['blocked'])

    def paint_cell(self, id_, column, state=QStyle.StateFlag.State_None):
        """Render a cell with the real project's delegate and view geometry."""
        table = self.window.project_table
        option = QStyleOptionViewItem()
        table.initViewItemOption(option)
        option.state |= state
        option.rect = QRect(0, 0, table.columnWidth(column), 46)
        image = QImage(option.rect.size(), QImage.Format.Format_RGB32)
        image.fill(QColor('magenta'))
        painter = QPainter(image)
        try:
            table.itemDelegate().paint(painter, option, self.index_for(id_, column))
        finally:
            painter.end()
        return image

    def test_status_pills_and_second_lines_paint_in_both_themes(self):
        rows = [
            dict(id='ready', ready=True, raw_count=1, raw_complete=True, export_date='2026-01-01'),
            dict(id='partial', readiness_code='PARTIAL', raw_count=1, export_date='2026-01-02'),
            dict(id='blocked', ready=False, issues='Не выбрана папка выгрузки'),
            dict(id='missing', ready=False, source_state='Не найден'),
            dict(id='unknown'),
        ]
        self.load([dict(row, family='TIA', path=f"C:/Fixture/{row['id']}.ap17") for row in rows])
        for theme in ('dark', 'light'):
            self.window.set_theme(theme)
            for id_, readiness, raw in (
                ('ready', 'ready', 'ready'), ('partial', 'partial', 'partial'),
                ('blocked', 'error', 'neutral'), ('missing', 'error', 'neutral'),
                ('unknown', 'neutral', 'neutral'),
            ):
                for column, tone in ((2, readiness), (4, raw)):
                    with self.subTest(theme=theme, project=id_, column=column):
                        image = self.paint_cell(id_, column)
                        fill = QColor(status_pill_tokens(tone, theme)['bg'])
                        pill_rows = [y for y in range(image.height())
                                     if sum(image.pixelColor(x, y) == fill for x in range(10, 52)) > 10]
                        if column == 4 and tone == 'neutral':
                            self.assertFalse(pill_rows)
                            muted = QColor(palette(theme)['secondary'])
                            self.assertTrue(any(image.pixelColor(x, y) == muted
                                                for y in range(13, 33) for x in range(8, 70)))
                            continue
                        self.assertTrue(pill_rows)
                        if (id_, column) in {('ready', 4), ('partial', 4), ('blocked', 2)}:
                            self.assertLess(max(pill_rows), image.height() // 2 + 3)
                            self.assertGreater(len({image.pixel(x, y)
                                                    for y in range(max(pill_rows) + 2, 43)
                                                    for x in range(10, 100)}), 2)

    def test_project_path_and_uniform_row_background_paint_in_both_themes(self):
        self.load([dict(id='tia', family='TIA', path='C:/Fixture/Nested/Panel.ap17',
                        ready=False, components=[dict(name='CPU')])])
        for theme in ('dark', 'light'):
            self.window.set_theme(theme)
            colors = palette(theme)
            for state, token in ((QStyle.StateFlag.State_None, 'panel'),
                                 (QStyle.StateFlag.State_Selected, 'selected')):
                with self.subTest(theme=theme, state=state):
                    for column in range(5):
                        self.assertEqual(self.paint_cell('tia', column, state).pixelColor(1, 6),
                                         QColor(colors[token]))
            image = self.paint_cell('tia', 1)
            self.assertTrue(any(image.pixelColor(x, y) == QColor(colors['secondary'])
                                for y in range(25, 42) for x in range(15, image.width() - 3)))

    def test_hover_highlights_the_whole_row_in_the_live_table(self):
        self.load([
            dict(id='tia', family='TIA', path='C:/Fixture/Panel.ap17', ready=False),
            dict(id='selected', family='TIA', path='C:/Fixture/Fixture.ap17', ready=True),
        ])
        table = self.window.project_table
        self.select('selected')
        viewport = table.viewport()
        cells = [table.visualRect(self.index_for('tia', column)) for column in range(5)]
        for theme in ('dark', 'light'):
            self.window.set_theme(theme)
            for point, token in ((cells[2].center(), 'hover'), (QPoint(2, viewport.height() - 4), 'panel')):
                with self.subTest(theme=theme, state=token):
                    event = QMouseEvent(QEvent.Type.MouseMove, QPointF(point),
                                        QPointF(viewport.mapToGlobal(point)), Qt.MouseButton.NoButton,
                                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
                    self.app.sendEvent(viewport, event)
                    self.app.processEvents()
                    image = viewport.grab().toImage()
                    for cell in cells:
                        self.assertEqual(image.pixelColor(cell.x() + 1, cell.y() + 6), QColor(palette(theme)[token]))

    def test_inspector_context_buttons_and_collapse(self):
        w = self.window
        missing_output = 'Не выбрана папка выгрузки'
        tia_issue = 'В текущем сеансе Windows нет допуска Siemens TIA Openness'
        self.load([
            dict(id='classic', family='CLASSIC', path='C:/Fixture/Panel.s7p', ready=False,
                 issues=missing_output + '\nНет в списке COM\nПроверьте среду Classic'),
            dict(id='tia', family='TIA', version='17', path='C:/Fixture/Panel.ap17', ready=False,
                 issues=missing_output + '\n' + tia_issue),
        ])
        self.assertIsInstance(getattr(w, 'projects_splitter', None), QSplitter)
        inspector = w.project_inspector
        self.assertFalse(inspector.isVisible())
        w.project_inspector_toggle.click()
        self.assertTrue(inspector.isVisible())
        self.assertIn('2 проекта', inspector.details_text())
        self.assertEqual(len(inspector.findChildren(QFrame, 'projectInspectorBlockerCard')), 4)
        self.assertTrue(inspector.output_button.isVisible())
        self.assertTrue(inspector.com_button.isVisible())
        self.assertTrue(inspector.classic_button.isVisible())
        self.assertTrue(inspector.tia_button.isVisible())

        self.select('classic')
        self.assertIn('C:/Fixture/Panel.s7p', inspector.details_text())
        self.assertIn('Simatic Manager', inspector.details_text())
        self.assertEqual(inspector.output_button.objectName(), 'primaryButton')
        self.assertNotEqual(inspector.settings_button.objectName(), 'primaryButton')
        self.assertFalse(inspector.tia_button.isVisible())
        with patch.object(w, 'choose_output_directory') as output, \
             patch.object(w, 'refresh_classic_catalog') as com, \
             patch.object(w, 'classic_readiness') as classic:
            inspector.output_button.click()
            inspector.com_button.click()
            inspector.classic_button.click()
            output.assert_called_once_with()
            com.assert_called_once_with()
            classic.assert_called_once_with()

        self.select('tia')
        self.assertIn('TIA Portal V17', inspector.details_text())
        self.assertIn(tia_issue, inspector.details_text())
        self.assertFalse(inspector.com_button.isVisible())
        with patch.object(w, 'check_tia') as tia:
            inspector.tia_button.click()
            tia.assert_called_once_with()
        inspector.close_button.click()
        self.assertFalse(inspector.isVisible())
        self.assertFalse(w.project_inspector_toggle.isChecked())
        w.project_inspector_toggle.click()
        self.assertTrue(inspector.isVisible())
        inspector.settings_button.click()
        self.assertEqual(w.pages.currentIndex(), 7)

    def test_ready_project_has_its_own_title_status_and_components(self):
        w = self.window
        self.load([dict(id='ready', family='TIA', version='17', path='C:/Fixture/Panel.ap17',
                        ready=True, components=[dict(name='CPU'), dict(name='HMI')])])
        w.project_inspector_toggle.click()
        self.select('ready')
        inspector = w.project_inspector
        pill = inspector.findChild(QLabel, 'statusPill')
        self.assertEqual(inspector.findChild(QLabel, 'projectInspectorTitle').text(), 'Panel.ap17')
        self.assertTrue(pill.isVisible())
        self.assertEqual(pill.text(), 'Готов')
        self.assertEqual(pill.property('tone'), 'ready')
        self.assertIsNone(inspector.findChild(QFrame, 'projectInspectorBlockerCard'))
        for text in ('Panel.ap17', 'Проект готов к добавлению в очередь', 'Компоненты (2)', 'CPU', 'HMI'):
            self.assertIn(text, inspector.details_text())
        self.assertTrue(inspector.settings_button.isVisible())
        self.assertTrue(all(action.isHidden() for action in (inspector.output_button, inspector.com_button,
                                                            inspector.classic_button, inspector.tia_button)))

    def test_classic_mode_keeps_action_positions(self):
        w = self.window
        self.load([
            dict(id='classic', family='CLASSIC', path='C:/Fixture/PLC.s7p', ready=True,
                 metadata={'classic_route': 'LEGACY_ORIGINAL'}),
            dict(id='tia', family='TIA', path='C:/Fixture/PLC.ap17', ready=True),
        ])
        self.assertTrue(w.classic_mode.isVisible())
        self.assertFalse(w.classic_mode.isEnabled())
        self.assertIn('Simatic Manager', w.classic_mode.toolTip())
        baseline = (w.classic_mode.geometry(), w.export_selected_button.geometry(),
                    w.clear_project_selection_button.geometry())
        for id_, enabled in (('tia', False), ('classic', True)):
            self.assertTrue(w.project_proxy.setData(self.index_for(id_, 0), Qt.CheckState.Checked,
                                                   Qt.ItemDataRole.CheckStateRole))
            self.app.processEvents()
            self.assertTrue(w.classic_mode.isVisible())
            self.assertEqual(w.classic_mode.isEnabled(), enabled)
            self.assertEqual((w.classic_mode.geometry(), w.export_selected_button.geometry(),
                              w.clear_project_selection_button.geometry()), baseline)

    def test_splitter_and_five_long_source_chips_fit_at_both_sizes_and_themes(self):
        w = self.window
        sources = [f'C:/Fixture/Synthetic source with a long folder name {i}' for i in range(5)]
        path = sources[0] + '/' + 'FolderName' * 26 + '/Panel.ap17'
        self.load([dict(id='tia', family='TIA', path=path,
                        ready=False, issues='Не выбрана папка выгрузки\n' + 'LongPath' * 40)],
                  sources)
        for theme in ('dark', 'light'):
            w.set_theme(theme)
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, width=width):
                    w.resize(width, height)
                    self.app.processEvents()
                    self.assertEqual((w.width(), w.height()), (width, height))
                    self.assertIsInstance(w.source_controls.layout(), QHBoxLayout)
                    self.assertLessEqual(w.projects_splitter.y() - w.source_controls.y(), 92)
                    self.assertIn(w.project_search.height(), range(32, 35))
                    self.assertIn(w.environment_filter.height(), range(32, 35))
                    for controls in (
                        (w.source_icon, w.source_picker, w.add_source_button, w.projects_refresh_button,
                         w.projects_classic_catalog_button),
                        (w.project_search, *w.project_readiness_group.buttons(), w.environment_filter,
                         w.project_inspector_toggle),
                    ):
                        centers = [widget.mapTo(w, widget.rect().center()).y() for widget in controls]
                        self.assertLessEqual(max(centers) - min(centers), 1)
                        bounds = [QRect(widget.mapTo(w, widget.rect().topLeft()), widget.size())
                                  for widget in controls]
                        self.assertTrue(all(left.right() < right.left() for left, right in zip(bounds, bounds[1:])))
                    closed_width = w.project_table.width()
                    w.project_inspector_toggle.click()
                    self.select('tia')
                    self.app.processEvents()
                    inspector = w.project_inspector
                    splitter = w.projects_splitter
                    self.assertGreater(splitter.sizes()[1], 0)
                    self.assertLess(w.project_stack.geometry().right(), inspector.geometry().left())
                    self.assertGreaterEqual(splitter.handleWidth(), 6)
                    self.assertLess(w.project_table.width(), closed_width)
                    self.assertIsInstance(inspector.details, QScrollArea)
                    self.assertEqual(inspector.details.horizontalScrollBar().maximum(), 0)
                    path_card = inspector.findChild(QFrame, 'projectInspectorPathCard')
                    self.assertTrue(path_card.isVisible())
                    self.assertTrue(inspector.findChild(QFrame, 'projectInspectorBlockerCard').isVisible())
                    pill = inspector.findChild(QLabel, 'statusPill')
                    self.assertTrue(pill.isVisible())
                    self.assertEqual(pill.text(), 'Не готов')
                    path_label = next(label for label in path_card.findChildren(QLabel) if label.text() == path)
                    self.assertTrue(path_label.wordWrap())
                    self.assertTrue(path_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
                    self.assertEqual(len(w.source_picker.source_chips), 5)
                    picker = w.source_picker
                    self.assertEqual(len({chip.text() for chip in picker.source_chips.values()}), 5)
                    source_buttons = (picker.all_sources_chip, *picker.source_chips.values(),
                                      picker.choice, picker.remove_button)
                    self.assertTrue(all(picker.rect().contains(widget.geometry()) for widget in source_buttons))
                    self.assertTrue(all(left.geometry().right() < right.x()
                                        for left, right in zip(source_buttons, source_buttons[1:])))
                    for widget in (*source_buttons,
                                   *w.project_readiness_group.buttons(), w.environment_filter,
                                   w.project_inspector_toggle, w.projects_classic_catalog_button,
                                   inspector.settings_button, w.export_selected_button):
                        self.assertTrue(widget.isVisible())
                        self.assertTrue(w.rect().contains(widget.mapTo(w, widget.rect().topLeft())))
                        self.assertTrue(w.rect().contains(widget.mapTo(w, widget.rect().bottomRight())))
                    self.assertFalse(w.grab().isNull())
                    initial_width = splitter.sizes()[1]
                    splitter.moveSplitter(splitter.sizes()[0] - 12, 1)
                    dragged_width = splitter.sizes()[1]
                    self.assertGreater(dragged_width, initial_width)
                    w.project_inspector_toggle.click()
                    self.app.processEvents()
                    self.assertEqual(w.project_table.width(), closed_width)
                    w.project_inspector_toggle.click()
                    self.assertEqual(splitter.sizes()[1], dragged_width)
                    w.project_inspector_toggle.click()

    def test_narrow_source_chips_keep_distinct_prefixes_or_suffixes(self):
        prefix_names = [f'{name} — синтетический источник с длинным именем'
                        for name in ('Сборка', 'Конвейер', 'Панели', 'Насосы', 'Тест')]
        suffix_names = [f'Синтетический источник с длинным именем {i}' for i in range(5)]
        for names in (prefix_names, suffix_names):
            with self.subTest(first=names[0]):
                paths = ['C:/Fixture/' + name for name in names]
                self.load([], paths)
                chips = tuple(self.window.source_picker.source_chips.values())
                for chip in chips:
                    chip.resize(35, chip.height())
                self.assertEqual(len({chip.text() for chip in chips}), len(chips))
                self.assertEqual([chip.toolTip() for chip in chips], paths)


if __name__ == '__main__':
    unittest.main()
