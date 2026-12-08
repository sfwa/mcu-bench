/*
 * Copyright (c) 2026 SFWA Contributors
 * SPDX-License-Identifier: MIT
 *
 * Comprehensive 30-workload cycle-accuracy validation suite for sfwa/mcu-bench.
 *
 * Covers five workload categories:
 *   1. Integer arithmetic, MAC, 64-bit DSP, matrix multiply, and division (7)
 *   2. Single-precision floating-point (FPv5-SP) DSP, linear algebra, div/sqrt (7)
 *   3. Double-precision floating-point (FPv5-DP) linear algebra, complex, div/sqrt (5)
 *   4. Bitwise, shift, rotate, CRC-32, bitfield, and ARX crypto (5)
 *   5. Branching: predictable loops, alternating/random branches, search, sort, FSM (6)
 *
 * Pure standard C99 + mcu_bench.h — compiles identically for QEMU (mcu-bench)
 * and bare-metal STM32H735 hardware validation via the same object file.
 */
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "mcu_bench.h"

/* -------------------------------------------------------------------------- */
/* Helpers (checksum reporting outside timed regions)                         */
/* -------------------------------------------------------------------------- */

static uint32_t f32_bits(float x) {
    uint32_t u = 0u;
    memcpy(&u, &x, sizeof(u));
    return u;
}

static uint32_t f64_fold_bits(double x) {
    uint64_t u = 0u;
    memcpy(&u, &x, sizeof(u));
    return (uint32_t)(u ^ (u >> 32u));
}

static uint32_t fnv_mix(uint32_t h, uint32_t v) {
    h ^= v;
    h *= 16777619u;
    return h;
}

static void emit_checksum(const char *name, uint32_t checksum) {
    static const char hex[] = "0123456789abcdef";
    char hbuf[11];
    int i;
    hbuf[0] = '0';
    hbuf[1] = 'x';
    for (i = 0; i < 8; ++i) {
        hbuf[9 - i] = hex[checksum & 0xFu];
        checksum >>= 4u;
    }
    hbuf[10] = '\0';
    mcu_bench_puts("[MCU_BENCH_CHECKSUM] name=");
    mcu_bench_puts(name);
    mcu_bench_puts(" crc=");
    mcu_bench_puts(hbuf);
    mcu_bench_puts("\n");
}

static uint32_t prng_next(uint32_t *state) {
    uint32_t x = *state;
    x ^= x << 13u;
    x ^= x >> 17u;
    x ^= x << 5u;
    *state = x;
    return x;
}

/* -------------------------------------------------------------------------- */
/* Shared deterministic datasets (initialized once in main before timing)     */
/* -------------------------------------------------------------------------- */

static uint32_t g_u32_a[64];
static uint32_t g_u32_b[64];
static int32_t g_i32_a[64];
static int32_t g_i32_b[64];
static int32_t g_fir_in[64];
static int32_t g_fir_taps[32];
static int32_t g_fir_out[32];
static int32_t g_mat4_a[16];
static int32_t g_mat4_b[16];
static int32_t g_mat4_c[16];
static int32_t g_sdiv_num[64];
static int32_t g_sdiv_den[64];
static uint32_t g_udiv_num[64];
static uint32_t g_udiv_den[64];

static float g_f32_a[64];
static float g_f32_b[64];
static float g_f32_mat8[64];
static float g_f32_vec8[8];
static float g_f32_out8[8];
static float g_f32_biquad_in[64];
static float g_f32_biquad_out[64];
static float g_f32_poly_x[32];
static float g_f32_vec3[16 * 3];
static int32_t g_cvt_in[64];
static int32_t g_cvt_out[64];

static double g_f64_a[64];
static double g_f64_b[64];
static double g_f64_mat6[36];
static double g_f64_vec6[6];
static double g_f64_out6[6];
static double g_f64_poly_x[16];
static double g_f64_cx_ar[32];
static double g_f64_cx_ai[32];
static double g_f64_cx_br[32];
static double g_f64_cx_bi[32];
static double g_f64_vec3[16 * 3];

static uint8_t g_bytes_128[128];
static uint32_t g_crc32_tbl[256];
static uint32_t g_chacha_in[16];
static uint32_t g_chacha_out[16];

static uint8_t g_br_alt[256];
static uint8_t g_br_rand[256];
static int32_t g_sorted_256[256];
static int32_t g_search_keys[32];
static int32_t g_sort_tmpl[32];
static int32_t g_sort_work[32];
static uint8_t g_fsm_events[128];

/* ========================================================================== */
/* Category 1: Integer workloads                                              */
/* ========================================================================== */

