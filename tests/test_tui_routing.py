"""Single methods of the TUI, driven with plain stand-in objects: the server dropdown's rows,
what each button says and when it waits, and the app's busy gates. No App is mounted.
test_tui_app.py runs the real app.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.text import Text
from textual.content import Content
from textual.geometry import Size

from redfetch import config
from redfetch import tui
from redfetch import tui_fetch
from redfetch import tui_servers
from redfetch import tui_settings
from redfetch import tui_shortcuts
from redfetch import tui_widgets

from conftest import _eq, _eq_folder, _pe_bytes, _plan_with


# --- fixtures ----------------------------------------------------------------

class FakeApp(SimpleNamespace):
    """Use the app's real busy checks without mounting Textual."""

    is_updating = interface_running = provision_running = False
    patcher_install_running = laa_enable_running = False
    server_files_eqpath = ""
    hints_changed_signal = SimpleNamespace(publish=lambda _: None)
    updates_busy = tui.Redfetch.updates_busy
    settings_busy = tui.Redfetch.settings_busy
    server_files_busy = tui.Redfetch.server_files_busy


# --- row builders ------------------------------------------------------------

def test_server_rows_lead_with_the_bare_setup(monkeypatch):
    monkeypatch.setattr(
        tui_widgets, "configured_servers", lambda env: [("lazarus", "Project Lazarus")]
    )
    rows = tui_widgets.build_server_rows("EMU")
    assert rows[0] == (config.BARE_SERVER_LABEL, tui.BARE_SETUP_ID)
    assert [(str(prompt), value) for prompt, value in rows[1:]] == [
        ("Project Lazarus", "lazarus"),
    ]


def test_server_rows_keep_a_bracketed_label_literal(monkeypatch):
    """'[TAKP]' is a real emu server's name; escape() would have eaten it."""
    monkeypatch.setattr(tui_widgets, "configured_servers", lambda env: [("peq", "PEQ [TAKP]")])
    prompt, _value = tui_widgets.build_server_rows("EMU")[1]
    assert prompt.plain == "PEQ [TAKP]"
    # A Text prompt (not Content) is what keeps Select's type-to-search working.
    assert isinstance(prompt, Text)


# --- server select routing ---------------------------------------------------

@pytest.mark.parametrize("active, set_up, refused, expected", [
    ("lazarus", True, False, [("bare", "EMU")]),
    ("lazarus", True, True, [("bare", "EMU"), ("refresh",)]),  # the dropdown goes back to the server
    (None, False, False, []),  # the dropdown reports its first value as it mounts
    # A server that's gone shows as the bare row, and settings.local.toml is left as it is.
    ("ghost", False, False, []),
])
def test_the_bare_row_leaves_a_server_thats_set_up(monkeypatch, active, set_up, refused, expected):
    calls = []
    state = {"active": active}
    monkeypatch.setattr(tui.servers, "get_active_server", lambda env: state["active"])
    monkeypatch.setattr(tui.servers, "is_server_configured", lambda slug, env: set_up)

    def bare(env):
        calls.append(("bare", env))
        if not refused:
            state["active"] = None

    app = SimpleNamespace(
        current_env="EMU", switch_to_bare_setup=bare, load_env_state=lambda: calls.append(("refresh",)))
    tui.Redfetch.handle_server_selected(app, tui.BARE_SETUP_ID)
    assert calls == expected


def test_stale_active_server_falls_back_to_bare(monkeypatch):
    """A hand-edited ACTIVE_SERVER naming an unconfigured slug can't crash the Select."""
    monkeypatch.setattr(tui_widgets, "configured_servers", lambda env: [])
    app = SimpleNamespace(current_env="EMU", active_server="ghost")
    assert tui_widgets.server_select_state(app)[1] == tui.BARE_SETUP_ID


# --- "Get patcher" button gate -------------------------------------------------

class FakeButton:
    def __init__(self):
        self.disabled = False
        self.display = True
        self._tooltip = Content("")

    # Mirrors the Tooltip Static: a str parses markup, a Content passes through.
    @property
    def tooltip(self) -> Content:
        return self._tooltip

    @tooltip.setter
    def tooltip(self, value) -> None:
        self._tooltip = Content.from_markup(value) if isinstance(value, str) else value


