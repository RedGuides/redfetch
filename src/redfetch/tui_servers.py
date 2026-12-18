"""The Servers tab, and the forms that add, rename and remove a server."""
# standard
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

# third-party
from rich.cells import cell_len
from rich.text import Text

# textual framework
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Grid, HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.geometry import Size
from textual.message import Message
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
    BARE_SETUP_ID, PROGRESS_GRADIENT, FolderValue, HintLine, Setting, StatusValue,
    folder_setting, path_tail, pick_clean_source,
)


# How each row of the list reads. The names and paths go in as variables, so their [brackets] stay text.
ROW_MARKUP = {
    "active": "[$success]●[/] [b]$label[/b]  [dim]$eqpath[/dim]",
    "ready": "○ $label  [dim]$eqpath[/dim]",
    "unset": "○ $label  [dim]— not set up[/dim]",
    "available": "[dim]  $label — available[/dim]",
    "setup": "[dim]  $label — setting up[/dim]",
}
# What Enter does to the highlighted row.
ROW_HINT = {
    "active": "This is the active server.",
    "ready": "Enter switches to the highlighted server.",
}
SETS_UP_HINT = "Enter sets up the highlighted server."

# The tab's width from which the active server has a column of its own, and under which names are shortened.
COLUMNS, SNUG = 100, 48
# The narrowest list that has room for a server's folder beside its name.
PATHS = 40

# The Servers tab surfaces the Shortcuts tab's eqhost.txt entry, rather than its own.
EQHOST_SHORTCUT = shortcuts.find_openable("eqhost")
PATCHER_SHORTCUT = shortcuts.find_runnable("patcher")
GUIDE_LABEL = "↗ Setup guide"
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


class ServerRow(NamedTuple):
    """A server in the list, and where it stands: a key of ROW_MARKUP."""

    slug: str
    label: str
    state: str
    eqpath: str = ""


def server_rows(env: str, eq_path: str, setting_up: str = "") -> list[ServerRow]:
    """The client's servers as the list shows them, the bare setup first."""
    active = servers.get_active_server(env)
    bare = config.BARE_SERVER_LABEL
    if active is None:
        rows = [ServerRow(BARE_SETUP_ID, bare, "active", eq_path)]
    else:
        rows = [ServerRow(BARE_SETUP_ID, bare, "ready", servers.generic_eqpath(env))]
    for slug, entry in sorted(servers.list_servers(env).items()):
        label = entry.get("label") or slug  # Tolerate hand-edited entries.
        if slug == active:
            # The active snapshot lags live settings until switch-away.
            rows.append(ServerRow(slug, label, "active", eq_path))
        elif servers.is_server_configured(slug, env):
            rows.append(ServerRow(slug, label, "ready", entry["eqpath"]))
        elif slug == setting_up:
            rows.append(ServerRow(slug, label, "setup"))
        elif servers.is_known_server(slug, env):
            rows.append(ServerRow(slug, label, "available"))
        else:
            rows.append(ServerRow(slug, label, "unset"))
    return rows


def row_prompt(row: ServerRow, width: int) -> Content:
    """The row's line for a list this wide, with the end of its folder's path where there's room."""
    # A cell either side and one for the scrollbar, then the mark, the name and the gap after it.
    room = width - 3 - 4 - cell_len(row.label)
    eqpath = path_tail(row.eqpath, room) if width >= PATHS and room > 4 else ""
    return Content.from_markup(ROW_MARKUP[row.state], label=row.label, eqpath=eqpath)


class ServerList(OptionList):
    """The servers, a line each."""

    rows: tuple[ServerRow, ...] = ()

    def show(self, rows: list[ServerRow], opening: str, *, stay: bool = True) -> None:
        """List the rows, highlighting `opening` unless the highlight can stay on the server it's on."""
        previous = self.highlighted_option.id if stay and self.highlighted_option else None
        self.rows = tuple(rows)
        self.set_options(Option(row_prompt(row, self.size.width), id=row.slug) for row in rows)
        slugs = [row.slug for row in rows]
        keep = previous if previous in slugs else opening
        self.highlighted = slugs.index(keep) if keep in slugs else 0

    @property
    def highlighted_row(self) -> ServerRow | None:
        return None if self.highlighted is None else self.rows[self.highlighted]

    def on_resize(self) -> None:
        for index, row in enumerate(self.rows):
            self.replace_option_prompt_at_index(index, row_prompt(row, self.size.width))


