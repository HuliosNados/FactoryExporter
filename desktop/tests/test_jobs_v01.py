import qt_cleanup
import os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtCore import Qt,QEventLoop,QTimer
from PySide6.QtWidgets import QApplication
from coordinator import managed_queue as q
from coordinator.cli import demo_request,adapter_for
from coordinator.store import JobStore
from factory_desktop.services.operator_jobs import read
from factory_desktop.ui.window import MainWindow
from factory_desktop.ui.jobs_v01 import display_row


class JobsV01Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.ws=Path(self.temp.name)
        self.w=MainWindow(self.ws,auto_load=False);self.w.set_animations(False);self.w.show_page(3)
    def tearDown(self):
        self.wait();self.w.set_animations(True);self.w.close();self.temp.cleanup()
    def wait(self):
        if not self.w.tasks.active:return
        loop=QEventLoop();timer=QTimer();timer.setSingleShot(True);timer.timeout.connect(loop.quit)
        self.w.tasks.idle.connect(loop.quit);timer.start(10000);loop.exec();timer.stop();self.w.tasks.idle.disconnect(loop.quit)
        self.assertFalse(self.w.tasks.active,self.w.local_log)
    def add(self,name):
        doc=demo_request(4);doc['source']['path']=name;q.append_requests(self.ws,[doc]);return doc['request_id']
    def refresh(self):self.w.refresh_progress();self.wait()
    def test_nine_columns_and_manual_start_button(self):
        self.add('КМ16');self.refresh()
        self.assertEqual(self.w.job_model.columnCount(),9)
        self.assertEqual(self.w.job_model.rows[0]['status'],'Ожидает')
        self.assertEqual(self.w.queue_start_button.text(),'Запустить очередь')
        self.assertFalse(self.w.queue_start_button.isHidden())
        self.assertFalse(self.w.job_model.rows[0].get('sealed'))
    def test_selection_and_history_do_not_switch_actual_progress(self):
        first=self.add('КМ16');self.add('КМ5');q.start(self.ws)
        with JobStore(self.ws) as store:
            store.transition(first,'PREPARING');store.transition(first,'RUNNING',completed=2,total=4,current_object='FB42')
            with store.db:store.db.execute('UPDATE operator_control SET current_job_id=?',(first,))
        self.refresh();self.w.job_table.setCurrentIndex(self.w.job_proxy.index(1,0))
        self.assertIn('КМ16',self.w.progress_title.text());self.assertIn('FB42',self.w.progress_details.text())
        self.w.job_tabs.setCurrentIndex(1);self.wait()
        self.assertIn('КМ16',self.w.worker_status_label.text())
        self.assertFalse(self.w.queue_pause_button.isHidden())
        self.w.jump_to_current_job();self.wait()
        self.assertEqual(self.w.job_tabs.currentIndex(),0)
        self.assertEqual(self.w.job_table.focus_job_id,first)
    def test_pause_button_targets_current_independently_of_selection(self):
        first=self.add('КМ16');self.add('КМ5');q.start(self.ws)
        with JobStore(self.ws) as store:
            with store.db:store.db.execute('UPDATE operator_control SET current_job_id=?',(first,))
        self.refresh();self.w.job_table.setCurrentIndex(self.w.job_proxy.index(1,0))
        self.w.stop_live_button.click();self.wait()
        snap=q.snapshot(self.ws)
        self.assertEqual(snap['control']['mode'],'pausing');self.assertEqual(snap['rows'][0]['command'],'pause')
        self.assertEqual(snap['rows'][1]['command'],'')
    def test_clear_only_hides_and_history_keeps_receipt(self):
        first=self.add('КМ16');q.start(self.ws);q.run_loop(self.ws,lambda r:adapter_for(self.ws,r));self.refresh()
        self.assertIn('Очередь обработана',self.w.queue_summary.text())
        q.clear_processed(self.ws);self.refresh()
        self.assertEqual(self.w.job_model.rowCount(),0)
        self.w.job_tabs.setCurrentIndex(1);self.wait()
        self.assertEqual(self.w.job_model.rowCount(),1)
        self.w.job_table.setCurrentIndex(self.w.job_proxy.index(0,0));self.w.open_operator_details();self.wait()
        self.assertEqual(len(self.w._detail_dialogs),1)
        self.w._detail_dialogs[0].close()
        with JobStore(self.ws) as store:self.assertTrue(store.status(first)['sealed'])
    def test_sort_is_presentation_only_and_disables_drag(self):
        first=self.add('КМ16');second=self.add('КМ5');self.refresh()
        self.assertTrue(self.w.job_table.order_editable())
        for column in range(9):
            for direction in (Qt.SortOrder.AscendingOrder,Qt.SortOrder.DescendingOrder):
                self.w.job_table.sortByColumn(column,direction)
                self.assertEqual(self.w.job_table.order_editable(),column==0 and direction==Qt.SortOrder.AscendingOrder)
        self.assertEqual([r['job_id'] for r in q.snapshot(self.ws)['rows']],[first,second])
    def test_protected_excluded_and_unknown_counters_remain_unknown(self):
        row={'job_id':'x','state':'RUNNING','execution_kind':'NATIVE','source_format':'STEP7_CLASSIC',
             'worker_block_summary':{'total':100,'protected':95,'exported':2,'unavailable':1,'remaining':2},'details':{}}
        result=display_row(row)
        self.assertEqual(result['queue_total'],5);self.assertEqual(result['queue_skipped'],1)
        self.assertIsNone(result['queue_errors'])
        self.assertIn('защищённые',result['_tooltips']['queue_skipped'])
    def test_completed_repeat_is_new_attempt_at_end_and_does_not_autostart(self):
        first=self.add('КМ16');q.start(self.ws);q.run_loop(self.ws,lambda r:adapter_for(self.ws,r));self.refresh()
        self.w.job_table.setCurrentIndex(self.w.job_proxy.index(0,0));self.w.job_repeat_button.click();self.wait()
        snap=q.snapshot(self.ws);self.assertEqual(snap['control']['mode'],'idle')
        self.assertEqual(len(snap['rows']),2);self.assertNotEqual(snap['rows'][1]['job_id'],first)
    def test_start_bridge_dispatches_managed_scope_only(self):
        self.add('КМ16');self.refresh()
        with patch('factory_desktop.services.coordinator_jobs.start_coordinator',return_value={'pid':1}) as launch:
            self.w.queue_start_button.click();self.wait()
            launch.assert_called_once_with(self.ws.resolve(),managed_queue=True)

    def test_cancelled_attempt_is_stopped_and_does_not_increment_error_summary(self):
        identifier=self.add('Остановленный проект')
        with JobStore(self.ws) as store:
            store.transition(identifier,'CANCELLED')
        self.refresh()
        row=self.w.job_model.rows[0]
        self.assertEqual(row['status_secondary'],'Остановлен')
        self.assertIn('ошибок: 0',self.w.overall_progress_details.text())
        self.assertIn('остановлено: 1',self.w.overall_progress_details.text())

    def test_classic_live_status_survives_case_and_83_path_and_displays_in_queue_table(self):
        import json
        from datetime import datetime, timezone
        from factory_desktop.services.export_progress import legacy_worker_status
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'workspace'
            dest = root / 'Exports'
            out = dest / 'Line01' / 'run1'
            out.mkdir(parents=True)
            src = root / 'Projects' / 'plc.s7p'
            src.parent.mkdir(parents=True)
            src.write_bytes(b'synthetic-s7p')
            job_rel = 'work/classic/legacy_r0123456789ab'
            job = ws / job_rel
            job.mkdir(parents=True)
            job_id = '11111111-1111-4111-8111-111111111111'
            (job / 'REQUEST.json').write_text(json.dumps({
                'request_id': job_id,
                'source': {'path': str(src)},
                'delivery': {'destination': str(dest)},
            }), encoding='utf-8')
            # Deliberately flip drive-letter/folder casing in progress['output']
            # while keeping raw 8.3 TEMP path in folder to test both mismatches at once.
            mismatched_output = str(out).swapcase() if os.name == 'nt' else str(out)
            (job / 'progress.json').write_text(json.dumps({
                'requested_path': str(src),
                'output': mismatched_output,
                'phase': 'PHASE1',
                'completed': False,
                'updated_utc': datetime.now(timezone.utc).isoformat(),
            }), encoding='utf-8')
            log_text = (
                'STEP7 PHASE 1 BULK/CACHE\n'
                f'ProjectPath: {src}\n'
                '[3/7]\n'
                '  S7 Program(1): BULK UPDATED\n'
            )
            (out / 'EXPORT_LOG.txt').write_bytes(log_text.encode('utf-16'))

            row = {'job_id': job_id, 'state': 'RUNNING', 'execution_kind': 'NATIVE',
                   'source_format': 'STEP7_CLASSIC', 'details': {'classic_legacy_job_path': job_rel}}
            status = legacy_worker_status(ws, row)
            self.assertIn('Шаг 3/7', status)
            self.assertIn('S7 Program(1)', status)

            # Queue table presenter displays live worker_status and Classic program/block detail.
            shown = display_row({
                **row,
                'worker_status': 'Довыгрузка · S7 Program · FC1 · блок 2 / 5 в группе · вызов Siemens (00:04)',
                'worker_program': 'S7 Program',
                'worker_block': 'FC1',
            })
            self.assertIn('FC1', shown['queue_stage'])
            self.assertEqual(shown['stage_detail'], 'S7 Program · FC1')

            stale = display_row({
                **row,
                'worker_status': 'Нет свежих данных о ходе выгрузки · 00:45',
            })
            self.assertEqual(stale['queue_stage'], 'Нет свежих данных о ходе выгрузки · 00:45')

    def test_waiting_jobs_expose_drag_flags_and_can_reorder(self):
        first=self.add('КМ16');second=self.add('КМ5');third=self.add('КМ9');self.refresh()
        idx0=self.w.job_proxy.index(0,0)
        flags=self.w.job_proxy.flags(idx0)
        self.assertTrue(bool(flags & Qt.ItemFlag.ItemIsDragEnabled))
        self.assertTrue(bool(flags & Qt.ItemFlag.ItemIsDropEnabled))
        # Move second item up via JobView.move_selected -> [second, first, third]
        self.w.job_table.setCurrentIndex(self.w.job_proxy.index(1,0))
        self.assertTrue(self.w.job_table.can_move_selected(-1))
        self.assertTrue(self.w.job_table.move_selected(-1))
        self.wait()
        self.assertEqual([r['job_id'] for r in q.snapshot(self.ws)['rows']],[second,first,third])
        # Drop target clamps above a running job to the top of waiting jobs and computes insertion Y.
        self.assertEqual([r['job_id'] for r in q.snapshot(self.ws)['rows']],[second,first,third])
        with JobStore(self.ws) as store:
            store.transition(second,'PREPARING');store.transition(second,'RUNNING',completed=1,total=2)
        self.refresh();self.w.resize(980,680);self.w.show();self.app.processEvents()
        top_pt=self.w.job_table.visualRect(self.w.job_proxy.index(0,0)).center()
        ids,y,changed=self.w.job_table._drop_target(top_pt,third)
        self.assertEqual(ids,[third,first]);self.assertTrue(changed);self.assertGreater(y,0)
        # Completed jobs must not expose ItemIsDragEnabled.
        q.start(self.ws);q.run_loop(self.ws,lambda r:adapter_for(self.ws,r));self.refresh()
        done_flags=self.w.job_proxy.flags(self.w.job_proxy.index(0,0))
        self.assertFalse(bool(done_flags & Qt.ItemFlag.ItemIsDragEnabled))

    def test_safely_paused_job_can_be_removed_while_unproven_native_stays_protected(self):
        first=self.add('КМ16')
        with JobStore(self.ws) as store:
            store.transition(first,'PREPARING')
            store.transition(first,'CANCELLED',cleanup_proven=True)
            with store.db:
                store.db.execute("UPDATE operator_queue SET pending_resume=1 WHERE job_id=?",(first,))
                store.db.execute("UPDATE operator_control SET mode='paused',current_job_id=NULL WHERE singleton=1")
        self.refresh()
        self.w.job_table.setCurrentIndex(self.w.job_proxy.index(0,0));self.app.processEvents()
        self.assertTrue(self.w.job_remove_button.isEnabled())
        q.remove(self.ws,first)
        snap=q.snapshot(self.ws)
        self.assertEqual(snap['rows'],[])
        self.assertEqual(snap['control']['mode'],'idle')
        # Native paused job without cleanup_proven must still be rejected.
        second=self.add('КМ5')
        with JobStore(self.ws) as store:
            with store.db:
                req=store.request(second);req['execution_kind']='NATIVE'
                store.db.execute("UPDATE jobs SET request=?,state='INTERRUPTED',details='{}' WHERE id=?",
                                 (__import__('json').dumps(req),second))
                store.db.execute("UPDATE operator_queue SET pending_resume=1 WHERE job_id=?",(second,))
                store.db.execute("UPDATE operator_control SET mode='paused',current_job_id=NULL WHERE singleton=1")
        self.refresh()
        self.w.job_table.setCurrentIndex(self.w.job_proxy.index(0,0));self.app.processEvents()
        self.assertFalse(self.w.job_remove_button.isEnabled())
        with self.assertRaisesRegex(ValueError,'NATIVE_CLEANUP_REVIEW_REQUIRED'):
            q.remove(self.ws,second)