def _patcher_button(*, context, running=False, enabling=False, elsewhere=False):
    """What patcher_button gives Get, with a stand-in app; real patcher gates."""
    app = FakeApp(patcher_install_running=running, laa_enable_running=enabling,
                  server_files_eqpath="D:/another" if elsewhere else context.eqpath)
    return tui_servers.patcher_button(context, tui.patcher.is_installed(context), app)


def _context(tmp_path, **kwargs):
    fields = dict(
        label="Project Lazarus", eqpath=str(tmp_path),
        patcher_url="https://laz.example.test/p.zip", patcher_exe="LazarusPatcherCLI.exe",
    )
    return tui.servers.ServerContext(**{**fields, **kwargs})


def test_patcher_button_enabled_for_the_active_server(tmp_path):
    button = _patcher_button(context=_context(tmp_path))
    assert (button.disabled, button.wordings) == (False, ("Not installed",))
    assert button.tooltip == "Download the Project Lazarus patcher into its EverQuest folder."


def test_patcher_button_disabled_once_installed(tmp_path):
    (tmp_path / "LazarusPatcherCLI.exe").write_bytes(b"MZ")
    button = _patcher_button(context=_context(tmp_path))
    assert (button.disabled, button.wordings) == (True, ("LazarusPatcherCLI.exe", "Installed"))


def test_patcher_button_disabled_while_downloading(tmp_path):
    button = _patcher_button(context=_context(tmp_path), running=True)
    assert (button.disabled, button.wordings) == (True, ("Downloading…",))


def test_another_servers_download_is_no_news_here(tmp_path):
    """The panel follows the highlight, so it can be on a server the download isn't for.
    Get still waits, since only one server's files change at a time."""
    button = _patcher_button(context=_context(tmp_path), running=True, elsewhere=True)
    assert (button.disabled, button.wordings) == (True, ("Not installed",))


def test_patcher_button_names_the_missing_exe(tmp_path):
    """A hand-edited URL-only entry names what's missing instead of playing dead."""
    button = _patcher_button(context=_context(tmp_path, patcher_exe=""))
    assert button.disabled is True
    assert button.wordings[0] == "Needs a file name in settings.local.toml"


def test_patcher_button_explains_a_patcher_with_no_link(tmp_path):
    """An exe-only entry (a patcher from a friend) has nothing to fetch: say where to put it."""
    button = _patcher_button(context=_context(tmp_path, patcher_url=""))
    assert button.disabled is True
    assert button.wordings[0] == "Put LazarusPatcherCLI.exe in its EverQuest folder"


@pytest.mark.parametrize(
    "flag", ["patcher_install_running", "laa_enable_running", "provision_running"])
def test_install_patcher_refuses_while_busy(tmp_path, flag):
    """A second press must not start a second download, and the payload move
    must not race an LAA rewrite of eqgame.exe."""
    calls = []
    app = FakeApp(
        current_env="EMU",
        notify=lambda *a, **k: calls.append("notify"),
        _install_patcher_worker=lambda ctx: calls.append("worker"),
    )
    setattr(app, flag, True)
    tui.Redfetch.install_patcher(app, _context(tmp_path))
    assert calls == []


def test_install_patcher_starts_and_latches(tmp_path):
    """It takes whichever server the panel is about, and says whose folder it's working in."""
    started = []
    app = FakeApp(
        current_env="EMU",
        notify=lambda *a, **k: None,
        _install_patcher_worker=lambda ctx: started.append(ctx.label),
    )

    tui.Redfetch.install_patcher(app, _context(tmp_path))

    assert app.patcher_install_running is True  # the reentry latch
    assert app.server_files_eqpath == str(tmp_path)
    assert started == ["Project Lazarus"]


# --- Shortcuts tab: the per-server patcher entry -----------------------------

def _shortcuts_recompute(monkeypatch, runnables):
    """Drive ShortcutRows._recompute over a controlled registry; real gates."""
    buttons = {}
    tab = SimpleNamespace(
        app=FakeApp(),
        query_one=lambda selector, _type=None: buttons.setdefault(selector, FakeButton()),
    )
    monkeypatch.setattr(tui.shortcuts, "RUNNABLES", tuple(runnables))
    monkeypatch.setattr(tui.shortcuts, "OPENABLES", ())
    tui_shortcuts.ShortcutRows._recompute(tab)
    return buttons


