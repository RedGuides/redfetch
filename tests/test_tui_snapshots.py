"""What each screen looks like, kept as one SVG a shot in __snapshots__/test_tui_snapshots/.

A change to a look fails here, and the run writes snapshot_report.html beside
pyproject.toml with the old and the new side by side. If the new look is the one you
want, save it and commit the SVGs:

    hatch test tests/test_tui_snapshots.py --snapshot-update

The other TUI tests say what the app does; these only say what it draws. So every shot
is of the same made-up PC wherever the tests run: Windows, RoF2 with two servers set
up, the preview's account and downloads, the same folders, and nothing that moves.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest
from textual.widgets import Button, Input, OptionList, TabbedContent

import preview
from redfetch import config
from redfetch import detecteq
from redfetch import tui
from redfetch import tui_fetch
from redfetch import tui_modals
from redfetch import tui_servers
from redfetch import tui_settings
from redfetch import tui_widgets

from conftest import (
    EMU_HOST,
    _client_folder,
    _install_macroquest,
    _install_settings,
    _listen,
    _pe_bytes,
    _settle,
    _until,
)

HOME = "C:\\Users\\Redbot"  # what the shots call the test's temporary folder


def _pc(tmp_path, monkeypatch):
    """Write the PC's settings and folders: RoF2 on Project Lazarus, which is ready to play,
    with The Grind set up but for its 4GB memory, and Very Vanilla MQ installed."""
    lazarus = _client_folder(tmp_path, "EverQuest_lazarus", "login.projectlazarus.example:5999")
    (lazarus / "eqgame.exe").write_bytes(_pe_bytes(laa_on=True))
    (lazarus / "LazarusPatcherCLI.exe").write_bytes(b"MZ")
    grind = _client_folder(tmp_path, "EverQuest_thegrind", EMU_HOST)
    (tmp_path / "RoF2.zip").write_bytes(b"PK")
    _install_settings(
        tmp_path,
        monkeypatch,
        current_env="EMU",
        local_toml=(
            f"[DEFAULT]\nDOWNLOAD_FOLDER = '{tmp_path / 'Downloads'}'\n"
            f"[EMU]\nCLEAN_SOURCE = '{tmp_path / 'RoF2.zip'}'\nAUTO_RUN_VVMQ = 'always'\n"
            "[EMU.POST_UPDATE_LAUNCH]\ntargets = ['eqbcs']\n"
            f"[EMU.SERVERS.lazarus]\nopt_in = true\neqpath = '{lazarus}'\n"
            f"[EMU.SERVERS.thegrind]\nlabel = 'The Grind'\nopt_in = true\neqpath = '{grind}'\n"
        ),
    )
    macroquest = _install_macroquest(tmp_path, "EMU")
    (macroquest / "EQBCS.exe").write_bytes(b"MZ")
    monkeypatch.setattr(config, "write_env_to_file", lambda env: None)
    tui.servers.switch_server("lazarus")


def _app(tmp_path, monkeypatch, level_2):
    """The real app on that PC, drawing the same thing on any other."""
    _pc(tmp_path, monkeypatch)
    for (module, name), fake in preview.fakes(level_2, step=0).items():
        monkeypatch.setattr(module, name, fake)
    monkeypatch.setattr(tui.meta, "get_current_version", lambda: "1.2.3")
    monkeypatch.setattr(tui.utils, "dx9_notice_wanted", lambda: False)
    monkeypatch.setattr(tui.utils, "in_old_console", lambda: False)
    monkeypatch.setattr(tui.utils, "maps_offer_wanted", lambda: False)
    monkeypatch.setattr(tui_modals.processes, "get_eqgame_process_pids", lambda: [1])  # EverQuest never closes

    # Windows, whatever runs the tests: Start, Detect and the Desktop shortcut are only there.
    windows = SimpleNamespace(platform="win32")
    monkeypatch.setattr(tui_fetch, "sys", windows)
    monkeypatch.setattr(tui_settings, "sys", windows)
    monkeypatch.setattr(tui_fetch, "detect_legacy_windows", lambda: False)
    monkeypatch.setattr(tui_settings.desktop_shortcut, "get_shortcut_path", lambda: tmp_path / "redfetch.lnk")

    # A path is cut to fit its row, so the temporary folder is shown under one name and length.
    path_tail = tui_widgets.path_tail
    monkeypatch.setattr(
        tui_widgets,
        "path_tail",
        lambda path, width: path_tail(path.replace(str(tmp_path), HOME).replace("/", "\\"), width),
    )

    app = tui.Redfetch()
    app.animation_level = "none"
    _listen(app)
    return app


# --- what a shot does once the app has counted its updates ----------------------


def tab(name):
    def show(app):
        app.query_one(TabbedContent).active = name

    return show


def press(selector):
    def pressed(app):
        button = app.screen.query_one(selector, Button)
        button.active_effect_duration = 0  # a pressed button flashes, which the shot might catch
        button.press()

    return pressed


def focus(selector):
    def focused(app):
        app.screen.query_one(selector).focus()

    return focused


def highlight(slug):
    def highlighted(app):
        servers = app.query_one("#server_list", OptionList)
        servers.highlighted = servers.get_option_index(slug)

    return highlighted


def ask(question):
    def asked(app):
        app.push_screen(question())

    return asked


def updating(app):
    """Three of twenty downloads in."""
    app.is_updating = True
    app._show_sync_progress(("total", len(preview.WAITING), None))
    for number, (title, _) in enumerate(preview.WAITING[:4], start=1):
        app._show_sync_progress(("start", str(number), title))
        if number < 4:
            app._show_sync_progress(("done", str(number), "downloaded"))


def up_to_date(app):
    app.update_count = 0


def no_connection(app):
    app.update_count = app.is_level_2 = None
    app.trouble = "no_connection"


def no_macroquest(app):
    """What most level 1 members have: an MQ folder with nothing in it."""
    (Path(tui.utils.get_vvmq_path()) / "MacroQuest.exe").unlink()
    app.query_one(tui.FetchTab)._recompute()


def setting_up(app):
    """Most of the way through making Ascendant's folder."""
    app.provision_label, app.provision_slug = "Ascendant", "ascendant"
    app.provision_cancellable = True
    app.provision_running = True
    app.query_one(tui.ServersTab).show_provision_progress("Copying EverQuest files", 0.8)


