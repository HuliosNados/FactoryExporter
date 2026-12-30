"""Unified read-only Classic v1 Reader facade orchestrating `impl/sub01..sub12`.

Zero imports from `research/` or `valid/`, zero embedded DLL tables, zero writes
to project directories. Preserves provenance, subsystem diagnostics, and
distinctions between:
- binary SSB structure (`sub06`) vs Sub08-gated text names (`sub08`/`sub10`),
- stored `DB_IMAGE` values vs declared `SSB_INIT` initializers (`sub07`),
- machine MC7 (`sub09`) vs reduced symbolic STL (`sub10`) vs canonical LAD/FBD
  trees (`sub11`) vs `group2`/UDA/`s7asrcom` metadata and texts (`sub12`).
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from coordinator.native_reader.impl.sub02_object_model import MetadataCatalog, ObjectModelReader
from coordinator.native_reader.impl.sub03_netpro import with_netpro
from coordinator.native_reader.impl.sub05_symbols import with_symbols
from coordinator.native_reader.impl.sub06_ssb import Invalid
from coordinator.native_reader.impl.sub07_layout import LayoutError, extract_db_values, read_folder as read_layout_folder
from coordinator.native_reader.impl.sub08_deps import DepsError, read_folder as read_deps_folder
from coordinator.native_reader.impl.sub09_mc7 import MC7Error, read_folder as read_mc7_folder
from coordinator.native_reader.impl.sub10_call import CallError, read_folder as read_call_folder
from coordinator.native_reader.impl.sub11_lad import (
    EXECUTABLE_KINDS as LAD_EXECUTABLE_KINDS,
    LADError,
    build_folder_context,
    read_folder as read_lad_folder,
)
from coordinator.native_reader.impl.sub12_sources import (
    SrcError,
    read_folder as read_sources_folder,
    read_project_sources,
)

from .binding import FolderBinding, bind_project_folders
from .contract import (
    FROZEN_BASELINE,
    PROFILE_ID,
    READER_STATUS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    SCOPE_BOUNDARIES,
    SUBSYSTEM_MANIFEST,
    PackError,
    ReadOptions,
)

_KIND_ORDER = {"OB": 0, "FB": 1, "FC": 2, "SFC": 3, "SFB": 4, "DB": 5, "UDT": 6, "VAT": 7}


def _block_sort_key(key: tuple[str, int]) -> tuple[int, str, int]:
    return (_KIND_ORDER.get(key[0], 99), key[0], key[1])


def _sanitize_ssb(ssb: dict[str, Any], *, include_nodes: bool, include_text_hex: bool) -> dict[str, Any]:
    """Convert a `sub06_ssb` record to strict JSON without leaking raw `bytes`."""
    raw_text = ssb.get("text") or b""
    out: dict[str, Any] = {
        "owner": ssb.get("owner"),
        "parent_slot": ssb.get("parent_slot"),
        "slot": ssb.get("slot"),
        "text_slot": ssb.get("text_slot"),
        "mode": ssb.get("mode"),
        "mode_name": ssb.get("mode_name"),
        "context": ssb.get("context"),
        "has_group1_text": bool(raw_text),
        "group1_text_len": len(raw_text),
        "nodes_count": len(ssb.get("nodes", ())),
        "diagnostics": list(ssb.get("diagnostics", ())),
    }
    if "stub_hex" in ssb:
        out["stub_hex"] = ssb["stub_hex"]
    if include_nodes:
        out["nodes"] = ssb.get("nodes", [])
    if include_text_hex and raw_text:
        out["group1_text_hex"] = raw_text.hex()
    return out


def _summarize_layout(
    rec: dict[str, Any],
    *,
    include_fields: bool,
    include_db_values: bool,
    max_db_leaves: int,
) -> dict[str, Any]:
    """Serialize `sub07_layout` record cleanly, keeping `DB_IMAGE` and `SSB_INIT` distinct."""
    layout = rec.get("layout")
    out: dict[str, Any] = {
        "layout_status": rec.get("layout_status"),
        "image_len": rec.get("image_len"),
        "loc_data_len": rec.get("loc_data_len"),
        "temp_extra_bytes": rec.get("temp_extra_bytes"),
        "fixed_bytes": layout.get("fixed_bytes") if isinstance(layout, dict) else None,
        "temp_bytes": layout.get("temp_bytes") if isinstance(layout, dict) else None,
        "initializers_count": len(rec.get("initializers", ())),
        "diagnostics": list(rec.get("diagnostics", ())),
    }
    if rec.get("error_code"):
        out["error_code"] = rec["error_code"]
        out["error_message"] = rec.get("error_message", "")
    if include_fields and isinstance(layout, dict):
        out["fixed_fields"] = layout.get("fixed_fields", [])
        out["temp_fields"] = layout.get("temp_fields", [])
        out["initializers"] = rec.get("initializers", {})
    if include_db_values and rec.get("kind") == "DB" and rec.get("layout_status") == "COMPLETE":
        image = rec.get("image_bytes")
        if isinstance(image, (bytes, bytearray)):
            out["db_values"] = extract_db_values(rec, bytes(image), max_leaves=max_db_leaves)
    return out


def _summarize_deps(dep: dict[str, Any], *, include_lists: bool) -> dict[str, Any]:
    """Serialize `sub08_deps` timestamps, version gates, `group8` lists, and `list3` refs."""
    # Sub08 always emits both keys, including empty collections. Missing keys
    # indicate a contract mismatch, never a block with zero dependencies.
    g8 = dep["group8_lists"]
    nested = dep["nested_refs"]
    addinfo = dep.get("group1_addinfo") or {}
    out: dict[str, Any] = {
        "timestamps": dep.get("timestamps"),
        "has_group8": bool(dep.get("has_group8")),
        "group8_list_counts": {
            k: len(v["entries"]) for k, v in sorted(g8.items())
        },
        "addinfo_state": addinfo.get("state"),
        "list3_count": len(addinfo.get("refs", ())),
        "db_relation": dep.get("db_relation"),
        "nested_gates_count": len(nested),
        "diagnostics": list(dep.get("diagnostics", ())),
    }
    if include_lists:
        out["group8"] = g8
        out["list3_refs"] = addinfo.get("refs", [])
        out["nested_gates"] = nested
    return out


def _summarize_code(
    mc7: dict[str, Any] | None,
    call: dict[str, Any] | None,
    lad: dict[str, Any] | None,
    src: dict[str, Any] | None,
    *,
    opts: ReadOptions,
) -> dict[str, Any] | None:
    """Assemble executable-block views (`sub09` + `sub10` + `sub11` + `sub12` labels/comments)."""
    if mc7 is None and call is None and lad is None:
        return None
    out: dict[str, Any] = {}
    if mc7 is not None:
        mc7_out: dict[str, Any] = {
            "blklang": mc7.get("blklang"),
            "password_protected": bool(mc7.get("password_protected")),
            "mc5_len": mc7.get("mc5_len"),
            "body_len": mc7.get("body_len"),
            "trailing_be": bool(mc7.get("trailing_be")),
            "networks_count": mc7.get("networks_count"),
            "insns_count": mc7.get("insns_count"),
            "jumps_count": len(mc7.get("jumps", ())),
            "jump_bijection_ok": bool(mc7.get("jump_bijection_ok")),
            "call_700b_count": mc7.get("call_700b_count"),
            "call_700b_params_count": mc7.get("call_700b_params_count"),
            "diagnostics": list(mc7.get("diagnostics", ())),
        }
        if opts.include_mc7_instructions:
            mc7_out["networks"] = mc7.get("networks", [])
            mc7_out["jumps"] = mc7.get("jumps", [])
            mc7_out["addinfo"] = mc7.get("addinfo")
        out["mc7"] = mc7_out

    if call is not None:
        call_out: dict[str, Any] = {
            "g1_addinfo_state": call.get("g1_addinfo_state"),
            "g1_exact_eof": bool(call.get("g1_exact_eof")),
            "has_list1_payload": bool(call.get("has_list1_payload")),
            "list1_fresh": call.get("list1_fresh"),
            "list1_nets_count": call.get("list1_nets_count"),
            "list1_calls_count": call.get("list1_calls_count"),
            "list1_params_count": call.get("list1_params_count"),
            "list2_blobs_count": call.get("list2_blobs_count"),
            "list2_entries_count": call.get("list2_entries_count"),
            "list2_fresh": call.get("list2_fresh"),
            "bld_envelopes_counts": call.get("bld_envelopes_counts", {}),
            "nested_bld11_count": call.get("nested_bld11_count", 0),
            "params_700b_counts": call.get("params_700b_counts", {}),
            "list1_vs_mc7_counts": call.get("list1_vs_mc7_counts", {}),
            "macro_counts": call.get("macro_counts", {}),
            "opn40_flags_count": call.get("opn40_flags_count", 0),
            "lang": opts.lang,
            "diagnostics": list(call.get("diagnostics", ())),
        }
        if opts.include_stl and "stl" in call:
            call_out["stl"] = call["stl"]
        if opts.include_call_details and "networks" in call:
            call_out["networks"] = call["networks"]
        out["call_stl"] = call_out

    if lad is not None:
        lad_out: dict[str, Any] = {
            "blklang": lad.get("blklang"),
            "temp_bits": lad.get("temp_bits"),
            "networks_count": lad.get("networks_count"),
            "converted_count": lad.get("converted_count"),
            "stl_fallback_count": lad.get("stl_fallback_count"),
            "markers": lad.get("markers", {}),
            "categories": lad.get("categories", {}),
            "ops_histogram": lad.get("ops_histogram", {}),
            "fallback_codes": lad.get("fallback_codes", {}),
            "diagnostics": list(lad.get("diagnostics", ())),
        }
        if opts.verify_roundtrip:
            lad_out["roundtrip_exact_count"] = lad.get("roundtrip_exact_count", 0)
            lad_out["roundtrip_normalized_count"] = lad.get("roundtrip_normalized_count", 0)
            lad_out["roundtrip_failed_count"] = lad.get("roundtrip_failed_count", 0)
            lad_out["idempotent_ok_count"] = lad.get("idempotent_ok_count", 0)
            lad_out["idempotent_fail_count"] = lad.get("idempotent_fail_count", 0)
        if opts.include_lad_trees and "networks" in lad:
            lad_out["networks"] = lad["networks"]
        out["lad_fbd"] = lad_out

    if src is not None:
        if "resolved_labels_by_net" in src:
            out["resolved_labels_by_net"] = src["resolved_labels_by_net"]
            out["resolved_labels_map"] = src.get("resolved_labels_map")
        if opts.include_group2_details and "g2_networks" in src:
            out["g2_networks"] = src["g2_networks"]
    return out


def _summarize_metadata(src: dict[str, Any] | None, *, opts: ReadOptions) -> dict[str, Any] | None:
    """Serialize `sub12_sources` header, UDA, block title/comment, and gated decl comments."""
    if src is None:
        return None
    comment_lines = list(src.get("block_comment_lines", ()))
    block_comment = src.get("block_comment")
    if block_comment is None:
        block_comment = "\n".join(comment_lines)
    out: dict[str, Any] = {
        "header": src.get("header"),
        "uda_non_zero_ptr": bool(src.get("uda_non_zero_ptr")),
        "uda": src.get("uda", {}),
        "uda_escaped": src.get("uda_escaped", {}),
        "has_group2": bool(src.get("has_g2")),
        "g2_subblktyp": src.get("g2_subblktyp"),
        "t1_match": src.get("t1_match"),
        "block_title": src.get("title", ""),
        "block_comment": block_comment,
        "block_comment_lines": comment_lines,
        "g2_networks_count": src.get("g2_networks_count", 0),
        "g2_labels_count": src.get("g2_labels_count", 0),
        "nonempty_net_titles": src.get("g2_nonempty_net_titles", 0),
        "nonempty_net_comments": src.get("g2_nonempty_net_comments", 0),
        "stmt_counts": src.get("stmt_record_kinds", {}),
        "raw_preserved_subblks": list(src.get("raw_preserved_subblks", ())),
        "diagnostics": list(src.get("diagnostics", ())),
    }
    if opts.include_decl_comments:
        out["decl_comments"] = src.get("decl_comments")
        out["decl_comments_gated"] = src.get("decl_comments_gated")
    return out


def read_folder(
    folder: str | Path,
    *,
    options: ReadOptions | None = None,
    smap: dict[tuple[int, int, int, int], str] | None = None,
    sym_by_name: dict[str, str] | None = None,
    sym_db_types: dict[int, tuple[str, int]] | None = None,
    block_symbols: dict[tuple[str, int], dict[str, Any]] | None = None,
    binding_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read one `ombstx/offline/<hex>` folder across Subsystems 04, 06–12 into a unified dict."""
    opts = options or ReadOptions.for_mode("standard")
    folder_path = Path(folder)
    if not folder_path.is_dir() or not (folder_path / "BAUSTEIN.DBF").is_file():
        raise PackError("INVALID_OFFLINE_FOLDER", str(folder_path))

    smap_eff = smap or {}
    sym_eff = sym_by_name or {}
    bsym_eff = block_symbols or {}
    bf = opts.block_filter

    folder_diagnostics: list[dict[str, Any]] = []
    _sub_errors = (Invalid, LayoutError, DepsError, MC7Error, CallError, LADError, SrcError, ValueError, KeyError, IndexError)

    def _record_sub_err(sub_id: str, exc: Exception) -> None:
        if opts.strict:
            raise exc
        folder_diagnostics.append({
            "subsystem": sub_id,
            "code": getattr(exc, "code", type(exc).__name__),
            "detail": str(exc),
        })

    # Sub 06 + Sub 07 (single pass over SSB + DB_IMAGE/LOCDATALEN).
    layout_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    try:
        for rec in read_layout_folder(
            folder_path,
            strict=opts.strict,
            include_image_bytes=opts.include_db_values,
        ):
            key = (rec["kind"], rec["number"])
            if bf is None or key == bf:
                layout_by_key[key] = rec
    except _sub_errors as exc:
        _record_sub_err("06/07", exc)

    # Sub 08 (dependencies, timestamps, group8, list3, structural SSB gates).
    deps_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    try:
        deps_report = read_deps_folder(folder_path, strict=opts.strict)
        deps_by_key = {
            (b["kind"], b["number"]): b
            for b in deps_report["blocks"]
            if bf is None or (b["kind"], b["number"]) == bf
        }
    except _sub_errors as exc:
        _record_sub_err("08", exc)

    # Sub 09 (MC7 / STL bytecode + jump bijection).
    mc7_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    if bf is None or bf[0] in ("OB", "FB", "FC", "SFC", "SFB"):
        try:
            mc7_report = read_mc7_folder(
                folder_path,
                strict=opts.strict,
                include_instructions=opts.include_mc7_instructions,
                include_stl=False,
                lang=opts.lang,
                block_filter=bf,
            )
            mc7_by_key = {(b["kind"], b["number"]): b for b in mc7_report["blocks"]}
        except _sub_errors as exc:
            _record_sub_err("09", exc)

    # Sub 10 (CALL reduction, parameter macros, audit-fixed DI & 0x40 OPN STL).
    call_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    call_data_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    # DB/UDT carry group1 ADDINFO even when no executable code is present.
    want_data = bf is None or bf[0] in ("DB", "UDT")
    if want_data or bf[0] in ("OB", "FB", "FC", "SFC", "SFB"):
        try:
            call_report = read_call_folder(
                folder_path,
                smap=smap_eff,
                sym_by_name=sym_eff,
                sym_db_types=sym_db_types,
                strict=opts.strict,
                include_details=opts.include_call_details,
                include_stl=opts.include_stl,
                include_data_blocks=want_data,
                resolve_operands=opts.resolve_operands,
                lang=opts.lang,
                block_filter=bf,
            )
            call_by_key = {(b["kind"], b["number"]): b for b in call_report["blocks"]}
            call_data_by_key = {
                (b["kind"], b["number"]): b for b in call_report.get("data_blocks", ())
            }
        except _sub_errors as exc:
            _record_sub_err("10", exc)

    # Sub 11 (LAD / FBD canonical tree_reparse/tree_parse + strict round-trip).
    lad_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    lad_stubs: dict[str, int] = {}
    if bf is None or bf[0] in LAD_EXECUTABLE_KINDS:
        try:
            ctx = build_folder_context(folder_path, smap=smap_eff, sym_by_name=sym_eff)
            lad_report = read_lad_folder(
                folder_path,
                ctx=ctx,
                smap=smap_eff,
                sym_by_name=sym_eff,
                lang=opts.lang,
                strict=opts.strict,
                include_trees=opts.include_lad_trees,
                verify_roundtrip=opts.verify_roundtrip,
                block_filter=bf,
            )
            lad_by_key = {(b["kind"], b["number"]): b for b in lad_report["blocks"]}
            lad_stubs = dict(lad_report.get("stubs_by_kind", {}))
        except _sub_errors as exc:
            _record_sub_err("11", exc)

    # Sub 12 (headers, UDA, group2 comments/labels, VAT/raw-preserved markers).
    src_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    try:
        src_report = read_sources_folder(
            folder_path,
            strict=opts.strict,
            include_details=opts.include_group2_details,
            include_decl_comments=opts.include_decl_comments,
            resolve_labels=opts.resolve_labels,
            block_filter=bf,
        )
        src_by_key = {(b["kind"], b["number"]): b for b in src_report["blocks"]}
    except _sub_errors as exc:
        _record_sub_err("12", exc)

    all_keys = sorted(
        set(layout_by_key) | set(deps_by_key) | set(mc7_by_key) | set(call_by_key)
        | set(lad_by_key) | set(src_by_key),
        key=_block_sort_key,
    )

    blocks_out: list[dict[str, Any]] = []
    counts_by_kind: Counter = Counter()
    folder_totals: Counter = Counter()

    for key in all_keys:
        kind, bnum = key
        lay_rec = layout_by_key.get(key)
        dep_rec = deps_by_key.get(key)
        mc7_rec = mc7_by_key.get(key)
        call_rec = call_by_key.get(key)
        call_data_rec = call_data_by_key.get(key)
        lad_rec = lad_by_key.get(key)
        src_rec = src_by_key.get(key)

        counts_by_kind[kind] += 1
        ssb_block = lay_rec.get("ssb") if lay_rec is not None else None

        blk_diags: list[dict[str, Any]] = []
        for sub_id, sub_obj in (
            ("06", ssb_block),
            ("07", lay_rec),
            ("08", dep_rec),
            ("09", mc7_rec),
            ("10", call_rec),
            ("11", lad_rec),
            ("12", src_rec),
        ):
            if sub_obj is None:
                continue
            for d in sub_obj.get("diagnostics", ()):
                entry = {"subsystem": sub_id, "detail": d}
                if entry not in blk_diags:
                    blk_diags.append(entry)

        # Accumulate authoritative per-folder summary counters.
        if ssb_block is not None and kind != "UDT":
            folder_totals["binary_ssb_blocks"] += 1
        if kind == "DB" and lay_rec is not None:
            folder_totals["db_blocks"] += 1
            if lay_rec.get("layout_status") == "COMPLETE":
                folder_totals["db_layout_complete"] += 1
        if dep_rec is not None:
            if dep_rec.get("has_group8"):
                folder_totals["group8_blocks"] += 1
            folder_totals["list3_refs"] += len((dep_rec.get("group1_addinfo") or {}).get("refs", ()))
        if mc7_rec is not None:
            folder_totals["executable_blocks"] += 1
            folder_totals["mc7_networks"] += mc7_rec.get("networks_count", 0)
            folder_totals["mc7_insns"] += mc7_rec.get("insns_count", 0)
            folder_totals["mc7_jumps"] += len(mc7_rec.get("jumps", ()))
        if call_rec is not None:
            folder_totals["list1_calls"] += call_rec.get("list1_calls_count", 0)
            folder_totals["list1_params"] += call_rec.get("list1_params_count", 0)
            folder_totals["opn40_flags"] += call_rec.get("opn40_flags_count", 0)
        if lad_rec is not None:
            folder_totals["lad_ob_fb_fc_blocks"] += 1
            folder_totals["lad_converted_nets"] += lad_rec.get("converted_count", 0)
            folder_totals["lad_stl_fallback_nets"] += lad_rec.get("stl_fallback_count", 0)
            if opts.verify_roundtrip:
                folder_totals["lad_roundtrip_exact"] += lad_rec.get("roundtrip_exact_count", 0)
                folder_totals["lad_roundtrip_normalized"] += lad_rec.get("roundtrip_normalized_count", 0)
                folder_totals["lad_roundtrip_failed"] += lad_rec.get("roundtrip_failed_count", 0)
                folder_totals["lad_idempotent_ok"] += lad_rec.get("idempotent_ok_count", 0)
                folder_totals["lad_idempotent_fail"] += lad_rec.get("idempotent_fail_count", 0)
        if src_rec is not None:
            folder_totals["sub12_headers"] += 1
            if src_rec.get("has_g2"):
                folder_totals["group2_blocks"] += 1
            if src_rec.get("uda_non_zero_ptr"):
                folder_totals["uda_blocks"] += 1
            if src_rec.get("uda"):
                folder_totals["uda_nonempty_blocks"] += 1

        block_entry: dict[str, Any] = {
            "identity": {
                "kind": kind,
                "number": bnum,
                "name": f"{kind}{bnum}",
                "folder_hex": folder_path.name.lower(),
                "owner": ssb_block.get("owner") if ssb_block is not None else None,
                "subblk_types": lad_rec.get("subblk_types") if lad_rec is not None else None,
                "symbol": bsym_eff.get(key),
            },
            "metadata": _summarize_metadata(src_rec, opts=opts),
            "interface": (
                _sanitize_ssb(
                    ssb_block,
                    include_nodes=opts.include_ssb_nodes,
                    include_text_hex=(opts.mode == "full"),
                )
                if ssb_block is not None
                else None
            ),
            "layout": (
                _summarize_layout(
                    lay_rec,
                    include_fields=opts.include_layout_fields,
                    include_db_values=opts.include_db_values,
                    max_db_leaves=opts.max_db_leaves,
                )
                if lay_rec is not None
                else None
            ),
            "dependencies": (
                _summarize_deps(dep_rec, include_lists=(opts.mode == "full"))
                if dep_rec is not None
                else None
            ),
            "code": _summarize_code(mc7_rec, call_rec, lad_rec, src_rec, opts=opts),
            "diagnostics": blk_diags,
        }
        # VAT has no executable section. Keep its group2 records under metadata.
        if opts.include_group2_details and block_entry["code"] is None and src_rec and src_rec.get("g2_networks"):
            block_entry["metadata"]["g2_networks"] = src_rec["g2_networks"]
        if call_data_rec is not None:
            block_entry["data_addinfo"] = call_data_rec
        blocks_out.append(block_entry)

    return {
        "folder_hex": folder_path.name.lower(),
        "binding": binding_meta,
        "summary": {
            "blocks_total": len(blocks_out),
            "blocks_by_kind": dict(sorted(counts_by_kind.items())),
            "lad_stubs_by_kind": lad_stubs,
            **dict(sorted(folder_totals.items())),
        },
        "blocks": blocks_out,
        "diagnostics": folder_diagnostics,
    }