def _patcher_runnable(folder, exe, tooltip=""):
    return tui.shortcuts.Runnable(
        "patcher", "RoF2 patcher 🩹", "", lambda: str(folder), tooltip=tooltip,
        resolve_executable=lambda: exe,
        visible=lambda: bool(exe),
    )


def test_shortcuts_tab_hides_a_patcher_with_no_server_behind_it(monkeypatch, tmp_path):
    """Live and the bare setup can't have one, so the button isn't there to press."""
    buttons = _shortcuts_recompute(monkeypatch, [_patcher_runnable(tmp_path, "")])
    assert buttons["#run_patcher"].display is False


def test_shortcuts_tab_disables_a_patcher_that_isnt_downloaded_yet(monkeypatch, tmp_path):
    """Shown but dead: 'not bootstrapped yet' is exactly what unavailable means here."""
    buttons = _shortcuts_recompute(
        monkeypatch, [_patcher_runnable(tmp_path, "LazarusPatcherCLI.exe")]
    )
    assert buttons["#run_patcher"].display is True
    assert buttons["#run_patcher"].disabled is True


def test_shortcuts_tab_enables_the_installed_patcher_and_keeps_its_tooltip_literal(monkeypatch, tmp_path):
    """Tooltips parse markup, and rich's escape() is too narrow to stop it.

    'PEQ [TAKP]' is a realistic name whose tag is uppercase-initial, so
    rich.markup.escape leaves it alone and textual then eats it. Content does not.
    Every tooltip now carries an exe name, so any exe name can carry markup.
    """
    (tmp_path / "PEQ [TAKP] Patcher.exe").write_bytes(b"MZ")
    buttons = _shortcuts_recompute(
        monkeypatch,
        [_patcher_runnable(tmp_path, "PEQ [TAKP] Patcher.exe", "Run the active RoF2 server's patcher.")],
    )
    button = buttons["#run_patcher"]
    assert button.display is True and button.disabled is False
    assert button.tooltip.plain == "PEQ [TAKP] Patcher.exe - Run the active RoF2 server's patcher."
    assert button.hint.plain == "Run the active RoF2 server's patcher."  # the row already names it


def test_shortcuts_tab_keeps_static_entries_visible_when_missing(monkeypatch, tmp_path):
    static = tui.shortcuts.Runnable("eqbcs", "EQBCS 💬", "EQBCS.exe", lambda: str(tmp_path))
    buttons = _shortcuts_recompute(monkeypatch, [static])
    assert buttons["#run_eqbcs"].display is True     # never hidden...
    assert buttons["#run_eqbcs"].disabled is True    # ...just dead until it's installed


# --- the eqhost.txt shortcut on the Servers tab ------------------------------

LAZ = "login.eqemulator.net:5999"


def _run_patcher_button(monkeypatch, *, context, **flags):
    """What run_patcher_button gives Run on the server you're on, against the real shortcuts registry."""
    monkeypatch.setattr(config, "settings", SimpleNamespace(
        ENV="EMU", from_env=lambda env: {"EQPATH": context.eqpath},
    ))
    monkeypatch.setattr(tui.servers, "active_server_context", lambda env: context)
    return tui_servers.run_patcher_button(FakeApp(**flags), playing=True)


def test_run_patcher_button_names_the_exe_in_its_tooltip(monkeypatch, tmp_path):
    """The label is fixed, so only the hover text says what this launches."""
    (tmp_path / "PEQ [TAKP] Patcher.exe").write_bytes(b"MZ")
    context = _context(tmp_path, patcher_exe="PEQ [TAKP] Patcher.exe")
    button = _run_patcher_button(monkeypatch, context=context)

    assert button.disabled is False
    assert button.tooltip == "PEQ [TAKP] Patcher.exe - Run the active RoF2 server's patcher."


@pytest.mark.parametrize(
    "flag", ["patcher_install_running", "laa_enable_running", "provision_running"])
