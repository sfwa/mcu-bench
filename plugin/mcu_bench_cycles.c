/*
 * Copyright (c) 2026 SFWA Contributors
 * SPDX-License-Identifier: MIT
 *
 * Custom QEMU TCG plugin for Cortex-M4F (Arm DDI 0439B) and Cortex-M7
 * (Arm DDI 0489F + LLVM ARMScheduleM7 + STM32H730 hardware timings) cycle
 * and instruction counting.
 *
 * Usage:
 *   qemu-system-arm ... \
 *     -plugin libmcu_bench_cycles.so,start=0x...,stop=0x...,table=tbl.bin[,out=file]
 *
 * Or count the entire execution from reset to exit:
 *   qemu-system-arm ... \
 *     -plugin libmcu_bench_cycles.so,whole=1,table=tbl.bin[,out=file]
 */
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "qemu_plugin_abi.h"

#ifndef MCU_BENCH_QEMU_PLUGIN_VERSION
#define MCU_BENCH_QEMU_PLUGIN_VERSION 1
#endif

int qemu_plugin_version = MCU_BENCH_QEMU_PLUGIN_VERSION;

#define MCU_BENCH_TBL_MAGIC      0x4D435542u /* "MCUB" little-endian */
#define MCU_BENCH_TBL_VERSION_V1 1u
#define MCU_BENCH_TBL_VERSION_V2 2u
#define MCU_BENCH_CPU_M4F        0u
#define MCU_BENCH_CPU_M7         1u

#define M7_BTAC_ENTRIES           64u
#define M7_MISPREDICT_PENALTY     4u
#define M7_MISPREDICT_PENALTY_MIN 2u
#define M7_MISPREDICT_PENALTY_MAX 5u

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t cpu_model;
    uint32_t base_addr;
    uint32_t n_slots;
    uint32_t flags;
} mcu_bench_tbl_hdr_t;

typedef struct tb_stats {
    struct tb_stats *next;
    uint64_t vaddr;
    uint64_t fallthrough;
    uint64_t last_insn_pc;
    uint32_t insns;
    uint32_t cycles;
    uint32_t cycles_min;
    uint32_t cycles_max;
    uint32_t dual_issued;
    uint32_t fp_insns;
    uint32_t fp64_insns;
    uint32_t fp_divsqrt;
    uint32_t ldst;
    uint32_t branches;
    uint8_t ends_cond_br;
    uint8_t ends_fold_br;
} tb_stats_t;

static uint64_t g_start_pc = 0;
static uint64_t g_stop_pc = 0;
static bool g_whole_program = false;
static uint32_t g_cpu_model = MCU_BENCH_CPU_M4F;
static uint32_t g_base_addr = 0;
static uint32_t *g_table = NULL;
static uint32_t g_table_len = 0;
static FILE *g_out = NULL;
static bool g_owns_out = false;
static tb_stats_t *g_tb_list = NULL;

static int g_active = 0;
static int g_region_idx = 0;
static uint64_t g_insns = 0;
static uint64_t g_cycles = 0;
static uint64_t g_cycles_min = 0;
static uint64_t g_cycles_max = 0;
static uint64_t g_dual_issued = 0;
static uint64_t g_fp_insns = 0;
static uint64_t g_fp64_insns = 0;
static uint64_t g_fp_divsqrt = 0;
static uint64_t g_ldst = 0;
static uint64_t g_branches = 0;
static uint64_t g_br_taken = 0;
static uint64_t g_br_mispredict = 0;

static int g_prev_cond_br = 0;
static int g_prev_fold_br = 0;
static uint64_t g_prev_fallthrough = 0;
static uint64_t g_prev_br_pc = 0;
static uint8_t g_m7_btac[M7_BTAC_ENTRIES];

