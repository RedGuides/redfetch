"""Routing tests for the split client/server dropdowns (tui.py).

These pin the row builders, the dropdown sync (visibility included), and the
app-level routing handlers with plain stand-in objects — no App is mounted.
test_tui_app.py runs the real app.
"""
import asyncio
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.text import Text
from textual.content import Content
from textual.reactive import Reactive

from redfetch import config
from redfetch import tui
from redfetch import tui_servers
from redfetch import tui_settings
from redfetch import tui_shortcuts
from redfetch import tui_widgets

from conftest import FakeInput, _eq_folder
from test_laa import _eq, _pe_bytes


# --- fixtures ----------------------------------------------------------------

class FakeApp(SimpleNamespace):
    """Use the app's real busy checks without mounting Textual."""

    is_updating = interface_running = provision_running = False
    patcher_install_running = laa_enable_running = False
    server_files_eqpath = ""
    updates_busy = tui.Redfetch.updates_busy
    settings_busy = tui.Redfetch.settings_busy
    server_files_busy = tui.Redfetch.server_files_busy


@pytest.fixture
def fake_app():
    """A stand-in for the Redfetch app with recorded routing calls."""
    calls = []
    app = SimpleNamespace(
        current_env="EMU",
        active_server=None,
        switch_active_server=lambda slug: calls.append(("switch_server", slug)),
        switch_to_bare_setup=lambda env: calls.append(("bare", env)),
        load_env_state=lambda: calls.append(("refresh",)),
    )
    return app, calls


class FakeSelect:
    def __init__(self):
        self.unused = False
        self.server_rows: list = []
        self.value = None

    def set_class(self, add, name):
        assert name == "-unused"  # the class the stylesheet hides it by
        self.unused = add

    def replace_options(self, options):
        self.server_rows = options


def _fake_tab(app, select):
    return SimpleNamespace(
        app=app,
        query_one=lambda selector, _type=None: select,
        prevent=lambda *events: nullcontext(),
    )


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


# --- client select routing ---------------------------------------------------

def test_client_row_switches_client_only(fake_app):
    app, calls = fake_app
    tui.Redfetch.handle_client_selected(app, "TEST")
    assert app.current_env == "TEST"
    assert calls == []  # never a server switch — the un-amended contract


# --- server select routing ---------------------------------------------------

def test_bare_row_leaves_the_named_server(fake_app, monkeypatch):
    app, calls = fake_app
    state = {"active": "lazarus"}
    monkeypatch.setattr(tui.servers, "get_active_server", lambda env: state["active"])
    monkeypatch.setattr(tui.servers, "is_server_configured", lambda slug, env: True)

    def bare(env):
        state["active"] = None
        calls.append(("bare", env))

    app.switch_to_bare_setup = bare
    tui.Redfetch.handle_server_selected(app, tui.BARE_SETUP_ID)
    assert calls == [("bare", "EMU")]


def test_bare_row_mount_redelivery_is_noop(fake_app, monkeypatch):
    app, calls = fake_app
    monkeypatch.setattr(tui.servers, "get_active_server", lambda env: None)
    tui.Redfetch.handle_server_selected(app, tui.BARE_SETUP_ID)
    assert calls == []


# --- "Get patcher" button gate -------------------------------------------------

class FakeButton:
    def __init__(self):
        self.disabled = False
        self.display = True
        self._label = Content("")
        self._tooltip = Content("")

    # Mirrors Button.validate_label, so assigning a str really does parse markup
    # here too — otherwise the label tests would pass on a sink that can't lose text.
    @property
    def label(self) -> Content:
        return self._label

    @label.setter
    def label(self, value) -> None:
        self._label = Content.from_text(value)

    # Mirrors the Tooltip Static: a str parses markup, a Content passes through.
    @property
    def tooltip(self) -> Content:
        return self._tooltip

    @tooltip.setter
    def tooltip(self, value) -> None:
        self._tooltip = Content.from_markup(value) if isinstance(value, str) else value


def _patcher_button(*, context, running=False, enabling=False, elsewhere=False):
    """Drive ServersTab._refresh_patcher_button with stand-ins; real patcher gates."""
    button = FakeButton()
    tab = SimpleNamespace(
        app=FakeApp(patcher_install_running=running, laa_enable_running=enabling,
                    server_files_eqpath="D:/another" if elsewhere else context.eqpath),
        query_one=lambda selector, _type=None: button,
    )
    tui_servers.ServersTab._refresh_patcher_button(tab, context)
    return button


def _context(tmp_path, **kwargs):
    fields = dict(
        label="Project Lazarus", eqpath=str(tmp_path),
        patcher_url="https://laz.example.test/p.zip", patcher_exe="LazarusPatcherCLI.exe",
    )
    return tui.servers.ServerContext(**{**fields, **kwargs})


def test_patcher_button_enabled_for_the_active_server(tmp_path):
    button = _patcher_button(context=_context(tmp_path))
    assert button.disabled is False
    assert "Download the Project Lazarus patcher" in button.tooltip.plain


def test_patcher_button_disabled_once_installed(tmp_path):
    (tmp_path / "LazarusPatcherCLI.exe").write_bytes(b"MZ")
    button = _patcher_button(context=_context(tmp_path))
    assert button.disabled is True
    assert "already" in button.tooltip.plain


def test_patcher_button_disabled_on_the_bare_setup(tmp_path):
    """No entry behind it, so no patcher_url — the data hides the action, not a branch."""
    bare = _context(tmp_path, label=config.BARE_SERVER_LABEL,
                    patcher_url="", patcher_exe="")
    button = _patcher_button(context=bare)
    assert button.disabled is True
    assert "no patcher" in button.tooltip.plain


