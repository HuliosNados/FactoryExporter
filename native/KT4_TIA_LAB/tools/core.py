"""KT4_TIA_LAB: read-only discovery, compatibility, ownership and source snapshots.

Stdlib only, Python >= 3.8. No dependency on the production exporter.
Descriptor IDs identify occurrences in this LAB; they are NEVER asset UUIDs.
"""
import csv
from contextlib import contextmanager
import hashlib
import json
import ntpath
import os
import re
import shutil
import stat
import struct
import time
import uuid
import zipfile
from live_journal import read_live_json, latest_operation
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

WORKSPACE = os.environ.get("FACTORY_WORKSPACE", str(Path.home() / "FactoryExporter"))
PROJECTS = os.environ.get("FACTORY_PROJECTS", str(Path.home() / "Projects"))
LAB_VERSION = "0.1.0"
TAXONOMY = ("EXPORTED", "INVENTORIED_ONLY", "PROTECTED", "UNSUPPORTED",
            "VERSION_UNAVAILABLE", "OPEN_FAILED", "EXPORT_FAILED", "TIMEOUT")
KNOWN_SUFFIX = re.compile(r"^\.(z?ap|z?al)(\d{1,2})(?:[_.](\d+))?$", re.I)
TIA_RELATED = re.compile(r"^\.(?:z?ap|z?al|amc|am|umc|scl|udt|db|awl|aml|hmi|ps\d|psb)", re.I)


@contextmanager
def execution_lock(path):
    """Kernel-managed lock. No stale PID guessing and no foreign lock removal."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    no_links(path)
    f = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if path.stat().st_size == 0:
                f.write(b"0")
                f.flush()
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as e:
                raise RuntimeError("ANOTHER_LAB_COMMAND_IS_ACTIVE_OR_LOCK_UNAVAILABLE:" + str(e))
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("ANOTHER_LAB_COMMAND_IS_ACTIVE")
        yield
    finally:
        # Closing the handle releases a Windows byte lock or POSIX flock, including crash cleanup.
        f.close()


def utc():
    return datetime.now(timezone.utc).isoformat()


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def digest_bytes(value):
    return hashlib.sha256(value).hexdigest()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, obj):
    """Atomic output, never used with a source path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(str(tmp), str(path))


def read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def log(path, event, **details):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(dict(utc=utc(), event=event, **details), ensure_ascii=False) + "\n")


def logical_path(path):
    # Windows case and separator normalization, not an ownership heuristic.
    return ntpath.normcase(ntpath.normpath(str(path).strip())).casefold()


def inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def is_link(path):
    s = Path(path).lstat()
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & 0x400)


def no_links(path):
    p = Path(path).absolute()
    for component in (p,) + tuple(p.parents):
        if component.exists() and is_link(component):
            raise ValueError("REPARSE_OR_SYMLINK_PATH:" + str(component))


def output_guard(path, lab_root):
    if not inside(path, lab_root) or Path(path).resolve() == Path(lab_root).resolve():
        raise ValueError("OUTPUT_OUTSIDE_LAB:" + str(path))
    no_links(path)
    return Path(path)


def field_guard(lab_root, projects_root, fixture=False):
    no_links(lab_root)
    no_links(projects_root)
    if fixture:
        if os.name == "nt":
            raise ValueError("FIXTURE_MODE_IS_NOT_A_FIELD_BYPASS")
        if inside(lab_root, projects_root) or inside(projects_root, lab_root):
            raise ValueError("OVERLAPPING_FIXTURE_ROOTS")
        return
    if os.name != "nt":
        raise ValueError("WINDOWS_REQUIRED_FOR_FIELD_RUN")
    if struct.calcsize("P") != 8:
        raise ValueError("PYTHON_X64_REQUIRED")
    if logical_path(projects_root) != logical_path(PROJECTS):
        raise ValueError("PROJECTS_ROOT_FIXED")
    expected = Path(WORKSPACE) / "KT4_TIA_LAB"
    if logical_path(lab_root) != logical_path(expected):
        raise ValueError("LAB_ROOT_MUST_BE:" + str(expected))


def classify(path):
    ext = Path(path).suffix.lower()
    m = KNOWN_SUFFIX.match(ext)
    if m:
        family, major, minor = m.groups()
        version = str(int(major)) + ("." + str(int(minor)) if minor else "")
        if "al" in family:
            kind = "GLOBAL_LIBRARY_ARCHIVE" if family.startswith("z") else "GLOBAL_LIBRARY"
        else:
            kind = "ARCHIVE" if family.startswith("z") else "PROJECT"
        return dict(extension=ext, kind=kind, assumed_engineering_version=version,
                    version_basis="DESCRIPTOR_EXTENSION_ONLY", native_candidate=kind in ("PROJECT", "ARCHIVE"))
    if ext.startswith((".ap", ".zap")):
        return dict(extension=ext, kind="UNRECOGNIZED_TIA_DESCRIPTOR", assumed_engineering_version=None,
                    version_basis="UNKNOWN_SUFFIX", native_candidate=False)
    if TIA_RELATED.match(ext):
        return dict(extension=ext, kind="TIA_RELATED_OBSERVED", assumed_engineering_version=None,
                    version_basis="NOT_A_PROJECT_VERSION", native_candidate=False)
    return None


