"""Synthetic portability checks: edited code, relocated roots and unchanged data.

No installed Siemens API or live workspace is used. These fixtures assert user
behavior rather than the spelling of implementation checks.
"""
import json
from pathlib import Path
import tempfile
import sqlite3
import sys
import unittest
from unittest.mock import patch

from coordinator import consumer_bridge, native_context
from coordinator.files import atomic_json, digest


class ConsumerPortabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.code = self.root / 'CODE'
        names = ('cross_format/consumer.py', 'cross_format/build.py',
                 'base/tools/python/machine_model.py', 'base/tools/python/pack_core.py')
        for name in names:
            path = self.code / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# synthetic runtime\n', encoding='utf-8')
        atomic_json(self.root / 'CODE_MANIFEST.json', dict(files=[
            dict(path=name, size=(self.code / name).stat().st_size, sha256=digest(self.code / name))
            for name in names]))
        self.addCleanup(patch.stopall)
        patch.object(consumer_bridge, 'CODE', self.code).start()

    def test_editing_runtime_or_adding_documentation_does_not_revoke_runtime(self):
        (self.code / 'cross_format/consumer.py').write_bytes(b'# edited runtime\r\n')
        (self.code / 'README.md').write_text('Local development notes', encoding='utf-8')
        try:
            consumer_bridge.verify_code()
        except ValueError as error:
            self.fail('Development changes revoked Consumer: ' + str(error))

    def test_missing_required_runtime_is_still_rejected(self):
        (self.code / 'cross_format/consumer.py').unlink()
        with self.assertRaises(ValueError):
            consumer_bridge.verify_code()

    def test_frozen_queries_use_the_bundled_python(self):
        catalog = self.root / 'library/CATALOG.json'
        atomic_json(catalog, {'synthetic': True})
        python = self.root / 'runtime/python.exe'
        python.parent.mkdir()
        python.write_bytes(b'synthetic executable, never launched')
        with patch.object(consumer_bridge.sys, 'frozen', True, create=True), \
             patch.object(consumer_bridge.sys, 'executable', str(self.root / 'app.exe')), \
             patch.object(consumer_bridge.subprocess, 'run') as launch:
            launch.return_value.returncode = 0
            launch.return_value.stdout = json.dumps({'status': 'OK', 'result': {'items': []}}).encode()
            bridge = consumer_bridge.ConsumerBridge(catalog.parent, self.code / 'base', digest(catalog))
            try:
                result = bridge.query('summary', 'synthetic-asset')
            except ValueError as error:
                self.fail('Packaged Consumer query was rejected: ' + str(error))
            self.assertEqual(result, {'items': []})
            self.assertEqual(launch.call_args.args[0][0], str(python))


class SourceIdentityPortabilityTests(unittest.TestCase):
    def test_file_timestamps_and_attributes_do_not_create_a_new_content_version(self):
        original = dict(complete=True, directories=['System'], files=[dict(
            relative_path='p.ap17', size_bytes=1, mtime_ns=1, file_attributes=32, sha256='a' * 64)])
        moved = json.loads(json.dumps(original))
        moved['files'][0].update(mtime_ns=999, file_attributes=0)
        self.assertEqual(native_context.source_manifest_pin(original), native_context.source_manifest_pin(moved))
        moved['files'][0]['sha256'] = 'b' * 64
        self.assertNotEqual(native_context.source_manifest_pin(original), native_context.source_manifest_pin(moved))

    def test_any_absolute_workspace_is_accepted(self):
        with tempfile.TemporaryDirectory(prefix='Путь с пробелами-') as name:
            try:
                native_context.validate_c3_workspace(Path(name))
            except ValueError as error:
                self.fail('The workspace is still bound to a previous computer: ' + str(error))


