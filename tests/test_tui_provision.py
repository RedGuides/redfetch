"""The provisioning UI: the worker, its lockdown, and the rows a folder is made from.

Same posture as test_tui_routing.py -- no App is mounted, so every widget and
every app reactive is a plain stand-in.
"""

import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from redfetch import tui
from redfetch import tui_server_setup
from redfetch import tui_servers

from conftest import FakeInput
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
    monkeypatch.setattr(tui, "get_current_worker", lambda: SimpleNamespace(is_cancelled=False))
    return app, SimpleNamespace(notices=notices, posted=posted, switched=switched)


@pytest.mark.parametrize(
    "flag",
    ["is_updating", "interface_running", "patcher_install_running", "laa_enable_running", "provision_running"],
)
def test_provision_refuses_while_anything_else_runs(monkeypatch, flag):
    """One long-running operation at a time; a provision owns the app while it runs."""
    app, log = _provision_app(monkeypatch, **{flag: True})
    tui.Redfetch.provision_server(app, {"slug": "lazarus"})
    assert log.posted == []
    assert "busy" in log.notices[0][0]


def test_provision_latches_and_dispatches(monkeypatch):
    app, log = _provision_app(monkeypatch)

    tui.Redfetch.provision_server(app, {"slug": "lazarus", "label": "Project Lazarus"}, switch_after=True)

    assert app.provision_running is True and app.provision_cancellable is True
    assert app.provision_label == "Project Lazarus"  # Fetch names it while it runs
    assert log.posted[0][2] == {"env": "EMU", "switch_after": True}


def _provision_payload():
    return {
        "slug": "lazarus",
        "source": "D:/rof2.zip",
        "destination": "D:/EQ-Laz",
        "label": "",
        "patcher_url": "",
        "patcher_exe": "",
    }


