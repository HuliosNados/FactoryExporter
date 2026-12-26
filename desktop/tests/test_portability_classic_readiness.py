"""Independent workspace evidence survives another workspace's diagnostics."""
import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch

import test_code_hash_admission as fixtures
from coordinator import classic_context, classic_installation, classic_legacy
from coordinator.files import atomic_json


class ClassicEvidencePortabilityTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.CodeHashAdmissionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.workspace, self.engine, self.request = fixture.classic_fixture()

    def test_a_shared_package_report_cannot_revoke_workspace_readiness(self):
        atomic_json(self.engine / 'validation/WINDOWS_SELF_TEST.json', dict(
            Completed=True, Errors=0, Warnings=3, Runtime='WindowsPowerShell5.1', CheckedAt='another run'))
        try:
            classic_context.load_classic(self.workspace, self.request)
            classic_legacy._legacy_environment_readiness(self.workspace)
        except ValueError as error:
            self.fail('Another diagnostic run revoked the workspace: ' + str(error))
        self.assertTrue(classic_installation.installation_matches(self.workspace))

    def test_legacy_workspace_does_not_require_a_report_inside_the_installed_app(self):
        (self.engine / 'validation/WINDOWS_SELF_TEST.json').unlink()
        try:
            classic_context.load_classic(self.workspace, self.request)
            classic_legacy._legacy_environment_readiness(self.workspace)
        except (ValueError, OSError) as error:
            self.fail('Readiness depends on a writable shared package report: ' + str(error))
        self.assertTrue(classic_installation.installation_matches(self.workspace))

    def test_modified_workspace_evidence_is_still_rejected(self):
        atomic_json(self.workspace / 'checks/controls.json', dict(Completed=False, NativeCalls=0))
        with self.assertRaises(ValueError):
            classic_context.load_classic(self.workspace, self.request)
        self.assertFalse(classic_installation.installation_matches(self.workspace))

    def test_an_unfinished_first_project_does_not_reserve_all_future_exports(self):
        from coordinator.files import read_json
        for name in ('readiness','legacy_readiness'):
            path=self.workspace/('config/classic/'+name+'.json')
            profile=read_json(path);profile['canary_descriptor_id']='another-project'
            atomic_json(path,profile)
        try:
            classic_context.load_classic(self.workspace,self.request)
            legacy=classic_legacy.legacy_request(dict(path=self.request['source']['path'],
                metadata={'classic_route':'LEGACY_ORIGINAL','com_log_path':self.request['source']['path']}),
                destination=self.workspace/'output')
            classic_legacy.load_legacy_readiness(self.workspace,legacy)
            first=classic_legacy.reserve_legacy_canary(self.workspace,legacy)
            second={**legacy,'source':{**legacy['source'],'descriptor_id':'next-project'}}
            self.assertEqual(classic_legacy.reserve_legacy_canary(self.workspace,second)['canary_descriptor_id'],'next-project')
        except (ValueError,RuntimeError) as error:self.fail('A historical trial still reserves the exporter: '+str(error))

    def test_damaged_optional_canary_does_not_revoke_valid_environment_controls(self):
        from coordinator.files import read_json
        for name in ('readiness','legacy_readiness'):
            path=self.workspace/('config/classic/'+name+'.json');profile=read_json(path)
            profile.update(native_export_qualified=True,native_canary={'path':'checks/missing-canary.json','sha256':'a'*64})
            atomic_json(path,profile)
        try:
            classic_context.load_classic(self.workspace,self.request)
            _profile,qualified=classic_legacy._legacy_environment_readiness(self.workspace)
        except (ValueError,OSError) as error:self.fail('Optional diagnostic evidence revoked the environment: '+str(error))
        self.assertFalse(qualified)
        self.assertTrue(classic_installation.installation_matches(self.workspace))


class StandaloneComCatalogTests(unittest.TestCase):
    def test_com_catalog_does_not_depend_on_the_export_engine_inventory(self):
        from coordinator import classic_execution, classic_legacy_overlay
        from coordinator.files import read_json
        with tempfile.TemporaryDirectory() as name:
            root=Path(name).resolve();support=root/'support';support.mkdir()
            (support/'ReadClassicCatalog.ps1').write_text('# synthetic launcher',encoding='utf-8')
            pins=root/'pins.json'
            atomic_json(pins,dict(schema='factory-classic-legacy-engine-v1',files={'unrelated-export-helper.py':'old'}))
            def launch(_exe,args,*_a,**_kw):
                target=Path(args[args.index('-OutFile')+1])
                atomic_json(target,dict(complete=True,projects=[],reported_count=0,errors=[]))
                return {'worker_exit':0}
            with patch.object(classic_legacy,'SUPPORT',support), \
                 patch.object(classic_legacy_overlay,'ENGINE',root/'absent-export-engine'), \
                 patch.object(classic_legacy_overlay,'PINS',pins), \
                 patch.object(classic_execution,'run_hidden',side_effect=launch):
                try:catalog=classic_legacy._launch_catalog(root)
                except OSError as error:self.fail('COM catalog requires unrelated export files: '+str(error))
            self.assertTrue(catalog['complete'])
