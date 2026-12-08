#!/usr/bin/env bash
# Build a minimal, relocatable headless qemu-system-arm + prebuilt mcu-bench
# TCG plugin archive for `mcu-bench setup`.
#
# Output archive layout:
#   bin/qemu-system-arm
#   lib/                          (bundled non-system shared libraries)
#   plugin/libmcu_bench_cycles.so (prebuilt against this QEMU's plugin API v2)
#   licenses/                     (QEMU COPYING, COPYING.LIB, MIT LICENSE, SOURCE_INFO.txt)
#   manifest.json
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

QEMU_VERSION="${QEMU_VERSION:-9.2.4}"
QEMU_SHA256="${QEMU_SHA256:-f3cc1c4eabfdb288218ac3e33763dbe9e276d8bc890b867a2335d58de2ddd39a}"
QEMU_URL="${QEMU_URL:-https://download.qemu.org/qemu-${QEMU_VERSION}.tar.xz}"
RELEASE_TAG="${RELEASE_TAG:-}"
OUT_DIR="${OUT_DIR:-${REPO_ROOT}/dist-runtime}"
WORK_DIR="${WORK_DIR:-}"
JOBS="${JOBS:-}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --tag) RELEASE_TAG="$2"; shift 2 ;;
        --out-dir) OUT_DIR="$2"; shift 2 ;;
        --work-dir) WORK_DIR="$2"; shift 2 ;;
        --qemu-version) QEMU_VERSION="$2"; QEMU_URL="https://download.qemu.org/qemu-${QEMU_VERSION}.tar.xz"; shift 2 ;;
        --qemu-sha256) QEMU_SHA256="$2"; shift 2 ;;
        --jobs) JOBS="$2"; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done

if [[ -z "${RELEASE_TAG}" ]]; then
    RELEASE_TAG="v$(python3 -c "import re; print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', open('${REPO_ROOT}/python/mcu_bench/_version.py').read()).group(1))")"
fi

UNAME_S="$(uname -s)"
UNAME_M="$(uname -m)"
case "${UNAME_S}" in
    Linux)  OS_NAME="linux" ;;
    Darwin) OS_NAME="darwin" ;;
    *) echo "Unsupported OS: ${UNAME_S}" >&2; exit 1 ;;
esac
case "${UNAME_M}" in
    x86_64|amd64)  ARCH_NAME="x86_64" ;;
    arm64|aarch64) ARCH_NAME="$([[ "${OS_NAME}" == "darwin" ]] && echo arm64 || echo aarch64)" ;;
    *) echo "Unsupported arch: ${UNAME_M}" >&2; exit 1 ;;
esac
PLATFORM="${OS_NAME}-${ARCH_NAME}"

if [[ -z "${JOBS}" ]]; then
    if [[ "${OS_NAME}" == "darwin" ]]; then
        JOBS="$(sysctl -n hw.ncpu)"
    else
        JOBS="$(nproc)"
    fi
fi

CLEANUP_WORK=0
if [[ -z "${WORK_DIR}" ]]; then
    WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/mcu_bench_qemu_build.XXXXXX")"
    CLEANUP_WORK=1
fi
trap 'if [[ "${CLEANUP_WORK}" == "1" ]]; then rm -rf "${WORK_DIR}"; fi' EXIT

mkdir -p "${WORK_DIR}" "${OUT_DIR}"

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    else
        shasum -a 256 "$1" | awk '{print $1}'
    fi
}

TARBALL="${WORK_DIR}/qemu-${QEMU_VERSION}.tar.xz"
if [[ ! -f "${TARBALL}" ]]; then
    echo "==> Downloading ${QEMU_URL}"
    curl -fsSL --retry 3 -o "${TARBALL}" "${QEMU_URL}"
fi

ACTUAL_SHA="$(sha256_of "${TARBALL}")"
if [[ -n "${QEMU_SHA256}" && "${ACTUAL_SHA}" != "${QEMU_SHA256}" ]]; then
    echo "SHA-256 mismatch for ${TARBALL}: expected ${QEMU_SHA256}, got ${ACTUAL_SHA}" >&2
    exit 1