async def _run_worker(monkeypatch, app, outcome, *, switch_after=False):
    """Drive the worker body against a stand-in provision core."""

    async def fake_provision(slug, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(tui.provision, "provision", fake_provision)
    body = tui.Redfetch._provision_worker.__wrapped__
    await body(app, _provision_payload(), env="EMU", switch_after=switch_after)


async def test_worker_clears_the_latch_before_switching(monkeypatch):
    """switch_active_server refuses while provision_running, and refuses silently."""
    app, log = _provision_app(monkeypatch, provision_running=True, provision_cancellable=True)
    monkeypatch.setattr(tui.servers, "server_label", lambda slug, env: "Project Lazarus")
    result = tui.provision.ProvisionResult(Path("D:/EQ-Laz"), ())

    await _run_worker(monkeypatch, app, result, switch_after=True)

    assert app.provision_running is False and app.provision_cancellable is False
    assert log.switched == [("lazarus", False)]


@pytest.mark.parametrize(
    "failure, severity, says",
    [
        # ProvisionCancelled subclasses ProvisionError, so it has to be caught first.
        (tui.provision.ProvisionCancelled("Setup was canceled, so nothing was created."), "warning", ["canceled"]),
        (tui.provision.ProvisionError("There isn't enough room in D:/downloads."), "error", ["enough room"]),
        # add_server raises ValueError after the copy; the tree is real, just unregistered.
        (ValueError("that name is taken"), "error", ["D:/EQ-Laz", "Use existing folder"]),
    ],
    ids=["canceled", "failed", "not registered"],
)
async def test_worker_says_why_a_setup_ended_early(monkeypatch, failure, severity, says):
    app, log = _provision_app(monkeypatch, provision_running=True)

    await _run_worker(monkeypatch, app, failure, switch_after=True)

    message, kwargs = log.notices[0]
    assert all(part in message for part in says)
    assert kwargs == {"severity": severity, "markup": False}
    assert app.provision_running is False  # the finally still ran
    assert log.switched == []  # nothing was made to switch to


async def test_worker_surfaces_each_notice(monkeypatch):
    app, log = _provision_app(monkeypatch, provision_running=True)
    monkeypatch.setattr(tui.servers, "server_label", lambda slug, env: "Project Lazarus")
    result = tui.provision.ProvisionResult(Path("D:/EQ-Laz"), ("the patcher didn't run",))

    await _run_worker(monkeypatch, app, result)

    warnings = [m for m, kw in log.notices if kw.get("severity") == "warning"]
    assert warnings == ["the patcher didn't run"]
    # Free-text server labels and paths throughout, so markup stays off.
    assert all(kw.get("markup") is False for _m, kw in log.notices)


async def test_worker_posts_progress_instead_of_calling_from_the_thread(monkeypatch):
    """The core reports from the copy thread AND this one; only post_message is safe on both."""
    app, log = _provision_app(monkeypatch, provision_running=True)
    monkeypatch.setattr(tui.servers, "server_label", lambda slug, env: "Project Lazarus")

    async def reporting(slug, **kwargs):
        kwargs["progress"]("Reading fixture.zip", None)
        kwargs["progress"]("Copying", 0.5)
        return tui.provision.ProvisionResult(Path("D:/EQ-Laz"), ())

    monkeypatch.setattr(tui.provision, "provision", reporting)
    body = tui.Redfetch._provision_worker.__wrapped__
    await body(app, _provision_payload(), env="EMU", switch_after=False)

    progress = [m for m in log.posted if isinstance(m, tui_servers.ProvisionProgress)]
    assert [(m.label, m.fraction) for m in progress] == [
        ("Reading fixture.zip", None),
        ("Copying", 0.5),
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


@pytest.mark.parametrize("label, cancellable", [("Copying", True), (tui.provision.FINISHING_LABEL, False)])
def test_the_move_report_takes_cancel_off_the_table(monkeypatch, label, cancellable):
    """The one progress label the app reads, rather than just displays."""
    app, _log = _provision_app(monkeypatch, provision_running=True, provision_cancellable=True)
    shown = []
    app.query_one = lambda _type: SimpleNamespace(show_provision_progress=lambda *a: shown.append(a))

    tui.Redfetch.on_provision_progress(app, tui_servers.ProvisionProgress(label, 0.5))

    assert app.provision_cancellable is cancellable
    assert shown == [(label, 0.5)]


# --- the lockdown census ------------------------------------------------------


@pytest.mark.parametrize(
    "handler, worker",
    [
        ("handle_update_watched", "_update_watched_worker"),
        ("handle_update_resource_id", "_update_single_resource_worker"),
        ("action_reset_downloads", "_reset_downloads_worker"),
        # interface_running greys the whole Servers tab, Cancel included.
        ("action_start_interface", "_redguides_interface_worker"),
    ],
)
def test_nothing_else_starts_during_a_provision(handler, worker):
    started = []
    app = FakeApp(
        provision_running=True,
        notify=lambda *a, **k: None,
        query_one=lambda selector, _type=None: FakeInput("123"),
        **{worker: lambda *args: started.append(worker)},
    )
    getattr(tui.Redfetch, handler)(app)
    assert started == [] and not (app.is_updating or app.interface_running)


async def test_clearing_the_download_cache_unlocks_the_app_again(monkeypatch):
    """is_updating locks every update, setting and client switch."""

    async def reset(db_path):
        pass

    monkeypatch.setattr(tui.store, "get_db_path", lambda name: name)
    monkeypatch.setattr(tui.store, "reset_download_dates_async", reset)
    app = SimpleNamespace(
        current_env="EMU", is_updating=True, notify=lambda *a, **k: None, forget_update_count=lambda: None
    )
    await tui.Redfetch._reset_downloads_worker.__wrapped__(app)
    assert app.is_updating is False


def test_the_rg_interface_key_is_hidden_during_a_provision():
    """A footer key the handler refuses is a dead press (the P5 mirror-the-gate rule)."""
    app = SimpleNamespace(interface_running=False, provision_running=True)
    assert tui.Redfetch.check_action(app, "start_interface", ()) is False


def test_switching_servers_refuses_during_a_provision():
    """The chain writes config at its end; a switch mid-run would race it."""
    started = []
    app = FakeApp(
        provision_running=True,
        current_env="EMU",
        notify=lambda *a, **k: None,
    )
    tui.Redfetch._switch_server(app, lambda: started.append("EMU"), None)

    assert started == []


# --- ServerSetup: the rows a folder is made from, and what Create hands over ---


class FakeRow(SimpleNamespace):
    """Stands in for a Choice: its value, and the mark it's given."""

    value = ""
    done = None


def _setup(monkeypatch, *, slug="lazarus", name="", short="", source="", destination=""):
    """A ServerSetup stand-in carrying the rows its handlers reach for. Returns it with its rows,
    what it handed over to be made, and what it refused as (message, row)."""
    posted, refused = [], []
    rows = {
        "#setup_slug_row": FakeRow(value=short),
        "#setup_source_row": FakeRow(value=source),
        "#setup_destination_row": FakeRow(value=destination),
    }
    widgets = {
        **rows,
        "#setup_patcher_url": FakeInput(""),
        "#setup_patcher_exe": FakeInput(""),
        "#setup_create": SimpleNamespace(disabled=False),
        "#setup_note": SimpleNamespace(update=lambda text: None),
    }
    monkeypatch.setattr(tui_servers.provision, "clean_source", lambda: source)
    monkeypatch.setattr(tui_servers.provision, "default_destination", lambda slug: f"D:/downloads/EverQuest_{slug}")
    made = lambda payload, switch_after: posted.append(SimpleNamespace(payload=payload, switch_after=switch_after))
    setup = SimpleNamespace(
        app=FakeApp(provision_server=made),
        slug=slug,
        custom=slug == tui_server_setup.CUSTOM_SERVER_ID,
        label=name,
        query_one=lambda selector, _type=None: widgets[selector],
        query=lambda selector: SimpleNamespace(set=lambda **changes: None),
        set_class=lambda add, name: None,
        _mark=lambda: None,
        _show_error=lambda message, row=None: refused.append((message, row)),
        _clear_error=lambda: None,
        _server=tui.servers.ServerContext(label="Project Lazarus", eqpath=""),
        _invalid_row=None,
        _default_slug="",
        _default_destination="",
        _saved_source="",
        CLEAN=ServerSetup.CLEAN,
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


def test_a_custom_servers_new_folder_follows_its_name_until_its_typed_over(monkeypatch):
    """The short name is worked out from the name, and the folder from the short name. Once
    either is typed over, the name stops driving it."""
    setup, rows, _posted, refused = _setup(monkeypatch, slug=tui_server_setup.CUSTOM_SERVER_ID, name="The Grind")
    monkeypatch.setattr(tui.servers, "list_servers", lambda env: {})

    def shown():
        ServerSetup._refresh(setup)
        return rows["#setup_slug_row"].value, rows["#setup_destination_row"].value

    assert shown() == ("thegrind", "D:/downloads/EverQuest_thegrind")
    setup.label = "The Grind Two"
    assert shown() == ("thegrindtwo", "D:/downloads/EverQuest_thegrindtwo")

    rows["#setup_slug_row"].value = "grind"
    assert shown() == ("grind", "D:/downloads/EverQuest_grind")
    rows["#setup_destination_row"].value = "E:/my own folder"
    setup.label = "The Grind Three"
    assert shown() == ("grind", "E:/my own folder")
    assert not refused


def test_a_custom_server_is_made_without_switching_to_it(monkeypatch, tmp_path, archive):
    setup, _rows, posted, refused = _setup(
        monkeypatch,
        slug=tui_server_setup.CUSTOM_SERVER_ID,
        name="The Grind",
        short="thegrind",
        source=str(archive),
        destination=str(tmp_path / "new"),
    )
    monkeypatch.setattr(tui.servers, "list_servers", lambda env: {})

    ServerSetup.handle_create_pressed(setup)

    assert refused == []
    assert (posted[0].payload["slug"], posted[0].payload["label"]) == ("thegrind", "The Grind")
    assert posted[0].switch_after is False


@pytest.mark.parametrize("flag", ["patcher_install_running", "laa_enable_running"])
def test_create_waits_while_server_files_are_busy(monkeypatch, tmp_path, archive, flag):
    setup, _rows, posted, refused = _setup(monkeypatch, source=str(archive), destination=str(tmp_path / "new"))
    setattr(setup.app, flag, True)

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert "busy" in refused[0][0]
    setattr(setup.app, flag, False)
    ServerSetup.handle_create_pressed(setup)
    assert posted[0].payload["destination"] == str(tmp_path / "new")


def test_create_asks_for_a_destination_before_anything_else(monkeypatch, archive):
    setup, rows, posted, refused = _setup(monkeypatch, source=str(archive), destination="")

    ServerSetup.handle_create_pressed(setup)

    assert not posted
    assert refused[0] == ("Choose where to create the new EverQuest folder.", rows["#setup_destination_row"])
