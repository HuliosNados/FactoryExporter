"""Version-gate evaluators and structural SSB shape comparator (SPEC.md D06-D09).

Explicitly separates timestamp gates (`0x10003454`, `0x1001EBDB`, `0x100288B3`)
from structural SSB comparison (`compare_ssb_shapes`), because real-world
counterexamples (`DB8/FB8` and `F160411_ DB301..308/FB1`) prove that neither
timestamp equality nor byte-size equality guarantees identical binary fields.
"""

from __future__ import annotations

from typing import Sequence

from .parser import time_key


def eval_gate_3454(owner_g0_t2: bytes, target_g1_t2: bytes | None) -> str:
    """Gate 1 (`PE-ICCAPX 0x10003454`, `param_6=1`): exact `g0.T2 == target_g1.T2`."""
    time_key(owner_g0_t2)
    if target_g1_t2 is None:
        return "NO_TARGET_G1"
    time_key(target_g1_t2)
    return "PASS" if owner_g0_t2 == target_g1_t2 else "REJECT_0xFFDE003A"


def eval_gate_1ebdb(
    owner_g0_t2: bytes,
    target_g0_t2: bytes,
    list3_refs: Sequence[dict] | None,
    ref_kind_code: int,
    ref_number: int,
    *,
    has_backing_object: bool = True,
) -> str:
    """Gate 2 (`PE-ICCAPX 0x1001EBDB`, `vars_write_item` with `opt & 0x80`).

    Checks `group1.ADDINFO` list3 first (exact 6B match required; mismatch
    yields `REJECT_LIST3_0xFFDE003A` even when `owner >= target`). Falls back
    to `owner.g0.T2 >= target.g0.T2` (`0x10003DF1`) only on list3 miss.
    """
    owner_k = time_key(owner_g0_t2)
    target_k = time_key(target_g0_t2)
    if not has_backing_object:
        return "REJECT_NO_BACKING_0xFFDE003A"

    found_hex: str | None = None
    if list3_refs:
        for ref in list3_refs:
            if ref["kind_code"] == ref_kind_code and ref["number"] == ref_number:
                found_hex = ref["stamp_hex"]
                break

    if found_hex is not None:
        return "PASS_LIST3" if bytes.fromhex(found_hex) == target_g0_t2 else "REJECT_LIST3_0xFFDE003A"

    if owner_g0_t2 == target_g0_t2 or not (owner_k < target_k):
        return "PASS_FALLBACK_GE"
    return "REJECT_FALLBACK_LT_0xFFDE003A"


def eval_gate_288b3(
    owner_key: tuple[str, int],
    target_key: tuple[str, int],
    owner_g0_t2: bytes,
    target_g0_t2: bytes,
) -> str:
    """Gate 3 (`PE-ICCAPX 0x100288B3`): late multi-instance bind (`0x15`/`0x1B`)."""
    owner_k = time_key(owner_g0_t2)
    target_k = time_key(target_g0_t2)
    if owner_g0_t2 != target_g0_t2 and owner_k < target_k:
        return "REJECT_OWNER_LT_TARGET"
    if owner_key == target_key:
        return "REJECT_SELF_REF"
    return "PASS_OWNER_GE_TARGET"


def ssb_shape(nodes: Sequence[dict], *, include_temp: bool = True) -> tuple:
    """Canonical structural projection of a Subsystem 06 SSB tree (SPEC D09).

    Names, flags, init streams, and absolute SSB byte offsets are excluded.
    Order, sections, wire types, array bounds, string capacities, reference
    targets, and nested children are strictly compared.
    """
    out = []
    for node in nodes:
        if not include_temp and node.get("section") == "TEMP":
            continue
        out.append((
            node["type"],
            node["section"],
            node.get("target"),
            node.get("capacity"),
            tuple(tuple(b) for b in node.get("bounds", ())),
            ssb_shape(node["children"], include_temp=True) if "children" in node else (),
            ssb_shape([node["element"]], include_temp=True) if "element" in node else (),
        ))
    return tuple(out)


def compare_ssb_shapes(owner_nodes: Sequence[dict], target_nodes: Sequence[dict]) -> str:
    """Compare two SSB declaration trees into `SHAPE_EXACT`/`SHAPE_TEMP_ONLY`/`SHAPE_FIXED_DIFF`."""
    if ssb_shape(owner_nodes, include_temp=True) == ssb_shape(target_nodes, include_temp=True):
        return "SHAPE_EXACT"
    if ssb_shape(owner_nodes, include_temp=False) == ssb_shape(target_nodes, include_temp=False):
        return "SHAPE_TEMP_ONLY"
    return "SHAPE_FIXED_DIFF"
