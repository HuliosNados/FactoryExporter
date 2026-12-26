"""User-selected paths and resource policies preserve strict output boundaries."""
import importlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from coordinator.files import atomic_json, within
from coordinator.settings import load_settings
from coordinator.tia_v17 import validate_container
from coordinator.adapters.tia_v17 import native_limits


class PathAndBudgetPortabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_scratch_and_resource_settings_are_independent_of_machine_paths(self):
        scratch = self.root / 'user scratch'
        atomic_json(self.root / 'config/settings.json', dict(schema='factory-settings-v1',
            scratch_directory=str(scratch),resource_limits={'disk_reserve_bytes':1024}))
        try: settings=load_settings(self.root)
        except ValueError as error:self.fail('User resource settings are rejected: '+str(error))
        self.assertEqual(settings.scratch_root,scratch)
        self.assertEqual(settings.resource_limits['disk_reserve_bytes'],1024)

    def test_large_computer_is_not_limited_to_the_previous_vm_memory_ceiling(self):
        policy=native_limits(64*1024**3,supplementary=False)
        self.assertGreater(policy['system_memory_ceiling_bytes'],17_000_000_000)
        from coordinator.native_execution import helpers
        helpers()
        from resource_guard import validate_limits
        try:validate_limits(policy)
        except ValueError as error:self.fail('The old VM ceiling still blocks larger computers: '+str(error))

    def test_low_ram_workstation_admits_tia_above_1gib_free_and_respects_validate_limits(self):
        total = 7 * 1024**3
        policy = native_limits(total, supplementary=False)
        from coordinator.native_execution import helpers
        helpers()
        from resource_guard import admission, stop_reason, validate_limits
        validate_limits(policy)
        # 1.2 GiB free RAM passes on a 7 GiB workstation; when Windows pagefile commit
        # has headroom, Job Object private commit budget is sized for TIA (~6 GiB), not starved at 1 GiB.
        admitted = admission(policy, snapshot=dict(
            total_bytes=total, available_bytes=int(1.2 * 1024**3),
            used_bytes=total - int(1.2 * 1024**3), memory_load_percent=83,
            commit_total_bytes=24 * 1024**3, commit_available_bytes=16 * 1024**3,
        ))
        self.assertGreaterEqual(admitted['job_memory_limit_bytes'], 4 * 1024**3)
        # Normal pagefile paging (300 MiB free phys, 15 GiB free commit) does not trigger false stop.
        self.assertIsNone(stop_reason(policy, dict(
            total_bytes=total, available_bytes=300 * 1024**2,
            used_bytes=total - 300 * 1024**2, commit_available_bytes=15 * 1024**3,
        )))
        # Genuine exhaustion (<128 MiB phys or <512 MiB commit) still triggers SYSTEM_MEMORY_STOP_THRESHOLD.
        self.assertEqual(stop_reason(policy, dict(
            total_bytes=total, available_bytes=100 * 1024**2,
            used_bytes=total - 100 * 1024**2, commit_available_bytes=15 * 1024**3,
        )), 'SYSTEM_MEMORY_STOP_THRESHOLD')
        self.assertEqual(stop_reason(policy, dict(
            total_bytes=total, available_bytes=300 * 1024**2,
            used_bytes=total - 300 * 1024**2, commit_available_bytes=256 * 1024**2,
        )), 'SYSTEM_MEMORY_STOP_THRESHOLD')
        # Below ~0.94 GiB free RAM still raises INSUFFICIENT_SYSTEM_MEMORY_HEADROOM unless allow_low_memory is set
        with self.assertRaisesRegex(RuntimeError, 'INSUFFICIENT_SYSTEM_MEMORY_HEADROOM'):
            admission(policy, snapshot=dict(total_bytes=total, available_bytes=700 * 1024**2,
                                            used_bytes=total - 700 * 1024**2, memory_load_percent=90))

    @unittest.skipUnless(os.name=='nt','Windows junction test')
    def test_selected_junction_root_is_allowed_but_child_output_escape_is_rejected(self):
        source=self.root/'physical/p.ap17';source.parent.mkdir();source.write_bytes(b'SYNTHETIC')
        (source.parent/'System').mkdir();(source.parent/'System/PEData.plf').write_bytes(b'SYNTHETIC')
        alias=self.root/'selected-alias'
        result=subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(alias),str(source.parent)],capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        try:
            try:actual=validate_container(alias/'p.ap17')
            except ValueError as error:self.fail('An explicitly selected source alias was rejected: '+str(error))
            self.assertEqual(actual,source)
            classic=source.parent/'p.s7p';classic.write_bytes(b'SYNTHETIC Classic descriptor')
            from coordinator.classic_legacy import legacy_request
            try:
                request=legacy_request(dict(path=str(alias/'p.s7p'),name='Synthetic',
                    metadata={'classic_route':'LEGACY_ORIGINAL','com_log_path':str(alias/'p.s7p')}),
                    destination=self.root/'exports')
            except ValueError as error:self.fail('A selected Classic source alias was rejected: '+str(error))
            self.assertEqual(request['source']['path'],str(classic))
            self.assertEqual(within(alias,'new-result.txt'),source.parent/'new-result.txt')
            child=source.parent/'escape'
            result=subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(child),str(self.root)],capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            try:
                with self.assertRaises(ValueError):within(source.parent,'escape/out.txt')
            finally:child.rmdir()
        finally:alias.rmdir()

    def test_project_uuid_survives_explicit_relocation_without_merging_equal_files(self):
        spec=importlib.util.find_spec('coordinator.source_identity')
        self.assertIsNotNone(spec,'Persistent source identity has not been implemented')
        identity=importlib.import_module('coordinator.source_identity')
        first=self.root/'first.ap17';first.write_bytes(b'same descriptor')
        other=self.root/'other.ap17';shutil.copyfile(first,other)
        first_id=identity.project_uuid(self.root,first)
        self.assertNotEqual(first_id,identity.project_uuid(self.root,other))
        relocated=self.root/'new location/p.ap17';relocated.parent.mkdir();shutil.move(first,relocated)
        self.assertEqual(first_id,identity.project_uuid(self.root,relocated,previous_path=first))

    def test_hardlinked_descriptors_in_different_containers_are_distinct_projects(self):
        from coordinator.source_identity import project_uuid
        first=self.root/'first/p.ap17';first.parent.mkdir();first.write_bytes(b'shared descriptor')
        second=self.root/'second/p.ap17';second.parent.mkdir();os.link(first,second)
        self.assertNotEqual(project_uuid(self.root,first),project_uuid(self.root,second))

    def test_workspace_boundary_preserves_original_container(self):
        from coordinator import files
        self.assertTrue(hasattr(files,'validate_source_workspace'))
        source=self.root/'project/p.s7p';source.parent.mkdir();source.write_bytes(b'SYNTHETIC')
        files.validate_source_workspace(self.root/'workspace',source)
        files.validate_source_workspace(self.root,source)
        for workspace in (source.parent,source.parent/'inside'):
            with self.assertRaisesRegex(ValueError,'WORKSPACE_INSIDE_SOURCE_CONTAINER'):
                files.validate_source_workspace(workspace,source)