/* 1. High-ILP 4-way independent integer ALU mix (tests M7 dual-issue). */
__attribute__((noinline))
static uint32_t kern_int_alu_indep(const uint32_t *a, const uint32_t *b, uint32_t n) {
    uint32_t s0 = 0x12345678u;
    uint32_t s1 = 0x9abcdef0u;
    uint32_t s2 = 0x0fedcba9u;
    uint32_t s3 = 0x87654321u;
    uint32_t i;
    for (i = 0u; i < n; i += 4u) {
        uint32_t a0 = a[i + 0u], b0 = b[i + 0u];
        uint32_t a1 = a[i + 1u], b1 = b[i + 1u];
        uint32_t a2 = a[i + 2u], b2 = b[i + 2u];
        uint32_t a3 = a[i + 3u], b3 = b[i + 3u];
        s0 = (s0 + a0) ^ b0;
        s1 = (s1 - a1) + b1;
        s2 = (s2 ^ a2) + b2;
        s3 = (s3 + a3) - b3;
        s0 += 0x11u;
        s1 ^= 0x22u;
        s2 -= 0x33u;
        s3 ^= 0x44u;
    }
    return s0 ^ s1 ^ s2 ^ s3;
}

/* 2. Serial RAW-dependent integer ALU/MUL chain (low ILP, latency bound). */
__attribute__((noinline))
static uint32_t kern_int_alu_serial(uint32_t seed, const uint32_t *a, uint32_t n) {
    uint32_t x = seed;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        x = (x + a[i]) * 1664525u + 1013904223u;
        x = (x ^ 0x5a5a5a5au) + 0x9e3779b9u;
    }
    return x;
}

/* 3. 64-element int32 dot product (ldr + mla accumulator forwarding). */
__attribute__((noinline))
static int32_t kern_int_dot_i32(const int32_t *a, const int32_t *b, uint32_t n) {
    int32_t acc = 0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc += a[i] * b[i];
    }
    return acc;
}

/* 4. 32-tap Q31 fixed-point FIR filter over 32 samples (64-bit smlal MAC). */
__attribute__((noinline))
static uint32_t kern_int_fir_q31(const int32_t *x, const int32_t *h, int32_t *y,
                                 uint32_t n_out, uint32_t taps) {
    uint32_t n, k;
    uint32_t chk = 0u;
    for (n = 0u; n < n_out; ++n) {
        int64_t acc = 0;
        for (k = 0u; k < taps; ++k) {
            acc += (int64_t)x[n + taps - 1u - k] * (int64_t)h[k];
        }
        int32_t out = (int32_t)(acc >> 15);
        y[n] = out;
        chk ^= (uint32_t)out;
    }
    return chk;
}

/* 5. 4x4 int32 matrix multiplication (nested loops + mla + loads/stores). */
__attribute__((noinline))
static uint32_t kern_int_matmul_4x4(const int32_t *a, const int32_t *b, int32_t *c) {
    uint32_t i, j, k;
    uint32_t chk = 0u;
    for (i = 0u; i < 4u; ++i) {
        for (j = 0u; j < 4u; ++j) {
            int32_t sum = 0;
            for (k = 0u; k < 4u; ++k) {
                sum += a[i * 4u + k] * b[k * 4u + j];
            }
            c[i * 4u + j] = sum;
            chk = fnv_mix(chk, (uint32_t)sum);
        }
    }
    return chk;
}

/* 6. Signed 32-bit integer division & remainder (sdiv variable latency). */
__attribute__((noinline))
static int32_t kern_int_div_s32(const int32_t *num, const int32_t *den, uint32_t n) {
    int32_t acc = 0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        int32_t q = num[i] / den[i];
        int32_t r = num[i] % den[i];
        acc += q ^ r;
    }
    return acc;
}

/* 7. Unsigned 32-bit integer division (udiv variable latency). */
__attribute__((noinline))
static uint32_t kern_int_div_u32(const uint32_t *num, const uint32_t *den, uint32_t n) {
    uint32_t acc = 0u;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc += num[i] / den[i];
    }
    return acc;
}

/* ========================================================================== */
/* Category 2: Single-precision floating-point (FPv5-SP) workloads            */
/* ========================================================================== */

/* 8. 64-element float dot product (vldr.32 + vfma.f32). */
__attribute__((noinline))
static float kern_fp32_dot_64(const float *a, const float *b, uint32_t n) {
    float acc = 0.0f;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc += a[i] * b[i];
    }
    return acc;
}

/* 9. 4-stage cascaded DF-II Transposed biquad IIR filter over 64 float samples. */
typedef struct {
    float b0, b1, b2, a1, a2;
    float s1, s2;
} biquad_f32_t;

__attribute__((noinline))
static float kern_fp32_biquad_iir(const float *in, float *out, uint32_t n) {
    biquad_f32_t st[4] = {
        {0.06745527f, 0.13491055f, 0.06745527f, -1.14298050f, 0.41280160f, 0.0f, 0.0f},
        {0.09763107f, 0.19526215f, 0.09763107f, -0.94280904f, 0.33333333f, 0.0f, 0.0f},
        {0.13110644f, 0.26221288f, 0.13110644f, -0.74778918f, 0.27221494f, 0.0f, 0.0f},
        {0.20657208f, 0.41314417f, 0.20657208f, -0.36952738f, 0.19581571f, 0.0f, 0.0f},
    };
    uint32_t i, s;
    float acc = 0.0f;
    for (i = 0u; i < n; ++i) {
        float x = in[i];
        for (s = 0u; s < 4u; ++s) {
            float y = st[s].b0 * x + st[s].s1;
            st[s].s1 = st[s].b1 * x - st[s].a1 * y + st[s].s2;
            st[s].s2 = st[s].b2 * x - st[s].a2 * y;
            x = y;
        }
        out[i] = x;
        acc += x;
    }
    return acc;
}

