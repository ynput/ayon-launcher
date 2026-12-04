"""Tests for build tool helpers in 'tools.utils'."""
import os
import sys

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
)

from tools import utils


def test_dev_packages_are_not_runtime_packages():
    """Packages of the 'dev' extra are not part of the build."""
    runtime_package_names = utils.get_runtime_package_names()
    assert "structlog" in runtime_package_names
    assert "rich" not in runtime_package_names
    assert "cx-freeze" not in runtime_package_names
    assert "pre-commit" not in runtime_package_names

    dev_only_names = utils.get_dev_only_site_packages_names()
    assert "rich" in dev_only_names
    assert "structlog" not in dev_only_names