static void reset_region_counters(void) {
    g_insns = 0;
    g_cycles = 0;
    g_cycles_min = 0;
    g_cycles_max = 0;
    g_dual_issued = 0;
    g_fp_insns = 0;
    g_fp64_insns = 0;
    g_fp_divsqrt = 0;
    g_ldst = 0;
    g_branches = 0;
    g_br_taken = 0;
    g_br_mispredict = 0;
    g_prev_cond_br = 0;
    g_prev_fold_br = 0;
    g_prev_fallthrough = 0;
    g_prev_br_pc = 0;
    /* Initialize 2-bit saturating BTAC counters to weakly not-taken (1). */
    memset(g_m7_btac, 1, sizeof(g_m7_btac));
}

static void emit_region_report(void) {
    FILE *fp = g_out ? g_out : stderr;
    const char *model_name =
        (g_cpu_model == MCU_BENCH_CPU_M7) ? "cortex-m7" : "cortex-m4f";
    const double ipc = (g_cycles > 0) ? ((double)g_insns / (double)g_cycles) : 0.0;
    uint64_t cmin = g_cycles_min;
    uint64_t cmax = g_cycles_max;
    if (g_cpu_model == MCU_BENCH_CPU_M7) {
        /*
         * Account at region granularity for 64-bit ITCM/L1 fetch-buffer
         * alignment and DTCM bank contention blocking up to ~25% of
         * predicted dual-issue pairs (avoids rounding 1 pair -> 100% per TB).
         */
        cmax += g_dual_issued / 4u;
    }
    if (cmin > g_cycles) {
        cmin = g_cycles;
    }
    if (cmax < g_cycles) {
        cmax = g_cycles;
    }

    fprintf(fp,
            "[MCU_BENCH] model=%s region=%d insns=%" PRIu64 " cycles=%" PRIu64
            " cmin=%" PRIu64 " cmax=%" PRIu64
            " ipc=%.3f dual=%" PRIu64 " fp=%" PRIu64 " fp64=%" PRIu64
            " divsqrt=%" PRIu64 " ldst=%" PRIu64 " br=%" PRIu64
            " brtaken=%" PRIu64 " brmisp=%" PRIu64 "\n",
            model_name, g_region_idx, g_insns, g_cycles, cmin, cmax, ipc,
            g_dual_issued, g_fp_insns, g_fp64_insns, g_fp_divsqrt, g_ldst,
            g_branches, g_br_taken, g_br_mispredict);
    fflush(fp);
    g_region_idx++;
}

static void on_start_insn(unsigned int vcpu_idx, void *udata) {
    (void)vcpu_idx;
    (void)udata;
    reset_region_counters();
    g_active = 1;
}

static void on_stop_insn(unsigned int vcpu_idx, void *udata) {
    (void)vcpu_idx;
    (void)udata;
    if (g_active) {
        emit_region_report();
        g_active = 0;
    }
}

static void on_tb_exec(unsigned int vcpu_idx, void *udata) {
    const tb_stats_t *st;
    (void)vcpu_idx;
    if (!g_active) {
        return;
    }

    st = (const tb_stats_t *)udata;
    if (g_prev_cond_br) {
        const int taken = (st->vaddr != g_prev_fallthrough) ? 1 : 0;
        if (taken) {
            g_br_taken++;
        }
        if (g_cpu_model == MCU_BENCH_CPU_M7) {
            /* 64-entry direct-mapped 2-bit saturating BTAC predictor. */
            const uint32_t idx = (uint32_t)((g_prev_br_pc >> 1) & (M7_BTAC_ENTRIES - 1u));
            const int pred = (g_m7_btac[idx] >= 2u) ? 1 : 0;
            if (taken != pred) {
                g_cycles += M7_MISPREDICT_PENALTY;
                g_cycles_min += M7_MISPREDICT_PENALTY_MIN;
                g_cycles_max += M7_MISPREDICT_PENALTY_MAX;
                g_br_mispredict++;
            } else if (taken && g_prev_fold_br) {
                /*
                 * Cortex-M7 BTAC-predicted taken branch folds in the fetch
                 * stage (0 execute cycles instead of 1).
                 */
                if (g_cycles > 0u) {
                    g_cycles -= 1u;
                }
                if (g_cycles_min > 0u) {
                    g_cycles_min -= 1u;
                }
                if (g_cycles_max > 0u) {
                    g_cycles_max -= 1u;
                }
            }
            if (taken) {
                if (g_m7_btac[idx] < 3u) {
                    g_m7_btac[idx]++;
                }
            } else {
                if (g_m7_btac[idx] > 0u) {
                    g_m7_btac[idx]--;
                }
            }
        } else {
            /* Cortex-M4 has no branch predictor: taken conditional branch adds +1 cycle (P=1..2). */
            if (taken) {
                g_cycles += 1u;
                g_cycles_min += 1u;
                g_cycles_max += 2u;
            }
        }
    }

    g_insns += st->insns;
    g_cycles += st->cycles;
    g_cycles_min += st->cycles_min;
    g_cycles_max += st->cycles_max;
    g_dual_issued += st->dual_issued;
    g_fp_insns += st->fp_insns;
    g_fp64_insns += st->fp64_insns;
    g_fp_divsqrt += st->fp_divsqrt;
    g_ldst += st->ldst;
    g_branches += st->branches;

    g_prev_cond_br = st->ends_cond_br;
    g_prev_fold_br = st->ends_fold_br;
    g_prev_fallthrough = st->fallthrough;
    g_prev_br_pc = st->last_insn_pc;
}