def test_patcher_button_disabled_while_downloading(tmp_path):
    button = _patcher_button(context=_context(tmp_path), running=True)
    assert button.disabled is True
    assert "Downloading" in button.tooltip.plain


def test_another_servers_download_is_no_news_here(tmp_path):
    """The panel follows the highlight, so it can be on a server the download isn't for.
    Get still waits, since only one server's files change at a time."""
    button = _patcher_button(context=_context(tmp_path), running=True, elsewhere=True)
    assert button.disabled is True
    assert "Downloading" not in button.tooltip.plain


def test_patcher_button_keeps_free_text_labels_literal(tmp_path):
    """Tooltips are a markup sink, and escape() misses any tag that isn't [a-z#/@]-initial.

    'PEQ [TAKP]' is a real emu server's name: escape() leaves it untouched and the
    tooltip then renders 'PEQ ' — silent text loss, no exception.
    """
    button = _patcher_button(context=_context(tmp_path, label="PEQ [TAKP]"))
    assert button.disabled is False
    assert button.tooltip.plain == (
        "Download the PEQ [TAKP] patcher into its EverQuest folder."
    )


def test_patcher_button_names_the_missing_exe(tmp_path):
    """A hand-edited URL-only entry names what's missing instead of playing dead."""
    half = _context(tmp_path, patcher_exe="")
    button = _patcher_button(context=half)
    assert button.disabled is True
    assert "patcher_exe" in button.tooltip.plain


def test_patcher_button_explains_a_patcher_with_no_link(tmp_path):
    """An exe-only entry (a patcher from a friend) has nothing to fetch: say where to put it."""
    own = _context(tmp_path, patcher_url="")
    button = _patcher_button(context=own)
    assert button.disabled is True
    assert "LazarusPatcherCLI.exe" in button.tooltip.plain
    assert "download link" in button.tooltip.plain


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


# --- ServerSetup: a custom server's patcher pair, and the folder it's given ---

def _custom_setup(monkeypatch, *, url="", exe=""):
    """A ServerSetup stand-in for a custom server named My Server, with real patcher gates.
    Returns it with what it handed over, what it refused, and the pickers it opened."""
    monkeypatch.setattr(tui.servers, "validate_server_slug",
                        lambda slug, must_be_new=False: slug)
    posted, refused, pushed = [], [], []
    widgets = {
        "#setup_slug_row": SimpleNamespace(value="myserver"),
        "#setup_patcher_url": FakeInput(url),
        "#setup_patcher_exe": FakeInput(exe),
        "#setup_patcher_exe_row": "the patcher file row",
    }
    setup = SimpleNamespace(
        app=SimpleNamespace(push_screen=lambda screen, callback=None: pushed.append((screen, callback))),
        slug=tui_servers.CUSTOM_SERVER_ID, custom=True, label="My Server",
        query_one=lambda selector, _type=None: widgets[selector],
        post_message=posted.append,
        _refuse=lambda message="", row=None: refused.append((message, row)) if message else None,
        _server=tui.servers.ServerContext(label="Custom server…", eqpath=""),
        Ready=tui_servers.ServerSetup.Ready, BROWSE=tui_servers.ServerSetup.BROWSE,
    )
    setup._details = lambda: tui_servers.ServerSetup._details(setup)
    return setup, posted, refused, pushed


def _use_folder(monkeypatch, folder, **patcher_pair):
    """Press "Use a folder I have" for the custom server and answer its picker with folder."""
    setup, posted, refused, pushed = _custom_setup(monkeypatch, **patcher_pair)
    tui_servers.ServerSetup.handle_use_folder_pressed(setup, None)
    for picker, picked in pushed:
        assert isinstance(picker, tui_servers.FolderPicker)
        picked(folder)
    return posted, refused


def test_a_custom_setup_carries_the_patcher_pair(monkeypatch, tmp_path):
    posted, refused = _use_folder(
        monkeypatch, _eq_folder(tmp_path),
        url="https://myserver.example/patcher.zip", exe="MyPatcher.exe")
    assert refused == []
    assert posted[0].payload == {
        "mode": tui_servers.ServerSetup.BROWSE, "slug": "myserver", "label": "My Server",
        "eqpath": str(tmp_path / "EQ"),
        "patcher_url": "https://myserver.example/patcher.zip", "patcher_exe": "MyPatcher.exe"}
    assert posted[0].switch_after is False  # a custom server is added, and not switched to


def test_a_custom_setup_without_a_patcher_still_adds(monkeypatch, tmp_path):
    posted, refused = _use_folder(monkeypatch, _eq_folder(tmp_path))
    assert refused == []
    assert (posted[0].payload["patcher_url"], posted[0].payload["patcher_exe"]) == ("", "")


def test_a_patcher_link_needs_its_file_name(monkeypatch, tmp_path):
    """A URL alone has nothing to save the download as. It's refused under the box that's
    missing, before any folder is asked for."""
    setup, posted, refused, pushed = _custom_setup(
        monkeypatch, url="https://myserver.example/patcher.zip")
    tui_servers.ServerSetup.handle_use_folder_pressed(setup, None)
    assert not posted and not pushed
    assert "file name" in refused[0][0] and refused[0][1] == "the patcher file row"


def test_a_patcher_file_name_needs_no_link(monkeypatch, tmp_path):
    """A patcher the user already has: nothing to fetch, still something to run."""
    posted, refused = _use_folder(monkeypatch, _eq_folder(tmp_path), exe="MyPatcher.exe")
    assert refused == []
    assert (posted[0].payload["patcher_url"], posted[0].payload["patcher_exe"]) == ("", "MyPatcher.exe")


