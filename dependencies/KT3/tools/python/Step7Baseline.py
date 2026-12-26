"""Freeze a completed STEP7 bulk-identity run into a provenance-bound baseline.

The classifier is deliberately conservative. It never opens Siemens software and never
uses machine-specific names/counts. NOT_VISIBLE projects are preserved and classified
from filesystem/path/content/name evidence only; uncertain cases remain
UNRESOLVED_NOT_VISIBLE rather than being guessed away.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import ntpath
import os
import re
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

HISTORICAL_SEGMENTS = {
    "previous", "previos", "prev", "old", "older", "archive", "archived",
    "backup", "backups", "history", "historical", "reserve", "reserved",
    "архив", "старое", "старые", "резерв", "резервная", "резервные",
}

CLASS_FIELDS = [
    "ProjectKey", "ProjectPath", "OriginalResolution", "Classification", "Confidence",
    "CanonicalProjectKey", "CanonicalProjectPath", "HostProjectKey", "HostProjectPath",
    "FileSha256", "FileSize", "HistoricalPathMarker", "ExactDuplicateOfVisible",
    "NameAffinityScore", "NameAffinityBasis", "EvidenceCodes", "Reason",
]


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def _load_json(path: Path):
    return json.loads(_decode(path.read_bytes()))


def _write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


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


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical_json_hash(obj) -> str:
    data = json.dumps(obj, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _windowsish(path: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", path or "")) or "\\" in (path or "")


def _norm(path: str) -> str:
    if _windowsish(path):
        return ntpath.normcase(ntpath.normpath(path.strip().strip('"')))
    p = os.path.normpath(path.strip().strip('"'))
    return p.lower() if os.name == "nt" else p


def _dirname(path: str) -> str:
    return ntpath.dirname(path) if _windowsish(path) else os.path.dirname(path)


def _basename(path: str) -> str:
    return ntpath.basename(path) if _windowsish(path) else os.path.basename(path)


def _stem(path: str) -> str:
    base = _basename(path)
    return os.path.splitext(base)[0]


def _is_descendant(child: str, parent: str) -> bool:
    c = _norm(child)
    p = _norm(parent)
    sep = "\\" if _windowsish(child) or _windowsish(parent) else os.sep
    if c == p:
        return False
    return c.startswith(p.rstrip("\\/") + sep)


def _relative_parts(child: str, parent: str):
    if _windowsish(child) or _windowsish(parent):
        try:
            rel = ntpath.relpath(child, parent)
        except ValueError:
            return []
        return [x for x in re.split(r"[\\/]+", rel) if x and x not in (".", "..")]
    try:
        rel = os.path.relpath(child, parent)
    except ValueError:
        return []
    return [x for x in rel.split(os.sep) if x and x not in (".", "..")]


def _norm_name(text: str) -> str:
    return "".join(ch.lower() for ch in (text or "") if ch.isalnum())


def _name_affinity(target_path: str, candidate: dict):
    target = _norm_name(_stem(target_path))
    if len(target) < 4:
        return 0.0, ""
    labels = [
        ("FILE_STEM", _norm_name(_stem(str(candidate.get("ProjectPath", ""))))),
        ("COM_PROJECT_NAME", _norm_name(str(candidate.get("ProjectName", "")))),
    ]
    best = (0.0, "")
    for basis, label in labels:
        if not label:
            continue
        if target == label:
            score = 1.0
        elif len(target) >= 6 and (label.startswith(target) or target.startswith(label)):
            score = 0.98
        else:
            score = SequenceMatcher(None, target, label).ratio()
        if score > best[0]:
            best = (score, basis)
    return best


def _stat_and_hash(raw_path: str):
    p = Path(raw_path)
    if not p.is_file():
        return {"exists": False, "size": "", "sha256": "", "error": "FILE_MISSING_AT_CLASSIFICATION"}
    try:
        return {"exists": True, "size": p.stat().st_size, "sha256": _sha256_file(p), "error": ""}
    except Exception as exc:
        return {"exists": True, "size": "", "sha256": "", "error": f"FILE_READ_FAILED: {exc}"}


def _historical_marker(target_path: str, host_parent: str):
    for segment in _relative_parts(_dirname(target_path), host_parent):
        normalized = _norm_name(segment)
        if normalized in {_norm_name(x) for x in HISTORICAL_SEGMENTS}:
            return segment
    return ""


def classify_not_visible(resolved_rows):
    visible = [r for r in resolved_rows if r.get("Resolution") == "VISIBLE"]
    invisible = [r for r in resolved_rows if r.get("Resolution") == "NOT_VISIBLE"]

    visible_meta = []
    for r in visible:
        meta = dict(r)
        meta["_file"] = _stat_and_hash(str(r.get("ProjectPath", "")))
        meta["_parent"] = _dirname(str(r.get("ProjectPath", "")))
        visible_meta.append(meta)

    out = []
    for row in invisible:
        target_path = str(row.get("ProjectPath", ""))
        target_file = _stat_and_hash(target_path)
        evidence = []
        host_candidates = [v for v in visible_meta if _is_descendant(target_path, v["_parent"])]
        host_candidates.sort(key=lambda v: len(_norm(v["_parent"])), reverse=True)
        host = host_candidates[0] if host_candidates else None
        if host:
            evidence.append("DESCENDANT_OF_VISIBLE_PROJECT_CONTAINER")

        hist_marker = _historical_marker(target_path, host["_parent"]) if host else ""
        if hist_marker:
            evidence.append("HISTORICAL_PATH_SEGMENT")

        duplicates = []
        if target_file["sha256"]:
            duplicates = [v for v in visible_meta if v["_file"].get("sha256") == target_file["sha256"]]
        if len(duplicates) == 1:
            evidence.append("EXACT_S7P_SHA256_MATCH")

        affinity = []
        for v in visible_meta:
            score, basis = _name_affinity(target_path, v)
            affinity.append((score, basis, v))
        affinity.sort(key=lambda x: x[0], reverse=True)
        best_score, best_basis, best = affinity[0] if affinity else (0.0, "", None)
        second_score = affinity[1][0] if len(affinity) > 1 else 0.0
        unique_name_match = bool(best and best_score >= 0.96 and (best_score - second_score) >= 0.02)
        if unique_name_match:
            evidence.append("UNIQUE_STRONG_NAME_AFFINITY")

        classification = "UNRESOLVED_NOT_VISIBLE"
        confidence = "UNKNOWN"
        canonical = None
        reason = "No evidence rule is strong enough to classify this readable project copy safely."

        if len(duplicates) == 1:
            classification = "DUPLICATE_COPY"
            confidence = "STRONG"
            canonical = duplicates[0]
            reason = (
                "The discovered .s7p descriptor bytes exactly match one COM-visible project (SHA-256). "
                "This classifies the descriptor copy; it does not claim that every sibling project file is byte-identical."
            )
        elif hist_marker and host:
            classification = "HISTORICAL_COPY"
            confidence = "STRONG"
            canonical = best if unique_name_match else host
            if canonical is not host:
                evidence.append("HISTORICAL_COPY_RELATED_TO_OTHER_VISIBLE_PROJECT")
            reason = (
                "The project is nested below a current COM-visible project container through an explicit "
                "historical/archive path segment. This is strong path-lineage evidence, not byte identity."
            )
        elif host and unique_name_match and _norm(best.get("ProjectKey", "")) != _norm(host.get("ProjectKey", "")):
            classification = "NESTED_COPY"
            confidence = "STRONG"
            canonical = best
            evidence.append("NESTED_HOST_DIFFERS_FROM_NAME_RELATED_VISIBLE_PROJECT")
            reason = (
                "The project is nested inside one current project container, while its project code has a unique "
                "strong affinity to a different COM-visible project. It is preserved as a nested copy."
            )

        if not target_file["exists"]:
            evidence.append("SOURCE_FILE_MISSING_DURING_CLASSIFICATION")
            if classification == "DUPLICATE_COPY":
                classification, confidence, canonical = "UNRESOLVED_NOT_VISIBLE", "UNKNOWN", None
                reason = "The discovered .s7p no longer exists, so duplicate content evidence cannot be revalidated."
        elif target_file["error"]:
            evidence.append("SOURCE_FILE_HASH_UNAVAILABLE")

        record = {
            "ProjectKey": row.get("ProjectKey", ""),
            "ProjectPath": target_path,
            "OriginalResolution": row.get("Resolution", ""),
            "Classification": classification,
            "Confidence": confidence,
            "CanonicalProjectKey": canonical.get("ProjectKey", "") if canonical else "",
            "CanonicalProjectPath": canonical.get("ProjectPath", "") if canonical else "",
            "HostProjectKey": host.get("ProjectKey", "") if host else "",
            "HostProjectPath": host.get("ProjectPath", "") if host else "",
            "FileSha256": target_file.get("sha256", ""),
            "FileSize": target_file.get("size", ""),
            "HistoricalPathMarker": hist_marker,
            "ExactDuplicateOfVisible": "True" if len(duplicates) == 1 else "False",
            "NameAffinityScore": f"{best_score:.6f}",
            "NameAffinityBasis": best_basis,
            "EvidenceCodes": ";".join(evidence),
            "Reason": reason,
            "Evidence": {
                "TargetFile": target_file,
                "HostCandidates": [
                    {"ProjectKey": v.get("ProjectKey", ""), "ProjectPath": v.get("ProjectPath", "")}
                    for v in host_candidates
                ],
                "NameAffinityBest": {
                    "Score": best_score,
                    "Basis": best_basis,
                    "ProjectKey": best.get("ProjectKey", "") if best else "",
                    "ProjectPath": best.get("ProjectPath", "") if best else "",
                    "ProjectName": best.get("ProjectName", "") if best else "",
                    "SecondBestScore": second_score,
                },
                "ExactDuplicateCandidates": [
                    {"ProjectKey": v.get("ProjectKey", ""), "ProjectPath": v.get("ProjectPath", "")}
                    for v in duplicates
                ],
            },
        }
        out.append(record)
    return out


def _validate_completion_hashes(run_dir: Path, completion: dict):
    expected = completion.get("InputHashes") or {}
    checked = {}
    for name, wanted in sorted(expected.items()):
        p = run_dir / name
        if not p.is_file():
            raise ValueError(f"BASELINE_INPUT_MISSING: {name}")
        actual = _sha256_file(p)
        if actual.lower() != str(wanted).lower():
            raise ValueError(f"BASELINE_INPUT_HASH_MISMATCH: {name}")
        checked[name] = actual
    return checked


def freeze_baseline(run_dir: Path, out_dir: Optional[Path] = None):
    run_dir = run_dir.resolve()
    out_dir = (out_dir or run_dir).resolve()
    completion_path = run_dir / "BULK_IDENTITY_COMPLETE.json"
    summary_path = run_dir / "BULK_IDENTITY_AUDIT.json"
    resolved_path = run_dir / "PROJECTS_RESOLVED.csv"
    if not completion_path.is_file():
        raise ValueError("BULK_IDENTITY_COMPLETE_MISSING")
    if not summary_path.is_file() or not resolved_path.is_file():
        raise ValueError("BULK_BASELINE_INPUTS_MISSING")

    completion = _load_json(completion_path)
    summary = _load_json(summary_path)
    if completion.get("Completed") is not True or completion.get("Status") != "DONE_STEP7_BULK_IDENTITY_AUDIT":
        raise ValueError("BULK_RUN_NOT_COMPLETED")
    bulk_run_id = str(completion.get("BulkRunId", ""))
    if not bulk_run_id or str(summary.get("BulkRunId", "")) != bulk_run_id:
        raise ValueError("BULK_RUN_ID_MISMATCH")
    checked_hashes = _validate_completion_hashes(run_dir, completion)

    resolved = _read_csv(resolved_path)
    results = list(summary.get("Results") or [])
    if len(resolved) != len(results):
        raise ValueError("BASELINE_PROJECT_COUNT_MISMATCH")
    projects_discovered = int(completion.get("ProjectsDiscovered", len(resolved)) or 0)
    projects_selected = int(completion.get("ProjectsSelected", len(resolved)) or 0)
    if projects_selected != len(resolved):
        raise ValueError("BASELINE_SELECTED_COUNT_MISMATCH")
    result_by_key = {str(r.get("ProjectKey", "")): r for r in results}
    if len(result_by_key) != len(results):
        raise ValueError("BASELINE_DUPLICATE_PROJECT_KEY")

    visible = [r for r in resolved if r.get("Resolution") == "VISIBLE"]
    not_visible = [r for r in resolved if r.get("Resolution") == "NOT_VISIBLE"]
    unexpected_resolution = [r for r in resolved if r.get("Resolution") not in ("VISIBLE", "NOT_VISIBLE")]
    visible_nonpass = []
    for row in visible:
        result = result_by_key.get(str(row.get("ProjectKey", "")))
        if not result or result.get("Result") != "PASS":
            visible_nonpass.append(row.get("ProjectKey", ""))

    blockers = []
    if completion.get("DiscoveryComplete") is not True or int(completion.get("DiscoveryErrors", 0) or 0) != 0:
        blockers.append("DISCOVERY_NOT_COMPLETE")
    if projects_selected != projects_discovered:
        blockers.append("PARTIAL_PROJECT_SELECTION")
    if visible_nonpass:
        blockers.append("VISIBLE_PROJECT_NONPASS")
    if unexpected_resolution:
        blockers.append("UNEXPECTED_RESOLUTION_CLASS")
    if int(summary.get("ScopeUnknownTotal", 0) or 0) != 0:
        blockers.append("SCOPE_UNKNOWN_NONZERO")
    if int(summary.get("GenerateSourceCalls", 0) or 0) != 0 or int(summary.get("FullStep7Exports", 0) or 0) != 0:
        blockers.append("ZERO_EXPORT_INVARIANT_BROKEN")

    classifications = classify_not_visible(resolved)
    unavailable_not_visible = [
        x for x in classifications
        if not x.get("Evidence", {}).get("TargetFile", {}).get("exists")
        or x.get("Evidence", {}).get("TargetFile", {}).get("error")
    ]
    if unavailable_not_visible:
        blockers.append("NOT_VISIBLE_SOURCE_UNAVAILABLE")
    class_counts = Counter(x["Classification"] for x in classifications)
    class_csv = out_dir / "NOT_VISIBLE_CLASSIFICATION.csv"
    class_json = out_dir / "NOT_VISIBLE_CLASSIFICATION.json"
    _write_csv(class_csv, classifications, CLASS_FIELDS)
    _write_json(class_json, {
        "SchemaVersion": 1,
        "Mode": "STEP7_NOT_VISIBLE_CLASSIFICATION",
        "SourceBulkRunId": bulk_run_id,
        "GeneratedAt": datetime.now(timezone.utc).isoformat(),
        "Projects": classifications,
        "ClassificationCounts": dict(sorted(class_counts.items())),
        "Policy": {
            "NoMachineSpecificNamesOrCounts": True,
            "ExactDuplicateRequiresSha256": True,
            "HistoricalCopyUsesPathLineageEvidence": True,
            "NestedCopyRequiresDifferentHostAndUniqueStrongNameAffinity": True,
            "UncertainCasesRemainUnresolved": True,
        },
    })

    acceptance = {
        "BulkCompletionValidated": True,
        "BulkInputHashesValidated": True,
        "DiscoveryComplete": not any(x == "DISCOVERY_NOT_COMPLETE" for x in blockers),
        "FullSelection": projects_selected == projects_discovered,
        "VisibleProjectsAllPass": not visible_nonpass,
        "ScopeUnknownZero": int(summary.get("ScopeUnknownTotal", 0) or 0) == 0,
        "ZeroExportInvariant": int(summary.get("GenerateSourceCalls", 0) or 0) == 0 and int(summary.get("FullStep7Exports", 0) or 0) == 0,
        "NoUnexpectedResolutionClass": not unexpected_resolution,
        "NotVisibleAllExplicitlyClassified": len(classifications) == len(not_visible),
        "NotVisibleSourcesAvailable": not unavailable_not_visible,
    }
    frozen = not blockers and acceptance["NotVisibleAllExplicitlyClassified"]
    unresolved = class_counts.get("UNRESOLVED_NOT_VISIBLE", 0)
    status = "FROZEN_WITH_UNRESOLVED_NOT_VISIBLE" if frozen and unresolved else ("FROZEN" if frozen else "BLOCKED")

    baseline_core = {
        "SchemaVersion": 1,
        "Mode": "STEP7_IDENTITY_BASELINE",
        "Status": status,
        "Completed": frozen,
        "SourceBulkRunId": bulk_run_id,
        "ProjectsRoot": completion.get("ProjectsRoot", summary.get("ProjectsRoot", "")),
        "ProjectsDiscovered": projects_discovered,
        "ProjectsSelected": projects_selected,
        "CurrentComVisibleComplete": len(visible) - len(visible_nonpass),
        "NotVisibleDiscovered": len(not_visible),
        "NotVisibleClassificationCounts": dict(sorted(class_counts.items())),
        "UnresolvedNotVisible": unresolved,
        "IdentityOwnersTotal": int(summary.get("IdentityOwnersTotal", 0) or 0),
        "BlockInventoryOwnersTotal": int(summary.get("BlockInventoryOwnersTotal", 0) or 0),
        "BlockBearingOwnersTotal": int(summary.get("BlockBearingOwnersTotal", 0) or 0),
        "ProgramsTotal": int(summary.get("ProgramsTotal", 0) or 0),
        "BlocksTotal": int(summary.get("BlocksTotal", 0) or 0),
        "ScopeUnknownTotal": int(summary.get("ScopeUnknownTotal", 0) or 0),
        "GenerateSourceCalls": int(summary.get("GenerateSourceCalls", 0) or 0),
        "FullStep7Exports": int(summary.get("FullStep7Exports", 0) or 0),
        "Acceptance": acceptance,
        "Blockers": blockers,
        "BulkCompletionSha256": _sha256_file(completion_path),
        "SourceInputHashes": checked_hashes,
        "ClassificationArtifacts": {
            "Csv": class_csv.name,
            "CsvSha256": _sha256_file(class_csv),
            "Json": class_json.name,
            "JsonSha256": _sha256_file(class_json),
        },
    }
    baseline_core["BaselineDigest"] = _canonical_json_hash(baseline_core)
    baseline = dict(baseline_core)
    baseline["GeneratedAt"] = datetime.now(timezone.utc).isoformat()

    baseline_path = out_dir / "STEP7_BASELINE.json"
    _write_json(baseline_path, baseline)
    if frozen:
        marker = {
            "SchemaVersion": 1,
            "Mode": "STEP7_IDENTITY_BASELINE",
            "Status": "DONE_STEP7_BASELINE_FREEZE",
            "Completed": True,
            "SourceBulkRunId": bulk_run_id,
            "BaselineDigest": baseline_core["BaselineDigest"],
            "BaselineFile": baseline_path.name,
            "BaselineSha256": _sha256_file(baseline_path),
            "ClassificationCsvSha256": _sha256_file(class_csv),
            "ClassificationJsonSha256": _sha256_file(class_json),
            "UnresolvedNotVisible": unresolved,
            "GeneratedAt": datetime.now(timezone.utc).isoformat(),
        }
        _write_json(out_dir / "STEP7_BASELINE_COMPLETE.json", marker)
        blocked = out_dir / "STEP7_BASELINE_BLOCKED.json"
        if blocked.exists():
            blocked.unlink()
    else:
        _write_json(out_dir / "STEP7_BASELINE_BLOCKED.json", baseline)
        complete = out_dir / "STEP7_BASELINE_COMPLETE.json"
        if complete.exists():
            complete.unlink()

    return baseline


def _main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-dir", required=True, type=Path)
    p.add_argument("--out-dir", type=Path)
    a = p.parse_args()
    obj = freeze_baseline(a.run_dir, a.out_dir)
    print(json.dumps({
        "Status": obj["Status"],
        "Completed": obj["Completed"],
        "SourceBulkRunId": obj["SourceBulkRunId"],
        "CurrentComVisibleComplete": obj["CurrentComVisibleComplete"],
        "NotVisibleDiscovered": obj["NotVisibleDiscovered"],
        "NotVisibleClassificationCounts": obj["NotVisibleClassificationCounts"],
        "UnresolvedNotVisible": obj["UnresolvedNotVisible"],
        "ProgramsTotal": obj["ProgramsTotal"],
        "BlocksTotal": obj["BlocksTotal"],
        "BaselineDigest": obj["BaselineDigest"],
        "Blockers": obj["Blockers"],
    }, ensure_ascii=True))
    raise SystemExit(0 if obj["Completed"] else 2)


if __name__ == "__main__":
    _main()