static uint32_t lookup_entry(uint64_t pc) {
    if (g_table && pc >= (uint64_t)g_base_addr) {
        const uint64_t off = (pc - (uint64_t)g_base_addr) >> 1;
        if (off < (uint64_t)g_table_len) {
            return g_table[off];
        }
    }
    return 1u;
}

static void vcpu_tb_trans(qemu_plugin_id_t id, struct qemu_plugin_tb *tb) {
    size_t n;
    size_t i;
    uint64_t tb_pc;
    bool has_marker = false;
    tb_stats_t *st;
    int prev_pipe_ldst = 0;
    int prev_was_paired = 0;
    uint64_t last_pc = 0;
    uint64_t last_end = 0;
    uint8_t last_cond_br = 0;
    uint8_t last_fold_br = 0;
    uint32_t tb_neg_unc = 0;
    uint32_t tb_pos_unc = 0;

    (void)id;
    n = qemu_plugin_tb_n_insns(tb);
    if (n == 0) {
        return;
    }

    tb_pc = qemu_plugin_tb_vaddr(tb);
    if (!g_whole_program) {
        for (i = 0; i < n; i++) {
            struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
            const uint64_t pc = qemu_plugin_insn_vaddr(insn);
            if (g_start_pc != 0 && pc == g_start_pc) {
                qemu_plugin_register_vcpu_insn_exec_cb(
                    insn, on_start_insn, QEMU_PLUGIN_CB_NO_REGS, NULL);
                has_marker = true;
            } else if (g_stop_pc != 0 && pc == g_stop_pc) {
                qemu_plugin_register_vcpu_insn_exec_cb(
                    insn, on_stop_insn, QEMU_PLUGIN_CB_NO_REGS, NULL);
                has_marker = true;
            }
        }
        if (has_marker) {
            return;
        }
    }

    st = (tb_stats_t *)calloc(1, sizeof(tb_stats_t));
    if (!st) {
        return;
    }
    st->next = g_tb_list;
    g_tb_list = st;

    st->vaddr = tb_pc;
    st->insns = (uint32_t)n;
    last_end = tb_pc;

    for (i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        const uint64_t pc = qemu_plugin_insn_vaddr(insn);
        const uint32_t e = lookup_entry(pc);
        uint32_t cyc = (uint32_t)(e & 0x3Fu);
        const uint32_t is_fp = (uint32_t)((e >> 6) & 1u);
        const uint32_t is_ds = (uint32_t)((e >> 7) & 1u);
        const uint32_t is_pipe_ldst = (uint32_t)((e >> 8) & 1u);
        const uint32_t is_any_ldst = (uint32_t)((e >> 9) & 1u);
        const uint32_t is_br = (uint32_t)((e >> 10) & 1u);
        const uint8_t is_cbr = (uint8_t)((e >> 11) & 1u);
        const uint32_t dual_prev = (uint32_t)((e >> 12) & 1u);
        const uint32_t is_fp64 = (uint32_t)((e >> 13) & 1u);
        const uint8_t fold_br = (uint8_t)((e >> 14) & 1u);
        const uint32_t neg_unc = (uint32_t)((e >> 16) & 0xFu);
        const uint32_t pos_unc = (uint32_t)((e >> 20) & 0xFu);

        if (g_cpu_model == MCU_BENCH_CPU_M7) {
            /*
             * Cortex-M7 2-wide in-order superscalar dual-issue:
             * An instruction flagged `dual_prev` can issue in the same cycle
             * as the immediately preceding instruction, provided the preceding
             * instruction was not already the second slot of a prior pair.
             */
            if (i > 0 && dual_prev && !prev_was_paired && cyc >= 1u) {
                cyc -= 1u;
                st->dual_issued += 1u;
                prev_was_paired = 1;
            } else {
                prev_was_paired = 0;
            }
        } else {
            /*
             * Cortex-M4F (TRM DDI 0439B §3.3.1): consecutive single-word
             * ldr/str instructions pipeline address/data phases from 2 -> 1 cycle.
             */
            if (is_pipe_ldst && prev_pipe_ldst && cyc == 2u) {
                cyc = 1u;
            }
            prev_pipe_ldst = (int)is_pipe_ldst;
        }

        st->cycles += cyc;
        tb_neg_unc += (neg_unc <= cyc) ? neg_unc : cyc;
        tb_pos_unc += pos_unc;
        st->fp_insns += is_fp;
        st->fp64_insns += is_fp64;
        st->fp_divsqrt += is_ds;
        st->ldst += is_any_ldst;
        st->branches += is_br;
        last_cond_br = is_cbr;
        last_fold_br = fold_br;
        last_pc = pc;
        last_end = pc + qemu_plugin_insn_size(insn);
    }

    if (g_cpu_model == MCU_BENCH_CPU_M7 && last_fold_br && st->cycles >= 7u) {
        /*
         * On larger loops ending in a folded branch, the final non-branch
         * instruction can occasionally dual-issue across the loop back-edge
         * with the first instruction of the next iteration (-1 cyc).
         */
        tb_neg_unc += 1u;
    }

    st->cycles_min = (tb_neg_unc < st->cycles) ? (st->cycles - tb_neg_unc) : 1u;
    st->cycles_max = st->cycles + tb_pos_unc;
    st->ends_cond_br = last_cond_br;
    st->ends_fold_br = last_fold_br;
    st->last_insn_pc = last_pc;
    st->fallthrough = last_end;

    qemu_plugin_register_vcpu_tb_exec_cb(tb, on_tb_exec, QEMU_PLUGIN_CB_NO_REGS, st);
}

