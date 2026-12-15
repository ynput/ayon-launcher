"""Shared utilities for AYON build tools."""

from __future__ import annotations

import importlib.metadata
import logging
import subprocess
import sys
import sysconfig
from pathlib import Path

import blessed
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO_ROOT = Path(__file__).resolve().parents[1]

term = blessed.Terminal()

# -----------------------------------------------------------------
# Logger setup
# -----------------------------------------------------------------


class _CustomFormatter(logging.Formatter):
    """Custom formatter with prefixed output mimicking blessed style."""

    _PREFIXES = {
        logging.INFO: term.aquamarine3(">>> "),
        logging.ERROR: term.orangered2("!!! "),
        logging.WARNING: term.tan1("... "),
        logging.DEBUG: term.darkolivegreen3("--- "),
    }

    def format(self, record: logging.LogRecord) -> str:
        """Format log record with prefixed style.

        Args:
            record: The log record to format.

        Returns:
            Formatted log message string.
        """
        prefix = self._PREFIXES.get(record.levelno, "--- ")
        return f"{prefix}{record.getMessage()}"


def get_logger(name: str) -> logging.Logger:
    """Get a logger with custom formatting.

    Idempotent — calling this multiple times for the same *name*
    will not add duplicate handlers.

    Args:
        name: Logger name (typically ``__name__``).

    Returns:
        Configured :class:`logging.Logger` instance.
    """
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)

    # Guard against duplicate handlers on re-import / repeated calls.
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(_CustomFormatter())
        logger.addHandler(handler)

    # Prevent propagation to the root logger to avoid double output.
    logger.propagate = False

    return logger


# -----------------------------------------------------------------
# Runtime packages
# -----------------------------------------------------------------


def get_runtime_package_names() -> set[str]:
    """Get names of Python packages AYON launcher needs at runtime.

    Packages of optional dependencies, e.g. the 'dev' extra, are not
    included. They are installed in the build environment, but must not
    be part of the build.

    Returns:
        set[str]: Normalized package names, e.g. 'pyyaml'.

    """
    output = subprocess.run(
        [
            "uv", "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--no-header",
            "--no-annotate",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    names = set()
    for line in output.splitlines():
        if not line or line.startswith(("#", "-")):
            continue
        requirement = Requirement(line)
        if requirement.marker is None or requirement.marker.evaluate():
            names.add(canonicalize_name(requirement.name))
    return names


def get_dev_only_site_packages_names() -> set[str]:
    """Get names of site-packages items not needed at runtime.

    Items of installed packages that are not runtime packages, e.g.
    'rich' and 'rich-15.0.0.dist-info'. Items shared with a runtime
    package are not included.

    Returns:
        set[str]: Names of files and folders in site-packages.

    """
    runtime_package_names = get_runtime_package_names()
    runtime_items = set()
    dev_only_items = set()
    site_packages = sysconfig.get_paths()["purelib"]
    for dist in importlib.metadata.distributions(path=[site_packages]):
        items = {
            path.parts[0]
            for path in dist.files or []
            if path.parts[0] not in ("..", "__pycache__")
        }
        if canonicalize_name(dist.name) in runtime_package_names:
            runtime_items |= items
        else:
            dev_only_items |= items
    return dev_only_items - runtime_items
