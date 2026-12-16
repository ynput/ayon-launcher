"""Detect CPU architecture of native binaries in a directory.

Used to validate content of dependency packages which don't have
    architecture in their metadata (created before platform variants).
"""
import os
import struct
from dataclasses import dataclass, field
from typing import Optional

from ayon_common.platform_tag import normalize_arch

# Extensions of native libraries and Python extension modules
_NATIVE_EXTENSIONS = {".so", ".dylib", ".pyd", ".dll"}

# ELF 'e_machine' values
_ELF_MACHINES = {
    0x03: "x86",
    0x28: "arm",
    0x3E: "x86_64",
    0xB7: "arm64",
}
# Mach-O 'cputype' values
_MACHO_CPU_TYPES = {
    0x00000007: "x86",
    0x0000000C: "arm",
    0x01000007: "x86_64",
    0x0100000C: "arm64",
}
# PE 'Machine' values
_PE_MACHINES = {
    0x014C: "x86",
    0x01C4: "arm",
    0x8664: "x86_64",
    0xAA64: "arm64",
}
# Fat Mach-O has header for each architecture. Java class files use same
#   magic, they have version in place of the count which is much higher.
_MAX_FAT_ARCHS = 30


@dataclass
class NativeBinariesInfo:
    """Architectures of native binaries found in a directory.

    Attributes:
        thin_archs (dict[str, list[str]]): Relative paths of binaries
            built for single architecture, by the architecture.
        universal_count (int): Number of binaries with more architectures
            (macOS universal binaries).

    """
    thin_archs: dict[str, list[str]] = field(default_factory=dict)
    universal_count: int = 0

    @property
    def has_binaries(self) -> bool:
        return bool(self.thin_archs) or self.universal_count > 0

    def is_built_for(self, arch: str) -> bool:
        """Binaries can be loaded by a process of the architecture.

        Some packages contain helpers for other architectures, e.g.
            'debugpy', so the content is not built for the architecture
            only if there are single architecture binaries of other
            architectures and none for this one.

        Args:
            arch (str): Architecture of the process.

        Returns:
            bool: The content is built for the architecture.

        """
        if not self.thin_archs:
            return True
        return normalize_arch(arch) in self.thin_archs


def _read_elf_archs(header: bytes) -> Optional[set[str]]:
    if len(header) < 20:
        return None
    byte_order = "<" if header[5] == 1 else ">"
    machine = struct.unpack(f"{byte_order}H", header[18:20])[0]
    arch = _ELF_MACHINES.get(machine)
    return {arch} if arch else set()


def _read_macho_archs(header: bytes) -> Optional[set[str]]:
    magic = header[:4]
    # Thin binaries, little endian (all supported architectures)
    if magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        if len(header) < 8:
            return None
        cpu_type = struct.unpack("<I", header[4:8])[0]
        arch = _MACHO_CPU_TYPES.get(cpu_type)
        return {arch} if arch else set()

    # Fat binaries are always big endian
    if magic not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        return None
    if len(header) < 8:
        return None
    count = struct.unpack(">I", header[4:8])[0]
    if count == 0 or count > _MAX_FAT_ARCHS:
        return None
    arch_size = 20 if magic == b"\xca\xfe\xba\xbe" else 32
    archs = set()
    for idx in range(count):
        offset = 8 + (idx * arch_size)
        if len(header) < offset + 4:
            break
        cpu_type = struct.unpack(">I", header[offset:offset + 4])[0]
        arch = _MACHO_CPU_TYPES.get(cpu_type)
        if arch:
            archs.add(arch)
    return archs


def _read_pe_archs(stream, header: bytes) -> Optional[set[str]]:
    if len(header) < 0x40:
        return None
    pe_offset = struct.unpack("<I", header[0x3C:0x40])[0]
    stream.seek(pe_offset)
    pe_header = stream.read(6)
    if len(pe_header) < 6 or pe_header[:4] != b"PE\x00\x00":
        return None
    machine = struct.unpack("<H", pe_header[4:6])[0]
    arch = _PE_MACHINES.get(machine)
    return {arch} if arch else set()


def get_binary_archs(filepath: str) -> Optional[set[str]]:
    """Architectures of a native binary.

    Args:
        filepath (str): Path to file.

    Returns:
        Optional[set[str]]: Architectures, empty if architecture is not
            known. 'None' if the file is not a native binary.

    """
    try:
        with open(filepath, "rb") as stream:
            header = stream.read(8 + (_MAX_FAT_ARCHS * 32))
            if header[:4] == b"\x7fELF":
                return _read_elf_archs(header)
            if header[:2] == b"MZ":
                return _read_pe_archs(stream, header)
            return _read_macho_archs(header)
    except OSError:
        return None


def _is_native_filename(filename: str) -> bool:
    ext = os.path.splitext(filename)[1].lower()
    if ext in _NATIVE_EXTENSIONS:
        return True
    # Versioned shared libraries, e.g. 'libssl.so.3'
    return ".so." in filename


def get_native_binaries_info(root: str) -> NativeBinariesInfo:
    """Find native binaries in directory and their architectures.

    Args:
        root (str): Directory to look into.

    Returns:
        NativeBinariesInfo: Architectures of found binaries.

    """
    info = NativeBinariesInfo()
    for dirpath, _, filenames in os.walk(root):
        for filename in filenames:
            if not _is_native_filename(filename):
                continue
            filepath = os.path.join(dirpath, filename)
            if os.path.islink(filepath):
                continue
            archs = get_binary_archs(filepath)
            if not archs:
                continue
            if len(archs) > 1:
                info.universal_count += 1
                continue
            arch = next(iter(archs))
            info.thin_archs.setdefault(arch, []).append(
                os.path.relpath(filepath, root)
            )
    return info
