"""Watched UIs install into the EverQuest folder's uifiles."""

import asyncio
import os
import sqlite3
import zipfile

import httpx
import pytest

from conftest import _eq_folder, _install_macroquest, _install_settings
from test_sync_pipeline_regressions import _run_sync_round

from redfetch import download, store, sync, sync_executor
from redfetch.sync_discovery import discover_desired_set
from redfetch.sync_planner import build_execution_plan
from redfetch.sync_remote import fetch_remote_snapshot
from redfetch.sync_types import LocalSnapshot, SyncInfo

UI = "3380"
KEY = f"/{UI}/"
FULL, SINGLE = None, [UI]
both_syncs = pytest.mark.parametrize("resource_ids", [FULL, SINGLE], ids=["full", "single"])


def _entry(category=29, prefix=14):
    return {
        "version_id": 7,
        "parent_category_id": category,
        "prefix_id": prefix,
        "current_files": [{"id": 1, "filename": "skin.zip", "download_url": "https://example.com/skin.zip"}],
    }


def _link_entry(name="drakah_intg_krome"):
    """A UI that RedGuides lists and shakahr.com hosts."""
    return {**_entry(), "current_files": [], "current_download_url": f"https://shakahr.com/download/{name}"}


def _settings(tmp_path, monkeypatch, eqpath, extra="", env="LIVE"):
    _install_settings(tmp_path, monkeypatch, f"[{env}]\nEQPATH = '{eqpath}'\n{extra}", env=env)


def _prepare(resource_ids=FULL, entry=None, env="LIVE"):
    manifest = {"resources": {UI: entry or _entry()}}
    info = SyncInfo(watched={UI})
    desired = discover_desired_set(resource_ids=resource_ids, sync_info=info, manifest=manifest, settings_env=env)
    return desired, fetch_remote_snapshot(desired_set=desired, manifest=manifest, sync_info=info)


def _plan(resource_ids=FULL, entry=None):
    desired, remote = _prepare(resource_ids, entry)
    return build_execution_plan(
        desired_set=desired,
        remote_snapshot=remote,
        local_snapshot=LocalSnapshot(),
        settings_env="LIVE",
    )


def _action(resource_ids=FULL, entry=None):
    return _plan(resource_ids, entry).actions.get(KEY)


def _lua(tmp_path):
    return str(tmp_path / "Downloads" / "VanillaMQ_LIVE" / "lua")


@both_syncs
def test_ui_goes_to_uifiles_and_carries_the_lua_folder(tmp_path, monkeypatch, resource_ids):
    eq = _eq_folder(tmp_path)
    _settings(tmp_path, monkeypatch, eq)

    action = _action(resource_ids)

    assert (action.action, action.resolved_path) == ("download", str(eq / "uifiles"))
    assert action.ui_lua_path == _lua(tmp_path)


@pytest.mark.parametrize("has_eq", [True, False], ids=["over the EverQuest folder", "without one"])
def test_category_overrides_win(tmp_path, monkeypatch, has_eq):
    overrides = "[LIVE.CATEGORY_PATHS]\nuifiles = 'skins'\nlua = 'scripts'\n"
    _settings(tmp_path, monkeypatch, _eq_folder(tmp_path) if has_eq else "", overrides)

    action = _action()

    assert action.resolved_path == str(tmp_path / "Downloads" / "skins")
    assert action.ui_lua_path == str(tmp_path / "Downloads" / "scripts")


def test_ui_given_its_own_folder_still_sends_its_script_to_lua(tmp_path, monkeypatch):
    mine = os.path.realpath(tmp_path / "mine")
    _settings(tmp_path, monkeypatch, "", f"[LIVE.SPECIAL_RESOURCES.{UI}]\ncustom_path = '{mine}'\nopt_in = true\n")

    action = _action()

    assert action.resolved_path == mine
    assert action.ui_lua_path == _lua(tmp_path)


