"""Tests for remote file downloads."""
import os
import sys
import urllib.error

import pytest

ROOT_DIR = os.path.dirname(
    os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    )
)
sys.path.insert(0, os.path.join(ROOT_DIR, "common"))

from ayon_common.distribution import file_handler  # noqa: E402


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
        lambda file_id, root, filename: calls.append(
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
