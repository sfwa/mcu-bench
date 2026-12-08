# sfwa/mcu-bench

Bare-metal Arm Cortex-M4F and Cortex-M7 benchmarking harness for SFWA embedded
C/C++ libraries. Executes real `arm-none-eabi-gcc` ELF binaries on QEMU
(`mps2-an386` for Cortex-M4F, `mps2-an500` for Cortex-M7) with a custom QEMU
TCG plugin (`libmcu_bench_cycles.so`) that counts exact executed instructions
and models per-instruction cycle weights, pipelining, branch prediction, and
Cortex-M7 dual-issue behavior.

## Contents

- `include/mcu_bench.h`: target-side benchmark marker API (`MCU_BENCH_RUN`,
  `MCU_BENCH_BEGIN`/`MCU_BENCH_END`, `MCU_BENCH_DO_NOT_OPTIMIZE`, stack HWM).
- `target/startup_cortex_m.c`: reusable bare-metal startup (FPU CP10/CP11
  enable, `.data`/`.bss`/`.init_array`, `0xA5A5A5A5` stack painting, fault
  handler, semihosting exit, and marker symbols `mcu_bench_region_start` /
  `mcu_bench_region_stop`).
- `target/mps2-an386.ld` and `target/mps2-an500.ld`: linker scripts matching
  QEMU's MPS2 4 MB ROM + 4 MB RAM memory map (512 KB painted stack).
- `plugin/mcu_bench_cycles.c`: self-contained QEMU TCG plugin (API v1 and v2;
  no distro `qemu-plugin.h` package required) supporting both Cortex-M4F and
  Cortex-M7 binary cycle tables with analytical `[Min..Max]` cycle uncertainty
  tracking.
- `python/mcu_bench/`: cycle table builder, target profiles, QEMU runner, and
  `mcu-bench` CLI (table, Markdown, JSON, and CSV output with expected and
  `[Min..Max]` cycle bounds).
- `cmake/McuBench.cmake` and `cmake/toolchains/`: drop-in CMake integration for
  downstream SFWA repositories.
- `benchmarks/accuracy_suite.c`, `benchmarks/stm32h735/`, and `benchmarks/results/`:
  30-workload integer, SP/DP floating-point, bitwise, and branching validation suite,
  non-destructive STM32H735G-DK hardware harness (`DWT->CYCCNT`), and silicon accuracy
  reports.

## Hardware Cycle-Accuracy Validation (STM32H735G-DK)

`mcu-bench` (`cortex-m7-dp`) has been validated directly against physical
**STM32H735IGK6 (Arm Cortex-M7 r1p2, Rev Z @ 550 MHz)** silicon on an
STM32H735G-DK Discovery Kit across **30 workloads** spanning integer,
single-precision FP, double-precision FP, bitwise/shift, and branching kernels
([`benchmarks/accuracy_suite.c`](benchmarks/accuracy_suite.c)).

The **exact same compiled object file** (`accuracy_suite.o`, GCC 14.3.1 `-O2`,
SHA-256 `2bdfc388e5d1b7af…`) was linked for QEMU `mps2-an500` and for
non-destructive RAM-only hardware execution in zero-wait-state **ITCM + DTCM**
and **L1-cached AXI SRAM** (32 KB I-Cache + 32 KB D-Cache), with interrupts
masked and hardware `DWT->CYCCNT` calibrated:

- **Overall accuracy (ITCM + DTCM @ 550 MHz):** **4.99% MAPE**, **4.22% median
  |error|**, **+0.00% mean bias**, **14.09% max |error|**, Pearson **$r = 0.9946$**
  ($R^2 = 0.9892$), with **19 / 30** workloads within ±5%, **24 / 30** within
  ±10%, and **30 / 30** within ±15%.
- **Analytical `[Min..Max]` uncertainty bounds:** **30 / 30 (100%)** hardware
  containment on both ITCM+DTCM and AXI+L1 (median half-width **±10.3%**,
  narrowing to **±1.6%–±4.7%** on deterministic FP/polynomial kernels and
  widening to **±47%–±60%** on operand-dependent `sdiv`/`udiv`).
- **L1-cached AXI SRAM @ 550 MHz:** **5.07% MAPE** ($r = 0.9948$, **30 / 30** in
  bounds); warm L1 cache agrees with zero-wait-state TCM within **0.01%–1.14%**
  (median **0.05%**).