def test_a_hostile_patcher_file_name_is_refused(monkeypatch, tmp_path):
    """Same gate as bootstrap and run, but the refusal lands where the user typed it."""
    setup, posted, refused, _pushed = _custom_setup(
        monkeypatch, url="https://myserver.example/patcher.zip", exe="..\\evil.exe")
    assert tui_servers.ServerSetup._details(setup) is None
    assert not posted
    assert "bare" in refused[0][0]  # validate_patcher_pair's own message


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
        "patcher", "Emu Patcher 🩹", "", lambda: str(folder), tooltip=tooltip,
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
        [_patcher_runnable(tmp_path, "PEQ [TAKP] Patcher.exe", "Run the emu server's own patcher.")],
    )
    button = buttons["#run_patcher"]
    assert button.display is True and button.disabled is False
    assert button.tooltip.plain == "PEQ [TAKP] Patcher.exe - Run the emu server's own patcher."
    assert button.hint.plain == "Run the emu server's own patcher."  # the row already names it


def test_shortcuts_tab_keeps_static_entries_visible_when_missing(monkeypatch, tmp_path):
    static = tui.shortcuts.Runnable("eqbcs", "EQBCS 💬", "EQBCS.exe", lambda: str(tmp_path))
    buttons = _shortcuts_recompute(monkeypatch, [static])
    assert buttons["#run_eqbcs"].display is True     # never hidden...
    assert buttons["#run_eqbcs"].disabled is True    # ...just dead until it's installed


def test_shortcuts_tab_reconditions_on_a_server_switch():
    """Two servers can share an EQ folder, so eq_path alone misses the switch."""
    watched = []
    tab = SimpleNamespace(
        app=SimpleNamespace(),
        watch=lambda obj, attr, callback, init=True: watched.append(attr),
        _recompute=lambda: None,
    )
    tui_shortcuts.ShortcutRows.on_mount(tab)
    assert "active_server" in watched
    assert "patcher_install_running" in watched  # the new exe arrives without a path change


def test_servers_tab_watches_the_flags_its_buttons_show():
    """Nothing else repaints them when a download, a 4GB change or the cancel window ends."""
    watched = []
    tab = SimpleNamespace(
        app=SimpleNamespace(),
        watch=lambda obj, attr, callback, init=True: watched.append(attr),
        _recompute=lambda: None, _refresh_panel=lambda: None,
    )
    tui_servers.ServersTab.on_mount(tab)
    flags = {"patcher_install_running", "laa_enable_running", "provision_cancellable"}
    assert flags <= set(watched)
    # Textual accepts a watch on a plain attribute, but it never fires.
    assert all(isinstance(getattr(tui.Redfetch, flag), Reactive) for flag in flags)


def test_bare_row_with_stale_active_server_is_display_only(fake_app, monkeypatch):
    """A stale ACTIVE_SERVER derives to the bare row at mount; the mount-time
    Changed must not 'heal' settings.local.toml by switching unasked."""
    app, calls = fake_app
    monkeypatch.setattr(tui.servers, "get_active_server", lambda env: "ghost")
    monkeypatch.setattr(tui.servers, "is_server_configured", lambda slug, env: False)
    tui.Redfetch.handle_server_selected(app, tui.BARE_SETUP_ID)
    assert calls == []


def test_blocked_bare_switch_restores_dropdowns(fake_app, monkeypatch):
    app, calls = fake_app
    monkeypatch.setattr(tui.servers, "get_active_server", lambda env: "lazarus")
    monkeypatch.setattr(tui.servers, "is_server_configured", lambda slug, env: True)
    tui.Redfetch.handle_server_selected(app, tui.BARE_SETUP_ID)
    assert calls == [("bare", "EMU"), ("refresh",)]


def test_slug_row_switches_server(fake_app):
    app, calls = fake_app

    def switch(slug):
        app.active_server = slug
        calls.append(("switch_server", slug))

    app.switch_active_server = switch
    tui.Redfetch.handle_server_selected(app, "lazarus")
    assert calls == [("switch_server", "lazarus")]


def test_blocked_server_switch_restores_dropdowns(fake_app):
    app, calls = fake_app  # the stub switch never sets active_server
    tui.Redfetch.handle_server_selected(app, "lazarus")
    assert calls == [("switch_server", "lazarus"), ("refresh",)]


# --- dropdown sync -----------------------------------------------------------

def test_server_select_hidden_on_single_server_client(fake_app):
    app, _ = fake_app
    app.current_env = "LIVE"
    select = FakeSelect()
    tui_widgets.sync_server_select(_fake_tab(app, select), "server_select")
    assert select.unused is True


def test_server_select_shown_and_synced_on_emu(fake_app, monkeypatch):
    app, _ = fake_app
    app.active_server = "lazarus"
    monkeypatch.setattr(
        tui_widgets, "configured_servers", lambda env: [("lazarus", "Project Lazarus")]
    )
    select = FakeSelect()
    tui_widgets.sync_server_select(_fake_tab(app, select), "server_select")
    assert select.unused is False
    assert [(str(prompt), value) for prompt, value in select.server_rows] == [
        (config.BARE_SERVER_LABEL, tui.BARE_SETUP_ID),
        ("Project Lazarus", "lazarus"),
    ]
    assert select.value == "lazarus"


def test_stale_active_server_falls_back_to_bare(fake_app, monkeypatch):
    """A hand-edited ACTIVE_SERVER naming an unconfigured slug can't crash the Select."""
    app, _ = fake_app
    app.active_server = "ghost"
    monkeypatch.setattr(tui_widgets, "configured_servers", lambda env: [])
    select = FakeSelect()
    tui_widgets.sync_server_select(_fake_tab(app, select), "server_select")
    assert select.value == tui.BARE_SETUP_ID


