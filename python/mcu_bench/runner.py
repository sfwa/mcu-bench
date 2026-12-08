"""Host runner for building the TCG plugin, compiling benchmarks, and running QEMU."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import csv
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .elf import resolve_elf_symbol
from .models import build_insn_table, has_capstone
from .profiles import TargetProfile, data_root, get_profile
from .runtime import find_managed_plugin, find_managed_qemu, resolve_qemu

LABEL_RE = re.compile(
    r"\[MCU_BENCH_LABEL\]\s+region=(\d+)\s+iters=(\d+)\s+name=(.+)$"
)
METRIC_RE = re.compile(
    r"\[MCU_BENCH\]\s+model=(\S+)\s+region=(\d+)\s+insns=(\d+)\s+cycles=(\d+)"
    r"(?:\s+cmin=(\d+)\s+cmax=(\d+))?"
    r"\s+ipc=([0-9.]+)\s+dual=(\d+)\s+fp=(\d+)\s+fp64=(\d+)\s+divsqrt=(\d+)"
    r"\s+ldst=(\d+)\s+br=(\d+)\s+brtaken=(\d+)\s+brmisp=(\d+)"
)
EXIT_RE = re.compile(r"\[MCU_BENCH_EXIT\]\s+exit=(-?\d+)\s+stack_hwm=(\d+)")
FAULT_RE = re.compile(r"\[MCU_BENCH_FAULT\]\s+(.+)$")


@dataclass
class RegionResult:
    region: int
    name: str
    iters: int
    model: str
    insns: int
    cycles: int
    cycles_min: int
    cycles_max: int
    ipc: float
    dual_issued: int
    fp_insns: int
    fp64_insns: int
    divsqrt_insns: int
    ldst_insns: int
    branches: int
    br_taken: int
    br_mispredict: int
    mhz: float

    @property
    def insns_per_iter(self) -> float:
        return self.insns / max(1, self.iters)

    @property
    def cycles_per_iter(self) -> float:
        return self.cycles / max(1, self.iters)

    @property
    def cycles_min_per_iter(self) -> float:
        return self.cycles_min / max(1, self.iters)

    @property
    def cycles_max_per_iter(self) -> float:
        return self.cycles_max / max(1, self.iters)

    @property
    def us_per_iter(self) -> float:
        return self.cycles_per_iter / self.mhz if self.mhz > 0 else 0.0

    @property
    def us_min_per_iter(self) -> float:
        return self.cycles_min_per_iter / self.mhz if self.mhz > 0 else 0.0

    @property
    def us_max_per_iter(self) -> float:
        return self.cycles_max_per_iter / self.mhz if self.mhz > 0 else 0.0

    def to_dict(self) -> dict[str, object]:
        d = asdict(self)
        d["insns_per_iter"] = round(self.insns_per_iter, 2)
        d["cycles_per_iter"] = round(self.cycles_per_iter, 2)
        d["cycles_min_per_iter"] = round(self.cycles_min_per_iter, 2)
        d["cycles_max_per_iter"] = round(self.cycles_max_per_iter, 2)
        d["us_per_iter"] = round(self.us_per_iter, 4)
        d["us_min_per_iter"] = round(self.us_min_per_iter, 4)
        d["us_max_per_iter"] = round(self.us_max_per_iter, 4)
        return d


@dataclass
class BenchmarkResult:
    profile: str
    qemu_machine: str
    qemu_cpu: str
    cycle_model: str
    mhz: float
    elf: str
    exit_code: int
    stack_hwm_bytes: int | None
    regions: list[RegionResult]
    raw_output: str

    def to_dict(self) -> dict[str, object]:
        return {
            "profile": self.profile,
            "qemu_machine": self.qemu_machine,
            "qemu_cpu": self.qemu_cpu,
            "cycle_model": self.cycle_model,
            "mhz": self.mhz,
            "elf": self.elf,
            "exit_code": self.exit_code,
            "stack_hwm_bytes": self.stack_hwm_bytes,
            "regions": [r.to_dict() for r in self.regions],
        }

    def format_table(self) -> str:
        lines = [
            f"Target: {self.profile} ({self.qemu_machine} / {self.qemu_cpu}, "
            f"model={self.cycle_model}, clock={self.mhz:g} MHz)"
        ]
        if self.stack_hwm_bytes is not None:
            lines.append(f"Guest exit: {self.exit_code} | Stack HWM: {self.stack_hwm_bytes} B")
        lines.append("")
        hdr = (
            f"{'Region':<28} {'Iters':>6} {'Insns/op':>10} {'Cyc/op':>10} "
            f"{'Min..Max':>17} {'IPC':>6} {'us/op':>9} {'FP/op':>8} {'FP64/op':>8} {'DivSq':>6}"
        )
        lines.append(hdr)
        lines.append("-" * len(hdr))
        for r in self.regions:
            rng = f"{r.cycles_min_per_iter:.1f}..{r.cycles_max_per_iter:.1f}"
            lines.append(
                f"{r.name:<28} {r.iters:>6d} {r.insns_per_iter:>10.1f} "
                f"{r.cycles_per_iter:>10.1f} {rng:>17} {r.ipc:>6.2f} {r.us_per_iter:>9.2f} "
                f"{r.fp_insns / max(1, r.iters):>8.1f} "
                f"{r.fp64_insns / max(1, r.iters):>8.1f} {r.divsqrt_insns:>6d}"
            )
        return "\n".join(lines)

    def format_markdown(self) -> str:
        lines = [
            f"| Region | Iters | Insns/op | Cycles/op | Cycles [Min..Max] | IPC | µs/op @ {self.mhz:g} MHz | FP/op | FP64/op | Dual-issued | Br Misp |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for r in self.regions:
            lines.append(
                f"| `{r.name}` | {r.iters} | {r.insns_per_iter:,.1f} | "
                f"{r.cycles_per_iter:,.1f} | {r.cycles_min_per_iter:,.1f}..{r.cycles_max_per_iter:,.1f} | "
                f"{r.ipc:.2f} | {r.us_per_iter:,.2f} | "
                f"{r.fp_insns / max(1, r.iters):,.1f} | {r.fp64_insns / max(1, r.iters):,.1f} | "
                f"{r.dual_issued:,} | {r.br_mispredict:,} |"
            )
        return "\n".join(lines)

    def format_csv(self) -> str:
        buf = io.StringIO()
        fields = [
            "region", "name", "iters", "model", "mhz", "insns",
            "cycles", "cycles_min", "cycles_max",
            "insns_per_iter", "cycles_per_iter", "cycles_min_per_iter", "cycles_max_per_iter",
            "us_per_iter", "us_min_per_iter", "us_max_per_iter", "ipc",
            "dual_issued", "fp_insns", "fp64_insns", "divsqrt_insns",
            "ldst_insns", "branches", "br_taken", "br_mispredict",
        ]
        writer = csv.DictWriter(buf, fieldnames=fields)
        writer.writeheader()
        for r in self.regions:
            writer.writerow(r.to_dict())
        return buf.getvalue()


def default_host_cc() -> str | None:
    for cand in ("cc", "gcc", "clang"):
        found = shutil.which(cand)
        if found:
            return found
    return None


def detect_qemu_plugin_version(qemu: str | None = None) -> int:
    """Return the TCG plugin API version required by `qemu` (2 for QEMU >= 9, else 1)."""
    qemu_bin = qemu
    if qemu_bin is None:
        try:
            qemu_bin = resolve_qemu()
        except RuntimeError:
            return 1
    try:
        out = subprocess.check_output([qemu_bin, "--version"], text=True, stderr=subprocess.STDOUT)
    except (OSError, subprocess.SubprocessError):
        return 1
    m = re.search(r"version\s+(\d+)\.", out)
    if m and int(m.group(1)) >= 9:
        return 2
    return 1


def build_plugin(
    out_path: str | Path | None = None,
    *,
    cc: str | None = None,
    qemu: str | None = None,
    plugin_api_version: int | None = None,
    force: bool = False,
) -> Path:
    """Compile plugin/mcu_bench_cycles.c into a host shared library."""
    compiler = cc or default_host_cc()
    if not compiler:
        raise RuntimeError(
            "No host C compiler (cc/gcc/clang) found to compile the QEMU TCG plugin. "
            "Run 'mcu-bench setup' to install a prebuilt plugin alongside minimal QEMU, "
            "or install a host C compiler / pass --plugin."
        )
    api_ver = plugin_api_version if plugin_api_version is not None else detect_qemu_plugin_version(qemu)
    src_dir = data_root() / "plugin"
    src = src_dir / "mcu_bench_cycles.c"
    hdr = src_dir / "qemu_plugin_abi.h"
    if out_path is None:
        cache_dir = Path(tempfile.gettempdir()) / "sfwa-mcu-bench"
        cache_dir.mkdir(parents=True, exist_ok=True)
        out = cache_dir / f"libmcu_bench_cycles_v{api_ver}.so"
    else:
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)

    if (
        not force
        and out.is_file()
        and out.stat().st_mtime >= max(src.stat().st_mtime, hdr.stat().st_mtime)
    ):
        return out

    cmd = [
        compiler, "-O2", "-Wall", "-Wextra", "-Werror", "-std=c11",
        f"-DMCU_BENCH_QEMU_PLUGIN_VERSION={api_ver}",
        "-shared", "-fPIC",
    ]
    if sys.platform == "darwin":
        cmd.extend(["-undefined", "dynamic_lookup"])
    cmd.extend([str(src), "-o", str(out)])
    subprocess.run(cmd, check=True)
    return out


def resolve_plugin(
    plugin_path: str | Path | None = None,
    *,
    qemu_path: str,
    cc: str | None = None,
) -> Path:
    """Resolve the TCG plugin shared library for `qemu_path`.

    Priority:
      1. Explicit `--plugin` argument or `MCU_BENCH_PLUGIN` env var
      2. Prebuilt plugin bundled with a managed QEMU runtime (when source hash matches)
      3. Locally compiled plugin built from packaged C sources
      4. Fallback to bundled prebuilt plugin if no host C compiler is installed
    """
    if plugin_path:
        return Path(plugin_path)
    env_plugin = os.environ.get("MCU_BENCH_PLUGIN")
    if env_plugin:
        return Path(env_plugin)

    managed = find_managed_plugin(qemu_path, require_source_match=True)
    if managed is not None:
        return managed

    if cc or default_host_cc():
        return build_plugin(cc=cc, qemu=qemu_path)

    managed_any = find_managed_plugin(qemu_path, require_source_match=False)
    if managed_any is not None:
        return managed_any

    return build_plugin(cc=cc, qemu=qemu_path)


def resolve_symbol(elf_path: str | Path, symbol: str, nm: str | None = None) -> int | None:
    """Look up a symbol address in an ARM ELF binary (pure-Python ELF32 or external `nm`)."""
    if nm is None:
        return resolve_elf_symbol(elf_path, symbol)
    out = subprocess.check_output([nm, str(elf_path)], text=True)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == symbol:
            return int(parts[0], 16) & ~1
    return None


def parse_qemu_output(
    output: str,
    *,
    profile: TargetProfile,
    mhz: float,
    elf_path: str | Path,
    qemu_rc: int,
) -> BenchmarkResult:
    labels: dict[int, tuple[str, int]] = {}
    regions: list[RegionResult] = []
    guest_exit: int | None = None
    stack_hwm: int | None = None

    for raw_line in output.splitlines():
        line = raw_line.strip()
        lm = LABEL_RE.search(line)
        if lm:
            labels[int(lm.group(1))] = (lm.group(3).strip(), max(1, int(lm.group(2))))
            continue
        mm = METRIC_RE.search(line)
        if mm:
            reg = int(mm.group(2))
            name, iters = labels.get(reg, (f"region_{reg}", 1))
            cyc = int(mm.group(4))
            cmin = int(mm.group(5)) if mm.group(5) is not None else cyc
            cmax = int(mm.group(6)) if mm.group(6) is not None else cyc
            regions.append(
                RegionResult(
                    region=reg,
                    name=name,
                    iters=iters,
                    model=mm.group(1),
                    insns=int(mm.group(3)),
                    cycles=cyc,
                    cycles_min=cmin,
                    cycles_max=cmax,
                    ipc=float(mm.group(7)),
                    dual_issued=int(mm.group(8)),
                    fp_insns=int(mm.group(9)),
                    fp64_insns=int(mm.group(10)),
                    divsqrt_insns=int(mm.group(11)),
                    ldst_insns=int(mm.group(12)),
                    branches=int(mm.group(13)),
                    br_taken=int(mm.group(14)),
                    br_mispredict=int(mm.group(15)),
                    mhz=mhz,
                )
            )
            continue
        em = EXIT_RE.search(line)
        if em:
            guest_exit = int(em.group(1))
            stack_hwm = int(em.group(2))
            continue

    return BenchmarkResult(
        profile=profile.name,
        qemu_machine=profile.qemu_machine,
        qemu_cpu=profile.qemu_cpu,
        cycle_model=profile.cycle_model,
        mhz=mhz,
        elf=str(elf_path),
        exit_code=guest_exit if guest_exit is not None else qemu_rc,
        stack_hwm_bytes=stack_hwm,
        regions=regions,
        raw_output=output,
    )


def run_elf(
    elf_path: str | Path,
    *,
    profile_name: str = "cortex-m4f",
    mhz: float | None = None,
    plugin_path: str | Path | None = None,
    start_symbol: str = "mcu_bench_region_start",
    stop_symbol: str = "mcu_bench_region_stop",
    whole_program: bool = False,
    qemu: str | None = None,
    objdump: str | None = None,
    nm: str | None = None,
    cc: str | None = None,
    timeout: float = 120.0,
) -> BenchmarkResult:
    """Build cycle table for `elf_path`, execute on QEMU with TCG plugin, and parse results."""
    profile = get_profile(profile_name)
    clock_mhz = mhz if mhz is not None else profile.default_mhz
    qemu_bin = resolve_qemu(qemu)
    plugin = resolve_plugin(plugin_path, qemu_path=qemu_bin, cc=cc)

    with tempfile.TemporaryDirectory(prefix="mcu_bench_") as tmpdir:
        tmp = Path(tmpdir)
        tbl_path = tmp / "cycles.bin"
        build_insn_table(
            elf_path,
            tbl_path,
            model=profile.cycle_model,
            objdump=objdump,
        )

        plugin_args = [str(plugin), f"table={tbl_path}"]
        if whole_program:
            plugin_args.append("whole=1")
        else:
            start_pc = resolve_symbol(elf_path, start_symbol, nm=nm)
            stop_pc = resolve_symbol(elf_path, stop_symbol, nm=nm)
            if start_pc is None or stop_pc is None:
                raise RuntimeError(
                    f"Marker symbol(s) missing in {elf_path}: "
                    f"{start_symbol}={start_pc}, {stop_symbol}={stop_pc}. "
                    "Link target/startup_cortex_m.c or pass --whole."
                )
            plugin_args.append(f"start=0x{start_pc:x}")
            plugin_args.append(f"stop=0x{stop_pc:x}")

        cmd = [
            qemu_bin,
            "-M", profile.qemu_machine,
            "-cpu", profile.qemu_cpu,
            "-nographic",
            "-monitor", "none",
            "-serial", "none",
            "-semihosting-config", "enable=on,target=native",
            "-plugin", ",".join(plugin_args),
            "-kernel", str(elf_path),
        ]
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        res = parse_qemu_output(
            proc.stdout,
            profile=profile,
            mhz=clock_mhz,
            elf_path=elf_path,
            qemu_rc=proc.returncode,
        )
        if proc.returncode != 0 or FAULT_RE.search(proc.stdout):
            raise RuntimeError(
                f"QEMU benchmark exited with status {proc.returncode}:\n{proc.stdout}"
            )
        return res


def compile_and_run(
    sources: list[str | Path],
    *,
    profile_name: str = "cortex-m4f",
    mhz: float | None = None,
    include_dirs: list[str | Path] | None = None,
    cflags: list[str] | None = None,
    cxxflags: list[str] | None = None,
    ldflags: list[str] | None = None,
    defines: list[str] | None = None,
    rdimon: bool = True,
    trap_div_zero: bool = False,
    trap_unaligned: bool = False,
    opt: str = "-O2",
    out_elf: str | Path | None = None,
    arm_gcc: str = "arm-none-eabi-gcc",
    arm_gxx: str = "arm-none-eabi-g++",
    **run_kwargs: object,
) -> BenchmarkResult:
    """Compile C/C++ sources with startup_cortex_m.c and run on QEMU."""
    profile = get_profile(profile_name)
    root = data_root()
    startup_c = root / "target" / "startup_cortex_m.c"
    inc_root = root / "include"

    common = [
        *profile.arch_flags,
        opt,
        "-DNDEBUG",
        "-fno-math-errno",
        "-ffunction-sections",
        "-fdata-sections",
        f"-I{inc_root}",
    ]
    for inc in include_dirs or []:
        common.append(f"-I{inc}")
    for d in defines or []:
        common.append(f"-D{d}")

    startup_defs: list[str] = []
    if rdimon:
        startup_defs.append("-DMCU_BENCH_RDIMON")
    if trap_div_zero:
        startup_defs.append("-DMCU_BENCH_TRAP_DIV_ZERO")
    if trap_unaligned:
        startup_defs.append("-DMCU_BENCH_TRAP_UNALIGNED")

    has_cxx = any(Path(s).suffix.lower() in (".cpp", ".cc", ".cxx") for s in sources)

    with tempfile.TemporaryDirectory(prefix="mcu_bench_build_") as tmpdir:
        tmp = Path(tmpdir)
        objs: list[Path] = []

        startup_obj = tmp / "startup_cortex_m.o"
        subprocess.run(
            [arm_gcc, "-std=c99", *common, *startup_defs, "-c", str(startup_c), "-o", str(startup_obj)],
            check=True,
        )
        objs.append(startup_obj)

        for idx, src_in in enumerate(sources):
            src = Path(src_in)
            obj = tmp / f"obj_{idx}_{src.stem}.o"
            if src.suffix.lower() in (".cpp", ".cc", ".cxx"):
                cmd = [
                    arm_gxx, "-std=c++17", "-fno-exceptions", "-fno-rtti",
                    *common, *(cxxflags or []), "-c", str(src), "-o", str(obj),
                ]
            else:
                cmd = [
                    arm_gcc, "-std=c99", *common, *(cflags or []),
                    "-c", str(src), "-o", str(obj),
                ]
            subprocess.run(cmd, check=True)
            objs.append(obj)

        elf = Path(out_elf) if out_elf else (tmp / "bench.elf")
        elf.parent.mkdir(parents=True, exist_ok=True)
        linker = arm_gxx if has_cxx else arm_gcc
        link_cmd = [
            linker,
            *profile.arch_flags,
            "-T", str(profile.linker_script),
            "--specs=rdimon.specs" if rdimon else "--specs=nosys.specs",
            "-Wl,--gc-sections",
            *(["-fno-exceptions", "-fno-rtti"] if has_cxx else []),
            *(ldflags or []),
            *[str(o) for o in objs],
            "-lm",
            "-o", str(elf),
        ]
        subprocess.run(link_cmd, check=True)

        return run_elf(elf, profile_name=profile_name, mhz=mhz, **run_kwargs)  # type: ignore[arg-type]


def write_reports(
    result: BenchmarkResult,
    *,
    json_path: str | Path | None = None,
    md_path: str | Path | None = None,
    csv_path: str | Path | None = None,
) -> None:
    if json_path:
        p = Path(json_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(result.to_dict(), indent=2) + "\n", encoding="utf-8")
    if md_path:
        p = Path(md_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(result.format_markdown() + "\n", encoding="utf-8")
    if csv_path:
        p = Path(csv_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(result.format_csv(), encoding="utf-8")


def check_toolchain() -> dict[str, str | None]:
    managed_qemu = find_managed_qemu()
    try:
        effective_qemu: str | None = resolve_qemu()
    except RuntimeError:
        effective_qemu = None
    prebuilt_plugin = (
        find_managed_plugin(effective_qemu, require_source_match=False)
        if effective_qemu
        else None
    )
    disasm: str | None
    if has_capstone():
        disasm = "capstone (built-in)"
    else:
        disasm = shutil.which("arm-none-eabi-objdump") or shutil.which("llvm-objdump")

    return {
        "data_root": str(data_root()),
        "managed_qemu": str(managed_qemu) if managed_qemu else None,
        "qemu-system-arm": effective_qemu,
        "prebuilt_plugin": str(prebuilt_plugin) if prebuilt_plugin else None,
        "elf_reader": "builtin (pure-python ELF32)",
        "disassembler": disasm,
        "arm-none-eabi-gcc": shutil.which("arm-none-eabi-gcc"),
        "arm-none-eabi-objdump": shutil.which("arm-none-eabi-objdump"),
        "arm-none-eabi-nm": shutil.which("arm-none-eabi-nm"),
        "cc": default_host_cc(),
    }