- **Verification checks:** **30 / 30** bit-exact output checksums matched across
  QEMU and silicon, **0 cycles** run-to-run jitter, and **0 cycles** delta
  between 64 MHz HSI and 550 MHz PLL1 on the identical TCM binary.

### Accuracy by Category

| Category | Workloads | TCM MAPE | Median \|Err\| | Mean Bias | Range | In `[Min..Max]` | Med ±% | AXI+L1 MAPE |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Integer | 7 | 7.57% | 9.89% | −2.45% | −14.1% to +13.3% | 7/7 | ±16.4% | 7.48% |
| Single-Precision FP (FPv5-SP) | 7 | 2.15% | 0.90% | −0.53% | −7.9% to +4.0% | 7/7 | ±7.7% | 2.35% |
| Double-Precision FP (FPv5-DP) | 5 | 3.46% | 4.43% | +3.46% | +0.8% to +5.5% | 5/5 | ±3.6% | 3.48% |
| Bitwise & Shift | 5 | 6.96% | 6.05% | −3.03% | −12.7% to +6.0% | 5/5 | ±7.4% | 7.04% |
| Branching & Control-Flow | 6 | 4.92% | 3.71% | +3.14% | −4.7% to +11.1% | 6/6 | ±12.5% | 5.10% |
| **All Workloads** | **30** | **4.99%** | **4.22%** | **+0.00%** | **−14.1% to +13.3%** | **30/30** | **±10.3%** | **5.07%** |

### Selected Workload Highlights

| Workload | Category | `mcu-bench` cyc/op | `mcu-bench` [Min..Max] | H735 TCM cyc/op | Error | H735 AXI+L1 cyc/op |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| `int_dot_i32` | integer | 272.1 | [204.0..291.6] | 270.1 | +0.71% | 270.2 |
| `int_alu_serial` | integer | 404.1 | [337.0..423.3] | 399.1 | +1.24% | 397.3 |
| `fp32_dot_64` | fp32 | 399.1 | [332.1..418.6] | 396.2 | +0.74% | 396.2 |
| `fp32_poly_horner` / `estrin` | fp32 | 1,429.2 / 757.1 | [1,390..1,441] / [718..769] | 1,431.2 / 757.3 | −0.15% / −0.02% | 1,424.6 / 752.9 |
| `fp64_dot_64` | fp64 | 978.1 | [911.1..981.4] | 970.2 | +0.82% | 970.5 |
| `fp64_vec3_norm` | fp64 | 2,166.3 | [2,099.2..2,169.6] | 2,130.3 | +1.69% | 2,130.5 |
| `br_alternating` | branching | 2,455.3 | [2,196.2..2,970.8] | 2,462.4 | −0.29% | 2,463.3 |
| `br_loop_predictable` | branching | 784.1 | [780.1..851.7] | 787.2 | −0.39% | 787.4 |
| `int_fir_q31` *(2-bank DTCM)* | integer | 4,499.4 | [3,376.2..4,854.9] | 3,972.7 | +13.26% | 3,996.3 |
| `bit_crc32_table` *(AGU index)* | bitwise | 912.1 | [781.1..1,076.9] | 1,044.2 | −12.65% | 1,043.4 |
| `int_div_s32` *(var `sdiv`)* | integer | 848.1 | [397.1..1,187.7] | 987.2 | −14.09% | 987.5 |

**Key findings:** Single-precision FP (**2.15% MAPE**), double-precision FP
(**3.46% MAPE**), polynomial ILP ranking (Estrin **1.89×** modeled vs. **1.89×**
measured over Horner), integer MAC/serial loops, and BTAC branch prediction
track silicon closely after incorporating direct STM32H735 micro-probed pipeline
rules (compound shift+ALU Ex1+Ex2 latency, sub-word load latency, load-to-MUL
Ex1 latency, late store-data forwarding, `vcmp` → `vmrs` flag sync, `tbb`/`tbh`
refill cost, and Slot-2 BTAC branch folding). The remaining 7%–14% point-estimate
residuals come from genuinely runtime-dependent hardware effects — operand-width
`sdiv`/`udiv` latency (`int_div_s32`, `int_div_u32`), D0TCM/D1TCM 2-bank
opposite-parity dual-load alignment (`int_fir_q31`), scaled-index AGU interlocks
(`bit_crc32_table`), and 64-bit fetch-queue contention (`int_alu_indep`) — all
cleanly bracketed by the analytical `[Min..Max]` cycle bounds.

