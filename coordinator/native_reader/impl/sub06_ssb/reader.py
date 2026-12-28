"""Physical DBF binding and strict CodeBase memo access (SPEC-06-02/03/13)."""
from pathlib import Path
from struct import iter_unpack, unpack_from

from coordinator.native_reader.impl.sub01_dbf.dbf_reader import parse_dbf_bytes
from .parser import Invalid, parse

GROUPS = {0: ("UDT", 1), 8: ("OB", 3), 10: ("DB", 6), 12: ("FC", 5),
          13: ("SFC", 7), 14: ("FB", 4), 15: ("SFB", 9)}
MISSING = "MISSING_SUBBLK_OR_DBT"
INDEX = "CORRUPT_SUBBLOCKS_INDEX"
OWNER = "SUBBLK_OWNER_OR_TYPE_MISMATCH"
DANGLING = "DANGLING_OR_DELETED_SUBBLK_REF"
MEMO = "DBT_MEMO_ERROR_OR_LEN_MISMATCH"


def number(value, code=OWNER):
    if not value.isascii() or not value.isdecimal():
        raise Invalid(code, repr(value))
    return int(value)


def memo(data, block, expected=None):
    """Only a blank pointer with no expected content denotes an absent memo."""
    if len(data) < 22:
        raise Invalid(MEMO, block)
    unit, = unpack_from("<H", data, 20)
    if unit < 64 or unit & (unit - 1):
        raise Invalid(MEMO, block)
    if not block and not expected:
        return b""
    pos = block * unit
    if block <= 0 or pos + 8 > len(data):
        raise Invalid(MEMO, block)
    marker, offset, total = unpack_from("<HHI", data, pos)
    if (marker != 65535 or offset != 8 or total < 8 or total == 0xffffffff
            or pos + total > len(data) or expected is not None and total != expected + 8):
        raise Invalid(MEMO, block)
    return data[pos + 8:pos + total]


def _slots(path, required):
    # sub01 returns active rows densely. Reinsert holes from physical record flags.
    data = path.read_bytes()
    try:
        table = parse_dbf_bytes(data, str(path))
    except ValueError as exc:
        raise Invalid(MISSING, path) from exc
    start, width = unpack_from("<HH", data, 8)
    if (table.truncated or not required.issubset(table.field_names)
            or len(set(table.field_names)) != len(table.fields)
            or sum(f.length for f in table.fields) + 1 != width):
        raise Invalid(MISSING, path)
    rows = iter(table.active_rows)
    slots = [None]
    for flag in data[start:start + width * table.declared_records:width]:
        if flag not in (32, 42):
            raise Invalid(MISSING, path)
        slots.append(None if flag == 42 else next(rows))
    return slots


def bind(index, owner, slots):
    if len(index) % 8 or len(index) > 255 * 8:
        raise Invalid(INDEX, owner)
    links = {}
    for subtype, slot in iter_unpack("<II", index):
        if not 0 < slot < len(slots) or slots[slot] is None:
            raise Invalid(DANGLING, slot)
        row = slots[slot]
        if (subtype in links or number(row["OBJECTID"]) != owner
                or number(row["SUBBLKTYP"]) != subtype):
            raise Invalid(OWNER, slot)
        links[subtype] = slot
    return links


def _content(data, row, field, size):
    return memo(data, number(row[field] or "0", MEMO), number(row[size] or "0", MEMO))


def read_folder(folder, *, strict=True):
    """Yield one interface per linked parent. Exhaust iterator to check orphans.

    Group1 text remains bytes (code page belongs to the project). Only the binary
    stream supplies types. No inferred user names or field offsets.
    """
    folder = Path(folder)
    try:
        parents = _slots(folder / "BAUSTEIN.DBF", {"ID", "TYP", "SUBBLOCKS"})
        slots = _slots(folder / "SUBBLK.DBF", {"OBJECTID", "SUBBLKTYP", "BLKNUMBER",
                                             "SSBPART", "SSBLEN", "MC5CODE", "MC5LEN"})
        index = (folder / "BAUSTEIN.DBT").read_bytes()
        data = (folder / "SUBBLK.DBT").read_bytes()
    except OSError as exc:
        raise Invalid(MISSING, folder) from exc
    binary_types = GROUPS.keys() - {0}
    pending = {i for i, row in enumerate(slots) if row is not None
               and number(row["SUBBLKTYP"]) in binary_types}
    for parent_slot, parent in enumerate(parents):
        if parent is None:
            continue
        ptr = number(parent["SUBBLOCKS"] or "0", MEMO)
        if not ptr:
            continue
        owner = number(parent["ID"])
        typ = number(parent["TYP"])
        links = bind(memo(index, ptr), owner, slots)
        if typ not in GROUPS:
            continue
        kind, companion = GROUPS[typ]
        slot = links.get(typ or companion)
        if slot is None or typ and slot not in pending:
            raise Invalid(OWNER, owner)
        pending.discard(slot)
        row = slots[slot]
        block = number(row["BLKNUMBER"])
        raw = _content(data, row, "SSBPART", "SSBLEN")
        text_slot = links.get(companion)
        text = b""
        if text_slot:
            source = slots[text_slot]
            if number(source["BLKNUMBER"]) != block:
                raise Invalid(OWNER, text_slot)
            text = _content(data, source, "MC5CODE", "MC5LEN")
        if kind == "UDT":
            if raw and (len(raw) != 8 or raw[0] != 1 or any(raw[3:7])
                        or int.from_bytes(raw[1:3], "little") not in (0, block)):
                raise Invalid("CORRUPT_SSB_HEADER_OR_LEN", slot)
            result = dict(nodes=[], stub_hex=raw.hex(), diagnostics=["UDT_BINARY_STUB_TEXT_ONLY"])
        else:
            result = parse(raw, kind, strict=strict)
        if not text:
            result["diagnostics"].append("PROTECTED_OR_MISSING_GROUP1_TEXT")
        yield dict(folder=folder.name, owner=owner, parent_slot=parent_slot, slot=slot,
                   text_slot=text_slot, kind=kind, number=block, text=text, **result)
    if pending:
        raise Invalid(OWNER, min(pending))
