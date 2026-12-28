"""Subsystem 11 (`LAD / FBD`, SPEC G02-G09) `reparse_network` and `emit_alist` engine.

Zero imports from `research/` and zero embedded proprietary DLL binary tables.

Implements the exact recursive-descent grammar, lookahead lexer, implicit compiler
L-stack branch wire detection, `BLD 100..103` & `NOP 0` contracts, and canonical
STL round-trip emitter proven from `PE-ICCAPX` (`0x100B5046..0x100C2BD3`).

Zero binary blobs are embedded; every rule is expressed cleanly in Python.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any

from .model import (
    BOX_SPECS,
    CMP_EDGE_SPECS,
    STATUS_BIT_SPECS,
    STATUS_SUBCODE_TO_OP,
    TIMER_COUNTER_COIL_SPECS,
    TOK_A,
    TOK_A_BLD100,
    TOK_A_PAREN,
    TOK_AN,
    TOK_AN_PAREN,
    TOK_ASSIGN_BLD103,
    TOK_ASSIGN_BRANCH,
    TOK_ASSIGN_COIL,
    TOK_ASSIGN_MIDLINE,
    TOK_BLD_101,
    TOK_BLD_102,
    TOK_CALL_BOX,
    TOK_CC,
    TOK_CD_BOX,
    TOK_CD_COIL,
    TOK_CLOSE_PAREN,
    TOK_CLR,
    TOK_CU_BOX,
    TOK_CU_COIL,
    TOK_EOF,
    TOK_ERROR,
    TOK_FN,
    TOK_FP,
    TOK_JC,
    TOK_JCN,
    TOK_JNB,
    TOK_JU,
    TOK_LC,
    TOK_LOAD_1,
    TOK_LOAD_2,
    TOK_LOAD_2_CMP,
    TOK_LOAD_S_COIL,
    TOK_MCR_CLOSE,
    TOK_MCR_OPEN,
    TOK_MCRA,
    TOK_MCRD,
    TOK_NOP,
    TOK_NOT,
    TOK_O,
    TOK_O_BARE,
    TOK_O_PAREN,
    TOK_ON,
    TOK_ON_PAREN,
    TOK_OPN,
    TOK_R_BOX,
    TOK_R_COIL,
    TOK_S_BOX,
    TOK_S_COIL,
    TOK_SAVE,
    TOK_SAVE_BEC,
    TOK_SET,
    TOK_T,
    TOK_TIMER_SD_BOX,
    TOK_TIMER_SD_COIL,
    TOK_TIMER_SE_BOX,
    TOK_TIMER_SE_COIL,
    TOK_TIMER_SF_BOX,
    TOK_TIMER_SF_COIL,
    TOK_TIMER_SP_BOX,
    TOK_TIMER_SP_COIL,
    TOK_TIMER_SS_BOX,
    TOK_TIMER_SS_COIL,
    TOK_UC_COIL,
    TOK_X,
    TOK_X_BARE,
    TOK_X_PAREN,
    TOK_XN,
    TOK_XN_PAREN,
    TOKEN_TO_NODE_OP,
    ReparseResult,
    TreeNode,
    node_category,
)

# ---------------------------------------------------------------------------
# 1. Input AlistStmt Representation
# ---------------------------------------------------------------------------

STATUS_AREAS = frozenset({0x11, 0x12, 0x13, 0x15, 0x16, 0x17, 0x19, 0x1B, 0x1D, 0x1F})
TIMER_OPS = frozenset({0x27, 0x2B, 0x2C, 0x2D, 0x2E})
BOOL_START_OPS = frozenset({0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x99, 0x9A, 0x9B, 0xA5, 0xA8, 0xA9})

# Direct 1-to-1 alist_op -> token map (when no lookahead/operand-subcode needed)
_SIMPLE_OP_TO_TOK: dict[int, int] = {
    0x02: TOK_AN,
    0x04: TOK_ON,
    0x06: TOK_XN,
    0x0B: TOK_FP,
    0x0C: TOK_FN,
    0x11: TOK_T,
    0x2A: TOK_LC,
    0x41: TOK_CC,
    0x50: TOK_OPN,
    0x70: TOK_JU,
    0x71: TOK_JC,
    0x77: TOK_JCN,
    0x79: TOK_JNB,
    0x86: 0x66,  # SLD -> 0x1D
    0x87: 0x67,  # SLW -> 0x1C
    0x88: 0x6E,  # SRD -> 0x1F
    0x89: 0x6F,  # SRW -> 0x1E
    0x8A: 0x70,  # SSD -> 0x21
    0x8B: 0x71,  # SSI -> 0x20
    0x8C: 0x5C,  # RLD -> 0x22
    0x8D: 0x5E,  # RRD -> 0x23
    0x93: 0x0D,  # AW  -> 0x24
    0x94: 0x57,  # OW  -> 0x26
    0x95: 0x82,  # XOW -> 0x28
    0x96: 0x02,  # AD  -> 0x25
    0x97: 0x53,  # OD  -> 0x27
    0x98: 0x81,  # XOD -> 0x29
    0x99: TOK_A_PAREN,
    0x9A: TOK_AN_PAREN,
    0x9B: TOK_O_PAREN,
    0xA5: TOK_ON_PAREN,
    0xA8: TOK_X_PAREN,
    0xA9: TOK_XN_PAREN,
    0xB0: 0x2B,  # INVI -> 0x37
    0xB1: 0x4C,  # NEGI -> 0x39
    0xB2: 0x2A,  # INVD -> 0x38
    0xB3: 0x4B,  # NEGD -> 0x3A
    0xB4: 0x4D,  # NEGR -> 0x3B
    0xB5: 0x00,  # ABS  -> 0x30
    0xB6: 0x6D,  # SQRT -> 0x33
    0xB7: 0x6C,  # SQR  -> 0x32
    0xB8: 0x3E,  # LN   -> 0x34
    0xB9: 0x1E,  # EXP  -> 0x36
    0xBA: 0x65,  # SIN  -> 0x2A
    0xBB: 0x0A,  # ASIN -> 0x2D
    0xBC: 0x13,  # COS  -> 0x2B
    0xBD: 0x01,  # ACOS -> 0x2E
    0xBE: 0x76,  # TAN  -> 0x2C
    0xBF: 0x0B,  # ATAN -> 0x2F
    0xC2: 0x15,  # BTI  -> 0x3C
    0xC3: 0x1A,  # ITB  -> 0x3E
    0xC4: 0x14,  # BTD  -> 0x3D
    0xC5: 0x19,  # DTB  -> 0x3F
    0xC6: 0x20,  # DTR  -> 0x40
    0xC8: 0x5D,  # RND  -> 0x42
    0xC9: 0x21,  # RND- -> 0x45
    0xCA: 0x11,  # RND+ -> 0x44
    0xCB: 0x77,  # TRUNC -> 0x43
    0xCC: 0x1F,  # ITD  -> 0x41
    0xD2: 0x04,  # +I -> 0x0F
    0xD3: 0x73,  # -I -> 0x12
    0xD4: 0x48,  # *I -> 0x15
    0xD5: 0x17,  # /I -> 0x18
    0xD6: 0x03,  # +D -> 0x10
    0xD7: 0x72,  # -D -> 0x13
    0xD8: 0x47,  # *D -> 0x16
    0xD9: 0x16,  # /D -> 0x19
    0xDA: 0x46,  # MOD -> 0x1B
    0xDF: 0x05,  # +R -> 0x11
    0xE0: 0x74,  # -R -> 0x14
    0xE1: 0x49,  # *R -> 0x17
    0xE2: 0x18,  # /R -> 0x1A
    0xE7: TOK_SET,
    0xE8: TOK_NOT,
    0xE9: TOK_CLR,
    0xEB: TOK_CLOSE_PAREN,
    0xEF: TOK_NOP,
    0xF1: TOK_MCR_OPEN,
    0xF2: TOK_MCR_CLOSE,
    0xF3: TOK_MCRA,
    0xF4: TOK_MCRD,
}

# Comparator (alist_op, area_sub) -> token ID (PE-ICCAPX 0x100bdf35 cases 0x67/0x68/0x69)
_CMP_TOK_MAP: dict[tuple[int, int], int] = {
    (0x67, 0x13): 0x28, (0x67, 0x15): 0x40, (0x67, 0x17): 0x4E,
    (0x67, 0x19): 0x1C, (0x67, 0x1B): 0x25, (0x67, 0x1D): 0x3C,
    (0x68, 0x13): 0x29, (0x68, 0x15): 0x41, (0x68, 0x17): 0x4F,
    (0x68, 0x19): 0x1D, (0x68, 0x1B): 0x26, (0x68, 0x1D): 0x3D,
    (0x69, 0x13): 0x27, (0x69, 0x15): 0x3F, (0x69, 0x17): 0x4A,
    (0x69, 0x19): 0x1B, (0x69, 0x1B): 0x24, (0x69, 0x1D): 0x3B,
}

# Unary box tokens allowed in FUN_100c02c3 (`L x; <op>; T y`)
_UNARY_BOX_TOKS = frozenset({
    0x00, 0x01, 0x0A, 0x0B, 0x11, 0x13, 0x14, 0x15, 0x19, 0x1A,
    0x1E, 0x1F, 0x20, 0x21, 0x2A, 0x2B, 0x3E, 0x4B, 0x4C, 0x4D,
    0x5D, 0x65, 0x6C, 0x6D, 0x76, 0x77,
})

# Binary box tokens allowed in FUN_100c0359 (`L x; L y; <op>; T z`)
_BINARY_BOX_TOKS = frozenset({
    0x02, 0x03, 0x04, 0x05, 0x0D, 0x16, 0x17, 0x18,
    0x46, 0x47, 0x48, 0x49, 0x53, 0x57, 0x5C, 0x5E,
    0x66, 0x67, 0x6E, 0x6F, 0x70, 0x71, 0x72, 0x73, 0x74,
    0x81, 0x82,
})

# Comparator tokens allowed in FUN_100bf9f4 (`L x; L y; <cmp>`)
_CMP_TOKS = frozenset(_CMP_TOK_MAP.values())

# Box node_ops that check SET (0x64) instead of AN OV (0x7C) for ENO (FUN_100c0058 switch)
_SET_ENO_BOX_OPS = frozenset({
    0x0E,
    0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x21, 0x22, 0x23,
    0x24, 0x25, 0x26, 0x27, 0x28, 0x29,
    0x30, 0x37, 0x38, 0x3B, 0x3C, 0x3D, 0x40, 0x41,
})

# Output / coil / branch tokens (FUN_100c042a / FUN_100bf56d / FUN_100bfb27 / FUN_100c14c7)
_OUTPUT_START_TOKS = frozenset({
    TOK_ASSIGN_COIL, TOK_ASSIGN_BRANCH, TOK_OPN, TOK_CC, TOK_CLR,
    TOK_LOAD_S_COIL, TOK_TIMER_SF_COIL, TOK_TIMER_SD_COIL, TOK_TIMER_SP_COIL,
    TOK_TIMER_SS_COIL, TOK_TIMER_SE_COIL,
    TOK_MCRA, TOK_MCRD, TOK_MCR_CLOSE, TOK_MCR_OPEN,
    TOK_R_COIL, TOK_S_COIL, TOK_SAVE, TOK_SAVE_BEC, TOK_SET,
    TOK_JU, TOK_JC, TOK_JCN, TOK_UC_COIL, TOK_CD_COIL, TOK_CU_COIL,
})

_COIL_LOOP_TOKS = frozenset({
    TOK_ASSIGN_COIL, TOK_LOAD_S_COIL,
    TOK_TIMER_SF_COIL, TOK_TIMER_SD_COIL, TOK_TIMER_SP_COIL,
    TOK_TIMER_SS_COIL, TOK_TIMER_SE_COIL,
    TOK_MCR_OPEN, TOK_R_COIL, TOK_S_COIL,
    TOK_CD_COIL, TOK_CU_COIL,
})

_NON_REPEATABLE_OUTPUT_TOKS = frozenset({
    TOK_OPN, TOK_CC, TOK_CLR, TOK_MCRA, TOK_MCRD, TOK_MCR_CLOSE,
    TOK_SAVE, TOK_SAVE_BEC, TOK_SET, TOK_JU, TOK_JC, TOK_JCN, TOK_UC_COIL,
})

_LOGIC_START_TOKS = frozenset({
    TOK_ASSIGN_MIDLINE, TOK_FN, TOK_FP, TOK_NOT,
    TOK_O, TOK_ON, TOK_ON_PAREN, TOK_O_PAREN,
    TOK_A, TOK_AN, TOK_AN_PAREN, TOK_A_PAREN,
    TOK_X, TOK_XN, TOK_XN_PAREN, TOK_X_PAREN,
})

_PAREN_START_TOKS = frozenset({
    TOK_ON_PAREN, TOK_O_PAREN, TOK_AN_PAREN, TOK_A_PAREN, TOK_XN_PAREN, TOK_X_PAREN,
})

_GATED_BOX_TOKS = frozenset({
    TOK_ASSIGN_BLD103, TOK_JNB,
    TOK_TIMER_SF_BOX, TOK_TIMER_SD_BOX, TOK_TIMER_SP_BOX, TOK_TIMER_SS_BOX, TOK_TIMER_SE_BOX,
    TOK_R_BOX, TOK_S_BOX, TOK_CD_BOX, TOK_CU_BOX,
})

_OR_XOR_TOKS = frozenset({
    TOK_O, TOK_ON, TOK_ON_PAREN, TOK_O_PAREN, TOK_O_BARE,
    TOK_X, TOK_XN, TOK_XN_PAREN, TOK_X_PAREN,
})


@dataclass
class AlistStmt:
    """One reduced STL (`alist`) instruction fed to `reparse_network`."""

    op: int
    operand: str | None = None
    operand_key: tuple[Any, ...] | None = None
    area: int = 0
    has_operand: bool = False
    is_local: bool = False
    is_indirect: bool = False
    l_bit_offset: int | None = None
    label: str | None = None
    jump_target: str | None = None
    bld_arg: int | None = None
    nop_arg: int | None = None
    call_info: dict[str, Any] | None = None
    uc_cc_valid: bool = False
    raw_text: str = ""


# ---------------------------------------------------------------------------
# 2. Tree Container Helper (matching tree_create_item mode 0 & mode 1)
# ---------------------------------------------------------------------------

class _TreeBuilder:
    def __init__(self) -> None:
        self._next_id = 2
        self.root = TreeNode(node_id=1, op=0xF0, parent_id=0)
        self.nodes: dict[int, TreeNode] = {1: self.root}

    def get(self, node_id: int) -> TreeNode | None:
        return self.nodes.get(node_id)

    def create_item(
        self,
        mode: int,
        parent_id: int,
        child_pos: int,
        op: int,
        *,
        operand: str | None = None,
        operand_raw: dict[str, Any] | None = None,
        label: str | None = None,
        negated: bool = False,
        stmt_pos: int = 0,
        wire_sentinel: int = 0,
        call_meta: dict[str, Any] | None = None,
    ) -> tuple[TreeNode, int]:
        """Mirror PE-ICCAPX `tree_create_item(mode=0 insert, mode=1 wrap)`."""
        parent = self.nodes.get(parent_id)
        if parent is None:
            raise _Fail("INVALID_PARENT", f"parent_id={parent_id}")
        pcat = node_category(parent.op)
        if not (1 <= pcat <= 4):
            raise _Fail("INVALID_PARENT_CAT", f"parent op=0x{parent.op:02X}")
        if node_category(op) == 0:
            raise _Fail("INVALID_NODE_OP", f"op=0x{op:02X}")

        if mode == 1 and child_pos == 0:
            child_pos = 1

        node = TreeNode(
            node_id=self._next_id,
            op=op,
            parent_id=parent_id,
            negated=negated,
            operand=operand,
            operand_raw=operand_raw,
            label=label,
            stmt_pos=stmt_pos,
            wire_sentinel=wire_sentinel,
            # Keep source, tree and emission independent for mutation checks.
            call_meta=deepcopy(call_meta) if call_meta is not None else None,
        )
        self._next_id += 1
        self.nodes[node.node_id] = node

        if mode == 0:
            if not parent.children:
                if child_pos > 1:
                    raise _Fail("INVALID_CHILD_POS", f"pos={child_pos} empty parent")
                actual_pos = 1
                parent.children.append(node)
            elif child_pos == 0:
                actual_pos = len(parent.children) + 1
                parent.children.append(node)
            else:
                idx = child_pos - 1
                if idx > len(parent.children):
                    raise _Fail("INVALID_CHILD_POS", f"pos={child_pos} > {len(parent.children)+1}")
                parent.children.insert(idx, node)
                actual_pos = child_pos
        elif mode == 1:
            idx = child_pos - 1
            if idx < 0 or idx >= len(parent.children):
                raise _Fail("INVALID_WRAP_POS", f"wrap pos={child_pos} in len={len(parent.children)}")
            old_child = parent.children[idx]
            old_child.parent_id = node.node_id
            node.children.append(old_child)
            parent.children[idx] = node
            actual_pos = child_pos
        else:
            raise _Fail("INVALID_MODE", f"mode={mode}")

        return node, actual_pos

    def set_param(self, node_id: int, slot: int, value: str | None, name: str | None = None) -> None:
        node = self.nodes.get(node_id)
        if node is None:
            raise _Fail("INVALID_NODE", f"node_id={node_id}")
        node.params[slot] = value
        if name is not None:
            node.param_names[slot] = name
        elif node.op in BOX_SPECS and 1 <= slot <= len(BOX_SPECS[node.op].pins):
            node.param_names[slot] = BOX_SPECS[node.op].pins[slot - 1][0]
        elif node.op in CMP_EDGE_SPECS:
            if node.op in (0x72, 0x73):
                node.param_names[slot] = ("IN", "M_BIT")[slot - 1] if slot in (1, 2) else f"P{slot}"
            else:
                node.param_names[slot] = ("IN1", "IN2")[slot - 1] if slot in (1, 2) else f"P{slot}"
        elif node.op in TIMER_COUNTER_COIL_SPECS:
            node.param_names[slot] = ("TARGET", "PRESET")[slot - 1] if slot in (1, 2) else f"P{slot}"


class _Fail(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


# ---------------------------------------------------------------------------
# 3. Faithful `tree_reparse` Parser Engine (PE-ICCAPX 0x100BDC2B..0x100C279B)
# ---------------------------------------------------------------------------

class _Reparser:
    def __init__(self, stmts: list[AlistStmt], declared_temp_bits: int = 0) -> None:
        self.stmts = stmts
        self.n = len(stmts)
        self.declared_temp_bits = declared_temp_bits
        self.tree = _TreeBuilder()

        # ParserState fields mirroring PE-ICCAPX param_1
        self.pos = 0  # 1-based current instruction index
        self.tok = TOK_EOF
        self.node_op = 0
        self.stmt: AlistStmt | None = None
        self.stmt_pos = 0
        self.parent_id = 1
        self.last_node_id = 0
        self.child_pos = 0
        self.negated = False
        self.pending_label: str | None = None
        self.skip_label_check = False

        # Implicit L-temp branch tracking
        self.min_l_bit = -1
        self.max_l_bit = -1
        self.active_branch_key: tuple[Any, ...] | None = None
        self.branch_start_pos = 0
        self.next_branch_use_pos = 0

        # Saved lookahead operands (param_1[0x1E..0x25])
        self.saved_op1: AlistStmt | None = None
        self.saved_op2: AlistStmt | None = None

    # --- Helpers mirroring FUN_1007b72d, FUN_100bf310, FUN_100bf446, FUN_100bf372, FUN_100bf0e3 ---

    def _l_bit(self, st: AlistStmt) -> int:
        if st.area == 7 and not st.is_local and st.l_bit_offset is not None:
            return st.l_bit_offset
        return 0x7FFFFFFF

    def _is_compiler_temp(self, st: AlistStmt) -> bool:
        """PE-ICCAPX FUN_1007b72d == 0: raw L-bit at or above declared TEMP size."""
        return (
            st.area == 7
            and not st.is_local
            and st.l_bit_offset is not None
            and st.l_bit_offset >= self.declared_temp_bits
        )

    def _get_filtered(self, idx_1based: int) -> AlistStmt | None:
        """PE-ICCAPX FUN_100bf446: read 1-based statement and reject indirect/user-mid-label."""
        if idx_1based < 1 or idx_1based > self.n:
            return None
        st = self.stmts[idx_1based - 1]
        if st.is_indirect:
            return None
        if st.label and idx_1based > 1 and st.label[0] not in ("_", "M"):
            return None
        return st

    def _scan_partner(self, delta: int, target_op: int, ref_stmt: AlistStmt) -> int:
        """PE-ICCAPX FUN_100bf372: return +1 match, 0 keep scanning, -1 stop."""
        idx = self.pos + delta
        if idx < 1 or idx > self.n:
            return -1
        st = self.stmts[idx - 1]
        if self.active_branch_key is not None:
            if idx < self.branch_start_pos:
                return -1
            if not st.label and not st.is_local and idx != self.next_branch_use_pos:
                lb = self._l_bit(st)
                if self.min_l_bit <= lb <= self.max_l_bit:
                    return -1
        if target_op in (0x11, 0xEF):
            if st.op == target_op:
                return 1
            return 0
        if (
            st.op == target_op
            and st.operand_key == ref_stmt.operand_key
            and st.is_local == ref_stmt.is_local
            and abs(idx - self.pos) > 1
        ):
            return 1
        return 0

    def _has_partner(self, target_op: int, ref_stmt: AlistStmt, *, both_dirs: bool = True, start_delta: int = 1) -> bool:
        d = start_delta
        while True:
            r = self._scan_partner(d, target_op, ref_stmt)
            if r == 1:
                return True
            if r == -1:
                break
            d += 1
        if both_dirs:
            d = -1
            while True:
                r = self._scan_partner(d, target_op, ref_stmt)
                if r == 1:
                    return True
                if r == -1:
                    break
                d -= 1
        return False

    def _clone_for_lookahead(self) -> "_Reparser":
        c = _Reparser(self.stmts, self.declared_temp_bits)
        c.tree = self.tree
        c.pos = self.pos
        c.tok = self.tok
        c.node_op = self.node_op
        c.stmt = self.stmt
        c.stmt_pos = self.stmt_pos
        c.parent_id = self.parent_id
        c.last_node_id = self.last_node_id
        c.child_pos = self.child_pos
        c.min_l_bit = self.min_l_bit
        c.max_l_bit = self.max_l_bit
        c.active_branch_key = self.active_branch_key
        c.branch_start_pos = self.branch_start_pos
        c.next_branch_use_pos = self.next_branch_use_pos
        c.pending_label = self.pending_label
        c.skip_label_check = True
        return c

    def _find_next_branch_use(self, target_key: tuple[Any, ...], *, start_clone: "_Reparser | None" = None) -> bool:
        """PE-ICCAPX FUN_100bf0e3: balance branch writes/outputs to find next `A/AN/O/ON/X/XN L_tmp`."""
        c = start_clone if start_clone is not None else self._clone_for_lookahead()
        depth = 0
        while True:
            tk = c.tok
            st = c.stmt
            if tk in (
                TOK_OPN, TOK_CC, TOK_CLR,
                TOK_TIMER_SF_COIL, TOK_TIMER_SD_COIL, TOK_TIMER_SP_COIL,
                TOK_TIMER_SS_COIL, TOK_TIMER_SE_COIL,
                TOK_MCRA, TOK_MCRD, TOK_MCR_CLOSE, TOK_MCR_OPEN,
                TOK_R_COIL, TOK_S_COIL, TOK_SAVE, TOK_SAVE_BEC, TOK_SET,
                TOK_JU, TOK_JC, TOK_JCN, TOK_UC_COIL, TOK_CD_COIL, TOK_CU_COIL,
            ) or (tk == TOK_ASSIGN_COIL and st is not None and not self._is_compiler_temp(st)):
                depth -= 1
                if depth < 0:
                    return False
            elif tk in (TOK_O, TOK_ON, TOK_A, TOK_AN, TOK_X, TOK_XN):
                if st is not None and self._is_compiler_temp(st):
                    lb = self._l_bit(st)
                    if st.operand_key == target_key and not st.is_local:
                        self.next_branch_use_pos = c.pos
                        return True
                    if c.min_l_bit <= lb < c.max_l_bit:
                        return False
                    depth += 1
            elif tk == TOK_EOF:
                return False
            elif tk == TOK_ERROR:
                if c.pos > c.n:
                    return False
            c._next_token()

    def _check_label(self) -> None:
        """PE-ICCAPX FUN_100bf48c: enforce single-pending-label discipline."""
        if self.skip_label_check:
            return
        tk = self.tok
        st = self.stmt
        if tk in (TOK_JU, TOK_JC, TOK_JCN, TOK_JNB):
            if self.pending_label is not None:
                self.tok = TOK_ERROR
                return
            if self.pos < self.n and st is not None:
                self.pending_label = st.jump_target
        if st is not None and st.label and self.pos > 1:
            if tk in (TOK_A, TOK_NOP) and self.pending_label == st.label:
                self.pending_label = None
            else:
                self.tok = TOK_ERROR
                return
        if tk == TOK_EOF and self.pending_label is not None:
            self.tok = TOK_ERROR

    def _next_token(self) -> None:
        """PE-ICCAPX FUN_100bde7f: advance lexer by 1 (or 2 for fused lookahead tokens)."""
        self.pos += 1
        self.stmt_pos = self.pos
        if self.pos > self.n:
            self.tok = TOK_EOF
            self.stmt = None
            self.node_op = 0
            self._check_label()
            return

        st = self._get_filtered(self.pos)
        if st is None:
            self.tok = TOK_ERROR
            self.stmt = self.stmts[self.pos - 1]
            self.node_op = 0
            return

        self.stmt = st
        op = st.op
        tok = TOK_ERROR

        if op in _SIMPLE_OP_TO_TOK:
            tok = _SIMPLE_OP_TO_TOK[op]
        elif op == 0x01:  # A
            tok = TOK_A
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None and nxt.op == 0x8E and nxt.bld_arg == 100:
                self.saved_op1 = st
                tok = TOK_A_BLD100
                self.pos += 1
        elif op == 0x03:  # O
            if not st.has_operand and st.area not in STATUS_AREAS:
                tok = TOK_O_BARE
            else:
                tok = TOK_O
        elif op == 0x05:  # X
            if not st.has_operand and st.area not in STATUS_AREAS:
                tok = TOK_X_BARE
            else:
                tok = TOK_X
        elif op == 0x07:  # S
            tok = TOK_S_COIL
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None:
                if nxt.op == 0xEF:
                    tok = TOK_S_BOX
                elif nxt.op in BOOL_START_OPS:
                    if nxt.op != 0x01 or self.tree.get(self.parent_id) is not None:
                        if self._has_partner(0x08, st, both_dirs=True):
                            tok = TOK_S_BOX
        elif op == 0x08:  # R
            tok = TOK_R_COIL
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None:
                if nxt.op == 0xEF:
                    tok = TOK_R_BOX
                elif nxt.op == 0x10:
                    nxt2 = self._get_filtered(self.pos + 2)
                    if nxt2 is not None and nxt2.op not in TIMER_OPS:
                        tok = TOK_R_BOX
                elif nxt.op in BOOL_START_OPS:
                    if nxt.op != 0x01 or self.tree.get(self.parent_id) is not None:
                        if self._has_partner(0x07, st, both_dirs=True):
                            tok = TOK_R_BOX
        elif op == 0x09:  # =
            tok = TOK_ASSIGN_COIL
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None:
                is_ctmp = self._is_compiler_temp(st)
                in_range = is_ctmp
                if is_ctmp and self.max_l_bit >= 0:
                    lb = self._l_bit(st)
                    if lb > self.max_l_bit + 1 or lb < self.min_l_bit:
                        in_range = False
                if nxt.op == 0x8E:
                    if not is_ctmp:
                        tok = TOK_ERROR
                    elif nxt.bld_arg == 103:
                        self.saved_op1 = st
                        tok = TOK_ASSIGN_BLD103
                        self.pos += 1
                elif nxt.op == 0x01:
                    if in_range:
                        tok = TOK_ASSIGN_BRANCH
                    elif nxt.operand_key == st.operand_key and nxt.is_local == st.is_local:
                        nxt2 = self._get_filtered(self.pos + 2)
                        is_mid = True
                        if nxt2 is not None:
                            if nxt2.op == 0x09 or nxt2.op not in (0xEB, 0x79):
                                # PE-ICCAPX 0x100be210: only abort MIDLINE if active branch still has uses!
                                if (
                                    self.active_branch_key is not None
                                    and self.next_branch_use_pos <= self.pos
                                    and self._find_next_branch_use(self.active_branch_key)
                                ):
                                    is_mid = False
                        else:
                            if (
                                self.active_branch_key is not None
                                and self.next_branch_use_pos <= self.pos
                                and self._find_next_branch_use(self.active_branch_key)
                            ):
                                is_mid = False
                        if is_mid:
                            tok = TOK_ASSIGN_MIDLINE
                            self.stmt_pos += 1
                            self.pos += 1
                elif nxt.op in BOOL_START_OPS and in_range:
                    tok = TOK_ASSIGN_BRANCH
        elif op == 0x10:  # L
            tok = TOK_LOAD_1
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None:
                if nxt.op == 0x10:
                    self.saved_op1 = st
                    self.saved_op2 = nxt
                    self.pos += 1
                    tok = TOK_LOAD_2
                    nxt2 = self._get_filtered(self.pos + 1)
                    if nxt2 is not None and nxt2.op in (0x67, 0x68, 0x69):
                        tok = TOK_LOAD_2_CMP
                elif nxt.op == 0x07:  # L PV; S C..
                    nxt2 = self._get_filtered(self.pos + 2)
                    stay_load1 = False
                    if nxt2 is not None:
                        if nxt2.op == 0x01:
                            lb = self._l_bit(nxt2)
                            if not (self.min_l_bit <= lb <= self.max_l_bit):
                                stay_load1 = True
                        elif nxt2.op in BOOL_START_OPS or nxt2.op == 0xEF:
                            c = self._clone_for_lookahead()
                            c.pos = self.pos + 2
                            c.stmt = nxt2
                            c.tok = TOK_O
                            if self.active_branch_key is None or not self._find_next_branch_use(
                                self.active_branch_key, start_clone=c
                            ):
                                stay_load1 = True
                    if not stay_load1:
                        self.saved_op1 = st
                        self.saved_op2 = nxt
                        self.pos += 1
                        tok = TOK_LOAD_S_COIL
                elif nxt.op in TIMER_OPS:
                    base_tok = {
                        0x27: TOK_TIMER_SE_COIL,
                        0x2B: TOK_TIMER_SF_COIL,
                        0x2C: TOK_TIMER_SS_COIL,
                        0x2D: TOK_TIMER_SD_COIL,
                        0x2E: TOK_TIMER_SP_COIL,
                    }[nxt.op]
                    nxt2 = self._get_filtered(self.pos + 2)
                    is_box = False
                    if nxt2 is not None:
                        if nxt2.op == 0xEF:
                            is_box = True
                        elif nxt2.op in BOOL_START_OPS:
                            if self._has_partner(0xEF, st, both_dirs=False, start_delta=2) or self._has_partner(
                                0x11, st, both_dirs=False, start_delta=2
                            ):
                                is_box = True
                    tok = base_tok - 1 if is_box else base_tok
                    self.saved_op1 = st
                    self.saved_op2 = nxt
                    self.pos += 1
        elif op == 0x3B:  # CD
            tok = TOK_CD_COIL
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None and (nxt.op in BOOL_START_OPS or nxt.op in (0x8E, 0xEF)):
                if not (nxt.op == 0x01 and self._is_compiler_temp(nxt)):
                    tok = TOK_CD_BOX
        elif op == 0x3C:  # CU
            tok = TOK_CU_COIL
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None:
                if nxt.op in (0x8E, 0xEF):
                    tok = TOK_CU_BOX
                elif self._has_partner(0x3B, st, both_dirs=False, start_delta=1):
                    tok = TOK_CU_BOX
        elif op == 0x40:  # UC / CALL
            tok = TOK_UC_COIL
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None and nxt.op in (0x01, 0x02, 0xEF) and st.call_info is not None:
                tok = TOK_CALL_BOX
        elif op in (0x67, 0x68, 0x69):  # CMP I/R/D
            tok = _CMP_TOK_MAP.get((op, st.area), TOK_ERROR)
        elif op == 0x8E:  # BLD
            if st.bld_arg == 101:
                tok = TOK_BLD_101
            elif st.bld_arg == 102:
                tok = TOK_BLD_102
            else:
                tok = TOK_ERROR
        elif op == 0xED:  # SAVE
            tok = TOK_SAVE
            nxt = self._get_filtered(self.pos + 1)
            if nxt is not None and nxt.op == 0xEA:  # BEC
                tok = TOK_SAVE_BEC
                self.stmt_pos += 1
                self.pos += 1

        self.tok = tok
        self.node_op = TOKEN_TO_NODE_OP[tok] if 0 <= tok < len(TOKEN_TO_NODE_OP) else 0
        self._check_label()

    # --- Top-level entry (`FUN_100bdc2b`) ---

    def run(self) -> ReparseResult:
        if self.n == 0:
            return ReparseResult(ok=True, root=self.tree.root, stmts_total=0, stmts_consumed=0)

        net_label = self.stmts[0].label
        if net_label and net_label.startswith("_"):
            return ReparseResult(
                ok=False,
                root=None,
                error_code="INVALID_NETWORK_LABEL",
                error_detail=f"network label starts with '_': {net_label}",
                failed_stmt_index=1,
                stmts_total=self.n,
            )

        self._next_token()
        try:
            self._parse_network()
            if self.tok != TOK_EOF:
                raise _Fail("TRAILING_TOKENS", f"stopped at pos={self.pos} tok=0x{self.tok:02X}")
        except _Fail as exc:
            return ReparseResult(
                ok=False,
                root=None,
                network_label=net_label,
                error_code=exc.code,
                error_detail=exc.detail,
                failed_stmt_index=min(self.pos, self.n),
                failed_token=self.tok,
                stmts_total=self.n,
                stmts_consumed=max(0, min(self.pos - 1, self.n)),
            )

        self.tree.root.label = net_label
        return ReparseResult(
            ok=True,
            root=self.tree.root,
            network_label=net_label,
            stmts_total=self.n,
            stmts_consumed=self.n,
        )

    # --- Grammar Productions (PE-ICCAPX 0x100BF56D .. 0x100C279B) ---

    def _parse_network(self) -> None:
        """FUN_100bf56d: top-level network rule."""
        tk = self.tok
        if tk in (TOK_LOAD_2_CMP, TOK_A_BLD100):
            # FUN_100bf81d
            self.child_pos = 1
            self._parse_cmp_or_edge()
            self._parse_outputs()
            return
        if tk in (TOK_LOAD_1, TOK_LOAD_2, TOK_CALL_BOX):
            # Unconditional box (empty EN wire)
            self.child_pos = 1
            wire, _ = self.tree.create_item(0, self.parent_id, self.child_pos, 0xA9, wire_sentinel=0)
            self.last_node_id = wire.node_id
            self._parse_box_and_eno()
            return
        if tk in _OUTPUT_START_TOKS:
            self.child_pos = 0
            self._parse_outputs()
            return
        if tk in _LOGIC_START_TOKS:
            started_with_paren = tk in _PAREN_START_TOKS
            self.child_pos = 1
            self._parse_logic_expr()
            self._parse_post_logic()
            if self.tok in _LOGIC_START_TOKS:
                if not started_with_paren:
                    raise _Fail("UNEXPECTED_CONTINUATION", f"tok=0x{self.tok:02X}")
                self._parse_logic_expr()
            if self.tok in _OUTPUT_START_TOKS:
                self._parse_outputs()
            return
        raise _Fail("UNRECOGNIZED_START", f"tok=0x{tk:02X} op=0x{self.stmt.op:02X}" if self.stmt else f"tok=0x{tk:02X}")

    def _parse_cmp_or_edge(self) -> TreeNode:
        """FUN_100bf854: CMP (0x60..0x71) or POS/NEG (0x72/0x73)."""
        if self.tok == TOK_LOAD_2_CMP:
            op1, op2 = self.saved_op1, self.saved_op2
            self._next_token()
            if self.tok not in _CMP_TOKS:
                raise _Fail("EXPECTED_CMP", f"got tok=0x{self.tok:02X}")
            cmp_op = self.node_op
            pos_now = self.stmt_pos
            self._next_token()
            node, _ = self.tree.create_item(0, self.parent_id, self.child_pos, cmp_op, stmt_pos=pos_now)
            self.last_node_id = node.node_id
            self.tree.set_param(node.node_id, 1, op1.operand if op1 else None)
            self.tree.set_param(node.node_id, 2, op2.operand if op2 else None)
            return node
        if self.tok == TOK_A_BLD100:
            op1 = self.saved_op1
            self._next_token()
            if self.tok not in (TOK_FP, TOK_FN):
                raise _Fail("EXPECTED_FP_FN_AFTER_BLD100", f"got tok=0x{self.tok:02X}")
            op2 = self.stmt
            edge_op = self.node_op - 0x21  # 0x93->0x72 (POS), 0x94->0x73 (NEG)
            pos_now = self.stmt_pos
            self._next_token()
            node, _ = self.tree.create_item(0, self.parent_id, self.child_pos, edge_op, stmt_pos=pos_now)
            self.last_node_id = node.node_id
            self.tree.set_param(node.node_id, 1, op1.operand if op1 else None)
            self.tree.set_param(node.node_id, 2, op2.operand if op2 else None)
            return node
        raise _Fail("EXPECTED_CMP_OR_EDGE", f"tok=0x{self.tok:02X}")

    def _parse_box_and_eno(self) -> TreeNode:
        """FUN_100bfade -> FUN_100bfd0d + FUN_100bfb27."""
        box_node = self._parse_box_body()
        self.last_node_id = box_node.node_id
        self._parse_box_eno(box_node)
        return box_node

    def _parse_box_body(self) -> TreeNode:
        """FUN_100bfd0d: MOVE/Unary/Binary/Shift/Word/Convert box OR CALL box."""
        tk = self.tok
        if tk in (TOK_LOAD_1, TOK_LOAD_2):
            box_node, expected_eno_check = self._parse_alu_move_box()
            if self.tok in (TOK_SET, TOK_A, TOK_AN):
                if self.tok != expected_eno_check:
                    raise _Fail("ENO_OV_MISMATCH", f"got tok=0x{self.tok:02X} expected 0x{expected_eno_check:02X}")
                self._parse_eno_save_clr()
            return box_node
        if tk == TOK_CALL_BOX:
            st = self.stmt
            if st is None or st.call_info is None:
                raise _Fail("MISSING_CALL_INFO", "CALL box without call_info")
            call_op = _call_box_op(st.call_info.get("callee_kind", ""))
            if call_op == 0:
                raise _Fail("INVALID_CALL_KIND", str(st.call_info.get("callee_kind")))
            box_node, _ = self.tree.create_item(
                1,
                self.parent_id,
                self.child_pos,
                call_op,
                operand=st.operand,
                stmt_pos=self.stmt_pos,
                call_meta=st.call_info,
            )
            self.last_node_id = box_node.node_id
            self._bind_call_params(box_node, st.call_info, [])
            self._next_token()
            return box_node
        raise _Fail("EXPECTED_BOX_BODY", f"tok=0x{tk:02X}")

    def _parse_alu_move_box(self) -> tuple[TreeNode, int]:
        """FUN_100c0058: MOVE (`L x; T y`), Unary (`L x; op; T y`), Binary (`L x; L y; op; T z`)."""
        if self.tok == TOK_LOAD_1:
            op1 = self.stmt
            self._next_token()
            if self.tok == TOK_T:
                box_op = 0x0E  # MOVE
            elif self.tok in _UNARY_BOX_TOKS:
                box_op = self.node_op
                self._next_token()
            else:
                raise _Fail("EXPECTED_UNARY_OR_T", f"tok=0x{self.tok:02X}")
            if self.tok != TOK_T:
                raise _Fail("EXPECTED_T_AFTER_UNARY", f"tok=0x{self.tok:02X}")
            op_out = self.stmt
            pos_now = self.stmt_pos
            self._next_token()
            node, _ = self.tree.create_item(1, self.parent_id, self.child_pos, box_op, stmt_pos=pos_now)
            self.last_node_id = node.node_id
            self.tree.set_param(node.node_id, 1, op1.operand if op1 else None)
            self.tree.set_param(node.node_id, 2, op_out.operand if op_out else None)
        elif self.tok == TOK_LOAD_2:
            op1, op2 = self.saved_op1, self.saved_op2
            self._next_token()
            if self.tok not in _BINARY_BOX_TOKS:
                raise _Fail("EXPECTED_BINARY_OP", f"tok=0x{self.tok:02X}")
            box_op = self.node_op
            self._next_token()
            if self.tok != TOK_T:
                raise _Fail("EXPECTED_T_AFTER_BINARY", f"tok=0x{self.tok:02X}")
            op_out = self.stmt
            pos_now = self.stmt_pos
            self._next_token()
            node, _ = self.tree.create_item(1, self.parent_id, self.child_pos, box_op, stmt_pos=pos_now)
            self.last_node_id = node.node_id
            if 0x1C <= box_op <= 0x23:
                # PE-ICCAPX 0x100C0103: shift/rotate swaps L N; L IN -> pin1=IN, pin2=N
                op1, op2 = op2, op1
            self.tree.set_param(node.node_id, 1, op1.operand if op1 else None)
            self.tree.set_param(node.node_id, 2, op2.operand if op2 else None)
            self.tree.set_param(node.node_id, 3, op_out.operand if op_out else None)
        else:
            raise _Fail("EXPECTED_LOAD_BOX", f"tok=0x{self.tok:02X}")

        expected_check = TOK_SET if box_op in _SET_ENO_BOX_OPS else TOK_AN
        return node, expected_check

    def _parse_eno_save_clr(self) -> None:
        """FUN_100c03d8: `(SET | AN OV) ; [SAVE] ; [CLR]`."""
        if self.tok not in (TOK_SET, TOK_A, TOK_AN):
            raise _Fail("EXPECTED_ENO_SET_OV", f"tok=0x{self.tok:02X}")
        self._next_token()
        if self.tok == TOK_SAVE:
            self._next_token()
        if self.tok == TOK_CLR:
            self._next_token()

    def _parse_box_eno(self, box_node: TreeNode) -> None:
        """FUN_100bfb27: `NOP 0` (unused ENO) or `A BR` / `AN BR` + optional output."""
        if self.tok != TOK_NOP:
            if self.tok not in (TOK_A, TOK_AN):
                raise _Fail("EXPECTED_BOX_ENO", f"tok=0x{self.tok:02X}")
            if self.stmt is None or self.stmt.has_operand or self.stmt.area != 0x1F:
                raise _Fail("EXPECTED_BR_AFTER_BOX", f"area=0x{self.stmt.area:02X}" if self.stmt else "None")
        self._parse_q_or_eno_epilogue(expected_key=None)
        if self.tok in _OUTPUT_START_TOKS:
            # Non-branch outputs after ENO box only allowed when box is directly under NETWORK_ROOT (0xF0)
            if self.tok in (
                TOK_CC, TOK_CLR, TOK_MCR_OPEN, TOK_R_COIL, TOK_S_COIL,
                TOK_SAVE, TOK_SAVE_BEC, TOK_SET, TOK_JU, TOK_JC, TOK_JCN,
                TOK_UC_COIL, TOK_CD_COIL, TOK_CU_COIL,
            ):
                parent = self.tree.get(box_node.parent_id)
                if parent is None or parent.op != 0xF0:
                    if self.tok not in _COIL_LOOP_TOKS:
                        raise _Fail("OUTPUT_NOT_AT_ROOT", f"tok=0x{self.tok:02X}")
            self._parse_outputs()

    def _parse_q_or_eno_epilogue(self, expected_key: tuple[Any, ...] | None) -> None:
        """FUN_100bfc69: consume `NOP 0` (if end/next-branch) OR `A <expected_key/BR>`."""
        if self.tok == TOK_NOP:
            self._next_token()
            if self.tok in (
                TOK_EOF, TOK_ASSIGN_MIDLINE, TOK_FN, TOK_FP, TOK_NOT,
                TOK_O, TOK_ON, TOK_ON_PAREN, TOK_O_PAREN,
                TOK_A, TOK_AN, TOK_AN_PAREN, TOK_A_PAREN,
                TOK_X, TOK_XN, TOK_XN_PAREN, TOK_X_PAREN,
            ):
                return
            raise _Fail("UNEXPECTED_AFTER_NOP", f"tok=0x{self.tok:02X}")
        if self.tok == TOK_A:
            st = self.stmt
            if expected_key is None:
                # Expecting A BR (area 0x1F, no operand)
                if st is None or st.has_operand or st.area != 0x1F:
                    raise _Fail("EXPECTED_A_BR", f"got {st.operand if st else None}")
            else:
                if st is None or st.operand_key != expected_key:
                    raise _Fail("Q_OPERAND_MISMATCH", f"got {st.operand if st else None}")
            self._next_token()
            return
        raise _Fail("EXPECTED_Q_OR_NOP", f"tok=0x{self.tok:02X}")

    def _bind_call_params(
        self,
        box_node: TreeNode,
        call_info: dict[str, Any],
        bld103_keys: list[tuple[Any, ...] | None],
    ) -> None:
        """PE-ICCAPX FUN_100bfe23: attach CALL formal/actual params & match BLD 103 BOOL IN subtrees."""
        inst = call_info.get("instance_db")
        if inst:
            box_node.params[0] = inst
            box_node.param_names[0] = "INSTANCE"
        params = call_info.get("params") or []
        bool_in_total = 0
        bool_in_open = 0
        key_idx = 0
        for idx, p in enumerate(params, 1):
            formal = p.get("formal") or f"P{idx}"
            actual = p.get("actual")
            is_bool_in = bool(p.get("is_bool_in"))
            box_node.param_names[idx] = formal
            if is_bool_in:
                box_node.param_is_bool_in.add(idx)
                bool_in_total += 1
                if not actual or not p.get("connected", True):
                    bool_in_open += 1
                    box_node.params[idx] = None
                    # Insert open wire child under CALL box (FUN_100bfe23 line 539)
                    wire, _ = self.tree.create_item(
                        0, box_node.node_id, bool_in_total + 1, 0xA9, wire_sentinel=0
                    )
                    self.last_node_id = wire.node_id
                else:
                    # PE-ICCAPX FUN_100bfe23: every connected BOOL IN pin MUST have a matching BLD 103 wire!
                    if not bld103_keys:
                        raise _Fail("BLD103_COUNT_MISMATCH", f"connected BOOL IN {formal} without BLD 103")
                    if key_idx >= len(bld103_keys) or p.get("actual_key") != bld103_keys[key_idx]:
                        raise _Fail("BLD103_PARAM_MISMATCH", f"pin {formal}: {actual}")
                    key_idx += 1
                    box_node.params[idx] = actual
            else:
                box_node.params[idx] = actual
        # PE-ICCAPX FUN_100bfe23 line 557: (bool_in_total - bool_in_open) == len(bld103_keys)
        if (bool_in_total - bool_in_open) != len(bld103_keys) or key_idx != len(bld103_keys):
            raise _Fail("BLD103_COUNT_MISMATCH", f"connected={bool_in_total - bool_in_open} bld103={len(bld103_keys)}")

    def _parse_outputs(self) -> None:
        """FUN_100c042a: single coil, parallel coil chain, or `= L_tmp` branch split."""
        self.child_pos += 1
        tk = self.tok
        if tk == TOK_ASSIGN_BRANCH:
            self._parse_branch_split()
            self.active_branch_key = None
            return
        if tk not in _OUTPUT_START_TOKS:
            self.active_branch_key = None
            raise _Fail("EXPECTED_OUTPUT", f"tok=0x{tk:02X}")

        is_repeatable = tk in _COIL_LOOP_TOKS
        if not is_repeatable and self.branch_start_pos != 0:
            self.active_branch_key = None
            raise _Fail("NON_REPEATABLE_IN_BRANCH", f"tok=0x{tk:02X}")

        self._parse_single_output()

        # Check for parallel coils directly following (FUN_100c042a do-while loop)
        split_node: TreeNode | None = None
        saved_parent = self.parent_id
        saved_cpos = self.child_pos
        first = True
        while True:
            if self.tok in _NON_REPEATABLE_OUTPUT_TOKS:
                self.active_branch_key = None
                raise _Fail("SECOND_NON_REPEATABLE_OUTPUT", f"tok=0x{self.tok:02X}")
            if self.tok not in _COIL_LOOP_TOKS:
                break
            if first:
                first = False
                split_node, _ = self.tree.create_item(1, self.parent_id, self.child_pos, 0x03)
                br1, _ = self.tree.create_item(1, split_node.node_id, 0, 0xF1)
                self.tree.create_item(0, br1.node_id, 1, 0xA9, wire_sentinel=-1)
            assert split_node is not None
            brn, _ = self.tree.create_item(0, split_node.node_id, 0, 0xF1)
            self.tree.create_item(0, brn.node_id, 0, 0xA9, wire_sentinel=-1)
            self.parent_id = brn.node_id
            self.child_pos = 0
            self._parse_single_output()

        if split_node is not None:
            if not is_repeatable:
                self.active_branch_key = None
                raise _Fail("INVALID_PARALLEL_OUTPUT", "non-repeatable output wrapped")
            self.parent_id = saved_parent
            self.child_pos = saved_cpos

        self.active_branch_key = None

    def _parse_single_output(self) -> TreeNode:
        """FUN_100c0756 -> FUN_100c0916 (timer/counter preset coil) or FUN_100c07e0 (coil/jump/MCR/OPN)."""
        tk = self.tok
        if tk in (
            TOK_LOAD_S_COIL, TOK_TIMER_SF_COIL, TOK_TIMER_SD_COIL,
            TOK_TIMER_SP_COIL, TOK_TIMER_SS_COIL, TOK_TIMER_SE_COIL,
        ):
            op1, op2 = self.saved_op1, self.saved_op2
            node, _ = self.tree.create_item(0, self.parent_id, self.child_pos, self.node_op, stmt_pos=self.stmt_pos)
            self.last_node_id = node.node_id
            self.tree.set_param(node.node_id, 1, op2.operand if op2 else None)
            self.tree.set_param(node.node_id, 2, op1.operand if op1 else None)
            self._next_token()
            return node

        # FUN_100c07e0
        parent = self.tree.get(self.parent_id)
        if parent is None:
            raise _Fail("INVALID_PARENT", f"parent_id={self.parent_id}")
        n_children = len(parent.children)
        st = self.stmt

        if tk == TOK_JU:
            if self.pos != 1:
                raise _Fail("JU_NOT_AT_START", f"pos={self.pos}")
        elif tk in (
            TOK_ASSIGN_COIL, TOK_MCR_OPEN, TOK_R_COIL, TOK_S_COIL,
            TOK_SAVE_BEC, TOK_JC, TOK_JCN, TOK_CD_COIL, TOK_CU_COIL,
        ):
            if n_children == 0:
                raise _Fail("COIL_WITHOUT_INPUT", f"tok=0x{tk:02X}")
        elif tk in (TOK_CC, TOK_UC_COIL):
            if st is None or not st.uc_cc_valid:
                raise _Fail("INVALID_UC_CC_TARGET", st.operand if st else "")
            if n_children == 0 and tk == TOK_CC:
                raise _Fail("CC_WITHOUT_INPUT", "")
            if n_children == 1 and tk == TOK_UC_COIL:
                raise _Fail("UC_WITH_INPUT", "")
            if n_children > 1:
                raise _Fail("UC_CC_BAD_ARITY", f"n_children={n_children}")
        elif tk not in (TOK_OPN, TOK_CLR, TOK_MCRA, TOK_MCRD, TOK_MCR_CLOSE, TOK_SAVE, TOK_SET):
            raise _Fail("UNEXPECTED_COIL_TOK", f"tok=0x{tk:02X}")

        lbl = st.jump_target if (st is not None and tk in (TOK_JU, TOK_JC, TOK_JCN)) else None
        oper = None if lbl is not None else (st.operand if st is not None else None)
        node, _ = self.tree.create_item(
            0, self.parent_id, self.child_pos, self.node_op,
            operand=oper, label=lbl, stmt_pos=self.stmt_pos,
            call_meta=st.call_info if st is not None and tk == TOK_UC_COIL else None,
        )
        self.last_node_id = node.node_id
        self._next_token()
        return node

    def _parse_branch_split(self) -> None:
        """FUN_100c09ba: `= L_tmp ; <branch_1> ; <branch_2> ...`."""
        st = self.stmt
        if self.tok != TOK_ASSIGN_BRANCH or st is None:
            raise _Fail("EXPECTED_ASSIGN_BRANCH", f"tok=0x{self.tok:02X}")
        l_bit = self._l_bit(st)
        self.max_l_bit = l_bit
        if self.min_l_bit < 0:
            self.min_l_bit = l_bit
        branch_key = st.operand_key
        saved_parent = self.parent_id
        saved_cpos = self.child_pos

        split_node, _ = self.tree.create_item(0, self.parent_id, 0, 0x03, operand=st.operand, stmt_pos=self.stmt_pos)
        self.parent_id = split_node.node_id
        self.child_pos = 1
        self.active_branch_key = None
        self._next_token()

        self.branch_start_pos = self.pos
        has_more = branch_key is not None and self._find_next_branch_use(branch_key)
        self.active_branch_key = branch_key
        if has_more and self.tok not in _LOGIC_START_TOKS:
            has_more = False

        while has_more:
            self._parse_branch(split_node.node_id)
            self.active_branch_key = None
            self.branch_start_pos = self.pos
            has_more = branch_key is not None and self._find_next_branch_use(branch_key)
            self.active_branch_key = branch_key

        if len(split_node.children) < 2:
            self.parent_id = saved_parent
            self.child_pos = saved_cpos
            raise _Fail("BRANCH_SPLIT_LT_2", f"branches={len(split_node.children)}")

        self.parent_id = saved_parent
        self.child_pos = saved_cpos

    def _parse_branch(self, split_id: int) -> None:
        """FUN_100c0b31: one `0xF1` branch inside `0x03` BRANCH_SPLIT."""
        if self.tok not in _LOGIC_START_TOKS:
            raise _Fail("INVALID_BRANCH_START", f"tok=0x{self.tok:02X}")
        br_node, _ = self.tree.create_item(0, split_id, 0, 0xF1)
        self.parent_id = br_node.node_id
        self.child_pos = 1
        self._parse_logic_expr()
        self._parse_branch_tail()
        if br_node.branch_ref_count != 1:
            raise _Fail("BRANCH_REF_COUNT", f"expected 1 L_tmp ref, got {br_node.branch_ref_count}")
        br_node.branch_ref_count = 0

    def _parse_branch_tail(self) -> None:
        """FUN_100c0c66: tail of a branch (gated box, or optional `BLD 102` + more AND/OR + outputs)."""
        if self.tok in _GATED_BOX_TOKS:
            self._parse_gated_box()
            return
        if self.tok == TOK_BLD_102:
            self._next_token()
        last_node = self._parse_and_tail(self.tree.get(self.last_node_id), allow_midline_reject=False)
        self._parse_or_xor_tail(wrap_root=False, last_node=last_node, branch_count_ref=[1], active_gate_op=[0])
        self._parse_outputs()

    def _parse_post_logic(self) -> None:
        """FUN_100c225e: after boolean logic, parse either gated box (`FUN_100c14c7`) or outputs (`FUN_100c042a`)."""
        if self.tok in _GATED_BOX_TOKS:
            self._parse_gated_box()
        elif self.tok in _OUTPUT_START_TOKS:
            self._parse_outputs()
        else:
            raise _Fail("EXPECTED_BOX_OR_OUTPUT", f"tok=0x{self.tok:02X}")

    def _parse_gated_box(self) -> TreeNode:
        """FUN_100c14c7: CALL+BLD103 (0x08), JNB-gated box (0x6B), Timer/Counter/SR/RS."""
        saved_parent = self.parent_id
        saved_cpos = self.child_pos
        try:
            if self.tok == TOK_ASSIGN_BLD103:
                return self._parse_call_with_bld103()
            if self.tok == TOK_JNB:
                self._next_token()
                return self._parse_box_and_eno()
            box_node = self._parse_timer_counter_ff_box()
            if self.tok in _OUTPUT_START_TOKS:
                self._parse_outputs()
            return box_node
        finally:
            self.parent_id = saved_parent
            self.child_pos = saved_cpos

    def _parse_call_with_bld103(self) -> TreeNode:
        """FUN_100c1604: `<expr_1> ; = L_a ; BLD 103 ... [en ; JNB lbl] ; CALL ... ; (NOP 0 | A BR)`."""
        # Wrap existing child (expr_1) into placeholder box node
        box_node, _ = self.tree.create_item(1, self.parent_id, self.child_pos, 0x46)
        saved_parent = self.parent_id
        saved_cpos = self.child_pos
        self.parent_id = box_node.node_id
        self.child_pos = 1
        # Insert open EN wire as child 1 (later replaced if JNB EN expression appears!)
        en_wire, _ = self.tree.create_item(0, box_node.node_id, 1, 0xA9, wire_sentinel=0)
        self.last_node_id = en_wire.node_id
        self.child_pos = 2

        bld103_keys: list[tuple[Any, ...] | None] = []
        while self.tok == TOK_ASSIGN_BLD103:
            bld103_keys.append(self.saved_op1.operand_key if self.saved_op1 else None)
            # FUN_100c1844
            self.child_pos += 1
            self._next_token()
            if self.tok != TOK_CALL_BOX:
                self._parse_logic_expr()

        if self.tok == TOK_JNB:
            # Remove placeholder open EN wire; move last parsed child (EN expr!) to position 0 (EN pin)!
            if len(box_node.children) < 2:
                raise _Fail("CALL_JNB_MISSING_EN", "")
            box_node.children.pop(0)  # remove en_wire
            en_expr = box_node.children.pop(-1)
            box_node.children.insert(0, en_expr)
            self._next_token()
        elif self.tok != TOK_CALL_BOX:
            raise _Fail("EXPECTED_CALL_OR_JNB_AFTER_BLD103", f"tok=0x{self.tok:02X}")

        self.parent_id = saved_parent
        self.child_pos = saved_cpos

        if self.tok != TOK_CALL_BOX or self.stmt is None or self.stmt.call_info is None:
            raise _Fail("EXPECTED_CALL_BOX", f"tok=0x{self.tok:02X}")
        st = self.stmt
        call_op = _call_box_op(st.call_info.get("callee_kind", ""))
        if call_op == 0:
            raise _Fail("INVALID_CALL_KIND", str(st.call_info.get("callee_kind")))
        box_node.op = call_op
        box_node.operand = st.operand
        box_node.stmt_pos = self.stmt_pos
        box_node.call_meta = deepcopy(st.call_info)
        self._bind_call_params(box_node, st.call_info, bld103_keys)
        self.last_node_id = box_node.node_id
        self._next_token()
        self._parse_box_eno(box_node)
        return box_node

    def _parse_timer_counter_ff_box(self) -> TreeNode:
        """FUN_100c18be: Timer box (0x06..0x0A), Counter box (0x0B..0x0D), or SR/RS (0x04..0x05)."""
        tk = self.tok
        if tk in (TOK_TIMER_SF_BOX, TOK_TIMER_SD_BOX, TOK_TIMER_SP_BOX, TOK_TIMER_SS_BOX, TOK_TIMER_SE_BOX):
            return self._parse_timer_box()
        if tk in (TOK_R_BOX, TOK_S_BOX):
            return self._parse_ff_box()
        if tk in (TOK_CD_BOX, TOK_CU_BOX):
            return self._parse_counter_box()
        raise _Fail("EXPECTED_TCF_BOX", f"tok=0x{tk:02X}")

    def _parse_timer_box(self) -> TreeNode:
        """FUN_100c192c: S5 Timer box (S_PULSE/S_PEXT/S_ODT/S_ODTS/S_OFFDT)."""
        tv_stmt, t_stmt = self.saved_op1, self.saved_op2
        box_node, _ = self.tree.create_item(
            1, self.parent_id, self.child_pos, self.node_op,
            operand=t_stmt.operand if t_stmt else None,
            operand_raw={"key": t_stmt.operand_key if t_stmt else None},
            stmt_pos=self.stmt_pos,
        )
        self.last_node_id = box_node.node_id
        self._next_token()
        self.tree.set_param(box_node.node_id, 2, tv_stmt.operand if tv_stmt else None)
        saved_parent, saved_cpos = self.parent_id, self.child_pos
        self.parent_id = box_node.node_id
        self.child_pos = 2
        self._parse_tc_tail(box_node, base_pin=2)
        self.parent_id = saved_parent
        self.child_pos = saved_cpos
        return box_node

    def _parse_counter_box(self) -> TreeNode:
        """FUN_100c1c46: S5 Counter box (S_CUD / S_CU / S_CD)."""
        c_stmt = self.stmt
        assert c_stmt is not None
        if self.tok == TOK_CD_BOX:
            box_node, _ = self.tree.create_item(
                1, self.parent_id, self.child_pos, 0x0D,  # S_CD
                operand=c_stmt.operand,
                operand_raw={"key": c_stmt.operand_key},
                stmt_pos=self.stmt_pos,
            )
            self._next_token()
            if self.tok != TOK_BLD_101:
                raise _Fail("EXPECTED_BLD101_AFTER_CD", f"tok=0x{self.tok:02X}")
            self._next_token()
            base_pin = 3
            next_cpos = 1
        elif self.tok == TOK_CU_BOX:
            self._next_token()
            # FUN_100c1edb: BLD 101 -> S_CU; NOP 0 -> S_CUD with open CD; <logic>; CD -> S_CUD
            if self.tok == TOK_BLD_101:
                box_node, _ = self.tree.create_item(
                    1, self.parent_id, self.child_pos, 0x0C,  # S_CU
                    operand=c_stmt.operand,
                    operand_raw={"key": c_stmt.operand_key},
                    stmt_pos=self.stmt_pos,
                )
                self._next_token()
                base_pin = 3
                next_cpos = 1
            elif self.tok == TOK_NOP:
                box_node, _ = self.tree.create_item(
                    1, self.parent_id, self.child_pos, 0x0B,  # S_CUD
                    operand=c_stmt.operand,
                    operand_raw={"key": c_stmt.operand_key},
                    stmt_pos=self.stmt_pos,
                )
                self.tree.create_item(0, box_node.node_id, 0, 0xA9, wire_sentinel=0)
                self._next_token()
                base_pin = 4
                next_cpos = 2
            elif self.tok in _LOGIC_START_TOKS:
                box_node, _ = self.tree.create_item(
                    1, self.parent_id, self.child_pos, 0x0B,  # S_CUD
                    operand=c_stmt.operand,
                    operand_raw={"key": c_stmt.operand_key},
                    stmt_pos=self.stmt_pos,
                )
                sp, sc = self.parent_id, self.child_pos
                self.parent_id = box_node.node_id
                self.child_pos = 2
                self._parse_logic_expr()
                if self.tok != TOK_CD_BOX:
                    raise _Fail("EXPECTED_CD_IN_CUD", f"tok=0x{self.tok:02X}")
                self._next_token()
                self.parent_id = sp
                self.child_pos = sc
                base_pin = 4
                next_cpos = 2
            else:
                raise _Fail("EXPECTED_CU_CONTINUATION", f"tok=0x{self.tok:02X}")
        else:
            raise _Fail("EXPECTED_COUNTER_BOX", f"tok=0x{self.tok:02X}")

        saved_parent, saved_cpos = self.parent_id, self.child_pos
        self.parent_id = box_node.node_id
        self.child_pos = next_cpos
        # FUN_100c1d42: Counter S+PV pin (`FUN_100c1db3`) + R/CV/CV_BCD/Q (`FUN_100c1a11`)
        self._parse_counter_set_pin(box_node, base_pin)
        self.child_pos += 1
        self._parse_tc_tail(box_node, base_pin)
        self.parent_id = saved_parent
        self.child_pos = saved_cpos
        self.last_node_id = box_node.node_id
        return box_node

    def _parse_counter_set_pin(self, box_node: TreeNode, pv_pin: int) -> None:
        """FUN_100c1db3: `NOP 0; NOP 0` (unused S+PV) OR `<logic>; L PV; S C`."""
        self.child_pos += 1
        if self.tok == TOK_NOP:
            self._next_token()
            if self.tok != TOK_NOP:
                raise _Fail("EXPECTED_SECOND_NOP_COUNTER_SET", f"tok=0x{self.tok:02X}")
            self.tree.create_item(0, self.parent_id, self.child_pos, 0xA9, wire_sentinel=0)
            self._next_token()
            return
        if self.tok not in _LOGIC_START_TOKS:
            raise _Fail("EXPECTED_COUNTER_SET_INPUT", f"tok=0x{self.tok:02X}")
        self._parse_logic_expr()
        if self.tok == TOK_LOAD_1:
            pv_stmt = self.stmt
            self.tree.set_param(box_node.node_id, pv_pin, pv_stmt.operand if pv_stmt else None)
            self._next_token()
            if self.tok != TOK_S_BOX:
                raise _Fail("EXPECTED_S_AFTER_COUNTER_PV", f"tok=0x{self.tok:02X}")
            self._next_token()
            return
        if self.tok == TOK_LOAD_S_COIL:
            pv_stmt = self.saved_op1
            self.tree.set_param(box_node.node_id, pv_pin, pv_stmt.operand if pv_stmt else None)
            self._next_token()
            return
        raise _Fail("EXPECTED_L_PV_S_C", f"tok=0x{self.tok:02X}")

    def _parse_tc_tail(self, box_node: TreeNode, base_pin: int) -> None:
        """FUN_100c1a11: Timer/Counter `R` pin (`FUN_100c1ba7`), `BI/CV` (`L; T` or `NOP 0`), `BCD/CV_BCD` (`LC; T` or `NOP 0`), `Q` (`A T/C` or `NOP 0`)."""
        # 1. R pin (FUN_100c1ba7)
        if self.tok == TOK_NOP:
            self.tree.create_item(0, self.parent_id, self.child_pos, 0xA9, wire_sentinel=0)
            self._next_token()
        elif self.tok in _LOGIC_START_TOKS:
            self._parse_logic_expr()
            if self.tok == TOK_R_BOX:
                self._next_token()
        else:
            raise _Fail("EXPECTED_TC_R_PIN", f"tok=0x{self.tok:02X}")

        # 2. BI / CV pin (FUN_100c1ae7): `L T/C; T out` or `NOP 0`
        if self.tok == TOK_LOAD_1:
            self._next_token()
            if self.tok != TOK_T:
                raise _Fail("EXPECTED_T_AFTER_TC_L", f"tok=0x{self.tok:02X}")
            self.tree.set_param(box_node.node_id, base_pin + 2, self.stmt.operand if self.stmt else None)
            self._next_token()
        elif self.tok == TOK_NOP:
            self.tree.set_param(box_node.node_id, base_pin + 2, None)
            self._next_token()
        else:
            raise _Fail("EXPECTED_TC_BI_OR_NOP", f"tok=0x{self.tok:02X}")

        # 3. BCD / CV_BCD pin (FUN_100c1b47): `LC T/C; T out` or `NOP 0`
        if self.tok == TOK_LC:
            self._next_token()
            if self.tok != TOK_T:
                raise _Fail("EXPECTED_T_AFTER_TC_LC", f"tok=0x{self.tok:02X}")
            self.tree.set_param(box_node.node_id, base_pin + 3, self.stmt.operand if self.stmt else None)
            self._next_token()
        elif self.tok == TOK_NOP:
            self.tree.set_param(box_node.node_id, base_pin + 3, None)
            self._next_token()
        else:
            raise _Fail("EXPECTED_TC_BCD_OR_NOP", f"tok=0x{self.tok:02X}")

        # 4. Q pin (FUN_100bfc69): `A T/C` or `NOP 0`
        tkey = (box_node.operand_raw or {}).get("key")
        self._parse_q_or_eno_epilogue(expected_key=tkey)

    def _parse_ff_box(self) -> TreeNode:
        """FUN_100c20e8 + FUN_100c219f: SR (`0x04`) / RS (`0x05`) flip-flop box."""
        st = self.stmt
        assert st is not None
        box_node, _ = self.tree.create_item(
            1, self.parent_id, self.child_pos, self.node_op,
            operand=st.operand, operand_raw={"key": st.operand_key}, stmt_pos=self.stmt_pos,
        )
        self.last_node_id = box_node.node_id
        self._next_token()

        # Second input pin (R for SR, S for RS) — FUN_100c219f
        saved_parent, saved_cpos = self.parent_id, self.child_pos
        self.parent_id = box_node.node_id
        self.child_pos = 2
        if self.tok == TOK_NOP:
            self.tree.create_item(0, self.parent_id, self.child_pos, 0xA9, wire_sentinel=0)
            self._next_token()
        elif self.tok in _LOGIC_START_TOKS:
            self._parse_logic_expr()
            if self.tok not in (TOK_R_BOX, TOK_S_BOX):
                raise _Fail("EXPECTED_FF_SECOND_OP", f"tok=0x{self.tok:02X}")
            self._next_token()
        else:
            raise _Fail("EXPECTED_FF_SECOND_PIN", f"tok=0x{self.tok:02X}")
        self.parent_id = saved_parent
        self.child_pos = saved_cpos

        # Q output (`A <ff>` or `NOP 0`)
        self._parse_q_or_eno_epilogue(expected_key=st.operand_key)
        return box_node

    def _parse_logic_expr(self) -> TreeNode:
        """FUN_100c2636: boolean expression (OR/XOR chain or AND chain -> OR/XOR tail)."""
        saved_parent, saved_cpos = self.parent_id, self.child_pos
        tk = self.tok
        if tk in (TOK_O, TOK_ON, TOK_ON_PAREN, TOK_O_PAREN, TOK_X, TOK_XN, TOK_XN_PAREN, TOK_X_PAREN):
            gate_op = self.node_op  # 0x01 (OR) or 0x31 (XOR)
            gate_node, _ = self.tree.create_item(0, self.parent_id, self.child_pos, gate_op, stmt_pos=self.stmt_pos)
            self.last_node_id = gate_node.node_id
            self.parent_id = gate_node.node_id
            self.child_pos = 0
            self._parse_or_xor_operand()
            self.child_pos = 1
            cnt = [1]
            self._parse_or_xor_tail(wrap_root=False, last_node=gate_node, branch_count_ref=cnt, active_gate_op=[gate_op])
            self.parent_id = saved_parent
            self.child_pos = saved_cpos
            if cnt[0] < 2:
                raise _Fail("OR_XOR_LT_2_OPERANDS", f"op=0x{gate_op:02X} count={cnt[0]}")
            return gate_node

        if tk in (TOK_ASSIGN_MIDLINE, TOK_FN, TOK_FP, TOK_NOT, TOK_A, TOK_AN, TOK_AN_PAREN, TOK_A_PAREN):
            node = self._parse_and_chain(allow_midline_reject=False)
            cnt = [0]
            gate_op_ref = [0]
            node = self._parse_or_xor_tail(wrap_root=True, last_node=node, branch_count_ref=cnt, active_gate_op=gate_op_ref)
            self.parent_id = saved_parent
            self.child_pos = saved_cpos
            if cnt[0] == 1:
                raise _Fail("OR_XOR_SINGLE_OPERAND", "")
            return node

        raise _Fail("EXPECTED_LOGIC_EXPR", f"tok=0x{tk:02X}")

    def _parse_and_chain(self, *, allow_midline_reject: bool) -> TreeNode:
        """FUN_100c25df: primary + `_parse_and_tail`."""
        if self.tok not in (TOK_A, TOK_AN, TOK_AN_PAREN, TOK_A_PAREN):
            raise _Fail("EXPECTED_AND_CHAIN", f"tok=0x{self.tok:02X}")
        node = self._parse_primary(allow_midline_reject=allow_midline_reject)
        return self._parse_and_tail(node, allow_midline_reject=allow_midline_reject)

    def _parse_and_tail(self, cur_node: TreeNode | None, *, allow_midline_reject: bool) -> TreeNode:
        """FUN_100c0d2b: `A`/`AN`/`A(`/ `AN(` / `NOT` / `FP` / `FN` / `#` sequence."""
        saved_parent, saved_cpos = self.parent_id, self.child_pos
        and_node: TreeNode | None = None
        need_wrap = False

        while True:
            tk = self.tok
            if tk in (TOK_ASSIGN_MIDLINE, TOK_FP, TOK_FN):
                self.parent_id = saved_parent
                self.child_pos = saved_cpos
                cur_node = self._parse_primary(allow_midline_reject=allow_midline_reject)
                and_node = None
                need_wrap = True
            elif tk == TOK_NOT:
                # Consume NOT and invert target node (FUN_100c0d2b lines 1531-1625)
                self._next_token()
                target = and_node if and_node is not None else cur_node
                if target is None:
                    raise _Fail("NOT_WITHOUT_TARGET", "")
                cat = target.category
                wrap_in_not_and = False
                if cat == 3:
                    if target.op in (0x01, 0x02):
                        if target.negated:
                            wrap_in_not_and = True
                        else:
                            target.negated = True
                    elif target.op == 0x31:
                        if target.negated:
                            raise _Fail("DOUBLE_NOT_XOR", "")
                        target.negated = True
                    elif target.op in (0x93, 0x94, 0xAA) or (target.op == 0xA9 and target.wire_sentinel != -1):
                        if target.negated:
                            wrap_in_not_and = True
                        else:
                            target.negated = True
                    elif target.op == 0xA9 and target.wire_sentinel == -1:
                        wrap_in_not_and = True
                elif cat in (4, 7):
                    if target.negated:
                        wrap_in_not_and = True
                    else:
                        target.negated = True
                elif cat == 5:
                    wrap_in_not_and = True
                else:
                    if target.negated:
                        raise _Fail("DOUBLE_NOT_NODE", f"cat={cat}")

                if wrap_in_not_and:
                    self.parent_id = saved_parent
                    self.child_pos = saved_cpos
                    wrapper, _ = self.tree.create_item(1, saved_parent, saved_cpos, 0x02, negated=True)
                    self.parent_id = wrapper.node_id
                    self.child_pos = 1
                    cur_node = wrapper
                    and_node = wrapper
                    self.last_node_id = wrapper.node_id
                need_wrap = True
            elif tk in (TOK_A, TOK_AN, TOK_AN_PAREN, TOK_A_PAREN):
                if need_wrap or (self.parent_id == saved_parent and self.child_pos <= saved_cpos):
                    self.parent_id = saved_parent
                    self.child_pos = saved_cpos
                    and_node, _ = self.tree.create_item(1, saved_parent, saved_cpos, 0x02)
                    self.parent_id = and_node.node_id
                    self.child_pos = 1
                    self.last_node_id = and_node.node_id
                    need_wrap = False
                self.child_pos += 1
                cur_node = self._parse_primary(allow_midline_reject=allow_midline_reject)
            else:
                break

        if and_node is not None:
            p = self.tree.get(saved_parent)
            if p is not None and p.op == 0x02 and self.tok not in _GATED_BOX_TOKS and self.tok not in _OR_XOR_TOKS:
                if and_node.op == 0x02 and not and_node.negated:
                    self.parent_id = saved_parent
                    self.child_pos = saved_cpos
                    raise _Fail("NESTED_UNNEGATED_AND", "")
            cur_node = and_node

        self.parent_id = saved_parent
        self.child_pos = saved_cpos
        assert cur_node is not None
        return cur_node

    def _parse_primary(self, *, allow_midline_reject: bool) -> TreeNode:
        """FUN_100c123e: contact (`A`/`AN`), midline (`#`/`FP`/`FN`), `NOT`, or `A(...)`."""
        tk = self.tok
        if tk in (TOK_A, TOK_AN):
            return self._parse_contact()
        if tk in (TOK_ASSIGN_MIDLINE, TOK_FP, TOK_FN):
            if allow_midline_reject:
                raise _Fail("MIDLINE_IN_BARE_O", f"tok=0x{tk:02X}")
            st = self.stmt
            if tk == TOK_ASSIGN_MIDLINE and st is not None and st.area == 7 and not st.is_local:
                # PE-ICCAPX FUN_100c2bd3 line 1752: raw L-address forbidden on MIDLINE_OUT #
                raise _Fail("MIDLINE_RAW_L_FORBIDDEN", st.operand or "")
            node, _ = self.tree.create_item(
                1, self.parent_id, self.child_pos, self.node_op,
                operand=st.operand if st else None, stmt_pos=self.stmt_pos,
            )
            self.last_node_id = node.node_id
            self._next_token()
            return node
        if tk == TOK_NOT:
            self._next_token()
            cur = self.tree.get(self.last_node_id)
            assert cur is not None
            return cur
        if tk in (TOK_A_PAREN, TOK_AN_PAREN):
            if tk != TOK_A_PAREN:
                # PE-ICCAPX FUN_100c14a1: `AN(` is rejected in LAD/FBD!
                raise _Fail("AN_PAREN_REJECTED", "")
            self._next_token()
            inner = self._parse_paren_inner()
            if self.tok == TOK_CLOSE_PAREN:
                self._next_token()
            return inner
        raise _Fail("EXPECTED_PRIMARY", f"tok=0x{tk:02X}")

    def _parse_contact(self) -> TreeNode:
        """FUN_100c133a: contact `0x90`, status bit `0x95..0x9E`, or branch-wire `0xA9 (-1)`."""
        st = self.stmt
        assert st is not None
        tk = self.tok
        if tk not in (TOK_A, TOK_AN, TOK_O, TOK_ON, TOK_X, TOK_XN):
            raise _Fail("EXPECTED_CONTACT", f"tok=0x{tk:02X}")
        neg = tk in (TOK_AN, TOK_ON, TOK_XN)

        lb = self._l_bit(st)
        if self.min_l_bit >= 0 and self.min_l_bit <= lb <= self.max_l_bit:
            # Implicit branch wire `A L_tmp` -> WIRE(0xA9, sentinel=-1) and bump enclosing 0xF1 refcount!
            p = self.tree.get(self.parent_id)
            while p is not None and p.op != 0xF1:
                p = self.tree.get(p.parent_id)
            if p is None:
                raise _Fail("BRANCH_WIRE_OUTSIDE_BRANCH", st.operand or "")
            p.branch_ref_count += 1
            node, _ = self.tree.create_item(
                0, self.parent_id, self.child_pos, 0xA9,
                negated=neg, stmt_pos=self.stmt_pos, wire_sentinel=-1,
            )
            self.last_node_id = node.node_id
            self._next_token()
            return node

        if not st.has_operand and st.area in STATUS_SUBCODE_TO_OP:
            op_id = STATUS_SUBCODE_TO_OP[st.area]
            node, _ = self.tree.create_item(
                0, self.parent_id, self.child_pos, op_id,
                negated=neg, stmt_pos=self.stmt_pos,
            )
        else:
            node, _ = self.tree.create_item(
                0, self.parent_id, self.child_pos, 0x90,
                operand=st.operand, negated=neg, stmt_pos=self.stmt_pos,
            )
        self.last_node_id = node.node_id
        self._next_token()
        return node

    def _parse_or_xor_tail(
        self,
        *,
        wrap_root: bool,
        last_node: TreeNode,
        branch_count_ref: list[int],
        active_gate_op: list[int],
    ) -> TreeNode:
        """FUN_100c230d: zero or more OR / XOR branches (`O`, `ON`, `O(`, `O` bare, `X`, `XN`, `X(`)."""
        saved_parent, saved_cpos = self.parent_id, self.child_pos
        result = last_node
        while self.tok in _OR_XOR_TOKS:
            gate_op = TOKEN_TO_NODE_OP[self.tok]  # 0x01 (OR) or 0x31 (XOR)
            if wrap_root and self.parent_id == saved_parent and self.child_pos <= saved_cpos:
                active_gate_op[0] = gate_op
                wrapper, _ = self.tree.create_item(1, saved_parent, saved_cpos, gate_op)
                self.parent_id = wrapper.node_id
                self.child_pos = 1
                self.last_node_id = wrapper.node_id
                result = wrapper
                branch_count_ref[0] = 1
            branch_count_ref[0] += 1
            if active_gate_op[0] != gate_op:
                self.parent_id = saved_parent
                self.child_pos = saved_cpos
                raise _Fail("MIXED_OR_XOR", f"expected 0x{active_gate_op[0]:02X}, got 0x{gate_op:02X}")
            self.child_pos += 1
            if self.tok == TOK_O_BARE:
                self._next_token()
                self._parse_and_chain(allow_midline_reject=True)
            else:
                self._parse_or_xor_operand()
        if wrap_root:
            self.parent_id = saved_parent
            self.child_pos = saved_cpos
        return result

    def _parse_or_xor_operand(self) -> TreeNode:
        """FUN_100c2490: one operand of an OR (`0x01`) or XOR (`0x31`) gate."""
        tk = self.tok
        if tk in (TOK_O, TOK_ON, TOK_X, TOK_XN):
            return self._parse_contact()
        if tk in (TOK_O_PAREN, TOK_ON_PAREN, TOK_X_PAREN, TOK_XN_PAREN):
            gate_op = TOKEN_TO_NODE_OP[tk]
            if tk not in (TOK_O_PAREN, TOK_X_PAREN):
                # PE-ICCAPX FUN_100c25b2: `ON(` and `XN(` rejected in LAD/FBD!
                raise _Fail("NEGATED_PAREN_REJECTED", f"tok=0x{tk:02X}")
            self._next_token()
            inner = self._parse_paren_inner()
            if self.tok == TOK_CLOSE_PAREN:
                self._next_token()
            if gate_op == 0x01 and inner.op == 0x01 and not inner.negated:
                parent = self.tree.get(inner.parent_id)
                if parent is not None and parent.op == 0x01:
                    raise _Fail("REDUNDANT_NESTED_OR", "")
            return inner
        raise _Fail("EXPECTED_OR_XOR_OPERAND", f"tok=0x{tk:02X}")

    def _parse_paren_inner(self) -> TreeNode:
        """FUN_100c279b: inner body of `A(...)` / `O(...)` / `X(...)`."""
        tk = self.tok
        if tk in (TOK_LOAD_1, TOK_LOAD_2, TOK_CALL_BOX):
            saved_cpos = self.child_pos
            self.child_pos = 0
            wire, _ = self.tree.create_item(0, self.parent_id, 0, 0xA9, wire_sentinel=0)
            self.last_node_id = wire.node_id
            # Note: inside parenthesized expression, wrap last child (wire)
            self.child_pos = len(self.tree.get(self.parent_id).children)
            node = self._parse_box_and_eno()
            self.child_pos = saved_cpos
            return node
        if tk in (TOK_LOAD_2_CMP, TOK_A_BLD100):
            return self._parse_cmp_or_edge()
        if tk in _LOGIC_START_TOKS:
            node = self._parse_logic_expr()
            if self.tok in _GATED_BOX_TOKS:
                node = self._parse_gated_box()
            cat = node.category
            if cat == 3 and node.op in (0x01, 0x31) and len(node.children) < 2:
                raise _Fail("PAREN_OR_XOR_LT_2", "")
            if cat == 5:
                raise _Fail("PAREN_SINGLE_CONTACT", f"op=0x{node.op:02X}")
            return node
        raise _Fail("INVALID_PAREN_INNER", f"tok=0x{tk:02X}")


def _call_box_op(kind: str) -> int:
    return {"FC": 0x46, "SFC": 0x47, "FB": 0x48, "SFB": 0x49}.get(kind, 0)


def reparse_network(stmts: list[AlistStmt], *, declared_temp_bits: int = 0) -> ReparseResult:
    """Parse one reduced STL (`alist`) network into a canonical STEP 7 LAD/FBD tree."""
    return _Reparser(stmts, declared_temp_bits=declared_temp_bits).run()


# ---------------------------------------------------------------------------
# 4. Canonical `tree_parse` Emitter (Tree -> STL, PE-ICCAPX 0x100BD9B7/BB75F/BD256)
# ---------------------------------------------------------------------------

@dataclass
class EmittedStmt:
    """One canonical STL instruction emitted by `emit_alist(tree)`."""

    op: int
    operand: str | None = None
    area: int = 0
    has_operand: bool = False
    label: str | None = None
    jump_target: str | None = None
    bld_arg: int | None = None
    call_meta: dict[str, Any] | None = None


class _TreeEmitter:
    """Inverse emitter faithfully mirroring PE-ICCAPX `tree_parse` (`FUN_100bd9b7` / `BB75F` / `BD256`)."""

    def __init__(self, root: TreeNode) -> None:
        self.root = root
        self.out: list[EmittedStmt] = []
        self._lbl_seq = 0
        self._tmp_depth = 0
        self._nodes: dict[int, TreeNode] = {}
        self._index_nodes(root)

    def _index_nodes(self, node: TreeNode) -> None:
        self._nodes[node.node_id] = node
        for c in node.children:
            self._index_nodes(c)

    def _new_label(self) -> str:
        self._lbl_seq += 1
        return f"_{self._lbl_seq:03d}"

    def _push_temp(self) -> str:
        bit = self._tmp_depth
        self._tmp_depth += 1
        return f"__L{bit}"

    def _pop_temp(self) -> None:
        self._tmp_depth -= 1

    def _emit(
        self,
        op: int,
        operand: str | None = None,
        *,
        area: int = 0,
        has_operand: bool | None = None,
        label: str | None = None,
        jump_target: str | None = None,
        bld_arg: int | None = None,
        call_meta: dict[str, Any] | None = None,
    ) -> EmittedStmt:
        if has_operand is None:
            has_operand = operand is not None
        st = EmittedStmt(
            op=op,
            operand=operand,
            area=area,
            has_operand=has_operand,
            label=label,
            jump_target=jump_target,
            bld_arg=bld_arg,
            call_meta=deepcopy(call_meta) if call_meta is not None else None,
        )
        self.out.append(st)
        return st

    def _is_open_wire(self, node: TreeNode | None) -> bool:
        return node is not None and node.op == 0xA9 and node.wire_sentinel == 0 and not node.children

    def _is_branch_wire(self, node: TreeNode | None) -> bool:
        return node is not None and node.op == 0xA9 and node.wire_sentinel == -1 and not node.children

    def _is_leaf_for_or(self, node: TreeNode | None) -> bool:
        """Exact PE-ICCAPX FUN_100bd6b5(node)."""
        if node is None:
            return False
        cat = node.category
        if cat == 5:
            return True
        if cat in (4, 7):
            return not node.negated
        if cat == 3:
            return node.op == 0xA9 and not node.children and node.wire_sentinel == -1
        return False

    def _can_bare_or_from(self, siblings: list[TreeNode], start_idx: int) -> bool:
        """Exact PE-ICCAPX FUN_100bd700(node): checks node, its subtree, and its following siblings."""
        def check_subtree(n: TreeNode) -> bool:
            if n.op in (0x93, 0x94, 0xAA):
                return False
            if n.category == 4 and n.op >= 0x0E:
                return False
            return all(check_subtree(c) for c in n.children)

        return all(check_subtree(s) for s in siblings[start_idx:])

    def emit(self) -> list[EmittedStmt]:
        if not self.root.children:
            return []
        self._emit_node(self.root, parent=None, ctx_op=1, branch_temp=None)
        if self.root.label and self.out:
            self.out[0].label = self.root.label
        return self.out

    def _emit_node(
        self,
        node: TreeNode,
        *,
        parent: TreeNode | None,
        ctx_op: int,
        branch_temp: str | None,
        sibling_next: TreeNode | None = None,
        is_first_child: bool = True,
    ) -> None:
        cat = node.category
        if cat in (1, 2):  # NETWORK_ROOT or BRANCH
            for idx, ch in enumerate(node.children):
                nxt = node.children[idx + 1] if idx + 1 < len(node.children) else None
                self._emit_node(
                    ch,
                    parent=node,
                    ctx_op=1,
                    branch_temp=branch_temp,
                    sibling_next=nxt,
                    is_first_child=(idx == 0),
                )
            return

        if cat in (3, 4):
            self._emit_cat34(
                node,
                parent=parent,
                branch_temp=branch_temp,
                sibling_next=sibling_next,
                is_first_child=is_first_child,
            )
            return

        if cat in (5, 7):
            self._emit_cat5678(node, parent=parent, ctx_op=ctx_op, is_first_child=is_first_child, sibling_next=sibling_next)
            return

        if cat in (6, 8):
            self._emit_cat5678(node, parent=parent, ctx_op=9, is_first_child=is_first_child, sibling_next=sibling_next)
            return

    def _needs_parens(self, node: TreeNode, parent: TreeNode | None, sibling_next: TreeNode | None, is_first: bool) -> tuple[bool, bool, int]:
        """Compute `(need_paren, is_terminal_box, open_paren_op)` mirroring FUN_100bb75f lines 82-199."""
        is_terminal = False
        need_paren = True
        pcat = parent.category if parent is not None else 0
        if pcat in (1, 2):
            if node.op == 0x02:
                need_paren = False
            elif sibling_next is not None:
                ncat = sibling_next.category
                if ncat == 3:
                    need_paren = sibling_next.op != 0x03
                elif ncat in (6, 8):
                    need_paren = False
                else:
                    need_paren = True
            else:
                need_paren = False
                is_terminal = True
        elif pcat == 3 and parent is not None:
            pop = parent.op
            if pop in (0x01, 0x02, 0x31):
                if node.op == pop:
                    need_paren = False
                if node.op == 0x01:
                    if pop == 0x31:
                        need_paren = False
                elif node.op == 0x02:
                    need_paren = not need_paren
                    if pop == 0x02:
                        need_paren = bool(node.negated and not is_first)
                elif node.op in (0x93, 0x94, 0xAA):
                    if pop == 0x02 and not is_first:
                        need_paren = True
                    elif pop == 0x01:
                        gp = self._nodes.get(parent.parent_id)
                        need_paren = bool(
                            gp is not None and gp.op == 0x01 and not parent.negated and not gp.negated
                        )
                    else:
                        # Exact FUN_100bb75f lines 145-156: walk ancestors up to BRANCH (0xF1) or box
                        anc = parent
                        while anc is not None and anc.parent_id != 0:
                            if anc.op == 0xF1 or (0x04 <= anc.op <= 0x0D) or (0x0E <= anc.op <= 0x49 and anc.op != 0x31):
                                break
                            anc = self._nodes.get(anc.parent_id)
                        if anc is not None and anc.op == 0xF1 and node.children:
                            cop = node.children[0].op
                            if (
                                not (0x04 <= cop <= 0x49 and cop != 0x31)
                                and cop not in (0x93, 0x94, 0xAA)
                                and not (0x60 <= cop <= 0x73)
                            ):
                                need_paren = True
                            else:
                                need_paren = False
                        else:
                            need_paren = False
            elif pop in (0x93, 0x94, 0xAA):
                if node.op == 0x02:
                    need_paren = not is_first
                elif node.op in (0x93, 0x94, 0xAA):
                    need_paren = False
        else:
            if node.op in (0x02, 0x93, 0x94, 0xAA):
                need_paren = False
            else:
                need_paren = True

        if not node.negated and parent is not None:
            if parent.op == 0x01:
                open_op = 0x9B  # O(
            elif parent.op == 0x31:
                open_op = 0xA8  # X(
            else:
                open_op = 0x99  # A(
        else:
            open_op = 0x99  # A(

        if node.category == 4 and node.negated:
            need_paren = True

        return need_paren, is_terminal, open_op

    def _emit_cat34(
        self,
        node: TreeNode,
        *,
        parent: TreeNode | None,
        branch_temp: str | None,
        sibling_next: TreeNode | None,
        is_first_child: bool,
    ) -> None:
        need_paren, is_terminal, open_op = self._needs_parens(node, parent, sibling_next, is_first_child)
        op = node.op

        # --- WIRE (0xA9) ---
        if op == 0xA9:
            if node.children:
                for ch in node.children:
                    self._emit_node(ch, parent=node, ctx_op=1, branch_temp=branch_temp)
                return
            if node.wire_sentinel != -1:
                return
            # Branch wire: emit A/AN/O/ON/X/XN <branch_temp> [+ BLD 102 if direct coil!]
            base = 0x01
            if parent is not None:
                if parent.op == 0x01:
                    base = 0x03
                elif parent.op == 0x31:
                    base = 0x05
            if node.negated:
                base += 1
            self._emit(base, branch_temp)
            if not node.negated and sibling_next is not None and sibling_next.category in (6, 8):
                self._emit(0x8E, bld_arg=102, has_operand=False)
            return

        # --- EDGE_P (0x93), EDGE_N (0x94), MIDLINE_OUT (0xAA) ---
        if op in (0x93, 0x94, 0xAA):
            if need_paren:
                self._emit(open_op, has_operand=False)
            if node.children:
                self._emit_node(node.children[0], parent=node, ctx_op=1, branch_temp=branch_temp)
            if op == 0x93:
                self._emit(0x0B, node.operand)
            elif op == 0x94:
                self._emit(0x0C, node.operand)
            else:
                self._emit(0x09, node.operand)
                self._emit(0x01, node.operand)
            if node.negated:
                self._emit(0xE8, has_operand=False)
            if need_paren:
                self._emit(0xEB, has_operand=False)
            return

        # --- AND (0x02) ---
        if op == 0x02:
            if need_paren:
                self._emit(0x99, has_operand=False)
            for idx, ch in enumerate(node.children):
                nxt = node.children[idx + 1] if idx + 1 < len(node.children) else None
                wrap_ch = (
                    ch.category in (3, 4, 7)
                    and (
                        (idx >= 1 and ch.op != 0x02 and ch.negated)
                        or (idx == 0 and ch.op != 0x02 and parent is not None and parent.op == 0x02 and not node.negated)
                    )
                )
                if wrap_ch:
                    self._emit(0x99, has_operand=False)
                self._emit_node(
                    ch,
                    parent=node,
                    ctx_op=1,
                    branch_temp=branch_temp,
                    sibling_next=nxt,
                    is_first_child=(idx == 0),
                )
                if wrap_ch:
                    self._emit(0xEB, has_operand=False)
            if node.negated:
                self._emit(0xE8, has_operand=False)
            if need_paren:
                self._emit(0xEB, has_operand=False)
            return

        # --- OR (0x01) and XOR (0x31) --- exact PE-ICCAPX FUN_100bb75f lines 930-1066
        if op in (0x01, 0x31):
            base_op = 0x03 if op == 0x01 else 0x05
            neg_op = 0x04 if op == 0x01 else 0x06
            paren_op = 0x9B if op == 0x01 else 0xA8
            if not node.negated and sibling_next is not None and sibling_next.op == 0x03:
                need_paren = False
            if node.negated:
                need_paren = True
            if need_paren:
                self._emit(0x99, has_operand=False)
            children = node.children
            for idx, ch in enumerate(children):
                nxt = children[idx + 1] if idx + 1 < len(children) else None
                if self._is_leaf_for_or(ch):
                    if ch.category in (3, 4):
                        self._emit_node(ch, parent=node, ctx_op=base_op, branch_temp=branch_temp, sibling_next=nxt, is_first_child=(idx == 0))
                    else:
                        use_op = neg_op if ch.negated else base_op
                        self._emit_cat5678(ch, parent=node, ctx_op=use_op, is_first_child=(idx == 0), sibling_next=nxt)
                else:
                    # Exact FUN_100bb75f lines 955-1017
                    mode = 0  # 0/1=direct, 2=bare O, 3=O(/X( ... )
                    nxt_is_leaf = self._is_leaf_for_or(nxt)
                    can_bare = self._can_bare_or_from(children, idx)
                    if not nxt_is_leaf:
                        if op == 0x31 and ch.op != 0x31:
                            mode = 3
                        elif idx == 0:
                            mode = 0
                        else:
                            if ch.op == 0x01:
                                first_op = ch.children[0].op if ch.children else 0
                                ok_first = (first_op in (0x90, 0x01)) or (0x95 <= first_op <= 0x9E)
                                if not ok_first or ch.negated:
                                    mode = 2 if op == 0x01 else 3
                                else:
                                    mode = 0
                            elif ch.op == 0x31:
                                if op != 0x31 or ch.negated:
                                    mode = 2 if op == 0x01 else 3
                                else:
                                    mode = 0
                            else:
                                if can_bare and not ch.negated:
                                    mode = 2 if op == 0x01 else 3
                                else:
                                    mode = 3
                    elif idx == 0 and op == 0x01:
                        mode = 1
                    else:
                        if not can_bare or ch.negated:
                            mode = 3
                        elif ch.op == 0x01 and op == 0x01:
                            first_op = ch.children[0].op if ch.children else 0
                            ok_first = (first_op in (0x90, 0x01)) or (0x95 <= first_op <= 0x9E)
                            mode = 1 if (ok_first and not ch.negated) else 2
                        else:
                            mode = 2 if op == 0x01 else 3

                    if mode == 2 and op == 0x01 and ch.op == 0x01 and not node.negated and not ch.negated:
                        first_op = ch.children[0].op if ch.children else 0
                        if (0x04 <= first_op <= 0x49) or first_op in (0x93, 0x94, 0xAA) or (0x60 <= first_op <= 0x73):
                            mode = 0
                        if first_op == 0x31:
                            mode = 2

                    if mode == 2:
                        self._emit(base_op, has_operand=False)
                    elif mode == 3:
                        self._emit(paren_op, has_operand=False)
                    self._emit_node(ch, parent=node, ctx_op=1, branch_temp=branch_temp, sibling_next=nxt, is_first_child=(idx == 0))
                    if mode == 3:
                        self._emit(0xEB, has_operand=False)
            if need_paren:
                self._emit(0xEB, has_operand=False)
            if node.negated:
                self._emit(0xE8, has_operand=False)
            return

        # --- BRANCH_SPLIT (0x03) ---
        if op == 0x03:
            # Check if ALL branches are simple direct coils (no `= L_tmp` needed! FUN_100bb75f line 520)
            all_direct_coils = all(
                len(br.children) == 2
                and self._is_branch_wire(br.children[0])
                and not br.children[0].negated
                and br.children[1].category in (6, 8)
                for br in node.children
            )
            if all_direct_coils:
                for br in node.children:
                    self._emit_node(br.children[1], parent=br, ctx_op=9, branch_temp=None, is_first_child=False)
                return
            tmp = self._push_temp()
            try:
                self._emit(0x09, tmp)
                for br in node.children:
                    self._emit_node(br, parent=node, ctx_op=1, branch_temp=tmp)
            finally:
                self._pop_temp()
            return

        # --- Flip-Flops SR (0x04) / RS (0x05) ---
        if op in (0x04, 0x05):
            op1, op2 = (0x07, 0x08) if op == 0x04 else (0x08, 0x07)
            if need_paren:
                self._emit(open_op, has_operand=False)
            self._emit_node(node.children[0], parent=node, ctx_op=1, branch_temp=branch_temp)
            self._emit(op1, node.operand)
            ch2 = node.children[1] if len(node.children) > 1 else None
            if ch2 is None or self._is_open_wire(ch2):
                self._emit(0xEF, has_operand=False)
            else:
                self._emit_node(ch2, parent=node, ctx_op=1, branch_temp=branch_temp)
                self._emit(op2, node.operand)
            self._emit_q_epilogue(node, need_paren, is_terminal)
            return

        # --- S5 Timers (0x06..0x0A) ---
        if 0x06 <= op <= 0x0A:
            if need_paren:
                self._emit(open_op, has_operand=False)
            self._emit_node(node.children[0], parent=node, ctx_op=1, branch_temp=branch_temp)
            self._emit(0x10, node.params.get(2))
            self._emit(BOX_SPECS[op].mc7_op, node.operand)
            ch_r = node.children[1] if len(node.children) > 1 else None
            if ch_r is None or self._is_open_wire(ch_r):
                self._emit(0xEF, has_operand=False)
            else:
                self._emit_node(ch_r, parent=node, ctx_op=1, branch_temp=branch_temp)
                self._emit(0x08, node.operand)
            bi = node.params.get(4)
            if bi is None:
                self._emit(0xEF, has_operand=False)
            else:
                self._emit(0x10, node.operand)
                self._emit(0x11, bi)
            bcd = node.params.get(5)
            if bcd is None:
                self._emit(0xEF, has_operand=False)
            else:
                self._emit(0x2A, node.operand)
                self._emit(0x11, bcd)
            self._emit_q_epilogue(node, need_paren, is_terminal)
            return

        # --- S5 Counters (0x0B=S_CUD, 0x0C=S_CU, 0x0D=S_CD) ---
        if 0x0B <= op <= 0x0D:
            if need_paren:
                self._emit(open_op, has_operand=False)
            ci = 0
            if op != 0x0D:  # CU pin
                ch = node.children[ci] if ci < len(node.children) else None
                ci += 1
                if ch is None or self._is_open_wire(ch):
                    self._emit(0xEF, has_operand=False)
                else:
                    self._emit_node(ch, parent=node, ctx_op=1, branch_temp=branch_temp)
                    self._emit(0x3C, node.operand)
            if op != 0x0C:  # CD pin
                ch = node.children[ci] if ci < len(node.children) else None
                ci += 1
                if ch is None or self._is_open_wire(ch):
                    self._emit(0xEF, has_operand=False)
                else:
                    self._emit_node(ch, parent=node, ctx_op=1, branch_temp=branch_temp)
                    self._emit(0x3B, node.operand)
            if op != 0x0B:
                self._emit(0x8E, bld_arg=101, has_operand=False)
            base_pin = 4 if op == 0x0B else 3
            # S + PV pin
            ch_s = node.children[ci] if ci < len(node.children) else None
            ci += 1
            if ch_s is None or self._is_open_wire(ch_s):
                self._emit(0xEF, has_operand=False)
                self._emit(0xEF, has_operand=False)
            else:
                self._emit_node(ch_s, parent=node, ctx_op=1, branch_temp=branch_temp)
                self._emit(0x10, node.params.get(base_pin))
                self._emit(0x07, node.operand)
            # R pin
            ch_r = node.children[ci] if ci < len(node.children) else None
            if ch_r is None or self._is_open_wire(ch_r):
                self._emit(0xEF, has_operand=False)
            else:
                self._emit_node(ch_r, parent=node, ctx_op=1, branch_temp=branch_temp)
                self._emit(0x08, node.operand)
            # CV / CV_BCD
            cv = node.params.get(base_pin + 2)
            if cv is None:
                self._emit(0xEF, has_operand=False)
            else:
                self._emit(0x10, node.operand)
                self._emit(0x11, cv)
            cv_bcd = node.params.get(base_pin + 3)
            if cv_bcd is None:
                self._emit(0xEF, has_operand=False)
            else:
                self._emit(0x2A, node.operand)
                self._emit(0x11, cv_bcd)
            self._emit_q_epilogue(node, need_paren, is_terminal)
            return

        # --- CALL boxes (0x46..0x49) ---
        if 0x46 <= op <= 0x49:
            if need_paren:
                self._emit(open_op, has_operand=False)
            # Children[1..] are BOOL IN subtrees -> emit `<expr> ; = L_tmp ; BLD 103`
            pushed = 0
            emitted_bool_tmps: list[str] = []
            try:
                for ch in node.children[1:]:
                    if not self._is_open_wire(ch):
                        self._emit_node(ch, parent=node, ctx_op=1, branch_temp=branch_temp)
                        tmp = self._push_temp()
                        pushed += 1
                        emitted_bool_tmps.append(tmp)
                        self._emit(0x09, tmp)
                        self._emit(0x8E, bld_arg=103, has_operand=False)
                # Child[0] is EN
                lbl = None
                if node.children and not self._is_open_wire(node.children[0]):
                    self._emit_node(node.children[0], parent=node, ctx_op=1, branch_temp=branch_temp)
                    lbl = self._new_label()
                    self._emit(0x79, jump_target=lbl, has_operand=False)
                cmeta = node.call_meta
                if cmeta is not None and emitted_bool_tmps:
                    # Copy call_meta with emitted __L* keys so reparse(emit(T)) is self-contained
                    new_params = []
                    ti = 0
                    for p in cmeta.get("params") or []:
                        pc = dict(p)
                        if pc.get("is_bool_in") and pc.get("connected", True) and pc.get("actual") and ti < len(emitted_bool_tmps):
                            pc["actual"] = emitted_bool_tmps[ti]
                            pc["emitted_temp"] = emitted_bool_tmps[ti]
                            ti += 1
                        new_params.append(pc)
                    cmeta = dict(cmeta, params=new_params)
                self._emit(0x40, node.operand, call_meta=cmeta)
                self._emit_box_eno_epilogue(node, need_paren, is_terminal, lbl, eno_mode=None)
            finally:
                for _ in range(pushed):
                    self._pop_temp()
            return

        # --- MOVE / MATH / SHIFT / WORD / CONVERT boxes (0x0E..0x45) ---
        spec = BOX_SPECS.get(op)
        if spec is None:
            raise _Fail("UNKNOWN_BOX_OP", f"op=0x{op:02X}")
        lbl = self._emit_box_en_prologue(node, need_paren, open_op, branch_temp)
        if op == 0x0E:
            self._emit(0x10, node.params.get(1))
            self._emit(0x11, node.params.get(2))
        elif len(spec.pins) == 2:
            self._emit(0x10, node.params.get(1))
            self._emit(spec.mc7_op, has_operand=False)
            self._emit(0x11, node.params.get(2))
        else:
            p1, p2 = (node.params.get(2), node.params.get(1)) if spec.swap_in_pins else (node.params.get(1), node.params.get(2))
            self._emit(0x10, p1)
            self._emit(0x10, p2)
            self._emit(spec.mc7_op, has_operand=False)
            self._emit(0x11, node.params.get(3))
        self._emit_box_eno_epilogue(node, need_paren, is_terminal, lbl, eno_mode=("OV" if spec.eno_checks_ov else "SET"))

    def _emit_box_en_prologue(self, node: TreeNode, need_paren: bool, open_op: int, branch_temp: str | None) -> str | None:
        """FUN_100bd76f."""
        if node.negated:
            open_op = 0x99
        if need_paren:
            self._emit(open_op, has_operand=False)
        if node.children and not self._is_open_wire(node.children[0]):
            self._emit_node(node.children[0], parent=node, ctx_op=1, branch_temp=branch_temp)
            lbl = self._new_label()
            self._emit(0x79, jump_target=lbl, has_operand=False)
            return lbl
        return None

    def _emit_box_eno_epilogue(
        self,
        node: TreeNode,
        need_paren: bool,
        is_terminal: bool,
        lbl: str | None,
        eno_mode: str | None,
    ) -> None:
        """FUN_100bd87c."""
        if not is_terminal:
            if eno_mode == "SET":
                self._emit(0xE7, has_operand=False)
                self._emit(0xED, has_operand=False)
                self._emit(0xE9, has_operand=False)
            elif eno_mode == "OV":
                self._emit(0x02, area=0x12, has_operand=False)
                self._emit(0xED, has_operand=False)
                self._emit(0xE9, has_operand=False)
            self._emit(0x01, area=0x1F, has_operand=False, label=lbl)
        else:
            self._emit(0xEF, has_operand=False, label=lbl)
        if need_paren:
            self._emit(0xEB, has_operand=False)
        if node.negated:
            self._emit(0xE8, has_operand=False)

    def _emit_q_epilogue(self, node: TreeNode, need_paren: bool, is_terminal: bool) -> None:
        """FUN_100bd7ec."""
        if not is_terminal:
            self._emit(0x01, node.operand)
        else:
            self._emit(0xEF, has_operand=False)
        if need_paren:
            self._emit(0xEB, has_operand=False)
        if node.negated:
            self._emit(0xE8, has_operand=False)

    def _emit_cat5678(
        self,
        node: TreeNode,
        *,
        parent: TreeNode | None,
        ctx_op: int,
        is_first_child: bool,
        sibling_next: TreeNode | None,
    ) -> None:
        """FUN_100bd256 / FUN_100bb4b2 / FUN_100bb6c8."""
        op = node.op
        if node.negated and ctx_op in (1, 3, 5):
            ctx_op += 1

        # Comparators & POS/NEG boxes (0x60..0x73) — FUN_100bb4b2
        if 0x60 <= op <= 0x73:
            need_paren = True
            if not node.negated and parent is not None and parent.category == 1:
                if sibling_next is None:
                    need_paren = False
                elif sibling_next.category == 3:
                    need_paren = sibling_next.op != 0x03
                elif sibling_next.category in (6, 8):
                    need_paren = False
            open_op = 0x9B if ctx_op == 3 else (0xA8 if ctx_op == 5 else 0x99)
            if need_paren:
                self._emit(open_op, has_operand=False)
            _, mc7_op, sub = CMP_EDGE_SPECS[op]
            if op <= 0x71:
                self._emit(0x10, node.params.get(1))
                self._emit(0x10, node.params.get(2))
                self._emit(mc7_op, area=sub, has_operand=False)
            else:
                self._emit(0x01, node.params.get(1))
                self._emit(0x8E, bld_arg=100, has_operand=False)
                self._emit(mc7_op, node.params.get(2))
            if need_paren:
                self._emit(0xEB, has_operand=False)
            if node.negated:
                self._emit(0xE8, has_operand=False)
            return

        # Timer / Counter preset coils (0x80..0x85) — FUN_100bb6c8
        if 0x80 <= op <= 0x85:
            _, mc7_op = TIMER_COUNTER_COIL_SPECS[op]
            self._emit(0x10, node.params.get(2))
            self._emit(mc7_op, node.params.get(1))
            return

        # Status-bit contacts (0x95..0x9E)
        if op in STATUS_BIT_SPECS:
            _, sub = STATUS_BIT_SPECS[op]
            self._emit(ctx_op, area=sub, has_operand=False)
            return

        # Regular contact / coils / jumps / MCR / OPN
        if op == 0x90:
            self._emit(ctx_op, node.operand)
        elif op == 0xC0:
            self._emit(0x09, node.operand)
        elif op == 0xC1:
            self._emit(0x07, node.operand)
        elif op == 0xC2:
            self._emit(0x08, node.operand)
        elif op == 0xC3:
            self._emit(0x3C, node.operand)
        elif op == 0xC4:
            self._emit(0x3B, node.operand)
        elif op == 0xC5:
            self._emit(0x70 if is_first_child else 0x71, jump_target=node.label, has_operand=False)
        elif op == 0xC6:
            self._emit(0x77, jump_target=node.label, has_operand=False)
        elif op == 0xC7:
            self._emit(0x40 if is_first_child else 0x41, node.operand, call_meta=node.call_meta)
        elif op == 0xC8:
            self._emit(0xED, has_operand=False)
            self._emit(0xEA, has_operand=False)
        elif op == 0xC9:
            self._emit(0xF1, has_operand=False)
        elif op == 0xCA:
            self._emit(0xF2, has_operand=False)
        elif op == 0xCB:
            self._emit(0xF3, has_operand=False)
        elif op == 0xCC:
            self._emit(0xF4, has_operand=False)
        elif op == 0xCD:
            self._emit(0xE7, has_operand=False)
        elif op == 0xCE:
            self._emit(0xE9, has_operand=False)
        elif op == 0xCF:
            self._emit(0xED, has_operand=False)
        elif op == 0xD0:
            self._emit(0x50, node.operand)


def emit_alist(root: TreeNode) -> list[EmittedStmt]:
    """Emit canonical STL (`alist`) instruction sequence from a LAD/FBD tree (`tree_parse`)."""
    return _TreeEmitter(root).emit()


def _bind_name(names: dict[str, str], old: str, new: str) -> bool:
    """Keep alpha-renaming one-to-one, including forward references."""
    if old in names:
        return names[old] == new
    if new in names.values():
        return False
    names[old] = new
    return True


def _call_difference(before: dict | None, after: dict | None, temps: dict[str, str] | None) -> str:
    """Compare CALL identity and ordered pins. Only wired compiler BOOLs may be renamed.

    On the statement path a preceding assignment must have established the
    mapping. Tree comparison instead relies on the parser's BLD 103 binding.
    """
    if before is None or after is None:
        return "" if before is after else "CALL metadata missing"
    for key in ("callee_kind", "callee", "instance_db"):
        if before.get(key) != after.get(key):
            return f"CALL {key} mismatch"
    left, right = before.get("params") or [], after.get("params") or []
    if len(left) != len(right):
        return "CALL parameter count mismatch"
    for i, (p, q) in enumerate(zip(left, right), 1):
        for key, default in (("formal", None), ("connected", True), ("is_bool_in", False),
                             ("is_compiler_temp", False)):
            if p.get(key, default) != q.get(key, default):
                return f"CALL pin {i} {key} mismatch"
        actual = p.get("actual")
        if p.get("is_bool_in") and p.get("is_compiler_temp") and p.get("connected", True):
            if temps is not None:
                if actual not in temps or temps[actual] != q.get("actual"):
                    return f"CALL pin {i} temp mismatch"
            if q.get("actual") != actual and q.get("emitted_temp") != q.get("actual"):
                return f"CALL pin {i} wire mismatch"
        elif actual != q.get("actual") or p.get("actual_key") != q.get("actual_key"):
            return f"CALL pin {i} actual mismatch"
    return ""


def check_roundtrip(
    orig: list[AlistStmt],
    emitted: list[EmittedStmt],
    *,
    declared_temp_bits: int = 0,
) -> tuple[bool, str]:
    """Check 1-to-1 structural & semantic equivalence modulo alpha-renaming of compiler L-temps & auto labels.

    Tree idempotence is checked separately by check_idempotence.
    """
    if len(orig) != len(emitted):
        return False, f"len mismatch: orig={len(orig)} emitted={len(emitted)}"

    lbl_map: dict[str, str] = {}
    tmp_map: dict[str, str] = {}

    for i, (a, b) in enumerate(zip(orig, emitted), 1):
        if a.op != b.op:
            return False, f"stmt {i}: op 0x{a.op:02X} != 0x{b.op:02X}"
        if a.op == 0x8E and a.bld_arg != b.bld_arg:
            return False, f"stmt {i}: BLD {a.bld_arg} != {b.bld_arg}"
        if a.op in (0x67, 0x68, 0x69) and a.area != b.area:
            return False, f"stmt {i}: cmp area 0x{a.area:02X} != 0x{b.area:02X}"
        if not a.has_operand and a.area in STATUS_AREAS and a.area != b.area:
            return False, f"stmt {i}: status area 0x{a.area:02X} != 0x{b.area:02X}"

        # Compare labels (exact at pos 1; alpha-equivalent for intra-net auto labels)
        if i == 1:
            if (a.label or None) != (b.label or None):
                return False, f"stmt 1: net label {a.label!r} != {b.label!r}"
            if a.label:
                lbl_map[a.label] = a.label
        else:
            if bool(a.label) != bool(b.label):
                return False, f"stmt {i}: label presence {a.label!r} != {b.label!r}"
            if a.label and b.label:
                if not _bind_name(lbl_map, a.label, b.label):
                    return False, f"stmt {i}: label alpha mismatch"

        # Compare jump targets
        if bool(a.jump_target) != bool(b.jump_target):
            return False, f"stmt {i}: jump_target {a.jump_target!r} != {b.jump_target!r}"
        if a.jump_target and b.jump_target:
            if a.op == 0x79:  # intra-net JNB auto label
                if not _bind_name(lbl_map, a.jump_target, b.jump_target):
                    return False, f"stmt {i}: JNB target alpha mismatch"
            elif a.jump_target != b.jump_target:
                return False, f"stmt {i}: jump target {a.jump_target!r} != {b.jump_target!r}"

        # Compare operands (alpha-equivalent for compiler-allocated __L* temps)
        if a.op == 0x40:
            if a.operand != b.operand:
                return False, f"stmt {i}: CALL target {a.operand!r} != {b.operand!r}"
            difference = _call_difference(a.call_info, b.call_meta, tmp_map)
            if difference:
                return False, f"stmt {i}: {difference}"
        elif b.operand and b.operand.startswith("__L"):
            if not (a.area == 7 and not a.is_local and a.l_bit_offset is not None and a.l_bit_offset >= declared_temp_bits):
                return False, f"stmt {i}: expected compiler L-temp, got {a.operand!r}"
            if not b.operand[3:].isdigit() or not a.operand or not _bind_name(tmp_map, a.operand, b.operand):
                return False, f"stmt {i}: temp alpha mismatch {a.operand} vs {b.operand}"
        elif a.has_operand or b.has_operand:
            if a.operand != b.operand:
                return False, f"stmt {i}: operand {a.operand!r} != {b.operand!r}"

    return True, ""


def normalization_rule(
    orig: list[AlistStmt], emitted: list[EmittedStmt], *, declared_temp_bits: int = 0,
) -> str | None:
    """Recognize only audited Boolean rewrites, then check every retained statement.

    Rules describe the reduced network's expression, not equivalence of arbitrary
    MC7 programs. Never discard a jump, entry point or data-bearing instruction.
    """
    ops = [s.op for s in orig]
    removed: list[AlistStmt] = []
    if ops == [0x99, 0x10, 0x10, 0x69, 0xEB, 0x71]:
        # A( L x; L y; compare ) JC: the outer AND has no left input.
        name = "outer_compare_group"
        expected = orig[1:4] + orig[5:]
        removed = [orig[0], orig[4]]
    elif ops == [0x99, 0x99, 4, 3, 0xEB, 0xEB, 1, 1, 1, 1, 9]:
        # Nested A( A( ... ) ) at network entry, followed by an AND chain.
        name = "redundant_and_group"
        expected = orig[1:5] + orig[6:]
        removed = [orig[0], orig[5]]
    elif len(ops) >= 3 and ops[0] in (1, 2) and ops[-1] == 9 and all(op in (3, 4) for op in ops[1:-1]):
        # At first check, A/AN and O/ON load the same (possibly negated) input.
        name = "first_or_input"
        expected = [replace(orig[0], op=ops[0] + 2), *orig[1:]]
    elif (len(ops) >= 7 and ops[:2] == [1, 1] and ops[-1] == 9
          and ops[2:-1] == [0x9B, 1, 1, 0xEB] * ((len(ops) - 3) // 4)):
        # OR of two-contact AND branches: O( A x; A y ) -> operandless O; A x; A y.
        name = "or_of_and_pairs"
        expected = orig[:2]
        for i in range(2, len(orig) - 1, 4):
            removed.extend([orig[i], orig[i + 3]])
            expected.extend([replace(orig[i], op=3), orig[i + 1], orig[i + 2]])
        expected.append(orig[-1])
    else:
        return None
    if any(s.label or s.jump_target or s.has_operand or s.operand or s.call_info for s in removed):
        return None
    ok, _ = check_roundtrip(expected, emitted, declared_temp_bits=declared_temp_bits)
    return name if ok else None


def emitted_to_alist(emitted: list[EmittedStmt], *, declared_temp_bits: int = 0) -> list[AlistStmt]:
    """Convert `emit_alist(tree)` output back to `list[AlistStmt]` for idempotence verification."""
    out: list[AlistStmt] = []
    for e in emitted:
        area = e.area
        l_bit: int | None = None
        op_key: tuple[Any, ...] | None = None
        if e.operand and e.operand.startswith("__L"):
            area = 7
            l_bit = declared_temp_bits + int(e.operand[3:])
            op_key = ("L_BIT", l_bit)
        elif e.has_operand and e.operand is not None:
            op_key = ("TEXT", e.operand)
        cinfo = e.call_meta
        if cinfo is not None:
            new_params = []
            for p in cinfo.get("params") or []:
                pc = dict(p)
                et = pc.get("emitted_temp")
                if et and et.startswith("__L"):
                    pc["actual_key"] = ("L_BIT", declared_temp_bits + int(et[3:]))
                    pc["is_compiler_temp"] = True
                new_params.append(pc)
            cinfo = dict(cinfo, params=new_params)
        out.append(
            AlistStmt(
                op=e.op,
                operand=e.operand,
                operand_key=op_key,
                area=area,
                has_operand=e.has_operand,
                is_local=False,
                is_indirect=False,
                l_bit_offset=l_bit,
                label=e.label,
                jump_target=e.jump_target,
                bld_arg=e.bld_arg,
                nop_arg=0 if e.op == 0xEF else None,
                call_info=cinfo,
                uc_cc_valid=(e.op in (0x40, 0x41) and (cinfo is None or (
                    cinfo.get("callee_kind") in ("FC", "SFC") and not cinfo.get("params")
                ))),
            )
        )
    return out


def trees_equal(a: TreeNode, b: TreeNode) -> tuple[bool, str]:
    """Compare two canonical LAD/FBD trees structurally (ignoring ephemeral node_ids and branch temp names)."""
    if a.op != b.op:
        return False, f"op 0x{a.op:02X} != 0x{b.op:02X}"
    if a.negated != b.negated:
        return False, f"op 0x{a.op:02X}: negated {a.negated} != {b.negated}"
    if a.label != b.label:
        return False, f"op 0x{a.op:02X}: label {a.label!r} != {b.label!r}"
    if a.op == 0xA9 and a.wire_sentinel != b.wire_sentinel:
        return False, f"WIRE sentinel {a.wire_sentinel} != {b.wire_sentinel}"
    if a.op != 0x03 and a.operand != b.operand:
        return False, f"op 0x{a.op:02X}: operand {a.operand!r} != {b.operand!r}"
    if a.param_names != b.param_names or a.param_is_bool_in != b.param_is_bool_in:
        return False, f"op 0x{a.op:02X}: pin names or roles differ"
    difference = _call_difference(a.call_meta, b.call_meta, None)
    if difference:
        return False, difference
    if sorted(a.params.keys()) != sorted(b.params.keys()):
        return False, f"op 0x{a.op:02X}: param keys {sorted(a.params)} != {sorted(b.params)}"
    for k in a.params:
        if k in a.param_is_bool_in and a.params[k] != b.params[k] and a.call_meta and b.call_meta:
            p, q = a.call_meta["params"][k - 1], b.call_meta["params"][k - 1]
            if (p.get("is_compiler_temp") and p.get("actual") == a.params[k]
                    and q.get("emitted_temp") == q.get("actual") == b.params[k] and b.params[k]):
                continue
        if a.params[k] != b.params[k]:
            return False, f"op 0x{a.op:02X} param {k}: {a.params[k]!r} != {b.params[k]!r}"
    if len(a.children) != len(b.children):
        return False, f"op 0x{a.op:02X}: children len {len(a.children)} != {len(b.children)}"
    for idx, (ca, cb) in enumerate(zip(a.children, b.children)):
        ok, msg = trees_equal(ca, cb)
        if not ok:
            return False, f"op 0x{a.op:02X}[{idx}]/{msg}"
    return True, ""


def check_idempotence(root: TreeNode, *, declared_temp_bits: int = 0) -> tuple[bool, str]:
    """Verify `tree_reparse(tree_parse(T)) == T` (structural tree idempotence)."""
    em = emit_alist(root)
    alist2 = emitted_to_alist(em, declared_temp_bits=declared_temp_bits)
    res2 = reparse_network(alist2, declared_temp_bits=declared_temp_bits)
    if not res2.ok or res2.root is None:
        return False, f"reparse(emit) failed: {res2.error_code}: {res2.error_detail}"
    return trees_equal(root, res2.root)
