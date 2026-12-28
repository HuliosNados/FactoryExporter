"""Bounded SSB initialization stream decoder (SPEC.md L07-L08, PE-ICCAPX).

Contract and algorithm provenance:
- Pre-order physical declaration walk: PE-ICCAPX 0x10028FE3, 0x10029110,
  0x10029954, 0x10029A94, 0x10029B67, 0x10029BF5, 0x1002C304. Only nodes
  with `flags & 8` consume bytes; SSB tail padding (`pad_hex`) is excluded.
- Repeat lists for ARRAY: PE-ICCAPX 0x10029364, 0x10029498, 0x10029660,
  0x100148FC, 0x10020ACB, 0x1002D535. Stored compactly without expanding
  repeat counts in memory. Multiple groups, non-unit repeats, or nested
  marker-1 lists are tagged `STATIC_ONLY`.
- Direct explicit STRUCT initializers (including as ARRAY repeat elements) are
  rejected with `UNSUPPORTED_INIT` (0x100296F2 -> 0x10013C53, 0x10020C7F).
"""

from __future__ import annotations

from typing import Iterator

from .layout import MAX_NESTING_DEPTH, TYPE_WIDTH_BITS, LayoutError, _validate_bounds
from .values import decode_value

MAX_REPEAT_NODES = 255
MAX_REPEAT_COUNT = 65535


def _walk_declarations(nodes: list[dict]) -> Iterator[dict]:
    for node in nodes:
        yield node
        if "element" in node:
            yield from _walk_declarations([node["element"]])
        if "children" in node:
            yield from _walk_declarations(node["children"])


class _InitStream:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, width: int) -> bytes:
        start = self.pos
        if width < 0 or start + width > len(self.data):
            raise LayoutError("INIT_SHORT", start)
        self.pos += width
        return self.data[start:self.pos]

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return int.from_bytes(self.take(2), "little")

    def read_scalar_raw(self, node: dict) -> bytes:
        kind = node.get("type")
        start = node.get("start", self.pos)
        if kind == "STRUCT" or kind == "ARRAY":
            raise LayoutError("UNSUPPORTED_INIT", start)
        if kind == "STRING":
            header = self.take(2)
            capacity = node.get("capacity")
            if not isinstance(capacity, int) or header[1] > capacity:
                raise LayoutError("UNSUPPORTED_INIT", start)
            return header + self.take(header[1])
        width = TYPE_WIDTH_BITS.get(kind, 0)
        if not width:
            raise LayoutError("UNSUPPORTED_INIT", start)
        return self.take(max(1, width // 8))

    def read_array_list(self, element: dict, limit: int, depth: int = 0) -> dict:
        """Read one compact repeat list without materializing repeats (L08)."""
        if depth > MAX_NESTING_DEPTH:
            raise LayoutError("INVALID_INIT_REPEAT", self.pos)
        if element.get("type") in ("STRUCT", "ARRAY", "FB", "SFB"):
            raise LayoutError("UNSUPPORTED_INIT", element.get("start", self.pos))

        remaining = self.u16()
        if not (1 <= remaining <= MAX_REPEAT_NODES):
            raise LayoutError("INVALID_INIT_REPEAT", self.pos - 2)

        items: list[dict] = []
        markers: list[int] = []
        size = 0
        has_non_unit_repeat = False
        has_nested = False

        while remaining:
            marker_pos = self.pos
            marker = self.u8()
            markers.append(marker)
            if marker == 0:
                count = self.u8()
                if not (1 <= count <= remaining):
                    raise LayoutError("INVALID_INIT_REPEAT", marker_pos)
                remaining -= count
                for _ in range(count):
                    repeat = self.u16()
                    if not (1 <= repeat <= MAX_REPEAT_COUNT):
                        raise LayoutError("INVALID_INIT_REPEAT", self.pos - 2)
                    if repeat != 1:
                        has_non_unit_repeat = True
                    raw = self.read_scalar_raw(element)
                    decoded = decode_value(element, raw, source="SSB_INIT")
                    items.append({"kind": "scalar", "repeat": repeat, "value": decoded})
                    size += repeat
            elif marker == 1:
                has_nested = True
                remaining -= 1
                repeat = self.u16()
                if not (1 <= repeat <= MAX_REPEAT_COUNT):
                    raise LayoutError("INVALID_INIT_REPEAT", self.pos - 2)
                if repeat != 1:
                    has_non_unit_repeat = True
                child = self.read_array_list(element, limit, depth + 1)
                if child["static_only"]:
                    has_nested = True
                items.append({"kind": "list", "repeat": repeat, "list": child})
                size += repeat * child["initialized_count"]
            else:
                raise LayoutError("INVALID_INIT_REPEAT", marker_pos)

            if size > limit:
                raise LayoutError("INVALID_INIT_REPEAT", self.pos)

        static_only = len(markers) > 1 or has_nested or has_non_unit_repeat
        diagnostics = ["STATIC_ONLY"] if static_only else []
        return {
            "source": "SSB_INIT",
            "type": "ARRAY",
            "declared_count": limit,
            "initialized_count": size,
            "partial": size < limit,
            "markers": markers,
            "static_only": static_only,
            "diagnostics": diagnostics,
            "items": items,
        }


def decode_init(block: dict) -> dict[int, dict]:
    """Decode all explicit SSB initializers keyed by physical declaration offset.

    Returns `{ssb_start: decoded_entry}` where every entry carries explicit
    `source="SSB_INIT"` provenance. Absence of a key means no explicit
    initializer was declared (never equated to a stored DB image value).
    """
    if block.get("kind") == "UDT":
        return {}

    init_hex = block.get("init_hex", "")
    init_len = block.get("init_len", 0)
    try:
        data = bytes.fromhex(init_hex)
    except ValueError as exc:
        raise LayoutError("INIT_SHORT", 0) from exc
    if len(data) != init_len:
        raise LayoutError("INIT_SHORT" if len(data) < init_len else "INIT_TRAILING", len(data))

    stream = _InitStream(data)
    result: dict[int, dict] = {}
    for node in _walk_declarations(block.get("nodes", [])):
        if not (node.get("flags", 0) & 8):
            continue
        start = node["start"]
        kind = node["type"]
        if kind == "STRUCT":
            raise LayoutError("UNSUPPORTED_INIT", start)
        if kind == "ARRAY":
            bounds = node.get("bounds", ())
            if not bounds:
                raise LayoutError("UNSUPPORTED_INIT", start)
            _, _, limit = _validate_bounds(bounds, start)
            entry = stream.read_array_list(node["element"], limit)
            entry["ssb_start"] = start
            result[start] = entry
        else:
            raw = stream.read_scalar_raw(node)
            decoded = decode_value(node, raw, source="SSB_INIT")
            decoded["ssb_start"] = start
            result[start] = decoded

    if stream.pos != len(data):
        raise LayoutError("INIT_TRAILING", stream.pos)
    return result
