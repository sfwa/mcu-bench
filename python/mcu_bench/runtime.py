"""Managed minimal QEMU + prebuilt TCG plugin runtime downloader (`mcu-bench setup`).

Downloads a platform-specific minimal headless `qemu-system-arm` tarball (with
bundled runtime shared libs and a matching prebuilt `libmcu_bench_cycles` TCG
plugin) from GitHub Releases into a local user cache directory, verifies its
SHA-256 checksum, and resolves it automatically at `mcu-bench run` / `bench` time.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request

from ._version import __version__
from .profiles import data_root

DEFAULT_GITHUB_REPO = "sfwa/mcu-bench"
SUPPORTED_PLATFORMS = (
    "linux-x86_64",
    "linux-aarch64",
    "darwin-arm64",
    "darwin-x86_64",
)


def default_runtime_tag() -> str:
    return os.environ.get("MCU_BENCH_RUNTIME_TAG", f"v{__version__}")


def detect_host_platform() -> str:
    """Return normalized `<os>-<arch>` runtime platform tag for this host."""
    sys_plat = sys.platform
    if sys_plat.startswith("linux"):
        os_name = "linux"
    elif sys_plat == "darwin":
        os_name = "darwin"
    elif sys_plat in ("win32", "cygwin"):
        os_name = "windows"
    else:
        os_name = sys_plat

    mach = platform.machine().lower()
    if mach in ("x86_64", "amd64"):
        arch = "x86_64"
    elif mach in ("arm64", "aarch64"):
        arch = "arm64" if os_name == "darwin" else "aarch64"
    else:
        arch = mach
    return f"{os_name}-{arch}"


def runtime_cache_root() -> Path:
    """Return the user cache directory for managed mcu-bench runtimes."""
    override = os.environ.get("MCU_BENCH_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "sfwa-mcu-bench"
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else (Path.home() / "AppData" / "Local")) / "sfwa-mcu-bench"
    xdg = os.environ.get("XDG_CACHE_HOME")
    return (Path(xdg) if xdg else (Path.home() / ".cache")) / "sfwa-mcu-bench"


def managed_runtime_dir(tag: str | None = None, host_platform: str | None = None) -> Path:
    rt_tag = tag or default_runtime_tag()
    plat = host_platform or detect_host_platform()
    return runtime_cache_root() / "runtime" / rt_tag / plat


def archive_filename(tag: str, host_platform: str) -> str:
    return f"sfwa-mcu-bench-qemu-{tag}-{host_platform}.tar.gz"


def release_base_url(tag: str) -> str:
    env_base = os.environ.get("MCU_BENCH_RUNTIME_BASE_URL")
    if env_base:
        return env_base.rstrip("/")
    return f"https://github.com/{DEFAULT_GITHUB_REPO}/releases/download/{tag}"


def plugin_source_sha256() -> str:
    """Hash the packaged plugin C source and ABI header to detect source updates."""
    pdir = data_root() / "plugin"
    h = hashlib.sha256()
    for name in ("mcu_bench_cycles.c", "qemu_plugin_abi.h"):
        p = pdir / name
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def _qemu_exe_name() -> str:
    return "qemu-system-arm.exe" if sys.platform == "win32" else "qemu-system-arm"


def _plugin_candidates(rt_dir: Path) -> list[Path]:
    pdir = rt_dir / "plugin"
    return [
        pdir / "libmcu_bench_cycles.so",
        pdir / "libmcu_bench_cycles.dylib",
        pdir / "mcu_bench_cycles.dll",
    ]


def find_managed_qemu(tag: str | None = None) -> Path | None:
    """Locate a managed `qemu-system-arm` installed via `mcu-bench setup`."""
    plat = detect_host_platform()
    exe = _qemu_exe_name()

    # 1. Exact version match for the active tag first.
    preferred = managed_runtime_dir(tag=tag, host_platform=plat) / "bin" / exe
    if preferred.is_file():
        return preferred

    # 2. If no explicit tag was requested, allow any cached runtime for this platform
    #    (so minor Python upgrades do not force re-downloading QEMU).
    if tag is None:
        rt_root = runtime_cache_root() / "runtime"
        if rt_root.is_dir():
            candidates = sorted(
                (
                    p / plat / "bin" / exe
                    for p in rt_root.iterdir()
                    if p.is_dir() and (p / plat / "bin" / exe).is_file()
                ),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                return candidates[0]
    return None


def find_managed_plugin(qemu_path: str | Path, *, require_source_match: bool = True) -> Path | None:
    """Return the prebuilt TCG plugin shipped alongside a managed `qemu-system-arm`."""
    qp = Path(qemu_path).resolve()
    if qp.parent.name != "bin":
        return None
    rt_dir = qp.parent.parent
    prebuilt = next((c for c in _plugin_candidates(rt_dir) if c.is_file()), None)
    if prebuilt is None:
        return None

    if require_source_match:
        manifest_path = rt_dir / "manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
            bundled_sha = manifest.get("plugin_src_sha256")
            if bundled_sha and bundled_sha != plugin_source_sha256():
                return None

    return prebuilt


def resolve_qemu(explicit: str | None = None) -> str:
    """Resolve `qemu-system-arm` executable path.

    Priority:
      1. Explicit `--qemu` argument
      2. `MCU_BENCH_QEMU` environment variable
      3. Managed minimal QEMU installed by `mcu-bench setup`
      4. `qemu-system-arm` on `PATH`
    """
    if explicit:
        return explicit

    env_qemu = os.environ.get("MCU_BENCH_QEMU")
    if env_qemu:
        return env_qemu

    managed = find_managed_qemu()
    if managed is not None:
        return str(managed)

    on_path = shutil.which("qemu-system-arm")
    if on_path:
        return on_path

    raise RuntimeError(
        "qemu-system-arm not found. Run 'mcu-bench setup' to download the "
        "managed minimal QEMU runtime, install qemu-system-arm on PATH, "
        "or pass --qemu / set MCU_BENCH_QEMU."
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 16)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_sha256sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            digest = parts[0].lower()
            fname = parts[1].lstrip("*")
            out[fname] = digest
    return out


def _download_file(url: str, dest: Path, *, timeout: float = 120.0) -> None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"sfwa-mcu-bench/{__version__}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out)


def _safe_extract_tar(archive: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    with tarfile.open(archive, "r:*") as tf:
        members = tf.getmembers()
        for m in members:
            target = (dest_resolved / m.name).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise RuntimeError(f"Refusing to extract archive member outside destination: {m.name}")
            if m.issym() or m.islnk():
                link_base = target.parent if m.issym() else dest_resolved
                link_target = (link_base / m.linkname).resolve()
                if link_target != dest_resolved and dest_resolved not in link_target.parents:
                    raise RuntimeError(
                        f"Refusing to extract archive symlink escaping destination: {m.name} -> {m.linkname}"
                    )
        if sys.version_info >= (3, 12):
            tf.extractall(dest_resolved, members=members, filter="data")
        else:
            tf.extractall(dest_resolved, members=members)


def install_runtime(
    *,
    tag: str | None = None,
    url: str | None = None,
    from_archive: str | Path | None = None,
    sha256: str | None = None,
    verify: bool = True,
    force: bool = False,
    host_platform: str | None = None,
    dest: str | Path | None = None,
) -> Path:
    """Install the managed minimal QEMU + prebuilt TCG plugin runtime.

    Returns the installed runtime root directory (`<dest>`).
    """
    rt_tag = tag or default_runtime_tag()
    plat = host_platform or detect_host_platform()
    target_dir = Path(dest).expanduser() if dest else managed_runtime_dir(rt_tag, plat)
    qemu_bin = target_dir / "bin" / _qemu_exe_name()

    if not force and qemu_bin.is_file():
        return target_dir

    if from_archive is None and url is None and plat not in SUPPORTED_PLATFORMS:
        raise RuntimeError(
            f"No prebuilt minimal QEMU runtime is published for platform {plat!r} "
            f"(supported: {', '.join(SUPPORTED_PLATFORMS)}). "
            "Install qemu-system-arm via your OS package manager or pass --from-archive."
        )

    target_dir.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mcu_bench_setup_", dir=str(target_dir.parent)) as td:
        tmp = Path(td)
        if from_archive is not None:
            archive_path = Path(from_archive).expanduser().resolve()
            if not archive_path.is_file():
                raise FileNotFoundError(f"Runtime archive not found: {archive_path}")
            expected_sha = sha256.lower() if sha256 else None
        else:
            fname = archive_filename(rt_tag, plat)
            base = release_base_url(rt_tag)
            dl_url = url or f"{base}/{fname}"
            archive_path = tmp / fname
            try:
                _download_file(dl_url, archive_path)
            except urllib.error.HTTPError as exc:
                raise RuntimeError(
                    f"Failed to download QEMU runtime from {dl_url} (HTTP {exc.code}). "
                    "Verify the release tag exists or pass --from-archive / install system qemu-system-arm."
                ) from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(
                    f"Network error downloading QEMU runtime from {dl_url}: {exc.reason}"
                ) from exc

            expected_sha = sha256.lower() if sha256 else None
            if verify and expected_sha is None:
                sums_url = f"{base}/SHA256SUMS.txt"
                sums_path = tmp / "SHA256SUMS.txt"
                try:
                    _download_file(sums_url, sums_path)
                except (urllib.error.HTTPError, urllib.error.URLError) as exc:
                    raise RuntimeError(
                        f"Failed to fetch {sums_url} for SHA-256 verification ({exc}). "
                        "Pass --sha256 <hex> or --no-verify to bypass."
                    ) from exc
                sums = _parse_sha256sums(sums_path.read_text(encoding="utf-8", errors="replace"))
                expected_sha = sums.get(Path(dl_url).name)
                if expected_sha is None:
                    raise RuntimeError(
                        f"SHA256SUMS.txt did not contain an entry for {Path(dl_url).name}"
                    )

        if verify and expected_sha is not None:
            actual_sha = _sha256_file(archive_path)
            if actual_sha != expected_sha:
                raise RuntimeError(
                    f"SHA-256 mismatch for {archive_path.name}: "
                    f"expected {expected_sha}, got {actual_sha}"
                )

        stage_dir = tmp / "extracted"
        stage_dir.mkdir(parents=True, exist_ok=True)
        _safe_extract_tar(archive_path, stage_dir)

        # Support archives with either top-level `bin/` or a single wrapper directory.
        extracted_root = stage_dir
        if not (stage_dir / "bin" / _qemu_exe_name()).is_file():
            subdirs = [p for p in stage_dir.iterdir() if p.is_dir()]
            if len(subdirs) == 1 and (subdirs[0] / "bin" / _qemu_exe_name()).is_file():
                extracted_root = subdirs[0]

        staged_qemu = extracted_root / "bin" / _qemu_exe_name()
        if not staged_qemu.is_file():
            raise RuntimeError(
                f"Archive {archive_path.name} does not contain bin/{_qemu_exe_name()}"
            )

        # Ensure executable bit on qemu-system-arm.
        mode = staged_qemu.stat().st_mode
        staged_qemu.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        # Atomic-ish swap into final cache location.
        swap_dir = target_dir.parent / f".{target_dir.name}.staging.{os.getpid()}"
        if swap_dir.exists():
            shutil.rmtree(swap_dir)
        shutil.move(str(extracted_root), str(swap_dir))
        if target_dir.exists():
            shutil.rmtree(target_dir)
        swap_dir.rename(target_dir)

    return target_dir


def clean_runtime(*, all_versions: bool = False, tag: str | None = None) -> list[Path]:
    """Remove cached managed QEMU runtime(s) and return deleted paths."""
    removed: list[Path] = []
    if all_versions:
        rt_root = runtime_cache_root() / "runtime"
        if rt_root.is_dir():
            shutil.rmtree(rt_root)
            removed.append(rt_root)
    else:
        target = managed_runtime_dir(tag=tag)
        if target.is_dir():
            shutil.rmtree(target)
            removed.append(target)
    return removed
