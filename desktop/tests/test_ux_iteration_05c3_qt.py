"""Manual Windows Qt compatibility assertions for TIA evidence view UX05c3."""
import os
import unittest
import importlib.util
if importlib.util.find_spec('PySide6'):
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt, QPoint, QPointF
    from PySide6.QtGui import QWheelEvent
    from factory_desktop.ui.tia_visual import HmiEvidenceCard, FlgNetEvidenceCard

@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 needed')
class Tia05c3QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_both_views_have_zoom(self):
        screen={'items':[{'name':'Button1','type':'Hmi.Screen.Button','text':'中文','left':0,
                          'top':0,'width':160,'height':40,'translations':{'ru-RU':'Русский'}}],
                'languages':['ru-RU'],'screen_width':800,'screen_height':480}
        panel=HmiEvidenceCard(screen)
        self.addCleanup(panel.close)
        panel.show();self.app.processEvents()
        self.assertEqual(panel.language_choice.currentData(),'ru-RU')
        panel.canvas.set_zoom(175)
        self.assertAlmostEqual(panel.canvas.transform().m11(),1.75)
        panel.canvas.set_zoom(100)
        self.assertAlmostEqual(panel.canvas.transform().m11(),1)
        self.assertIn('Переводы ru-RU',panel._summary.text())
        self.assertEqual(panel.canvas.scene().sceneRect().width(),820)

    def test_network_focus_hides_unselected_wires(self):
        network={'number':1,'title':'Network 1', 'wire_count':2, 'limited':False,
                 'nodes':[{'uid':'1','type':'Access','name':'I0.0','detail':''},
                          {'uid':'2','type':'Part','name':'Contact','detail':''},
                          {'uid':'3','type':'Part','name':'Coil','detail':''}],
                 'links':[{'wire_uid':'10','endpoints':[{'uid':'1','pin':''},{'uid':'2','pin':'in'}]},
                          {'wire_uid':'11','endpoints':[{'uid':'2','pin':'out'},{'uid':'3','pin':'in'}]}]}
        panel=FlgNetEvidenceCard([network])
        self.addCleanup(panel.close)
        panel.show();self.app.processEvents()
        self.assertEqual(sum(item.isVisible() for _,_,item in panel._edge_items),0)
        panel._node_items['2'].setSelected(True);self.app.processEvents()
        self.assertEqual(sum(item.isVisible() for _,_,item in panel._edge_items),2)
        self.assertIn('Связанных элементов: 2',panel.selected_details.text())
        panel.show_all_button.setChecked(True)
        self.assertEqual(sum(item.isVisible() for _,_,item in panel._edge_items),2)

if __name__=='__main__': unittest.main()
