"""Classic v1 bit-level layout engine (SPEC.md L02-L06, PE-ICCAPX).

Contract and algorithm provenance:
- Width table `WIDTH_TABLE`: 33 x u16le at PE-ICCAPX 0x100C9D6C (queried at
  0x1001375B). Zero entries denote composite/reference/unused types resolved
  via L04-L06; unknown or unverified types never default to zero size.
- Placement and alignment: PE-ICCAPX 0x100170BE -> 0x100168D0 (align
  0x10016D49), 0x10013572, 0x1001240D, 0x1002E6FF.
- Structures and multi-instance pairs (L04): PE-ICCAPX 0x10013167, 0x10012F3C,
  0x100166DD, 0x1002DA27. An FB/SFB ref and its immediate expanded STRUCT form
  one logical field carrying both SSB offsets; missing or orphan expansions
  fail with `UNRESOLVED_REFERENCE`.
- Complex IN_OUT 48-bit pointer slots (L05): PE-ICCAPX 0x100122E0,
  0x10013174..0x100132D5, 0x1002DA27. Applies to top-level FB/SFB and DB
  modes 10/11 and fields inside an expanded instance STRUCT; never applies
  automatically to inner fields of an ordinary STRUCT. FC non-TEMP offsets
  are marked `CALL_MODEL_ONLY`.
- Arrays and strings (L06): PE-ICCAPX 0x10013167, 0x10012A2F, 0x100168D0,
  0x1002D535. Arrays are stored compactly as one element template plus bounds
  without materializing the Cartesian product during parsing.
"""

from __future__ import annotations

from itertools import product
from math import prod
from typing import Iterator, Sequence

from coordinator.native_reader.impl.sub06_ssb.parser import TYPES

# PE-ICCAPX 0x100C9D6C (33 x u16le, bit widths indexed by SSB wire type 0..32).
WIDTH_TABLE = (
    0, 1, 8, 8, 16, 16, 32, 32, 32, 16, 32, 32, 16, 0, 64, 0, 0,
    0, 0, 0, 48, 0, 80, 16, 16, 16, 16, 0, 16, 16, 0, 0, 16,
)
TYPE_WIDTH_BITS = {name: WIDTH_TABLE[i] for i, name in TYPES.items() if name != "-"}
COMPLEX_INOUT_TYPES = frozenset({"DATE_AND_TIME", "ARRAY", "STRUCT", "STRING"})
SECTION_ORDER = {"IN": 1, "OUT": 2, "RET_VAL": 2, "IN_OUT": 3, "STAT": 4, "TEMP": 5}
MAX_NESTING_DEPTH = 8
MAX_ARRAY_DIMS = 6
MAX_ARRAY_ELEMENTS = 65535
MIN_STRING_CAPACITY = 1
MAX_STRING_CAPACITY = 254


class LayoutError(ValueError):
    """Structured error carrying a SPEC-defined diagnostic code and location."""

    def __init__(self, code: str, location: object):
        self.code = code
        self.location = location
        super().__init__(f"{code} at {location}")


def aligned(value: int, unit: int = 16) -> int:
    """Round a non-negative bit offset/size up to a multiple of `unit`."""
    if unit <= 0:
        raise LayoutError("UNSUPPORTED_TEMPLATE", unit)
    return (value + unit - 1) // unit * unit


def _validate_bounds(bounds: Sequence[Sequence[int]], location: object) -> tuple[list[tuple[int, int]], list[int], int]:
    if not bounds or len(bounds) > MAX_ARRAY_DIMS:
        raise LayoutError("UNSUPPORTED_TEMPLATE", location)
    norm_bounds: list[tuple[int, int]] = []
    dims: list[int] = []
    total = 1
    for pair in bounds:
        if len(pair) != 2:
            raise LayoutError("UNSUPPORTED_TEMPLATE", location)
        lo, hi = int(pair[0]), int(pair[1])
        if lo < -32768 or hi > 32767 or lo > hi:
            raise LayoutError("UNSUPPORTED_TEMPLATE", location)
        span = hi - lo + 1
        total *= span
        if total > MAX_ARRAY_ELEMENTS:
            raise LayoutError("UNSUPPORTED_TEMPLATE", location)
        norm_bounds.append((lo, hi))
        dims.append(span)
    return norm_bounds, dims, total