# --- the eqhost.txt shortcut on the Servers tab ------------------------------

LAZ = "login.eqemulator.net:5999"


def _run_patcher_button(monkeypatch, *, context, **flags):
    """Drive ServersTab._refresh_run_patcher_button against the real shortcuts registry."""
    button = FakeButton()
    tab = SimpleNamespace(
        app=FakeApp(**flags),
        query_one=lambda selector, _type=None: button,
    )
    monkeypatch.setattr(config, "settings", SimpleNamespace(
        ENV="EMU", from_env=lambda env: {"EQPATH": context.eqpath},
    ))
    monkeypatch.setattr(tui.servers, "active_server_context", lambda env: context)
    tui_servers.ServersTab._refresh_run_patcher_button(tab)
    return button


def test_run_patcher_button_names_the_exe_in_its_tooltip(monkeypatch, tmp_path):
    """The label is fixed, so only the hover text says what this launches.

    A custom server's exe name is user-authored, and [brackets] are legal in a
    Windows file name. The tag has to be uppercase-initial to be worth testing:
    escape() already covers [x86], so only [TAKP] tells Content from escape().
    """
    (tmp_path / "PEQ [TAKP] Patcher.exe").write_bytes(b"MZ")
    context = _context(tmp_path, patcher_exe="PEQ [TAKP] Patcher.exe")
    button = _run_patcher_button(monkeypatch, context=context)

    assert button.disabled is False
    assert button.tooltip.plain == "PEQ [TAKP] Patcher.exe - Run the emu server's own patcher."


@pytest.mark.parametrize(
    "flag", ["patcher_install_running", "laa_enable_running", "provision_running"])
def test_run_patcher_button_waits_while_server_files_change(monkeypatch, tmp_path, flag):
    """run_target has no busy check of its own."""
    (tmp_path / "Patcher.exe").write_bytes(b"MZ")
    context = _context(tmp_path, patcher_exe="Patcher.exe")
    assert _run_patcher_button(monkeypatch, context=context, **{flag: True}).disabled is True


def _eqhost_button(monkeypatch, *, eq_dir=None, provisioning=False):
    """Drive ServersTab._refresh_eqhost_button against the real shortcuts registry."""
    button = FakeButton()
    tab = SimpleNamespace(
        app=SimpleNamespace(provision_running=provisioning),
        query_one=lambda selector, _type=None: button,
    )
    # The registry captured _eq_dir at import, so the folder has to arrive through config.
    monkeypatch.setattr(tui_servers.shortcuts.config, "active_settings",
                        lambda: {"EQPATH": eq_dir or ""})
    tui_servers.ServersTab._refresh_eqhost_button(tab)
    return button


def _with_eqhost(tmp_path, host=LAZ):
    folder = _eq_folder(tmp_path)
    (folder / "eqhost.txt").write_text(
        f"[LoginServer]\nHost={host}\n", encoding="utf-8")
    return folder


def test_eqhost_button_names_the_login_server_in_use(monkeypatch, tmp_path):
    button = _eqhost_button(monkeypatch, eq_dir=str(_with_eqhost(tmp_path)))
    assert button.disabled is False
    assert LAZ in button.tooltip.plain


def test_eqhost_button_is_dead_without_a_file_to_open(monkeypatch, tmp_path):
    button = _eqhost_button(monkeypatch, eq_dir=str(_eq_folder(tmp_path)))
    assert button.disabled is True
    assert "No eqhost.txt" in button.tooltip.plain


def test_eqhost_button_waits_for_a_folder(monkeypatch, tmp_path):
    button = _eqhost_button(monkeypatch, eq_dir=None)
    assert button.disabled is True


def test_eqhost_button_waits_out_a_provision(monkeypatch, tmp_path):
    button = _eqhost_button(
        monkeypatch, eq_dir=str(_with_eqhost(tmp_path)), provisioning=True)
    assert button.disabled is True


def test_eqhost_button_keeps_free_text_literal(monkeypatch, tmp_path):
    """A hand-edited Host line reaches the tooltip verbatim, brackets and all."""
    button = _eqhost_button(
        monkeypatch, eq_dir=str(_with_eqhost(tmp_path, host="[TAKP]:5999")))
    assert "[TAKP]:5999" in button.tooltip.plain


def test_pressing_the_eqhost_button_opens_the_shortcut():
    """The Servers tab hands the app the same entry the Shortcuts tab does."""
    opened = []
    tab = SimpleNamespace(app=SimpleNamespace(open_target=opened.append))
    tui_servers.ServersTab.handle_eqhost_pressed(tab, None)
    assert opened == [tui_servers.shortcuts.find_openable("eqhost")]


def _write_app(**flags):
    notices = []
    fields = dict(
        current_env="EMU",
        notify=lambda msg, **kw: notices.append((str(msg), kw)),
    )
    return FakeApp(**{**fields, **flags}), notices


# --- the 4GB button ---


def _laa_folder(tmp_path, *, laa_on=False):
    return _eq(tmp_path, body=_pe_bytes(laa_on=laa_on))


def _laa_button(*, context, running=False, enabling=False):
    """Drive ServersTab._refresh_laa_button with stand-ins; the real laa gates."""
    button = FakeButton()
    tab = SimpleNamespace(
        app=FakeApp(patcher_install_running=running, laa_enable_running=enabling,
                    server_files_eqpath=context.eqpath),
        query_one=lambda selector, _type=None: button,
    )
    tui_servers.ServersTab._refresh_laa_button(tab, context)
    return button


