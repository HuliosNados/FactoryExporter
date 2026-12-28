"""Folder-level binding of Subsystem 06 SSB records to DB images and TEMP bounds.

Implements SPEC.md L01/L03/L07/L09 on top of `impl.sub06_ssb.reader`, enforcing
exact DBT length checks for `MC5CODE`/`MC5LEN`, strict `SIZE_MISMATCH` and
`TEMP_OVERRUN` gates, and non-destructive error reporting when `strict=False`.
Zero imports from `research/`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from coordinator.native_reader.impl.sub06_ssb.reader import (
    MISSING,
    Invalid,
    _slots,
    memo,
    number,
    read_folder as read_ssb_folder,
)
from .initial import decode_init
from .layout import LayoutError, compute_layout, iter_leaves
from .values import read_value_at


def analyze_block(
    ssb_block: dict,
    *,
    image: bytes | None = None,
    loc_data_len: int | None = None,
    strict: bool = True,
) -> dict:
    """Attach layout and decoded initializers to one Subsystem 06 block record.

    Failure in non-strict mode preserves full access to the original `ssb`
    record and sets `layout_status = "FAILED"` (never marking partial output
    as complete, per SPEC.md preamble).
    """
    record = {
        "folder": ssb_block.get("folder"),
        "owner": ssb_block.get("owner"),
        "parent_slot": ssb_block.get("parent_slot"),
        "slot": ssb_block.get("slot"),
        "text_slot": ssb_block.get("text_slot"),
        "kind": ssb_block.get("kind"),
        "number": ssb_block.get("number"),
        "mode": ssb_block.get("mode"),
        "mode_name": ssb_block.get("mode_name"),
        "context": ssb_block.get("context"),
        "image_len": len(image) if image is not None else None,
        "loc_data_len": loc_data_len,
        "temp_extra_bytes": None,
        "layout_status": None,
        "layout": None,
        "initializers": {},
        "diagnostics": list(ssb_block.get("diagnostics", ())),
        "ssb": ssb_block,
    }

    try:
        layout = compute_layout(ssb_block)
        if layout["layout_status"] == "UNSUPPORTED_UDT_TEXT_ONLY":
            record["layout_status"] = "UNSUPPORTED_UDT_TEXT_ONLY"
            record["layout"] = layout
            return record

        kind = ssb_block["kind"]
        if kind == "DB" and image is not None:
            if layout["fixed_bytes"] != len(image):
                raise LayoutError("SIZE_MISMATCH", (layout["fixed_bytes"], len(image)))
        elif kind != "DB" and loc_data_len is not None:
            if layout["temp_bytes"] > loc_data_len:
                raise LayoutError("TEMP_OVERRUN", (layout["temp_bytes"], loc_data_len))
            extra = loc_data_len - layout["temp_bytes"]
            record["temp_extra_bytes"] = extra
            if extra > 0:
                record["diagnostics"].append("EXTRA_COMPILER_TEMP_BYTES")

        initializers = decode_init(ssb_block)
        for entry in initializers.values():
            for note in entry.get("diagnostics", ()):
                if note not in record["diagnostics"]:
                    record["diagnostics"].append(note)

        record["layout_status"] = "COMPLETE"
        record["layout"] = layout
        record["initializers"] = initializers
        return record
    except LayoutError as exc:
        if strict:
            raise
        record["layout_status"] = "FAILED"
        record["layout"] = None
        record["initializers"] = {}
        record["error_code"] = exc.code
        record["error_message"] = str(exc)
        record["diagnostics"].append(exc.code)
        return record


def extract_db_values(
    record: dict,
    image: bytes,
    *,
    max_leaves: int = 1_000_000,
) -> list[dict]:
    """Materialize source-tagged DB leaf values within an explicit leaf budget.

    Every returned entry separates the stored DB image (`image_value`,
    `source="DB_IMAGE"`) from any declared scalar initializer (`init_value`,
    `source="SSB_INIT"`). Never infers user field names from unverified text.
    """
    if record.get("layout_status") != "COMPLETE" or record.get("kind") != "DB":
        raise LayoutError("UNSUPPORTED_TEMPLATE", record.get("layout_status"))
    layout = record["layout"]
    if len(image) != layout["fixed_bytes"]:
        raise LayoutError("SIZE_MISMATCH", (layout["fixed_bytes"], len(image)))

    initializers = record.get("initializers", {})
    out: list[dict] = []
    for leaf in iter_leaves(layout["fixed_fields"], max_leaves=max_leaves):
        field = leaf["field"]
        img_val = read_value_at(field, image, leaf["bit_offset"])
        init_entry = initializers.get(leaf["ssb_start"])
        # Attach scalar init_value only when the initializer directly targets this scalar.
        init_val = init_entry if (init_entry and init_entry.get("type") != "ARRAY") else None
        out.append({
            "ssb_start": leaf["ssb_start"],
            "section": leaf["section"],
            "type": leaf["type"],
            "bit_offset": leaf["bit_offset"],
            "byte_offset": leaf["byte_offset"],
            "bit_in_byte": leaf["bit_in_byte"],
            "bit_size": leaf["bit_size"],
            "indices": [list(idx) for idx in leaf["indices"]],
            "inout_pointer": bool(field.get("inout_pointer")),
            "image_value": img_val,
            "init_value": init_val,
        })
    return out


def read_folder(
    folder: str | Path,
    *,
    strict: bool = True,
    include_image_bytes: bool = False,
) -> Iterator[dict]:
    """Yield one analyzed layout record per authoritatively bound block (L01).

    Exhaust the iterator to enforce Subsystem 06 orphan-subblock checks.
    """
    folder = Path(folder)
    try:
        slots = _slots(folder / "SUBBLK.DBF", {"MC5LEN", "LOCDATALEN", "MC5CODE"})
        dbt = (folder / "SUBBLK.DBT").read_bytes()
    except OSError as exc:
        raise Invalid(MISSING, folder) from exc

    for ssb_block in read_ssb_folder(folder, strict=strict):
        kind = ssb_block["kind"]
        image: bytes | None = None
        loc_data_len: int | None = None
        if kind != "UDT":
            slot = slots[ssb_block["slot"]]
            if kind == "DB":
                image = memo(
                    dbt,
                    number(slot["MC5CODE"] or "0"),
                    number(slot["MC5LEN"] or "0"),
                )
            else:
                loc_data_len = number(slot["LOCDATALEN"] or "0")

        record = analyze_block(
            ssb_block,
            image=image,
            loc_data_len=loc_data_len,
            strict=strict,
        )
        if include_image_bytes and image is not None:
            record["image_bytes"] = image
        yield record
