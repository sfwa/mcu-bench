"""Unit tests for Cortex-M4F (DDI 0439B) and Cortex-M7 (DDI 0489F / STM32H7) cycle models."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from mcu_bench.models import (  # noqa: E402
    DisasmInsn,
    classify_m4f,
    classify_m7_block,
    unpack_entry,
)


def _mk_block(seq: list[tuple[str, str]]) -> list[DisasmInsn]:
    return [DisasmInsn(addr=0x1000 + i * 4, size=4, mnemonic=mn, operands=ops)
            for i, (mn, ops) in enumerate(seq)]


def _sim_m7_cycles(seq: list[tuple[str, str]]) -> tuple[int, int]:
    """Simulate plugin TB cycle + dual-issue accounting on a linear M7 block."""
    entries = classify_m7_block(_mk_block(seq))
    total = 0
    dual = 0
    prev_paired = False
    for i, e in enumerate(entries):
        u = unpack_entry(e)
        cyc = u["cycles"]
        if i > 0 and u["dual_issue_prev"] and not prev_paired and cyc >= 1:
            cyc -= 1
            dual += 1
            prev_paired = True
        else:
            prev_paired = False
        total += cyc
    return total, dual


class TestCortexM4FModel(unittest.TestCase):
    def test_vfp_sp_weights(self) -> None:
        self.assertEqual(unpack_entry(classify_m4f("vadd.f32", "s0, s1, s2"))["cycles"], 1)
        self.assertEqual(unpack_entry(classify_m4f("vmul.f32", "s0, s1, s2"))["cycles"], 1)
        self.assertEqual(unpack_entry(classify_m4f("vfma.f32", "s0, s1, s2"))["cycles"], 3)
        self.assertEqual(unpack_entry(classify_m4f("vmla.f32", "s0, s1, s2"))["cycles"], 3)
        self.assertEqual(unpack_entry(classify_m4f("vdiv.f32", "s0, s1, s2"))["cycles"], 14)
        self.assertEqual(unpack_entry(classify_m4f("vsqrt.f32", "s0, s1"))["cycles"], 14)
        self.assertEqual(unpack_entry(classify_m4f("vdiv.f32", "s0, s1, s2"))["is_divsqrt"], 1)

    def test_loads_stores_and_multiples(self) -> None:
        u_ldr = unpack_entry(classify_m4f("ldr", "r0, [r1, #4]"))
        self.assertEqual(u_ldr["cycles"], 2)
        self.assertEqual(u_ldr["is_pipe_ldst"], 1)
        self.assertEqual(u_ldr["is_any_ldst"], 1)

        self.assertEqual(unpack_entry(classify_m4f("ldrd", "r0, r1, [r2]"))["cycles"], 3)
        self.assertEqual(unpack_entry(classify_m4f("push", "{r4, r5, r6, lr}"))["cycles"], 5)
        self.assertEqual(unpack_entry(classify_m4f("pop", "{r4, r5, pc}"))["cycles"], 6)
        self.assertEqual(unpack_entry(classify_m4f("vpush", "{d8-d11}"))["cycles"], 9)
        self.assertEqual(unpack_entry(classify_m4f("vldr", "s15, [r0, #8]"))["cycles"], 2)
        self.assertEqual(unpack_entry(classify_m4f("vldr", "d7, [r0, #8]"))["cycles"], 3)

    def test_branches_and_idiv(self) -> None:
        self.assertEqual(unpack_entry(classify_m4f("sdiv", "r0, r1, r2"))["cycles"], 7)
        self.assertEqual(unpack_entry(classify_m4f("bl", "1040 <foo>"))["cycles"], 2)
        u_cbr = unpack_entry(classify_m4f("bne.n", "1020 <loop>"))
        self.assertEqual(u_cbr["cycles"], 1)
        self.assertEqual(u_cbr["is_cond_branch"], 1)
        self.assertEqual(u_cbr["is_branch"], 1)


class TestCortexM7Model(unittest.TestCase):
    """Cross-checked against Arm ARMScheduleM7.td and Quinapalus STM32H730 measurements."""

    def test_integer_dual_issue_and_hazards(self) -> None:
        # eor r0,r1,r2 ; eor r3,r4,r5 -> 1 cycle (dual-issued)
        cyc, dual = _sim_m7_cycles([("eor", "r0, r1, r2"), ("eor", "r3, r4, r5")])
        self.assertEqual((cyc, dual), (1, 1))

        # Four independent ALU ops -> 2 cycles (two pairs, never triple-issued)
        cyc, dual = _sim_m7_cycles([
            ("eor", "r0, r1, r2"), ("eor", "r3, r4, r5"),
            ("add", "r6, r7, #1"), ("add", "r8, r9, #2"),
        ])
        self.assertEqual((cyc, dual), (2, 2))

        # RAW register dependency blocks dual-issue -> 2 cycles
        cyc, dual = _sim_m7_cycles([("eor", "r0, r1, r2"), ("eor", "r1, r2, r0")])
        self.assertEqual((cyc, dual), (2, 0))

        # APSR flag dependency (adds; adds) blocks dual-issue -> 2 cycles
        cyc, dual = _sim_m7_cycles([("adds", "r0, r1, r2"), ("adds", "r3, r4, r5")])
        self.assertEqual((cyc, dual), (2, 0))

        # One shift + one plain ALU dual-issues; two shifts do not
        cyc, dual = _sim_m7_cycles([("eor", "r0, r1, r2"), ("eor", "r3, r4, r5, ror #7")])
        self.assertEqual((cyc, dual), (1, 1))
        cyc, dual = _sim_m7_cycles([("eor", "r0, r1, r2, ror #3"), ("eor", "r3, r4, r5, ror #7")])
        self.assertEqual((cyc, dual), (2, 0))

    def test_mul_mla_and_loads(self) -> None:
        # mul + independent ALU -> 1 cycle (dual-issued)
        cyc, dual = _sim_m7_cycles([("mul", "r0, r1, r2"), ("eor", "r3, r4, r5")])
        self.assertEqual((cyc, dual), (1, 1))

        # mul + mul -> 2 cycles (single MAC unit)
        cyc, dual = _sim_m7_cycles([("mul", "r0, r1, r2"), ("mul", "r3, r4, r5")])
        self.assertEqual((cyc, dual), (2, 0))

        # mul -> dependent add incurs 1 stall cycle (2-cycle latency) => 1 + 2 = 3? Wait:
        # mul at cycle 0 (ready at 2), add stalls to cycle 2 (1 + 1 stall = 2) -> total 3 for 2 insns
        cyc, _ = _sim_m7_cycles([("mul", "r0, r1, r2"), ("add", "r3, r4, r0")])
        self.assertEqual(cyc, 3)

        # mla chained on accumulator runs at 1 cycle/insn
        cyc, _ = _sim_m7_cycles([
            ("mla", "r0, r1, r2, r0"),
            ("mla", "r0, r3, r4, r0"),
            ("mla", "r0, r5, r6, r0"),
        ])
        self.assertEqual(cyc, 3)

        # ldm 64-bit bus: 2 words/cycle (Quinapalus: r1-r2=1, r1-r4=2, r1-r8=4)
        self.assertEqual(_sim_m7_cycles([("ldm", "r0, {r1-r2}")])[0], 1)
        self.assertEqual(_sim_m7_cycles([("ldm", "r0, {r1-r4}")])[0], 2)
        self.assertEqual(_sim_m7_cycles([("ldm", "r0, {r1-r8}")])[0], 4)

    def test_vfp_single_precision_matches_stm32h7(self) -> None:
        # Independent vadd.f32 = 1 cyc/insn; cannot dual-issue two FP ALUs
        cyc, dual = _sim_m7_cycles([("vadd.f32", "s0, s1, s2"), ("vadd.f32", "s3, s4, s5")])
        self.assertEqual((cyc, dual), (2, 0))

        # Dependent vadd.f32 chain = 3 cycles/insn (1 + 3 = 4 for pair, 3 per added insn)
        cyc2, _ = _sim_m7_cycles([("vadd.f32", "s0, s1, s0"), ("vadd.f32", "s0, s1, s0")])
        cyc3, _ = _sim_m7_cycles([("vadd.f32", "s0, s1, s0")] * 3)
        self.assertEqual(cyc3 - cyc2, 3)

        # vadd.f32 + independent vldr s3 -> dual-issues to 1 cycle!
        cyc, dual = _sim_m7_cycles([("vadd.f32", "s0, s1, s2"), ("vldr", "s3, [r0]")])
        self.assertEqual((cyc, dual), (1, 1))

        # vadd.f32 + dependent vldr s0 -> cannot dual-issue (2 cycles)
        cyc, dual = _sim_m7_cycles([("vadd.f32", "s0, s1, s2"), ("vldr", "s0, [r0]")])
        self.assertEqual((cyc, dual), (2, 0))

        # vfma.f32 accumulate chain = 3 cyc/insn, multiplier chain = 5 cyc/insn
        cyc_acc2, _ = _sim_m7_cycles([("vfma.f32", "s0, s1, s2")] * 2)
        cyc_acc3, _ = _sim_m7_cycles([("vfma.f32", "s0, s1, s2")] * 3)
        self.assertEqual(cyc_acc3 - cyc_acc2, 3)

        cyc_mul2, _ = _sim_m7_cycles([("vfma.f32", "s0, s1, s0")] * 2)
        cyc_mul3, _ = _sim_m7_cycles([("vfma.f32", "s0, s1, s0")] * 3)
        self.assertEqual(cyc_mul3 - cyc_mul2, 5)

        # vmla.f32 accumulate chain = 3 cyc/insn, multiplier chain = 6 cyc/insn
        cyc_vmla2, _ = _sim_m7_cycles([("vmla.f32", "s0, s1, s0")] * 2)
        cyc_vmla3, _ = _sim_m7_cycles([("vmla.f32", "s0, s1, s0")] * 3)
        self.assertEqual(cyc_vmla3 - cyc_vmla2, 6)

        # vdiv.f32 = 16 independent / 18 dependent; vsqrt.f32 = 14 independent / 16 dependent
        self.assertEqual(_sim_m7_cycles([("vdiv.f32", "s0, s1, s2")])[0], 16)
        c1, _ = _sim_m7_cycles([("vdiv.f32", "s0, s1, s0")])
        c2, _ = _sim_m7_cycles([("vdiv.f32", "s0, s1, s0")] * 2)
        self.assertEqual(c2 - c1, 18)

        self.assertEqual(_sim_m7_cycles([("vsqrt.f32", "s0, s1")])[0], 14)
        c1, _ = _sim_m7_cycles([("vsqrt.f32", "s0, s0")])
        c2, _ = _sim_m7_cycles([("vsqrt.f32", "s0, s0")] * 2)
        self.assertEqual(c2 - c1, 16)

    def test_vfp_double_precision_matches_stm32h7(self) -> None:
        # vadd.f64: 2 indep / 4 dep
        self.assertEqual(_sim_m7_cycles([("vadd.f64", "d0, d1, d2")])[0], 2)
        c1, _ = _sim_m7_cycles([("vadd.f64", "d0, d1, d0")])
        c2, _ = _sim_m7_cycles([("vadd.f64", "d0, d1, d0")] * 2)
        self.assertEqual(c2 - c1, 4)

        # vmul.f64: 5 indep / 7 dep
        self.assertEqual(_sim_m7_cycles([("vmul.f64", "d0, d1, d2")])[0], 5)
        c1, _ = _sim_m7_cycles([("vmul.f64", "d0, d1, d0")])
        c2, _ = _sim_m7_cycles([("vmul.f64", "d0, d1, d0")] * 2)
        self.assertEqual(c2 - c1, 7)

        # vfma.f64 = 10, vmla.f64 = 11
        self.assertEqual(_sim_m7_cycles([("vfma.f64", "d0, d1, d2")])[0], 10)
        self.assertEqual(_sim_m7_cycles([("vmla.f64", "d0, d1, d2")])[0], 11)

        # vdiv.f64: 30 indep / 32 dep; vsqrt.f64: 28 indep / 30 dep
        self.assertEqual(_sim_m7_cycles([("vdiv.f64", "d0, d1, d2")])[0], 30)
        c1, _ = _sim_m7_cycles([("vdiv.f64", "d0, d1, d0")])
        c2, _ = _sim_m7_cycles([("vdiv.f64", "d0, d1, d0")] * 2)
        self.assertEqual(c2 - c1, 32)

        self.assertEqual(_sim_m7_cycles([("vsqrt.f64", "d0, d1")])[0], 28)
        c1, _ = _sim_m7_cycles([("vsqrt.f64", "d0, d0")])
        c2, _ = _sim_m7_cycles([("vsqrt.f64", "d0, d0")] * 2)
        self.assertEqual(c2 - c1, 30)

        # S/D register aliasing: vldr d0 followed by vadd.f32 s2, s1, s3 must see hazard on s1
        entries = classify_m7_block(_mk_block([("vldr", "d0, [r0]"), ("vadd.f32", "s2, s1, s3")]))
        self.assertEqual(unpack_entry(entries[1])["dual_issue_prev"], 0)
        self.assertEqual(unpack_entry(entries[0])["is_fp64"], 0)
        dp_entry = classify_m7_block(_mk_block([("vadd.f64", "d0, d1, d2")]))[0]
        self.assertEqual(unpack_entry(dp_entry)["is_fp64"], 1)


if __name__ == "__main__":
    unittest.main()
