import qt_cleanup
import os,time,threading,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from factory_desktop.ui.window import MainWindow

class LifecycleTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def test_close_does_not_block_main_event_loop(self):
    w=MainWindow(auto_load=False); w.show(); gate=threading.Event(); w.tasks.start(lambda:gate.wait(1.5),lambda result:None,lambda error:None)
    QTimer.singleShot(100,gate.set)
    started=time.monotonic();w.close();elapsed=time.monotonic()-started
    try:self.assertLess(elapsed,0.25,'Close blocked the GUI while waiting for a worker')
    finally:gate.set()
    for n in range(100):
      QTest.qWait(10)
      if not w.tasks.active:break
    self.assertFalse(w.tasks.active)
 def test_frozen_paths_stay_in_app_folder(self):
    from factory_desktop.paths import application_root
    root=Path('C:/Example/FACTORY_EXPORTER_DESKTOP')
    self.assertEqual(application_root(root/'portable'/'FactoryExporterDesktop.exe',frozen=True),root)
if __name__=='__main__':unittest.main()
