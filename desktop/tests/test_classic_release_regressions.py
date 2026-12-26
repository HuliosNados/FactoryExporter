import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from coordinator.classic_legacy import legacy_request, record_legacy_canary, reserve_legacy_canary
from coordinator.files import atomic_json, digest, read_json
from coordinator.store import JobStore

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / 'dependencies/KT3'


class BatchCleanupWaitingTests(unittest.TestCase):
    def test_waits_for_known_classic_cleanup_and_honors_stop(self):
        from coordinator.recovery import wait_for_batch_classic_cleanup
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            job_id = str(uuid.uuid4())
            blocker = {'state': 'FAILED', 'job_id': str(uuid.uuid4()), 'details': {
                'error': 'RuntimeError:CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN'}}
            store = SimpleNamespace(workspace=root, next_job=lambda:job_id,
                                    request=lambda _: {'execution_kind':'NATIVE'},
                                    native_recovery_blockers=lambda:[blocker])
            with patch('coordinator.recovery.review_classic_cleanup',
                       side_effect=[ValueError('CLASSIC_PROCESS_INSPECTION_UNAVAILABLE'), ValueError('CLASSIC_CLEANUP_STILL_UNPROVEN'), {}]) as review:
                self.assertTrue(wait_for_batch_classic_cleanup(store))
                self.assertTrue(wait_for_batch_classic_cleanup(store))
                self.assertFalse(wait_for_batch_classic_cleanup(store))
                self.assertEqual(review.call_count, 3)
                atomic_json(root/'state/jobs/stop'/f'{job_id}.json', {'job_id':job_id})
                self.assertFalse(wait_for_batch_classic_cleanup(store))
                self.assertEqual(review.call_count, 3)


