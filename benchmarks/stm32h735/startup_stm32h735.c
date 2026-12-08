/*
 * Copyright (c) 2026 SFWA Contributors
 * SPDX-License-Identifier: MIT
 *
 * Self-contained bare-metal STM32H735G-DK hardware validation runtime for
 * sfwa/mcu-bench. Implements the exact mcu_bench.h target API using the
 * Cortex-M7 hardware DWT->CYCCNT cycle counter with interrupts disabled
 * (zero-jitter deterministic measurement) and exports structured results
 * in a non-cacheable DTCM mailbox read over SWD after hitting bkpt #0.
 *
 * Build-time configuration macros:
 *   STM32H735_CLOCK_550MHZ   (default 1) 1 = 550 MHz PLL1 (25 MHz HSE, VOS0, SMPS)
 *                                        0 = 64 MHz HSI reset clock
 *   STM32H735_ENABLE_CACHES  (default 0) 1 = invalidate & enable 32 KB L1 I/D-Cache
 *                                        0 = caches disabled (pure ITCM/DTCM mode)
 *   STM32H735_FLUSH_BTAC     (default 1) 1 = execute BPIALL before each region
 */
#include <stddef.h>
#include <stdint.h>

#include "mcu_bench.h"

#ifndef STM32H735_CLOCK_550MHZ
#define STM32H735_CLOCK_550MHZ 1
#endif

#ifndef STM32H735_ENABLE_CACHES
#define STM32H735_ENABLE_CACHES 0
#endif

#ifndef STM32H735_FLUSH_BTAC
#define STM32H735_FLUSH_BTAC 1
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
extern void (*const vectors[16])(void);
extern int main(void);

__attribute__((weak)) void _init(void) {}
__attribute__((weak)) void _fini(void) {}

/* ---- Cortex-M7 Core / SCB / Cache / DWT Registers ---- */
#define SCB_CPUID       (*(volatile uint32_t *)0xE000ED00u)
#define SCB_VTOR        (*(volatile uint32_t *)0xE000ED08u)
#define SCB_CCR         (*(volatile uint32_t *)0xE000ED14u)
#define SCB_CFSR        (*(volatile uint32_t *)0xE000ED28u)
#define SCB_HFSR        (*(volatile uint32_t *)0xE000ED2Cu)
#define SCB_CLIDR       (*(volatile uint32_t *)0xE000ED78u)
#define SCB_CCSIDR      (*(volatile uint32_t *)0xE000ED80u)
#define SCB_CSSELR      (*(volatile uint32_t *)0xE000ED84u)
#define SCB_CPACR       (*(volatile uint32_t *)0xE000ED88u)
#define SCB_ICIALLU     (*(volatile uint32_t *)0xE000EF50u)
#define SCB_DCISW       (*(volatile uint32_t *)0xE000EF60u)
#define SCB_DCCSW       (*(volatile uint32_t *)0xE000EF6Cu)
#define SCB_BPIALL      (*(volatile uint32_t *)0xE000EF78u)
#define SCB_ITCMCR      (*(volatile uint32_t *)0xE000EF90u)
#define SCB_DTCMCR      (*(volatile uint32_t *)0xE000EF94u)

#define COREDEBUG_DEMCR (*(volatile uint32_t *)0xE000EDFCu)
#define DWT_CTRL        (*(volatile uint32_t *)0xE0001000u)
#define DWT_CYCCNT      (*(volatile uint32_t *)0xE0001004u)
#define DWT_LAR         (*(volatile uint32_t *)0xE0001FB0u)

/* ---- STM32H735 DBGMCU / FLASH / RCC / PWR Registers (RM0468) ---- */
#define DBGMCU_IDCODE   (*(volatile uint32_t *)0x5C001000u)
#define FLASH_ACR       (*(volatile uint32_t *)0x52002000u)