def _layout_node(
    node: dict,
    *,
    instance: bool,
    depth: int,
    base_bit: int | None,
    in_array_template: bool = False,
) -> tuple[int, dict]:
    """Compute bit size and compact layout metadata for one declaration node."""
    start = node.get("start", 0)
    if depth > MAX_NESTING_DEPTH:
        raise LayoutError("NESTING_DEPTH_EXCEEDED", start)
    kind = node.get("type")
    if kind not in TYPE_WIDTH_BITS:
        raise LayoutError("UNSUPPORTED_TEMPLATE", start)

    section = node.get("section")
    if section not in SECTION_ORDER:
        raise LayoutError("UNSUPPORTED_TEMPLATE", start)

    # L05: complex IN_OUT occupies a 48-bit raw pointer slot in instance context.
    if instance and section == "IN_OUT" and kind in COMPLEX_INOUT_TYPES:
        return 48, {
            "ssb_start": start,
            "section": section,
            "type": kind,
            "bit_size": 48,
            "inout_pointer": True,
        }

    if kind == "STRING":
        capacity = node.get("capacity")
        if not isinstance(capacity, int) or not (MIN_STRING_CAPACITY <= capacity <= MAX_STRING_CAPACITY):
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)
        size = (capacity + 2) * 8
        return size, {
            "ssb_start": start,
            "section": section,
            "type": "STRING",
            "capacity": capacity,
            "bit_size": size,
        }

    if kind == "STRUCT":
        children = node.get("children")
        if not children:
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)
        expanded = bool(node.get("expanded"))
        if in_array_template and expanded:
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)
        size, child_fields = _place_sequence(
            children,
            instance=expanded,
            depth=depth + 1,
            base_bit=base_bit,
        )
        return size, {
            "ssb_start": start,
            "section": section,
            "type": "STRUCT",
            "expanded": expanded,
            "bit_size": size,
            "fields": child_fields,
        }

    if kind == "ARRAY":
        if in_array_template:
            # L06: direct ARRAY OF ARRAY is explicitly outside the Classic v1 profile.
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)
        element = node.get("element")
        if not isinstance(element, dict):
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)
        elem_type = element.get("type")
        if elem_type in ("ARRAY", "FB", "SFB") or element.get("expanded"):
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)

        norm_bounds, dims, total_count = _validate_bounds(node.get("bounds", ()), start)
        elem_size, elem_layout = _layout_node(
            element,
            instance=False,
            depth=depth + 1,
            base_bit=None,
            in_array_template=True,
        )
        if elem_type == "BOOL":
            row_stride = aligned(dims[-1], 8)
            raw_bits = prod(dims[:-1]) * row_stride
            total_bits = raw_bits + raw_bits % 16
            elem_stride: int | None = None
            bool_row_stride: int | None = row_stride
        else:
            stride = aligned(elem_size, 16) if elem_type == "STRING" else elem_size
            raw_bits = total_count * stride
            total_bits = raw_bits + raw_bits % 16
            elem_stride = stride
            bool_row_stride = None
        return total_bits, {
            "ssb_start": start,
            "section": section,
            "type": "ARRAY",
            "bounds": norm_bounds,
            "element_count": total_count,
            "bit_size": total_bits,
            "element_stride_bits": elem_stride,
            "bool_row_stride_bits": bool_row_stride,
            "element": elem_layout,
        }

    width = TYPE_WIDTH_BITS[kind]
    if not width:
        raise LayoutError("UNSUPPORTED_TEMPLATE", start)
    return width, {
        "ssb_start": start,
        "section": section,
        "type": kind,
        "bit_size": width,
    }


