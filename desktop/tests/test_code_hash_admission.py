"""Code edits never revoke environment readiness; data and native guards remain.

All files are synthetic TemporaryDirectory fixtures. No Siemens process or live
workspace is opened; PowerShell exercises only a generated dot-source preamble.
"""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch

from coordinator import classic_context, classic_execution, classic_installation
from coordinator import classic_legacy, classic_legacy_overlay, classic_overlay, native_context
from coordinator.files import atomic_json, digest, read_json


class CodeHashAdmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def classic_fixture(self, *, qualified=False):
        """A previously accepted environment whose code fingerprint is now different."""
        workspace = self.root / str(uuid.uuid4())
        engine = workspace / 'engine'
        script = engine / 'scripts/check.ps1'
        script.parent.mkdir(parents=True)
        script.write_bytes(b'# edited code\r\n')
        marker = engine / 'validation/WINDOWS_SELF_TEST.json'
        atomic_json(marker, dict(Completed=True, Errors=0, Warnings=0, Runtime='WindowsPowerShell5.1',
                                 InputHashes={'scripts/check.ps1': 'old-code'}))
        controls = workspace / 'checks/controls.json'
        atomic_json(controls, dict(Completed=True, NativeCalls=0, Errors=[], InputHashes={str(script): 'old-code'}))
        registration = dict(clsid='synthetic-clsid', dll_path=str(workspace / 'S7ABATCX.DLL'), dll_sha256='installed')
        (workspace / 'S7tgtopx.exe').write_bytes(b'synthetic manager')
        common = dict(status='WINDOWS_STATIC_CHECKS_PASS', machine_fingerprint='this-machine',
                      registration=registration)
        reference = dict(path='checks/controls.json', sha256=digest(controls))
        base = dict(common, schema='factory-classic-readiness-v1', bridge_sha256='old-code',
                    self_test_sha256=digest(marker), desktop_self_test=reference)
        legacy = dict(common, schema='factory-classic-legacy-readiness-v1', source_mode='ORIGINAL',
                      legacy_bridge_sha256='old-code', controls=reference, base_self_test_sha256=digest(marker),
                      qualification_id=str(uuid.uuid4()), native_export_qualified=qualified)
        if qualified:
            proof = workspace / 'checks/canary.json'
            atomic_json(proof, dict(native_calls=1, cleanup_proven=True, source_unchanged=True,
                                    source_mode='ORIGINAL', exported=1, worker_exit=0,
                                    bridge_sha256='old-code', qualification_id=legacy['qualification_id']))
            canary = dict(path='checks/canary.json', sha256=digest(proof))
            base['native_canary'] = canary
            legacy['native_canary'] = canary
        atomic_json(workspace / 'config/settings.json', dict(schema='factory-settings-v1', classic_enabled=True, classic_engine='com_legacy'))
        atomic_json(workspace / 'config/classic/readiness.json', base)
        atomic_json(workspace / 'config/classic/legacy_readiness.json', legacy)
        source = workspace / 'source/project.s7p'
        source.parent.mkdir()
        source.write_bytes(b'synthetic source')
        project_uuid = str(uuid.uuid4())
        request = classic_context.classic_request(dict(id='local_' + project_uuid, project_uuid=project_uuid,
            path=str(source), metadata={'identity_scope': 'PROJECT_ONLY'}), destination=workspace / 'output')
        stack = ExitStack()
        self.addCleanup(stack.close)
        for module in (classic_context, classic_legacy, classic_overlay):
            stack.enter_context(patch.object(module, 'ENGINE', engine))
        stack.enter_context(patch.object(classic_context, 'verify_engine', return_value={}))
        stack.enter_context(patch.object(classic_overlay, 'verify_engine', return_value={}))
        stack.enter_context(patch.object(classic_legacy_overlay, 'verify_engine', return_value={}))
        stack.enter_context(patch.object(classic_context, 'registration', return_value=registration))
        stack.enter_context(patch.object(classic_context, 'machine_fingerprint', return_value='this-machine'))
        stack.enter_context(patch.object(native_context, 'machine_fingerprint', return_value='this-machine'))
        stack.enter_context(patch.object(classic_execution, 'bridge_pin', return_value='edited-code'))
        stack.enter_context(patch.object(classic_legacy, 'legacy_bridge_pin', return_value='edited-code'))
        return workspace, engine, request

    def test_engine_inventories_accept_edits_and_crlf_but_reject_missing_resources(self):
        engine = self.root / 'engine'
        support = self.root / 'support'
        engine.mkdir(); support.mkdir()
        script = engine / 'script.ps1'
        script.write_bytes(b'# old\n')
        pins = {'script.ps1': digest(script)}
        atomic_json(support / 'ENGINE_PINS.json', dict(files=pins))
        atomic_json(support / 'LEGACY_ENGINE_PINS.json', dict(schema='factory-classic-legacy-engine-v1', files=pins))
        with patch.object(classic_overlay, 'ENGINE', engine), patch.object(classic_overlay, 'SUPPORT', support), \
             patch.object(classic_legacy_overlay, 'ENGINE', engine), \
             patch.object(classic_legacy_overlay, 'PINS', support / 'LEGACY_ENGINE_PINS.json'):
            for content in (b'# old\r\n', b'# intentional edit\n'):
                script.write_bytes(content)
                for module in (classic_overlay, classic_legacy_overlay):
                    with self.subTest(module=module.__name__, content=content):
                        self.assertEqual(module.verify_engine()['script.ps1'], digest(script))
            script.unlink()
            for module in (classic_overlay, classic_legacy_overlay):
                with self.assertRaises((OSError, ValueError)):
                    module.verify_engine()

    def test_overlay_accepts_edited_source_and_still_requires_compatible_anchors(self):
        source = (classic_overlay.ENGINE / 'scripts/ExportStep7Fast.ps1').read_text(encoding='utf-8-sig')
        with patch.object(classic_overlay, 'verify_engine', return_value={}):
            edited = classic_overlay.build_overlay(source + '\n# intentional edit\n')
            self.assertIn('# intentional edit', edited)
            self.assertIn('Publish-ClassicProgress', edited)
            with self.assertRaisesRegex(ValueError, 'ANCHOR_CHANGED'):
                classic_overlay.build_overlay('# incompatible replacement')

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell')
    def test_generated_preamble_loads_edited_helper_without_frozen_pin_checks(self):
        support = self.root / 'support'; support.mkdir()
        common = support / 'LegacyCommon.ps1'
        common.write_text("function Get-AdapterVersion { 'before' }", encoding='utf-8-sig')
        pins = support / 'pins.json'; atomic_json(pins, dict(files={}))
        with patch.object(classic_legacy_overlay, 'SUPPORT', support), patch.object(classic_legacy_overlay, 'PINS', pins):
            generated = classic_legacy_overlay._preamble()
        common.write_text("function Get-AdapterVersion { 'after-edit' }", encoding='utf-8-sig')
        script = self.root / 'check.ps1'
        script.write_text("$ErrorActionPreference='Stop'\n" + generated + '\nGet-AdapterVersion', encoding='utf-8-sig')
        environment = os.environ.copy()
        environment['PSModulePath'] = str(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/Modules')
        run = subprocess.run([str(classic_execution.powershell(False)), '-NoProfile', '-NonInteractive',
                              '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                             capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW, env=environment)
        self.assertEqual(run.returncode, 0, run.stderr.decode(errors='replace'))
        self.assertIn(b'after-edit', run.stdout)

    def test_classic_admission_survives_code_edit_but_checks_environment_and_evidence(self):
        workspace, _, request = self.classic_fixture(qualified=True)
        self.assertEqual(classic_context.load_classic(workspace, request)['bridge_sha256'], 'old-code')
        with patch.object(classic_context, 'registration', return_value={'clsid': 'different'}):
            with self.assertRaisesRegex(ValueError, 'COM_REGISTRATION_CHANGED'):
                classic_context.load_classic(workspace, request)
        with patch.object(classic_context, 'machine_fingerprint', return_value='different-machine'):
            with self.assertRaisesRegex(ValueError, 'FRESH_WINDOWS_READINESS'):
                classic_context.load_classic(workspace, request)
        (workspace / 'checks/controls.json').write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'DESKTOP_WINDOWS_TEST_REQUIRED'):
            classic_context.load_classic(workspace, request)

    def test_classic_execution_has_no_second_code_fingerprint_gate(self):
        with patch.object(classic_execution, 'load_classic', return_value={'bridge_sha256': 'old-code'}), \
             patch.object(classic_execution, 'bridge_pin', return_value='edited-code'), \
             patch.object(classic_execution, 'prepare_copy', side_effect=RuntimeError('copy boundary reached')):
            with self.assertRaisesRegex(RuntimeError, 'copy boundary reached'):
                classic_execution.execute_classic(self.root, {}, lambda **_: None, lambda: False)

    def test_legacy_readiness_and_installation_reuse_survive_code_edits(self):
        workspace, _, _ = self.classic_fixture(qualified=True)
        profile, qualified = classic_legacy._legacy_environment_readiness(workspace)
        self.assertTrue(qualified)
        self.assertEqual(profile['legacy_bridge_sha256'], 'old-code')
        self.assertTrue(classic_installation.installation_matches(workspace))
        with patch.object(native_context, 'machine_fingerprint', return_value='different-machine'):
            self.assertFalse(classic_installation.installation_matches(workspace))
            with self.assertRaisesRegex(ValueError, 'FRESH_READINESS'):
                classic_legacy._legacy_environment_readiness(workspace)
        (workspace / 'checks/canary.json').write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'CANARY_CHANGED'):
            classic_legacy._qualified_canary(workspace,profile)
        self.assertFalse(classic_legacy._legacy_environment_readiness(workspace)[1])

    def test_missing_legacy_runtime_resource_still_blocks_readiness_and_installation_reuse(self):
        workspace, _, _ = self.classic_fixture(qualified=True)
        with patch.object(classic_legacy_overlay, 'verify_engine', side_effect=FileNotFoundError('missing runtime script')):
            with self.assertRaisesRegex(FileNotFoundError, 'missing runtime script'):
                classic_legacy._legacy_environment_readiness(workspace)
            self.assertFalse(classic_installation.installation_matches(workspace))

    def test_canary_can_be_reserved_and_recorded_after_adapter_edit(self):
        workspace, _, request = self.classic_fixture()
        profile = classic_legacy.reserve_legacy_canary(workspace, request)
        result = dict(native_calls=1, exported=2, cleanup_proven=True, source_mode='ORIGINAL',
                      bridge_sha256='edited-code', qualification_id=profile['qualification_id'],
                      source_descriptor_id=request['source']['descriptor_id'], job_path='work/canary')
        proof = workspace / 'work/canary/EXECUTION_PROOF.json'
        atomic_json(proof, result)
        self.assertTrue(classic_legacy.record_legacy_canary(workspace, result))
        saved = read_json(workspace / 'config/classic/legacy_readiness.json')
        self.assertTrue(saved['native_export_qualified'])
        proof.write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'CANARY_CHANGED'):
            classic_legacy._qualified_canary(workspace, saved)

    def test_capability_probe_does_not_revoke_classic_readiness_on_code_edit(self):
        from factory_desktop.services.environment import probe_environment
        workspace, _, _ = self.classic_fixture(qualified=True)
        with patch('coordinator.tia_v17.discover_api_directories', return_value={}):
            classic = probe_environment(workspace)['classic']
        self.assertTrue(classic['available'])
        self.assertTrue(classic['static_ready'], classic['reasons'])
        self.assertTrue(classic['native_qualified'])

    def test_new_classic_canary_can_have_a_newer_code_hash_than_environment_profile(self):
        from factory_desktop.services.environment import probe_environment
        workspace, _, request = self.classic_fixture(qualified=True)
        proof_path = workspace / 'checks/canary.json'
        proof = read_json(proof_path); proof['bridge_sha256'] = 'edited-code'
        atomic_json(proof_path, proof)
        profile_path = workspace / 'config/classic/readiness.json'
        profile = read_json(profile_path)
        profile['native_canary']['sha256'] = digest(proof_path)
        atomic_json(profile_path, profile)
        self.assertEqual(classic_context.load_classic(workspace, request)['bridge_sha256'], 'old-code')
        with patch('coordinator.tia_v17.discover_api_directories', return_value={}):
            self.assertTrue(probe_environment(workspace)['classic']['native_qualified'])

    def test_result_audit_ignores_code_drift_but_rejects_changed_raw_bytes(self):
        workspace, _, source_request = self.classic_fixture()
        source = source_request['source']['path']
        destination = self.root / 'output'
        request = classic_legacy.legacy_request(dict(path=source, metadata=dict(
            classic_route='LEGACY_ORIGINAL', com_log_path=source)), destination=destination)
        output = destination / 'project'; output.mkdir(parents=True)
        block = output / 'FC1.awl'; block.write_bytes(b'FUNCTION FC1\nEND_FUNCTION\n')
        atomic_json(output / 'STEP7_EXPORT_COMPLETE.json', dict(RunId='run', RunStartedUtc='2026-12-01T00:00:00Z'))
        receipt = workspace / 'previous.json'; atomic_json(receipt, dict(synthetic=True))
        counts = dict(exported=1, protected=0, missing=0, processed=1, remaining=0, classified=0)
        result = dict(counts, schema='factory-classic-legacy-result-v1', cleanup_proven=True,
            source_unchanged=True, source_mode='ORIGINAL', source_path=source, output_path=str(output),
            bridge_sha256='previous-code', files=[], raw_files=classic_legacy._output_files(output),
            run_id='run', run_started_utc='2026-12-01T00:00:00Z', legacy_status='UNCHANGED',
            previous_status='SUCCESS', native_calls=0, outcome='SKIPPED',
            reused_receipt=dict(path='previous.json', sha256=digest(receipt)))
        with patch.object(classic_legacy, 'legacy_counts', return_value=counts):
            self.assertTrue(classic_legacy.audit_legacy(workspace, result, request)['verified'])
            block.write_bytes(b'changed RAW')
            with self.assertRaisesRegex(ValueError, 'RAW_CHANGED'):
                classic_legacy.audit_legacy(workspace, result, request)