def test_laa_button_waits_for_a_folder(tmp_path):
    button = _laa_button(context=_context(tmp_path, eqpath=""))
    assert button.disabled is True
    assert "folder first" in button.tooltip.plain
    assert "Settings tab" not in button.tooltip.plain


def test_laa_button_names_a_folder_that_isnt_everquest(tmp_path):
    plain = tmp_path / "not-eq"
    plain.mkdir()
    button = _laa_button(context=_context(tmp_path, eqpath=str(plain)))
    assert button.disabled is True
    assert "eqgame.exe" in button.tooltip.plain


def test_laa_button_blocks_on_an_exe_that_isnt_a_program(tmp_path):
    button = _laa_button(context=_context(tmp_path, eqpath=str(_eq_folder(tmp_path))))
    assert button.disabled is True
    assert "Windows program" in button.tooltip.plain


def test_laa_button_settles_when_the_flag_is_already_on(tmp_path):
    folder = _laa_folder(tmp_path, laa_on=True)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)))
    assert button.disabled is True
    assert "already use 4GB" in button.tooltip.plain


def test_laa_button_offers_the_change(tmp_path):
    folder = _laa_folder(tmp_path)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)))
    assert button.disabled is False
    assert "4GB" in button.tooltip.plain and "eqgame.exe.bak" in button.tooltip.plain


def test_laa_button_works_for_the_bare_setup(tmp_path):
    folder = _laa_folder(tmp_path)
    context = tui.servers.ServerContext(label="Any emu server", eqpath=str(folder))
    button = _laa_button(context=context)
    assert button.disabled is False


def test_laa_button_waits_out_a_patcher_download(tmp_path):
    """The patcher payload can carry a fresh eqgame.exe."""
    folder = _laa_folder(tmp_path)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)), running=True)
    assert button.disabled is True
    assert "patcher download" in button.tooltip.plain


def test_laa_button_waits_out_its_own_run(tmp_path):
    folder = _laa_folder(tmp_path)
    button = _laa_button(context=_context(tmp_path, eqpath=str(folder)), enabling=True)
    assert button.disabled is True
    assert "Setting the 4GB flag" in button.tooltip.plain


def test_laa_button_keeps_free_text_literal(tmp_path):
    folder = _laa_folder(tmp_path)
    button = _laa_button(
        context=_context(tmp_path, eqpath=str(folder), label="PEQ [TAKP]"))
    assert "PEQ [TAKP]" in button.tooltip.plain


def _laa_app(**flags):
    runs = []
    laa_fields = dict(
        _enable_laa_worker=lambda ctx: runs.append(ctx.label),
    )
    app, notices = _write_app(**{**laa_fields, **flags})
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
    assert "4GB memory" in button.tooltip.plain


def test_laa_worker_resets_the_latch(monkeypatch, tmp_path):
    """The finally must clear the latch, or one click disables the buttons for good."""
    app = SimpleNamespace(
        laa_enable_running=True,
        notify=lambda *a, **k: None,
    )
    monkeypatch.setattr(tui.laa, "enable", lambda path: None)

    body = tui.Redfetch._enable_laa_worker.__wrapped__
    asyncio.run(body(app, _context(tmp_path)))

    assert app.laa_enable_running is False


def test_laa_worker_reports_failure_and_still_resets(monkeypatch, tmp_path):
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
    asyncio.run(body(app, _context(tmp_path)))

    assert app.laa_enable_running is False
    message, kwargs = notices[0]
    assert "EQ [TAKP]" in message
    assert kwargs == {"severity": "error", "markup": False}


# --- the Servers tab's folder box, and the eqgame.exe gate on add (P7) ---------


def test_a_picked_folder_that_isnt_everquest_is_refused(monkeypatch, tmp_path):
    """Nothing else catches it: the entry saves, then maps, the patcher bootstrap and
    every shortcut quietly resolve against a folder with no game in it."""
    plain = tmp_path / "not-eq"
    plain.mkdir()
    posted, refused = _use_folder(monkeypatch, plain)
    assert not posted
    assert refused == [(f"No eqgame.exe in {plain}, so it isn't an EverQuest folder.", None)]


def test_a_cancelled_folder_picker_changes_nothing(monkeypatch):
    posted, refused = _use_folder(monkeypatch, None)
    assert not posted and not refused


def _set_up(monkeypatch, payload, *, switch_after=True):
    """Drive ServersTab.handle_setup_ready with what a ServerSetup hands over."""
    added, switched, notices, highlighted = [], [], [], []
    provisioned = []
    monkeypatch.setattr(tui.servers, "server_label", lambda slug, env: "Project Lazarus")
    monkeypatch.setattr(tui.servers, "add_server",
                        lambda slug, **kwargs: added.append((slug, kwargs)))
    tab = SimpleNamespace(
        app=SimpleNamespace(
            current_env="EMU",
            notify=lambda msg, **kw: notices.append((str(msg), kw)),
            load_env_state=lambda: None,
            switch_active_server=lambda slug: switched.append(slug),
            provision_server=lambda payload, switch_after=False: provisioned.append(
                (payload, switch_after)),
        ),
        _busy=lambda: False,
        _highlight=highlighted.append,
        _adding=True,
    )
    tui_servers.ServersTab.handle_setup_ready(
        tab, tui_servers.ServerSetup.Ready(payload, switch_after=switch_after))
    return SimpleNamespace(added=added, switched=switched, notices=notices,
                           provisioned=provisioned, highlighted=highlighted, tab=tab)


def _browse_payload(folder):
    return {"mode": tui_servers.ServerSetup.BROWSE, "eqpath": str(folder),
            "slug": "lazarus", "label": "", "patcher_url": "", "patcher_exe": ""}


