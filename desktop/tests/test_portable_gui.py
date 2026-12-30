import qt_cleanup
import os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import QEventLoop,QTimer,Qt
from factory_desktop.ui.window import MainWindow
from factory_desktop.services.project_browser import scan_projects,save_browser_config,load_browser_config

CAPS={'classic':{'available':True,'static_ready':True,'native_qualified':False},'tia':{'portal_available':False,'apis':{},'openness_member':False,'fixed_workspace':False}}

class PortableGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name).resolve();self.ws=self.root/'workspace';self.ws.mkdir()
        self.sources=self.root/'sources';self.sources.mkdir();self.dest=self.root/'exports'
        p=self.sources/'PLC/plc.s7p';p.parent.mkdir();p.write_bytes(b'SYNTHETIC');(p.parent/'Global').mkdir();(p.parent/'ombstx').mkdir()
        (self.sources/'panel.ap17').write_bytes(b'SYNTHETIC')
        save_browser_config(self.ws,[self.sources],self.dest)
        self.w=MainWindow(workspace=self.ws,auto_load=False)
        self.w.classic_catalog_ready(([{'Index':1,'Name':'plc','LogPath':str(p)}],{}))
    def tearDown(self):
        self.w.close()
        if self.w.tasks.active:
            loop=QEventLoop();timeout=QTimer();timeout.setSingleShot(True)
            self.w.tasks.idle.connect(loop.quit);timeout.timeout.connect(loop.quit);timeout.start(10000);loop.exec()
            self.w.tasks.idle.disconnect(loop.quit);timeout.stop()
        self.assertFalse(self.w.tasks.active,'Background task still owns source files')
        self.temp.cleanup()
    def test_environment_filter_lists_all_discovered_projects_by_default(self):
        self.w.apply_snapshot(scan_projects(self.ws,[self.sources],self.dest,capabilities=CAPS))
        self.assertEqual(self.w.environment_filter.currentText(), 'Все')
        self.assertEqual(self.w.project_proxy.rowCount(),2)
        self.w.environment_filter.setCurrentText('Simatic Manager')
        self.assertEqual(self.w.project_proxy.rowCount(),1)
        self.assertEqual(self.w.project_proxy.record(self.w.project_proxy.index(0,0))['family'],'CLASSIC')
        self.w.environment_filter.setCurrentText('TIA')
        self.assertEqual(self.w.project_proxy.rowCount(),1)
        self.assertEqual(self.w.project_proxy.record(self.w.project_proxy.index(0,0))['family'],'TIA')
        self.w.project_table.selectRow(0)
        self.assertIn('TIA Portal',self.w.project_diagnostics.toPlainText())
        self.assertFalse(self.w.export_selected_button.isEnabled())

    def test_environment_filter_offers_exact_approved_choices(self):
        (self.sources/'panel.ap18').write_bytes(b'SYNTHETIC')
        self.w.apply_snapshot(scan_projects(self.ws,[self.sources],self.dest,capabilities=CAPS))
        control = self.w.environment_filter
        self.assertEqual([control.itemText(i) for i in range(control.count())],
                         ['Все', 'Simatic Manager', 'WinCC', 'STARTER', 'TIA'])
        control.setCurrentText('TIA')
        self.assertEqual(self.w.project_proxy.rowCount(), 2)
        self.w.project_search.setText('panel.ap18')
        self.assertEqual(self.w.project_proxy.rowCount(), 1)
        self.w.project_search.clear()
        control.setCurrentText('Simatic Manager')
        self.assertEqual(self.w.project_proxy.rowCount(), 1)

    def test_reopen_uses_full_saved_com_snapshot_without_launching_com(self):
        from coordinator.settings import set_classic_engine
        from factory_desktop.services.classic_catalog import load_catalog, saved_catalog
        set_classic_engine(self.ws, 'com_legacy')
        rows = [
            {'Index': 1, 'Name': 'plc', 'LogPath': str(self.sources/'PLC/plc.s7p')},
            {'Index': 2, 'Name': 'Outside', 'LogPath': str(self.root/'outside.s7p')},
        ]
        with patch('coordinator.classic_legacy.read_catalog', return_value=rows) as read:
            _, catalog = load_catalog(self.ws, self.dest, sources=[self.sources])
            read.assert_called_once_with(self.ws)
        self.assertEqual(len(catalog['projects']), 1)
        self.assertEqual(saved_catalog(self.ws), rows)
        with patch('coordinator.classic_legacy.read_catalog', side_effect=ValueError('incomplete COM')):
            with self.assertRaisesRegex(ValueError, 'incomplete COM'):
                load_catalog(self.ws, self.dest, sources=[self.sources])
        with patch('coordinator.classic_legacy.read_catalog') as read:
            reopened = MainWindow(workspace=self.ws, auto_load=False)
            try:
                reopened.apply_snapshot({'mode': 'local', 'projects': [], 'raws': []})
                self.assertEqual(reopened.project_proxy.rowCount(), 1)
                self.assertIn('всего записей: 2', reopened.environment_status.text())
                read.assert_not_called()
            finally:
                reopened.close()
    def test_missing_source_directory_is_visible_on_projects_page(self):
        missing=self.root/'moved_directory'
        self.w.apply_snapshot(scan_projects(self.ws,[missing],self.dest,capabilities=CAPS))
        self.assertIn(str(missing),self.w.environment_status.text())
    def test_selecting_output_persists_and_cancel_does_not_change_sources(self):
        new_dest=self.root/'another_output';self.w.set_output_directory(new_dest)
        self.assertEqual(load_browser_config(self.ws)['destination'],str(new_dest))
        with patch('factory_desktop.ui.window.QFileDialog.getOpenFileNames',return_value=([],'')):
            self.w.choose_source_files()
        self.assertEqual(load_browser_config(self.ws)['sources'],[str(self.sources)])
    def test_changed_source_discards_inflight_old_snapshot_and_rescans_latest(self):
        callbacks=[]
        old=scan_projects(self.ws,[self.sources],self.dest,capabilities=CAPS)
        other=self.root/'new_sources';other.mkdir();(other/'new.ap17').write_bytes(b'NEW')
        with patch.object(self.w.tasks,'start',side_effect=lambda fn,done,failed:callbacks.append((fn,done,failed))):
            self.w.refresh();self.w.set_source_paths([other])
            callbacks[0][1](old)
            self.assertEqual(self.w.project_model.rowCount(),0)
            self.assertFalse(self.w.export_selected_button.isEnabled())
            self.assertEqual(len(callbacks),2)
            callbacks[1][1](scan_projects(self.ws,[other],self.dest,capabilities=CAPS))
        self.assertEqual([r['path'] for r in self.w.snapshot['projects'] if r.get('family')=='TIA'],[str(other/'new.ap17')])
    def test_export_pins_destination_at_click_even_if_user_changes_folder(self):
        callbacks=[];self.w.apply_snapshot(scan_projects(self.ws,[self.sources],self.dest,capabilities=CAPS))
        self.w.environment_filter.setCurrentText('Simatic Manager')
        self.w.project_table.selectRow(0)
        project=self.w.selected_project()
        # Destination capture is independent of native readiness qualification.
        project['ready'] = True
        for member in project.get('_members', ()):
            member['ready'] = True
        with patch('factory_desktop.services.coordinator_jobs.start_coordinator',return_value={'status':'TEST_NO_NATIVE'}):
            with patch.object(self.w.tasks,'start',side_effect=lambda fn,done,failed:callbacks.append((fn,done,failed))):
                self.w.queue_projects([project]);self.w.set_output_directory(self.root/'changed_output')
            callbacks[0][0]()
        from coordinator.managed_queue import snapshot
        from coordinator.store import JobStore
        rows = snapshot(self.ws)['rows']
        self.assertEqual(len(rows), 1)
        with JobStore(self.ws) as store:
            request = store.request(rows[0]['job_id'])
        self.assertFalse(list((self.ws/'state/jobs/batch_inbox').glob('*.json')))
        self.assertEqual(request['delivery']['destination'],str(self.dest))
    def test_demo_cannot_publish_inside_selected_source_tree(self):
        callbacks=[];self.w.apply_snapshot(scan_projects(self.ws,[self.sources],self.dest,capabilities=CAPS))
        target=self.sources/'output'
        with patch.object(self.w.tasks,'start',side_effect=lambda fn,done,failed:callbacks.append((fn,done,failed))):
            self.w.set_output_directory(target);self.w.queue_demo()
        with self.assertRaisesRegex(ValueError,'OVERLAP'):callbacks[-1][0]()
        self.assertFalse(target.exists())
    def test_explicit_refresh_works_without_legacy_data_or_installed_tia(self):
        self.w.refresh()
        loop=QEventLoop();timeout=QTimer();timeout.setSingleShot(True)
        self.w.tasks.idle.connect(loop.quit);timeout.timeout.connect(loop.quit);timeout.start(10000);loop.exec()
        self.w.tasks.idle.disconnect(loop.quit);timeout.stop()
        self.assertIn('projects',self.w.snapshot,'\n'.join(self.w.local_log)+str([t.is_alive() for t,_ in self.w.tasks.active]))
        self.assertEqual(len(self.w.snapshot['projects']),2)
        self.assertEqual(self.w.snapshot['mode'],'local')
        self.assertNotIn('CF1','\n'.join(self.w.local_log))
        self.assertIn(str(self.dest),self.w.output_directory_edit.text())

if __name__=='__main__':unittest.main()