fi
echo "==> Verified qemu-${QEMU_VERSION}.tar.xz (sha256=${ACTUAL_SHA})"

SRC_DIR="${WORK_DIR}/qemu-${QEMU_VERSION}"
if [[ ! -d "${SRC_DIR}" ]]; then
    echo "==> Extracting QEMU ${QEMU_VERSION}"
    tar -xf "${TARBALL}" -C "${WORK_DIR}"
fi

BUILD_DIR="${WORK_DIR}/build-${PLATFORM}"
rm -rf "${BUILD_DIR}"
mkdir -p "${BUILD_DIR}"

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
EXTRA_CFG_FLAGS=()
if [[ "${OS_NAME}" == "darwin" ]] && command -v brew >/dev/null 2>&1; then
    BREW_PREFIX="$(brew --prefix)"
    EXTRA_CFG_FLAGS+=(
        "--extra-cflags=-I${BREW_PREFIX}/include"
        "--extra-ldflags=-L${BREW_PREFIX}/lib"
    )
fi
echo "==> Configuring minimal headless arm-softmmu for ${PLATFORM} (python=${PYTHON_BIN})"
(
    cd "${BUILD_DIR}"
    "${SRC_DIR}/configure" \
        --python="${PYTHON_BIN}" \
        --target-list=arm-softmmu \
        --without-default-features \
        --enable-tcg \
        --enable-plugins \
        --enable-pixman \
        --enable-fdt=system \
        --disable-docs \
        --disable-tools \
        --disable-guest-agent \
        --disable-werror \
        --audio-drv-list= \
        "${EXTRA_CFG_FLAGS[@]}"
)

echo "==> Building qemu-system-arm (-j${JOBS})"
ninja -C "${BUILD_DIR}" -j "${JOBS}" qemu-system-arm

STAGE_DIR="${WORK_DIR}/stage-${PLATFORM}"
rm -rf "${STAGE_DIR}"
mkdir -p "${STAGE_DIR}/bin" "${STAGE_DIR}/lib" "${STAGE_DIR}/plugin" "${STAGE_DIR}/licenses"

cp "${BUILD_DIR}/qemu-system-arm" "${STAGE_DIR}/bin/qemu-system-arm"
chmod 755 "${STAGE_DIR}/bin/qemu-system-arm"

echo "==> Building prebuilt TCG plugin (API v2)"
PLUGIN_OUT="${STAGE_DIR}/plugin/libmcu_bench_cycles.so"
CC_BIN="${CC:-$(command -v cc || command -v gcc || command -v clang)}"
if [[ "${OS_NAME}" == "darwin" ]]; then
    "${CC_BIN}" -O2 -Wall -Wextra -Werror -std=c11 -fPIC \
        -DMCU_BENCH_QEMU_PLUGIN_VERSION=2 \
        -shared -undefined dynamic_lookup \
        -o "${PLUGIN_OUT}" "${REPO_ROOT}/plugin/mcu_bench_cycles.c"
    strip -x "${STAGE_DIR}/bin/qemu-system-arm"
else
    "${CC_BIN}" -O2 -Wall -Wextra -Werror -std=c11 -fPIC \
        -DMCU_BENCH_QEMU_PLUGIN_VERSION=2 \
        -shared \
        -o "${PLUGIN_OUT}" "${REPO_ROOT}/plugin/mcu_bench_cycles.c"
    strip --strip-unneeded "${STAGE_DIR}/bin/qemu-system-arm"
fi

echo "==> Bundling non-system shared libraries and rewriting rpaths"
if [[ "${OS_NAME}" == "linux" ]]; then
    python3 - "${STAGE_DIR}/bin/qemu-system-arm" "${STAGE_DIR}/lib" <<'PY'
import os, re, shutil, subprocess, sys
from pathlib import Path

bin_path = Path(sys.argv[1])
lib_dir = Path(sys.argv[2])

