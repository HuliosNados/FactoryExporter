"""Windows/offscreen checks for visible labels, limited LAD representation, HMI tags."""
import importlib.util
import os
import unittest

HAS_QT = importlib.util.find_spec('PySide6') is not None
if HAS_QT:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication, QGraphicsTextItem
    from factory_desktop.ui.tia_visual import FlgNetEvidenceCard, HmiEvidenceCard


@unittest.skipUnless(HAS_QT, 'PySide6 required for Qt scene assertions')
class Tia05c4QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_text_above_opaque_cards_and_source_names_visible(self):
        net = {'number':1, 'title':'Test', 'wire_count':1, 'limited':False,
               'nodes':[{'uid':'21','type':'Access','name':'SP_JOG','detail':''},
                        {'uid':'24','type':'Part','name':'Contact','detail':''}],
               'links':[{'wire_uid':'30','endpoints':[{'uid':'21','pin':''},
                                                    {'uid':'24','pin':'operand'}]}]}
        panel=FlgNetEvidenceCard([net]); self.addCleanup(panel.close)
        panel.show(); self.app.processEvents()
        texts=[x for x in panel.canvas.scene().items() if isinstance(x,QGraphicsTextItem)]
        self.assertTrue(any('SP_JOG' in x.toPlainText() and x.zValue()>1 for x in texts))
        self.assertTrue(any('Contact' in x.toPlainText() and x.zValue()>1 for x in texts))
        panel.structure_toggle.setChecked(True)
        self.assertIn('Contact(SP_JOG)',panel.structure_text.toPlainText())

    def test_hmi_field_displays_saved_tag_and_caption(self):
        model={'items':[{'name':'IO1','type':'Hmi.Screen.IOField',
                         'text':'Line Speed','tag_binding':'tag.SetSpeed',
                         'translations':{},'left':0,'top':0,'width':220,'height':42}],
               'screen_width':400,'screen_height':200,'languages':[]}
        panel=HmiEvidenceCard(model); self.addCleanup(panel.close)
        panel.show(); self.app.processEvents()
        self.assertEqual(panel._item_label(model['items'][0])[0], 'tag.SetSpeed · Line Speed')
        texts=[x.toPlainText() for x in panel.canvas.scene().items() if isinstance(x,QGraphicsTextItem)]
        self.assertTrue(any('tag.SetSpeed' in text for text in texts))

    def test_hmi_multiline_caption_uses_dedicated_monospace_preview(self):
        model={'items':[{'name':'COUNTER','type':'TextField','text':'Counter',
                         'translations':{'ru-RU':'Счётчик     Поз.\nЗадание:    м\nИтог:       м'},
                         'left':0,'top':0,'width':160,'height':64}],
               'screen_width':320,'screen_height':240,'languages':['ru-RU']}
        panel=HmiEvidenceCard(model); self.addCleanup(panel.close)
        panel.show(); self.app.processEvents()
        for item in panel.canvas.scene().items():
            if isinstance(item.data(0), dict) and item.data(0).get('name') == 'COUNTER':
                item.setSelected(True); break
        self.app.processEvents()
        self.assertNotIn('\n', panel.selected_details.text())
        self.assertTrue(panel.selected_caption.isVisible())
        self.assertIn('Задание:    м', panel.selected_caption.text())
        panel.canvas.scene().clearSelection(); self.app.processEvents()
        self.assertFalse(panel.selected_caption.isVisible())


if __name__ == '__main__':unittest.main()
