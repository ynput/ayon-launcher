"""Matching of local installer with installers on server before upload."""
import os
import sys

import pytest

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
)

from tools import installer_post_process  # noqa: E402
from tools.installer_post_process import InstallerInfo  # noqa: E402


class FakeResponse:
    def raise_for_status(self):
        pass


class FakeApi:
    def __init__(self, installers):
        self.installers = installers
        self.deleted = []
        self.created = []

    def get_installers(self):
        return {"installers": self.installers}

    def delete_installer(self, filename):
        self.deleted.append(filename)

    def post(self, endpoint, **kwargs):
        self.created.append(kwargs)
        return FakeResponse()


def _local_info(filename, platform_name, distro_short=None, arch=None):
    return InstallerInfo(
        version="1.8.0",
        platform=platform_name,
        filename=filename,
        installer_path=filename,
        python_version="3.11.9",
        checksum="local",
        checksum_algorithm="sha256",
        size=10,
        python_modules={},
        runtime_python_modules={},
        distro_short=distro_short,
        arch=arch,
    )


def _server_installer(
    filename,
    platform_name,
    distro_short=None,
    arch=None,
    supports_variants=True,
    **kwargs
):
    """Installer as returned by server.

    Server with platform variants does not return empty fields, but it
        always returns 'platformTag'.
    """
    data = {
        "filename": filename,
        "version": "1.8.0",
        "platform": platform_name,
        "pythonVersion": "3.11.9",
        "checksum": "server",
        "checksumAlgorithm": "sha256",
        "size": 10,
        "pythonModules": {},
        "runtimePythonModules": {},
    }
    if distro_short:
        data["distroShort"] = distro_short
    if supports_variants:
        if arch:
            data["arch"] = arch
        data["platformTag"] = "-".join(
            part for part in (platform_name, distro_short, arch) if part
        )
    data.update(kwargs)
    return data


def _find(installers, installer_info):
    return installer_post_process._find_matching_installer(
        FakeApi(installers), installer_info
    )


def test_exact_variant_after_generic():
    """Generic installer is not mistaken for exact variant."""
    installers = [
        _server_installer("AYON-1.8.0-linux.tar.gz", "linux"),
        _server_installer(
            "AYON-1.8.0-linux-rocky9-x86_64.tar.gz",
            "linux",
            "rocky9",
            "x86_64",
        ),
    ]
    info = _local_info(
        "AYON-1.8.0-linux-rocky9-x86_64-new.tar.gz",
        "linux",
        "rocky9",
        "x86_64",
    )
    matched = _find(installers, info)
    assert matched.filename == "AYON-1.8.0-linux-rocky9-x86_64.tar.gz"


def test_generic_installer_does_not_block_variant():
    installers = [_server_installer("AYON-1.8.0-linux.tar.gz", "linux")]
    info = _local_info(
        "AYON-1.8.0-linux-rocky9-x86_64.tar.gz", "linux", "rocky9", "x86_64"
    )
    assert _find(installers, info) is None

    api = FakeApi(installers)
    assert installer_post_process.create_installer(api, info, force=True)
    assert api.deleted == []
    assert api.created[0]["distroShort"] == "rocky9"
    assert api.created[0]["arch"] == "x86_64"


def test_other_variant_does_not_block_variant():
    installers = [
        _server_installer(
            "AYON-1.8.0-linux-ubuntu22-x86_64.tar.gz",
            "linux",
            "ubuntu22",
            "x86_64",
        ),
    ]
    info = _local_info(
        "AYON-1.8.0-linux-rocky9-x86_64.tar.gz", "linux", "rocky9", "x86_64"
    )
    assert _find(installers, info) is None


def test_same_filename_matches():
    installers = [
        _server_installer(
            "AYON-1.8.0-linux-rocky9-x86_64.tar.gz",
            "linux",
            "rocky9",
            "arm64",
        ),
    ]
    info = _local_info(
        "AYON-1.8.0-linux-rocky9-x86_64.tar.gz", "linux", "rocky9", "x86_64"
    )
    matched = _find(installers, info)
    assert matched.filename == info.filename


def test_same_installer_is_not_uploaded():
    info = _local_info(
        "AYON-1.8.0-macos-arm64.dmg", "darwin", arch="arm64"
    )
    installers = [
        _server_installer(
            info.filename, "darwin", arch="arm64", checksum="local"
        ),
    ]
    api = FakeApi(installers)
    assert not installer_post_process.create_installer(api, info, False)
    assert api.created == []


@pytest.mark.parametrize("server_distro", [None, "ubuntu22"])
def test_legacy_server_other_variant(server_distro):
    """Server without platform variants allows only one installer of
        version and platform.

    Servers 1.15.10+ store 'distroShort', older servers don't.
    """
    installers = [
        _server_installer(
            "AYON-1.8.0-linux-ubuntu22-x86_64.tar.gz",
            "linux",
            server_distro,
            supports_variants=False,
        ),
    ]
    info = _local_info(
        "AYON-1.8.0-linux-rocky9-x86_64.tar.gz", "linux", "rocky9", "x86_64"
    )
    matched = _find(installers, info)
    assert matched.filename == "AYON-1.8.0-linux-ubuntu22-x86_64.tar.gz"

    api = FakeApi(installers)
    expected = "different values"
    if server_distro:
        expected = "only one installer per version and platform"
    with pytest.raises(RuntimeError, match=expected):
        installer_post_process.create_installer(api, info, force=False)
    assert api.created == []

    assert installer_post_process.create_installer(api, info, force=True)
    assert api.deleted == ["AYON-1.8.0-linux-ubuntu22-x86_64.tar.gz"]
    assert len(api.created) == 1


def test_legacy_server_same_installer():
    """Server without platform variants does not return 'arch'."""
    info = _local_info(
        "AYON-1.8.0-macos-arm64.dmg", "darwin", arch="arm64"
    )
    installers = [
        _server_installer(
            info.filename,
            "darwin",
            supports_variants=False,
            checksum="local",
        ),
    ]
    api = FakeApi(installers)
    assert not installer_post_process.create_installer(api, info, False)
