"""Script to fix frozen dependencies.

Because Pype code needs to run under different versions of Python interpreter
(yes, even Python 2) we need to include all dependencies as source code
without Python's system stuff. Cx-freeze puts everything into lib and compile
it as .pyc/.pyo files and that doesn't work for hosts like Maya 2020 with
their own Python interpreter and libraries.

This script will take ``site-packages`` and copy them to built Pype under
``dependencies`` directory. It will then compare stuff inside with ``lib``
folder in  frozen Pype, removing duplicities from there.

This must be executed after build finished and it is done by build PowerShell
script.

Note: Speedcopy can be used for copying if server-side copy is important for
speed.
"""

import contextlib
import copy
import datetime
import hashlib
import importlib
import importlib.util
import json
import os
import platform
import re
import shutil
import site
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any, Optional, Callable

import blessed
import enlighten
from packaging.utils import canonicalize_name

try:
    from . import utils
except ImportError:
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    utils = importlib.import_module("tools.utils")

CURRENT_DIR: Path = Path(os.path.dirname(os.path.abspath(__file__)))


def _import_platform_tag_module():
    """Import 'ayon_common.platform_tag' without importing 'ayon_common'.

    The module has no 3rd party dependencies, so it is imported directly from
        file to avoid importing 'ayon_common' package with its dependencies.

    """
    module_name = "_ayon_build_platform_tag"
    module = sys.modules.get(module_name)
    if module is not None:
        return module
    filepath = (
        CURRENT_DIR.parent / "common" / "ayon_common" / "platform_tag.py"
    )
    spec = importlib.util.spec_from_file_location(module_name, filepath)
    module = importlib.util.module_from_spec(spec)
    # Module must be in 'sys.modules' for dataclasses to work
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


platform_tag = _import_platform_tag_module()

_logger = utils.get_logger(__name__)
term = blessed.Terminal()
manager = enlighten.get_manager()


def _apple_codesign_enabled() -> bool:
    """Return True when macOS codesigning is enabled by environment."""
    return os.environ.get("AYON_APPLE_CODESIGN", "1") == "1"


def _apple_notarize_enabled() -> bool:
    """Return True when notarization should be requested.

    Notarization requires signed artifacts, so it is only considered enabled
    when both AYON_APPLE_NOTARIZE and AYON_APPLE_CODESIGN are enabled.
    """
    notarize = os.environ.get("AYON_APPLE_NOTARIZE", "0") == "1"
    if notarize and not _apple_codesign_enabled():
        _logger.warning(
            "AYON_APPLE_NOTARIZE=1 but AYON_APPLE_CODESIGN=0; "
            "skipping notarization for unsigned build."
        )
    return notarize and _apple_codesign_enabled()


def _windows_codesign_enabled() -> bool:
    """Return True when Windows code signing is enabled by environment."""
    return os.environ.get("AYON_WINDOWS_CODESIGN", "0") == "1"


def _find_signtool() -> str:
    """Find 'signtool.exe' used to sign Windows executables.

    The path can be enforced with 'AYON_WINDOWS_SIGNTOOL', otherwise
        it is looked up in PATH and in the newest installed Windows SDK.

    Returns:
        str: Path to signtool.exe.

    Raises:
        ValueError: If signtool.exe is not found.
    """
    signtool = os.environ.get("AYON_WINDOWS_SIGNTOOL")
    if signtool:
        return signtool

    signtool = shutil.which("signtool.exe")
    if signtool:
        return signtool

    program_files_x86 = os.getenv("PROGRAMFILES(X86)")
    if program_files_x86:
        sdk_bin = Path(program_files_x86) / "Windows Kits" / "10" / "bin"
        candidates = sorted(
            sdk_bin.glob("*/x64/signtool.exe"),
            key=lambda path: [
                int(part) if part.isdigit() else 0
                for part in path.parent.parent.name.split(".")
            ],
            reverse=True,
        )
        if candidates:
            return str(candidates[0])

    raise ValueError("Can't find signtool.exe")


