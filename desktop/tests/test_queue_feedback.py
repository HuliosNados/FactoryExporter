import qt_cleanup
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QLabel
from PySide6.QtCore import QEventLoop, QTimer

from coordinator.batches import make_batch, submit_batch
from coordinator.cli import demo_request
from coordinator.store import JobStore
from factory_desktop.services.coordinator_jobs import queue_rows, retry_job
from factory_desktop.ui.window import MainWindow


class QueueNameTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name).resolve() / 'Экспортёр #1'
        self.workspace.mkdir()

    def test_legacy_single_job_displays_project_filename_without_changing_id(self):
        doc = demo_request()
        doc['source']['path'] = r'C:\Проекты\Линия 7\Станок 2.s7p'
        with JobStore(self.workspace) as store:
            store.accept(doc)
        with patch('coordinator.store.JobStore', side_effect=AssertionError('view attempted a queue write')):
            rows = queue_rows(self.workspace)
        self.assertEqual(rows[0]['name'], 'Станок 2.s7p')
        self.assertEqual(rows[0]['id'], doc['request_id'])
        self.assertEqual(rows[0]['job_id'], doc['request_id'])
        database = self.workspace / 'state/jobs/queue.sqlite'
        database.rename(database.with_suffix('.view_closed'))

    def test_immutable_batch_name_survives_unavailable_request_database(self):
        doc = demo_request()
        doc['source']['path'] = r'D:\Archive\Assembly.ap17'
        batch = make_batch([doc])
        submit_batch(batch, self.workspace)
        with JobStore(self.workspace) as store:
            store.accept_batch(batch)
        database = self.workspace / 'state/jobs/queue.sqlite'
        database.rename(database.with_suffix('.offline'))
        rows = queue_rows(self.workspace)
        self.assertEqual(rows[0]['name'], 'Assembly.ap17')
        self.assertFalse(database.exists(), 'reading the Queue created a database')

    def test_classic_queue_identifies_machine_and_station_from_original_path(self):
        doc = demo_request()
        doc['execution_kind'] = 'NATIVE'
        doc['schema'] = 'factory-job-request-v3'
        doc['source'].update(format='STEP7_CLASSIC', display_name='Line01 PlantA',
            path=r'C:\Projects\NS VS01 Line01\NS01 PlantA PLC\Line01.s7p')
        with JobStore(self.workspace) as store:
            store.accept(doc)
        row, = queue_rows(self.workspace)
        self.assertEqual(row['name'], 'VS01 · НС01 · Line01 PlantA')
        self.assertEqual(row['status'], 'В очереди')

    def test_missing_name_evidence_falls_back_without_creating_a_database(self):
        doc = demo_request()
        with JobStore(self.workspace) as store:
            store.accept(doc)
        database = self.workspace / 'state/jobs/queue.sqlite'
        database.rename(database.with_suffix('.offline'))
        rows = queue_rows(self.workspace)
        self.assertEqual(rows[0]['name'], doc['request_id'])
        self.assertFalse(database.exists())

    def counter_row(self, kind, **details):
        # Synthetic status metadata only: no adapter, native launch or acceptance.
        doc = demo_request()
        doc['execution_kind'] = kind
        doc['source']['path'] = r'C:\Synthetic\Counter project.s7p'
        with JobStore(self.workspace) as store:
            store.accept(doc)
            for state in ('PREPARING', 'RUNNING', 'VERIFYING'):
                store.transition(doc['request_id'], state)
            store.transition(doc['request_id'], 'PARTIAL', sealed=True, **details)
        return queue_rows(self.workspace)[0], doc['request_id']

    def test_native_queue_uses_processed_and_exported_instead_of_artifact_count(self):
        row, identifier = self.counter_row('NATIVE', completed=100, processed=9,
            total=9, exported=11, remaining=23)
        self.assertEqual(row['completed'], 9)
        self.assertEqual(row['success'], 11)
        self.assertEqual(row['total'], 9)
        self.assertEqual(row['remaining'], 23)
        self.assertEqual(row['percent'], 100)
        self.assertEqual(row['id'], identifier)
        self.assertEqual(row['job_id'], identifier)
        self.assertEqual(row['name'], 'Counter project.s7p')

    def test_native_queue_does_not_infer_unknown_exports_from_sealed_files(self):
        row, _ = self.counter_row('NATIVE', completed=100, processed=9,
            total=9, remaining=23)
        self.assertIsNone(row['success'])

    def test_simulated_queue_keeps_completed_fallback_when_processed_is_none(self):
        row, _ = self.counter_row('SIMULATED', completed=2, processed=None,
            total=4, remaining=2)
        self.assertEqual(row['completed'], 2)
        self.assertEqual(row['success'], 2)
        self.assertEqual(row['percent'], 50)
        self.assertEqual(row['remaining'], 2)

    def failed_classic_job(self, **details):
        doc = demo_request()
        doc['execution_kind'] = 'NATIVE'
        doc['source'].update(path=r'C:\Synthetic\Retry project.s7p', format='STEP7_CLASSIC')
        with JobStore(self.workspace) as store:
            store.accept(doc)
            store.transition(doc['request_id'], 'PREPARING')
            store.transition(doc['request_id'], 'RUNNING')
            store.transition(doc['request_id'], 'FAILED', **details)
        return doc['request_id']

    def test_old_classic_copy_jobs_cannot_be_retried(self):
        for details in (
            {'native_manager_launch_attempted': True, 'cleanup_proven': False},
            {'cleanup_proven': False},
            {'native_manager_launch_attempted': True, 'cleanup_proven': True},
        ):
            with self.subTest(details=details):
                identifier = self.failed_classic_job(**details)
                with self.assertRaisesRegex(ValueError, 'CLASSIC_COM_SELECTION_REQUIRED'):
                    retry_job(identifier, self.workspace)
                self.assertEqual(list((self.workspace / 'state/jobs/batch_inbox').glob('*.json')), [])


class QueueFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name).resolve() / 'workspace'
        self.workspace.mkdir()
        self.w = MainWindow(workspace=self.workspace, auto_load=False)
        self.progress_patch = patch.object(self.w, 'refresh_progress')
        self.progress_patch.start()
        self.w.nav.setCurrentRow(1)
        self.release = threading.Event()

    def tearDown(self):
        self.release.set()
        self.wait_for_tasks()
        self.progress_patch.stop()
        self.w.close()
        self.temp.cleanup()

    def wait_for_tasks(self):
        if self.w.tasks.active:
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            self.w.tasks.idle.connect(loop.quit)
            timer.timeout.connect(loop.quit)
            timer.start(10000)
            loop.exec()
            self.w.tasks.idle.disconnect(loop.quit)
            timer.stop()
        self.assertFalse(self.w.tasks.active, 'submission worker did not finish')

    def blocked_submission(self, *args, **kwargs):
        if not self.release.wait(5):
            raise TimeoutError('test submission was not released')
        return {'batch_id': 'test-batch', 'jobs': 1, 'added': 1, 'duplicates': 0, 'status': 'QUEUE_APPENDED'}

    def notice(self):
        notice = self.w.findChild(QLabel, 'queueSubmissionStatus')
        self.assertIsNotNone(notice, 'Queue has no visible submission state')
        self.assertFalse(notice.isHidden())
        return notice.text()

    def test_project_export_opens_queue_before_background_preparation_finishes(self):
        with patch('factory_desktop.services.operator_jobs.add_projects', side_effect=self.blocked_submission), \
                patch('factory_desktop.services.coordinator_jobs.start_coordinator', return_value={'status': 'TEST_NO_CHILD'}) as launch:
            self.w.queue_projects([{'name': 'Станок 2'}])
            self.assertEqual(self.w.nav.currentRow(), 1)
            self.assertIn('Подготовка', self.notice())
            self.release.set()
            self.wait_for_tasks()
        self.assertIn('Добавлено заданий', self.notice())
        launch.assert_not_called()

    def test_demo_opens_queue_before_background_preparation_finishes(self):
        with patch('factory_desktop.services.coordinator_jobs.submit_demo_batch', side_effect=self.blocked_submission), \
                patch('factory_desktop.services.coordinator_jobs.start_coordinator', return_value={'status': 'TEST_NO_CHILD'}):
            self.w.queue_demo()
            self.assertEqual(self.w.nav.currentRow(), 1)
            self.assertIn('Подготовка', self.notice())
            self.release.set()
            self.wait_for_tasks()
        self.assertIn('Добавлено заданий', self.notice())

    def test_submission_error_stays_visible_on_queue_after_background_failure(self):
        with patch('factory_desktop.services.operator_jobs.add_projects', side_effect=ValueError('Выберите папку выгрузки')):
            self.w.queue_projects([{'name': 'Станок 2'}])
            self.wait_for_tasks()
        self.assertEqual(self.w.nav.currentRow(), 1)
        self.assertIn('Не удалось', self.notice())
        self.assertIn('Выберите папку выгрузки', self.notice())

    def test_demo_error_stays_visible_on_queue_after_background_failure(self):
        with patch('factory_desktop.services.coordinator_jobs.submit_demo_batch', side_effect=ValueError('SOURCE_DESTINATION_OVERLAP')):
            self.w.queue_demo()
            self.wait_for_tasks()
        self.assertEqual(self.w.nav.currentRow(), 1)
        self.assertIn('SOURCE_DESTINATION_OVERLAP', self.notice())

    def test_empty_export_selection_has_visible_feedback_on_queue(self):
        self.w.queue_projects([])
        self.assertEqual(self.w.nav.currentRow(), 1)
        self.assertIn('Выберите проекты', self.notice())
        self.assertFalse(self.w.tasks.active)

    def test_start_button_launches_managed_queue_and_keeps_waiting_jobs(self):
        from coordinator.managed_queue import append_requests, snapshot
        requests = [demo_request(), demo_request()]
        requests[1]['source']['path'] = 'Second queued project'
        append_requests(self.workspace, requests)
        waiting = {row['job_id'] for row in snapshot(self.workspace)['rows']}
        self.w.apply_operator_progress(__import__('factory_desktop.services.operator_jobs', fromlist=['read']).read(self.workspace))
        with patch('factory_desktop.services.coordinator_jobs.start_coordinator', return_value={'status': 'TEST_NO_CHILD'}) as launch, \
                patch('factory_desktop.services.classic_readiness._live_batch_watcher', return_value=False):
            self.w.queue_start_button.click()
            self.wait_for_tasks()
        launch.assert_called_once_with(self.workspace, managed_queue=True)
        state = snapshot(self.workspace)
        self.assertEqual(state['control']['mode'], 'running')
        self.assertEqual({row['job_id'] for row in state['rows']}, waiting)
        self.assertTrue(all(row['state'] == 'QUEUED' for row in state['rows']))
        self.assertFalse(list((self.workspace / 'state/jobs/stop').glob('*.json')))


if __name__ == '__main__':
    unittest.main()