class ClassicV1Reader:
    """Reusable read-only Classic v1 Reader facade sharing one `MetadataCatalog`."""

    def __init__(self, meta_root: str | Path, ser_file: str | Path) -> None:
        self.meta_root = Path(meta_root).resolve()
        self.ser_file = Path(ser_file).resolve()
        self.catalog = MetadataCatalog(self.meta_root, self.ser_file)
        self.object_reader = ObjectModelReader(self.catalog)

    def read_project(
        self,
        project: str | Path,
        *,
        options: ReadOptions | None = None,
        on_folder=None,
    ) -> dict[str, Any]:
        """Read one STEP 7 Classic `.s7p` project end-to-end across Subsystems 01–12."""
        opts = options or ReadOptions.for_mode("standard")
        proj_path = Path(project).resolve()
        if not proj_path.is_file():
            raise PackError("PROJECT_NOT_FOUND", str(proj_path))

        model = self.object_reader.read_project(proj_path)

        # Sub 02 + Sub 05 (symbols) + Sub 03 (NetPro) readable projection.
        if opts.include_symbols:
            view = with_symbols(model)
            symbol_catalog = view.get("symbol_catalog")
        else:
            view = model.to_readable_dict()
            symbol_catalog = None

        if opts.include_netpro:
            view = with_netpro(model, self.catalog, view=view)

        # Authoritative binding of programs -> offline folders -> symbol tables.
        program_bindings, folder_bindings = bind_project_folders(
            model, proj_path.parent, symbol_catalog
        )

        # Filter offline folders if requested.
        selected_folders: list[FolderBinding] = []
        for fb in folder_bindings:
            if opts.folder_filter is not None and fb.folder_hex != opts.folder_filter:
                continue
            selected_folders.append(fb)
        if opts.folder_filter is not None and not selected_folders:
            raise PackError("FOLDER_NOT_FOUND", f"{opts.folder_filter} in {proj_path.name}")

        # Read each selected offline folder across Sub 04, 06..12.
        folders_out: list[dict[str, Any]] = []
        project_diagnostics: list[dict[str, Any]] = []
        agg: Counter = Counter()
        agg_kinds: Counter = Counter()

        total_selected = len(selected_folders)
        for folder_index, fb in enumerate(selected_folders, 1):
            if on_folder is not None:
                on_folder(folder_index, total_selected, fb)
            try:
                f_payload = read_folder(
                    fb.path,
                    options=opts,
                    smap=fb.smap,
                    sym_by_name=fb.sym_by_name,
                    sym_db_types=fb.sym_db_types,
                    block_symbols=fb.block_symbols,
                    binding_meta=fb.to_meta_dict(),
                )
            except (PackError, Invalid, LayoutError, DepsError, MC7Error, CallError, LADError, SrcError) as exc:
                if opts.strict:
                    raise
                code = getattr(exc, "code", type(exc).__name__)
                project_diagnostics.append({
                    "subsystem": "PACK",
                    "folder_hex": fb.folder_hex,
                    "code": code,
                    "detail": str(exc),
                })
                f_payload = {
                    "folder_hex": fb.folder_hex,
                    "binding": fb.to_meta_dict(),
                    "summary": {"blocks_total": 0, "blocks_by_kind": {}},
                    "blocks": [],
                    "diagnostics": [{"subsystem": "PACK", "code": code, "detail": str(exc)}],
                }
            folders_out.append(f_payload)
            fs = f_payload["summary"]
            for k, v in fs.items():
                if k == "blocks_by_kind":
                    agg_kinds.update(v)
                elif isinstance(v, int):
                    agg[k] += v

        # Sub 12 project-level stored sources (`s7asrcom/` + RES 98<->99 symmetry).
        stored_sources: dict[str, Any] | None = None
        if opts.include_stored_sources:
            stored_sources = read_project_sources(
                proj_path,
                reader=self.object_reader,
                include_content=opts.include_source_text,
                strict=opts.strict,
            )

        object_model_section: dict[str, Any] = {"readable": view}
        if opts.include_hardware_raw:
            object_model_section["raw"] = model.to_dict()

        station_sym_statuses = Counter(
            st.get("symbol_status", "UNBOUND") for st in view.get("stations", ())
        )
        np_cat = view.get("netpro_catalog")
        netpro_summary = (
            {
                "schema": np_cat.get("schema"),
                "object_count": np_cat.get("object_count", 0),
                "subnets": len(np_cat.get("subnets", ())),
                "nodes": len(np_cat.get("nodes", ())),
                "profinet_summary": np_cat.get("profinet_summary", {}),
                "cpnadr_registered": (np_cat.get("cpnadr_summary") or {}).get("registered", 0),
            }
            if isinstance(np_cat, dict)
            else None
        )
        asr_containers = len((stored_sources or {}).get("containers", ()))
        asr_files = sum(
            len(c.get("sources", ())) for c in (stored_sources or {}).get("containers", ())
        )

        return {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "profile": PROFILE_ID,
            "reader_status": READER_STATUS,
            "frozen_baseline": FROZEN_BASELINE,
            "options": opts.to_dict(),
            "provenance": {
                "project": proj_path.name,
                "meta_root_name": self.meta_root.name,
                "ser_file_name": self.ser_file.name,
                "subsystems": SUBSYSTEM_MANIFEST,
                "boundaries": SCOPE_BOUNDARIES,
            },
            "summary": {
                "stations": len(view.get("stations", ())),
                "station_symbol_statuses": dict(sorted(station_sym_statuses.items())),
                "s7_programs": len(program_bindings),
                "symbol_tables": len((symbol_catalog or {}).get("tables", ())),
                "offline_folders_total": len(folder_bindings),
                "offline_folders_read": len(folders_out),
                "incomplete_graph": bool(view.get("incomplete_graph")),
                "out_of_scope_domains": list(view.get("out_of_scope_domains", ())),
                "netpro_summary": netpro_summary,
                "blocks_by_kind": dict(sorted(agg_kinds.items())),
                **dict(sorted(agg.items())),
                "s7asrcom_present": bool((stored_sources or {}).get("present")),
                "s7asrcom_res_verified": bool((stored_sources or {}).get("res_verified")),
                "s7asrcom_containers": asr_containers,
                "s7asrcom_files": asr_files,
            },
            "object_model": object_model_section,
            "program_bindings": program_bindings,
            "folders": folders_out,
            "stored_sources": stored_sources,
            "diagnostics": project_diagnostics,
        }

    def read_block(
        self,
        project: str | Path,
        kind: str,
        number: int,
        *,
        folder_hex: str | None = None,
        options: ReadOptions | None = None,
    ) -> dict[str, Any]:
        """Read one block `(kind, number)` from a `.s7p` project with full provenance.

        Fails closed with `AMBIGUOUS_BLOCK` if multiple offline folders in the
        same project define `(kind, number)` and `folder_hex` is omitted.
        """
        base = options or ReadOptions.for_mode("standard")
        opts = ReadOptions(
            **{
                **{k: getattr(base, k) for k in base.__dataclass_fields__},
                "folder_filter": folder_hex if folder_hex is not None else base.folder_filter,
                "block_filter": (kind.upper(), int(number)),
                "include_stored_sources": False,
            }
        )
        proj = self.read_project(project, options=opts)
        matches = [
            (f["folder_hex"], f["binding"], blk)
            for f in proj["folders"]
            for blk in f["blocks"]
        ]
        if not matches:
            raise PackError("BLOCK_NOT_FOUND", f"{kind.upper()}{number} in {Path(project).name}")
        if len(matches) > 1:
            fhexes = [m[0] for m in matches]
            raise PackError(
                "AMBIGUOUS_BLOCK",
                f"{kind.upper()}{number} found in multiple folders {fhexes}; specify folder_hex",
            )
        fhex, binding, blk = matches[0]
        return {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "profile": PROFILE_ID,
            "reader_status": READER_STATUS,
            "frozen_baseline": FROZEN_BASELINE,
            "project": proj["provenance"]["project"],
            "folder_hex": fhex,
            "binding": binding,
            "block": blk,
        }


def read_project(
    project: str | Path,
    meta_root: str | Path,
    ser_file: str | Path,
    *,
    options: ReadOptions | None = None,
) -> dict[str, Any]:
    """One-shot helper to read a Classic `.s7p` project across all 12 subsystems."""
    return ClassicV1Reader(meta_root, ser_file).read_project(project, options=options)


def read_block(
    project: str | Path,
    meta_root: str | Path,
    ser_file: str | Path,
    kind: str,
    number: int,
    *,
    folder_hex: str | None = None,
    options: ReadOptions | None = None,
) -> dict[str, Any]:
    """One-shot helper to read a single block `(kind, number)` from a Classic `.s7p`."""
    return ClassicV1Reader(meta_root, ser_file).read_block(
        project, kind, number, folder_hex=folder_hex, options=options
    )