def _place_sequence(
    nodes: Sequence[dict],
    *,
    instance: bool,
    depth: int,
    base_bit: int | None,
) -> tuple[int, list[dict]]:
    """Place sibling nodes in a local zero-based container (L03-L05)."""
    if depth > MAX_NESTING_DEPTH:
        raise LayoutError("NESTING_DEPTH_EXCEEDED", nodes[0].get("start", 0) if nodes else 0)
    pos = 0
    last_rank = 0
    fields: list[dict] = []
    it = iter(nodes)
    for node in it:
        start = node.get("start", 0)
        kind = node.get("type")
        if kind not in TYPE_WIDTH_BITS:
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)
        section = node.get("section")
        if section not in SECTION_ORDER:
            raise LayoutError("UNSUPPORTED_TEMPLATE", start)

        # L04: FB/SFB ref + immediate expanded STRUCT = one logical field.
        ref_node: dict | None = None
        if kind in ("FB", "SFB"):
            expansion = next(it, None)
            if not expansion or expansion.get("type") != "STRUCT" or not expansion.get("expanded"):
                raise LayoutError("UNRESOLVED_REFERENCE", start)
            ref_node = node
            body = expansion
        else:
            if node.get("expanded"):
                raise LayoutError("UNRESOLVED_REFERENCE", start)
            body = node

        rank = SECTION_ORDER[section]
        width = TYPE_WIDTH_BITS[kind]
        alignment = 16 if (rank > last_rank or width >= 32 or width == 0) else width
        pos = aligned(pos, alignment)
        abs_bit = None if base_bit is None else base_bit + pos

        size, layout_entry = _layout_node(
            body,
            instance=instance,
            depth=depth,
            base_bit=abs_bit,
        )
        layout_entry["bit_offset"] = pos
        if abs_bit is not None:
            layout_entry["abs_bit_offset"] = abs_bit
        if ref_node is not None:
            layout_entry["ssb_start"] = ref_node["start"]
            layout_entry["expansion_ssb_start"] = body["start"]
            layout_entry["ref_type"] = ref_node["type"]
            layout_entry["target"] = ref_node["target"]
            layout_entry["section"] = ref_node["section"]

        fields.append(layout_entry)
        pos += size
        last_rank = rank

    return aligned(pos, 16), fields


def compute_layout(block: dict) -> dict:
    """Compute L01-L06 bit layout for one Subsystem 06 interface record.

    UDT records have no binary declaration tree and receive status
    `UNSUPPORTED_UDT_TEXT_ONLY` without fabricating a zero-byte image.
    """
    kind = block.get("kind")
    if kind == "UDT":
        return {
            "layout_status": "UNSUPPORTED_UDT_TEXT_ONLY",
            "area_role": "UDT_TEXT_ONLY",
            "instance_context": False,
            "fixed_bits": None,
            "fixed_bytes": None,
            "temp_bits": None,
            "temp_bytes": None,
            "fixed_fields": [],
            "temp_fields": [],
        }

    mode = block.get("mode")
    if kind == "DB" and mode not in (5, 10, 11, 12):
        raise LayoutError("UNSUPPORTED_TEMPLATE", f"DB mode {mode}")
    if kind not in ("DB", "OB", "FB", "FC", "SFB", "SFC"):
        raise LayoutError("UNSUPPORTED_TEMPLATE", f"kind {kind}")

    nodes = block.get("nodes", ())
    fixed_nodes = [n for n in nodes if n.get("section") != "TEMP"]
    temp_nodes = [n for n in nodes if n.get("section") == "TEMP"]
    instance_context = kind in ("FB", "SFB") or (kind == "DB" and mode in (10, 11))

    fixed_bits, fixed_fields = _place_sequence(
        fixed_nodes,
        instance=instance_context,
        depth=0,
        base_bit=0,
    )
    temp_bits, temp_fields = _place_sequence(
        temp_nodes,
        instance=False,
        depth=0,
        base_bit=0,
    )

    if kind == "DB":
        role = "DB_IMAGE"
    elif kind in ("FB", "SFB"):
        role = "INSTANCE_MODEL"
    elif kind == "FC":
        role = "CALL_MODEL_ONLY"
    else:
        role = "INTERFACE_MODEL"

    return {
        "layout_status": "COMPLETE",
        "area_role": role,
        "instance_context": instance_context,
        "fixed_bits": fixed_bits,
        "fixed_bytes": fixed_bits // 8,
        "temp_bits": temp_bits,
        "temp_bytes": temp_bits // 8,
        "fixed_fields": fixed_fields,
        "temp_fields": temp_fields,
    }


