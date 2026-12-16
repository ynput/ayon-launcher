"""Server requests made on startup by connection and distribution logic.

No AYON server is needed, requests are replaced with fakes.
"""
import json
import os
import platform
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

from ayon_common.connection import credentials  # noqa: E402
from ayon_common.distribution import control  # noqa: E402

PLATFORM_NAME = platform.system().lower()
PACKAGE_FILENAME = "ayon_2601010000_test.zip"


class FakeConnection:
    def __init__(self, valid_token=True, username="artist"):
        self.has_valid_token = valid_token
        self.access_token_username = username if valid_token else None

    def get(self, *args, **kwargs):
        pytest.fail("Unexpected server request")

    def get_user(self, *args, **kwargs):
        pytest.fail("Unexpected server request")


@pytest.fixture
def server_url(monkeypatch):
    monkeypatch.setenv("AYON_SERVER_URL", "http://localhost:5000")


def test_connect_without_url_does_not_connect(monkeypatch):
    monkeypatch.delenv("AYON_SERVER_URL", raising=False)
    monkeypatch.setattr(
        credentials, "create_global_connection", pytest.fail
    )
    assert credentials.connect_and_check_login() == (True, True)


def test_connect_to_unreachable_server(monkeypatch, server_url):
    def create_global_connection():
        raise ConnectionError("Server is down")

    monkeypatch.setattr(
        credentials, "create_global_connection", create_global_connection
    )
    assert credentials.connect_and_check_login() == (True, True)


@pytest.mark.parametrize(
    "valid_token, username, expected",
    [
        (True, None, (False, False)),
        (False, None, (False, True)),
        (True, "artist", (False, False)),
        (True, "other", (False, True)),
    ],
)
def test_connect_validates_once(
    monkeypatch, server_url, valid_token, username, expected
):
    created = []

    def create_global_connection():
        con = FakeConnection(valid_token=valid_token)
        created.append(con)
        return con

    monkeypatch.setattr(
        credentials, "create_global_connection", create_global_connection
    )
    assert credentials.connect_and_check_login(username) == expected
    assert len(created) == 1

def _bundle(name, **kwargs):
    data = {
        "name": name,
        "isProduction": False,
        "isStaging": False,
        "isDev": False,
        "activeUser": None,
        "installerVersion": None,
        "addons": {},
        "dependencyPackages": {PLATFORM_NAME: PACKAGE_FILENAME},
    }
    data.update(kwargs)
    return data


@pytest.fixture
def distribution_env(monkeypatch):
    for key in (
        "AYON_STUDIO_BUNDLE_NAME",
        "AYON_BUNDLE_NAME",
        "AYON_PROJECT_NAME",
        "AYON_USE_DEV",
        "AYON_USE_STAGING",
    ):
        monkeypatch.delenv(key, raising=False)


def _create_distribution(tmp_path, use_dev=False):
    return control.AYONDistribution(
        addon_dirpath=str(tmp_path / "addons"),
        dependency_dirpath=str(tmp_path / "dependency_packages"),
        bundles_info=[
            _bundle("production", isProduction=True),
            _bundle("dev", isDev=True, activeUser="artist"),
        ],
        use_dev=use_dev,
        use_staging=False,
        skip_installer_dist=True,
    )


def _store_progress(dirpath, state="done", **kwargs):
    os.makedirs(dirpath, exist_ok=True)
    progress_info = {
        "state": state,
        "progress_id": "test",
        "checksum": "abc",
        "checksum_algorithm": "sha256",
    }
    progress_info.update(kwargs)
    with open(os.path.join(dirpath, "dist_progress.json"), "w") as stream:
        json.dump(progress_info, stream)


def _fail_request(*args, **kwargs):
    pytest.fail("Unexpected server request")