/* 10. 8x8 float matrix-vector multiply (small dense EKF/UKF linear algebra). */
__attribute__((noinline))
static float kern_fp32_matvec_8x8(const float *m, const float *v, float *out) {
    uint32_t r, c;
    float sum_all = 0.0f;
    for (r = 0u; r < 8u; ++r) {
        float acc = 0.0f;
        const float *row = &m[r * 8u];
        for (c = 0u; c < 8u; ++c) {
            acc += row[c] * v[c];
        }
        out[r] = acc;
        sum_all += acc;
    }
    return sum_all;
}

/* 11. Degree-7 Horner float polynomial over 32 samples (serial vfma.f32 chain). */
__attribute__((noinline))
static float kern_fp32_poly_horner(const float *xs, uint32_t n) {
    static const float c[8] = {
        1.0000000f, -0.5000000f, 0.04166667f, -0.00138889f,
        0.00002480f, -0.00000028f, 0.00000002f, -0.00000001f
    };
    float acc = 0.0f;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        float x = xs[i];
        float p = c[7];
        p = p * x + c[6];
        p = p * x + c[5];
        p = p * x + c[4];
        p = p * x + c[3];
        p = p * x + c[2];
        p = p * x + c[1];
        p = p * x + c[0];
        acc += p;
    }
    return acc;
}

/* 12. Degree-7 Estrin parallel float polynomial over 32 samples (higher ILP). */
__attribute__((noinline))
static float kern_fp32_poly_estrin(const float *xs, uint32_t n) {
    static const float c[8] = {
        1.0000000f, -0.5000000f, 0.04166667f, -0.00138889f,
        0.00002480f, -0.00000028f, 0.00000002f, -0.00000001f
    };
    float acc = 0.0f;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        float x = xs[i];
        float x2 = x * x;
        float x4 = x2 * x2;
        float p01 = c[0] + c[1] * x;
        float p23 = c[2] + c[3] * x;
        float p45 = c[4] + c[5] * x;
        float p67 = c[6] + c[7] * x;
        float p03 = p01 + p23 * x2;
        float p47 = p45 + p67 * x2;
        acc += p03 + p47 * x4;
    }
    return acc;
}

/* 13. 3D float vector normalizations (vsqrt.f32 + vdiv.f32 + vmul.f32). */
__attribute__((noinline))
static float kern_fp32_vec3_norm(const float *v3, uint32_t count) {
    float acc = 0.0f;
    uint32_t i;
    for (i = 0u; i < count; ++i) {
        float x = v3[3u * i + 0u];
        float y = v3[3u * i + 1u];
        float z = v3[3u * i + 2u];
        float len = sqrtf(x * x + y * y + z * z);
        float inv = 1.0f / len;
        acc += (x * inv) + (y * inv) * 0.5f + (z * inv) * 0.25f;
    }
    return acc;
}

/* 14. int32 -> float scale/clamp -> int32 conversion (vcvt + vcmp + vmrs). */
__attribute__((noinline))
static int32_t kern_fp32_cvt_clamp(const int32_t *in, int32_t *out, uint32_t n) {
    int32_t acc = 0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        float v = (float)in[i] * 0.03125f - 12.5f;
        if (v > 100.0f) {
            v = 100.0f;
        } else if (v < -100.0f) {
            v = -100.0f;
        }
        int32_t q = (int32_t)(v * 16.0f);
        out[i] = q;
        acc += q;
    }
    return acc;
}

/* ========================================================================== */
/* Category 3: Double-precision floating-point (FPv5-DP) workloads            */
/* ========================================================================== */

/* 15. 64-element double dot product (vldr.64 + vfma.f64). */
__attribute__((noinline))
static double kern_fp64_dot_64(const double *a, const double *b, uint32_t n) {
    double acc = 0.0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc += a[i] * b[i];
    }
    return acc;
}

/* 16. 6x6 double matrix-vector multiply (navigation/geodetic linear algebra). */
__attribute__((noinline))
static double kern_fp64_matvec_6x6(const double *m, const double *v, double *out) {
    uint32_t r, c;
    double sum_all = 0.0;
    for (r = 0u; r < 6u; ++r) {
        double acc = 0.0;
        const double *row = &m[r * 6u];
        for (c = 0u; c < 6u; ++c) {
            acc += row[c] * v[c];
        }
        out[r] = acc;
        sum_all += acc;
    }
    return sum_all;
}

/* 17. Degree-7 Horner double polynomial over 16 samples (vfma.f64 chain). */
__attribute__((noinline))
static double kern_fp64_poly_horner(const double *xs, uint32_t n) {
    static const double c[8] = {
        1.0, -0.5, 0.041666666666666664, -0.001388888888888889,
        2.48015873015873e-5, -2.755731922398589e-7,
        2.08767569878681e-9, -1.1470745597729725e-11
    };
    double acc = 0.0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        double x = xs[i];
        double p = c[7];
        p = p * x + c[6];
        p = p * x + c[5];
        p = p * x + c[4];
        p = p * x + c[3];
        p = p * x + c[2];
        p = p * x + c[1];
        p = p * x + c[0];
        acc += p;
    }
    return acc;
}

