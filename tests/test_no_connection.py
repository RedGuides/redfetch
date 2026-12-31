"""Offline startup and update checks."""

from unittest.mock import AsyncMock

import httpx
import pytest
from rich.text import Text

from redfetch import auth, main, meta, net
from redfetch.sync_types import SyncOutcome

from conftest import _redfetch


async def test_mq_status_raises_on_dns_failure(no_connection):
    with pytest.raises(httpx.ConnectError, match="11002"):
        await net.is_mq_down()


async def test_update_skips_patch_warning_when_status_is_unavailable(no_connection, monkeypatch, capsys):
    run_sync = AsyncMock(return_value=SyncOutcome(success=True))
    monkeypatch.setattr(main.sync, "run_sync", run_sync)
    monkeypatch.setattr(main.post_update, "offer", AsyncMock())
    assert await main.handle_download_watched_async("db", {}) is True
    run_sync.assert_awaited_once()
    assert capsys.readouterr().out == ""


def test_offline_update_reports_connection_error_in_two_lines(no_connection, monkeypatch, capsys):
    """Include the original error for troubleshooting."""

    async def run_sync(db_path, headers):
        async with httpx.AsyncClient() as client:
            return await net.get_json(client, net.MANIFEST_URL)

    monkeypatch.setattr(main, "initialize_db_only", lambda client=None: ("db", "path"))
    monkeypatch.setattr(main, "_ask_eq_folder", lambda: None)
    monkeypatch.setattr(main, "sweep_stale_update_debris", lambda: None)
    monkeypatch.setattr(main.auth, "get_api_headers", AsyncMock(return_value={}))
    monkeypatch.setattr(main, "_offer_maps", AsyncMock())
    monkeypatch.setattr(main.sync, "run_sync", run_sync)
    assert _redfetch(monkeypatch, "update") == 1
    assert Text.from_ansi(capsys.readouterr().out).plain.splitlines() == [
        "Can't reach RedGuides. Check your connection and try again.",
        "[Errno 11002] getaddrinfo failed",
    ]


async def test_api_key_user_lookup_propagates_connection_errors(no_connection, monkeypatch):
    monkeypatch.setenv("REDGUIDES_API_KEY", "key")
    monkeypatch.delenv("REDGUIDES_USER_ID", raising=False)
    with pytest.raises(httpx.ConnectError, match="11002"):
        await auth.get_api_headers()


def test_pypi_check_is_silent_offline(no_connection, monkeypatch, capsys):
    monkeypatch.setattr(meta, "fetch_latest_version_cached", meta.fetch_latest_version_from_pypi)
    assert meta.check_for_update() is False
    assert capsys.readouterr().out == ""
