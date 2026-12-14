"""Token renewal: an expired or revoked token must not break every later call."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import respx

from wallabag_mcp import client

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def fresh_client(monkeypatch) -> None:
    for name in ("WALLABAG_ACCESS_TOKEN", "WALLABAG_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(client, "_ACCESS_TOKEN", None)
    monkeypatch.setattr(client, "_REFRESH_TOKEN", None)
    monkeypatch.setattr(client, "_TOKEN_EXPIRES_AT", 0.0)
    monkeypatch.setattr(client, "_CLIENT_ID", None)
    monkeypatch.setattr(client, "_CLIENT_SECRET", None)
    monkeypatch.setattr(client, "_USERNAME", None)
    monkeypatch.setattr(client, "_PASSWORD", None)
    if hasattr(client, "_REJECTED_TOKEN"):
        monkeypatch.setattr(client, "_REJECTED_TOKEN", None)
    client.configure(base_url="https://wallabag.example", timeout=5)


def _entries_route_rejecting(bad_token: str):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == f"Bearer {bad_token}":
            return httpx.Response(401, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"_embedded": {"items": [{"id": 1}]}})

    return respx.get("https://wallabag.example/api/entries.json").mock(side_effect=handler)


@respx.mock
def test_expired_static_token_falls_back_to_password_grant() -> None:
    client.configure(
        access_token="expired", client_id="id", client_secret="secret", username="user", password="pass"
    )
    token_route = respx.post("https://wallabag.example/oauth/v2/token").mock(
        return_value=httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600, "refresh_token": "r1"})
    )
    entries = _entries_route_rejecting("expired")

    assert client.list_entries()["items"] == [{"id": 1}]
    assert "grant_type=password" in token_route.calls[0].request.content.decode()
    assert entries.calls[-1].request.headers["Authorization"] == "Bearer fresh"

    # The next call uses the new token straight away.
    client.list_entries()
    assert token_route.call_count == 1


@respx.mock
def test_refresh_token_is_used_before_the_password() -> None:
    client.configure(access_token="expired", refresh_token="r0", client_id="id", client_secret="secret")
    token_route = respx.post("https://wallabag.example/oauth/v2/token").mock(
        return_value=httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})
    )
    _entries_route_rejecting("expired")

    assert client.list_entries()["items"] == [{"id": 1}]
    body = token_route.calls[0].request.content.decode()
    assert "grant_type=refresh_token" in body
    assert "refresh_token=r0" in body


@respx.mock
def test_401_without_credentials_is_reported_once() -> None:
    client.configure(access_token="expired")
    entries = _entries_route_rejecting("expired")

    with pytest.raises(client.WallabagError, match="HTTP 401"):
        client.list_entries()
    assert entries.call_count == 1


@respx.mock
def test_token_response_without_access_token_is_a_wallabag_error() -> None:
    client.configure(client_id="id", client_secret="secret", username="user", password="pass")
    respx.post("https://wallabag.example/oauth/v2/token").mock(
        return_value=httpx.Response(200, html="<html>login</html>")
    )

    with pytest.raises(client.WallabagError, match="access_token"):
        client.list_entries()


def test_bad_timeout_exits_with_a_clear_message() -> None:
    env = os.environ.copy()
    env.update(PYTHONPATH=str(ROOT / "src"), WALLABAG_BASE_URL="https://wallabag.example", WALLABAG_TIMEOUT="20s")
    proc = subprocess.run(
        [sys.executable, "-m", "wallabag_mcp"], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 1
    assert "WALLABAG_TIMEOUT must be a number" in proc.stderr
    assert "Traceback" not in proc.stderr
