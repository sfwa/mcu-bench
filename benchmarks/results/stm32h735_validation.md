# STM32H735G-DK Hardware Cycle-Accuracy Validation

Cycle-by-cycle validation of `sfwa/mcu-bench` (`cortex-m7-dp` TCG cycle model
with analytical `[Min..Max]` cycle uncertainty bounds) against physical
**STM32H735IGK6 (Arm Cortex-M7 r1p2, Rev Z)** silicon on an
STM32H735G-DK Discovery Kit.

## Test Setup & Provenance

| Parameter | Value |
| :--- | :--- |
| Date (UTC) | `2026-12-08T04:26:18Z` |
| Hardware target | STM32H735G-DK (`DBGMCU_IDCODE=0x10016483`, `CPUID=0x411fc272` = Arm Cortex-M7 r1p2) |
| Core clock | 550 MHz (25 MHz HSE -> PLL1 M=5, N=110, P=1, VOS0, Direct SMPS) |
| Zero-wait-state reference | ITCM (`0x00000000`, 64 KB) + DTCM (`0x20000000`, 128 KB), IRQs masked, DWT `CYCCNT` |
| Cached comparison | AXI SRAM (`0x24000000`, 320 KB) with 32 KB L1 I-Cache + 32 KB L1 D-Cache enabled |
| Compiler | `arm-none-eabi-gcc (Arm GNU Toolchain 14.3.Rel1 (Build arm-14.174)) 14.3.1 20250623` (`-mcpu=cortex-m7 -mthumb -mfpu=fpv5-d16 -mfloat-abi=hard -O2 -fno-math-errno`) |
| QEMU version | `xPack QEMU emulator version 9.2.4` (`mps2-an500` / `cortex-m7`) |
| Workload object SHA-256 | `2bdfc388e5d1b7af…` (identical compiled `.o` linked into QEMU & STM32H735 ELFs) |
| Checksum verification | **30 / 30** workloads bit-exact across QEMU, H735 TCM, and H735 AXI+L1 |
| Run-to-run jitter (TCM) | **0 cycles** max across repeated hardware runs |
| Clock invariance (64 vs 550 MHz TCM) | **0 cycles** max delta across all 30 workloads |
| Calibrated DWT call overhead | 25 cycles (TCM), 29 cycles (AXI+L1) |

## Executive Summary

Across all **30 workloads** spanning integer, single-precision FP,
double-precision FP, bitwise/shift, and branching kernels:

- **Zero-wait-state ITCM + DTCM (direct apples-to-apples test of the model):**
  - Mean Absolute Percentage Error (MAPE): **4.99%**
  - Median absolute error: **4.22%**
  - Mean signed error (bias): **+0.00%**
  - Maximum absolute error: **14.09%**
  - Workloads within ±5% / ±10% / ±15%: **19** / **24** / **30** of 30
  - Analytical `[Min..Max]` interval coverage: **30 / 30 (100.0%)** (median half-width **±10.31%**)
  - Cycle-count Pearson correlation ($r$): **0.99457** ($R^2 = 0.98918$)
- **L1-Cached AXI SRAM @ 550 MHz (32 KB I-Cache + 32 KB D-Cache):**
  - Mean Absolute Percentage Error (MAPE): **5.07%**
  - Median absolute error: **4.30%**
  - Mean signed error (bias): **+0.02%**
  - Analytical `[Min..Max]` interval coverage: **30 / 30 (100.0%)**
  - Cycle-count Pearson correlation ($r$): **0.99482**

## Accuracy by Workload Category

| Category | Workloads | TCM MAPE | TCM Median \|Err\| | TCM Mean Bias | TCM Range | In `[Min..Max]` | Med ±% | AXI+L1 MAPE |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Integer | 7 | 7.57% | 9.89% | -2.45% | -14.1% to +13.3% | 7/7 | ±16.4% | 7.48% |
| Single-Precision FP (FPv5-SP) | 7 | 2.15% | 0.90% | -0.53% | -7.9% to +4.0% | 7/7 | ±7.7% | 2.35% |
| Double-Precision FP (FPv5-DP) | 5 | 3.46% | 4.43% | +3.46% | +0.8% to +5.5% | 5/5 | ±3.6% | 3.48% |
| Bitwise & Shift | 5 | 6.96% | 6.05% | -3.03% | -12.7% to +6.0% | 5/5 | ±7.4% | 7.04% |
| Branching & Control-Flow | 6 | 4.92% | 3.71% | +3.14% | -4.7% to +11.1% | 6/6 | ±12.5% | 5.10% |
| **All Workloads** | **30** | **4.99%** | **4.22%** | **+0.00%** | **-14.1% to +13.3%** | **30/30** | **±10.3%** | **5.07%** |

