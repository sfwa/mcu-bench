/*
 * Copyright (c) 2026 SFWA Contributors
 * SPDX-License-Identifier: MIT
 *
 * Reusable bare-metal Cortex-M4F / Cortex-M7 startup and benchmark marker
 * runtime for QEMU mps2-an386 (Cortex-M4F) and mps2-an500 (Cortex-M7).
 *
 * Optional compile-time flags:
 *   -DMCU_BENCH_RDIMON          Call initialise_monitor_handles() and flush stdio
 *   -DMCU_BENCH_TRAP_DIV_ZERO   Enable SCB->CCR.DIV_0_TRP
 *   -DMCU_BENCH_TRAP_UNALIGNED  Enable SCB->CCR.UNALIGN_TRP (+ aligned mem helpers)
 */
#include <stddef.h>
#include <stdint.h>

#include "mcu_bench.h"

#ifdef MCU_BENCH_RDIMON
#include <stdio.h>
extern void initialise_monitor_handles(void);
#endif

extern uint32_t _estack;
extern uint32_t _sstack;
extern uint32_t _sidata;
extern uint32_t _sdata;
extern uint32_t _edata;
extern uint32_t _sbss;
extern uint32_t _ebss;

typedef void (*init_fn_t)(void);
extern const init_fn_t __preinit_array_start[];
extern const init_fn_t __preinit_array_end[];
extern const init_fn_t __init_array_start[];
extern const init_fn_t __init_array_end[];
extern int main(void);

#define SCB_CCR  (*(volatile uint32_t *)0xE000ED14u)
#define SCB_CFSR (*(volatile uint32_t *)0xE000ED28u)
#define SCB_HFSR (*(volatile uint32_t *)0xE000ED2Cu)
#define CPACR    (*(volatile uint32_t *)0xE000ED88u)

static uint32_t g_bench_label_idx = 0u;

__attribute__((weak)) void _init(void) {}
__attribute__((weak)) void _fini(void) {}

#ifdef MCU_BENCH_TRAP_UNALIGNED
__attribute__((optimize("no-tree-loop-distribute-patterns")))
void *memcpy(void *dst, const void *src, size_t n) {
    unsigned char *d = (unsigned char *)dst;
    const unsigned char *s = (const unsigned char *)src;
    size_t i;
    for (i = 0u; i < n; ++i) {
        d[i] = s[i];
    }
    return dst;
}

__attribute__((optimize("no-tree-loop-distribute-patterns")))
void *memmove(void *dst, const void *src, size_t n) {
    unsigned char *d = (unsigned char *)dst;
    const unsigned char *s = (const unsigned char *)src;
    size_t i;
    if (d < s) {
        for (i = 0u; i < n; ++i) {
            d[i] = s[i];
        }
    } else if (d > s) {
        for (i = n; i > 0u; --i) {
            d[i - 1u] = s[i - 1u];
        }
    }
    return dst;
}

__attribute__((optimize("no-tree-loop-distribute-patterns")))
void *memset(void *dst, int c, size_t n) {
    unsigned char *d = (unsigned char *)dst;
    const unsigned char v = (unsigned char)c;
    size_t i;
    for (i = 0u; i < n; ++i) {
        d[i] = v;
    }
    return dst;
}

__attribute__((optimize("no-tree-loop-distribute-patterns")))
int memcmp(const void *a, const void *b, size_t n) {
    const unsigned char *pa = (const unsigned char *)a;
    const unsigned char *pb = (const unsigned char *)b;
    size_t i;
    for (i = 0u; i < n; ++i) {
        if (pa[i] != pb[i]) {
            return (int)pa[i] - (int)pb[i];
        }
    }
    return 0;
}
#endif /* MCU_BENCH_TRAP_UNALIGNED */

static int semihost(int op, const void *arg) {
    register int r0 __asm__("r0") = op;
    register const void *r1 __asm__("r1") = arg;
    __asm__ volatile("bkpt 0xAB" : "+r"(r0) : "r"(r1) : "memory");
    return r0;
}

void mcu_bench_puts(const char *s) {
    if (s != NULL) {
        (void)semihost(0x04, s);
    }
}

static void sh_print_hex32(uint32_t v) {
    static const char hex[] = "0123456789abcdef";
    char buf[11];
    int i;
    buf[0] = '0';
    buf[1] = 'x';
    for (i = 0; i < 8; ++i) {
        buf[9 - i] = hex[v & 0xFu];
        v >>= 4u;
    }
    buf[10] = '\0';
    mcu_bench_puts(buf);
}

static void sh_print_u32(uint32_t v) {
    char buf[16];
    int i = 15;
    buf[i] = '\0';
    do {
        buf[--i] = (char)('0' + (v % 10u));
        v /= 10u;
    } while (v != 0u);
    mcu_bench_puts(&buf[i]);
}

static void sh_print_i32(int32_t v) {
    if (v < 0) {
        mcu_bench_puts("-");
        sh_print_u32((uint32_t)(-(v + 1)) + 1u);
    } else {
        sh_print_u32((uint32_t)v);
    }
}