class NativeCodeHashAdmissionTests(unittest.TestCase):
    def make_binding(self, *, bad_worker=False, bad_api=False, bad_machine=False, bad_cleanup=False):
        """Complete synthetic historic TIA admission, with real hashes for every reference."""
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        worker = root / 'worker.exe'; worker.write_bytes(b'x' * 148992)
        sha = digest(worker)
        dll = root / 'api.dll'; dll.write_bytes(b'synthetic api')
        source = root / 'project.ap15_1'; source.write_bytes(b'synthetic project')
        asset = str(uuid.uuid4())
        context = dict(schema='factory-native-context-v1', descriptor_id='project', project_key='project',
                       source_sha256=digest(source), container_manifest_sha256='a' * 64, asset_uuid=asset,
                       full_path=str(source), exact_version='15.1', kind='PROJECT', objects={},
                       api=dict(generation='15.1', engineering_dll=dict(path=str(dll), sha256=digest(dll))))
        request = dict(profile='DIAGNOSTIC_CORE', selection=[], identity=dict(asset_uuid=asset),
                       source=dict(descriptor_id='project', format='TIA_PORTAL', exact_version='15.1',
                                   expected_sha256=digest(source), path=str(source), container_manifest_sha256='a' * 64))
        def reference(name, value):
            path = root / name
            atomic_json(path, value)
            return dict(path=name, sha256=digest(path))
        ctx = reference('context.json', context)
        environment = dict(schema='factory-native-environment-v1', machine_fingerprint='other' if bad_machine else 'this',
                           worker=dict(path=str(worker), sha256=sha, mtime_ns=worker.stat().st_mtime_ns), limits={})
        env = reference('environment.json', environment)
        registry = root / 'registry.csv'; registry.write_text(f'AssetUuid,Status\n{asset},ACTIVE\n', encoding='utf-8')
        bindings = root / 'bindings.csv'
        bindings.write_text(f'AssetUuid,ProjectKey,ProjectPath,BindingStatus\n{asset},project,{source},REVIEWED\n', encoding='utf-8')
        deadline = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        proof = reference('proof.json', dict(source_unchanged=True, cleanup_proven=not bad_cleanup, qualification=True,
                                            open_only_proven=True, worker_exit=0, worker_sha256=sha, native_calls=1))
        qualification = reference('qualification.json', dict(schema='factory-native-qualification-v1',
            status='PASS_BOUNDED_NATIVE_CANARY', machine_fingerprint='this', environment_sha256=env['sha256'],
            bridge_sha256='previous-code', context_sha256=ctx['sha256'], valid_until_utc=deadline, execution_proof=proof))
        reference('campaign.json', dict(schema='factory-native-campaign-v1', valid_until_utc=deadline,
            environment_sha256=env['sha256'], contexts={'project': ctx}, qualifications={'project': qualification},
            identity_registry=dict(path='registry.csv', sha256=digest(registry)),
            identity_bindings=dict(path='bindings.csv', sha256=digest(bindings))))
        reference('config/settings.json', dict(schema='factory-settings-v1', native_enabled=True,
                                               environment_profile='environment.json', campaign_profile='campaign.json'))
        stack = ExitStack(); self.addCleanup(stack.close)
        stack.enter_context(patch.object(native_context, 'validate_c3_workspace', return_value=None))
        stack.enter_context(patch.object(native_context, 'require_effective_openness_token', return_value=None))
        stack.enter_context(patch.object(native_context, 'machine_fingerprint', return_value='this'))
        stack.enter_context(patch.object(native_context, 'WORKER_SHA', sha))
        stack.enter_context(patch.object(native_context, 'bridge_fingerprint', return_value='edited-code'))
        if bad_worker: worker.write_bytes(b'changed worker')
        if bad_api: dll.write_bytes(b'changed api')
        return root, request

    def test_historic_tia_canary_does_not_depend_on_python_source_fingerprint(self):
        root, request = self.make_binding()
        self.assertEqual(native_context.load_binding(root, request)['context']['descriptor_id'], 'project')

    def test_historic_tia_still_checks_worker_api_machine_and_cleanup(self):
        for condition, reason in [('bad_worker', 'EXACT_C3_WORKER_REQUIRED'), ('bad_api', 'EXACT_API_BYTES_CHANGED'),
                                  ('bad_machine', 'NEW_WINDOWS_BINDING_REQUIRED'), ('bad_cleanup', 'NATIVE_CANARY_PROOF_NOT_ACCEPTED')]:
            with self.subTest(condition=condition):
                root, request = self.make_binding(**{condition: True})
                with self.assertRaisesRegex(ValueError, reason):
                    native_context.load_binding(root, request)


if __name__ == '__main__':
    unittest.main()
