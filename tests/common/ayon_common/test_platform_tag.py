"""Platform tags and picking of installer and dependency package variants.

No AYON server is needed.
"""
import json
import os
import sys

import pytest

# 'ayon_common' is imported as top level package, same as in 'start.py'
sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        ),
        "common",
    ),
)

from ayon_common import platform_tag  # noqa: E402
from ayon_common.platform_tag import (  # noqa: E402
    PlatformIdentity,
    build_platform_tag,
    get_platform_tag_fallbacks,
    normalize_arch,
    parse_platform_tag,
    sanitize_distro,
)
from ayon_common.distribution import control  # noqa: E402


@pytest.mark.parametrize(
    "value, expected",
    [
        ("x86_64", "x86_64"),
        ("AMD64", "x86_64"),
        ("x64", "x86_64"),
        ("arm64", "arm64"),
        ("ARM64", "arm64"),
        ("aarch64", "arm64"),
        ("armv8l", "arm64"),
        ("ppc64le", "ppc64le"),
        ("", None),
        (None, None),
    ],
)
def test_normalize_arch(value, expected):
    assert normalize_arch(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("rocky9", "rocky9"),
        ("Ubuntu-22", "ubuntu22"),
        ("opensuse-leap15", "opensuseleap15"),
        ("", None),
        ("-", None),
        (None, None),
    ],
)
def test_sanitize_distro(value, expected):
    assert sanitize_distro(value) == expected


@pytest.mark.parametrize(
    "args, expected",
    [
        (("windows",), "windows"),
        (("windows", None, "AMD64"), "windows-x86_64"),
        (("windows", "rocky9", "arm64"), "windows-arm64"),
        (("darwin", None, "arm64"), "darwin-arm64"),
        (("linux",), "linux"),
        (("linux", "rocky9"), "linux-rocky9"),
        (("linux", None, "x86_64"), "linux-x86_64"),
        (("linux", "rocky9", "x86_64"), "linux-rocky9-x86_64"),
    ],
)
def test_build_platform_tag(args, expected):
    assert build_platform_tag(*args) == expected


@pytest.mark.parametrize(
    "tag, expected",
    [
        ("windows", ("windows", None, None)),
        ("windows-arm64", ("windows", None, "arm64")),
        ("darwin-x86_64", ("darwin", None, "x86_64")),
        ("linux-rocky9", ("linux", "rocky9", None)),
        ("linux-x86_64", ("linux", None, "x86_64")),
        ("linux-ubuntu22-arm64", ("linux", "ubuntu22", "arm64")),
    ],
)
def test_parse_platform_tag(tag, expected):
    assert parse_platform_tag(tag) == expected
    assert build_platform_tag(*expected) == tag


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "macos",
        "windows-rocky9",
        "darwin-rocky9-arm64",
        "linux-arm64-arm64",
        "linux-Rocky9",
        "linux-rocky-9-x86_64",
        "linux-rocky9-x86_64-extra",
    ],
)
def test_parse_invalid_platform_tag(tag):
    with pytest.raises(ValueError):
        parse_platform_tag(tag)


def test_fallback_chain():
    assert get_platform_tag_fallbacks("linux", "rocky9", "x86_64") == [
        "linux-rocky9-x86_64",
        "linux-rocky9",
        "linux-x86_64",
        "linux",
    ]
    assert get_platform_tag_fallbacks("linux", None, "arm64") == [
        "linux-arm64",
        "linux",
    ]
    # Distro is ignored on other platforms than linux
    assert get_platform_tag_fallbacks("darwin", "rocky9", "arm64") == [
        "darwin-arm64",
        "darwin",
    ]
    assert get_platform_tag_fallbacks("windows") == ["windows"]


def test_env_override(monkeypatch):
    monkeypatch.setenv(
        platform_tag.PLATFORM_TAG_ENV_KEY, "linux-ubuntu22-arm64"
    )
    assert platform_tag.get_launcher_identity() == PlatformIdentity(
        "linux", "ubuntu22", "arm64"
    )

    monkeypatch.setenv(platform_tag.PLATFORM_TAG_ENV_KEY, "invalid")
    assert platform_tag.get_launcher_identity().platform_name in (
        platform_tag.KNOWN_PLATFORMS
    )