/* 18. 32-element double complex multiply-accumulate (vmul/vadd/vsub/vfma.f64). */
__attribute__((noinline))
static double kern_fp64_complex_mul(const double *ar, const double *ai,
                                    const double *br, const double *bi, uint32_t n) {
    double sr = 0.0;
    double si = 0.0;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        double a_r = ar[i], a_i = ai[i];
        double b_r = br[i], b_i = bi[i];
        double pr = a_r * b_r - a_i * b_i;
        double pi = a_r * b_i + a_i * b_r;
        sr += pr;
        si += pi;
    }
    return sr - si;
}

/* 19. 3D double vector normalizations (vsqrt.f64 + vdiv.f64). */
__attribute__((noinline))
static double kern_fp64_vec3_norm(const double *v3, uint32_t count) {
    double acc = 0.0;
    uint32_t i;
    for (i = 0u; i < count; ++i) {
        double x = v3[3u * i + 0u];
        double y = v3[3u * i + 1u];
        double z = v3[3u * i + 2u];
        double len = sqrt(x * x + y * y + z * z);
        double inv = 1.0 / len;
        acc += (x * inv) + (y * inv) * 0.5 + (z * inv) * 0.25;
    }
    return acc;
}

/* ========================================================================== */
/* Category 4: Bitwise, shift, rotate, and framing workloads                  */
/* ========================================================================== */

/* 20. Branchless bit-by-bit IEEE 802.3 CRC-32 over 64 bytes. */
__attribute__((noinline))
static uint32_t kern_bit_crc32_bitwise(const uint8_t *buf, uint32_t n) {
    uint32_t crc = 0xFFFFFFFFu;
    uint32_t i, b;
    for (i = 0u; i < n; ++i) {
        crc ^= (uint32_t)buf[i];
        for (b = 0u; b < 8u; ++b) {
            uint32_t mask = (uint32_t)(-(int32_t)(crc & 1u));
            crc = (crc >> 1u) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

/* 21. 256-entry table-driven CRC-32 over 128 bytes. */
__attribute__((noinline))
static uint32_t kern_bit_crc32_table(const uint8_t *buf, uint32_t n, const uint32_t *tbl) {
    uint32_t crc = 0xFFFFFFFFu;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        crc = tbl[(crc ^ buf[i]) & 0xFFu] ^ (crc >> 8u);
    }
    return ~crc;
}

/* 22. Xorshift32 + Murmur3 fmix32 stream (heavy shifts + XOR + MUL). */
__attribute__((noinline))
static uint32_t kern_bit_xorshift_fmix(uint32_t seed, uint32_t steps) {
    uint32_t s = seed;
    uint32_t acc = 0u;
    uint32_t i;
    for (i = 0u; i < steps; ++i) {
        s ^= s << 13u;
        s ^= s >> 17u;
        s ^= s << 5u;
        uint32_t h = s;
        h ^= h >> 16u;
        h *= 0x85ebca6bu;
        h ^= h >> 13u;
        h *= 0xc2b2ae35u;
        h ^= h >> 16u;
        acc ^= h;
    }
    return acc;
}

/* 23. Bitfield extract/insert (ubfx/bfi), rev, clz, and SWAR popcount. */
__attribute__((noinline))
static uint32_t kern_bit_pack_unpack(const uint32_t *in, uint32_t n) {
    uint32_t acc = 0u;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        uint32_t w = in[i];
        uint32_t f0 = (w >> 3u) & 0x1Fu;
        uint32_t f1 = (w >> 8u) & 0x3FFu;
        uint32_t f2 = (w >> 18u) & 0x3FFFu;
        uint32_t packed = (f0 << 24u) | (f1 << 14u) | f2;
        uint32_t swapped = __builtin_bswap32(packed);
        uint32_t lz = (uint32_t)__builtin_clz(swapped | 1u);
        uint32_t v = swapped;
        v = v - ((v >> 1u) & 0x55555555u);
        v = (v & 0x33333333u) + ((v >> 2u) & 0x33333333u);
        uint32_t pop = (((v + (v >> 4u)) & 0x0F0F0F0Fu) * 0x01010101u) >> 24u;
        acc ^= swapped + (lz << 8u) + pop;
    }
    return acc;
}

/* 24. 20-round ChaCha20 block permutation (ARX: add + eor + ror). */
static inline uint32_t rotl32(uint32_t x, uint32_t n) {
    return (x << n) | (x >> (32u - n));
}

#define CHACHA_QR(a, b, c, d)          \
    do {                               \
        a += b; d ^= a; d = rotl32(d, 16u); \
        c += d; b ^= c; b = rotl32(b, 12u); \
        a += b; d ^= a; d = rotl32(d, 8u);  \
        c += d; b ^= c; b = rotl32(b, 7u);  \
    } while (0)

__attribute__((noinline))
static uint32_t kern_bit_chacha20_block(const uint32_t in[16], uint32_t out[16]) {
    uint32_t x0 = in[0],  x1 = in[1],  x2 = in[2],  x3 = in[3];
    uint32_t x4 = in[4],  x5 = in[5],  x6 = in[6],  x7 = in[7];
    uint32_t x8 = in[8],  x9 = in[9],  x10 = in[10], x11 = in[11];
    uint32_t x12 = in[12], x13 = in[13], x14 = in[14], x15 = in[15];
    uint32_t r;
    for (r = 0u; r < 10u; ++r) {
        CHACHA_QR(x0, x4, x8,  x12);
        CHACHA_QR(x1, x5, x9,  x13);
        CHACHA_QR(x2, x6, x10, x14);
        CHACHA_QR(x3, x7, x11, x15);
        CHACHA_QR(x0, x5, x10, x15);
        CHACHA_QR(x1, x6, x11, x12);
        CHACHA_QR(x2, x7, x8,  x13);
        CHACHA_QR(x3, x4, x9,  x14);
    }
    out[0]  = x0  + in[0];  out[1]  = x1  + in[1];
    out[2]  = x2  + in[2];  out[3]  = x3  + in[3];
    out[4]  = x4  + in[4];  out[5]  = x5  + in[5];
    out[6]  = x6  + in[6];  out[7]  = x7  + in[7];
    out[8]  = x8  + in[8];  out[9]  = x9  + in[9];
    out[10] = x10 + in[10]; out[11] = x11 + in[11];
    out[12] = x12 + in[12]; out[13] = x13 + in[13];
    out[14] = x14 + in[14]; out[15] = x15 + in[15];
    return out[0] ^ out[5] ^ out[10] ^ out[15];
}

/* ========================================================================== */
/* Category 5: Branching and control-flow workloads                           */
/* ========================================================================== */

/* 25. Predictable tight counted loop (99.6% taken back-edge). */
__attribute__((noinline))
static uint32_t kern_br_loop_predictable(uint32_t seed, uint32_t n) {
    uint32_t acc = 0x13579bdfu ^ seed;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        acc = (acc * 33u) ^ (i + 1u);
    }
    return acc;
}