def test_a_set_up_adds_the_folder_that_was_picked(monkeypatch, tmp_path):
    """A row of the list is set up, then switched to."""
    folder = _eq_folder(tmp_path)
    result = _set_up(monkeypatch, _browse_payload(folder))
    assert result.added == [("lazarus", {"env": "EMU", "eqpath": str(folder),
                                        "label": "", "patcher_url": "", "patcher_exe": ""})]
    assert result.switched == ["lazarus"] and not result.highlighted
    assert result.tab._adding is False  # it's one of yours now, so the small list shows yours


def test_a_custom_server_is_added_without_switching(monkeypatch, tmp_path):
    """The highlight goes to its new row instead, whose panel has the switch."""
    payload = _browse_payload(tmp_path)
    payload.update(slug="custom", label="Custom", patcher_exe="custom.exe")
    result = _set_up(monkeypatch, payload, switch_after=False)
    assert result.added == [("custom", {"env": "EMU", "eqpath": str(tmp_path),
                                       "label": "Custom", "patcher_url": "",
                                       "patcher_exe": "custom.exe"})]
    assert not result.switched and result.highlighted == ["custom"]


def test_a_set_up_routes_a_provision_to_the_worker(monkeypatch, tmp_path):
    """Provision mode registers at the end of its own chain, never here."""
    payload = {"mode": "provision", "slug": "lazarus",
               "source": "D:/rof2.zip", "destination": str(tmp_path / "new")}
    result = _set_up(monkeypatch, payload)
    assert result.added == [] and result.switched == []
    # switch_after rides through, so the row it was made from still becomes active.
    assert result.provisioned == [(payload, True)]


def test_a_custom_server_provisions_without_switching(monkeypatch, tmp_path):
    payload = {"mode": "provision", "slug": "custom",
               "source": "D:/rof2.zip", "destination": str(tmp_path / "new")}
    assert _set_up(monkeypatch, payload, switch_after=False).provisioned == [(payload, False)]


def _folder_input_app(monkeypatch, updates, notices):
    """A Redfetch stand-in for handle_input_update."""
    monkeypatch.setattr(tui.config, "update_setting",
                        lambda keys, value, env=None: updates.append((keys, value, env)))
    return SimpleNamespace(
        current_env="EMU", eq_path="",
        notify=lambda msg, **kw: notices.append(str(msg)),
        _notify_next_sync=lambda: None,
        _offer_maps=lambda: None,
    )


def test_servers_tab_change_saves_through_the_settings_branch(monkeypatch, tmp_path):
    """The tab has no box to type a path in any more. Its Change opens the picker at the folder
    in use and hands the pick to the Settings tab's own branch, so the write and the eqgame.exe
    gate come free."""
    folder = _eq_folder(tmp_path)
    updates, notices, pushed = [], [], []
    app = _folder_input_app(monkeypatch, updates, notices)
    app.eq_path = str(tmp_path)
    app.push_screen = lambda screen, callback=None: pushed.append((screen, callback))
    app.update_selected_directory = lambda path, input_id: tui.Redfetch.handle_input_update(
        app, input_id, str(path))

    tui_servers.ServersTab.handle_change_folder_pressed(SimpleNamespace(app=app), None)
    picker, picked = pushed[0]
    assert isinstance(picker, tui_servers.FolderPicker)
    picked(folder)

    assert updates == [(["EQPATH"], str(folder), "EMU")]
    assert app.eq_path == str(folder)


def test_the_folder_branch_refuses_a_folder_without_eqgame(monkeypatch, tmp_path):
    plain = tmp_path / "not-eq"
    plain.mkdir()
    updates, notices = [], []
    app = _folder_input_app(monkeypatch, updates, notices)

    tui.Redfetch.handle_input_update(app, "eq_path_input", str(plain))

    assert updates == [] and app.eq_path == ""
    assert "eqgame.exe" in notices[0]


def _servers_tab(*, provisioning=False, cancellable=False):
    """A ServersTab stand-in carrying the widgets _recompute reaches for."""
    widgets = {
        "#dx9_notice": SimpleNamespace(display=False),
        "#provision_cancel": FakeButton(),
    }
    tab = SimpleNamespace(
        app=SimpleNamespace(is_updating=False, interface_running=False,
                            current_env="EMU",
                            provision_running=provisioning,
                            provision_cancellable=cancellable),
        query_one=lambda selector, _type=None: widgets[selector],
        _rebuild_list=lambda: None,
        _refresh_panel=lambda: None,
        disabled=False,
    )
    return tab, widgets


def test_provisioning_never_disables_the_whole_tab(monkeypatch):
    """The tab-wide disable would grey out the provision's own Cancel button."""
    monkeypatch.setattr(tui.servers, "is_multi_server", lambda env: True)
    monkeypatch.setattr(tui.utils, "dx9_missing", lambda: False)

    tab, _widgets = _servers_tab(provisioning=True, cancellable=True)
    tui_servers.ServersTab._recompute(tab)

    assert tab.disabled is False


def test_cancel_greys_once_the_folder_has_landed(monkeypatch):
    """Past the move the chain registers regardless, so there's nothing left to stop."""
    monkeypatch.setattr(tui.servers, "is_multi_server", lambda env: True)
    monkeypatch.setattr(tui.utils, "dx9_missing", lambda: False)

    tab, widgets = _servers_tab(provisioning=True, cancellable=False)
    tui_servers.ServersTab._recompute(tab)

    assert widgets["#provision_cancel"].disabled is True


# --- the server list: its rows, and which one it opens on ---


