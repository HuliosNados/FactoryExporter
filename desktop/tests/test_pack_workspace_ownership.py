"""Safety regressions for receipt-proven legacy workspace recovery.

All test state lives in a temporary library/workspace; no Siemens or user RAW.
"""
import hashlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing

from coordinator.files import canonical, digest, publish_bytes
from coordinator.pack_catalog import initialise, Catalog
from factory_desktop.services.pack_workspace import legacy_workspace
from factory_desktop.services.pack_payloads import resolve_payloads


class PackWorkspaceOwnershipTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.origin = self.root / 'old-workspace'
        self.current = self.root / 'new-workspace'
        self.catalog = initialise(self.root / 'library')
        self.job_id = 'real-job-1'
        self.rel = 'state/jobs/tia_v17/run-1/raw/FB20.xml'
        self.raw = self.origin / self.rel
        self.raw.parent.mkdir(parents=True)
        self.raw.write_bytes(b'<Document><Name>VerifiedMotor</Name></Document>')
        self.request = {
            'source': {'format': 'TIA_PORTAL', 'path': 'C:/project.ap17', 'display_name': 'PLC'},
            'identity': {'scope': 'PROJECT_ONLY'},
            'delivery': {'destination': str(self.catalog.root)},
        }
        self.receipt = {
            'schema': 'factory-job-receipt-v2',
            'job_id': self.job_id,
            'execution_kind': 'NATIVE',
            'native_verified': True,
            'audit': {'kind': 'NATIVE', 'verified': True},
            'request': self.request,
            'result': {'schema': 'factory-tia-v17-result-v1', 'files': [
                {'path': self.rel, 'sha256': digest(self.raw), 'bytes': self.raw.stat().st_size}
            ]},
        }
        self.receipt_bytes = canonical(self.receipt)
        self.receipt_sha = hashlib.sha256(self.receipt_bytes).hexdigest()
        self.receipt_relative = 'state/jobs/receipts/real-job-1.json'
        self.original_receipt_path = self.origin / self.receipt_relative
        self.original_receipt_path.parent.mkdir(parents=True)
        self.original_receipt_path.write_bytes(self.receipt_bytes)
        self._make_queue(self.origin, job_id=self.job_id)
        managed = 'Catalog/Receipts/' + self.receipt_sha + '.json'
        publish_bytes(self.catalog.root / managed, self.receipt_bytes, immutable=True)
        pack = self.catalog.register_project('Fixture PLC', 'TIA_PORTAL', {'source_uuid': 'owner-fixture'})
        self.version = self.catalog.add_version(
            pack['project_pack_id'], self.receipt_sha,
            {'kind': 'workspace_legacy', 'job_id': self.job_id, 'origin_workspace': str(self.origin),
             'receipt_relative': self.receipt_relative},
            '2026-11-21T07:00:00Z', self.raw.stat().st_size, 'VERIFIED', 'UNKNOWN',
            metadata={'receipt_reference': {'path': managed, 'sha256': self.receipt_sha}},
        )

    def _make_queue(self, workspace, *, job_id, request=None, receipt_sha=None, receipt_bytes=None,
                    state='PARTIAL', sealed=True, cleanup=True):
        database = workspace / 'state/jobs/queue.sqlite'
        database.parent.mkdir(parents=True, exist_ok=True)
        receipt_path = workspace / self.receipt_relative
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_bytes(self.receipt_bytes if receipt_bytes is None else receipt_bytes)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE jobs(id TEXT, state TEXT, request TEXT, details TEXT, updated TEXT)')
            details = {'receipt': {'path': self.receipt_relative,
                                   'sha256': self.receipt_sha if receipt_sha is None else receipt_sha},
                       'sealed': sealed, 'cleanup_proven': cleanup}
            db.execute('INSERT INTO jobs VALUES (?,?,?,?,?)', (
                job_id, state, json.dumps(self.request if request is None else request),
                json.dumps(details), '2026-11-21T07:00:00Z',
            ))
            db.commit()
        return database

    def _recover(self, version=None):
        return legacy_workspace(self.current, self.version if version is None else version, self.catalog.root)

    def test_recover_original_when_current_has_no_history(self):
        self.assertEqual(Path(self._recover()), self.origin)
        before = digest(self.original_receipt_path)
        refs = list(resolve_payloads(Catalog(self.catalog.root), self.version, self.current))
        raw = next(row for row in refs if row['relative_path'] == self.rel)
        self.assertEqual(raw['source'].read_bytes(), self.raw.read_bytes())
        self.assertEqual(digest(self.original_receipt_path), before)
        self.assertFalse((self.current / 'state').exists())

    def test_identical_copied_receipt_and_history_preferred_over_origin(self):
        self._make_queue(self.current, job_id=self.job_id)
        self.assertEqual(Path(self._recover()), self.current)

    def test_foreign_current_job_id_cannot_steal_version(self):
        # A foreign history with another job only does not become the owner.
        self._make_queue(self.current, job_id='foreign-job')
        self.assertEqual(Path(self._recover()), self.origin)

    def test_mismatching_current_request_falls_back_to_verified_origin(self):
        other = dict(self.request, source=dict(self.request['source'], path='C:/other.ap17'))
        self._make_queue(self.current, job_id=self.job_id, request=other)
        self.assertEqual(Path(self._recover()), self.origin)

    def test_bad_current_receipt_does_not_win_even_if_sqlite_claims_old_hash(self):
        self._make_queue(self.current, job_id=self.job_id, receipt_bytes=b'{}')
        self.assertEqual(Path(self._recover()), self.origin)

    def test_missing_origin_and_unverified_current_must_fail_closed(self):
        self._make_queue(self.current, job_id=self.job_id, sealed=False)
        shutil.rmtree(self.origin)
        with self.assertRaisesRegex(ValueError, 'RAW не перепривязан'):
            self._recover()

    def test_independent_executable_workspace_still_discovers_signed_history(self):
        from factory_desktop.services.pack_sources import scan_library_sources
        result = scan_library_sources(self.current, self.catalog.root, self.catalog)
        self.assertEqual(len(result['projects']), 1)
        self.assertEqual(result['projects'][0]['version_count'], 1)
        self.assertEqual(result['projects'][0]['versions'][0]['receipt_sha256'], self.receipt_sha)
        self.assertFalse(self.current.exists(), 'metadata discovery must not create workspace state')

    def test_different_locator_is_not_accepted_under_existing_version_id(self):
        forged = dict(self.version, locator=dict(self.version['locator'], job_id='wrong-job'))
        with self.assertRaisesRegex(ValueError, 'не совпадает с зарегистрированной'):
            self._recover(forged)

    def test_different_project_identity_rejected_even_with_same_receipt(self):
        forged = dict(self.version, project_pack_id='foreign-project')
        with self.assertRaisesRegex(ValueError, 'не совпадает с зарегистрированной'):
            self._recover(forged)

    def test_managed_receipt_modification_cannot_be_treated_as_trusted(self):
        managed = self.catalog.root / self.version['metadata']['receipt_reference']['path']
        managed.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'квитанции изменилась'):
            self._recover()

    def test_origin_queue_with_wrong_id_or_cleanup_is_rejected(self):
        with closing(sqlite3.connect(self.origin / 'state/jobs/queue.sqlite')) as db, db:
            db.execute("UPDATE jobs SET id='foreign-job'")
            db.commit()
        with self.assertRaisesRegex(ValueError, 'RAW не перепривязан'):
            self._recover()

    def test_even_original_path_requires_proven_receipt_when_library_is_available(self):
        # Reusing a directory name is not proof it is the historical workspace.
        with closing(sqlite3.connect(self.origin / 'state/jobs/queue.sqlite')) as db, db:
            db.execute("UPDATE jobs SET request=?", (json.dumps({'source': {'path': 'C:/wrong.ap17'}}),))
            db.commit()
        with self.assertRaisesRegex(ValueError, 'RAW не перепривязан'):
            legacy_workspace(self.origin, self.version, self.catalog.root)

    def test_classic_path_map_rejects_changed_marker_and_escaping_source(self):
        from factory_desktop.services.pack_workspace import classic_path_map
        destination = self.root / 'classic-original-destination'
        output = destination / 'job-1'
        output.mkdir(parents=True)
        original = output / 'STEP7_EXPORT_COMPLETE.json'
        original.write_bytes(b'{"RunId":"fixture"}')
        target = self.catalog.root / 'job-1'
        target.mkdir()
        copied_marker = target / original.name
        copied_marker.write_bytes(original.read_bytes())
        receipt = {'request': {'delivery': {'destination': str(destination)}},
                   'result': {'output_path': str(output), 'raw_files': [
                       {'path': str(original), 'sha256': digest(original), 'bytes': original.stat().st_size}
                   ]}}
        mapping = classic_path_map(self.catalog.root, receipt)
        self.assertEqual(mapping(output / 'STEP7_EXPORT_COMPLETE.json'), copied_marker)
        self.assertEqual(mapping(output / 'source/controllers/A/FB20.awl'),
                         self.catalog.root / 'job-1/source/controllers/A/FB20.awl')
        with self.assertRaises(ValueError):
            mapping(self.root / 'some-other-job/FB20.awl')
        copied_marker.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'Копия маркера завершения RAW изменилась'):
            classic_path_map(self.catalog.root, receipt)

    def test_relocated_legacy_raw_plus_real_pdf_zip_roundtrip(self):
        from coordinator.pack_transfer import export_packs, inspect_archive, import_packs
        from coordinator.pack_documents import Documents
        from desktop.tests.test_pack_documents import pdf_bytes
        project_id = self.version['project_pack_id']
        document = self.root / 'Electrical.pdf'
        document.write_bytes(pdf_bytes('Terminal X3'))
        documents = Documents(self.catalog)
        revision = documents.import_pdf(document, project_ids=[project_id])
        documents.set_primary_revision(project_id, revision['document_id'], revision['revision_id'])
        archive = self.root / 'copied-library-export.zip'
        export_packs(self.catalog, archive, [project_id],
                     resolver=lambda version: list(resolve_payloads(self.catalog, version, self.current)))
        inspected = inspect_archive(archive)
        self.assertTrue(inspected['verified'])
        self.assertTrue(inspected['manifest']['documents_included'])
        destination = initialise(self.root / 'imported-library')
        report = import_packs(destination, archive)
        self.assertEqual(report['errors'], [])
        imported = destination.get_version(self.version['version_id'])
        self.assertEqual(imported['locator']['kind'], 'portable_bundle')
        from factory_desktop.services.pack_payloads import portable_manifest
        manifest_path, manifest = portable_manifest(destination, imported)
        member = next(ref for ref in manifest['files'] if ref['relative_path'] == self.rel)
        self.assertEqual((manifest_path.parent / member['path']).read_bytes(), self.raw.read_bytes())
        self.assertTrue(Documents(destination).list_documents(project_id))
        # The downloaded ZIP and imported managed copies no longer require the old workspace.
        shutil.rmtree(self.origin)
        again = self.root / 'portable-second-export.zip'
        export_packs(destination, again, [project_id])
        self.assertTrue(inspect_archive(again)['verified'])

    def test_relocated_sibling_workspace_next_to_library_recovers_without_origin(self):
        """A relocated library + sibling workspace pair opens from any running workspace."""
        sibling = self.root / 'workspace'
        shutil.copytree(self.origin, sibling)
        shutil.rmtree(self.origin)
        self.assertEqual(Path(self._recover()), sibling)
        refs = list(resolve_payloads(Catalog(self.catalog.root), self.version, self.current))
        raw = next(row for row in refs if row['relative_path'] == self.rel)
        self.assertEqual(raw['source'].read_bytes(), b'<Document><Name>VerifiedMotor</Name></Document>')

    def test_tampered_sibling_workspace_still_fails_closed(self):
        sibling = self.root / 'workspace'
        self._make_queue(sibling, job_id=self.job_id, receipt_bytes=b'{}')
        shutil.rmtree(self.origin)
        with self.assertRaisesRegex(ValueError, 'RAW не перепривязан'):
            self._recover()

    def test_changed_raw_is_not_silently_accepted_by_index(self):
        from factory_desktop.services.pack_payloads import index_objects
        self.raw.write_bytes(b'<Document>tampered</Document>')
        with self.assertRaisesRegex(ValueError, 'RAW изменился'):
            list(index_objects(self.catalog, [{
                'project_pack_id': self.version['project_pack_id'],
                'version_id': self.version['version_id']
            }], self.current))


if __name__ == '__main__':
    unittest.main()
