"""The Servers tab, and the forms that add, rename and remove a server."""
# standard
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

# third-party
from rich.text import Text

# textual framework
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Grid, HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.geometry import Size
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import (
    Button, Input, Label, Link, OptionList, ProgressBar, RadioButton, RadioSet, Select,
)
from textual.widgets.option_list import Option

# local
from redfetch import detecteq
from redfetch import config
from redfetch import laa
from redfetch import patcher
from redfetch import provision
from redfetch import servers
from redfetch import shortcuts
from redfetch import utils
from redfetch.tui_modals import FolderPicker, QuestionScreen
from redfetch.tui_widgets import (
    BARE_SETUP_ID, FolderValue, HintLine, Setting, StatusValue, pick_clean_source,
)


class Look(NamedTuple):
    """How a server reads in one state: its line in the list, its chip there and on its panel, the chip's colours, and what Enter does."""

    line: str
    chip: str = ""
    panel_chip: str = "Not set up"
    colours: str = "$text-muted on $surface-lighten-1"
    hint: str = "Enter sets up the highlighted server."


# The names go in as variables, so their [brackets] stay text.
LOOKS = {
    "active": Look("[$text-success]●[/] $label", "playing", "● Playing here",
                   "$text-success on $success-muted", "This is the active server."),
    "ready": Look("○ $label", "$todo to do", "$todo to do",
                  "$text-warning on $warning-muted", "Enter switches to the highlighted server."),
    "unset": Look("○ $label", "not set up"),
    "setup": Look("○ $label", "setting up", "Setting up"),
    "available": Look("[$text-muted]＋[/] $label"),
    "custom": Look("[$text-muted]＋[/] $label"),
}
# The states with nothing on disk yet, whose panel offers the two ways to set one up.
NOT_SET_UP = ("unset", "available", "custom")

# The tab's width from which the panel is beside the list, and under which names are shortened.
COLUMNS, SNUG = 106, 48

# The Servers tab surfaces the Shortcuts tab's eqhost.txt entry, rather than its own.
EQHOST_SHORTCUT = shortcuts.find_openable("eqhost")
PATCHER_SHORTCUT = shortcuts.find_runnable("patcher")
BUSY_MESSAGE = "redfetch is busy; try again when it finishes."


class ProvisionProgress(Message):
    """A step of a running provision. Posted from the copy thread and the worker alike."""

    def __init__(self, label: str, fraction: float | None) -> None:
        super().__init__()
        self.label = label
        self.fraction = fraction


class TextButton(Button):
    """A compact button no wider than its label, to read as a word in a line."""

    def __init__(self, label: str, **kwargs) -> None:
        super().__init__(label, compact=True, **kwargs)
        self.styles.line_pad = 0  # the stylesheet takes no zero here

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return super().get_content_width(container, viewport) - 2  # Button adds a cell either side


class Check(Setting):
    """A Setting on a checklist: ✓ before its name once it's done, ! while it's left to do."""

    done: reactive[bool | None] = reactive(None, init=False)

    def compose(self) -> ComposeResult:
        yield Label(classes="check_mark")
        yield from super().compose()

    def watch_done(self, done: bool | None) -> None:
        self.query_one(".check_mark", Label).update({True: "✓", False: "!"}.get(done, ""))
        self.set_class(done is False, "-todo")


class Checks(NamedTuple):
    """Whether a server's folder, patcher and 4GB memory are done (True), left to do (False) or neither (None)."""

    folder: bool
    patcher: bool | None
    memory: bool | None


def server_checks(context: servers.ServerContext) -> Checks:
    """Where the server's checklist stands, read from its folder."""
    has_patcher = bool(context.patcher_url or context.patcher_exe)
    return Checks(
        folder=bool(context.eqpath.strip()),
        patcher=patcher.is_installed(context) if has_patcher else None,
        memory={laa.LaaState.ON: True, laa.LaaState.OFF: False}.get(laa.status(context.eqpath).state),
    )


class ServerRow(NamedTuple):
    """A server in the list: where it stands (a key of LOOKS), its folder, and how much is left to do there."""

    slug: str
    label: str
    state: str
    eqpath: str = ""
    todo: int = 0


def row_context(row: ServerRow, env: str) -> servers.ServerContext:
    """The row's server as the patcher and the 4GB change take one: its name, its folder, and what its entry adds."""
    if row.slug in servers.list_servers(env):
        return servers.server_context(row.slug, env, eqpath=row.eqpath)
    return servers.ServerContext(label=row.label, eqpath=row.eqpath)


