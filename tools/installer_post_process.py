import os
import sys
import argparse
import json
import platform
import zipfile
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Optional, Union

import ayon_api

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))


class ArgValueError(Exception):
    def __init__(self, message, param_hint=None):
        super().__init__(message)
        self.message = message
        self.param_hint = param_hint


def get_installer_dir():
    return Path(CURRENT_DIR).parent / "build" / "installer"


class ZipFileLongPaths(zipfile.ZipFile):
    """Allows longer paths in zip files.

    Regular DOS paths are limited to MAX_PATH (260) characters, including
    the string's terminating NUL character.
    That limit can be exceeded by using an extended-length path that
    starts with the '\\?\' prefix.
    """
    _is_windows = platform.system().lower() == "windows"

    def _extract_member(self, member, tpath, pwd):
        if self._is_windows:
            tpath = os.path.abspath(tpath)
            if tpath.startswith("\\\\"):
                tpath = "\\\\?\\UNC\\" + tpath[2:]
            else:
                tpath = "\\\\?\\" + tpath

        return super(ZipFileLongPaths, self)._extract_member(
            member, tpath, pwd
        )


@dataclass
class InstallerInfo:
    version: str
    platform: str
    filename: str
    installer_path: str
    python_version: str
    checksum: str
    checksum_algorithm: str
    size: int
    python_modules: dict[str, str]
    runtime_python_modules: dict[str, str]
    distro_short: Union[str, None] = None
    arch: Union[str, None] = None

    @property
    def platform_tag(self) -> str:
        parts = [self.platform]
        parts.extend(part for part in (self.distro_short, self.arch) if part)
        return "-".join(parts)

    @classmethod
    def from_metadata(
        cls, metadata: dict[str, Any], installer_path: str
    ) -> "InstallerInfo":
        distro_short = metadata.get("distro_short")
        platform_name = metadata["platform"]
        if platform_name != "linux":
            distro_short = None
        return cls(
            version=metadata["version"],
            platform=platform_name,
            filename=metadata["filename"],
            installer_path=installer_path,
            python_version=metadata["python_version"],
            checksum=metadata["checksum"],
            checksum_algorithm=metadata["checksum_algorithm"],
            size=metadata["size"],
            python_modules=metadata["python_modules"],
            runtime_python_modules=metadata["runtime_python_modules"],
            distro_short=distro_short or None,
            arch=metadata.get("arch") or None,
        )


def find_installer_info(installer_dir: Optional[str]) -> InstallerInfo:
    if installer_dir is None:
        installer_dir = get_installer_dir()
    installer_dir: Path = Path(installer_dir)

    if not installer_dir.exists():
        raise ArgValueError("Installers folder doesn't exist")

    json_files = []
    for item in installer_dir.iterdir():
        if item.name.endswith(".json"):
            json_files.append(item)

    if not json_files:
        raise ArgValueError(f"No metadata files found in {installer_dir}")

    if len(json_files) > 1:
        raise ArgValueError(
            f"Found more than one metadata in {installer_dir}"
        )
    metadata_path = json_files[0]

    if not metadata_path.exists():
        raise ArgValueError(
            "Metadata file doesn't exist."
            " Run 'build' and 'make-installer' first."
        )

    with open(str(metadata_path), "r") as stream:
        metadata = json.load(stream)

    filename = metadata.get("filename")
    if not filename:
        raise ArgValueError(
            "Metadata file does not contain information about installer name."
        )

    installer_path = installer_dir / filename
    if not installer_path.exists():
        raise ArgValueError(
            "Installer is not available. Run 'make-installer' first."
        )

    return InstallerInfo.from_metadata(metadata, str(installer_path))


def create_connection(
    server: str, api_key: str, username: str, password: str
) -> ayon_api.ServerAPI:
    api = ayon_api.ServerAPI(server)
    if not api.is_server_available:
        raise ArgValueError("Server is not available")

    if not api_key and not (username and password):
        raise ArgValueError(
            "You must provide API key, or username and password",
            "api-key, username & password",
        )

    if api_key:
        api.set_token(api_key)
        # TODO It is necessary to call 'validate_token' because
        #   of bug in 'ayon_api'. Service user is not validated correctly.
        api.validate_token()
        if api.has_valid_token:
            return api

        if not username or not password:
            raise ArgValueError(
                (
                    "API key is not valid."
                    " Provide valid API key, or username and password."
                ),
                "api-key",
            )

    api.login(username, password)
    if api.has_valid_token:
        return api
    raise ArgValueError(
        (
            "Invalid credentials."
            " Provide valid API key, or username and password."
        ),
        "username & password",
    )


