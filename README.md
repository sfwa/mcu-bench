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
- `plugin/mcu_bench_cycles.c`: self-contained QEMU TCG v1 plugin (no distro
  `qemu-plugin.h` package required) supporting both Cortex-M4F and Cortex-M7
  binary cycle tables.
- `python/mcu_bench/`: cycle table builder, target profiles, QEMU runner, and
  `mcu-bench` CLI (table, Markdown, JSON, and CSV output).
- `cmake/McuBench.cmake` and `cmake/toolchains/`: drop-in CMake integration for
  downstream SFWA repositories.

## Target Profiles

| Profile | QEMU Machine / CPU | FPU Flags | Cycle Model | Default Clock |
| :--- | :--- | :--- | :--- | ---: |
| `cortex-m4f` | `mps2-an386` / `cortex-m4` | `-mfpu=fpv4-sp-d16 -mfloat-abi=hard` | `cortex-m4f` | 168 MHz |
| `cortex-m7-dp` | `mps2-an500` / `cortex-m7` | `-mfpu=fpv5-d16 -mfloat-abi=hard` | `cortex-m7` | 480 MHz |
| `cortex-m7-sp` | `mps2-an500` / `cortex-m7` | `-mfpu=fpv5-sp-d16 -mfloat-abi=hard` | `cortex-m7` | 216 MHz |

## Quick Start

Inside `ghcr.io/sfwa/qa-toolchain` (or any host with `arm-none-eabi-gcc`,
`qemu-system-arm`, a host C compiler, and Python 3.10+):

```sh
pip install --no-build-isolation --no-deps -e .

# Compile and run the example benchmark on Cortex-M4F and Cortex-M7-DP
mcu-bench bench --profile cortex-m4f examples/dot_product.c
mcu-bench bench --profile cortex-m7-dp examples/dot_product.c

# Run a prebuilt bare-metal ELF and export Markdown + JSON
mcu-bench run --profile cortex-m7-dp --mhz 480 --md bench.md --json bench.json path/to/bench.elf
```

Running inside Docker from a host without local cross-compilers:

```sh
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
| Integer `sdiv`, `udiv` | 7 | Midpoint of TRM 2–12 cycle range |
| Single `ldr`, `str`, `ldrb`, `strb`, `ldrh`, `strh` | 2 | Back-to-back single loads/stores pipeline to 1 cycle (TRM §3.3.1) |
| `ldrd`, `strd` | 3 | — |
| `ldm`, `stm`, `push`, `pop` | 1 + N | +2 cycles if `pop`/`ldm` loads `pc` |
| Unconditional branch (`b`, `bl`, `bx`, `blx`, `tbb`, `tbh`) | 2 | Zero-wait-state `1 + P` (`P = 1`) |
| Conditional branch (`b<cc>`, `cbz`, `cbnz`) | 1 / 2 | +1 cycle dynamically when branch is taken |
| FP SP ALU (`vadd`, `vsub`, `vmul`, `vabs`, `vneg`, `vcmp`, `vcvt`, 32-bit `vmov`) | 1 | — |
| FP SP MAC/FMA (`vmla`, `vmls`, `vfma`, `vfms`, …) | 3 | — |
| FP SP `vdiv.f32`, `vsqrt.f32` | 14 | — |
| `vldr` / `vstr` (S-reg / D-reg) | 2 / 3 | — |
| `vldm`, `vstm`, `vpush`, `vpop` | 1 + N_words | Each `d` register = 2 words |
| `double` arithmetic | softfloat | Executed as real `__aeabi_d*` Thumb-2 instructions |

### Cortex-M7 (`cortex-m7`)

Arm does not publish a full cycle-count table in the Cortex-M7 TRM (DDI 0489F).
Weights are derived from Arm's LLVM Cortex-M7 scheduling model
(`ARMScheduleM7.td`, D91355), GCC's `cortex-m7.md`, and empirical STM32H730
SysTick hardware measurements (`quinapalus.com/cm7cycles.html`):

| Instruction Class | Throughput | Latency | Notes |
| :--- | ---: | ---: | :--- |
| Integer ALU / logic / shift | 1 | 1 | Dual-issues with ALU (≤1 shift), MUL, single LDR/STR, or SP FP |
| Integer `mul`, `mla`, `umull`, `umlal` | 1 | 2 | 1-cycle accumulator forwarding on `mla`/`umlal` |
| Integer `sdiv`, `udiv` | 7 | 7 | Single-issue |
| Single `ldr`, `str` (DTCM / L1 hit) | 1 | 1 | Next-cycle forwarding; dual-issues with ALU, MUL, or SP FP ALU |
| `ldrd`, `strd` | 1 | 2 / 1 | Single-issue on 64-bit bus |
| `ldm`, `stm`, `push`, `pop`, `vldm`, `vstm`, `vpush`, `vpop` | ceil(N_words / 2) | — | 64-bit bus (2 words/cycle); +1 if `pc` loaded |
| Unconditional `b`, `bl` / indirect `bx`, `blx` | 1 / 2 | — | Single-issue |
| Conditional `b<cc>`, `cbz`, `cbnz` | 1 (+4 misp) | — | 64-entry 2-bit saturating BTAC modeled dynamically in plugin |
| SP `vadd`, `vsub`, `vmul`, `vcvt`, `vcmp`, `vabs`, `vneg` | 1 | 3 | Dual-issues with int ALU/LDR/STR and SP `vldr`/`vstr` |
| SP `vfma`, `vmla` | 3 | 5 / 6 | Accumulator chain = 3 cycles; single-issue |
| SP `vdiv.f32` / `vsqrt.f32` | 16 / 14 | 18 / 16 | Single-issue |
| SP `vldr` / `vstr` (S-reg) | 1 | 1 | Dual-issues with int ALU or SP FP ALU |
| DP `vadd`, `vsub`, `vcvt`, `vcmp` (`.f64`) | 2 | 4 | Single-issue |
| DP `vmul.f64` | 5 | 7 | Single-issue |
| DP `vfma.f64` / `vmla.f64` | 10 / 11 | 10 / 11 | Single-issue |
| DP `vdiv.f64` / `vsqrt.f64` | 30 / 28 | 32 / 30 | Single-issue |
| DP `vldr` / `vstr` (D-reg) | 1 | 2 / 1 | Single-issue on 64-bit bus |

Intra-block RAW pipeline stalls and 2-wide superscalar dual-issue eligibility
(including `s`/`d` FP register aliasing and APSR flag hazards) are computed per
basic block during binary table generation, and paired dynamically per
translation block in the TCG plugin.

### Scope and Limitations

- Assumes zero-wait-state code/data memory (ITCM/DTCM or L1 cache hits on
  Cortex-M7; zero-wait Flash/ART accelerator on Cortex-M4F). External Flash
  wait states, bus contention, and cache misses are not modeled.
- Cross-basic-block pipeline stalls (e.g., an FP instruction at the end of one
  block consumed by the first instruction of the target block) are not tracked
  across TB boundaries.
- Suitable for reproducible algorithmic comparisons, regression tracking, and
  first-order Cortex-M timing estimates; final WCET closure for flight software
  must still be measured on target silicon.
