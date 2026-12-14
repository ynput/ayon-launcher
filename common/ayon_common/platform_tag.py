"""Platform identity and platform tag helpers.

Installers and dependency packages can exist in multiple variants per
platform, for different Linux distributions and CPU architectures.

Platform tag format is '{platform}[-{distro}][-{arch}]', e.g. 'windows',
    'darwin-arm64', 'linux-rocky9', 'linux-rocky9-x86_64'.

- 'platform' is one of 'windows', 'linux', 'darwin'.
- 'distro' is used only on linux, '{distro id}{major version}' with only
    lowercase alphanumeric characters, e.g. 'rocky9', 'ubuntu22'.
- 'arch' is 'x86_64' or 'arm64'.

AYON launcher knows its identity from build time (see 'BUILD_INFO_FILENAME'
    stored next to the executable). Runtime detection is used only as
    a fallback, e.g. when running from code.

Identity can be overridden with 'AYON_LAUNCHER_PLATFORM_TAG' environment
    variable, e.g. 'AYON_LAUNCHER_PLATFORM_TAG=linux-rocky9-x86_64'. That
    is meant for testing purposes.

Notes:
    The module must not import any 3rd party modules at the module level.
        It is used by build tools too.

"""
from __future__ import annotations

import os
import re
import sys
import json
import platform
from dataclasses import dataclass
from typing import Optional, Any, Mapping

PLATFORM_TAG_ENV_KEY = "AYON_LAUNCHER_PLATFORM_TAG"
# Filename of file with build information stored next to the executable
BUILD_INFO_FILENAME = "build_info.json"

KNOWN_PLATFORMS = ("windows", "linux", "darwin")
KNOWN_ARCHS = ("x86_64", "arm64")

_ARCH_ALIASES = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "x64": "x86_64",
    "arm64": "arm64",
    "aarch64": "arm64",
}
_DISTRO_INVALID_CHARS = re.compile(r"[^a-z0-9]")

_RESOLVED_IDENTITY = None


def normalize_platform_name(platform_name: Optional[str]) -> Optional[str]:
    """Normalize platform name to 'windows', 'linux' or 'darwin'.

    Args:
        platform_name (Optional[str]): Platform name, e.g. output of
            'platform.system()' or 'sys.platform'.

    Returns:
        Optional[str]: Normalized platform name. Lowercased input if is not
            known.

    """
    if not platform_name:
        return None
    platform_name = platform_name.strip().lower()
    if platform_name in ("win32", "win64"):
        return "windows"
    if platform_name == "macos":
        return "darwin"
    if platform_name.startswith("linux"):
        return "linux"
    return platform_name


def normalize_arch(arch: Optional[str]) -> Optional[str]:
    """Normalize CPU architecture name.

    'x86_64', 'amd64' and 'x64' are converted to 'x86_64'. 'arm64',
        'aarch64' and 'armv8*' are converted to 'arm64'. Other values are
        only lowercased, but they are not valid values for server.

    Args:
        arch (Optional[str]): Architecture, e.g. output of
            'platform.machine()'.

    Returns:
        Optional[str]: Normalized architecture or None if is empty.

    """
    if not arch:
        return None
    arch = arch.strip().lower()
    if not arch:
        return None
    normalized = _ARCH_ALIASES.get(arch)
    if normalized:
        return normalized
    if arch.startswith("armv8"):
        return "arm64"
    return arch


def sanitize_distro(distro: Optional[str]) -> Optional[str]:
    """Sanitize Linux distribution name.

    Lowercase the value and remove all characters that are not in
        '[a-z0-9]'.

    Args:
        distro (Optional[str]): Distribution name, e.g. 'Rocky9'.

    Returns:
        Optional[str]: Sanitized distribution name or None if empty.

    """
    if not distro:
        return None
    return _DISTRO_INVALID_CHARS.sub("", distro.lower()) or None


def build_platform_tag(
    platform_name: str,
    distro: Optional[str] = None,
    arch: Optional[str] = None,
) -> str:
    """Build platform tag.

    Distro is ignored for other platforms than linux.

    Args:
        platform_name (str): Platform name.
        distro (Optional[str]): Linux distribution name.
        arch (Optional[str]): CPU architecture.

    Returns:
        str: Platform tag, e.g. 'linux-rocky9-x86_64'.

    """
    platform_name = normalize_platform_name(platform_name)
    parts = [platform_name]
    distro = sanitize_distro(distro)
    if distro and platform_name == "linux":
        parts.append(distro)
    arch = normalize_arch(arch)
    if arch:
        parts.append(arch)
    return "-".join(parts)