class QualifiedCanaryTests(unittest.TestCase):
    def test_first_verified_cache_skip_does_not_pin_the_rest_of_the_batch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            readiness = root/'config/classic/legacy_readiness.json'
            previous = str(uuid.uuid4())
            atomic_json(readiness, dict(legacy_bridge_sha256='bridge', qualification_id=previous,
                                        native_export_qualified=False, native_canary_still_required=True))
            with patch('coordinator.classic_legacy.legacy_bridge_pin', return_value='bridge'):
                reserve_legacy_canary(root, {'source':{'descriptor_id':'cached'}})
                cached = dict(native_calls=0, exported=8, cleanup_proven=True, source_mode='ORIGINAL',
                              bridge_sha256='bridge', qualification_id=previous, legacy_status='UNCHANGED',
                              source_descriptor_id='cached', job_path='work/cached')
                atomic_json(root/'work/cached/EXECUTION_PROOF.json', cached)
                self.assertFalse(record_legacy_canary(root, cached))
                self.assertFalse(read_json(readiness)['native_export_qualified'])
                self.assertNotEqual(read_json(readiness)['qualification_id'], previous)
                self.assertEqual(reserve_legacy_canary(root, {'source':{'descriptor_id':'next'}})
                                 ['canary_descriptor_id'], 'next')

    def test_second_project_keeps_verified_first_project_proof(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            proof = root / 'work/canary/EXECUTION_PROOF.json'
            profile_path = root / 'config/classic/legacy_readiness.json'
            first = dict(native_calls=1, exported=8, cleanup_proven=True, source_mode='ORIGINAL',
                         bridge_sha256='bridge', qualification_id='qualification',
                         source_descriptor_id='first', job_path='work/canary')
            atomic_json(proof, first)
            profile = dict(legacy_bridge_sha256='bridge', qualification_id='qualification',
                           canary_descriptor_id='first', native_export_qualified=True,
                           native_canary=dict(path='work/canary/EXECUTION_PROOF.json', sha256=digest(proof)))
            atomic_json(profile_path, profile)
            second = dict(first, source_descriptor_id='second', job_path='work/ordinary')
            initial = profile_path.read_bytes()
            with patch('coordinator.classic_legacy.legacy_bridge_pin', return_value='bridge'):
                self.assertFalse(record_legacy_canary(root, second))
                self.assertEqual(profile_path.read_bytes(), initial)
                atomic_json(proof, dict(first, exported=7))
                with self.assertRaisesRegex(ValueError, 'CANARY_CHANGED'):
                    record_legacy_canary(root, second)


class QueueIsolationTests(unittest.TestCase):
    def test_progress_ignores_only_transient_missing_or_sharing_error(self):
        from coordinator.classic_legacy import _read_legacy_progress
        sharing = PermissionError('shared snapshot busy')
        sharing.winerror = 32
        with patch('coordinator.classic_legacy.read_json',
                   side_effect=[FileNotFoundError(), sharing, {'progress': 2}, PermissionError('denied')]):
            self.assertIsNone(_read_legacy_progress(Path('progress.json')))
            self.assertIsNone(_read_legacy_progress(Path('progress.json')))
            self.assertEqual(_read_legacy_progress(Path('progress.json')), {'progress': 2})
            with self.assertRaisesRegex(PermissionError, 'denied'):
                _read_legacy_progress(Path('progress.json'))

    def test_cleanup_waits_only_after_owned_worker_exit_is_proved(self):
        from coordinator.classic_legacy import _wait_for_classic_cleanup
        from unittest.mock import Mock
        base = {'processes': []}
        with_process = {'processes': [dict(ProcessId=33, CreationDate='now', Name='s7-test.exe')]}
        with patch('time.sleep') as sleep:
            inspector = SimpleNamespace(processes=Mock(side_effect=[with_process,base]))
            self.assertEqual(_wait_for_classic_cleanup(inspector,base,True)[1],set())
            sleep.assert_called_once()
            sleep.reset_mock()
            inspector = SimpleNamespace(processes=Mock(return_value=with_process))
            self.assertEqual(_wait_for_classic_cleanup(inspector,base,False)[1],{(33,'now')})
            sleep.assert_not_called()

    def test_cleanup_ignores_only_alm_notification_at_siemens_install_path(self):
        from coordinator.classic_legacy import _wait_for_classic_cleanup
        root = r'C:\Program Files\Common Files'
        name = 'almsrvbubble64x.exe'
        alm = dict(ProcessId=33, CreationDate='now', Name=name,
                   ExecutablePath=root + r'\Siemens\SWS\almsrv\almsrvbubble64x.exe')
        unrelated = dict(alm, ProcessId=34, ExecutablePath=r'C:\Siemens\Other\almsrvbubble64x.exe')
        server = dict(ProcessId=35, CreationDate='now', Name='S7kafapx.exe')
        base = {'processes': []}
        with patch.dict(os.environ, {'CommonProgramW6432': root, 'CommonProgramFiles': root}):
            only_alm = {'processes': [alm]}
            after, blockers = _wait_for_classic_cleanup(
                SimpleNamespace(processes=lambda: only_alm), base, True, grace_seconds=0)
            self.assertEqual(blockers, set())
            self.assertEqual(after['processes'][0]['Name'], name)
            snapshot = {'processes': [alm, unrelated, server]}
            _, blockers = _wait_for_classic_cleanup(
                SimpleNamespace(processes=lambda: snapshot), base, True, grace_seconds=0)
            self.assertEqual(blockers, {(34, 'now'), (35, 'now')})

    def test_cleanup_reuses_qualified_step7_only_after_owned_worker_exit(self):
        from coordinator.classic_legacy import _wait_for_classic_cleanup
        base = {'processes': []}
        qualified = r'C:\Siemens\Step7\S7SKA\S7KAFAPX.EXE'
        server = dict(ProcessId=33, CreationDate='now', Name='S7kafapx.exe', ExecutablePath=qualified)
        foreign = dict(server, ProcessId=34, ExecutablePath=r'C:\Siemens\Other\S7KAFAPX.EXE')
        with patch('coordinator.classic_legacy.qualified_s7_server_path', return_value=qualified):
            stopped = lambda: True
            inspector = SimpleNamespace(processes=lambda: {'processes': [server]})
            self.assertEqual(_wait_for_classic_cleanup(inspector, base, True, stop_requested=stopped)[1], set())
            self.assertEqual(_wait_for_classic_cleanup(inspector, base, False, stop_requested=stopped)[1], {(33,'now')})
            inspector = SimpleNamespace(processes=lambda: {'processes': [foreign]})
            self.assertEqual(_wait_for_classic_cleanup(inspector, base, True, stop_requested=stopped)[1], {(34,'now')})
            inspector = SimpleNamespace(processes=lambda: {'processes': [server, foreign]})
            self.assertEqual(_wait_for_classic_cleanup(inspector, base, True, stop_requested=stopped)[1],
                             {(33,'now'), (34,'now')})

    @unittest.skipUnless(os.name == 'nt', 'Windows COM registry check')
    def test_qualified_s7_server_accepts_any_real_step7_build_without_hardcoded_hash(self):
        import winreg
        from contextlib import nullcontext
        from coordinator.classic_legacy import qualified_s7_server_path
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            server = root / 'S7SKA' / 's7kafapx.exe'
            server.parent.mkdir(parents=True)
            server.write_bytes(b'synthetic STEP 7 v5.7 SP2 build bytes - not home workstation hash')
            other = root / 'S7SKA' / 'other.exe'
            other.write_bytes(b'not s7 server')

            with patch.object(winreg, 'OpenKey', return_value=nullcontext(object())), \
                 patch.object(winreg, 'QueryValueEx', return_value=(f'"{server}" /Automation', winreg.REG_SZ)):
                self.assertEqual(qualified_s7_server_path(), server)

            with patch.object(winreg, 'OpenKey', return_value=nullcontext(object())), \
                 patch.object(winreg, 'QueryValueEx', return_value=(str(other), winreg.REG_SZ)):
                self.assertIsNone(qualified_s7_server_path())

            with patch.object(winreg, 'OpenKey', return_value=nullcontext(object())), \
                 patch.object(winreg, 'QueryValueEx', return_value=(str(root / 'missing/s7kafapx.exe'), winreg.REG_SZ)):
                self.assertIsNone(qualified_s7_server_path())
    def test_classic_cleanup_allows_delayed_exit_for_the_step7_com_server(self):
        from coordinator.classic_legacy import _wait_for_classic_cleanup
        from unittest.mock import Mock
        base = {'processes': []}
        helper = {'processes': [dict(ProcessId=33, CreationDate='now', Name='S7kafapx.exe')]}
        with patch('time.sleep'), patch('time.monotonic', side_effect=[0, 25]):
            inspector = SimpleNamespace(processes=Mock(side_effect=[helper, base]))
            notice = Mock()
            self.assertEqual(_wait_for_classic_cleanup(inspector, base, True, on_wait=notice)[1], set())
            notice.assert_called_once()
        inspector = SimpleNamespace(processes=Mock(return_value=helper))
        self.assertEqual(_wait_for_classic_cleanup(inspector, base, True, stop_requested=lambda:True)[1], {(33,'now')})

    def test_scoped_worker_leaves_earlier_unrelated_request_queued(self):
        from coordinator.batches import make_batch, submit_batch
        from coordinator.cli import adapter_for, demo_request
        from coordinator.client import submit
        from coordinator.runner import run_next
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first, selected = demo_request(1), demo_request(1)
            submit(first, root)
            batch = make_batch([selected])
            submit_batch(batch, root)
            with JobStore(root, batch_id=batch['batch_id']) as store:
                self.assertIsNotNone(run_next(store, lambda r: adapter_for(root, r)))
                self.assertEqual(store.status(selected['request_id'])['state'], 'SUCCEEDED')
                self.assertEqual(store.status(first['request_id'])['state'], 'QUEUED')
                self.assertIsNone(store.next_job())


    def test_reboot_requeues_only_interrupted_incremental_classic(self):
        from datetime import datetime, timedelta
        from coordinator.recovery import reconcile_locked
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'src/A.s7p'
            source.parent.mkdir(exist_ok=True)
            source.write_bytes(b'fixture')
            request = legacy_request({'path': str(source), 'metadata': {
                'classic_route':'LEGACY_ORIGINAL', 'com_log_path':str(source)}},
                destination=root/'out', mode='incremental')
            identifier = request['request_id']
            with JobStore(root) as store:
                store.accept(request)
                store.transition(identifier, 'PREPARING')
                row = store.transition(identifier, 'RUNNING', native_launch_attempted=True)
                last_update = datetime.fromisoformat(row['updated_utc'])
                with patch('coordinator.recovery.windows_boot_time',
                           return_value=last_update + timedelta(seconds=1), create=True):
                    reconcile_locked(store)
                    reconcile_locked(store)
                self.assertEqual(store.status(identifier)['state'], 'QUEUED')
                states = [event['state'] for event in store.events(identifier)]
                self.assertEqual(states[-2:], ['INTERRUPTED', 'QUEUED'])

    def test_restore_old_admission_only_requeues_unstarted_readiness_rows(self):
        from coordinator.batches import make_batch
        from coordinator.recovery import restore_unstarted_classic_admission
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'src/A.s7p'
            source.parent.mkdir()
            source.write_bytes(b'fixture')
            workspace = root/'workspace'
            workspace.mkdir()
            project = {'path': str(source), 'metadata': {
                'classic_route': 'LEGACY_ORIGINAL', 'com_log_path': str(source)}}
            requests = [legacy_request(project, destination=root/'output') for _ in range(3)]
            batch = make_batch(requests)
            with JobStore(workspace, batch_id=batch['batch_id']) as store:
                store.accept_batch(batch)
                for request, reason, launched in zip(requests, (
                    'CLASSIC_FIRST_PROJECT_ACCEPTANCE_PENDING',
                    'CLASSIC_SOURCE_CHANGED',
                    'CLASSIC_LEGACY_FRESH_READINESS_REQUIRED'), (False, False, True)):
                    identifier = request['request_id']
                    store.transition(identifier, 'PREPARING')
                    store.transition(identifier, 'BLOCKED', error='PREFLIGHT_BLOCKED',
                                     admission={'reasons': [reason], 'native_calls': 0},
                                     native_launch_attempted=launched)
                identifier = requests[0]['request_id']
                self.assertEqual(restore_unstarted_classic_admission(store), [identifier])
                self.assertEqual(restore_unstarted_classic_admission(store), [])
                self.assertEqual(store.next_job(), identifier)
                for request in requests[1:]:
                    self.assertEqual(store.status(request['request_id'])['state'], 'BLOCKED')
    def test_review_requires_confirmed_owned_exit_and_no_new_process(self):
        from coordinator.recovery import review_classic_cleanup
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'src/A.s7p'
            source.parent.mkdir()
            source.write_bytes(b'synthetic STEP7 fixture')
            workspace, output = root/'workspace', root/'out'
            workspace.mkdir()
            request = legacy_request({'path': str(source), 'metadata': {
                'classic_route':'LEGACY_ORIGINAL', 'com_log_path':str(source)}}, destination=output)
            identifier = request['request_id']
            relative = 'work/classic/legacy_rabcdef012345'
            job = workspace/relative
            old = dict(ProcessId=8, CreationDate='previous', Name='s7-service.exe')
            leaked = dict(ProcessId=10, CreationDate='new', Name='s7-test.exe')
            before, after = {'processes':[old]}, {'processes':[old,leaked]}
            owned = dict(assigned_processes_terminated=True, job_process_ids_after=[],
                         basis='OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL')
            atomic_json(job/'REQUEST.json', request)
            atomic_json(job/'OS_BEFORE.json', before)
            atomic_json(job/'OS_AFTER.json', after)
            atomic_json(job/'OWNED_PROCESS_CLEANUP.json', dict(owned, job_process_ids_after=[10]))
            atomic_json(job/'NATIVE_CLEANUP.json', dict(cleanup_proven=False,
                        unexpected_siemens_processes=[[10,'new']]))
            with JobStore(workspace) as store:
                store.accept(request)
                store.transition(identifier,'PREPARING')
                store.transition(identifier,'RUNNING',native_launch_attempted=True,classic_legacy_job_path=relative)
                store.transition(identifier,'FAILED',cleanup_proven=False,error='RuntimeError:CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN')
            with self.assertRaisesRegex(ValueError,'HISTORICAL_PROOF_REQUIRED'):
                review_classic_cleanup(workspace,identifier,inspector=SimpleNamespace(processes=lambda:before))
            atomic_json(job/'OWNED_PROCESS_CLEANUP.json', owned)
            with self.assertRaisesRegex(ValueError,'STILL_UNPROVEN'):
                review_classic_cleanup(workspace,identifier,inspector=SimpleNamespace(processes=lambda:after))
            inspector = SimpleNamespace(processes=lambda: None)
            with patch.object(inspector, 'processes', side_effect=subprocess.CalledProcessError(3221225786, 'powershell')):
                with self.assertRaisesRegex(ValueError, 'CLASSIC_PROCESS_INSPECTION_UNAVAILABLE'):
                    review_classic_cleanup(workspace, identifier, inspector=inspector)
            result = review_classic_cleanup(workspace,identifier,inspector=SimpleNamespace(processes=lambda:before))
            with JobStore(workspace) as store:
                self.assertFalse(store.native_recovery_required())
                status=store.status(identifier)
                self.assertEqual(status['state'],'FAILED')
                self.assertFalse(status['sealed'])
                self.assertEqual(status['details']['native_cleanup_review']['sha256'],result['sha256'])


@unittest.skipUnless(os.name == 'nt', 'Windows PowerShell 5.1 regression')
class PowerShellBoundaryTests(unittest.TestCase):
    def invoke(self, body, **extra):
        env = dict(os.environ, FE_FIXTURE_ENGINE=str(ENGINE), **extra)
        ps = Path(os.environ['SystemRoot']) / 'SysWOW64/WindowsPowerShell/v1.0/powershell.exe'
        return subprocess.run([str(ps), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                               '-Command', "$ErrorActionPreference='Stop';" + body],
                              env=env, capture_output=True, text=True, timeout=25)

    def test_phase1_writes_status_and_metadata_in_literal_destination(self):
        from coordinator.classic_legacy_overlay import write_runtime_scripts
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "Выгрузка [Цех] #1 & O'Neil"
            target.mkdir()
            runtime = write_runtime_scripts(root)
            run = self.invoke(
                "$tokens=$null;$errors=$null;"
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile("
                "$env:FE_FIXTURE_PHASE1,[ref]$tokens,[ref]$errors);"
                "if ($errors.Count) {throw ($errors | Out-String)};"
                "$metaFile=Join-Path $env:FE_FIXTURE_DEST metadata.csv;"
                "$statusFile=Join-Path $env:FE_FIXTURE_DEST status.csv;"
                "$meta=$status=@([pscustomobject]@{Block='DB42';Status='OK_PHASE1'});"
                "$writes=$ast.FindAll({param($n) $n -is [System.Management.Automation.Language.PipelineAst] "
                "-and $n.Extent.Text -match '(?s)^\\$(meta|status) \\|.*Export-Csv'},$true);"
                "if ($writes.Count -ne 2) {exit 9};"
                "foreach($n in $writes){. ([scriptblock]::Create($n.Extent.Text))};"
                "if ((Import-Csv -LiteralPath $metaFile).Block -ne 'DB42' -or "
                "(Import-Csv -LiteralPath $statusFile).Status -ne 'OK_PHASE1') {exit 10}",
                FE_FIXTURE_PHASE1=str(runtime['phase1']), FE_FIXTURE_DEST=str(target))
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_phase1_splits_awl_inside_literal_destination(self):
        self.verify_awl_split('Русский [Цех] & #2', 'utf-16')

    def test_phase1_preserves_cyrillic_in_awl_without_utf8_bom(self):
        self.verify_awl_split('fixture', 'utf-8')

    def test_phase1_exports_symbol_table_with_asc_extension_and_splits_symbolic_blocks(self):
        from coordinator.classic_legacy_overlay import write_runtime_scripts
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / 'out'
            target.mkdir()
            runtime = write_runtime_scripts(root)
            phase1_text = runtime['phase1'].read_text(encoding='utf-8-sig')
            supervisor_text = runtime['supervisor'].read_text(encoding='utf-8-sig')
            self.assertIn('.asc', phase1_text)
            self.assertIn('$sym.Export($symScratch)', phase1_text)
            self.assertIn('$blocks.GenerateSource($bulkScratch, 0)', phase1_text)
            self.assertIn('-StartupTimeoutSeconds 360 -ProjectTimeoutSeconds 360', supervisor_text)
            bulk = target / 'ALL_BLOCKS.awl'
            bulk.write_text(
                'FUNCTION_BLOCK "Motor_Ctrl"\nBEGIN\nNOP 0;\nEND_FUNCTION_BLOCK\n'
                'FUNCTION "Scale_Val" : VOID\nBEGIN\nNOP 0;\nEND_FUNCTION\n',
                encoding='utf-8',
            )
            sym = target / 'SYMBOL_TABLE.asc'
            sym.write_text(f"126,{'Motor_Ctrl':24}{'FB 13':12}{'FB 13':10}Motor\n", encoding='utf-16')
            run = self.invoke(
                "$tokens=$null;$errors=$null;"
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile("
                "$env:FE_FIXTURE_PHASE1,[ref]$tokens,[ref]$errors);"
                "if ($errors.Count) {throw ($errors | Out-String)};"
                "$nodes=$ast.FindAll({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
                "-and $n.Name -in @('ReadTextAuto','NormalizeBlockAddress','LoadSymbolBlockMap',"
                "'ResolveHeaderBlockId','GetEndMarker','SaveSplitBlock','SplitAggregate')},$false);"
                "foreach($n in $nodes){. ([scriptblock]::Create($n.Extent.Text))};"
                "$extra=@{'Scale_Val'='FC7'};"
                "$split=SplitAggregate $env:FE_FIXTURE_BULK $env:FE_FIXTURE_DEST $env:FE_FIXTURE_SYM $extra;"
                "if (-not $split.ContainsKey('FB13') -or -not $split.ContainsKey('FC7')) {throw 'Symbolic split failed'}",
                FE_FIXTURE_PHASE1=str(runtime['phase1']), FE_FIXTURE_DEST=str(target),
                FE_FIXTURE_BULK=str(bulk), FE_FIXTURE_SYM=str(sym))
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue((target / 'FB13.awl').is_file())
            self.assertTrue((target / 'FC7.awl').is_file())

    def verify_awl_split(self, name, encoding):
        from coordinator.classic_legacy_overlay import write_runtime_scripts
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / name
            target.mkdir()
            runtime = write_runtime_scripts(root)
            bulk = target / 'bulk.awl'
            bulk.write_text('DATA_BLOCK DB 42\n// Насос\nEND_DATA_BLOCK\n', encoding=encoding)
            run = self.invoke(
                "$tokens=$null;$errors=$null;"
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile("
                "$env:FE_FIXTURE_PHASE1,[ref]$tokens,[ref]$errors);"
                "if ($errors.Count) {throw ($errors | Out-String)};"
                "$nodes=$ast.FindAll({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
                "-and $n.Name -in @('ReadTextAuto','NormalizeBlockAddress','LoadSymbolBlockMap',"
                "'ResolveHeaderBlockId','GetEndMarker','SaveSplitBlock','SplitAggregate')},$false);"
                "foreach($n in $nodes){. ([scriptblock]::Create($n.Extent.Text))};"
                "$split=SplitAggregate $env:FE_FIXTURE_BULK $env:FE_FIXTURE_DEST "
                "(Join-Path $env:FE_FIXTURE_DEST 'symbols.asc');"
                "if (-not $split.ContainsKey('DB42')) {throw 'AWL was not split'}",
                FE_FIXTURE_PHASE1=str(runtime['phase1']), FE_FIXTURE_DEST=str(target), FE_FIXTURE_BULK=str(bulk))
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn('// Насос', (target / 'DB42.awl').read_text(encoding='utf-16'))

    def test_gate_returns_decision_when_report_contains_unassigned_program(self):
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / 'gate.py'
            script.write_text('print(\'{"allowed":true,"programs_per_plc":{"":1,"cpu":2}}\')',
                              encoding='ascii')
            run = self.invoke(
                ". (Join-Path $env:FE_FIXTURE_ENGINE scripts/Step7RunSafety.ps1);"
                "$d=Invoke-Step7SafetyJson $env:FE_FIXTURE_GATE @();"
                "if (-not $d.allowed) {exit 7}",
                FE_FIXTURE_GATE=str(script), FACTORY_PRIVATE_PYTHON=sys.executable)
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_exact_localized_blocks_folder_with_many_system_blocks(self):
        run = self.invoke(
            ". (Join-Path $env:FE_FIXTURE_ENGINE scripts/Step7ComCommon.ps1);"
            "Add-Type -TypeDefinition 'public class FEBlockFixture {"
            "public string Name = \"Bausteine\"; public object[] Next;"
            "public void GenerateSource() {} }';"
            "$system=@(1..93 | ForEach-Object {[pscustomobject]@{Name=\"SFC$_\"}});"
            "$user=@(1..34 | ForEach-Object {[pscustomobject]@{Name=\"DB$_\"}});"
            "$folder=[FEBlockFixture]::new();$folder.Next=$system+$user;"
            "$p=[pscustomobject]@{Name='Program';Next=@($folder)};"
            "$r=Resolve-Step7BlocksContainer -Program $p;"
            "if (-not $r.Valid -or $r.BlockMap.Count -ne 34) {throw $r.Reason};"
            "$p.Next=@($folder,$folder);"
            "if ((Resolve-Step7BlocksContainer -Program $p).Valid) {exit 8}")
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_retry_uses_new_directory_and_leaves_uncommitted_raw_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            old = Path(temp)/'aaaaaaaaaaaa'
            old.mkdir()
            (old/'previous.awl').write_bytes(b'previous interrupted attempt')
            run = self.invoke(
                ". (Join-Path (Split-Path (Split-Path $env:FE_FIXTURE_ENGINE)) native/classic/LegacyCommon.ps1);"
                "$new=New-LegacyAttemptOutput $env:FE_FIXTURE_PRIOR;"
                "if ($new -eq $env:FE_FIXTURE_PRIOR -or -not [IO.Directory]::Exists($new)) {exit 9};"
                "$new", FE_FIXTURE_PRIOR=str(old))
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(Path(run.stdout.strip()).parent, old.parent)
            self.assertEqual((old/'previous.awl').read_bytes(), b'previous interrupted attempt')

    def test_recovery_indexes_only_assigned_rows_without_losing_other_statuses(self):
        from coordinator.classic_legacy_overlay import write_runtime_scripts
        with tempfile.TemporaryDirectory() as temp:
            runtime = write_runtime_scripts(Path(temp))
            run = self.invoke(
                "$tokens=$null;$errors=$null;"
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile("
                "$env:FE_FIXTURE_RECOVERY,[ref]$tokens,[ref]$errors);"
                "if ($errors.Count) {throw ($errors | Out-String)};"
                "$nodes=$ast.FindAll({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
                "-and $n.Name -in @('Get-Step7ProgramIdentityKey','Get-Step7ItemKey','Get-ExpectedProgramCount')},$false);"
                "foreach($n in $nodes){. ([scriptblock]::Create($n.Extent.Text))};"
                "$loop=$ast.Find({param($n) $n -is [System.Management.Automation.Language.ForEachStatementAst] "
                "-and $n.Condition.Extent.Text -eq '$statusRows'},$false);"
                "$a=[pscustomobject]@{ControllerId='CPU';ProgramInstanceId='p1';Block='DB1'};"
                "$b=[pscustomobject]@{ControllerId='';ProgramInstanceId='p2';Block='DB1'};"
                "$statusRows=@($a,$b);$byKey=@{};"
                ". ([scriptblock]::Create($loop.Extent.Text));"
                "if ($byKey.Count -ne 1 -or $statusRows.Count -ne 2 -or "
                "(Get-ExpectedProgramCount $a $statusRows) -ne 1) {exit 9};"
                "try { $null=Get-Step7ItemKey $b; exit 10 } catch {"
                "if ($_.Exception.Message -ne 'FATAL_RECOVERY_IDENTITY_REQUIRED') {throw}};exit 0",
                FE_FIXTURE_RECOVERY=str(runtime['recovery']))
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_read_legacy_manifest_supports_multilingual_utf8_and_scoped_output_check(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            # Multi-language folder path (Cyrillic + German umlaut + Japanese) written as UTF-8 without BOM
            proj_dir = root / 'Цех_Übung_日本語' / 'Линия_1'
            proj_dir.mkdir(parents=True)
            s7p = proj_dir / 'Проект.s7p'
            s7p.write_bytes(b'synthetic-s7p')
            out_root = root / 'OutRoot'
            (out_root / 'unrelated_archive' / 'nested').mkdir(parents=True)
            (out_root / 'unrelated_archive' / 'nested' / 'other.txt').write_text('x', encoding='utf-8')
            job_dir = root / 'job'
            job_dir.mkdir()
            manifest_path = job_dir / 'manifest.json'
            manifest = {
                'schema': 'factory-classic-legacy-manifest-v1',
                'project': {
                    'ProjectKey': 'proj_utf8_01', 'AssetId': 'asset_utf8_01', 'AssetDisplay': 'Line 1',
                    'Shop': '', 'SourcePackage': '', 'OEM': '', 'Family': '', 'Role': 'PLC',
                    'ProjectType': 'STEP7_CLASSIC', 'ProjectName': 'Проект', 'Extension': '.s7p',
                    'OEMCode': '', 'ArchiveCandidate': False, 'Confidence': 'PROJECT_ONLY',
                    'ProjectPath': str(s7p), 'ProjectRoot': str(proj_dir), 'RelativePath': 'Проект.s7p',
                    'LastWriteTimeUtc': '2026-01-01T00:00:00+00:00', 'Bytes': 13,
                },
                'expected_log_path': str(proj_dir),
                'state_file': str(root / 'state.csv'),
                'stop_file': str(root / 'stop.json'),
                'progress_file': str(job_dir / 'progress.json'),
                'export_mode': 'incremental',
            }
            # Write UTF-8 WITHOUT BOM (same as Python atomic_json)
            atomic_json(manifest_path, manifest)
            common = ROOT / 'native/classic/LegacyCommon.ps1'
            run = self.invoke(
                ". $env:FE_COMMON;"
                "$m=Read-LegacyManifest -Path $env:FE_MANIFEST -Root $env:FE_ROOT -OutputRoot $env:FE_OUT;"
                "if ($m.project.ProjectName -ne 'Проект') { throw ('BAD_NAME:' + $m.project.ProjectName) }",
                FE_COMMON=str(common),
                FE_MANIFEST=str(manifest_path),
                FE_ROOT=str(proj_dir),
                FE_OUT=str(out_root),
            )
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_legacy_common_repairs_pythonw_for_safety_gate(self):
        pythonw = Path(sys.executable).with_name('pythonw.exe')
        if not pythonw.is_file():
            self.skipTest('pythonw.exe is not present alongside this interpreter')
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / 'gate.py'
            script.write_text('print(\'{"allowed":true,"status":"DONE_STEP7"}\')', encoding='ascii')
            common = ROOT / 'native/classic/LegacyCommon.ps1'
            run = self.invoke(
                ". (Join-Path $env:FE_FIXTURE_ENGINE scripts/Step7RunSafety.ps1);"
                ". $env:FE_COMMON;"
                "$d=Invoke-Step7SafetyJson $env:FE_FIXTURE_GATE @();"
                "if (-not $d.allowed) {exit 7}",
                FE_COMMON=str(common),
                FE_FIXTURE_GATE=str(script),
                FACTORY_PRIVATE_PYTHON=str(pythonw),
            )
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_hierarchy_excludes_colliding_non_s7_objects_and_rejects_s7_collisions(self):
        from coordinator.classic_legacy_overlay import write_runtime_scripts
        with tempfile.TemporaryDirectory() as temp:
            runtime = write_runtime_scripts(Path(temp))
            self.assertIn('$identityByIndex.ContainsKey($pi)', runtime['phase1'].read_text(encoding='utf-8-sig'))
            common = ROOT / 'native/classic/LegacyCommon.ps1'
            script = (
                ". (Join-Path $env:FE_FIXTURE_ENGINE scripts/Step7ComCommon.ps1);"
                ". $env:FE_COMMON;"
                "function New-Coll($items){"
                "  $c=[pscustomobject]@{Count=$items.Count;_i=@($items)};"
                "  $c | Add-Member -MemberType ScriptMethod -Name Item -Value {param($k) $this._i[$k-1]};"
                "  return $c"
                "};"
                "function New-Prog($proj,$name,$logPath,$modName,$modLog,$blocks){"
                "  $mod=[pscustomobject]@{Name=$modName;LogPath=$modLog;OrderNumber=''};"
                "  $bItems=@($blocks | ForEach-Object {[pscustomobject]@{Name=$_}});"
                "  $folder=[pscustomobject]@{Name='Bausteine';Next=(New-Coll $bItems)};"
                "  [pscustomobject]@{Name=$name;LogPath=$logPath;Parent=$proj;Module=$mod;Next=(New-Coll @($folder))}"
                "};"
                "$proj=[pscustomobject]@{Name='21461-466'};"
                "$hmi1=New-Prog $proj 'Programm(9)' 'Stationmanager\\Programm(9)' 'Stationmanager' 'Stationmanager' @('SDB');"
                "$hmi2=New-Prog $proj 'Programm(9)' 'Stationmanager\\Programm(9)' 'Stationmanager' 'Stationmanager' @('SDB');"
                "$plc=New-Prog $proj 'S7-Programm' '21461-466\\PLC1\\CPU 412-2 DP\\S7-Programm' 'CPU 412-2 DP' '21461-466\\PLC1\\CPU 412-2 DP' @('OB1','DB1','FC1');"
                "$proj | Add-Member -NotePropertyName Programs -NotePropertyValue (New-Coll @($hmi1,$hmi2,$plc)) -Force;"
                "$inv=@(Get-Step7HierarchyInventory -Project $proj -IdentityVersion 4);"
                "if ($inv.Count -ne 1 -or $inv[0].ProgramName -ne 'S7-Programm' -or $inv[0].ProgramIndex -ne 3) { throw ('BAD_INV:' + ($inv | ConvertTo-Json -Compress)) };"
                "$plcDup=New-Prog $proj 'S7-Programm' '21461-466\\PLC1\\CPU 412-2 DP\\S7-Programm' 'CPU 412-2 DP' '21461-466\\PLC1\\CPU 412-2 DP' @('OB1','DB1');"
                "$proj.Programs = New-Coll @($plc,$plcDup);"
                "$threw=$false; try { $null=Get-Step7HierarchyInventory -Project $proj -IdentityVersion 4 } catch { $threw=($_.Exception.Message -like 'FATAL_IDENTITY_COLLISION*') };"
                "if (-not $threw) { throw 'REAL_S7_COLLISION_ALLOWED' };"
                "$mixedNonS7=New-Prog $proj 'S7-Programm' '21461-466\\PLC1\\CPU 412-2 DP\\S7-Programm' 'CPU 412-2 DP' '21461-466\\PLC1\\CPU 412-2 DP' @();"
                "$proj.Programs = New-Coll @($plc,$mixedNonS7);"
                "$threw=$false; try { $null=Get-Step7HierarchyInventory -Project $proj -IdentityVersion 4 } catch { $threw=($_.Exception.Message -like 'FATAL_IDENTITY_COLLISION*') };"
                "if (-not $threw) { throw 'MIXED_S7_COLLISION_ALLOWED' };"
                "exit 0"
            )
            run = self.invoke(script, FE_COMMON=str(common))
            self.assertEqual(run.returncode, 0, run.stderr)
