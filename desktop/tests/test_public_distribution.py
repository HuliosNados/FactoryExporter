"""Public exports contain explicit runtime files and empty configuration schemas."""
import importlib
from pathlib import Path
import tempfile
import unittest


class PublicDistributionTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.source=self.root/'source';self.source.mkdir()

    def write(self,name,data):
        path=self.source/name;path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(data,encoding='utf-8');return path

    def exporter(self):
        self.assertIsNotNone(importlib.util.find_spec('tools.public_distribution'),
            'An explicit public distribution selector has not been implemented')
        return importlib.import_module('tools.public_distribution')

    def test_private_data_and_unlisted_files_never_enter_public_export(self):
        self.write('coordinator/example.py','"""Synthetic runtime."""\n')
        self.write('dependencies/KT3/config/physical_assets.csv','AssetUuid,Notes\nprivate-id,private factory notes\n')
        self.write('dependencies/KT3/config/private_inventory.csv','private customer notes\nmore private data\n')
        self.write('dependencies/KT3/accepted_baselines/private.csv','private reviewed data')
        self.write('dependencies/OPENNESS_C3/AUTH/local.json','private machine settings')
        self.write('native/KT4_BULK_FIRST_0.2_CONTINUATION/reports/private.json','private report')
        self.write('desktop/docs/private.md','private report')
        self.write('FACTORY_EXPORTER_JOURNAL_RU.txt','private journal')
        self.write('native/classic/unknown-secret.txt','unknown private material')
        self.write('START_SIMULATED.cmd','legacy launcher with a private demo layout')
        self.write('README_RU.md','# Public runtime\n')
        export=self.exporter();destination=self.root/'public'
        report=export.stage_public_tree(self.source,destination)
        self.assertTrue((destination/'coordinator/example.py').is_file())
        self.assertEqual((destination/'dependencies/KT3/config/physical_assets.csv').read_text(encoding='utf-8'),
                         'AssetUuid,Notes\n')
        self.assertEqual((destination/'README_RU.md').read_text(encoding='utf-8'),'# Public runtime\n')
        self.assertFalse(any('private' in path.read_text(encoding='utf-8') for path in destination.rglob('*') if path.is_file()))
        self.assertGreater(report['file_count'],0)
        self.assertFalse((destination/'native/classic/unknown-secret.txt').exists())
        self.assertFalse((destination/'START_SIMULATED.cmd').exists())

    def test_new_runtime_file_with_a_user_path_fails_export_before_copying(self):
        self.write('coordinator/example.py','root = "'+'C:'+r'\\Users\\PrivateUser\\Documents'+'"')
        export=self.exporter();destination=self.root/'public'
        with self.assertRaisesRegex(ValueError,'PRIVATE_CONTENT'):
            export.stage_public_tree(self.source,destination)
        self.assertFalse(destination.exists())

    def test_export_never_overwrites_an_existing_destination(self):
        self.write('coordinator/example.py','"""Runtime."""\n')
        destination=self.root/'public';destination.mkdir();(destination/'keep.txt').write_text('keep')
        with self.assertRaises(FileExistsError):self.exporter().stage_public_tree(self.source,destination)
        self.assertEqual((destination/'keep.txt').read_text(),'keep')

    def test_literal_credentials_in_new_runtime_files_are_rejected(self):
        self.write('coordinator/example.py','client_'+'secret' + " = 'synthetic-credential-for-this-test'\n")
        destination=self.root/'public'
        with self.assertRaisesRegex(ValueError,'PRIVATE_CONTENT'):
            self.exporter().stage_public_tree(self.source,destination)
        self.assertFalse(destination.exists())

    def test_private_asset_identifiers_are_not_repeated_in_runtime_or_examples(self):
        identifier='11111111-2222-4333-8444-555555555555'
        self.write('dependencies/KT3/accepted_baselines/physical_identity_092/PHYSICAL_ASSET_REGISTRY_REVIEWED.csv',
                   'AssetUuid,Notes\n'+identifier+',private equipment\n')
        self.write('coordinator/example.py','asset_uuid = '+repr(identifier)+'\n')
        destination=self.root/'public'
        with self.assertRaisesRegex(ValueError,'PRIVATE_ASSET_IDENTIFIER'):
            self.exporter().stage_public_tree(self.source,destination)
        self.assertFalse(destination.exists())

    def test_private_plant_terms_are_rejected_case_insensitively(self):
        export=self.exporter()
        for idx,term in enumerate(('aktualn'+'ye proekty','AKTUALN'+'YE PROEKTY','Sever'+'stal','sever'+'stal')):
            with self.subTest(term=term):
                src=self.root/f'src_{idx}';src.mkdir()
                (src/'coordinator').mkdir()
                (src/'coordinator/sample.py').write_text(f'# {term}\n',encoding='utf-8')
                dest=self.root/f'pub_{idx}'
                with self.assertRaisesRegex(ValueError,'PRIVATE_CONTENT'):
                    export.stage_public_tree(src,dest)
                self.assertFalse(dest.exists())

    def test_actual_repository_stages_clean_public_tree_with_portable_launcher(self):
        export=self.exporter()
        destination=self.root/'public_repo'
        report=export.stage_public_tree(export.ROOT,destination,include_tests=True)
        self.assertGreater(report['file_count'],50)
        self.assertFalse(report['private_inputs_included'])
        self.assertTrue((destination/'Start-FactoryExporter.ps1').is_file())
        self.assertTrue((destination/'coordinator/tia_bulk_observations.py').is_file())
        self.assertTrue((destination/'coordinator/tia_worker_build.py').is_file())
        self.assertEqual(list(destination.rglob('*.exe')),[])