static void on_atexit(qemu_plugin_id_t id, void *udata) {
    tb_stats_t *cur;
    (void)id;
    (void)udata;

    if (g_whole_program && g_active) {
        emit_region_report();
        g_active = 0;
    }

    if (g_owns_out && g_out) {
        fclose(g_out);
        g_out = NULL;
        g_owns_out = false;
    }

    free(g_table);
    g_table = NULL;
    g_table_len = 0;

    cur = g_tb_list;
    while (cur) {
        tb_stats_t *next = cur->next;
        free(cur);
        cur = next;
    }
    g_tb_list = NULL;
}

static int load_table(const char *path) {
    FILE *f = fopen(path, "rb");
    mcu_bench_tbl_hdr_t hdr;
    if (!f) {
        fprintf(stderr, "[MCU_BENCH] ERROR: failed to open cycle table '%s'\n", path);
        return -1;
    }
    if (fread(&hdr, sizeof(hdr), 1, f) != 1) {
        fprintf(stderr, "[MCU_BENCH] ERROR: truncated header in '%s'\n", path);
        fclose(f);
        return -1;
    }
    if (hdr.magic != MCU_BENCH_TBL_MAGIC ||
        (hdr.version != MCU_BENCH_TBL_VERSION_V1 && hdr.version != MCU_BENCH_TBL_VERSION_V2)) {
        fprintf(stderr,
                "[MCU_BENCH] ERROR: invalid table magic/version (0x%08" PRIx32 ", v%" PRIu32 ") in '%s'\n",
                hdr.magic, hdr.version, path);
        fclose(f);
        return -1;
    }
    if (hdr.n_slots == 0u) {
        fprintf(stderr, "[MCU_BENCH] ERROR: empty cycle table '%s'\n", path);
        fclose(f);
        return -1;
    }
    g_table = (uint32_t *)malloc((size_t)hdr.n_slots * sizeof(uint32_t));
    if (!g_table) {
        fprintf(stderr, "[MCU_BENCH] ERROR: out of memory allocating %" PRIu32 " slots\n",
                hdr.n_slots);
        fclose(f);
        return -1;
    }
    if (hdr.version == MCU_BENCH_TBL_VERSION_V2) {
        if (fread(g_table, sizeof(uint32_t), hdr.n_slots, f) != hdr.n_slots) {
            fprintf(stderr, "[MCU_BENCH] ERROR: truncated v2 table body in '%s'\n", path);
            free(g_table);
            g_table = NULL;
            fclose(f);
            return -1;
        }
    } else {
        uint16_t *tmp16 = (uint16_t *)malloc((size_t)hdr.n_slots * sizeof(uint16_t));
        uint32_t j;
        if (!tmp16 || fread(tmp16, sizeof(uint16_t), hdr.n_slots, f) != hdr.n_slots) {
            fprintf(stderr, "[MCU_BENCH] ERROR: truncated v1 table body in '%s'\n", path);
            free(tmp16);
            free(g_table);
            g_table = NULL;
            fclose(f);
            return -1;
        }
        for (j = 0u; j < hdr.n_slots; j++) {
            g_table[j] = (uint32_t)tmp16[j];
        }
        free(tmp16);
    }
    fclose(f);
    g_cpu_model = hdr.cpu_model;
    g_base_addr = hdr.base_addr;
    g_table_len = hdr.n_slots;
    return 0;
}

