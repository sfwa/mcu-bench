"""Custom build_py hook to bundle non-Python target/plugin/include/cmake assets into wheels."""

from __future__ import annotations

from pathlib import Path
import shutil

from setuptools import setup
from setuptools.command.build_py import build_py as _build_py

ASSET_FILES: tuple[tuple[str, str], ...] = (
    ("include/mcu_bench.h", "include/mcu_bench.h"),
    ("target/startup_cortex_m.c", "target/startup_cortex_m.c"),
    ("target/mps2-an386.ld", "target/mps2-an386.ld"),
    ("target/mps2-an500.ld", "target/mps2-an500.ld"),
    ("plugin/mcu_bench_cycles.c", "plugin/mcu_bench_cycles.c"),
    ("plugin/qemu_plugin_abi.h", "plugin/qemu_plugin_abi.h"),
    ("cmake/McuBench.cmake", "cmake/McuBench.cmake"),
    ("cmake/toolchains/cortex-m4f.cmake", "cmake/toolchains/cortex-m4f.cmake"),
    ("cmake/toolchains/cortex-m7-dp.cmake", "cmake/toolchains/cortex-m7-dp.cmake"),
    ("cmake/toolchains/cortex-m7-sp.cmake", "cmake/toolchains/cortex-m7-sp.cmake"),
)


class build_py(_build_py):
    """Copy top-level C headers, linker scripts, plugin sources, and CMake modules into mcu_bench/_data."""

    def run(self) -> None:
        super().run()
        if getattr(self, "editable_mode", False):
            # Editable installs resolve assets directly from repo_root().
            return
        repo_root = Path(__file__).resolve().parent
        dest_root = Path(self.build_lib) / "mcu_bench" / "_data"
        for src_rel, dst_rel in ASSET_FILES:
            src = repo_root / src_rel
            if not src.is_file():
                continue
            dst = dest_root / dst_rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)


setup(cmdclass={"build_py": build_py})