def parse_platform_tag(
    platform_tag: str
) -> tuple[str, Optional[str], Optional[str]]:
    """Parse platform tag to platform name, distro and arch.

    Args:
        platform_tag (str): Platform tag, e.g. 'linux-rocky9-x86_64'.

    Returns:
        tuple[str, Optional[str], Optional[str]]: Platform name, distro
            and arch.

    Raises:
        ValueError: When platform tag is not valid.

    """
    parts = (platform_tag or "").split("-")
    platform_name = parts.pop(0)
    if platform_name not in KNOWN_PLATFORMS:
        raise ValueError(f"Invalid platform in tag '{platform_tag}'")

    arch = None
    if parts and parts[-1] in KNOWN_ARCHS:
        arch = parts.pop(-1)

    distro = None
    if parts:
        distro = parts.pop(0)
        if (
            parts
            or platform_name != "linux"
            or distro in KNOWN_ARCHS
            or sanitize_distro(distro) != distro
        ):
            raise ValueError(f"Invalid platform tag '{platform_tag}'")
    return platform_name, distro, arch


def get_platform_tag_fallbacks(
    platform_name: str,
    distro: Optional[str] = None,
    arch: Optional[str] = None,
) -> list[str]:
    """Platform tags to look for, most specific first.

    1. '{platform}-{distro}-{arch}' (if distro and arch)
    2. '{platform}-{distro}' (if distro)
    3. '{platform}-{arch}' (if arch)
    4. '{platform}'

    Args:
        platform_name (str): Platform name.
        distro (Optional[str]): Linux distribution name.
        arch (Optional[str]): CPU architecture.

    Returns:
        list[str]: Platform tags.

    """
    platform_name = normalize_platform_name(platform_name)
    if platform_name != "linux":
        distro = None
    distro = sanitize_distro(distro)
    arch = normalize_arch(arch)

    output = []
    for item_distro, item_arch in (
        (distro, arch),
        (distro, None),
        (None, arch),
        (None, None),
    ):
        tag = build_platform_tag(platform_name, item_distro, item_arch)
        if tag not in output:
            output.append(tag)
    return output


@dataclass(frozen=True)
class PlatformIdentity:
    """Identity of platform where AYON launcher is running.

    Args:
        platform_name (str): Platform name.
        distro (Optional[str]): Linux distribution name.
        arch (Optional[str]): CPU architecture.

    """
    platform_name: str
    distro: Optional[str] = None
    arch: Optional[str] = None

    @property
    def platform_tag(self) -> str:
        return build_platform_tag(self.platform_name, self.distro, self.arch)

    @property
    def fallback_tags(self) -> list[str]:
        return get_platform_tag_fallbacks(
            self.platform_name, self.distro, self.arch
        )

    @classmethod
    def from_platform_tag(cls, platform_tag: str) -> "PlatformIdentity":
        return cls(*parse_platform_tag(platform_tag))

    def get_variant_priority(
        self,
        platform_name: Optional[str],
        distro: Optional[str] = None,
        arch: Optional[str] = None,
    ) -> Optional[int]:
        """Priority of variant (installer, package) for this identity.

        Variant is compatible when platform is same and distro/arch are
            equal or 'None' (generic).

        Args:
            platform_name (Optional[str]): Platform of the variant.
            distro (Optional[str]): Distro of the variant.
            arch (Optional[str]): Arch of the variant.

        Returns:
            Optional[int]: Lower value is better match. 'None' if variant is
                not compatible.

        """
        if not platform_name:
            return None
        platform_name = normalize_platform_name(platform_name)
        if platform_name != self.platform_name:
            return None
        # Distro does not make sense on other platforms than linux
        if platform_name != "linux":
            distro = None
        tag = build_platform_tag(platform_name, distro, arch)
        fallback_tags = self.fallback_tags
        if tag in fallback_tags:
            return fallback_tags.index(tag)
        return None

    def is_compatible_with(self, other: "PlatformIdentity") -> bool:
        """Other identity can run where this identity runs.

        Args:
            other (PlatformIdentity): Identity of other build.

        Returns:
            bool: True if other identity is compatible.

        """
        return self.get_variant_priority(
            other.platform_name, other.distro, other.arch
        ) is not None

    def to_data(self) -> dict[str, Optional[str]]:
        return {
            "platform": self.platform_name,
            "distro_short": self.distro,
            "arch": self.arch,
            "platform_tag": self.platform_tag,
        }


def find_platform_tag_value(
    mapping: Mapping[str, Any],
    identity: PlatformIdentity,
) -> tuple[Optional[str], Any]:
    """Find value in mapping by platform tag using fallback chain.

    First tag that exists in mapping with non-empty value wins.

    Args:
        mapping (Mapping[str, Any]): Values by platform tag, e.g.
            'dependencyPackages' of a bundle.
        identity (PlatformIdentity): Identity to look for.

    Returns:
        tuple[Optional[str], Any]: Used platform tag and the value. Both are
            'None' if nothing was found.

    """
    if not mapping:
        return None, None
    for tag in identity.fallback_tags:
        value = mapping.get(tag)
        if value:
            return tag, value
    return None, None