def _get_windows_sign_command() -> str:
    """Return signtool command line without paths of signed files.

    Certificate selection depends on the certificate provider, so it is
        passed in as-is with 'AYON_WINDOWS_SIGNTOOL_ARGS', for example
        '/f C:\\cert.pfx', '/sha1 <thumbprint>' or
        '/dlib <dlib path> /dmdf <metadata path>'.

    Certificate password can be passed with 'AYON_WINDOWS_SIGN_PASSWORD',
        it is escaped so it can contain any characters.

    Returns:
        str: Command line for signing.

    Raises:
        ValueError: If 'AYON_WINDOWS_SIGNTOOL_ARGS' is not set.
    """
    sign_args = os.environ.get("AYON_WINDOWS_SIGNTOOL_ARGS", "").strip()
    if not sign_args:
        raise ValueError(
            "AYON_WINDOWS_CODESIGN=1 but AYON_WINDOWS_SIGNTOOL_ARGS is not set"
        )
    password = os.environ.get("AYON_WINDOWS_SIGN_PASSWORD")
    if password:
        password_arg = subprocess.list2cmdline([password])
        # Inno Setup logs the sign command, mask the escaped password too
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::add-mask::{password_arg}", flush=True)
        sign_args = f"{sign_args} /p {password_arg}"

    timestamp_url = (
        os.environ.get("AYON_WINDOWS_SIGN_TIMESTAMP_URL")
        or "http://timestamp.digicert.com"
    )
    return subprocess.list2cmdline([
        _find_signtool(), "sign",
        "/fd", "sha256",
        "/tr", timestamp_url,
        "/td", "sha256",
    ]) + f" {sign_args}"


def sign_windows_files(paths: list[Path]) -> None:
    """Sign Windows executables if signing is enabled.

    Args:
        paths (list[Path]): Paths to files to sign.
    """
    if not _windows_codesign_enabled():
        return

    _logger.info(f"Signing {', '.join(path.name for path in paths)}")
    command = " ".join([
        _get_windows_sign_command(),
        subprocess.list2cmdline([str(path) for path in paths]),
    ])
    # Not using 'run_with_output' because its error contains the command,
    #   which may contain the certificate password
    result = subprocess.run(command)
    if result.returncode != 0:
        raise RuntimeError("Signing of Windows executables failed")


def _get_iscc_sign_args() -> list[str]:
    """Return ISCC arguments that make Inno Setup sign its output.

    Inno Setup signs both setup and uninstaller executables when
        'SignToolName' is defined, see 'SignTool' in the .iss files.

    Returns:
        list[str]: Arguments for ISCC.exe.
    """
    if not _windows_codesign_enabled():
        return []

    # Inno Setup expands '$q' to a quote and '$f' to the signed file path
    command = (
        _get_windows_sign_command()
        .replace("$", "$$")
        .replace('"', "$q")
    )
    return [f"/Sayonsign={command} $f", "/DSignToolName=ayonsign"]


def _make_dmg_error_handler(
    context: str,
) -> Callable[[str], None]:
    """Return an ``on_error`` callback for DMG creation failures.

    The callback fetches the notarization log from Apple when a
    notarization ID can be extracted from the command output, then
    raises :class:`ValueError` with a message that includes *context*.

    Args:
        context: A short label for the DMG being created
            (e.g. ``"shim"`` or ``"installer"``).

    Returns:
        Callable that accepts the captured stdout string.
    """
    log_file = f"{context}-notary-error-log.json"

    def _handler(std_out: str) -> None:
        idm = re.search(r"id:\s*([\w\d-]+)", std_out)
        if idm:
            notarization_id = idm.group(1)
            p = subprocess.run(
                [
                    "xcrun",
                    "notarytool",
                    "log",
                    notarization_id,
                    "--keychain-profile",
                    os.environ["AYON_APPLE_NOTARIZE_KEYCHAIN_PROFILE"],
                    log_file,
                ],
                capture_output=True,
                text=True,
            )
            if p.returncode == 0:
                _logger.warning(
                    f"Notarization log saved to {log_file}"
                )
        raise ValueError(f"Failed to create {context} DMG image")

    return _handler


def run_with_output(
    args: list[str], on_error: Optional[Callable[[str], None]] = None
) -> None:
    """Run command with output.

    Args:
        args (list[str]): Command to run.
        on_error (Callable[[str], None], optional): Function to call
            when error occurs.
    """
    start = time.time()
    process = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,  # merge stderr into stdout
    )

    out = ""
    for line in process.stdout:  # type: ignore
        ln = line.decode("utf-8", errors="replace")
        sys.stdout.write(f"{term.bright_black}  │  {ln}")
        sys.stdout.flush()
        out += ln

    process.wait()

    elapsed = time.time() - start
    _logger.info(f"Command took {datetime.timedelta(seconds=elapsed)}")

    if process.returncode != 0:
        if not on_error:
            raise RuntimeError(f"Command failed: {args}")

        # 'on_error' is responsible for raising exceptions or not.
        on_error(out)


def count_folders(path: Path) -> int:
    """Recursively count items inside the given Path.

    Args:
        path (Path): Path to count.

    Returns:
        int: number of items.

    """
    cnt = 0
    for child in path.iterdir():
        if child.is_dir():
            cnt += 1
            cnt += count_folders(child)
    return cnt


