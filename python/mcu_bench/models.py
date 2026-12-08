"""Cortex-M4F and Cortex-M7 instruction cycle-weight models and table builder.

Binary table format (shared with plugin/mcu_bench_cycles.c):
  Header (24 bytes, little-endian):
    uint32 magic     = 0x4D435542 ("MCUB")
    uint32 version   = 1
    uint32 cpu_model = 0 (cortex-m4f) | 1 (cortex-m7)
    uint32 base_addr = lowest instruction address (2-byte aligned)
    uint32 n_slots   = number of uint16 halfword slots
    uint32 flags     = 0

  Each uint16 slot at index `(pc - base_addr) >> 1`:
    bits  0..5  : cycle count (0..63)
    bit   6     : is_fp (any VFP/FPv4/FPv5 instruction)
    bit   7     : is_divsqrt (vdiv / vsqrt)
    bit   8     : is_pipe_ldst (M4F: single ldr/str eligible for 2->1 pipelining)
    bit   9     : is_any_ldst (any load/store, integer or FP)
    bit  10     : is_branch (any branch, call, or PC-modifying load/pop)
    bit  11     : is_cond_branch (b<cc>, cbz, cbnz; dynamic branch handling)
    bit  12     : dual_issue_prev (M7: eligible to dual-issue with prior insn)
    bit  13     : is_fp64 (double-precision VFPv5 instruction)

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
import struct
import subprocess

TBL_MAGIC = 0x4D435542
TBL_VERSION = 1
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
HEX_TARGET_RE = re.compile(r"^\s*([0-9a-fA-F]+)\b")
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
) -> int:
    cyc = min(63, max(0, cycles))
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
            "add", "sub", "adc", "sbc", "rsb", "and", "orr", "orn", "eor", "bic",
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
    elif op in ("sdiv", "udiv"):
        cyc = 7  # TRM Table 3-1: 2-12 cycles
    elif op in UNCOND_BRANCHES:
        cyc = 2  # 1 + P (typical zero-wait-state)
        is_br = 1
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

    `accum_reads` is the subset of `reads` corresponding to an accumulate
    operand eligible for early forwarding (e.g. `vfma`/`vmla`/`mla`/`umlal`).
    """
    clean = _strip_comments(rest).lower()
    ops = _split_top_operands(clean)
    reads: set[str] = set()
    writes: set[str] = set()
    accum_reads: set[str] = set()

    reads_flags = is_pred or op in ("adc", "sbc", "rrx", "it", "ite", "itt", "itte", "itet", "ittt", "itee")
    writes_flags = sets_flags or op in ("vcmp", "vcmpe", "vmrs")

    if not ops:
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op in ("cmp", "cmn", "tst", "teq", "vcmp", "vcmpe"):
        for p in ops:
            reads |= _extract_regs(p)
        return reads, writes, accum_reads, reads_flags, True

    if op in ("str", "strb", "strh", "vstr"):
        for p in ops:
            reads |= _extract_regs(p)
        if "!" in clean or (len(ops) >= 3 and "[" in ops[1]):
            base_m = re.search(r"\[\s*([a-z0-9]+)", clean)
            if base_m:
                writes |= _extract_regs(base_m.group(1))
        return reads, writes, accum_reads, reads_flags, writes_flags

    if op == "strd":
        for p in ops:
            reads |= _extract_regs(p)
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
    accum_advance: int
    slot_class: int
    is_fp: int
    is_fp64: int
    is_divsqrt: int
    is_any_ldst: int
    is_branch: int
    is_cond_branch: int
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