## Full Per-Workload Results

Error is defined as `(mcu_bench - hardware) / hardware * 100%` (positive = model over-predicts cycles; negative = model under-predicts cycles).

| Workload | Category | Iters | Insns/op | `mcu-bench` cyc/op | `mcu-bench` [Min..Max] | H735 TCM cyc/op | TCM Err | In? | H735 AXI+L1 cyc/op | AXI+L1 Err | Model IPC | H735 IPC |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: |
| `int_alu_indep` | integer | 200 | 435.0 | 249.1 | [246.0..300.8] | 280.1 | -11.09% | yes | 278.4 | -10.53% | 1.75 | 1.55 |
| `int_alu_serial` | integer | 200 | 463.0 | 404.1 | [337.0..423.3] | 399.1 | +1.24% | yes | 397.3 | +1.71% | 1.15 | 1.16 |
| `int_dot_i32` | integer | 200 | 332.0 | 272.1 | [204.0..291.6] | 270.1 | +0.71% | yes | 270.2 | +0.68% | 1.22 | 1.23 |
| `int_fir_q31` | integer | 50 | 5,484.0 | 4,499.4 | [3,376.2..4,854.9] | 3,972.7 | +13.26% | yes | 3,996.3 | +12.59% | 1.22 | 1.38 |
| `int_matmul_4x4` | integer | 100 | 588.0 | 489.2 | [430.1..643.8] | 476.4 | +2.70% | yes | 475.7 | +2.84% | 1.20 | 1.23 |
| `int_div_s32` | integer | 100 | 524.0 | 848.1 | [397.1..1,187.7] | 987.2 | -14.09% | yes | 987.5 | -14.11% | 0.62 | 0.53 |
| `int_div_u32` | integer | 100 | 396.0 | 656.1 | [205.1..995.7] | 728.2 | -9.89% | yes | 728.4 | -9.92% | 0.60 | 0.54 |
| `fp32_dot_64` | fp32 | 200 | 395.0 | 399.1 | [332.1..418.6] | 396.2 | +0.74% | yes | 396.2 | +0.72% | 0.99 | 1.00 |
| `fp32_biquad_iir` | fp32 | 50 | 6,368.0 | 4,808.6 | [4,418.4..5,414.8] | 4,765.9 | +0.90% | yes | 4,743.4 | +1.38% | 1.32 | 1.34 |
| `fp32_matvec_8x8` | fp32 | 200 | 470.0 | 490.1 | [406.1..537.6] | 471.1 | +4.02% | yes | 470.3 | +4.21% | 0.96 | 1.00 |
| `fp32_poly_horner` | fp32 | 100 | 594.0 | 1,429.2 | [1,390.1..1,440.9] | 1,431.2 | -0.15% | yes | 1,424.6 | +0.32% | 0.42 | 0.41 |
| `fp32_poly_estrin` | fp32 | 100 | 658.0 | 757.1 | [718.1..768.9] | 757.3 | -0.02% | yes | 752.9 | +0.56% | 0.87 | 0.87 |
| `fp32_vec3_norm` | fp32 | 100 | 349.0 | 944.1 | [925.1..963.9] | 957.2 | -1.37% | yes | 957.7 | -1.41% | 0.37 | 0.36 |
| `fp32_cvt_clamp` | fp32 | 100 | 1,140.0 | 1,865.2 | [1,764.1..2,049.9] | 2,024.3 | -7.86% | yes | 2,024.7 | -7.88% | 0.61 | 0.56 |
| `fp64_dot_64` | fp64 | 100 | 333.0 | 978.1 | [911.1..981.4] | 970.2 | +0.82% | yes | 970.5 | +0.78% | 0.34 | 0.34 |
| `fp64_matvec_6x6` | fp64 | 100 | 250.0 | 644.2 | [593.1..653.7] | 614.2 | +4.87% | yes | 613.5 | +5.01% | 0.39 | 0.41 |
| `fp64_poly_horner` | fp64 | 100 | 310.0 | 1,457.1 | [1,342.1..1,460.4] | 1,381.1 | +5.50% | yes | 1,380.5 | +5.55% | 0.21 | 0.22 |
| `fp64_complex_mul` | fp64 | 100 | 401.0 | 1,367.1 | [1,300.1..1,371.4] | 1,309.1 | +4.43% | yes | 1,309.5 | +4.40% | 0.29 | 0.31 |
| `fp64_vec3_norm` | fp64 | 50 | 289.1 | 2,166.3 | [2,099.2..2,169.6] | 2,130.3 | +1.69% | yes | 2,130.5 | +1.68% | 0.13 | 0.14 |
| `bit_crc32_bitwise` | bitwise | 50 | 2,893.0 | 2,640.4 | [2,445.2..2,852.2] | 2,772.5 | -4.76% | yes | 2,772.2 | -4.75% | 1.10 | 1.04 |
| `bit_crc32_table` | bitwise | 100 | 909.0 | 912.1 | [781.1..1,076.9] | 1,044.2 | -12.65% | yes | 1,043.4 | -12.58% | 1.00 | 0.87 |
| `bit_xorshift_fmix` | bitwise | 100 | 719.0 | 1,105.2 | [1,038.1..1,124.9] | 1,042.2 | +6.05% | yes | 1,042.5 | +6.01% | 0.65 | 0.69 |
| `bit_pack_unpack` | bitwise | 100 | 1,611.0 | 1,615.1 | [1,548.1..1,682.7] | 1,556.1 | +3.79% | yes | 1,556.7 | +3.76% | 1.00 | 1.03 |
| `bit_chacha20_block` | bitwise | 50 | 1,355.0 | 917.3 | [904.1..1,040.6] | 992.3 | -7.56% | yes | 997.8 | -8.08% | 1.48 | 1.37 |
| `br_loop_predictable` | branching | 100 | 1,292.0 | 784.1 | [780.1..851.7] | 787.2 | -0.39% | yes | 787.4 | -0.41% | 1.65 | 1.64 |
| `br_alternating` | branching | 50 | 2,576.0 | 2,455.3 | [2,196.2..2,970.8] | 2,462.4 | -0.29% | yes | 2,463.3 | -0.32% | 1.05 | 1.05 |
| `br_random_if` | branching | 50 | 2,576.0 | 2,394.7 | [2,135.4..2,910.3] | 2,330.4 | +2.76% | yes | 2,329.4 | +2.80% | 1.08 | 1.10 |
| `br_bsearch_256` | branching | 50 | 2,203.0 | 2,824.3 | [2,527.2..3,221.8] | 2,543.2 | +11.05% | yes | 2,544.1 | +11.01% | 0.78 | 0.87 |
| `br_insertion_sort` | branching | 50 | 2,748.0 | 1,699.7 | [1,621.4..1,970.1] | 1,782.9 | -4.67% | yes | 1,803.3 | -5.75% | 1.62 | 1.54 |
| `br_switch_fsm` | branching | 50 | 1,167.0 | 1,532.2 | [1,344.2..1,730.8] | 1,388.1 | +10.39% | yes | 1,389.0 | +10.31% | 0.76 | 0.84 |