def get_site_pkg() -> Optional[Path]:
    """Get the path to site-packages.

    Returns:
        Union[str, None]: Path to site-packages or None if not found.
    """

    # path to venv site packages
    sites = site.getsitepackages()

    # WARNING: this assumes that all we've got is path to venv itself and
    # another path ending with 'site-packages' as is default. But because
    # this must run under a different platform, we cannot easily check if this
    # path is the one, because under Linux and macOS site-packages are in a
    # different location.
    for s in sites:
        site_pkg = Path(s)
        if site_pkg.name == "site-packages":
            return site_pkg
    return None


def get_ayon_version(ayon_root: Path) -> str:
    """Get AYON version from version.py file.

    Args:
        ayon_root (Path): Path to AYON root.

    Returns:
        str: AYON version.
    """

    content = {}
    with open(ayon_root / "version.py") as fp:
        exec(fp.read(), content)

    return content["__version__"]


def _build_shim_windows(
    dst_shim_root: Path,
    shim_root: Path,
    release_root: Path,
    version: str,
):
    iscc_executable = _find_iscc()
    inno_setup_path = shim_root / "inno_setup.iss"

    dist_root = shim_root / "dist"
    if dist_root.exists():
        shutil.rmtree(str(dist_root))
    dist_root.mkdir(parents=True, exist_ok=True)
    shutil.copy(release_root / "ayon.exe", dist_root)
    shutil.copy(release_root / "ayon_console.exe", dist_root)
    shutil.copy(shim_root / "version", dist_root)
    sign_windows_files([
        dist_root / "ayon.exe",
        dist_root / "ayon_console.exe",
    ])

    env = os.environ.copy()
    installer_basename = "shim"
    filename = f"{installer_basename}.exe"
    src_installer_path = shim_root / filename
    dst_installer_path = dst_shim_root / filename
    if dst_installer_path.exists():
        os.remove(str(dst_installer_path))

    env["BUILD_SRC_DIR"] = str(dist_root.relative_to(shim_root))
    env["BUILD_DST_DIR"] = str(shim_root.relative_to(shim_root))
    env["BUILD_VERSION"] = version
    env["BUILD_DST_FILENAME"] = installer_basename
    # Error message must not contain the command, it may contain
    #   the certificate password
    return_code = subprocess.call(
        [iscc_executable, *_get_iscc_sign_args(), inno_setup_path],
        env=env,
        cwd=str(shim_root)
    )
    if return_code != 0:
        raise ValueError(f"Shim installer creation failed ({return_code})")
    if not src_installer_path.exists():
        raise ValueError("Installer was not created")
    shutil.move(src_installer_path, dst_shim_root)
    return dst_installer_path


def _build_shim_linux(
    dst_shim_root: Path,
    shim_root: Path,
    release_root: Path,
) -> Path:
    tar_path = dst_shim_root / "shim.tar.gz"
    # Open file in write mode to be sure that it exists
    with open(tar_path, "w"):
        pass

    resources_dir = (
        CURRENT_DIR.parent / "common" / "ayon_common" / "resources"
    )

    files = [
        (release_root / "ayon", "ayon"),
        (shim_root / "version", "version"),
        (shim_root / "ayon.desktop", "ayon.desktop"),
        (resources_dir / "AYON.png", "AYON.png"),
        (resources_dir / "AYON_staging.png", "AYON_staging.png"),
    ]

    with tarfile.open(tar_path, mode="w:gz") as tar:
        for src, dst in files:
            tar.add(src, arcname=dst)
    return tar_path


def _build_shim_darwin(dst_shim_root: Path, release_root: Path):
    _logger.info("Creating shim DMG image ...")

    if shutil.which("create-dmg") is None:
        raise ValueError("create-dmg is not available")

    dmg_path = dst_shim_root / "shim.dmg"
    app_filepath = release_root / "bundle" / "osx" / "AYON.app"

    # fmt: off
    args = [
        "create-dmg",
        "--volname", "AYON-shim-installer",
        "--window-pos", "200", "120",
        "--window-size", "600", "300",
        "--app-drop-link", "100", "50",
    ]
    # fmt: on

    if _apple_notarize_enabled():
        args += [
            "--codesign",
            os.environ["AYON_APPLE_SIGN_IDENTITY"],
            "--notarize",
            os.environ["AYON_APPLE_NOTARIZE_KEYCHAIN_PROFILE"],
        ]

    args += [
        str(dmg_path),
        str(app_filepath),
    ]

    _logger.info(f"creating shim.dmg: {app_filepath} -> {dmg_path}")

    run_with_output(args, on_error=_make_dmg_error_handler("shim"))

    return dmg_path