See the full 30-workload breakdown, register provenance, and root-cause analysis
in [`benchmarks/results/stm32h735_validation.md`](benchmarks/results/stm32h735_validation.md)
(raw data: [`stm32h735_validation.json`](benchmarks/results/stm32h735_validation.json),
[`stm32h735_validation.csv`](benchmarks/results/stm32h735_validation.csv)).

## Target Profiles

| Profile | QEMU Machine / CPU | FPU Flags | Cycle Model | Default Clock |
| :--- | :--- | :--- | :--- | ---: |
| `cortex-m4f` | `mps2-an386` / `cortex-m4` | `-mfpu=fpv4-sp-d16 -mfloat-abi=hard` | `cortex-m4f` | 168 MHz |
| `cortex-m7-dp` | `mps2-an500` / `cortex-m7` | `-mfpu=fpv5-d16 -mfloat-abi=hard` | `cortex-m7` | 480 MHz |
| `cortex-m7-sp` | `mps2-an500` / `cortex-m7` | `-mfpu=fpv5-sp-d16 -mfloat-abi=hard` | `cortex-m7` | 216 MHz |

## Quick Start

### Install from PyPI (self-contained `mcu-bench run`)

```sh
pip install sfwa-mcu-bench
mcu-bench setup          # downloads minimal headless qemu-system-arm + prebuilt TCG plugin
```

`mcu-bench run` is **100% self-contained** after `mcu-bench setup` — no
`arm-none-eabi-*` binutils, system QEMU, or host C compiler are required
(symbol lookup uses a built-in pure-Python ELF32 parser, disassembly uses
`capstone`, and the managed runtime ships a prebuilt TCG plugin):

```sh
# Check active QEMU, prebuilt plugin, disassembler, and toolchain status
mcu-bench setup --status

# Run a prebuilt bare-metal Cortex-M ELF and export Markdown + JSON
mcu-bench run --profile cortex-m7-dp --mhz 480 --md bench.md --json bench.json path/to/bench.elf
```

For air-gapped environments, pass a downloaded runtime archive directly:

```sh
mcu-bench setup --from-archive sfwa-mcu-bench-qemu-v0.2.0-linux-x86_64.tar.gz --sha256 <hex>
```

### Compiling C/C++ Benchmarks (`mcu-bench bench`)

Compiling C/C++ sources directly requires `arm-none-eabi-gcc` on `PATH` (or
inside `ghcr.io/sfwa/qa-toolchain`):

```sh
# Compile and run the example benchmark on Cortex-M4F and Cortex-M7-DP
mcu-bench bench --profile cortex-m4f examples/dot_product.c
mcu-bench bench --profile cortex-m7-dp examples/dot_product.c
```

Running from a source checkout or inside Docker without local cross-compilers:

```sh
pip install --no-build-isolation --no-deps -e .

docker run --rm --entrypoint sh -v "$PWD":/bench -w /bench ghcr.io/sfwa/qa-toolchain:latest \
  -c 'PYTHONPATH=/bench/python python3 -m mcu_bench.cli bench --profile cortex-m7-dp examples/dot_product.c'
```

## Instrumenting a Benchmark

```c
#include "mcu_bench.h"

int main(void) {
    volatile float sink = 0.0f;

    MCU_BENCH_RUN("my_kernel", 100u, {
        sink += my_kernel(mcu_bench_i_);
    });

    MCU_BENCH_DO_NOT_OPTIMIZE(sink);
    return 0;
}
```

Compile and run against your library sources:

```sh
mcu-bench bench --profile cortex-m4f -I/path/to/lib/include \
  bench/my_bench.c /path/to/lib/src/foo.c
```

Or integrate via CMake:

```cmake
list(APPEND CMAKE_MODULE_PATH "${MCU_BENCH_DIR}/cmake")
include(McuBench)

mcu_bench_add_target(my_bench
    PROFILE cortex-m7-dp
    SOURCES bench/my_bench.c
    LIBRARIES my_static_lib
    INCLUDE_DIRS include
)
```