def test_run_patcher_button_waits_while_server_files_change(monkeypatch, tmp_path, flag):
    """run_target has no busy check of its own."""
    (tmp_path / "Patcher.exe").write_bytes(b"MZ")
    context = _context(tmp_path, patcher_exe="Patcher.exe")
    assert _run_patcher_button(monkeypatch, context=context, **{flag: True}).disabled is True


def _eqhost_button(monkeypatch, *, eq_dir=None):
    """What eqhost_button gives Open, against the real shortcuts registry."""
    # The registry captured _eq_dir at import, so the folder has to arrive through config.
    monkeypatch.setattr(tui_servers.shortcuts.config, "active_settings",
                        lambda: {"EQPATH": eq_dir or ""})
    return tui_servers.eqhost_button()


def _with_eqhost(tmp_path, host=LAZ):
    folder = _eq_folder(tmp_path)
    (folder / "eqhost.txt").write_text(
        f"[LoginServer]\nHost={host}\n", encoding="utf-8")
    return folder


def test_eqhost_button_names_the_login_server_in_use(monkeypatch, tmp_path):
    button = _eqhost_button(monkeypatch, eq_dir=str(_with_eqhost(tmp_path)))
    assert button.disabled is False
    assert LAZ in button.tooltip


def test_eqhost_button_is_dead_without_a_file_to_open(monkeypatch, tmp_path):
    button = _eqhost_button(monkeypatch, eq_dir=str(_eq_folder(tmp_path)))
    assert (button.disabled, button.wordings) == (True, ("Not in this EverQuest folder", "Not found"))


def test_eqhost_button_waits_for_a_folder(monkeypatch):
    button = _eqhost_button(monkeypatch, eq_dir=None)
    assert button.disabled is True


def test_eqhost_button_keeps_free_text_literal(monkeypatch, tmp_path):
    """A hand-edited Host line reaches the tooltip verbatim, brackets and all."""
    button = _eqhost_button(
        monkeypatch, eq_dir=str(_with_eqhost(tmp_path, host="[TAKP]:5999")))
    assert "[TAKP]:5999" in button.tooltip


# --- the 4GB button ---


def _laa_folder(tmp_path, *, laa_on=False):
    return _eq(tmp_path, body=_pe_bytes(laa_on=laa_on))


def _laa_button(*, context, running=False, enabling=False):
    """What laa_button gives Allow, with a stand-in app; the real laa gates."""
    app = FakeApp(patcher_install_running=running, laa_enable_running=enabling,
                  server_files_eqpath=context.eqpath)
    return tui_servers.laa_button(context, tui.laa.status(context.eqpath), app)


def test_laa_button_waits_for_a_folder(tmp_path):
    button = _laa_button(context=_context(tmp_path, eqpath=""))
    assert (button.disabled, button.wordings) == (True, ("Needs an EverQuest folder", "No folder"))


def test_laa_button_names_a_folder_that_isnt_everquest(tmp_path):
    plain = tmp_path / "not-eq"
    plain.mkdir()
    button = _laa_button(context=_context(tmp_path, eqpath=str(plain)))
    assert button.disabled is True
    assert "eqgame.exe" in button.wordings[0]


def test_laa_button_blocks_on_an_exe_that_isnt_a_program(tmp_path):
    button = _laa_button(context=_context(tmp_path, eqpath=str(_eq_folder(tmp_path))))
    assert button.disabled is True
    assert "Windows program" in button.wordings[0]


def test_laa_button_settles_when_the_flag_is_already_on(tmp_path):
    folder = _laa_folder(tmp_path, laa_on=True)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)))
    assert (button.disabled, button.wordings) == (True, ("On: eqgame.exe can use up to 4GB", "On"))


def test_laa_button_offers_the_change(tmp_path):
    folder = _laa_folder(tmp_path)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)))
    assert button.disabled is False
    assert "4GB" in button.tooltip and "eqgame.exe.bak" in button.tooltip


def test_laa_button_waits_out_a_patcher_download(tmp_path):
    """The patcher payload can carry a fresh eqgame.exe."""
    folder = _laa_folder(tmp_path)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)), running=True)
    assert button.disabled is True


