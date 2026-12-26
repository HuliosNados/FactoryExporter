"""Windows/offscreen acceptance for the corrected hardware view and read indicator."""
import os,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from pathlib import Path
from PySide6.QtWidgets import QApplication,QPushButton
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.ui.raw_preview import RawPreview
from factory_desktop.ui.theme import stylesheet
from test_raw_lazy_ui import Deferred
from test_hardware_presentation import node

class UXIteration05a1(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_workspace_loader_is_large_and_cleans_up(self):
        view=RawPreview();self.addCleanup(view.close);view.resize(840,560);view.show();view.set_loading('KM5');self.app.processEvents()
        self.assertEqual(view.loading.icon.width(),72);self.assertGreater(view.loading.height(),200)
        view.show_message('KM5','Нет данных');self.assertTrue(view.loading.isHidden());self.assertFalse(view.loading._clock.isActive())
    def test_lazy_hardware_cards_drill_into_original_rack_without_duplicate_nodes(self):
        tasks=Deferred();browser=RawBrowser(Path('.'),tasks);self.addCleanup(browser.close);browser.resize(1150,750);browser.show()
        module=node('module','DI32xDC24V');rack=node('rack','UR',[module]);station=node('station','Station',[rack]);root=node('hardware','Hardware');root['lazy']={'kind':'hardware'}
        browser.set_component_loader(lambda spec:dict(children=[station],preview={'fields':[('Файл','source.json')]}))
        browser.set_catalog([dict(id='p',name='Project')],[],{'p':[root]})
        self.assertTrue(browser.select_node(root));work,done,failed,_=tasks.calls[-1];done(work());self.app.processEvents()
        buttons=[b for b in browser.preview._cards.findChildren(QPushButton) if b.text()=='Открыть ›']
        self.assertEqual(len(buttons),1);QTest.mouseClick(buttons[0],Qt.MouseButton.LeftButton);self.app.processEvents()
        self.assertTrue(browser.preview.rack_diagram.isVisible());self.assertFalse(any(n['kind'] in ('rack','module') for n in browser._nodes.values()));self.assertEqual(browser.preview.rack_diagram.selected_node,module)
        for theme in ('dark','light'):
            browser.setStyleSheet(stylesheet(theme));self.app.processEvents();face=browser.preview.rack_diagram.module_buttons[0];self.assertEqual((face.width(),face.height()),(148,216))
