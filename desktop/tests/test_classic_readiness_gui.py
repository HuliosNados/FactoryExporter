"""Readiness feedback and recovery use synthetic workspaces and launch stubs."""
import qt_cleanup
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from coordinator.batches import batch_status, stop_batch
from coordinator.progress import batch_progress
from coordinator.store import JobStore
from factory_desktop.ui.window import MainWindow
from test_classic_queue_recovery import classic_batch


class ClassicReadinessGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_static_check_feedback_survives_queue_refresh_without_modal(self):
        for automatic in (False,True):
            with self.subTest(automatic=automatic), tempfile.TemporaryDirectory() as scratch:
                window=MainWindow(workspace=Path(scratch),auto_load=False)
                try:
                    with patch.object(window.tasks,'start') as start, patch.object(window,'refresh'), \
                            patch('factory_desktop.ui.window.show_text') as dialog:
                        if automatic:
                            window.initialize_classic_installation()
                        else:
                            window.classic_readiness()
                        window.render_progress(batch_progress([]))
                        self.assertIn('Проверка среды STEP 7 Classic',window.worker_status_label.text())
                        self.assertFalse(window.classic_check_button.isEnabled())
                        window.classic_readiness()
                        start.assert_called_once()
                        ready=start.call_args.args[1]
                        ready({'checked':True,'resume':'started'})
                        window.render_progress(batch_progress([]))
                        self.assertIn('пройдена',window.worker_status_label.text())
                        self.assertIn('продолжится автоматически',window.worker_status_label.text())
                        self.assertTrue(window.classic_check_button.isEnabled())
                        dialog.assert_not_called()
                finally:
                    window.close()

    def test_failed_check_has_readable_status_with_technical_details_in_log(self):
        with tempfile.TemporaryDirectory() as scratch:
            window=MainWindow(workspace=Path(scratch),auto_load=False)
            try:
                with patch.object(window.tasks,'start') as start:
                    window.classic_readiness()
                    start.call_args.args[2]('Busy: COORDINATOR_BUSY')
                    window.render_progress(batch_progress([]))
                    self.assertIn('Дождитесь завершения',window.worker_status_label.text())
                    self.assertNotIn('COORDINATOR_BUSY',window.worker_status_label.text())
                    self.assertIn('COORDINATOR_BUSY',window.local_log[-1])
                    self.assertTrue(window.classic_check_button.isEnabled())
            finally:
                window.close()


class ClassicReadinessResumeTests(unittest.TestCase):
    def paused_batch(self,workspace):
        batch,requests=classic_batch(workspace)
        with JobStore(workspace,batch_id=batch['batch_id']) as store:
            store.accept_batch(batch)
            store.pause_queue(requests[0]['request_id'],'CLASSIC_LEGACY_FRESH_READINESS_REQUIRED')
        return batch['batch_id']

    def test_success_restarts_original_batch_when_watcher_is_gone(self):
        from factory_desktop.services.classic_readiness import run_classic_readiness
        with tempfile.TemporaryDirectory() as scratch:
            workspace=Path(scratch)
            batch_id=self.paused_batch(workspace)
            before=batch_status(workspace)
            # The SQLite pause still exists after a crash before its JSON write.
            (workspace/'state/jobs/pauses'/f'{batch_id}.json').unlink()
            with patch('factory_desktop.services.classic_readiness._check_static_readiness',return_value=(True,True)), \
                    patch('psutil.process_iter',return_value=[]), \
                    patch('factory_desktop.services.coordinator_jobs.start_coordinator') as launch:
                result=run_classic_readiness(workspace,if_needed=False)
            launch.assert_called_once_with(workspace,batch_id=batch_id)
            self.assertEqual(result['resume'],'started')
            self.assertEqual(batch_status(workspace)['jobs'],before['jobs'])
            self.assertEqual(len(list((workspace/'state/jobs/batch_inbox').glob('*.json'))),1)

    def test_success_reuses_live_watcher_for_exact_workspace_and_batch(self):
        from factory_desktop.services.classic_readiness import run_classic_readiness
        with tempfile.TemporaryDirectory() as scratch:
            workspace=Path(scratch)
            batch_id=self.paused_batch(workspace)
            watcher=SimpleNamespace(is_running=lambda:True,info={'cmdline':[
                'FactoryExporterDesktop.exe','--coordinator-mode','--workspace',str(workspace),
                'run','--watch','--batch-id',batch_id]})
            with patch('factory_desktop.services.classic_readiness._check_static_readiness',return_value=(True,True)), \
                    patch('psutil.process_iter',return_value=[watcher]), \
                    patch('factory_desktop.services.coordinator_jobs.start_coordinator') as launch:
                self.assertEqual(run_classic_readiness(workspace,if_needed=True)['resume'],'watching')
                launch.assert_not_called()

    def test_user_stop_during_inspection_prevents_automatic_restart(self):
        from factory_desktop.services.classic_readiness import run_classic_readiness
        with tempfile.TemporaryDirectory() as scratch:
            workspace=Path(scratch)
            batch_id=self.paused_batch(workspace)

            def check(*args,**kwargs):
                stop_batch(workspace,batch_id)
                return True,True

            with patch('factory_desktop.services.classic_readiness._check_static_readiness',side_effect=check), \
                    patch('factory_desktop.services.coordinator_jobs.start_coordinator') as launch:
                self.assertIsNone(run_classic_readiness(workspace,if_needed=False)['resume'])
                launch.assert_not_called()

    def test_manual_check_uses_forced_static_command_and_verifies_saved_profile(self):
        from factory_desktop.services.classic_readiness import _check_static_readiness
        with tempfile.TemporaryDirectory() as scratch:
            workspace=Path(scratch)
            report=SimpleNamespace(returncode=0,stdout='{"status":"WINDOWS_STATIC_CHECKS_PASS"}',stderr='')
            with patch('factory_desktop.services.classic_readiness.subprocess.run',return_value=report) as execute, \
                    patch('coordinator.classic_installation.installation_matches',return_value=True):
                self.assertEqual(_check_static_readiness(workspace,if_needed=False),(True,True))
            self.assertEqual(execute.call_args.args[0][-1],'check-classic-legacy')