def _server_supports_variants(
    server_installers: list[dict[str, Any]]
) -> bool:
    """Server can store more installers of one version and platform.

    Servers with platform variants always return 'platformTag' of
        installers, but they don't return 'distroShort' and 'arch' if they
        are not set.

    Args:
        server_installers (list[dict[str, Any]]): Installers on server.

    Returns:
        bool: Server supports platform variants.

    """
    return any(
        "platformTag" in server_installer
        for server_installer in server_installers
    )


def _server_installer_to_info(
    server_installer: dict[str, Any],
    installer_info: InstallerInfo,
    supports_variants: bool,
) -> InstallerInfo:
    if supports_variants:
        # Missing value means the installer is generic
        distro_short = server_installer.get("distroShort") or None
        arch = server_installer.get("arch") or None
    else:
        # Older servers ignore 'arch', and 'distroShort' before 1.15.10,
        #   so local values are used to be able to compare them
        distro_short = (
            server_installer.get("distroShort")
            or installer_info.distro_short
        )
        arch = installer_info.arch

    return InstallerInfo(
        version=server_installer.get("version"),
        platform=server_installer.get("platform"),
        filename=server_installer.get("filename"),
        installer_path=installer_info.installer_path,
        python_version=server_installer.get("pythonVersion"),
        checksum=server_installer.get("checksum"),
        checksum_algorithm=server_installer.get("checksumAlgorithm"),
        size=server_installer.get("size"),
        python_modules=server_installer.get("pythonModules"),
        runtime_python_modules=(
            server_installer.get("runtimePythonModules")),
        distro_short=distro_short,
        arch=arch,
    )


def _find_matching_installer(
    api: ayon_api.ServerAPI, installer_info: InstallerInfo
) -> Union[InstallerInfo, None]:
    """Find installer on server that would block the upload.

    Installer with same version, platform, distro and arch is used first,
        then installer with same filename (filename is unique on server).

    Servers without platform variants allow only one installer of version
        and platform, so installer of other distro or arch is used then.
        Server with platform variants can have generic installer next to
        the exact one, so it is not used.

    Args:
        api (ayon_api.ServerAPI): Server connection.
        installer_info (InstallerInfo): Local installer info.

    Returns:
        Union[InstallerInfo, None]: Matching installer on server.

    """
    server_installers: list[dict[str, Any]] = (
        api.get_installers()["installers"])
    supports_variants = _server_supports_variants(server_installers)

    filename_match = None
    version_match = None
    for server_installer in server_installers:
        server_info = _server_installer_to_info(
            server_installer, installer_info, supports_variants
        )
        if server_info.filename == installer_info.filename:
            filename_match = server_info

        if (
            server_info.version != installer_info.version
            or server_info.platform != installer_info.platform
        ):
            continue

        if (
            server_info.distro_short == installer_info.distro_short
            and server_info.arch == installer_info.arch
        ):
            return server_info

        if version_match is None:
            version_match = server_info

    if filename_match is not None:
        return filename_match
    if not supports_variants:
        return version_match
    return None


def create_installer(
    api: ayon_api.ServerAPI, installer_info: InstallerInfo, force:bool
) -> bool:
    matched_installer = _find_matching_installer(api, installer_info)
    if matched_installer is not None:
        if matched_installer == installer_info:
            return False

        # Server without platform variants has installer of other variant
        other_variant = (
            matched_installer.filename != installer_info.filename
            and matched_installer.platform_tag != installer_info.platform_tag
        )
        if not force:
            if other_variant:
                raise RuntimeError(
                    f"Server already has installer"
                    f" {matched_installer.version} for"
                    f" '{matched_installer.platform_tag}'"
                    f" ({matched_installer.filename}). This server version"
                    " supports only one installer per version and platform."
                    " Use --force to replace it."
                )
            raise RuntimeError(
                "Installer already exists on server"
                " but with different values."
                " Use --force to overwrite it."
            )

        if other_variant:
            print(
                f"Removing installer {matched_installer.filename}"
                f" ({matched_installer.platform_tag}) from server, this"
                " server version supports only one installer per version"
                " and platform"
            )
        else:
            print(
                "Removing existing installer on server"
                " because have different metadata"
            )
        api.delete_installer(matched_installer.filename)

    print(
        f"Creating installer {installer_info.version}"
        f" ({installer_info.platform_tag})"
        f" on server {installer_info.filename}"
    )
    # Create body here, 'ayon_api' might not support 'distro_short'
    #   and 'arch'
    body = {
        "filename": installer_info.filename,
        "version": installer_info.version,
        "pythonVersion": installer_info.python_version,
        "platform": installer_info.platform,
        "pythonModules": installer_info.python_modules.copy(),
        "runtimePythonModules": (
            installer_info.runtime_python_modules.copy()
        ),
        "checksum": installer_info.checksum,
        "checksumAlgorithm": installer_info.checksum_algorithm,
        "size": installer_info.size,
    }
    if installer_info.distro_short:
        body["distroShort"] = installer_info.distro_short
    if installer_info.arch:
        body["arch"] = installer_info.arch
    response = api.post("desktop/installers", **body)
    response.raise_for_status()
    return True