def stable_hash(path):
    s0 = Path(path).stat()
    h = sha256(path)
    s1 = Path(path).stat()
    if (s0.st_size, s0.st_mtime_ns, s0.st_ino) != (s1.st_size, s1.st_mtime_ns, s1.st_ino):
        raise IOError("SOURCE_CHANGED_DURING_READ:" + str(path))
    return h, s1


def file_metadata(path, root, do_hash=False):
    if do_hash:
        h, s = stable_hash(path)
    else:
        s, h = Path(path).stat(), None
    return dict(relative_path=Path(path).relative_to(root).as_posix(), size_bytes=s.st_size,
                mtime_ns=s.st_mtime_ns, modified_utc=timestamp(s.st_mtime),
                created_utc=timestamp(getattr(s, "st_birthtime", s.st_ctime)) if os.name == "nt" else None,
                accessed_utc=timestamp(s.st_atime), sha256=h,
                file_attributes=getattr(s, "st_file_attributes", None))


def walk_files(root, errors, max_files=200000, directories=None):
    """Do not follow directory junctions/symlinks. Enumeration errors are explicit."""
    seen = 0
    def onerror(exc):
        errors.append(dict(code="ENUMERATION_FAILED", path=exc.filename, message=str(exc)))
    for base, dirs, files in os.walk(str(root), followlinks=False, onerror=onerror):
        if directories is not None:
            directories.append(Path(base).relative_to(root).as_posix())
            if len(directories) > max_files:
                errors.append(dict(code="DIRECTORY_LIMIT", path=str(root), limit=max_files))
                return
        kept = []
        for name in sorted(dirs):
            p = Path(base) / name
            try:
                if is_link(p):
                    errors.append(dict(code="REPARSE_SKIPPED", path=str(p)))
                else:
                    kept.append(name)
            except OSError as e:
                errors.append(dict(code="STAT_FAILED", path=str(p), message=str(e)))
        dirs[:] = kept
        for name in sorted(files):
            p = Path(base) / name
            seen += 1
            if seen > max_files:
                errors.append(dict(code="FILE_LIMIT", path=str(root), limit=max_files))
                return
            try:
                if is_link(p):
                    errors.append(dict(code="REPARSE_SKIPPED", path=str(p)))
                elif p.is_file():
                    yield p
            except OSError as e:
                errors.append(dict(code="STAT_FAILED", path=str(p), message=str(e)))


def tree_manifest(root, do_hash=False, max_files=200000):
    errors, files, directories = [], [], []
    for p in walk_files(root, errors, max_files=max_files, directories=directories):
        try:
            files.append(file_metadata(p, root, do_hash=do_hash))
        except (OSError, ValueError) as e:
            errors.append(dict(code="READ_FAILED", path=str(p), message=str(e)))
    # last-access times are observational metadata, not a source-integrity predicate.
    canonical = [{k: f[k] for k in ("relative_path", "size_bytes", "mtime_ns", "sha256")} for f in files]
    return dict(root=str(root), complete=not errors, files=files, directories=directories, errors=errors,
                total_bytes=sum(f["size_bytes"] for f in files), file_count=len(files),
                manifest_sha256=digest_bytes(json.dumps(dict(files=canonical, directories=directories), ensure_ascii=False, sort_keys=True).encode("utf-8")))


def inspect_zip(path, max_entries=100000):
    """Central-directory metadata only. No extraction, content import or TIA open."""
    try:
        if not zipfile.is_zipfile(str(path)):
            return dict(format="NOT_ZIP", entries=[], complete=True,
                        note="Opaque archive: native Retrieve required; no version inferred from bytes")
        with zipfile.ZipFile(str(path)) as z:
            infos = z.infolist()
            if len(infos) > max_entries:
                return dict(format="ZIP", entries=[], complete=False, code="ARCHIVE_ENTRY_LIMIT",
                            entry_count=len(infos), limit=max_entries)
            entries, descriptors, unsafe = [], [], []
            for f in infos:
                name = f.filename.replace("\\", "/")
                p = PurePosixPath(name)
                if p.is_absolute() or ".." in p.parts or ":" in name or (f.external_attr >> 16) & 0o170000 == 0o120000:
                    unsafe.append(name)
                c = classify(name)
                if c and c["kind"] in ("PROJECT", "ARCHIVE"):
                    descriptors.append(dict(member=name, **c))
                entries.append(dict(member=name, size_bytes=f.file_size, compressed_bytes=f.compress_size,
                                    crc32="%08x" % f.CRC, encrypted=bool(f.flag_bits & 1),
                                    zip_timestamp=list(f.date_time), timestamp_basis="ZIP_LOCAL_TIME_ZONE_UNSPECIFIED"))
            return dict(format="ZIP", complete=not unsafe, entries=entries,
                        embedded_descriptors=descriptors, unsafe_members=unsafe,
                        total_uncompressed_bytes=sum(f.file_size for f in infos),
                        note="No contents opened or extracted. Member names are not physical ownership.")
    except (OSError, zipfile.BadZipFile, ValueError) as e:
        return dict(format="UNREADABLE", complete=False, entries=[], message=str(e))


