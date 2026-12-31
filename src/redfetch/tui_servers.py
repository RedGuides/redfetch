"""The Servers tab and its rename and remove dialogs."""

# standard
from typing import NamedTuple
from urllib.parse import urlsplit

# textual framework
from textual import events, on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, VerticalGroup, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widgets import Button, Input, Label, OptionList, ProgressBar
from textual.widgets.option_list import Option

# local
from redfetch import config
from redfetch import detecteq
from redfetch import laa
from redfetch import patcher
from redfetch import provision
from redfetch import servers
from redfetch import shortcuts
from redfetch import utils
from redfetch.tui_modals import Answers, FolderPicker, QuestionScreen
from redfetch.tui_server_setup import CUSTOM_SERVER_ID, ServerSetup
from redfetch.tui_widgets import (
    BARE_SETUP_ID,
    BUSY_MESSAGE,
    SNUG,
    Check,
    FolderValue,
    HintLine,
    Notice,
    Setting,
    StatusValue,
    folder_setting,
)


class Look(NamedTuple):
    """List and panel styling for a server state."""

    line: str
    chip: str = ""
    panel_chip: str = "Not set up"
    colours: str = "$text-muted on $surface-lighten-1"
    hint: str = "Enter sets up the highlighted server."


# Pass names as markup variables so brackets stay literal.
LOOKS = {
    "active": Look(
        "[$text-success]●[/] $label",
        "playing",
        "● Playing here",
        "$text-success on $success-muted",
        "This is the active server.",
    ),
    "ready": Look(
        "○ $label",
        "$todo to do",
        "$todo to do",
        "$text-warning on $warning-muted",
        "Enter switches to the highlighted server.",
    ),
    "no_folder": Look("○ $label", "not set up"),
    "setting_up": Look("○ $label", "setting up", "Setting up"),
    "available": Look("[$text-muted]＋[/] $label"),
}
NOT_SET_UP = ("no_folder", "available")

TWO_COLUMN_WIDTH = 106

EQHOST_SHORTCUT = shortcuts.find_openable("eqhost")
PATCHER_SHORTCUT = shortcuts.find_runnable("patcher")


class ProvisionProgress(Message):
    """Setup progress from the copy thread or provisioning worker."""

    def __init__(self, label: str, fraction: float | None) -> None:
        super().__init__()
        self.label = label
        self.fraction = fraction


class Checks(NamedTuple):
    """Checklist states: complete (True), pending (False) or not counted (None)."""

    folder: bool | None
    patcher: bool | None
    memory: bool | None


def server_checks(context: servers.ServerContext, memory: laa.LaaStatus, *, playing: bool) -> Checks:
    has_patcher = bool(context.patcher_url or context.patcher_exe)
    # Don't flag a missing folder on an unused bare setup.
    in_use = playing or bool(context.eqpath.strip())
    return Checks(
        folder=detecteq.is_valid_eq_dir(context.eqpath) if in_use else None,
        patcher=patcher.is_installed(context) if has_patcher else None,
        memory={laa.LaaState.ON: True, laa.LaaState.OFF: False}.get(memory.state),
    )


class RowButton(NamedTuple):
    """Button state and optional status text for a checklist row."""

    tooltip: str
    disabled: bool
    wordings: tuple[str, ...] = ()  # longest first


def patcher_button(context: servers.ServerContext, installed: bool, app) -> RowButton:
    exe = context.patcher_exe
    downloadable = patcher.has_download(context)
    if installed:
        wordings = (exe, "Installed")
    elif not downloadable and context.patcher_url:
        # A hand-edited config can have a URL without a filename.
        wordings = ("Needs a file name in settings.local.toml", "Needs a file name")
    elif not downloadable:
        # Without a URL the patcher must be installed manually.
        wordings = (f"Put {exe} in its EverQuest folder", "Not found")
    elif app.patcher_install_running and app.server_files_eqpath == context.eqpath:
        wordings = ("Downloading…",)
    else:
        wordings = ("Not installed",)
    return RowButton(
        f"Download the {context.label} patcher into its EverQuest folder.",
        installed or not downloadable or app.server_files_busy,
        wordings,
    )