int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                        int argc, char **argv) {
    const char *table_path = NULL;
    const char *out_path = NULL;
    int i;

    (void)info;
    for (i = 0; i < argc; i++) {
        if (strncmp(argv[i], "start=", 6) == 0) {
            g_start_pc = strtoull(argv[i] + 6, NULL, 0) & ~1ULL;
        } else if (strncmp(argv[i], "stop=", 5) == 0) {
            g_stop_pc = strtoull(argv[i] + 5, NULL, 0) & ~1ULL;
        } else if (strncmp(argv[i], "table=", 6) == 0) {
            table_path = argv[i] + 6;
        } else if (strncmp(argv[i], "out=", 4) == 0) {
            out_path = argv[i] + 4;
        } else if (strcmp(argv[i], "whole=1") == 0 || strcmp(argv[i], "whole=true") == 0) {
            g_whole_program = true;
        } else if (strncmp(argv[i], "model=", 6) == 0) {
            if (strcmp(argv[i] + 6, "cortex-m7") == 0 || strcmp(argv[i] + 6, "m7") == 0) {
                g_cpu_model = MCU_BENCH_CPU_M7;
            } else {
                g_cpu_model = MCU_BENCH_CPU_M4F;
            }
        }
    }

    if (out_path) {
        g_out = fopen(out_path, "w");
        if (!g_out) {
            fprintf(stderr, "[MCU_BENCH] ERROR: cannot open output file '%s'\n", out_path);
            return -1;
        }
        g_owns_out = true;
    }

    if (table_path) {
        if (load_table(table_path) != 0) {
            return -1;
        }
    }

    reset_region_counters();
    if (g_whole_program) {
        g_active = 1;
    }

    qemu_plugin_register_vcpu_tb_trans_cb(id, vcpu_tb_trans);
    qemu_plugin_register_atexit_cb(id, on_atexit, NULL);
    return 0;
}
