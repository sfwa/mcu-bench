"""Command-line interface for sfwa/mcu-bench."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from ._version import __version__
from .models import build_insn_table
from .profiles import PROFILES, get_profile
from .runner import (
    build_plugin,
    check_toolchain,
    compile_and_run,
    detect_qemu_plugin_version,
    run_elf,
    write_reports,
)
from .runtime import (
    clean_runtime,
    default_runtime_tag,
    detect_host_platform,
    install_runtime,
    managed_runtime_dir,
    runtime_cache_root,
)


def _cmd_profiles(_args: argparse.Namespace) -> int:
    for p in PROFILES.values():
        print(f"{p.name:<14} machine={p.qemu_machine:<11} cpu={p.qemu_cpu:<10} "
              f"model={p.cycle_model:<11} default={p.default_mhz:g} MHz")
        print(f"               flags={' '.join(p.arch_flags)}")
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    if args.clean:
        removed = clean_runtime(all_versions=args.all, tag=args.tag)
        if removed:
            for p in removed:
                print(f"Removed {p}")
        else:
            print("No cached QEMU runtime found to remove.")
        return 0

    if args.status:
        info = check_toolchain()
        qemu = info["qemu-system-arm"]
        api_ver = detect_qemu_plugin_version(qemu) if qemu else None
        print(f"sfwa-mcu-bench {__version__}")
        print(f"  Host platform:     {detect_host_platform()}")
        print(f"  Runtime cache:     {runtime_cache_root()}")
        print(f"  Default tag:       {default_runtime_tag()}")
        print(f"  Expected rt dir:   {managed_runtime_dir(tag=args.tag)}")
        print(f"  Assets root:       {info['data_root']}")
        print(f"  Managed QEMU:      {info['managed_qemu'] or 'not installed (run `mcu-bench setup`)'}")
        print(f"  Active QEMU:       {qemu or 'missing'}" + (f" (plugin API v{api_ver})" if api_ver else ""))
        print(f"  Prebuilt plugin:   {info['prebuilt_plugin'] or 'none (will compile on demand)'}")
        print(f"  ELF symbol reader: {info['elf_reader']}")
        print(f"  Disassembler:      {info['disassembler'] or 'missing'}")
        print(f"  Host C compiler:   {info['cc'] or 'not found'}")
        print(f"  arm-none-eabi-gcc: {info['arm-none-eabi-gcc'] or 'not found (only required for `mcu-bench bench`)'}")
        return 0

    rt_dir = install_runtime(
        tag=args.tag,
        url=args.url,
        from_archive=args.from_archive,
        sha256=args.sha256,
        verify=not args.no_verify,
        force=args.force,
        dest=args.dest,
    )
    qemu_bin = rt_dir / "bin" / ("qemu-system-arm.exe" if sys.platform == "win32" else "qemu-system-arm")
    api_ver = detect_qemu_plugin_version(str(qemu_bin))
    print(f"Installed minimal QEMU runtime to {rt_dir}")
    print(f"  qemu-system-arm: {qemu_bin} (plugin API v{api_ver})")
    plugin_dir = rt_dir / "plugin"
    if plugin_dir.is_dir():
        for p in sorted(plugin_dir.iterdir()):
            print(f"  prebuilt plugin: {p}")
    return 0


def _cmd_build_plugin(args: argparse.Namespace) -> int:
    path = build_plugin(args.out, cc=args.cc, qemu=args.qemu, force=args.force)
    print(path)
    return 0


def _cmd_build_table(args: argparse.Namespace) -> int:
    info = build_insn_table(
        args.elf,
        args.out,
        model=args.model,
        objdump=args.objdump,
    )
    print(
        f"Wrote {args.out}: model={info['model']} disasm={info['disassembler']} "
        f"insns={info['instructions']} range=[0x{info['base_addr']:x}, 0x{info['max_addr']:x}] "
        f"size={info['table_bytes']} B"
    )
    return 0


def _emit_result(res, args: argparse.Namespace) -> None:
    write_reports(res, json_path=args.json, md_path=args.md, csv_path=args.csv)
    if args.format == "json":
        print(json.dumps(res.to_dict(), indent=2))
    elif args.format == "markdown":
        print(res.format_markdown())
    elif args.format == "csv":
        print(res.format_csv(), end="")
    else:
        print(res.format_table())
    if args.show_raw:
        print("\n--- Raw QEMU output ---")
        print(res.raw_output)


def _cmd_run(args: argparse.Namespace) -> int:
    res = run_elf(
        args.elf,
        profile_name=args.profile,
        mhz=args.mhz,
        plugin_path=args.plugin,
        start_symbol=args.start_symbol,
        stop_symbol=args.stop_symbol,
        whole_program=args.whole,
        qemu=args.qemu,
        objdump=args.objdump,
        nm=args.nm,
        cc=args.cc,
        timeout=args.timeout,
    )
    _emit_result(res, args)
    return 0


def _cmd_bench(args: argparse.Namespace) -> int:
    res = compile_and_run(
        args.sources,
        profile_name=args.profile,
        mhz=args.mhz,
        include_dirs=args.inc,
        cflags=args.cflag,
        cxxflags=args.cxxflag,
        ldflags=args.ldflag,
        defines=args.define,
        rdimon=not args.no_rdimon,
        trap_div_zero=args.trap_div_zero,
        trap_unaligned=args.trap_unaligned,
        opt=args.opt,
        out_elf=args.save_elf,
        plugin_path=args.plugin,
        qemu=args.qemu,
        objdump=args.objdump,
        nm=args.nm,
        cc=args.cc,
        timeout=args.timeout,
    )
    _emit_result(res, args)
    return 0


def _add_output_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--profile", "-p", default="cortex-m4f", help="Target profile (cortex-m4f, cortex-m7-dp, cortex-m7-sp)")
    p.add_argument("--mhz", type=float, default=None, help="Override assumed CPU clock frequency in MHz")
    p.add_argument("--plugin", default=None, help="Path to prebuilt libmcu_bench_cycles.so")
    p.add_argument("--format", choices=("table", "markdown", "json", "csv"), default="table")
    p.add_argument("--json", default=None, help="Write JSON results to file")
    p.add_argument("--md", default=None, help="Write Markdown table to file")
    p.add_argument("--csv", default=None, help="Write CSV results to file")
    p.add_argument("--show-raw", action="store_true", help="Print raw QEMU output")
    p.add_argument("--qemu", default=None, help="Path to qemu-system-arm (default: managed setup runtime or PATH)")
    p.add_argument("--objdump", default=None, help="Path to objdump (default: built-in Capstone, else arm-none-eabi-objdump)")
    p.add_argument("--nm", default=None, help="Path to nm (default: built-in pure-Python ELF32 reader)")
    p.add_argument("--cc", default=None, help="Host C compiler (default: auto-detect cc/gcc/clang)")
    p.add_argument("--timeout", type=float, default=120.0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcu-bench",
        description="Bare-metal QEMU Cortex-M4F / Cortex-M7 cycle-counting benchmark runner",
    )
    parser.add_argument("--version", action="version", version=f"sfwa-mcu-bench {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_setup = sub.add_parser(
        "setup",
        help="Download and install the managed minimal QEMU + prebuilt TCG plugin runtime",
    )
    p_setup.add_argument("--tag", default=None, help=f"GitHub release tag (default: {default_runtime_tag()})")
    p_setup.add_argument("--url", default=None, help="Direct download URL for the runtime .tar.gz archive")
    p_setup.add_argument("--from-archive", type=Path, default=None, help="Install from a local .tar.gz archive (offline)")
    p_setup.add_argument("--sha256", default=None, help="Expected SHA-256 hex digest of the archive")
    p_setup.add_argument("--no-verify", action="store_true", help="Skip SHA-256 verification")
    p_setup.add_argument("--force", action="store_true", help="Reinstall even if already cached")
    p_setup.add_argument("--dest", type=Path, default=None, help="Override installation directory")
    p_setup.add_argument("--status", action="store_true", help="Show active QEMU, plugin, disassembler, and toolchain status")
    p_setup.add_argument("--clean", action="store_true", help="Remove cached managed QEMU runtime")
    p_setup.add_argument("--all", action="store_true", help="With --clean, remove all cached runtime versions")
    p_setup.set_defaults(func=_cmd_setup)

    p_prof = sub.add_parser("profiles", help="List built-in Cortex-M target profiles")
    p_prof.set_defaults(func=_cmd_profiles)

    p_plug = sub.add_parser("build-plugin", help="Compile the QEMU TCG cycle-counting plugin")
    p_plug.add_argument("--out", "-o", default=None, help="Output .so path")
    p_plug.add_argument("--cc", default=None, help="Host C compiler (default: auto-detect cc/gcc/clang)")
    p_plug.add_argument("--qemu", default=None, help="Path to qemu-system-arm for API version detection")
    p_plug.add_argument("--force", action="store_true", help="Force rebuild")
    p_plug.set_defaults(func=_cmd_build_plugin)

    p_tbl = sub.add_parser("build-table", help="Build a binary instruction cycle table from an ARM ELF")
    p_tbl.add_argument("--model", "-m", default="cortex-m4f", choices=("cortex-m4f", "cortex-m7"))
    p_tbl.add_argument("--objdump", default=None, help="Path to objdump (default: built-in Capstone, else arm-none-eabi-objdump)")
    p_tbl.add_argument("elf", type=Path)
    p_tbl.add_argument("out", type=Path)
    p_tbl.set_defaults(func=_cmd_build_table)

    p_run = sub.add_parser("run", help="Run a prebuilt bare-metal ARM ELF on QEMU with cycle counting")
    _add_output_flags(p_run)
    p_run.add_argument("--start-symbol", default="mcu_bench_region_start")
    p_run.add_argument("--stop-symbol", default="mcu_bench_region_stop")
    p_run.add_argument("--whole", action="store_true", help="Count entire program instead of start/stop markers")
    p_run.add_argument("elf", type=Path)
    p_run.set_defaults(func=_cmd_run)

    p_bench = sub.add_parser("bench", help="Compile C/C++ sources for Cortex-M and run benchmark on QEMU")
    _add_output_flags(p_bench)
    p_bench.add_argument("-I", "--inc", action="append", default=[], help="Include directory (repeatable)")
    p_bench.add_argument("-D", "--define", action="append", default=[], help="Preprocessor macro (repeatable)")
    p_bench.add_argument("--cflag", action="append", default=[], help="Extra C compiler flag (repeatable)")
    p_bench.add_argument("--cxxflag", action="append", default=[], help="Extra C++ compiler flag (repeatable)")
    p_bench.add_argument("--ldflag", action="append", default=[], help="Extra linker flag (repeatable)")
    p_bench.add_argument("--opt", default="-O2", help="Optimization level (default: -O2)")
    p_bench.add_argument("--no-rdimon", action="store_true", help="Link with --specs=nosys.specs instead of rdimon")
    p_bench.add_argument("--trap-div-zero", action="store_true")
    p_bench.add_argument("--trap-unaligned", action="store_true")
    p_bench.add_argument("--save-elf", default=None, help="Keep linked ELF at this path")
    p_bench.add_argument("sources", nargs="+", type=Path)
    p_bench.set_defaults(func=_cmd_bench)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