def copy_shim_to_build(ayon_root, build_content_root):
    """Copy shim executables and add metadata file next to it.

    Zip shim executable content and add metadata file with version and
        hash of shim zip file.

    Args:
        ayon_root (Path): Path to AYON root.
        build_content_root (Path): Path to build content directory.

    """
    _logger.info("Copying shim to build")
    shim_root = ayon_root / "shim"
    release_root = shim_root / "target" / "release"
    dst_shim_root = build_content_root / "shim"
    os.makedirs(dst_shim_root, exist_ok=True)
    dst_json_path = dst_shim_root / "shim.json"
    with open(shim_root / "version", "r") as stream:
        version = stream.read().strip()

    platform_name = platform.system().lower()
    if platform_name == "windows":
        shim_installer_path = _build_shim_windows(
            dst_shim_root, shim_root, release_root, version
        )
    elif platform_name == "linux":
        shim_installer_path = _build_shim_linux(
            dst_shim_root, shim_root, release_root
        )
    elif platform_name == "darwin":
        shim_installer_path = _build_shim_darwin(
            dst_shim_root, release_root
        )
    else:
        raise ValueError(f"Unknown platform '{platform_name}'")

    hash_obj = hashlib.sha256()
    with open(shim_installer_path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1000), b""):
            hash_obj.update(chunk) # type: ignore

    shim_data = {
        "version": version,
        "hash_type": "sha256",
        "hash_value": hash_obj.hexdigest(),
    }
    with open(dst_json_path, "w") as stream:
        json.dump(shim_data, stream)


def add_version_file(build_content_root: Path, ayon_version: str):
    """Add version file next to executable.

    The file has no extension and contains only the version string.

    Args:
        build_content_root (Path): Path to build content directory.
        ayon_version (str): AYON version.

    """
    # On macOS the version file should be located in 'Resources'
    #   instead of 'MacOS'
    if platform.system().lower() == "darwin":
        build_content_root = build_content_root.parent / "Resources"

    version_file_path = build_content_root / "version"
    version_file_path.write_text(ayon_version, encoding="utf-8")


def get_build_identity():
    """Platform identity of the build.

    Identity is based on the python used for the build. 'platform.machine()'
        returns architecture of the running python process, which matches
        architecture of the build (also under Rosetta on macOS).

    Returns:
        PlatformIdentity: Identity of the build.

    """
    identity = platform_tag.detect_runtime_identity()
    if identity.arch not in platform_tag.KNOWN_ARCHS:
        _logger.warning(
            f"Unknown build architecture '{identity.arch}'."
            " Server won't accept the installer."
        )
    if identity.platform_name == "linux" and not identity.distro:
        _logger.warning("Failed to detect Linux distribution of the build.")
    return identity


def add_build_info_file(
    build_content_root: Path,
    ayon_version: str,
    identity,
) -> None:
    """Add build info file next to executable.

    The file contains platform identity of the build (platform, distro
        and arch) so the running launcher knows for which platform variant
        it was built.

    Args:
        build_content_root (Path): Path to build content directory.
        ayon_version (str): AYON version.
        identity (PlatformIdentity): Platform identity of the build.

    """
    # Store it next to 'version' file
    if platform.system().lower() == "darwin":
        build_content_root = build_content_root.parent / "Resources"

    data = {"version": ayon_version}
    data.update(identity.to_data())
    build_info_path = build_content_root / platform_tag.BUILD_INFO_FILENAME
    with open(build_info_path, "w") as stream:
        json.dump(data, stream, indent=4)


def _get_darwin_output_path(build_root, ayon_version):
    return build_root / f"AYON {ayon_version}.app"


def get_build_content_root(build_root, ayon_version):
    if platform.system().lower() == "darwin":
        return _get_darwin_output_path(build_root, ayon_version).joinpath(
            "Contents",
            "MacOS"
        )
    return build_root / "output"


def get_metadata_filepath(build_root):
    return build_root / "metadata.json"


def get_build_metadata(build_root):
    with open(get_metadata_filepath(build_root), "r") as stream:
        return json.load(stream)


def store_build_metadata(root: Path, metadata: dict[str, Any]) -> None:
    """Store metadata about build.

    Args:
        root (Path): Path to the build directory.
        metadata (dict[str, Any]): Metadata to store.

    """
    filename = metadata.get("filename")
    if filename:
        filepath = root / f"{filename}.json"
    else:
        filepath = get_metadata_filepath(root)
    with open(filepath, "w") as stream:
        json.dump(metadata, stream)