# Standard glibc/base ABI libraries intentionally left to the host OS.
EXCLUDE_PREFIXES = (
    "linux-vdso.so",
    "ld-linux",
    "libc.so",
    "libm.so",
    "libdl.so",
    "librt.so",
    "libpthread.so",
    "libgcc_s.so",
    "libresolv.so",
    "libutil.so",
    "libnsl.so",
    "libanl.so",
)

def ldd_deps(path: Path) -> list[tuple[str, Path]]:
    out = subprocess.check_output(["ldd", str(path)], text=True)
    res = []
    for line in out.splitlines():
        m = re.match(r"^\s*(\S+)\s*=>\s*(\S+)\s+\(0x", line)
        if m:
            name, target = m.group(1), Path(m.group(2))
            if target.exists():
                res.append((name, target))
    return res

queue = [bin_path]
seen: set[str] = set()
copied: list[Path] = []
while queue:
    cur = queue.pop(0)
    for soname, real_src in ldd_deps(cur):
        if any(soname.startswith(p) for p in EXCLUDE_PREFIXES):
            continue
        if soname in seen:
            continue
        seen.add(soname)
        dst = lib_dir / soname
        shutil.copy2(real_src.resolve(), dst)
        dst.chmod(0o755)
        copied.append(dst)
        queue.append(dst)

subprocess.run(["patchelf", "--set-rpath", "$ORIGIN/../lib", str(bin_path)], check=True)
for lib in copied:
    subprocess.run(["patchelf", "--set-rpath", "$ORIGIN", str(lib)], check=True)
print(f"Bundled {len(copied)} shared libraries: {', '.join(sorted(p.name for p in copied))}")
PY
    ldd "${STAGE_DIR}/bin/qemu-system-arm"
else
    python3 - "${STAGE_DIR}/bin/qemu-system-arm" "${STAGE_DIR}/lib" <<'PY'
import os, re, shutil, subprocess, sys
from pathlib import Path

bin_path = Path(sys.argv[1])
lib_dir = Path(sys.argv[2])

brew_prefixes = []
for cand in ("/opt/homebrew/lib", "/usr/local/lib"):
    if Path(cand).is_dir():
        brew_prefixes.append(Path(cand))

def otool_deps(path: Path) -> list[str]:
    out = subprocess.check_output(["otool", "-L", str(path)], text=True)
    deps = []
    for line in out.splitlines()[1:]:
        dep = line.strip().split(" (", 1)[0].strip()
        if dep:
            deps.append(dep)
    return deps

def is_system_lib(dep: str) -> bool:
    return dep.startswith(("/usr/lib/", "/System/Library/"))

def resolve_dep(dep: str, parent: Path) -> Path | None:
    if dep.startswith("/") and Path(dep).exists():
        return Path(dep)
    if dep.startswith("@loader_path/"):
        cand = parent.parent / dep[len("@loader_path/"):]
        if cand.exists():
            return cand
    if dep.startswith("@rpath/"):
        rel = dep[len("@rpath/"):]
        for bp in brew_prefixes:
            cand = bp / rel
            if cand.exists():
                return cand
    base = Path(dep).name
    for bp in brew_prefixes:
        cand = bp / base
        if cand.exists():
            return cand
    return None

queue: list[tuple[Path, Path]] = [(bin_path, bin_path)]
bundled: dict[str, Path] = {}  # basename -> staged path

while queue:
    staged_file, orig_file = queue.pop(0)
    is_main = staged_file == bin_path
    for dep in otool_deps(staged_file):
        if is_system_lib(dep):
            continue
        base = Path(dep).name
        if not is_main and base == staged_file.name:
            continue
        if base not in bundled:
            src = resolve_dep(dep, orig_file)
            if src is None:
                raise RuntimeError(f"Could not resolve Mach-O dependency {dep!r} of {staged_file}")
            dst = lib_dir / base
            shutil.copy2(src.resolve(), dst)
            dst.chmod(0o755)
            subprocess.run(["install_name_tool", "-id", f"@loader_path/{base}", str(dst)], check=True)
            bundled[base] = dst
            queue.append((dst, src.resolve()))
        new_ref = f"@loader_path/../lib/{base}" if is_main else f"@loader_path/{base}"
        subprocess.run(["install_name_tool", "-change", dep, new_ref, str(staged_file)], check=True)

