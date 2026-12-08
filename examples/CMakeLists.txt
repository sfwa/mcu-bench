cmake_minimum_required(VERSION 3.16)
project(mcu_bench_examples C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)

list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_LIST_DIR}/../cmake")
include(McuBench)

set(MCU_BENCH_PROFILE "cortex-m4f" CACHE STRING "Target profile (cortex-m4f, cortex-m7-dp, cortex-m7-sp)")

mcu_bench_add_target(dot_product_bench
    PROFILE "${MCU_BENCH_PROFILE}"
    SOURCES dot_product.c
)