def run_patcher_button(app, playing: bool) -> RowButton:
    # The shortcut always runs the active server's patcher.
    off = not playing or app.server_files_busy or not shortcuts.runnable_available(PATCHER_SHORTCUT)
    return RowButton(shortcuts.runnable_tooltip(PATCHER_SHORTCUT), off)


def eqhost_button() -> RowButton:
    found = shortcuts.openable_available(EQHOST_SHORTCUT)
    wordings = (
        ("Which login server EverQuest uses", "Login server")
        if found
        else ("Not in this EverQuest folder", "Not found")
    )
    return RowButton(shortcuts.openable_tooltip(EQHOST_SHORTCUT), not found, wordings)


def laa_button(context: servers.ServerContext, memory: laa.LaaStatus, app) -> RowButton:
    wordings = {
        laa.LaaState.HIDDEN: ("Needs an EverQuest folder", "No folder"),
        laa.LaaState.BLOCKED: (memory.problem, "Can't be set"),
        laa.LaaState.ON: ("On: eqgame.exe can use up to 4GB", "On"),
        laa.LaaState.OFF: ("Off: eqgame.exe is limited to 2GB", "Off"),
    }[memory.state]
    if app.laa_enable_running and app.server_files_eqpath == context.eqpath:
        wordings = ("Turning it on…",)
    tooltip = f"Let {context.label}'s eqgame.exe use up to 4GB of memory. The original is kept as {laa.BACKUP_NAME}."
    off = app.server_files_busy or memory.state is not laa.LaaState.OFF
    return RowButton(tooltip, off, wordings)


def guide_button(context: servers.ServerContext) -> RowButton:
    site = (urlsplit(context.guide).hostname or "").removeprefix("www.")
    return RowButton(f"Open {context.label}'s setup guide in your browser.", not context.guide, (site, ""))


class ServerRow(NamedTuple):
    """Server list entry with a state from LOOKS and a pending task count."""

    slug: str
    label: str
    state: str
    eqpath: str = ""
    todo: int = 0


def row_context(row: ServerRow, env: str) -> servers.ServerContext:
    """Build a context even for servers not yet in settings."""
    if row.slug in servers.list_servers(env):
        return servers.server_context(row.slug, env, eqpath=row.eqpath)
    return servers.ServerContext(label=row.label, eqpath=row.eqpath)


def ready_row(slug: str, label: str, eqpath: str, env: str) -> ServerRow:
    """Count pending tasks for an inactive server."""
    row = ServerRow(slug, label, "ready", eqpath)
    checks = server_checks(row_context(row, env), laa.status(eqpath), playing=False)
    return row._replace(todo=checks.count(False))


def server_rows(env: str, eq_path: str, setting_up: str, label: str) -> tuple[list[ServerRow], list[ServerRow]]:
    """Group the client's servers into configured and available entries.

    The bare setup comes first. Include in-progress setups before they're saved.
    """
    active = servers.get_active_server(env)
    bare = config.BARE_SERVER_LABEL
    if active is None:
        yours = [ServerRow(BARE_SETUP_ID, bare, "active", eq_path)]
    else:
        yours = [ready_row(BARE_SETUP_ID, bare, servers.generic_eqpath(env), env)]
    addable = []
    listed = servers.list_servers(env)
    for slug, entry in sorted(listed.items()):
        name = entry.get("label") or slug  # Tolerate hand-edited entries.
        if slug == active:
            # The saved path isn't updated until the user switches servers.
            yours.append(ServerRow(slug, name, "active", eq_path))
        elif servers.is_server_configured(slug, env):
            yours.append(ready_row(slug, name, entry["eqpath"], env))
        elif slug == setting_up:
            yours.append(ServerRow(slug, name, "setting_up"))
        elif servers.is_known_server(slug, env):
            addable.append(ServerRow(slug, name, "available"))
        else:
            yours.append(ServerRow(slug, name, "no_folder"))
    if setting_up and setting_up not in listed:
        yours.append(ServerRow(setting_up, label, "setting_up"))
    addable.append(ServerRow(CUSTOM_SERVER_ID, "Custom server…", "available"))
    return yours, addable


def chip(row: ServerRow, *, panel: bool = False) -> Content:
    """Format the status badge for the list or panel."""
    look = LOOKS[row.state]
    words = look.panel_chip if panel else look.chip
    if not words or (row.state == "ready" and not row.todo):
        return Content("")
    return Content.from_markup(f"[not bold {look.colours}] {words} [/]", todo=row.todo)


