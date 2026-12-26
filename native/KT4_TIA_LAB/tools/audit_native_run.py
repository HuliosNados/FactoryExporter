"""Read-only streaming RAW integrity/XML audit of a completed native run. Never starts TIA."""
import argparse
import json
from collections import Counter
from pathlib import Path
import xml.etree.ElementTree as ET

from core import inside, no_links, output_guard, read_json, sha256, utc, write_json

LAB = Path(__file__).resolve().parents[1]


def rows(path):
    if path.is_file():
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line)


def xml_check(path):
    root_name, stack = None, []
    try:
        with path.open("rb") as stream:
            for event, element in ET.iterparse(stream, events=("start", "end")):
                if event == "start":
                    if root_name is None:
                        root_name = element.tag
                    stack.append(element)
                else:
                    stack.pop()
                    if stack:
                        stack[-1].remove(element)
                    element.clear()
        return dict(well_formed=True, root_name=root_name,
                    scope="XML_SYNTAX_ONLY_NOT_TIA_SEMANTIC_COMPLETENESS")
    except (ET.ParseError, OSError) as error:
        return dict(well_formed=False, error=str(error))


def verified_exports(native_rows, files):
    """Verify successful objects independently of an unrelated partial file."""
    by_id = {row["object_id"]: row for row in native_rows}
    duplicates = {oid for oid, count in Counter(row["object_id"] for row in native_rows).items() if count > 1}
    by_path = {row["relative_path"]: row for row in files}
    verified = []
    for row in native_rows:
        raw = row.get("raw_exports") or []
        if row["status"] != "EXPORTED" or not raw or len({r["relative_path"] for r in raw}) != len(raw):
            continue
        chain, current, valid = set(), row["object_id"], True
        while current is not None:
            if current in chain or current in duplicates or current not in by_id:
                valid = False
                break
            chain.add(current)
            current = by_id[current].get("parent_id")
        for field in ("controller_or_hmi_id", "program_instance_id"):
            if row.get(field) is not None and row[field] not in chain:
                valid = False
        owner = row.get("controller_or_hmi_id")
        if owner is not None and by_id.get(owner, {}).get("role") not in ("CONTROLLER", "HMI"):
            valid = False
        program = row.get("program_instance_id")
        if program is not None and by_id.get(program, {}).get("role") != "PROGRAM_INSTANCE":
            valid = False
        checked_files = []
        for claim in raw:
            actual = by_path.get(claim["relative_path"], {})
            if (not actual.get("integrity_verified") or not actual.get("size_bytes")
                    or actual.get("xml", {}).get("well_formed") is False
                    or actual.get("sha256") != claim["sha256"] or actual.get("size_bytes") != claim["size_bytes"]
                    or {c["object_id"] for c in actual.get("claims", [])} != {row["object_id"]}):
                valid = False
            checked_files.append({k: actual.get(k) for k in ("relative_path", "sha256", "size_bytes", "xml")})
        if valid:
            record = {k: row.get(k) for k in ("object_id", "native_type", "native_path", "parent_id",
                       "controller_or_hmi_id", "program_instance_id", "role")}
            record.update(files=checked_files, raw_total_bytes=sum(f["size_bytes"] for f in checked_files),
                          verification_scope="NATIVE_EXPORTED_BYTES_HASH_XML_AND_ANCESTRY_ONLY")
            verified.append(record)
    return verified