def _fix_pyside2_linux(ayon_root, build_root):
    src_pyside_dir = ayon_root / "vendor" / "python" / "PySide2"
    dst_pyside_dir = build_root / "vendor" / "python" / "PySide2"
    src_rpath_per_so_file = {}
    for filepath in src_pyside_dir.glob("*.so"):
        filename = filepath.name
        rpath = (
            subprocess.check_output(["patchelf", "--print-rpath", filepath])
            .decode("utf-8")
            .strip()
        )
        src_rpath_per_so_file[filename] = rpath

    for filepath in dst_pyside_dir.glob("*.so"):
        filename = filepath.name
        if filename not in src_rpath_per_so_file:
            continue
        src_rpath = src_rpath_per_so_file[filename]
        subprocess.check_call(
            ["patchelf", "--set-rpath", src_rpath, filepath]
        )


def copy_files(
        ayon_root: Path,
        build_content_root: Path,
        deps_dir: Path,
        site_pkg: Path) -> None:
    """Copy files from source to build output.  """
    vendor_dir = build_content_root / "vendor"
    vendor_src = ayon_root / "vendor"

    # copy vendor files
    _logger.info("Copying vendor files ...")

    total_files = count_folders(vendor_src)
    progress_bar = enlighten.Counter(
        total=total_files,
        desc="Copying vendor files ...",
        units="%",
        color=(64, 128, 222))

    def _progress(_base, _names):
        progress_bar.update()
        return []

    shutil.copytree(
        vendor_src.as_posix(),
        vendor_dir.as_posix(),
        ignore=_progress
    )
    progress_bar.close()

    # copy files of runtime packages
    _logger.info("Copying dependencies ...")

    total_files = count_folders(site_pkg)
    progress_bar = enlighten.Counter(
        total=total_files,
        desc="Processing Dependencies",
        units="%",
        color=(53, 178, 202))

    dev_only_names = utils.get_dev_only_site_packages_names()

    def _ignore_dev_only(base, names):
        progress_bar.update()
        if Path(base) != site_pkg:
            return []
        return [name for name in names if name in dev_only_names]

    shutil.copytree(
        site_pkg.as_posix(),
        deps_dir.as_posix(),
        ignore=_ignore_dev_only
    )
    progress_bar.close()


def _delete_path_items(
        path_items: list[Path],
        progress: Optional[enlighten.Counter]=None) -> None:
    for d in path_items:
        if d.is_dir():
            shutil.rmtree(d)
        else:
            with contextlib.suppress(FileNotFoundError):
                d.unlink()
        if progress is not None:
            progress.update()
    if progress is not None:
        progress.close()


def cleanup_files(deps_dir: Path, libs_dir: Path) -> None:
    """Clean up files from a build output.

    Args:
        deps_dir (Path): Path to the dependencies' directory.
        libs_dir (Path): Path to libraries directory.

    """
    deps_items = list(deps_dir.iterdir())
    item_count = len(list(libs_dir.iterdir()))
    find_progress_bar = enlighten.Counter(
        total=item_count,
        desc="Finding duplicates",
        units="%",
        color=(56, 211, 159)
    )
    to_delete = []
    for d in libs_dir.iterdir():
        if (deps_dir / d.name) in deps_items:
            to_delete.append(d)
            # _logger.info(f"found {d}", 3)
        find_progress_bar.update()

    find_progress_bar.close()

    # add AYON package to the list of duplicates to delete
    to_delete.extend(
        (
            libs_dir / "ayon",
            libs_dir / "ayon.pth",
            deps_dir / "ayon.pth"
        )
    )
    # delete duplicates
    # _logger.info(f"Deleting {len(to_delete)} duplicates ...")
    delete_progress_bar = enlighten.Counter(
        total=len(to_delete), desc="Deleting duplicates", units="%",
        color=(251, 192, 32))
    _delete_path_items(to_delete, delete_progress_bar)


def dependency_cleanup(ayon_root, build_content_root):
    """Prepare dependency for build output.

    Remove unnecessary files and copy remaining dependencies to build output.


    Args:
        ayon_root (Path): Path to ayon root.
        build_content_root (Path): Path to build output directory.
    """

    _logger.info(f"Using build at {build_content_root}")

    _logger.info("Starting dependency cleanup ...")
    start_time = time.time_ns()

    _logger.info("Getting venv site-packages ...")
    site_pkg = get_site_pkg()
    if not site_pkg:
        _logger.error("No venv site-packages are found.")
        sys.exit(1)

    _logger.info(f"Working with: {site_pkg}")
    if not build_content_root.exists():
        _logger.error("Build directory doesn't exist")
        _logger.error(
            "Probably freezing of code failed. Check ./build/build.log"
        )
        sys.exit(1)

    # iterate over frozen libs and create list to delete
    deps_dir = build_content_root / "dependencies"
    libs_dir = build_content_root / "lib"
    copy_files(ayon_root, build_content_root, deps_dir, site_pkg)

    # On Linux use rpath from source libraries in destination libraries
    platform_name = platform.system().lower()
    if platform_name == "linux":
        _fix_pyside2_linux(ayon_root, build_content_root)

    cleanup_files(deps_dir, libs_dir)
    end_time = time.time_ns()
    total_time = (end_time - start_time) / 1000000000
    _logger.info(f"Dependency cleanup done in {total_time} secs.")