#define RCC_BASE_ADDR   0x58024400u
#define RCC_CR          (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x00u))
#define RCC_CFGR        (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x10u))
#define RCC_D1CFGR      (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x18u))
#define RCC_D2CFGR      (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x1Cu))
#define RCC_D3CFGR      (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x20u))
#define RCC_PLLCKSELR   (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x28u))
#define RCC_PLLCFGR     (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x2Cu))
#define RCC_PLL1DIVR    (*(volatile uint32_t *)(RCC_BASE_ADDR + 0x30u))

#define PWR_BASE_ADDR   0x58024800u
#define PWR_CSR1        (*(volatile uint32_t *)(PWR_BASE_ADDR + 0x04u))
#define PWR_CR3         (*(volatile uint32_t *)(PWR_BASE_ADDR + 0x0Cu))
#define PWR_D3CR        (*(volatile uint32_t *)(PWR_BASE_ADDR + 0x18u))

/* ---- Shared SWD results mailbox in non-cacheable DTCM (0x20000000) ---- */
#define H735_MAX_REGIONS 64u
#define H735_LOG_CAP     4096u
#define H735_MAGIC_DONE  0x4837354Du /* "H735" */
#define H735_MAGIC_FAULT 0xDEADFA11u

typedef struct {
    char name[32];
    uint32_t iters;
    uint32_t raw_cycles;
    uint32_t cycles;
    uint32_t reserved;
} h735_region_t;

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t cpuid;
    uint32_t dbgmcu_idcode;
    uint32_t itcmcr;
    uint32_t dtcmcr;
    uint32_t ccr;
    uint32_t rcc_cfgr;
    uint32_t rcc_pll1divr;
    uint32_t pwr_d3cr;
    uint32_t pwr_cr3;
    uint32_t cpu_hz;
    uint32_t caches_enabled;
    uint32_t flush_btac;
    uint32_t dwt_overhead;
    int32_t exit_code;
    uint32_t stack_hwm;
    uint32_t fault_cfsr;
    uint32_t fault_hfsr;
    uint32_t n_regions;
    h735_region_t regions[H735_MAX_REGIONS];
    uint32_t log_len;
    uint32_t log_overflow;
    char log_buf[H735_LOG_CAP];
} h735_results_t;

/*
 * Host-writable boot control word in DTCM (written by SWD runner before resume).
 *   0 or 0x55000000 => configure 550 MHz PLL1 (default when STM32H735_CLOCK_550MHZ=1)
 *   0x00640000      => stay on reset 64 MHz HSI (same binary / identical ITCM layout)
 */
#define H735_BOOT_CLK_64MHZ 0x00640000u

typedef struct {
    uint32_t boot_clk_mode;
    uint32_t reserved;
} h735_boot_cfg_t;

__attribute__((section(".results"), used))
volatile h735_results_t g_h735_results;

__attribute__((section(".results"), used))
volatile h735_boot_cfg_t g_h735_boot_cfg;

static uint32_t g_cur_region_idx = 0u;
static uint32_t g_cur_active = 0u;
static uint32_t g_cur_start_cyc = 0u;
static uint32_t g_dwt_overhead = 0u;
static uint32_t g_calibrating = 0u;
static uint32_t g_cal_delta = 0u;

static inline void dsb_isb(void) {
    __asm__ volatile("dsb\n isb" ::: "memory");
}

static int wait_mask(volatile uint32_t *reg, uint32_t mask, uint32_t val) {
    uint32_t limit = 10000000u;
    while ((*reg & mask) != val) {
        if (limit-- == 0u) {
            return 0;
        }
    }
    return 1;
}

static void fail_halt(uint32_t code) {
    g_h735_results.exit_code = (int32_t)code;
    g_h735_results.fault_cfsr = SCB_CFSR;
    g_h735_results.fault_hfsr = SCB_HFSR;
    g_h735_results.magic = H735_MAGIC_FAULT;
    dsb_isb();
    __asm__ volatile("bkpt #0");
    for (;;) {}
}