@both_syncs
@pytest.mark.parametrize("blank", [True, False], ids=["blank", "no eqgame.exe"])
def test_ui_without_an_everquest_folder_is_blocked(tmp_path, monkeypatch, capsys, resource_ids, blank):
    _settings(tmp_path, monkeypatch, "" if blank else tmp_path)

    plan = _plan(resource_ids)
    sync._print_plan_summary(plan, LocalSnapshot(), resource_ids)

    action = plan.actions[KEY]
    assert (action.action, action.reason) == ("block", "no_eq_folder")
    # a quiet reason: a full sync only counts them
    out = capsys.readouterr().out
    assert ("Set your EverQuest folder" in out) is (resource_ids is SINGLE)
    assert ("UIs waiting on an EverQuest folder: >>> 1 <<<" in out) is (resource_ids is FULL)


def test_ui_downloads_turned_off_only_governs_the_full_sync(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, _eq_folder(tmp_path), "UI_DOWNLOADS = false\n")

    assert _action(FULL) is None
    assert _action(SINGLE).action == "download"


@both_syncs
@pytest.mark.parametrize(
    "category, prefix, installs",
    [
        (29, 15, False),  # a UI add-on
        (25, 15, True),
        (29, 14, True),
        (29, 7, True),
        (29, 13, True),
        (29, 0, True),
    ],
)
def test_only_ui_addons_are_left_out(tmp_path, monkeypatch, resource_ids, category, prefix, installs):
    _settings(tmp_path, monkeypatch, _eq_folder(tmp_path))
    _install_macroquest(tmp_path)  # the lua needs it

    action = _action(resource_ids, _entry(category, prefix))

    assert (action is not None and action.action == "download") is installs


def test_other_categories_are_not_sorted_as_uis(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, "")

    assert _action(entry=_entry(category=25)).ui_lua_path is None


async def _download(monkeypatch, action, write):
    """Runs one download, with `write(file_path)` standing in for the server."""

    async def fake_download(client, url, file_path, md5):
        os.makedirs(os.path.dirname(file_path))
        write(file_path)
        return True

    monkeypatch.setattr(download, "download_file_async", fake_download)
    return await sync_executor._do_download(None, action)


async def test_ui_download_splits_skin_and_script_on_disk(tmp_path, monkeypatch):
    eq = _eq_folder(tmp_path)
    _settings(tmp_path, monkeypatch, eq)

    def skin_zip(file_path):
        with zipfile.ZipFile(file_path, "w") as zf:
            for name in ("Graphite/EQUI.xml", "default/EQUI.xml", "macroquest/lua/graphite/init.lua"):
                zf.writestr(name, name)

    assert await _download(monkeypatch, _action(), skin_zip) == (True, None)

    assert os.listdir(eq / "uifiles") == ["Graphite"]
    assert os.listdir(_lua(tmp_path)) == ["graphite"]


@pytest.mark.parametrize(
    "entry, installed, left_in_uifiles",
    [
        (_link_entry(), False, []),
        (_entry(), True, ["skin.zip"]),  # a hosted file is kept as it is
    ],
    ids=["link", "hosted"],
)
async def test_only_a_link_download_must_be_a_zip(tmp_path, monkeypatch, entry, installed, left_in_uifiles):
    eq = _eq_folder(tmp_path)
    _settings(tmp_path, monkeypatch, eq)

    def error_page(file_path):
        with open(file_path, "w") as page:
            page.write("<html>Down for maintenance</html>")

    ok, _ = await _download(monkeypatch, _action(entry=entry), error_page)

    assert ok is installed
    assert os.listdir(eq / "uifiles") == left_in_uifiles


LINKS = ("3367", "3368")  # two UIs that shakahr.com hosts; UI is one that RedGuides hosts


