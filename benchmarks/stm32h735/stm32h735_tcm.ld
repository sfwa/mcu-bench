/*
 * Copyright (c) 2026 SFWA Contributors
 * SPDX-License-Identifier: MIT
 *
 * Bare-metal RAM-only linker script for STM32H735G-DK hardware validation.
 * Executes code from zero-wait-state ITCM (0x00000000, 64 KB) and stores
 * data/BSS/stack in zero-wait-state DTCM (0x20000000, 128 KB).
 *
 * Non-destructive: never writes to internal Flash (0x08000000).
 */
ENTRY(Reset_Handler)

MEMORY {
    ITCM (rwx) : ORIGIN = 0x00000000, LENGTH = 64K
    DTCM (rwx) : ORIGIN = 0x20000000, LENGTH = 128K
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
    } > ITCM

    .ARM.exidx : {
        __exidx_start = .;
        *(.ARM.exidx*)
        __exidx_end = .;
    } > ITCM

    /* Fixed-address DTCM mailbox read by the host over SWD after halt. */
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
    } > DTCM AT > ITCM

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
    } > DTCM

    ASSERT(_ebss <= _sstack, "DTCM BSS/data overlaps painted stack")
}