static void sh_exit(int code) {
    uint32_t block[2];
    block[0] = 0x20026u; /* ADP_Stopped_ApplicationExit */
    block[1] = (uint32_t)code;
    (void)semihost(0x20, block); /* SYS_EXIT_EXTENDED */
    (void)semihost(0x18, (const void *)(uintptr_t)(code == 0 ? 0x20026u : 0x20023u));
    for (;;) {
    }
}

/*
 * Benchmark region markers. Kept noinline and used so --gc-sections retains
 * them and the TCG plugin hooks their exact entry PCs cleanly.
 */
__attribute__((noinline, used)) void mcu_bench_region_start(void) {
    __asm__ volatile("nop" ::: "memory");
}

__attribute__((noinline, used)) void mcu_bench_region_stop(void) {
    __asm__ volatile("nop" ::: "memory");
}

void mcu_bench_label(const char *name, uint32_t iters) {
    mcu_bench_puts("[MCU_BENCH_LABEL] region=");
    sh_print_u32(g_bench_label_idx++);
    mcu_bench_puts(" iters=");
    sh_print_u32(iters == 0u ? 1u : iters);
    mcu_bench_puts(" name=");
    mcu_bench_puts(name != NULL ? name : "unnamed");
    mcu_bench_puts("\n");
}

static void run_init_arrays(void) {
    const init_fn_t *fn;
    for (fn = __preinit_array_start; fn < __preinit_array_end; ++fn) {
        if (*fn != NULL) {
            (*fn)();
        }
    }
    for (fn = __init_array_start; fn < __init_array_end; ++fn) {
        if (*fn != NULL) {
            (*fn)();
        }
    }
}

__attribute__((noinline)) static void paint_stack(void) {
    uint32_t *cur = &_sstack;
    uint32_t *end = NULL;
    uint32_t pattern = 0xA5A5A5A5u;
    __asm__ volatile(
        "  mov %1, sp\n"
        "0:\n"
        "  cmp %0, %1\n"
        "  bhs 1f\n"
        "  str %2, [%0], #4\n"
        "  b 0b\n"
        "1:\n"
        : "+r"(cur), "=&r"(end)
        : "r"(pattern)
        : "cc", "memory");
}

__attribute__((noinline)) static uint32_t measure_stack_hwm(int *overflow_out) {
    const volatile uint32_t *p = &_sstack;
    const volatile uint32_t *const top = &_estack;
    while (p < top && *p == 0xA5A5A5A5u) {
        ++p;
    }
    if (overflow_out != NULL) {
        *overflow_out = (p == &_sstack) ? 1 : 0;
    }
    return (uint32_t)((uintptr_t)top - (uintptr_t)p);
}

uint32_t mcu_bench_stack_hwm(void) {
    return measure_stack_hwm(NULL);
}

void Fault_Handler(void) {
    mcu_bench_puts("\n[MCU_BENCH_FAULT] cfsr=");
    sh_print_hex32(SCB_CFSR);
    mcu_bench_puts(" hfsr=");
    sh_print_hex32(SCB_HFSR);
    mcu_bench_puts("\n");
    sh_exit(99);
}

void Default_Handler(void) {
    mcu_bench_puts("\n[MCU_BENCH_FAULT] unexpected_irq=1\n");
    sh_exit(98);
}

void Reset_Handler(void) {
    const volatile uint32_t *src;
    volatile uint32_t *dst;
    int rc;
    int overflow = 0;
    uint32_t hwm;

#ifdef MCU_BENCH_TRAP_UNALIGNED
    SCB_CCR |= (1u << 3u);
    __asm__ volatile("dsb\n isb");
#endif
#ifdef MCU_BENCH_TRAP_DIV_ZERO
    SCB_CCR |= (1u << 4u);
    __asm__ volatile("dsb\n isb");
#endif
#if defined(__ARM_FP)
    /* Enable full access to CP10 and CP11 (FPv4-SP / FPv5-SP / FPv5-DP). */
    CPACR |= (0xFu << 20u);
    __asm__ volatile("dsb\n isb");
#endif

    src = &_sidata;
    for (dst = &_sdata; dst < &_edata; ++dst) {
        *dst = *src++;
    }
    for (dst = &_sbss; dst < &_ebss; ++dst) {
        *dst = 0u;
    }

    paint_stack();

#ifdef MCU_BENCH_RDIMON
    initialise_monitor_handles();
#endif
    run_init_arrays();

    rc = main();

#ifdef MCU_BENCH_RDIMON
    (void)fflush(NULL);
#endif
    hwm = measure_stack_hwm(&overflow);
    if (overflow != 0) {
        mcu_bench_puts("\n[MCU_BENCH_FAULT] stack_overflow=1\n");
    }
    mcu_bench_puts("[MCU_BENCH_EXIT] exit=");
    sh_print_i32((int32_t)rc);
    mcu_bench_puts(" stack_hwm=");
    sh_print_u32(hwm);
    mcu_bench_puts("\n");
    sh_exit(overflow != 0 ? 97 : rc);
}

__attribute__((section(".vectors"), used)) void (*const vectors[16])(void) = {
    (void (*)(void))&_estack,
    Reset_Handler,
    Fault_Handler,
    Fault_Handler,
    Fault_Handler,
    Fault_Handler,
    Fault_Handler,
    0,
    0,
    0,
    0,
    Default_Handler,
    Default_Handler,
    0,
    Default_Handler,
    Default_Handler,
};
