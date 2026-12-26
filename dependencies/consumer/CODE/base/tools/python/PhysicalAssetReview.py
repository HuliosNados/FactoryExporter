#!/usr/bin/env python3
"""Review-pack and reviewed registry materialization for physical assets.

This stage never promotes discovery/path heuristics by itself.  It creates stable
proposal UUIDs bound to a specific KT3 dry-run and can materialize reviewed
registry/binding outputs only from explicit review decisions.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

PROPOSAL_NAMESPACE = uuid.UUID("5cd6553f-0825-5f2c-8a3d-b93b918e6c0b")

REVIEW_QUEUE_FIELDS = [
    "CandidateAssetKey", "ProposedAssetUuid", "ReviewClass", "RecommendedAction",
    "CandidateStatus", "Shop", "DisplayName", "PhysicalAnchor", "AnchorBasis",
    "SourcePackage", "ProjectCount", "ActiveProjectCount", "ArchiveProjectCount",
    "ProjectTypes", "Roles", "EvidenceCodes", "ReviewReason", "LineageGroupId",
    "Decision", "TargetAssetUuid", "ReviewedBy", "ReviewedAt", "ReviewNotes",
]
DECISION_FIELDS = [
    "CandidateAssetKey", "ProposedAssetUuid", "Decision", "TargetAssetUuid",
    "ReviewedBy", "ReviewedAt", "ReviewNotes",
]
REGISTRY_FIELDS = [
    "AssetUuid", "Status", "Plant", "Shop", "Line", "DisplayName",
    "LegacyAssetId", "Aliases", "CreatedUtc", "EvidenceBasis", "Notes",
]
BINDING_FIELDS = [
    "ProjectKey", "ProjectType", "ProjectPath", "AssetUuid", "BindingStatus",
    "EvidenceCodes", "EvidenceBasis", "ReviewedBy", "ReviewedAt", "Notes",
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
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def digest_rows(rows: Iterable[dict], fields: List[str]) -> str:
    h = hashlib.sha256()
    for row in rows:
        line = "\x1f".join(str(row.get(k, "")) for k in fields) + "\n"
        h.update(line.encode("utf-8"))
    return h.hexdigest()


def proposed_uuid(candidate_key: str) -> str:
    if not candidate_key:
        raise ValueError("candidate key is required")
    return str(uuid.uuid5(PROPOSAL_NAMESPACE, candidate_key.strip().casefold()))


def _lineage_group_id(shop: str, anchor: str) -> str:
    material = f"{(shop or '').strip().casefold()}|{(anchor or '').strip().casefold()}"
    return "line_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def _review_class(row: dict) -> Tuple[str, str, str]:
    status = (row.get("CandidateStatus") or "").strip().upper()
    ev = {x for x in (row.get("EvidenceCodes") or "").split(";") if x}
    if "SAME_SHOP_PHYSICAL_ANCHOR_MULTIPLE_CONTAINERS" in ev:
        return "LINEAGE_REVIEW", "MERGE_OR_KEEP_SEPARATE", _lineage_group_id(row.get("Shop", ""), row.get("PhysicalAnchor", ""))
    if status == "CANDIDATE_STRONG":
        return "STRONG_NEW_ASSET", "CREATE_AFTER_REVIEW", ""
    if status == "CANDIDATE_STRUCTURAL":
        return "STRUCTURAL_NEW_ASSET", "CREATE_AFTER_REVIEW", ""
    return "UNRESOLVED_REVIEW", "IDENTIFY_OR_DEFER", ""


def build_review_pack(candidates: List[dict], project_bindings: List[dict], collisions: List[dict]) -> Tuple[List[dict], List[dict], List[dict], List[dict], List[dict], dict]:
    by_candidate: Dict[str, List[dict]] = defaultdict(list)
    for b in project_bindings:
        by_candidate[(b.get("CandidateAssetKey") or "").strip()].append(b)

    queue: List[dict] = []
    proposed_registry: List[dict] = []
    proposed_bindings: List[dict] = []
    unresolved: List[dict] = []
    lineage_groups: Dict[str, dict] = {}

    for c in sorted(candidates, key=lambda r: (r.get("Shop", ""), r.get("PhysicalAnchor", ""), r.get("SourcePackage", ""), r.get("CandidateAssetKey", ""))):
        key = (c.get("CandidateAssetKey") or "").strip()
        if not key:
            raise ValueError("candidate row missing CandidateAssetKey")
        puid = proposed_uuid(key)
        review_class, action, lineage = _review_class(c)
        q = {
            **c,
            "ProposedAssetUuid": puid,
            "ReviewClass": review_class,
            "RecommendedAction": action,
            "LineageGroupId": lineage,
            "Decision": "",
            "TargetAssetUuid": "",
            "ReviewedBy": "",
            "ReviewedAt": "",
            "ReviewNotes": "",
        }
        queue.append(q)

        status = "REVIEW_REQUIRED" if review_class in {"LINEAGE_REVIEW", "UNRESOLVED_REVIEW"} else "CANDIDATE"
        proposed_registry.append({
            "AssetUuid": puid,
            "Status": status,
            "Plant": c.get("Plant", ""),
            "Shop": c.get("Shop", ""),
            "Line": c.get("Line", ""),
            "DisplayName": c.get("DisplayName", ""),
            "LegacyAssetId": c.get("LegacyAssetId", ""),
            "Aliases": c.get("LegacyAssetIds", ""),
            "CreatedUtc": "",
            "EvidenceBasis": f"PROPOSAL_ONLY:{review_class};CANDIDATE:{key}",
            "Notes": "Not authoritative until explicit review decision is materialized.",
        })

        if review_class == "UNRESOLVED_REVIEW":
            unresolved.append(q)
        if lineage:
            g = lineage_groups.setdefault(lineage, {
                "LineageGroupId": lineage,
                "Shop": c.get("Shop", ""),
                "PhysicalAnchor": c.get("PhysicalAnchor", ""),
                "CandidateCount": 0,
                "CandidateAssetKeys": [],
                "ProposedAssetUuids": [],
                "SourcePackages": [],
                "ProjectCount": 0,
                "ProjectTypes": set(),
                "RecommendedAction": "MERGE_OR_KEEP_SEPARATE",
                "Decision": "",
                "TargetAssetUuid": "",
                "ReviewedBy": "",
                "ReviewedAt": "",
                "ReviewNotes": "",
            })
            g["CandidateCount"] += 1
            g["CandidateAssetKeys"].append(key)
            g["ProposedAssetUuids"].append(puid)
            g["SourcePackages"].append(c.get("SourcePackage", ""))
            try:
                g["ProjectCount"] += int(c.get("ProjectCount") or 0)
            except ValueError:
                pass
            for t in (c.get("ProjectTypes") or "").split(";"):
                if t:
                    g["ProjectTypes"].add(t)

        for b in by_candidate.get(key, []):
            proposed_bindings.append({
                "ProjectKey": b.get("ProjectKey", ""),
                "ProjectType": b.get("ProjectType", ""),
                "ProjectPath": b.get("ProjectPath", ""),
                "AssetUuid": puid,
                "BindingStatus": "CANDIDATE",
                "EvidenceCodes": f"PHYSICAL_REVIEW_PROPOSAL;{review_class}",
                "EvidenceBasis": f"CANDIDATE:{key}",
                "ReviewedBy": "",
                "ReviewedAt": "",
                "Notes": "Not authoritative until explicit review decision is materialized.",
                "CandidateAssetKey": key,
                "ReviewClass": review_class,
            })

    lineage_rows = []
    for gid, g in sorted(lineage_groups.items()):
        lineage_rows.append({
            **g,
            "CandidateAssetKeys": ";".join(sorted(g["CandidateAssetKeys"])),
            "ProposedAssetUuids": ";".join(sorted(g["ProposedAssetUuids"])),
            "SourcePackages": ";".join(sorted(set(g["SourcePackages"]))),
            "ProjectTypes": ";".join(sorted(g["ProjectTypes"])),
        })

    counts = defaultdict(int)
    for q in queue:
        counts[q["ReviewClass"]] += 1
    summary = {
        "Mode": "PHYSICAL_ASSET_REVIEW_PACK",
        "SchemaVersion": 1,
        "Candidates": len(queue),
        "Projects": len(project_bindings),
        "ReviewClassCounts": dict(sorted(counts.items())),
        "LineageGroups": len(lineage_rows),
        "UnresolvedCandidates": len(unresolved),
        "ProposedRegistryRows": len(proposed_registry),
        "ProposedBindingRows": len(proposed_bindings),
        "AuthoritativeAssetsCreated": 0,
        "AuthoritativeBindingsCreated": 0,
        "Policy": {
            "ProposalUuidIsNotAuthority": True,
            "DiscoveryAndPathEvidenceNeverAutoPromote": True,
            "ExplicitReviewRequiredForCreateOrMerge": True,
            "ReviewApplyNeverMutatesInputRegistryOrBindings": True,
        },
    }
    return queue, proposed_registry, proposed_bindings, lineage_rows, unresolved, summary


def _registry_index(rows: List[dict]) -> Dict[str, dict]:
    return {(r.get("AssetUuid") or "").strip().casefold(): r for r in rows if (r.get("AssetUuid") or "").strip()}


def materialize_review(queue: List[dict], project_binding_review: List[dict], decisions: List[dict], existing_registry: List[dict] | None = None, existing_bindings: List[dict] | None = None, review_pack_digest: str = "") -> Tuple[List[dict], List[dict], dict]:
    existing_registry = [dict(x) for x in (existing_registry or [])]
    existing_bindings = [dict(x) for x in (existing_bindings or [])]
    q_by_key = {(q.get("CandidateAssetKey") or "").strip(): q for q in queue}
    projects_by_candidate: Dict[str, List[dict]] = defaultdict(list)
    for b in project_binding_review:
        projects_by_candidate[(b.get("CandidateAssetKey") or "").strip()].append(b)

    errors: List[str] = []
    d_by_key: Dict[str, dict] = {}
    for i, d in enumerate(decisions, start=2):
        key = (d.get("CandidateAssetKey") or "").strip()
        if not key:
            errors.append(f"DECISION_ROW_{i}_MISSING_CANDIDATE_KEY")
            continue
        if key in d_by_key:
            errors.append(f"DUPLICATE_DECISION:{key}")
            continue
        if key not in q_by_key:
            errors.append(f"UNKNOWN_CANDIDATE_DECISION:{key}")
            continue
        expected = q_by_key[key].get("ProposedAssetUuid", "")
        supplied = (d.get("ProposedAssetUuid") or "").strip()
        if supplied.casefold() != expected.casefold():
            errors.append(f"PROPOSED_UUID_MISMATCH:{key}")
        decision = (d.get("Decision") or "DEFER").strip().upper()
        if decision not in {"CREATE", "KEEP_SEPARATE", "MERGE", "DEFER"}:
            errors.append(f"INVALID_DECISION:{key}:{decision}")
        if decision in {"CREATE", "KEEP_SEPARATE", "MERGE"}:
            if not (d.get("ReviewedBy") or "").strip():
                errors.append(f"REVIEWED_BY_REQUIRED:{key}")
            if not (d.get("ReviewedAt") or "").strip():
                errors.append(f"REVIEWED_AT_REQUIRED:{key}")
        if decision == "MERGE" and not (d.get("TargetAssetUuid") or "").strip():
            errors.append(f"MERGE_TARGET_REQUIRED:{key}")
        d_by_key[key] = d

    create_uuids = {
        q_by_key[k]["ProposedAssetUuid"].casefold()
        for k, d in d_by_key.items()
        if (d.get("Decision") or "DEFER").strip().upper() in {"CREATE", "KEEP_SEPARATE"}
    }
    existing_assets = _registry_index(existing_registry)
    allowed_targets = set(existing_assets) | create_uuids
    for key, d in d_by_key.items():
        if (d.get("Decision") or "DEFER").strip().upper() == "MERGE":
            target = (d.get("TargetAssetUuid") or "").strip().casefold()
            try:
                uuid.UUID(target)
            except Exception:
                errors.append(f"INVALID_MERGE_TARGET_UUID:{key}:{target}")
                continue
            if target not in allowed_targets:
                errors.append(f"UNKNOWN_MERGE_TARGET:{key}:{target}")

    existing_project_assets: Dict[str, set] = defaultdict(set)
    for b in existing_bindings:
        status = (b.get("BindingStatus") or "").strip().upper()
        if status in {"PROVEN", "REVIEWED"}:
            pk = (b.get("ProjectKey") or "").strip()
            au = (b.get("AssetUuid") or "").strip().casefold()
            if pk and au:
                existing_project_assets[pk].add(au)
    for pk, assets in existing_project_assets.items():
        if len(assets) > 1:
            errors.append(f"EXISTING_PROJECT_MULTI_BOUND:{pk}")

    if errors:
        return existing_registry, existing_bindings, {
            "Mode": "PHYSICAL_ASSET_REVIEW_APPLY",
            "Completed": False,
            "Errors": sorted(set(errors)),
            "CreatedAssets": 0,
            "ReviewedBindings": 0,
            "DeferredCandidates": 0,
        }

    registry_out = [dict(x) for x in existing_registry]
    bindings_out = [dict(x) for x in existing_bindings]
    reg_index = _registry_index(registry_out)
    bind_key_index = {(b.get("ProjectKey") or "").strip(): i for i, b in enumerate(bindings_out) if (b.get("ProjectKey") or "").strip()}
    created = 0
    reviewed_bindings = 0
    deferred = 0

    for q in queue:
        key = q["CandidateAssetKey"]
        d = d_by_key.get(key)
        decision = ((d or {}).get("Decision") or "DEFER").strip().upper()
        if decision == "DEFER":
            deferred += 1
            continue
        proposed = q["ProposedAssetUuid"]
        if decision in {"CREATE", "KEEP_SEPARATE"}:
            target = proposed
            tkey = target.casefold()
            if tkey not in reg_index:
                new_row = {
                    "AssetUuid": target,
                    "Status": "ACTIVE",
                    "Plant": q.get("Plant", ""),
                    "Shop": q.get("Shop", ""),
                    "Line": q.get("Line", ""),
                    "DisplayName": q.get("DisplayName", ""),
                    "LegacyAssetId": q.get("LegacyAssetId", ""),
                    "Aliases": q.get("LegacyAssetIds", ""),
                    "CreatedUtc": (d.get("ReviewedAt") or "").strip(),
                    "EvidenceBasis": f"EXPLICIT_REVIEW;PACK:{review_pack_digest};CANDIDATE:{key}",
                    "Notes": (d.get("ReviewNotes") or "").strip(),
                }
                registry_out.append(new_row)
                reg_index[tkey] = new_row
                created += 1
        else:
            target = (d.get("TargetAssetUuid") or "").strip()

        for b in projects_by_candidate.get(key, []):
            pk = (b.get("ProjectKey") or "").strip()
            if not pk:
                continue
            prior = existing_project_assets.get(pk, set())
            if prior and target.casefold() not in prior:
                # This condition should be treated as a hard conflict even if a
                # reviewer supplied a different current decision.
                return existing_registry, existing_bindings, {
                    "Mode": "PHYSICAL_ASSET_REVIEW_APPLY",
                    "Completed": False,
                    "Errors": [f"PROJECT_BINDING_CONFLICT:{pk}"],
                    "CreatedAssets": 0,
                    "ReviewedBindings": 0,
                    "DeferredCandidates": 0,
                }
            row = {
                "ProjectKey": pk,
                "ProjectType": b.get("ProjectType", ""),
                "ProjectPath": b.get("ProjectPath", ""),
                "AssetUuid": target,
                "BindingStatus": "REVIEWED",
                "EvidenceCodes": f"EXPLICIT_PHYSICAL_REVIEW;{decision};{q.get('ReviewClass','')}",
                "EvidenceBasis": f"REVIEW_PACK:{review_pack_digest};CANDIDATE:{key}",
                "ReviewedBy": (d.get("ReviewedBy") or "").strip(),
                "ReviewedAt": (d.get("ReviewedAt") or "").strip(),
                "Notes": (d.get("ReviewNotes") or "").strip(),
            }
            if pk in bind_key_index:
                bindings_out[bind_key_index[pk]] = row
            else:
                bind_key_index[pk] = len(bindings_out)
                bindings_out.append(row)
            existing_project_assets[pk] = {target.casefold()}
            reviewed_bindings += 1

    report = {
        "Mode": "PHYSICAL_ASSET_REVIEW_APPLY",
        "Completed": True,
        "Errors": [],
        "CreatedAssets": created,
        "ReviewedBindings": reviewed_bindings,
        "DeferredCandidates": deferred,
        "RegistryRows": len(registry_out),
        "BindingRows": len(bindings_out),
        "ReviewPackDigest": review_pack_digest,
        "Policy": {
            "InputRegistryMutated": False,
            "InputBindingsMutated": False,
            "ExplicitReviewRequired": True,
            "ExistingAuthoritativeBindingCannotBeRedirected": True,
        },
    }
    return registry_out, bindings_out, report


def build_command(args) -> int:
    dry = Path(args.dryrun_dir)
    out = Path(args.out_dir)
    cpath = dry / "PHYSICAL_ASSET_CANDIDATES.csv"
    bpath = dry / "PROJECT_BINDING_CANDIDATES.csv"
    colpath = dry / "PHYSICAL_ASSET_COLLISIONS.csv"
    for p in (cpath, bpath, colpath):
        if not p.exists():
            raise SystemExit(f"missing dry-run artifact: {p}")
    candidates = read_csv(cpath)
    bindings = read_csv(bpath)
    collisions = read_csv(colpath)
    queue, preg, pbind, lineage, unresolved, summary = build_review_pack(candidates, bindings, collisions)
    out.mkdir(parents=True, exist_ok=True)

    write_csv(out / "ASSET_REVIEW_QUEUE.csv", queue, REVIEW_QUEUE_FIELDS)
    write_csv(out / "ASSET_REVIEW_DECISIONS.csv", queue, DECISION_FIELDS)
    write_csv(out / "PHYSICAL_ASSET_REGISTRY_PROPOSED.csv", preg, REGISTRY_FIELDS)
    write_csv(out / "PROJECT_ASSET_BINDINGS_PROPOSED.csv", pbind, BINDING_FIELDS + ["CandidateAssetKey", "ReviewClass"])
    write_csv(out / "LINEAGE_REVIEW_GROUPS.csv", lineage, [
        "LineageGroupId", "Shop", "PhysicalAnchor", "CandidateCount", "CandidateAssetKeys",
        "ProposedAssetUuids", "SourcePackages", "ProjectCount", "ProjectTypes",
        "RecommendedAction", "Decision", "TargetAssetUuid", "ReviewedBy", "ReviewedAt", "ReviewNotes",
    ])
    write_csv(out / "UNRESOLVED_ASSET_REVIEW.csv", unresolved, REVIEW_QUEUE_FIELDS)

    input_hashes = {p.name: sha256_file(p) for p in (cpath, bpath, colpath)}
    summary["InputHashes"] = input_hashes
    summary["ReviewQueueDigest"] = digest_rows(queue, REVIEW_QUEUE_FIELDS)
    summary["ProposedRegistryDigest"] = digest_rows(preg, REGISTRY_FIELDS)
    summary["ProposedBindingsDigest"] = digest_rows(pbind, BINDING_FIELDS + ["CandidateAssetKey", "ReviewClass"])
    pack_digest_material = json.dumps({
        "InputHashes": input_hashes,
        "ReviewQueueDigest": summary["ReviewQueueDigest"],
        "ProposedRegistryDigest": summary["ProposedRegistryDigest"],
        "ProposedBindingsDigest": summary["ProposedBindingsDigest"],
    }, sort_keys=True, separators=(",", ":"))
    summary["ReviewPackDigest"] = hashlib.sha256(pack_digest_material.encode("utf-8")).hexdigest()
    write_json(out / "PHYSICAL_ASSET_REVIEW_PACK.json", summary)
    complete = {
        "Mode": "DONE_PHYSICAL_ASSET_REVIEW_PACK",
        "Completed": True,
        "ReviewPackDigest": summary["ReviewPackDigest"],
        "Candidates": summary["Candidates"],
        "Projects": summary["Projects"],
        "ReviewClassCounts": summary["ReviewClassCounts"],
        "LineageGroups": summary["LineageGroups"],
        "UnresolvedCandidates": summary["UnresolvedCandidates"],
        "AuthoritativeAssetsCreated": 0,
        "AuthoritativeBindingsCreated": 0,
    }
    write_json(out / "PHYSICAL_ASSET_REVIEW_PACK_COMPLETE.json", complete)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def apply_command(args) -> int:
    pack = Path(args.review_pack_dir)
    manifest_path = pack / "PHYSICAL_ASSET_REVIEW_PACK.json"
    queue_path = pack / "ASSET_REVIEW_QUEUE.csv"
    binding_path = pack / "PROJECT_ASSET_BINDINGS_PROPOSED.csv"
    for p in (manifest_path, queue_path, binding_path):
        if not p.exists():
            raise SystemExit(f"missing review-pack artifact: {p}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    complete_path = pack / "PHYSICAL_ASSET_REVIEW_PACK_COMPLETE.json"
    if not complete_path.exists():
        raise SystemExit(f"missing review-pack completion marker: {complete_path}")
    complete = json.loads(complete_path.read_text(encoding="utf-8-sig"))
    if complete.get("Completed") is not True:
        raise SystemExit("review pack is not completed")
    if complete.get("ReviewPackDigest") != manifest.get("ReviewPackDigest"):
        raise SystemExit("review pack completion digest mismatch")
    queue = read_csv(queue_path)
    bindings = read_csv(binding_path)
    if digest_rows(queue, REVIEW_QUEUE_FIELDS) != manifest.get("ReviewQueueDigest"):
        raise SystemExit("review queue digest mismatch")
    if digest_rows(bindings, BINDING_FIELDS + ["CandidateAssetKey", "ReviewClass"]) != manifest.get("ProposedBindingsDigest"):
        raise SystemExit("proposed bindings digest mismatch")
    digest_material = json.dumps({
        "InputHashes": manifest.get("InputHashes", {}),
        "ReviewQueueDigest": manifest.get("ReviewQueueDigest", ""),
        "ProposedRegistryDigest": manifest.get("ProposedRegistryDigest", ""),
        "ProposedBindingsDigest": manifest.get("ProposedBindingsDigest", ""),
    }, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(digest_material.encode("utf-8")).hexdigest() != manifest.get("ReviewPackDigest"):
        raise SystemExit("review pack manifest digest mismatch")
    decisions = read_csv(Path(args.decisions))
    reg_in = read_csv(Path(args.registry)) if args.registry and Path(args.registry).exists() else []
    bind_in = read_csv(Path(args.bindings)) if args.bindings and Path(args.bindings).exists() else []
    reg_out, bind_out, report = materialize_review(queue, bindings, decisions, reg_in, bind_in, manifest.get("ReviewPackDigest", ""))
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "PHYSICAL_ASSET_REGISTRY_REVIEWED.csv", reg_out, REGISTRY_FIELDS)
    write_csv(out / "PROJECT_ASSET_BINDINGS_REVIEWED.csv", bind_out, BINDING_FIELDS)
    write_json(out / "PHYSICAL_ASSET_REVIEW_APPLY.json", report)
    complete = {
        "Mode": "DONE_PHYSICAL_ASSET_REVIEW_APPLY",
        "Completed": bool(report.get("Completed")),
        "ReviewPackDigest": manifest.get("ReviewPackDigest", ""),
        "CreatedAssets": report.get("CreatedAssets", 0),
        "ReviewedBindings": report.get("ReviewedBindings", 0),
        "DeferredCandidates": report.get("DeferredCandidates", 0),
        "Errors": report.get("Errors", []),
    }
    write_json(out / "PHYSICAL_ASSET_REVIEW_APPLY_COMPLETE.json", complete)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("Completed") else 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="command", required=True)
    b = sp.add_parser("build")
    b.add_argument("--dryrun-dir", required=True)
    b.add_argument("--out-dir", required=True)
    b.set_defaults(func=build_command)
    a = sp.add_parser("apply")
    a.add_argument("--review-pack-dir", required=True)
    a.add_argument("--decisions", required=True)
    a.add_argument("--registry")
    a.add_argument("--bindings")
    a.add_argument("--out-dir", required=True)
    a.set_defaults(func=apply_command)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
