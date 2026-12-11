"""Endpoint test for the local web interface API."""
import asyncio
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer
from test_headless_update import _action, _outcome

from redfetch import config, listener, sync
from redfetch.sync_types import reason_message


class FakeSettings:
    """Two-env settings double exercising the from_env(ENV) path."""

    def __init__(self):
        self.ENV = "LIVE"
        self._envs = {
            "LIVE": {"1974": {"opt_in": True}, "153": {"opt_in": False}, "60": {"opt_in": True}},
            "TEST": {"2218": {"opt_in": True}},
        }

    def from_env(self, env):
        return SimpleNamespace(SPECIAL_RESOURCES=self._envs[env])


def test_special_resource_ids_follow_runtime_env(monkeypatch):
    """GET /special-resource-ids returns opted-in ids as ints and tracks runtime ENV swaps (--client)."""
    fake = FakeSettings()
    monkeypatch.setattr(config, "settings", fake)

    async def fetch_ids():
        app = await listener.create_app(db_name="LIVE", headers={}, category_map={})
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/special-resource-ids")
            assert resp.status == 200
            return await resp.json()

    assert sorted(asyncio.run(fetch_ids())) == [60, 1974]

    fake.ENV = "TEST"
    assert asyncio.run(fetch_ids()) == [2218]


def test_download_says_why_the_install_was_blocked(monkeypatch):
    """POST /download for a UI with no EverQuest folder set answers "Set your EverQuest folder to install UIs."."""
    blocked = _outcome([_action("3379", action="block", reason="no_eq_folder")], [], success=False)

    async def fake_run_sync(db_path, headers, resource_ids=None):
        return blocked

    monkeypatch.setattr(sync, "run_sync", fake_run_sync)

    async def post_download():
        app = await listener.create_app(db_name="LIVE", headers={}, category_map={})
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/download", json={"resource_id": 3379})
            return resp.status, await resp.json()

    status, body = asyncio.run(post_download())

    assert status == 500
    assert body == {"success": False, "message": reason_message("no_eq_folder")}