FOUND = [
    detecteq.Candidate(r"C:\Users\Public\Daybreak Game Company\Installed Games\EverQuest", detecteq.INSTALLED, False),
    detecteq.Candidate(r"D:\Games\EverQuest", detecteq.RUNNING, False),
]
QUESTIONS = {
    "restart": tui_modals.RestartVVMQScreen,
    "close-everquest": tui_modals.CloseEQScreen,
    "maps": tui_modals.MapsScreen,
    "rof2-copy": tui_modals.SourceTypeScreen,
    "everquest-folder": lambda: tui_modals.EQFolderScreen(
        "Is one of these your RoF2 EverQuest folder?", FOUND, can_decline=True
    ),
    "uninstall": tui_modals.UninstallScreen,
    "rename": lambda: tui_servers.RenameServerScreen("thegrind"),
    "reset": lambda: tui_servers.ConfirmDeleteServerScreen("Project Lazarus", known=True, is_active=True),
}


class Shot(NamedTuple):
    name: str
    size: tuple[int, int]
    steps: tuple = ()
    level_2: bool = True
    hover: str = ""  # what the mouse is over


TINY, SMALL, USUAL, BIG = (40, 10), (64, 18), (120, 30), (160, 45)  # the sizes the TUI was drawn at


def _named(size):
    return "x".join(map(str, size))


SHOTS = [
    # Each tab, at each size that changes its look: a big window has Log and Shortcuts on Fetch.
    *(Shot(f"fetch-{_named(size)}", size) for size in (TINY, USUAL, BIG)),
    *(Shot(f"log-{_named(size)}", size, (tab("log"),)) for size in (TINY, USUAL)),
    *(Shot(f"shortcuts-{_named(size)}", size, (tab("shortcuts"),)) for size in (TINY, SMALL)),
    *(Shot(f"servers-{_named(size)}", size, (tab("servers"),)) for size in (TINY, SMALL, USUAL)),
    *(Shot(f"settings-{_named(size)}", size, (tab("settings"),)) for size in (TINY, SMALL, USUAL)),
    # States with a look of their own.
    Shot("fetch-updating", USUAL, (updating,)),
    Shot("fetch-up-to-date", SMALL, (up_to_date,)),
    Shot("fetch-no-connection", SMALL, (no_connection,)),
    Shot("fetch-level-1", SMALL, (no_macroquest,), level_2=False),
    Shot("fetch-level-1-has-mq", SMALL, level_2=False),
    Shot("servers-to-add", SMALL, (tab("servers"), press("#server_add"))),
    Shot("servers-new-folder", USUAL, (tab("servers"), highlight("ascendant"), press("#server_make_folder"))),
    Shot("servers-setting-up", USUAL, (tab("servers"), setting_up)),
    # Under the mouse, a button that's off stays dim and a focused one keeps the cursor's look.
    Shot("shortcuts-off-hover", SMALL, (tab("shortcuts"),), hover="#run_meshgenerator"),
    Shot("shortcuts-focus-hover", SMALL, (tab("shortcuts"), focus("#run_vvmq")), hover="#run_vvmq"),
    Shot("servers-off-hover", USUAL, (tab("servers"), highlight("thegrind"), updating), hover="#server_delete"),
    # Each question, in the usual window.
    *(Shot(f"{name}-{_named(USUAL)}", USUAL, (ask(question),)) for name, question in QUESTIONS.items()),
]


@pytest.mark.parametrize("shot", SHOTS, ids=[shot.name for shot in SHOTS])
def test_look(shot, snap_compare, tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, shot.level_2)

    async def settle(pilot):
        await _until(pilot, lambda: app.update_count is not None)
        for step in shot.steps:
            step(app)
            await _settle(pilot)
        for box in app.screen.query(Input):
            box.cursor_blink = False
        if shot.hover:
            app.screen.query_one(shot.hover).tooltip = None  # or it might pop up in the shot
            await pilot.hover(shot.hover)
        await _settle(pilot)

    assert snap_compare(app, terminal_size=shot.size, run_before=settle)