/*
 * 26. Strictly alternating T/NT/T/NT conditional branch.
 * Multi-op divergent arms prevent GCC if-conversion so a genuine conditional
 * branch instruction is emitted and exercises the hardware branch predictor.
 */
__attribute__((noinline))
static uint32_t kern_br_alternating(const uint8_t *pat, uint32_t n) {
    uint32_t a = 0x12345678u;
    uint32_t b = 0x9abcdef0u;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        if (pat[i] != 0u) {
            a = (a * 1664525u + 1013904223u) ^ b;
            b += a >> 3u;
        } else {
            b = (b * 22695477u + 1u) ^ a;
            a -= b >> 5u;
        }
    }
    return a ^ b;
}

/* 27. Unpredictable 50/50 pseudo-random data-dependent conditional branch. */
__attribute__((noinline))
static uint32_t kern_br_random_if(const uint8_t *bits, uint32_t n) {
    uint32_t a = 0x2468ace0u;
    uint32_t b = 0x13579bdfu;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        if (bits[i] != 0u) {
            a = (a * 1664525u + 1013904223u) ^ b;
            b += a >> 3u;
        } else {
            b = (b * 22695477u + 1u) ^ a;
            a -= b >> 5u;
        }
    }
    return a ^ b;
}

/* 28. Binary search over sorted 256-element int32 array (32 lookups). */
__attribute__((noinline))
static uint32_t kern_br_bsearch_256(const int32_t *arr, uint32_t n,
                                    const int32_t *keys, uint32_t n_keys) {
    uint32_t acc = 0u;
    uint32_t k;
    for (k = 0u; k < n_keys; ++k) {
        int32_t target = keys[k];
        uint32_t lo = 0u;
        uint32_t hi = n;
        int32_t found = -1;
        while (lo < hi) {
            uint32_t mid = lo + ((hi - lo) >> 1u);
            int32_t v = arr[mid];
            if (v < target) {
                lo = mid + 1u;
            } else if (v > target) {
                hi = mid;
            } else {
                found = (int32_t)mid;
                break;
            }
        }
        acc = fnv_mix(acc, (uint32_t)found);
    }
    return acc;
}

/* 29. Insertion sort on a 32-element pseudo-random int32 array. */
__attribute__((noinline))
static uint32_t kern_br_insertion_sort(const int32_t *tmpl, int32_t *work, uint32_t n) {
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        work[i] = tmpl[i];
    }
    for (i = 1u; i < n; ++i) {
        int32_t key = work[i];
        int32_t j = (int32_t)i - 1;
        while (j >= 0 && work[j] > key) {
            work[j + 1] = work[j];
            --j;
        }
        work[j + 1] = key;
    }
    return (uint32_t)(work[0] ^ work[n / 2u] ^ work[n - 1u]);
}

