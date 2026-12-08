# Reusable CMake integration for sfwa/mcu-bench bare-metal Cortex-M benchmarks.
#
# Example usage in a downstream repository:
#   list(APPEND CMAKE_MODULE_PATH "${MCU_BENCH_DIR}/cmake")
#   include(McuBench)
#   mcu_bench_add_target(my_bench
#       PROFILE cortex-m7-dp
#       SOURCES bench/my_bench.c
#       LIBRARIES my_static_lib
#       INCLUDE_DIRS include
#   )

get_filename_component(_MCU_BENCH_ROOT "${CMAKE_CURRENT_LIST_DIR}/.." ABSOLUTE)

function(mcu_bench_add_target TARGET_NAME)
    cmake_parse_arguments(ARG
        "NO_RDIMON;TRAP_DIV_ZERO;TRAP_UNALIGNED"
        "PROFILE;MHZ;PYTHON"
        "SOURCES;LIBRARIES;INCLUDE_DIRS;COMPILE_DEFINITIONS"
        ${ARGN}
    )

    if(NOT ARG_PROFILE)
        set(ARG_PROFILE "cortex-m4f")
    endif()
    if(NOT ARG_PYTHON)
        set(ARG_PYTHON "python3")
    endif()

    if(ARG_PROFILE STREQUAL "cortex-m4f" OR ARG_PROFILE STREQUAL "m4f")
        set(_LD_SCRIPT "${_MCU_BENCH_ROOT}/target/mps2-an386.ld")
    elseif(ARG_PROFILE STREQUAL "cortex-m7-dp" OR ARG_PROFILE STREQUAL "cortex-m7-sp" OR ARG_PROFILE STREQUAL "cortex-m7")
        set(_LD_SCRIPT "${_MCU_BENCH_ROOT}/target/mps2-an500.ld")
    else()
        message(FATAL_ERROR "mcu_bench_add_target: unsupported PROFILE '${ARG_PROFILE}'")
    endif()

    set(_STARTUP "${_MCU_BENCH_ROOT}/target/startup_cortex_m.c")
    add_executable(${TARGET_NAME} "${_STARTUP}" ${ARG_SOURCES})
    set_target_properties(${TARGET_NAME} PROPERTIES SUFFIX ".elf")

    target_include_directories(${TARGET_NAME} PRIVATE
        "${_MCU_BENCH_ROOT}/include"
        ${ARG_INCLUDE_DIRS}
    )

    if(NOT ARG_NO_RDIMON)
        target_compile_definitions(${TARGET_NAME} PRIVATE MCU_BENCH_RDIMON)
        set(_SPECS "--specs=rdimon.specs")
    else()
        set(_SPECS "--specs=nosys.specs")
    endif()
    if(ARG_TRAP_DIV_ZERO)
        target_compile_definitions(${TARGET_NAME} PRIVATE MCU_BENCH_TRAP_DIV_ZERO)
    endif()
    if(ARG_TRAP_UNALIGNED)
        target_compile_definitions(${TARGET_NAME} PRIVATE MCU_BENCH_TRAP_UNALIGNED)
    endif()
    if(ARG_COMPILE_DEFINITIONS)
        target_compile_definitions(${TARGET_NAME} PRIVATE ${ARG_COMPILE_DEFINITIONS})
    endif()

    target_link_options(${TARGET_NAME} PRIVATE
        "-T${_LD_SCRIPT}"
        "${_SPECS}"
        "-Wl,--gc-sections"
    )
    target_link_libraries(${TARGET_NAME} PRIVATE ${ARG_LIBRARIES} m)

    set(_RUN_CMD
        ${CMAKE_COMMAND} -E env "PYTHONPATH=${_MCU_BENCH_ROOT}/python"
        "${ARG_PYTHON}" -m mcu_bench.cli run
        --profile "${ARG_PROFILE}"
    )
    if(ARG_MHZ)
        list(APPEND _RUN_CMD --mhz "${ARG_MHZ}")
    endif()
    list(APPEND _RUN_CMD "$<TARGET_FILE:${TARGET_NAME}>")

    add_custom_target(run_${TARGET_NAME}
        COMMAND ${_RUN_CMD}
        DEPENDS ${TARGET_NAME}
        USES_TERMINAL
        COMMENT "Running ${TARGET_NAME} on QEMU (${ARG_PROFILE})"
    )
endfunction()