def test_build_info_identity(tmp_path):
    executable = tmp_path / "ayon"
    assert platform_tag.get_executable_identity(str(executable)) is None
    assert platform_tag.is_executable_compatible(
        str(executable), PlatformIdentity("linux", "rocky9", "x86_64")
    )

    with open(tmp_path / platform_tag.BUILD_INFO_FILENAME, "w") as stream:
        json.dump(
            {
                "version": "1.8.0",
                "platform": "linux",
                "distro_short": "rocky9",
                "arch": "x86_64",
            },
            stream,
        )
    assert platform_tag.get_executable_identity(
        str(executable)
    ) == PlatformIdentity("linux", "rocky9", "x86_64")
    assert platform_tag.is_executable_compatible(
        str(executable), PlatformIdentity("linux", "rocky9", "x86_64")
    )
    assert not platform_tag.is_executable_compatible(
        str(executable), PlatformIdentity("linux", "rocky8", "x86_64")
    )
    assert not platform_tag.is_executable_compatible(
        str(executable), PlatformIdentity("linux", "rocky9", "arm64")
    )


def _installer(
    filename, platform_name, distro_short=None, arch=None, **kwargs
):
    data = {
        "filename": filename,
        "version": "1.8.0",
        "platform": platform_name,
        "size": 1,
        "checksum": "abc",
        "checksumAlgorithm": "sha256",
        "pythonVersion": "3.11.9",
        "pythonModules": {},
        "runtimePythonModules": {},
        "sources": [{"type": "server"}],
    }
    if distro_short:
        data["distroShort"] = distro_short
    if arch:
        data["arch"] = arch
    data.update(kwargs)
    return data


def _package(filename, platform_name, distro_short=None, arch=None):
    data = {
        "filename": filename,
        "platform": platform_name,
        "checksum": "abc",
        "checksumAlgorithm": "sha256",
        "sources": [{"type": "server"}],
        "sourceAddons": {},
        "pythonModules": {},
    }
    if distro_short:
        data["distroShort"] = distro_short
    if arch:
        data["arch"] = arch
    return data


def _bundle(dependency_packages):
    return {
        "name": "production",
        "isProduction": True,
        "isStaging": False,
        "isDev": False,
        "activeUser": None,
        "installerVersion": "1.8.0",
        "addons": {},
        "dependencyPackages": dependency_packages,
    }


@pytest.fixture
def distribution_env(monkeypatch):
    for key in (
        "AYON_STUDIO_BUNDLE_NAME",
        "AYON_BUNDLE_NAME",
        "AYON_PROJECT_NAME",
        "AYON_USE_DEV",
        "AYON_USE_STAGING",
        platform_tag.PLATFORM_TAG_ENV_KEY,
    ):
        monkeypatch.delenv(key, raising=False)


def _create_distribution(
    tmp_path,
    identity,
    installers=None,
    packages=None,
    dependency_packages=None,
):
    return control.AYONDistribution(
        addon_dirpath=str(tmp_path / "addons"),
        dependency_dirpath=str(tmp_path / "dependency_packages"),
        installers_info=installers or [],
        dependency_packages_info=packages or [],
        bundles_info=[_bundle(dependency_packages or {})],
        use_dev=False,
        use_staging=False,
        active_user="artist",
        platform_identity=identity,
    )


INSTALLERS = [
    _installer("AYON-1.8.0-win-setup.exe", "windows", arch="x86_64"),
    _installer("AYON-1.8.0-win-arm64-setup.exe", "windows", arch="arm64"),
    _installer("AYON-1.8.0-macos-arm64.dmg", "darwin", arch="arm64"),
    _installer("AYON-1.8.0-macos-x86_64.dmg", "darwin", arch="x86_64"),
    _installer(
        "AYON-1.8.0-linux-rocky9-x86_64.tar.gz", "linux", "rocky9", "x86_64"
    ),
    _installer(
        "AYON-1.8.0-linux-ubuntu22-x86_64.tar.gz",
        "linux",
        "ubuntu22",
        "x86_64",
    ),
    # Generic linux installer without distro and arch
    _installer("AYON-1.8.0-linux.tar.gz", "linux"),
    _installer(
        "AYON-1.7.0-linux-rocky9-x86_64.tar.gz",
        "linux",
        "rocky9",
        "x86_64",
        version="1.7.0",
    ),
]