#if STM32H735_CLOCK_550MHZ
static void clock_init_550mhz(void) {
    /* STM32H735G-DK default solder-bridge supply is Direct SMPS (PWR_CR3_SMPSEN = bit 2). */
    PWR_CR3 = (PWR_CR3 & ~0x3Fu) | (1u << 2u);
    if (!wait_mask(&PWR_CSR1, (1u << 13u), (1u << 13u))) {
        fail_halt(101u);
    }

    /* STM32H72x/H73x VOS0: PWR_D3CR.VOS[15:14] = 0b00, wait for VOSRDY (bit 13). */
    PWR_D3CR &= ~(3u << 14u);
    if (!wait_mask(&PWR_D3CR, (1u << 13u), (1u << 13u))) {
        fail_halt(102u);
    }

    /* Enable 25 MHz HSE crystal (HSEON = bit 16, wait HSERDY = bit 17). */
    RCC_CR |= (1u << 16u);
    if (!wait_mask(&RCC_CR, (1u << 17u), (1u << 17u))) {
        fail_halt(103u);
    }

    /* Ensure PLL1 is off before reconfiguring. */
    RCC_CR &= ~(1u << 24u);
    if (!wait_mask(&RCC_CR, (1u << 25u), 0u)) {
        fail_halt(104u);
    }

    /* PLL1: HSE (25 MHz) / M=5 = 5 MHz ref (RGE=2: 4..8 MHz, wide VCO).
     * VCO = 5 MHz * N=110 = 550 MHz; P=1 -> 550 MHz SYSCLK, Q=4 -> 137.5 MHz, R=2 -> 275 MHz. */
    RCC_PLLCKSELR = (RCC_PLLCKSELR & ~(3u | (0x3Fu << 4u))) | 2u | (5u << 4u);
    RCC_PLLCFGR = (RCC_PLLCFGR & ~((3u << 2u) | (1u << 1u) | (1u << 0u)))
                | (2u << 2u)    /* PLL1RGE = 2 (4..8 MHz) */
                | (1u << 16u)   /* DIVP1EN */
                | (1u << 17u)   /* DIVQ1EN */
                | (1u << 18u);  /* DIVR1EN */
    RCC_PLL1DIVR = ((110u - 1u) << 0u)
                 | ((1u - 1u) << 9u)
                 | ((4u - 1u) << 16u)
                 | ((2u - 1u) << 24u);

    RCC_CR |= (1u << 24u); /* PLL1ON */
    if (!wait_mask(&RCC_CR, (1u << 25u), (1u << 25u))) {
        fail_halt(105u);
    }

    /* 3 Flash wait states + WRHIGHFREQ=3 for 275 MHz AXI/Flash interface @ VOS0. */
    FLASH_ACR = (3u << 0u) | (3u << 4u);
    if ((FLASH_ACR & 0xFu) != 3u) {
        fail_halt(106u);
    }

    /* Bus dividers: D1CPRE=1 (550 MHz), HPRE=/2 (275 MHz), all APB=/2 (137.5 MHz). */
    RCC_D1CFGR = (0x8u << 0u) | (0x4u << 4u); /* HPRE=DIV2, D1PPRE=DIV2 */
    RCC_D2CFGR = (0x4u << 4u) | (0x4u << 8u); /* D2PPRE1=DIV2, D2PPRE2=DIV2 */
    RCC_D3CFGR = (0x4u << 4u);                /* D3PPRE=DIV2 */

    /* Switch SYSCLK to PLL1 (SW = 3, wait SWS[5:3] = 3). */
    RCC_CFGR = (RCC_CFGR & ~7u) | 3u;
    if (!wait_mask(&RCC_CFGR, (7u << 3u), (3u << 3u))) {
        fail_halt(107u);
    }
    dsb_isb();
}
#endif

#if STM32H735_ENABLE_CACHES
static void enable_icache_dcache(void) {
    uint32_t ccsidr, sets, ways, s, w;

    /* Invalidate & enable L1 I-Cache */
    dsb_isb();
    SCB_ICIALLU = 0u;
    dsb_isb();
    SCB_CCR |= (1u << 17u);
    dsb_isb();

    /* Select L1 data cache (level 0, data = 0) and invalidate all sets/ways */
    SCB_CSSELR = 0u;
    dsb_isb();
    ccsidr = SCB_CCSIDR;
    sets = ((ccsidr >> 13u) & 0x7FFFu);
    ways = ((ccsidr >> 3u) & 0x3FFu);
    for (s = 0u; s <= sets; ++s) {
        for (w = 0u; w <= ways; ++w) {
            SCB_DCISW = (w << 30u) | (s << 5u);
        }
    }
    dsb_isb();
    SCB_CCR |= (1u << 16u);
    dsb_isb();
}

