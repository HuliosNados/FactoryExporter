"""Offscreen checks for the hybrid workspace and the theme selector."""

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QToolButton

from factory_desktop.ui.theme_icons import theme_icon
from factory_desktop.ui.window import MainWindow


def _pixel(widget, x, y):
    pixmap = widget.grab()
    scale = pixmap.devicePixelRatio()
    return pixmap.toImage().pixelColor(round(x * scale), round(y * scale)).name()


class HybridThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name)
        self.window = MainWindow(self.workspace, auto_load=False)
        self.addCleanup(self.window.close)
        self.window.set_animations(False)

    def test_sidebar_and_status_render_dark_around_light_workspace(self):
        w = self.window
        w.set_theme('hybrid')
        w.resize(980, 680)
        w.show()
        w._export_status = 'Проверочный проект'
        w._export_running = True
        w._render_bottom_status()
        self.app.processEvents()
        self.assertIs(w.property('projectDark'), False)

        sidebar = w.findChild(QFrame, 'sidebar')
        selected = w.nav.buttons[w.nav.currentRow()]
        for widget, x, y, expected in (
            (sidebar, 5, 5, '#0b1b2d'),
            (w.sidebar_brand, 5, 5, '#0b1b2d'),
            (selected, selected.width() // 3, 5, '#103e47'),
            (w.statusBar(), 5, 5, '#0b1b2d'),
            (w.shell_header, 5, 5, '#f3f7fb'),
            (w.project_table.viewport(), 5, 5, '#ffffff'),
        ):
            with self.subTest(widget=widget.objectName()):
                self.assertEqual(_pixel(widget, x, y), expected)

        for widget, expected in (
            (w.nav.findChild(QLabel, 'shellGroup'), '#6d8ba3'),
            (w.nav.buttons[1], '#9bb2c6'),
            (w.nav.badges[0], '#c8d8e6'),
            (w.sidebar_footer, '#6d8ba3'),
            (w.sidebar_theme_button, '#e7f1fa'),
            (w.worker_status_label, '#9bb2c6'),
            (w.ram_status_label, '#6d8ba3'),
            (w.stop_live_button, '#e7f1fa'),
            (w.live_job_link, '#9bb2c6'),
            (w.animations_toggle, '#172c3c'),
        ):
            with self.subTest(widget=widget.objectName()):
                widget.ensurePolished()
                self.assertEqual(widget.palette().color(QPalette.ColorRole.WindowText).name(), expected)
        self.assertIn('color:#79d9be', w.worker_status_label.text())

    def test_hybrid_persists_and_restores_the_selection(self):
        self.window.set_theme('hybrid')
        settings_path = self.workspace / 'config' / 'desktop_settings.json'
        self.assertEqual(json.loads(settings_path.read_text(encoding='utf-8-sig'))['theme'], 'hybrid')
        self.window.close()

        restored = MainWindow(self.workspace, auto_load=False)
        self.addCleanup(restored.close)
        self.assertEqual(restored.theme, 'hybrid')
        self.assertEqual(restored.theme_combo.currentIndex(), 2)
        menu = restored.sidebar_theme_button.menu()
        self.assertEqual([action.data() for action in menu.actions() if action.isChecked()], ['hybrid'])

    def test_sidebar_menu_and_settings_choose_the_same_theme(self):
        w = self.window
        w.set_theme('hybrid')
        w.resize(980, 680)
        w.show()
        self.app.processEvents()
        button = w.sidebar_theme_button
        self.assertIsInstance(button, QToolButton)
        self.assertEqual(button.size(), QSize(34, 34))
        self.assertEqual(button.popupMode(), QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = button.menu()
        self.addCleanup(menu.hide)
        actions = menu.actions()
        self.assertEqual([(action.data(), action.text()) for action in actions], [
            ('light', 'Светлая'), ('dark', 'Тёмная'), ('hybrid', 'Контрастная'),
        ])
        combo = w.theme_combo
        self.assertEqual([combo.itemText(index) for index in range(combo.count())],
                         ['Тёмная', 'Светлая', 'Контрастная'])
        for action, index in zip(actions, (1, 0, 2)):
            with self.subTest(theme=action.data()):
                self.assertTrue(action.isCheckable())
                self.assertTrue(action.actionGroup().isExclusive())
                self.assertFalse(action.icon().isNull())
                QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=button.rect().center())
                self.app.processEvents()
                self.assertTrue(menu.isVisible())
                checked = action.actionGroup().checkedAction()
                checked_row = menu.actionGeometry(checked)
                selection_color = '#d8f3f0' if w.theme == 'light' else '#103e47'
                self.assertEqual(_pixel(menu, menu.width() - 16, checked_row.center().y()), selection_color)
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
                self.app.processEvents()
                self.assertEqual(w.theme, action.data())
                self.assertEqual(combo.currentIndex(), index)
                self.assertEqual([item for item in actions if item.isChecked()], [action])
                self.assertEqual(button.toolTip(), f'Тема оформления: {action.text()}')
                icon_size = QSize(20, 20)
                self.assertEqual(button.icon().pixmap(icon_size).toImage(),
                                 action.icon().pixmap(icon_size).toImage())

        combo.setCurrentIndex(1)
        self.assertEqual(w.theme, 'light')
        self.assertEqual([item for item in actions if item.isChecked()], [actions[0]])
        self.assertIs(w.property('projectDark'), False)

    def test_legacy_toggle_still_switches_dark_and_light(self):
        w = self.window
        w.set_theme('dark')
        w.toggle_theme()
        self.assertEqual(w.theme, 'light')
        self.assertEqual(w.theme_combo.currentIndex(), 1)
        w.toggle_theme()
        self.assertEqual(w.theme, 'dark')
        self.assertEqual(w.theme_combo.currentIndex(), 0)
        self.assertIs(w.property('projectDark'), True)

    def test_icons_render_distinct_shapes_at_each_screen_scale(self):
        size = QSize(20, 20)
        for current, ink in (('light', '#172c3c'), ('dark', '#e7f1fa'), ('hybrid', '#e7f1fa')):
            icons = {target: theme_icon(target, current) for target in ('light', 'dark', 'hybrid')}
            for scale, pixels in ((1.0, 20), (2.0, 40), (1.5, 30)):
                with self.subTest(current=current, scale=scale):
                    images = []
                    for target, icon in icons.items():
                        pixmap = icon.pixmap(size, scale)
                        self.assertFalse(pixmap.isNull(), target)
                        self.assertEqual(pixmap.size(), QSize(pixels, pixels), target)
                        self.assertEqual(pixmap.devicePixelRatio(), scale)
                        image = pixmap.toImage()
                        self.assertTrue(any(
                            (pixel := image.pixelColor(x, y)).alpha() == 255 and pixel.name() == ink
                            for x in range(pixels) for y in range(pixels)
                        ), target)
                        self.assertNotIn(image, images, target)
                        images.append(image)
                    combined = images[2]
                    diagonal = range(pixels // 5, pixels * 4 // 5)
                    self.assertTrue(all(combined.pixelColor(x, pixels - 1 - x).alpha() > 200 for x in diagonal))


if __name__ == '__main__':
    unittest.main()
