import tempfile
import unittest
from pathlib import Path
import uuid
from unittest.mock import patch

from coordinator.cli import adapter_for, demo_request
from coordinator.adapters.tia_v17 import TiaV17Adapter, SUPPLEMENT_TOPICS, interrupted_export, progress_reader, native_open_issue, native_limits
from coordinator.adapters.base import StopRequested
from coordinator.contracts import validate_request
from coordinator.files import atomic_json, digest
from coordinator.recovery import reconcile_locked, require_native_ownership_locked
from coordinator.store import JobStore
from factory_desktop.services.coordinator_jobs import bound_project_request


class TiaV17RouteTests(unittest.TestCase):
    def test_large_v17_projects_get_more_time_without_relaxing_stalled_operations(self):
        full = native_limits(16 * 1024**3, supplementary=False)
        extra = native_limits(16 * 1024**3, supplementary=True)
        self.assertEqual(full['worker_total_timeout_seconds'], 3600)
        self.assertEqual(extra['worker_total_timeout_seconds'], 300)
        for policy in (full, extra):
            self.assertEqual(policy['worker_open_timeout_seconds'], 180)
            self.assertEqual(policy['worker_operation_timeout_seconds'], 60)
            self.assertEqual(policy['worker_job_memory_max_bytes'], 10_000_000_000)
    def test_recognizes_open_refusal_without_labeling_it_corrupt(self):
        with tempfile.TemporaryDirectory() as prefix:
            path = Path(prefix)
            (path/'errors.jsonl').write_bytes(
                b'{"status":"OPEN_FAILED","message":"Required project elements are missing."}\n')
            self.assertEqual(native_open_issue(path), 'TIA_V17_REQUIRED_ELEMENTS_MISSING')
            (path/'errors.jsonl').write_bytes(b'{"status":"EXPORT_FAILED","message":"Required project elements are missing."}\n')
            self.assertIsNone(native_open_issue(path))

    def test_nested_open_issues_have_specific_causes_and_do_not_classify_export_errors(self):
        import json
        cases={'The project must be upgraded.':'TIA_PROJECT_UPGRADE_REQUIRED',
               'Compatibility error.':'TIA_PROJECT_INCOMPATIBLE',
               'The specified path C:/long/source (155 character) is too long. A maximum of 143 characters is allowed.':'TIA_PROJECT_PATH_TOO_LONG',
               'The path is too long. Maximum permitted length is 143 characters.':'TIA_PROJECT_PATH_TOO_LONG'}
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)
            for message,expected in cases.items():
                with self.subTest(expected=expected):
                    (path/'errors.jsonl').write_text(json.dumps(dict(status='OPEN_FAILED',message=message))+'\n',encoding='utf-8')
                    self.assertEqual(native_open_issue(path),expected)
                    (path/'errors.jsonl').write_text(json.dumps(dict(status='EXPORT_FAILED',message=message))+'\n',encoding='utf-8')
                    self.assertIsNone(native_open_issue(path))

    def test_timeout_does_not_replay_successful_prefix(self):
        adapter=TiaV17Adapter(Path.cwd())
        original={'limit_reason':'TOTAL_TIMEOUT','verified_objects':['kept'],'classified':{}}
        with patch.object(adapter,'_execute_topic',return_value=original) as execute:
            result=adapter.execute({'source':{'exact_version':'17'}},lambda **_:None,lambda:False)
        self.assertEqual(execute.call_count,1)
        self.assertEqual(result['verified_objects'],['kept'])
    def test_only_data_phase_timeout_can_publish_verified_partial_files(self):
        for phase in ('PORTAL_START', 'OPEN', None):
            self.assertFalse(interrupted_export({'timed_out': True, 'active_operation': {'phase': phase}}))
        self.assertTrue(interrupted_export({'timed_out': True, 'active_operation': {'phase': 'EXPORT'}}))
        self.assertFalse(interrupted_export({'timed_out': False, 'stopped': True, 'active_operation': {'phase': 'EXPORT'}}))

    def test_memory_fallback_keeps_first_results_and_runs_topics_in_order(self):
        adapter = TiaV17Adapter(Path.cwd())
        scopes = []

        def execute(_req, _emit, _stop, *, topic=None):
            scopes.append(topic)
            adapter.native_calls += 1
            return {'limit_reason': None if topic else 'JOB_MEMORY_EARLY_STOP_THRESHOLD',
                    'files': [topic or 'full'], 'reports': [topic or 'full'], 'partial_cax_files': [],
                    'verified_objects': ['first', topic] if topic else ['first'],
                    'classified': {}}

        with patch.object(adapter, '_execute_topic', side_effect=execute):
            result = adapter.execute({}, lambda **_: None, lambda: False)
        self.assertEqual(scopes, [None, *SUPPLEMENT_TOPICS])
        self.assertEqual(result['native_calls'], len(scopes))
        self.assertEqual(result['classified']['succeeded'], len(scopes))
        self.assertEqual(result['files'], ['full', *SUPPLEMENT_TOPICS])

    def test_stop_during_memory_fallback_does_not_start_next_scope(self):
        adapter = TiaV17Adapter(Path.cwd())
        with patch.object(adapter, '_execute_topic', side_effect=[
            {'limit_reason': 'JOB_MEMORY_EARLY_STOP_THRESHOLD'}, StopRequested('stopped')
        ]) as execute, self.assertRaisesRegex(StopRequested, 'stopped'):
            adapter.execute({}, lambda **_: None, lambda: False)
        self.assertEqual(execute.call_count, 2)

    def test_progress_reads_only_complete_lines_and_reports_current_stage(self):
        with tempfile.TemporaryDirectory() as prefix:
            job = Path(prefix)
            events = job / 'objects.jsonl'
            transitions = []
            progress = progress_reader(job, lambda **details: transitions.append(details))
            operation = {'phase': 'EXPORT', 'native_path': '/Project/Items[1]',
                         'object_record': {'name': 'Экран 1'}}
            events.write_bytes(b'{"object_id":"first","status":"EXPORTED"}\n{"sta')
            progress(operation)
            self.assertEqual(transitions[-1]['exported'], 1)
            self.assertEqual(transitions[-1]['current_object'], 'Экран 1')
            with events.open('ab') as stream:
                stream.write(b'tus":"INVENTORIED_ONLY","object_id":"second"}\n')
            progress(operation)
            self.assertEqual(transitions[-1]['processed'], 2)
            self.assertEqual(transitions[-1]['exported'], 1)

    def test_prelaunch_interruption_preserves_queue_and_allows_manual_retry(self):
        with tempfile.TemporaryDirectory() as prefix, JobStore(Path(prefix)) as store:
            req = self.queued_request(Path(prefix))
            store.accept(req)
            store.transition(req['request_id'], 'PREPARING', native_launch_attempted=False)
            result = reconcile_locked(store)[0]
            self.assertEqual(result['state'], 'INTERRUPTED')
            self.assertTrue(result['cleanup_proven'])
            self.assertIsNone(require_native_ownership_locked(store))

    def test_inflight_interruption_releases_only_after_owned_cleanup_proof(self):
        with tempfile.TemporaryDirectory() as prefix, JobStore(Path(prefix)) as store:
            req = self.queued_request(Path(prefix))
            store.accept(req)
            store.transition(req['request_id'], 'PREPARING', native_launch_attempted=False)
            store.transition(req['request_id'], 'RUNNING', native_launch_attempted=True,
                             tia_native_run='KT4_TIA_LAB/runs/n0123456789ab')
            with patch('coordinator.recovery.windows_boot_time', return_value=None):
                result = reconcile_locked(store)[0]
            self.assertEqual(result['state'], 'INTERRUPTED')
            self.assertFalse(result['cleanup_proven'])

    @staticmethod
    def queued_request(root):
        base = demo_request()
        return validate_request({**base, 'schema': 'factory-job-request-v3', 'profile': 'TIA_V17_PROJECT',
            'request_id': str(uuid.uuid4()), 'execution_kind': 'NATIVE',
            'selection': [{'object_id': 'TIA_V17_ENTIRE_PROJECT', 'owner': 'PROJECT_SCOPE', 'software': 'TIA_PORTAL'}],
            'source': {**base['source'], 'format': 'TIA_PORTAL', 'exact_version': '17',
                       'path': str(root/'Fixture.ap17')}})

    def test_reviewed_v17_project_uses_full_project_adapter(self):
        with tempfile.TemporaryDirectory() as prefix:
            root = Path(prefix)
            source = root / 'Машина №2' / 'Программа 17.ap17'
            source.parent.mkdir()
            source.write_bytes(b'test fixture')
            (source.parent / 'System').mkdir()
            (source.parent / 'System/PEData.plf').write_bytes(b'fixture data')
            binding = {'AssetUuid': demo_request()['identity']['asset_uuid'], 'ProjectKey': 'fixture-v17',
                       'ProjectPath': str(source), 'BindingStatus': 'REVIEWED'}
            registry, bindings = root / 'registry.csv', root / 'bindings.csv'
            registry.write_text(f"AssetUuid,Status\n{binding['AssetUuid']},ACTIVE\n", encoding='utf-8')
            bindings.write_text(','.join(binding)+'\n'+','.join(binding.values())+'\n', encoding='utf-8')
            atomic_json(root / 'config/classic/identity.json', {name: {'path': file.name, 'sha256': digest(file)}
                         for name, file in [('registry', registry), ('bindings', bindings)]})
            row = {'family': 'TIA', 'format': 'TIA_PORTAL', 'version': '17', 'path': str(source),
                   'name': source.stem, 'source_hash': digest(source), 'descriptor_id': binding['ProjectKey'],
                   'asset_uuid': binding['AssetUuid'], 'identity_status': 'REVIEWED'}
            req = bound_project_request(row, root)
            self.assertEqual(req['profile'], 'TIA_V17_PROJECT')
            self.assertEqual(validate_request(req), req)
            self.assertEqual(type(adapter_for(root, req)).__name__, 'TiaV17Adapter')
            self.assertTrue(req['source']['container_manifest_sha256'])
            req['source']['exact_version'] = '16'
            with self.assertRaisesRegex(ValueError, 'TIA_V17'):
                validate_request(req)

    def test_direct_manifest_preserves_project_data_and_excludes_portal_sidecars(self):
        from coordinator.tia_v17 import direct_source_manifest
        import os
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'Проект.ap17'
            path.write_bytes(b'project')
            (path.parent / 'System').mkdir()
            data = path.parent / 'System/PEData.plf'
            data.write_bytes(b'data')
            first = direct_source_manifest(path)['direct_source_sha256']
            (path.parent / 'System/~PEData.1').write_bytes(b'temporary')
            (path.parent / 'System/~PEData.2').write_bytes(b'rotating temporary')
            path.with_suffix('.info').write_bytes(b'vendor metadata')
            index = path.parent / 'IM/SearchIndex'
            index.mkdir(parents=True)
            (index / 'segments.gen').write_bytes(b'vendor index')
            os.utime(data, ns=(data.stat().st_atime_ns, data.stat().st_mtime_ns + 10**9))
            self.assertEqual(first, direct_source_manifest(path)['direct_source_sha256'])
            (path.parent / 'unrelated.info').write_bytes(b'other data')
            self.assertNotEqual(first, direct_source_manifest(path)['direct_source_sha256'])

    def test_all_portal_generations_route_reviewed_projects_to_the_queue_adapter(self):
        examples = ('13', '14', '15', '15.1', '16', '17')
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            for generation in examples:
                project = workspace / generation / ('fixture.ap' + generation.replace('.', '_'))
                (project.parent / 'System').mkdir(parents=True)
                (project.parent / 'System/PEData.plf').write_bytes(b'fixture')
                project.write_bytes(b'descriptor')
                row = {'format': 'TIA_PORTAL', 'version': generation, 'path': str(project),
                       'identity_status': 'REVIEWED', 'descriptor_id': 'fixture',
                       'asset_uuid': demo_request()['identity']['asset_uuid'], 'source_hash': digest(project)}
                with self.subTest(generation=generation), patch('coordinator.tia_v17.reviewed_source'):
                    request = bound_project_request(row, workspace)
                    self.assertEqual(request['source']['exact_version'], generation)
                    self.assertIsInstance(adapter_for(workspace, request), TiaV17Adapter)
                    request['source']['path'] = str(project.with_suffix('.zap16'))
                    with self.assertRaises(ValueError):
                        validate_request(request)
    def test_v15_may_create_device_folder_metadata_but_existing_bytes_are_verified(self):
        from coordinator.tia_v17 import direct_source_manifest, verify_direct_source
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'Fixture.ap15'
            path.write_bytes(b'project')
            before = direct_source_manifest(path)
            generated = path.parent / 'IM/HMI/DeviceFolders.dat'
            generated.parent.mkdir(parents=True)
            generated.write_bytes(b'generated')
            self.assertTrue(verify_direct_source(before, path)['source_unchanged'])
            opened = direct_source_manifest(path)
            generated.write_bytes(b'changed')
            self.assertFalse(verify_direct_source(opened, path)['source_unchanged'])
    def test_api_discovery_does_not_use_compatibility_dlls_from_a_newer_portal(self):
        from coordinator.tia_v17 import discover_api_directories
        with tempfile.TemporaryDirectory() as temp:
            automation = Path(temp)
            for portal, versions in [('Portal V15_1', ('V15.1',)),
                                     ('Portal V16', ('V15.1', 'V16'))]:
                root = automation / portal
                (root / 'Bin').mkdir(parents=True)
                (root / 'Bin/Siemens.Automation.Portal.exe').touch()
                for version in versions:
                    api = root / 'PublicAPI' / version
                    api.mkdir(parents=True)
                    for file in ('Siemens.Engineering.dll', 'Siemens.Engineering.Hmi.dll'):
                        (api / file).touch()
            result = discover_api_directories([automation])
            self.assertEqual(result['15.1'], automation / 'Portal V15_1/PublicAPI/V15.1')
            self.assertEqual(result['16'], automation / 'Portal V16/PublicAPI/V16')

    def test_bulk_progress_counts_a_discovered_and_exported_object_once(self):
        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp)
            changes = []
            reader = progress_reader(job, lambda **kw: changes.append(kw), bulk=True)
            (job / 'bulk_object_observations.jsonl').write_bytes(
                b'{"object_id":"a","status":"INVENTORIED_ONLY"}\n'
                b'{"object_id":"a","status":"EXPORTED"}\n')
            reader({'phase': 'EXPORT', 'native_path': '/PLC/Blocks'})
            self.assertEqual((changes[-1]['processed'], changes[-1]['exported']), (1, 1))
    def test_direct_worker_payload_names_the_original_descriptor(self):
        from coordinator.tia_v17 import direct_open_payload
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.ap17'
            path.write_bytes(b'fixture')
            self.assertEqual(direct_open_payload(path), {
                'source_path': str(path.resolve()), 'source_mode': 'ORIGINAL',
                'copy_open_mode': 'PRIMARY',
            })

    def test_live_public_counts_deduplicate_transitions_and_exclude_known_protected(self):
        import json
        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp); changes = []
            rows = [dict(object_id='a', status='INVENTORIED_ONLY'),
                    dict(object_id='a', status='EXPORTED'),
                    dict(object_id='p', status='EXPORTED', know_how_protected=True),
                    dict(object_id='f', status='EXPORT_FAILED'),
                    dict(object_id='f', status='EXPORT_FAILED'),
                    dict(object_id='s', status='UNSUPPORTED')]
            (job/'objects.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows), encoding='utf-8')
            progress_reader(job, lambda **kw: changes.append(kw))({'phase':'EXPORT','native_path':'/PLC'})
            last = changes[-1]
            self.assertEqual(last['processed'], 4)
            counts = last['tia_public_counts']
            self.assertEqual((counts['success'], counts['errors'], counts['skipped'], counts['protected_excluded']), (1,1,1,1))
            self.assertIsNone(counts['total']); self.assertIsNone(counts['remaining'])
            self.assertEqual(counts['evidence'], 'OBSERVED_NATIVE_JOURNAL')

    def test_native_payload_rejects_long_parent_before_launch_instead_of_using_windows_alias(self):
        from coordinator.tia_v17 import direct_open_payload
        from coordinator.files import no_links
        with tempfile.TemporaryDirectory() as temp:
            folder=no_links(temp)/('long_'+'x'*90)/('nested_'+'x'*50)
            folder.mkdir(parents=True);path=folder/'fixture.ap15_1';path.write_bytes(b'fixture')
            with patch('coordinator.tia_paths.select_open_path',side_effect=AssertionError('Siemens rejected aliases')):
                with self.assertRaisesRegex(ValueError,'TIA_PROJECT_PATH_TOO_LONG'):
                    direct_open_payload(path)

    def test_v151_generated_device_folder_metadata_matches_v15_policy(self):
        from coordinator.tia_v17 import direct_source_manifest, verify_direct_source
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'Fixture.ap15_1'; path.write_bytes(b'fixture')
            before=direct_source_manifest(path)
            generated=path.parent/'IM/HMI/DeviceFolders.dat'; generated.parent.mkdir(parents=True)
            generated.write_bytes(b'generated')
            self.assertTrue(verify_direct_source(before,path)['source_unchanged'])
            before_existing=direct_source_manifest(path); generated.write_bytes(b'changed')
            self.assertFalse(verify_direct_source(before_existing,path)['source_unchanged'])

    def test_direct_path_proof_rejects_identical_bytes_in_another_container(self):
        from coordinator.tia_v17 import direct_path_matches
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'project.ap17'; path.write_bytes(b'same')
            second=Path(temp)/'other'; second.mkdir(); other=second/path.name; other.write_bytes(b'same')
            payload=dict(source_mode='ORIGINAL',source_path=str(path))
            self.assertTrue(direct_path_matches(str(path),payload,str(path).upper()))
            self.assertFalse(direct_path_matches(str(path),payload,str(other)))
            self.assertFalse(direct_path_matches(str(path),{**payload,'source_original_path':str(other)},str(path)))
    def test_display_hint_does_not_promote_a_local_project_to_physical_identity(self):
        with tempfile.TemporaryDirectory() as prefix:
            source = Path(prefix) / 'KM2.ap17'
            source.write_bytes(b'fixture')
            (source.parent/'System').mkdir()
            (source.parent/'System/PEData.plf').write_bytes(b'synthetic project data')
            candidate = {'format': 'TIA_PORTAL', 'family': 'TIA', 'version': '17', 'path': str(source),
                         'name': source.stem, 'source_hash': digest(source), 'identity_status': 'PROJECT_ONLY'}
            request=bound_project_request(candidate,Path(prefix))
            self.assertEqual(request['identity']['scope'],'PROJECT_ONLY')
            self.assertNotIn('asset_uuid',request['identity'])

    def test_project_bulk_observations_projects_monotonic_transitions_and_fails_closed(self):
        import json
        from coordinator.adapters.tia_v17 import project_bulk_observations
        from coordinator.files import read_json

        base = dict(
            descriptor_id='d1', object_id='obj-1', native_type='FB', native_path='/PLC/FB1',
            parent_id='plc', station_id='st1', controller_or_hmi_id='cpu1',
            program_instance_id='prog1', role='BLOCK', name='FB1',
        )
        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp)
            lines = [
                dict(base, status='INVENTORIED_ONLY'),
                dict(base, status='EXPORTED', raw_exports=['raw/FB1.xml']),
                # Late duplicate discovery read after final observation is ignored.
                dict(base, status='INVENTORIED_ONLY'),
            ]
            (job / 'bulk_object_observations.jsonl').write_text(
                ''.join(json.dumps(r) + '\n' for r in lines), encoding='utf-8'
            )
            project_bulk_observations(job)
            canonical_rows = [json.loads(line) for line in (job / 'objects.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(canonical_rows), 1)
            self.assertEqual(canonical_rows[0]['status'], 'EXPORTED')
            proof = read_json(job / 'BULK_OBJECT_PROJECTION.json')
            self.assertEqual(proof['objects'], 1)
            self.assertEqual(proof['transitions'], 1)
            self.assertEqual(proof['original_sha256'], digest(job / 'bulk_object_observations.jsonl'))
            self.assertEqual(proof['projected_sha256'], digest(job / 'objects.jsonl'))

        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp)
            (job / 'bulk_object_observations.jsonl').write_text(
                json.dumps(dict(base, status='INVENTORIED_ONLY')) + '\n'
                + json.dumps(dict(base, name='RENAMED', status='EXPORTED')) + '\n',
                encoding='utf-8',
            )
            with self.assertRaisesRegex(ValueError, 'BULK_OBSERVATION_IDENTITY_CHANGED'):
                project_bulk_observations(job)

        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp)
            (job / 'bulk_object_observations.jsonl').write_text(
                json.dumps(dict(base, status='EXPORTED')) + '\n'
                + json.dumps(dict(base, status='EXPORT_FAILED')) + '\n',
                encoding='utf-8',
            )
            with self.assertRaisesRegex(ValueError, 'BULK_TWO_FINAL_OBSERVATIONS'):
                project_bulk_observations(job)

    def test_tia_v17_cleanup_recovery_uses_actual_store_workspace_not_c3_workspace(self):
        from coordinator.tia_v17 import direct_source_manifest
        with tempfile.TemporaryDirectory() as prefix:
            root = Path(prefix).resolve()
            workspace = root / 'isolated_workspace'
            workspace.mkdir()
            source = root / 'source_project/Fixture.ap17'
            source.parent.mkdir()
            source.write_bytes(b'fixture')
            (source.parent / 'System').mkdir()
            (source.parent / 'System/PEData.plf').write_bytes(b'data')
            before = direct_source_manifest(source)
            req = self.queued_request(root)
            req['source'].update(
                path=str(source),
                expected_sha256=digest(source),
                container_manifest_sha256=before['direct_source_sha256'],
            )
            run_rel = 'KT4_TIA_LAB/runs/n0123456789ab'
            run_dir = workspace / run_rel
            run_dir.mkdir(parents=True)
            atomic_json(run_dir / 'request.json', {
                'source_mode': 'ORIGINAL',
                'source_path': str(source),
                'descriptor_id': req['source']['descriptor_id'],
                'descriptor_sha256': req['source']['expected_sha256'],
            })
            atomic_json(run_dir / 'SOURCE_BEFORE.json', before)
            atomic_json(run_dir / 'WATCHDOG_CLEANUP.json', {
                'assigned_processes_terminated': True,
                'job_process_ids_after': [],
                'pre_registration_portal_cleanup_unknown': False,
            })
            with JobStore(workspace) as store:
                store.accept(req)
                store.transition(req['request_id'], 'PREPARING', native_launch_attempted=False)
                store.transition(req['request_id'], 'RUNNING', native_launch_attempted=True, tia_native_run=run_rel)
                with patch('coordinator.recovery.windows_boot_time', return_value=None):
                    result = reconcile_locked(store)[0]
                self.assertEqual(result['state'], 'INTERRUPTED')
                self.assertTrue(result['cleanup_proven'])
                self.assertEqual(result['details']['recovery'], 'TIA_V17_MANUAL_RETRY_AVAILABLE')

    def test_completed_cleanup_accepts_pre_registration_abort_only_with_quiescent_os_proof(self):
        from coordinator.adapters.tia_v17 import completed_cleanup
        pre_reg_abort = {
            'assigned_processes_terminated': True,
            'job_process_ids_after': [],
            'pre_registration_portal_cleanup_unknown': True,
        }
        self.assertFalse(completed_cleanup(pre_reg_abort))
        self.assertTrue(completed_cleanup(pre_reg_abort, os_quiescent=True))
        self.assertFalse(completed_cleanup({**pre_reg_abort, 'job_process_ids_after': [1234]}, os_quiescent=True))

    def test_recovery_clears_pre_registration_tia_blocker_when_os_is_quiescent_and_blocks_if_portal_live(self):
        from coordinator.tia_v17 import direct_source_manifest
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as prefix:
            root = Path(prefix).resolve()
            workspace = root / 'ws'
            workspace.mkdir()
            source = root / 'src/Fixture.ap17'
            source.parent.mkdir()
            source.write_bytes(b'fixture')
            (source.parent / 'System').mkdir()
            (source.parent / 'System/PEData.plf').write_bytes(b'data')
            before = direct_source_manifest(source)
            req = self.queued_request(root)
            req['source'].update(
                path=str(source),
                expected_sha256=digest(source),
                container_manifest_sha256=before['direct_source_sha256'],
            )
            run_rel = 'KT4_TIA_LAB/runs/n112233445566'
            run_dir = workspace / run_rel
            run_dir.mkdir(parents=True)
            atomic_json(run_dir / 'request.json', {
                'source_mode': 'ORIGINAL', 'source_path': str(source),
                'descriptor_id': req['source']['descriptor_id'],
                'descriptor_sha256': req['source']['expected_sha256'],
            })
            atomic_json(run_dir / 'SOURCE_BEFORE.json', before)
            atomic_json(run_dir / 'OS_AFTER.json', {'processes': []})
            atomic_json(run_dir / 'WATCHDOG_CLEANUP.json', {
                'assigned_processes_terminated': True,
                'job_process_ids_after': [],
                'pre_registration_portal_cleanup_unknown': True,
            })
            from coordinator.native_execution import helpers as real_helpers
            _, _, _, _, real_review = real_helpers()
            with JobStore(workspace) as store:
                store.accept(req)
                store.transition(req['request_id'], 'PREPARING', native_launch_attempted=False)
                store.transition(req['request_id'], 'RUNNING', native_launch_attempted=True, tia_native_run=run_rel)
                store.transition(req['request_id'], 'FAILED', cleanup_proven=False, error='RuntimeError:TIA_V17_CLEANUP_UNPROVEN')
                # If a live Portal process is still running, blocker MUST remain active.
                live_portal = SimpleNamespace(processes=lambda: {'processes': [{'ProcessId': 999, 'Name': 'Siemens.Automation.Portal.exe'}]})
                with patch('coordinator.recovery.windows_boot_time', return_value=None), \
                     patch('coordinator.native_execution.helpers', return_value=(None, None, None, live_portal, real_review)):
                    from coordinator.adapters.base import NativeQueuePause
                    with self.assertRaises(NativeQueuePause):
                        require_native_ownership_locked(store)
                # Once OS is quiescent (no Portal/Worker running), blocker clears automatically without reboot.
                clean_os = SimpleNamespace(processes=lambda: {'processes': []})
                with patch('coordinator.recovery.windows_boot_time', return_value=None), \
                     patch('coordinator.native_execution.helpers', return_value=(None, None, None, clean_os, real_review)):
                    require_native_ownership_locked(store)
                    self.assertTrue(store.status(req['request_id'])['cleanup_proven'])
