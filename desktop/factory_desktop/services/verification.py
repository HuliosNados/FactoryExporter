"""Conservative, offline project-to-RAW provenance checks. No native operations."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import ntpath
import os
from pathlib import Path
import re
import stat

from .preview import readable_artifact_path
from factory_desktop.workers.cancellation import check_cancelled

VERDICTS = frozenset({"VERIFIED_MATCH", "SOURCE_CHANGED", "RAW_CORRUPTED", "SOURCE_MISMATCH", "OWNER_MISMATCH", "PARTIAL_EVIDENCE", "NO_PROOF", "RAW_NOT_FOUND", "QUARANTINED", "VERIFICATION_ERROR"})
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_SEALED = {"SEALED", "COMMITTED", "ACCEPTED_SEALED"}
_REVIEWED = {"REVIEWED", "REVIEWED_CONFIRMED", "VERIFIED", "CONFIRMED"}
_BAD_INTEGRITY = {"CORRUPTED", "CORRUPT", "INVALID", "FAILED", "HASH_MISMATCH", "MISMATCH"}


def _value(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.upper() in {"UNKNOWN", "NONE", "NULL", "N/A"} else text


def _sha(value: object) -> str:
    text = _value(value)
    return text.lower() if _SHA256.fullmatch(text) else ""


def _metadata(record: dict) -> dict:
    return record.get("metadata") if isinstance(record.get("metadata"), dict) else {}


def _field(record: dict, key: str, default=None):
    return record.get(key, _metadata(record).get(key, default))


def _signature(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def stream_sha256(path: Path | str, chunk_size: int = 1048576) -> str:
    """Stream one explicitly requested regular file and reject concurrent changes."""
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or not 1 <= chunk_size <= 8 * 1048576:
        raise ValueError("SHA chunk size must be between 1 byte and 8 MiB")
    check_cancelled()
    path = Path(path).resolve(strict=True)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("SHA path is not a regular file; directory hashing is not supported")
    digest = hashlib.sha256()
    check_cancelled()
    with path.open("rb") as handle:
        if _signature(os.fstat(handle.fileno())) != _signature(before):
            raise OSError("File changed before hashing")
        while True:
            check_cancelled()
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
        check_cancelled()
        if _signature(os.fstat(handle.fileno())) != _signature(before):
            raise OSError("File changed during hashing")
    if _signature(path.stat()) != _signature(before):
        raise OSError("File changed or was replaced during hashing")
    return digest.hexdigest()


def _manifest_identity(value: object) -> str:
    if isinstance(value, dict):
        return _sha(value.get("sha256") or value.get("manifest_sha256") or value.get("digest"))
    return _sha(value)


def _manifest_state(record: dict, key="manifest_state") -> str:
    explicit = _value(_field(record, key)).upper()
    if explicit:
        return explicit
    value = record.get("source_manifest")
    return _value(value.get("state")).upper() if isinstance(value, dict) else ""


def _owners(project: dict) -> set[str]:
    owners = project.get("owners", [])
    if not isinstance(owners, (list, tuple, set)):
        owners = [owners] if owners else []
    result = set()
    for owner in owners:
        if isinstance(owner, dict):
            owner = owner.get("native_owner_id") or owner.get("owner_id") or owner.get("component_id") or owner.get("id")
        if _value(owner):
            result.add(_value(owner))
    return result


def _has_evidence(record: dict) -> bool:
    evidence = record.get("evidence")
    return isinstance(evidence, (list, tuple)) and any(_value(item) for item in evidence)


def verify(project: dict, raw: dict, *, hash_raw: bool = False, hash_source: bool = False) -> dict:
    """Verify supplied normalized snapshots; hashing is opt-in and must run off the GUI thread.

    The caller is a trusted read-only adapter. Status flags are proof assertions by that
    adapter, not authority inferred from filenames. The result never mutates either input.
    """
    result = {"status": "VERIFICATION_ERROR", "checks": [], "timestamp": datetime.now(timezone.utc).isoformat(), "facts": {"raw_sha256_checked": False, "source_sha256_checked": False, "descriptor_sha256_matches": False, "current_container_identity_proven": False, "current_source_scope": "UNKNOWN"}}
    checks, facts = result["checks"], result["facts"]

    def check(name, passed, message, expected=None, actual=None):
        entry = {"name": name, "status": "PASS" if passed else "MISSING", "message": message}
        if expected is not None:
            entry["expected"] = expected
        if actual is not None:
            entry["actual"] = actual
        checks.append(entry)
        return bool(passed)

    def finish(status):
        result["status"] = status
        facts["proof_scope"] = "Selected RAW and reviewed source occurrence; current-container equivalence requires complete source-container proof"
        return result

    try:
        check_cancelled()
        if not isinstance(project, dict) or not isinstance(raw, dict):
            raise TypeError("Project and RAW must be dictionaries")
        if not raw or not _value(raw.get("path")):
            check("raw_file", False, "RAW artifact was not selected or has no path")
            return finish("RAW_NOT_FOUND")
        trust = _value(raw.get("trust")).upper()
        if "QUARANTIN" in trust or bool(_field(raw, "quarantined", False)):
            check("trust", False, "RAW is quarantined and cannot be trusted", actual=trust)
            return finish("QUARANTINED")
        check_cancelled()
        path = readable_artifact_path(raw.get("path"))
        facts["raw_path"] = str(path)
        try:
            before = path.stat()
        except FileNotFoundError:
            check("raw_file", False, "RAW artifact is absent", actual=str(path))
            return finish("RAW_NOT_FOUND")
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("RAW path is not a regular file")
        check("raw_file", True, "Selected RAW is an existing regular file")
        facts["raw_size"] = before.st_size
        raw_sha = _sha(raw.get("sha256"))
        integrity = _value(_field(raw, "integrity_state")).upper()
        if integrity in _BAD_INTEGRITY:
            check("raw_integrity", False, "Authenticated metadata records an integrity failure", actual=integrity)
            return finish("RAW_CORRUPTED")
        declared_size = raw.get("size")
        if declared_size is not None and declared_size != "":
            if isinstance(declared_size, bool) or not isinstance(declared_size, (int, str)):
                raise ValueError("RAW size is not a non-negative integer")
            expected_size = int(declared_size)
            if expected_size < 0:
                raise ValueError("RAW size is negative")
            if expected_size != before.st_size:
                check("raw_size", False, "RAW byte size differs from manifest", expected_size, before.st_size)
                return finish("RAW_CORRUPTED")
        if hash_raw:
            actual_raw_sha = stream_sha256(path)
            facts["raw_sha256_checked"] = True
            facts["raw_sha256_actual"] = actual_raw_sha
            if _signature(path.stat()) != _signature(before):
                raise OSError("RAW changed during verification")
            if raw_sha and actual_raw_sha != raw_sha:
                check("raw_sha256", False, "RAW SHA256 differs from manifest", raw_sha, actual_raw_sha)
                return finish("RAW_CORRUPTED")
        # A manifest declaration of a SHA is not a current-byte verification.
        raw_integrity_ok = bool(raw_sha and facts["raw_sha256_checked"])
        check("raw_sha256", raw_integrity_ok, "Current RAW SHA256 must be explicitly checked against its recorded digest", expected=raw_sha or None)

        raw_release = _value(_field(raw, "source_release"))
        project_release = _value(_field(project, "source_release")) or "CF1"
        facts.update(project_release=project_release, raw_release=raw_release or project_release)
        if raw_release and raw_release != project_release:
            # Supplemental exports use independent occurrence/container/owner namespaces.
            # Select only an explicit, authenticated snapshot for the same selected source.
            snapshots = _metadata(project).get("accepted_snapshots", [])
            candidates = []
            if isinstance(snapshots, list):
                for snapshot in snapshots:
                    if not isinstance(snapshot, dict):
                        continue
                    same_path = bool(_value(project.get("path")) and _value(snapshot.get("path")) and ntpath.normcase(ntpath.normpath(_value(project["path"]))) == ntpath.normcase(ntpath.normpath(_value(snapshot["path"]))))
                    same_asset = bool(_value(project.get("asset_uuid")) and _value(project.get("asset_uuid")) == _value(snapshot.get("asset_uuid")))
                    authenticated = _field(snapshot, "descriptor_verified") is True and _value(_field(snapshot, "evidence_status")).upper() == "VERIFIED" and _has_evidence(snapshot) and _manifest_identity(snapshot.get("source_manifest")) and _manifest_state(snapshot) in _SEALED
                    if _value(_field(snapshot, "source_release")) == raw_release and _value(snapshot.get("id")) == _value(project.get("id")) and same_path and same_asset and authenticated:
                        candidates.append(snapshot)
            if len(candidates) != 1:
                check("accepted_snapshot", False, "Selected RAW release has no unique authenticated project snapshot; secondary provenance remains partial", project_release, raw_release)
                return finish("PARTIAL_EVIDENCE")
            facts["primary_project_release"] = project_release
            project = candidates[0]
            project_release = raw_release
            facts["project_release"] = project_release
            check("accepted_snapshot", True, "Selected exact authenticated supplementary project snapshot", actual=raw_release)

        explicit_occurrence = _value(project.get("occurrence_id"))
        project_meta = _metadata(project)
        occurrence_records = project_meta.get("occurrences", [])
        project_occurrences = {explicit_occurrence} if explicit_occurrence else set()
        if not explicit_occurrence and isinstance(occurrence_records, list):
            for occurrence in occurrence_records:
                if isinstance(occurrence, dict) and _value(occurrence.get("project_key")) == _value(project.get("id")) and _value(occurrence.get("occurrence_id")):
                    project_occurrences.add(_value(occurrence["occurrence_id"]))
        # Contract v1 also allows id to be the occurrence itself. A descriptor ProjectKey
        # is a different namespace and must never be compared as an occurrence ID.
        if not project_occurrences and not isinstance(project_meta.get("descriptor"), dict):
            if _value(project.get("id")):
                project_occurrences.add(_value(project["id"]))
        raw_occurrence_value = _value(raw.get("occurrence_id"))
        project_occurrence = raw_occurrence_value if raw_occurrence_value in project_occurrences else (next(iter(project_occurrences)) if len(project_occurrences) == 1 else "")
        raw_occurrence = _value(raw.get("occurrence_id"))
        project_container, raw_container = _value(project.get("container_id")), _value(raw.get("container_id"))
        facts.update(project_occurrence=project_occurrence, raw_occurrence=raw_occurrence, project_container=project_container, raw_container=raw_container)
        if (project_occurrences and raw_occurrence and raw_occurrence not in project_occurrences) or (project_container and raw_container and project_container != raw_container):
            check("source_identity", False, "RAW belongs to a different source occurrence or container", project_occurrence, raw_occurrence)
            return finish("SOURCE_MISMATCH")
        same_occurrence = bool(project_occurrence and raw_occurrence and project_occurrence == raw_occurrence)
        occurrence_ok = check("occurrence", same_occurrence, "An independent exact occurrence identity is required", project_occurrence, raw_occurrence)
        container_ok = check("container", bool(project_container and raw_container and project_container == raw_container), "An exact source container identity is required", project_container, raw_container)

        project_sha, exported_sha = _sha(project.get("source_hash")), _sha(raw.get("source_hash"))
        project_manifest, raw_manifest = _manifest_identity(project.get("source_manifest")), _manifest_identity(raw.get("source_manifest"))
        facts.update(source_sha256_recorded=project_sha, exported_source_sha256=exported_sha, source_manifest=project_manifest, exported_source_manifest=raw_manifest)
        actual_source_sha = ""
        if hash_source:
            source_path = _value(project.get("path"))
            if not source_path:
                check("source_current_bytes", False, "Source descriptor path is absent")
            else:
                source_file = Path(source_path).resolve(strict=True)
                if source_file.is_file():
                    actual_source_sha = stream_sha256(source_file)
                    facts["source_sha256_checked"] = True
                    facts["source_sha256_actual"] = actual_source_sha
                elif source_file.is_dir():
                    check("source_current_bytes", False, "Directory source is not hashed recursively; a sealed container manifest is required")
                else:
                    raise ValueError("Source path is not a regular file or container directory")
        declared_scope = _value(_field(project, "source_scope")).upper()
        source_suffix = Path(_value(project.get("path"))).suffix.lower()
        descriptor_file = bool(re.fullmatch(r"\.ap\d*", source_suffix)) or source_suffix == ".s7p" or declared_scope == "DESCRIPTOR_FILE"
        archive_file = source_suffix == ".zip" or bool(re.fullmatch(r"\.zap\d*", source_suffix))
        source_file_matches = bool(actual_source_sha and exported_sha and actual_source_sha == exported_sha)
        facts["source_file_sha256_matches"] = source_file_matches
        facts["descriptor_sha256_matches"] = bool(descriptor_file and source_file_matches)
        source_scope = "DESCRIPTOR_FILE" if descriptor_file else "UNKNOWN"
        archive_scope_proved = bool(archive_file and not descriptor_file and declared_scope == "COMPLETE_SINGLE_FILE_CONTAINER" and _field(project, "source_scope_verified") is True and _value(_field(raw, "source_scope")).upper() == "COMPLETE_SINGLE_FILE_CONTAINER" and _field(raw, "source_scope_verified") is True)
        archive_current_match = archive_scope_proved and source_file_matches
        if archive_scope_proved:
            source_scope = "COMPLETE_SINGLE_FILE_CONTAINER"
        # Historical envelope/descriptor seals are not current whole-container identities.
        # This separate proof is reserved for an adapter that authenticates the complete
        # current live file set against a separately authenticated exported-container digest.
        current_container = _field(project, "current_container_manifest")
        exported_container = _field(raw, "source_container_manifest")
        current_container = current_container if isinstance(current_container, dict) else {}
        exported_container = exported_container if isinstance(exported_container, dict) else {}
        current_container_sha = _manifest_identity(current_container)
        exported_container_sha = _manifest_identity(exported_container)
        current_container_authenticated = bool(declared_scope == "AUTHENTICATED_CURRENT_CONTAINER_MANIFEST" and current_container_sha and _value(current_container.get("scope")).upper() == "COMPLETE_SOURCE_CONTAINER" and current_container.get("current") is True and current_container.get("verified") is True and isinstance(current_container.get("evidence"), list) and current_container["evidence"] and _value(_field(project, "evidence_status")).upper() == "VERIFIED")
        exported_container_authenticated = bool(exported_container_sha and _value(exported_container.get("scope")).upper() == "COMPLETE_SOURCE_CONTAINER" and _has_evidence(raw) and _value(_field(raw, "evidence_status")).upper() == "VERIFIED")
        full_container_proof = current_container_authenticated and exported_container_authenticated
        container_manifest_matches = bool(full_container_proof and current_container_sha == exported_container_sha)
        container_manifest_changed = bool(full_container_proof and current_container_sha != exported_container_sha)
        if full_container_proof:
            source_scope = "AUTHENTICATED_CURRENT_CONTAINER_MANIFEST"
        source_current_ok = bool(archive_current_match or container_manifest_matches)
        facts.update(current_source_scope=source_scope, current_container_identity_proven=source_current_ok,
                     current_container_manifest_sha256=current_container_sha,
                     exported_source_container_manifest_sha256=exported_container_sha)
        snapshot_differs = bool((project_sha and exported_sha and project_sha != exported_sha) or (project_manifest and raw_manifest and project_manifest != raw_manifest) or (actual_source_sha and exported_sha and actual_source_sha != exported_sha) or container_manifest_changed)
        if snapshot_differs and same_occurrence:
            check("source_snapshot", False, "RAW describes an earlier snapshot of the same source occurrence", exported_container_sha if container_manifest_changed else (exported_sha or raw_manifest), current_container_sha if container_manifest_changed else (actual_source_sha or project_sha or project_manifest))
            return finish("SOURCE_CHANGED")
        source_hash_ok = bool((project_sha and exported_sha and project_sha == exported_sha) or (project_manifest and raw_manifest and project_manifest == raw_manifest)) and not snapshot_differs
        source_ok = check("source_snapshot", source_hash_ok, "A cryptographic source hash or source-container manifest must agree")
        check("source_current_bytes", source_current_ok, "Current-container identity requires a certified complete archive hash or an independently authenticated current full-container manifest; descriptor hash alone is partial", actual=source_scope)
        check_cancelled()

        owners = _owners(project)
        raw_owner = _value(_field(raw, "native_owner_id") or raw.get("owner"))
        display_owner = _value(raw.get("owner"))
        if raw_owner and display_owner and raw_owner != display_owner:
            check("native_owner", False, "RAW owner fields disagree", raw_owner, display_owner)
            return finish("OWNER_MISMATCH")
        if owners and raw_owner and raw_owner not in owners:
            check("native_owner", False, "Native owner belongs to another CPU or software container", sorted(owners), raw_owner)
            return finish("OWNER_MISMATCH")
        owner_ok = check("native_owner", bool(owners and raw_owner and raw_owner in owners), "Native owner identity must be proved independently of block names", sorted(owners), raw_owner)

        project_asset, raw_asset = _value(project.get("asset_uuid")), _value(raw.get("asset_uuid"))
        reviewed = _value(project.get("identity_status")).upper() in _REVIEWED
        if reviewed and project_asset and raw_asset and project_asset != raw_asset:
            check("reviewed_asset", False, "RAW reviewed physical asset differs from selected project", project_asset, raw_asset)
            return finish("SOURCE_MISMATCH")
        asset_ok = check("reviewed_asset", bool(reviewed and project_asset and raw_asset and project_asset == raw_asset), "A reviewed physical identity is required; UNKNOWN stays unproved", project_asset, raw_asset)

        descriptor_ok = check("project_descriptor", bool((project.get("id") or project_occurrence) and project.get("path") and project.get("format") and project.get("version") and _field(project, "descriptor_verified") is True), "Descriptor must be authenticated by the adapter")
        sealed_ok = check("sealed_manifests", bool(project_manifest and raw_manifest and _manifest_state(project) in _SEALED and _manifest_state(raw) in _SEALED and _manifest_state(raw, "raw_manifest_state") in _SEALED), "Source and RAW manifests must be sealed/committed and cryptographically identified")
        evidence_ok = check("evidence", _has_evidence(project) and _has_evidence(raw) and _value(_field(project, "evidence_status")).upper() == "VERIFIED" and _value(_field(raw, "evidence_status")).upper() == "VERIFIED", "Evidence references must be authenticated by the trusted adapter")
        trust_ok = check("trust", trust in {"ACCEPTED_SEALED", "ACCEPTED", "VERIFIED"}, "RAW trust must be accepted and sealed", actual=trust)
        coverage = project.get("coverage")
        coverage_scope = coverage.get("scope") or _field(raw, "provenance_scope") if isinstance(coverage, dict) else ""
        coverage_state = coverage.get("state") or coverage.get("status") if isinstance(coverage, dict) else ""
        coverage_ok = isinstance(coverage, dict) and bool(_value(coverage_scope)) and bool(_value(coverage_state)) and _value(coverage.get("integrity_state", "valid")).upper() not in _BAD_INTEGRITY
        facts["coverage_complete"] = coverage.get("complete") is True if isinstance(coverage, dict) else False
        facts["coverage_scope"] = coverage_scope or "UNKNOWN"
        coverage_ok = check("coverage", coverage_ok, "Coverage scope and integrity must be known; engineering-family completeness is a separate fact")
        # An explicit current-byte hash plus authenticated sealed evidence is also a
        # direct integrity observation; metadata does not need to duplicate that fact.
        integrity_proved = integrity in {"VALID", "VERIFIED", "OK", "COMPLETE"} or (not integrity and raw_integrity_ok and sealed_ok and evidence_ok)
        integrity_ok = check("integrity_state", integrity_proved, "Integrity requires a valid state or current verified bytes under authenticated sealed evidence", actual=integrity or "CURRENT_SHA256_AND_SEALED_EVIDENCE")
        required = (raw_integrity_ok, occurrence_ok, container_ok, source_ok, source_current_ok, owner_ok, asset_ok, descriptor_ok, sealed_ok, evidence_ok, trust_ok, coverage_ok, integrity_ok)
        if all(required):
            return finish("VERIFIED_MATCH")
        proof_present = any((project_sha, exported_sha, project_manifest, raw_manifest, project_container, raw_container, project_occurrence and raw_occurrence, project_asset, raw_asset, owners, raw_owner, _has_evidence(project), _has_evidence(raw)))
        return finish("PARTIAL_EVIDENCE" if proof_present else "NO_PROOF")
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        check("verification_error", False, f"{type(exc).__name__}: {exc}")
        return finish("VERIFICATION_ERROR")





