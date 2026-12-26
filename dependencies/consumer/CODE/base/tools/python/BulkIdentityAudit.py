"""Offline helpers for STEP7 bulk identity audit orchestration.

This module never starts Siemens software. PowerShell performs filesystem discovery,
read-only COM catalog capture, and explicit per-project identity-only runs. This
module resolves exact project-path identities, validates committed identity snapshots,
and builds deterministic audit summaries.
"""
from __future__ import annotations

import argparse
import csv
import json
import ntpath
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from IdentitySnapshot import validate_snapshot

SUMMARY_FIELDS = (
    "BulkRunId ProjectKey ProjectPath ProjectName Resolution ResolutionReason Result "
    "IdentityOwners BlockInventoryOwners BlockBearingOwners Controllers Programs Blocks "
    "BlockInventoryComplete RequiredScopes NotRequiredScopes ScopeUnknown CleanupForced IdentityChildExitCode IdentitySuccessBoundary GenerateSourceCalls "
    "FullStep7Exports IdentityRunId FailureReason ProjectOutDir"
).split()


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def _read_csv(path: Path):
    with path.open("rb") as f:
        return list(csv.DictReader(_decode(f.read()).splitlines()))


def _write_csv(path: Path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fields})


def _load_json(path: Path):
    return json.loads(_decode(path.read_bytes()))


def _write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=True, indent=2), encoding="utf-8")


def norm_win(path: str) -> str:
    if not path:
        return ""
    return ntpath.normcase(ntpath.normpath(path.strip().strip('"')))


def catalog_matches(project_path: str, inventory):
    wanted = {norm_win(project_path), norm_win(ntpath.dirname(project_path))}
    return [entry for entry in inventory if norm_win(str(entry.get("LogPath", ""))) in wanted]


def resolve_row(row, catalog):
    out = dict(row)
    out.update(ProjectName="", CatalogIndex="", CatalogLogPath="", ResolutionReason="", Details="")
    if str(row.get("PathReadable", "")).lower() != "true":
        out["Resolution"] = "PATH_UNREADABLE"
        out["ResolutionReason"] = "DISCOVERED_FILE_NOT_READABLE"
        out["Details"] = row.get("PathError", "Project file was discovered but could not be read.")
        return out
    if catalog.get("ComAccess") != "OK":
        out["Resolution"] = "COM_UNAVAILABLE"
        out["ResolutionReason"] = "STEP7_COM_CATALOG_UNAVAILABLE"
        out["Details"] = str(catalog.get("Error", "STEP7 COM catalog unavailable."))
        return out
    matches = catalog_matches(row["ProjectPath"], catalog.get("Inventory", []))
    if len(matches) == 1:
        match = matches[0]
        out["Resolution"] = "VISIBLE"
        out["ResolutionReason"] = "EXACT_PATH_UNIQUE_IN_COM_CATALOG"
        out["ProjectName"] = str(match.get("Name", ""))
        out["CatalogIndex"] = str(match.get("Index", ""))
        out["CatalogLogPath"] = str(match.get("LogPath", ""))
        out["Details"] = "Exact project file/folder path matched one STEP7 COM project."
    elif len(matches) > 1:
        out["Resolution"] = "COM_PATH_AMBIGUOUS"
        out["ResolutionReason"] = "EXACT_PATH_MATCHED_MULTIPLE_COM_PROJECTS"
        out["Details"] = f"Exact path matched {len(matches)} COM projects; no project selected."
    elif catalog.get("InventoryComplete") is True:
        out["Resolution"] = "NOT_VISIBLE"
        out["ResolutionReason"] = "READABLE_NOT_IN_COMPLETE_COM_CATALOG"
        out["Details"] = (
            "Readable .s7p is absent from a complete current COM inventory. "
            "This is not evidence of project corruption; locale/openability remains UNKNOWN."
        )
    else:
        out["Resolution"] = "CATALOG_INCOMPLETE"
        out["ResolutionReason"] = "NO_MATCH_IN_INCOMPLETE_COM_CATALOG"
        out["Details"] = (
            "No exact path match, but COM inventory was incomplete; visibility cannot be decided safely."
        )
    return out


def resolve_projects(discovered_path: Path, catalog_path: Path, out_path: Path):
    discovered = _read_csv(discovered_path)
    catalog = _load_json(catalog_path)
    if len({r.get("ProjectKey", "") for r in discovered}) != len(discovered):
        raise ValueError("DUPLICATE_PROJECT_KEY")
    rows = [resolve_row(r, catalog) for r in discovered]
    fields = [
        "ProjectKey", "ProjectPath", "PathReadable", "PathError", "Resolution", "ProjectName",
        "CatalogIndex", "CatalogLogPath", "ResolutionReason", "Details",
    ]
    _write_csv(out_path, rows, fields)
    return rows