def audit(run, report_name="RAW_AUDIT.json"):
    if not isinstance(report_name, str) or Path(report_name).name != report_name or not report_name.endswith(".json"):
        raise ValueError("INVALID_AUDIT_REPORT_NAME")
    run = output_guard(Path(run).resolve(), LAB)
    result = read_json(run / "TIA_CANARY_RESULTS.json")
    if result["run_state"] == "RUNNING":
        raise RuntimeError("AUDIT_REQUIRES_COMPLETED_NATIVE_RUN")
    jobs = []
    for item in result["results"]:
        if not item.get("job_directory"):
            continue
        job = output_guard(Path(item["job_directory"]), LAB)
        statuses, native_types, ids, refs, ownership, duplicate_ids = Counter(), Counter(), set(), {}, [], []
        parent_refs, owner_refs = [], []
        native_rows = list(rows(job / "objects.jsonl"))
        native_ids = {row["object_id"] for row in native_rows}
        normalized_path = job / "normalized" / "inventory.json"
        if normalized_path.is_file():
            if normalized_path.stat().st_size > 64 * 1024 * 1024:
                raise ValueError("AUDIT_NORMALIZED_INVENTORY_SIZE_LIMIT")
            normalized = read_json(normalized_path)
            if normalized["descriptor_id"] != item["descriptor_id"]:
                raise ValueError("AUDIT_NORMALIZED_DESCRIPTOR_MISMATCH")
            interrupted_ids = {gap.get("active_operation", {}).get("object_record", {}).get("object_id")
                               for gap in normalized["gaps"]
                               if gap.get("code") == "ACTIVE_OPERATION_INTERRUPTED" and gap.get("active_operation", {}).get("object_record")}
            native_rows.extend(row for row in normalized["objects"] if row["object_id"] not in native_ids
                               and row["object_id"] in interrupted_ids and row["status"] == "TIMEOUT")
        for row in native_rows:
            oid = row["object_id"]
            if oid in ids:
                duplicate_ids.append(oid)
            ids.add(oid)
            statuses[row["status"]] += 1
            native_types[row["native_type"]] += 1
            if row.get("parent_id"):
                parent_refs.append((oid, row["parent_id"]))
            if row.get("controller_or_hmi_id"):
                owner_refs.append((oid, row["controller_or_hmi_id"]))
            if row.get("role") in ("CONTROLLER", "HMI"):
                ownership.append({k: row.get(k) for k in ("object_id", "role", "station_id", "native_path", "native_type", "name")})
            for field in ("raw_exports", "partial_raw_files"):
                for raw in row.get(field, []):
                    relative = raw["relative_path"]
                    refs.setdefault(relative, []).append(dict(object_id=oid, status=row["status"],
                        claim=field, sha256=raw["sha256"], size_bytes=raw["size_bytes"]))
        files, failures = [], []
        for relative, claims in sorted(refs.items()):
            path = job / relative
            if not inside(path, job / "raw"):
                raise ValueError("RAW_REFERENCE_OUTSIDE_JOB")
            no_links(path)
            exists = path.is_file()
            actual_hash = sha256(path) if exists else None
            size = path.stat().st_size if exists else None
            integrity = exists and all(c["sha256"] == actual_hash and c["size_bytes"] == size for c in claims)
            record = dict(relative_path=relative, sha256=actual_hash, size_bytes=size, integrity_verified=integrity, claims=claims)
            if exists and path.suffix.lower() in (".xml", ".aml"):
                record["xml"] = xml_check(path)
            if not integrity or record.get("xml", {}).get("well_formed") is False:
                failures.append(relative)
            files.append(record)
        disk_files = {p.relative_to(job).as_posix() for p in (job / "raw").rglob("*") if p.is_file()}
        claimed_files = {Path(p).as_posix() for p in refs}
        unclaimed = sorted(disk_files - claimed_files)
        unclaimed_evidence = []
        for relative in unclaimed:
            path = job / relative
            no_links(path)
            evidence = dict(relative_path=relative, size_bytes=path.stat().st_size, sha256=sha256(path),
                            native_export_success=False, basis="UNCLAIMED_DISK_BYTES_NO_OWNER_INFERRED")
            if path.suffix.lower() in (".xml", ".aml"):
                evidence["xml"] = xml_check(path)
            unclaimed_evidence.append(evidence)
        errors = Counter(r.get("code") for r in rows(job / "errors.jsonl"))
        gaps = Counter(r.get("code") for r in rows(job / "gaps.jsonl"))
        missing_parents = [(a, b) for a, b in parent_refs if b not in ids]
        missing_owners = [(a, b) for a, b in owner_refs if b not in ids]
        successful = verified_exports(native_rows, files)
        jobs.append(dict(descriptor_id=item["descriptor_id"], source_unchanged=item.get("source_unchanged"),
            cleanup_proven=item.get("watchdog", {}).get("portal_cleanup_proven"),
            project_metadata=read_json(job / "project_metadata.json") if (job / "project_metadata.json").is_file() else None,
            object_count=len(ids), status_counts=dict(statuses), native_type_counts=dict(native_types),
            owners=ownership, duplicate_object_ids=duplicate_ids, missing_parents=missing_parents, missing_owners=missing_owners,
            raw_file_count=len(files), raw_total_bytes=sum(f["size_bytes"] or 0 for f in files), files=files,
            verified_successful_exports=successful, verified_successful_export_count=len(successful),
            verified_successful_raw_bytes=sum(r["raw_total_bytes"] for r in successful),
            unclaimed_raw_files=unclaimed, unclaimed_file_evidence=unclaimed_evidence, integrity_or_xml_failures=failures,
            structural_checks_passed=not (duplicate_ids or missing_parents or missing_owners or failures or unclaimed),
            errors_by_code=dict(errors), gaps_by_code=dict(gaps),
            peak_system_memory_bytes=item.get("watchdog", {}).get("peak_system_memory_bytes")))
    output = output_guard(run / report_name, run)
    write_json(output, dict(audited_utc=utc(), native_run=str(run), result_sha256=sha256(run / "TIA_CANARY_RESULTS.json"),
        no_tia_calls=True, raw_bytes_modified=False, jobs=jobs,
        limitation="Hashes, XML syntax and recorded references do not prove native semantic completeness or protected body readability."))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory")
    print(audit(parser.parse_args().run_directory))
