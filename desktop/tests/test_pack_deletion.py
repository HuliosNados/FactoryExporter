"""Backend and service tests for safe Project Pack & RAW version deletion.

All fixtures live strictly inside ``tempfile.TemporaryDirectory()``; the live
library, original Siemens projects, and repository assets are never touched.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from coordinator.files import canonical, digest, publish_bytes
from coordinator.pack_catalog import Catalog, CatalogError, NotFound, initialise
from coordinator.pack_documents import Documents
from coordinator.pack_index import activate_index, build_index, get_active_index
from factory_desktop.services.pack_deletion import (
    execute_project_deletion,
    execute_version_deletion,
    inspect_project_deletion,
    inspect_version_deletion,
)
from factory_desktop.services.pack_sources import (
    merge_saved_catalog,
    register_saved_packs,
    scan_saved_packs,
)


def _pdf_bytes(text='Sheet 1'):
    from desktop.tests.test_pack_documents import pdf_bytes
    return pdf_bytes(text)


def _make_readonly(path: Path) -> None:
    os.chmod(path, stat.S_IREAD)


class PackDeletionBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.workspace = self.root / 'workspace'
        (self.workspace / 'state/jobs/receipts').mkdir(parents=True)
        self.queue_db_path = self.workspace / 'state/jobs/queue.sqlite'
        self.queue_db = sqlite3.connect(self.queue_db_path)
        self.addCleanup(self.queue_db.close)
        self.queue_db.execute('CREATE TABLE jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
        self.queue_db.commit()

        self.siemens_dir = self.root / 'SiemensOriginals'
        self.siemens_dir.mkdir()
        self.tia_source = self.siemens_dir / 'Line1.ap17'
        self.tia_source.write_bytes(b'ORIGINAL_TIA_PROJECT_BYTES')
        self.classic_source = self.siemens_dir / 'ClassicProj'
        self.classic_source.mkdir()
        self.classic_s7p = self.classic_source / 'ClassicProj.s7p'
        self.classic_s7p.write_bytes(b'ORIGINAL_CLASSIC_PROJECT_BYTES')

    def _add_tia_job(self, destination: Path, job_id='job-tia-1', name='Line1', stamp='2026-11-21T01:00:00+00:00',
                     payload_text=b'<Document><SW.Blocks.FB><Name>Motor</Name></SW.Blocks.FB></Document>',
                     make_export_dir=True, make_readonly=False):
        raw_rel = f'state/jobs/tia_v17/{job_id}/raw/FB20.xml'
        raw_path = self.workspace / raw_rel
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_bytes(payload_text)
        raw_sha = digest(raw_path)
        raw_size = raw_path.stat().st_size

        request = dict(
            source=dict(
                format='TIA_PORTAL',
                exact_version='17',
                path=str(self.tia_source),
                display_name=name,
                descriptor_id=str(self.tia_source),
            ),
            identity=dict(scope='PROJECT_ONLY'),
            delivery=dict(destination=str(destination)),
        )
        receipt = dict(
            schema='factory-job-receipt-v2',
            job_id=job_id,
            execution_kind='NATIVE',
            native_verified=True,
            audit=dict(verified=True, kind='NATIVE'),
            request=request,
            result=dict(
                schema='factory-tia-v17-result-v1',
                files=[dict(path=raw_rel, bytes=raw_size, sha256=raw_sha)],
            ),
        )
        data = canonical(receipt)
        receipt_path = self.workspace / f'state/jobs/receipts/{job_id}.json'
        receipt_path.write_bytes(data)
        receipt_sha = hashlib.sha256(data).hexdigest()
        details = dict(
            sealed=True,
            cleanup_proven=True,
            receipt=dict(path=receipt_path.relative_to(self.workspace).as_posix(), sha256=receipt_sha),
        )
        self.queue_db.execute(
            'INSERT INTO jobs VALUES(?,?,?,?,?)',
            (job_id, 'SUCCEEDED', json.dumps(request), json.dumps(details), stamp),
        )
        self.queue_db.commit()

        export_dir = None
        if make_export_dir:
            export_dir = destination / f'export_{job_id}'
            (export_dir / 'payload').mkdir(parents=True, exist_ok=True)
            copied = export_dir / 'payload/000000_FB20.xml'
            copied.write_bytes(payload_text)
            if make_readonly:
                _make_readonly(copied)
        if make_readonly:
            _make_readonly(raw_path)
        return dict(job_id=job_id, receipt_sha256=receipt_sha, raw_path=raw_path, export_dir=export_dir, raw_sha=raw_sha)

    def _add_classic_job(self, destination: Path, run_folder_name='ClassicRun_01', job_id='job-cls-1',
                         name='ClassicLine', stamp='2026-11-21T03:00:00+00:00',
                         copy_into_library: Path | None = None, make_readonly=False):
        output_dir = destination / run_folder_name
        output_dir.mkdir(parents=True, exist_ok=True)
        awl = output_dir / 'OB1.awl'
        awl.write_bytes(b'ORGANIZATION_BLOCK OB1\nEND_ORGANIZATION_BLOCK\n')
        marker = output_dir / 'STEP7_EXPORT_COMPLETE.json'
        marker.write_bytes(canonical({'status': 'COMPLETE', 'job_id': job_id}))
        raw_files = [
            dict(path=str(awl), bytes=awl.stat().st_size, sha256=digest(awl)),
            dict(path=str(marker), bytes=marker.stat().st_size, sha256=digest(marker)),
        ]
        request = dict(
            source=dict(
                format='STEP7_CLASSIC',
                exact_version='5.6',
                path=str(self.classic_s7p),
                display_name=name,
                descriptor_id=str(self.classic_s7p),
            ),
            identity=dict(scope='PROJECT_ONLY'),
            delivery=dict(destination=str(destination)),
        )
        receipt = dict(
            schema='factory-job-receipt-v2',
            job_id=job_id,
            execution_kind='NATIVE',
            native_verified=True,
            audit=dict(verified=True, kind='NATIVE'),
            request=request,
            result=dict(
                schema='factory-classic-legacy-result-v1',
                direct_output=True,
                source_mode='ORIGINAL',
                output_path=str(output_dir),
                raw_files=raw_files,
            ),
        )
        data = canonical(receipt)
        receipt_path = self.workspace / f'state/jobs/receipts/{job_id}.json'
        receipt_path.write_bytes(data)
        receipt_sha = hashlib.sha256(data).hexdigest()
        details = dict(
            sealed=True,
            cleanup_proven=True,
            receipt=dict(path=receipt_path.relative_to(self.workspace).as_posix(), sha256=receipt_sha),
        )
        self.queue_db.execute(
            'INSERT INTO jobs VALUES(?,?,?,?,?)',
            (job_id, 'SUCCEEDED', json.dumps(request), json.dumps(details), stamp),
        )
        self.queue_db.commit()

        copied_dir = None
        if copy_into_library is not None:
            copied_dir = copy_into_library / run_folder_name
            copied_dir.mkdir(parents=True, exist_ok=True)
            (copied_dir / 'OB1.awl').write_bytes(awl.read_bytes())
            (copied_dir / 'STEP7_EXPORT_COMPLETE.json').write_bytes(marker.read_bytes())
            if make_readonly:
                _make_readonly(copied_dir / 'OB1.awl')
                _make_readonly(copied_dir / 'STEP7_EXPORT_COMPLETE.json')
        return dict(job_id=job_id, receipt_sha256=receipt_sha, output_dir=output_dir, copied_dir=copied_dir)

    def _add_portable_version(self, catalog: Catalog, pid: str, version_id: str, receipt_sha: str,
                              payload_bytes=b'<Document><SW.Blocks.FC><Name>Pump</Name></SW.Blocks.FC></Document>',
                              exported_at='2026-11-22T10:00:00+00:00', make_primary=True, make_readonly=False):
        vdir = catalog.root / 'RAW/versions' / version_id
        payload_file = vdir / 'payload/FC10.xml'
        payload_file.parent.mkdir(parents=True, exist_ok=True)
        payload_file.write_bytes(payload_bytes)
        payload_sha = digest(payload_file)
        manifest_files = [dict(relative_path='FC10.xml', path='payload/FC10.xml', sha256=payload_sha, bytes=len(payload_bytes))]
        manifest_path = vdir / 'MANIFEST.json'
        publish_bytes(
            manifest_path,
            canonical(dict(schema='factory-portable-raw-v1', version_id=version_id, files=manifest_files)) + b'\n',
            immutable=True,
        )
        receipt_rel = f'Catalog/Receipts/{receipt_sha}.json'
        receipt_path = catalog.root / receipt_rel
        if not receipt_path.exists():
            receipt_doc = dict(
                schema='factory-job-receipt-v2',
                execution_kind='NATIVE',
                audit=dict(kind='NATIVE', verified=True),
                result=dict(files=[dict(path='FC10.xml', sha256=payload_sha, bytes=len(payload_bytes))]),
            )
            publish_bytes(receipt_path, canonical(receipt_doc), immutable=True)
        actual_receipt_sha = digest(receipt_path)
        if actual_receipt_sha != receipt_sha:
            # Rename receipt file so filename == real sha256 for index verification parity
            receipt_rel = f'Catalog/Receipts/{actual_receipt_sha}.json'
            new_path = catalog.root / receipt_rel
            if not new_path.exists():
                receipt_path.rename(new_path)
            else:
                receipt_path.unlink()
            receipt_path = new_path
            receipt_sha = actual_receipt_sha
        if make_readonly:
            _make_readonly(payload_file)
            _make_readonly(manifest_path)
            _make_readonly(receipt_path)
        locator = dict(
            kind='portable_bundle',
            manifest_path=f'RAW/versions/{version_id}/MANIFEST.json',
            manifest_sha256=digest(manifest_path),
        )
        metadata = dict(
            files=[dict(path='FC10.xml', sha256=payload_sha, bytes=len(payload_bytes))],
            receipt_reference=dict(path=receipt_rel, sha256=receipt_sha),
        )
        version = catalog.add_version(
            pid,
            receipt_sha,
            locator,
            exported_at,
            len(payload_bytes),
            'VERIFIED',
            'COMPLETE',
            make_primary=make_primary,
            version_id=version_id,
            metadata=metadata,
        )
        return version, vdir, receipt_path, payload_sha

    def test_backwards_compatible_migration_and_catalog_deletion_audit_and_primary_reset(self):
        lib = self.root / 'LibraryLegacyDb'
        catalog = initialise(lib)
        # Simulate an older v1 library.sqlite created before `deleted_receipts` existed.
        with closing(sqlite3.connect(lib / 'Catalog/library.sqlite')) as db:
            db.execute('DROP TABLE IF EXISTS deleted_receipts')
            db.commit()

        before_pin = digest(lib / 'Catalog/library.sqlite')
        reopened = Catalog(lib)
        self.assertEqual(reopened.deleted_receipt_hashes(), set())
        self.assertEqual(digest(lib / 'Catalog/library.sqlite'), before_pin)

        p1 = reopened.register_project('PumpLine', 'TIA_PORTAL', {'id': 'p1'}, legacy_alias='alias-1')
        p2 = reopened.register_project('OtherLine', 'TIA_PORTAL', {'id': 'p2'}, legacy_alias='alias-2')
        pid1, pid2 = p1['project_pack_id'], p2['project_pack_id']

        v1 = reopened.add_version(pid1, '1' * 64, {'kind': 'relative', 'path': 'a.json'}, '2026-11-21T01:00:00Z', 100, 'VERIFIED', 'COMPLETE', make_primary=True)
        v2 = reopened.add_version(pid1, '2' * 64, {'kind': 'relative', 'path': 'b.json'}, '2026-11-22T01:00:00Z', 200, 'VERIFIED', 'PARTIAL', make_primary=False)
        with reopened._connection(True) as db:
            reopened._record_import_arrivals(db, pid1, True, [v1['version_id'], v2['version_id']])

        system = reopened.create_system('LineSystem', [pid1, pid2])
        pdf_path = self.root / 'manual.pdf'
        pdf_path.write_bytes(_pdf_bytes('Pump manual'))
        docs = Documents(reopened)
        rev = docs.import_pdf(pdf_path, project_ids=[pid1, pid2])
        docs.set_primary_document(pid1, rev['document_id'])

        # Delete primary version v1 -> primary_version_id must become NULL (not silently promoted to v2!)
        removed_v = reopened.delete_version(pid1, v1['version_id'])
        self.assertEqual(removed_v['version_id'], v1['version_id'])
        self.assertIsNone(reopened.get_project(pid1)['primary_version_id'])
        self.assertEqual(len(reopened.list_versions(pid1)), 1)
        self.assertIn('1' * 64, reopened.deleted_receipt_hashes())
        audit_ops = [entry['operation'] for entry in reopened.list_audit()]
        self.assertIn('DELETE_VERSION', audit_ops)

        # Delete entire project p1 -> cleans system_members, doc_links, doc_primary_documents,
        # legacy_aliases, catalog_arrivals, versions, projects; preserves shared doc_documents/doc_blobs!
        removed_p = reopened.delete_project(pid1)
        self.assertEqual(removed_p['project_pack_id'], pid1)
        with self.assertRaises(NotFound):
            reopened.get_project(pid1)
        self.assertIsNone(reopened.find_project_by_legacy_alias('alias-1'))
        self.assertEqual(reopened.deleted_receipt_hashes(), {'1' * 64, '2' * 64})
        self.assertEqual(reopened.get_system(system['system_id'])['member_project_pack_ids'], [pid2])
        self.assertEqual([d['document_id'] for d in docs.list_documents(pid2)], [rev['document_id']])
        self.assertTrue(docs.resolve_revision(rev['revision_id']).is_file())
        self.assertIn('DELETE_PROJECT', [entry['operation'] for entry in reopened.list_audit()])

    def test_anti_resurrection_in_merge_and_register_and_future_new_export(self):
        lib = self.root / 'LibraryAntiResurrect'
        lib.mkdir()
        catalog = initialise(lib, allow_existing=True)
        j1 = self._add_tia_job(lib, job_id='tia-run-1', stamp='2026-11-21T01:00:00+00:00', payload_text=b'<V1/>')
        j2 = self._add_tia_job(lib, job_id='tia-run-2', stamp='2026-11-21T02:00:00+00:00', payload_text=b'<V2/>')

        scan = scan_saved_packs(self.workspace, lib)
        register_saved_packs(catalog, scan)
        proj = catalog.list_projects()[0]
        pid = proj['project_pack_id']
        versions = {v['receipt_sha256']: v for v in catalog.list_versions(pid)}
        self.assertEqual(len(versions), 2)

        # Delete version 1 only: must not resurrect in merge_saved_catalog or register_saved_packs
        catalog.delete_version(pid, versions[j1['receipt_sha256']]['version_id'])
        merged = merge_saved_catalog(catalog, scan_saved_packs(self.workspace, lib))
        self.assertEqual(len(merged['projects']), 1)
        self.assertEqual([v['receipt_sha256'] for v in merged['projects'][0]['versions']], [j2['receipt_sha256']])
        register_saved_packs(catalog, scan_saved_packs(self.workspace, lib))
        self.assertEqual(len(catalog.list_versions(pid)), 1)

        # Delete the remaining version via delete_version (project stays with 0 versions):
        # merge_saved_catalog must handle 0 surviving versions cleanly without crashing or resurrecting.
        catalog.delete_version(pid, versions[j2['receipt_sha256']]['version_id'])
        merged_zero = merge_saved_catalog(catalog, scan_saved_packs(self.workspace, lib))
        self.assertEqual(len(merged_zero['projects']), 1)
        self.assertEqual(merged_zero['projects'][0]['version_count'], 0)
        self.assertIsNone(merged_zero['projects'][0]['latest_exported_at'])

        # Delete entire project: must not resurrect in merge_saved_catalog or register_saved_packs
        catalog.delete_project(pid)
        merged_empty = merge_saved_catalog(catalog, scan_saved_packs(self.workspace, lib))
        self.assertEqual(merged_empty['projects'], [])
        register_saved_packs(catalog, scan_saved_packs(self.workspace, lib))
        self.assertEqual(catalog.list_projects(), [])

        # New real export in the future with a new receipt_sha256 MUST register normally!
        j3 = self._add_tia_job(lib, job_id='tia-run-3', stamp='2026-11-22T09:00:00+00:00', payload_text=b'<V3/>')
        scan_new = scan_saved_packs(self.workspace, lib)
        merged_new = merge_saved_catalog(catalog, scan_new)
        self.assertEqual(len(merged_new['projects']), 1)
        self.assertEqual([v['receipt_sha256'] for v in merged_new['projects'][0]['versions']], [j3['receipt_sha256']])
        register_saved_packs(catalog, scan_new)
        projects_after = catalog.list_projects()
        self.assertEqual(len(projects_after), 1)
        new_pid = projects_after[0]['project_pack_id']
        self.assertEqual([v['receipt_sha256'] for v in catalog.list_versions(new_pid)], [j3['receipt_sha256']])

    def test_active_index_blocks_deletion_and_inactive_index_protects_disk_files(self):
        lib = self.root / 'LibraryIndexed'
        catalog = initialise(lib)
        p1 = catalog.register_project('IndexedPack', 'TIA_PORTAL', {'id': 'idx-1'})
        p2 = catalog.register_project('OtherPack', 'TIA_PORTAL', {'id': 'idx-2'})
        pid1, pid2 = p1['project_pack_id'], p2['project_pack_id']

        v1, v1_dir, v1_receipt, v1_sha = self._add_portable_version(
            catalog, pid1, '11111111-1111-4111-8111-111111111111', 'a' * 64, payload_bytes=b'<Document><SW.Blocks.FC><Name>Alpha</Name></SW.Blocks.FC></Document>'
        )
        v2, v2_dir, v2_receipt, v2_sha = self._add_portable_version(
            catalog, pid1, '22222222-2222-4222-8222-222222222222', 'b' * 64, payload_bytes=b'<Document><SW.Blocks.FC><Name>Beta</Name></SW.Blocks.FC></Document>', make_primary=False
        )
        v_other, _, _, other_sha = self._add_portable_version(
            catalog, pid2, '33333333-3333-4333-8333-333333333333', 'c' * 64, payload_bytes=b'<Document><SW.Blocks.FC><Name>Gamma</Name></SW.Blocks.FC></Document>'
        )

        # Build & activate index referencing pid1/v1
        idx1 = build_index(
            catalog,
            [dict(project_pack_id=pid1, version_id=v1['version_id'])],
            lambda: iter([dict(
                object_id='FC10.xml',
                project_pack_id=pid1,
                version_id=v1['version_id'],
                raw_sha256=v1_sha,
                kind='XML',
                content=b'<Document><SW.Blocks.FC><Name>Alpha</Name></SW.Blocks.FC></Document>',
                provenance={'member': 'FC10.xml'},
                dependencies=[],
            )]),
        )
        activate_index(catalog, idx1['index_id'])

        # Active index must hard-block deleting both the project and v1
        plan_proj = inspect_project_deletion(catalog, pid1)
        self.assertTrue(plan_proj['blocked'])
        self.assertIn('индекс', plan_proj['block_reason'].lower())
        with self.assertRaises(CatalogError):
            execute_project_deletion(catalog, pid1, delete_files=True)

        plan_v1 = inspect_version_deletion(catalog, pid1, v1['version_id'])
        self.assertTrue(plan_v1['blocked'])
        with self.assertRaises(CatalogError):
            execute_version_deletion(catalog, pid1, v1['version_id'], delete_files=True)
        self.assertTrue(v1_dir.exists())

        # Unindexed v2 CAN still be inspected/deleted while idx1 is active
        plan_v2 = inspect_version_deletion(catalog, pid1, v2['version_id'])
        self.assertFalse(plan_v2['blocked'])

        # Switch active index to idx2 (referencing only pid2/v_other) -> idx1 becomes INACTIVE
        idx2 = build_index(
            catalog,
            [dict(project_pack_id=pid2, version_id=v_other['version_id'])],
            lambda: iter([dict(
                object_id='FC10.xml',
                project_pack_id=pid2,
                version_id=v_other['version_id'],
                raw_sha256=other_sha,
                kind='XML',
                content=b'<Document><SW.Blocks.FC><Name>Gamma</Name></SW.Blocks.FC></Document>',
                provenance={'member': 'FC10.xml'},
                dependencies=[],
            )]),
        )
        activate_index(catalog, idx2['index_id'])
        self.assertEqual(get_active_index(catalog)['index_id'], idx2['index_id'])

        # Now pid1 deletion is allowed with warning inactive_index_count=1,
        # AND delete_files=True must SKIP v1's files (referenced by inactive idx1) while deleting v2's files!
        plan_proj_after = inspect_project_deletion(catalog, pid1)
        self.assertFalse(plan_proj_after['blocked'])
        self.assertEqual(plan_proj_after['inactive_index_count'], 1)
        report = execute_project_deletion(catalog, pid1, delete_files=True)
        self.assertEqual(report['deleted_version_count'], 2)
        self.assertTrue(v1_dir.exists(), 'Files referenced by an inactive saved index snapshot must NEVER be deleted')
        self.assertTrue(v1_receipt.exists(), 'Receipt referenced by an inactive saved index snapshot must NEVER be deleted')
        self.assertFalse(v2_dir.exists(), 'Exclusive unindexed version files should be deleted')
        self.assertFalse(v2_receipt.exists())
        self.assertTrue(any(str(v1_dir.resolve()) in s['path'] for s in report['skipped_paths']))

    def test_delete_files_false_preserves_disk_and_true_handles_readonly_and_protects_shared(self):
        lib = self.root / 'LibraryDiskCleanup'
        lib.mkdir()
        catalog = initialise(lib, allow_existing=True)
        # 1. Portable bundle with read-only files + second version sharing nothing
        p = catalog.register_project('PortablePack', 'TIA_PORTAL', {'id': 'port-1'})
        pid = p['project_pack_id']
        v1, v1_dir, v1_receipt, _ = self._add_portable_version(
            catalog, pid, '44444444-4444-4444-8444-444444444444', 'd' * 64,
            payload_bytes=b'<Portable1/>', make_readonly=True,
        )
        v2, v2_dir, v2_receipt, _ = self._add_portable_version(
            catalog, pid, '55555555-5555-4555-8555-555555555555', 'e' * 64,
            payload_bytes=b'<Portable2/>', make_primary=False, make_readonly=True,
        )

        # delete_files=False leaves v1 files intact
        rep_keep = execute_version_deletion(catalog, pid, v1['version_id'], delete_files=False)
        self.assertEqual(rep_keep['bytes_freed'], 0)
        self.assertTrue(v1_dir.exists())
        self.assertTrue(v1_receipt.exists())

        # delete_files=True on v2 deletes read-only files of v2 without touching library DB
        rep_del = execute_version_deletion(catalog, pid, v2['version_id'], delete_files=True)
        self.assertGreater(rep_del['bytes_freed'], 0)
        self.assertFalse(v2_dir.exists())
        self.assertFalse(v2_receipt.exists())
        self.assertTrue((lib / 'Catalog/library.sqlite').is_file())
        self.assertTrue((lib / '.factory-exporter-library.json').is_file())

        # Two separate projects sharing the exact same managed Catalog/Receipts/<sha>.json:
        # deleting project A with delete_files=True removes A's RAW/versions dir but MUST preserve
        # the shared Catalog/Receipts/<sha>.json because project B still references it!
        pa = catalog.register_project('ForkA', 'TIA_PORTAL', {'id': 'fork-a'})
        pb = catalog.register_project('ForkB', 'TIA_PORTAL', {'id': 'fork-b'})
        va, va_dir, shared_receipt, _ = self._add_portable_version(
            catalog, pa['project_pack_id'], '99999999-9999-4999-8999-999999999991', '9' * 64,
            payload_bytes=b'<SharedReceiptPayload/>',
        )
        vb, vb_dir, shared_receipt_b, _ = self._add_portable_version(
            catalog, pb['project_pack_id'], '99999999-9999-4999-8999-999999999992', va['receipt_sha256'],
            payload_bytes=b'<SharedReceiptPayload/>',
        )
        self.assertEqual(shared_receipt, shared_receipt_b)
        rep_shared = execute_project_deletion(catalog, pa['project_pack_id'], delete_files=True)
        self.assertFalse(va_dir.exists())
        self.assertTrue(vb_dir.exists())
        self.assertTrue(shared_receipt.is_file(), 'Shared receipt copy referenced by another project must be preserved')
        self.assertTrue(any(str(shared_receipt.resolve()) in s['path'] for s in rep_shared['skipped_paths']))

    def test_workspace_legacy_tia_and_classic_disk_cleanup_respects_boundaries(self):
        lib = self.root / 'LibraryLegacyDisk'
        lib.mkdir()
        catalog = initialise(lib, allow_existing=True)

        # TIA: two jobs in verified workspace + library/export_<job_id>
        tia1 = self._add_tia_job(lib, job_id='tia-del-1', stamp='2026-11-21T01:00:00+00:00', payload_text=b'<Tia1/>', make_readonly=True)
        tia2 = self._add_tia_job(lib, job_id='tia-keep-2', stamp='2026-11-21T02:00:00+00:00', payload_text=b'<Tia2/>', make_readonly=True)
        register_saved_packs(catalog, scan_saved_packs(self.workspace, lib))
        tia_proj = catalog.list_projects()[0]
        tia_pid = tia_proj['project_pack_id']
        tia_versions = {v['receipt_sha256']: v for v in catalog.list_versions(tia_pid)}

        # Delete only tia1 with delete_files=True -> deletes tia1 export dir + workspace/state/jobs/tia_v17/tia-del-1 + receipt copy,
        # NEVER touches queue.sqlite, tia2, or original Siemens .ap17!
        report_tia = execute_version_deletion(
            catalog, tia_pid, tia_versions[tia1['receipt_sha256']]['version_id'],
            delete_files=True, workspace=self.workspace,
        )
        self.assertGreater(report_tia['bytes_freed'], 0)
        self.assertFalse(tia1['export_dir'].exists())
        self.assertFalse((self.workspace / 'state/jobs/tia_v17/tia-del-1').exists())
        self.assertFalse((lib / f"Catalog/Receipts/{tia1['receipt_sha256']}.json").exists())
        self.assertTrue(tia2['export_dir'].exists())
        self.assertTrue((self.workspace / 'state/jobs/tia_v17/tia-keep-2/raw/FB20.xml').is_file())
        self.assertTrue(self.queue_db_path.is_file())
        self.assertEqual(self.tia_source.read_bytes(), b'ORIGINAL_TIA_PROJECT_BYTES')

        # Classic 1: copied run inside catalog.root (destination is external FE-Out, copied into lib)
        ext_out = self.root / 'ExternalFEOut'
        ext_out.mkdir()
        cls_copied = self._add_classic_job(
            ext_out, run_folder_name='ClassicCopied', job_id='cls-copied-1',
            copy_into_library=lib, make_readonly=True,
        )
        register_saved_packs(catalog, scan_saved_packs(self.workspace, ext_out))
        cls_proj = next(p for p in catalog.list_projects() if p['environment'] == 'STEP7_CLASSIC')
        rep_cls = execute_project_deletion(catalog, cls_proj['project_pack_id'], delete_files=True, workspace=self.workspace)
        self.assertGreater(rep_cls['bytes_freed'], 0)
        self.assertFalse(cls_copied['copied_dir'].exists(), 'Copied Classic run inside catalog.root must be deleted')
        self.assertTrue(cls_copied['output_dir'].exists(), 'External Classic output outside catalog.root must remain untouched')
        self.assertEqual(self.classic_s7p.read_bytes(), b'ORIGINAL_CLASSIC_PROJECT_BYTES')

        # Classic 2: external-only run (NOT copied inside catalog.root) -> must NOT delete external output & must report skipped_paths
        cls_ext = self._add_classic_job(
            ext_out, run_folder_name='ClassicExternalOnly', job_id='cls-ext-2',
            copy_into_library=None,
        )
        register_saved_packs(catalog, scan_saved_packs(self.workspace, ext_out))
        cls_proj2 = next(p for p in catalog.list_projects() if p['environment'] == 'STEP7_CLASSIC')
        rep_cls2 = execute_project_deletion(catalog, cls_proj2['project_pack_id'], delete_files=True, workspace=self.workspace)
        self.assertTrue(cls_ext['output_dir'].exists(), 'External Classic output outside catalog.root must NEVER be deleted')
        self.assertTrue(any(str(cls_ext['output_dir'].resolve()) in s['path'] for s in rep_cls2['skipped_paths']))

    def test_symlink_or_junction_inside_version_dir_is_never_followed_or_deleted(self):
        lib = self.root / 'LibraryReparse'
        catalog = initialise(lib)
        p = catalog.register_project('ReparsePack', 'TIA_PORTAL', {'id': 'rep-1'})
        pid = p['project_pack_id']
        v, vdir, _, _ = self._add_portable_version(
            catalog, pid, '66666666-6666-4666-8666-666666666666', 'f' * 64,
        )

        external = self.root / 'ExternalSecret'
        external.mkdir()
        sentinel = external / 'keep.txt'
        sentinel.write_bytes(b'MUST_SURVIVE')
        link_path = vdir / 'linked_external'

        created_link = False
        try:
            os.symlink(external, link_path, target_is_directory=True)
            created_link = True
        except OSError:
            if os.name == 'nt':
                res = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link_path), str(external)], capture_output=True)
                created_link = res.returncode == 0
        if not created_link:
            self.skipTest('Symlink/junction creation unavailable in this environment')

        try:
            report = execute_project_deletion(catalog, pid, delete_files=True)
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_bytes(), b'MUST_SURVIVE')
            self.assertTrue(any('linked_external' in s['path'] for s in report['skipped_paths']))
        finally:
            if link_path.exists() or link_path.is_symlink():
                if link_path.is_symlink():
                    link_path.unlink()
                else:
                    link_path.rmdir()

    def test_tia_workspace_copy_never_deletes_origin_workspace_files(self):
        lib = self.root / 'LibraryForeignWorkspace'
        lib.mkdir()
        catalog = initialise(lib, allow_existing=True)
        tia = self._add_tia_job(lib, job_id='tia-origin-1', stamp='2026-11-21T01:00:00+00:00', payload_text=b'<OriginData/>')
        register_saved_packs(catalog, scan_saved_packs(self.workspace, lib))
        pid = catalog.list_projects()[0]['project_pack_id']

        other_workspace = self.root / 'CopyWorkspace'
        other_workspace.mkdir()

        plan = inspect_project_deletion(catalog, pid, workspace=other_workspace)
        origin_job_dir = (self.workspace / 'state/jobs/tia_v17/tia-origin-1').resolve()
        self.assertFalse(any(str(origin_job_dir) in p for p in plan['deletable_paths']))
        self.assertTrue(any(str(origin_job_dir) in s['path'] for s in plan['skipped_paths']))

        report = execute_project_deletion(catalog, pid, delete_files=True, workspace=other_workspace)
        self.assertTrue(tia['raw_path'].is_file(), 'Origin workspace TIA files must NEVER be deleted from a different workspace')
        self.assertEqual(tia['raw_path'].read_bytes(), b'<OriginData/>')
        self.assertTrue(any(str(origin_job_dir) in s['path'] for s in report['skipped_paths']))
        self.assertFalse(tia['export_dir'].exists(), 'Library-owned export_<job_id> inside catalog.root can still be removed')

    def test_large_library_inspect_and_delete_stays_fast_without_scanning_all_receipts(self):
        lib = self.root / 'LibraryLargePerf'
        lib.mkdir()
        catalog = initialise(lib, allow_existing=True)

        # Register 1 target TIA version with real files + 139 other projects (~210 versions total)
        tia_target = self._add_tia_job(lib, job_id='tia-perf-target', name='TargetLine', payload_text=b'<Target/>')
        register_saved_packs(catalog, scan_saved_packs(self.workspace, lib))
        target_pid = catalog.list_projects()[0]['project_pack_id']

        now = '2026-11-21T12:00:00+00:00'
        with catalog._connection(True) as db:
            for idx in range(139):
                pid = f'00000000-0000-4000-8000-{idx + 1:012d}'
                env = 'TIA_PORTAL' if idx % 2 == 0 else 'STEP7_CLASSIC'
                db.execute(
                    'INSERT INTO projects VALUES (?,?,?,?,?,?,NULL)',
                    (pid, f'Proj_{idx:03d}', env, json.dumps({'bulk': idx}), now, now),
                )
                count = 2 if idx < 70 else 1
                for v_num in range(count):
                    vid = f'10000000-{idx:04d}-4000-8000-{v_num + 1:012d}'
                    sha = f'{idx:032x}{v_num:032x}'
                    locator = {
                        'kind': 'workspace_legacy',
                        'job_id': f'bulk-{idx}-{v_num}',
                        'receipt_relative': f'state/jobs/receipts/bulk-{idx}-{v_num}.json',
                        'origin_workspace': str(self.workspace),
                    }
                    metadata = {
                        'legacy_source': {'format': env, 'path': str(self.siemens_dir / f'proj_{idx}.ap17')},
                        'receipt_reference': {'path': f'Catalog/Receipts/{sha}.json', 'sha256': sha},
                    }
                    db.execute(
                        'INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?)',
                        (vid, pid, sha, json.dumps(locator), now, 1024, 'VERIFIED', 'COMPLETE', json.dumps(metadata), now),
                    )
                    if v_num == 0:
                        db.execute('UPDATE projects SET primary_version_id=? WHERE project_pack_id=?', (vid, pid))

        import factory_desktop.services.pack_deletion as deletion_mod

        with patch.object(deletion_mod, 'legacy_workspace', wraps=deletion_mod.legacy_workspace) as lw_spy:
            started = time.perf_counter()
            plan = inspect_project_deletion(catalog, target_pid, workspace=self.workspace)
            elapsed_inspect = time.perf_counter() - started
            # legacy_workspace must only be called for the 1 target version, never for the 209 other versions
            self.assertEqual(lw_spy.call_count, 1)

        self.assertFalse(plan['blocked'])
        self.assertLess(elapsed_inspect, 1.0, f'inspect_project_deletion took too long: {elapsed_inspect:.3f}s')

        started_exec = time.perf_counter()
        report = execute_project_deletion(catalog, target_pid, delete_files=True, workspace=self.workspace)
        elapsed_exec = time.perf_counter() - started_exec
        self.assertLess(elapsed_exec, 1.0, f'execute_project_deletion took too long: {elapsed_exec:.3f}s')
        self.assertFalse(tia_target['export_dir'].exists())
        self.assertFalse((self.workspace / 'state/jobs/tia_v17/tia-perf-target').exists())
        self.assertGreater(report['bytes_freed'], 0)


if __name__ == '__main__':
    unittest.main()
