"""SFWA bare-metal QEMU Cortex-M4F / Cortex-M7 cycle-counting benchmark toolkit."""

from .models import (
    CPU_MODEL_M4F,
    CPU_MODEL_M7,
    build_insn_table,
    classify_m4f,
    classify_m7_block,
)
from .profiles import PROFILES, TargetProfile, get_profile
from .runner import BenchmarkResult, RegionResult, build_plugin, compile_and_run, run_elf

__all__ = [
    "BenchmarkResult",
    "CPU_MODEL_M4F",
    "CPU_MODEL_M7",
    "PROFILES",
    "RegionResult",
    "TargetProfile",
    "build_insn_table",
    "build_plugin",
    "classify_m4f",
    "classify_m7_block",
    "compile_and_run",
    "get_profile",
    "run_elf",
]