/* 30. 8-state finite-state machine via switch jump table (tbb/tbh indirect branch). */
__attribute__((noinline))
static uint32_t kern_br_switch_fsm(const uint8_t *events, uint32_t n) {
    uint32_t state = 0u;
    uint32_t acc = 0x55aa55aau;
    uint32_t i;
    for (i = 0u; i < n; ++i) {
        uint32_t ev = events[i];
        switch (state) {
            case 0u:
                acc += ev * 3u + 1u;
                state = (ev & 1u) ? 1u : 2u;
                break;
            case 1u:
                acc ^= (ev << 4u) + 7u;
                state = (ev & 2u) ? 3u : 4u;
                break;
            case 2u:
                acc = (acc * 5u) - ev;
                state = (ev & 1u) ? 4u : 5u;
                break;
            case 3u:
                acc = (acc >> 1u) ^ (ev * 17u);
                state = (ev & 4u) ? 6u : 0u;
                break;
            case 4u:
                acc += (acc << 2u) ^ ev;
                state = (ev & 2u) ? 5u : 7u;
                break;
            case 5u:
                acc -= ev * 11u + 13u;
                state = (ev & 1u) ? 7u : 1u;
                break;
            case 6u:
                acc ^= (acc >> 3u) + ev * 29u;
                state = (ev & 4u) ? 2u : 3u;
                break;
            default:
                acc = (acc + 0x9e3779b9u) ^ (ev * 7u);
                state = ev & 7u;
                break;
        }
    }
    return acc ^ state;
}

/* -------------------------------------------------------------------------- */
/* Dataset initialization                                                     */
/* -------------------------------------------------------------------------- */

static void init_datasets(void) {
    uint32_t rng = 0xC0FFEE11u;
    uint32_t i, b;

    for (i = 0u; i < 64u; ++i) {
        uint32_t ra = prng_next(&rng);
        uint32_t rb = prng_next(&rng);
        g_u32_a[i] = ra;
        g_u32_b[i] = rb;
        g_i32_a[i] = (int32_t)(ra & 0x3FFFu) - 8192;
        g_i32_b[i] = (int32_t)(rb & 0x3FFFu) - 8192;
        g_fir_in[i] = (int32_t)(prng_next(&rng) & 0xFFFFu) - 32768;

        /* Diverse dividend/divisor magnitudes to exercise hardware sdiv/udiv */
        {
            uint32_t shift_n = (i & 3u) * 7u + 6u; /* 6..27 bits */
            uint32_t shift_d = ((i >> 2u) & 3u) * 5u + 3u; /* 3..18 bits */
            uint32_t un = (prng_next(&rng) & ((1u << shift_n) - 1u)) + 17u;
            uint32_t ud = (prng_next(&rng) & ((1u << shift_d) - 1u)) + 3u;
            g_udiv_num[i] = un;
            g_udiv_den[i] = ud;
            g_sdiv_num[i] = (i & 1u) ? -(int32_t)(un & 0x3FFFFFFFu) : (int32_t)(un & 0x3FFFFFFFu);
            g_sdiv_den[i] = (i & 2u) ? -(int32_t)(ud & 0x000FFFFFu) : (int32_t)(ud & 0x000FFFFFu);
            if (g_sdiv_den[i] == 0) {
                g_sdiv_den[i] = 7;
            }
        }

        g_f32_a[i] = (float)((int32_t)(i) - 32) * 0.125f + 0.0625f;
        g_f32_b[i] = (float)(64 - (int32_t)i) * 0.0625f - 1.5f;
        g_f32_mat8[i] = (float)((int32_t)(prng_next(&rng) & 0xFFu) - 128) * 0.015625f;
        g_f32_biquad_in[i] = (float)((int32_t)(prng_next(&rng) & 0x3FFu) - 512) * 0.0078125f;
        g_cvt_in[i] = (int32_t)(prng_next(&rng) & 0x3FFFu) - 8192;

        g_f64_a[i] = (double)((int32_t)i - 32) * 0.125 + 0.0625;
        g_f64_b[i] = (double)(64 - (int32_t)i) * 0.0625 - 1.5;
    }

    for (i = 0u; i < 32u; ++i) {
        g_fir_taps[i] = (int32_t)(prng_next(&rng) & 0x7FFFu) - 16384;
        g_f32_poly_x[i] = -1.5f + (float)i * 0.09375f;
        g_f64_cx_ar[i] = (double)((int32_t)(prng_next(&rng) & 0x1FFu) - 256) * 0.03125;
        g_f64_cx_ai[i] = (double)((int32_t)(prng_next(&rng) & 0x1FFu) - 256) * 0.03125;
        g_f64_cx_br[i] = (double)((int32_t)(prng_next(&rng) & 0x1FFu) - 256) * 0.03125;
        g_f64_cx_bi[i] = (double)((int32_t)(prng_next(&rng) & 0x1FFu) - 256) * 0.03125;
        g_sort_tmpl[i] = (int32_t)(prng_next(&rng) & 0x7FFFu) - 16384;
    }

    for (i = 0u; i < 16u; ++i) {
        g_mat4_a[i] = (int32_t)(prng_next(&rng) & 0xFFu) - 128;
        g_mat4_b[i] = (int32_t)(prng_next(&rng) & 0xFFu) - 128;
        g_f64_poly_x[i] = -1.5 + (double)i * 0.1875;
        g_chacha_in[i] = prng_next(&rng);

        /* Non-zero 3D vectors with well-conditioned norms */
        g_f32_vec3[3u * i + 0u] = 1.0f + (float)(i + 1u) * 0.375f;
        g_f32_vec3[3u * i + 1u] = -2.25f + (float)i * 0.5f;
        g_f32_vec3[3u * i + 2u] = 0.75f + (float)((i * 7u) & 15u) * 0.25f;

        g_f64_vec3[3u * i + 0u] = 1.0 + (double)(i + 1u) * 0.375;
        g_f64_vec3[3u * i + 1u] = -2.25 + (double)i * 0.5;
        g_f64_vec3[3u * i + 2u] = 0.75 + (double)((i * 7u) & 15u) * 0.25;
    }

    for (i = 0u; i < 8u; ++i) {
        g_f32_vec8[i] = (float)((int32_t)i - 4) * 0.25f + 0.5f;
    }
    for (i = 0u; i < 36u; ++i) {
        g_f64_mat6[i] = (double)((int32_t)(prng_next(&rng) & 0xFFu) - 128) * 0.015625;
    }
    for (i = 0u; i < 6u; ++i) {
        g_f64_vec6[i] = (double)((int32_t)i - 3) * 0.25 + 0.5;
    }

    for (i = 0u; i < 128u; ++i) {
        g_bytes_128[i] = (uint8_t)(prng_next(&rng) & 0xFFu);
        g_fsm_events[i] = (uint8_t)(prng_next(&rng) & 0x0Fu);
    }

    for (i = 0u; i < 256u; ++i) {
        uint32_t c = i;
        for (b = 0u; b < 8u; ++b) {
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1u)) : (c >> 1u);
        }
        g_crc32_tbl[i] = c;
        g_br_alt[i] = (uint8_t)(i & 1u);
        g_br_rand[i] = (uint8_t)(prng_next(&rng) & 1u);
        g_sorted_256[i] = (int32_t)(i * 11u) - 1400;
    }

    for (i = 0u; i < 32u; ++i) {
        /* Mix of present keys (3/4) and absent keys (1/4) */
        uint32_t idx = prng_next(&rng) & 0xFFu;
        g_search_keys[i] = g_sorted_256[idx] + ((i & 3u) == 0u ? 3 : 0);
    }
}