@pytest.mark.parametrize(
    "identity, expected",
    [
        (
            PlatformIdentity("windows", None, "x86_64"),
            "AYON-1.8.0-win-setup.exe",
        ),
        (
            PlatformIdentity("windows", None, "arm64"),
            "AYON-1.8.0-win-arm64-setup.exe",
        ),
        (
            PlatformIdentity("darwin", None, "arm64"),
            "AYON-1.8.0-macos-arm64.dmg",
        ),
        (
            PlatformIdentity("darwin", None, "x86_64"),
            "AYON-1.8.0-macos-x86_64.dmg",
        ),
        (
            PlatformIdentity("linux", "rocky9", "x86_64"),
            "AYON-1.8.0-linux-rocky9-x86_64.tar.gz",
        ),
        (
            PlatformIdentity("linux", "ubuntu22", "x86_64"),
            "AYON-1.8.0-linux-ubuntu22-x86_64.tar.gz",
        ),
        # Fallback to generic installer
        (
            PlatformIdentity("linux", "rocky8", "x86_64"),
            "AYON-1.8.0-linux.tar.gz",
        ),
        (
            PlatformIdentity("linux", "rocky9", "arm64"),
            "AYON-1.8.0-linux.tar.gz",
        ),
    ],
)
def test_installer_item(tmp_path, distribution_env, identity, expected):
    distribution = _create_distribution(tmp_path, identity, INSTALLERS)
    assert distribution.installer_item.filename == expected


def test_installer_item_legacy_server(tmp_path, distribution_env):
    """Server without platform variants does not return 'distroShort'
        and 'arch'.

    """
    installers = [_installer("AYON-1.8.0-macos.dmg", "darwin")]
    distribution = _create_distribution(
        tmp_path, PlatformIdentity("darwin", None, "arm64"), installers
    )
    assert distribution.installer_item.filename == "AYON-1.8.0-macos.dmg"


def test_missing_installer_variant(tmp_path, distribution_env):
    installers = [
        installer
        for installer in INSTALLERS
        if installer["filename"] != "AYON-1.8.0-macos-arm64.dmg"
    ]
    distribution = _create_distribution(
        tmp_path, PlatformIdentity("darwin", None, "arm64"), installers
    )
    assert distribution.installer_item is None
    distribution.distribute_installer()
    error = distribution.installer_dist_error
    assert "darwin-arm64" in error
    assert "darwin-x86_64" in error


PACKAGES = [
    _package("package_windows.zip", "windows"),
    _package("package_darwin.zip", "darwin"),
    _package("package_darwin_arm64.zip", "darwin", arch="arm64"),
    _package("package_darwin_x86_64.zip", "darwin", arch="x86_64"),
    _package("package_linux.zip", "linux"),
    _package("package_linux_rocky9.zip", "linux", "rocky9"),
    _package("package_linux_rocky9_arm64.zip", "linux", "rocky9", "arm64"),
    _package(
        "package_linux_rocky9_x86_64.zip", "linux", "rocky9", "x86_64"
    ),
]


@pytest.mark.parametrize(
    "identity, dependency_packages, expected",
    [
        # Old bundle with plain platform keys
        (
            PlatformIdentity("windows", None, "x86_64"),
            {"windows": "package_windows.zip", "linux": None},
            "package_windows.zip",
        ),
        (
            PlatformIdentity("linux", "rocky9", "x86_64"),
            {"linux": "package_linux.zip"},
            "package_linux.zip",
        ),
        (
            PlatformIdentity("darwin", None, "arm64"),
            {
                "darwin": None,
                "darwin-arm64": "package_darwin_arm64.zip",
            },
            "package_darwin_arm64.zip",
        ),
        (
            PlatformIdentity("darwin", None, "x86_64"),
            {"darwin-arm64": "package_darwin_arm64.zip"},
            None,
        ),
        (
            PlatformIdentity("linux", "rocky9", "x86_64"),
            {
                "linux": "package_linux.zip",
                "linux-rocky9": "package_linux_rocky9.zip",
                "linux-rocky9-arm64": "package_linux_rocky9_arm64.zip",
            },
            "package_linux_rocky9.zip",
        ),
        (
            PlatformIdentity("linux", "rocky9", "arm64"),
            {
                "linux": "package_linux.zip",
                "linux-rocky9": "package_linux_rocky9.zip",
                "linux-rocky9-arm64": "package_linux_rocky9_arm64.zip",
            },
            "package_linux_rocky9_arm64.zip",
        ),
        (
            PlatformIdentity("linux", "ubuntu22", "x86_64"),
            {
                "linux": "package_linux.zip",
                "linux-rocky9": "package_linux_rocky9.zip",
            },
            "package_linux.zip",
        ),
        # Package of fallback key is built for other arch
        (
            PlatformIdentity("darwin", None, "arm64"),
            {"darwin": "package_darwin_x86_64.zip"},
            None,
        ),
        (
            PlatformIdentity("linux", "rocky9", "arm64"),
            {
                "linux": "package_linux.zip",
                "linux-rocky9": "package_linux_rocky9_x86_64.zip",
            },
            "package_linux.zip",
        ),
        (
            PlatformIdentity("darwin", None, "x86_64"),
            {"darwin": "package_darwin_x86_64.zip"},
            "package_darwin_x86_64.zip",
        ),
    ],
)
def test_dependency_package_item(
    tmp_path, distribution_env, identity, dependency_packages, expected
):
    distribution = _create_distribution(
        tmp_path,
        identity,
        packages=PACKAGES,
        dependency_packages=dependency_packages,
    )
    item = distribution.dependency_package_item
    if expected is None:
        assert item is None
    else:
        assert item.filename == expected


