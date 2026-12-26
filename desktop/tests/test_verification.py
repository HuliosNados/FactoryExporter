"""Offline provenance and bounded RAW reader behavioral contract tests."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import patch

from factory_desktop.services.verification import verify, stream_sha256
from factory_desktop.services.preview import preview_raw
from factory_desktop.workers.cancellation import bind

APP_ROOT = Path(__file__).resolve().parents[1]


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=APP_ROOT / "storage")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.zap17"
        with zipfile.ZipFile(self.source, "w") as archive:
            archive.writestr("project.ap17", b"source descriptor\n")
            archive.writestr("ProjectData/database.bin", b"complete sibling engineering storage\n")
        self.artifact = self.root / "block.xml"
        self.artifact.write_bytes(b"<Block><Name>DB1</Name></Block>\n")
        source_sha = hashlib.sha256(self.source.read_bytes()).hexdigest()
        raw_sha = hashlib.sha256(self.artifact.read_bytes()).hexdigest()
        self.project = {
            "id": "occurrence-a", "name": "Old display name", "format": "TIA", "version": "17",
            "path": str(self.source), "source_hash": source_sha, "source_manifest": "a" * 64,
            "container_id": "container-a", "asset_uuid": "asset-reviewed-a", "identity_status": "REVIEWED",
            "owners": ["cpu-a"], "evidence": ["registry-sha:reviewed", "catalog-seal:accepted"],
            "coverage": {"scope": "supported", "state": "partial", "complete": False},
            "metadata": {"descriptor_verified": True, "manifest_state": "sealed", "evidence_status": "verified", "source_scope": "COMPLETE_SINGLE_FILE_CONTAINER", "source_scope_verified": True},
        }
        self.raw = {
            "id": "raw-1", "project_id": "occurrence-a", "occurrence_id": "occurrence-a", "name": "Different name",
            "path": str(self.artifact), "size": self.artifact.stat().st_size, "sha256": raw_sha,
            "source_hash": source_sha, "source_manifest": "a" * 64, "container_id": "container-a",
            "asset_uuid": "asset-reviewed-a", "owner": "cpu-a", "trust": "ACCEPTED_SEALED",
            "evidence": ["raw-manifest:accepted", "native-owner:cpu-a"],
            "metadata": {"raw_manifest_state": "sealed", "manifest_state": "sealed", "evidence_status": "verified", "native_owner_id": "cpu-a", "integrity_state": "valid", "source_scope": "COMPLETE_SINGLE_FILE_CONTAINER", "source_scope_verified": True},
        }

    def checked(self, **kwargs):
        return verify(self.project, self.raw, hash_raw=True, **kwargs)

    def test_complete_chain_verifies_even_with_different_names_and_partial_family_coverage(self):
        result = self.checked(hash_source=True)
        self.assertEqual(result["status"], "VERIFIED_MATCH")
        self.assertTrue(result["checks"])
        self.assertIn("timestamp", result)
        self.assertTrue(result["facts"]["raw_sha256_checked"])
        self.assertFalse(result["facts"]["coverage_complete"])

    def test_metadata_only_does_not_claim_current_raw_integrity(self):
        self.assertEqual(verify(self.project, self.raw)["status"], "PARTIAL_EVIDENCE")

    def test_hashes_only_run_when_explicitly_requested(self):
        with patch("factory_desktop.services.verification.stream_sha256", side_effect=AssertionError("unexpected hash")):
            self.assertEqual(verify(self.project, self.raw)["status"], "PARTIAL_EVIDENCE")

    def test_same_occurrence_changed_snapshot_is_source_changed(self):
        self.project["source_hash"] = "b" * 64
        self.assertEqual(self.checked()["status"], "SOURCE_CHANGED")

    def test_source_read_detects_change_after_export(self):
        self.source.write_bytes(b"new source snapshot\n")
        self.assertEqual(self.checked(hash_source=True)["status"], "SOURCE_CHANGED")

    def test_different_container_is_source_mismatch(self):
        self.raw["container_id"] = "container-other"
        self.assertEqual(self.checked()["status"], "SOURCE_MISMATCH")

    def test_different_occurrence_is_source_mismatch(self):
        self.raw["occurrence_id"] = "occurrence-other"
        self.assertEqual(self.checked()["status"], "SOURCE_MISMATCH")

    def test_different_manifest_same_occurrence_is_changed_snapshot(self):
        self.project["source_manifest"] = "b" * 64
        self.assertEqual(self.checked()["status"], "SOURCE_CHANGED")

    def test_source_hash_disagreement_without_occurrence_does_not_guess_change(self):
        self.project["id"] = ""
        self.raw["occurrence_id"] = ""
        self.raw["project_id"] = ""
        self.project["source_hash"] = "b" * 64
        self.assertEqual(self.checked()["status"], "PARTIAL_EVIDENCE")

    def test_same_block_name_different_cpu_is_owner_mismatch(self):
        self.raw["name"] = self.project["name"]
        self.raw["owner"] = "cpu-other"
        self.raw["metadata"]["native_owner_id"] = "cpu-other"
        self.assertEqual(self.checked()["status"], "OWNER_MISMATCH")

    def test_raw_corrupt_precedes_source_and_owner_mismatch(self):
        self.artifact.write_bytes(b"bad bytes")
        self.raw["container_id"] = "other"
        self.raw["owner"] = "cpu-other"
        self.assertEqual(self.checked()["status"], "RAW_CORRUPTED")

    def test_raw_wrong_size_is_corruption_without_hash(self):
        self.raw["size"] += 1
        self.assertEqual(verify(self.project, self.raw)["status"], "RAW_CORRUPTED")

    def test_missing_raw_is_distinct(self):
        self.artifact.unlink()
        self.assertEqual(self.checked()["status"], "RAW_NOT_FOUND")

    def test_no_selected_raw_is_not_found(self):
        self.assertEqual(verify(self.project, {})["status"], "RAW_NOT_FOUND")

    def test_quarantine_never_trusted(self):
        self.raw["trust"] = "QUARANTINED"
        self.assertEqual(self.checked()["status"], "QUARANTINED")

    def test_matching_names_alone_are_no_proof(self):
        project = {"name": "DB1"}
        raw = {"name": "DB1", "path": str(self.artifact)}
        self.assertEqual(verify(project, raw)["status"], "NO_PROOF")

    def test_unknown_reviewed_identity_leaves_partial_proof(self):
        self.project["asset_uuid"] = ""
        self.project["identity_status"] = "UNKNOWN"
        self.raw["asset_uuid"] = ""
        self.assertEqual(self.checked()["status"], "PARTIAL_EVIDENCE")

    def test_reviewed_asset_conflict_is_source_mismatch(self):
        self.raw["asset_uuid"] = "asset-other"
        self.assertEqual(self.checked()["status"], "SOURCE_MISMATCH")

    def test_missing_each_mandatory_proof_never_verifies(self):
        cases = [
            ("project", "source_manifest"), ("project", "evidence"), ("project", "coverage"),
            ("project", "owners"), ("raw", "sha256"), ("raw", "evidence"), ("raw", "trust"),
            ("raw", "container_id"), ("raw", "occurrence_id"),
        ]
        for side, key in cases:
            with self.subTest(side=side, key=key):
                p, r = copy.deepcopy(self.project), copy.deepcopy(self.raw)
                (p if side == "project" else r).pop(key, None)
                # Occurrence must be independently supplied, not borrowed from a project link.
                result = verify(p, r, hash_raw=True)
                self.assertEqual(result["status"], "PARTIAL_EVIDENCE")

    def test_unsealed_manifest_does_not_verify(self):
        self.raw["metadata"]["raw_manifest_state"] = "live"
        self.assertEqual(self.checked()["status"], "PARTIAL_EVIDENCE")

    def test_evidence_references_need_authenticated_adapter_status(self):
        self.raw["metadata"].pop("evidence_status")
        self.assertEqual(self.checked()["status"], "PARTIAL_EVIDENCE")

    def test_recorded_integrity_failure_is_corruption(self):
        self.raw["metadata"]["integrity_state"] = "corrupted"
        self.assertEqual(verify(self.project, self.raw)["status"], "RAW_CORRUPTED")

    def test_invalid_input_is_verification_error(self):
        self.assertEqual(verify(None, self.raw)["status"], "VERIFICATION_ERROR")

    def test_raw_directory_is_error_not_missing(self):
        self.raw["path"] = str(self.root)
        self.assertEqual(self.checked()["status"], "VERIFICATION_ERROR")

    def test_file_change_during_hash_is_error(self):
        # A real hash call observes an actual append after the first read.
        from factory_desktop.services import verification
        original = hashlib.sha256
        artifact = self.artifact
        class UpdatingDigest:
            def __init__(self):
                self.digest = original()
                self.changed = False
            def update(self, data):
                self.digest.update(data)
                if not self.changed:
                    self.changed = True
                    with artifact.open("ab") as output:
                        output.write(b"changed-during-hash")
            def hexdigest(self):
                return self.digest.hexdigest()
        with patch.object(verification.hashlib, "sha256", side_effect=UpdatingDigest):
            self.assertEqual(self.checked()["status"], "VERIFICATION_ERROR")

    def test_raw_path_outside_approved_artifact_roots_is_denied(self):
        self.raw["path"] = r"C:\Windows\win.ini"
        self.assertEqual(self.checked()["status"], "VERIFICATION_ERROR")

    def test_reviewed_project_key_maps_to_its_explicit_occurrence(self):
        self.project["id"] = "project-key-a"
        self.project["metadata"]["descriptor"] = {"ProjectKey": "project-key-a"}
        self.project["metadata"]["occurrences"] = [{"project_key": "project-key-a", "occurrence_id": "occurrence-a"}]
        self.raw["project_id"] = "project-key-a"
        self.assertEqual(self.checked(hash_source=True)["status"], "VERIFIED_MATCH")

    def test_project_key_with_other_explicit_occurrence_is_mismatch(self):
        self.project["id"] = "project-key-a"
        self.project["metadata"]["descriptor"] = {"ProjectKey": "project-key-a"}
        self.project["metadata"]["occurrences"] = [{"project_key": "project-key-a", "occurrence_id": "occurrence-other"}]
        self.raw["project_id"] = "project-key-a"
        self.assertEqual(self.checked(hash_source=True)["status"], "SOURCE_MISMATCH")

    def test_borrowed_raw_project_link_is_not_occurrence_proof(self):
        self.project["id"] = "project-key-a"
        self.project["metadata"]["descriptor"] = {"ProjectKey": "project-key-a"}
        self.raw["project_id"] = "project-key-a"
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_actual_adapter_coverage_and_integrity_contract_verifies(self):
        self.project["coverage"] = {"complete": False, "status": "PARTIAL", "gaps": ["FAMILY_LIMITATIONS"]}
        self.raw["metadata"].pop("integrity_state")
        self.raw["metadata"]["provenance_scope"] = "EXACT_ACCEPTED_BYTES_AND_REVIEWED_OCCURRENCE"
        self.assertEqual(self.checked(hash_source=True)["status"], "VERIFIED_MATCH")
    def test_secondary_release_is_partial_without_its_authenticated_project_snapshot(self):
        self.raw["metadata"]["source_release"] = "BULK1"
        self.raw["source_manifest"] = "b" * 64
        self.raw["container_id"] = "bulk-container-different-namespace"
        self.raw["owner"] = "bulk-owner-different-namespace"
        self.raw["metadata"]["native_owner_id"] = self.raw["owner"]
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_primary_release_tag_retains_exact_proof(self):
        self.project["metadata"]["source_release"] = "CF1"
        self.raw["metadata"]["source_release"] = "CF1"
        self.assertEqual(self.checked(hash_source=True)["status"], "VERIFIED_MATCH")
    def secondary_snapshot(self):
        snapshot = copy.deepcopy(self.project)
        snapshot["metadata"]["source_release"] = "BULK1_ACCEPTED_FIXTURE"
        snapshot["occurrence_id"] = "bulk-occurrence-a"
        snapshot["container_id"] = "bulk-container-a"
        snapshot["source_manifest"] = "b" * 64
        snapshot["owners"] = ["bulk-owner-a"]
        self.project["metadata"]["source_release"] = "CF1"
        self.project["metadata"]["accepted_snapshots"] = [snapshot]
        self.raw["metadata"]["source_release"] = "BULK1_ACCEPTED_FIXTURE"
        self.raw["metadata"]["native_owner_id"] = "bulk-owner-a"
        self.raw["owner"] = "bulk-owner-a"
        self.raw["occurrence_id"] = "bulk-occurrence-a"
        self.raw["container_id"] = "bulk-container-a"
        self.raw["source_manifest"] = "b" * 64
        return snapshot

    def test_secondary_release_uses_only_its_exact_authenticated_snapshot(self):
        self.secondary_snapshot()
        result = self.checked(hash_source=True)
        self.assertEqual(result["status"], "VERIFIED_MATCH")
        self.assertEqual(result["facts"]["project_release"], "BULK1_ACCEPTED_FIXTURE")

    def test_secondary_snapshot_without_evidence_authentication_stays_partial(self):
        snapshot = self.secondary_snapshot()
        snapshot["metadata"].pop("evidence_status")
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_ambiguous_secondary_snapshots_stay_partial(self):
        snapshot = self.secondary_snapshot()
        self.project["metadata"]["accepted_snapshots"].append(copy.deepcopy(snapshot))
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_secondary_snapshot_different_path_is_not_selected_by_asset_or_name(self):
        snapshot = self.secondary_snapshot()
        snapshot["path"] = str(self.root / "other.ap17")
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_secondary_snapshot_cannot_replace_selected_reviewed_asset(self):
        snapshot = self.secondary_snapshot()
        snapshot["asset_uuid"] = "asset-other"
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")
    def descriptor_source(self, extension=".ap17"):
        descriptor = self.root / ("project" + extension)
        descriptor.write_bytes(self.source.read_bytes())
        self.source = descriptor
        self.project["path"] = str(descriptor)
        self.project["metadata"]["source_scope"] = "DESCRIPTOR_FILE"
        self.raw["metadata"]["source_scope"] = "DESCRIPTOR_FILE"
        return descriptor

    def test_changed_sibling_with_unchanged_descriptor_never_verifies_current_container(self):
        descriptor = self.descriptor_source()
        sibling = self.root / "engineering-storage.bin"
        sibling.write_bytes(b"old sibling database")
        sibling.write_bytes(b"changed sibling database")
        result = self.checked(hash_source=True)
        self.assertEqual(result["status"], "PARTIAL_EVIDENCE")
        self.assertTrue(result["facts"]["descriptor_sha256_matches"])
        self.assertFalse(result["facts"]["current_container_identity_proven"])
        self.assertEqual(result["facts"]["current_source_scope"], "DESCRIPTOR_FILE")
        self.assertEqual(hashlib.sha256(descriptor.read_bytes()).hexdigest(), self.raw["source_hash"])

    def test_classic_descriptor_hash_is_also_only_partial(self):
        self.descriptor_source(".s7p")
        result = self.checked(hash_source=True)
        self.assertEqual(result["status"], "PARTIAL_EVIDENCE")
        self.assertTrue(result["facts"]["descriptor_sha256_matches"])

    def test_historical_envelope_and_boolean_cannot_prove_current_container(self):
        self.descriptor_source()
        self.project["metadata"]["current_container_manifest_verified"] = True
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_descriptor_cannot_be_certified_as_whole_archive(self):
        self.descriptor_source()
        self.project["metadata"]["source_scope"] = "COMPLETE_SINGLE_FILE_CONTAINER"
        self.raw["metadata"]["source_scope"] = "COMPLETE_SINGLE_FILE_CONTAINER"
        result = self.checked(hash_source=True)
        self.assertEqual(result["status"], "PARTIAL_EVIDENCE")
        self.assertFalse(result["facts"]["current_container_identity_proven"])

    def test_archive_requires_explicit_authenticated_source_scope(self):
        self.project["metadata"].pop("source_scope_verified")
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_complete_archive_hash_proves_current_container_identity(self):
        result = self.checked(hash_source=True)
        self.assertEqual(result["status"], "VERIFIED_MATCH")
        self.assertTrue(result["facts"]["current_container_identity_proven"])
        self.assertEqual(result["facts"]["current_source_scope"], "COMPLETE_SINGLE_FILE_CONTAINER")

    def current_container_proof(self):
        self.descriptor_source()
        self.project["metadata"]["source_scope"] = "AUTHENTICATED_CURRENT_CONTAINER_MANIFEST"
        self.project["metadata"]["current_container_manifest"] = {
            "sha256": "c" * 64, "scope": "COMPLETE_SOURCE_CONTAINER", "current": True,
            "verified": True, "evidence": ["fresh-full-container-receipt"],
        }
        self.raw["metadata"]["source_container_manifest"] = {"sha256": "c" * 64, "scope": "COMPLETE_SOURCE_CONTAINER"}

    def test_authenticated_current_full_container_manifest_can_verify(self):
        self.current_container_proof()
        result = self.checked(hash_source=True)
        self.assertEqual(result["status"], "VERIFIED_MATCH")
        self.assertTrue(result["facts"]["current_container_identity_proven"])
        self.assertEqual(result["facts"]["current_source_scope"], "AUTHENTICATED_CURRENT_CONTAINER_MANIFEST")

    def test_historical_full_container_manifest_is_not_current_proof(self):
        self.current_container_proof()
        self.project["metadata"]["current_container_manifest"]["current"] = False
        self.assertEqual(self.checked(hash_source=True)["status"], "PARTIAL_EVIDENCE")

    def test_current_container_digest_disagreement_detects_source_change(self):
        self.current_container_proof()
        self.project["metadata"]["current_container_manifest"]["sha256"] = "d" * 64
        self.assertEqual(self.checked(hash_source=True)["status"], "SOURCE_CHANGED")

    def test_precancelled_verification_propagates_cancellation(self):
        event = threading.Event()
        event.set()
        bind(event)
        self.addCleanup(bind, None)
        with self.assertRaises(InterruptedError):
            self.checked(hash_source=True)

    def test_hash_cancellation_is_observed_between_chunks(self):
        event = threading.Event()
        bind(event)
        self.addCleanup(bind, None)
        original = hashlib.sha256
        class CancellingDigest:
            def __init__(self):
                self.digest = original()
            def update(self, data):
                self.digest.update(data)
                event.set()
            def hexdigest(self):
                return self.digest.hexdigest()
        with patch("factory_desktop.services.verification.hashlib.sha256", side_effect=CancellingDigest):
            with self.assertRaises(InterruptedError):
                stream_sha256(self.source, chunk_size=4)
    def test_verification_does_not_mutate_input(self):
        p, r = copy.deepcopy(self.project), copy.deepcopy(self.raw)
        self.checked(hash_source=True)
        self.assertEqual(self.project, p)
        self.assertEqual(self.raw, r)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=APP_ROOT / "storage")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_large_xml_is_bounded_even_if_larger_limit_requested(self):
        path = self.root / "huge.xml"
        with path.open("wb") as output:
            output.write(b"<root>" + b"a" * 600000 + b"</root>")
        result = preview_raw({"path": str(path)}, limit=9999999)
        self.assertTrue(result["truncated"])
        self.assertFalse(result["binary"])
        self.assertLessEqual(len(result["text"].encode("utf-8")), 262144)
        self.assertEqual(result["size"], 600013)

    def test_binary_extension_is_never_decoded_even_if_bytes_are_printable(self):
        path = self.root / "opaque.bin"
        path.write_bytes(b"hello text")
        result = preview_raw({"path": str(path)})
        self.assertTrue(result["binary"])
        self.assertEqual(result["text"], "")

    def test_binary_content_disguised_as_xml_is_not_decoded(self):
        path = self.root / "bad.xml"
        path.write_bytes(b"<xml>\x00\x01\x02</xml>")
        result = preview_raw({"path": str(path)})
        self.assertTrue(result["binary"])
        self.assertEqual(result["text"], "")

    def test_utf16_xml_bom_is_supported(self):
        path = self.root / "unicode.xml"
        path.write_bytes("<имя>КМ2</имя>".encode("utf-16"))
        self.assertEqual(preview_raw({"path": str(path)})["text"], "<имя>КМ2</имя>")

    def test_caller_limit_is_honored(self):
        path = self.root / "small.xml"
        path.write_bytes(b"<root>123456789</root>")
        result = preview_raw({"path": str(path)}, limit=10)
        self.assertEqual(result["text"], "<root>1234")
        self.assertTrue(result["truncated"])

    def test_unknown_extension_is_binary_without_attempted_decode(self):
        path = self.root / "project.ap17"
        path.write_bytes(b"printable project bytes")
        self.assertTrue(preview_raw({"path": str(path)})["binary"])

    def test_denied_path_returns_reviewable_error(self):
        result = preview_raw({"path": r"C:\Windows\win.ini"})
        self.assertEqual(result["text"], "")
        self.assertIn("error", result)

    def test_missing_path_returns_reviewable_error(self):
        result = preview_raw({"path": str(self.root / "gone.xml")})
        self.assertEqual(result["text"], "")
        self.assertIn("error", result)

    def test_utf8_multibyte_boundary_is_not_falsely_binary(self):
        path = self.root / "unicode.xml"
        path.write_text("<xml>" + "К" * 50 + "</xml>", encoding="utf-8")
        result = preview_raw({"path": str(path)}, limit=10)
        self.assertFalse(result["binary"])
        self.assertTrue(result["truncated"])
        self.assertTrue(result["text"].startswith("<xml>К"))

    def test_suffixless_cas_xml_uses_authenticated_media_type(self):
        path = self.root / ("a" * 64)
        path.write_bytes(b"<Block>accepted CAS XML</Block>")
        raw = {"path": str(path), "trust": "ACCEPTED_SEALED", "metadata": {"evidence_status": "verified", "raw_reference": {"media_type": "application/xml"}}}
        result = preview_raw(raw)
        self.assertFalse(result["binary"])
        self.assertEqual(result["text"], "<Block>accepted CAS XML</Block>")

    def test_suffixless_cas_binary_remains_opaque_despite_media_claim(self):
        path = self.root / ("b" * 64)
        path.write_bytes(b"binary\x00\x01bytes")
        raw = {"path": str(path), "trust": "ACCEPTED_SEALED", "metadata": {"evidence_status": "verified", "raw_reference": {"media_type": "application/xml"}}}
        self.assertTrue(preview_raw(raw)["binary"])

    def test_utf32_xml_bom_uses_utf32_before_utf16(self):
        path = self.root / "unicode32.xml"
        path.write_bytes("<имя>КМ2</имя>".encode("utf-32"))
        result = preview_raw({"path": str(path)})
        self.assertFalse(result["binary"])
        self.assertEqual(result["text"], "<имя>КМ2</имя>")
    def test_precancelled_preview_propagates_cancellation(self):
        path = self.root / "cancel.xml"
        path.write_bytes(b"<xml />")
        event = threading.Event()
        event.set()
        bind(event)
        self.addCleanup(bind, None)
        with self.assertRaises(InterruptedError):
            preview_raw({"path": str(path)})
    def test_preview_does_not_resolve_external_application(self):
        path = self.root / "read.xml"
        path.write_bytes(b"<xml />")
        before = path.stat()
        self.assertEqual(preview_raw({"path": str(path)})["text"], "<xml />")
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)


if __name__ == "__main__":
    unittest.main()