for target in [bin_path, *bundled.values()]:
    subprocess.run(["codesign", "--force", "--sign", "-", str(target)], check=True)

print(f"Bundled {len(bundled)} dylibs: {', '.join(sorted(bundled))}")
PY
    codesign --force --sign - "${PLUGIN_OUT}"
    otool -L "${STAGE_DIR}/bin/qemu-system-arm"
fi

echo "==> Copying licenses and writing manifest.json"
cp "${SRC_DIR}/COPYING" "${STAGE_DIR}/licenses/QEMU-COPYING-GPLv2"
cp "${SRC_DIR}/COPYING.LIB" "${STAGE_DIR}/licenses/QEMU-COPYING-LGPLv2.1"
cp "${REPO_ROOT}/LICENSE" "${STAGE_DIR}/licenses/MCU-BENCH-LICENSE-MIT"

cat > "${STAGE_DIR}/licenses/SOURCE_INFO.txt" <<EOF
sfwa-mcu-bench minimal QEMU runtime (${RELEASE_TAG}, ${PLATFORM})

Bundled third-party software:
  - QEMU ${QEMU_VERSION} (GPL-2.0-only)
    Source: ${QEMU_URL}
    SHA-256: ${ACTUAL_SHA}
    Configure: --target-list=arm-softmmu --without-default-features --enable-tcg
               --enable-plugins --enable-pixman --enable-fdt=system
               --disable-docs --disable-tools --disable-guest-agent
               --disable-werror --audio-drv-list=
  - Runtime shared libraries in lib/ (GLib LGPL-2.1-or-later, Pixman MIT,
    and transitive host runtime dependencies from the build environment).
  - Prebuilt libmcu_bench_cycles.so compiled from sfwa/mcu-bench
    plugin/mcu_bench_cycles.c (MIT; https://github.com/sfwa/mcu-bench).
EOF

PLUGIN_SRC_SHA="$(python3 -c "
import hashlib
from pathlib import Path
h = hashlib.sha256()
for name in ('mcu_bench_cycles.c', 'qemu_plugin_abi.h'):
    h.update((Path('${REPO_ROOT}/plugin') / name).read_bytes())
print(h.hexdigest())
")"

cat > "${STAGE_DIR}/manifest.json" <<EOF
{
  "runtime_tag": "${RELEASE_TAG}",
  "platform": "${PLATFORM}",
  "qemu_version": "${QEMU_VERSION}",
  "qemu_source_sha256": "${ACTUAL_SHA}",
  "plugin_api_version": 2,
  "plugin_src_sha256": "${PLUGIN_SRC_SHA}"
}
EOF

echo "==> Smoke-testing staged qemu-system-arm"
"${STAGE_DIR}/bin/qemu-system-arm" --version
"${STAGE_DIR}/bin/qemu-system-arm" -M help | grep -q "mps2-an386"
"${STAGE_DIR}/bin/qemu-system-arm" -M help | grep -q "mps2-an500"

ARCHIVE_NAME="sfwa-mcu-bench-qemu-${RELEASE_TAG}-${PLATFORM}.tar.gz"
ARCHIVE_PATH="${OUT_DIR}/${ARCHIVE_NAME}"
tar -C "${STAGE_DIR}" -czf "${ARCHIVE_PATH}" bin lib plugin licenses manifest.json

ARCHIVE_SHA="$(sha256_of "${ARCHIVE_PATH}")"
printf "%s  %s\n" "${ARCHIVE_SHA}" "${ARCHIVE_NAME}" > "${ARCHIVE_PATH}.sha256"

echo "==> Built ${ARCHIVE_PATH} ($(du -h "${ARCHIVE_PATH}" | awk '{print $1}'), sha256=${ARCHIVE_SHA})"