def csv_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_identity(identity_dir):
    """Explicit read-only input. No continuity repair, seed writes or name matching."""
    result = dict(available=False, authoritative=False, files=[], by_path={}, errors=[])
    if not identity_dir:
        result["reason"] = "NO_AUTHORITATIVE_MAPPING_INPUT"
        return result
    root = Path(identity_dir)
    reg = root / "PHYSICAL_ASSET_REGISTRY_REVIEWED.csv"
    bindings = root / "PROJECT_ASSET_BINDINGS_REVIEWED.csv"
    if not reg.is_file() or not bindings.is_file():
        result["errors"].append("AUTHORITATIVE_INPUT_FILES_MISSING")
        return result
    try:
        no_links(root)
        for p in (reg, bindings):
            no_links(p)
            result["files"].append(dict(path=str(p), sha256=sha256(p)))
        active, all_assets = set(), set()
        for row in csv_rows(reg):
            au = str(uuid.UUID(row["AssetUuid"]))
            if au in all_assets:
                raise ValueError("DUPLICATE_REGISTRY_UUID:" + au)
            all_assets.add(au)
            if row.get("Status", "").upper() == "ACTIVE":
                active.add(au)
        seen_pk = set()
        for row in csv_rows(bindings):
            if row.get("BindingStatus", "").upper() not in ("REVIEWED", "PROVEN"):
                continue
            au, pk, path = str(uuid.UUID(row["AssetUuid"])), row["ProjectKey"].strip(), row["ProjectPath"].strip()
            if au not in active or not pk or not path:
                raise ValueError("INVALID_OR_INACTIVE_BINDING:" + pk)
            if pk in seen_pk:
                raise ValueError("DUPLICATE_OR_CONFLICTING_PROJECT_KEY:" + pk)
            seen_pk.add(pk)
            key = logical_path(path)
            if key in result["by_path"]:
                raise ValueError("DUPLICATE_OR_CONFLICTING_PROJECT_PATH:" + path)
            result["by_path"][key] = dict(project_key=pk, asset_uuid=au,
                binding_status=row["BindingStatus"], binding_basis="EXACT_REVIEWED_PATH",
                reviewed_by=row.get("ReviewedBy"), reviewed_at=row.get("ReviewedAt"),
                original_project_path=path, authoritative=True)
        # Optional accepted occurrence snapshot: ONLY corroborate exact path/key.
        snap = root / "PROJECT_CONTINUITY_SNAPSHOT.csv"
        if snap.is_file():
            no_links(snap)
            result["files"].append(dict(path=str(snap), sha256=sha256(snap)))
            seen = set()
            for row in csv_rows(snap):
                key = logical_path(row.get("CurrentProjectPath", ""))
                hit = result["by_path"].get(key)
                if hit and row.get("ProjectKey") == hit["project_key"]:
                    if key in seen:
                        raise ValueError("DUPLICATE_CONTINUITY_PATH:" + key)
                    seen.add(key)
                    hit["snapshot_descriptor_sha256"] = row.get("DescriptorSha256", "").lower()
        result.update(available=True, authoritative=True)
    except (OSError, ValueError, KeyError) as e:
        result["errors"].append(str(e))
        result["by_path"] = {}
    return result


def binding_for(path, h, identity):
    hit = identity.get("by_path", {}).get(logical_path(path)) if identity.get("authoritative") else None
    if not hit:
        return dict(project_key=None, asset_uuid=None, authoritative=False,
                    binding_basis="UNBOUND_NO_NAME_HASH_OR_FOLDER_INFERENCE")
    hit = dict(hit)
    expected = hit.get("snapshot_descriptor_sha256")
    if expected and expected != h:
        return dict(project_key=hit["project_key"], asset_uuid=None, authoritative=False,
                    binding_basis="DESCRIPTOR_CHANGED_REQUIRES_KT3_REVIEW",
                    reviewed_asset_uuid=hit["asset_uuid"], expected_sha256=expected)
    return hit