def test_laa_button_waits_out_its_own_run(tmp_path):
    folder = _laa_folder(tmp_path)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)), enabling=True)
    assert (button.disabled, button.wordings) == (True, ("Turning it on…",))


def _laa_app(**flags):
    notices, runs = [], []
    app = FakeApp(
        current_env="EMU",
        notify=lambda msg, **kw: notices.append((str(msg), kw)),
        _enable_laa_worker=lambda ctx: runs.append(ctx.label),
        **flags,
    )
    return app, notices, runs


def test_enable_laa_starts_and_latches(tmp_path):
    folder = _laa_folder(tmp_path)
    app, notices, runs = _laa_app()

    assert tui.Redfetch.enable_laa(app, _context(tmp_path, eqpath=str(folder))) is True

    assert app.laa_enable_running is True  # the reentry latch
    assert app.server_files_eqpath == str(folder)
    assert runs == ["Project Lazarus"]


@pytest.mark.parametrize(
    "flag",
    ["is_updating", "interface_running", "patcher_install_running", "laa_enable_running"],
)
def test_enable_laa_refuses_while_busy(tmp_path, flag):
    folder = _laa_folder(tmp_path)
    app, notices, runs = _laa_app(**{flag: True})

    assert tui.Redfetch.enable_laa(app, _context(tmp_path, eqpath=str(folder))) is False

    assert runs == [] and notices == []


def test_enable_laa_declines_when_the_flag_is_on(tmp_path):
    folder = _laa_folder(tmp_path, laa_on=True)
    app, notices, runs = _laa_app()

    assert tui.Redfetch.enable_laa(app, _context(tmp_path, eqpath=str(folder))) is False

    assert runs == []


def test_patcher_button_waits_out_a_laa_change(tmp_path):
    """Mirror of the 4GB button's courtesy: both rewrite eqgame.exe."""
    button = _patcher_button(context=_context(tmp_path), enabling=True)
    assert button.disabled is True


async def test_laa_worker_resets_the_latch(monkeypatch, tmp_path):
    """The finally must clear the latch, or one click disables the buttons for good."""
    app = SimpleNamespace(
        laa_enable_running=True,
        notify=lambda *a, **k: None,
    )
    monkeypatch.setattr(tui.laa, "enable", lambda path: None)

    body = tui.Redfetch._enable_laa_worker.__wrapped__
    await body(app, _context(tmp_path))

    assert app.laa_enable_running is False


async def test_laa_worker_reports_failure_and_still_resets(monkeypatch, tmp_path):
    """LaaError messages carry free-text paths, so the notify must skip markup."""
    notices = []
    app = SimpleNamespace(
        laa_enable_running=True,
        notify=lambda msg, **kw: notices.append((str(msg), kw)),
    )

    def refuse(path):
        raise tui.laa.LaaError("No eqgame.exe in EQ [TAKP], so there's no flag to set.")

    monkeypatch.setattr(tui.laa, "enable", refuse)

    body = tui.Redfetch._enable_laa_worker.__wrapped__
    await body(app, _context(tmp_path))

    assert app.laa_enable_running is False
    message, kwargs = notices[0]
    assert "EQ [TAKP]" in message
    assert kwargs == {"severity": "error", "markup": False}


# --- the Servers tab's folder ---------------------------------------------------


def test_servers_tab_change_saves_through_the_settings_branch(monkeypatch, tmp_path):
    """The tab has no box to type a path in any more. Its Change opens the picker at the folder
    in use and hands the pick to the Settings tab's own branch, so the write and the eqgame.exe
    gate come free."""
    folder = _eq_folder(tmp_path)
    updates, pushed = [], []
    monkeypatch.setattr(tui.config, "update_setting",
                        lambda keys, value, env=None: updates.append((keys, value, env)))
    app = SimpleNamespace(
        current_env="EMU", eq_path=str(tmp_path),
        notify=lambda msg, **kw: None,
        forget_update_count=lambda: None,
        _notify_next_sync=lambda: None,
        _offer_maps=lambda: None,
        push_screen=lambda screen, callback=None: pushed.append((screen, callback)),
        update_selected_directory=lambda path, setter: setter(str(path)),
    )
    app.set_eq_path = lambda path: tui.Redfetch.set_eq_path(app, path)

    tui_servers.ServersTab.handle_change_folder_pressed(SimpleNamespace(app=app), None)
    picker, picked = pushed[0]
    assert isinstance(picker, tui_servers.FolderPicker)
    picked(folder)

    assert updates == [(["EQPATH"], str(folder), "EMU")]
    assert app.eq_path == str(folder)


