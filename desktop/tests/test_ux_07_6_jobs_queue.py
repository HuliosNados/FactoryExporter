"""Offscreen queue progress, status painting, RAM and job inspector checks."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from PySide6.QtCore import QEventLoop, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QSplitter, QStyle, QStyleOptionButton, QWidget

from coordinator import managed_queue
from coordinator.cli import demo_request
from coordinator.store import JobStore
from factory_desktop.ui.jobs_progress import JobsProgressBar
from factory_desktop.ui.jobs_v01 import COLUMNS, JobDelegate, JobsModel, JobView, display_row
from factory_desktop.ui.tables import FilterProxy
from factory_desktop.ui.theme import palette
from factory_desktop.ui.ui_kit import paint_status_pill
from factory_desktop.ui.window import MainWindow


class JobsQueuePaintingTests(unittest.TestCase):
    """Verify theme colors in the pixels produced by the real Qt widgets."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_outcome_colors_survive_segmented_and_continuous_layouts(self):
        owner = QWidget()
        self.addCleanup(owner.close)
        bar = JobsProgressBar(9, owner)
        rows = [
            dict(job_id='ok', state='SUCCEEDED'),
            dict(job_id='partial', state='PARTIAL'),
            dict(job_id='error', state='FAILED'),
            dict(job_id='skipped', state='SUCCEEDED', queue_result='skipped'),
            dict(job_id='cancelled', state='CANCELLED'),
            dict(job_id='live', state='RUNNING', counts=dict(total=8, remaining=4)),
            dict(job_id='waiting', state='QUEUED'),
            dict(job_id='paused', state='INTERRUPTED', pending_resume=True),
        ]
        bar.set_segments(rows, 'live')
        expected = ['ready', 'partial', 'blocked', 'muted', 'secondary', 'jobs_progress_active', 'button', 'button']
        for theme in ('dark', 'light'):
            owner.theme = theme
            colors = palette(theme)
            for width, mode in ((317, 'segmented'), (80, 'continuous')):
                with self.subTest(theme=theme, mode=mode):
                    bar.resize(width, 9)
                    self.assertEqual(bar.layout_mode(), mode)
                    image = bar.grab().toImage()
                    step = 40 if mode == 'segmented' else 10
                    for column, token in enumerate(expected):
                        self.assertEqual(image.pixelColor(step * column + 2, 4), QColor(colors[token]))
                    self.assertEqual(bar.segment_fraction(5), .5)
                    self.assertEqual(bar.segment_fraction(7), 0)

    def test_status_pills_and_waiting_handle_follow_theme_and_sort(self):
        view = JobView()
        view.setItemDelegate(JobDelegate(view))
        view.verticalHeader().hide()
        view.verticalHeader().setDefaultSectionSize(46)
        states = ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED', 'QUEUED', 'CANCELLED', 'INTERRUPTED', 'SUCCEEDED')
        rows = [
            display_row(dict(
                job_id=str(position), position=position, state=state,
                pending_resume=position == 6, queue_result='skipped' if position == 7 else None,
                execution_kind='SIMULATED', details={},
            ))
            for position, state in enumerate(states)
        ]
        model = JobsModel(COLUMNS, rows, view)
        proxy = FilterProxy(view)
        proxy.setSourceModel(model)
        view.setModel(proxy)
        view.setSortingEnabled(True)
        view.setColumnWidth(0, 62)
        view.setColumnWidth(2, 145)
        view.resize(600, 450)
        view.show()
        self.addCleanup(view.close)
        for theme in ('dark', 'light'):
            view.theme = theme
            colors = palette(theme)
            view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
            self.app.processEvents()
            with patch('factory_desktop.ui.jobs_v01.paint_status_pill', wraps=paint_status_pill) as paint_pill:
                image = view.viewport().grab().toImage()
            self.assertEqual({call.args[2] for call in paint_pill.call_args_list}, {
                '• Выполняется', '• Успешно', '• Частично', '• Ошибка',
                '• Ожидает', '• Остановлен', '• Приостановлен', '• Пропущен',
            })
            for position, tone in enumerate(('running', 'ready', 'partial', 'error', 'neutral', 'neutral', 'partial', 'neutral')):
                status = view.visualRect(proxy.index(position, 2))
                background = QColor(colors[f'pill_{tone}_bg'])
                # Sample the pill region because the exact text pixels vary by font.
                coverage = sum(image.pixelColor(x, y) == background
                               for x in range(status.x() + 10, status.x() + 70)
                               for y in range(status.y() + 4, status.y() + 24))
                self.assertGreater(coverage, 150, (theme, position, tone))
            self.assertTrue(view.order_editable())
            view.sortByColumn(0, Qt.SortOrder.DescendingOrder)
            self.assertFalse(view.order_editable())
            self.app.processEvents()
            sorted_image = view.viewport().grab().toImage()
            for position in range(len(rows)):
                a = view.visualRect(proxy.index(position, 0))
                b = view.visualRect(proxy.index(len(rows) - 1 - position, 0))
                before = image.copy(QRect(a.x() + 4, a.y() + 14, 21, 18))
                after = sorted_image.copy(QRect(b.x() + 4, b.y() + 14, 21, 18))
                self.assertEqual(before != after, position == 4)