class ServersTab(ScrollableContainer):
    """Manage a multi-server env's servers."""

    HELP = """
    Each server has its own EverQuest folder and maps choice.

    Press Enter to switch. If it says *available*, you'll set it up first.
    """

    def compose(self) -> ComposeResult:
        with VerticalGroup(id="dx9_notice"):
            yield Label("DirectX 9 wasn't detected, which EverQuest needs.")
            with HorizontalGroup():
                yield Link("Get it from Microsoft", url=utils.DX9_INSTALLER_URL, id="dx9_link")
                yield TextButton("Dismiss", id="dx9_dismiss", tooltip="Hide this warning for good.")
        with VerticalGroup(id="servers_body"):
            with VerticalGroup(id="server_browser"):
                with HorizontalGroup(id="server_actions"):
                    yield Label("SERVERS", classes="settings_heading")
                    yield TextButton(
                        "＋ Add",
                        id="server_add",
                        tooltip="Set up a known emu server, or add your own.",
                    )
                    rename = TextButton(
                        "✎ Rename",
                        id="server_rename",
                        tooltip="Rename a custom server. Known server names come from redfetch.",
                    )
                    rename.hint = "Give a custom server another short name."
                    yield rename
                    remove = TextButton(
                        "✕ Remove",
                        id="server_delete",
                        tooltip="Remove a custom server from settings or reset a known one back to available. "
                                "The EverQuest folder is not deleted.",
                    )
                    remove.hint = "Forget a server's settings. Nothing on disk is deleted."
                    yield remove
                yield ServerList(id="server_list")
            with VerticalGroup(id="active_server_panel"):
                yield Label("", id="active_heading", classes="settings_heading")
                # _refresh_buttons sets the buttons' tooltips, and says where each row stands.
                with VerticalGroup(id="active_rows"):
                    # The same setting as the Settings tab's copy: the active server's folder.
                    yield folder_setting(
                        "EverQuest folder", "server_eq_path",
                        short="EverQuest",
                        about="This server's folder, the one with eqgame.exe.",
                        tooltip="The active server's EverQuest directory, the one with eqgame.exe.",
                    )
                    get = Button("⇣ Get", id="server_patcher", compact=True)
                    get.hint = "Download this server's patcher into its folder."
                    run = Button("Run 🩹", id="server_run_patcher", compact=True)
                    run.hint = shortcuts.runnable_hint(PATCHER_SHORTCUT)
                    yield Setting(
                        "Patcher", StatusValue(id="patcher_status"), get, run,
                        id="patcher_row", classes="-status",
                    )
                    allow = Button("Allow", id="server_laa", compact=True)
                    allow.hint = "Let eqgame.exe use up to 4GB of memory."
                    yield Setting(
                        "4GB memory", StatusValue(id="laa_status"), allow,
                        id="laa_row", classes="-status",
                    )
                    # A line of two links under the list, and two rows where the panel has a column.
                    with VerticalGroup(id="server_links"):
                        yield Setting(
                            EQHOST_SHORTCUT.label, StatusValue(id="eqhost_status"),
                            TextButton(EQHOST_SHORTCUT.label, id="server_eqhost"),
                            id="eqhost_row", classes="-status",
                        )
                        guide = TextButton(GUIDE_LABEL, id="server_guide")
                        guide.hint = "Open this server's setup guide in your browser."
                        yield Setting(
                            "Setup guide", StatusValue(id="guide_status"), guide,
                            id="guide_row", classes="-status",
                        )
                # Only visible during a provision, which is the one action long enough to watch.
                with VerticalGroup(id="server_provision"):
                    with HorizontalGroup(id="server_provision_row"):
                        # markup=False: the labels quote server names and paths.
                        yield Label("", id="provision_status", markup=False)
                        yield ProgressBar(
                            total=1.0, show_percentage=False, show_eta=False,
                            id="provision_progress", gradient=PROGRESS_GRADIENT,
                        )
                        yield Button("Cancel", id="provision_cancel", compact=True)
                    yield Label(provision.STEPS_NOTE, id="provision_steps")
        yield HintLine()

    def on_mount(self) -> None:
        for attr in ("is_updating", "interface_running", "current_env", "active_server",
                     "eq_path", "provision_running", "provision_cancellable"):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("patcher_install_running", "laa_enable_running"):
            self.watch(self.app, attr, self._refresh_buttons, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # files may have changed on disk

    def on_resize(self, event: events.Resize) -> None:
        columns = event.size.width >= COLUMNS
        self.set_class(columns, "-columns")
        self.set_class(event.size.width < SNUG, "-snug")
        for row in self.query(Setting):
            row.shorten(self.has_class("-snug"))
        self.query_one("#server_links").set_class(not columns, "-links")
        self.query_one("#server_eqhost", Button).label = "Open" if columns else EQHOST_SHORTCUT.label
        self.query_one("#server_guide", Button).label = "↗ Open" if columns else GUIDE_LABEL
        # The list scrolls by itself, so it gets no more rows than the tab has beside the rest.
        rest = 3 if columns else 8
        self.query_one(ServerList).styles.max_height = max(5, min(20, event.size.height - rest))

    def _highlighted_slug(self) -> str | None:
        row = self.query_one(ServerList).highlighted_row
        return row.slug if row else None

    def _recompute(self) -> None:
        app = self.app
        # Keep Cancel accessible during setup.
        self.disabled = app.is_updating or app.interface_running
        self.query_one("#dx9_notice").display = utils.dx9_notice_wanted()
        self.query_one("#server_provision").display = app.provision_running
        self.query_one("#active_rows").display = not app.provision_running
        self.query_one("#provision_cancel", Button).disabled = not app.provision_cancellable
        if not servers.is_multi_server(app.current_env):
            return
        self.query_one("#server_eq_path", FolderValue).path = app.eq_path
        self._rebuild_list()
        self._refresh_buttons()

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
        # The list opens on the server you're on, and goes to the one being set up.
        opening = setting_up or servers.get_active_server(env) or BARE_SETUP_ID
        self.query_one(ServerList).show(
            server_rows(env, app.eq_path, setting_up), opening, stay=not setting_up)

    def _refresh_row_buttons(self) -> None:
        """Enable Rename and Remove for the highlighted row, and say what Enter does to it."""
        env = self.app.current_env
        server_list = self.query_one(ServerList)
        row = server_list.highlighted_row
        slug = row.slug if row else None
        bare = slug == BARE_SETUP_ID
        known = not bare and servers.is_known_server(slug, env)
        configured = not bare and servers.is_server_configured(slug, env)
        provisioning = self.app.provision_running
        # The bare setup has no entry to rename or delete.
        self.query_one("#server_rename", Button).disabled = provisioning or known or bare
        # Unconfigured known servers have nothing to delete.
        self.query_one("#server_delete", Button).disabled = (
            provisioning or bare or (known and not configured)
        )
        server_list.hint = ROW_HINT.get(row.state, SETS_UP_HINT) if row else ""
        self.query_one(HintLine).describe_focused()

    def _refresh_buttons(self) -> None:
        app = self.app
        self._refresh_row_buttons()
        # Keep the server and its folder fixed while setup runs.
        self.query("#server_list, #server_add, #select_server_eq_path").set(
            disabled=app.provision_running)
        # The panel is the active server's, whichever row is highlighted.
        context = servers.active_server_context(app.current_env)
        heading = (
            f"Setting up {app.provision_label or 'a server'}" if app.provision_running
            else f"Active: {context.label}"
        )
        self.query_one("#active_heading", Label).update(Content(heading.upper()))
        # A server with no patcher or no guide has no row for one.
        self.query_one("#patcher_row").display = bool(context.patcher_url or context.patcher_exe)
        self.query_one("#guide_row").display = bool(context.guide)
        self._refresh_patcher_button(context)
        self._refresh_run_patcher_button()
        self._refresh_eqhost_button()
        self._refresh_laa_button(context)
        self._refresh_guide_button(context)

    def _refresh_patcher_button(self, context: servers.ServerContext) -> None:
        """Enable the patcher button only when the active server has a patcher and it isn't already installed or downloading."""
        button = self.query_one("#server_patcher", Button)
        status = self.query_one("#patcher_status", StatusValue)
        label = context.label
        installed = patcher.is_installed(context)
        if installed:
            status.wordings = (context.patcher_exe, "Installed")
        if patcher.has_download(context):
            downloading = self.app.patcher_install_running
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
        status.wordings = ("Which login server EverQuest uses", "")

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
        """Link the active server's guide if in settings."""
        button = self.query_one("#server_guide", Button)
        button.disabled = not context.guide
        if context.guide:
            button.tooltip = Content(f"Open {context.label}'s setup guide in your browser.")
            site = (urlsplit(context.guide).hostname or "").removeprefix("www.")
            self.query_one("#guide_status", StatusValue).wordings = (site, "")
        else:
            button.tooltip = "This server has no guide, according to my settings.local.toml"

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._refresh_row_buttons()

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
            self._configure_server(slug)
            return
        app.switch_active_server(slug)

    @on(Button.Pressed, "#server_add")
    def handle_add_pressed(self, event: Button.Pressed) -> None:
        self._configure_server()

    def _configure_server(self, slug: str | None = None) -> None:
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

        self.app.push_screen(AddServerScreen(slug), done)

    @on(Button.Pressed, "#server_patcher")
    def handle_patcher_pressed(self, event: Button.Pressed) -> None:
        self.app.install_active_patcher()

    @on(Button.Pressed, "#server_run_patcher")
    def handle_run_patcher_pressed(self, event: Button.Pressed) -> None:
        self.app.run_target(PATCHER_SHORTCUT)

    @on(Button.Pressed, "#server_eqhost")
    def handle_eqhost_pressed(self, event: Button.Pressed) -> None:
        self.app.open_target(EQHOST_SHORTCUT)

    @on(Button.Pressed, "#server_laa")
    def handle_laa_pressed(self, event: Button.Pressed) -> None:
        if not self.app.enable_active_laa():
            # An external file change can invalidate the button without starting a worker.
            self._refresh_buttons()

    @on(Button.Pressed, "#server_guide")
    def handle_guide_pressed(self, event: Button.Pressed) -> None:
        self.app.action_link(servers.active_server_context(self.app.current_env).guide)

    @on(Button.Pressed, "#provision_cancel")
    def handle_provision_cancel_pressed(self, event: Button.Pressed) -> None:
        self.app.cancel_provision()

    @on(Button.Pressed, "#server_rename")
    def handle_rename_pressed(self, event: Button.Pressed) -> None:
        env = self.app.current_env
        slug = self._highlighted_slug()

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
        slug = self._highlighted_slug()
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
                f"{label} reset; it's back in the available list."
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

    def __init__(self, locked: str | None = None) -> None:
        super().__init__()
        # The unconfigured server whose row was selected, if any.
        self._locked = locked
        self._destination_touched = False

    def compose_question(self) -> ComposeResult:
        env = self.app.current_env
        options: list[tuple[str | Text, str]]
        if self._locked:
            options = [(Text(servers.server_label(self._locked, env)), self._locked)]
        else:
            options = [
                (Text(entry.get("label") or slug), slug)
                for slug, entry in sorted(servers.list_servers(env).items())
                if servers.is_known_server(slug, env) and not servers.is_server_configured(slug, env)
            ]
            options.append(("Custom server…", self.CUSTOM))
        provisioning = self._default_mode() == self.PROVISION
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
                yield Button("Add", id="add_confirm", variant="error", compact=True)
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
            yield Button("Rename", id="rename_confirm", variant="error")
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
                "redfetch forgets your folder and map choices for it, and it goes back to the "
                "available list. Nothing on disk is deleted."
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
