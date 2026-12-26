import json,unittest,os,sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import test_raw_artifacts as fixtures
from coordinator.pack_catalog import initialise
from factory_desktop.services.pack_sources import scan_saved_packs
from factory_desktop.services import classic_history


class RawLazyServiceTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.RawArtifactsTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.pack=scan_saved_packs(self.f.workspace,self.f.destination)['projects'][0];self.version=self.pack['versions'][0]
    def test_opening_version_reads_receipt_only_and_returns_component_placeholders(self):
        from factory_desktop.services.pack_version import load_saved_version
        seen=[];read=classic_history._read_pinned
        def record(path,*args,**kwargs):seen.append(path.name);return read(path,*args,**kwargs)
        with patch.object(classic_history,'_read_pinned',side_effect=record):
            result=load_saved_version(self.f.workspace,self.pack,self.version,[],lazy=True)
        self.assertEqual(result['raws'],[])
        roots=result['artifacts'][result['projects'][0]['id']]
        self.assertTrue(all(root.get('lazy') for root in roots))
        self.assertNotIn('BLOCK_EXPORT_STATUS.csv',seen);self.assertNotIn('STEP7_HARDWARE_NETWORK.json',seen)
    def test_program_expansion_reads_symbol_labels_without_opening_source_or_other_tables(self):
        from factory_desktop.services.raw_lazy import load_component
        seen=[]
        from factory_desktop.services import raw_artifacts
        read=raw_artifacts._member_bytes
        def record(prior,relative,**kwargs):seen.append(relative);return read(prior,relative,**kwargs)
        with patch.object(raw_artifacts,'_member_bytes',side_effect=record):
            result=load_component(self.f.workspace,self.pack,self.version,[],{'kind':'programs'})
        self.assertTrue(result['children']);self.assertEqual(len(result['raws']),3)
        self.assertEqual([name for name in seen if name.endswith('.asc')],
                         ['source/controllers/cpu/programs/one/SYMBOL_TABLE.asc'])
        self.assertIn('BLOCK_EXPORT_STATUS.csv', seen)
        self.assertFalse(any(name.startswith('derived/') or name.endswith('.awl') for name in seen))
        self.assertTrue(any(node.get('lazy_preview') for owner in result['children'] for program in owner['children'] for node in program['children']))
    def test_component_cache_reuses_only_unchanged_pinned_members(self):
        from factory_desktop.services.raw_lazy import load_component,clear_cache,cache_info
        clear_cache()
        spec={'kind':'hardware'}
        first=load_component(self.f.workspace,self.pack,self.version,[],spec)
        second=load_component(self.f.workspace,self.pack,self.version,[],spec)
        self.assertEqual(first,second);self.assertGreaterEqual(cache_info()['hits'],1)
        hardware=self.f.output/'STEP7_HARDWARE_NETWORK.json';hardware.write_bytes(b'changed')
        result=load_component(self.f.workspace,self.pack,self.version,[],spec)
        self.assertEqual(result['children'],[])
    def test_same_size_edit_with_restored_write_time_invalidates_cache(self):
        from factory_desktop.services.raw_lazy import load_component,clear_cache
        clear_cache();spec={'kind':'hardware'}
        before=load_component(self.f.workspace,self.pack,self.version,[],spec)
        self.assertTrue(before['children'])
        hardware=self.f.output/'STEP7_HARDWARE_NETWORK.json';info=hardware.stat()
        content=hardware.read_bytes();hardware.write_bytes(b' '*len(content))
        os.utime(hardware,ns=(info.st_atime_ns,info.st_mtime_ns))
        after=load_component(self.f.workspace,self.pack,self.version,[],spec)
        self.assertEqual(after['children'],[])
    def test_unavailable_change_token_bypasses_cache(self):
        from factory_desktop.services.raw_lazy import load_component,clear_cache,cache_info
        clear_cache()
        with patch('factory_desktop.services.raw_lazy.change_signature',return_value=None):
            load_component(self.f.workspace,self.pack,self.version,[],{'kind':'hardware'})
            load_component(self.f.workspace,self.pack,self.version,[],{'kind':'hardware'})
        self.assertEqual(cache_info()['entries'],0)
    def test_only_selected_table_is_decoded(self):
        from factory_desktop.services.raw_lazy import load_component
        spec={'kind':'derived','filename':'PROGRAM_STRUCTURE.csv','controller':'cpu','program':'one'}
        from factory_desktop.services import raw_artifacts
        seen=[];read=raw_artifacts._member_bytes
        def record(prior,relative,**kwargs):seen.append(relative);return read(prior,relative,**kwargs)
        with patch.object(raw_artifacts,'_member_bytes',side_effect=record):
            result=load_component(self.f.workspace,self.pack,self.version,[],spec)
        self.assertTrue(result['preview']['rows'])
        self.assertEqual([r for r in seen if r.startswith('derived/')],['derived/PROGRAM_STRUCTURE.csv'])

    def managed_version(self):
        """Register the synthetic fixture for comparisons through its package pins."""
        from factory_desktop.services.pack_sources import register_saved_packs
        from factory_desktop.services.raw_lazy import clear_cache
        clear_cache()
        self.addCleanup(clear_cache)
        catalog = initialise(self.f.destination, allow_existing=True)
        register_saved_packs(catalog, {'projects': [self.pack], 'warnings': []})
        pack = catalog.list_projects()[0]
        return catalog, pack, catalog.list_versions(pack['project_pack_id'])[0]

    def test_components_reuse_verified_context_and_hardware(self):
        from factory_desktop.services import pack_payloads, raw_artifacts
        from factory_desktop.services.raw_lazy import load_component
        catalog, pack, version = self.managed_version()
        with patch.object(pack_payloads, 'receipt_for_version', wraps=pack_payloads.receipt_for_version) as receipt, patch.object(
            raw_artifacts, '_hardware_nodes', wraps=raw_artifacts._hardware_nodes,
        ) as hardware:
            for kind in ('hardware', 'networks', 'hardware'):
                data = load_component(self.f.workspace, pack, version, [], {'kind': kind}, catalog.root)
                self.assertTrue(data['children'])
            self.assertEqual(receipt.call_count, 1)
            data = load_component(self.f.workspace, pack, version, [], {'kind': 'programs'}, catalog.root)
            self.assertEqual(len(data['raws']), 3)
            self.assertEqual(hardware.call_count, 1)

    def test_legacy_preview_reuses_index_and_rejects_changed_files(self):
        from factory_desktop.services import pack_payloads, pack_workspace
        from factory_desktop.services.preview import preview_raw
        from factory_desktop.services.raw_lazy import clear_cache, load_component
        catalog, pack, version = self.managed_version()
        records = load_component(self.f.workspace, pack, version, [], {'kind': 'programs'}, catalog.root)['raws']
        clear_cache()
        raw = records[0]
        with patch.object(pack_payloads, 'resolve_payloads', wraps=pack_payloads.resolve_payloads) as resolve:
            for record in records:
                self.assertEqual(pack_workspace.verify_legacy_member(record, self.f.workspace)[1], record['sha256'])
            self.assertEqual(resolve.call_count, 1)

        marker = self.f.output / 'STEP7_EXPORT_COMPLETE.json'
        managed = catalog.root / version['metadata']['receipt_reference']['path']
        original = self.f.workspace / version['locator']['receipt_relative']
        for control in (managed, original, marker):
            with self.subTest(control=control.name):
                self.assertTrue(preview_raw(raw, workspace=self.f.workspace)['text'])
                self.assertTrue(load_component(
                    self.f.workspace, pack, version, [], {'kind': 'hardware'}, catalog.root,
                )['children'])
                content = control.read_bytes()
                try:
                    control.write_bytes(b' ' * len(content))
                    with self.assertRaises((ValueError, OSError)):
                        pack_workspace.verify_legacy_member(raw, self.f.workspace)
                    with self.assertRaises((ValueError, OSError)):
                        load_component(self.f.workspace, pack, version, [], {'kind': 'hardware'}, catalog.root)
                finally:
                    control.write_bytes(content)
        self.assertTrue(preview_raw(raw, workspace=self.f.workspace)['text'])
        member = Path(raw['path'])
        member.write_bytes(b' ' * member.stat().st_size)
        result = preview_raw(raw, workspace=self.f.workspace)
        self.assertFalse(result['text'])
        self.assertIn('Содержимое файла изменилось', result['error'])
        with patch.object(pack_payloads, 'resolve_payloads', wraps=pack_payloads.resolve_payloads) as resolve:
            self.assertTrue(preview_raw(records[1], workspace=self.f.workspace)['text'])
            self.assertEqual(resolve.call_count, 1)

    def test_queue_wal_commit_revalidates_ownership_of_cached_raw(self):
        """A committed change to the job invalidates the cache before checkpointing."""
        from factory_desktop.services.pack_workspace import verify_legacy_member
        from factory_desktop.services.raw_lazy import load_component
        catalog, pack, version = self.managed_version()
        queue = self.f.workspace / 'state/jobs/queue.sqlite'
        with closing(sqlite3.connect(queue)) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA wal_autocheckpoint=0')
            raw = load_component(self.f.workspace, pack, version, [], {'kind': 'programs'}, catalog.root)['raws'][0]
            self.assertEqual(verify_legacy_member(raw, self.f.workspace)[1], raw['sha256'])
            checkpoint = queue.read_bytes()
            details = json.loads(db.execute('SELECT details FROM jobs').fetchone()[0])
            details['cleanup_proven'] = False
            db.execute('UPDATE jobs SET details=?', (json.dumps(details),))
            db.commit()
            self.assertEqual(queue.read_bytes(), checkpoint)
            with self.assertRaisesRegex(ValueError, 'не имеет подтверждённой'):
                verify_legacy_member(raw, self.f.workspace)

if __name__=='__main__':unittest.main()