def inspect_identity(identity_out_dir: Path, project_key: str, project_path: str, project_name: str,
                     bulk_run_id: str, out_path: Path):
    root_marker = identity_out_dir / "STEP7_IDENTITY_COMPLETE.json"
    if not root_marker.is_file():
        raise ValueError("IDENTITY_ROOT_MARKER_MISSING")
    marker = _load_json(root_marker)
    identity_run_id = str(marker.get("RunId", ""))
    if not identity_run_id:
        raise ValueError("IDENTITY_RUN_ID_MISSING")
    run_dir = identity_out_dir / "run_artifacts" / identity_run_id
    validated = validate_snapshot(run_dir, identity_run_id, project_path)
    hierarchy = validated["hierarchy"]
    programs = validated["programs"]
    blocks = validated["blocks"]
    unknown = int(hierarchy.get("BlockInventoryUnknownPrograms", 0) or 0)
    required = int(hierarchy.get("BlockInventoryRequiredPrograms", 0) or 0)
    not_required = int(hierarchy.get("BlockInventoryNotRequiredPrograms", 0) or 0)
    complete = hierarchy.get("BlockInventoryComplete") is True
    if unknown:
        result = "SCOPE_UNKNOWN"
        reason = f"{unknown} program scope(s) remain UNKNOWN."
    elif not complete:
        result = "INVENTORY_INCOMPLETE"
        reason = "Required/unknown PLC block inventory is incomplete."
    else:
        result = "PASS"
        reason = ""
    identity_owners = {p.get("ControllerId", "") for p in programs if p.get("ControllerId")}
    block_bearing_owners = {b.get("ControllerId", "") for b in blocks if b.get("ControllerId")}
    block_inventory_owners = {
        p.get("ControllerId", "") for p in programs
        if p.get("ControllerId") and p.get("BlockInventoryScope") == "REQUIRED"
    } | block_bearing_owners
    obj = {
        "SchemaVersion": 1,
        "Mode": "STEP7_BULK_IDENTITY_AUDIT_PROJECT",
        "BulkRunId": bulk_run_id,
        "ProjectKey": project_key,
        "ProjectPath": project_path,
        "ProjectName": project_name,
        "Resolution": "VISIBLE",
        "ResolutionReason": "EXACT_PATH_UNIQUE_IN_COM_CATALOG",
        "Result": result,
        "IdentityOwners": len(identity_owners),
        "BlockInventoryOwners": len(block_inventory_owners),
        "BlockBearingOwners": len(block_bearing_owners),
        # Compatibility alias only: historically `Controllers` meant identity owners, not physical PLCs.
        "Controllers": len(identity_owners),
        "Programs": len(programs),
        "Blocks": len(blocks),
        "BlockInventoryComplete": complete,
        "RequiredScopes": required,
        "NotRequiredScopes": not_required,
        "ScopeUnknown": unknown,
        "CleanupForced": False,
        "IdentityChildExitCode": "",
        "IdentitySuccessBoundary": "",
        "GenerateSourceCalls": int(marker.get("GenerateSourceCalls", -1)),
        "FullStep7Exports": int(marker.get("FullStep7Exports", -1)),
        "IdentityRunId": identity_run_id,
        "FailureReason": reason,
        "ProjectOutDir": str(identity_out_dir),
    }
    _write_json(out_path, obj)
    return obj


def failure_result(bulk_run_id: str, row: dict, project_out_dir: str, result: str, reason: str):
    return {
        "SchemaVersion": 1,
        "Mode": "STEP7_BULK_IDENTITY_AUDIT_PROJECT",
        "BulkRunId": bulk_run_id,
        "ProjectKey": row.get("ProjectKey", ""),
        "ProjectPath": row.get("ProjectPath", ""),
        "ProjectName": row.get("ProjectName", ""),
        "Resolution": row.get("Resolution", ""),
        "ResolutionReason": row.get("ResolutionReason", ""),
        "Result": result,
        "IdentityOwners": 0,
        "BlockInventoryOwners": 0,
        "BlockBearingOwners": 0,
        "Controllers": 0,
        "Programs": 0,
        "Blocks": 0,
        "BlockInventoryComplete": False,
        "RequiredScopes": 0,
        "NotRequiredScopes": 0,
        "ScopeUnknown": 0,
        "CleanupForced": False,
        "IdentityChildExitCode": "",
        "IdentitySuccessBoundary": "",
        "GenerateSourceCalls": 0,
        "FullStep7Exports": 0,
        "IdentityRunId": "",
        "FailureReason": reason,
        "ProjectOutDir": project_out_dir,
    }


