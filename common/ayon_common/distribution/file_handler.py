import hashlib
import http.client
import itertools
import os
import re
import shutil
import stat
import tempfile
import urllib.request
from typing import Optional
from urllib.parse import urlparse

import requests

USER_AGENT = "AYON-launcher"


class RemoteFileHandler:
    """Download file from url, might be GDrive shareable link"""

    @staticmethod
    def download_url(
        url: str,
        root: str,
        filename: Optional[str] = None,
        max_redirect_hops: int = 3,
        headers: Optional[dict[str, str]] = None,
        checksum: Optional[str] = None,
        checksum_algorithm: Optional[str] = None,
    ):
        """Download a file from url and place it in root.

        Args:
            url (str): URL to download file from
            root (str): Directory to place downloaded file in
            filename (str, optional): Name to save the file under.
                If None, use the basename of the URL
            max_redirect_hops (Optional[int]): Maximum number of redirect
                hops allowed
            headers (Optional[dict[str, str]]): Additional required headers
                - Authentication etc..

        """
        root = os.path.expanduser(root)
        if not filename:
            filename = os.path.basename(url)
        fpath = os.path.join(root, filename)

        if not os.path.exists(root):
            os.makedirs(root, exist_ok=True)

        # expand redirect chain if needed
        url = RemoteFileHandler._get_redirect_url(
            url, max_hops=max_redirect_hops, headers=headers)

        # check if file is located on Google Drive
        file_id = RemoteFileHandler._get_google_drive_file_id(url)
        if file_id is not None:
            return RemoteFileHandler.download_file_from_google_drive(
                file_id,
                root,
                filename,
                checksum=checksum,
                checksum_algorithm=checksum_algorithm,
            )

        # download the file
        print(f"Downloading {url} to {fpath}")
        destination_dir = os.path.dirname(fpath)
        os.makedirs(destination_dir, exist_ok=True)
        RemoteFileHandler._get_destination_mode(fpath)
        fd, tmp_fpath, staging_dir = (
            RemoteFileHandler._create_staging_file(destination_dir)
        )
        try:
            with os.fdopen(fd, "w+b") as tmp_file:
                RemoteFileHandler._urlretrieve(url, tmp_file, headers=headers)
                RemoteFileHandler._validate_checksum(
                    tmp_file, checksum, checksum_algorithm
                )
            RemoteFileHandler._publish_download(
                tmp_fpath, fpath, staging_dir
            )
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

    @staticmethod
    def download_file_from_google_drive(
        file_id: str,
        root: str,
        filename: Optional[str] = None,
        checksum: Optional[str] = None,
        checksum_algorithm: Optional[str] = None,
    ):
        """Download a Google Drive file from  and place it in root.
        Args:
            file_id (str): id of file to be downloaded
            root (str): Directory to place downloaded file in
            filename (Optional[str]): Name to save the file under.
                If None, use the id of the file.

        """
        # Based on https://stackoverflow.com/questions/38511444/python-download-files-from-google-drive-using-url # noqa

        url = "https://docs.google.com/uc?export=download"

        root = os.path.expanduser(root)
        if not filename:
            filename = file_id
        fpath = os.path.join(root, filename)

        if not os.path.exists(root):
            os.makedirs(root, exist_ok=True)

        destination_dir = os.path.dirname(fpath)
        os.makedirs(destination_dir, exist_ok=True)
        RemoteFileHandler._get_destination_mode(fpath)
        session = requests.Session()
        fd, tmp_fpath, staging_dir = (
            RemoteFileHandler._create_staging_file(destination_dir)
        )
        response = None
        try:
            with os.fdopen(fd, "w+b") as tmp_file:
                response = session.get(
                    url, params={"id": file_id}, stream=True
                )
                RemoteFileHandler._raise_for_http_error(response)
                token = RemoteFileHandler._get_confirm_token(response)

                if token:
                    response.close()
                    params = {"id": file_id, "confirm": token}
                    response = session.get(url, params=params, stream=True)
                    RemoteFileHandler._raise_for_http_error(response)

                response_content_generator = response.iter_content(32768)
                first_chunk = None
                while not first_chunk:  # filter out keep-alive new chunks
                    first_chunk = next(response_content_generator)

                if RemoteFileHandler._quota_exceeded(first_chunk):
                    msg = (
                        f"The daily quota of the file {filename} is exceeded "
                        f"and it can't be downloaded. This is a limitation "
                        f"of Google Drive and can only be overcome by trying "
                        f"again later."
                    )
                    raise RuntimeError(msg)

                RemoteFileHandler._save_response_content(
                    itertools.chain(
                        (first_chunk, ), response_content_generator
                    ),
                    tmp_file,
                )
                RemoteFileHandler._validate_checksum(
                    tmp_file, checksum, checksum_algorithm
                )
            RemoteFileHandler._publish_download(
                tmp_fpath, fpath, staging_dir
            )
        finally:
            if response is not None:
                response.close()
            session.close()
            shutil.rmtree(staging_dir, ignore_errors=True)

    @staticmethod
    def _create_staging_file(destination_dir):
        staging_dir = tempfile.mkdtemp(
            dir=destination_dir, prefix=".ayon-download-"
        )
        try:
            if os.name != "nt":
                os.chmod(staging_dir, 0o700)
            tmp_fpath = os.path.join(staging_dir, "download")
            open_flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
            open_flags |= getattr(os, "O_BINARY", 0)
            fd = os.open(
                tmp_fpath,
                open_flags,
                0o666,
            )
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise
        return fd, tmp_fpath, staging_dir

    @staticmethod
    def _get_destination_mode(fpath):
        try:
            mode = stat.S_IMODE(os.stat(fpath).st_mode) & 0o777
        except FileNotFoundError:
            return None

        if not mode & 0o222:
            raise PermissionError(f"Destination is read-only: {fpath}")
        return mode

    @staticmethod
    def _publish_download(tmp_fpath, fpath, staging_dir):
        destination_mode = RemoteFileHandler._get_destination_mode(fpath)
        if destination_mode is not None:
            os.chmod(tmp_fpath, destination_mode)

        if os.name != "nt" and os.replace in os.supports_dir_fd:
            directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            staging_fd = os.open(staging_dir, directory_flags)
            try:
                destination_fd = os.open(
                    os.path.dirname(fpath), directory_flags
                )
                try:
                    os.replace(
                        os.path.basename(tmp_fpath),
                        os.path.basename(fpath),
                        src_dir_fd=staging_fd,
                        dst_dir_fd=destination_fd,
                    )
                finally:
                    os.close(destination_fd)
            finally:
                os.close(staging_fd)
            return

        os.replace(tmp_fpath, fpath)

    @staticmethod
    def _urlretrieve(url, fileobj, chunk_size=None, headers=None):
        final_headers = {"User-Agent": USER_AGENT}
        if headers:
            final_headers.update(headers)

        chunk_size = chunk_size or 8192
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=final_headers)
        ) as response:
            content_length = response.headers.get("Content-Length")
            bytes_written = 0
            for chunk in iter(lambda: response.read(chunk_size), ""):
                if not chunk:
                    break
                fileobj.write(chunk)
                bytes_written += len(chunk)

            if (
                content_length is not None
                and bytes_written < int(content_length)
            ):
                raise http.client.IncompleteRead(
                    b"", int(content_length) - bytes_written
                )

    @staticmethod
    def _get_redirect_url(url, max_hops, headers=None):
        initial_url = url
        final_headers = {"Method": "HEAD", "User-Agent": USER_AGENT}
        if headers:
            final_headers.update(headers)
        for _ in range(max_hops + 1):
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=final_headers)
            ) as response:
                if response.url == url or response.url is None:
                    return url

                return response.url
        else:
            raise RecursionError(
                f"Request to {initial_url} exceeded {max_hops} redirects. "
                f"The last redirect points to {url}."
            )

    @staticmethod
    def _get_confirm_token(response):
        for key, value in response.cookies.items():
            if key.startswith("download_warning"):
                return value

        # handle antivirus warning for big zips
        found = re.search("(confirm=)([^&.+])", response.text)
        if found:
            return found.groups()[1]

        return None

    @staticmethod
    def _save_response_content(
        response_gen, destination,
    ):
        for chunk in response_gen:
            if chunk:  # filter out keep-alive new chunks
                destination.write(chunk)

    @staticmethod
    def _validate_checksum(fileobj, checksum, checksum_algorithm):
        if not checksum:
            return

        algorithm = checksum_algorithm or "sha256"
        try:
            hash_obj = hashlib.new(algorithm)
        except ValueError as exc:
            raise ValueError(
                f"Unknown checksum algorithm '{algorithm}'"
            ) from exc

        fileobj.flush()
        fileobj.seek(0)
        for chunk in iter(lambda: fileobj.read(32768), b""):
            hash_obj.update(chunk)
        if hash_obj.hexdigest() != checksum:
            raise ValueError(
                "Downloaded file does not match expected checksum."
            )

    @staticmethod
    def _raise_for_http_error(response):
        status_code = getattr(response, "status_code", None)
        if status_code is not None and status_code >= 400:
            response.raise_for_status()

    @staticmethod
    def _quota_exceeded(first_chunk):
        try:
            return "Google Drive - Quota exceeded" in first_chunk.decode()
        except UnicodeDecodeError:
            return False

    @staticmethod
    def _get_google_drive_file_id(url):
        parts = urlparse(url)

        if re.match(r"(drive|docs)[.]google[.]com", parts.netloc) is None:
            return None

        match = re.match(r"/file/d/(?P<id>[^/]*)", parts.path)
        if match is None:
            return None

        return match.group("id")
