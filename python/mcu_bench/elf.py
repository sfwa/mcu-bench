"""Minimal pure-Python ELF32 ARM reader for self-contained symbol lookup and code extraction.

Avoids requiring `arm-none-eabi-nm` or `arm-none-eabi-objdump` when running
prebuilt bare-metal ARM Cortex-M ELF binaries via `mcu-bench run`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct

ELF_MAGIC = b"\x7fELF"
ELFCLASS32 = 1
ELFDATA2LSB = 1
EM_ARM = 40

SHT_PROGBITS = 1
SHT_SYMTAB = 2
SHF_EXECINSTR = 0x4
SHN_UNDEF = 0
STT_NOTYPE = 0
STT_FUNC = 2


@dataclass(frozen=True)
class ElfSection:
    index: int
    name: str
    sh_type: int
    sh_flags: int
    sh_addr: int
    sh_offset: int
    sh_size: int
    sh_link: int
    sh_entsize: int


@dataclass(frozen=True)
class ElfSymbol:
    name: str
    value: int
    size: int
    sym_type: int
    bind: int
    shndx: int


def _read_cstr(blob: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(blob):
        return ""
    end = blob.find(b"\x00", offset)
    if end < 0:
        end = len(blob)
    return blob[offset:end].decode("utf-8", errors="replace")


def parse_elf32(elf_path: str | Path) -> tuple[bytes, list[ElfSection], list[ElfSymbol]]:
    """Parse an ARM little-endian ELF32 binary into raw bytes, sections, and symbols."""
    data = Path(elf_path).read_bytes()
    if len(data) < 52 or data[:4] != ELF_MAGIC:
        raise ValueError(f"Not an ELF file: {elf_path}")
    if data[4] != ELFCLASS32 or data[5] != ELFDATA2LSB:
        raise ValueError(f"Unsupported ELF class/endianness (expected 32-bit LE): {elf_path}")

    _e_type, e_machine = struct.unpack_from("<HH", data, 16)
    if e_machine != EM_ARM:
        raise ValueError(f"Expected ARM ELF (e_machine={EM_ARM}), got {e_machine}: {elf_path}")

    e_shoff, = struct.unpack_from("<I", data, 32)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 46)
    if e_shoff == 0 or e_shnum == 0:
        return data, [], []
    if e_shentsize < 40 or e_shoff + e_shentsize * e_shnum > len(data):
        raise ValueError(f"Truncated section header table in {elf_path}")

    raw_shs = [
        struct.unpack_from("<IIIIIIIIII", data, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    shstr = b""
    if e_shstrndx < e_shnum:
        s = raw_shs[e_shstrndx]
        shstr = data[s[4] : s[4] + s[5]]

    sections: list[ElfSection] = []
    for idx, s in enumerate(raw_shs):
        sections.append(
            ElfSection(
                index=idx,
                name=_read_cstr(shstr, s[0]),
                sh_type=s[1],
                sh_flags=s[2],
                sh_addr=s[3],
                sh_offset=s[4],
                sh_size=s[5],
                sh_link=s[6],
                sh_entsize=s[9],
            )
        )

    symbols: list[ElfSymbol] = []
    for sec in sections:
        if sec.sh_type != SHT_SYMTAB or sec.sh_size == 0:
            continue
        entsize = sec.sh_entsize if sec.sh_entsize >= 16 else 16
        strtab = b""
        if 0 <= sec.sh_link < len(sections):
            st_sec = sections[sec.sh_link]
            strtab = data[st_sec.sh_offset : st_sec.sh_offset + st_sec.sh_size]
        end = min(len(data), sec.sh_offset + sec.sh_size)
        for off in range(sec.sh_offset, end - 15, entsize):
            st_name, st_value, st_size, st_info, _st_other, st_shndx = struct.unpack_from(
                "<IIIBBH", data, off
            )
            symbols.append(
                ElfSymbol(
                    name=_read_cstr(strtab, st_name),
                    value=st_value,
                    size=st_size,
                    sym_type=st_info & 0xF,
                    bind=(st_info >> 4) & 0xF,
                    shndx=st_shndx,
                )
            )

    return data, sections, symbols


def resolve_elf_symbol(elf_path: str | Path, symbol: str) -> int | None:
    """Resolve a symbol address in an ARM ELF32 file without external `nm`."""
    _data, _sections, symbols = parse_elf32(elf_path)
    fallback: int | None = None
    for sym in symbols:
        if sym.name == symbol:
            addr = sym.value & ~1
            if sym.shndx != SHN_UNDEF:
                return addr
            if fallback is None:
                fallback = addr
    return fallback


def extract_thumb_code_ranges(elf_path: str | Path) -> tuple[list[tuple[int, bytes]], set[int]]:
    """Extract executable Thumb code spans and label targets from an ARM ELF32 binary.

    Uses ARM ELF ABI mapping symbols (`$t`, `$d`, `$a`) when present to skip
    in-section literal pools and jump-table data, falling back to full
    executable section spans on stripped binaries.
    """
    data, sections, symbols = parse_elf32(elf_path)

    exec_indices = {
        sec.index
        for sec in sections
        if sec.sh_type == SHT_PROGBITS and (sec.sh_flags & SHF_EXECINSTR) and sec.sh_size > 0
    }

    mapping_by_sec: dict[int, list[tuple[int, str]]] = {}
    label_targets: set[int] = set()
    for sym in symbols:
        if sym.shndx not in exec_indices:
            continue
        if sym.name in ("$t", "$d", "$a") or sym.name.startswith(("$t.", "$d.", "$a.")):
            mapping_by_sec.setdefault(sym.shndx, []).append((sym.value & ~1, sym.name[:2]))
        elif sym.name and sym.sym_type in (STT_NOTYPE, STT_FUNC):
            label_targets.add(sym.value & ~1)

    ranges: list[tuple[int, bytes]] = []
    for sec in sections:
        if sec.index not in exec_indices:
            continue
        sec_lo = sec.sh_addr
        sec_hi = sec.sh_addr + sec.sh_size
        maps = sorted(set(mapping_by_sec.get(sec.index, [])))
        if maps:
            for i, (maddr, mkind) in enumerate(maps):
                next_addr = maps[i + 1][0] if i + 1 < len(maps) else sec_hi
                lo = max(sec_lo, maddr)
                hi = min(sec_hi, next_addr)
                if mkind == "$t" and hi > lo:
                    off = sec.sh_offset + (lo - sec_lo)
                    ranges.append((lo, data[off : off + (hi - lo)]))
        else:
            ranges.append((sec_lo, data[sec.sh_offset : sec.sh_offset + sec.sh_size]))

    ranges.sort(key=lambda r: r[0])
    return ranges, label_targets
