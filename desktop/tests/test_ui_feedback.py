import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import qt_cleanup
from PySide6.QtCore import Qt, QAbstractAnimation
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from factory_desktop.ui.window import MainWindow


class UiFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_manual_status_refresh_remains_available_with_auto_refresh_off(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        window = MainWindow(workspace=Path(workspace.name), auto_load=False)
        self.addCleanup(window.close)
        window.auto_progress.setChecked(False)
        window.nav.setCurrentRow(1)
        self.assertEqual(window.refresh_button.text(), 'Обновить ход выгрузки')
        with (patch.object(window, 'refresh_progress') as progress,
              patch.object(window, 'refresh') as projects,
              patch.object(window, 'load_raw_tree') as catalog):
            window.refresh_button.click()
            progress.assert_called_once_with()
            catalog.assert_not_called()
            window.nav.setCurrentRow(2)
            self.assertEqual(window.refresh_button.text(), 'Обновить данные')
            catalog.reset_mock()
            window.refresh_button.click()
            catalog.assert_called_once_with(force=True)
            progress.assert_called_once_with()
            projects.assert_not_called()

    def test_button_press_feedback_ends_and_preserves_action(self):
        from factory_desktop.ui.motion import MotionButton

        button = MotionButton('Действие')
        self.addCleanup(button.close)
        calls = []
        button.clicked.connect(lambda: calls.append(True))
        button.show()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(calls, [True])
        self.assertEqual(button.motion.animation.state(), QAbstractAnimation.State.Running)
        QTest.qWait(button.motion.animation.duration() + 80)
        self.assertEqual(button.motion.animation.state(), QAbstractAnimation.State.Stopped)