```sh
cmake -S . -B build-m7 -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_TOOLCHAIN_FILE=/path/to/mcu-bench/cmake/toolchains/cortex-m7-dp.cmake
cmake --build build-m7 --target run_my_bench
```

## Cycle Timing Models

### Cortex-M4F (`cortex-m4f`)

Derived from the **Arm Cortex-M4 Processor Technical Reference Manual (DDI
0439B)**, Tables 3-1 and 7-1 (3-stage single-issue in-order pipeline,
FPv4-SP-D16):

| Instruction Class | Cycles | Dynamic / Pipeline Behavior |
| :--- | ---: | :--- |
| Integer ALU, shift, `mul`, `mla`, `smull`, `umull` | 1 | — |
| Integer `sdiv`, `udiv` | 7 | Midpoint of TRM 2–12 cycle range (`[2..12]` uncertainty bounds) |
| Single `ldr`, `str`, `ldrb`, `strb`, `ldrh`, `strh` | 2 | Back-to-back single loads/stores pipeline to 1 cycle (TRM §3.3.1) |
| `ldrd`, `strd` | 3 | — |
| `ldm`, `stm`, `push`, `pop` | 1 + N | +2 cycles if `pop`/`ldm` loads `pc` |
| Unconditional branch (`b`, `bl`, `bx`, `blx`, `tbb`, `tbh`) | 2 | Zero-wait-state `1 + P` (`P = 1`, `[1..2]` on indirect/table) |
| Conditional branch (`b<cc>`, `cbz`, `cbnz`) | 1 / 2 | +1 cycle dynamically when taken (`[+1..+2]` pipeline refill bound) |
| FP SP ALU (`vadd`, `vsub`, `vmul`, `vabs`, `vneg`, `vcmp`, `vcvt`, 32-bit `vmov`) | 1 | — |
| FP SP MAC/FMA (`vmla`, `vmls`, `vfma`, `vfms`, …) | 3 | — |
| FP SP `vdiv.f32`, `vsqrt.f32` | 14 | — |
| `vldr` / `vstr` (S-reg / D-reg) | 2 / 3 | — |
| `vldm`, `vstm`, `vpush`, `vpop` | 1 + N_words | Each `d` register = 2 words |
| `double` arithmetic | softfloat | Executed as real `__aeabi_d*` Thumb-2 instructions |

### Cortex-M7 (`cortex-m7`)

Arm does not publish a full cycle-count table in the Cortex-M7 TRM (DDI 0489F).
Weights are derived from Arm's LLVM Cortex-M7 scheduling model
(`ARMScheduleM7.td`, D91355), GCC's `cortex-m7.md`, empirical STM32H730
SysTick hardware measurements (`quinapalus.com/cm7cycles.html`), and direct
STM32H735G-DK (Cortex-M7 r1p2) micro-probes:

