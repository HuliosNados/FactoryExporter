import qt_cleanup
import os,unittest,tempfile
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from factory_desktop.ui.window import MainWindow,APP_ROOT
class VerificationObservationTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def test_result_updates_exact_raw_and_statistics(self):
    w=MainWindow(auto_load=False);w.apply_snapshot({'projects':[{'id':'p','name':'p'}],'raws':[{'id':'r','project_id':'p','name':'r','verification':'NOT_CHECKED'}]})
    w.record_verification({'status':'VERIFIED_MATCH','timestamp':'now','facts':{}},'p','r',w.snapshot_generation)
    self.assertEqual(w.raw_model.rows[0]['verification'],'VERIFIED_MATCH')
    self.assertEqual(w.snapshot['statistics']['verified_raws'],1)
    w.close()
    for _ in range(500):
        QTest.qWait(10)
        if not w.tasks.active:break
 def test_old_snapshot_result_stays_history_only(self):
    w=MainWindow(auto_load=False);snap={'projects':[{'id':'p','name':'p'}],'raws':[{'id':'r','project_id':'p','name':'r','verification':'NOT_CHECKED'}]};w.apply_snapshot(snap);generation=w.snapshot_generation
    w.apply_snapshot({'projects':[{'id':'p','name':'p'}],'raws':[{'id':'r','project_id':'p','name':'r','verification':'NOT_CHECKED'}]})
    w.record_verification({'status':'VERIFIED_MATCH','timestamp':'now','facts':{}},'p','r',generation)
    self.assertEqual(w.raw_model.rows[0]['verification'],'NOT_CHECKED')
    self.assertFalse(w.verifications[-1]['applies_to_current_snapshot'])
    w.close()
    for _ in range(500):
        QTest.qWait(10)
        if not w.tasks.active:break
 def test_file_changed_between_worker_and_callback_is_history_only(self):
    with tempfile.TemporaryDirectory(dir=APP_ROOT/'storage') as tmp:
        source=Path(tmp)/'source.zip';raw=Path(tmp)/'raw.xml';source.write_bytes(b'source');raw.write_bytes(b'raw')
        def signature(path):
            info=path.stat();return [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]
        facts={'raw_observed_signature':signature(raw),'source_observed_signature':signature(source)}
        w=MainWindow(auto_load=False);w.apply_snapshot({'projects':[{'id':'p','name':'p','path':str(source)}],'raws':[{'id':'r','project_id':'p','name':'r','path':str(raw),'verification':'NOT_CHECKED'}]})
        raw.write_bytes(b'changed RAW')
        w.record_verification({'status':'VERIFIED_MATCH','timestamp':'now','facts':facts},'p','r',w.snapshot_generation)
        self.assertFalse(w.verifications[-1]['applies_to_current_snapshot']);self.assertEqual(w.raw_model.rows[0]['verification'],'NOT_CHECKED');w.close()
if __name__=='__main__':unittest.main()
