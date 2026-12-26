#!/usr/bin/env python3
"""Authoritative physical-asset boundary for Machine Pack construction.

The Machine Pack builder may consume a project only when its current ProjectKey has
an explicit authoritative project->asset_uuid binding. Legacy AssetId/folder/name
values are metadata only and never determine pack ownership.
"""
from __future__ import annotations

import argparse
import json
import uuid
from collections import defaultdict
from pathlib import Path

from pack_core import file_hash, read_csv, write_json

BOUNDARY_VERSION = "physical-asset-boundary-v1"
AUTHORITATIVE_BINDING_STATUSES = {"REVIEWED", "PROVEN"}
ACTIVE_ASSET_STATUS = "ACTIVE"


def _norm(value: str) -> str:
    return (value or "").strip()


def _norm_uuid(value: str) -> str:
    value = _norm(value)
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return ""


def _aliases(row: dict, canonical: dict | None = None) -> set[str]:
    values = {
        _norm(row.get("AssetUuid", "")),
        _norm(row.get("DisplayName", "")),
        _norm(row.get("LegacyAssetId", "")),
    }
    for raw in (_norm(row.get("Aliases", "")), _norm((canonical or {}).get("Aliases", ""))):
        values.update(x.strip() for x in raw.replace("|", ";").split(";") if x.strip())
    if canonical:
        values.add(_norm(canonical.get("CanonicalDisplayName", "")))
    return {x for x in values if x}


def load_authoritative_identity(registry_rows: list[dict], binding_rows: list[dict], canonical_rows: list[dict] | None = None) -> dict:
    errors: list[str] = []
    registry: dict[str, dict] = {}
    canonical_by_uuid: dict[str, dict] = {}

    for i, row in enumerate(canonical_rows or [], 1):
        au = _norm_uuid(row.get("AssetUuid", ""))
        if not au:
            errors.append(f"CANONICAL_INVALID_ASSET_UUID_ROW_{i}:{row.get('AssetUuid','')}")
            continue
        if au in canonical_by_uuid:
            errors.append(f"CANONICAL_DUPLICATE_ASSET_UUID:{au}")
            continue
        canonical_by_uuid[au] = dict(row)

    for i, row in enumerate(registry_rows, 1):
        au = _norm_uuid(row.get("AssetUuid", ""))
        if not au:
            errors.append(f"REGISTRY_INVALID_ASSET_UUID_ROW_{i}:{row.get('AssetUuid','')}")
            continue
        if au in registry:
            errors.append(f"REGISTRY_DUPLICATE_ASSET_UUID:{au}")
            continue
        status = _norm(row.get("Status", "ACTIVE")).upper() or ACTIVE_ASSET_STATUS
        if status != ACTIVE_ASSET_STATUS:
            # Non-active rows are retained in the registry but cannot own Machine Packs.
            continue
        meta = dict(row)
        meta["AssetUuid"] = au
        can = canonical_by_uuid.get(au, {})
        if can:
            meta["CanonicalDisplayName"] = _norm(can.get("CanonicalDisplayName", ""))
            meta["CanonicalAliases"] = _norm(can.get("Aliases", ""))
            meta["Scope"] = _norm(can.get("Scope", ""))
            meta["MetadataNotes"] = _norm(can.get("MetadataNotes", ""))
        meta["ResolvedAliases"] = sorted(_aliases(meta, can), key=str.casefold)
        registry[au] = meta

    bindings: dict[str, dict] = {}
    for i, row in enumerate(binding_rows, 1):
        pk = _norm(row.get("ProjectKey", ""))
        au = _norm_uuid(row.get("AssetUuid", ""))
        status = _norm(row.get("BindingStatus", "")).upper()
        if not pk:
            errors.append(f"BINDING_EMPTY_PROJECT_KEY_ROW_{i}")
            continue
        if not au:
            errors.append(f"BINDING_INVALID_ASSET_UUID:{pk}:{row.get('AssetUuid','')}")
            continue
        if au not in registry:
            errors.append(f"BINDING_UNKNOWN_OR_INACTIVE_ASSET:{pk}:{au}")
            continue
        if status not in AUTHORITATIVE_BINDING_STATUSES:
            # Explicitly rejected/superseded/deferred rows are not authoritative inputs.
            continue
        if pk in bindings:
            prior = bindings[pk]
            prior_asset = _norm_uuid(prior.get("AssetUuid", ""))
            if prior_asset != au:
                errors.append(f"BINDING_CONFLICT_PROJECT_KEY:{pk}:{prior_asset}:{au}")
            else:
                errors.append(f"BINDING_DUPLICATE_PROJECT_KEY:{pk}:{au}")
            continue
        normalized = dict(row)
        normalized["ProjectKey"] = pk
        normalized["AssetUuid"] = au
        normalized["BindingStatus"] = status
        bindings[pk] = normalized

    return {
        "Completed": not errors,
        "Errors": errors,
        "Registry": registry,
        "Bindings": bindings,
        "Canonical": canonical_by_uuid,
    }


