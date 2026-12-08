/*
 * Minimal bare-metal benchmark example exercising integer MAC, single-precision
 * FPU, double-precision FPU (hardware on M7-DP, softfloat on M4F/M7-SP), and
 * hardware sqrtf.
 */
#include <math.h>
#include <stdint.h>

#include "mcu_bench.h"

#define VEC_LEN 64u

static int32_t g_ia[VEC_LEN];
static int32_t g_ib[VEC_LEN];
static float g_fa[VEC_LEN];
static float g_fb[VEC_LEN];
static double g_da[VEC_LEN];
static double g_db[VEC_LEN];

__attribute__((noinline))
static int32_t dot_i32(const int32_t *a, const int32_t *b, uint32_t n) {
    int32_t acc = 0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc += a[i] * b[i];
    }
    return acc;
}

__attribute__((noinline))
static float dot_f32(const float *a, const float *b, uint32_t n) {
    float acc = 0.0f;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc += a[i] * b[i];
    }
    return acc;
}

__attribute__((noinline))
static double dot_f64(const double *a, const double *b, uint32_t n) {
    double acc = 0.0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc += a[i] * b[i];
    }
    return acc;
}

__attribute__((noinline))
static float sqrt_chain_f32(float x, uint32_t steps) {
    uint32_t i;
    for (i = 0u; i < steps; ++i) {
        x = sqrtf(x + 1.25f);
    }
    return x;
}

int main(void) {
    uint32_t i;
    volatile int32_t sink_i = 0;
    volatile float sink_f = 0.0f;
    volatile double sink_d = 0.0;

    for (i = 0u; i < VEC_LEN; ++i) {
        g_ia[i] = (int32_t)(i + 1u);
        g_ib[i] = (int32_t)(VEC_LEN - i);
        g_fa[i] = (float)(i + 1u) * 0.125f;
        g_fb[i] = (float)(VEC_LEN - i) * 0.25f;
        g_da[i] = (double)(i + 1u) * 0.125;
        g_db[i] = (double)(VEC_LEN - i) * 0.25;
    }

    MCU_BENCH_RUN("int32_dot_64", 100u, {
        sink_i += dot_i32(g_ia, g_ib, VEC_LEN);
    });

    MCU_BENCH_RUN("f32_dot_64", 100u, {
        sink_f += dot_f32(g_fa, g_fb, VEC_LEN);
    });

    MCU_BENCH_RUN("f64_dot_64", 100u, {
        sink_d += dot_f64(g_da, g_db, VEC_LEN);
    });

    MCU_BENCH_RUN("f32_sqrt_chain_16", 50u, {
        sink_f += sqrt_chain_f32(2.0f + (float)mcu_bench_i_ * 0.01f, 16u);
    });

    MCU_BENCH_DO_NOT_OPTIMIZE(sink_i);
    MCU_BENCH_DO_NOT_OPTIMIZE(sink_f);
    MCU_BENCH_DO_NOT_OPTIMIZE(sink_d);
    return 0;
}
