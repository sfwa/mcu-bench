"""Cortex-M4F and Cortex-M7 instruction cycle-weight models and table builder.

Binary table format (shared with plugin/mcu_bench_cycles.c):
  Header (24 bytes, little-endian):
    uint32 magic     = 0x4D435542 ("MCUB")
    uint32 version   = 2
    uint32 cpu_model = 0 (cortex-m4f) | 1 (cortex-m7)
    uint32 base_addr = lowest instruction address (2-byte aligned)
    uint32 n_slots   = number of uint32 halfword slots
    uint32 flags     = 0

  Each uint32 slot at index `(pc - base_addr) >> 1`:
    bits  0..5  : expected cycle count (0..63)
    bit   6     : is_fp (any VFP/FPv4/FPv5 instruction)
    bit   7     : is_divsqrt (vdiv / vsqrt)
    bit   8     : is_pipe_ldst (M4F: single ldr/str eligible for 2->1 pipelining)
    bit   9     : is_any_ldst (any load/store, integer or FP)
    bit  10     : is_branch (any branch, call, or PC-modifying load/pop)
    bit  11     : is_cond_branch (b<cc>, cbz, cbnz; dynamic branch handling)
    bit  12     : dual_issue_prev (M7: eligible to dual-issue with prior insn)
    bit  13     : is_fp64 (double-precision VFPv5 instruction)
    bit  14     : fold_taken_br (M7: BTAC-predicted taken cond branch folds to 0 cyc)
    bit  15     : is_idiv (integer sdiv / udiv: hardware 2..12 cycles)
    bits 16..19 : neg_unc (0..15: max cycles faster than expected)
    bits 20..23 : pos_unc (0..15: max cycles slower than expected)

Cycle model references:
  - Cortex-M4F: Arm Cortex-M4 Processor Technical Reference Manual (DDI 0439B),
    Tables 3-1 and 7-1 (3-stage single-issue pipeline, FPv4-SP-D16, zero-wait
    Flash/SRAM assumed; back-to-back single ldr/str pipelining and dynamic
    taken conditional branch +1 penalty applied in TCG plugin).
  - Cortex-M7: Arm Cortex-M7 TRM (DDI 0489F), LLVM ARMScheduleM7.td (D91355),
    GCC gcc/config/arm/cortex-m7.md, and empirical STM32H730 hardware SysTick
    measurements (quinapalus.com/cm7cycles.html). Models single- vs
    double-precision FPv5-D16 throughput and latency, 64-bit load/store bus
    (2 words/cycle for ldm/stm/vldm/vstm), intra-block RAW pipeline stalls,
    2-wide superscalar dual-issue pairing, and a 64-entry 2-bit BTAC branch
    predictor (4-cycle misprediction penalty) in the TCG plugin.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import struct
import subprocess

from .elf import extract_thumb_code_ranges

TBL_MAGIC = 0x4D435542
TBL_VERSION = 2
CPU_MODEL_M4F = 0
CPU_MODEL_M7 = 1

MODEL_IDS: dict[str, int] = {
    "cortex-m4f": CPU_MODEL_M4F,
    "cortex-m4": CPU_MODEL_M4F,
    "m4f": CPU_MODEL_M4F,
    "m4": CPU_MODEL_M4F,
    "cortex-m7": CPU_MODEL_M7,
    "cortex-m7-dp": CPU_MODEL_M7,
    "cortex-m7-sp": CPU_MODEL_M7,
    "m7": CPU_MODEL_M7,
}

CONDS = frozenset({
    "eq", "ne", "cs", "hs", "cc", "lo", "mi", "pl",
    "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le",
})
COND_BRANCHES = frozenset(f"b{c}" for c in CONDS)
UNCOND_BRANCHES = frozenset({"b", "bal", "bl", "blx", "bx", "tbb", "tbh"})

# Disassembly line regex: "     364:	ee37 7aa6 	vadd.f32	s14, s15, s13"
INSN_LINE_RE = re.compile(
    r"^\s*([0-9a-fA-F]+):\s+((?:[0-9a-fA-F]{4,8}\s+)+)([a-zA-Z][a-zA-Z0-9._]*)\s*(.*)$"
)
LABEL_LINE_RE = re.compile(r"^[0-9a-fA-F]+\s+<[^>]+>:$")
HEX_TARGET_RE = re.compile(r"^\s*(?:#?0x)?([0-9a-fA-F]+)\b")
D_REG_RE = re.compile(r"\bd([0-9]+)\b")
S_REG_RE = re.compile(r"\bs([0-9]+)\b")
CORE_REG_RE = re.compile(r"\b(r1[0-5]|r[0-9]|sp|lr|pc|ip|fp|sl|sb)\b")
SHIFT_OP_RE = re.compile(r"\b(lsl|lsr|asr|ror|rrx)\b")

CORE_ALIASES: dict[str, str] = {
    "sb": "r9",
    "sl": "r10",
    "fp": "r11",
    "ip": "r12",
    "sp": "r13",
    "lr": "r14",
    "pc": "r15",
}

# Instructions that naturally end in 's' (do NOT strip trailing 's' as flag-setter)
KEEP_TRAILING_S = frozenset({
    "mls", "mrs", "cps", "vabs", "vmls", "vnmls", "vfms", "vfnms",
    "vmrs", "vmsr", "vnmul", "smmls", "smus", "qsub", "ssub", "usub",
    "uadd8", "uadd16", "sadd8", "sadd16",
})

# Two-operand integer instructions where op0 is write-only (not also read)
WRITE_ONLY_OP0 = frozenset({
    "mov", "movw", "mvn", "clz", "rbit", "rev", "rev16", "revsh",
    "sxtb", "sxth", "uxtb", "uxth", "sxtb16", "uxtb16", "neg",
    "vabs", "vneg", "vsqrt", "vcvt", "vcvtr", "vcvtb", "vcvtt",
    "vrintz", "vrintr", "vrintx", "vrinta", "vrintn", "vrintp", "vrintm",
    "vmov",
})

FLAG_SETTING_ALWAYS = frozenset({"cmp", "cmn", "tst", "teq"})


@dataclass(frozen=True)
class DisasmInsn:
    addr: int
    size: int
    mnemonic: str
    operands: str


def pack_entry(
    cycles: int,
    *,
    is_fp: int = 0,
    is_divsqrt: int = 0,
    is_pipe_ldst: int = 0,
    is_any_ldst: int = 0,
    is_branch: int = 0,
    is_cond_branch: int = 0,
    dual_issue_prev: int = 0,
    is_fp64: int = 0,
    fold_taken_br: int = 0,
    is_idiv: int = 0,
    neg_unc: int = 0,
    pos_unc: int = 0,
) -> int:
    cyc = min(63, max(0, cycles))
    n_unc = min(15, max(0, neg_unc))
    p_unc = min(15, max(0, pos_unc))
    return (
        cyc
        | ((is_fp & 1) << 6)
        | ((is_divsqrt & 1) << 7)
        | ((is_pipe_ldst & 1) << 8)
        | ((is_any_ldst & 1) << 9)
        | ((is_branch & 1) << 10)
        | ((is_cond_branch & 1) << 11)
        | ((dual_issue_prev & 1) << 12)
        | ((is_fp64 & 1) << 13)
        | ((fold_taken_br & 1) << 14)
        | ((is_idiv & 1) << 15)
        | ((n_unc & 0xF) << 16)
        | ((p_unc & 0xF) << 20)
    )


def unpack_entry(entry: int) -> dict[str, int]:
    return {
        "cycles": entry & 0x3F,
        "is_fp": (entry >> 6) & 1,
        "is_divsqrt": (entry >> 7) & 1,
        "is_pipe_ldst": (entry >> 8) & 1,
        "is_any_ldst": (entry >> 9) & 1,
        "is_branch": (entry >> 10) & 1,
        "is_cond_branch": (entry >> 11) & 1,
        "dual_issue_prev": (entry >> 12) & 1,
        "is_fp64": (entry >> 13) & 1,
        "fold_taken_br": (entry >> 14) & 1,
        "is_idiv": (entry >> 15) & 1,
        "neg_unc": (entry >> 16) & 0xF,
        "pos_unc": (entry >> 20) & 0xF,
    }


def _strip_comments(rest: str) -> str:
    for sep in (";", "@"):
        idx = rest.find(sep)
        if idx >= 0:
            rest = rest[:idx]
    return rest.strip()


def _parse_mnemonic(mn: str) -> tuple[str, str, bool, bool]:
    """Return (root_op, full_lower, sets_flags, is_predicated)."""
    mn_l = mn.lower()
    base = mn_l.split(".")[0]

    # Exact branch mnemonics first (avoid stripping condition from b<cc>)
    if base in COND_BRANCHES or base in UNCOND_BRANCHES or base in ("cbz", "cbnz"):
        return base, mn_l, False, (base in COND_BRANCHES)

    # IT-block instructions
    if base.startswith("it") and all(ch in "te" for ch in base[2:]) and len(base) <= 5:
        return base, mn_l, False, False

    is_pred = False
    op = base
    # Strip trailing condition code on non-branch predicated instructions (e.g. addeq, vaddge)
    if (
        len(op) >= 4
        and op[-2:] in CONDS
        and op not in ("bic", "bfi", "bfc", "mrs", "msr", "cps", "mls", "vmls", "vnmls", "smmls", "vabs", "vcls", "vsel", "vseleq", "vselge", "vselgt", "vselvs")
        and not op.startswith("vsel")
    ):
        cand = op[:-2]
        # Avoid stripping 'lt'/'gt'/'ls'/'hi' from non-predicated roots like 'mult' or 'ldrs'
        if cand in (
            "add", "sub", "adc", "sbc", "rsb", "neg", "and", "orr", "orn", "eor", "bic",
            "mov", "movw", "movt", "mvn", "lsl", "lsr", "asr", "ror", "mul", "mla",
            "mls", "smull", "umull", "smlal", "umlal", "sdiv", "udiv", "cmp", "cmn",
            "tst", "teq", "ldr", "ldrb", "ldrh", "ldrsb", "ldrsh", "ldrd", "str",
            "strb", "strh", "strd", "ldm", "ldmia", "ldmdb", "stm", "stmia", "stmdb",
            "push", "pop", "clz", "rbit", "rev", "sxtb", "sxth", "uxtb", "uxth",
            "bfi", "bfc", "ubfx", "sbfx", "vadd", "vsub", "vmul", "vnmul", "vdiv",
            "vsqrt", "vmla", "vmls", "vnmla", "vnmls", "vfma", "vfms", "vfnma",
            "vfnms", "vmov", "vabs", "vneg", "vcmp", "vcmpe", "vcvt", "vcvtr",
            "vldr", "vstr", "vldm", "vldmia", "vldmdb", "vstm", "vstmia", "vstmdb",
            "vpush", "vpop", "vmrs", "vmsr", "adds", "subs", "movs", "ands", "orrs",
            "eors", "lsls", "lsrs", "asrs", "rors", "muls", "mvns", "bics", "adcs",
            "sbcs", "rsbs",
        ):
            op = cand
            is_pred = True

    sets_flags = op in FLAG_SETTING_ALWAYS
    if (
        not op.startswith("v")
        and op.endswith("s")
        and len(op) >= 4
        and op not in KEEP_TRAILING_S
        and op not in ("ldrsb", "ldrsh", "cpsid", "cpsie", "dsb", "dmb", "isb")
        and op[:-1] in (
            "add", "sub", "adc", "sbc", "rsb", "and", "orr", "orn", "eor", "bic",
            "mov", "mvn", "lsl", "lsr", "asr", "ror", "mul", "mla", "smull", "umull",
            "smlal", "umlal", "neg",
        )
    ):
        op = op[:-1]
        sets_flags = True

    return op, mn_l, sets_flags, is_pred


def count_reglist_words(rest: str, is_vfp: bool) -> int:
    m = re.search(r"\{([^}]+)\}", rest)
    if not m:
        return 1
    words = 0
    for tok in m.group(1).split(","):
        tok = tok.strip()
        if not tok:
            continue
        if "-" in tok:
            a, b = tok.split("-", 1)
            a, b = a.strip(), b.strip()
            mul = 2 if (is_vfp and a.lower().startswith("d")) else 1
            ia = int(re.sub(r"[^0-9]", "", a))
            ib = int(re.sub(r"[^0-9]", "", b))
            words += max(1, ib - ia + 1) * mul
        else:
            mul = 2 if (is_vfp and tok.lower().startswith("d")) else 1
            words += mul
    return max(1, words)


def _is_dp_arith(mn_l: str) -> bool:
    """True for VFPv5 double-precision floating-point operations (.f64)."""
    return ".f64" in mn_l


def _is_dp_vfp(mn_l: str, operands: str) -> bool:
    """True for .f64 ops or 64-bit d-register transfers/loads/stores."""
    return (".f64" in mn_l) or (".64" in mn_l) or bool(D_REG_RE.search(operands.lower()))


# ============================================================================
# Cortex-M4F Cycle Model (Arm TRM DDI 0439B, Tables 3-1 and 7-1)
# ============================================================================

def classify_m4f(mn: str, rest: str) -> int:
    """Classify a single Thumb-2 / FPv4-SP instruction for Cortex-M4F."""
    clean = _strip_comments(rest).lower()
    op, mn_l, _, _ = _parse_mnemonic(mn)

    cyc = 1
    is_fp = 0
    is_fp64 = 0
    is_ds = 0
    is_pipe_ldst = 0
    is_any_ldst = 0
    is_br = 0
    is_cbr = 0
    is_idiv = 0
    neg_unc = 0
    pos_unc = 0

    if op.startswith("v"):
        is_fp = 1
        is_fp64 = 1 if _is_dp_arith(mn_l) else 0
        if op.startswith(("vdiv", "vsqrt")):
            cyc = 14
            is_ds = 1
        elif op.startswith(("vmla", "vmls", "vnmla", "vnmls", "vfma", "vfms", "vfnma", "vfnms")):
            cyc = 3
        elif op.startswith(("vldr", "vstr")):
            first_op = clean.split(",")[0].strip() if clean else ""
            cyc = 3 if first_op.startswith("d") else 2
            is_any_ldst = 1
        elif op.startswith(("vldm", "vstm", "vpush", "vpop")):
            cyc = 1 + count_reglist_words(clean, True)
            is_any_ldst = 1
        elif op == "vmov":
            cyc = 2 if D_REG_RE.search(clean) else 1
        else:
            cyc = 1
    elif op.startswith(("push", "pop", "ldm", "stm")):
        cyc = 1 + count_reglist_words(clean, False)
        is_any_ldst = 1
        if op.startswith(("pop", "ldm")) and re.search(r"\bpc\b", clean):
            cyc += 2
            is_br = 1
            pos_unc = 2  # TRM Table 3-1: 1 + P, P = 1..3
    elif op in ("ldrd", "strd"):
        cyc = 3
        is_any_ldst = 1
    elif op.startswith(("ldr", "str")):
        cyc = 2
        is_pipe_ldst = 1
        is_any_ldst = 1
        if op.startswith("ldr") and re.match(r"^\s*pc\b", clean):
            cyc += 2
            is_br = 1
            is_pipe_ldst = 0
            pos_unc = 2
    elif op in ("sdiv", "udiv"):
        cyc = 7  # TRM Table 3-1: 2-12 cycles depending on operands
        is_idiv = 1
        neg_unc = 5
        pos_unc = 5
    elif op in UNCOND_BRANCHES:
        cyc = 2  # 1 + P (typical zero-wait-state P=1; P=1..3 in TRM)
        is_br = 1
        pos_unc = 2
    elif op in COND_BRANCHES or op in ("cbz", "cbnz"):
        cyc = 1  # +1 added dynamically in TCG plugin when taken
        is_br = 1
        is_cbr = 1
    else:
        cyc = 1

    return pack_entry(
        cyc,
        is_fp=is_fp,
        is_divsqrt=is_ds,
        is_pipe_ldst=is_pipe_ldst,
        is_any_ldst=is_any_ldst,
        is_branch=is_br,
        is_cond_branch=is_cbr,
        dual_issue_prev=0,
        is_fp64=is_fp64,
        is_idiv=is_idiv,
        neg_unc=neg_unc,
        pos_unc=pos_unc,
    )


# ============================================================================
# Cortex-M7 Cycle Model (DDI 0489F + LLVM ARMScheduleM7.td + STM32H730)
# ============================================================================

# Execution-unit classes for M7 2-wide in-order superscalar dual-issue checks
SLOT_NONE = 0        # Single-issue only (branches, LDM/STM, DIV, DP FP, FMA, barriers)
SLOT_ALU = 1         # Simple integer ALU / logic / mov / cmp
SLOT_ALU_SHIFT = 2   # Integer ALU with barrel shift or shifted immediate
SLOT_MUL = 3         # Integer MUL / MLA / UMULL / SMULL / UMLAL / SMLAL
SLOT_LOAD_INT = 4    # Single integer LDR
SLOT_STORE_INT = 5   # Single integer STR
SLOT_FP_ALU_SP = 6   # Single-precision VFP ALU (vadd/vsub/vmul/vabs/vneg/vcmp/vcvt/vmov32)
SLOT_FP_LOAD_SP = 7  # Single-precision VLDR sN
SLOT_FP_STORE_SP = 8 # Single-precision VSTR sN

# Pairs (slot_a, slot_b) that can dual-issue on Cortex-M7 (Quinapalus + LLVM ARMScheduleM7)
M7_DUAL_ISSUE_PAIRS: frozenset[tuple[int, int]] = frozenset({
    # ALU + ALU (at most one shift)
    (SLOT_ALU, SLOT_ALU),
    (SLOT_ALU, SLOT_ALU_SHIFT),
    (SLOT_ALU_SHIFT, SLOT_ALU),
    # ALU + MUL (not two multiplies)
    (SLOT_ALU, SLOT_MUL),
    (SLOT_MUL, SLOT_ALU),
    (SLOT_ALU_SHIFT, SLOT_MUL),
    (SLOT_MUL, SLOT_ALU_SHIFT),
    # ALU / MUL + single integer LDR/STR (not two loads)
    (SLOT_ALU, SLOT_LOAD_INT),
    (SLOT_LOAD_INT, SLOT_ALU),
    (SLOT_ALU_SHIFT, SLOT_LOAD_INT),
    (SLOT_LOAD_INT, SLOT_ALU_SHIFT),
    (SLOT_ALU, SLOT_STORE_INT),
    (SLOT_STORE_INT, SLOT_ALU),
    (SLOT_ALU_SHIFT, SLOT_STORE_INT),
    (SLOT_STORE_INT, SLOT_ALU_SHIFT),
    (SLOT_MUL, SLOT_LOAD_INT),
    (SLOT_LOAD_INT, SLOT_MUL),
    (SLOT_MUL, SLOT_STORE_INT),
    (SLOT_STORE_INT, SLOT_MUL),
    (SLOT_LOAD_INT, SLOT_STORE_INT),
    (SLOT_STORE_INT, SLOT_LOAD_INT),
    # Single-precision FP ALU + integer ALU or load/store (int or SP FP)
    (SLOT_FP_ALU_SP, SLOT_ALU),
    (SLOT_ALU, SLOT_FP_ALU_SP),
    (SLOT_FP_ALU_SP, SLOT_ALU_SHIFT),
    (SLOT_ALU_SHIFT, SLOT_FP_ALU_SP),
    (SLOT_FP_ALU_SP, SLOT_LOAD_INT),
    (SLOT_LOAD_INT, SLOT_FP_ALU_SP),
    (SLOT_FP_ALU_SP, SLOT_STORE_INT),
    (SLOT_STORE_INT, SLOT_FP_ALU_SP),
    (SLOT_FP_ALU_SP, SLOT_FP_LOAD_SP),
    (SLOT_FP_LOAD_SP, SLOT_FP_ALU_SP),
    (SLOT_FP_ALU_SP, SLOT_FP_STORE_SP),
    (SLOT_FP_STORE_SP, SLOT_FP_ALU_SP),
    # SP FP load/store + integer ALU
    (SLOT_FP_LOAD_SP, SLOT_ALU),
    (SLOT_ALU, SLOT_FP_LOAD_SP),
    (SLOT_FP_LOAD_SP, SLOT_ALU_SHIFT),
    (SLOT_ALU_SHIFT, SLOT_FP_LOAD_SP),
    (SLOT_FP_STORE_SP, SLOT_ALU),
    (SLOT_ALU, SLOT_FP_STORE_SP),
    (SLOT_FP_STORE_SP, SLOT_ALU_SHIFT),
    (SLOT_ALU_SHIFT, SLOT_FP_STORE_SP),
})


def _extract_regs(text: str) -> set[str]:
    """Extract normalized core and single-precision-aliased FP registers."""
    regs: set[str] = set()
    low = text.lower()
    for m in CORE_REG_RE.finditer(low):
        r = m.group(1)
        regs.add(CORE_ALIASES.get(r, r))
    for m in S_REG_RE.finditer(low):
        regs.add(f"s{int(m.group(1))}")
    for m in D_REG_RE.finditer(low):
        k = int(m.group(1))
        regs.add(f"s{2 * k}")
        regs.add(f"s{2 * k + 1}")
    return regs


def _split_top_operands(rest: str) -> list[str]:
    """Split comma-separated operands while preserving bracketed [...] / {...} groups."""
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    for ch in rest:
        if ch in "[{":
            depth += 1
            cur.append(ch)
        elif ch in "]}":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _extract_rw(
    op: str, rest: str, sets_flags: bool, is_pred: bool
) -> tuple[set[str], set[str], set[str], bool, bool]:
    """Return (reads, writes, accum_reads, reads_flags, writes_flags).

    `accum_reads` is the subset of `reads` corresponding to a late-read operand
    (accumulator forwarding on `vfma`/`vmla`/`mla`/`umlal`, or store-data stage
    forwarding on `str`/`vstr`).
    """
    clean = _strip_comments(rest).lower()
    ops = _split_top_operands(clean)
    reads: set[str] = set()
    writes: set[str] = set()
    accum_reads: set[str] = set()

    is_it = op.startswith("it") and all(ch in "te" for ch in op[2:]) and len(op) <= 5
    reads_flags = (
        is_pred
        or is_it
        or op in COND_BRANCHES
        or op in ("adc", "sbc", "rrx")
    )
    writes_flags = sets_flags or (op == "vmrs" and "apsr" in clean)

    if reads_flags:
        reads.add("apsr_fp")
    if sets_flags:
        writes.add("apsr_fp")

    if not ops:
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("vcmp", "vcmpe"):
        for p in ops:
            reads |= _extract_regs(p)
        writes.add("fpscr")
        return reads, writes, accum_reads, reads_flags, False

    if op == "vmrs":
        reads.add("fpscr")
        if "apsr" in clean:
            writes.add("apsr_fp")
            return reads, writes, accum_reads, reads_flags, True
        writes |= _extract_regs(ops[0])
        return reads, writes, accum_reads, reads_flags, False

    if op == "vmsr":
        writes.add("fpscr")
        for p in ops:
            reads |= _extract_regs(p)
        return reads, writes, accum_reads, reads_flags, False

    if op in ("cmp", "cmn", "tst", "teq"):
        for p in ops:
            reads |= _extract_regs(p)
        writes.add("apsr_fp")
        return reads, writes, accum_reads, reads_flags, True

    if op in ("str", "strb", "strh", "vstr"):
        val_regs = _extract_regs(ops[0])
        addr_regs: set[str] = set()
        for p in ops[1:]:
            addr_regs |= _extract_regs(p)
        reads |= val_regs | addr_regs
        # Store data is consumed at the later store-data stage, not address issue.
        accum_reads |= val_regs - addr_regs
        if "!" in clean or (len(ops) >= 3 and "[" in ops[1]):
            base_m = re.search(r"\[\s*([a-z0-9]+)", clean)
            if base_m:
                writes |= _extract_regs(base_m.group(1))
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op == "strd":
        val_regs = _extract_regs(ops[0]) | (_extract_regs(ops[1]) if len(ops) >= 2 else set())
        addr_regs = set()
        for p in ops[2:]:
            addr_regs |= _extract_regs(p)
        reads |= val_regs | addr_regs
        accum_reads |= val_regs - addr_regs
        if "!" in clean or (len(ops) >= 4 and "[" in ops[2]):
            base_m = re.search(r"\[\s*([a-z0-9]+)", clean)
            if base_m:
                writes |= _extract_regs(base_m.group(1))
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("ldr", "ldrb", "ldrh", "ldrsb", "ldrsh", "vldr"):
        writes |= _extract_regs(ops[0])
        for p in ops[1:]:
            reads |= _extract_regs(p)
        if "!" in clean or (len(ops) >= 3 and "[" in ops[1]):
            base_m = re.search(r"\[\s*([a-z0-9]+)", clean)
            if base_m:
                writes |= _extract_regs(base_m.group(1))
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op == "ldrd" and len(ops) >= 3:
        writes |= _extract_regs(ops[0]) | _extract_regs(ops[1])
        for p in ops[2:]:
            reads |= _extract_regs(p)
        if "!" in clean or (len(ops) >= 4 and "[" in ops[2]):
            base_m = re.search(r"\[\s*([a-z0-9]+)", clean)
            if base_m:
                writes |= _extract_regs(base_m.group(1))
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op.startswith(("push", "vpush")):
        reads.add("r13")
        writes.add("r13")
        for p in ops:
            reads |= _extract_regs(p)
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op.startswith(("pop", "vpop")):
        reads.add("r13")
        writes.add("r13")
        for p in ops:
            writes |= _extract_regs(p)
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op.startswith(("ldm", "vldm")) and len(ops) >= 2:
        base_r = _extract_regs(ops[0])
        reads |= base_r
        if "!" in ops[0]:
            writes |= base_r
        writes |= _extract_regs(ops[1])
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op.startswith(("stm", "vstm")) and len(ops) >= 2:
        base_r = _extract_regs(ops[0])
        reads |= base_r
        if "!" in ops[0]:
            writes |= base_r
        reads |= _extract_regs(ops[1])
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op.startswith(("vfma", "vfms", "vfnma", "vfnms", "vmla", "vmls", "vnmla", "vnmls")):
        acc = _extract_regs(ops[0])
        non_acc: set[str] = set()
        for p in ops[1:]:
            non_acc |= _extract_regs(p)
        writes |= acc
        reads |= acc | non_acc
        accum_reads |= acc - non_acc
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("mla", "mls") and len(ops) >= 4:
        non_acc = _extract_regs(ops[1]) | _extract_regs(ops[2])
        acc = _extract_regs(ops[3])
        writes |= _extract_regs(ops[0])
        reads |= non_acc | acc
        accum_reads |= acc - non_acc
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("smull", "umull") and len(ops) >= 4:
        writes |= _extract_regs(ops[0]) | _extract_regs(ops[1])
        reads |= _extract_regs(ops[2]) | _extract_regs(ops[3])
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("smlal", "umlal") and len(ops) >= 4:
        acc = _extract_regs(ops[0]) | _extract_regs(ops[1])
        non_acc = _extract_regs(ops[2]) | _extract_regs(ops[3])
        writes |= acc
        reads |= acc | non_acc
        accum_reads |= acc - non_acc
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op == "vmov" and len(ops) == 3:
        # Either `vmov r0, r1, d0` (2 core dsts) or `vmov d0, r0, r1` (1 d dst)
        if D_REG_RE.search(ops[2]) or S_REG_RE.search(ops[2]):
            writes |= _extract_regs(ops[0]) | _extract_regs(ops[1])
            reads |= _extract_regs(ops[2])
        else:
            writes |= _extract_regs(ops[0])
            reads |= _extract_regs(ops[1]) | _extract_regs(ops[2])
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op == "movt":
        r0 = _extract_regs(ops[0])
        writes |= r0
        reads |= r0
        for p in ops[1:]:
            reads |= _extract_regs(p)
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in COND_BRANCHES or op in ("b", "bal", "bl"):
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("cbz", "cbnz"):
        reads |= _extract_regs(ops[0])
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("bx", "blx", "tbb", "tbh"):
        for p in ops:
            reads |= _extract_regs(p)
        return reads, writes, accum_reads, reads_flags, writes_flags

    # General 2- or 3-operand instruction
    r0 = _extract_regs(ops[0])
    writes |= r0
    if len(ops) == 2 and op not in WRITE_ONLY_OP0:
        reads |= r0
    for p in ops[1:]:
        reads |= _extract_regs(p)
    return reads, writes, accum_reads, reads_flags, writes_flags


@dataclass(frozen=True)
class M7InsnInfo:
    throughput: int
    latency: int
    ex1_latency: int
    accum_advance: int
    needs_ex1_reads: bool
    slot_class: int
    is_fp: int
    is_fp64: int
    is_divsqrt: int
    is_any_ldst: int
    is_branch: int
    is_cond_branch: int
    is_idiv: int
    neg_unc: int
    pos_unc: int
    reads: frozenset[str]
    writes: frozenset[str]
    accum_reads: frozenset[str]
    reads_flags: bool
    writes_flags: bool


def _has_large_shifted_imm(clean_ops: str) -> bool:
    """Detect ARM modified immediate constants (> 255) that consume the shifter."""
    for m in re.finditer(r"#(-?0x[0-9a-f]+|-?[0-9]+)", clean_ops):
        try:
            val = int(m.group(1), 0)
        except ValueError:
            continue
        if val < 0 or val > 255:
            return True
    return False


def _is_reg_indexed_addr(clean_ops: str) -> bool:
    """True for register-offset addressing `[rBase, rIdx]` or `[rBase, rIdx, lsl #k]`."""
    m = re.search(r"\[([^\]]+)\]", clean_ops)
    if not m:
        return False
    return len(_extract_regs(m.group(1))) >= 2


def _classify_m7_single(mn: str, rest: str) -> M7InsnInfo:
    clean = _strip_comments(rest).lower()
    op, mn_l, sets_flags, is_pred = _parse_mnemonic(mn)
    reads, writes, accum_reads, reads_flags, writes_flags = _extract_rw(
        op, rest, sets_flags, is_pred
    )

    tp = 1
    lat = 1
    ex1_lat = 1
    acc_adv = 0
    needs_ex1 = False
    slot = SLOT_ALU
    is_fp = 0
    is_fp64 = 0
    is_ds = 0
    is_any_ldst = 0
    is_br = 0
    is_cbr = 0
    is_idiv = 0
    neg_unc = 0
    pos_unc = 0

    if op.startswith("v"):
        is_fp = 1
        dp = _is_dp_vfp(mn_l, clean)
        is_fp64 = 1 if _is_dp_arith(mn_l) else 0
        if op.startswith("vdiv"):
            tp = 30 if dp else 16
            lat = 32 if dp else 18
            slot = SLOT_NONE
            is_ds = 1
        elif op.startswith("vsqrt"):
            tp = 28 if dp else 14
            lat = 30 if dp else 16
            slot = SLOT_NONE
            is_ds = 1
        elif op.startswith(("vfma", "vfms", "vfnma", "vfnms")):
            if dp:
                tp, lat, acc_adv = 10, 10, 2
                neg_unc = 1  # DP FMA can overlap adjacent vmov/vldr by ~1 cyc
            else:
                tp, lat, acc_adv = 3, 5, 2
            slot = SLOT_NONE
        elif op.startswith(("vmla", "vmls", "vnmla", "vnmls")):
            if dp:
                tp, lat, acc_adv = 11, 11, 2
                neg_unc = 1
            else:
                tp, lat, acc_adv = 3, 6, 3
            slot = SLOT_NONE
        elif op.startswith(("vmul", "vnmul")):
            if dp:
                tp, lat, slot = 5, 7, SLOT_NONE
            else:
                tp, lat, slot = 1, 3, SLOT_FP_ALU_SP
        elif op.startswith(("vldr", "vstr")):
            is_any_ldst = 1
            first_op = clean.split(",")[0].strip() if clean else ""
            is_d = first_op.startswith("d")
            tp = 1
            lat = 2 if is_d else 1  # SP vldr available next cycle; DP single-issue
            if op.startswith("vstr"):
                # Store data read occurs in later store-data stage (STM32H735 probe)
                acc_adv = 2
            if is_d:
                slot = SLOT_NONE
            else:
                slot = SLOT_FP_LOAD_SP if op.startswith("vldr") else SLOT_FP_STORE_SP
        elif op.startswith(("vldm", "vstm", "vpush", "vpop")):
            n_words = count_reglist_words(clean, True)
            tp = max(1, (n_words + 1) // 2)  # 64-bit bus = 2 words/cycle
            lat = tp
            slot = SLOT_NONE
            is_any_ldst = 1
        elif op == "vmov":
            if dp:
                tp, lat, slot = 1, 2, SLOT_NONE
            elif is_pred:
                tp, lat, slot = 1, 3, SLOT_NONE
            else:
                tp, lat, slot = 1, 1, SLOT_FP_ALU_SP
        elif op == "vmrs":
            # Transfers FPSCR flags to core APSR (2-cycle flag readiness on M7;
            # up to +1 extra cycle on FP pipeline drain/serialization).
            tp, lat, slot, pos_unc = 1, 2, SLOT_NONE, 1
        elif op == "vmsr":
            tp, lat, slot = 1, 2, SLOT_NONE
        elif op.startswith("vcvt"):
            if dp:
                tp, lat, slot = 2, 4, SLOT_NONE
            else:
                tp, lat, slot = 1, 3, SLOT_FP_ALU_SP
        elif op.startswith(("vcmp", "vcmpe")):
            if dp:
                tp, lat, slot = 2, 4, SLOT_NONE
            else:
                tp, lat, slot = 1, 3, SLOT_FP_ALU_SP
        else:
            # vadd, vsub, vabs, vneg, vrint*, etc.
            if dp:
                tp, lat, slot = 2, 4, SLOT_NONE
            else:
                tp, lat, slot = 1, 3, SLOT_FP_ALU_SP
    elif op.startswith(("push", "pop", "ldm", "stm")):
        n_words = count_reglist_words(clean, False)
        tp = max(1, (n_words + 1) // 2)  # 64-bit bus = 2 words/cycle
        is_any_ldst = 1
        slot = SLOT_NONE
        if op.startswith(("pop", "ldm")) and re.search(r"\bpc\b", clean):
            tp += 1  # return-stack / BTAC predicted return
            is_br = 1
            neg_unc = 1
            pos_unc = 2
        lat = tp
    elif op in ("ldrd", "strd"):
        tp = 1
        lat = 2 if op == "ldrd" else 1
        acc_adv = 1 if op == "strd" else 0
        is_any_ldst = 1
        slot = SLOT_NONE
    elif op.startswith(("ldr", "str")):
        is_any_ldst = 1
        tp = 1
        if op.startswith("ldr"):
            if re.match(r"^\s*pc\b", clean):
                tp = 2
                lat = 2
                is_br = 1
                neg_unc = 1
                pos_unc = 2
                slot = SLOT_NONE
            else:
                # Word loads forward to plain ALU in 1 cycle, but Ex1 consumers
                # (MUL/MAC multiplicands) see 2-cycle load latency; sub-word loads
                # (byte/halfword extract) take 2 cycles to all consumers.
                is_subword = op in ("ldrb", "ldrh", "ldrsb", "ldrsh")
                lat = 2 if is_subword else 1
                ex1_lat = 2
                # Scaled register-index loads (`[rB, rI, lsl #k]`) can incur +1
                # cycle early-AGU operand stall depending on producer stage.
                if re.search(r"\[.*,\s*(?:r\d+|sl|fp|ip|sp|lr)\s*,\s*(?:lsl|lsr|asr|ror)", clean):
                    pos_unc = 1
                slot = SLOT_LOAD_INT
        else:
            lat = 1
            acc_adv = 1
            if re.search(r"\[.*,\s*(?:r\d+|sl|fp|ip|sp|lr)\s*,\s*(?:lsl|lsr|asr|ror)", clean):
                pos_unc = 1
            slot = SLOT_STORE_INT
    elif op in ("sdiv", "udiv"):
        tp, lat, slot = 7, 7, SLOT_NONE
        is_idiv = 1
        neg_unc = 5  # Hardware 2..12 cycles depending on runtime operands
        pos_unc = 5
    elif op in ("mul", "mla", "mls", "smull", "umull", "smlal", "umlal"):
        tp = 1
        lat = 2
        acc_adv = 1 if op in ("mla", "mls", "smlal", "umlal") else 0
        needs_ex1 = True  # Multiplicands read in Ex1 (2-cycle load-to-MUL latency)
        slot = SLOT_MUL
    elif op in ("tbb", "tbh"):
        # Table-branch indirect jump: data read + target fetch & pipeline refill
        tp, lat, slot = 6, 6, SLOT_NONE
        is_br = 1
        neg_unc = 2  # 4..8 cycles depending on target fetch alignment
        pos_unc = 2
    elif op in UNCOND_BRANCHES:
        if op in ("b", "bal", "bl"):
            tp = 1
        else:
            tp = 2
            neg_unc = 1
            pos_unc = 2
        lat = tp
        is_br = 1
        slot = SLOT_NONE
    elif op in COND_BRANCHES or op in ("cbz", "cbnz"):
        tp = 1  # Folded to 0 cyc in plugin on BTAC-predicted taken hit; +4 on mispredict
        lat = 1
        is_br = 1
        is_cbr = 1
        slot = SLOT_NONE
    elif op.startswith("it") or op in ("dsb", "dmb", "isb", "bkpt", "svc", "wfi", "wfe", "nop", "mrs", "msr"):
        tp = 1
        lat = 1
        slot = SLOT_NONE
    else:
        tp = 1
        has_reg_shift = bool(SHIFT_OP_RE.search(clean))
        is_compound_shift_alu = has_reg_shift and op not in (
            "mov", "mvn", "lsl", "lsr", "asr", "ror", "rrx",
        )
        # Compound shift-then-ALU (e.g. `eor r0, r0, r0, lsl #13`) takes Ex1 shift + Ex2 ALU (lat=2)
        # and reads operands in Ex1 (2-cycle latency after a load).
        # Standalone shifts and modified-immediate ALU stay 1-cycle latency.
        lat = 2 if is_compound_shift_alu else 1
        needs_ex1 = is_compound_shift_alu
        has_shift = (
            op in ("lsl", "lsr", "asr", "ror", "rrx", "ubfx", "sbfx", "bfi", "bfc")
            or has_reg_shift
            or _has_large_shifted_imm(clean)
        )
        slot = SLOT_ALU_SHIFT if has_shift else SLOT_ALU

    if is_pred:
        # Predicated instructions inside IT blocks are not dual-issued.
        slot = SLOT_NONE

    return M7InsnInfo(
        throughput=tp,
        latency=lat,
        ex1_latency=max(lat, ex1_lat),
        accum_advance=acc_adv,
        needs_ex1_reads=needs_ex1,
        slot_class=slot,
        is_fp=is_fp,
        is_fp64=is_fp64,
        is_divsqrt=is_ds,
        is_any_ldst=is_any_ldst,
        is_branch=is_br,
        is_cond_branch=is_cbr,
        is_idiv=is_idiv,
        neg_unc=neg_unc,
        pos_unc=pos_unc,
        reads=frozenset(reads),
        writes=frozenset(writes),
        accum_reads=frozenset(accum_reads),
        reads_flags=reads_flags,
        writes_flags=writes_flags,
    )


def _can_dual_issue_m7(prev: M7InsnInfo, cur: M7InsnInfo) -> bool:
    if prev.slot_class == SLOT_NONE or cur.slot_class == SLOT_NONE:
        return False
    if (prev.slot_class, cur.slot_class) not in M7_DUAL_ISSUE_PAIRS:
        return False
    # Check RAW and WAW register hazards
    if prev.writes & cur.reads:
        return False
    if prev.writes & cur.writes:
        return False
    # Check APSR flag hazard
    if prev.writes_flags and (cur.reads_flags or cur.writes_flags):
        return False
    return True


def _classify_m7_block_with_boundary(
    insns: list[DisasmInsn],
) -> tuple[list[int], dict[str, int], set[str], set[str]]:
    """Classify a Cortex-M7 basic block and return (entries, tail_in_flight, first_insn_reads, head_reads)."""
    infos = [_classify_m7_single(ins.mnemonic, ins.operands) for ins in insns]
    entries: list[int] = []

    reg_ready: dict[str, int] = {}
    reg_ex1_ready: dict[str, int] = {}
    cur_cycle = 0
    prev_info: M7InsnInfo | None = None
    prev_issue_cycle = 0
    prev_was_paired = False

    first_insn_reads = set(infos[0].reads) - {"apsr_fp", "fpscr"} if infos else set()
    # Registers read by the first 2 instructions before being overwritten inside this block.
    head_reads: set[str] = set()
    head_written: set[str] = set()
    for info in infos[:2]:
        head_reads |= (set(info.reads) - {"apsr_fp", "fpscr"}) - head_written
        head_written |= set(info.writes) - {"apsr_fp", "fpscr"}

    for info in infos:
        # Compute RAW latency stall against in-block register readiness
        stall = 0
        max_ready = 0
        for r in info.reads:
            if info.needs_ex1_reads and r not in info.accum_reads:
                ready = reg_ex1_ready.get(r, reg_ready.get(r, 0))
            else:
                ready = reg_ready.get(r, 0)
            if r in info.accum_reads and info.accum_advance > 0:
                ready = max(0, ready - info.accum_advance)
            if ready > max_ready:
                max_ready = ready
            if ready > cur_cycle:
                stall = max(stall, ready - cur_cycle)

        was_prev_paired = prev_was_paired
        dual_ok = 0
        if (
            prev_info is not None
            and not was_prev_paired
            and stall == 0
            and max_ready <= prev_issue_cycle
            and info.throughput == 1
            and prev_info.throughput == 1
            and _can_dual_issue_m7(prev_info, info)
        ):
            # Issue in the same cycle as prev_info (plugin subtracts 1 cycle)
            dual_ok = 1
            issue_cycle = prev_issue_cycle
            prev_was_paired = True
            # Note: cur_cycle already sits at prev_issue_cycle + 1
            total_cyc = 1
        else:
            issue_cycle = cur_cycle + stall
            cur_cycle = issue_cycle + info.throughput
            prev_was_paired = False
            total_cyc = info.throughput + stall

        # Record when written registers become ready for subsequent consumers
        res_ready = issue_cycle + info.latency
        res_ex1_ready = issue_cycle + info.ex1_latency
        for r in info.writes:
            reg_ready[r] = res_ready
            reg_ex1_ready[r] = res_ex1_ready

        # Cortex-M7 split D0TCM/D1TCM (and 2-bank L1 D-Cache) can dual-issue two
        # independent 32-bit loads in 1 cycle when their addresses hit opposite
        # 32-bit banks (addr1[2] != addr2[2]). Because runtime pointer alignment
        # is unknown statically, keep the expected model conservative (serial)
        # and record -1 cycle in neg_unc for the opposite-bank best case.
        load_bank_neg = (
            1
            if (
                not dual_ok
                and prev_info is not None
                and not was_prev_paired
                and stall == 0
                and max_ready <= prev_issue_cycle
                and info.throughput == 1
                and prev_info.throughput == 1
                and info.latency == 1
                and prev_info.latency == 1
                and info.slot_class in (SLOT_LOAD_INT, SLOT_FP_LOAD_SP)
                and prev_info.slot_class in (SLOT_LOAD_INT, SLOT_FP_LOAD_SP)
                and not (prev_info.writes & info.reads)
                and not (prev_info.writes & info.writes)
            )
            else 0
        )

        # Cortex-M7 2-wide issue: a BTAC-predicted taken conditional branch can
        # fold into Slot 2 alongside an unpaired, dual-issuable preceding insn
        # (not an already-filled pair, DP FP op, div/sqrt, or LDM/STM/push/pop).
        fold_br = (
            1
            if (
                info.is_cond_branch
                and stall == 0
                and prev_info is not None
                and not was_prev_paired
                and prev_info.slot_class != SLOT_NONE
            )
            else 0
        )

        entries.append(
            pack_entry(
                total_cyc,
                is_fp=info.is_fp,
                is_divsqrt=info.is_divsqrt,
                is_pipe_ldst=0,
                is_any_ldst=info.is_any_ldst,
                is_branch=info.is_branch,
                is_cond_branch=info.is_cond_branch,
                dual_issue_prev=dual_ok,
                is_fp64=info.is_fp64,
                fold_taken_br=fold_br,
                is_idiv=info.is_idiv,
                neg_unc=min(15, info.neg_unc + load_bank_neg),
                pos_unc=info.pos_unc,
            )
        )
        prev_info = info
        prev_issue_cycle = issue_cycle

    # Compute remaining in-flight latency when the block exits (accounting for
    # whether the trailing conditional branch folds into the previous cycle).
    tail_cur = cur_cycle - 1 if (entries and ((entries[-1] >> 14) & 1)) else cur_cycle
    tail_in_flight = {
        r: ready - tail_cur
        for r, ready in reg_ready.items()
        if ready > tail_cur and r not in ("apsr_fp", "fpscr")
    }
    return entries, tail_in_flight, first_insn_reads, head_reads


def classify_m7_block(insns: list[DisasmInsn]) -> list[int]:
    """Classify a linear basic block of Thumb-2/FPv5 instructions for Cortex-M7.

    Simulates Cortex-M7's in-order 2-wide superscalar issue and RAW pipeline
    latency stalls across the linear block and returns packed uint32 entries.
    """
    entries, _, _, _ = _classify_m7_block_with_boundary(insns)
    return entries


def _direct_branch_target(ins: DisasmInsn) -> int | None:
    op, _, _, _ = _parse_mnemonic(ins.mnemonic)
    if op in COND_BRANCHES or op in ("b", "bal", "bl"):
        tm = HEX_TARGET_RE.match(ins.operands)
        if tm:
            return int(tm.group(1), 16)
    elif op in ("cbz", "cbnz"):
        parts = _split_top_operands(_strip_comments(ins.operands))
        if len(parts) >= 2:
            tm = HEX_TARGET_RE.match(parts[1])
            if tm:
                return int(tm.group(1), 16)
    return None


def _add_entry_pos_unc(entry: int, extra_pos: int) -> int:
    if extra_pos <= 0:
        return entry
    cur_pos = (entry >> 20) & 0xF
    new_pos = min(15, cur_pos + extra_pos)
    return (entry & ~(0xF << 20)) | (new_pos << 20)


def parse_objdump_disassembly(disasm_text: str) -> tuple[list[DisasmInsn], set[int]]:
    """Parse `arm-none-eabi-objdump -d` output into instructions and branch targets."""
    insns: list[DisasmInsn] = []
    targets: set[int] = set()

    next_is_label = False
    for line in disasm_text.splitlines():
        if LABEL_LINE_RE.match(line):
            next_is_label = True
            continue
        m = INSN_LINE_RE.match(line)
        if not m:
            continue
        addr = int(m.group(1), 16)
        raw_hex = m.group(2).strip().split()
        mn = m.group(3)
        rest = m.group(4)
        if mn.startswith("."):  # literal pool (.word, .short, .byte)
            continue

        # Instruction size in bytes from hex encoding chunks (2 bytes per 4 hex chars)
        byte_len = sum(len(tok) // 2 for tok in raw_hex)
        if byte_len not in (2, 4):
            byte_len = 4 if len(raw_hex) > 1 or len(raw_hex[0]) > 4 else 2

        if next_is_label:
            targets.add(addr)
            next_is_label = False

        op, _, _, _ = _parse_mnemonic(mn)
        if op in COND_BRANCHES or op in ("b", "bal", "bl"):
            tm = HEX_TARGET_RE.match(rest)
            if tm:
                targets.add(int(tm.group(1), 16))
        elif op in ("cbz", "cbnz"):
            parts = _split_top_operands(_strip_comments(rest))
            if len(parts) >= 2:
                tm = HEX_TARGET_RE.match(parts[1])
                if tm:
                    targets.add(int(tm.group(1), 16))

        insns.append(DisasmInsn(addr=addr, size=byte_len, mnemonic=mn, operands=rest))

    return insns, targets


def _split_basic_blocks(
    insns: list[DisasmInsn], targets: set[int]
) -> list[list[DisasmInsn]]:
    blocks: list[list[DisasmInsn]] = []
    cur: list[DisasmInsn] = []

    for ins in insns:
        if cur:
            prev = cur[-1]
            prev_op, _, _, _ = _parse_mnemonic(prev.mnemonic)
            prev_ends_bb = (
                prev_op in COND_BRANCHES
                or prev_op in UNCOND_BRANCHES
                or prev_op in ("cbz", "cbnz", "bkpt", "svc")
                or (prev_op.startswith(("pop", "ldm", "ldr")) and "pc" in prev.operands.lower())
            )
            if ins.addr in targets or ins.addr != prev.addr + prev.size or prev_ends_bb:
                blocks.append(cur)
                cur = []
        cur.append(ins)

    if cur:
        blocks.append(cur)
    return blocks


def _record_branch_target(ins: DisasmInsn, targets: set[int]) -> None:
    tgt = _direct_branch_target(ins)
    if tgt is not None:
        targets.add(tgt)


def disassemble_elf_capstone(elf_path: str | Path) -> tuple[list[DisasmInsn], set[int]]:
    """Disassemble Thumb-2 / FPv5 instructions from an ARM ELF32 file via Capstone."""
    import capstone  # type: ignore[import-not-found]

    ranges, label_targets = extract_thumb_code_ranges(elf_path)
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)

    insns: list[DisasmInsn] = []
    targets: set[int] = set(label_targets)

    for base_addr, chunk in ranges:
        off = 0
        chunk_len = len(chunk)
        while off < chunk_len:
            for ins in cs.disasm(chunk[off:], base_addr + off):
                di = DisasmInsn(
                    addr=ins.address,
                    size=ins.size,
                    mnemonic=ins.mnemonic,
                    operands=ins.op_str,
                )
                insns.append(di)
                _record_branch_target(di, targets)
                off = (ins.address - base_addr) + ins.size
            if off < chunk_len:
                # Skip undecodable literal-pool halfword (e.g. stripped ELF) and continue.
                off += 2

    return insns, targets


def has_capstone() -> bool:
    """Return True if the `capstone` Python disassembler is importable."""
    try:
        import capstone  # noqa: F401
        return True
    except ImportError:
        return False


def disassemble_elf(
    elf_path: str | Path,
    *,
    objdump: str | None = None,
) -> tuple[list[DisasmInsn], set[int], str]:
    """Disassemble an ARM ELF binary using Capstone (preferred) or objdump.

    Resolution order when `objdump` is None:
      1. `capstone` Python package (self-contained, zero external tools)
      2. `arm-none-eabi-objdump` or `llvm-objdump` on PATH
    """
    if objdump is not None:
        dis = subprocess.check_output([objdump, "-d", str(elf_path)], text=True)
        insns, targets = parse_objdump_disassembly(dis)
        return insns, targets, objdump

    if has_capstone():
        insns, targets = disassemble_elf_capstone(elf_path)
        return insns, targets, "capstone"

    for cand in ("arm-none-eabi-objdump", "llvm-objdump"):
        if shutil.which(cand):
            dis = subprocess.check_output([cand, "-d", str(elf_path)], text=True)
            insns, targets = parse_objdump_disassembly(dis)
            return insns, targets, cand

    raise RuntimeError(
        "No ARM disassembler found: install the 'capstone' package "
        "(included with 'pip install sfwa-mcu-bench') or ensure "
        "'arm-none-eabi-objdump' is on PATH (or pass --objdump)."
    )


def build_insn_table(
    elf_path: str | Path,
    out_path: str | Path,
    *,
    model: str = "cortex-m4f",
    objdump: str | None = None,
) -> dict[str, int | str]:
    """Disassemble `elf_path` and write a binary instruction-cycle table to `out_path`."""
    model_key = model.lower()
    if model_key not in MODEL_IDS:
        raise ValueError(f"Unknown cycle model {model!r} (valid: cortex-m4f, cortex-m7)")
    cpu_id = MODEL_IDS[model_key]

    insns, targets, backend = disassemble_elf(elf_path, objdump=objdump)
    if not insns:
        raise RuntimeError(f"No executable instructions found in {elf_path}")

    entries: dict[int, int] = {}
    if cpu_id == CPU_MODEL_M7:
        blocks = _split_basic_blocks(insns, targets)
        block_meta: list[tuple[list[DisasmInsn], dict[str, int], set[str]]] = []
        head_reads_by_addr: dict[int, set[str]] = {}
        for block in blocks:
            packed, tail_in_flight, first_reads, head_reads = _classify_m7_block_with_boundary(block)
            for ins, val in zip(block, packed):
                entries[ins.addr] = val
            block_meta.append((block, tail_in_flight, first_reads))
            head_reads_by_addr[block[0].addr] = head_reads

        # Account for loop-carried RAW stalls on single-block self-loops, and
        # annotate cross-BB upper-bound stall uncertainty for other successors.
        fallthrough_pos_unc: dict[int, int] = {}
        for idx, (block, tail_in_flight, first_reads) in enumerate(block_meta):
            if not tail_in_flight:
                continue
            last = block[-1]
            last_op, _, _, _ = _parse_mnemonic(last.mnemonic)
            tgt = _direct_branch_target(last)

            uncond_term = (
                last_op in ("b", "bal", "bx", "tbb", "tbh", "bkpt", "svc")
                or (last_op.startswith(("pop", "ldm", "ldr")) and "pc" in last.operands.lower())
            )
            nxt_addr: int | None = None
            if not uncond_term and idx + 1 < len(block_meta):
                nxt = block_meta[idx + 1][0][0]
                if nxt.addr == last.addr + last.size:
                    nxt_addr = nxt.addr

            # Single-block self-loop: handle back-edge (taken) and loop-exit
            # (fall-through) separately so exit-only hazards are not charged on
            # every taken loop iteration.
            if tgt == block[0].addr:
                self_stall = 0
                for r, rem in tail_in_flight.items():
                    if r in first_reads:
                        self_stall = max(self_stall, min(2, rem))
                if self_stall > 0:
                    cur_e = entries[last.addr]
                    cur_cyc = cur_e & 0x3F
                    entries[last.addr] = (cur_e & ~0x3F) | min(63, cur_cyc + self_stall)
                else:
                    # 2nd instruction of loop starts 1 cycle after block[0]
                    head2_reads = head_reads_by_addr.get(block[0].addr, set()) - first_reads
                    loop_unc = 0
                    for r, rem in tail_in_flight.items():
                        if r in head2_reads and rem > 1:
                            loop_unc = max(loop_unc, min(2, rem - 1))
                    if loop_unc > 0:
                        entries[last.addr] = _add_entry_pos_unc(entries[last.addr], loop_unc)
                if nxt_addr is not None:
                    exit_reads = head_reads_by_addr.get(nxt_addr)
                    if exit_reads:
                        exit_stall = 0
                        for r, rem in tail_in_flight.items():
                            if r in exit_reads:
                                exit_stall = max(exit_stall, min(2, rem))
                        if exit_stall > 0:
                            fallthrough_pos_unc[nxt_addr] = max(
                                fallthrough_pos_unc.get(nxt_addr, 0), exit_stall
                            )
                continue

            succ_addrs: list[int] = []
            if tgt is not None:
                succ_addrs.append(tgt)
            if nxt_addr is not None:
                succ_addrs.append(nxt_addr)
            cross_stall = 0
            for sa in succ_addrs:
                s_reads = head_reads_by_addr.get(sa)
                if not s_reads:
                    continue
                for r, rem in tail_in_flight.items():
                    if r in s_reads:
                        cross_stall = max(cross_stall, min(2, rem))
            if cross_stall > 0:
                entries[last.addr] = _add_entry_pos_unc(entries[last.addr], cross_stall)

        for addr, extra_pos in fallthrough_pos_unc.items():
            entries[addr] = _add_entry_pos_unc(entries[addr], extra_pos)
    else:
        for ins in insns:
            entries[ins.addr] = classify_m4f(ins.mnemonic, ins.operands)

    min_addr = min(entries) & ~1
    max_addr = max(entries)
    n_slots = ((max_addr - min_addr) >> 1) + 4

    buf = bytearray(n_slots * 4)
    for i in range(n_slots):
        struct.pack_into("<I", buf, i * 4, 1)
    for addr, val in entries.items():
        struct.pack_into("<I", buf, ((addr - min_addr) >> 1) * 4, val)

    header = struct.pack(
        "<IIIIII",
        TBL_MAGIC,
        TBL_VERSION,
        cpu_id,
        min_addr,
        n_slots,
        0,
    )
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(header + buf)

    return {
        "model": "cortex-m7" if cpu_id == CPU_MODEL_M7 else "cortex-m4f",
        "disassembler": backend,
        "instructions": len(entries),
        "base_addr": min_addr,
        "max_addr": max_addr,
        "n_slots": n_slots,
        "table_bytes": len(header) + len(buf),
    }