def _rebuild(monkeypatch, *, active, aporia="Aporia", setting_up="", opened_on="", stacked=False,
             adding=False, label=""):
    """Drive ServersTab._rebuild_list, and return the rows it lists, the one it opens on and
    whether the highlight may stay where it is."""
    listed = {
        "aporia": {"label": aporia, "eqpath": "D:/EQ-Ap", "opt_in": True},
        "lazarus": {"label": "Project Lazarus", "eqpath": "D:/EQ-Laz", "opt_in": True},
        "newcomer": {"label": "Newcomer"},
    }
    monkeypatch.setattr(tui.servers, "list_servers", lambda env: listed)
    monkeypatch.setattr(tui.servers, "get_active_server", lambda env: active)
    monkeypatch.setattr(tui.servers, "is_known_server", lambda slug, env: True)
    monkeypatch.setattr(tui.servers, "generic_eqpath", lambda env: "D:/EQ")
    shown = []
    server_list = SimpleNamespace(
        show=lambda yours, addable, opening, stay: shown.append((yours + addable, opening, stay)))
    tab = SimpleNamespace(
        app=SimpleNamespace(current_env="EMU", eq_path="D:/EQ-Laz",
                            provision_running=bool(setting_up), provision_slug=setting_up,
                            provision_label=label),
        query_one=lambda selector, _type=None: server_list,
        has_class=lambda name: stacked,
        prevent=lambda *messages: nullcontext(),
        _playing=opened_on, _adding=adding,
    )
    tui_servers.ServersTab._rebuild_list(tab)
    return shown[0]


def test_first_build_highlights_the_active_server(monkeypatch):
    """Nothing to preserve yet, so the list opens on the server you're on, not row 0."""
    _rows, opening, stay = _rebuild(monkeypatch, active="lazarus")

    assert (opening, stay) == ("lazarus", False)


def test_first_build_lands_on_the_bare_setup_when_nothing_is_active(monkeypatch):
    rows, opening, _stay = _rebuild(monkeypatch, active=None)

    assert opening == tui.BARE_SETUP_ID
    assert rows[0] == tui_servers.ServerRow(tui.BARE_SETUP_ID, config.BARE_SERVER_LABEL, "active", "D:/EQ-Laz")


def test_the_highlight_stays_until_the_server_changes(monkeypatch):
    """The panel is about the highlighted row, so a refresh mid-browse leaves it alone. A switch
    made anywhere, the header's dropdown included, takes it to the server you're now on."""
    assert _rebuild(monkeypatch, active="lazarus", opened_on="lazarus")[1:] == ("lazarus", True)
    assert _rebuild(monkeypatch, active="lazarus", opened_on="aporia")[1:] == ("lazarus", False)


def test_the_list_names_the_server_being_set_up(monkeypatch):
    """As drawn. The highlight goes there too, so the row is in view however long the list is."""
    rows, opening, stay = _rebuild(
        monkeypatch, active="lazarus", setting_up="newcomer", opened_on="lazarus")

    assert (opening, stay) == ("newcomer", False)  # the highlight moves there, wherever it was
    assert {row.slug: row.state for row in rows} == {
        tui.BARE_SETUP_ID: "ready", "aporia": "ready", "lazarus": "active", "newcomer": "setup",
        tui_servers.CUSTOM_SERVER_ID: "custom"}
    line = tui_servers.row_prompt(rows[3], 60).plain
    assert line.startswith("\u25cb Newcomer ") and line.endswith(" setting up ")


def test_a_custom_server_being_set_up_is_listed_before_it_has_an_entry(monkeypatch):
    """Its entry is written when the setup ends. Until then the list has it under the name it
    was given, so the highlight is on it and stays there once it's one of yours."""
    rows, opening, stay = _rebuild(
        monkeypatch, active="lazarus", setting_up="thegrind", label="The Grind", opened_on="lazarus")

    assert (opening, stay) == ("thegrind", False)
    assert tui_servers.ServerRow("thegrind", "The Grind", "setup") in rows


def test_the_servers_to_add_come_after_yours(monkeypatch):
    """Two groups: the ones you've set up, the bare setup first, then the ones redfetch knows
    and you haven't, then a custom one. Under the list's own column they fold away behind Add."""
    rows, _opening, _stay = _rebuild(monkeypatch, active="lazarus")
    assert [(row.slug, row.state) for row in rows] == [
        (tui.BARE_SETUP_ID, "ready"), ("aporia", "ready"), ("lazarus", "active"),
        ("newcomer", "available"), (tui_servers.CUSTOM_SERVER_ID, "custom")]

    rows, _opening, _stay = _rebuild(monkeypatch, active="lazarus", stacked=True)
    assert [row.slug for row in rows] == [tui.BARE_SETUP_ID, "aporia", "lazarus"]


def test_add_swaps_the_small_list_to_the_servers_to_add(monkeypatch):
    """Under its own column the list has no room for both groups, so Add shows the other one.
    A switch or a setup is among yours, so either swaps it back."""
    rows, _opening, _stay = _rebuild(
        monkeypatch, active="lazarus", opened_on="lazarus", stacked=True, adding=True)
    assert [row.slug for row in rows] == ["newcomer", tui_servers.CUSTOM_SERVER_ID]

    for change in ({"opened_on": "aporia"}, {"opened_on": "lazarus", "setting_up": "newcomer"}):
        rows, _opening, _stay = _rebuild(
            monkeypatch, active="lazarus", stacked=True, adding=True, **change)
        assert rows[0].slug == tui.BARE_SETUP_ID, change