def ready_row(slug: str, label: str, eqpath: str, env: str) -> ServerRow:
    """A row for a server that's set up and isn't the one you're on, counting what's left to do there."""
    row = ServerRow(slug, label, "ready", eqpath)
    # With no folder it's a setup nobody uses, not one with something left to do.
    return row._replace(todo=server_checks(row_context(row, env)).count(False) if eqpath else 0)


def server_rows(env: str, eq_path: str, setting_up: str = "") -> tuple[list[ServerRow], list[ServerRow]]:
    """The client's servers as the list groups them: yours, the bare setup first, then the ones to add."""
    active = servers.get_active_server(env)
    bare = config.BARE_SERVER_LABEL
    if active is None:
        yours = [ServerRow(BARE_SETUP_ID, bare, "active", eq_path)]
    else:
        yours = [ready_row(BARE_SETUP_ID, bare, servers.generic_eqpath(env), env)]
    addable = []
    for slug, entry in sorted(servers.list_servers(env).items()):
        label = entry.get("label") or slug  # Tolerate hand-edited entries.
        if slug == active:
            # The active snapshot lags live settings until switch-away.
            yours.append(ServerRow(slug, label, "active", eq_path))
        elif servers.is_server_configured(slug, env):
            yours.append(ready_row(slug, label, entry["eqpath"], env))
        elif slug == setting_up:
            yours.append(ServerRow(slug, label, "setup"))
        elif servers.is_known_server(slug, env):
            addable.append(ServerRow(slug, label, "available"))
        else:
            yours.append(ServerRow(slug, label, "unset"))
    addable.append(ServerRow(AddServerScreen.CUSTOM, "Custom server…", "custom"))
    return yours, addable


def chip(row: ServerRow, *, panel: bool = False) -> Content:
    """Where the row's server stands, as a chip: "playing" or "1 to do" in the list, and in more words on its panel."""
    look = LOOKS[row.state]
    words = look.panel_chip if panel else look.chip
    if not words or (row.state == "ready" and not row.todo):
        return Content("")
    return Content.from_markup(f"[not bold {look.colours}] {words} [/]", todo=row.todo)


def row_prompt(row: ServerRow, width: int) -> Content:
    """The row's line for a list this wide: its name, cut where it's long, and its chip at the right end."""
    name = Content.from_markup(LOOKS[row.state].line, label=row.label)
    end = chip(row)
    room = max(0, width - 2 - end.cell_length)  # a cell either side
    if end:
        # And one between the name and the chip.
        return Content.assemble(name.truncate(max(0, room - 1), ellipsis=True, pad=True), " ", end)
    return name.truncate(room, ellipsis=True)


class ServerList(OptionList):
    """The servers, a line each: yours, then the ones to add under a heading of their own."""

    rows: dict[str, ServerRow] = {}

    def show(self, yours: list[ServerRow], addable: list[ServerRow], opening: str, *,
             stay: bool = True) -> None:
        """List the rows, highlighting `opening` unless the highlight can stay on the server it's on."""
        previous = self.highlighted_option.id if stay and self.highlighted_option else None
        self.rows = {row.slug: row for row in (*yours, *addable)}
        options = [self._option(row) for row in yours]
        if addable:
            # A disabled option is one the highlight steps over.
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


