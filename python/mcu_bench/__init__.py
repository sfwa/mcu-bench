"""SFWA bare-metal QEMU Cortex-M4F / Cortex-M7 cycle-counting benchmark toolkit."""

from ._version import __version__
from .elf import resolve_elf_symbol
from .models import (
    CPU_MODEL_M4F,
    CPU_MODEL_M7,
    build_insn_table,
    classify_m4f,
    classify_m7_block,
)
from .profiles import PROFILES, TargetProfile, data_root, get_profile
from .runner import BenchmarkResult, RegionResult, build_plugin, compile_and_run, run_elf
from .runtime import install_runtime, resolve_qemu

__all__ = [
    "BenchmarkResult",
    "CPU_MODEL_M4F",
    "CPU_MODEL_M7",
    "PROFILES",
    "RegionResult",
    "TargetProfile",
    "__version__",
    "build_insn_table",
    "build_plugin",
    "classify_m4f",
    "classify_m7_block",
    "compile_and_run",
    "data_root",
    "get_profile",
    "install_runtime",
    "resolve_elf_symbol",
    "resolve_qemu",
    "run_elf",
]