def array_element_offset(array_field: dict, indices: Sequence[int]) -> int:
    """Return bit offset of one element inside an ARRAY layout, checking bounds (L06)."""
    if array_field.get("type") != "ARRAY" or array_field.get("inout_pointer"):
        raise LayoutError("UNSUPPORTED_TEMPLATE", array_field.get("ssb_start", 0))
    bounds = array_field["bounds"]
    if len(indices) != len(bounds):
        raise LayoutError("INDEX_OUT_OF_BOUNDS", indices)
    rel: list[int] = []
    dims: list[int] = []
    for idx, (lo, hi) in zip(indices, bounds):
        if not isinstance(idx, int) or isinstance(idx, bool) or not (lo <= idx <= hi):
            raise LayoutError("INDEX_OUT_OF_BOUNDS", (idx, (lo, hi)))
        rel.append(idx - lo)
        dims.append(hi - lo + 1)

    if array_field["element"]["type"] == "BOOL":
        row_index = 0
        for r, d in zip(rel[:-1], dims[:-1]):
            row_index = row_index * d + r
        return row_index * array_field["bool_row_stride_bits"] + rel[-1]

    flat = 0
    for r, d in zip(rel, dims):
        flat = flat * d + r
    return flat * array_field["element_stride_bits"]


def iter_leaves(
    fields: Sequence[dict],
    *,
    base_bit: int = 0,
    max_leaves: int = 1_000_000,
) -> Iterator[dict]:
    """Bounded leaf address iterator (explicit opt-in materialization, L06).

    Yields one dict per scalar or uninterpreted 48-bit IN_OUT pointer slot:
    `{ssb_start, section, type, bit_offset, byte_offset, bit_in_byte, bit_size,
    indices, field}`. Never dereferences complex IN_OUT slots.
    """
    budget = [max_leaves]

    def emit(field: dict, bit_pos: int, indices: tuple[tuple[int, ...], ...]) -> Iterator[dict]:
        budget[0] -= 1
        if budget[0] < 0:
            raise LayoutError("LEAF_BUDGET_EXCEEDED", max_leaves)
        if field.get("inout_pointer"):
            byte_off, bit_in = divmod(bit_pos, 8)
            yield {
                "ssb_start": field["ssb_start"],
                "section": field["section"],
                "type": field["type"],
                "bit_offset": bit_pos,
                "byte_offset": byte_off,
                "bit_in_byte": bit_in,
                "bit_size": field["bit_size"],
                "indices": indices,
                "field": field,
            }
            return

        kind = field["type"]
        if kind == "STRUCT":
            for child in field["fields"]:
                yield from emit(child, bit_pos + child["bit_offset"], indices)
            return

        if kind == "ARRAY":
            ranges = [range(lo, hi + 1) for lo, hi in field["bounds"]]
            elem = field["element"]
            for idx in product(*ranges):
                offset = array_element_offset(field, idx)
                yield from emit(elem, bit_pos + offset, indices + (idx,))
            return

        byte_off, bit_in = divmod(bit_pos, 8)
        yield {
            "ssb_start": field["ssb_start"],
            "section": field["section"],
            "type": kind,
            "bit_offset": bit_pos,
            "byte_offset": byte_off,
            "bit_in_byte": bit_in,
            "bit_size": field["bit_size"],
            "indices": indices,
            "field": field,
        }

    for field in fields:
        yield from emit(field, base_bit + field["bit_offset"], ())