def _write_done_progress(tmp_path, dirname, **kwargs):
    package_dir = tmp_path / "dependency_packages" / dirname
    package_dir.mkdir(parents=True)
    progress_info = {
        "state": "done",
        "progress_id": "test",
        "checksum": "abc",
        "checksum_algorithm": "sha256",
    }
    progress_info.update(kwargs)
    with open(package_dir / "dist_progress.json", "w") as stream:
        json.dump(progress_info, stream)


def test_distributed_dependency_package_uses_fallback(
    tmp_path, distribution_env
):
    _write_done_progress(
        tmp_path, "package_linux_rocky9", distro_short="rocky9", arch=None
    )
    distribution = _create_distribution(
        tmp_path,
        PlatformIdentity("linux", "rocky9", "x86_64"),
        dependency_packages={
            "linux": "package_linux.zip",
            "linux-rocky9": "package_linux_rocky9.zip",
        },
    )
    item = distribution._get_distributed_dependency_package()
    assert item.filename == "package_linux_rocky9.zip"
    assert item.platform_name == "linux"


def test_distributed_dependency_package_of_other_arch(
    tmp_path, distribution_env
):
    """Package of fallback key distributed by launcher of other arch."""
    _write_done_progress(
        tmp_path, "package_darwin", distro_short=None, arch="x86_64"
    )
    distribution = _create_distribution(
        tmp_path,
        PlatformIdentity("darwin", None, "arm64"),
        packages=PACKAGES,
        dependency_packages={"darwin": "package_darwin.zip"},
    )
    assert distribution._get_distributed_dependency_package() is None
    # Server does not know arch of the package, detected arch is used
    assert distribution.dependency_package_item is None


def test_distributed_dependency_package_by_older_launcher(
    tmp_path, distribution_env
):
    """Progress file of older launcher doesn't have variant of package."""
    _write_done_progress(tmp_path, "package_darwin")
    _write_done_progress(tmp_path, "package_darwin_arm64")

    # Server has to tell for which variant package of fallback key is
    distribution = _create_distribution(
        tmp_path,
        PlatformIdentity("darwin", None, "arm64"),
        dependency_packages={"darwin": "package_darwin.zip"},
    )
    assert distribution._get_distributed_dependency_package() is None

    # Package of exact key is validated by server
    distribution = _create_distribution(
        tmp_path,
        PlatformIdentity("darwin", None, "arm64"),
        dependency_packages={"darwin-arm64": "package_darwin_arm64.zip"},
    )
    item = distribution._get_distributed_dependency_package()
    assert item.filename == "package_darwin_arm64.zip"


def test_validate_dependency_package_content(tmp_path, distribution_env):
    distribution = _create_distribution(
        tmp_path, PlatformIdentity("darwin", None, "arm64")
    )
    content_dir = tmp_path / "content"
    lib_dir = content_dir / "dependencies" / "pkg"
    lib_dir.mkdir(parents=True)
    lib_path = lib_dir / "_core.so"
    # Mach-O x86_64
    lib_path.write_bytes(
        bytes.fromhex("cffaedfe07000001") + b"\x00" * 24
    )

    progress_metadata = {"distro_short": None, "arch": None}
    with pytest.raises(control.DistributionContentError) as exc_info:
        distribution._validate_dependency_package_content(
            "package_darwin.zip", progress_metadata, str(content_dir)
        )
    message = str(exc_info.value)
    assert "x86_64" in message
    assert "darwin-arm64" in message

    # Mach-O arm64, detected arch is stored to progress file
    lib_path.write_bytes(
        bytes.fromhex("cffaedfe0c000001") + b"\x00" * 24
    )
    distribution._validate_dependency_package_content(
        "package_darwin.zip", progress_metadata, str(content_dir)
    )
    assert progress_metadata["arch"] == "arm64"
