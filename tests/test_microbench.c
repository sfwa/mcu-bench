/*
 * Bare-metal microbenchmark verification suite exercising specific Cortex-M4F
 * and Cortex-M7 pipeline characteristics (dual-issue ALU, single load
 * pipelining, hardware FPU SP/DP, VDIV/VSQRT, and loop branch prediction).
 */
#include <stdint.h>

#include "mcu_bench.h"

static uint32_t g_buf[32];

__attribute__((noinline))
static uint32_t indep_alu_block(uint32_t a, uint32_t b) {
    /* 16 independent integer ALU ops (8 dual-issue pairs on Cortex-M7) */
    uint32_t c = a + 3u;
    uint32_t d = b + 5u;
    __asm__ volatile(
        "eor %0, %0, #0x11\n"
        "eor %1, %1, #0x22\n"
        "add %0, %0, #1\n"
        "add %1, %1, #2\n"
        "eor %2, %2, #0x33\n"
        "eor %3, %3, #0x44\n"
        "add %2, %2, #3\n"
        "add %3, %3, #4\n"
        "eor %0, %0, #0x55\n"
        "eor %1, %1, #0x66\n"
        "add %0, %0, #5\n"
        "add %1, %1, #6\n"
        "eor %2, %2, #0x77\n"
        "eor %3, %3, #0x88\n"
        "add %2, %2, #7\n"
        "add %3, %3, #8\n"
        : "+r"(a), "+r"(b), "+r"(c), "+r"(d)
        :
        : "cc"
    );
    return a ^ b ^ c ^ d;
}

__attribute__((noinline))
static uint32_t back_to_back_loads(const uint32_t *p) {
    uint32_t r0, r1, r2, r3, r4, r5, r6, r7;
    __asm__ volatile(
        "ldr %0, [%8, #0]\n"
        "ldr %1, [%8, #4]\n"
        "ldr %2, [%8, #8]\n"
        "ldr %3, [%8, #12]\n"
        "ldr %4, [%8, #16]\n"
        "ldr %5, [%8, #20]\n"
        "ldr %6, [%8, #24]\n"
        "ldr %7, [%8, #28]\n"
        : "=&r"(r0), "=&r"(r1), "=&r"(r2), "=&r"(r3),
          "=&r"(r4), "=&r"(r5), "=&r"(r6), "=&r"(r7)
        : "r"(p)
        : "memory"
    );
    return r0 + r1 + r2 + r3 + r4 + r5 + r6 + r7;
}

__attribute__((noinline))
static float sp_div_sqrt(float x, float y) {
    float q, s;
    __asm__ volatile(
        "vdiv.f32 %0, %2, %3\n"
        "vsqrt.f32 %1, %0\n"
        : "=&t"(q), "=&t"(s)
        : "t"(x), "t"(y)
    );
    return q + s;
}

__attribute__((noinline))
static uint32_t tight_branch_loop(uint32_t n) {
    uint32_t acc = 1u;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc = (acc * 33u) ^ i;
    }
    return acc;
}

int main(void) {
    uint32_t i;
    volatile uint32_t sink_u = 0u;
    volatile float sink_f = 0.0f;

    for (i = 0u; i < 32u; ++i) {
        g_buf[i] = i * 7u + 1u;
    }

    MCU_BENCH_RUN("indep_alu_16", 200u, {
        sink_u ^= indep_alu_block(mcu_bench_i_, mcu_bench_i_ + 17u);
    });

    MCU_BENCH_RUN("b2b_ldr_8", 200u, {
        sink_u += back_to_back_loads(g_buf);
    });

    MCU_BENCH_RUN("sp_vdiv_vsqrt", 100u, {
        sink_f += sp_div_sqrt(10.0f + (float)mcu_bench_i_, 3.0f);
    });

    MCU_BENCH_RUN("tight_loop_200", 1u, {
        sink_u ^= tight_branch_loop(200u);
    });

    MCU_BENCH_DO_NOT_OPTIMIZE(sink_u);
    MCU_BENCH_DO_NOT_OPTIMIZE(sink_f);
    return 0;
}