class _RuntimeModulesCache:
    cache = None


def get_runtime_modules(root: Path):
    """Get runtime modules and their versions.

    Todos:
        Find a better way how to get runtime modules and their versions.

    Args:
        root (Path): Root to location where runtime modules are.

    Returns:
        dict[str, Union[str, None]]: Module name and version.
    """

    if _RuntimeModulesCache.cache is not None:
        return copy.deepcopy(_RuntimeModulesCache.cache)

    current_dir = os.path.dirname(os.path.abspath(__file__))
    script_path = os.path.join(current_dir, "_runtime_deps.py")

    executable = root / "ayon"
    with tempfile.NamedTemporaryFile(
        prefix="ayon_rtd", suffix=".json", delete=False
    ) as tmp:
        output_path = tmp.name

    try:
        return_code = subprocess.call(
            [str(executable), "--skip-bootstrap", script_path, output_path]
        )
        if return_code != 0:
            raise ValueError("Wasn't able to get runtime modules.")

        with open(output_path, "r") as stream:
            data = json.load(stream)

    finally:
        os.remove(output_path)

    _RuntimeModulesCache.cache = data
    return data


def get_uv_packages() -> dict[str, str]:
    """Get runtime Python packages from uv environment.

    Returns:
        dict[str, str]: Package version by name.

    Raises:
        RuntimeError: If uv command fails or output cannot be parsed.

    """
    try:
        # excluding editable packages as they can't be resolved by
        # the dependency package tool
        result = subprocess.run(
            ["uv", "pip", "list", "--format=json", "--exclude-editable"],
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Failed to get uv packages: {e}") from e
    except FileNotFoundError as e:
        raise RuntimeError("uv is not installed or not in PATH") from e

    try:
        packages_data = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Failed to parse uv output: {e}") from e

    runtime_package_names = utils.get_runtime_package_names()
    packages = {}
    for package in packages_data:
        name = package.get("name")
        version = package.get("version")
        if (
            name
            and version
            and canonicalize_name(name) in runtime_package_names
        ):
            packages[name] = version

    return packages


def store_base_metadata(
        build_root: Path,
        build_content_root: Path,
        ayon_version: str,
        identity) -> None:
    """Store metadata about build.

    The information is needed for server installer information. The build
    process does not create the installer. The installer is created by other
    tools.

    Args:
        build_root (Path): Path to the build directory.
        build_content_root (Path): Path build content directory.
        ayon_version (str): AYON version.
        identity (PlatformIdentity): Platform identity of the build.
    """
    metadata = {
        "version": ayon_version,
        "platform": identity.platform_name,
        "distro_short": identity.distro,
        "arch": identity.arch,
        "python_version": platform.python_version(),
        "python_modules": get_uv_packages(),
        "runtime_python_modules": get_runtime_modules(build_content_root),
    }
    store_build_metadata(build_root, metadata)


def post_build_process(ayon_root: Path, build_root: Path) -> None:
    """Implements Post build process.

    Clean up dependencies, fix build issues and store base build metadata.

    Args:
        ayon_root (Path): Path to ayon root.
        build_root (Path): Path to the build root directory.

    """
    _logger.info("Starting post build process")
    ayon_version = get_ayon_version(ayon_root)
    build_content_root = get_build_content_root(build_root, ayon_version)
    identity = get_build_identity()
    _logger.info(f"Build platform tag: {identity.platform_tag}")
    if platform.system().lower() == "windows":
        sign_windows_files([
            build_content_root / "ayon.exe",
            build_content_root / "ayon_console.exe",
        ])
    copy_shim_to_build(ayon_root, build_content_root)
    add_version_file(build_content_root, ayon_version)
    add_build_info_file(build_content_root, ayon_version, identity)

    dependency_cleanup(ayon_root, build_content_root)

    if platform.system().lower() == "linux":
        _restore_cx_freeze_libs(build_content_root)
    store_base_metadata(
        build_root, build_content_root, ayon_version, identity
    )


def _restore_cx_freeze_libs(build_content_root: Path) -> None:
    """Restore cx_Freeze libs from the build output.

    Cx_Freeze is copying and running patchelf on libs from its base.
    These libs are in venv site-packages, they have hash in their name,
    and are built for the specific version of python cx_freeze is using.

    Patchelf sometimes mangles the library, so the workaround is to copy
    all these libraries again after the cleanup. It seems no patchelf
    processing is needed.

    This is needed only on Linux most likely.

    Note:
        cx_freeze changed the name of the folder where it stores libraries.
        In versions before 8.5 it was `cx_freeze.libs`,
        in 8.5 it is `cx_freeze.libs`. We can either detect the version or
        hardcode the name.

    Args:
        build_content_root (Path): Path to the build output directory.

    """
    # Check which folder name exists in site-packages
    site_packages = Path(site.getsitepackages()[0])

    freeze_core = "freeze_core.libs"  # cx_Freeze >= 8.5
    cx_freeze = "cx_freeze.libs"  # cx_Freeze <= 8.4.x
    dst_root = build_content_root / "lib"

    # Try newer version first
    libs_dir = site_packages / freeze_core
    destination_path = dst_root / freeze_core

    if not libs_dir.exists():
        # Fall back to the older version
        libs_dir = site_packages / cx_freeze
        destination_path = dst_root / cx_freeze

    if not libs_dir.exists():
        _logger.warning("Warning: cx_freeze libs not found in site-packages")
        return

    shutil.copytree(
        str(libs_dir),
        str(destination_path),
        dirs_exist_ok=True,
    )


def _find_iscc() -> str:
    """Find Inno Setup headless executable for the Windows installer.

    Returns:
        str: Path to ISCC.exe.

    Raises:
        ValueError: If ISCC.exe is not found.
    """

    basename = "ISCC.exe"
    with contextlib.suppress(FileNotFoundError):
        subprocess.call([basename])
        return basename
    # Find automatically in program files
    program_files = os.getenv("PROGRAMFILES")
    program_files_x86 = os.getenv("PROGRAMFILES(X86)")
    for program_dir in [program_files_x86, program_files]:
        if not program_dir:
            continue

        program_dir = Path(program_dir)
        for subdir in program_dir.iterdir():
            if not subdir.name.lower().startswith("inno setup"):
                continue

            path = subdir / basename
            if path.exists():
                return str(path)

    raise ValueError("Can't find ISCC.exe")


def _create_windows_installer(
    ayon_root: Path,
    _build_root: Path,
    installer_root: Path,
    build_content_root: Path,
    ayon_version: str,
    _distro_short: Optional[str],
    arch: Optional[str],
    pyside2_used: bool,
) -> Path:
    """Create a Windows installer.

    Filename for x86_64 is kept without arch for backwards compatibility.
        Other architectures (arm64) have arch in the filename.

    Returns:
        Path: Path to the installer file.
    """

    pyside2_suffix = "-pyside2" if pyside2_used else ""
    arch_suffix = ""
    if arch and arch != "x86_64":
        arch_suffix = f"-{arch}"
    iscc_executable = _find_iscc()

    inno_setup_path = ayon_root / "inno_setup.iss"
    env = os.environ.copy()
    installer_basename = (
        f"AYON-{ayon_version}-win{arch_suffix}{pyside2_suffix}-setup"
    )

    env["BUILD_SRC_DIR"] = str(build_content_root.relative_to(ayon_root))
    env["BUILD_DST_DIR"] = str(installer_root.relative_to(ayon_root))
    env["BUILD_VERSION"] = ayon_version
    env["BUILD_DST_FILENAME"] = installer_basename
    # Error message must not contain the command, it may contain
    #   the certificate password
    return_code = subprocess.call(
        [iscc_executable, *_get_iscc_sign_args(), inno_setup_path], env=env
    )
    if return_code != 0:
        raise ValueError(f"Installer creation failed ({return_code})")
    output_file = installer_root / f"{installer_basename}.exe"
    if output_file.exists():
        return output_file
    raise ValueError("Installer was not created")


def _create_linux_installer(
    _ayon_root: Path,
    _build_root: Path,
    installer_root: Path,
    build_content_root: Path,
    ayon_version: str,
    distro_short: Optional[str],
    arch: Optional[str],
    pyside2_used: bool,
) -> Path:
    """Create a Linux installer (.tar.gz) containing the desktop application.

    Filename is 'AYON-{version}-linux-{distro_short}-{arch}[-pyside2].tar.gz'
        and the top folder in the archive is the basename of the file.

    Returns:
        Path: Path to the installer file.

    """
    parts = [f"AYON-{ayon_version}", "linux"]
    parts.extend(part for part in (distro_short, arch) if part)
    if pyside2_used:
        parts.append("pyside2")
    basename = "-".join(parts)
    filename = f"{basename}.tar.gz"
    output_path = installer_root / filename

    # Count total files to add
    total_files = sum(bool(_.is_file())
                  for _ in build_content_root.rglob('*'))

    progress_bar = enlighten.Counter(
        total=total_files,
        desc="Creating tar.gz",
        units="files",
        color=(53, 178, 202),
    )

    # Open the file in write mode to be sure that it exists
    with open(output_path, "w"):
        pass

    with tarfile.open(output_path, mode="w:gz") as tar:
        for item in build_content_root.rglob('*'):
            if item.is_file():
                arcname = basename / item.relative_to(build_content_root)
                tar.add(item, arcname=arcname)
                progress_bar.update()
    progress_bar.close()
    return output_path


def _create_darwin_installer(
    _ayon_root: Path,
    build_root: Path,
    installer_root: Path,
    _build_content_root: Path,
    ayon_version: str,
    _distro_short: Optional[str],
    arch: Optional[str],
    pyside2_used: bool,
) -> Path:
    """Create a macOS installer (.dmg).

    Filename is 'AYON-{version}-macos-{arch}[-pyside2].dmg'.

    Returns:
        Path: Path to the installer file.

    Raises:
        ValueError: If 'create-dmg' is not available.

    """
    pyside2_suffix = "-pyside2" if pyside2_used else ""
    app_filepath = _get_darwin_output_path(build_root, ayon_version)
    arch_suffix = f"-{arch}" if arch else ""
    filename = f"AYON-{ayon_version}-macos{arch_suffix}{pyside2_suffix}.dmg"
    output_path = installer_root / filename

    if shutil.which("create-dmg") is None:
        raise ValueError("create-dmg is not available")

    _logger.info("Creating dmg image ...")
    # fmt: off
    args = [
        "create-dmg",
        "--volname", f"AYON {ayon_version} Installer",
        "--window-pos", "200", "120",
        "--window-size", "600", "300",
        "--app-drop-link", "100", "50",
    ]
    # fmt: on

    if _apple_notarize_enabled():
        args += [
            "--codesign",
            os.environ["AYON_APPLE_SIGN_IDENTITY"],
            "--notarize",
            os.environ["AYON_APPLE_NOTARIZE_KEYCHAIN_PROFILE"]
        ]

    args += [
        str(output_path),
        str(app_filepath),
    ]

    run_with_output(args, on_error=_make_dmg_error_handler("installer"))
    _logger.info("DMG image created")

    return output_path


def _create_installer(*args, **kwargs) -> Path:
    """Create single file installer of desktop application.

    Returns:
        Path: Path to the installer file.

    Raises:
        ValueError: If a platform is not supported.
    """

    platform_name = platform.system().lower()
    if platform_name == "windows":
        return _create_windows_installer(*args, **kwargs)

    if platform_name == "linux":
        return _create_linux_installer(*args, **kwargs)

    if platform_name == "darwin":
        return _create_darwin_installer(*args, **kwargs)

    raise ValueError(f"Unknown platform '{platform_name}'.")


def store_installer_metadata(
        build_root: Path,
        installer_root: Path,
        installer_path: Path):
    """Update base build metadata with installer information.

    Args:
        build_root (Path): Path to the build root directory.
        installer_root (Path): Path to the installer root directory.
        installer_path (Path): Path to the installer file.
    """

    metadata = get_build_metadata(build_root)

    with open(installer_path, "rb") as stream:
        file_hash = hashlib.sha256(stream.read()).hexdigest()

    metadata.update({
        "checksum": file_hash,
        "checksum_algorithm": "sha256",
        "size": os.path.getsize(installer_path),
        "filename": installer_path.name,
    })
    store_build_metadata(installer_root, metadata)


def create_installer(ayon_root: Path, build_root: Path) -> None:
    """Create installer for desktop application.

    Args:
        ayon_root (Path): Path to ayon root.
        build_root (Path): Path to the build root directory.

    """
    metadata = get_build_metadata(build_root)
    ayon_version = metadata["version"]
    distro_short = metadata.get("distro_short")
    arch = metadata.get("arch")
    pyside2_used = "PySide2" in metadata["runtime_python_modules"]
    build_content_root = get_build_content_root(build_root, ayon_version)
    installer_root = build_root / "installer"
    if installer_root.exists():
        shutil.rmtree(str(installer_root))
    installer_root.mkdir()

    installer_path = _create_installer(
        ayon_root,
        build_root,
        installer_root,
        build_content_root,
        ayon_version,
        distro_short,
        arch,
        pyside2_used,
    )
    store_installer_metadata(
        build_root, installer_root, installer_path.absolute()
    )


def main():
    if sys.argv[-1] == "build":
        do_post_build = True
        do_installer = False
    elif sys.argv[-1] == "make-installer":
        do_post_build = False
        do_installer = True
    else:
        do_post_build = True
        do_installer = True

    ayon_root = Path(os.path.dirname(__file__)).parent
    build_root = ayon_root / "build"

    if do_post_build:
        post_build_process(ayon_root, build_root)

    if do_installer:
        create_installer(ayon_root, build_root)


if __name__ == "__main__":
    main()