@pytest.mark.parametrize(
    "dirname", [PACKAGE_FILENAME, os.path.splitext(PACKAGE_FILENAME)[0]]
)
def test_distributed_dependency_package_skips_server(
    monkeypatch, tmp_path, distribution_env, dirname
):
    monkeypatch.setattr(control.ayon_api, "get", _fail_request)
    monkeypatch.setattr(
        control.ayon_api, "get_dependency_packages", _fail_request
    )
    package_dir = tmp_path / "dependency_packages" / dirname
    # Variant of package is stored when it is distributed
    _store_progress(str(package_dir), distro_short=None, arch=None)

    dist_item = _create_distribution(tmp_path).get_dependency_dist_item()
    assert dist_item.state == control.UpdateState.UPDATED
    assert not dist_item.need_distribution
    assert dist_item.target_dirpath == str(package_dir)


def test_package_distributed_by_older_launcher_requests_server(
    monkeypatch, tmp_path, distribution_env
):
    """Older launchers don't store variant of package to progress file.

    Package of plain platform key may be built for other arch, so server
        has to tell it.
    """
    requested = []

    def get_dependency_packages():
        requested.append(True)
        return {"packages": [{
            "filename": PACKAGE_FILENAME,
            "platform": PLATFORM_NAME,
            "checksum": "abc",
            "checksumAlgorithm": "sha256",
            "sources": [{"type": "server"}],
            "sourceAddons": {},
            "pythonModules": {},
        }]}

    monkeypatch.setattr(
        control.ayon_api, "get_dependency_packages", get_dependency_packages
    )
    package_dir = (
        tmp_path
        / "dependency_packages"
        / os.path.splitext(PACKAGE_FILENAME)[0]
    )
    _store_progress(str(package_dir))

    dist_item = _create_distribution(tmp_path).get_dependency_dist_item()
    assert requested == [True]
    assert dist_item.state == control.UpdateState.UPDATED
    assert dist_item.target_dirpath == str(package_dir)


@pytest.mark.parametrize("state", [None, "moving", "failed"])
def test_missing_dependency_package_requests_server(
    monkeypatch, tmp_path, distribution_env, state
):
    requested = []

    def get_dependency_packages():
        requested.append(True)
        return {"packages": [{
            "filename": PACKAGE_FILENAME,
            "platform": PLATFORM_NAME,
            "checksum": "abc",
            "checksumAlgorithm": "sha256",
            "sources": [{"type": "server"}],
            "sourceAddons": {},
            "pythonModules": {},
        }]}

    monkeypatch.setattr(
        control.ayon_api, "get_dependency_packages", get_dependency_packages
    )
    if state is not None:
        _store_progress(
            str(tmp_path / "dependency_packages" / PACKAGE_FILENAME), state
        )

    dist_item = _create_distribution(tmp_path).get_dependency_dist_item()
    assert requested == [True]
    assert dist_item.need_distribution
    assert dist_item.sources


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("package.zip", ("package", "package.zip")),
        ("package.ZIP", ("package", "package.ZIP")),
        ("package_1.2.zip", ("package_1.2", "package_1.2.zip")),
        ("package_1.2", ("package_1.2", None)),
        ("package.tar.gz", ("package.tar.gz", None)),
        (".zip", (".zip", None)),
    ],
)
def test_dependency_package_dirnames(filename, expected):
    assert control._get_dependency_package_dirnames(filename) == expected


def _mock_dependency_packages(monkeypatch):
    def get_dependency_packages():
        return {"packages": [{
            "filename": PACKAGE_FILENAME,
            "platform": PLATFORM_NAME,
            "checksum": "abc",
            "checksumAlgorithm": "sha256",
            "sources": [{"type": "server"}],
            "sourceAddons": {},
            "pythonModules": {},
        }]}

    monkeypatch.setattr(
        control.ayon_api, "get_dependency_packages", get_dependency_packages
    )
    monkeypatch.setattr(
        control.ayon_api, "get_server_api_connection", FakeConnection
    )


