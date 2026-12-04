"""Watched UIs install into the EverQuest folder's uifiles."""

import asyncio
import os
import sqlite3
import zipfile

import pytest

from conftest import _eq_folder, _install_settings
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
        "version_id": 7, "parent_category_id": category, "prefix_id": prefix,
        "current_files": [{"id": 1, "filename": "skin.zip", "download_url": "https://example.com/skin.zip"}],
    }


def _settings(tmp_path, monkeypatch, eqpath, extra="", env="LIVE"):
    _install_settings(tmp_path, monkeypatch, f"[{env}]\nUI_DOWNLOADS = true\nEQPATH = '{eqpath}'\n{extra}", env=env)


def _prepare(resource_ids=FULL, entry=None, env="LIVE"):
    manifest = {"resources": {UI: entry or _entry()}}
    info = SyncInfo(watched={UI})
    desired = discover_desired_set(resource_ids=resource_ids, sync_info=info, manifest=manifest, settings_env=env)
    return desired, fetch_remote_snapshot(desired_set=desired, manifest=manifest, sync_info=info)


def _plan(resource_ids=FULL, entry=None):
    desired, remote = _prepare(resource_ids, entry)
    return build_execution_plan(
        desired_set=desired, remote_snapshot=remote, local_snapshot=LocalSnapshot(), settings_env="LIVE",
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
    sync._print_plan_summary(plan, resource_ids)

    action = plan.actions[KEY]
    assert (action.action, action.reason) == ("block", "no_eq_folder")
    # a quiet reason: only a single-resource install prints it
    assert ("Set your EverQuest folder" in capsys.readouterr().out) is (resource_ids is SINGLE)


def test_ui_downloads_is_off_by_default_and_only_governs_the_full_sync(tmp_path, monkeypatch):
    _install_settings(tmp_path, monkeypatch, f"[LIVE]\nEQPATH = '{_eq_folder(tmp_path)}'\n", env="LIVE")

    assert _action(FULL) is None
    assert _action(SINGLE).action == "download"


@both_syncs
@pytest.mark.parametrize("category, prefix, installs", [
    (29, 15, False),  # a UI add-on
    (25, 15, True),
    (29, 14, True),
    (29, 7, True),
    (29, 13, True),
    (29, 0, True),
])
def test_only_ui_addons_are_left_out(tmp_path, monkeypatch, resource_ids, category, prefix, installs):
    _settings(tmp_path, monkeypatch, _eq_folder(tmp_path))

    action = _action(resource_ids, _entry(category, prefix))

    assert (action is not None and action.action == "download") is installs


def test_other_categories_are_not_sorted_as_uis(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, "")

    assert _action(entry=_entry(category=25)).ui_lua_path is None


def test_ui_download_splits_skin_and_script_on_disk(tmp_path, monkeypatch):
    eq = _eq_folder(tmp_path)
    _settings(tmp_path, monkeypatch, eq)

    async def fake_download(client, url, file_path, md5):
        os.makedirs(os.path.dirname(file_path))
        with zipfile.ZipFile(file_path, "w") as zf:
            for name in ("Graphite/EQUI.xml", "default/EQUI.xml", "macroquest/lua/graphite/init.lua"):
                zf.writestr(name, name)
        return True

    monkeypatch.setattr(download, "download_file_async", fake_download)

    assert asyncio.run(sync_executor._do_download(None, _action())) == (True, None)

    assert os.listdir(eq / "uifiles") == ["Graphite"]
    assert os.listdir(_lua(tmp_path)) == ["graphite"]


def test_rof2_keeps_a_ui_row_per_server(tmp_path, monkeypatch):
    db = str(tmp_path / "db")
    with sqlite3.connect(db) as conn:
        store.initialize_schema(conn.cursor())
    eq = {server: _eq_folder(tmp_path, server) for server in "ab"}

    def sync_on(server, resource_ids=FULL):
        _settings(tmp_path, monkeypatch, eq[server], env="EMU")
        return _run_sync_round(db, *_prepare(resource_ids, env="EMU"), server).actions[KEY]

    assert sync_on("a", SINGLE).reason == "not_installed"
    assert sync_on("b").reason == "not_installed"  # not install_context_changed: a's row isn't b's
    assert sync_on("a").action == sync_on("b").action == "skip"

    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT server_slug, resolved_path FROM downloads WHERE resource_id = ?", (UI,))
        assert sorted(rows) == [(server, str(eq[server] / "uifiles")) for server in "ab"]