class CrossFormatCodeProvenanceTests(unittest.TestCase):
    def test_old_code_fingerprints_do_not_block_current_compatible_reader(self):
        """Use a real empty SQLite catalog; only backend adapter loading is stubbed."""
        code = Path(__file__).resolve().parents[2] / 'dependencies/consumer/CODE'
        with patch.object(sys, 'path', [str(code), *sys.path]):
            import cross_format.consumer as reader
            from cross_format import SCHEMA, VERSION
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            database = root / 'view.sqlite'
            with sqlite3.connect(database) as db: db.execute('PRAGMA user_version=1')
            db.close()
            catalog = dict(schema=SCHEMA, consumer_version=VERSION, production_activation=False,
                assets=[], index_sha256=digest(database), code_sha256={'consumer.py':'old-source'},
                frozen_adapter_sha256={'old_documentation.txt': 'old-source'})
            atomic_json(root / 'CATALOG.json', catalog)
            seal=digest(root / 'CATALOG.json')
            atomic_json(root / 'COMMIT.json', dict(schema=SCHEMA,catalog_sha256=seal))
            with patch.object(reader,'modules',return_value=(None,None,None,None)), \
                 patch.object(sys,'path',[str(code/'base/tools/python'),*sys.path]):
                try:
                    with reader.CrossFormatConsumer(root,seal,root) as consumer:
                        consumer._trust()
                        self.assertEqual(consumer.assets,{})
                        database.write_bytes(b'changed database')
                        with self.assertRaises(ValueError):consumer._check_view()
                except ValueError as error:
                    self.fail('Historical code fingerprints revoked the data reader: '+str(error))

    def test_historical_staging_reader_checks_data_instead_of_current_adapter_code(self):
        import uuid
        code=Path(__file__).resolve().parents[2]/'dependencies/consumer/CODE/base/tools/python'
        with patch.object(sys,'path',[str(code),*sys.path]):
            from staging_query import StagingScope
            from tia_occurrence import SCHEMA
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);asset=str(uuid.uuid4());revision='synthetic-revision'
            atomic_json(root/asset/'asset.json',dict(asset_id=asset,physical_asset_uuid=asset,active_revision=revision))
            atomic_json(root/asset/'revisions'/revision/'manifest.json',dict(schema=SCHEMA,
                adapter_version='previous-compatible-reader',adapter_code_sha256='previous-code',asset_id=asset,
                physical_identity=dict(asset_uuid=asset),revision_id=revision,complete=False,
                production_integration=False,hmi_physical_cpu_binding='UNKNOWN'))
            with self.assertRaisesRegex(ValueError,'INDEX_HASH_MISMATCH'):
                StagingScope(root,asset)


class DefaultWorkspacePortabilityTests(unittest.TestCase):
    def test_default_workspace_does_not_depend_on_the_installation_directory(self):
        from factory_desktop import paths
        self.assertTrue(hasattr(paths,'default_workspace'),'A writable user workspace default is missing')
        with tempfile.TemporaryDirectory() as name, patch.dict('os.environ',{'LOCALAPPDATA':name},clear=True):
            self.assertEqual(paths.default_workspace(),Path(name)/'FactoryExporter/Workspace')

    def test_source_launch_passes_its_python_to_legacy_tools_without_global_path_setup(self):
        from coordinator.runtime import configure_runtime
        with tempfile.TemporaryDirectory() as name:
            interpreter=Path(name)/'python.exe';interpreter.write_bytes(b'synthetic interpreter')
            environment={'PATH':'existing-search-path'}
            configure_runtime(executable=str(interpreter),frozen=False,environment=environment)
            self.assertEqual(environment.get('FACTORY_PRIVATE_PYTHON'),str(interpreter))
            self.assertTrue(environment['PATH'].startswith(str(interpreter.parent)))

    def test_pythonw_source_launch_resolves_sibling_console_python(self):
        from coordinator.runtime import configure_runtime, ensure_console_private_python
        with tempfile.TemporaryDirectory() as name:
            console=Path(name)/'python.exe';console.write_bytes(b'synthetic console python')
            gui=Path(name)/'pythonw.exe';gui.write_bytes(b'synthetic gui python')
            environment={'PATH':'existing-search-path'}
            configure_runtime(executable=str(gui),frozen=False,environment=environment)
            self.assertEqual(environment.get('FACTORY_PRIVATE_PYTHON'),str(console))
            self.assertTrue(environment['PATH'].startswith(str(console.parent)))
            inherited={'FACTORY_PRIVATE_PYTHON':str(gui)}
            self.assertEqual(ensure_console_private_python(inherited),console)
            self.assertEqual(inherited['FACTORY_PRIVATE_PYTHON'],str(console))


class HistoricNativeContextPortabilityTests(unittest.TestCase):
    def test_expired_research_campaign_and_file_time_do_not_block_standard_execution(self):
        import os
        import test_code_hash_admission as fixtures
        from coordinator.files import read_json
        fixture=fixtures.NativeCodeHashAdmissionTests();self.addCleanup(fixture.doCleanups)
        root,request=fixture.make_binding()
        campaign=read_json(root/'campaign.json');campaign['valid_until_utc']='2000-01-01T00:00:00+00:00'
        atomic_json(root/'campaign.json',campaign)
        worker=root/'worker.exe';stat=worker.stat();os.utime(worker,ns=(stat.st_atime_ns,stat.st_mtime_ns+10000000))
        try:binding=native_context.load_binding(root,request,require_qualification=False)
        except ValueError as error:self.fail('Historical campaign metadata still blocks work: '+str(error))
        self.assertNotIn('native_session_deadline_utc',binding['limits'])