# --- Settings ----------------------------------------------------------------------


async def test_recompose_derives_nothing_when_the_mount_was_skipped():
    """A quit mid-rebuild leaves the tab pruned, and Widget.mount silently no-ops
    while it is -- so the children the recompute wants never arrive."""
    tab = tui_settings.SettingsTab()
    tab._recompute = lambda: pytest.fail("nothing to recompute")

    await tui_settings.SettingsTab.recompose(tab)

    assert tab._rebuilding is False


async def test_picking_a_clean_source_asks_file_or_folder_first():
    """One button for both source kinds: the chooser modal picks the picker."""
    async def pick(*answers):
        asked, left = [], list(answers)

        async def push_screen_wait(modal):
            asked.append(type(modal))
            return left.pop(0)

        app = SimpleNamespace(push_screen_wait=push_screen_wait)
        return await tui_widgets.pick_clean_source(app, ""), asked

    chooser = tui_widgets.SourceTypeScreen
    assert await pick("file", Path("rof2.zip")) == ("rof2.zip", [chooser, tui_widgets.FileOpen])
    assert await pick("folder", None) == (None, [chooser, tui_widgets.FolderPicker])
    assert await pick(None) == (None, [chooser])  # cancelled: no picker


# --- the server list's rows ---------------------------------------------------------


def test_a_row_ends_in_its_chip_and_cuts_a_long_name():
    """A chip says where a server stands, at the right end of its row. The list gives a row a
    cell either side, and a name that would reach the chip ends in an ellipsis. A server with
    nothing left to do has no chip. 'PEQ [TAKP]' is a real server's name, and markup would read
    its end as a style tag."""
    def line(label, state, width, todo=0):
        return tui_servers.row_prompt(tui_servers.ServerRow("x", label, state, todo=todo), width).plain

    assert line("Project Lazarus", "active", 42) == "\u25cf Project Lazarus" + " " * 14 + " playing "
    assert line("The Grind", "ready", 42, todo=2).endswith("  2 to do ")
    assert line("The Grind", "ready", 42) == "\u25cb The Grind"
    assert line("A Very Long Server Name Indeed", "active", 30) == "\u25cf A Very Long Ser\u2026  playing "
    assert line("PEQ [TAKP]", "ready", 42) == "\u25cb PEQ [TAKP]"
    assert line("PEQ [TAKP]", "available", 42) == "\uff0b PEQ [TAKP]"


def test_a_server_counts_what_is_left_to_do(tmp_path):
    """Its folder, its patcher and 4GB memory: each is done, left to do, or neither. The count
    of what's left is the chip in the list and the sentence on the panel."""
    def server_checks(context, playing=False):
        return tui_servers.server_checks(context, tui.laa.status(context.eqpath), playing=playing)

    folder = _laa_folder(tmp_path)
    checks = server_checks(_context(tmp_path, eqpath=str(folder)))
    assert checks == (True, False, False) and checks.count(False) == 2

    (folder / "LazarusPatcherCLI.exe").write_bytes(b"MZ")
    (folder / "eqgame.exe").write_bytes(_pe_bytes(laa_on=True))
    assert server_checks(_context(tmp_path, eqpath=str(folder))) == (True, True, True)

    # No patcher to get, and no game to flag: neither is something to do. A folder with no
    # game in it is, though, and so is one that has gone.
    plain = tmp_path / "not-eq"
    plain.mkdir()
    bare = tui.servers.ServerContext(label=config.BARE_SERVER_LABEL, eqpath=str(plain))
    assert server_checks(bare) == (False, None, None)
    gone = tui.servers.ServerContext(label=config.BARE_SERVER_LABEL, eqpath=str(tmp_path / "gone"))
    assert server_checks(gone) == (False, None, None)

    # A setup with no folder isn't in use, so it has nothing to do until it's the one you're on.
    unused = tui.servers.ServerContext(config.BARE_SERVER_LABEL, "")
    assert server_checks(unused) == (None, None, None)
    assert server_checks(unused, playing=True) == (False, None, None)
    row = tui_servers.ServerRow(tui.BARE_SETUP_ID, config.BARE_SERVER_LABEL, "ready")
    about = tui_servers.panel_about(row, server_checks(unused), False)
    assert about == "It needs an EverQuest folder."