@pytest.mark.parametrize(
    "new_state, legacy_state, expected_dirname, expected_updated",
    [
        # New packages are extracted to directory without '.zip'
        (None, None, "new", False),
        (None, "failed", "new", False),
        ("moving", "moving", "new", False),
        ("done", "done", "new", True),
        (None, "done", "legacy", True),
        ("moving", "done", "legacy", True),
        # Older launcher is distributing to legacy directory, it is not
        #   taken over
        (None, "moving", "new", False),
    ],
)
def test_dependency_package_target_dir(
    monkeypatch,
    tmp_path,
    distribution_env,
    new_state,
    legacy_state,
    expected_dirname,
    expected_updated,
):
    _mock_dependency_packages(monkeypatch)
    dirpaths = {
        "new": tmp_path / "dependency_packages" / (
            os.path.splitext(PACKAGE_FILENAME)[0]
        ),
        "legacy": tmp_path / "dependency_packages" / PACKAGE_FILENAME,
    }
    if new_state is not None:
        _store_progress(str(dirpaths["new"]), new_state)
    if legacy_state is not None:
        _store_progress(str(dirpaths["legacy"]), legacy_state)

    dist_item = _create_distribution(tmp_path).get_dependency_dist_item()
    assert dist_item.target_dirpath == str(dirpaths[expected_dirname])
    assert (
        dist_item.state == control.UpdateState.UPDATED
    ) == expected_updated


def test_dependency_package_legacy_dir_autofix(
    monkeypatch, tmp_path, distribution_env
):
    """Package extracted by launcher without progress files is used."""
    _mock_dependency_packages(monkeypatch)
    dependency_dir = tmp_path / "dependency_packages"
    legacy_dir = dependency_dir / PACKAGE_FILENAME
    (legacy_dir / "dependencies").mkdir(parents=True)
    with open(dependency_dir / "dependency.json", "w") as stream:
        json.dump({PACKAGE_FILENAME: {}}, stream)

    dist_item = _create_distribution(tmp_path).get_dependency_dist_item()
    assert dist_item.target_dirpath == str(legacy_dir)
    assert dist_item.state == control.UpdateState.UPDATED
    assert control._read_progress_file(str(legacy_dir))["state"] == "done"


@pytest.mark.parametrize("legacy_state", ["moving", "failed"])
def test_dependency_package_legacy_dir_in_progress(
    monkeypatch, tmp_path, distribution_env, legacy_state
):
    """Legacy directory of other process is not autofixed or taken over."""
    _mock_dependency_packages(monkeypatch)
    dependency_dir = tmp_path / "dependency_packages"
    legacy_dir = dependency_dir / PACKAGE_FILENAME
    (legacy_dir / "dependencies").mkdir(parents=True)
    _store_progress(str(legacy_dir), legacy_state)
    with open(dependency_dir / "dependency.json", "w") as stream:
        json.dump({PACKAGE_FILENAME: {}}, stream)

    dist_item = _create_distribution(tmp_path).get_dependency_dist_item()
    assert dist_item.target_dirpath == str(
        dependency_dir / os.path.splitext(PACKAGE_FILENAME)[0]
    )
    assert dist_item.state == control.UpdateState.OUTDATED
    assert control._read_progress_file(str(legacy_dir))["state"] == (
        legacy_state
    )


def test_production_does_not_request_user(
    monkeypatch, tmp_path, distribution_env
):
    monkeypatch.setattr(control.ayon_api, "get", _fail_request)
    monkeypatch.setattr(control.ayon_api, "get_user", _fail_request)
    monkeypatch.setattr(
        control.ayon_api, "get_server_api_connection", _fail_request
    )

    distribution = _create_distribution(tmp_path)
    assert distribution.studio_bundle_to_use.name == "production"


def test_dev_bundle_uses_token_username(
    monkeypatch, tmp_path, distribution_env
):
    monkeypatch.setattr(control.ayon_api, "get", _fail_request)
    monkeypatch.setattr(control.ayon_api, "get_user", _fail_request)
    monkeypatch.setattr(
        control.ayon_api, "get_server_api_connection", FakeConnection
    )

    distribution = _create_distribution(tmp_path, use_dev=True)
    assert distribution.studio_bundle_to_use.name == "dev"
