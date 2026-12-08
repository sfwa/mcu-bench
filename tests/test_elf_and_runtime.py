"""Unit and integration tests for pure-Python ELF parsing, Capstone parity, and managed runtime setup."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from mcu_bench.elf import resolve_elf_symbol  # noqa: E402
from mcu_bench.models import build_insn_table, has_capstone  # noqa: E402
from mcu_bench.profiles import data_root, get_profile  # noqa: E402
from mcu_bench.runner import build_plugin, resolve_symbol, run_elf  # noqa: E402
from mcu_bench.runtime import (  # noqa: E402
    clean_runtime,
    find_managed_plugin,
    find_managed_qemu,
    install_runtime,
    plugin_source_sha256,
    resolve_qemu,
)

HAS_GCC_AND_QEMU = all(
    shutil.which(t) is not None
    for t in ("arm-none-eabi-gcc", "arm-none-eabi-objdump", "arm-none-eabi-nm", "qemu-system-arm")
) and any(shutil.which(c) is not None for c in ("cc", "gcc", "clang"))


def _make_synthetic_arm_elf(sym_name: str, sym_addr: int) -> bytes:
    """Build a minimal valid ARM ELF32 file with .shstrtab, .strtab, and .symtab."""
    shstrtab = b"\x00.shstrtab\x00.strtab\x00.symtab\x00"
    strtab = b"\x00" + sym_name.encode("ascii") + b"\x00"
    # Two symbols: STN_UNDEF + target symbol (STT_FUNC=2, STB_GLOBAL=1 -> st_info=0x12, shndx=1)
    symtab = struct.pack("<IIIBBH", 0, 0, 0, 0, 0, 0) + struct.pack(
        "<IIIBBH", 1, sym_addr | 1, 4, 0x12, 0, 1
    )

    off_shstr = 52
    off_str = off_shstr + len(shstrtab)
    off_sym = (off_str + len(strtab) + 3) & ~3
    pad_sym = b"\x00" * (off_sym - (off_str + len(strtab)))
    off_shdr = off_sym + len(symtab)

    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x01\x01" + b"\x00" * 9,
        2,   # ET_EXEC
        40,  # EM_ARM
        1,   # EV_CURRENT
        0,   # e_entry
        0,   # e_phoff
        off_shdr,
        0,   # e_flags
        52,  # e_ehsize
        0,   # e_phentsize
        0,   # e_phnum
        40,  # e_shentsize
        4,   # e_shnum
        1,   # e_shstrndx
    )

    sh_null = struct.pack("<IIIIIIIIII", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sh_shstr = struct.pack("<IIIIIIIIII", 1, 3, 0, 0, off_shstr, len(shstrtab), 0, 0, 1, 0)
    sh_str = struct.pack("<IIIIIIIIII", 11, 3, 0, 0, off_str, len(strtab), 0, 0, 1, 0)
    sh_sym = struct.pack("<IIIIIIIIII", 19, 2, 0, 0, off_sym, len(symtab), 2, 1, 4, 16)

    return ehdr + shstrtab + strtab + pad_sym + symtab + sh_null + sh_shstr + sh_str + sh_sym


def _create_tar_gz(path: Path, files: dict[str, bytes]) -> str:
    with tarfile.open(path, "w:gz") as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            ti.mode = 0o755 if name.startswith("bin/") else 0o644
            tf.addfile(ti, io.BytesIO(data))
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestPurePythonElfAndRuntime(unittest.TestCase):
    def test_resolve_elf_symbol_synthetic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            elf = Path(td) / "mini.elf"
            elf.write_bytes(_make_synthetic_arm_elf("mcu_bench_region_start", 0x00001234))
            self.assertEqual(resolve_elf_symbol(elf, "mcu_bench_region_start"), 0x00001234)
            self.assertIsNone(resolve_elf_symbol(elf, "nonexistent_symbol"))
            self.assertEqual(resolve_symbol(elf, "mcu_bench_region_start"), 0x00001234)

    def test_data_root_contains_packaged_assets(self) -> None:
        dr = data_root()
        self.assertTrue((dr / "include" / "mcu_bench.h").is_file())
        self.assertTrue((dr / "target" / "startup_cortex_m.c").is_file())
        self.assertTrue((dr / "target" / "mps2-an386.ld").is_file())
        self.assertTrue((dr / "target" / "mps2-an500.ld").is_file())
        self.assertTrue((dr / "plugin" / "mcu_bench_cycles.c").is_file())
        self.assertTrue((dr / "plugin" / "qemu_plugin_abi.h").is_file())

    def test_install_runtime_verify_and_resolve(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            archive = tdp / "runtime.tar.gz"
            src_sha = plugin_source_sha256()
            manifest = json.dumps({
                "runtime_tag": "v0.2.0-test",
                "plugin_api_version": 2,
                "plugin_src_sha256": src_sha,
            }).encode("utf-8")
            good_sha = _create_tar_gz(archive, {
                "bin/qemu-system-arm": b"#!/bin/sh\necho 'QEMU emulator version 9.2.4'\n",
                "plugin/libmcu_bench_cycles.so": b"FAKEPLUGIN",
                "manifest.json": manifest,
            })

            old_home = os.environ.get("MCU_BENCH_HOME")
            old_qemu = os.environ.get("MCU_BENCH_QEMU")
            os.environ["MCU_BENCH_HOME"] = str(tdp / "cache")
            os.environ.pop("MCU_BENCH_QEMU", None)
            try:
                # Wrong checksum must fail cleanly
                with self.assertRaises(RuntimeError):
                    install_runtime(tag="v0.2.0-test", from_archive=archive, sha256="0" * 64)

                # Correct checksum installs and resolves automatically
                rt_dir = install_runtime(tag="v0.2.0-test", from_archive=archive, sha256=good_sha)
                managed_qemu = find_managed_qemu(tag="v0.2.0-test")
                self.assertEqual(managed_qemu, rt_dir / "bin" / "qemu-system-arm")
                self.assertEqual(resolve_qemu(), str(managed_qemu))

                prebuilt = find_managed_plugin(managed_qemu, require_source_match=True)
                self.assertEqual(
                    prebuilt.resolve() if prebuilt else None,
                    (rt_dir / "plugin" / "libmcu_bench_cycles.so").resolve(),
                )

                # Mutating manifest source hash invalidates strict match
                (rt_dir / "manifest.json").write_text(
                    json.dumps({"plugin_src_sha256": "deadbeef"}), encoding="utf-8"
                )
                self.assertIsNone(find_managed_plugin(managed_qemu, require_source_match=True))
                prebuilt_relaxed = find_managed_plugin(managed_qemu, require_source_match=False)
                self.assertEqual(
                    prebuilt_relaxed.resolve() if prebuilt_relaxed else None,
                    (rt_dir / "plugin" / "libmcu_bench_cycles.so").resolve(),
                )

                removed = clean_runtime(tag="v0.2.0-test")
                self.assertEqual(removed, [rt_dir])
                self.assertIsNone(find_managed_qemu(tag="v0.2.0-test"))
            finally:
                if old_home is None:
                    os.environ.pop("MCU_BENCH_HOME", None)
                else:
                    os.environ["MCU_BENCH_HOME"] = old_home
                if old_qemu is not None:
                    os.environ["MCU_BENCH_QEMU"] = old_qemu

    def test_install_runtime_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            bad_archive = tdp / "evil.tar.gz"
            with tarfile.open(bad_archive, "w:gz") as tf:
                ti = tarfile.TarInfo(name="../escape.txt")
                ti.size = 4
                tf.addfile(ti, io.BytesIO(b"nope"))
            with self.assertRaises(RuntimeError):
                install_runtime(
                    tag="v0.2.0-bad",
                    from_archive=bad_archive,
                    verify=False,
                    dest=tdp / "dest",
                )


@unittest.skipUnless(HAS_GCC_AND_QEMU, "Requires arm-none-eabi-gcc and qemu-system-arm on PATH")
class TestSelfContainedRun(unittest.TestCase):
    def _compile_dot_product(self, out_elf: Path, profile_name: str) -> None:
        profile = get_profile(profile_name)
        dr = data_root()
        subprocess.run(
            [
                "arm-none-eabi-gcc", "-std=c99", *profile.arch_flags,
                "-O2", "-DNDEBUG", "-fno-math-errno",
                "-ffunction-sections", "-fdata-sections",
                f"-I{dr / 'include'}",
                "-T", str(profile.linker_script),
                "--specs=nosys.specs",
                "-Wl,--gc-sections",
                str(dr / "target" / "startup_cortex_m.c"),
                str(ROOT / "examples" / "dot_product.c"),
                "-lm", "-o", str(out_elf),
            ],
            check=True,
        )

    def test_pure_python_elf_symbol_matches_nm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            elf = Path(td) / "dot_m7.elf"
            self._compile_dot_product(elf, "cortex-m7-dp")
            for sym in ("mcu_bench_region_start", "mcu_bench_region_stop", "Reset_Handler"):
                py_addr = resolve_symbol(elf, sym, nm=None)
                nm_addr = resolve_symbol(elf, sym, nm="arm-none-eabi-nm")
                self.assertIsNotNone(py_addr)
                self.assertEqual(py_addr, nm_addr, f"Symbol mismatch for {sym}")

    @unittest.skipUnless(has_capstone(), "Requires capstone Python package")
    def test_capstone_matches_objdump_and_runs_with_empty_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            for prof in ("cortex-m4f", "cortex-m7-dp"):
                elf = tdp / f"dot_{prof}.elf"
                self._compile_dot_product(elf, prof)
                res_cs = run_elf(elf, profile_name=prof, objdump=None, nm=None)
                res_od = run_elf(
                    elf,
                    profile_name=prof,
                    objdump="arm-none-eabi-objdump",
                    nm="arm-none-eabi-nm",
                )
                self.assertEqual(len(res_cs.regions), len(res_od.regions))
                for rc, ro in zip(res_cs.regions, res_od.regions):
                    self.assertEqual(rc.name, ro.name)
                    self.assertEqual(rc.insns, ro.insns)
                    self.assertEqual(rc.cycles, ro.cycles)
                    self.assertEqual(rc.cycles_min, ro.cycles_min)
                    self.assertEqual(rc.cycles_max, ro.cycles_max)

            # Now prove 100% self-contained execution with PATH="" (no arm-none-eabi-*, no cc, no system qemu)
            real_qemu = shutil.which("qemu-system-arm")
            assert real_qemu is not None
            built_plugin = build_plugin(tdp / "libmcu_bench_cycles.so", qemu=real_qemu, force=True)

            # Stage a managed runtime archive pointing at the local qemu binary + prebuilt plugin
            wrapper = f"#!/bin/sh\nexec \"{real_qemu}\" \"$@\"\n".encode("utf-8")
            archive = tdp / "local_runtime.tar.gz"
            sha = _create_tar_gz(archive, {
                "bin/qemu-system-arm": wrapper,
                "plugin/libmcu_bench_cycles.so": built_plugin.read_bytes(),
                "manifest.json": json.dumps({
                    "runtime_tag": "v0.2.0-self",
                    "plugin_api_version": 2,
                    "plugin_src_sha256": plugin_source_sha256(),
                }).encode("utf-8"),
            })

            old_env = dict(os.environ)
            try:
                os.environ["MCU_BENCH_HOME"] = str(tdp / "home")
                os.environ.pop("MCU_BENCH_QEMU", None)
                os.environ.pop("MCU_BENCH_PLUGIN", None)
                install_runtime(tag="v0.2.0-self", from_archive=archive, sha256=sha)
                os.environ["PATH"] = ""

                elf_m7 = tdp / "dot_cortex-m7-dp.elf"
                res_iso = run_elf(elf_m7, profile_name="cortex-m7-dp")
                self.assertEqual(res_iso.exit_code, 0)
                self.assertEqual(len(res_iso.regions), 4)
                tbl_info = build_insn_table(elf_m7, tdp / "t.bin", model="cortex-m7")
                self.assertEqual(tbl_info["disassembler"], "capstone")
            finally:
                os.environ.clear()
                os.environ.update(old_env)


if __name__ == "__main__":
    unittest.main()