def _detect_linux_distro() -> Optional[str]:
    try:
        import distro

        distro_id = distro.id()
        major_version = distro.major_version()

    except Exception:
        try:
            os_release = platform.freedesktop_os_release()
        except Exception:
            return None
        distro_id = os_release.get("ID")
        major_version = (os_release.get("VERSION_ID") or "").split(".")[0]

    if not distro_id:
        return None
    return sanitize_distro(f"{distro_id}{major_version or ''}")


def detect_runtime_identity() -> PlatformIdentity:
    """Detect platform identity of current process.

    Arch is based on 'platform.machine()' which reflects architecture
        of current python process (e.g. 'x86_64' under Rosetta on macOS).

    Returns:
        PlatformIdentity: Identity of current process.

    """
    platform_name = normalize_platform_name(platform.system())
    distro = None
    if platform_name == "linux":
        distro = _detect_linux_distro()
    return PlatformIdentity(
        platform_name,
        distro,
        normalize_arch(platform.machine()),
    )


def get_build_info_filepath(root: str) -> Optional[str]:
    """Path to build info file in AYON launcher root.

    Args:
        root (str): Directory where AYON launcher executable is.

    Returns:
        Optional[str]: Path to build info file if exists.

    """
    if not root:
        return None
    roots = [root]
    # Same lookup as for 'version' file on macOS
    if platform.system().lower() == "darwin":
        roots.insert(0, os.path.join(os.path.dirname(root), "Resources"))

    for item in roots:
        path = os.path.join(item, BUILD_INFO_FILENAME)
        if os.path.exists(path):
            return path
    return None


def load_build_info(root: str) -> Optional[dict[str, Any]]:
    """Load build info from AYON launcher root.

    Args:
        root (str): Directory where AYON launcher executable is.

    Returns:
        Optional[dict[str, Any]]: Build info data or None if not available.

    """
    path = get_build_info_filepath(root)
    if not path:
        return None
    try:
        with open(path, "r") as stream:
            data = json.load(stream)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return data


def get_identity_from_build_info(
    build_info: Optional[dict[str, Any]]
) -> Optional[PlatformIdentity]:
    """Platform identity from build info data.

    Args:
        build_info (Optional[dict[str, Any]]): Build info data.

    Returns:
        Optional[PlatformIdentity]: Identity or None if build info does not
            contain platform information.

    """
    if not build_info:
        return None
    platform_name = normalize_platform_name(build_info.get("platform"))
    if platform_name not in KNOWN_PLATFORMS:
        return None
    distro = None
    if platform_name == "linux":
        distro = sanitize_distro(build_info.get("distro_short"))
    return PlatformIdentity(
        platform_name,
        distro,
        normalize_arch(build_info.get("arch")),
    )


def get_executable_identity(executable: str) -> Optional[PlatformIdentity]:
    """Platform identity of AYON launcher executable.

    Args:
        executable (str): Path to AYON launcher executable.

    Returns:
        Optional[PlatformIdentity]: Identity or None if is unknown, e.g.
            build created by older AYON launcher version.

    """
    if not executable:
        return None
    return get_identity_from_build_info(
        load_build_info(os.path.dirname(executable))
    )


def is_executable_compatible(
    executable: str,
    identity: Optional[PlatformIdentity] = None,
) -> bool:
    """Executable can be used by the platform identity.

    Executables without build info (e.g. built by older version) are
        considered compatible because their identity is unknown.

    Args:
        executable (str): Path to AYON launcher executable.
        identity (Optional[PlatformIdentity]): Platform identity. Identity
            of running launcher is used if not passed.

    Returns:
        bool: False if executable is known to be built for other
            platform variant.

    """
    executable_identity = get_executable_identity(executable)
    if executable_identity is None:
        return True
    if identity is None:
        identity = get_launcher_identity()
    return identity.is_compatible_with(executable_identity)


def _get_identity_from_env() -> Optional[PlatformIdentity]:
    platform_tag = os.getenv(PLATFORM_TAG_ENV_KEY)
    if not platform_tag:
        return None
    try:
        return PlatformIdentity.from_platform_tag(platform_tag)
    except ValueError:
        print(
            f"Invalid value '{platform_tag}' of '{PLATFORM_TAG_ENV_KEY}'"
            " environment variable. Ignoring it."
        )
    return None


def _get_launcher_root() -> Optional[str]:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.getenv("AYON_ROOT")


def get_launcher_identity() -> PlatformIdentity:
    """Platform identity of running AYON launcher.

    Order of resolution:
    1. 'AYON_LAUNCHER_PLATFORM_TAG' environment variable (testing).
    2. Build info baked into the build.
    3. Runtime detection (e.g. running from code).

    Returns:
        PlatformIdentity: Identity of running AYON launcher.

    """
    global _RESOLVED_IDENTITY

    identity = _get_identity_from_env()
    if identity is not None:
        return identity

    if _RESOLVED_IDENTITY is None:
        identity = get_identity_from_build_info(
            load_build_info(_get_launcher_root())
        )
        if identity is None:
            identity = detect_runtime_identity()
        _RESOLVED_IDENTITY = identity
    return _RESOLVED_IDENTITY
