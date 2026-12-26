import qt_cleanup,json,tempfile,time,unittest
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from coordinator.pack_catalog import initialise
from factory_desktop.ui.window import MainWindow


class LibraryUiRestartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def drain(self,window):
        deadline=time.monotonic()+5
        while window.tasks.active and time.monotonic()<deadline:
            self.app.processEvents();time.sleep(.01)
        self.assertFalse(window.tasks.active)
    def test_system_survives_two_windows_without_sources_or_raw_mutations(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace=Path(folder)/'Workspace';workspace.mkdir();library=initialise(Path(folder)/'Библиотека')
            project=library.register_project('КМ5','TIA_PORTAL',{'fixture':'restart'})
            system=library.create_system('Линия 1',[project['project_pack_id']]);sentinel=library.root/'RAW_DO_NOT_CHANGE.bin';sentinel.write_bytes(b'original')
            config=workspace/'config/engineering_library.json';config.parent.mkdir();config.write_text(json.dumps({'root':str(library.root)}),encoding='utf-8')
            for _ in range(2):
                window=MainWindow(workspace=workspace,auto_load=False)
                try:
                    window.engineering_browser.refresh('');self.drain(window)
                    systems=window.engineering_browser.catalogue.systems
                    self.assertEqual(len(systems),1);self.assertEqual(systems[0]['system_id'],system['system_id'])
                    self.assertEqual(systems[0]['member_project_pack_ids'],[project['project_pack_id']])
                finally:window.close();self.drain(window);QTest.qWait(20)
            self.assertEqual(sentinel.read_bytes(),b'original')
    def test_missing_configured_root_does_not_create_empty_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace=Path(folder)/'Workspace';(workspace/'config').mkdir(parents=True);missing=Path(folder)/'MissingLibrary'
            config=workspace/'config/engineering_library.json';config.write_text(json.dumps({'root':str(missing)}),encoding='utf-8');before=config.read_bytes()
            window=MainWindow(workspace=workspace,auto_load=False)
            try:
                window.engineering_browser.refresh('');self.drain(window)
                self.assertFalse(missing.exists());self.assertEqual(config.read_bytes(),before)
                self.assertIn('недоступна',window.engineering_browser.notice.text())
            finally:window.close();self.drain(window);QTest.qWait(20)

if __name__=='__main__':unittest.main()
