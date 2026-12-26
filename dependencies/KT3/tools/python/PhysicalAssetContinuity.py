#!/usr/bin/env python3
"""Authoritative physical-asset canonical metadata and project continuity.

KT3.3b rules:
- authoritative asset_uuid never derives from project/folder names;
- unchanged ProjectKey keeps its reviewed binding;
- rename/move on the same filesystem may continue automatically only when the
  same filesystem object identity is observed and the previous path disappeared;
- equal descriptor bytes are proposal evidence only and NEVER ownership proof;
- changed/new revisions require explicit continuity review unless ProjectKey is
  already authoritative;
- all ambiguity fails closed.
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import hashlib
import json
import os
import shutil
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

CONTINUITY_NAMESPACE = uuid.UUID("60668ca6-2cf2-5541-9353-4b8a8ea7cf8e")

REGISTRY_FIELDS = [
    "AssetUuid", "Status", "Plant", "Shop", "Line", "DisplayName",
    "LegacyAssetId", "Aliases", "CreatedUtc", "EvidenceBasis", "Notes",
    "Scope", "MetadataNotes",
]
BINDING_FIELDS = [
    "ProjectKey", "ProjectType", "ProjectPath", "AssetUuid", "BindingStatus",
    "EvidenceCodes", "EvidenceBasis", "ReviewedBy", "ReviewedAt", "Notes",
]
CANONICAL_FIELDS = ["AssetUuid", "CanonicalDisplayName", "Aliases", "Scope", "MetadataNotes"]
SNAPSHOT_FIELDS = [
    "ContinuityId", "AssetUuid", "CurrentProjectKey", "ProjectType",
    "CurrentProjectPath", "FileSystemObjectId", "DescriptorSha256", "DescriptorBytes",
    "ProjectName", "SourcePackage", "Shop", "BindingStatus", "EvidenceCodes",
    "ReviewedBy", "ReviewedAt", "FirstSeenUtc", "LastSeenUtc",
    "PriorProjectKeys", "PriorProjectPaths", "Notes",
]
RECON_FIELDS = [
    "ProjectKey", "ProjectType", "ProjectPath", "ResolutionStatus", "AssetUuid",
    "ContinuityId", "EvidenceCodes", "CandidateAssetUuids", "CandidateContinuityIds",
    "ReviewReason", "Decision", "TargetAssetUuid", "TargetContinuityId",
    "ReviewedBy", "ReviewedAt", "ReviewNotes",
]
DECISION_FIELDS = [
    "ProjectKey", "Decision", "TargetAssetUuid", "TargetContinuityId",
    "ReviewedBy", "ReviewedAt", "ReviewNotes",
]


def read_csv(path: Path) -> List[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def write_csv(path: Path, rows: Iterable[dict], fields: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fields})


def write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm_uuid(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    return str(uuid.UUID(value)).lower()


def _split_semicolon(value: str) -> List[str]:
    return [x.strip() for x in (value or "").split(";") if x.strip()]


def _merge_aliases(*values: str) -> str:
    out: List[str] = []
    seen = set()
    for value in values:
        for item in _split_semicolon(value):
            key = item.casefold()
            if key not in seen:
                seen.add(key)
                out.append(item)
    return ";".join(out)


def continuity_id(asset_uuid: str, original_project_key: str) -> str:
    material = f"{_norm_uuid(asset_uuid)}|{(original_project_key or '').strip().casefold()}"
    return str(uuid.uuid5(CONTINUITY_NAMESPACE, material))


def filesystem_object_id(path: Path) -> str:
    """Return an occurrence identity that survives rename/move on one filesystem.

    Windows uses volume serial + native file index. A copied file receives a new
    identity even when bytes are identical. POSIX fallback exists for tests.
    """
    if os.name != "nt":
        st = path.stat()
        return f"POSIX:{st.st_dev:x}:{st.st_ino:x}"

    from ctypes import wintypes

    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    FILE_SHARE_DELETE = 0x00000004
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x00000080
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(BY_HANDLE_FILE_INFORMATION)]
    get_info.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    handle = create_file(str(path), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                         None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if handle == INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), f"CreateFileW failed: {path}")
    try:
        info = BY_HANDLE_FILE_INFORMATION()
        if not get_info(handle, ctypes.byref(info)):
            raise OSError(ctypes.get_last_error(), f"GetFileInformationByHandle failed: {path}")
        file_index = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
        creation_ticks = (int(info.ftCreationTime.dwHighDateTime) << 32) | int(info.ftCreationTime.dwLowDateTime)
        # Creation FILETIME is included to guard against rare file-index reuse
        # after deletion. It is stable across ordinary same-volume rename/move.
        return f"WIN:{int(info.dwVolumeSerialNumber):08X}:{file_index:016X}:{creation_ticks:016X}"
    finally:
        close_handle(handle)


def descriptor_evidence(path_text: str) -> Tuple[str, str, str, str]:
    path = Path(path_text)
    if not path.exists() or not path.is_file():
        return "", "", "", f"DESCRIPTOR_NOT_FOUND:{path_text}"
    try:
        fsid = filesystem_object_id(path)
        digest = sha256_file(path)
        return fsid, digest, str(path.stat().st_size), ""
    except Exception as exc:
        return "", "", "", f"DESCRIPTOR_EVIDENCE_ERROR:{path_text}:{exc}"


def apply_canonical_metadata(registry_rows: List[dict], metadata_rows: List[dict]) -> Tuple[List[dict], dict]:
    errors: List[str] = []
    reg_by_uuid: Dict[str, dict] = {}
    for i, row in enumerate(registry_rows, start=2):
        try:
            au = _norm_uuid(row.get("AssetUuid", ""))
        except Exception:
            errors.append(f"REGISTRY_INVALID_UUID_ROW_{i}:{row.get('AssetUuid','')}")
            continue
        if au in reg_by_uuid:
            errors.append(f"REGISTRY_DUPLICATE_UUID:{au}")
        reg_by_uuid[au] = dict(row)

    meta_by_uuid: Dict[str, dict] = {}
    for i, row in enumerate(metadata_rows, start=2):
        try:
            au = _norm_uuid(row.get("AssetUuid", ""))
        except Exception:
            errors.append(f"METADATA_INVALID_UUID_ROW_{i}:{row.get('AssetUuid','')}")
            continue
        if not au:
            errors.append(f"METADATA_MISSING_UUID_ROW_{i}")
            continue
        if au in meta_by_uuid:
            errors.append(f"METADATA_DUPLICATE_UUID:{au}")
        if au not in reg_by_uuid:
            errors.append(f"METADATA_UNKNOWN_ASSET:{au}")
        meta_by_uuid[au] = dict(row)

    if errors:
        return [dict(x) for x in registry_rows], {"Completed": False, "Errors": sorted(set(errors))}

    out: List[dict] = []
    changed = 0
    for original in registry_rows:
        row = dict(original)
        au = _norm_uuid(row.get("AssetUuid", ""))
        meta = meta_by_uuid.get(au)
        if meta:
            old_display = (row.get("DisplayName") or "").strip()
            canonical = (meta.get("CanonicalDisplayName") or old_display).strip()
            row["Aliases"] = _merge_aliases(
                row.get("Aliases", ""), row.get("LegacyAssetId", ""), old_display,
                meta.get("Aliases", ""), canonical,
            )
            row["DisplayName"] = canonical
            row["Scope"] = (meta.get("Scope") or row.get("Scope") or "").strip()
            row["MetadataNotes"] = (meta.get("MetadataNotes") or row.get("MetadataNotes") or "").strip()
            basis = (row.get("EvidenceBasis") or "").strip()
            if "CANONICAL_METADATA_REVIEWED" not in basis:
                row["EvidenceBasis"] = (basis + ";CANONICAL_METADATA_REVIEWED").strip(";")
            changed += 1
        out.append(row)

    return out, {
        "Mode": "PHYSICAL_ASSET_CANONICAL_METADATA",
        "Completed": True,
        "Errors": [],
        "RegistryRows": len(out),
        "MetadataRows": len(metadata_rows),
        "AssetsUpdated": changed,
        "UnspecifiedAssets": len(out) - changed,
    }


def _authoritative_bindings(binding_rows: List[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for row in binding_rows:
        status = (row.get("BindingStatus") or "").strip().upper()
        pk = (row.get("ProjectKey") or "").strip()
        if status not in {"PROVEN", "REVIEWED"} or not pk:
            continue
        if pk in out and _norm_uuid(out[pk].get("AssetUuid", "")) != _norm_uuid(row.get("AssetUuid", "")):
            raise ValueError(f"PROJECT_BOUND_TO_MULTIPLE_ASSETS:{pk}")
        out[pk] = row
    return out


def build_snapshot(project_rows: List[dict], binding_rows: List[dict], prior_rows: Optional[List[dict]] = None,
                   seen_utc: str = "") -> Tuple[List[dict], dict]:
    auth = _authoritative_bindings(binding_rows)
    projects = {(r.get("ProjectKey") or "").strip(): r for r in project_rows if (r.get("ProjectKey") or "").strip()}
    prior_rows = prior_rows or []
    prior_by_key = {(r.get("CurrentProjectKey") or "").strip(): r for r in prior_rows if (r.get("CurrentProjectKey") or "").strip()}
    errors: List[str] = []
    warnings: List[str] = []
    out: List[dict] = []

    for pk, binding in sorted(auth.items()):
        project = projects.get(pk)
        if not project:
            warnings.append(f"BOUND_PROJECT_NOT_IN_DISCOVERY:{pk}")
            continue
        path_text = (project.get("ProjectPath") or binding.get("ProjectPath") or "").strip()
        fsid, digest, size, warning = descriptor_evidence(path_text)
        if warning:
            warnings.append(warning)
        prior = prior_by_key.get(pk, {})
        au = _norm_uuid(binding.get("AssetUuid", ""))
        cid = (prior.get("ContinuityId") or "").strip() or continuity_id(au, pk)
        first_seen = (prior.get("FirstSeenUtc") or "").strip() or seen_utc
        out.append({
            "ContinuityId": cid,
            "AssetUuid": au,
            "CurrentProjectKey": pk,
            "ProjectType": (project.get("ProjectType") or binding.get("ProjectType") or "").strip(),
            "CurrentProjectPath": path_text,
            "FileSystemObjectId": fsid,
            "DescriptorSha256": digest,
            "DescriptorBytes": size or (project.get("Bytes") or ""),
            "ProjectName": (project.get("ProjectName") or "").strip(),
            "SourcePackage": (project.get("SourcePackage") or "").strip(),
            "Shop": (project.get("Shop") or "").strip(),
            "BindingStatus": (binding.get("BindingStatus") or "").strip(),
            "EvidenceCodes": _merge_aliases(binding.get("EvidenceCodes", ""), "CONTINUITY_BASELINE_REVIEWED_BINDING"),
            "ReviewedBy": (binding.get("ReviewedBy") or "").strip(),
            "ReviewedAt": (binding.get("ReviewedAt") or "").strip(),
            "FirstSeenUtc": first_seen,
            "LastSeenUtc": seen_utc,
            "PriorProjectKeys": (prior.get("PriorProjectKeys") or "").strip(),
            "PriorProjectPaths": (prior.get("PriorProjectPaths") or "").strip(),
            "Notes": (prior.get("Notes") or "").strip(),
        })

    report = {
        "Mode": "PHYSICAL_ASSET_CONTINUITY_SNAPSHOT",
        "Completed": not errors,
        "Errors": sorted(set(errors)),
        "Warnings": sorted(set(warnings)),
        "AuthoritativeBindings": len(auth),
        "SnapshotRows": len(out),
        "RowsWithFileSystemObjectId": sum(1 for r in out if r["FileSystemObjectId"]),
        "RowsWithDescriptorSha256": sum(1 for r in out if r["DescriptorSha256"]),
        "Policy": {
            "FileSystemObjectIdMayProveRenameMoveOnSameVolume": True,
            "DescriptorHashNeverProvesOwnershipByItself": True,
            "NameOrFolderNeverAutoBinds": True,
        },
    }
    return out, report


def _history_add(value: str, item: str) -> str:
    return _merge_aliases(value, item)


def _new_snapshot_row(project: dict, binding: dict, cid: str, fsid: str, digest: str, size: str,
                      seen_utc: str, prior: Optional[dict] = None) -> dict:
    prior = prior or {}
    old_key = (prior.get("CurrentProjectKey") or "").strip()
    old_path = (prior.get("CurrentProjectPath") or "").strip()
    return {
        "ContinuityId": cid,
        "AssetUuid": _norm_uuid(binding.get("AssetUuid", "")),
        "CurrentProjectKey": (project.get("ProjectKey") or "").strip(),
        "ProjectType": (project.get("ProjectType") or binding.get("ProjectType") or "").strip(),
        "CurrentProjectPath": (project.get("ProjectPath") or "").strip(),
        "FileSystemObjectId": fsid,
        "DescriptorSha256": digest,
        "DescriptorBytes": size or (project.get("Bytes") or ""),
        "ProjectName": (project.get("ProjectName") or "").strip(),
        "SourcePackage": (project.get("SourcePackage") or "").strip(),
        "Shop": (project.get("Shop") or "").strip(),
        "BindingStatus": (binding.get("BindingStatus") or "").strip(),
        "EvidenceCodes": (binding.get("EvidenceCodes") or "").strip(),
        "ReviewedBy": (binding.get("ReviewedBy") or "").strip(),
        "ReviewedAt": (binding.get("ReviewedAt") or "").strip(),
        "FirstSeenUtc": (prior.get("FirstSeenUtc") or "").strip() or seen_utc,
        "LastSeenUtc": seen_utc,
        "PriorProjectKeys": _history_add(prior.get("PriorProjectKeys", ""), old_key) if old_key and old_key != (project.get("ProjectKey") or "").strip() else (prior.get("PriorProjectKeys") or ""),
        "PriorProjectPaths": _history_add(prior.get("PriorProjectPaths", ""), old_path) if old_path and old_path != (project.get("ProjectPath") or "").strip() else (prior.get("PriorProjectPaths") or ""),
        "Notes": (prior.get("Notes") or "").strip(),
    }


def reconcile(project_rows: List[dict], registry_rows: List[dict], binding_rows: List[dict], snapshot_rows: List[dict],
              decisions: Optional[List[dict]] = None, seen_utc: str = "") -> Tuple[List[dict], List[dict], List[dict], dict]:
    decisions = decisions or []
    valid_assets = {_norm_uuid(r.get("AssetUuid", "")) for r in registry_rows if (r.get("AssetUuid") or "").strip() and (r.get("Status") or "ACTIVE").upper() == "ACTIVE"}
    auth = _authoritative_bindings(binding_rows)
    current_keys = {(r.get("ProjectKey") or "").strip() for r in project_rows if (r.get("ProjectKey") or "").strip()}
    snap_by_key = {(r.get("CurrentProjectKey") or "").strip(): r for r in snapshot_rows if (r.get("CurrentProjectKey") or "").strip()}
    snap_by_cid = {(r.get("ContinuityId") or "").strip(): r for r in snapshot_rows if (r.get("ContinuityId") or "").strip()}
    fsid_index: Dict[str, List[dict]] = defaultdict(list)
    hash_index: Dict[str, List[dict]] = defaultdict(list)
    name_type_index: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
    for s in snapshot_rows:
        if s.get("FileSystemObjectId"):
            fsid_index[s["FileSystemObjectId"]].append(s)
        if s.get("DescriptorSha256"):
            hash_index[s["DescriptorSha256"].casefold()].append(s)
        nt = ((s.get("ProjectName") or "").strip().casefold(), (s.get("ProjectType") or "").strip().casefold())
        if nt[0] and nt[1]:
            name_type_index[nt].append(s)

    errors: List[str] = []
    d_by_key: Dict[str, dict] = {}
    for i, d in enumerate(decisions, start=2):
        pk = (d.get("ProjectKey") or "").strip()
        if not pk:
            errors.append(f"DECISION_ROW_{i}_MISSING_PROJECT_KEY")
            continue
        if pk in d_by_key:
            errors.append(f"DUPLICATE_DECISION:{pk}")
            continue
        decision = (d.get("Decision") or "DEFER").strip().upper()
        if decision not in {"CONTINUE_LINEAGE", "ADD_TO_ASSET", "DEFER"}:
            errors.append(f"INVALID_CONTINUITY_DECISION:{pk}:{decision}")
        if decision in {"CONTINUE_LINEAGE", "ADD_TO_ASSET"}:
            if not (d.get("ReviewedBy") or "").strip(): errors.append(f"REVIEWED_BY_REQUIRED:{pk}")
            if not (d.get("ReviewedAt") or "").strip(): errors.append(f"REVIEWED_AT_REQUIRED:{pk}")
            try:
                au = _norm_uuid(d.get("TargetAssetUuid", ""))
            except Exception:
                errors.append(f"INVALID_TARGET_ASSET_UUID:{pk}:{d.get('TargetAssetUuid','')}")
                au = ""
            if au not in valid_assets:
                errors.append(f"UNKNOWN_TARGET_ASSET:{pk}:{au}")
        if decision == "CONTINUE_LINEAGE":
            cid = (d.get("TargetContinuityId") or "").strip()
            if cid not in snap_by_cid:
                errors.append(f"UNKNOWN_TARGET_CONTINUITY:{pk}:{cid}")
            elif _norm_uuid(snap_by_cid[cid].get("AssetUuid", "")) != _norm_uuid(d.get("TargetAssetUuid", "")):
                errors.append(f"CONTINUITY_ASSET_MISMATCH:{pk}:{cid}")
        d_by_key[pk] = d

    if errors:
        return [dict(x) for x in binding_rows], [dict(x) for x in snapshot_rows], [], {
            "Mode": "PHYSICAL_ASSET_CONTINUITY_RECONCILE", "Completed": False,
            "Errors": sorted(set(errors)), "Warnings": [],
        }

    bindings_out = [dict(x) for x in binding_rows]
    bind_index = {(b.get("ProjectKey") or "").strip(): i for i, b in enumerate(bindings_out) if (b.get("ProjectKey") or "").strip()}
    snapshot_out: Dict[str, dict] = {(s.get("ContinuityId") or "").strip(): dict(s) for s in snapshot_rows if (s.get("ContinuityId") or "").strip()}

    def retire_prior_binding_if_absent(prior: Optional[dict], new_key: str) -> None:
        if not prior:
            return
        old_key = (prior.get("CurrentProjectKey") or "").strip()
        if not old_key or old_key == new_key or old_key in current_keys:
            return
        idx = bind_index.get(old_key)
        if idx is None:
            return
        old = dict(bindings_out[idx])
        old["BindingStatus"] = "REJECTED"
        old["EvidenceCodes"] = _merge_aliases(old.get("EvidenceCodes", ""), "SUPERSEDED_BY_CONTINUITY")
        old["Notes"] = ((old.get("Notes") or "").strip() + f" Superseded after reviewed/proven continuity to ProjectKey={new_key}.").strip()
        bindings_out[idx] = old

    recon_rows: List[dict] = []
    warnings: List[str] = []
    auto_continued = reviewed_continued = existing_count = review_count = deferred_count = 0
    evidence_cache: Dict[str, Tuple[str, str, str, str]] = {}
    fsid_current_keys: Dict[str, List[str]] = defaultdict(list)
    for project in project_rows:
        pk0 = (project.get("ProjectKey") or "").strip()
        path0 = (project.get("ProjectPath") or "").strip()
        ev0 = descriptor_evidence(path0)
        evidence_cache[pk0] = ev0
        if ev0[0]:
            fsid_current_keys[ev0[0]].append(pk0)

    for project in sorted(project_rows, key=lambda r: ((r.get("ProjectType") or ""), (r.get("ProjectPath") or ""))):
        pk = (project.get("ProjectKey") or "").strip()
        path_text = (project.get("ProjectPath") or "").strip()
        ptype = (project.get("ProjectType") or "").strip()
        fsid, digest, size, warning = evidence_cache.get(pk, ("", "", "", ""))
        if warning:
            warnings.append(warning)

        if pk in auth:
            binding = dict(auth[pk])
            prior = snap_by_key.get(pk)
            cid = (prior.get("ContinuityId") or "").strip() if prior else continuity_id(binding.get("AssetUuid", ""), pk)
            evidence = _merge_aliases(binding.get("EvidenceCodes", ""), "AUTHORITATIVE_PROJECT_KEY")
            binding["EvidenceCodes"] = evidence
            binding["ProjectPath"] = path_text or binding.get("ProjectPath", "")
            if pk in bind_index: bindings_out[bind_index[pk]] = binding
            else: bind_index[pk] = len(bindings_out); bindings_out.append(binding)
            snapshot_out[cid] = _new_snapshot_row(project, binding, cid, fsid, digest, size, seen_utc, prior)
            recon_rows.append({
                "ProjectKey": pk, "ProjectType": ptype, "ProjectPath": path_text,
                "ResolutionStatus": "BOUND_EXISTING_PROJECT_KEY", "AssetUuid": binding.get("AssetUuid", ""),
                "ContinuityId": cid, "EvidenceCodes": evidence, "ReviewReason": "Existing authoritative ProjectKey binding remains valid.",
            })
            existing_count += 1
            continue

        decision = d_by_key.get(pk)
        if decision and (decision.get("Decision") or "DEFER").strip().upper() != "DEFER":
            kind = decision["Decision"].strip().upper()
            target_asset = _norm_uuid(decision.get("TargetAssetUuid", ""))
            if kind == "CONTINUE_LINEAGE":
                cid = (decision.get("TargetContinuityId") or "").strip()
                prior = snapshot_out[cid]
            else:
                cid = continuity_id(target_asset, pk)
                prior = None
            binding = {
                "ProjectKey": pk, "ProjectType": ptype, "ProjectPath": path_text,
                "AssetUuid": target_asset, "BindingStatus": "REVIEWED",
                "EvidenceCodes": f"EXPLICIT_CONTINUITY_REVIEW;{kind}",
                "EvidenceBasis": f"CONTINUITY:{cid}",
                "ReviewedBy": (decision.get("ReviewedBy") or "").strip(),
                "ReviewedAt": (decision.get("ReviewedAt") or "").strip(),
                "Notes": (decision.get("ReviewNotes") or "").strip(),
            }
            if kind == "CONTINUE_LINEAGE":
                retire_prior_binding_if_absent(prior, pk)
            bind_index[pk] = len(bindings_out); bindings_out.append(binding)
            snapshot_out[cid] = _new_snapshot_row(project, binding, cid, fsid, digest, size, seen_utc, prior)
            recon_rows.append({
                "ProjectKey": pk, "ProjectType": ptype, "ProjectPath": path_text,
                "ResolutionStatus": "BOUND_REVIEWED_CONTINUITY", "AssetUuid": target_asset,
                "ContinuityId": cid, "EvidenceCodes": binding["EvidenceCodes"],
                "ReviewReason": "Explicit continuity decision accepted.",
            })
            reviewed_continued += 1
            continue
        if decision and (decision.get("Decision") or "DEFER").strip().upper() == "DEFER":
            recon_rows.append({
                "ProjectKey": pk, "ProjectType": ptype, "ProjectPath": path_text,
                "ResolutionStatus": "DEFERRED", "EvidenceCodes": "EXPLICIT_CONTINUITY_DEFER",
                "ReviewReason": "Reviewer deferred continuity decision.",
            })
            deferred_count += 1
            continue

        # Strong automatic continuity: same filesystem occurrence AND prior path/key disappeared.
        fs_matches = fsid_index.get(fsid, []) if fsid else []
        fs_assets = {_norm_uuid(x.get("AssetUuid", "")) for x in fs_matches}
        fs_cids = {(x.get("ContinuityId") or "").strip() for x in fs_matches}
        if fsid and len(fs_assets) == 1 and len(fs_cids) == 1:
            prior = fs_matches[0]
            prior_key = (prior.get("CurrentProjectKey") or "").strip()
            current_same_fsid = [x for x in fsid_current_keys.get(fsid, []) if x != pk]
            if prior_key not in current_keys and not current_same_fsid:
                target_asset = next(iter(fs_assets)); cid = next(iter(fs_cids))
                binding = {
                    "ProjectKey": pk, "ProjectType": ptype, "ProjectPath": path_text,
                    "AssetUuid": target_asset, "BindingStatus": "PROVEN",
                    "EvidenceCodes": "CONTINUITY_FS_OBJECT_ID;PRIOR_REVIEWED_BINDING;PRIOR_PATH_ABSENT",
                    "EvidenceBasis": f"CONTINUITY:{cid};FS_OBJECT:{fsid}",
                    "ReviewedBy": (prior.get("ReviewedBy") or "").strip(),
                    "ReviewedAt": (prior.get("ReviewedAt") or "").strip(),
                    "Notes": "Automatic continuity of the same filesystem object after rename/move; bytes alone were not used as ownership proof.",
                }
                retire_prior_binding_if_absent(prior, pk)
                bind_index[pk] = len(bindings_out); bindings_out.append(binding)
                snapshot_out[cid] = _new_snapshot_row(project, binding, cid, fsid, digest, size, seen_utc, prior)
                recon_rows.append({
                    "ProjectKey": pk, "ProjectType": ptype, "ProjectPath": path_text,
                    "ResolutionStatus": "BOUND_PROVEN_FS_OBJECT_MOVE", "AssetUuid": target_asset,
                    "ContinuityId": cid, "EvidenceCodes": binding["EvidenceCodes"],
                    "ReviewReason": "Same filesystem object identity; prior reviewed path is absent.",
                })
                auto_continued += 1
                continue
        if fsid and (len(fs_assets) > 1 or len(fs_cids) > 1):
            errors.append(f"FS_OBJECT_IDENTITY_CONFLICT:{pk}:{fsid}")

        hash_matches = hash_index.get(digest.casefold(), []) if digest else []
        hash_assets = sorted({_norm_uuid(x.get("AssetUuid", "")) for x in hash_matches})
        hash_cids = sorted({(x.get("ContinuityId") or "").strip() for x in hash_matches})
        nt = ((project.get("ProjectName") or "").strip().casefold(), ptype.casefold())
        name_matches = name_type_index.get(nt, []) if nt[0] and nt[1] else []
        name_assets = sorted({_norm_uuid(x.get("AssetUuid", "")) for x in name_matches})
        name_cids = sorted({(x.get("ContinuityId") or "").strip() for x in name_matches})

        if hash_matches:
            status = "REVIEW_REQUIRED_EXACT_BYTES"
            reason = "Descriptor bytes match prior reviewed project, but equal bytes do not prove physical ownership/occurrence. Explicit continuity review required."
            ev = "DESCRIPTOR_SHA256_EXACT;NOT_OWNERSHIP_PROOF"
            cand_assets, cand_cids = hash_assets, hash_cids
        elif name_matches:
            status = "REVIEW_REQUIRED_NAME_TYPE_HINT"
            reason = "Project name/type resembles prior lineage. Names are hints only; no automatic binding is allowed."
            ev = "PROJECT_NAME_TYPE_HINT;NOT_OWNERSHIP_PROOF"
            cand_assets, cand_cids = name_assets, name_cids
        else:
            status = "REVIEW_REQUIRED_UNRESOLVED"
            reason = "No authoritative ProjectKey or filesystem-occurrence continuity evidence found."
            ev = "NO_AUTHORITATIVE_CONTINUITY_EVIDENCE"
            cand_assets, cand_cids = [], []
        recon_rows.append({
            "ProjectKey": pk, "ProjectType": ptype, "ProjectPath": path_text,
            "ResolutionStatus": status, "AssetUuid": "", "ContinuityId": "",
            "EvidenceCodes": ev, "CandidateAssetUuids": ";".join(cand_assets),
            "CandidateContinuityIds": ";".join(cand_cids), "ReviewReason": reason,
            "Decision": "", "TargetAssetUuid": "", "TargetContinuityId": "",
            "ReviewedBy": "", "ReviewedAt": "", "ReviewNotes": "",
        })
        review_count += 1

    if errors:
        return [dict(x) for x in binding_rows], [dict(x) for x in snapshot_rows], recon_rows, {
            "Mode": "PHYSICAL_ASSET_CONTINUITY_RECONCILE", "Completed": False,
            "Errors": sorted(set(errors)), "Warnings": sorted(set(warnings)),
        }

    report = {
        "Mode": "PHYSICAL_ASSET_CONTINUITY_RECONCILE",
        "Completed": True,
        "Errors": [], "Warnings": sorted(set(warnings)),
        "Projects": len(project_rows),
        "ExistingAuthoritativeProjectKeys": existing_count,
        "AutoContinuedSameFilesystemObject": auto_continued,
        "ReviewedContinuityBindings": reviewed_continued,
        "ReviewRequired": review_count,
        "Deferred": deferred_count,
        "AuthoritativeBindingRowsOut": sum(1 for b in bindings_out if (b.get("BindingStatus") or "").upper() in {"PROVEN", "REVIEWED"}),
        "ContinuitySnapshotRowsOut": len(snapshot_out),
        "Policy": {
            "NameNeverAutoBinds": True,
            "HashNeverAutoBinds": True,
            "FileSystemObjectIdentityRequiresPriorPathAbsent": True,
            "AmbiguityFailsClosed": True,
        },
    }
    return bindings_out, [snapshot_out[k] for k in sorted(snapshot_out)], recon_rows, report


def _load(path: str) -> List[dict]:
    return read_csv(Path(path))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("canonicalize")
    p.add_argument("--registry", required=True)
    p.add_argument("--metadata", required=True)
    p.add_argument("--out-dir", required=True)

    p = sub.add_parser("snapshot")
    p.add_argument("--projects", required=True)
    p.add_argument("--bindings", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--prior-snapshot", default="")
    p.add_argument("--seen-utc", default="")

    p = sub.add_parser("reconcile")
    p.add_argument("--projects", required=True)
    p.add_argument("--registry", required=True)
    p.add_argument("--bindings", required=True)
    p.add_argument("--snapshot", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--decisions", default="")
    p.add_argument("--seen-utc", default="")

    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.cmd == "canonicalize":
        rows, report = apply_canonical_metadata(_load(args.registry), _load(args.metadata))
        write_csv(out_dir / "PHYSICAL_ASSET_REGISTRY_CANONICAL.csv", rows, REGISTRY_FIELDS)
        write_json(out_dir / "PHYSICAL_ASSET_CANONICAL_METADATA_APPLY.json", report)
        return 0 if report.get("Completed") else 2

    if args.cmd == "snapshot":
        prior = _load(args.prior_snapshot) if args.prior_snapshot else []
        rows, report = build_snapshot(_load(args.projects), _load(args.bindings), prior, args.seen_utc)
        write_csv(out_dir / "PROJECT_CONTINUITY_SNAPSHOT.csv", rows, SNAPSHOT_FIELDS)
        write_json(out_dir / "PROJECT_CONTINUITY_SNAPSHOT.json", report)
        return 0 if report.get("Completed") else 2

    decisions = _load(args.decisions) if args.decisions else []
    bindings, snapshot, recon_rows, report = reconcile(
        _load(args.projects), _load(args.registry), _load(args.bindings), _load(args.snapshot), decisions, args.seen_utc
    )
    write_csv(out_dir / "PROJECT_ASSET_BINDINGS_CONTINUED.csv", bindings, BINDING_FIELDS)
    write_csv(out_dir / "PROJECT_CONTINUITY_SNAPSHOT_UPDATED.csv", snapshot, SNAPSHOT_FIELDS)
    write_csv(out_dir / "PROJECT_CONTINUITY_RECONCILIATION.csv", recon_rows, RECON_FIELDS)
    review_rows = [r for r in recon_rows if (r.get("ResolutionStatus") or "").startswith("REVIEW_REQUIRED") or (r.get("ResolutionStatus") or "") == "DEFERRED"]
    write_csv(out_dir / "PROJECT_CONTINUITY_REVIEW.csv", review_rows, RECON_FIELDS)
    write_csv(out_dir / "PROJECT_CONTINUITY_DECISIONS_TEMPLATE.csv", [
        {"ProjectKey": r.get("ProjectKey", ""), "Decision": "", "TargetAssetUuid": "", "TargetContinuityId": "", "ReviewedBy": "", "ReviewedAt": "", "ReviewNotes": ""}
        for r in review_rows
    ], DECISION_FIELDS)
    write_json(out_dir / "PROJECT_CONTINUITY_RECONCILIATION.json", report)
    return 0 if report.get("Completed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