## Microarchitectural Findings & Uncertainty Model

Direct STM32H735G-DK (Cortex-M7 r1p2) micro-probing identified the exact
pipeline behaviors now encoded in `mcu-bench`, as well as the irreducible
runtime-dependent effects quantified by the analytical `[Min..Max]` cycle bounds:

1. **High-accuracy core regimes (≤ ±5% on 19 / 30 workloads, ≤ ±15% on 30 / 30):**
   - **Single-precision FP (`fp32`, 2.15% MAPE):**
     `fp32_poly_estrin` (-0.02%), `fp32_poly_horner` (-0.15%),
     `fp32_dot_64` (+0.74%), `fp32_biquad_iir` (+0.90%),
     `fp32_vec3_norm` (-1.37%), and `fp32_matvec_8x8` (+4.02%)
     closely match silicon once late `vstr` store-data forwarding and Slot-2
     BTAC loop-branch folding are modeled. `mcu-bench` predicts Estrin's
     **1.89×** speedup over Horner (measured **1.89×** on silicon).
   - **Double-precision FP (`fp64`, 3.46% MAPE):**
     `fp64_dot_64` (+0.82%), `fp64_vec3_norm` (+1.69%),
     `fp64_complex_mul` (+4.43%), `fp64_matvec_6x6` (+4.87%),
     and `fp64_poly_horner` (+5.50%) all sit within tight ±1.6%–±4.7% bounds.
   - **Integer MAC, serial ALU, & bitwise loops:** `int_dot_i32` (+0.71%),
     `int_alu_serial` (+1.24%), `int_matmul_4x4` (+2.70%),
     `bit_pack_unpack` (+3.79%), and `bit_crc32_bitwise` (-4.76%)
     track silicon closely after modeling compound shift+ALU Ex1+Ex2 latency (2 cycles),
     sub-word load latency (2 cycles), word-load-to-MUL Ex1 latency (2 cycles), and
     Slot-2 BTAC branch folding.
   - **BTAC branch prediction:** `br_alternating` (-0.29%),
     `br_loop_predictable` (-0.39%), `br_random_if` (+2.76%),
     and `br_insertion_sort` (-4.67%) closely track Cortex-M7's
     64-entry 2-bit saturating BTAC.
   - **Zero-wait-state TCM vs. warm L1 I/D-Cache (AXI SRAM @ 550 MHz)** agree within
     **0.01%–1.14%** across all 30 workloads
     (median **0.05%**), with identical
     **30 / 30** interval coverage.