async def _execute(tmp_path, monkeypatch, failing=(), unreachable=()):
    """Runs the executor over the two links and the hosted UI, with the downloads and the wait faked.
    A download in `unreachable` raises a connection error.

    Returns the result, the client each download got, and what the links did in order,
    such as ["start", "end", "wait", "start", "end"].
    """
    _settings(tmp_path, monkeypatch, _eq_folder(tmp_path))
    manifest = {"resources": {UI: _entry(), **{link: _link_entry(link) for link in LINKS}}}
    info = SyncInfo(watched={UI, *LINKS})
    desired = discover_desired_set(resource_ids=None, sync_info=info, manifest=manifest, settings_env="LIVE")
    remote = fetch_remote_snapshot(desired_set=desired, manifest=manifest, sync_info=info)
    plan = build_execution_plan(
        desired_set=desired,
        remote_snapshot=remote,
        local_snapshot=LocalSnapshot(),
        settings_env="LIVE",
    )
    clients, link_steps = {}, []
    real_sleep = asyncio.sleep

    async def fake_download(*, client, resource_id, **_):
        clients[resource_id] = client
        if resource_id in unreachable:
            raise httpx.ConnectError("connection lost")
        if resource_id in LINKS:
            link_steps.append("start")
            await real_sleep(0)  # gives another link the chance to start before this one ends
            link_steps.append("end")
        return resource_id not in failing

    async def fake_sleep(seconds):
        link_steps.append("wait")

    monkeypatch.setattr(download, "download_install_target_async", fake_download)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    result = await sync_executor.execute_plan(
        headers={"XF-Api-Key": "secret"},
        desired_set=desired,
        remote_snapshot=remote,
        execution_plan=plan,
    )
    return result, clients, link_steps


async def test_links_download_without_credentials_one_at_a_time(tmp_path, monkeypatch):
    result, clients, link_steps = await _execute(tmp_path, monkeypatch)

    assert "XF-Api-Key" in clients[UI].headers
    for link in LINKS:
        assert "XF-Api-Key" not in clients[link].headers
        assert result.items[f"/{link}/"].outcome == "downloaded"
    # one link ends before the next starts, and the only wait is between them
    assert link_steps == ["start", "end", "wait", "start", "end"]


async def test_only_a_failed_link_is_blocked_instead_of_an_error(tmp_path, monkeypatch):
    result, _, _ = await _execute(tmp_path, monkeypatch, failing={LINKS[0], UI})

    # blocked, unlike error, doesn't fail the sync
    assert result.items[f"/{LINKS[0]}/"].outcome == "blocked"
    assert result.items[KEY].outcome == "error"


async def test_lost_connection_stops_downloads_not_yet_started(tmp_path, monkeypatch):
    result, clients, link_steps = await _execute(tmp_path, monkeypatch, unreachable={UI})

    assert result.lost_connection
    assert list(clients) == [UI]
    assert link_steps == []  # No offsite requests or delays.
    assert result.items[KEY].outcome == "error"
    assert {result.items[f"/{link}/"].outcome for link in LINKS} == {"blocked"}


async def test_unreachable_link_host_does_not_stop_the_run(tmp_path, monkeypatch):
    result, _, _ = await _execute(tmp_path, monkeypatch, unreachable={LINKS[0]})

    assert not result.lost_connection
    assert result.items[f"/{LINKS[0]}/"].outcome == "blocked"
    assert result.items[f"/{LINKS[1]}/"].outcome == "downloaded"
    assert result.items[KEY].outcome == "downloaded"


async def test_rof2_keeps_a_ui_row_per_server(tmp_path, monkeypatch):
    db = str(tmp_path / "db")
    with sqlite3.connect(db) as conn:
        store.initialize_schema(conn.cursor())
    eq = {server: _eq_folder(tmp_path, server) for server in "ab"}

    async def sync_on(server, resource_ids=FULL):
        _settings(tmp_path, monkeypatch, eq[server], env="EMU")
        return (await _run_sync_round(db, *_prepare(resource_ids, env="EMU"), server)).actions[KEY]

    assert (await sync_on("a", SINGLE)).reason == "not_installed"
    assert (await sync_on("b")).reason == "not_installed"  # not install_context_changed: a's row isn't b's
    assert (await sync_on("a")).action == (await sync_on("b")).action == "skip"

    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT server_slug, resolved_path FROM downloads WHERE resource_id = ?", (UI,))
        assert sorted(rows) == [(server, str(eq[server] / "uifiles")) for server in "ab"]
