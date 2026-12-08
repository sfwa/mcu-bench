cmake_minimum_required(VERSION 3.16)
project(mcu_bench_cycles C)

add_library(mcu_bench_cycles SHARED mcu_bench_cycles.c)
set_target_properties(mcu_bench_cycles PROPERTIES
    C_STANDARD 11
    C_STANDARD_REQUIRED ON
    PREFIX "lib"
)
target_compile_options(mcu_bench_cycles PRIVATE -O2 -Wall -Wextra -Werror)
if(APPLE)
    target_link_options(mcu_bench_cycles PRIVATE -undefined dynamic_lookup)
endif()