class JobsQueueInspectorTests(unittest.TestCase):
    """Exercise queue selection and detail actions with a synthetic workspace."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)
        self.window = MainWindow(self.workspace, auto_load=False)
        self.addCleanup(self.close_window)
        self.window.set_animations(False)
        self.window.resize(980, 680)
        self.window.show_page(3)
        self.window.show()
        self.app.processEvents()

    def close_window(self):
        """Close the window after its outstanding test reads release the workspace."""
        self.window.close()
        self.wait_until(lambda: not self.window.tasks.active)

    def wait_until(self, condition):
        """Pump Qt events until an offscreen UI read completes."""
        if condition():
            return
        loop = QEventLoop()
        poll = QTimer()
        poll.setInterval(20)
        poll.timeout.connect(lambda: loop.quit() if condition() else None)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        poll.start()
        timeout.start(10000)
        loop.exec()
        poll.stop()
        timeout.stop()
        self.assertTrue(condition(), (self.window.job_proxy.rowCount(), self.window.local_log))

    def populate_queue(self):
        """Create a failed historical attempt and a second waiting project."""
        failed, waiting = demo_request(), demo_request()
        failed['source']['path'] = 'Synthetic inspection.ap17'
        waiting['source']['path'] = 'Synthetic waiting.ap17'
        self.assertEqual(len(managed_queue.append_requests(self.workspace, [failed, waiting])), 2)
        with JobStore(self.workspace) as store:
            store.transition(failed['request_id'], 'PREPARING', started_utc='2026-01-01T10:00:00Z')
            store.transition(failed['request_id'], 'FAILED', finished_utc='2026-01-01T10:00:06Z')
        self.window.refresh_progress()
        self.wait_until(lambda: self.window.job_proxy.rowCount() == 2)
        return failed['request_id'], waiting['request_id']

    def test_ram_reads_are_periodic_and_tones_follow_available_memory(self):
        w = self.window
        self.assertTrue(hasattr(w, 'jobs_ram_badge'))
        self.assertTrue(w.jobs_ram_timer.isActive())
        gib = 1024 ** 3
        cases = ((4 * gib, 'ready'), (1280 * 1024 ** 2, 'partial'), (gib // 2, 'error'), (None, 'neutral'))
        for available, tone in cases:
            reading = (available, 16 * gib) if available is not None else None
            with self.subTest(tone=tone), patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=reading) as read:
                w.jobs_ram_timer.timeout.emit()
                w.queue_cards.grab()
                w.queue_cards.grab()
                self.assertEqual(read.call_count, 1)
                self.assertEqual(w.jobs_ram_badge.property('tone'), tone)
                self.assertIn('ОЗУ', w.jobs_ram_badge.text())
        self.assertIn('—', w.jobs_ram_badge.text())

    def test_inspector_selects_collapses_and_opens_the_nonmodal_dialog(self):
        from factory_desktop.ui import job_details

        w = self.window
        self.assertTrue(hasattr(w, 'job_inspector'))
        self.assertIsInstance(w.jobs_splitter, QSplitter)
        self.assertEqual(w.jobs_splitter.orientation(), Qt.Orientation.Vertical)
        self.assertIs(w.jobs_splitter.widget(0), w.job_table)
        self.assertIsInstance(w.job_inspector, job_details.JobDetailsPanel)
        self.assertFalse(w.job_inspector.isVisible())
        failed, waiting = self.populate_queue()
        w.job_table.selectRow(0)
        self.wait_until(lambda: (w.job_inspector.detail or {}).get('job_id') == failed)
        self.assertEqual(w.job_inspector.detail['duration'], 6)
        self.assertTrue(w.job_inspector.problem_labels[0].isVisible())
        self.assertFalse(w.job_inspector.output_button.isEnabled())
        self.assertTrue(w.job_inspector.technical_button.isVisible())

        w.job_inspector_toggle.click()
        self.assertFalse(w.job_inspector.isVisible())
        w.job_table.selectRow(1)
        self.wait_until(lambda: (w.job_inspector.detail or {}).get('job_id') == waiting)
        self.assertFalse(w.job_inspector.isVisible())
        w.job_inspector_toggle.click()
        self.assertTrue(w.job_inspector.isVisible())
        self.app.processEvents()
        waiting_rect = w.job_table.visualRect(w.job_proxy.index(1, 0))
        self.assertTrue(w.job_table.viewport().rect().contains(waiting_rect))

        w.job_tabs.setCurrentIndex(1)
        self.wait_until(lambda: w.job_proxy.rowCount() == 1)
        w.job_table.selectRow(0)
        self.wait_until(lambda: (w.job_inspector.detail or {}).get('job_id') == failed)
        index = w.job_proxy.index(0, 1)
        point = w.job_table.visualRect(index).center()
        QTest.mouseClick(w.job_table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseDClick(w.job_table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.wait_until(lambda: bool(w._detail_dialogs))
        dialog = w._detail_dialogs[0]
        self.assertIsInstance(dialog, job_details.JobDetailsDialog)
        self.assertFalse(dialog.isModal())
        self.assertEqual(dialog.detail['job_id'], failed)
        dialog.close()
        w.job_table.clearSelection()
        self.wait_until(lambda: not w.job_inspector.isVisible())

    def test_ram_badge_and_column_headers_fit_during_and_after_export(self):
        """Check the header allocation before and after the detail label disappears."""
        w = self.window
        # Windows offscreen can fall back to synthetic glyph widths with no fonts.
        has_fonts = bool(QFontDatabase.families())
        _, active = self.populate_queue()
        managed_queue.start(self.workspace)
        with JobStore(self.workspace) as store:
            store.transition(active, 'PREPARING')
            store.transition(active, 'RUNNING', total=4, processed=2)
            with store.db:
                store.db.execute('UPDATE operator_control SET current_job_id=?', (active,))

        for mode in ('running', 'paused', 'idle'):
            if mode != 'running':
                with JobStore(self.workspace) as store:
                    if mode == 'paused':
                        store.transition(active, 'FAILED', finished_utc='2026-01-01T10:01:00Z')
                    with store.db:
                        store.db.execute(
                            'UPDATE operator_control SET mode=?, current_job_id=NULL, '
                            'started_utc=?, finished_utc=?',
                            (mode, '2026-01-01T10:00:00Z',
                             '2026-01-01T10:01:00Z' if mode == 'idle' else None),
                        )
            with patch('coordinator.managed_queue.runner_active', return_value=True):
                w.refresh_progress()
                self.wait_until(lambda: not w.tasks.active)
            self.assertEqual(w._operator_snapshot['control']['mode'], mode)
            self.assertEqual(w.queue_completion_panel.isVisible(), mode == 'idle')
            self.assertEqual(w.overall_progress_details.isVisible(), mode != 'idle')
            self.assertEqual(w.job_tabs.tabText(0), 'Очередь (2)')
            self.assertEqual(w.job_tabs.tabText(1), 'История (1)' if mode == 'running' else 'История (2)')
            for theme in ('dark', 'light'):
                w.set_theme(theme)
                for width, height in ((980, 680), (1440, 900)):
                    with self.subTest(mode=mode, theme=theme, size=(width, height)):
                        w.resize(width, height)
                        self.app.processEvents()
                        self.assertEqual((w.width(), w.height()), (width, height))
                        badge = w.jobs_ram_badge
                        self.assertLessEqual(badge.width(), 150)
                        self.assertEqual(badge.width(), min(badge.sizeHint().width(), 140))
                        self.assertLessEqual(w.overall_progress_card.contentsRect().right() - badge.geometry().right(), 2)
                        for item in (w.current_object, w.progress_details, w.progress_bar):
                            self.assertEqual(item.isVisible(), mode != 'idle')
                        header = w.job_table.horizontalHeader()
                        self.assertEqual(header.model().headerData(7, Qt.Orientation.Horizontal), 'Пропущ.')
                        self.assertIn(header.sectionSize(7), range(72, 77))
                        for column in range(header.count()):
                            right = header.sectionViewportPosition(column) + header.sectionSize(column)
                            self.assertLessEqual(right, header.viewport().width())
                            if has_fonts:
                                self.assertGreaterEqual(header.sectionSize(column), header.sectionSizeHint(column),
                                                        header.model().headerData(column, Qt.Orientation.Horizontal))
                        self.assertEqual(w.job_table.horizontalScrollBar().maximum(), 0)

    def test_compact_inspector_keeps_actions_and_outcome_above_problem_cards(self):
        """Exercise the cards and the existing expansion control in the actual splitter."""
        w = self.window
        failed, _ = self.populate_queue()
        w.job_table.selectRow(0)
        self.wait_until(lambda: (w.job_inspector.detail or {}).get('job_id') == failed)
        panel = w.job_inspector
        problem = dict(object='FC42', reason='Синтетическая причина', action='Проверьте исходные данные.')
        panel.set_detail(dict(panel.detail, problems=[dict(problem, object=f'FC{i}') for i in range(41, 45)]))
        for theme in ('dark', 'light'):
            w.set_theme(theme)
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    w.resize(width, height)
                    self.app.processEvents()
                    cards = panel.problems_scroll.findChildren(QFrame, 'jobProblemCard')
                    self.assertEqual(len(cards), 4)
                    self.assertIsNotNone(panel.problems_scroll.findChild(QFrame, 'jobRecommendationCard'))
                    pill = panel.findChild(QLabel, 'statusPill')
                    self.assertIsNotNone(pill)
                    self.assertEqual(pill.property('tone'), 'error')
                    for control in (pill, panel.output_button, panel.technical_button):
                        self.assertTrue(control.isVisible())
                        self.assertLess(control.mapTo(panel, control.rect().bottomLeft()).y(),
                                        panel.problems_scroll.y())
                    self.assertEqual([label.isVisible() for label in panel.problem_labels],
                                     [True, True, True, False])
        panel.show_all_button.click()
        self.assertTrue(all(label.isVisible() for label in panel.problem_labels))
        self.assertFalse(panel.show_all_button.isVisible())

    def test_expanded_inspector_and_action_strip_fit_both_window_sizes(self):
        w = self.window
        self.assertTrue(hasattr(w, 'job_inspector'))
        _, active = self.populate_queue()
        managed_queue.start(self.workspace)
        with JobStore(self.workspace) as store:
            store.transition(active, 'PREPARING')
            store.transition(active, 'RUNNING', total=4, processed=2)
            with store.db:
                store.db.execute('UPDATE operator_control SET current_job_id=?', (active,))
        with patch('coordinator.managed_queue.runner_active', return_value=True):
            w.refresh_progress()
            self.wait_until(w.queue_pause_button.isVisible)
        w.job_table.selectRow(0)
        self.wait_until(lambda: bool(w.job_inspector.detail))
        has_fonts = bool(QFontDatabase.families())
        for theme in ('dark', 'light'):
            w.set_theme(theme)
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    w.resize(width, height)
                    self.app.processEvents()
                    self.assertEqual((w.width(), w.height()), (width, height))
                    last_bottom = 0
                    for widget in (w.queue_cards, w.job_table, w.job_inspector, w.jobs_action_strip):
                        self.assertTrue(widget.isVisible())
                        point = widget.mapTo(w.pages, QPoint())
                        self.assertGreaterEqual(point.y(), last_bottom)
                        self.assertGreaterEqual(point.x(), 0)
                        self.assertLessEqual(point.x() + widget.width(), w.pages.width())
                        last_bottom = point.y() + widget.height()
                    self.assertLessEqual(last_bottom, w.pages.height())
                    self.assertGreaterEqual(w.job_table.viewport().height(), 46)
                    self.assertEqual(w.job_table.horizontalScrollBar().maximum(), 0)
                    self.assertGreaterEqual(w.job_inspector.height(), 120)
                    self.assertTrue(w.job_inspector.output_button.isVisible())
                    self.assertTrue(w.job_inspector.technical_button.isVisible())
                    for button in (w.queue_pause_button, w.queue_skip_button, w.job_diagnostic_button,
                                   w.job_repeat_button, w.job_remove_button, w.queue_clear_button):
                        self.assertTrue(button.isVisible())
                        self.assertTrue(w.jobs_action_strip.rect().contains(button.geometry()))
                        # The Windows offscreen plugin can run with no font database.
                        if has_fonts:
                            option = QStyleOptionButton()
                            button.initStyleOption(option)
                            contents = button.style().subElementRect(
                                QStyle.SubElement.SE_PushButtonContents, option, button)
                            self.assertGreaterEqual(contents.width(), button.fontMetrics().horizontalAdvance(button.text()),
                                                    button.text())


if __name__ == '__main__':
    unittest.main()
