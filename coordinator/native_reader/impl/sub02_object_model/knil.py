"""Read-only KNIL linked-page link store parser (SPEC-02-06, SPEC-02-08, SPEC-02-09).

Verified wire layout across POM (`link.lnk`), RES (`hrs/linkhrs.lnk`), and S7B
(`ombstx/offline/<%08x>/links.lnk`):
  - File header page at offset 0x000 (512 bytes):
      +0x00 magic == b"KNIL" (4B)
      +0x04 version == 1 (u32 LE)
      +0x08 page_size == 512 (u32 LE)
      +0x0C free_list_head (u32 LE)
      +0x10 next_free_or_eof (u32 LE)
  - Data page header (16 bytes LE at offset >= 0x200):
      +0x00 self_offset (u32)
      +0x04 page_word_4 (u32, preserved raw; 32/100 non-zero in linkhrs.lnk)
      +0x08 total_count (u32, chain-wide record count repeated on continuation pages)
      +0x0C next_off (u32, byte offset of continuation page or 0)
  - Body starting at page+0x10: up to 20 records * 24 bytes (<4IiI):
      +0x00 UnitType, +0x04 UnitID, +0x08 ObjType, +0x0C ObjID, +0x10 RelID, +0x14 Flags.

Defensive invariants (READER_DEFENSIVE_POLICY):
  - Rejects files < 512 bytes, bad magic/version/page_size, `next_off` cycles,
    offsets outside [512, file_size), single-page `total_count > 20`, and
    chains ending before `declared_total` records are read.
  - Validates `Flags` strictly against AUTGetLinkFlag {0x1, 0x2, 0x4}.
  - Allows proven standalone root back-link (ObjType=0x112001, ObjID=0, UnitID=0)
    when `allow_zero_oid_root=True` (11/61 projects in linkhrs.lnk).
"""

from __future__ import annotations

import struct

from .models import (
    KNIL_MAGIC,
    KNIL_PAGE_HEADER_SIZE,
    KNIL_PAGE_SIZE,
    KNIL_RECORD_SIZE,
    KNIL_VERSION,
    MAX_KNIL_RECORDS_PER_PAGE,
    ROOT_PROJECT_TYPE,
    VALID_KNIL_FLAGS,
    KnilChain,
    KnilRecord,
)


def parse_knil_chain(
    data: bytes,
    start_offset: int,
    *,
    allow_zero_oid_root: bool = True,
) -> KnilChain:
    """Parse a KNIL linked-page chain starting at `start_offset` safely."""
    chain = KnilChain()
    if len(data) < KNIL_PAGE_SIZE:
        chain.statuses.append("CORRUPT_KNIL_CYCLE_OR_EOF")
        chain.detail = f"file truncated: len={len(data)} < {KNIL_PAGE_SIZE}"
        return chain

    magic, version, page_size = struct.unpack_from("<4sII", data, 0)
    if magic != KNIL_MAGIC or version != KNIL_VERSION or page_size != KNIL_PAGE_SIZE:
        chain.statuses.append("CORRUPT_KNIL_CYCLE_OR_EOF")
        chain.detail = (
            f"bad KNIL header: magic={magic!r}, version={version}, page_size={page_size}"
        )
        return chain

    if start_offset < KNIL_PAGE_SIZE or start_offset + KNIL_PAGE_SIZE > len(data):
        chain.statuses.append("CORRUPT_KNIL_CYCLE_OR_EOF")
        chain.detail = f"start_offset {start_offset} out of bounds for len={len(data)}"
        return chain

    visited: set[int] = set()
    offset = start_offset
    first_page = True
    remaining = 0

    while offset != 0 or first_page:
        if offset in visited:
            chain.statuses.append("CORRUPT_KNIL_CYCLE_OR_EOF")
            chain.detail = f"next_off cycle detected at offset {offset}"
            return chain
        if offset < KNIL_PAGE_SIZE or offset + KNIL_PAGE_SIZE > len(data):
            chain.statuses.append("CORRUPT_KNIL_CYCLE_OR_EOF")
            chain.detail = f"page offset {offset} outside [{KNIL_PAGE_SIZE}, {len(data)}]"
            return chain

        _self_off, _word4, total_count, next_off = struct.unpack_from("<4I", data, offset)
        if first_page:
            chain.declared_total = total_count
            remaining = total_count
            first_page = False
            if next_off == 0 and total_count > MAX_KNIL_RECORDS_PER_PAGE:
                chain.statuses.append("CORRUPT_KNIL_CYCLE_OR_EOF")
                chain.detail = (
                    f"single-page total_count={total_count} > {MAX_KNIL_RECORDS_PER_PAGE}"
                )
                return chain

        visited.add(offset)
        chain.pages_visited += 1
        page_take = min(MAX_KNIL_RECORDS_PER_PAGE, max(0, remaining))

        for slot in range(page_take):
            rec_off = offset + KNIL_PAGE_HEADER_SIZE + slot * KNIL_RECORD_SIZE
            unit_type, unit_id, obj_type, obj_id, rel_id, flags = struct.unpack_from(
                "<4IiI", data, rec_off
            )
            if flags not in VALID_KNIL_FLAGS:
                chain.invalid_flags.append(flags)
                if "UNRESOLVED" not in chain.statuses:
                    chain.statuses.append("UNRESOLVED")
            if obj_id == 0:
                chain.zero_oid_records += 1
                is_root_backlink = (
                    allow_zero_oid_root and obj_type == ROOT_PROJECT_TYPE and unit_id == 0
                )
                if not is_root_backlink and "REJECTED_ZERO_ID" not in chain.statuses:
                    chain.statuses.append("REJECTED_ZERO_ID")
            chain.records.append(
                KnilRecord(
                    unit_type=unit_type,
                    unit_id=unit_id,
                    obj_type=obj_type,
                    obj_id=obj_id,
                    rel_id=rel_id,
                    flags=flags,
                    page_offset=offset,
                    slot_index=slot,
                )
            )

        remaining -= page_take
        if next_off == 0:
            break
        offset = next_off

    if len(chain.records) < chain.declared_total:
        chain.statuses.append("CORRUPT_KNIL_CYCLE_OR_EOF")
        chain.detail = (
            f"chain ended early: read {len(chain.records)} < declared_total {chain.declared_total}"
        )
    return chain


def filter_knil_records(
    records: list[KnilRecord],
    rel_id: int = 0,
    target_type: int = 0,
) -> list[KnilRecord]:
    """Filter KNIL records matching POM/RES stored-link query rules (OBJ_K3_01, OBJ_K3_03).

    - `rel_id == -1`: selects `Flags & 0x1` (target_type filter bypassed).
    - `rel_id == -2`: selects `Flags & 0x2` (target_type filter bypassed).
    - Otherwise `rel_id == 0` and `target_type == 0` act as wildcards.
    """
    if rel_id == -1:
        return [r for r in records if (r.flags & 0x1) != 0]
    if rel_id == -2:
        return [r for r in records if (r.flags & 0x2) != 0]
    return [
        r
        for r in records
        if (rel_id == 0 or r.rel_id == rel_id) and (target_type == 0 or r.obj_type == target_type)
    ]