def _classify_m7_single(mn: str, rest: str) -> M7InsnInfo:
    clean = _strip_comments(rest).lower()
    op, mn_l, sets_flags, is_pred = _parse_mnemonic(mn)
    reads, writes, accum_reads, reads_flags, writes_flags = _extract_rw(
        op, rest, sets_flags, is_pred
    )

    tp = 1
    lat = 1
    acc_adv = 0
    slot = SLOT_ALU
    is_fp = 0
    is_fp64 = 0
    is_ds = 0
    is_any_ldst = 0
    is_br = 0
    is_cbr = 0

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
                tp, lat, acc_adv = 10, 10, 0
            else:
                tp, lat, acc_adv = 3, 5, 2
            slot = SLOT_NONE
        elif op.startswith(("vmla", "vmls", "vnmla", "vnmls")):
            if dp:
                tp, lat, acc_adv = 11, 11, 0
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
            else:
                tp, lat, slot = 1, 1, SLOT_FP_ALU_SP
        elif op in ("vmrs", "vmsr"):
            tp, lat, slot = 1, 1, SLOT_NONE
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
        lat = tp
    elif op in ("ldrd", "strd"):
        tp = 1
        lat = 2 if op == "ldrd" else 1
        is_any_ldst = 1
        slot = SLOT_NONE
    elif op.startswith(("ldr", "str")):
        is_any_ldst = 1
        tp = 1
        lat = 1  # Arm ARMScheduleM7.td WriteLd Latency = 1 (next-cycle forwarding)
        if op.startswith("ldr") and re.match(r"^\s*pc\b", clean):
            tp = 2
            lat = 2
            is_br = 1
            slot = SLOT_NONE
        else:
            slot = SLOT_LOAD_INT if op.startswith("ldr") else SLOT_STORE_INT
    elif op in ("sdiv", "udiv"):
        tp, lat, slot = 7, 7, SLOT_NONE
    elif op in ("mul", "mla", "mls", "smull", "umull", "smlal", "umlal"):
        tp = 1
        lat = 2
        acc_adv = 1 if op in ("mla", "mls", "smlal", "umlal") else 0
        slot = SLOT_MUL
    elif op in UNCOND_BRANCHES:
        tp = 1 if op in ("b", "bal", "bl") else 2
        lat = tp
        is_br = 1
        slot = SLOT_NONE
    elif op in COND_BRANCHES or op in ("cbz", "cbnz"):
        tp = 1  # +4 cycles added dynamically by plugin on BTAC mispredict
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
        lat = 1
        has_shift = (
            op in ("lsl", "lsr", "asr", "ror", "rrx", "ubfx", "sbfx", "bfi", "bfc")
            or bool(SHIFT_OP_RE.search(clean))
            or _has_large_shifted_imm(clean)
        )
        slot = SLOT_ALU_SHIFT if has_shift else SLOT_ALU

    if is_pred:
        # Predicated instructions inside IT blocks are not dual-issued.
        slot = SLOT_NONE

    return M7InsnInfo(
        throughput=tp,
        latency=lat,
        accum_advance=acc_adv,
        slot_class=slot,
        is_fp=is_fp,
        is_fp64=is_fp64,
        is_divsqrt=is_ds,
        is_any_ldst=is_any_ldst,
        is_branch=is_br,
        is_cond_branch=is_cbr,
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


def classify_m7_block(insns: list[DisasmInsn]) -> list[int]:
    """Classify a linear basic block of Thumb-2/FPv5 instructions for Cortex-M7.

    Simulates Cortex-M7's in-order 2-wide superscalar issue and RAW pipeline
    latency stalls across the linear block and returns packed uint16 entries.
    """
    infos = [_classify_m7_single(ins.mnemonic, ins.operands) for ins in insns]
    entries: list[int] = []

    reg_ready: dict[str, int] = {}
    cur_cycle = 0
    prev_info: M7InsnInfo | None = None
    prev_issue_cycle = 0
    prev_was_paired = False

    for info in infos:
        # Compute RAW latency stall against in-block register readiness
        stall = 0
        for r in info.reads:
            ready = reg_ready.get(r, 0)
            if r in info.accum_reads and info.accum_advance > 0:
                ready = max(0, ready - info.accum_advance)
            if ready > cur_cycle:
                stall = max(stall, ready - cur_cycle)

        dual_ok = 0
        if (
            prev_info is not None
            and not prev_was_paired
            and stall == 0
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
        for r in info.writes:
            reg_ready[r] = res_ready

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
            )
        )
        prev_info = info
        prev_issue_cycle = issue_cycle

    return entries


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


def build_insn_table(
    elf_path: str | Path,
    out_path: str | Path,
    *,
    model: str = "cortex-m4f",
    objdump: str = "arm-none-eabi-objdump",
) -> dict[str, int | str]:
    """Disassemble `elf_path` and write a binary instruction-cycle table to `out_path`."""
    model_key = model.lower()
    if model_key not in MODEL_IDS:
        raise ValueError(f"Unknown cycle model {model!r} (valid: cortex-m4f, cortex-m7)")
    cpu_id = MODEL_IDS[model_key]

    dis = subprocess.check_output([objdump, "-d", str(elf_path)], text=True)
    insns, targets = parse_objdump_disassembly(dis)
    if not insns:
        raise RuntimeError(f"No executable instructions found in {elf_path}")

    entries: dict[int, int] = {}
    if cpu_id == CPU_MODEL_M7:
        for block in _split_basic_blocks(insns, targets):
            packed = classify_m7_block(block)
            for ins, val in zip(block, packed):
                entries[ins.addr] = val
    else:
        for ins in insns:
            entries[ins.addr] = classify_m4f(ins.mnemonic, ins.operands)

    min_addr = min(entries) & ~1
    max_addr = max(entries)
    n_slots = ((max_addr - min_addr) >> 1) + 4

    buf = bytearray(n_slots * 2)
    for i in range(n_slots):
        struct.pack_into("<H", buf, i * 2, 1)
    for addr, val in entries.items():
        struct.pack_into("<H", buf, ((addr - min_addr) >> 1) * 2, val)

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
        "instructions": len(entries),
        "base_addr": min_addr,
        "max_addr": max_addr,
        "n_slots": n_slots,
        "table_bytes": len(header) + len(buf),
    }
