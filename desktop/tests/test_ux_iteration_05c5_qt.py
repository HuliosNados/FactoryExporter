"""Optional Windows/offscreen UI assertions for the conservative LAD experiment."""
import importlib.util
import os
import unittest
import xml.etree.ElementTree as ET
from factory_desktop.services.tia_visual import extract_block_networks
from tests.test_ux_iteration_05c5_topology import XML

HAS_QT = importlib.util.find_spec('PySide6') is not None
if HAS_QT:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from factory_desktop.ui.tia_visual import FlgNetEvidenceCard


@unittest.skipUnless(HAS_QT, 'PySide6 required for the Qt visual test')
class TestTia05c5Qt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_documented_linear_rung_visible_without_click(self):
        networks = extract_block_networks(ET.fromstring(XML), 'LAD')
        frame = FlgNetEvidenceCard(networks)
        self.addCleanup(frame.close)
        frame.show()
        self.app.processEvents()
        self.assertTrue(frame.linear_preview.isVisible())
        self.assertIn('StartButton', frame.linear_text.text())
        self.assertIn('MotorEnabled', frame.linear_text.text())

    def test_ambiguous_links_do_not_display_false_ladder(self):
        xml=XML.replace('<Powerrail/><NameCon UId="23" Name="in"/>','<OpenCon/>')
        networks = extract_block_networks(ET.fromstring(xml), 'LAD')
        frame = FlgNetEvidenceCard(networks)
        self.addCleanup(frame.close)
        frame.show()
        self.app.processEvents()
        self.assertFalse(frame.linear_preview.isVisible())

if __name__=='__main__':unittest.main()