2. **Irreducible runtime-dependent residuals (7%–14%) & analytical `[Min..Max]` bounds:**
   - **Operand-dependent hardware integer division (`int_div_s32` -14.09%, `int_div_u32` -9.89%):** Cortex-M7
     `sdiv`/`udiv` executes in 2–12 cycles depending on runtime operand bit-widths.
     `mcu-bench` reports the 7-cycle midpoint and exact `[2..12]` per-instruction
     bounds (`int_div_s32` [397.1..1,187.7], `int_div_u32` [205.1..995.7]).
   - **DTCM 2-bank parallel loads (`int_fir_q31`, +13.26%):**
     Cortex-M7's split D0TCM/D1TCM (and 2-bank L1 D-Cache) can dual-issue two
     consecutive 32-bit loads when `addr1[2] != addr2[2]`. In `int_fir_q31`,
     `x[n+31-k]` and `h[k]` hit opposite banks on half the outer iterations
     (3 cyc/tap) and the same bank on the other half (4 cyc/tap). Because pointer
     parity is a runtime property, the point estimate serializes consecutive loads
     while `cycles_min` accounts for opposite-bank dual-load execution ([3,376.2..4,854.9]).
   - **Scaled-index AGU interlock (`bit_crc32_table`, -12.65%):**
     Register-shifted table loads (`ldr r3, [r4, r3, lsl #2]`) can stall +1 cycle
     in Cortex-M7's early AGU stage depending on the index producer; this is
     captured in `cycles_max` ([781.1..1,076.9]).
   - **64-bit fetch-line & dual-issue contention (`int_alu_indep` -11.09%, `bit_chacha20_block` -7.56%):** Dense Thumb-2 loops
     can stall on Cortex-M7's 64-bit instruction fetch queue or register-port
     conflicts (bounded by up to 25% of dual-issued pairs in `cycles_max`).
   - **FP-to-core & indirect-branch variance (`fp32_cvt_clamp` -7.86%, `br_bsearch_256` +11.05%, `br_switch_fsm` +10.39%):**
     Cross-BB FP pipeline drains (`vmrs`), BTAC mispredict refill variance (2–5
     cycles), and `tbb` target fetch alignment (4–8 cycles) are tracked directly
     in `[cycles_min, cycles_max]`.

## Reproducing

Run the workload suite on QEMU without hardware:

```sh
mcu-bench bench --profile cortex-m7-dp --mhz 550 --no-rdimon benchmarks/accuracy_suite.c
```

Run full hardware validation against an attached STM32H735G-DK (non-destructive RAM-only SWD execution):

```sh
python3 benchmarks/stm32h735/run_validation.py \
  --pack /path/to/Keil.STM32H7xx_DFP.pack \
  --out-dir benchmarks/results
```
