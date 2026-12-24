"""Tests for remote file downloads."""
import hashlib
import http.server
import http.client
import os
import stat
import sys
import threading
import urllib.error

import pytest

ROOT_DIR = os.path.dirname(
    os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    )
)
sys.path.insert(0, os.path.join(ROOT_DIR, "common"))

from ayon_common.distribution import file_handler  # noqa: E402


@pytest.fixture
def local_http_url():
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/interrupted":
                content = b"partial file"
                content_length = 100
            else:
                content = b"new file"
                content_length = len(content)
            self.send_response(200)
            self.send_header("Content-Length", str(content_length))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("network failure"),
        urllib.error.HTTPError(
            "https://example.com/file", 503, "unavailable", {}, None
        ),
        OSError("disk failure"),
    ],
)
def test_https_download_failure_does_not_retry_over_http(
    tmp_path, monkeypatch, error
):
    attempts = []

    def fail_download(url, filepath, headers=None):
        attempts.append(url)
        raise error

    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_get_redirect_url",
        lambda url, max_hops, headers=None: url,
    )
    monkeypatch.setattr(
        file_handler.RemoteFileHandler, "_urlretrieve", fail_download
    )

    with pytest.raises(type(error)) as exc_info:
        file_handler.RemoteFileHandler.download_url(
            "https://example.com/file", str(tmp_path)
        )

    assert exc_info.value is error
    assert attempts == ["https://example.com/file"]


@pytest.mark.parametrize("url", [
    "https://example.com/file",
    "http://example.com/file",
])
def test_download_uses_url_when_download_succeeds(tmp_path, monkeypatch, url):
    attempts = []
    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_get_redirect_url",
        lambda url, max_hops, headers=None: url,
    )
    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_urlretrieve",
        lambda download_url, filepath, headers=None: attempts.append(
            download_url
        ),
    )

    file_handler.RemoteFileHandler.download_url(url, str(tmp_path))

    assert attempts == [url]


def test_resolved_https_download_failure_does_not_retry_over_http(
    tmp_path, monkeypatch
):
    attempts = []
    error = urllib.error.URLError("network failure")

    def fail_download(url, filepath, headers=None):
        attempts.append(url)
        raise error

    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_get_redirect_url",
        lambda url, max_hops, headers=None: "https://example.com/file",
    )
    monkeypatch.setattr(
        file_handler.RemoteFileHandler, "_urlretrieve", fail_download
    )

    with pytest.raises(urllib.error.URLError) as exc_info:
        file_handler.RemoteFileHandler.download_url(
            "http://example.com/file", str(tmp_path)
        )

    assert exc_info.value is error
    assert attempts == ["https://example.com/file"]


def test_redirect_failure_does_not_start_download(tmp_path, monkeypatch):
    error = urllib.error.URLError("redirect failure")
    attempts = []

    def fail_redirect(url, max_hops, headers=None):
        raise error

    monkeypatch.setattr(
        file_handler.RemoteFileHandler, "_get_redirect_url", fail_redirect
    )
    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_urlretrieve",
        lambda *args, **kwargs: attempts.append(args[0]),
    )

    with pytest.raises(urllib.error.URLError) as exc_info:
        file_handler.RemoteFileHandler.download_url(
            "https://example.com/file", str(tmp_path)
        )

    assert exc_info.value is error
    assert not attempts


def test_google_drive_download_uses_dedicated_handler(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_get_redirect_url",
        lambda url, max_hops, headers=None: url,
    )
    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "download_file_from_google_drive",
        lambda file_id, root, filename, **kwargs: calls.append(
            (file_id, root, filename)
        ),
    )
    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_urlretrieve",
        lambda *args, **kwargs: pytest.fail("regular download was used"),
    )

    file_handler.RemoteFileHandler.download_url(
        "https://drive.google.com/file/d/file-id/view",
        str(tmp_path),
        filename="file.zip",
    )

    assert calls == [("file-id", str(tmp_path), "file.zip")]


def test_failed_download_preserves_existing_destination(
    tmp_path, local_http_url
):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"complete file")

    with pytest.raises(http.client.IncompleteRead):
        file_handler.RemoteFileHandler.download_url(
            f"{local_http_url}/interrupted", str(tmp_path), "file.zip"
        )

    assert destination.read_bytes() == b"complete file"
    assert list(tmp_path.iterdir()) == [destination]


def test_successful_download_replaces_destination(tmp_path, local_http_url):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"old file")

    file_handler.RemoteFileHandler.download_url(
        f"{local_http_url}/complete", str(tmp_path), "file.zip"
    )

    assert destination.read_bytes() == b"new file"