def row_prompt(row: ServerRow, width: int) -> Content:
    """Truncate the server name, keeping the full badge right-aligned."""
    name = Content.from_markup(LOOKS[row.state].line, label=row.label)
    end = chip(row)
    room = max(0, width - 2 - end.cell_length)  # a cell either side
    if end:
        # One cell between the name and the chip.
        return Content.assemble(name.truncate(max(0, room - 1), ellipsis=True, pad=True), " ", end)
    return name.truncate(room, ellipsis=True)


def panel_about(row: ServerRow, checks: Checks, making: bool) -> str:
    """The sentence under the panel's title."""
    if row.slug == CUSTOM_SERVER_ID:
        return "Enter a server name and choose an EverQuest folder."
    if row.state in NOT_SET_UP and making:
        return "Create a new EverQuest folder from your clean RoF2 copy."
    if row.state in NOT_SET_UP:
        gets = "folder, maps and patcher" if checks.patcher is not None else "folder and maps"
        return f"Set it up with its own EverQuest {gets}."
    if checks.folder is None:
        return "It needs an EverQuest folder."
    left = checks.count(False)
    if not left:
        return "Ready to play."
    if row.todo:
        return ""
    return "1 thing left to do." if left == 1 else f"{left} things left to do."


class ServerList(OptionList):
    rows: dict[str, ServerRow] = {}

    def show(self, yours: list[ServerRow], addable: list[ServerRow], opening: str, *, stay: bool) -> None:
        """Rebuild the list, falling back to `opening` if the selection can't be kept."""
        previous = self.highlighted_option.id if stay else None
        self.rows = {row.slug: row for row in (*yours, *addable)}
        options = [self._option(row) for row in yours]
        if addable:
            # Skip the section heading during keyboard navigation.
            options.append(Option("\nADD A SERVER", disabled=True))
            options.extend(self._option(row) for row in addable)
        self.set_options(options)
        keep = previous if previous in self.rows else opening
        self.highlighted = self.get_option_index(keep if keep in self.rows else yours[0].slug)

    def _option(self, row: ServerRow) -> Option:
        return Option(row_prompt(row, self.scrollable_content_region.width), id=row.slug)

    @property
    def highlighted_row(self) -> ServerRow | None:
        option = self.highlighted_option
        return self.rows.get(option.id) if option else None

    def _fit(self) -> None:
        for row in self.rows.values():
            self.replace_option_prompt(row.slug, row_prompt(row, self.scrollable_content_region.width))

    def on_resize(self) -> None:
        self._fit()

    def watch_show_vertical_scrollbar(self) -> None:
        self.call_after_refresh(self._fit)  # the bar takes a cell from each row


class ServerPanel(VerticalGroup):
    """Details and setup controls for the highlighted server."""


class ServerFoot(HorizontalGroup):
    """Server rename and removal controls."""