def inventory(projects_root, out, identity=None, max_files=200000):
    root, out = Path(projects_root), Path(out)
    errors, descriptors, related, custom_archives, structure_cache = [], [], [], [], {}
    if not root.is_dir():
        raise FileNotFoundError("PROJECTS_ROOT_MISSING:" + str(root))
    files_scanned = 0
    for p in walk_files(root, errors, max_files=max_files):
        files_scanned += 1
        c = classify(p)
        # Siemens allows arbitrary archive extensions. Identify .zip/.archive by embedded descriptor metadata.
        zmeta = None
        if not c and p.suffix.lower() in (".zip", ".archive"):
            zmeta = inspect_zip(p)
            embedded = zmeta.get("embedded_descriptors", [])
            if embedded:
                versions = sorted(set(d["assumed_engineering_version"] for d in embedded))
                c = dict(extension=p.suffix.lower(), kind="TIA_ARCHIVE_CONTAINER_OBSERVED",
                         assumed_engineering_version=versions[0] if len(versions) == 1 else None,
                         version_basis="ZIP_MEMBER_DESCRIPTORS_ONLY", native_candidate=False)
                custom_archives.append(str(p))
        if not c:
            continue
        if c["kind"] == "TIA_RELATED_OBSERVED":
            related.append(dict(full_path=str(p), relative_path=p.relative_to(root).as_posix(), **c))
            continue
        rel = p.relative_to(root).as_posix()
        record = dict(full_path=str(p.absolute()), relative_path=rel,
                      descriptor_id="d_" + digest_bytes(logical_path(p).encode("utf-8"))[:24], **c)
        try:
            meta = file_metadata(p, root, do_hash=True)
            record.update(meta)
            record.update(binding_for(p, meta["sha256"], identity or {}))
            if "ARCHIVE" in c["kind"]:
                container = zmeta or inspect_zip(p)
                container["source_container_kind"] = "FILE_ARCHIVE"
            else:
                parent = p.parent
                if parent not in structure_cache:
                    structure_cache[parent] = tree_manifest(parent, max_files=max_files)
                container = dict(structure_cache[parent], source_container_kind="DESCRIPTOR_PARENT_DIRECTORY")
            cname = "containers/" + record["descriptor_id"] + ".json"
            write_json(out / cname, container)
            record["container_structure_file"] = cname
            record["container_root"] = str(p.parent)
            record["container_complete"] = container["complete"]
            record["container_size_bytes"] = container.get("total_bytes", meta["size_bytes"])
            record["container_root_basis"] = "FILESYSTEM_PARENT_ONLY_NOT_PHYSICAL_ASSET"
            record["status"] = "INVENTORIED_ONLY"
            if not container["complete"]:
                record["gap_code"] = "CONTAINER_INCOMPLETE"
        except (OSError, ValueError) as e:
            record.update(status="EXPORT_FAILED", gap_code="INVENTORY_READ_FAILED", error=str(e),
                          sha256=None, asset_uuid=None, project_key=None, authoritative=False)
            errors.append(dict(code="INVENTORY_READ_FAILED", path=str(p), message=str(e)))
        descriptors.append(record)
        log(out / "events.jsonl", "DESCRIPTOR_INVENTORIED", descriptor_id=record["descriptor_id"],
            status=record["status"], source=str(p))
    result = dict(schema_version=LAB_VERSION, run_state="COMPLETED" if not errors else "COMPLETED_WITH_GAPS",
                  generated_utc=utc(), source_root=str(root), projects_opened=0,
                  source_writes=0, files_scanned=files_scanned, descriptors=descriptors,
                  descriptor_count=len(descriptors), related_types_observed=related,
                  custom_archive_candidates=custom_archives, errors=errors,
                  ownership_inputs={k: v for k, v in (identity or {}).items() if k != "by_path"})
    write_json(out / "TIA_PROJECT_INVENTORY.json", result)
    fields = ["descriptor_id", "full_path", "relative_path", "extension", "assumed_engineering_version",
              "version_basis", "kind", "size_bytes", "sha256", "created_utc", "modified_utc", "accessed_utc",
              "container_root", "container_size_bytes", "container_complete", "container_structure_file",
              "project_key", "asset_uuid", "authoritative", "binding_basis", "status", "gap_code", "error"]
    with (out / "TIA_PROJECT_INVENTORY.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(descriptors)
    return result


def version_tuple(value):
    # V15.1, 15.1.0.0 and Portal V15_1 all normalize to engineering generation.
    m = re.search(r"(\d{1,2})(?:[._](\d+))?", str(value or ""))
    return (int(m.group(1)), int(m.group(2) or 0)) if m else None


def compatibility(inv, env):
    rows = []
    for d in inv["descriptors"]:
        candidates = []
        pv = version_tuple(d.get("assumed_engineering_version"))
        for api in env.get("openness_installations", []):
            # Key version is installed PORTAL generation; EngineeringVersion is API generation.
            same = pv is not None and pv == version_tuple(api.get("portal_version_key"))
            adapter = api.get("worker_adapter_supported", False)
            installed = api.get("engineering_dll_exists", False)
            if not same:
                state, reason = "VERSION_UNAVAILABLE", "DIFFERENT_PORTAL_REQUIRES_UPGRADE_OR_CANNOT_OPEN"
            elif not installed:
                state, reason = "VERSION_UNAVAILABLE", "ENGINEERING_DLL_MISSING"
            elif not adapter:
                state, reason = "UNSUPPORTED", "RUNTIME_OR_BASE_ASSEMBLY_ADAPTER_NOT_IMPLEMENTED"
            elif not d.get("native_candidate"):
                state, reason = "UNSUPPORTED", "DESCRIPTOR_KIND_NEEDS_EXPLICIT_ADAPTER"
            else:
                state, reason = "INVENTORIED_ONLY", "EXACT_PORTAL_CANDIDATE_NOT_PROOF_OF_OPEN"
            candidates.append(dict(api_id=api["api_id"], portal_version=api.get("portal_version_key"),
                                   engineering_version=api.get("engineering_version"),
                                   assembly_version=(api.get("engineering_dll") or {}).get("assembly_version") or api.get("assembly_version"), status=state,
                                   reason=reason, canary_candidate=state == "INVENTORIED_ONLY"))
        eligible = [c for c in candidates if c["canary_candidate"]]
        # Registry EngineeringVersion can be absent. Prefer actual DLL metadata for the exact generation.
        eligible.sort(key=lambda c: (version_tuple(c["assembly_version"]) != pv,
                                     version_tuple(c["engineering_version"]) != pv, c["api_id"]))
        if not d.get("native_candidate"):
            status, reason = "UNSUPPORTED", "NOT_SUPPORTED_PROJECT_OR_ARCHIVE_DESCRIPTOR"
        elif eligible:
            status, reason = "INVENTORIED_ONLY", "NATIVE_OPEN_NOT_FIELD_VALIDATED"
        elif any(c["status"] == "UNSUPPORTED" for c in candidates):
            status, reason = "UNSUPPORTED", "MATCHING_PORTAL_BUT_NO_SUPPORTED_WORKER_ADAPTER"
        else:
            status, reason = "VERSION_UNAVAILABLE", "NO_EXACT_PORTAL_OPENNESS_CANDIDATE"
        rows.append(dict(descriptor_id=d["descriptor_id"], project_version=d.get("assumed_engineering_version"),
                         version_basis=d.get("version_basis"), status=status, reason=reason,
                         selected_api_id=eligible[0]["api_id"] if eligible else None, candidates=candidates))
    return dict(schema_version=LAB_VERSION, generated_utc=utc(), run_state="COMPLETED",
                policy="EXACT_PORTAL_ONLY_NO_UPGRADE", rows=rows,
                warning="DLL API generation is not source project compatibility. Licenses, HSPs and options remain unverified.")


CANARY_CASES = ("PLC_V15_1", "PLC_V17_OR_NEWER", "HMI_ONLY", "PLC_AND_HMI", "TIA_ARCHIVE", "OLD_OR_UNAVAILABLE_NEGATIVE")


def make_plan(inv, matrix, annotations=None, limit=6, cases=None, descriptor_id=None):
    if not 1 <= limit <= 6:
        raise ValueError("CANARY_LIMIT_MUST_BE_1_TO_6")
    if cases is not None and (not cases or len(set(cases)) != len(cases) or any(c not in CANARY_CASES for c in cases)):
        raise ValueError("INVALID_CANARY_CASE_SELECTION")
    ids = {d["descriptor_id"]: d for d in inv["descriptors"]}
    if descriptor_id is not None and descriptor_id not in ids:
        raise ValueError("UNKNOWN_CANARY_DESCRIPTOR")
    comp = {r["descriptor_id"]: r for r in matrix["rows"]}
    annotations = annotations or []
    ann = {}
    for a in annotations:
        did = a.get("descriptor_id")
        if did not in ids or did in ann:
            raise ValueError("UNKNOWN_OR_DUPLICATE_ANNOTATION:" + str(did))
        if a.get("content_profile") not in ("PLC_ONLY", "HMI_ONLY", "PLC_AND_HMI", "UNKNOWN"):
            raise ValueError("INVALID_CONTENT_PROFILE:" + str(did))
        if a["content_profile"] != "UNKNOWN" and not a.get("evidence"):
            raise ValueError("PROFILE_EVIDENCE_REQUIRED:" + did)
        ann[did] = a
    selected, coverage = {}, []
    def select(case, predicate, negative=False):
        if cases is not None and case not in cases:
            coverage.append(dict(case=case, state="DEFERRED_BY_CASE_SELECTION"))
            return
        candidates = [d for d in ids.values() if d.get("native_candidate") and d.get("sha256")
                      and d.get("container_complete") and (descriptor_id is None or d["descriptor_id"] == descriptor_id) and predicate(d)]
        if not negative:
            candidates = [d for d in candidates if comp[d["descriptor_id"]]["selected_api_id"]]
        candidates.sort(key=lambda d: (d["descriptor_id"] not in selected, d.get("container_size_bytes", 2 ** 63), d["relative_path"]))
        if not candidates:
            coverage.append(dict(case=case, state="NEEDS_FIELD_INVENTORY_OR_CONTENT_CLASSIFICATION"))
            return
        d = candidates[0]
        if d["descriptor_id"] not in selected and len(selected) >= limit:
            coverage.append(dict(case=case, state="CANARY_CAP_REACHED"))
            return
        item = selected.setdefault(d["descriptor_id"], dict(descriptor_id=d["descriptor_id"],
             full_path=d["full_path"], sha256=d["sha256"], container_root=d["container_root"],
             project_key=d.get("project_key"), asset_uuid=d.get("asset_uuid"),
             authoritative=d.get("authoritative", False), kind=d["kind"],
             expected_version=d.get("assumed_engineering_version"),
             api_id=comp[d["descriptor_id"]]["selected_api_id"], cases=[],
             content_profile=ann.get(d["descriptor_id"], {}).get("content_profile", "UNKNOWN"),
             content_evidence=ann.get(d["descriptor_id"], {}).get("evidence"),
             negative_case=negative))
        item["cases"].append(case)
        coverage.append(dict(case=case, state="SELECTED_CONTENT_NOT_YET_OBSERVED", descriptor_id=d["descriptor_id"]))
    select("PLC_V15_1", lambda d: d["kind"] == "PROJECT" and version_tuple(d["assumed_engineering_version"]) == (15, 1)
           and ann.get(d["descriptor_id"], {}).get("content_profile", "UNKNOWN") in ("UNKNOWN", "PLC_ONLY", "PLC_AND_HMI"))
    select("PLC_V17_OR_NEWER", lambda d: d["kind"] == "PROJECT" and version_tuple(d["assumed_engineering_version"]) >= (17, 0)
           and ann.get(d["descriptor_id"], {}).get("content_profile", "UNKNOWN") in ("UNKNOWN", "PLC_ONLY", "PLC_AND_HMI"))
    select("HMI_ONLY", lambda d: ann.get(d["descriptor_id"], {}).get("content_profile") == "HMI_ONLY")
    select("PLC_AND_HMI", lambda d: ann.get(d["descriptor_id"], {}).get("content_profile") == "PLC_AND_HMI")
    select("TIA_ARCHIVE", lambda d: d["kind"] == "ARCHIVE")
    # An old project with its exact API installed is not an unavailable-opener
    # negative. Never launch a Portal merely to prove an API is unavailable.
    select("OLD_OR_UNAVAILABLE_NEGATIVE", lambda d: not comp[d["descriptor_id"]]["selected_api_id"], negative=True)
    return dict(schema_version=LAB_VERSION, generated_utc=utc(), run_state="PLANNED", max_canaries=limit,
                selected_cases=list(cases) if cases is not None else list(CANARY_CASES),
                descriptor_selection=descriptor_id,
                entries=list(selected.values()), coverage=coverage, inventory_sha256=None,
                selection_policy="SMALLEST_CONTAINER_EXACT_OPENER_NO_NAME_OWNERSHIP",
                note="UNKNOWN profile is a discovery candidate, not a claim it contains a PLC or HMI. Never mass-run.")


def stage_source(entry, job, projects_root, max_bytes=20 * 1024 ** 3):
    source, container = Path(entry["full_path"]), Path(entry["container_root"])
    no_links(source)
    no_links(container)
    if not inside(source, projects_root) or not inside(container, projects_root) or not inside(source, container):
        raise ValueError("SOURCE_CONTAINER_OUTSIDE_PROJECTS_ROOT")
    if source.suffix.lower().startswith(".ap") and container.resolve() == Path(projects_root).resolve():
        raise ValueError("AMBIGUOUS_CONTAINER_IS_ENTIRE_PROJECT_TREE")
    if sha256(source) != entry["sha256"]:
        raise ValueError("SOURCE_DESCRIPTOR_CHANGED_SINCE_INVENTORY")
    if entry["kind"] == "ARCHIVE":
        meta = inspect_zip(source)
        if not meta["complete"]:
            raise ValueError("ARCHIVE_STRUCTURE_UNSAFE_OR_INCOMPLETE")
        expanded = meta.get("total_uncompressed_bytes", source.stat().st_size)
        if expanded > max_bytes:
            raise ValueError("ARCHIVE_UNCOMPRESSED_SIZE_LIMIT")
        before = dict(root=str(source), complete=True, files=[file_metadata(source, source.parent, do_hash=True)])
        files = [(source, Path(source.name))]
    else:
        before = tree_manifest(container, do_hash=True)
        if not before["complete"]:
            raise ValueError("SOURCE_SNAPSHOT_INCOMPLETE:" + json.dumps(before["errors"]))
        files = [(container / f["relative_path"], Path(f["relative_path"])) for f in before["files"]]
    total = sum(f["size_bytes"] for f in before["files"])
    if total > max_bytes:
        raise ValueError("CANARY_COPY_SIZE_LIMIT")
    needed = total * 2 + 512 * 1024 ** 2
    if entry["kind"] == "ARCHIVE":
        needed += expanded
    if shutil.disk_usage(job).free < needed:
        raise ValueError("INSUFFICIENT_DISK_FOR_SAFE_COPY_AND_NATIVE_EXPORT")
    copyroot = Path(job) / "source_copy"
    copyroot.mkdir(exist_ok=False)
    write_json(Path(job) / "SOURCE_BEFORE.json", before)
    for rel in before.get("directories", []):
        (copyroot / rel).mkdir(parents=True, exist_ok=True)
    byrel = {f["relative_path"]: f for f in before["files"]}
    for src, rel in files:
        dst = copyroot / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        # No copy2: only the destination is made writable; source ACL/attributes remain unchanged.
        with src.open("rb") as r, dst.open("xb") as w:
            shutil.copyfileobj(r, w, 1024 * 1024)
        if sha256(dst) != byrel[rel.as_posix()]["sha256"]:
            raise IOError("COPY_HASH_MISMATCH:" + str(src))
        os.utime(str(dst), ns=(dst.stat().st_atime_ns, byrel[rel.as_posix()]["mtime_ns"]))
    copy = copyroot / (source.name if entry["kind"] == "ARCHIVE" else source.relative_to(container))
    verification = verify_source(before, entry["kind"])
    write_json(Path(job) / "SOURCE_AFTER_COPY.json", verification)
    if not verification["source_unchanged"]:
        raise IOError("SOURCE_CHANGED_DURING_COPY")
    return copy, before


def verify_source(before, kind):
    try:
        no_links(before["root"])
        if kind == "ARCHIVE":
            p = Path(before["root"])
            after = dict(complete=True, files=[file_metadata(p, p.parent, do_hash=True)], errors=[])
        else:
            after = tree_manifest(Path(before["root"]), do_hash=True)
        fields = ("relative_path", "size_bytes", "sha256", "mtime_ns", "file_attributes")
        canonical = lambda m: sorted(tuple(f[k] for k in fields) for f in m["files"])
        ok = after["complete"] and canonical(before) == canonical(after) and sorted(before.get("directories", [])) == sorted(after.get("directories", []))
        return dict(verified_utc=utc(), source_unchanged=ok, after=after,
                    predicate="FILE_AND_DIRECTORY_SET_SHA256_SIZE_LAST_WRITE_TIME_ATTRIBUTES", last_access_excluded=True)
    except (OSError, ValueError) as e:
        return dict(verified_utc=utc(), source_unchanged=False, error=str(e))


def normalize_worker(job, entry, forced_status=None, interrupted_operation=None):
    """Keep incremental native results intact; enrich a separate normalized file."""
    job = Path(job)
    objects, gaps, errors, events, capabilities, associations = [], [], [], [], [], []
    stream = job / "objects.jsonl"
    if stream.is_file():
        for i, line in enumerate(stream.read_text(encoding="utf-8-sig").splitlines(), 1):
            try:
                row = json.loads(line)
                if row.get("status") not in TAXONOMY:
                    raise ValueError("INVALID_OBJECT_STATUS")
                row["project_key"] = entry.get("project_key")
                row["asset_uuid"] = entry.get("asset_uuid") if entry.get("authoritative") else None
                row["authoritative"] = bool(entry.get("authoritative"))
                row["asset_annotation_scope"] = "EXISTING_PROJECT_BINDING" if entry.get("authoritative") else "UNBOUND"
                row["physical_component_binding_inferred"] = False
                objects.append(row)
            except (ValueError, KeyError) as e:
                errors.append(dict(code="OBJECT_STREAM_INVALID", line=i, message=str(e)))
    for filename, target in (("gaps.jsonl", gaps), ("errors.jsonl", errors), ("events.jsonl", events),
                             ("capabilities.jsonl", capabilities), ("associations.jsonl", associations)):
        p = job / filename
        if p.is_file():
            for i, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
                try:
                    target.append(json.loads(line))
                except ValueError:
                    errors.append(dict(code="TRUNCATED_STREAM", file=filename, line=i))
    ids = {r["object_id"] for r in objects}
    if len(ids) != len(objects):
        errors.append(dict(code="DUPLICATE_OBJECT_IDS"))
    for r in objects:
        if r.get("parent_id") and r["parent_id"] not in ids:
            errors.append(dict(code="PARENT_MISSING", object_id=r["object_id"]))
        if r.get("status") == "EXPORTED":
            exports = r.get("raw_exports", [])
            if not exports:
                errors.append(dict(code="EXPORTED_WITHOUT_RAW", object_id=r["object_id"]))
            for raw in exports:
                p = job / raw["relative_path"]
                if not inside(p, job / "raw") or not p.is_file() or sha256(p) != raw["sha256"]:
                    errors.append(dict(code="RAW_INTEGRITY_FAILED", object_id=r["object_id"], file=str(p)))
    counts = {s: sum(r["status"] == s for r in objects) for s in TAXONOMY}
    # Missing undiscovered objects are not manufactured after a timeout.
    pending = job / "active_operation.json"
    active = None
    if forced_status == "TIMEOUT":
        try:
            active = latest_operation(read_live_json(pending), interrupted_operation)
        except FileNotFoundError:
            active = interrupted_operation
        except (OSError, ValueError) as error:
            active = interrupted_operation
            gaps.append(dict(status="TIMEOUT", code="INTERRUPTED_JOURNAL_UNAVAILABLE",
                error=str(error), fallback="WATCHDOG_LAST_OBSERVED" if active else "NO_RELIABLE_SNAPSHOT"))
    if active:
        gaps.append(dict(status="TIMEOUT", code="ACTIVE_OPERATION_INTERRUPTED", active_operation=active))
        known = active.get("object_record")
        if known and known.get("object_id") not in ids:
            known = dict(known, status="TIMEOUT", project_key=entry.get("project_key"),
                         asset_uuid=entry.get("asset_uuid") if entry.get("authoritative") else None,
                         authoritative=bool(entry.get("authoritative")),
                         asset_annotation_scope="EXISTING_PROJECT_BINDING" if entry.get("authoritative") else "UNBOUND",
                         physical_component_binding_inferred=False)
            # Native Export may create an empty/truncated file before it is killed.
            # Capture bytes only for this exact known object; never promote to EXPORTED.
            oid = known["object_id"]
            if isinstance(oid, str) and re.fullmatch(r"[A-Za-z0-9_]+", oid):
                partial_directory = job / "raw" / oid
                partials = []
                try:
                    no_links(partial_directory)
                    for path in partial_directory.rglob("*"):
                        no_links(path)
                        if path.is_file():
                            if len(partials) >= 1000:
                                raise ValueError("INTERRUPTED_RAW_FILE_COUNT_LIMIT")
                            partials.append(dict(relative_path=path.relative_to(job).as_posix(),
                                size_bytes=path.stat().st_size, sha256=sha256(path),
                                capture_basis="EXACT_KNOWN_OBJECT_DIRECTORY_AFTER_GUARDIAN_STOP",
                                native_export_return_not_observed=True))
                    if partials:
                        partials.sort(key=lambda raw: raw["relative_path"])
                        known["partial_raw_files"] = partials
                        gaps.append(dict(status="TIMEOUT", code="INTERRUPTED_EXPORT_PARTIAL_FILES_CAPTURED",
                            object_id=oid, file_count=len(partials), export_success=False))
                except (OSError, ValueError) as error:
                    gaps.append(dict(status="TIMEOUT", code="INTERRUPTED_RAW_SNAPSHOT_FAILED", object_id=oid, error=str(error)))
            objects.append(known)
            ids.add(known["object_id"])
            counts["TIMEOUT"] += 1
    controllers = {r["object_id"] for r in objects if r.get("role") == "CONTROLLER"}
    hmis = {r["object_id"] for r in objects if r.get("role") == "HMI"}
    complete = not forced_status and not gaps and not errors
    if controllers and hmis:
        profile = "PLC_AND_HMI"
    elif controllers:
        profile = "PLC_ONLY" if complete else "PLC_PRESENT_HMI_NOT_OBSERVED"
    elif hmis:
        profile = "HMI_ONLY" if complete else "HMI_PRESENT_PLC_NOT_OBSERVED"
    else:
        profile = "UNKNOWN"
    result = dict(schema_version=LAB_VERSION, descriptor_id=entry["descriptor_id"],
                  source_descriptor_sha256=entry["sha256"], project_key=entry.get("project_key"),
                  asset_uuid=entry.get("asset_uuid") if entry.get("authoritative") else None,
                  asset_annotation_scope="EXISTING_PROJECT_BINDING" if entry.get("authoritative") else "UNBOUND",
                  physical_component_binding_inferred=False,
                  observed_content_profile=profile, controller_count=len(controllers), hmi_count=len(hmis),
                  content_profile_complete=bool(complete),
                  objects=objects, gaps=gaps, errors=errors, object_status_counts=counts,
                  native_associations=associations, runtime_capabilities=capabilities,
                  enumeration_complete=bool(complete),
                  raw_native_exports_modified=False,
                  completeness_note="EXPORTED asserts bytes, not semantic completeness, readable protected body, or resolved cross-references.")
    write_json(job / "normalized" / "inventory.json", result)
    return result
