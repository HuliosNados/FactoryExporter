"""UX 05b regression: exact RAW data preserved while widgets are restyled."""
import unittest

import qt_cleanup
from PySide6.QtWidgets import QApplication, QGraphicsScene, QGraphicsView
from factory_desktop.ui.raw_preview import RawPreview
from factory_desktop.ui.raw_network import network_facts
from factory_desktop.ui.version_compare import VersionComparison


class _Immediate:
    def start(self,worker,done,failed):
        try:done(worker())
        except Exception as exc:failed(exc)


class Raw05bQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_network_toolbar_has_three_modes_and_exact_counts(self):
        view=RawPreview();self.addCleanup(view.close)
        topology={
            'nodes':[{'id':'c','label':'PLC 1','role':'controller'},
                     {'id':'n','label':'PN1','role':'system','protocol':'PROFINET'},
                     {'id':'d','label':'G120','role':'device'},
                     {'id':'u','label':'Независимый CP','role':'module'}],
            'edges':[('c','n'),('n','d'),('n','ghost')],
            'edge_kinds':['owns','membership','membership'],
        }
        view.show_node({'kind':'network','name':'Сети','preview':{'topology':topology}})
        self.assertEqual(view._network_stats.text(),'Объекты: 4 · Связи по описи: 2 · Без связей: 1')
        self.assertEqual([btn.text() for btn in view._network_tab_buttons.values()],
                         ['Шинная схема', 'Участники', 'Подсети и NetPro'])
        self.assertTrue(view._network_tab_buttons[2].isChecked())
        self.assertTrue(view.network_plus.isEnabled())
        view._network_tab_buttons[1].click()
        self.assertEqual(view.network_mode.currentText(),'Устройства')
        self.assertEqual(view._table.model().rowCount(),4)
        self.assertFalse(view.network_plus.isEnabled())
        view._network_tab_buttons[2].click()
        self.assertFalse(view._diagram.isHidden())
        self.assertTrue(view._table.isHidden())
        self.assertEqual(network_facts(topology)['unlinked'],1)

    def test_table_header_reports_only_present_rows(self):
        view=RawPreview();self.addCleanup(view.close)
        view.show_node({'kind':'table','name':'Таблица символов',
                        'preview':{'columns':['Symbol','Address','Comment'],
                                   'rows':[['Pump','M0.0','OK'],['Stop','M0.1','Off']]}})
        self.assertIn('2 строк',view.table_stats.text())
        view.table_search.setText('Pump')
        self.assertEqual(view._table.model().rowCount(),1)

    def test_compare_toolbar_and_search_do_not_change_content(self):
        before=[{'name':'FB1','owner':'C','software_id':'S','sha256':'a'},
                {'name':'DB1','owner':'C','software_id':'S','sha256':'b'}]
        after=[{'name':'FB1','owner':'C','software_id':'S','sha256':'different'},
               {'name':'DB1','owner':'C','software_id':'S','sha256':'b'}]
        dlg=VersionComparison('.',_Immediate(),before,after,True)
        self.addCleanup(dlg.close)
        self.assertEqual(dlg.tree.topLevelItemCount(),2)
        # UX 07.2 defaults to "Только отличия" when differences exist; all rows remain intact.
        self.assertEqual(sum(not dlg.tree.topLevelItem(i).isHidden() for i in range(2)),1)
        dlg.show_all_button.click()
        self.assertEqual(sum(not dlg.tree.topLevelItem(i).isHidden() for i in range(2)),2)
        dlg.search.setText('FB1')
        self.assertEqual(sum(not dlg.tree.topLevelItem(i).isHidden() for i in range(2)),1)
        dlg.search.clear()
        self.assertEqual(sum(not dlg.tree.topLevelItem(i).isHidden() for i in range(2)),2)
        self.assertEqual(dlg.highlighter is not None,True)
