import qt_cleanup
import os,unittest,tempfile,time
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt,QEventLoop,QTimer
from factory_desktop.ui.window import MainWindow,APP_ROOT
from factory_desktop.services import coordinator_jobs

class IntegrationGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def wait_for_tasks(self, window):
        if window.tasks.active:
            loop = QEventLoop()
            timeout = QTimer()
            timeout.setSingleShot(True)
            window.tasks.idle.connect(loop.quit)
            timeout.timeout.connect(loop.quit)
            timeout.start(10000)
            loop.exec()
            window.tasks.idle.disconnect(loop.quit)
            timeout.stop()
        self.assertFalse(window.tasks.active, window.local_log)

    def test_history_selection_never_switches_live_operator_progress(self):
        from coordinator.cli import demo_request
        from coordinator.store import JobStore
        from coordinator.managed_queue import append_requests, snapshot
        with tempfile.TemporaryDirectory() as folder, patch('coordinator.managed_queue.runner_active', return_value=True):
            workspace = Path(folder).resolve()
            previous = demo_request()
            previous['source']['path'] = 'Previous project'
            with JobStore(workspace) as store:
                store.accept(previous)
                store.transition(previous['request_id'], 'PREPARING')
                store.transition(previous['request_id'], 'FAILED', error='TIMEOUT_STEP7_RECOVERY')
            current = [demo_request(), demo_request()]
            current[1]['source']['path'] = 'Second queued project'
            append_requests(workspace, current)
            active = current[0]['request_id']
            with JobStore(workspace) as store:
                store.transition(active, 'PREPARING')
                store.transition(active, 'RUNNING', current_object='DB203')
                with store.db:
                    store.db.execute("UPDATE operator_control SET mode='running',current_job_id=?", (active,))
            w = MainWindow(workspace=workspace, auto_load=False)
            try:
                self.assertEqual([w.job_tabs.tabText(i) for i in range(w.job_tabs.count())], ['Очередь', 'История'])
                w.refresh_progress()
                self.wait_for_tasks(w)
                self.assertTrue(w._progress_snapshot['managed'])
                self.assertIsNone(w._progress_snapshot['batch_id'])
                self.assertEqual(w._progress_snapshot['current']['job_id'], active)
                w.job_tabs.setCurrentIndex(1)
                self.wait_for_tasks(w)
                row = next(i for i, item in enumerate(w.job_model.rows) if item.get('job_id') == previous['request_id'])
                index = w.job_proxy.mapFromSource(w.job_model.index(row, 0))
                w.job_table.setCurrentIndex(index)
                w.job_table.clicked.emit(index)
                self.assertIsNone(w._history_job_id)
                self.assertEqual(w._progress_snapshot['current']['job_id'], active)
                self.assertFalse(w.queue_cards.isHidden())
                self.assertTrue(w.job_remove_button.isHidden())
                w.job_tabs.setCurrentIndex(0)
                self.wait_for_tasks(w)
                self.assertEqual(w._progress_snapshot['current']['job_id'], active)
                w.stop_live_button.click()
                self.wait_for_tasks(w)
                state = snapshot(workspace)
                self.assertEqual(state['control']['mode'], 'pausing')
                self.assertEqual(next(r for r in state['rows'] if r['job_id'] == active)['command'], 'pause')
                self.assertEqual(next(r for r in state['rows'] if r['job_id'] == current[1]['request_id'])['command'], '')
                with JobStore(workspace) as store:
                    self.assertEqual(store.status(previous['request_id'])['state'], 'FAILED')
                self.assertFalse(list((workspace / 'state/jobs/stop').glob('*.json')))
            finally:
                w.close()
                self.wait_for_tasks(w)

    def test_archive_classic_rows_cannot_queue_copy_export(self):
        with tempfile.TemporaryDirectory(dir=APP_ROOT/'storage') as tmp:
            with patch('factory_desktop.ui.window.APP_ROOT',Path(tmp)),patch.object(coordinator_jobs,'start_coordinator',return_value={'status':'TEST_NO_CHILD'}) as start:
                workspace=Path(tmp)/'workspace';workspace.mkdir()
                projects=[]
                for i in range(2):
                    p=workspace/f'p{i}.s7p';p.write_bytes(b'SYNTHETIC_GUI_TEST')
                    projects.append({'id':f'p{i}','name':f'Project {i}','path':str(p),'format':'STEP7','asset_uuid':'1605a869-f576-548b-8899-d3fb46396af3','identity_status':'REVIEWED','metadata':{'authoritative':True}})
                w=MainWindow(workspace=workspace,auto_load=False);w.apply_snapshot({'projects':projects,'raws':[]})
                for row in range(w.project_model.rowCount()):
                    w.project_model.setData(w.project_model.index(row, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
                w.prepare_request()
                self.wait_for_tasks(w)
                self.assertTrue(any('PROJECT_NOT_READY' in line for line in w.local_log))
                self.assertFalse(list((workspace/'state/jobs/batch_inbox').glob('*.json')))
                start.assert_not_called()
                for dlg in self.app.topLevelWidgets():
                    if dlg is not w:dlg.close()
                w.close()
                self.wait_for_tasks(w)

    def test_blocked_checked_project_keeps_add_enabled_and_explains_problem(self):
        with tempfile.TemporaryDirectory() as folder:
            w = MainWindow(workspace=Path(folder), auto_load=False)
            try:
                w.apply_snapshot({'mode': 'local', 'projects': [{
                    'id': 'blocked', 'name': 'Panel', 'path': str(Path(folder) / 'panel.ap17'),
                    'family': 'TIA', 'ready': False, 'issues': 'Не установлен TIA Portal'}], 'raws': []})
                w.project_model.setData(w.project_model.index(0, 0), Qt.CheckState.Checked,
                                        Qt.ItemDataRole.CheckStateRole)
                self.assertTrue(w.export_selected_button.isEnabled())
                messages = []
                def close_dialog(dialog):
                    messages.append(dialog.text() + '\n' + dialog.informativeText())
                    return 0
                with patch('factory_desktop.ui.window.NotReadyProjectsDialog.exec', new=close_dialog), patch.object(coordinator_jobs, 'start_coordinator') as start:
                    w.export_selected_button.click()
                self.assertEqual(len(messages), 1)
                self.assertIn('готов', messages[0].lower())
                self.assertIn('Не установлен TIA Portal', messages[0])
                start.assert_not_called()
                self.assertFalse(list((Path(folder) / 'state/jobs/batch_inbox').glob('*.json')))
                self.assertFalse(w.tasks.active)
            finally:
                w.close()

    def test_progress_uses_native_contract_counters(self):
        w=MainWindow(auto_load=False)
        w.apply_progress(([{'name':'Project','status':'RUNNING','stage':'exporting','processed':4,'successful':3,'errors':1,'total':8,'percent':50.0}],[],1234,0))
        self.assertEqual(w.job_model.rows[0].get('completed'),4)
        self.assertIn('Получено: 3',w.progress_details.text())
        self.assertIn('4 / 8',w.progress_bar.format())
        w.close()
    def test_two_bars_show_different_batch_and_project_denominators(self):
        from coordinator.progress import batch_progress
        from datetime import datetime,timezone,timedelta
        stamp=datetime.now(timezone.utc)-timedelta(seconds=65)
        rows=[{'job_id':'one','name':'Done','state':'SUCCEEDED','details':{}},
            {'job_id':'two','name':'Classic project','state':'RUNNING','details':{'phase':'CLASSIC_EXPORTING','processed':4,'total':8,'exported':3,'errors':1,'started_utc':stamp.isoformat()}},
            {'job_id':'three','name':'Waiting','state':'QUEUED','details':{}}]
        data={'name':'Synthetic batch',**batch_progress(rows)}
        w=MainWindow(auto_load=False);w.apply_progress(([],[],None,None,data))
        self.assertEqual(w.overall_progress_bar.value(),33);self.assertEqual(w.progress_bar.value(),50)
        self.assertIn('1 / 3',w.overall_progress_bar.format());self.assertIn('4 / 8',w.progress_bar.format())
        self.assertIn('Прошло: 00:01:',w.progress_details.text());w.close()
    def test_unknown_project_volume_is_busy_and_has_no_fake_percent(self):
        from coordinator.progress import batch_progress
        data={'name':'Synthetic batch',**batch_progress([{'job_id':'one','name':'Classic project','state':'RUNNING','details':{'phase':'CLASSIC_INVENTORY'}}])}
        w=MainWindow(auto_load=False);w.apply_progress(([],[],None,None,data))
        self.assertEqual((w.progress_bar.minimum(),w.progress_bar.maximum()),(0,0));w.close()
    def test_classic_phase_without_block_total_displays_observed_step(self):
        from coordinator.progress import batch_progress
        rows = [{'job_id':'one','name':'KM16','source_format':'STEP7_CLASSIC','state':'RUNNING',
                 'details':{'phase':'CLASSIC_PHASE1'}}]
        progress = {**batch_progress(rows), 'batch_id':'sample', 'rows':rows}
        progress['current']['worker_status'] = 'Шаг 3/7 · Обход программ и выгрузка AWL'
        w=MainWindow(auto_load=False)
        try:
            w.apply_progress(([],[],None,None,progress))
            self.assertEqual((w.progress_bar.minimum(),w.progress_bar.maximum()), (0,100))
            self.assertIn('Шаг 3/7', w.progress_bar.format())
            self.assertIn('Шаг 3/7', w.worker_status_label.toolTip())
            self.assertIn('Всего блоков: —', w.worker_status_label.toolTip())
            self.assertIn('До конца AWL: —', w.worker_status_label.toolTip())
            rows[0]['details'].update(phase='CLASSIC_PHASE2', processed=1, total=188,
                                      progress_unit='блоков довыгрузки')
            progress.update(batch_progress(rows))
            w.apply_progress(([],[],None,None,progress))
            self.assertEqual((w.progress_bar.value(), w.progress_bar.maximum()), (1, 188))
            self.assertIn('1 / 188 блоков довыгрузки', w.progress_bar.format())
        finally:
            w.close()

    def test_classic_updates_display_when_worker_switches_block(self):
        from coordinator.files import atomic_json
        from coordinator.progress import batch_progress
        with tempfile.TemporaryDirectory() as folder:
            attempt = Path(folder).resolve()
            atomic_json(attempt/'WORKER_STAGE.json', {'Stage':'BLOCK_GENERATE'})
            current_block = attempt/'CURRENT_BLOCK.json'
            atomic_json(current_block, {'Block':'FB42', 'Ordinal':1})
            rows = [{'job_id':'one', 'name':'KM16', 'source_format':'STEP7_CLASSIC', 'state':'RUNNING',
                     'details':{'phase':'CLASSIC_PHASE2', 'processed':0, 'total':2}}]
            progress = {**batch_progress(rows), 'batch_id':'sample', 'rows':rows}
            progress['current']['worker_block_summary'] = dict(total=490, protected=140, exported=47,
                                                               remaining=301, unavailable=2, eta_seconds=3600)
            progress['current'].update(worker_attempt=str(attempt), worker_program='PLC 1', worker_group_size=2,
                                       worker_block='FB42', worker_status='FB42')
            w=MainWindow(auto_load=False)
            try:
                w.automatic_reads = True
                w.apply_progress(([], [], None, None, progress))
                self.assertIn('FB42', w.progress_title.text())
                self.assertFalse(w.timer.isActive())
                QTest.qWait(200)
                atomic_json(current_block, {'Block':'DB100', 'Ordinal':2})
                for _ in range(75):
                    QTest.qWait(20)
                    time.sleep(.01)
                    if 'DB100' in w.worker_status_label.toolTip():
                        break
                self.assertIn('DB100', w.worker_status_label.toolTip())
                self.assertIn('Всего блоков: 490 · Защищено: 140 · Выгружено в AWL: 47 · Осталось: 301',
                              w.worker_status_label.toolTip())
                self.assertIn('Прочие без AWL: 2 · До конца AWL ≈ 01:00:00', w.worker_status_label.toolTip())
                self.assertIn('DB100', w.progress_title.text())
            finally:
                w.close()
                QTest.qWait(50)
    def test_progress_refresh_keeps_the_operator_selected_job(self):
        w=MainWindow(auto_load=False)
        rows=[{'job_id':'one','name':'A','state':'RUNNING','total':2,'completed':1},{'job_id':'two','name':'B','state':'QUEUED'}]
        w.apply_progress((rows,[],None,None));w.job_table.selectRow(1)
        self.assertEqual(w.job_proxy.record(w.job_table.currentIndex())['job_id'],'two')
        w.apply_progress(([{'job_id':'three','name':'AA','state':'QUEUED'},*rows],[],None,None))
        self.assertEqual(w.job_proxy.record(w.job_table.currentIndex())['job_id'],'two');w.close()
if __name__=='__main__':unittest.main()

