"""A relocation publishes only a verified owned copy; all fixtures are temporary."""
import hashlib
import importlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coordinator.files import canonical, digest, publish_bytes
from coordinator.pack_catalog import initialise, Catalog
from coordinator.pack_documents import Documents
from coordinator.pack_index import build_index,activate_index,get_active_index,search_index


class PackRelocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.catalog=initialise(self.root/'Исходная библиотека')
        try:self.api=importlib.import_module('coordinator.pack_relocation')
        except ModuleNotFoundError:self.fail('Safe checked relocation backend is not implemented')
        self.project=self.catalog.register_project('PLC / Стенд: 你好','TIA17',{'source_uuid':'explicit-fixture'})
        self.pid=self.project['project_pack_id'];self.raw=self.root/'Legacy/FB20.xml';self.raw.parent.mkdir()
        self.raw.write_bytes(b'<Document><SW.Blocks.FB><Name>MotorStart</Name></SW.Blocks.FB></Document>')
        self.pin=digest(self.raw)
        receipt=dict(schema='factory-job-receipt-v2',execution_kind='NATIVE',audit={'kind':'NATIVE','verified':True},
                     result={'files':[dict(path='legacy/FB20.xml',sha256=self.pin,bytes=self.raw.stat().st_size)]})
        self.receipt=self.root/'Legacy/RECEIPT.json';self.receipt.write_bytes(canonical(receipt));self.receipt_pin=digest(self.receipt)
        relative='Catalog/Receipts/'+self.receipt_pin+'.json'
        publish_bytes(self.catalog.root/relative,self.receipt.read_bytes(),immutable=True)
        self.version=self.catalog.add_version(self.pid,self.receipt_pin,{'kind':'workspace_legacy','origin_workspace':str(self.root/'OldWorkspace')},
                     '2026-11-21T12:00:00Z',self.raw.stat().st_size,'VERIFIED','PARTIAL',metadata={'receipt_reference':{'path':relative,'sha256':self.receipt_pin}})
        self.target=self.root/'Новая 你好'
        self.original={str(path):digest(path) for path in (self.raw,self.receipt,self.catalog.root/relative,self.catalog.root/'.factory-exporter-library.json')}

    def resolver(self,version):
        self.assertEqual(version['version_id'],self.version['version_id'])
        return [dict(relative_path='FB20.xml',source=self.raw,sha256=self.pin,bytes=self.raw.stat().st_size,original_member='legacy/FB20.xml'),
                dict(relative_path='RECEIPT.json',source=self.receipt,sha256=self.receipt_pin,bytes=self.receipt.stat().st_size,original_member='RECEIPT.json')]

    def add_document_and_index(self):
        from desktop.tests.test_pack_documents import pdf_bytes
        pdf=self.root/'Схема.pdf';pdf.write_bytes(pdf_bytes('Motor drawing'));docs=Documents(self.catalog)
        revision=docs.import_pdf(pdf,project_ids=[self.pid]);docs.set_primary_revision(self.pid,revision['document_id'],revision['revision_id'])
        from coordinator.pack_index import verified_pdf_pages
        _,pages=verified_pdf_pages(self.catalog,revision['revision_id'],project_pack_id=self.pid)
        objects=[dict(object_id='FB20',project_pack_id=self.pid,version_id=self.version['version_id'],raw_sha256=self.pin,
                      kind='XML',content=self.raw.read_bytes(),provenance={'member':'legacy/FB20.xml'},dependencies=[]),
                 dict(object_id='page1',project_pack_id=self.pid,revision_id=revision['revision_id'],raw_sha256=revision['sha256'],
                      kind='PDF_TEXT',content=pages[0]['text'],provenance={'page_number':1,'page_index':0,'document_id':revision['document_id'],
                        'revision_id':revision['revision_id'],'member':revision['relative_path']},dependencies=[])]
        choices=[dict(project_pack_id=self.pid,version_id=self.version['version_id']),dict(project_pack_id=self.pid,revision_id=revision['revision_id'])]
        index=build_index(self.catalog,choices,lambda:iter(objects));activate_index(self.catalog,index['index_id'])
        return revision,index

    def test_checked_copy_materializes_legacy_preserves_ids_pdf_index_and_never_deletes_source(self):
        revision,index=self.add_document_and_index()
        system=self.catalog.create_system('Линия',[self.pid])
        foreign=self.catalog.root/'CFE_Out/foreign.txt';foreign.parent.mkdir();foreign.write_bytes(b'do not relocate')
        config=self.catalog.root/'config/user.json';config.parent.mkdir();config.write_bytes(b'unchanged config')
        plan=self.api.prepare_relocation(self.catalog,self.target,resolver=self.resolver)
        self.assertFalse(self.target.exists());self.assertEqual(plan['library_id'],self.catalog.library_id)
        self.assertEqual(plan['legacy_version_ids'],[self.version['version_id']])
        source_db_pin=digest(self.catalog.root/'Catalog/library.sqlite')
        registry_pin=digest(self.catalog.root/'Indexes/indexes.sqlite')
        stages=[];moved=self.api.relocate_library(self.catalog,self.target,resolver=self.resolver,progress=lambda **value:stages.append(value))
        self.assertIsInstance(moved,Catalog);self.assertEqual(moved.library_id,self.catalog.library_id)
        self.assertEqual(moved.get_project(self.pid)['primary_version_id'],self.version['version_id'])
        self.assertEqual(moved.get_system(system['system_id'])['member_project_pack_ids'],[self.pid])
        version=moved.get_version(self.version['version_id']);self.assertEqual(version['locator']['kind'],'portable_bundle')
        manifest=json.loads((moved.root/version['locator']['manifest_path']).read_text())
        raw=next(row for row in manifest['files'] if row['relative_path']=='FB20.xml')
        self.assertEqual((moved.root/version['locator']['manifest_path']).parent.joinpath(raw['path']).read_bytes(),self.raw.read_bytes())
        self.assertEqual(self.catalog.get_version(self.version['version_id'])['locator']['kind'],'workspace_legacy')
        self.assertEqual(get_active_index(moved)['index_id'],index['index_id'])
        self.assertTrue(search_index(moved,index['index_id'],'MotorStart'))
        self.assertEqual(Documents(moved).list_links(revision['document_id'])[0]['primary_revision_id'],revision['revision_id'])
        self.assertFalse((moved.root/'CFE_Out').exists());self.assertFalse((moved.root/'config').exists())
        self.assertEqual(config.read_bytes(),b'unchanged config')
        self.assertEqual({path:digest(path) for path in self.original},self.original)
        self.assertEqual(digest(self.catalog.root/'Catalog/library.sqlite'),source_db_pin)
        self.assertEqual(digest(self.catalog.root/'Indexes/indexes.sqlite'),registry_pin)
        self.assertTrue({'PREPARE','COPY','VERIFY','PUBLISH'}.issubset({row['stage'] for row in stages}))

    def test_missing_or_changed_pinned_source_never_publishes_half_library(self):
        self.raw.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,self.version['version_id']):self.api.relocate_library(self.catalog,self.target,resolver=self.resolver)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.catalog.library_id,Catalog(self.catalog.root).library_id)

    def test_missing_legacy_resolver_member_error_identifies_project_and_version(self):
        def missing(version):raise FileNotFoundError('historical member missing')
        with self.assertRaisesRegex(ValueError,self.version['version_id']) as error:
            self.api.prepare_relocation(self.catalog,self.target,resolver=missing)
        self.assertIn(self.project['display_name'],str(error.exception))
        self.assertFalse(self.target.exists())

    def test_cancel_midcopy_keeps_old_root_and_existing_empty_target_unpublished(self):
        self.target.mkdir();cancelled={'value':False}
        def progress(**value):
            if value['stage']=='COPY':cancelled['value']=True
        with self.assertRaises(ValueError):self.api.relocate_library(self.catalog,self.target,resolver=self.resolver,
                                               cancel=lambda:cancelled['value'],progress=progress)
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertTrue((self.catalog.root/'.factory-exporter-library.json').exists())

    def test_foreign_nonempty_and_overlap_targets_rejected_before_writes(self):
        self.target.mkdir();sentinel=self.target/'foreign';sentinel.write_bytes(b'original')
        for target in (self.target,self.catalog.root,self.catalog.root/'Nested',self.catalog.root.parent):
            with self.subTest(target=target),self.assertRaises(ValueError):self.api.prepare_relocation(self.catalog,target,resolver=self.resolver)
        self.assertEqual(sentinel.read_bytes(),b'original')

    def test_legacy_requires_explicit_resolver_and_unsafe_file_paths_are_rejected(self):
        with self.assertRaises(ValueError):self.api.prepare_relocation(self.catalog,self.target)
        def bad(version):return [{**self.resolver(version)[0],'relative_path':'../escape'}]
        with self.assertRaises(ValueError):self.api.relocate_library(self.catalog,self.target,resolver=bad)
        self.assertFalse(self.target.exists())

    def test_copy_failure_leaves_no_marker_and_retry_works(self):
        with patch.object(self.api,'_copy_file',side_effect=OSError('controlled-copy-failure')):
            with self.assertRaisesRegex(OSError,'controlled-copy-failure'):
                self.api.relocate_library(self.catalog,self.target,resolver=self.resolver)
        self.assertFalse(self.target.exists())
        moved=self.api.relocate_library(self.catalog,self.target,resolver=self.resolver)
        self.assertEqual(moved.library_id,self.catalog.library_id)

    def test_already_portable_library_can_move_again_without_resolver_or_old_workspace(self):
        first=self.api.relocate_library(self.catalog,self.target,resolver=self.resolver)
        self.raw.unlink();self.receipt.unlink()
        second=self.api.relocate_library(first,self.root/'Second move')
        self.assertEqual(second.get_version(self.version['version_id'])['locator'],first.get_version(self.version['version_id'])['locator'])
        self.assertEqual(second.library_id,first.library_id)

    def test_reparse_target_is_rejected_without_changing_external_directory(self):
        outside=self.root/'Outside';outside.mkdir();link=self.root/'Link'
        try:os.symlink(outside,link,target_is_directory=True)
        except OSError as error:
            if os.name!='nt':self.skipTest(str(error))
            result=subprocess.run(['cmd','/c','mklink','/J',str(link),str(outside)],capture_output=True)
            if result.returncode:self.skipTest('Temporary junction unavailable')
        try:
            with self.assertRaises(ValueError):self.api.prepare_relocation(self.catalog,link,resolver=self.resolver)
            self.assertEqual(list(outside.iterdir()),[])
        finally:
            if link.is_symlink():link.unlink()
            else:link.rmdir()

    def test_cancel_at_publication_keeps_target_without_marker_and_source_usable(self):
        flag={'cancel':False}
        def progress(**event):
            if event['stage']=='PUBLISH':flag['cancel']=True
        with self.assertRaises(ValueError):self.api.relocate_library(self.catalog,self.target,resolver=self.resolver,
                                            cancel=lambda:flag['cancel'],progress=progress)
        self.assertFalse(self.target.exists());self.assertEqual(self.catalog.get_project(self.pid)['project_pack_id'],self.pid)

    def test_actual_classic_resolver_materialization_retains_full_tree_with_same_version_uuid(self):
        from desktop.tests.test_raw_artifacts import RawArtifactsTests
        from factory_desktop.services.pack_sources import scan_saved_packs,register_saved_packs
        from factory_desktop.services.pack_payloads import resolve_payloads
        from factory_desktop.services.portable_classic import load_portable_classic
        fixture=RawArtifactsTests('test_exact_program_owns_its_awl_and_derived_rows');fixture.setUp()
        try:
            source=initialise(self.root/'Classic source');register_saved_packs(source,scan_saved_packs(fixture.workspace,fixture.destination))
            pack=source.list_projects()[0];version=source.list_versions(pack['project_pack_id'])[0]
            before={str(path):digest(path) for path in fixture.output.rglob('*') if path.is_file()}
            target=self.api.relocate_library(source,self.root/'Классика 你好',resolver=lambda v:list(resolve_payloads(source,v,fixture.workspace)))
            copied=target.get_version(version['version_id']);self.assertEqual(copied['version_id'],version['version_id'])
            hidden=fixture.output.parent/'Unavailable export';fixture.output.rename(hidden)
            try:data=load_portable_classic(target,target.get_project(pack['project_pack_id']),copied)
            finally:hidden.rename(fixture.output)
            self.assertEqual(len(data['raws']),3);self.assertIn('Local symbol',str(data['artifacts']))
            self.assertIn('CP 343-1 Lean',str(data['artifacts']))
            self.assertEqual({path:digest(path) for path in before},before)
        finally:fixture.doCleanups()


if __name__=='__main__':unittest.main()