static void clean_dcache(void) {
    uint32_t ccsidr, sets, ways, s, w;
    SCB_CSSELR = 0u;
    dsb_isb();
    ccsidr = SCB_CCSIDR;
    sets = ((ccsidr >> 13u) & 0x7FFFu);
    ways = ((ccsidr >> 3u) & 0x3FFu);
    for (s = 0u; s <= sets; ++s) {
        for (w = 0u; w <= ways; ++w) {
            SCB_DCCSW = (w << 30u) | (s << 5u);
        }
    }
    dsb_isb();
}
#endif

static void dwt_init(void) {
    COREDEBUG_DEMCR |= (1u << 24u); /* TRCENA */
    DWT_LAR = 0xC5ACCE55u;          /* Unlock DWT on Cortex-M7 */
    if ((DWT_CTRL & (1u << 25u)) != 0u) {
        fail_halt(108u); /* NOCYCCNT */
    }
    DWT_CYCCNT = 0u;
    DWT_CTRL |= 1u; /* CYCCNTENA */
    dsb_isb();
}

/* ---- mcu_bench.h target API implementation ---- */

void mcu_bench_puts(const char *s) {
    if (s == NULL) {
        return;
    }
    while (*s != '\0') {
        uint32_t pos = g_h735_results.log_len;
        if (pos + 1u < H735_LOG_CAP) {
            g_h735_results.log_buf[pos] = *s;
            g_h735_results.log_buf[pos + 1u] = '\0';
            g_h735_results.log_len = pos + 1u;
        } else {
            g_h735_results.log_overflow = 1u;
        }
        ++s;
    }
}

void mcu_bench_label(const char *name, uint32_t iters) {
    uint32_t idx = g_h735_results.n_regions;
    if (idx >= H735_MAX_REGIONS) {
        return;
    }
    g_cur_region_idx = idx;
    g_h735_results.n_regions = idx + 1u;
    {
        uint32_t i = 0u;
        const char *src = (name != NULL) ? name : "unnamed";
        while (src[i] != '\0' && i + 1u < sizeof(g_h735_results.regions[idx].name)) {
            g_h735_results.regions[idx].name[i] = src[i];
            ++i;
        }
        g_h735_results.regions[idx].name[i] = '\0';
    }
    g_h735_results.regions[idx].iters = (iters == 0u) ? 1u : iters;
    g_h735_results.regions[idx].raw_cycles = 0u;
    g_h735_results.regions[idx].cycles = 0u;
}

__attribute__((noinline, used))
void mcu_bench_region_start(void) {
#if STM32H735_FLUSH_BTAC
    SCB_BPIALL = 0u;
#endif
    g_cur_active = 1u;
    dsb_isb();
    g_cur_start_cyc = DWT_CYCCNT;
}

__attribute__((noinline, used))
void mcu_bench_region_stop(void) {
    uint32_t end_cyc;
    dsb_isb();
    end_cyc = DWT_CYCCNT;
    if (g_cur_active != 0u) {
        uint32_t raw = end_cyc - g_cur_start_cyc;
        if (g_calibrating != 0u) {
            g_cal_delta = raw;
        } else if (g_cur_region_idx < H735_MAX_REGIONS) {
            uint32_t adj = (raw >= g_dwt_overhead) ? (raw - g_dwt_overhead + 1u) : 1u;
            g_h735_results.regions[g_cur_region_idx].raw_cycles = raw;
            g_h735_results.regions[g_cur_region_idx].cycles = adj;
        }
        g_cur_active = 0u;
    }
}