| Instruction Class | Throughput | Latency | Notes |
| :--- | ---: | ---: | :--- |
| Plain integer ALU / logic / standalone shift | 1 | 1 | Dual-issues with ALU (≤1 shift), MUL, single LDR/STR, or SP FP |
| Compound shift+ALU (`eor r0, r0, r0, lsl #k`) | 1 | 2 | Ex1 shift + Ex2 ALU; reads operands in Ex1 (2-cycle load-use) |
| Integer `mul`, `mla`, `umull`, `umlal`, `smlal` | 1 | 2 | 1-cycle accumulator forwarding; reads multiplicands in Ex1 |
| Integer `sdiv`, `udiv` | 7 | 7 | Single-issue; `[2..12]` cycle uncertainty bounds |
| Word `ldr` / `str` (DTCM / L1 hit) | 1 | 1 / 2 (Ex1) | 1-cyc to ALU, 2-cyc to MUL/shifted-ALU; late store-data read; dual-issues with ALU/MUL/STR/SP FP |
| Sub-word `ldrb`, `ldrh`, `ldrsb`, `ldrsh` | 1 | 2 | Byte/halfword extract adds +1 cycle latency to all consumers |
| `ldrd`, `strd` | 1 | 2 / 1 | Single-issue on 64-bit bus |
| `ldm`, `stm`, `push`, `pop`, `vldm`, `vstm`, `vpush`, `vpop` | ceil(N_words / 2) | — | 64-bit bus (2 words/cycle); +1 if `pc` loaded |
| Unconditional `b`, `bl` / indirect `bx`, `blx` | 1 / 2 | — | Single-issue (`bx`/`blx` `[1..4]` bound) |
| Table branch `tbb`, `tbh` | 6 | 6 | Data read + target fetch refill (`[4..8]` bound) |
| Conditional `b<cc>`, `cbz`, `cbnz` | 0–1 (+4 misp) | — | 64-entry 2-bit saturating BTAC; Slot-2 taken-branch folding when preceded by an unpaired dual-issuable insn; mispredict `[+2..+5]` |
| SP `vadd`, `vsub`, `vmul`, `vcvt`, `vcmp`, `vabs`, `vneg` | 1 | 3 | Dual-issues with int ALU/LDR/STR and SP `vldr`/`vstr` |
| FP-to-core `vmrs APSR_nzcv, fpscr` / predicated `vmov<cc>.f32` | 1 | 2 / 3 | Models `vcmp` → `vmrs` FPSCR sync stall (+1 `pos_unc` on `vmrs`) |
| SP `vfma`, `vmla` | 3 | 5 / 6 | Accumulator chain = 3 cycles; single-issue |
| SP `vdiv.f32` / `vsqrt.f32` | 16 / 14 | 18 / 16 | Single-issue |
| SP `vldr` / `vstr` (S-reg) | 1 | 1 | Late `vstr` store-data read; dual-issues with int ALU or SP FP ALU |
| DP `vadd`, `vsub`, `vcvt`, `vcmp` (`.f64`) | 2 | 4 | Single-issue |
| DP `vmul.f64` | 5 | 7 | Single-issue |
| DP `vfma.f64` / `vmla.f64` | 10 / 11 | 10 / 11 | Single-issue (`acc_adv=2`, `-1` overlap lower bound) |
| DP `vdiv.f64` / `vsqrt.f64` | 30 / 28 | 32 / 30 | Single-issue |
| DP `vldr` / `vstr` (D-reg) | 1 | 2 / 1 | Single-issue on 64-bit bus |

Intra-block RAW pipeline stalls, single-block self-loop back-edge RAW hazards,
and 2-wide superscalar dual-issue eligibility (including `s`/`d` FP register
aliasing and APSR/FPSCR flag hazards) are computed per basic block during binary
table generation, and paired dynamically per translation block in the TCG plugin.

### Analytical Cycle Uncertainty Bounds (`[Min..Max]`)

In addition to the expected cycle estimate, every benchmark report (terminal
table, Markdown, JSON, and CSV) provides analytical `cycles_min` / `cycles_max`
(and `us_min_per_iter` / `us_max_per_iter`) bounds derived from documented
runtime-dependent microarchitectural variance rather than arbitrary margins:

- **Variable-latency integer division (`sdiv`/`udiv`):** `[2..12]` cycles per
  instruction on both Cortex-M4F and Cortex-M7.
- **Branch refill & table-branch alignment:** Cortex-M7 BTAC mispredict penalty
  `[+2..+5]` cycles, `tbb`/`tbh` `[4..8]` cycles, indirect branches `[1..4]`
  cycles; Cortex-M4F taken branch refill `[+1..+2]` cycles.
- **Cortex-M7 memory-bank & fetch-queue variance:** `-1` cycle lower bound on
  consecutive independent 32-bit loads (D0TCM/D1TCM 2-bank parallel load when
  `addr1[2] != addr2[2]`), `+1` cycle upper bound on scaled-index AGU loads
  (`[rB, rI, lsl #k]`), cross-basic-block in-flight hazard upper bounds, and up
  to 25% of dual-issued pairs for 64-bit fetch-line/port contention.

### Scope and Limitations

- Assumes zero-wait-state code/data memory (ITCM/DTCM or L1 cache hits on
  Cortex-M7; zero-wait Flash/ART accelerator on Cortex-M4F). External Flash
  wait states, bus contention, and cache misses are not modeled.
- Cross-basic-block pipeline stalls are modeled directly on single-block
  self-loops and bounded in `cycles_max` across general block boundaries, rather
  than tracked dynamically across arbitrary indirect control flow.
- Suitable for reproducible algorithmic comparisons, regression tracking, and
  first-order Cortex-M timing estimates with quantified uncertainty; final WCET
  closure for flight software must still be measured on target silicon.