def test_download_stages_in_private_directory(tmp_path, monkeypatch):
    staging_info = []
    original_mkdtemp = file_handler.tempfile.mkdtemp

    def record_mkdtemp(*args, **kwargs):
        staging_dir = original_mkdtemp(*args, **kwargs)
        staging_info.append(
            (staging_dir, stat.S_IMODE(os.stat(staging_dir).st_mode))
        )
        return staging_dir

    monkeypatch.setattr(file_handler.tempfile, "mkdtemp", record_mkdtemp)

    def write_download(url, fileobj, headers=None):
        fileobj.write(b"download")

    monkeypatch.setattr(
        file_handler.RemoteFileHandler,
        "_get_redirect_url",
        lambda url, max_hops, headers=None: url,
    )
    monkeypatch.setattr(
        file_handler.RemoteFileHandler, "_urlretrieve", write_download
    )

    file_handler.RemoteFileHandler.download_url(
        "https://example.com/file", str(tmp_path), "file.zip"
    )

    staging_dir, staging_mode = staging_info[0]
    assert os.path.dirname(staging_dir) == str(tmp_path)
    if os.name != "nt":
        assert staging_mode & 0o077 == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission modes")
def test_successful_download_preserves_destination_mode(
    tmp_path, local_http_url
):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"old file")
    destination.chmod(0o640)

    file_handler.RemoteFileHandler.download_url(
        f"{local_http_url}/complete", str(tmp_path), "file.zip"
    )

    assert stat.S_IMODE(destination.stat().st_mode) == 0o640


def test_download_does_not_replace_read_only_destination(
    tmp_path, local_http_url
):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"protected file")
    destination.chmod(stat.S_IREAD)

    with pytest.raises(PermissionError):
        file_handler.RemoteFileHandler.download_url(
            f"{local_http_url}/complete", str(tmp_path), "file.zip"
        )

    assert destination.read_bytes() == b"protected file"
    assert list(tmp_path.iterdir()) == [destination]


def test_checksum_mismatch_preserves_existing_destination(
    tmp_path, local_http_url
):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"complete file")

    with pytest.raises(ValueError, match="expected checksum"):
        file_handler.RemoteFileHandler.download_url(
            f"{local_http_url}/complete",
            str(tmp_path),
            "file.zip",
            checksum=hashlib.sha256(b"different file").hexdigest(),
        )

    assert destination.read_bytes() == b"complete file"
    assert list(tmp_path.iterdir()) == [destination]


def test_failed_google_drive_download_preserves_existing_destination(
    tmp_path, monkeypatch
):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"complete file")

    class _Response:
        cookies = {}
        text = ""

        def iter_content(self, chunk_size):
            yield b"partial file"
            raise OSError("connection interrupted")

        def close(self):
            pass

    class _Session:
        def get(self, url, params, stream):
            return _Response()

        def close(self):
            pass

    monkeypatch.setattr(
        file_handler.requests, "Session", lambda: _Session()
    )

    with pytest.raises(OSError, match="connection interrupted"):
        file_handler.RemoteFileHandler.download_file_from_google_drive(
            "file-id", str(tmp_path), "file.zip"
        )

    assert destination.read_bytes() == b"complete file"
    assert list(tmp_path.iterdir()) == [destination]


def test_google_drive_http_error_preserves_existing_destination(
    tmp_path, monkeypatch
):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"complete file")

    class _Response:
        status_code = 403

        def raise_for_status(self):
            raise file_handler.requests.HTTPError("forbidden")

        def close(self):
            pass

    class _Session:
        def get(self, url, params, stream):
            return _Response()

        def close(self):
            pass

    monkeypatch.setattr(
        file_handler.requests, "Session", lambda: _Session()
    )

    with pytest.raises(file_handler.requests.HTTPError, match="forbidden"):
        file_handler.RemoteFileHandler.download_file_from_google_drive(
            "file-id", str(tmp_path), "file.zip"
        )

    assert destination.read_bytes() == b"complete file"
    assert list(tmp_path.iterdir()) == [destination]


def test_successful_google_drive_download_replaces_destination(
    tmp_path, monkeypatch
):
    destination = tmp_path / "file.zip"
    destination.write_bytes(b"old file")

    class _Response:
        cookies = {}
        text = ""

        def iter_content(self, chunk_size):
            yield b"new file"

        def close(self):
            pass

    class _Session:
        def get(self, url, params, stream):
            return _Response()

        def close(self):
            pass

    monkeypatch.setattr(
        file_handler.requests, "Session", lambda: _Session()
    )

    file_handler.RemoteFileHandler.download_file_from_google_drive(
        "file-id", str(tmp_path), "file.zip"
    )

    assert destination.read_bytes() == b"new file"
    assert list(tmp_path.iterdir()) == [destination]
