import unittest

import qt_cleanup
from PySide6.QtWidgets import QApplication, QGraphicsView, QGraphicsScene, QGraphicsSimpleTextItem


class RawNetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_scheme_does_not_invent_unrecorded_edges_or_devices(self):
        from factory_desktop.ui.raw_network import draw_network, network_facts

        view=QGraphicsView();view.setScene(QGraphicsScene(view))
        topology={'groups':[
            {'title':'KM5', 'nodes':[
                {'id':'master','label':'CPU 317','role':'controller'},
                {'id':'pn','label':'PN-IO','role':'system','protocol':'PROFINET'},
                {'id':'slave','label':'G120','role':'device'},
                {'id':'alone','label':'CP 343-1','role':'module'},
            ], 'edges':[('master','pn'),('pn','slave'),('pn','missing')],
               'edge_kinds':['owns','membership','membership']},
            {'title':'Второй проект'},
        ]}
        result=draw_network(view,topology)
        labels={item.toolTip().removeprefix('<qt>').removesuffix('</qt>') or item.text()
                for item in view.scene().items() if isinstance(item,QGraphicsSimpleTextItem)}
        self.assertTrue({'KM5','Второй проект','PN-IO','CPU 317','G120','CP 343-1'} <= labels)
        self.assertNotIn('missing',labels)
        self.assertIn('отношений — 2',result)
        self.assertIn('не определяются',result)
        facts=network_facts(topology)
        self.assertEqual((facts['objects'],facts['relations'],facts['ownership'],facts['membership'],facts['unlinked']),
                         (4,2,1,1,1))
        view.close()