def test_settings_recompute_waits_out_a_recompose():
    """Removing the active server queues a pass that can land mid-teardown, where a
    grid is still in the DOM but its own inputs are gone -- children prune first, and
    the screen's pump runs the queued pass while the tab awaits its recompose."""
    reached = []
    tab = SimpleNamespace(
        app=SimpleNamespace(active_server=None),
        query_one=lambda selector, _type=None: reached.append(selector),
        server_scoped=True,
        _rebuilding=True,
    )

    tui_settings.SettingsTab._recompute(tab)  # NoMatches on #vvmq_path_input before

    assert reached == []


def test_settings_recompute_latches_until_the_rebuild():
    """The recompose is queued, so the old layout is still mounted. A pass in between
    would look for a per-server box that isn't there yet."""
    reached, rebuilds = [], []
    tab = SimpleNamespace(
        app=SimpleNamespace(active_server="myserver"),
        query_one=lambda selector, _type=None: reached.append(selector),
        server_scoped=False,
        _rebuilding=False,
        refresh=lambda **kwargs: rebuilds.append(kwargs),
    )

    tui_settings.SettingsTab._recompute(tab)
    assert tab._rebuilding is True
    assert rebuilds == [{"recompose": True}]

    tui_settings.SettingsTab._recompute(tab)  # the explicit second pass

    assert reached == []


def test_recompose_recomputes_once_the_children_are_back(monkeypatch):
    """Awaited, so the recompute lands after the mount; call_after_refresh ran it
    during the teardown instead."""
    order = []
    tab = tui_settings.SettingsTab()

    async def recompose(self):
        order.append(("recompose", tab._rebuilding))

    monkeypatch.setattr(tui_settings.ScrollableContainer, "recompose", recompose)
    monkeypatch.setattr(tui_settings.SettingsTab, "children", (object(),))
    tab._recompute = lambda: order.append(("recompute", tab._rebuilding))
    tab._rebuilding = True  # _recompute set it when it queued the rebuild

    asyncio.run(tui_settings.SettingsTab.recompose(tab))

    assert order == [("recompose", True), ("recompute", False)]


def test_recompose_derives_nothing_when_the_mount_was_skipped():
    """A quit mid-rebuild leaves the tab pruned, and Widget.mount silently no-ops
    while it is -- so the children the recompute wants never arrive."""
    tab = tui_settings.SettingsTab()
    tab._recompute = lambda: pytest.fail("nothing to recompute")

    asyncio.run(tui_settings.SettingsTab.recompose(tab))

    assert tab._rebuilding is False


def test_picking_a_clean_source_asks_file_or_folder_first():
    """One button for both source kinds: the chooser modal picks the picker."""
    pushed = []
    picked = []
    app = SimpleNamespace(push_screen=lambda modal, callback=None: pushed.append((modal, callback)))

    tui_widgets.pick_clean_source(app, "", picked.append)
    chooser, chosen = pushed[0]
    assert isinstance(chooser, tui_widgets.SourceTypeScreen)

    chosen("file")
    chosen("folder")
    chosen(None)  # cancelled: no picker
    assert [type(modal) for modal, _ in pushed[1:]] == [tui_widgets.FileOpen, tui_widgets.FolderPicker]
    pushed[1][1](Path("rof2.zip"))
    pushed[2][1](None)
    assert picked == ["rof2.zip"]


def test_rows_keep_brackets_and_mark_the_active_server(monkeypatch):
    """'PEQ [TAKP]' is a real server's name, and markup would read the end as a style tag."""
    rows, _opening, _stay = _rebuild(monkeypatch, active="lazarus", aporia="PEQ [TAKP]")
    lines = {row.slug: tui_servers.row_prompt(row, 60).plain for row in rows}

    assert lines["lazarus"].startswith("\u25cf Project Lazarus ")
    assert lines["aporia"] == "\u25cb PEQ [TAKP]"
    assert lines[tui.BARE_SETUP_ID].startswith("\u25cb ")
    assert lines["newcomer"] == "\uff0b Newcomer"


def test_a_row_ends_in_its_chip_and_cuts_a_long_name():
    """A chip says where a server stands, at the right end of its row. The list gives a row a
    cell either side, and a name that would reach the chip ends in an ellipsis. A server with
    nothing left to do has no chip."""
    def line(label, state, width, todo=0):
        return tui_servers.row_prompt(tui_servers.ServerRow("x", label, state, todo=todo), width).plain

    assert line("Project Lazarus", "active", 42) == "\u25cf Project Lazarus" + " " * 14 + " playing "
    assert line("The Grind", "ready", 42, todo=2).endswith("  2 to do ")
    assert line("The Grind", "ready", 42) == "\u25cb The Grind"
    assert line("A Very Long Server Name Indeed", "active", 30) == "\u25cf A Very Long Ser\u2026  playing "


def test_a_server_counts_what_is_left_to_do(tmp_path):
    """Its folder, its patcher and 4GB memory: each is done, left to do, or neither. The count
    of what's left is the chip in the list and the sentence on the panel."""
    folder = _laa_folder(tmp_path)
    checks = tui_servers.server_checks(_context(tmp_path, eqpath=str(folder)))
    assert checks == (True, False, False) and checks.count(False) == 2

    (folder / "LazarusPatcherCLI.exe").write_bytes(b"MZ")
    (folder / "eqgame.exe").write_bytes(_pe_bytes(laa_on=True))
    assert tui_servers.server_checks(_context(tmp_path, eqpath=str(folder))) == (True, True, True)

    # No patcher to get, and a folder with no game in it to flag: neither is something to do.
    plain = tmp_path / "not-eq"
    plain.mkdir()
    bare = tui.servers.ServerContext(label="Any emu server", eqpath=str(plain))
    assert tui_servers.server_checks(bare) == (True, None, None)
    assert tui_servers.server_checks(tui.servers.ServerContext("Any emu server", "")) == (False, None, None)
