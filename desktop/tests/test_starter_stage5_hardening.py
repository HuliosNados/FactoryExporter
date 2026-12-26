"""Exercise STARTER distribution, recovery and diagnostics with synthetic projects."""
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from coordinator import recovery
from coordinator.adapters.base import NativeQueuePause
from coordinator.batches import batch_status
from coordinator.client import submit
from coordinator.contracts import STARTER_PROJECT_PROFILE, STARTER_PROJECT_SELECTION
from coordinator.diagnostics import build_diagnostic
from coordinator.files import atomic_json, digest, read_json
from coordinator.runner import run_next
from coordinator.settings import load_settings
from coordinator.starter_export import _run_starter_worker, starter_container_manifest
from coordinator.starter_readiness import STARTER_BRIDGE_FILES, powershell_x86, starter_bridge_pin
from coordinator.store import JobStore
from factory_desktop.services.coordinator_jobs import queue_rows, retry_job
from factory_desktop.services.job_details import _evidence
from factory_desktop.services.job_diagnostics import _job_log_tail
from tools.public_distribution import stage_public_tree


ROOT = Path(__file__).resolve().parents[2]


class StarterHardeningTests(unittest.TestCase):
    """Run each case against an isolated workspace with no Siemens dependency."""

    def setUp(self):
        """Allocate disposable paths and a valid request for a tiny fake descriptor."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        self.source = self.root / 'input' / 'Fixture.s7p'
        self.source.parent.mkdir()
        self.source.write_bytes(b'synthetic descriptor')
        project = str(uuid.uuid4())
        self.job = str(uuid.uuid4())
        self.request = {
            'schema': 'factory-job-request-v3', 'request_id': self.job, 'operation': 'create',
            'execution_kind': 'NATIVE', 'profile': STARTER_PROJECT_PROFILE,
            'source': {
                'descriptor_id': 'local_' + project, 'path': str(self.source),
                'expected_sha256': digest(self.source), 'container_manifest_sha256': '1' * 64,
                'format': 'STARTER', 'exact_version': 'STARTER',
            },
            'identity': {'scope': 'PROJECT_ONLY', 'project_uuid': project},
            'selection': [dict(STARTER_PROJECT_SELECTION)],
            'delivery': {'destination': str(self.root / 'delivery')}, 'checkpoint': None,
        }
        self.run_path = 'state/jobs/starter_runs/' + self.job
        self.run_dir = self.ws / self.run_path
        self.dcom = self.root / 'Siemens' / 'S7BIN' / 'u7bt04ax.exe'

    def _running(self, store, launched):
        """Publish the durable phase marker that would survive a coordinator exit."""
        store.accept(self.request)
        store.transition(self.job, 'PREPARING', native_launch_attempted=False)
        store.transition(self.job, 'RUNNING', native_launch_attempted=launched,
                         phase='STARTER_CONNECTING' if launched else 'STARTER_COPY',
                         starter_run_path=self.run_path)

    def _cleanup_report(self, **overrides):
        """Write the preflight snapshot and an owned guardian report for this attempt."""
        atomic_json(self.run_dir / 'OS_BEFORE.json', {
            'processes': [], 'registered_dcom_server': str(self.dcom),
        })
        atomic_json(self.run_dir / 'OWNED_CLEANUP.json', {
            'basis': 'OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL',
            'assigned_processes_terminated': True, 'job_process_ids_after': [], **overrides,
        })

    def _inspector(self, executable=None):
        """Return a synthetic CIM observation with zero or one running Siemens process."""
        rows = [] if executable is None else [{
            'ProcessId': 47, 'CreationDate': 'fixture-start', 'Name': executable.name,
            'ExecutablePath': str(executable),
        }]
        return SimpleNamespace(processes=lambda: {'processes': rows})

    def test_public_stage_resolves_bridge_in_source_and_onedir_layouts(self):
        """Stage the real public tree, then import STARTER from a simulated _internal."""
        self.assertEqual(len(starter_bridge_pin(ROOT)), 64)
        internal = self.root / 'app' / '_internal'
        stage_public_tree(ROOT, internal)
        for path in (*STARTER_BRIDGE_FILES, 'native/starter/ExportStarterProject.ps1',
                     'native/starter/TestStarterEnvironment.ps1'):
            self.assertTrue((internal / path).is_file(), path)
        expected = starter_bridge_pin(ROOT)
        self.assertEqual(starter_bridge_pin(internal), expected)
        command = (
            'import sys; from pathlib import Path; '
            'sys.frozen = True; sys._MEIPASS = sys.argv[1]; sys.path.insert(0, sys._MEIPASS); '
            'from coordinator.starter_export import PACKAGE_ROOT, starter_bridge_pin; '
            'assert PACKAGE_ROOT == Path(sys._MEIPASS); print(starter_bridge_pin())'
        )
        result = subprocess.run([sys.executable, '-I', '-B', '-c', command, str(internal)],
                                cwd=internal.parent, check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), expected)

    def test_settings_accept_starter_limits_without_changing_legacy_defaults(self):
        """Keep implicit defaults for existing workspaces and accept positive overrides."""
        self.assertEqual(load_settings(self.ws).resource_limits, {})
        limits = {'starter_export_min_bytes': 1024, 'starter_export_max_bytes': 2048,
                  'starter_timeout_seconds': 30}
        atomic_json(self.ws / 'config/settings.json', {'schema': 'factory-settings-v1',
                                                      'resource_limits': limits})
        self.assertEqual(load_settings(self.ws).resource_limits, limits)

    def test_settings_reject_invalid_values_and_effective_memory_ranges(self):
        """Check integers, both user limits and ranges with one implicit default."""
        cases = [
            ({'starter_timeout_seconds': 0}, 'RESOURCE_LIMITS_INVALID'),
            ({'starter_export_min_bytes': True}, 'RESOURCE_LIMITS_INVALID'),
            ({'starter_export_max_bytes': -1}, 'RESOURCE_LIMITS_INVALID'),
            ({'starter_export_min_bytes': 3, 'starter_export_max_bytes': 2}, 'STARTER_MEMORY_BUDGET_INVALID'),
            ({'starter_export_min_bytes': 2 * 1024**3}, 'STARTER_MEMORY_BUDGET_INVALID'),
            ({'starter_export_max_bytes': 1024}, 'STARTER_MEMORY_BUDGET_INVALID'),
        ]
        for limits, error in cases:
            with self.subTest(limits=limits):
                atomic_json(self.ws / 'config/settings.json', {'schema': 'factory-settings-v1',
                                                              'resource_limits': limits})
                with self.assertRaisesRegex(ValueError, error):
                    load_settings(self.ws)

    def test_prelaunch_interruption_leaves_queue_unblocked(self):
        """A coordinator exit before COM needs neither an inspector nor a restart."""
        with JobStore(self.ws) as store:
            self._running(store, False)
            orphan = self.ws / 'work/starter' / self.job / 'copy'
            orphan.mkdir(parents=True)
            copy = orphan / 'Fixture.s7p'
            copy.write_bytes(b'disposable')
            if os.name == 'nt':
                copy.chmod(stat.S_IREAD)
            recovery.reconcile_locked(store)
            row = store.status(self.job)
            self.assertEqual(row['state'], 'INTERRUPTED')
            self.assertEqual(row['details']['recovery'], 'STARTER_PRELAUNCH_RETRY_AVAILABLE')
            self.assertFalse(orphan.exists())
            recovery.require_native_ownership_locked(store)

    def test_postlaunch_interruption_recovers_after_reboot(self):
        """Use the last active timestamp even if reconciliation first ran after reboot."""
        with JobStore(self.ws) as store:
            self._running(store, True)
            boot = datetime.fromisoformat('2025-01-02T00:00:00+00:00')
            with store.db:
                store.db.execute('UPDATE jobs SET updated=? WHERE id=?',
                                 ('2025-01-01T00:00:00+00:00', self.job))
            with patch.object(recovery, 'windows_boot_time', return_value=boot):
                recovery.reconcile_locked(store)
            row = store.status(self.job)
            self.assertTrue(row['cleanup_proven'])
            self.assertEqual(row['details']['recovery'], 'STARTER_MANUAL_RETRY_AVAILABLE')
            self.assertEqual(row['details']['recovery_windows_boot_utc'], boot.isoformat())
            self.assertTrue((self.ws / row['details']['native_cleanup_review']['path']).is_file())
            recovery.require_native_ownership_locked(store)

    def test_review_accepts_only_registered_dcom_server_and_preserves_history(self):
        """Inspect again and write immutable proof while the job remains interrupted."""
        with JobStore(self.ws) as store, patch.object(recovery, 'windows_boot_time', return_value=None):
            self._running(store, True)
            recovery.reconcile_locked(store)
            self._cleanup_report()
            self.assertTrue(recovery.review_starter_cleanup(self.ws, self.job, inspector=self._inspector(self.dcom)))
            row = store.status(self.job)
            self.assertEqual(row['state'], 'INTERRUPTED')
            self.assertTrue(row['cleanup_proven'])
            ref = row['details']['native_cleanup_review']
            proof = self.ws / ref['path']
            self.assertEqual(digest(proof), ref['sha256'])
            self.assertEqual(read_json(proof)['job_id'], self.job)
            self.assertTrue(recovery.review_starter_cleanup(self.ws, self.job, inspector=self._inspector()))
            self.assertEqual(store.status(self.job)['details']['native_cleanup_review'], ref)

    def test_review_keeps_new_helpers_or_unproven_job_object_blocked(self):
        """A live helper, an unregistered copy of the server or missing IDs blocks recovery."""
        with JobStore(self.ws) as store, patch.object(recovery, 'windows_boot_time', return_value=None):
            self._running(store, True)
            recovery.reconcile_locked(store)
            self._cleanup_report()
            for path in (self.dcom.with_name('u7wdrfax.exe'), self.root / self.dcom.name):
                self.assertFalse(recovery.review_starter_cleanup(self.ws, self.job, inspector=self._inspector(path)))
            self._cleanup_report(job_process_ids_after=None)
            self.assertFalse(recovery.review_starter_cleanup(self.ws, self.job, inspector=self._inspector()))
            with self.assertRaises(NativeQueuePause):
                recovery.require_native_ownership_locked(store)

    def test_reconcile_blocks_a_live_starter_gui_even_if_in_the_baseline(self):
        """A live STARTER editor can still hold the copy after the worker exits."""
        with JobStore(self.ws) as store, patch.object(recovery, 'windows_boot_time', return_value=None):
            self._running(store, True)
            self._cleanup_report()
            gui = self._inspector(self.dcom.with_name('u7wdrfax.exe'))
            atomic_json(self.run_dir / 'OS_BEFORE.json', gui.processes())
            recovery.reconcile_locked(store, inspector=gui)
            self.assertFalse(store.status(self.job)['cleanup_proven'])
            self.assertTrue(recovery.review_starter_cleanup(self.ws, self.job, inspector=self._inspector()))

    def test_cli_review_reports_unproven_cleanup_as_an_error(self):
        """CLI exits successfully only if a STARTER attempt has cleanup proof."""
        from coordinator.cli import main

        with JobStore(self.ws) as store:
            self._running(store, True)
            store.transition(self.job, 'FAILED', error='STARTER_WORKER_FAILED')
        output = io.StringIO()
        args = ['--workspace', str(self.ws), 'review-starter-cleanup', self.job]
        with patch.object(recovery, 'windows_boot_time', return_value=None), redirect_stdout(output):
            self.assertEqual(main(args), 2)
        self.assertIn('STARTER_CLEANUP_UNPROVEN', json.loads(output.getvalue())['error'])
        self._cleanup_report()
        output = io.StringIO()
        with (patch.object(recovery, 'windows_boot_time', return_value=None),
              patch('coordinator.native_execution.helpers',
                    return_value=(None, None, None, self._inspector(), None)),
              redirect_stdout(output)):
            self.assertEqual(main(args), 0)
        self.assertTrue(json.loads(output.getvalue())['cleanup_proven'])

    def test_retry_reviews_failed_attempt_and_submits_a_fresh_job(self):
        """GUI retry checks real evidence and leaves the failed attempt in history."""
        with JobStore(self.ws) as store:
            self._running(store, True)
            store.transition(self.job, 'FAILED', error='STARTER_WORKER_FAILED')
            self._cleanup_report()
            with (patch.object(recovery, 'windows_boot_time', return_value=None),
                  patch('coordinator.native_execution.helpers',
                        return_value=(None, None, None, self._inspector(), None))):
                recovery.require_native_ownership_locked(store)
                self.assertTrue(store.status(self.job)['cleanup_proven'])
                # A second unresolved failure takes the GUI path independently.
                self.job = self.request['request_id'] = str(uuid.uuid4())
                self.run_path = 'state/jobs/starter_runs/' + self.job
                self.run_dir = self.ws / self.run_path
                self._running(store, True)
                store.transition(self.job, 'FAILED', error='STARTER_WORKER_FAILED')
                self._cleanup_report()
                self.assertEqual(retry_job(self.job, self.ws)['status'], 'SUBMITTED')
            self.assertTrue(store.status(self.job)['cleanup_proven'])
            self.assertEqual(store.status(self.job)['state'], 'FAILED')
            self.assertNotEqual(batch_status(self.ws)['jobs'][0]['job_id'], self.job)

    def test_queue_classifies_starter_before_export_has_a_path(self):
        """An accepted STARTER request identifies its environment while still queued."""
        with JobStore(self.ws) as store:
            store.accept(self.request)
        self.assertEqual(queue_rows(self.ws)[0]['source_format'], 'STARTER')

    def test_receipt_projects_device_errors_and_warnings_from_verified_status(self):
        """Present STARTER device messages and reject modification of a pinned status."""
        relative = 'state/jobs/starter/' + self.job
        status = self.ws / relative / 'STARTER_EXPORT_STATUS.json'
        atomic_json(status, {'schema': 'factory-starter-export-status-v1', 'worker': {'devices': [
            {'name': 'Drive fixture', 'errors': ['Synthetic COM error'], 'warnings': ['Synthetic warning']},
        ]}})
        receipt = {'request': self.request, 'result': {'starter_job_path': relative, 'files': [{
            'path': relative + '/' + status.name, 'sha256': digest(status), 'bytes': status.stat().st_size,
        }]}}
        problems, output = _evidence(self.ws, receipt)
        self.assertEqual(Path(output), status.parent)
        self.assertEqual([problem['object'] for problem in problems], ['Drive fixture'] * 2)
        self.assertIn('Synthetic COM error', problems[0]['reason'])
        self.assertIn('Synthetic warning', problems[1]['reason'])
        status.write_bytes(b'{}')
        with self.assertRaises(ValueError):
            _evidence(self.ws, receipt)

    def test_receipt_projects_xml_parse_problem_with_path_and_reason(self):
        """Job details use the pinned parse diagnostics even if the worker exited successfully."""
        directory = 'state/jobs/starter/' + self.job
        member = directory + '/STARTER_EXPORT_STATUS.json'
        path = self.ws / member
        relative_xml = 'xml/01_Fixture/Axis/ISymbol.xml'
        atomic_json(path, {'schema': 'factory-starter-export-status-v1',
                           'worker': {'ok': True, 'warnings': [f'Cannot read {relative_xml}']},
                           'parse_completeness': 'PARTIAL', 'parse_errors': [{
                               'device': 'Fixture', 'relative_path': relative_xml, 'stage': 'parameters',
                               'error_type': 'ParseError', 'message': 'no element found: line 1, column 9',
                           }]})
        receipt = {'request': self.request, 'result': {'starter_job_path': directory, 'files': [{
            'path': member, 'sha256': digest(path), 'bytes': path.stat().st_size,
        }]}}
        problems, output = _evidence(self.ws, receipt)
        self.assertEqual(Path(output), path.parent)
        self.assertEqual(problems[0]['object'], f'Fixture · {relative_xml}')
        self.assertIn('ParseError: no element found', problems[0]['reason'])
        self.assertIn('Cannot read', problems[1]['reason'])

    @unittest.skipUnless(os.name == 'nt', 'requires Windows pipes')
    def test_final_pipe_error_preserves_cleanup_evidence(self):
        """An unexpected pipe error after worker exit leaves cleanup evidence intact."""
        guardian = SimpleNamespace(
            started=True, exited=lambda: True, exit_code=lambda: 0, close=lambda: None,
            terminate_and_verify=lambda _: {
                'basis': 'OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL',
                'assigned_processes_terminated': True, 'job_process_ids_after': [],
            },
        )
        winjob = SimpleNamespace(WinJob=lambda _: guardian)
        memory = SimpleNamespace(system_memory=lambda: {
            'total_bytes': 16 * 1024**3, 'available_bytes': 8 * 1024**3,
        })
        updates = []
        with (patch.dict(sys.modules, {'resource_guard': memory}),
              patch('coordinator.native_execution.helpers',
                    return_value=(None, winjob, None, self._inspector(), None)),
              patch('coordinator.starter_export._start_starter_worker'),
              patch('_winapi.PeekNamedPipe', side_effect=OSError(0, 'synthetic pipe error', None, 6)) as peek):
            result = _run_starter_worker(
                'fixture-worker', [], self.root / self.job, self.ws,
                lambda **update: updates.append(update), lambda: False,
                self.run_dir / 'worker_progress.json', self.run_dir / 'stop', 10,
            )

        peek.assert_called_once()
        self.assertEqual(read_json(self.run_dir / 'OS_AFTER.json'), {'processes': []})
        self.assertIn({'native_cleanup_proven': True}, updates)
        self.assertTrue(result['cleanup_proven'])

    @unittest.skipUnless(os.name == 'nt', 'requires Windows Job Objects and 32-bit Windows PowerShell')
    def test_failed_worker_preserves_bounded_log_and_evidence_without_source_copy(self):
        """Run a synthetic x86 worker; a failure retains only bounded diagnostic files."""
        from coordinator.adapters.starter import StarterAdapter
        from coordinator.native_execution import helpers
        from coordinator.starter_export import execute_starter

        self.request['source']['container_manifest_sha256'] = starter_container_manifest(self.source)[1]
        self.request['delivery']['destination'] = str(self.root / 'delivery')
        (self.root / 'delivery').mkdir()
        atomic_json(self.ws / 'config/settings.json', {'schema': 'factory-settings-v1', 'allow_low_memory': True})
        package = self.root / 'package'
        script = package / 'native/starter/ExportStarterProject.ps1'
        script.parent.mkdir(parents=True)
        script.write_text(
            "param([string]$SpecPath)\n"
            "$spec = Get-Content -Raw -LiteralPath $SpecPath | ConvertFrom-Json\n"
            "if (!(Test-Path -LiteralPath $spec.copy_s7p)) { throw 'Fixture copy missing' }\n"
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            "for ($i = 0; $i -lt 256; $i++) { [Console]::WriteLine(('x' * 1024)) }\n"
            "[Console]::WriteLine('fixture stdout marker')\n"
            "[Console]::Error.WriteLine('fixture COM stderr marker ' + [char]0x0416)\n"
            "[IO.File]::WriteAllText($spec.status_json, '{\"ok\":false,\"errors\":[\"fixture COM failure\"]}')\n"
            "[IO.File]::WriteAllText($spec.progress_json, '{\"phase\":\"STARTER_CLOSING\"}')\n"
            "exit 1\n", encoding='ascii',
        )
        core, winjob, audit, _, review = helpers()
        registration = {'powershell_x86': str(powershell_x86()), 'dll_path': str(self.dcom.with_name('u7wscoax.dll'))}
        submit(self.request, self.ws)
        with (patch('coordinator.adapters.starter.validate_starter_environment'),
              patch('coordinator.starter_export.validate_starter_environment', return_value={'registration': registration}),
              patch('coordinator.native_execution.helpers', return_value=(core, winjob, audit, self._inspector(), review)),
              patch('coordinator.adapters.starter.execute_starter',
                    side_effect=lambda *args: execute_starter(*args, package_root=package)),
              JobStore(self.ws) as store):
            run_next(store, lambda request: StarterAdapter(self.ws))
            row = store.status(self.job)

        self.assertEqual(row['state'], 'FAILED')
        self.assertIn('fixture COM failure', row['details']['error'])
        self.assertTrue(row['cleanup_proven'])
        self.assertEqual(row['details']['starter_run_path'], self.run_path)
        self.assertFalse((self.ws / 'work/starter' / self.job).exists())
        self.assertEqual(self.source.read_bytes(), b'synthetic descriptor')
        names = ('OWNED_CLEANUP.json', 'worker_status.json', 'worker_progress.json', 'OS_BEFORE.json', 'OS_AFTER.json')
        for name in names:
            self.assertTrue((self.run_dir / name).is_file(), name)
        log_path = self.ws / 'logs/jobs' / (self.job + '.log')
        self.assertLessEqual(log_path.stat().st_size, 256 * 1024)
        tail = _job_log_tail(self.ws, self.job)
        self.assertIn('fixture stdout marker', tail)
        self.assertIn('fixture COM stderr marker Ж', tail)
        archive = build_diagnostic(self.job, self.ws, self.ws / 'logs/jobs/diagnostic.zip')
        with zipfile.ZipFile(archive) as contents:
            self.assertTrue(set(names) <= {Path(name).name for name in contents.namelist()})
            self.assertIn(b'fixture COM stderr marker', contents.read('logs/jobs/' + log_path.name))

    def test_inspect_portals_sets_utf8_and_decodes_cyrillic_and_non_utf8_bytes(self):
        """Process inspection must never return stdout=None under PYTHONUTF8=1 and OEM bytes."""
        from coordinator.native_execution import helpers
        _, _, _, inspector, _ = helpers()

        payload = json.dumps([
            {'ProcessId': 42, 'Name': 'fixture.exe', 'CommandLine': r'C:\Тестовая\Проект.s7p'},
        ], ensure_ascii=False).encode('utf-8-sig')
        captured = {}

        def fake_run(cmd, **kwargs):
            captured['cmd'] = cmd
            captured['kwargs'] = kwargs
            return SimpleNamespace(returncode=0, stdout=payload, stderr=b'')

        with patch.object(inspector.subprocess, 'run', side_effect=fake_run):
            snap = inspector.processes()
        self.assertIn('[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)', captured['cmd'][-1])
        self.assertNotIn('text', captured['kwargs'])
        self.assertEqual(snap['processes'][0]['CommandLine'], r'C:\Тестовая\Проект.s7p')

        # Even if a process emits invalid UTF-8 bytes, decoding must replace rather than yield NoneType.
        malformed = b'[{"ProcessId":7,"Name":"demo.exe","CommandLine":"C:\\\\\x80\x98.s7p"}]'
        with patch.object(inspector.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=malformed, stderr=b'')):
            snap_bad = inspector.processes()
        self.assertEqual(snap_bad['processes'][0]['ProcessId'], 7)
        self.assertIn('\ufffd', snap_bad['processes'][0]['CommandLine'])

    def test_windows_boot_time_decodes_bytes_without_text_mode(self):
        """windows_boot_time reads raw bytes safely without relying on subprocess text mode."""
        captured = {}

        def fake_run(cmd, **kwargs):
            captured['kwargs'] = kwargs
            return SimpleNamespace(returncode=0, stdout=b'\xef\xbb\xbf2026-12-01T05:00:00.0000000Z\r\n', stderr=b'')

        with (patch.object(recovery.os, 'name', 'nt'),
              patch('coordinator.classic_execution.powershell', return_value=Path('powershell.exe')),
              patch.object(recovery.subprocess, 'run', side_effect=fake_run)):
            boot = recovery.windows_boot_time()
        self.assertNotIn('text', captured['kwargs'])
        self.assertEqual(boot, datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc))

    def test_review_recovers_empty_terminated_job_when_live_pids_are_gone(self):
        """A timeout teardown race recovers only when prior Job PIDs and helpers are absent."""
        with JobStore(self.ws) as store, patch.object(recovery, 'windows_boot_time', return_value=None):
            self._running(store, True)
            store.transition(self.job, 'FAILED', error='RuntimeError:STARTER_TOTAL_TIMEOUT (900s)',
                             cleanup_proven=False, starter_work_cleanup_pending=True)
            work_dir = self.ws / 'work/starter' / self.job / 'copy'
            work_dir.mkdir(parents=True)
            (work_dir / 'Fixture.s7p').write_bytes(b'disposable')

            # Reject incomplete or non-terminated evidence before inspecting.
            bad_cases = [
                dict(assigned_processes_terminated=False, terminate_job_requested=False,
                     job_process_ids_before=[11111], job_process_ids_after=[]),
                dict(assigned_processes_terminated=False, terminate_job_requested=True,
                     job_process_ids_before=[], job_process_ids_after=[]),
                dict(assigned_processes_terminated=False, terminate_job_requested=True,
                     job_process_ids_before=[11111], job_process_ids_after=[11111]),
                dict(assigned_processes_terminated=False, terminate_job_requested=True,
                     job_process_ids_before=[11111], job_process_ids_after=None),
                dict(assigned_processes_terminated=False, terminate_job_requested=True,
                     job_process_ids_before=[11111], job_process_ids_after=[], error='synthetic'),
            ]
            for payload in bad_cases:
                with self.subTest(payload=payload):
                    self._cleanup_report(**payload)
                    self.assertFalse(recovery.review_starter_cleanup(self.ws, self.job, inspector=self._inspector()))

            # Valid teardown-race evidence.
            self._cleanup_report(
                assigned_processes_terminated=False,
                terminate_job_requested=True,
                job_process_ids_before=[11111, 22222],
                job_process_ids_after=[],
                watchdog_reason='TIMEOUT',
                worker_exit_code=124,
            )

            # Still blocked if any prior Job PID is still live in the OS process table.
            alive_pid_inspector = SimpleNamespace(processes=lambda: {'processes': [{
                'ProcessId': 11111, 'CreationDate': 'fixture-start',
                'Name': 'powershell.exe', 'ExecutablePath': r'C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe',
            }]})
            self.assertFalse(recovery.review_starter_cleanup(self.ws, self.job, inspector=alive_pid_inspector))

            # Still blocked if a STARTER helper process is alive even when prior PIDs are gone.
            self.assertFalse(recovery.review_starter_cleanup(
                self.ws, self.job, inspector=self._inspector(self.dcom.with_name('u7wdrfax.exe')),
            ))

            # Recovers once prior PIDs are absent and only zero or registered idle DCOM remains.
            self.assertTrue(recovery.review_starter_cleanup(self.ws, self.job, inspector=self._inspector(self.dcom)))
            row = store.status(self.job)
            self.assertEqual(row['state'], 'FAILED')
            self.assertTrue(row['cleanup_proven'])
            self.assertFalse((self.ws / 'work/starter' / self.job).exists())
            ref = row['details']['native_cleanup_review']
            proof = read_json(self.ws / ref['path'])
            self.assertEqual(proof['basis'], 'OWNED_JOB_EMPTY_AND_LIVE_PID_VERIFICATION')
            self.assertEqual(proof['verified_absent_job_pids'], [11111, 22222])
            recovery.require_native_ownership_locked(store)

    def test_winjob_terminate_and_verify_waits_for_process_handle_teardown(self):
        """terminate_and_verify must wait for hProcess signaling after Job PIDs clear."""
        from coordinator.native_execution import helpers
        _, winjob, _, _, _ = helpers()

        wait_calls = []

        class _FakeKernel:
            def __init__(self, responses, default=0):
                self._responses = list(responses)
                self._default = default

            def TerminateJobObject(self, handle, code):
                return 1

            def WaitForSingleObject(self, handle, timeout_ms):
                wait_calls.append(timeout_ms)
                if timeout_ms and self._default == 258:
                    import time
                    time.sleep(min(0.02, timeout_ms / 1000.0))
                return self._responses.pop(0) if self._responses else self._default

        # Simulate Windows rundown: PIDs empty immediately, first 0ms poll times out (258),
        # bounded wait sees handle signaled (0).
        job = object.__new__(winjob.WinJob)
        job.handle = 1
        job.started = True
        job.proc = SimpleNamespace(hProcess=2)
        job.k = _FakeKernel([258, 0])
        job.pids = lambda: []
        report = job.terminate_and_verify(1.0)
        self.assertTrue(report['assigned_processes_terminated'])
        self.assertEqual(report['job_process_ids_after'], [])
        self.assertGreaterEqual(len(wait_calls), 2)
        self.assertEqual(wait_calls[0], 0)
        self.assertGreater(wait_calls[1], 0)

        # If the process handle never signals before deadline, report false accurately.
        stuck = object.__new__(winjob.WinJob)
        stuck.handle = 1
        stuck.started = True
        stuck.proc = SimpleNamespace(hProcess=2)
        stuck.k = _FakeKernel([], default=258)
        stuck.pids = lambda: []
        stuck_report = stuck.terminate_and_verify(0.05)
        self.assertFalse(stuck_report['assigned_processes_terminated'])
        self.assertEqual(stuck_report['job_process_ids_after'], [])

        # On Windows, verify a real Job Object terminates and signals hProcess synchronously.
        if os.name == 'nt':
            real_job = winjob.WinJob(0)
            try:
                real_job.start(sys.executable, ['-c', 'import time; time.sleep(30)'], str(self.root))
                real_report = real_job.terminate_and_verify(5.0)
                self.assertTrue(real_report['assigned_processes_terminated'])
                self.assertEqual(real_report['job_process_ids_after'], [])
                self.assertTrue(real_job.exited())
            finally:
                real_job.close()
