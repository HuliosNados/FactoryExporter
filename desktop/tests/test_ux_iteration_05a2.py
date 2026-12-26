"""Rack geometry regression and display-only naming on Windows/offscreen Qt.

No Siemens calls, no user library. Exercise the actual application stylesheet,
layout and scrolling *after* polish, resize and theme changes.
"""
import os, unittest
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QScrollArea
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from factory_desktop.ui.raw_browser import RawBrowser, NODE_ROLE
from factory_desktop.ui.rack_diagram import RackDiagram, ModuleButton
from factory_desktop.ui.theme import stylesheet
from test_raw_lazy_ui import Deferred
from test_hardware_presentation import node

class UXIteration05a2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def test_rack_dimensions_after_stylesheet_polish_and_theme_switch(self):
        host=QWidget();self.addCleanup(host.close);layout=QVBoxLayout(host)
        diagram=RackDiagram();layout.addWidget(diagram)
        modules=[node('module',name) for name in ('CPU 317-2 PN/DP','IM 365','DI32xDC24V','DO32xDC24V/0.5A','AI2x12Bit','CP 341-RS422/485')]
        host.theme='dark';host.setStyleSheet(stylesheet('dark'))
        diagram.set_racks([node('rack','UR',modules)]);host.resize(950,650);host.show()
        for theme in ('dark','light','dark'):
            host.theme=theme;host.setStyleSheet(stylesheet(theme));host.resize(800,500);self.app.processEvents()
            rail=diagram.rack_blocks.findChild(QScrollArea,'rackRailScroll')
            self.assertGreater(rail.horizontalScrollBar().maximum(),0)
            rail.horizontalScrollBar().setValue(0);diagram.racks.verticalScrollBar().setValue(0);self.app.processEvents()
            for face in diagram.module_buttons:
                self.assertEqual(face.size(),face.sizeHint());self.assertEqual((face.width(),face.height()),(148,216))
                self.assertEqual(face.minimumHeight(),216);self.assertEqual(face.maximumHeight(),216)
            first=diagram.module_buttons[0]
            self.assertEqual(first.visibleRegion().boundingRect().height(),216)
            self.assertEqual(first.visibleRegion().boundingRect().width(),148)
            self.assertGreaterEqual(rail.viewport().height(),first.parentWidget().height())
            self.assertGreater(diagram.properties.mapTo(diagram.body,diagram.properties.rect().topLeft()).y(),diagram.rack_blocks.height()-1)
            self.assertEqual(diagram.properties.width(),diagram.rack_blocks.width())
            rail.horizontalScrollBar().setValue(rail.horizontalScrollBar().maximum());self.app.processEvents()
            last=diagram.module_buttons[-1];self.assertEqual(last.visibleRegion().boundingRect().width(),148)
            QTest.mouseClick(last,Qt.MouseButton.LeftButton);self.app.processEvents()
            self.assertIs(diagram.selected_node,modules[-1]);self.assertEqual(diagram.module_title.text(),modules[-1]['name'])
        diagram.racks.verticalScrollBar().setValue(diagram.racks.verticalScrollBar().maximum());self.app.processEvents()
        self.assertTrue(diagram.properties.isVisible())

    def test_single_pack_opens_its_engineering_sections_directly(self):
        browser = RawBrowser(Path('.'), Deferred())
        self.addCleanup(browser.close)
        project = dict(id='p', name='MainStation_01', machine='Локальный проект')
        artifacts = {'p': [node('hardware', 'Аппаратная конфигурация')]}
        for machine in (project['machine'], 'ConveyorLine_01'):
            browser.set_catalog([dict(project, machine=machine)], [], artifacts,
                                pack_display_name='MainStation_01')
            root = browser.model.item(0)
            self.assertEqual(root.text(), 'Аппаратная конфигурация')
            self.assertEqual(browser._nodes[root.data(NODE_ROLE)]['kind'], 'hardware')