def upload_installer(api: ayon_api.ServerAPI, installer_info: InstallerInfo):
    # TODO print progress over time
    print(f"Upload started ({installer_info.installer_path})")
    api.upload_installer(
        installer_info.installer_path,
        installer_info.filename,
        progress=None
    )
    print("Upload finished")


def cli_create_server_installer(
    server, api_key, username, password, installer_dir, force
):
    installer_info = find_installer_info(installer_dir)
    api = create_connection(server, api_key, username, password)
    create_installer(api, installer_info, force)


def cli_upload(server, api_key, username, password, installer_dir, force):
    """Upload installer to a server."""

    installer_info: InstallerInfo = find_installer_info(installer_dir)
    api = create_connection(server, api_key, username, password)
    create_installer(api, installer_info, force)
    upload_installer(api, installer_info)


class CustomHelpOrder(argparse.HelpFormatter):
    def __init__(
        self,
        prog,
        indent_increment=2,
        max_help_position=42,
        width=None
    ):
        super(CustomHelpOrder, self).__init__(
            prog, indent_increment, max_help_position, width
        )


def main():
    main_parser = argparse.ArgumentParser(
        prog="AYON-uploader",
        description="AYON installer post process",
        formatter_class=CustomHelpOrder,
    )
    subparsers = main_parser.add_subparsers(
        title="Commands",
        description="Valid commands",
        help="Command to run",
        required=True,
    )
    csi_group = subparsers.add_parser(
        "create-server-installer",
        help="Create installer metadata on AYON server",
    )
    csi_group.set_defaults(func=cli_create_server_installer)
    csi_group.set_defaults(func_name="create-server-installer")
    csi_group.add_argument(
        "--server",
        help="AYON server url",
        required=True,
    )
    csi_group.add_argument(
        "--api-key",
        help="Api key (Only if username and password are not provided)"
    )
    csi_group.add_argument(
        "--username",
        help="Username (Only if api key is not provided)"
    )
    csi_group.add_argument(
        "--password",
        help="Password (Only if api key is not provided)"
    )
    csi_group.add_argument(
        "--installer-dir",
        default=None,
        help="Directory where installer with metadata is located"
    )
    csi_group.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Force installer creation even if it already exists"
    )

    upload_group = subparsers.add_parser(
        "upload",
        help="Upload installer to AYON server",
    )
    upload_group.set_defaults(func=cli_upload)
    upload_group.set_defaults(func_name="upload")
    upload_group.add_argument(
        "--server",
        help="AYON server url",
        required=True,
    )
    upload_group.add_argument(
        "--api-key",
        help="Api key (Only if username and password are not provided)"
    )
    upload_group.add_argument(
        "--username",
        help="Username (Only if api key is not provided)"
    )
    upload_group.add_argument(
        "--password",
        help="Password (Only if api key is not provided)"
    )
    upload_group.add_argument(
        "--installer-dir",
        default=None,
        help="Directory where installer with metadata is located"
    )
    upload_group.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Force installer creation even if it already exists"
    )

    result = main_parser.parse_args(sys.argv[1:])
    result_dict = vars(result)
    func = result_dict.pop("func")
    func_name = result_dict.pop("func_name")
    try:
        func(**result_dict)
    except ArgValueError as exc:
        param_hint_str = ""
        if exc.param_hint:
            param_hint_str = f" for {exc.param_hint}"
        error_msg = f"Error: Invalid value{param_hint_str}: {exc.message}"
        print("\n".join([
            f"Usage: AYON-uploader {func_name} [OPTIONS]",
            f"Try 'AYON-uploader {func_name} --help' for help.",
            "",
            error_msg
        ]))
        sys.exit(1)


if __name__ == "__main__":
    main()
