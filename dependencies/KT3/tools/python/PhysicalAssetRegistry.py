#!/usr/bin/env python3
"""Physical asset candidate registry for Factory Exporter.

Stage 2 keeps physical identity fail-closed while fusing stronger structural
signals from the factory tree.  Folder/project labels remain candidates only;
only an explicit reviewed asset_uuid binding is authoritative.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

REGISTRY_FIELDS = [
    "AssetUuid", "Status", "Plant", "Shop", "Line", "DisplayName",
    "LegacyAssetId", "Aliases", "CreatedUtc", "EvidenceBasis", "Notes"
]
BINDING_FIELDS = [
    "ProjectKey", "ProjectType", "ProjectPath", "AssetUuid", "BindingStatus",
    "EvidenceCodes", "EvidenceBasis", "ReviewedBy", "ReviewedAt", "Notes"
]

DEFAULT_PREFIXES = {
    "km": "km", "км": "km",
    "ns": "ns", "нс": "ns", "hc": "ns",
    "vs": "vs", "fib": "fib",
}


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()


def _slug(value: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", _norm(value)).strip("_")
    return s[:80] or "unknown"


def _candidate_key(shop: str, anchor: str, container: str) -> str:
    material = "|".join((_norm(shop), _norm(anchor), _norm(container)))
    return "cand_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def read_csv(path: Path) -> List[dict]:
    if not path or not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def write_csv(path: Path, rows: List[dict], fields: List[str]) -> None:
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


def read_prefix_config(path: Path | None) -> Dict[str, str]:
    prefixes = dict(DEFAULT_PREFIXES)
    if not path or not path.exists():
        return prefixes
    configured: Dict[str, str] = {}
    for row in read_csv(path):
        enabled = (row.get("Enabled") or "true").strip().casefold()
        if enabled not in {"1", "true", "yes", "y"}:
            continue
        p = _norm(row.get("Prefix") or "")
        canonical = _slug(row.get("CanonicalPrefix") or p)
        if p and canonical:
            configured[p] = canonical
    return configured or prefixes


def _marker_regex(prefixes: Dict[str, str]) -> re.Pattern:
    choices = sorted((re.escape(x) for x in prefixes), key=len, reverse=True)
    # Prefix+small integer marker (KM5, VS44, NS 1, FIB3).  The prefix list is
    # configuration data; machine numbers are never hardcoded.
    return re.compile(
        rf"(?<![\w])(?P<prefix>{'|'.join(choices)})\s*[-_ ]?\s*(?P<num>\d{{1,4}})(?!\d)",
        re.IGNORECASE,
    )


def _fallback_legacy(legacy: str) -> bool:
    return (not legacy) or legacy.casefold().startswith("project_")


def _container(row: dict) -> str:
    container = (row.get("SourcePackage") or "").strip()
    if container:
        return container
    rel = (row.get("RelativePath") or row.get("ProjectPath") or "").replace("/", "\\")
    parts = [x for x in rel.split("\\") if x]
    return parts[1] if len(parts) > 1 else (parts[0] if parts else "")


def infer_anchor(row: dict, prefixes: Dict[str, str]) -> Tuple[str, str, str, str]:
    """Return (anchor, basis, display, source_segment).

    A HIGH non-fallback legacy marker is preserved as the strongest discovery
    candidate.  Otherwise the deepest configured machine marker in the path
    wins, so collection folders such as "... 1-6" can split into NS1..NS6.
    """
    legacy = (row.get("AssetId") or row.get("LegacyAssetId") or "").strip()
    confidence = (row.get("Confidence") or "").strip().upper()
    display = (row.get("AssetDisplay") or row.get("DisplayName") or legacy).strip()
    if confidence == "HIGH" and not _fallback_legacy(legacy):
        return legacy.casefold(), "DISCOVERY_HIGH", display or legacy.upper(), ""

    rx = _marker_regex(prefixes)
    rel = (row.get("RelativePath") or row.get("ProjectPath") or "").replace("/", "\\")
    parts = [x for x in rel.split("\\") if x]
    path_parts = parts[1:-1] if len(parts) >= 2 else parts[:-1]
    hits = []
    for depth, part in enumerate(path_parts, start=1):
        for m in rx.finditer(_norm(part)):
            raw_prefix = _norm(m.group("prefix"))
            canonical_prefix = prefixes.get(raw_prefix, _slug(raw_prefix))
            num = str(int(m.group("num")))
            hits.append((depth, canonical_prefix + num, part, canonical_prefix.upper() + num))
    if hits:
        depth, anchor, segment, anchor_display = max(hits, key=lambda x: x[0])
        return anchor, "STRUCTURAL_PATH_MARKER", anchor_display, segment

    anchor = legacy.casefold() if legacy else "project_unknown"
    return anchor, "FALLBACK_LEGACY_LABEL", display or legacy or _container(row), ""


def validate_registry(registry_rows: List[dict]) -> List[str]:
    errors: List[str] = []
    seen_uuid: Dict[str, int] = {}
    for i, row in enumerate(registry_rows, start=2):
        au = (row.get("AssetUuid") or "").strip()
        status = (row.get("Status") or "").strip().upper()
        if not au:
            errors.append(f"REGISTRY_ROW_{i}_MISSING_ASSET_UUID")
            continue
        try:
            uuid.UUID(au)
        except Exception:
            errors.append(f"REGISTRY_ROW_{i}_INVALID_ASSET_UUID:{au}")
        key = au.casefold()
        if key in seen_uuid:
            errors.append(f"REGISTRY_DUPLICATE_ASSET_UUID:{au}")
        seen_uuid[key] = i
        if status not in {"ACTIVE", "RETIRED", "CANDIDATE", "REVIEW_REQUIRED"}:
            errors.append(f"REGISTRY_ROW_{i}_INVALID_STATUS:{status}")
    return errors


def validate_bindings(binding_rows: List[dict], registry_rows: List[dict]) -> List[str]:
    errors: List[str] = []
    valid_assets = {(r.get("AssetUuid") or "").strip().casefold() for r in registry_rows}
    by_project: Dict[str, set] = defaultdict(set)
    for i, row in enumerate(binding_rows, start=2):
        pk = (row.get("ProjectKey") or "").strip()
        au = (row.get("AssetUuid") or "").strip()
        status = (row.get("BindingStatus") or "").strip().upper()
        if not pk:
            errors.append(f"BINDING_ROW_{i}_MISSING_PROJECT_KEY")
        if not au:
            errors.append(f"BINDING_ROW_{i}_MISSING_ASSET_UUID")
        elif au.casefold() not in valid_assets:
            errors.append(f"BINDING_ROW_{i}_UNKNOWN_ASSET_UUID:{au}")
        if status not in {"PROVEN", "REVIEWED", "REJECTED", "CANDIDATE"}:
            errors.append(f"BINDING_ROW_{i}_INVALID_STATUS:{status}")
        if pk and au and status in {"PROVEN", "REVIEWED"}:
            by_project[pk].add(au.casefold())
    for pk, assets in by_project.items():
        if len(assets) > 1:
            errors.append(f"PROJECT_BOUND_TO_MULTIPLE_ASSETS:{pk}")
    return errors


def analyze(project_rows: List[dict], registry_rows: List[dict] | None = None,
            binding_rows: List[dict] | None = None, prefixes: Dict[str, str] | None = None
            ) -> Tuple[List[dict], List[dict], List[dict], dict]:
    registry_rows = registry_rows or []
    binding_rows = binding_rows or []
    prefixes = prefixes or dict(DEFAULT_PREFIXES)
    registry_errors = validate_registry(registry_rows)
    binding_errors = validate_bindings(binding_rows, registry_rows)

    explicit: Dict[str, dict] = {}
    for b in binding_rows:
        if (b.get("BindingStatus") or "").strip().upper() in {"PROVEN", "REVIEWED"}:
            explicit[(b.get("ProjectKey") or "").strip()] = b

    groups: Dict[str, List[dict]] = defaultdict(list)
    group_meta: Dict[str, dict] = {}
    legacy_shop_containers: Dict[Tuple[str, str], set] = defaultdict(set)
    legacy_shops: Dict[str, set] = defaultdict(set)
    anchor_shop_containers: Dict[Tuple[str, str], set] = defaultdict(set)
    anchor_shops: Dict[str, set] = defaultdict(set)

    for row in project_rows:
        legacy = (row.get("AssetId") or row.get("LegacyAssetId") or "").strip()
        shop = (row.get("Shop") or "").strip()
        container = _container(row)
        anchor, basis, anchor_display, source_segment = infer_anchor(row, prefixes)
        key = _candidate_key(shop, anchor, container)
        groups[key].append(row)
        group_meta[key] = {
            "anchor": anchor, "basis": basis, "anchor_display": anchor_display,
            "source_segment": source_segment, "shop": shop, "container": container,
        }
        legacy_shop_containers[(_norm(shop), _norm(legacy))].add(_norm(container))
        legacy_shops[_norm(legacy)].add(_norm(shop))
        if basis != "FALLBACK_LEGACY_LABEL":
            anchor_shop_containers[(_norm(shop), _norm(anchor))].add(_norm(container))
            anchor_shops[_norm(anchor)].add(_norm(shop))

    candidates: List[dict] = []
    project_bindings: List[dict] = []
    for key, rows in sorted(groups.items()):
        meta = group_meta[key]
        anchor = meta["anchor"]
        basis = meta["basis"]
        shop = meta["shop"]
        container = meta["container"]
        legacies = sorted({(r.get("AssetId") or r.get("LegacyAssetId") or "").strip() for r in rows if (r.get("AssetId") or r.get("LegacyAssetId"))})
        legacy = legacies[0] if len(legacies) == 1 else ""
        same_anchor_multi = basis != "FALLBACK_LEGACY_LABEL" and len(anchor_shop_containers[(_norm(shop), _norm(anchor))]) > 1
        cross_shop_anchor = basis != "FALLBACK_LEGACY_LABEL" and len(anchor_shops[_norm(anchor)]) > 1

        if basis == "DISCOVERY_HIGH" and not same_anchor_multi:
            status = "CANDIDATE_STRONG"
            discovery_confidence = "HIGH"
        elif basis == "STRUCTURAL_PATH_MARKER" and not same_anchor_multi:
            status = "CANDIDATE_STRUCTURAL"
            discovery_confidence = "MEDIUM"
        else:
            status = "CANDIDATE_REVIEW_REQUIRED"
            discovery_confidence = "LOW" if basis == "FALLBACK_LEGACY_LABEL" else "MEDIUM"

        evidence = ["SHOP_BOUNDARY", "SOURCE_PACKAGE_BOUNDARY"]
        if basis == "DISCOVERY_HIGH":
            evidence.append("DISCOVERY_HIGH_ASSET_MARKER")
        elif basis == "STRUCTURAL_PATH_MARKER":
            evidence.append("DEEPEST_CONFIGURED_PATH_MARKER")
        else:
            evidence.append("FALLBACK_PROJECT_ID")
        if same_anchor_multi:
            evidence.append("SAME_SHOP_PHYSICAL_ANCHOR_MULTIPLE_CONTAINERS")
        if cross_shop_anchor:
            evidence.append("PHYSICAL_ANCHOR_REPEATED_ACROSS_SHOPS_SEPARATED")

        active = sum(1 for r in rows if str(r.get("ArchiveCandidate", "")).lower() not in {"true", "1"})
        types = sorted({(r.get("ProjectType") or "").strip() for r in rows if r.get("ProjectType")})
        roles = sorted({(r.get("Role") or "").strip() for r in rows if r.get("Role")})
        display = meta["anchor_display"] or (rows[0].get("AssetDisplay") or anchor or container).strip()
        if status == "CANDIDATE_STRONG":
            reason = "Strong discovery candidate only; asset_uuid still requires explicit registry review."
        elif status == "CANDIDATE_STRUCTURAL":
            reason = "Projects were fused by a configured machine marker in their path; this reduces review noise but is not physical-identity proof."
        elif same_anchor_multi:
            reason = "The same structural/discovery anchor occurs in multiple source containers in one shop. Review lineage before any merge."
        else:
            reason = "No sufficiently strong structural marker was found. Explicit review is required."

        candidates.append({
            "CandidateAssetKey": key,
            "ProposedAssetUuid": "",
            "CandidateStatus": status,
            "Plant": "",
            "Shop": shop,
            "Line": "",
            "DisplayName": display,
            "PhysicalAnchor": anchor,
            "AnchorBasis": basis,
            "AnchorSourceSegment": meta["source_segment"],
            "LegacyAssetId": legacy,
            "LegacyAssetIds": ";".join(legacies),
            "SourcePackage": container,
            "ProjectCount": len(rows),
            "ActiveProjectCount": active,
            "ArchiveProjectCount": len(rows) - active,
            "ProjectTypes": ";".join(types),
            "Roles": ";".join(roles),
            "DiscoveryConfidence": discovery_confidence,
            "EvidenceCodes": ";".join(evidence),
            "ReviewReason": reason,
        })

        for r in rows:
            pk = (r.get("ProjectKey") or "").strip()
            eb = explicit.get(pk)
            if eb:
                bs = "BOUND_EXPLICIT"
                au = (eb.get("AssetUuid") or "").strip()
                ev = "EXPLICIT_REVIEWED_BINDING"
            else:
                bs = "CANDIDATE_ONLY"
                au = ""
                ev = "DISCOVERY_CANDIDATE_NOT_PROOF"
            project_bindings.append({
                "ProjectKey": pk,
                "ProjectType": (r.get("ProjectType") or "").strip(),
                "ProjectPath": (r.get("ProjectPath") or "").strip(),
                "LegacyAssetId": (r.get("AssetId") or r.get("LegacyAssetId") or "").strip(),
                "Shop": shop,
                "SourcePackage": container,
                "PhysicalAnchor": anchor,
                "AnchorBasis": basis,
                "CandidateAssetKey": key,
                "AssetUuid": au,
                "BindingStatus": bs,
                "EvidenceCodes": ev,
            })

    collisions: List[dict] = []
    for (shop, legacy), containers in sorted(legacy_shop_containers.items()):
        if legacy and len(containers) > 1:
            collisions.append({
                "CollisionType": "SAME_SHOP_LEGACY_ID_MULTIPLE_CONTAINERS",
                "Severity": "INFO_LEGACY_ONLY",
                "Shop": shop,
                "PhysicalAnchor": "",
                "LegacyAssetId": legacy,
                "Containers": ";".join(sorted(containers)),
                "Reason": "Legacy AssetId alone would merge source containers. Structural anchors are evaluated separately.",
            })
    for legacy, shops in sorted(legacy_shops.items()):
        if legacy and len(shops) > 1:
            collisions.append({
                "CollisionType": "CROSS_SHOP_LEGACY_ID_REUSE",
                "Severity": "INFO_SEPARATED",
                "Shop": ";".join(sorted(shops)),
                "PhysicalAnchor": "",
                "LegacyAssetId": legacy,
                "Containers": "",
                "Reason": "The same legacy label exists in multiple shops. Candidates remain separated.",
            })
    for (shop, anchor), containers in sorted(anchor_shop_containers.items()):
        if anchor and len(containers) > 1:
            collisions.append({
                "CollisionType": "SAME_SHOP_PHYSICAL_ANCHOR_MULTIPLE_CONTAINERS",
                "Severity": "REVIEW_REQUIRED",
                "Shop": shop,
                "PhysicalAnchor": anchor,
                "LegacyAssetId": "",
                "Containers": ";".join(sorted(containers)),
                "Reason": "The same machine-like anchor occurs in multiple source containers in one shop. They may be revisions/copies or distinct contexts; no automatic merge is allowed.",
            })
    for anchor, shops in sorted(anchor_shops.items()):
        if anchor and len(shops) > 1:
            collisions.append({
                "CollisionType": "CROSS_SHOP_PHYSICAL_ANCHOR_REUSE",
                "Severity": "INFO_SEPARATED",
                "Shop": ";".join(sorted(shops)),
                "PhysicalAnchor": anchor,
                "LegacyAssetId": "",
                "Containers": "",
                "Reason": "The same machine-like anchor exists in multiple shops. Shop remains a hard candidate boundary.",
            })

    summary = {
        "Mode": "PHYSICAL_ASSET_REGISTRY_EVIDENCE_FUSION_DRY_RUN",
        "SchemaVersion": 2,
        "Projects": len(project_rows),
        "CandidateAssets": len(candidates),
        "StrongCandidates": sum(c["CandidateStatus"] == "CANDIDATE_STRONG" for c in candidates),
        "StructuralCandidates": sum(c["CandidateStatus"] == "CANDIDATE_STRUCTURAL" for c in candidates),
        "ReviewRequiredCandidates": sum(c["CandidateStatus"] == "CANDIDATE_REVIEW_REQUIRED" for c in candidates),
        "ProjectsWithStrongDiscoveryAnchor": sum(b["AnchorBasis"] == "DISCOVERY_HIGH" for b in project_bindings),
        "ProjectsWithStructuralPathAnchor": sum(b["AnchorBasis"] == "STRUCTURAL_PATH_MARKER" for b in project_bindings),
        "ProjectsWithoutStructuralAnchor": sum(b["AnchorBasis"] == "FALLBACK_LEGACY_LABEL" for b in project_bindings),
        "ExplicitBoundProjects": sum(b["BindingStatus"] == "BOUND_EXPLICIT" for b in project_bindings),
        "CandidateOnlyProjects": sum(b["BindingStatus"] == "CANDIDATE_ONLY" for b in project_bindings),
        "CrossShopLegacyReuse": sum(c["CollisionType"] == "CROSS_SHOP_LEGACY_ID_REUSE" for c in collisions),
        "SameShopLegacyMultiContainer": sum(c["CollisionType"] == "SAME_SHOP_LEGACY_ID_MULTIPLE_CONTAINERS" for c in collisions),
        "SameShopPhysicalAnchorMultiContainer": sum(c["CollisionType"] == "SAME_SHOP_PHYSICAL_ANCHOR_MULTIPLE_CONTAINERS" for c in collisions),
        "CrossShopPhysicalAnchorReuse": sum(c["CollisionType"] == "CROSS_SHOP_PHYSICAL_ANCHOR_REUSE" for c in collisions),
        "RegistryErrors": registry_errors,
        "BindingErrors": binding_errors,
        "Blockers": [*registry_errors, *binding_errors],
        "Policy": {
            "LegacyAssetIdIsNotPhysicalIdentity": True,
            "CrossShopCandidatesNeverAutoMerge": True,
            "SameShopMultipleContainersNeverAutoMerge": True,
            "StructuralPathMarkerCreatesCandidateNotProof": True,
            "DeepestConfiguredMarkerWinsInsideCollectionPackages": True,
            "AssetUuidAuthoritativeOnlyAfterExplicitRegistryReview": True,
            "ExistingStep7EvidenceModified": False,
        },
    }
    return candidates, project_bindings, collisions, summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--registry")
    ap.add_argument("--bindings")
    ap.add_argument("--prefix-config")
    args = ap.parse_args(argv)
    projects = read_csv(Path(args.projects))
    registry = read_csv(Path(args.registry)) if args.registry else []
    bindings = read_csv(Path(args.bindings)) if args.bindings else []
    prefixes = read_prefix_config(Path(args.prefix_config)) if args.prefix_config else dict(DEFAULT_PREFIXES)
    candidates, pb, collisions, summary = analyze(projects, registry, bindings, prefixes)
    out = Path(args.out_dir)
    write_csv(out / "PHYSICAL_ASSET_CANDIDATES.csv", candidates, [
        "CandidateAssetKey", "ProposedAssetUuid", "CandidateStatus", "Plant", "Shop", "Line",
        "DisplayName", "PhysicalAnchor", "AnchorBasis", "AnchorSourceSegment", "LegacyAssetId",
        "LegacyAssetIds", "SourcePackage", "ProjectCount", "ActiveProjectCount", "ArchiveProjectCount",
        "ProjectTypes", "Roles", "DiscoveryConfidence", "EvidenceCodes", "ReviewReason"
    ])
    write_csv(out / "PROJECT_BINDING_CANDIDATES.csv", pb, [
        "ProjectKey", "ProjectType", "ProjectPath", "LegacyAssetId", "Shop", "SourcePackage",
        "PhysicalAnchor", "AnchorBasis", "CandidateAssetKey", "AssetUuid", "BindingStatus", "EvidenceCodes"
    ])
    write_csv(out / "PHYSICAL_ASSET_COLLISIONS.csv", collisions, [
        "CollisionType", "Severity", "Shop", "PhysicalAnchor", "LegacyAssetId", "Containers", "Reason"
    ])
    write_json(out / "PHYSICAL_ASSET_DRYRUN.json", summary)
    complete = {
        "Mode": "DONE_PHYSICAL_ASSET_REGISTRY_EVIDENCE_FUSION_DRY_RUN",
        "Completed": not summary["Blockers"],
        "Projects": summary["Projects"],
        "CandidateAssets": summary["CandidateAssets"],
        "StrongCandidates": summary["StrongCandidates"],
        "StructuralCandidates": summary["StructuralCandidates"],
        "ReviewRequiredCandidates": summary["ReviewRequiredCandidates"],
        "ProjectsWithoutStructuralAnchor": summary["ProjectsWithoutStructuralAnchor"],
        "Blockers": summary["Blockers"],
    }
    write_json(out / "PHYSICAL_ASSET_DRYRUN_COMPLETE.json", complete)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not summary["Blockers"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