/* -------------------------------------------------------------------------- */
/* Benchmark entry point                                                      */
/* -------------------------------------------------------------------------- */

int main(void) {
    uint32_t crc;
    volatile uint32_t sink_u = 0u;
    volatile int32_t sink_i = 0;
    volatile float sink_f = 0.0f;
    volatile double sink_d = 0.0;

    init_datasets();

    /* ---- Category 1: Integer ---- */
    crc = 2166136261u;
    MCU_BENCH_RUN("int_alu_indep", 200u, {
        uint32_t r = kern_int_alu_indep(g_u32_a, g_u32_b, 64u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("int_alu_indep", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("int_alu_serial", 200u, {
        uint32_t r = kern_int_alu_serial(mcu_bench_i_ + 1u, g_u32_a, 64u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("int_alu_serial", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("int_dot_i32", 200u, {
        int32_t r = kern_int_dot_i32(g_i32_a, g_i32_b, 64u);
        crc = fnv_mix(crc, (uint32_t)r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_i ^= (int32_t)crc;
    emit_checksum("int_dot_i32", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("int_fir_q31", 50u, {
        uint32_t r = kern_int_fir_q31(g_fir_in, g_fir_taps, g_fir_out, 32u, 32u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("int_fir_q31", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("int_matmul_4x4", 100u, {
        uint32_t r = kern_int_matmul_4x4(g_mat4_a, g_mat4_b, g_mat4_c);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("int_matmul_4x4", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("int_div_s32", 100u, {
        int32_t r = kern_int_div_s32(g_sdiv_num, g_sdiv_den, 64u);
        crc = fnv_mix(crc, (uint32_t)r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_i ^= (int32_t)crc;
    emit_checksum("int_div_s32", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("int_div_u32", 100u, {
        uint32_t r = kern_int_div_u32(g_udiv_num, g_udiv_den, 64u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("int_div_u32", crc);

    /* ---- Category 2: Single-Precision Floating-Point ---- */
    crc = 2166136261u;
    MCU_BENCH_RUN("fp32_dot_64", 200u, {
        float r = kern_fp32_dot_64(g_f32_a, g_f32_b, 64u);
        crc = fnv_mix(crc, f32_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_f += (float)(crc & 0xFFu);
    emit_checksum("fp32_dot_64", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp32_biquad_iir", 50u, {
        float r = kern_fp32_biquad_iir(g_f32_biquad_in, g_f32_biquad_out, 64u);
        crc = fnv_mix(crc, f32_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_f += (float)(crc & 0xFFu);
    emit_checksum("fp32_biquad_iir", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp32_matvec_8x8", 200u, {
        float r = kern_fp32_matvec_8x8(g_f32_mat8, g_f32_vec8, g_f32_out8);
        crc = fnv_mix(crc, f32_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_f += (float)(crc & 0xFFu);
    emit_checksum("fp32_matvec_8x8", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp32_poly_horner", 100u, {
        float r = kern_fp32_poly_horner(g_f32_poly_x, 32u);
        crc = fnv_mix(crc, f32_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_f += (float)(crc & 0xFFu);
    emit_checksum("fp32_poly_horner", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp32_poly_estrin", 100u, {
        float r = kern_fp32_poly_estrin(g_f32_poly_x, 32u);
        crc = fnv_mix(crc, f32_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_f += (float)(crc & 0xFFu);
    emit_checksum("fp32_poly_estrin", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp32_vec3_norm", 100u, {
        float r = kern_fp32_vec3_norm(g_f32_vec3, 16u);
        crc = fnv_mix(crc, f32_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_f += (float)(crc & 0xFFu);
    emit_checksum("fp32_vec3_norm", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp32_cvt_clamp", 100u, {
        int32_t r = kern_fp32_cvt_clamp(g_cvt_in, g_cvt_out, 64u);
        crc = fnv_mix(crc, (uint32_t)r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_i ^= (int32_t)crc;
    emit_checksum("fp32_cvt_clamp", crc);

    /* ---- Category 3: Double-Precision Floating-Point ---- */
    crc = 2166136261u;
    MCU_BENCH_RUN("fp64_dot_64", 100u, {
        double r = kern_fp64_dot_64(g_f64_a, g_f64_b, 64u);
        crc = fnv_mix(crc, f64_fold_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_d += (double)(crc & 0xFFu);
    emit_checksum("fp64_dot_64", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp64_matvec_6x6", 100u, {
        double r = kern_fp64_matvec_6x6(g_f64_mat6, g_f64_vec6, g_f64_out6);
        crc = fnv_mix(crc, f64_fold_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_d += (double)(crc & 0xFFu);
    emit_checksum("fp64_matvec_6x6", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp64_poly_horner", 100u, {
        double r = kern_fp64_poly_horner(g_f64_poly_x, 16u);
        crc = fnv_mix(crc, f64_fold_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_d += (double)(crc & 0xFFu);
    emit_checksum("fp64_poly_horner", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp64_complex_mul", 100u, {
        double r = kern_fp64_complex_mul(g_f64_cx_ar, g_f64_cx_ai, g_f64_cx_br, g_f64_cx_bi, 32u);
        crc = fnv_mix(crc, f64_fold_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_d += (double)(crc & 0xFFu);
    emit_checksum("fp64_complex_mul", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("fp64_vec3_norm", 50u, {
        double r = kern_fp64_vec3_norm(g_f64_vec3, 16u);
        crc = fnv_mix(crc, f64_fold_bits(r));
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_d += (double)(crc & 0xFFu);
    emit_checksum("fp64_vec3_norm", crc);

    /* ---- Category 4: Bitwise & Shift ---- */
    crc = 2166136261u;
    MCU_BENCH_RUN("bit_crc32_bitwise", 50u, {
        uint32_t r = kern_bit_crc32_bitwise(g_bytes_128, 64u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("bit_crc32_bitwise", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("bit_crc32_table", 100u, {
        uint32_t r = kern_bit_crc32_table(g_bytes_128, 128u, g_crc32_tbl);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("bit_crc32_table", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("bit_xorshift_fmix", 100u, {
        uint32_t r = kern_bit_xorshift_fmix(mcu_bench_i_ + 0x12345678u, 64u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("bit_xorshift_fmix", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("bit_pack_unpack", 100u, {
        uint32_t r = kern_bit_pack_unpack(g_u32_a, 64u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("bit_pack_unpack", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("bit_chacha20_block", 50u, {
        uint32_t r = kern_bit_chacha20_block(g_chacha_in, g_chacha_out);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("bit_chacha20_block", crc);

    /* ---- Category 5: Branching & Control-Flow ---- */
    crc = 2166136261u;
    MCU_BENCH_RUN("br_loop_predictable", 100u, {
        uint32_t r = kern_br_loop_predictable(mcu_bench_i_ + 1u, 256u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("br_loop_predictable", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("br_alternating", 50u, {
        uint32_t r = kern_br_alternating(g_br_alt, 256u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("br_alternating", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("br_random_if", 50u, {
        uint32_t r = kern_br_random_if(g_br_rand, 256u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("br_random_if", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("br_bsearch_256", 50u, {
        uint32_t r = kern_br_bsearch_256(g_sorted_256, 256u, g_search_keys, 32u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("br_bsearch_256", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("br_insertion_sort", 50u, {
        uint32_t r = kern_br_insertion_sort(g_sort_tmpl, g_sort_work, 32u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("br_insertion_sort", crc);

    crc = 2166136261u;
    MCU_BENCH_RUN("br_switch_fsm", 50u, {
        uint32_t r = kern_br_switch_fsm(g_fsm_events, 128u);
        crc = fnv_mix(crc, r);
        MCU_BENCH_CLOBBER_MEMORY();
    });
    sink_u ^= crc;
    emit_checksum("br_switch_fsm", crc);

    MCU_BENCH_DO_NOT_OPTIMIZE(sink_u);
    MCU_BENCH_DO_NOT_OPTIMIZE(sink_i);
    MCU_BENCH_DO_NOT_OPTIMIZE(sink_f);
    MCU_BENCH_DO_NOT_OPTIMIZE(sink_d);
    return 0;
}
