"""Windows/SIMULATED process-death acceptance of the approved operator queue."""
import hashlib,json,os,tempfile,time,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
import qt_cleanup
import psutil
from PySide6.QtCore import QEventLoop,QTimer
from PySide6.QtWidgets import QApplication
from coordinator import managed_queue as queue
from coordinator.cli import demo_request
from coordinator.store import JobStore
from coordinator.files import digest,read_json,atomic_json
from coordinator.diagnostics import build_diagnostic
from factory_desktop.services import coordinator_jobs
from factory_desktop.ui.window import MainWindow


@unittest.skipUnless(os.name=='nt','Windows process and Qt acceptance')
class SimulatedCrashRecoveryTest(unittest.TestCase):
    def test_gui_resumes_operator_queue_after_worker_exit_preserving_history(self):
        app=QApplication.instance() or QApplication([]);app.setQuitOnLastWindowClosed(False)
        original_start=coordinator_jobs.start_coordinator;workers=[]
        def tracked_start(*args,**kwargs):
            kwargs['simulation_delay']=.4
            result=original_start(*args,**kwargs);workers.append(psutil.Process(result['pid']));return result
        def kill_tree(process):
            try:
                children=process.children(recursive=True)
                for child in reversed(children):
                    try:child.kill()
                    except psutil.NoSuchProcess:pass
                process.kill();psutil.wait_procs([process,*children],timeout=5)
            except psutil.NoSuchProcess:pass
        with tempfile.TemporaryDirectory(prefix='fe-managed-crash-') as temporary:
            workspace=Path(temporary).resolve()
            first=demo_request(6);first['source']['path']='ИМИТАЦИЯ КМ16'
            unrelated=demo_request(1);unrelated['source']['path']='Постороннее задание'
            with JobStore(workspace) as store:store.accept(unrelated)
            queue.append_requests(workspace,[first])
            window=MainWindow(workspace,auto_load=False)
            window.set_animations(False);window.show_page(3)
            def events_wait(ms=40):
                loop=QEventLoop();QTimer.singleShot(ms,loop.quit);loop.exec()
            def wait_for(predicate,message):
                deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    if predicate():return
                    events_wait()
                self.fail(message+'\n'+'\n'.join(window.local_log))
            def refresh():
                window.refresh_progress();wait_for(lambda:not window.progress_loading,'Progress read did not finish')
            try:
              with patch.object(coordinator_jobs,'start_coordinator',side_effect=tracked_start):
                refresh()
                self.assertEqual(queue.snapshot(workspace)['control']['mode'],'idle')
                self.assertFalse(workers)
                window.queue_start_button.click()
                checkpoint=workspace/'work/jobs'/first['request_id']/'checkpoint.json'
                wait_for(lambda:checkpoint.exists(),'First checkpoint missing')
                refresh()
                self.assertIn('0 / 1',window.overall_progress_bar.format())
                self.assertIn(' / 6',window.progress_bar.format())
                saved=read_json(checkpoint);saved_pin=digest(checkpoint)
                self.assertTrue(0<len(saved['completed'])<6)
                kill_tree(workers[0])
                wait_for(lambda:not queue.runner_active(workspace),'Managed runner guard stayed locked')
                def recovered_view():
                    refresh()
                    return window.queue_start_button.text()=='Продолжить очередь' and window.queue_start_button.isEnabled()
                wait_for(recovered_view,'Dead coordinator did not expose explicit recovery')
                self.assertEqual(window.queue_start_button.text(),'Продолжить очередь')
                window.queue_start_button.click()
                wait_for(lambda:len(workers)==2,'Resume did not start a managed worker')
                def finished():
                    snap=queue.snapshot(workspace)
                    return snap['control']['mode']=='idle' and snap['rows'][0]['state']=='SUCCEEDED'
                wait_for(finished,'Resumed queue did not finish')
                snap=queue.snapshot(workspace);identifier=snap['rows'][0]['job_id']
                self.assertNotEqual(identifier,first['request_id'])
                with JobStore(workspace) as store:
                    self.assertEqual(store.status(first['request_id'])['state'],'INTERRUPTED')
                    self.assertEqual(store.status(unrelated['request_id'])['state'],'QUEUED')
                    status=store.status(identifier)
                self.assertEqual(digest(checkpoint),saved_pin,'Old attempt checkpoint was overwritten')
                ref=status['details']['receipt'];receipt=read_json(workspace/ref['path'])
                self.assertEqual(digest(workspace/ref['path']),ref['sha256'])
                self.assertEqual(receipt['audit']['kind'],'SIMULATED');self.assertTrue(receipt['audit']['verified'])
                self.assertEqual(receipt['result']['native_calls'],0)
                for raw in receipt['result']['files']:self.assertEqual(digest(workspace/raw['path']),raw['sha256'])
                archive=build_diagnostic(identifier,workspace,workspace/'diagnostic.zip')
                with zipfile.ZipFile(archive) as zipped:
                    self.assertIsNone(zipped.testzip());manifest=json.loads(zipped.read('MANIFEST.json'))
                    for member in manifest['files']:
                        self.assertEqual(hashlib.sha256(zipped.read(member['path'])).hexdigest(),member['sha256'])
                refresh();self.assertIn('Очередь обработана',window.queue_summary.text())
                evidence=os.environ.get('FACTORY_SIM_TEST_EVIDENCE')
                if evidence:atomic_json(Path(evidence),{'test':'WINDOWS / SIMULATED','receipt':receipt,'previous_checkpoint':saved,'receipt_sha256':ref['sha256'],'diagnostic_manifest':manifest,'passed':True})
            finally:
                for worker in workers:kill_tree(worker)
                wait_for(lambda:not window.tasks.active,'GUI tasks still running')
                window.set_animations(True);window.close();events_wait()
