import qt_cleanup,unittest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QGraphicsSimpleTextItem
from factory_desktop.ui.raw_preview import RawPreview
from factory_desktop.ui.rack_diagram import RackDiagram
class NetworkViewsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_default_is_bus_and_unknown_device_kept(self):
        w=RawPreview();self.addCleanup(w.close)
        w.show_node({'kind':'network','name':'Network','preview':{'topology':{'nodes':[{'id':'a','label':'CPU','kind':'controller'},{'id':'b','label':'Drive','kind':'device'},{'id':'c','label':'Unknown','kind':'device'}],'edges':[('a','b')],'edge_kinds':['membership']}}})
        self.assertEqual(w.network_mode.currentText(),'Схема')
        self.assertFalse(w._diagram.isHidden())
        w.network_mode.setCurrentText('Связи');self.assertEqual(w._table.model().rowCount(),1)
        w.network_mode.setCurrentText('Устройства');self.assertEqual(w._table.model().rowCount(),3)
        w.network_mode.setCurrentText('Схема');self.assertFalse(w._diagram.isHidden());self.assertTrue(w._table.isHidden())

    def test_bus_lays_out_multiple_members_per_row(self):
        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.resize(1050, 620)
        preview.show()
        slaves = [{'id': f'drive{i}', 'label': f'Drive_{i:02}', 'role': 'device'} for i in range(10)]
        topology = {'nodes': [{'id': 'bus', 'label': 'DP-Mastersystem', 'role': 'system'}, *slaves],
                    'edges': [('bus', node['id']) for node in slaves]}
        preview.show_node({'kind': 'network', 'name': 'DP-Mastersystem', 'preview': {'topology': topology}})
        self.app.processEvents()
        tiles = [item.scenePos() for item in preview._diagram.scene().items()
                 if isinstance(item, QGraphicsSimpleTextItem) and item.text().startswith('Drive_')]
        self.assertEqual(len(tiles), 10)
        self.assertGreaterEqual(len({point.x() for point in tiles}), 3)
        self.assertLessEqual(len({point.y() for point in tiles}), 4)

    def test_rack_keeps_saved_identity_in_a_collapsed_section(self):
        rack = RackDiagram()
        self.addCleanup(rack.close)
        rack.show()
        rack.select_module({'name': 'CPU 315-2 PN/DP', 'preview': {
            'fields': [('Слот', '2'), ('ID объекта', 'fixture-id'), ('Мастер-шина', 'DP1')]}})
        labels = {label.text(): label for label in rack.findChildren(QLabel)}
        self.assertTrue(labels['DP1'].isVisible())
        self.assertFalse(labels['fixture-id'].isVisible())
        next(button for button in rack.findChildren(QPushButton)
             if button.text().startswith('Технические атрибуты STEP 7')).click()
        self.assertTrue(labels['fixture-id'].isVisible())
