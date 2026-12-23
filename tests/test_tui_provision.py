"""The provisioning UI: the worker, its lockdown, and the rows a folder is made from.

Same posture as test_tui_routing.py -- no App is mounted, so every widget and
every app reactive is a plain stand-in.
"""
import asyncio
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from redfetch import tui
from redfetch import tui_server_setup
from redfetch import tui_servers

from conftest import FakeInput, _eq_folder
from test_tui_routing import FakeApp

ServerSetup = tui_server_setup.ServerSetup


# --- the worker and its gates -------------------------------------------------


def _provision_app(monkeypatch, **flags):
    """A Redfetch stand-in for provision_server and the worker body."""
    notices, posted, switched = [], [], []
    fields = dict(
        provision_cancellable=False,
        current_env="EMU",
        notify=lambda msg, **kw: notices.append((str(msg), kw)),
        post_message=lambda message: posted.append(message),
        load_env_state=lambda: posted.append("refresh"),
        _provision_cancel=None,
        _provision_worker=lambda payload, **kw: posted.append(("worker", payload, kw)),
    )
    app = FakeApp(**{**fields, **flags})
    # Records the latch as it stood at switch time: a switch while it's still set
    # would be refused, and refused silently.
    app.switch_active_server = lambda slug: switched.append((slug, app.provision_running))
    monkeypatch.setattr(tui, "get_current_worker",
                        lambda: SimpleNamespace(is_cancelled=False))
    return app, SimpleNamespace(notices=notices, posted=posted, switched=switched)


@pytest.mark.parametrize(
    "flag",
    ["is_updating", "interface_running", "patcher_install_running",
     "laa_enable_running", "provision_running"],
)
def test_provision_refuses_while_anything_else_runs(monkeypatch, flag):
    """One long-running operation at a time; a provision owns the app while it runs."""
    app, log = _provision_app(monkeypatch, **{flag: True})
    tui.Redfetch.provision_server(app, {"slug": "lazarus"})
    assert log.posted == []
    assert "busy" in log.notices[0][0]


def test_provision_latches_and_dispatches(monkeypatch):
    app, log = _provision_app(monkeypatch)

    tui.Redfetch.provision_server(
        app, {"slug": "lazarus", "label": "Project Lazarus"}, switch_after=True)

    assert app.provision_running is True and app.provision_cancellable is True
    assert app.provision_label == "Project Lazarus"  # Fetch names it while it runs
    assert log.posted[0][2] == {"env": "EMU", "switch_after": True}


def _provision_payload():
    return {"slug": "lazarus", "source": "D:/rof2.zip", "destination": "D:/EQ-Laz",
            "label": "", "patcher_url": "", "patcher_exe": ""}