class ServersTab(ScrollableContainer):
    """Manage a multi-server env's servers."""

    HELP = """
    Each server has its own EverQuest folder and maps choice.

    Highlight a server to see where it stands. Press Enter to switch to it, or to set it up.
    """

    _playing = ""  # the server the list last opened on

    def compose(self) -> ComposeResult:
        with VerticalGroup(id="dx9_notice"):
            yield Label("DirectX 9 wasn't detected, which EverQuest needs.")
            with HorizontalGroup():
                yield Link("Get it from Microsoft", url=utils.DX9_INSTALLER_URL, id="dx9_link")
                yield TextButton("Dismiss", id="dx9_dismiss", tooltip="Hide this warning for good.")
        with VerticalGroup(id="servers_body"):
            with VerticalGroup(id="server_browser"):
                with HorizontalGroup(id="server_actions"):
                    yield Label("YOUR SERVERS", classes="servers_heading")
                    yield Button(
                        "＋ Add", id="server_add", compact=True,
                        tooltip="Set up a known emu server, or add your own.",
                    )
                yield ServerList(id="server_list")
            # About the highlighted server. _refresh_panel fills it in.
            with VerticalGroup(id="server_panel"):
                with HorizontalGroup(id="server_title_row"):
                    yield Label("", id="server_title")
                    yield Label("", id="server_chip")
                yield Label("", id="server_about")
                yield Button("", id="server_switch", variant="primary")
                with HorizontalGroup(id="server_choices"):
                    yield Button("Use a folder I have", id="server_use_folder", variant="primary")
                    yield Button("Make one from my RoF2 copy", id="server_make_folder", variant="primary")
                with VerticalGroup(id="server_rows"):
                    yield Check(
                        "EverQuest folder", FolderValue("Not set", id="server_eq_path"),
                        Button("Change", id="select_server_eq_path", compact=True),
                        short="EverQuest", id="server_eq_path_row", classes="-folder",
                        about="This server's folder, the one with eqgame.exe.",
                        tooltip="This server's EverQuest directory, the one with eqgame.exe.",
                    )
                    get = Button("⇣ Get", id="server_patcher", compact=True)
                    get.hint = "Download this server's patcher into its folder."
                    run = Button("Run 🩹", id="server_run_patcher", compact=True)
                    run.hint = shortcuts.runnable_hint(PATCHER_SHORTCUT)
                    yield Check(
                        "Patcher", StatusValue(id="patcher_status"), get, run,
                        id="patcher_row", classes="-status",
                    )
                    allow = Button("Allow", id="server_laa", compact=True)
                    allow.hint = "Let eqgame.exe use up to 4GB of memory."
                    yield Check(
                        "4GB memory", StatusValue(id="laa_status"), allow,
                        id="laa_row", classes="-status",
                    )
                    yield Check(
                        "eqhost.txt", StatusValue(id="eqhost_status"),
                        Button("Open", id="server_eqhost", compact=True),
                        id="eqhost_row", classes="-status",
                    )
                    guide = Button("↗ Open", id="server_guide", compact=True)
                    guide.hint = "Open this server's setup guide in your browser."
                    yield Check(
                        "Setup guide", StatusValue(id="guide_status"), guide,
                        id="guide_row", classes="-status",
                    )
                with HorizontalGroup(id="server_foot"):
                    rename = Button(
                        "Rename", id="server_rename", compact=True,
                        tooltip="Give this server another short name.",
                    )
                    rename.hint = "Give a custom server another short name."
                    yield rename
                    remove = Button("Remove", id="server_delete", compact=True)
                    remove.hint = "Forget a server's settings. Nothing on disk is deleted."
                    yield remove
                # Only visible during a provision, which is the one action long enough to watch.
                with VerticalGroup(id="server_provision"):
                    with HorizontalGroup(id="server_provision_row"):
                        # markup=False: the labels quote server names and paths.
                        yield Label("", id="provision_status", markup=False)
                        yield ProgressBar(
                            total=1.0, show_percentage=False, show_eta=False,
                            id="provision_progress",
                        )
                        yield Button("Cancel", id="provision_cancel", compact=True)
                    yield Label(provision.STEPS_NOTE, id="provision_steps")
        yield HintLine()

    def on_mount(self) -> None:
        for attr in ("is_updating", "interface_running", "current_env", "active_server",
                     "eq_path", "provision_running", "provision_cancellable"):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("patcher_install_running", "laa_enable_running"):
            self.watch(self.app, attr, self._refresh_panel, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # files may have changed on disk

    def on_resize(self, event: events.Resize) -> None:
        columns = event.size.width >= COLUMNS
        moved = columns == self.has_class("-stacked")
        self.set_class(not columns, "-stacked")
        self.set_class(event.size.width < SNUG, "-snug")
        for row in self.query(Setting):
            row.shorten(self.has_class("-snug"))
        # The list scrolls by itself, so it gets no more rows than the tab has beside the rest.
        fewest, rest = (5, 3) if columns else (3, 10)
        self.query_one(ServerList).styles.max_height = max(fewest, min(20, event.size.height - rest))
        if moved:
            self._recompute()  # the servers to add are in the list only where it has a column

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
        """Report a step of the running provision."""
        self.query_one("#provision_status", Label).update(label)
        bar = self.query_one("#provision_progress", ProgressBar)
        if fraction is None:
            bar.update(total=None)  # indeterminate! No way to know size
        else:
            bar.update(total=1.0, progress=fraction)

    def _rebuild_list(self) -> None:
        app = self.app
        env = app.current_env
        setting_up = app.provision_slug if app.provision_running else ""
        playing = servers.get_active_server(env) or BARE_SETUP_ID
        # The highlight goes to the server you're on when that changes, and to one being set up.
        stay = not setting_up and playing == self._playing
        self._playing = playing
        yours, addable = server_rows(env, app.eq_path, setting_up)
        # _recompute redraws the panel itself, for whichever row this lands on.
        with self.prevent(OptionList.OptionHighlighted):
            self.query_one(ServerList).show(
                yours, [] if self.has_class("-stacked") else addable, setting_up or playing, stay=stay)

    def _refresh_panel(self) -> None:
        """Make the panel about the highlighted server: its name, where it stands, and the rows it has."""
        app = self.app
        env = app.current_env
        server_list = self.query_one(ServerList)
        row = server_list.highlighted_row
        if row is None:
            return
        # A setup keeps the list on the server it's for.
        self.query("#server_list, #server_add").set(disabled=app.provision_running)
        server_list.hint = LOOKS[row.state].hint
        if app.provision_running:
            # A custom server isn't in the list until its setup is done.
            row = ServerRow(app.provision_slug, app.provision_label or "a server", "setup")
        context = row_context(row, env)
        playing, offered = row.state == "active", row.state in NOT_SET_UP
        panel = self.query_one("#server_panel")
        panel.set_class(playing, "-playing")
        panel.set_class(offered, "-offer")
        panel.set_class(app.provision_running, "-setup")
        self.query_one("#server_title", Label).update(Content(context.label.upper()))
        self.query_one("#server_chip", Label).update(chip(row, panel=True))
        self.query_one("#server_switch", Button).label = Content(f"Switch to {context.label}")

        checks = server_checks(context)
        if offered:
            gets = "folder, maps and patcher" if checks.patcher is not None else "folder and maps"
            whose = "redfetch knows this server." if row.state == "available" else "A server redfetch doesn't know."
            about = f"{whose} Set it up and it gets its own EverQuest {gets}."
        else:
            left = checks.count(False)
            about = (
                "Ready to play." if not left
                else "One thing left before you play here." if left == 1
                else f"{left} things left before you play here."
            )
        self.query_one("#server_about", Label).update(about)

        # A server that isn't set up has no rows but its guide, and one with no patcher or no guide has no row for one.
        for name, done in zip(("server_eq_path", "patcher", "laa"), checks):
            self.query_one(f"#{name}_row", Check).done = done
        self.query("#server_eq_path_row, #laa_row").set(display=not offered)
        self.query_one("#patcher_row").display = not offered and checks.patcher is not None
        self.query_one("#guide_row").display = bool(context.guide)
        # Open follows the server you're on, like the Shortcuts tab's own.
        self.query_one("#eqhost_row").display = playing
        self.query_one("#server_eq_path", FolderValue).path = context.eqpath
        self._refresh_patcher_button(context)
        self._refresh_run_patcher_button()
        self._refresh_eqhost_button()
        self._refresh_laa_button(context)
        self._refresh_guide_button(context)
        # Change and Run follow it too, and a setup keeps its folder fixed.
        self.query_one("#select_server_eq_path", Button).disabled = not playing or app.provision_running
        if not playing:
            self.query_one("#server_run_patcher", Button).disabled = True
        # A row has a button only while there's something for it to do.
        for button in self.query("#server_rows Button").results(Button):
            button.display = not button.disabled

        # The bare setup has no entry to rename or remove, and a known server's name comes from redfetch.
        named = row.slug in servers.list_servers(env)
        known = named and servers.is_known_server(row.slug, env)
        rename, delete = self.query_one("#server_rename"), self.query_one("#server_delete", Button)
        rename.display = named and not known
        # A known server that isn't set up has nothing to reset.
        delete.display = named and not (known and offered)
        self.query_one("#server_foot").display = delete.display and not app.provision_running
        delete.label = "Reset this server" if known else "Remove"
        delete.set_class(not known, "-danger")
        delete.tooltip = (
            "Put this server back on the list of ones to add. The EverQuest folder is not deleted."
            if known else "Remove this server from settings. The EverQuest folder is not deleted."
        )
        self.query_one(HintLine).describe_focused()

    def _refresh_patcher_button(self, context: servers.ServerContext) -> None:
        """Enable the patcher button only when the server has a patcher and it isn't already installed or downloading."""
        button = self.query_one("#server_patcher", Button)
        status = self.query_one("#patcher_status", StatusValue)
        label = context.label
        installed = patcher.is_installed(context)
        if installed:
            status.wordings = (context.patcher_exe, "Installed")
        if patcher.has_download(context):
            # Another server's download is no news here.
            downloading = self.app.patcher_install_running and self.app.server_files_eqpath == context.eqpath
            enabling = self.app.laa_enable_running
            button.disabled = installed or self.app.server_files_busy
            if not installed:
                status.wordings = ("Downloading…",) if downloading else ("Not installed",)
            if enabling:
                button.tooltip = "Wait for the 4GB memory change to finish."
            elif downloading:
                button.tooltip = Content(f"Downloading the {label} patcher...")
            elif installed:
                button.tooltip = Content(f"The {label} patcher is already in its EverQuest folder.")
            else:
                button.tooltip = Content(f"Download the {label} patcher into its EverQuest folder.")
            return
        button.disabled = True
        if context.patcher_url:
            # Reachable only by hand-editing: a link with no file name to install or run.
            button.tooltip = "This server's patcher entry needs a patcher_exe file name in settings.local.toml."
            status.wordings = ("Needs a file name in settings.local.toml", "Needs a file name")
        elif context.patcher_exe:
            # A patcher the user already has (from the client, or a friend): nothing to fetch.
            button.tooltip = Content(
                f"No download link for the {label} patcher: put {context.patcher_exe} "
                "in its EverQuest folder yourself."
            )
            if not installed:
                status.wordings = (f"Put {context.patcher_exe} in its EverQuest folder", "Not found")
        else:
            button.tooltip = "This server has no patcher, according to my settings.local.toml"

    def _refresh_run_patcher_button(self) -> None:
        """Enable Run patcher once the patcher is on disk."""
        button = self.query_one("#server_run_patcher", Button)
        if not shortcuts.runnable_visible(PATCHER_SHORTCUT):
            button.disabled = True
            button.tooltip = "This server has no patcher, according to my settings.local.toml"
            return
        if not shortcuts.runnable_available(PATCHER_SHORTCUT):
            button.disabled = True
            button.tooltip = "Get the patcher first, then run it."
            return
        button.disabled = self.app.server_files_busy
        button.tooltip = Content(shortcuts.runnable_tooltip(PATCHER_SHORTCUT))

    def _refresh_eqhost_button(self) -> None:
        """Enable the eqhost.txt button when the file exists."""
        button = self.query_one("#server_eqhost", Button)
        status = self.query_one("#eqhost_status", StatusValue)
        if not shortcuts.openable_available(EQHOST_SHORTCUT):
            button.disabled = True
            button.tooltip = "No eqhost.txt in this server's EverQuest folder."
            status.wordings = ("Not in this EverQuest folder", "Not found")
            return
        button.disabled = self.app.provision_running
        button.tooltip = Content(shortcuts.openable_tooltip(EQHOST_SHORTCUT))
        status.wordings = ("Which login server EverQuest uses", "Login server")

    def _refresh_laa_button(self, context: servers.ServerContext) -> None:
        """Enable the 4GB button only when eqgame lacks the flag."""
        button = self.query_one("#server_laa", Button)
        status = self.query_one("#laa_status", StatusValue)
        info = laa.status(context.eqpath)
        button.disabled = self.app.server_files_busy or info.state is not laa.LaaState.OFF
        status.wordings = {
            laa.LaaState.HIDDEN: ("Needs an EverQuest folder", "No folder"),
            laa.LaaState.BLOCKED: (info.problem, "Can't be set"),
            laa.LaaState.ON: ("On: eqgame.exe can use up to 4GB", "On"),
            laa.LaaState.OFF: ("Off: eqgame.exe is limited to 2GB", "Off"),
        }[info.state]
        if self.app.laa_enable_running:
            button.tooltip = "Setting the 4GB flag on eqgame.exe..."
            if self.app.server_files_eqpath == context.eqpath:
                status.wordings = ("Turning it on…",)
        elif self.app.patcher_install_running:
            # The patcher zip might carry an exe that already has the flag.
            button.tooltip = "Wait for the patcher download to finish."
        elif info.state is laa.LaaState.HIDDEN:
            button.tooltip = "Pick this server's EverQuest folder first."
        elif info.state is laa.LaaState.BLOCKED:
            button.tooltip = Content(info.problem)
        elif info.state is laa.LaaState.ON:
            button.tooltip = "eqgame.exe can already use 4GB of memory."
        else:
            button.tooltip = Content(
                f"Let {context.label}'s eqgame.exe use up to 4GB of memory. "
                f"The original is kept as {laa.BACKUP_NAME}."
            )

    def _refresh_guide_button(self, context: servers.ServerContext) -> None:
        """Link the server's guide if in settings."""
        button = self.query_one("#server_guide", Button)
        button.disabled = not context.guide
        if context.guide:
            button.tooltip = Content(f"Open {context.label}'s setup guide in your browser.")
            site = (urlsplit(context.guide).hostname or "").removeprefix("www.")
            self.query_one("#guide_status", StatusValue).wordings = (site, "")
        else:
            button.tooltip = "This server has no guide, according to my settings.local.toml"

    def _shown(self) -> servers.ServerContext:
        """The server the panel is about."""
        return row_context(self.query_one(ServerList).highlighted_row, self.app.current_env)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._refresh_panel()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._switch(event.option_id)

    #
    # Actions
    #

    @on(Button.Pressed, "#dx9_dismiss")
    def handle_dx9_dismiss_pressed(self, event: Button.Pressed) -> None:
        utils.dismiss_dx9_notice()
        self.query_one("#dx9_notice").display = False

    @on(Button.Pressed, "#select_server_eq_path")
    def handle_change_folder_pressed(self, event: Button.Pressed) -> None:
        self.app.push_screen(
            FolderPicker(location=utils.nearest_dir(self.app.eq_path)),
            callback=lambda path: self.app.update_selected_directory(path, "eq_path_input"),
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

    @on(Button.Pressed, "#server_use_folder")
    def handle_use_folder_pressed(self, event: Button.Pressed) -> None:
        self._set_up(self.query_one(ServerList).highlighted_row.slug, AddServerScreen.BROWSE)

    @on(Button.Pressed, "#server_make_folder")
    def handle_make_folder_pressed(self, event: Button.Pressed) -> None:
        self._set_up(self.query_one(ServerList).highlighted_row.slug, AddServerScreen.PROVISION)

    def _set_up(self, slug: str, mode: str | None = None) -> None:
        """Open the Add form on a row's server, or on a custom one from the row that offers it."""
        if slug == AddServerScreen.CUSTOM:
            self._configure_server(custom=True, mode=mode)
        else:
            self._configure_server(slug, mode=mode)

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
            self._set_up(slug)
            return
        app.switch_active_server(slug)

    @on(Button.Pressed, "#server_add")
    def handle_add_pressed(self, event: Button.Pressed) -> None:
        self._configure_server()

    def _configure_server(self, slug: str | None = None, *, custom: bool = False,
                          mode: str | None = None) -> None:
        """Open the Add form. Given a row's slug, set up that server and switch to it."""
        env = self.app.current_env

        def done(result: dict | None) -> None:
            if not result:
                return
            if result["mode"] == AddServerScreen.PROVISION:
                self.app.provision_server(result, switch_after=bool(slug))
                return
            if self._busy():
                return
            try:
                servers.add_server(
                    result["slug"], env=env, eqpath=result["eqpath"], label=result["label"],
                    patcher_url=result["patcher_url"], patcher_exe=result["patcher_exe"],
                )
            except ValueError as exc:
                self.app.notify(str(exc), severity="error", markup=False)
                return
            if slug:
                self.app.notify(f"{servers.server_label(slug, env)} set up.", markup=False)
            else:
                self.app.notify(f"Server '{result['slug']}' added.")
            self.app.load_env_state()
            if slug:
                self.app.switch_active_server(slug)

        self.app.push_screen(AddServerScreen(AddServerScreen.CUSTOM if custom else slug, mode), done)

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
            self._refresh_panel()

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
            if not new_slug or new_slug == slug or self._busy():
                return
            try:
                servers.rename_server(slug, new_slug, env=env)
            except ValueError as exc:
                self.app.notify(str(exc), severity="error", markup=False)
                return
            self.app.notify(f"Server '{slug}' renamed to '{new_slug}'.")
            self.app.load_env_state()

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
            message = (
                f"{label} reset; it's back under Add a server."
                if known else f"{label} removed."
            )
            if is_active:
                message += f" Now on {config.BARE_SERVER_LABEL}."
            self.app.notify(message, markup=False)
            self.app.load_env_state()

        self.app.push_screen(
            ConfirmDeleteServerScreen(label, known=known, is_active=is_active), done,
        )


class AddServerScreen(QuestionScreen[dict | None]):
    """Collect a server: an existing EverQuest folder, or a new one from a clean RoF2 copy."""

    CUSTOM = "__custom__"
    BROWSE = "browse"
    PROVISION = "provision"
    AUTO_FOCUS = "*"
    BINDINGS = [("escape", "dismiss", "Cancel")]
    HINT = "Esc Cancel"

    def __init__(self, locked: str | None = None, mode: str | None = None) -> None:
        super().__init__()
        # The row that was selected, if any: a server that isn't set up, or CUSTOM.
        self._locked = locked
        self._mode = mode
        self._destination_touched = False

    def compose_question(self) -> ComposeResult:
        env = self.app.current_env
        options: list[tuple[str | Text, str]]
        if self._locked == self.CUSTOM:
            options = [("Custom server…", self.CUSTOM)]
        elif self._locked:
            options = [(Text(servers.server_label(self._locked, env)), self._locked)]
        else:
            options = [
                (Text(entry.get("label") or slug), slug)
                for slug, entry in sorted(servers.list_servers(env).items())
                if servers.is_known_server(slug, env) and not servers.is_server_configured(slug, env)
            ]
            options.append(("Custom server…", self.CUSTOM))
        provisioning = (self._mode or self._default_mode()) == self.PROVISION
        yield Label("Add an emu server", id="question_title")
        yield Setting(
            "Server",
            Select[str](options, id="add_known", allow_blank=False, value=options[0][1],
                        disabled=bool(self._locked), compact=True),
            id="add_known_row",
        )
        yield Input(placeholder="Name (e.g. The Grind)", id="add_label", classes="custom_only",
                    compact=True)
        yield Input(placeholder="Short name: a-z 0-9 - _ (e.g. thegrind)", id="add_slug",
                    classes="custom_only", compact=True)
        with RadioSet(id="add_mode", compact=True):
            yield RadioButton("Use an existing EverQuest folder",
                              value=not provisioning, id="add_mode_browse")
            yield RadioButton("Create a new folder from a clean RoF2 copy",
                              value=provisioning, id="add_mode_provision")
        yield Label(provision.STEPS_NOTE, id="add_provision_steps", classes="provision_only")
        # Source first, then destination: the order the copy runs in.
        yield Label("Source — your clean RoF2 copy", id="add_source_label", classes="provision_only")
        with HorizontalGroup(id="add_source_row", classes="provision_only"):
            yield Input(value=provision.clean_source(),
                        placeholder="A zip, an iso, a DVD drive, or a folder",
                        id="add_source", compact=True)
            yield Button("Browse", id="add_source_browse", compact=True)
        # _sync_mode names it: the same box is a destination or an existing folder.
        yield Label("", id="add_folder_label")
        with HorizontalGroup(id="add_folder_row"):
            yield Input(placeholder="EverQuest folder for this server", id="add_folder", compact=True)
            yield Button("Browse", id="add_browse", compact=True)
        yield Input(placeholder="Patcher download link (optional, needs the file name)",
                    id="add_patcher_url", classes="custom_only", compact=True)
        yield Input(placeholder="Patcher file name (optional, e.g. ThePatcher.exe)",
                    id="add_patcher_exe", classes="custom_only", compact=True)

    def compose_foot(self) -> ComposeResult:
        with VerticalGroup(id="form_foot"):
            # markup=False: these errors quote what the user typed, brackets and all.
            yield Label("", id="server_dialog_error", markup=False)
            with HorizontalGroup(id="form_buttons"):
                yield Button("Add", id="add_confirm", variant="primary", compact=True)
                yield Button("Cancel", id="add_cancel", compact=True, action="screen.dismiss")

    def on_mount(self) -> None:
        self._sync_mode()
        self._sync_destination()

    def _default_mode(self) -> str:
        """Copy from the clean RoF2 copy by default once one is saved."""
        return self.PROVISION if provision.clean_source() else self.BROWSE

    def _is_custom(self) -> bool:
        return self.query_one("#add_known", Select).value == self.CUSTOM

    def _is_provision(self) -> bool:
        return self.query_one("#add_mode_provision", RadioButton).value

    def _current_slug(self) -> str:
        if self._is_custom():
            return self.query_one("#add_slug", Input).value.strip()
        return str(self.query_one("#add_known", Select).value)

    def _sync_mode(self) -> None:
        custom, provisioning = self._is_custom(), self._is_provision()
        self.query(".custom_only").set(display=custom)
        self.query(".provision_only").set(display=provisioning)
        self.set_class(provisioning, "-provision")
        self.set_class(custom and provisioning, "-long")  # a taller form, where the window has the rows
        # A folder that doesn't exist yet is nothing to browse to.
        self.query_one("#add_browse", Button).display = not provisioning
        self.query_one("#add_folder_label", Label).update(
            "Destination — the new EverQuest folder to create" if provisioning
            else "This server's EverQuest folder"
        )
        self.query_one("#add_folder", Input).placeholder = (
            "Where to create the new EverQuest folder" if provisioning
            else "EverQuest folder for this server"
        )

    def _sync_destination(self) -> None:
        """Keep the destination on the chosen server, until the user picks their own."""
        if self._destination_touched or not self._is_provision():
            return
        try:
            slug = servers.validate_server_slug(self._current_slug())
        except ValueError:
            return
        with self.prevent(Input.Changed):
            self.query_one("#add_folder", Input).value = provision.default_destination(slug)

    @on(Select.Changed, "#add_known")
    def handle_known_changed(self, event: Select.Changed) -> None:
        self._sync_mode()
        self._sync_destination()

    @on(RadioSet.Changed, "#add_mode")
    def handle_mode_changed(self, event: RadioSet.Changed) -> None:
        if self._is_provision():
            self._destination_touched = False
        self._sync_mode()
        self._sync_destination()

    @on(Input.Changed, "#add_slug")
    def handle_slug_changed(self, event: Input.Changed) -> None:
        self._sync_destination()

    @on(Input.Changed, "#add_folder")
    def handle_folder_changed(self, event: Input.Changed) -> None:
        self._destination_touched = True

    @on(Button.Pressed, "#add_browse")
    def handle_browse(self, event: Button.Pressed) -> None:
        start = utils.nearest_dir(self.query_one("#add_folder", Input).value.strip())

        def picked(path: Path | None) -> None:
            if path:
                self.query_one("#add_folder", Input).value = str(path)

        self.app.push_screen(FolderPicker(location=start), callback=picked)

    @on(Button.Pressed, "#add_source_browse")
    def handle_source_browse(self, event: Button.Pressed) -> None:
        field = self.query_one("#add_source", Input)

        def picked(path: str) -> None:
            field.value = path
            self._remember_source(path)

        pick_clean_source(self.app, field.value, picked)

    def _remember_source(self, path: str) -> None:
        """Save the first source they name, so the next server needs no typing."""
        if provision.clean_source():
            return
        try:
            provision.set_clean_source(path)
        except provision.ProvisionError as exc:
            self.query_one("#server_dialog_error", Label).update(str(exc))

    @on(Button.Pressed, "#add_confirm")
    @on(Input.Submitted)
    def _confirm(self) -> None:
        error = self.query_one("#server_dialog_error", Label)
        folder = self.query_one("#add_folder", Input).value.strip()
        slug = self._current_slug()
        label = ""
        patcher_url = ""
        patcher_exe = ""
        if self._is_custom():
            label = self.query_one("#add_label", Input).value.strip()
            try:
                servers.validate_server_slug(slug, must_be_new=True)
                # The patcher gates are shared with `redfetch server add`.
                patcher_url, patcher_exe = servers.validate_patcher_pair(
                    self.query_one("#add_patcher_url", Input).value,
                    self.query_one("#add_patcher_exe", Input).value,
                )
            except ValueError as exc:
                error.update(str(exc))
                return

        if self._is_provision():
            if self.app.server_files_busy:
                error.update(BUSY_MESSAGE)
                return
            source = self.query_one("#add_source", Input).value.strip()
            if not folder:
                error.update("Choose where to create the new EverQuest folder.")
                return
            try:
                provision.check_source(source)
                provision.validate_destination(Path(folder), Path(source))
            except provision.ProvisionError as exc:
                error.update(str(exc))
                return
            self._remember_source(source)
            self.dismiss(
                {"mode": self.PROVISION, "slug": slug, "label": label,
                 "source": source, "destination": folder,
                 "patcher_url": patcher_url, "patcher_exe": patcher_exe}
            )
            return

        if not folder:
            error.update("Choose the EverQuest folder for this server.")
            return
        if not detecteq.is_valid_eq_dir(folder):
            error.update("No eqgame.exe in that folder, so it isn't an EverQuest folder.")
            return
        self.dismiss(
            {"mode": self.BROWSE, "slug": slug, "label": label, "eqpath": folder,
             "patcher_url": patcher_url, "patcher_exe": patcher_exe}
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
        with Grid(id="answers", classes="-pair"):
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
                "redfetch forgets your folder and map choices for it, and it goes back under "
                "Add a server. Nothing on disk is deleted."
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
        with Grid(id="answers", classes="-pair"):
            yield Button(verb, id="delete_confirm", variant="error", action="screen.dismiss(True)")
            yield Button("Cancel", id="delete_cancel", action="screen.dismiss")
