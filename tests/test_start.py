"""Web action URI handling of 'start.py'.

No AYON server is needed, server calls are replaced with fakes.
"""
import importlib
import os
import sys
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
START_PATH = os.path.join(REPO_ROOT, "start.py")
URI = "ayon-launcher://action?server_url=http://server&token=abc"
ACTION_ARGS = [
    "addon", "applications", "launch-by-id",
    "--app", "maya/2026",
    "--project", "test",
    "--task-id", "task-id",
]


@pytest.fixture
def start_module(monkeypatch):
    """Import 'start.py' as if the launcher was started with the URI."""
    env = dict(os.environ)
    path = list(sys.path)
    for key in (
        "AYON_API_KEY",
        "AYON_BUNDLE_NAME",
        "AYON_STUDIO_BUNDLE_NAME",
        "AYON_PROJECT_NAME",
        "AYON_IN_LOGIN_MODE",
        "AYON_HEADLESS_MODE",
    ):
        os.environ.pop(key, None)
    os.environ["AYON_USE_DEV"] = "1"
    monkeypatch.setattr(sys, "argv", [START_PATH, "--skip-headers", URI])
    sys.path.insert(0, REPO_ROOT)
    sys.modules.pop("start", None)
    module = None
    try:
        module = importlib.import_module("start")
        yield module
    finally:
        if module is not None:
            module.release_logging()
        sys.modules.pop("start", None)
        os.environ.clear()
        os.environ.update(env)
        sys.path[:] = path


def _process_uri(start_module, monkeypatch, variant, args):
    connected_usernames = []
    span_attributes = {}
    monkeypatch.setattr(
        start_module,
        "_STARTUP_SPAN",
        types.SimpleNamespace(set=span_attributes.update),
    )
    monkeypatch.setattr(
        start_module,
        "take_web_action_event",
        lambda server_url, token: {
            "eventId": "event-id",
            "variant": variant,
            "userName": "artist",
            "args": list(args),
        },
    )
    monkeypatch.setattr(start_module, "load_token", lambda url: "token")
    monkeypatch.setattr(
        start_module,
        "_connect_to_ayon_server",
        lambda username=None: connected_usernames.append(username),
    )
    assert start_module.process_uri() is True
    assert connected_usernames == ["artist"]
    assert span_attributes == {"web_action": True}


def test_uri_continues_with_action_args(start_module, monkeypatch):
    """Startup continues in-process with the arguments of the action."""
    args = [*ACTION_ARGS, "--bundle", "dev-bundle"]
    _process_uri(start_module, monkeypatch, "dev-bundle", args)

    assert sys.argv == [START_PATH, *ACTION_ARGS]
    # Launcher of other version is started with these on installer change
    assert start_module.ORIGINAL_ARGS == [START_PATH, *args]
    assert start_module.SKIP_HEADERS is False
    assert start_module.AYON_IN_LOGIN_MODE is True
    assert os.environ["AYON_STUDIO_BUNDLE_NAME"] == "dev-bundle"
    assert os.environ["AYON_BUNDLE_NAME"] == "dev-bundle"
    assert os.environ["AYON_USE_DEV"] == "1"
    assert os.environ["AYON_PROJECT_NAME"] == "test"
    assert os.environ["AYON_IN_LOGIN_MODE"] == "1"
    assert os.environ["AYON_WA_INTERNAL_EVENT_ID"] == "event-id"
    assert os.environ["AYON_API_KEY"] == "token"


def test_uri_staging_variant(start_module, monkeypatch):
    _process_uri(start_module, monkeypatch, "staging", ACTION_ARGS)

    assert sys.argv == [START_PATH, *ACTION_ARGS]
    assert os.environ["AYON_USE_STAGING"] == "1"
    assert "AYON_USE_DEV" not in os.environ