def summarize(run_dir: Path, resolved_path: Path, bulk_run_id: str, projects_root: str,
              out_csv: Path, out_json: Path):
    resolved = _read_csv(resolved_path)
    results = []
    for row in resolved:
        p = run_dir / "projects" / row["ProjectKey"] / "BULK_PROJECT_RESULT.json"
        if p.is_file():
            obj = _load_json(p)
        else:
            obj = failure_result(
                bulk_run_id, row, str(p.parent), "RESULT_MISSING",
                "No per-project result was committed; bulk audit is incomplete for this target.",
            )
        results.append(obj)
    if len(results) != len(resolved):
        raise ValueError("SUMMARY_PROJECT_COUNT_MISMATCH")
    if len({r.get("ProjectKey", "") for r in results}) != len(results):
        raise ValueError("SUMMARY_DUPLICATE_PROJECT_KEY")
    _write_csv(out_csv, results, SUMMARY_FIELDS)
    counts = Counter(str(r.get("Result", "UNKNOWN")) for r in results)
    summary = {
        "SchemaVersion": 1,
        "Mode": "STEP7_BULK_IDENTITY_AUDIT",
        "BulkRunId": bulk_run_id,
        "ProjectsRoot": projects_root,
        "GeneratedAt": datetime.now(timezone.utc).isoformat(),
        "Projects": len(results),
        "Pass": counts.get("PASS", 0),
        "NonPass": len(results) - counts.get("PASS", 0),
        "ResultCounts": dict(sorted(counts.items())),
        "IdentityOwnersTotal": sum(int(r.get("IdentityOwners", r.get("Controllers", 0)) or 0) for r in results),
        "BlockInventoryOwnersTotal": sum(int(r.get("BlockInventoryOwners", 0) or 0) for r in results),
        "BlockBearingOwnersTotal": sum(int(r.get("BlockBearingOwners", 0) or 0) for r in results),
        "ProgramsTotal": sum(int(r.get("Programs", 0) or 0) for r in results),
        "BlocksTotal": sum(int(r.get("Blocks", 0) or 0) for r in results),
        "ScopeUnknownTotal": sum(int(r.get("ScopeUnknown", 0) or 0) for r in results),
        "GenerateSourceCalls": sum(int(r.get("GenerateSourceCalls", 0) or 0) for r in results),
        "FullStep7Exports": sum(int(r.get("FullStep7Exports", 0) or 0) for r in results),
        "Results": results,
    }
    _write_json(out_json, summary)
    return summary


def _main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve")
    r.add_argument("--discovered", required=True, type=Path)
    r.add_argument("--catalog", required=True, type=Path)
    r.add_argument("--out", required=True, type=Path)
    i = sub.add_parser("inspect")
    i.add_argument("--identity-out-dir", required=True, type=Path)
    i.add_argument("--project-key", required=True)
    i.add_argument("--project-path", required=True)
    i.add_argument("--project-name", required=True)
    i.add_argument("--bulk-run-id", required=True)
    i.add_argument("--out", required=True, type=Path)
    s = sub.add_parser("summarize")
    s.add_argument("--run-dir", required=True, type=Path)
    s.add_argument("--resolved", required=True, type=Path)
    s.add_argument("--bulk-run-id", required=True)
    s.add_argument("--projects-root", required=True)
    s.add_argument("--out-csv", required=True, type=Path)
    s.add_argument("--out-json", required=True, type=Path)
    a = p.parse_args()
    if a.cmd == "resolve":
        rows = resolve_projects(a.discovered, a.catalog, a.out)
        print(json.dumps({"resolved": len(rows)}, ensure_ascii=True))
    elif a.cmd == "inspect":
        obj = inspect_identity(a.identity_out_dir, a.project_key, a.project_path, a.project_name,
                               a.bulk_run_id, a.out)
        print(json.dumps(obj, ensure_ascii=True))
    else:
        obj = summarize(a.run_dir, a.resolved, a.bulk_run_id, a.projects_root, a.out_csv, a.out_json)
        print(json.dumps({k: obj[k] for k in ("BulkRunId", "Projects", "Pass", "NonPass", "ResultCounts",
                                               "GenerateSourceCalls", "FullStep7Exports")}, ensure_ascii=True))


if __name__ == "__main__":
    _main()