def resolve_asset_filter(filters: list[str] | None, registry: dict[str, dict]) -> tuple[set[str], list[str]]:
    if not filters:
        return set(registry), []
    resolved: set[str] = set()
    errors: list[str] = []
    for raw in filters:
        needle = _norm(raw).casefold()
        matches = []
        for au, row in registry.items():
            names = {x.casefold() for x in row.get("ResolvedAliases", [])}
            if needle == au.casefold() or needle in names:
                matches.append(au)
        if len(matches) == 1:
            resolved.add(matches[0])
        elif not matches:
            errors.append(f"ASSET_FILTER_UNRESOLVED:{raw}")
        else:
            errors.append(f"ASSET_FILTER_AMBIGUOUS:{raw}:{';'.join(sorted(matches))}")
    return resolved, errors


def plan_machine_pack_boundary(
    state_rows: list[dict],
    registry_rows: list[dict],
    binding_rows: list[dict],
    canonical_rows: list[dict] | None = None,
    selected_assets: list[str] | None = None,
    require_all_bound: bool = False,
) -> tuple[dict[str, list[dict]], dict, dict]:
    identity = load_authoritative_identity(registry_rows, binding_rows, canonical_rows)
    errors = list(identity["Errors"])
    if errors:
        report = {
            "BoundaryVersion": BOUNDARY_VERSION,
            "Completed": False,
            "Errors": errors,
            "AuthoritativeAssets": len(identity["Registry"]),
            "AuthoritativeBindings": len(identity["Bindings"]),
        }
        return {}, report, identity

    selected, filter_errors = resolve_asset_filter(selected_assets, identity["Registry"])
    errors.extend(filter_errors)
    groups: dict[str, list[dict]] = defaultdict(list)
    unbound: list[dict] = []
    duplicate_state: list[str] = []
    seen_state: set[str] = set()

    for row in state_rows:
        pk = _norm(row.get("ProjectKey", ""))
        if not pk:
            errors.append("STATE_EMPTY_PROJECT_KEY")
            continue
        if pk in seen_state:
            duplicate_state.append(pk)
            continue
        seen_state.add(pk)
        binding = identity["Bindings"].get(pk)
        if not binding:
            unbound.append({
                "ProjectKey": pk,
                "ProjectType": _norm(row.get("ProjectType", "")),
                "ProjectPath": _norm(row.get("ProjectPath", "")),
                "LegacyAssetId": _norm(row.get("AssetId", "")),
                "Reason": "NO_AUTHORITATIVE_PROJECT_ASSET_BINDING",
            })
            continue
        au = binding["AssetUuid"]
        if au not in selected:
            continue
        owned = dict(row)
        owned["PhysicalAssetUuid"] = au
        owned["PhysicalBindingStatus"] = binding["BindingStatus"]
        groups[au].append(owned)

    if duplicate_state:
        errors.extend(f"STATE_DUPLICATE_PROJECT_KEY:{pk}" for pk in sorted(set(duplicate_state)))
    if require_all_bound and unbound:
        errors.extend(f"STATE_PROJECT_UNBOUND:{row['ProjectKey']}" for row in unbound)
    if selected_assets:
        empty_selected = sorted(selected - set(groups))
        errors.extend(f"SELECTED_ASSET_HAS_NO_BOUND_STATE_ROWS:{au}" for au in empty_selected)

    # Legacy labels are intentionally allowed to span physical assets, but record them
    # so the acceptance evidence proves that grouping did not use the legacy label.
    legacy_to_assets: dict[str, set[str]] = defaultdict(set)
    for au, rows in groups.items():
        for row in rows:
            legacy = _norm(row.get("AssetId", ""))
            if legacy:
                legacy_to_assets[legacy.casefold()].add(au)
    cross_legacy = {
        label: sorted(values)
        for label, values in legacy_to_assets.items()
        if len(values) > 1
    }

    report = {
        "BoundaryVersion": BOUNDARY_VERSION,
        "Completed": not errors,
        "Errors": errors,
        "AuthoritativeAssets": len(identity["Registry"]),
        "AuthoritativeBindings": len(identity["Bindings"]),
        "StateRows": len(state_rows),
        "BoundStateRows": sum(len(v) for v in groups.values()),
        "UnboundStateRows": len(unbound),
        "UnboundProjects": unbound,
        "SelectedAssets": len(selected),
        "AssetsWithStateRows": len(groups),
        "LegacyLabelsSpanningMultipleAssets": cross_legacy,
        "GroupingRule": "AUTHORITATIVE_ASSET_UUID_ONLY",
        "LegacyAssetIdUsedForOwnership": False,
        "NameOrFolderUsedForOwnership": False,
    }
    return dict(groups), report, identity


