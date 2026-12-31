"""Browser sign-in and login renewal."""

from unittest.mock import patch

import httpx
import pytest
from rich.text import Text

from redfetch import auth, main, tui

from conftest import _redfetch


@pytest.mark.parametrize(
    "browser_result",
    [
        True,
        False,
        OSError("Exec format error"),
        ValueError("No closing quotation"),
    ],
)
def test_manual_sign_in_link(capsys, browser_result):
    with (
        patch.object(auth.webbrowser, "open", side_effect=[browser_result]) as launch,
        patch.object(auth, "run_server", side_effect=TimeoutError),
        pytest.raises(TimeoutError),
    ):
        auth.first_authorization("id", None, scope="user:read", redirect_uri=auth.DEFAULT_REDIRECT_URI)

    link = launch.call_args.args[0]
    assert capsys.readouterr().out.splitlines().count(link) == 1


def _renew():
    return auth.refresh_token("id", "", redirect_uri=auth.DEFAULT_REDIRECT_URI)


def test_token_refresh_raises_on_503(login_to_renew, redguides_failing):
    with pytest.raises(httpx.HTTPStatusError):
        _renew()


def test_token_refresh_returns_false_on_invalid_grant(login_to_renew, monkeypatch):
    request = httpx.Request("POST", auth.TOKEN_ENDPOINT)
    turned_down = httpx.Response(400, json={"error": "invalid_grant"}, request=request)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: turned_down)
    assert _renew() is False


def _startup(monkeypatch):
    """Skip startup steps unrelated to sign-in."""
    monkeypatch.setattr(main.config, "initialize_config", lambda: None)
    monkeypatch.setattr(main.meta, "check_for_update", lambda: False)
    monkeypatch.setattr(auth, "initialize_keyring", lambda: None)
    monkeypatch.setattr(main, "sweep_stale_update_debris", lambda: None)


@pytest.mark.parametrize("why", ["no_connection", "redguides_failing"])
def test_tui_opens_when_token_refresh_is_unavailable(login_to_renew, monkeypatch, request, why):
    request.getfixturevalue(why)
    _startup(monkeypatch)
    opened = []
    monkeypatch.setattr(tui, "run_textual_ui", lambda: opened.append(True))
    main.run_tui()
    assert opened == [True]


def test_update_reports_503_during_token_refresh(login_to_renew, redguides_failing, monkeypatch, capsys):
    _startup(monkeypatch)
    assert _redfetch(monkeypatch, "update") == 1
    assert Text.from_ansi(capsys.readouterr().out).plain.splitlines()[-2:] == [
        "RedGuides is having trouble. Try again in a few minutes.",
        "503 Service Unavailable",
    ]


def _answers(status):
    def app():
        request = httpx.Request("GET", "https://www.redguides.com/community/resources-manifest")
        httpx.Response(status, request=request).raise_for_status()

    return app


async def _whose_key(status):
    transport = httpx.MockTransport(lambda request: httpx.Response(status))
    async with httpx.AsyncClient(transport=transport) as client:
        return await auth.fetch_me(client)


async def test_user_lookup_raises_on_503():
    with pytest.raises(httpx.HTTPStatusError):
        await _whose_key(503)


async def test_user_lookup_returns_none_on_403():
    assert await _whose_key(403) is None


def test_cli_treats_manifest_403_as_fatal(monkeypatch):
    fatal = []
    monkeypatch.setattr(main, "app", _answers(403))
    monkeypatch.setattr(main, "exit_with_fatal_error", lambda exc: fatal.append(exc) or main.sys.exit(1))
    assert _redfetch(monkeypatch, "update") == 1
    assert fatal[0].response.status_code == 403
