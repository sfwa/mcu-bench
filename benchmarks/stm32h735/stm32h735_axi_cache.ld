/*
 * Copyright (c) 2026 SFWA Contributors
 * SPDX-License-Identifier: MIT
 *
 * Bare-metal RAM-only linker script for STM32H735G-DK cached validation.
 * Executes code and stores data/BSS in cacheable AXI SRAM (0x24000000, 320 KB)
 * with Cortex-M7 L1 32 KB I-Cache and 32 KB D-Cache enabled.
 * Keeps the SWD results mailbox and stack in non-cacheable DTCM (0x20000000)
 * so debugger reads are always coherent.
 *
 * Non-destructive: never writes to internal Flash (0x08000000).
 */
ENTRY(Reset_Handler)

MEMORY {
    AXITEXT (rx)  : ORIGIN = 0x24000000, LENGTH = 128K
    AXIDATA (rw)  : ORIGIN = 0x24020000, LENGTH = 192K
    DTCM    (rwx) : ORIGIN = 0x20000000, LENGTH = 128K
}

_estack = ORIGIN(DTCM) + LENGTH(DTCM);
_sstack = _estack - 0x4000; /* 16 KB painted stack */

SECTIONS {
    .text : {
        KEEP(*(.vectors))
        *(.text*)
        *(.rodata*)
        . = ALIGN(4);
        PROVIDE_HIDDEN(__preinit_array_start = .);
        KEEP(*(.preinit_array*))
        PROVIDE_HIDDEN(__preinit_array_end = .);
        . = ALIGN(4);
        PROVIDE_HIDDEN(__init_array_start = .);
        KEEP(*(SORT(.init_array.*)))
        KEEP(*(.init_array*))
        PROVIDE_HIDDEN(__init_array_end = .);
        . = ALIGN(4);
        PROVIDE_HIDDEN(__fini_array_start = .);
        KEEP(*(SORT(.fini_array.*)))
        KEEP(*(.fini_array*))
        PROVIDE_HIDDEN(__fini_array_end = .);
        . = ALIGN(4);
    } > AXITEXT

    .ARM.exidx : {
        __exidx_start = .;
        *(.ARM.exidx*)
        __exidx_end = .;
    } > AXITEXT

    /* Fixed-address non-cacheable DTCM mailbox read by the host over SWD. */
    .results 0x20000000 (NOLOAD) : {
        . = ALIGN(8);
        KEEP(*(.results))
        . = ALIGN(8);
    } > DTCM

    _sidata = LOADADDR(.data);
    .data : {
        . = ALIGN(4);
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > AXIDATA AT > AXITEXT

    .bss (NOLOAD) : {
        . = ALIGN(4);
        _sbss = .;
        __bss_start__ = _sbss;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _ebss = .;
        __bss_end__ = _ebss;
        end = .;
        _end = .;
    } > AXIDATA
}
