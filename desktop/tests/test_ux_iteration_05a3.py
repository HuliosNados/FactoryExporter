"""Qt smoke tests for safety tint and useful module summary; run on Windows.

No Siemens, catalog or real RAW library needed. Qt offscreen avoids a desktop.
"""
import os
import unittest
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QPushButton, QApplication, QWidget, QVBoxLayout, QLabel
from factory_desktop.ui.rack_diagram import RackDiagram
from factory_desktop.ui.module_visual import module_visual
from factory_desktop.ui.theme import stylesheet, palette


def node(name, fields=()):
    return {'kind':'module','name':name,'preview':{'fields':list(fields)}}

class FailSafeRackQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_safety_appearance_and_readable_properties_both_themes(self):
        host=QWidget();self.addCleanup(host.close);layout=QVBoxLayout(host)
        diagram=RackDiagram();layout.addWidget(diagram)
        safe=node('SM 1226 F-DI 16 x 24V DC',[('Слот','4'),('Идентификатор','123')])
        normal=node('DI16xDC24V',[('Слот','5')])
        host.resize(900,760)
        for theme in ('dark','light'):
            host.theme=theme;host.setStyleSheet(stylesheet(theme))
            diagram.set_racks([{'kind':'rack','name':'UR','children':[safe,normal]}]);host.show();self.app.processEvents()
            self.assertEqual((diagram.module_buttons[0].width(),diagram.module_buttons[0].height()),(148,216))
            self.assertTrue(diagram.module_buttons[0].visual.safety)
            self.assertFalse(diagram.module_buttons[1].visual.safety)
            self.assertTrue(palette(theme)['kit_safe_bg'])
            labels=[label.text() for label in diagram.field_body.findChildren(QLabel)]
            self.assertTrue(any('Безопасность' in text for text in labels))
            self.assertTrue(any('Дискретные входы' in text for text in labels))
            technical = next(button for button in diagram.field_body.findChildren(QPushButton)
                             if button.text().startswith('Технические атрибуты STEP 7'))
            self.assertFalse(technical.isChecked())
            diagram.module_buttons[0].grab()  # actual paintEvent without pixel-color guesswork
            diagram.select_module(normal);self.app.processEvents()
            self.assertFalse(module_visual(normal).safety)
            labels=[label.text() for label in diagram.field_body.findChildren(QLabel)]
            self.assertFalse(any('F-компонент' in text for text in labels))
