"""Target profiles for bare-metal QEMU Cortex-M4F and Cortex-M7 benchmarking."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


def repo_root() -> Path:
    """Return the root directory of a git/source checkout."""
    return Path(__file__).resolve().parent.parent.parent


def data_root() -> Path:
    """Return the directory containing include/, target/, plugin/, and cmake/ assets.

    In a built wheel installed into site-packages, assets live under
    `mcu_bench/_data/`. In an editable install or source checkout, assets live
    at the repository root.
    """
    pkg_data = Path(__file__).resolve().parent / "_data"
    if (pkg_data / "target").is_dir():
        return pkg_data
    return repo_root()


@dataclass(frozen=True)
class TargetProfile:
    name: str
    description: str
    qemu_machine: str
    qemu_cpu: str
    cycle_model: str
    default_mhz: float
    linker_script_rel: str
    arch_flags: tuple[str, ...]

    @property
    def linker_script(self) -> Path:
        return data_root() / self.linker_script_rel


PROFILES: dict[str, TargetProfile] = {
    "cortex-m4f": TargetProfile(
        name="cortex-m4f",
        description="Arm Cortex-M4F (FPv4-SP-D16 single-precision FPU, QEMU mps2-an386)",
        qemu_machine="mps2-an386",
        qemu_cpu="cortex-m4",
        cycle_model="cortex-m4f",
        default_mhz=168.0,
        linker_script_rel="target/mps2-an386.ld",
        arch_flags=(
            "-mcpu=cortex-m4",
            "-mthumb",
            "-mfpu=fpv4-sp-d16",
            "-mfloat-abi=hard",
        ),
    ),
    "cortex-m7-dp": TargetProfile(
        name="cortex-m7-dp",
        description="Arm Cortex-M7 (FPv5-D16 single+double-precision FPU, QEMU mps2-an500)",
        qemu_machine="mps2-an500",
        qemu_cpu="cortex-m7",
        cycle_model="cortex-m7",
        default_mhz=480.0,
        linker_script_rel="target/mps2-an500.ld",
        arch_flags=(
            "-mcpu=cortex-m7",
            "-mthumb",
            "-mfpu=fpv5-d16",
            "-mfloat-abi=hard",
        ),
    ),
    "cortex-m7-sp": TargetProfile(
        name="cortex-m7-sp",
        description="Arm Cortex-M7 (FPv5-SP-D16 single-precision FPU, QEMU mps2-an500)",
        qemu_machine="mps2-an500",
        qemu_cpu="cortex-m7",
        cycle_model="cortex-m7",
        default_mhz=216.0,
        linker_script_rel="target/mps2-an500.ld",
        arch_flags=(
            "-mcpu=cortex-m7",
            "-mthumb",
            "-mfpu=fpv5-sp-d16",
            "-mfloat-abi=hard",
        ),
    ),
}

# Convenient short aliases
PROFILE_ALIASES: dict[str, str] = {
    "m4": "cortex-m4f",
    "m4f": "cortex-m4f",
    "cortex-m4": "cortex-m4f",
    "m7": "cortex-m7-dp",
    "cortex-m7": "cortex-m7-dp",
    "m7-dp": "cortex-m7-dp",
    "m7-sp": "cortex-m7-sp",
}


def get_profile(name: str) -> TargetProfile:
    key = PROFILE_ALIASES.get(name.lower(), name.lower())
    if key not in PROFILES:
        valid = ", ".join(sorted(PROFILES))
        raise ValueError(f"Unknown target profile {name!r} (valid: {valid})")
    return PROFILES[key]
