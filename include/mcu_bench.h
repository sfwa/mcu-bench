/*
 * Copyright (c) 2026 SFWA Contributors
 * SPDX-License-Identifier: MIT
 *
 * Target-side benchmarking API for bare-metal Cortex-M4F / Cortex-M7 execution
 * under QEMU with the mcu-bench TCG cycle-counting plugin.
 */
#ifndef SFWA_MCU_BENCH_H
#define SFWA_MCU_BENCH_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifdef MCU_BENCH_HOST_STUB

static inline void mcu_bench_region_start(void) {}
static inline void mcu_bench_region_stop(void) {}
static inline void mcu_bench_label(const char *name, uint32_t iters) {
    (void)name;
    (void)iters;
}
static inline void mcu_bench_puts(const char *s) {
    (void)s;
}
static inline uint32_t mcu_bench_stack_hwm(void) {
    return 0u;
}

#else

/*
 * Exact instruction-boundary markers instrumented by libmcu_bench_cycles.so.
 * Implemented in target/startup_cortex_m.c with noinline + memory barrier.
 */
void mcu_bench_region_start(void);
void mcu_bench_region_stop(void);

/*
 * Emit a machine-readable region label over ARM semihosting so mcu-bench can
 * associate each plugin measurement with its benchmark name and iteration count.
 * Must be called immediately before mcu_bench_region_start().
 */
void mcu_bench_label(const char *name, uint32_t iters);

/* Write a NUL-terminated string to the QEMU semihosting console. */
void mcu_bench_puts(const char *s);

/* Return the stack high-water mark (bytes) observed so far via stack painting. */
uint32_t mcu_bench_stack_hwm(void);

#endif /* MCU_BENCH_HOST_STUB */

/* Prevent the compiler from optimizing away computed benchmark results. */
#if defined(__GNUC__) || defined(__clang__)
#define MCU_BENCH_DO_NOT_OPTIMIZE(val) \
    __asm__ volatile("" : : "g"(val) : "memory")
#define MCU_BENCH_CLOBBER_MEMORY() \
    __asm__ volatile("" : : : "memory")
#else
#define MCU_BENCH_DO_NOT_OPTIMIZE(val) ((void)(val))
#define MCU_BENCH_CLOBBER_MEMORY()     ((void)0)
#endif

/* Begin and end a named benchmark region. */
#define MCU_BENCH_BEGIN(name, iters)            \
    do {                                        \
        mcu_bench_label((name), (uint32_t)(iters)); \
        mcu_bench_region_start();               \
    } while (0)

#define MCU_BENCH_END()                         \
    do {                                        \
        mcu_bench_region_stop();                \
    } while (0)

/* Execute `body` for `iters` iterations inside a named measurement region. */
#define MCU_BENCH_RUN(name, iters, body)                    \
    do {                                                    \
        const uint32_t mcu_bench_iters_ = (uint32_t)(iters);\
        uint32_t mcu_bench_i_;                              \
        mcu_bench_label((name), mcu_bench_iters_);          \
        mcu_bench_region_start();                           \
        for (mcu_bench_i_ = 0u; mcu_bench_i_ < mcu_bench_iters_; ++mcu_bench_i_) { \
            body;                                           \
        }                                                   \
        mcu_bench_region_stop();                            \
    } while (0)

#ifdef __cplusplus
}
#endif

#endif /* SFWA_MCU_BENCH_H */
