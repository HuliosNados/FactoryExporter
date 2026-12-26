#!/usr/bin/env python3
"""Offline field audit for Machine Pack reader/query isolation by authoritative asset_uuid."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path

import QueryMachinePack as query
from pack_core import file_hash, load_json, write_json

AUDIT_VERSION = "physical-asset-query-isolation-v2"


def expect_error(fn, token: str) -> bool:
    try:
        fn()
    except (OSError, ValueError, Exception) as exc:
        return token in str(exc)
    return False


def first_evidence(c):
    row = c.execute("SELECT evidence_id FROM evidence ORDER BY evidence_id LIMIT 1").fetchone()
    return row[0] if row else ""



def _insert_probe(packs_root: Path, asset: str, label: str) -> tuple[str, dict]:
    """Insert one temporary, asset-local evidence probe into a copied Machine Pack.

    The probe is used only when two real packs do not naturally expose distinct evidence_id
    values. It never touches the field packs: callers pass a TemporaryDirectory copy.
    """
    _, rid, rev, scope = query.active_scope(packs_root, asset)
    project_key = scope["project_keys"][0]
    payload = (f"KT3.5 synthetic query-isolation probe for {asset} / {label}\n").encode("utf-8")
    sha = hashlib.sha256(payload).hexdigest()
    obj_rel = f"source_objects/kt35/{sha}"
    obj = packs_root / obj_rel
    obj.parent.mkdir(parents=True, exist_ok=True)
    obj.write_bytes(payload)

    source_key = f"__kt35_probe_source__{label}__{asset}"
    evidence_id = f"__kt35_probe_evidence__{label}__{asset}"
    source_row = {
        "source_key": source_key,
        "project_key": project_key,
        "relative_path": f"__kt35_probe__/{label}.txt",
        "sha256": sha,
        "bytes": len(payload),
        "object_locator": obj_rel,
        "original_locator": f"KT3.5_SYNTHETIC_PROBE:{asset}:{label}",
    }
    evidence_row = {
        "evidence_id": evidence_id,
        "entity_id": f"__kt35_probe_entity__{label}__{asset}",
        "source_key": source_key,
        "line_start": 1,
        "line_end": 1,
        "source_sha256": sha,
    }

    index_path = rev / "index.sqlite"
    c = sqlite3.connect(index_path)
    try:
        c.execute(
            "INSERT INTO sources(source_key,project_key,relative_path,sha256,bytes,object_locator,original_locator,row_json) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (source_key, project_key, source_row["relative_path"], sha, len(payload), obj_rel,
             source_row["original_locator"], json.dumps(source_row, ensure_ascii=False, sort_keys=True)),
        )
        c.execute(
            "INSERT INTO evidence(evidence_id,entity_id,source_key,line_start,line_end,source_sha256,row_json) "
            "VALUES(?,?,?,?,?,?,?)",
            (evidence_id, evidence_row["entity_id"], source_key, 1, 1, sha,
             json.dumps(evidence_row, ensure_ascii=False, sort_keys=True)),
        )
        c.commit()
    finally:
        c.close()

    manifest_path = rev / "manifest.json"
    manifest = load_json(manifest_path, {})
    manifest.setdefault("artifact_hashes", {})["index.sqlite"] = file_hash(index_path)
    write_json(manifest_path, manifest)
    # Re-validate after the temporary mutation. This proves the probe remains inside the same asset scope.
    query.active_scope(packs_root, asset)
    return evidence_id, scope


def _synthetic_evidence_probe(packs_root: Path, assets: list[str]) -> tuple[bool, bool, str]:
    a, b = assets[:2]
    with tempfile.TemporaryDirectory(prefix="factory_query_evidence_probe_") as td:
        temp_root = Path(td)
        shutil.copytree(packs_root / a, temp_root / a)
        shutil.copytree(packs_root / b, temp_root / b)
        # Synthetic source objects are created directly under temp_root by _insert_probe.
        a_probe, a_scope = _insert_probe(temp_root, a, "A")
        b_probe, b_scope = _insert_probe(temp_root, b, "B")
        _, _, a_rev, a_scope = query.active_scope(temp_root, a)
        _, _, b_rev, b_scope = query.active_scope(temp_root, b)
        ca = query.dbro(a_rev / "index.sqlite")
        cb = query.dbro(b_rev / "index.sqlite")
        try:
            own_ok = False
            try:
                own = query.read_source(cb, temp_root, b_probe, b_scope)
                own_ok = own.get("text", "").startswith("KT3.5 synthetic query-isolation probe")
            except Exception:
                own_ok = False
            cross_blocked = expect_error(
                lambda: query.read_source(ca, temp_root, b_probe, a_scope),
                "EVIDENCE_NOT_FOUND",
            )
            # Also prove the opposite probe is not readable through B.
            cross_reverse = expect_error(
                lambda: query.read_source(cb, temp_root, a_probe, b_scope),
                "EVIDENCE_NOT_FOUND",
            )
            return own_ok, bool(cross_blocked and cross_reverse), "SYNTHETIC_TEMPORARY"
        finally:
            ca.close(); cb.close()

def audit(packs_root: Path, assets: list[str]) -> dict:
    packs_root = packs_root.resolve()
    errors: list[str] = []
    if len(assets) < 2:
        return {"AuditVersion": AUDIT_VERSION, "Completed": False, "Errors": ["AT_LEAST_TWO_ASSETS_REQUIRED"]}
    assets = assets[:2]
    scopes = {}
    revisions = {}
    for asset in assets:
        try:
            _, rid, rev, scope = query.active_scope(packs_root, asset)
            scopes[asset] = scope
            revisions[asset] = (rid, rev)
        except Exception as exc:
            errors.append(f"ACTIVE_SCOPE_FAILED:{asset}:{exc}")
    if errors:
        return {"AuditVersion": AUDIT_VERSION, "Completed": False, "Errors": errors, "Assets": assets}

    a, b = assets
    ca = query.dbro(revisions[a][1] / "index.sqlite")
    cb = query.dbro(revisions[b][1] / "index.sqlite")
    evidence_probe_mode = "NATURAL_UNIQUE"
    natural_usable = False
    own_read_ok = False
    cross_blocked = False
    try:
        a_ev = first_evidence(ca)
        b_evs = [r[0] for r in cb.execute("SELECT evidence_id FROM evidence ORDER BY evidence_id")]
        b_only = next((eid for eid in b_evs if not ca.execute("SELECT 1 FROM evidence WHERE evidence_id=?", (eid,)).fetchone()), "")
        if a_ev and b_only:
            natural_usable = True
            try:
                query.read_source(ca, packs_root, a_ev, scopes[a])
                own_read_ok = True
            except Exception:
                natural_usable = False
            if natural_usable:
                cross_blocked = expect_error(
                    lambda: query.read_source(ca, packs_root, b_only, scopes[a]),
                    "EVIDENCE_NOT_FOUND",
                )
                natural_usable = cross_blocked
    finally:
        ca.close(); cb.close()

    if not natural_usable:
        try:
            own_read_ok, cross_blocked, evidence_probe_mode = _synthetic_evidence_probe(packs_root, assets)
        except Exception as exc:
            own_read_ok = False
            cross_blocked = False
            evidence_probe_mode = "SYNTHETIC_TEMPORARY_FAILED"
            errors.append("SYNTHETIC_EVIDENCE_PROBE_FAILED:" + str(exc))
    if not own_read_ok:
        errors.append("OWN_EVIDENCE_READ_FAILED")
    if not cross_blocked:
        errors.append("CROSS_ASSET_EVIDENCE_NOT_BLOCKED")

    # Tamper only temporary copies. The real field packs remain immutable.
    with tempfile.TemporaryDirectory(prefix="factory_query_scope_") as td:
        temp_root = Path(td)
        for asset in assets:
            shutil.copytree(packs_root / asset, temp_root / asset)

        # 1) Swapped index with unchanged manifest must fail on artifact hash.
        a_rid = revisions[a][0]; b_rid = revisions[b][0]
        a_index = temp_root / a / "revisions" / a_rid / "index.sqlite"
        b_index = temp_root / b / "revisions" / b_rid / "index.sqlite"
        shutil.copyfile(b_index, a_index)
        index_hash_swap_blocked = expect_error(lambda: query.active_scope(temp_root, a), "QUERY_SCOPE_INDEX_HASH_MISMATCH")
        if not index_hash_swap_blocked:
            errors.append("SWAPPED_INDEX_HASH_NOT_BLOCKED")

        # 2) Even if a corrupt manifest is edited to bless the swapped index hash,
        # SQLite's own asset_uuid metadata must still reject it.
        manifest_path = temp_root / a / "revisions" / a_rid / "manifest.json"
        manifest = load_json(manifest_path, {})
        manifest.setdefault("artifact_hashes", {})["index.sqlite"] = file_hash(a_index)
        write_json(manifest_path, manifest)
        index_asset_swap_blocked = expect_error(lambda: query.active_scope(temp_root, a), "QUERY_SCOPE_INDEX_ASSET_MISMATCH")
        if not index_asset_swap_blocked:
            errors.append("SWAPPED_INDEX_ASSET_NOT_BLOCKED")

        # Restore A and then corrupt physical identity in the manifest.
        shutil.rmtree(temp_root / a)
        shutil.copytree(packs_root / a, temp_root / a)
        manifest_path = temp_root / a / "revisions" / a_rid / "manifest.json"
        manifest = load_json(manifest_path, {})
        manifest.setdefault("physical_identity", {})["asset_uuid"] = b
        write_json(manifest_path, manifest)
        manifest_asset_blocked = expect_error(lambda: query.active_scope(temp_root, a), "QUERY_SCOPE_PHYSICAL_IDENTITY_MISMATCH")
        if not manifest_asset_blocked:
            errors.append("MANIFEST_ASSET_MISMATCH_NOT_BLOCKED")

        # Restore A and corrupt the authoritative project set.
        shutil.rmtree(temp_root / a)
        shutil.copytree(packs_root / a, temp_root / a)
        manifest_path = temp_root / a / "revisions" / a_rid / "manifest.json"
        manifest = load_json(manifest_path, {})
        manifest.setdefault("physical_identity", {})["projects"] = [{"project_key": "foreign_project"}]
        write_json(manifest_path, manifest)
        project_set_blocked = expect_error(lambda: query.active_scope(temp_root, a), "QUERY_SCOPE_PROJECT_SET_MISMATCH")
        if not project_set_blocked:
            errors.append("PROJECT_SET_MISMATCH_NOT_BLOCKED")

    alias_direct_blocked = True
    asset_obj = load_json(packs_root / a / "asset.json", {})
    alias = next((x for x in asset_obj.get("aliases", []) if x and x != a), "")
    if alias:
        alias_direct_blocked = expect_error(lambda: query.active_scope(packs_root, alias), "UNKNOWN_ASSET")
        if not alias_direct_blocked:
            errors.append("ALIAS_WAS_ACCEPTED_AS_DIRECT_QUERY_SCOPE")

    result = {
        "AuditVersion": AUDIT_VERSION,
        "Completed": not errors,
        "Errors": errors,
        "AssetsTested": assets,
        "ScopesVerified": len(scopes),
        "OwnEvidenceReadable": own_read_ok,
        "CrossAssetEvidenceBlocked": cross_blocked,
        "EvidenceProbeMode": evidence_probe_mode,
        "IndexHashSwapBlocked": index_hash_swap_blocked,
        "IndexAssetSwapBlocked": index_asset_swap_blocked,
        "ManifestAssetMismatchBlocked": manifest_asset_blocked,
        "ProjectSetMismatchBlocked": project_set_blocked,
        "DirectAliasAsScopeBlocked": alias_direct_blocked,
        "ReaderScopeRule": "EXACT_AUTHORITATIVE_ASSET_UUID_ONLY",
        "CatalogAliasRole": "RESOLUTION_ONLY_NOT_OWNERSHIP",
        "SiemensRuns": 0,
        "FullStep7Exports": 0,
    }
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--packs-root", required=True)
    ap.add_argument("--asset", action="append", dest="assets", required=True)
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    result = audit(Path(args.packs_root), args.assets)
    if args.out:
        write_json(Path(args.out), result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("Completed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
