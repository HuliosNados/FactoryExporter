"""Classic v1 binary declarations. See SPEC-06-04..12 (PE-ICCAPX).

Offsets are absolute in SSBPART, end exclusive. Keep physical records,
including the expanded instance following an FB/SFB. Never decode init here.
"""
from struct import unpack_from

TYPES = dict(enumerate("""
- BOOL BYTE CHAR WORD INT DWORD DINT REAL DATE TIME_OF_DAY TIME S5TIME -
DATE_AND_TIME - ARRAY STRUCT - STRING POINTER FB ANY BLOCK_FB BLOCK_FC
BLOCK_DB BLOCK_SDB SFB COUNTER TIMER
""".split()))
SECTIONS = ("", "IN", "OUT", "IN_OUT", "STAT", "TEMP", "RET_VAL")
MODES = {5: "SHARED_DB", 10: "INSTANCE_DB_FB", 11: "INSTANCE_DB_SFB", 12: "UDT_DB"}
HEADER = "CORRUPT_SSB_HEADER_OR_LEN"
SHORT = "CORRUPT_SSB_TRUNCATED_OR_TRAILING"


class Invalid(ValueError):
    def __init__(self, code, location):
        self.code = code
        super().__init__(f"{code} at {location}")


class _Stream:
    def __init__(self, data, strict):
        self.data = data
        self.pos = 7
        self.strict = strict
        self.notes = []

    def take(self, n):
        pos = self.pos
        if pos + n > len(self.data):
            raise Invalid(SHORT, pos)
        self.pos += n
        return self.data[pos:self.pos]

    def byte(self):
        return self.take(1)[0]

    def warn(self, code, pos):
        if self.strict:
            raise Invalid(code, pos)
        self.notes.append(code)

    def sequence(self, depth=0, count=None, physical=False):
        # A normal STRUCT counts a reference plus its expansion as one.
        # An expanded STRUCT counts both. Never borrow a sibling beyond its count.
        items = []
        previous_ref = False
        last = 0
        while (self.pos < len(self.data) if count is None else count > 0):
            node = self.item(depth, previous_ref)
            if count is not None:
                count -= 1
                if not physical and node["type"] == "SFB":
                    self.warn("SFB_ORDINARY_STRUCT_ASYMMETRY", node["start"])
            else:
                section = node["section"]
                rank = 2 if section == "RET_VAL" else SECTIONS.index(section)
                if rank < last:
                    self.warn("OUT_OF_ORDER_SECTION", node["start"])
                last = rank
            items.append(node)
            previous_ref = "target" in node
            if (previous_ref and count is not None and not physical
                    and self.data[self.pos:self.pos + 1] == b"\x11"):
                items.append(self.item(depth, True))
                previous_ref = False
        return items

    def item(self, depth, after_ref):
        start = self.pos
        if depth > 8:
            raise Invalid("NESTING_DEPTH_EXCEEDED", start)
        code = self.byte()
        name = TYPES.get(code, "-")
        if name == "-":
            raise Invalid("UNSUPPORTED_SSB_TYPE_CODE", start)
        if code in (21, 27):
            return dict(start=start, type=name, section="STAT",
                        target=int.from_bytes(self.take(2), "little"), end=self.pos)
        flags = self.byte()
        section = flags & 7
        if flags & 224:
            raise Invalid(HEADER, start)
        if not 1 <= section <= 6:
            raise Invalid("INVALID_SECTION_CODE", start)
        # SPEC-06-09. STRUCT and parameter types carry class bit 0x20.
        if flags & 8 and (section == 5 or code == 17 or code >= 20):
            raise Invalid(SHORT, start)
        node = dict(start=start, type=name, section=SECTIONS[section], flags=flags)
        if flags & 16:
            node["aux"] = self.byte()
            self.notes.append("RAW_AUX_BYTE_PRESERVED")
        if name == "STRING":
            capacity = self.byte()
            if not 1 <= capacity <= 254:
                raise Invalid("INVALID_STRING_CAPACITY", start)
            node["capacity"] = capacity
        elif name == "ARRAY":
            dims = self.byte()
            if not 1 <= dims <= 6:
                raise Invalid("INVALID_ARRAY_DIMS_OR_BOUNDS", start)
            bounds = []
            size = 1
            for _ in range(dims):
                lo, hi = unpack_from("<hh", self.take(4))
                size *= hi - lo + 1
                if lo > hi or size >= 65536:
                    raise Invalid("INVALID_ARRAY_DIMS_OR_BOUNDS", start)
                bounds.append((lo, hi))
            node.update(bounds=bounds, element=self.item(depth + 1, False))
        elif name == "STRUCT":
            count = self.byte()
            if count == 255:
                count = int.from_bytes(self.take(2), "little")
            if not count:
                raise Invalid("INVALID_STRUCT_COUNT", start)
            node.update(count=count, expanded=after_ref,
                        children=self.sequence(depth + 1, count, after_ref))
        node["end"] = self.pos
        return node


def parse(payload: bytes, kind: str, *, strict=True):
    """JSON-ready interface. Non-strict mode only relaxes F11 and F16."""
    if len(payload) < 7:
        raise Invalid(HEADER, 0)
    mode, context, length, init = unpack_from("<BHHH", payload)
    end = 7 + length
    total = end + init
    if length == 65535 or len(payload) != total + total % 2:
        raise Invalid(HEADER, 0)
    if kind == "DB":
        label = MODES.get(mode)
    else:
        label = kind + "_STANDARD" if mode == 1 and kind in ("FB", "FC", "SFB", "SFC", "OB") else None
    if not label:
        raise Invalid("UNSUPPORTED_SSB_MODE", 0)
    stream = _Stream(payload[:end], strict)
    nodes = stream.sequence()
    if not nodes:
        stream.notes.append("EMPTY_DECL_INTERFACE")
    return dict(mode=mode, mode_name=label, context=context, decl_len=length,
                init_len=init, init_hex=payload[end:total].hex(), pad_hex=payload[total:].hex(),
                nodes=nodes, diagnostics=stream.notes)