def assert_group_ownership(asset_uuid: str, rows: list[dict], binding_map: dict[str, dict]) -> None:
    target = _norm_uuid(asset_uuid)
    if not target:
        raise ValueError("PHYSICAL_BOUNDARY_INVALID_TARGET_ASSET_UUID:" + str(asset_uuid))
    if not rows:
        raise ValueError("PHYSICAL_BOUNDARY_EMPTY_ASSET_GROUP:" + target)
    seen = set()
    for row in rows:
        pk = _norm(row.get("ProjectKey", ""))
        if not pk or pk in seen:
            raise ValueError("PHYSICAL_BOUNDARY_DUPLICATE_OR_EMPTY_PROJECT_KEY:" + pk)
        seen.add(pk)
        binding = binding_map.get(pk)
        if not binding:
            raise ValueError("PHYSICAL_BOUNDARY_PROJECT_UNBOUND:" + pk)
        actual = _norm_uuid(binding.get("AssetUuid", ""))
        status = _norm(binding.get("BindingStatus", "")).upper()
        if status not in AUTHORITATIVE_BINDING_STATUSES:
            raise ValueError(f"PHYSICAL_BOUNDARY_BINDING_NOT_AUTHORITATIVE:{pk}:{status}")
        if actual != target:
            raise ValueError(f"PHYSICAL_BOUNDARY_ASSET_CONFLICT:{pk}:{target}:{actual}")


def identity_context(asset_uuid: str, rows: list[dict], binding_map: dict[str, dict], registry_meta: dict, registry_sha256: str, bindings_sha256: str) -> dict:
    assert_group_ownership(asset_uuid, rows, binding_map)
    projects = []
    for row in sorted(rows, key=lambda r: _norm(r.get("ProjectKey", ""))):
        pk = _norm(row.get("ProjectKey", ""))
        b = binding_map[pk]
        projects.append({
            "project_key": pk,
            "binding_status": _norm(b.get("BindingStatus", "")).upper(),
            "evidence_codes": _norm(b.get("EvidenceCodes", "")),
            "evidence_basis": _norm(b.get("EvidenceBasis", "")),
        })
    return {
        "boundary_version": BOUNDARY_VERSION,
        "asset_uuid": _norm_uuid(asset_uuid),
        "display_name": _norm(registry_meta.get("CanonicalDisplayName", "")) or _norm(registry_meta.get("DisplayName", "")),
        "projects": projects,
        "provenance": {
            "registry_file_sha256": registry_sha256,
            "bindings_file_sha256": bindings_sha256,
        },
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--state", required=True)
    ap.add_argument("--registry", required=True)
    ap.add_argument("--bindings", required=True)
    ap.add_argument("--canonical-metadata")
    ap.add_argument("--asset", action="append", dest="assets")
    ap.add_argument("--require-all-bound", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args(argv)

    state_path = Path(args.state)
    registry_path = Path(args.registry)
    bindings_path = Path(args.bindings)
    canonical_path = Path(args.canonical_metadata) if args.canonical_metadata else None
    groups, report, _ = plan_machine_pack_boundary(
        read_csv(state_path), read_csv(registry_path), read_csv(bindings_path),
        read_csv(canonical_path) if canonical_path else [], args.assets, args.require_all_bound,
    )
    report["InputHashes"] = {
        "state": file_hash(state_path) if state_path.is_file() else "",
        "registry": file_hash(registry_path) if registry_path.is_file() else "",
        "bindings": file_hash(bindings_path) if bindings_path.is_file() else "",
        "canonical_metadata": file_hash(canonical_path) if canonical_path and canonical_path.is_file() else "",
    }
    report["AssetProjectCounts"] = {k: len(v) for k, v in sorted(groups.items())}
    if args.out:
        write_json(Path(args.out), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("Completed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