# --- the startup count, the theme key, Fetch's layouts and a path's end -------------

BLOCKED, SKIPPED, DOWNLOAD = ("block", "needs_level_2"), ("skip", "already_current"), ("download", "not_installed")


@pytest.mark.parametrize("decisions, line", [
    ((BLOCKED,), tui.sync.NOTHING_TO_UPDATE),
    ((BLOCKED, SKIPPED), "Watched resources are up to date."),
])
def test_startup_says_when_nothing_is_installed(decisions, line):
    """Someone with no maps and nothing watched was told their watched resources are up to
    date. A skip means something of theirs is installed, so that line still fits."""
    assert tui._startup_update_summary(_plan_with(*decisions)) == (0, line)


@pytest.mark.parametrize("waiting, listed", [
    (3, ["2", "1", "3"]),
    (10, ["2", "1", *(str(n) for n in range(3, 11))]),
    (12, ["2", "1", *(str(n) for n in range(3, 11)), "and 2 more"]),
])
def test_startup_names_what_will_update_in_the_log(monkeypatch, waiting, listed):
    """Very Vanilla MQ first, then ten names at most."""
    monkeypatch.setattr(tui.utils, "get_current_vvmq_id", lambda: "2")
    count, summary = tui._startup_update_summary(_plan_with(*[DOWNLOAD] * waiting))
    assert count == waiting
    assert summary.splitlines() == [
        f"{waiting} resources will download if you press the big button:", *(f"  {name}" for name in listed)]


def test_the_theme_key_starts_from_the_current_theme():
    """It used to start from the top of the list, so on the default theme the first press
    did nothing."""
    for start, after in [("a", "b"), ("c", "a")]:
        app = SimpleNamespace(available_themes=dict.fromkeys("abc"), theme=start,
                              notify=lambda *a, **k: None)
        tui.Redfetch.action_cycle_theme(app)
        assert app.theme == after


def test_fetch_grows_at_the_sizes_it_was_drawn_for():
    """A tab's room is its window less eight columns and four rows. More joins the card under
    it from 64x40, and beside it from 94x25, where one column of shortcuts fits whole. From
    158x40 the log runs under them, and in a narrower window from 100x58. A window too low for
    the one column has the shortcuts beside the card in two from 118x17, and one too low for
    two has them in three from 142x13."""
    def layout(width, height):
        return tui_fetch.fetch_layout(Size(width - 8, height - 4))

    sizes = [(40, 10), (64, 18), (64, 39), (64, 40), (93, 40), (93, 25), (94, 24), (94, 25),
             (120, 30), (157, 45), (158, 39), (158, 40), (160, 45), (99, 58), (100, 57), (100, 58)]
    assert [layout(*size) for size in sizes] == [
        "card", "card", "card", "stack", "stack", "card", "card", "columns",
        "columns", "columns", "columns", "full", "full", "columns", "columns", "full"]
    low = [(117, 17), (118, 16), (118, 17), (200, 24), (200, 25), (141, 16), (142, 12), (142, 13),
           (200, 16), (200, 17)]
    assert [layout(*size) for size in low] == [
        "card", "card", "low", "low", "columns", "card", "card", "flat", "flat", "low"]


def test_a_long_path_shows_its_end():
    """Cut from the left, at a folder's name where that leaves any of it."""
    path_tail = tui_widgets.path_tail
    path = r"C:\Users\Public\Daybreak Game Company\Installed Games\EverQuest"
    assert path_tail(path, 80) == path
    assert path_tail(path, 29) == r"…\Installed Games\EverQuest"
    assert path_tail(path, 14) == r"…\EverQuest"
    assert path_tail(path, 8) == "…erQuest"
    assert path_tail("/home/redbot/Games/EverQuest", 20) == "…/Games/EverQuest"
    assert path_tail(path, 0) == "…"
