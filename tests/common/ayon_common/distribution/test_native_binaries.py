"""Detection of CPU architecture of native binaries."""
import os
import sys
import struct

import pytest

ROOT_DIR = os.path.dirname(
    os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    )
)
# 'ayon_common' is imported as top level package, same as in 'start.py'
sys.path.insert(0, os.path.join(ROOT_DIR, "common"))

from ayon_common.distribution.native_binaries import (  # noqa: E402
    get_binary_archs,
    get_native_binaries_info,
)

MACHO_X86_64 = 0x01000007
MACHO_ARM64 = 0x0100000C


def elf_header(machine: int, little_endian: bool = True) -> bytes:
    byte_order = "<" if little_endian else ">"
    ident = b"\x7fELF" + bytes([2, 1 if little_endian else 2, 1, 0])
    ident += b"\x00" * 8
    return ident + struct.pack(f"{byte_order}HH", 3, machine)


def macho_header(cpu_type: int) -> bytes:
    return struct.pack("<II", 0xFEEDFACF, cpu_type) + b"\x00" * 24


def fat_header(*cpu_types: int) -> bytes:
    output = struct.pack(">II", 0xCAFEBABE, len(cpu_types))
    for cpu_type in cpu_types:
        output += struct.pack(">IIIII", cpu_type, 0, 0, 0, 0)
    return output


def pe_header(machine: int) -> bytes:
    header = b"MZ" + b"\x00" * (0x3C - 2) + struct.pack("<I", 0x40)
    return header + b"PE\x00\x00" + struct.pack("<H", machine)


def write_file(root, relpath: str, content: bytes) -> str:
    path = os.path.join(str(root), relpath)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as stream:
        stream.write(content)
    return path


@pytest.mark.parametrize(
    "content, expected",
    [
        (elf_header(0x3E), {"x86_64"}),
        (elf_header(0xB7), {"arm64"}),
        (elf_header(0xB7, little_endian=False), {"arm64"}),
        (elf_header(0x03), {"x86"}),
        (macho_header(MACHO_X86_64), {"x86_64"}),
        (macho_header(MACHO_ARM64), {"arm64"}),
        (fat_header(MACHO_X86_64, MACHO_ARM64), {"x86_64", "arm64"}),
        (pe_header(0x8664), {"x86_64"}),
        (pe_header(0xAA64), {"arm64"}),
        # Unknown machine
        (elf_header(0x1234), set()),
        # Not a native binary
        (b"print('hello')\n", None),
        # Java class file uses same magic as fat Mach-O
        (struct.pack(">IHH", 0xCAFEBABE, 0, 61), None),
    ],
)
def test_get_binary_archs(tmp_path, content, expected):
    path = write_file(tmp_path, "lib.so", content)
    assert get_binary_archs(path) == expected


def test_native_binaries_info(tmp_path):
    write_file(tmp_path, "pkg/_core.cpython-311-darwin.so", macho_header(
        MACHO_X86_64
    ))
    write_file(tmp_path, "pkg/libssl.so.3", elf_header(0x3E))
    write_file(tmp_path, "pkg/universal.dylib", fat_header(
        MACHO_X86_64, MACHO_ARM64
    ))
    # Not checked, not a native library extension
    write_file(tmp_path, "pkg/helper.bin", macho_header(MACHO_ARM64))
    write_file(tmp_path, "pkg/__init__.py", b"")

    info = get_native_binaries_info(str(tmp_path))
    assert info.has_binaries
    assert info.universal_count == 1
    assert sorted(info.thin_archs) == ["x86_64"]
    assert sorted(info.thin_archs["x86_64"]) == [
        os.path.join("pkg", "_core.cpython-311-darwin.so"),
        os.path.join("pkg", "libssl.so.3"),
    ]
    assert info.is_built_for("x86_64")
    assert info.is_built_for("AMD64")
    assert not info.is_built_for("arm64")


def test_native_binaries_info_helpers_of_other_arch(tmp_path):
    """Packages like 'debugpy' contain helpers for other architectures."""
    write_file(tmp_path, "pkg/_core.so", elf_header(0x3E))
    write_file(tmp_path, "debugpy/attach_linux_x86.so", elf_header(0x03))

    info = get_native_binaries_info(str(tmp_path))
    assert info.is_built_for("x86_64")
    assert not info.is_built_for("arm64")


def test_native_binaries_info_without_binaries(tmp_path):
    write_file(tmp_path, "pkg/__init__.py", b"")
    write_file(tmp_path, "pkg/universal.so", fat_header(
        MACHO_X86_64, MACHO_ARM64
    ))

    info = get_native_binaries_info(str(tmp_path))
    assert info.is_built_for("arm64")
    assert info.is_built_for("x86_64")
    assert not info.thin_archs