def _run_worker(monkeypatch, app, outcome, *, switch_after=False):
    """Drive the worker body against a stand-in provision core."""
    async def fake_provision(slug, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(tui.provision, "provision", fake_provision)
    body = tui.Redfetch._provision_worker.__wrapped__
    asyncio.run(body(app, _provision_payload(), env="EMU", switch_after=switch_after))


def test_worker_clears_the_latch_before_switching(monkeypatch):
    """switch_active_server refuses while provision_running, and refuses silently."""
    app, log = _provision_app(monkeypatch, provision_running=True, provision_cancellable=True)
    monkeypatch.setattr(tui.servers, "server_label", lambda slug, env: "Project Lazarus")
    result = tui.provision.ProvisionResult(Path("D:/EQ-Laz"), ())

    _run_worker(monkeypatch, app, result, switch_after=True)

    assert app.provision_running is False and app.provision_cancellable is False
    assert log.switched == [("lazarus", False)]


def test_worker_styles_a_cancel_as_a_notice(monkeypatch):
    """ProvisionCancelled subclasses ProvisionError, so it has to be caught first."""
    app, log = _provision_app(monkeypatch, provision_running=True)
    cancelled = tui.provision.ProvisionCancelled("Setup was cancelled, so nothing was created.")

    _run_worker(monkeypatch, app, cancelled, switch_after=True)

    message, kwargs = log.notices[0]
    assert kwargs["severity"] == "warning"
    assert "cancelled" in message
    assert log.switched == []  # nothing was created to switch to


def test_worker_reports_a_failure_as_an_error(monkeypatch):
    app, log = _provision_app(monkeypatch, provision_running=True)
    failure = tui.provision.ProvisionError("There isn't enough room in D:/downloads.")

    _run_worker(monkeypatch, app, failure, switch_after=True)

    message, kwargs = log.notices[0]
    assert "enough room" in message
    assert kwargs == {"severity": "error", "markup": False}
    assert app.provision_running is False
    assert log.switched == []


def test_worker_surfaces_each_notice(monkeypatch):
    app, log = _provision_app(monkeypatch, provision_running=True)
    monkeypatch.setattr(tui.servers, "server_label", lambda slug, env: "Project Lazarus")
    result = tui.provision.ProvisionResult(Path("D:/EQ-Laz"), ("the patcher didn't run",))

    _run_worker(monkeypatch, app, result)

    warnings = [m for m, kw in log.notices if kw.get("severity") == "warning"]
    assert warnings == ["the patcher didn't run"]
    # Free-text server labels and paths throughout, so markup stays off.
    assert all(kw.get("markup") is False for _m, kw in log.notices)


def test_worker_points_at_the_folder_when_registration_fails(monkeypatch):
    """add_server raises ValueError after the copy; the tree is real, just unregistered."""
    app, log = _provision_app(monkeypatch, provision_running=True)

    _run_worker(monkeypatch, app, ValueError("that name is taken"), switch_after=True)

    message, kwargs = log.notices[0]
    assert "D:/EQ-Laz" in message and "Use a folder I have" in message
    assert kwargs == {"severity": "error", "markup": False}
    assert app.provision_running is False  # the finally still ran
    assert log.switched == []


def test_worker_posts_progress_instead_of_calling_from_the_thread(monkeypatch):
    """The core reports from the copy thread AND this one; only post_message is safe on both."""
    app, log = _provision_app(monkeypatch, provision_running=True)
    monkeypatch.setattr(tui.servers, "server_label", lambda slug, env: "Project Lazarus")

    async def reporting(slug, **kwargs):
        kwargs["progress"]("Reading fixture.zip", None)
        kwargs["progress"]("Copying", 0.5)
        return tui.provision.ProvisionResult(Path("D:/EQ-Laz"), ())

    monkeypatch.setattr(tui.provision, "provision", reporting)
    body = tui.Redfetch._provision_worker.__wrapped__
    asyncio.run(body(app, _provision_payload(), env="EMU", switch_after=False))

    progress = [m for m in log.posted if isinstance(m, tui_servers.ProvisionProgress)]
    assert [(m.label, m.fraction) for m in progress] == [
        ("Reading fixture.zip", None), ("Copying", 0.5),
    ]


def test_cancel_declines_once_the_folder_has_landed(monkeypatch):
    app, log = _provision_app(monkeypatch, provision_running=True, provision_cancellable=False)
    app._provision_cancel = threading.Event()

    tui.Redfetch.cancel_provision(app)

    assert app._provision_cancel.is_set() is False
    assert "Too late" in log.notices[0][0]


def test_cancel_sets_the_flag_during_the_copy(monkeypatch):
    app, log = _provision_app(monkeypatch, provision_running=True, provision_cancellable=True)
    app._provision_cancel = threading.Event()

    tui.Redfetch.cancel_provision(app)

    assert app._provision_cancel.is_set() is True


def test_the_move_report_takes_cancel_off_the_table(monkeypatch):
    """The one progress label the app reads, rather than just displays."""
    app, _log = _provision_app(monkeypatch, provision_running=True, provision_cancellable=True)
    app.query_one = lambda _type: SimpleNamespace(show_provision_progress=lambda *a: None)

    tui.Redfetch.on_provision_progress(
        app, tui_servers.ProvisionProgress(tui.provision.FINISHING_LABEL, None))

    assert app.provision_cancellable is False


def test_ordinary_progress_leaves_cancel_alone(monkeypatch):
    app, _log = _provision_app(monkeypatch, provision_running=True, provision_cancellable=True)
    shown = []
    app.query_one = lambda _type: SimpleNamespace(show_provision_progress=lambda *a: shown.append(a))

    tui.Redfetch.on_provision_progress(app, tui_servers.ProvisionProgress("Copying", 0.5))

    assert app.provision_cancellable is True
    assert shown == [("Copying", 0.5)]


# --- the lockdown census ------------------------------------------------------


def test_easy_update_refuses_to_start_during_a_provision():
    started = []
    app = FakeApp(
        provision_running=True,
        notify=lambda *a, **k: None,
        _update_watched_worker=lambda: started.append("watched"),
    )
    tui.Redfetch.handle_update_watched(app)
    assert started == []


def test_single_resource_update_refuses_during_a_provision():
    """Reachable from the command palette, which walks past every disabled widget."""
    started = []
    app = FakeApp(
        provision_running=True,
        notify=lambda *a, **k: None,
        query_one=lambda sel, _t=None: FakeInput("123"),
        _update_single_resource_worker=lambda rid: started.append(rid),
    )
    tui.Redfetch.handle_update_resource_id(app)
    assert started == []


def test_clearing_the_download_cache_refuses_during_a_provision():
    started = []
    app = FakeApp(
        provision_running=True,
        notify=lambda *a, **k: None,
        _reset_downloads_worker=lambda: started.append("reset"),
    )
    tui.Redfetch.action_reset_downloads(app)
    assert started == []


def test_clearing_the_download_cache_unlocks_the_app_again(monkeypatch):
    """is_updating locks every update, setting and client switch."""
    async def reset(db_path):
        pass

    monkeypatch.setattr(tui.store, "get_db_path", lambda name: name)
    monkeypatch.setattr(tui.store, "reset_download_dates_async", reset)
    app = SimpleNamespace(current_env="EMU", is_updating=True, notify=lambda *a, **k: None,
                          forget_update_count=lambda: None)
    asyncio.run(tui.Redfetch._reset_downloads_worker.__wrapped__(app))
    assert app.is_updating is False


def test_the_rg_interface_refuses_to_start_during_a_provision():
    """interface_running greys the whole Servers tab, Cancel included — so a provision
    has to refuse it, not just survive it."""
    started = []
    app = SimpleNamespace(
        provision_running=True, interface_running=False,
        notify=lambda *a, **k: None,
        _redguides_interface_worker=lambda: started.append("interface"),
    )
    tui.Redfetch.action_start_interface(app)
    assert started == [] and app.interface_running is False


def test_the_rg_interface_key_is_hidden_during_a_provision():
    """A footer key the handler refuses is a dead press (the P5 mirror-the-gate rule)."""
    app = SimpleNamespace(interface_running=False, provision_running=True)
    assert tui.Redfetch.check_action(app, "start_interface", ()) is False


def test_switching_servers_refuses_during_a_provision(monkeypatch):
    """The chain writes config at its end; a switch mid-run would race it."""
    started = []
    monkeypatch.setattr(tui.servers, "switch_to_generic", lambda env: started.append(env))
    app = FakeApp(
        provision_running=True,
        current_env="EMU", notify=lambda *a, **k: None,
    )
    tui.Redfetch.switch_to_bare_setup(app, "EMU")

    assert started == []


# --- ServerSetup: the rows a folder is made from, and what Create hands over ---


class FakeRow(SimpleNamespace):
    """Stands in for a Choice: its value, and the mark it's given."""

    value = ""
    done = None


def _setup(monkeypatch, *, slug="lazarus", name="", short="", source="", destination=""):
    """A ServerSetup stand-in carrying the rows its handlers reach for. Returns it with its rows,
    what it handed over, and what it refused as (message, row)."""
    posted, refused = [], []
    rows = {
        "#setup_slug_row": FakeRow(value=short),
        "#setup_source_row": FakeRow(value=source),
        "#setup_destination_row": FakeRow(value=destination),
        "#setup_patcher_exe_row": FakeRow(),
    }
    widgets = {
        **rows,
        "#setup_patcher_url": FakeInput(""),
        "#setup_patcher_exe": FakeInput(""),
        "#setup_create": SimpleNamespace(disabled=False),
        "#setup_note": SimpleNamespace(update=lambda text: None),
    }
    monkeypatch.setattr(tui_servers.provision, "clean_source", lambda: source)
    monkeypatch.setattr(tui_servers.provision, "default_destination",
                        lambda slug: f"D:/downloads/EverQuest_{slug}")
    # No settings are loaded, so there are no server folders for a source to overlap.
    monkeypatch.setattr(tui_servers.provision, "clean_source_conflicts", lambda path: [])
    setup = SimpleNamespace(
        app=FakeApp(),
        slug=slug, custom=slug == tui_server_setup.CUSTOM_SERVER_ID, label=name,
        query_one=lambda selector, _type=None: widgets[selector],
        query=lambda selector: SimpleNamespace(set=lambda **changes: None),
        set_class=lambda add, name: None,
        post_message=posted.append,
        _mark=lambda: None,
        _refuse=lambda message="", row=None: refused.append((message, row)) if message else None,
        _server=tui.servers.ServerContext(label="Project Lazarus", eqpath=""),
        _refused=None, _worked_out="", _default_destination="", _saved_source="",
        Ready=ServerSetup.Ready, CLEAN=ServerSetup.CLEAN,
        BROWSE=ServerSetup.BROWSE, PROVISION=ServerSetup.PROVISION,
    )
    setup._details = lambda: ServerSetup._details(setup)
    return setup, rows, posted, refused


def test_showing_the_rows_never_touches_the_copy_on_disk(monkeypatch, tmp_path):
    """On a sleeping drive that's a stall of seconds. A copy that has gone missing is reported
    when Create is pressed."""
    def no_disk(_path):
        raise AssertionError("showing the rows must not touch the copy on disk")
    monkeypatch.setattr(os.path, "exists", no_disk)
    monkeypatch.setattr(os.path, "isdir", no_disk)
    setup, rows, *_ = _setup(monkeypatch)
    monkeypatch.setattr(tui_servers.provision, "clean_source", lambda: str(tmp_path / "moved.zip"))

    ServerSetup._refresh(setup)

    assert rows["#setup_source_row"].value == str(tmp_path / "moved.zip")


def test_the_new_folder_starts_from_the_server(monkeypatch):
    setup, rows, *_ = _setup(monkeypatch)

    ServerSetup._refresh(setup)

    assert rows["#setup_destination_row"].value == "D:/downloads/EverQuest_lazarus"


def test_a_custom_servers_new_folder_follows_its_short_name(monkeypatch):
    """The short name is worked out from the name, and the folder from the short name."""
    setup, rows, _posted, refused = _setup(
        monkeypatch, slug=tui_server_setup.CUSTOM_SERVER_ID, name="The Grind")
    monkeypatch.setattr(tui.servers, "list_servers", lambda env: {})

    ServerSetup._refresh(setup)
    assert rows["#setup_slug_row"].value == "thegrind"
    assert rows["#setup_destination_row"].value == "D:/downloads/EverQuest_thegrind"

    setup.label = "The Grind Two"
    ServerSetup._refresh(setup)
    assert rows["#setup_slug_row"].value == "thegrindtwo"
    assert rows["#setup_destination_row"].value == "D:/downloads/EverQuest_thegrindtwo"
    assert not refused


def test_a_typed_short_name_and_new_folder_are_left_alone(monkeypatch):
    """Once either is typed over, the name stops driving it."""
    setup, rows, *_ = _setup(monkeypatch, slug=tui_server_setup.CUSTOM_SERVER_ID, name="The Grind")
    monkeypatch.setattr(tui.servers, "list_servers", lambda env: {})
    ServerSetup._refresh(setup)

    rows["#setup_slug_row"].value = "grind"
    ServerSetup._refresh(setup)
    assert rows["#setup_destination_row"].value == "D:/downloads/EverQuest_grind"

    rows["#setup_destination_row"].value = "E:/my own folder"
    setup.label = "The Grind Two"
    ServerSetup._refresh(setup)
    assert rows["#setup_slug_row"].value == "grind"
    assert rows["#setup_destination_row"].value == "E:/my own folder"


def test_a_short_name_in_use_is_refused_as_its_typed(monkeypatch):
    """The two buttons wait on it, so the reason can't wait for a press."""
    setup, rows, _posted, refused = _setup(
        monkeypatch, slug=tui_server_setup.CUSTOM_SERVER_ID, name="The Grind")
    monkeypatch.setattr(tui.servers, "list_servers",
                        lambda env: {"thegrind": {}} if env == "LIVE" else {})

    ServerSetup._refresh(setup)

    message, row = refused[0]
    assert "already in use" in message and row is rows["#setup_slug_row"]
    assert setup.query_one("#setup_create").disabled is True


def test_create_carries_the_source_and_destination_in_the_payload(monkeypatch, tmp_path):
    """The worker never re-reads the saved source: the one picked may not have been saved."""
    archive = tmp_path / "rof2.zip"
    archive.write_bytes(b"PK")
    destination = tmp_path / "new"
    setup, _rows, posted, refused = _setup(
        monkeypatch, source=str(archive), destination=str(destination))

    ServerSetup.handle_create_pressed(setup)

    assert refused == []
    assert posted[0].payload == {
        "mode": ServerSetup.PROVISION, "slug": "lazarus", "label": "",
        "source": str(archive), "destination": str(destination),
        "patcher_url": "", "patcher_exe": ""}
    assert posted[0].switch_after is True  # the row it was made from becomes the server you're on


def test_a_custom_server_is_made_without_switching_to_it(monkeypatch, tmp_path):
    archive = tmp_path / "rof2.zip"
    archive.write_bytes(b"PK")
    setup, _rows, posted, refused = _setup(
        monkeypatch, slug=tui_server_setup.CUSTOM_SERVER_ID, name="The Grind", short="thegrind",
        source=str(archive), destination=str(tmp_path / "new"))
    monkeypatch.setattr(tui.servers, "list_servers", lambda env: {})

    ServerSetup.handle_create_pressed(setup)

    assert refused == []
    assert (posted[0].payload["slug"], posted[0].payload["label"]) == ("thegrind", "The Grind")
    assert posted[0].switch_after is False


@pytest.mark.parametrize("flag", ["patcher_install_running", "laa_enable_running"])
def test_create_waits_while_server_files_are_busy(monkeypatch, tmp_path, flag):
    archive = tmp_path / "rof2.zip"
    archive.touch()
    setup, _rows, posted, refused = _setup(
        monkeypatch, source=str(archive), destination=str(tmp_path / "new"))
    setattr(setup.app, flag, True)

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert "busy" in refused[0][0]
    setattr(setup.app, flag, False)
    ServerSetup.handle_create_pressed(setup)
    assert posted[0].payload["destination"] == str(tmp_path / "new")


def test_create_refuses_a_custom_name_another_client_already_uses(monkeypatch):
    setup, rows, posted, refused = _setup(
        monkeypatch, slug=tui_server_setup.CUSTOM_SERVER_ID, name="The Grind", short="thegrind")
    monkeypatch.setattr(tui.servers, "list_servers",
                        lambda env: {"thegrind": {}} if env == "LIVE" else {})

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert "already in use" in refused[0][0] and refused[0][1] is rows["#setup_slug_row"]


def test_create_refuses_a_source_that_isnt_a_rof2_copy(monkeypatch, tmp_path):
    junk = tmp_path / "notes.txt"
    junk.write_text("hi")
    setup, rows, posted, refused = _setup(
        monkeypatch, source=str(junk), destination=str(tmp_path / "new"))

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert ".zip" in refused[0][0] and refused[0][1] is rows["#setup_source_row"]


def test_create_refuses_a_source_that_is_a_servers_folder(monkeypatch, tmp_path):
    """Even with another source remembered, which is when nothing else checks the one picked."""
    served = _eq_folder(tmp_path)
    setup, rows, posted, refused = _setup(
        monkeypatch, source=str(served), destination=str(tmp_path / "new"))
    monkeypatch.setattr(tui_servers.provision, "clean_source", lambda: str(tmp_path / "rof2.zip"))
    monkeypatch.setattr(
        tui_servers.provision, "clean_source_conflicts",
        lambda path: ["the EverQuest folder for Project Lazarus"] if path == str(served) else [])

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert "isn't a clean copy" in refused[0][0] and refused[0][1] is rows["#setup_source_row"]


def test_create_refuses_a_destination_that_already_holds_an_install(monkeypatch, tmp_path):
    archive = tmp_path / "rof2.zip"
    archive.write_bytes(b"PK")
    occupied = _eq_folder(tmp_path)
    setup, rows, posted, refused = _setup(
        monkeypatch, source=str(archive), destination=str(occupied))

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert "use it as it is" in refused[0][0] and refused[0][1] is rows["#setup_destination_row"]


def test_create_asks_for_a_destination_before_anything_else(monkeypatch, tmp_path):
    archive = tmp_path / "rof2.zip"
    archive.write_bytes(b"PK")
    setup, rows, posted, refused = _setup(monkeypatch, source=str(archive), destination="")

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert refused[0] == ("Choose where to create the new EverQuest folder.", rows["#setup_destination_row"])


def test_a_row_of_the_list_skips_the_must_be_new_check(monkeypatch):
    """The row you're on already has an entry; only its folder is missing."""
    setup, _rows, _posted, refused = _setup(monkeypatch, slug="thegrind")
    monkeypatch.setattr(tui.servers, "list_servers", lambda env: {"thegrind": {}})

    assert ServerSetup._details(setup)["slug"] == "thegrind"
    assert refused == []
