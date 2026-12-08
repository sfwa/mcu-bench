"""End-to-end QEMU integration tests for Cortex-M4F and Cortex-M7 benchmarking."""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from mcu_bench.runner import compile_and_run, run_elf, write_reports  # noqa: E402

HAS_TOOLCHAIN = all(
    shutil.which(t) is not None
    for t in ("arm-none-eabi-gcc", "arm-none-eabi-objdump", "arm-none-eabi-nm", "qemu-system-arm")
) and any(shutil.which(c) is not None for c in ("cc", "gcc", "clang"))


@unittest.skipUnless(HAS_TOOLCHAIN, "Requires arm-none-eabi-gcc and qemu-system-arm on PATH")
class TestQemuEndToEnd(unittest.TestCase):
    def test_dot_product_m4f_vs_m7_dp_and_m7_sp(self) -> None:
        src = ROOT / "examples" / "dot_product.c"
        res_m4 = compile_and_run([src], profile_name="cortex-m4f")
        res_m7dp = compile_and_run([src], profile_name="cortex-m7-dp")
        res_m7sp = compile_and_run([src], profile_name="cortex-m7-sp")

        for res in (res_m4, res_m7dp, res_m7sp):
            self.assertEqual(res.exit_code, 0)
            self.assertIsNotNone(res.stack_hwm_bytes)
            self.assertGreater(res.stack_hwm_bytes or 0, 0)
            self.assertEqual(
                [r.name for r in res.regions],
                ["int32_dot_64", "f32_dot_64", "f64_dot_64", "f32_sqrt_chain_16"],
            )
            for r in res.regions:
                self.assertLessEqual(r.cycles_min, r.cycles)
                self.assertGreaterEqual(r.cycles_max, r.cycles)

        by_name_m4 = {r.name: r for r in res_m4.regions}
        by_name_m7dp = {r.name: r for r in res_m7dp.regions}
        by_name_m7sp = {r.name: r for r in res_m7sp.regions}

        # Hardware FP64 on M7-DP should execute FP64 instructions and be far faster than M4F softfloat
        self.assertEqual(by_name_m4["f64_dot_64"].fp64_insns, 0)
        self.assertGreater(by_name_m7dp["f64_dot_64"].fp64_insns, 0)
        self.assertLess(
            by_name_m7dp["f64_dot_64"].cycles_per_iter * 3.0,
            by_name_m4["f64_dot_64"].cycles_per_iter,
        )

        # M7-SP uses softfloat double like M4F, so M7-DP must beat M7-SP on f64_dot_64
        self.assertEqual(by_name_m7sp["f64_dot_64"].fp64_insns, 0)
        self.assertLess(
            by_name_m7dp["f64_dot_64"].cycles_per_iter * 2.0,
            by_name_m7sp["f64_dot_64"].cycles_per_iter,
        )

        # Hardware vsqrt.f32 should be counted on all 3 targets
        for by_name in (by_name_m4, by_name_m7dp, by_name_m7sp):
            self.assertGreaterEqual(by_name["f32_sqrt_chain_16"].divsqrt_insns, 50 * 16)

        # Export JSON / Markdown / CSV
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            write_reports(
                res_m7dp,
                json_path=tdp / "out.json",
                md_path=tdp / "out.md",
                csv_path=tdp / "out.csv",
            )
            parsed = json.loads((tdp / "out.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed["profile"], "cortex-m7-dp")
            self.assertEqual(len(parsed["regions"]), 4)
            self.assertIn("f64_dot_64", (tdp / "out.md").read_text(encoding="utf-8"))
            self.assertIn("cycles_per_iter", (tdp / "out.csv").read_text(encoding="utf-8"))

    def test_pipeline_microbenchmarks_m4f_vs_m7(self) -> None:
        src = ROOT / "tests" / "test_microbench.c"
        with tempfile.TemporaryDirectory() as td:
            elf_m4 = pathlib.Path(td) / "micro_m4.elf"
            res_m4 = compile_and_run([src], profile_name="cortex-m4f", out_elf=elf_m4)
            res_m7 = compile_and_run([src], profile_name="cortex-m7-dp")

            m4 = {r.name: r for r in res_m4.regions}
            m7 = {r.name: r for r in res_m7.regions}

            # 16 independent ALU instructions should dual-issue on M7 -> higher IPC than M4F
            self.assertEqual(m4["indep_alu_16"].dual_issued, 0)
            self.assertGreater(m7["indep_alu_16"].dual_issued, 200 * 6)
            self.assertGreater(m7["indep_alu_16"].ipc, 1.35)
            self.assertLess(m4["indep_alu_16"].ipc, 1.05)

            # Hardware vdiv.f32 + vsqrt.f32: 200 div/sqrt ops across 100 iters
            self.assertEqual(m4["sp_vdiv_vsqrt"].divsqrt_insns, 200)
            self.assertEqual(m7["sp_vdiv_vsqrt"].divsqrt_insns, 200)

            # 200-iteration tight loop: M7 BTAC should predict almost all iterations
            self.assertGreaterEqual(m7["tight_loop_200"].br_taken, 195)
            self.assertLessEqual(m7["tight_loop_200"].br_mispredict, 4)

            # Whole-program mode works without markers
            res_whole = run_elf(elf_m4, profile_name="cortex-m4f", whole_program=True)
            self.assertEqual(len(res_whole.regions), 1)
            self.assertGreater(res_whole.regions[0].insns, m4["indep_alu_16"].insns)

    def test_accuracy_validation_suite_m7_dp(self) -> None:
        src = ROOT / "benchmarks" / "accuracy_suite.c"
        res = compile_and_run([src], profile_name="cortex-m7-dp", mhz=550.0, rdimon=False)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(len(res.regions), 30)
        by_name = {r.name: r for r in res.regions}
        # Verify Estrin parallel polynomial beats serial Horner on M7-DP
        self.assertLess(
            by_name["fp32_poly_estrin"].cycles_per_iter,
            by_name["fp32_poly_horner"].cycles_per_iter,
        )
        # Verify hardware FP64 and div/sqrt instructions are exercised
        self.assertGreater(by_name["fp64_dot_64"].fp64_insns, 0)
        self.assertGreater(by_name["fp32_vec3_norm"].divsqrt_insns, 0)
        self.assertGreater(by_name["fp64_vec3_norm"].divsqrt_insns, 0)
        # Verify cycle min/max uncertainty invariants and wide bounds on variable-latency sdiv/udiv
        for r in res.regions:
            self.assertLessEqual(r.cycles_min, r.cycles)
            self.assertGreaterEqual(r.cycles_max, r.cycles)
        self.assertLess(by_name["int_div_s32"].cycles_min, by_name["int_div_s32"].cycles)
        self.assertGreater(by_name["int_div_s32"].cycles_max, by_name["int_div_s32"].cycles)
        # Verify all 30 workloads emit checksum lines
        self.assertEqual(res.raw_output.count("[MCU_BENCH_CHECKSUM]"), 30)


if __name__ == "__main__":
    unittest.main()