class ServersTab(VerticalScroll):
    HELP = """
    Each RoF2 server can have its own EverQuest folder and maps choice.

    Highlight a server to see where it stands. Press Enter to switch to it, or to set it up.
    """

    _playing = ""  # Active server at the last refresh
    _adding = False  # Show available servers in the stacked layout

    def compose(self) -> ComposeResult:
        yield Notice(
            "DirectX 9 wasn't detected, which EverQuest needs.",
            "Get it from Microsoft",
            utils.DX9_INSTALLER_URL,
            utils.dismiss_dx9_notice,
            id="dx9_notice",
        )
        with HorizontalGroup(id="servers_body"):
            with VerticalGroup(id="server_browser"):
                with HorizontalGroup(id="server_actions"):
                    yield Label("YOUR SERVERS", classes="servers_heading")
                    yield Button("＋ Add", id="server_add", variant="primary", compact=True)
                yield ServerList(id="server_list", compact=True)
            with ServerPanel():
                with HorizontalGroup(id="server_title_row"):
                    yield Label("", id="server_title")
                    yield Label("", id="server_chip")
                yield Label("", id="server_about")
                yield Button("", id="server_switch", variant="primary")
                yield ServerSetup()
                with VerticalGroup(id="server_rows"):
                    yield folder_setting(
                        "EverQuest folder",
                        "server_eq_path",
                        row=Check,
                        short="EverQuest",
                        about="This server's folder, the one with eqgame.exe.",
                        tooltip="This server's EverQuest folder, the one with eqgame.exe.",
                    )
                    get = Button("⇣ Get", id="server_patcher", variant="warning", compact=True)
                    get.hint = "Download this server's patcher into its folder."
                    run = Button("Run 🩹", id="server_run_patcher", compact=True)
                    run.hint = PATCHER_SHORTCUT.tooltip
                    yield Check(
                        "Patcher",
                        StatusValue(id="patcher_status"),
                        get,
                        run,
                        id="patcher_row",
                        classes="-status",
                    )
                    allow = Button("Allow", id="server_laa", variant="warning", compact=True)
                    allow.hint = "Let eqgame.exe use up to 4GB of memory."
                    yield Check(
                        "4GB memory",
                        StatusValue(id="laa_status"),
                        allow,
                        id="laa_row",
                        classes="-status",
                    )
                    yield Check(
                        "eqhost.txt",
                        StatusValue(id="eqhost_status"),
                        Button("Open", id="server_eqhost", compact=True),
                        id="eqhost_row",
                        classes="-status",
                    )
                    yield Check(
                        "Setup guide",
                        StatusValue(id="guide_status"),
                        Button("↗ Open", id="server_guide", compact=True),
                        id="guide_row",
                        classes="-status",
                    )
                with ServerFoot():
                    yield Button(
                        "Rename",
                        id="server_rename",
                        compact=True,
                        tooltip="Give this server another short name.",
                    )
                    remove = Button("Remove", id="server_delete", compact=True)
                    remove.hint = "Forget a server's settings. Nothing on disk is deleted."
                    yield remove
                with VerticalGroup(id="server_provision"):
                    with HorizontalGroup():
                        # markup=False: the labels quote server names and paths.
                        yield Label("", id="provision_status", markup=False)
                        yield ProgressBar(
                            total=1.0,
                            show_percentage=False,
                            show_eta=False,
                            id="provision_progress",
                        )
                        yield Button("Cancel", id="provision_cancel", compact=True)
                    yield Label(provision.STEPS_NOTE, id="provision_steps")
        yield HintLine()

    def on_mount(self) -> None:
        for attr in (
            "is_updating",
            "interface_running",
            "current_env",
            "active_server",
            "eq_path",
            "provision_running",
            "provision_cancellable",
            "patcher_install_running",
            "laa_enable_running",
        ):
            self.watch(self.app, attr, self._recompute, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # files may have changed on disk

    def on_resize(self, event: events.Resize) -> None:
        stacked = event.size.width < TWO_COLUMN_WIDTH
        layout_changed = stacked != self.has_class("-stacked")
        self.set_class(stacked, "-stacked")
        self.set_class(event.size.width < SNUG, "-snug")
        for row in self.query(Setting):
            row.shorten(self.has_class("-snug"))
        # Reserve space for the panel when stacked, and for the list's border beside it.
        fewest, rest = (3, 10) if stacked else (5, 5)
        self.query_one(ServerList).styles.max_height = max(fewest, min(20, event.size.height - rest))
        if layout_changed:
            # Keep the highlighted server's group visible when stacking.
            row = self.query_one(ServerList).highlighted_row
            self._adding = stacked and row is not None and row.state == "available"
            self._recompute()

    def _recompute(self) -> None:
        app = self.app
        # Keep Cancel accessible during setup.
        self.disabled = app.is_updating or app.interface_running
        self.query_one("#dx9_notice").display = utils.dx9_notice_wanted()
        self.query_one("#provision_cancel", Button).disabled = not app.provision_cancellable
        if not servers.is_multi_server(app.current_env):
            return
        self._rebuild_list()
        self._refresh_panel()

    def show_provision_progress(self, label: str, fraction: float | None) -> None:
        self.query_one("#provision_status", Label).update(label)
        bar = self.query_one("#provision_progress", ProgressBar)
        if fraction is None:
            bar.update(total=None)  # Indeterminate progress
        else:
            bar.update(total=1.0, progress=fraction)

    def _rebuild_list(self) -> None:
        app = self.app
        env = app.current_env
        setting_up = app.provision_slug if app.provision_running else ""
        playing = servers.get_active_server(env) or BARE_SETUP_ID
        # Keep the selection unless setup starts or the active server changes.
        stay = not setting_up and playing == self._playing
        self._playing = playing
        self._adding = self._adding and stay
        yours, addable = server_rows(env, app.eq_path, setting_up, app.provision_label)
        opening = setting_up or playing
        server_list = self.query_one(ServerList)
        was = server_list.highlighted_row
        if stay and was and was.state == "setting_up" and all(row.slug != was.slug for row in yours):
            # Return to the original form if setup didn't create a server.
            opening, self._adding = self.query_one(ServerSetup).slug, self.has_class("-stacked")
        if self._adding:
            yours, addable = addable, []
        elif self.has_class("-stacked"):
            addable = []
        # The caller redraws the panel.
        with self.prevent(OptionList.OptionHighlighted):
            server_list.show(yours, addable, opening, stay=stay)

    def _refresh_panel(self) -> None:
        app = self.app
        env = app.current_env
        server_list = self.query_one(ServerList)
        row = server_list.highlighted_row
        self.query("#server_list, #server_add").set(disabled=app.provision_running)
        server_list.hint = LOOKS[row.state].hint
        self.query_one(".servers_heading", Label).update("ADD A SERVER" if self._adding else "YOUR SERVERS")
        add = self.query_one("#server_add", Button)
        add.label = "‹ Your servers" if self._adding else "＋ Add"
        add.refresh(layout=True)  # Resize the button to fit the new label.
        add.tooltip = (
            "Back to the servers you've set up." if self._adding else "Set up a known RoF2 server, or add your own."
        )
        context = row_context(row, env)
        playing, offered = row.state == "active", row.state in NOT_SET_UP
        panel = self.query_one(ServerPanel)
        panel.set_class(playing, "-playing")
        panel.set_class(offered, "-offer")
        panel.set_class(app.provision_running, "-setup")
        setup = self.query_one(ServerSetup)
        # Preserve the form so the user can retry if setup fails.
        if not app.provision_running:
            setup.offer(row.slug, context)
        app.making_server_folder = offered and setup.making and not app.provision_running
        naming = setup.custom and not app.provision_running
        title = (setup.label or "New server") if naming else context.label
        self.query_one("#server_title", Label).update(Content(title.upper()))
        self.query_one("#server_chip", Label).update(chip(row, panel=True))
        self.query_one("#server_switch", Button).label = Content(f"Switch to {context.label}")

        memory = laa.status(context.eqpath)
        checks = server_checks(context, memory, playing=playing)
        about = panel_about(row, checks, setup.making)
        description = self.query_one("#server_about", Label)
        description.update(about)
        description.set_class(not about, "-empty")

        for name, done in zip(("server_eq_path", "patcher", "laa"), checks):
            self.query_one(f"#{name}_row", Check).done = done
        self.query("#server_eq_path_row, #laa_row").set(display=not offered)
        self.query_one("#patcher_row").display = not offered and checks.patcher is not None
        self.query_one("#guide_row").display = bool(context.guide)
        # The shortcut always opens the active server's file.
        self.query_one("#eqhost_row").display = playing
        self.query_one("#server_eq_path", FolderValue).path = context.eqpath
        buttons = {
            "patcher": patcher_button(context, bool(checks.patcher), app),
            "run_patcher": run_patcher_button(app, playing),
            "eqhost": eqhost_button(),
            "laa": laa_button(context, memory, app),
            "guide": guide_button(context),
        }
        for name, state in buttons.items():
            button = self.query_one(f"#server_{name}", Button)
            button.tooltip, button.disabled = Content(state.tooltip), state.disabled
            if state.wordings:
                self.query_one(f"#{name}_status", StatusValue).wordings = state.wordings
        # Only the active server's folder can change.
        self.query_one("#select_server_eq_path", Button).disabled = not playing
        for button in self.query("#server_rows Button").results(Button):
            button.display = not button.disabled

        # Only custom servers can be renamed.
        named = row.slug in servers.list_servers(env)
        known = named and servers.is_known_server(row.slug, env)
        rename, delete = self.query_one("#server_rename"), self.query_one("#server_delete", Button)
        rename.display = named and not known
        delete.display = named and not (known and offered)
        self.query_one(ServerFoot).display = delete.display and not app.provision_running
        delete.label = "Reset this server" if known else "Remove"
        delete.variant = "default" if known else "error"
        delete.tooltip = (
            "Forget this server's settings. Nothing on disk is deleted."
            if known
            else "Remove this server from settings. Nothing on disk is deleted."
        )
        app.hints_changed_signal.publish(None)

    def _shown(self) -> servers.ServerContext:
        """Return the highlighted server, not necessarily the active one."""
        return row_context(self.query_one(ServerList).highlighted_row, self.app.current_env)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._refresh_panel()

    @on(ServerSetup.Changed)
    def handle_setup_changed(self, event: ServerSetup.Changed) -> None:
        self._refresh_panel()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._switch(event.option_id)

    #
    # Actions
    #

    @on(Button.Pressed, "#select_server_eq_path")
    def handle_change_folder_pressed(self, event: Button.Pressed) -> None:
        self.app.push_screen(
            FolderPicker(location=utils.nearest_dir(self.app.eq_path)),
            callback=lambda path: self.app.update_selected_directory(path, self.app.set_eq_path),
        )

    def _busy(self) -> bool:
        """Settings may have locked while a dialog was open."""
        if self.app.settings_busy:
            self.app.notify(BUSY_MESSAGE, severity="warning")
            return True
        return False

    @on(Button.Pressed, "#server_switch")
    def handle_switch_pressed(self, event: Button.Pressed) -> None:
        self._switch(self.query_one(ServerList).highlighted_row.slug)

    def _switch(self, slug: str) -> None:
        app = self.app
        env = app.current_env
        active = servers.get_active_server(env)
        if slug == BARE_SETUP_ID:
            if active is not None:
                app.switch_to_bare_setup(env)
            return
        if slug == active:
            return
        if not servers.is_server_configured(slug, env):
            self.query_one(ServerSetup).take_focus()
            return
        app.switch_active_server(slug)

    @on(Button.Pressed, "#server_add")
    def handle_add_pressed(self, event: Button.Pressed) -> None:
        """Toggle between configured and available servers in the stacked layout."""
        self._adding = not self._adding
        self._rebuild_list()
        self._refresh_panel()
        self.query_one(ServerList).focus()

    def _highlight(self, slug: str) -> None:
        server_list = self.query_one(ServerList)
        server_list.highlighted = server_list.get_option_index(slug)

    @on(ServerSetup.Ready)
    def handle_setup_ready(self, event: ServerSetup.Ready) -> None:
        """Register an existing folder and switch to known servers automatically."""
        if self._busy():
            return
        slug, env = event.payload["slug"], self.app.current_env
        try:
            servers.add_server(env=env, **event.payload)
        except ValueError as exc:
            self.app.notify(str(exc), severity="error", markup=False)
            return
        self._adding = False
        self.app.load_env_state()
        label = servers.server_label(slug, env)
        if event.switch_after:
            self.app.notify(f"{label} set up.", markup=False)
            self.app.switch_active_server(slug)
        else:
            self.app.notify(f"{label} added.", markup=False)
            self._highlight(slug)

    @on(Button.Pressed, "#server_patcher")
    def handle_patcher_pressed(self, event: Button.Pressed) -> None:
        self.app.install_patcher(self._shown())

    @on(Button.Pressed, "#server_run_patcher")
    def handle_run_patcher_pressed(self, event: Button.Pressed) -> None:
        self.app.run_target(PATCHER_SHORTCUT)

    @on(Button.Pressed, "#server_eqhost")
    def handle_eqhost_pressed(self, event: Button.Pressed) -> None:
        self.app.open_target(EQHOST_SHORTCUT)

    @on(Button.Pressed, "#server_laa")
    def handle_laa_pressed(self, event: Button.Pressed) -> None:
        if not self.app.enable_laa(self._shown()):
            # An external file change can invalidate the button without starting a worker.
            self._recompute()

    @on(Button.Pressed, "#server_guide")
    def handle_guide_pressed(self, event: Button.Pressed) -> None:
        self.app.action_link(self._shown().guide)

    @on(Button.Pressed, "#provision_cancel")
    def handle_provision_cancel_pressed(self, event: Button.Pressed) -> None:
        self.app.cancel_provision()

    @on(Button.Pressed, "#server_rename")
    def handle_rename_pressed(self, event: Button.Pressed) -> None:
        env = self.app.current_env
        slug = self.query_one(ServerList).highlighted_row.slug

        def done(new_slug: str | None) -> None:
            if not new_slug or self._busy():
                return
            try:
                servers.rename_server(slug, new_slug, env=env)
            except ValueError as exc:
                self.app.notify(str(exc), severity="error", markup=False)
                return
            self.app.notify(f"Server '{slug}' renamed to '{new_slug}'.")
            self.app.load_env_state()
            self._highlight(new_slug)

        self.app.push_screen(RenameServerScreen(slug), done)

    @on(Button.Pressed, "#server_delete")
    def handle_delete_pressed(self, event: Button.Pressed) -> None:
        env = self.app.current_env
        slug = self.query_one(ServerList).highlighted_row.slug
        label = servers.server_label(slug, env)
        known = servers.is_known_server(slug, env)
        is_active = servers.get_active_server(env) == slug

        def done(confirmed: bool | None) -> None:
            if not confirmed or self._busy():
                return
            try:
                servers.delete_server(slug, env=env)
            except ValueError as exc:
                self.app.notify(str(exc), severity="error", markup=False)
                return
            message = f"{label} reset; it's back under Add a server." if known else f"{label} removed."
            if is_active:
                message += f" Now on {config.BARE_SERVER_LABEL}."
            self.app.notify(message, markup=False)
            self.app.load_env_state()

        self.app.push_screen(
            ConfirmDeleteServerScreen(label, known=known, is_active=is_active),
            done,
        )


class RenameServerScreen(QuestionScreen[str | None]):
    """Rename a custom server."""

    AUTO_FOCUS = "Input"
    BINDINGS = [("escape", "dismiss", "Cancel")]
    HINT = "Esc Cancel"

    def __init__(self, slug: str) -> None:
        super().__init__()
        self._slug = slug

    def compose_question(self) -> ComposeResult:
        yield Label(f"Rename '{self._slug}'", id="question_title", markup=False)
        yield Input(placeholder="New short name: a-z 0-9 - _", id="rename_slug", compact=True)
        # markup=False: validate_server_slug quotes the raw slug the user typed.
        yield Label("", id="server_dialog_error", markup=False)
        with Answers(classes="-pair"):
            yield Button("Rename", id="rename_confirm", variant="primary")
            yield Button("Cancel", id="rename_cancel", action="screen.dismiss")

    @on(Button.Pressed, "#rename_confirm")
    @on(Input.Submitted)
    def _confirm(self) -> None:
        new_slug = self.query_one("#rename_slug", Input).value.strip()
        try:
            servers.validate_server_slug(new_slug, must_be_new=True)
        except ValueError as exc:
            self.query_one("#server_dialog_error", Label).update(str(exc))
            return
        self.dismiss(new_slug)


class ConfirmDeleteServerScreen(QuestionScreen[bool | None]):
    """Confirm a server reset or deletion."""

    BINDINGS = [("escape", "dismiss", "Cancel")]
    HINT = "Esc Cancel"

    def __init__(self, label: str, *, known: bool, is_active: bool) -> None:
        super().__init__()
        self._label = label
        self._known = known
        self._is_active = is_active

    def compose_question(self) -> ComposeResult:
        if self._known:
            verb = "Reset"
            about = (
                "redfetch forgets its folder and map choices. It goes back under Add a server. "
                "Nothing on disk is deleted."
            )
        else:
            verb = "Remove"
            about = "Its settings are removed from settings.local.toml. Nothing on disk is deleted."
        yield Label(f"{verb} {self._label}?", id="question_title", markup=False)
        yield Label(about, id="question_about")
        if self._is_active:
            yield Label(
                f"This is your active server, so you'll switch to {config.BARE_SERVER_LABEL}.",
                id="question_note",
            )
        with Answers(classes="-pair"):
            yield Button(verb, id="delete_confirm", variant="error", action="screen.dismiss(True)")
            yield Button("Cancel", id="delete_cancel", action="screen.dismiss")
