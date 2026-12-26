import qt_cleanup
import os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.window import MainWindow


class JobsShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.w=MainWindow(Path(self.tmp.name),auto_load=False)
        self.w.set_animations(False);self.w.resize(1366,768);self.w.show();self.w.show_page(3)
    def tearDown(self):self.w.close();self.tmp.cleanup()
    def test_global_status_is_compact_and_preserves_full_detail_as_tooltip(self):
        self.w._export_status='КМ16 | /Project/Devices[0]/Items[2]\nУспешно: 125 · всего: —'
        self.w._export_running=True;self.w._render_bottom_status();self.app.processEvents()
        self.assertIn('КМ16',self.w.worker_status_label.text())
        self.assertNotIn('Items[',self.w.worker_status_label.text())
        self.assertNotIn('\n',self.w.worker_status_label.text())
        self.assertIn('Items[',self.w.worker_status_label.toolTip())
        self.assertLessEqual(self.w.statusBar().height(),40)
        self.assertFalse(self.w.worker_status_label.wordWrap())
    def test_global_indicator_is_clickable_and_stop_stays_available_outside_jobs(self):
        self.w._export_status='КМ16 | FB42';self.w._export_running=True;self.w._render_bottom_status()
        with patch.object(self.w,'jump_to_current_job') as jump:
            self.w.worker_status_label.linkActivated.emit('current')
            jump.assert_called_once()
        self.assertTrue(self.w.stop_live_button.isHidden())
        self.w.show_page(7);self.app.processEvents()
        self.assertFalse(self.w.stop_live_button.isHidden())
    def test_theme_switch_recolors_live_status_without_waiting_for_new_progress(self):
        self.w.set_theme('dark')
        self.w._export_status='КМ16 | Ожидание Siemens COM'
        self.w._export_stage='Ожидание Siemens COM';self.w._export_running=True
        self.w._render_bottom_status()
        self.w.set_theme('light')
        self.assertIn('color:#077d71',self.w.worker_status_label.text())
        self.assertIn('Ожидание Siemens COM',self.w.worker_status_label.text())
        self.w.set_theme('dark')
        self.assertIn('color:#79d9be',self.w.worker_status_label.text())


if __name__=='__main__':unittest.main()