__attribute__((noinline))
static void calibrate_dwt_overhead(void) {
    uint32_t i;
    g_calibrating = 1u;
    for (i = 0u; i < 4u; ++i) {
        mcu_bench_region_start();
        mcu_bench_region_stop();
    }
    g_calibrating = 0u;
    g_dwt_overhead = g_cal_delta;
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

__attribute__((noinline))
static void paint_stack(void) {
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

__attribute__((noinline))
static uint32_t measure_stack_hwm(int *overflow_out) {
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
    fail_halt(99u);
}

void Default_Handler(void) {
    fail_halt(98u);
}

void Reset_Handler(void) {
    const volatile uint32_t *src;
    volatile uint32_t *dst;
    volatile uint32_t *res_p;
    uint32_t n_words;
    int rc;
    int overflow = 0;
    uint32_t hwm;

    /* Disable all maskable interrupts so DWT cycle counts have zero IRQ jitter. */
    __asm__ volatile("cpsid i" ::: "memory");

    /* Point VTOR to our vector table (ITCM 0x00000000 or AXI SRAM 0x24000000). */
    SCB_VTOR = (uint32_t)(uintptr_t)vectors;
    /* Enable FPv5-D16 full access (CP10 & CP11). */
    SCB_CPACR |= (0xFu << 20u);
    dsb_isb();

    /* Save host-written boot clock selector before zeroing the results mailbox. */
    uint32_t boot_clk_mode = g_h735_boot_cfg.boot_clk_mode;
    uint32_t use_550mhz = (boot_clk_mode == H735_BOOT_CLK_64MHZ) ? 0u : (uint32_t)STM32H735_CLOCK_550MHZ;

    /* Zero DTCM results mailbox first. */
    res_p = (volatile uint32_t *)&g_h735_results;
    n_words = (uint32_t)(sizeof(g_h735_results) / sizeof(uint32_t));
    while (n_words-- > 0u) {
        *res_p++ = 0u;
    }

    /* Copy .data if LMA != VMA and zero .bss. */
    if (&_sidata != &_sdata) {
        src = &_sidata;
        for (dst = &_sdata; dst < &_edata; ++dst) {
            *dst = *src++;
        }
    }
    for (dst = &_sbss; dst < &_ebss; ++dst) {
        *dst = 0u;
    }

#if STM32H735_CLOCK_550MHZ
    if (use_550mhz != 0u) {
        clock_init_550mhz();
    }
#endif

#if STM32H735_ENABLE_CACHES
    enable_icache_dcache();
#endif

    dwt_init();
    paint_stack();
    run_init_arrays();

    calibrate_dwt_overhead();

    g_h735_results.version = 1u;
    g_h735_results.cpuid = SCB_CPUID;
    g_h735_results.dbgmcu_idcode = DBGMCU_IDCODE;
    g_h735_results.itcmcr = SCB_ITCMCR;
    g_h735_results.dtcmcr = SCB_DTCMCR;
    g_h735_results.ccr = SCB_CCR;
    g_h735_results.rcc_cfgr = RCC_CFGR;
    g_h735_results.rcc_pll1divr = RCC_PLL1DIVR;
    g_h735_results.pwr_d3cr = PWR_D3CR;
    g_h735_results.pwr_cr3 = PWR_CR3;
    g_h735_results.cpu_hz = (use_550mhz != 0u) ? 550000000u : 64000000u;
    g_h735_results.caches_enabled = (uint32_t)STM32H735_ENABLE_CACHES;
    g_h735_results.flush_btac = (uint32_t)STM32H735_FLUSH_BTAC;
    g_h735_results.dwt_overhead = g_dwt_overhead;

    rc = main();

    hwm = measure_stack_hwm(&overflow);
    g_h735_results.exit_code = overflow ? 97 : rc;
    g_h735_results.stack_hwm = hwm;

#if STM32H735_ENABLE_CACHES
    clean_dcache();
#endif

    g_h735_results.magic = H735_MAGIC_DONE;
    dsb_isb();
    __asm__ volatile("bkpt #0");
    for (;;) {}
}

__attribute__((section(".vectors"), used))
void (*const vectors[16])(void) = {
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
