"""The Servers tab and its add / rename / delete dialogs."""
# standard
from pathlib import Path

# third-party
from rich.console import detect_legacy_windows
from rich.text import Text

# textual framework
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, ScrollableContainer, VerticalGroup, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widgets import (
    Button, Input, Label, OptionList, ProgressBar, RadioButton, RadioSet, Select,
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
from redfetch.tui_modals import DialogScreen, FolderPicker
from redfetch.tui_widgets import BARE_SETUP_ID, PROGRESS_GRADIENT, pick_clean_source


# Server rows. The names and paths go in as variables, so their [brackets] stay text.
ACTIVE_ROW = "[$success]●[/] [b]$label[/b]  [dim]$eqpath[/dim]"
READY_ROW = "○ $label  [dim]$eqpath[/dim]"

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


class ServersTab(ScrollableContainer):
    """Manage a multi-server env's servers."""

    HELP = """
    Each server has its own EverQuest folder and maps choice.

    Press Enter to switch. If it says *available*, you'll set it up first.
    """

    def compose(self) -> ComposeResult:
        input_verb = "Enter" if detect_legacy_windows() else "Paste"
        with VerticalGroup(id="servers_layout"):
            with HorizontalGroup(id="dx9_notice"):
                yield Label(
                    "DirectX 9 wasn't detected on your computer, which EverQuest needs. "
                    f"[@click=app.link('{utils.DX9_INSTALLER_URL}')]Get it from Microsoft[/]",
                    id="dx9_notice_text",
                )
                yield Button(
                    "Dismiss",
                    id="dx9_dismiss",
                    variant="default",
                    tooltip="Hide this warning for good.",
                )
            with VerticalGroup(id="server_browser", classes="bordertitles") as browser:
                browser.border_title = "Emu servers"
                browser.border_subtitle = "enter to switch"
                yield OptionList(id="server_list")
                # Compact toolbar for the highlighted row
                with HorizontalGroup(id="server_actions"):
                    yield Button(
                        "＋ Add",
                        id="server_add",
                        compact=True,
                        tooltip="Set up a known emu server, or add your own.",
                    )
                    yield Button(
                        "✎ Rename",
                        id="server_rename",
                        compact=True,
                        tooltip="Rename a custom server. Known server names come from redfetch.",
                    )
                    yield Button(
                        "✕ Remove",
                        id="server_delete",
                        compact=True,
                        tooltip="Remove a custom server from settings or reset a known one back to available. "
                                "The EverQuest folder is not deleted.",
                    )
            with VerticalGroup(id="active_server_panel", classes="bordertitles") as panel:
                panel.border_subtitle = "enter to save"
                # _refresh_buttons sets their tooltips.
                with HorizontalGroup(id="server_tools_row"):
                    yield Button("⇣ Get patcher", id="server_patcher", compact=True)
                    yield Button(PATCHER_SHORTCUT.label, id="server_run_patcher", compact=True)
                    yield Button(EQHOST_SHORTCUT.label, id="server_eqhost", compact=True)
                    yield Button("Allow 4GB Memory", id="server_laa", compact=True)
                    yield Button("↗ Setup guide", id="server_guide", compact=True)
                # Only visible during a provision, which is the one action long enough to watch.
                with HorizontalGroup(id="server_provision_row"):
                    # markup=False: the labels quote server names and paths.
                    yield Label("", id="provision_status", markup=False)
                    yield ProgressBar(
                        total=1.0, show_eta=False, id="provision_progress",
                        gradient=PROGRESS_GRADIENT,
                    )
                    yield Button("Cancel", id="provision_cancel", variant="error", compact=True)
                # The same setting as the Settings tab's copy: the active server's folder.
                with HorizontalGroup(id="server_eq_path_row"):
                    yield Button(
                        "EverQuest Folder…",
                        id="server_select_eq_path",
                        compact=True,
                        action="app.select_directory('server_eq_path_input')",
                        tooltip="The active server's EverQuest directory, the one with eqgame.exe.",
                    )
                    yield Input(
                        placeholder=f"{input_verb} the active server's EverQuest directory",
                        id="server_eq_path_input",
                        compact=True,
                        tooltip="The active server's EverQuest directory, the one with eqgame.exe.",
                    )

    def on_mount(self) -> None:
        for attr in ("is_updating", "interface_running", "current_env", "active_server",
                     "eq_path", "provision_running", "provision_cancellable"):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("patcher_install_running", "laa_enable_running"):
            self.watch(self.app, attr, self._refresh_buttons, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # files may have changed on disk

    def _highlighted_slug(self) -> str | None:
        option = self.query_one("#server_list", OptionList).highlighted_option
        return option.id if option else None

    def _recompute(self) -> None:
        app = self.app
        # Keep Cancel accessible during setup.
        self.disabled = app.is_updating or app.interface_running
        self.query_one("#dx9_notice").display = utils.dx9_notice_wanted()
        self.query_one("#server_provision_row").display = app.provision_running
        self.query_one("#provision_cancel", Button).disabled = not app.provision_cancellable
        if not servers.is_multi_server(app.current_env):
            return
        self.query_one("#server_eq_path_input", Input).value = app.eq_path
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
        option_list = self.query_one("#server_list", OptionList)
        previous = self._highlighted_slug()
        listed = servers.list_servers(env)
        active = servers.get_active_server(env)

        def row(slug: str, markup: str, label: str, eqpath: str = "") -> Option:
            return Option(Content.from_markup(markup, label=label, eqpath=eqpath), id=slug)

        bare_label = config.BARE_SERVER_LABEL
        if active is None:
            rows = [row(BARE_SETUP_ID, ACTIVE_ROW, bare_label, app.eq_path)]
        else:
            rows = [row(BARE_SETUP_ID, READY_ROW, bare_label, servers.generic_eqpath(env))]
        for slug, entry in sorted(listed.items()):
            label = entry.get("label") or slug  # Tolerate hand-edited entries.
            if slug == active:
                # The active snapshot lags live settings until switch-away.
                rows.append(row(slug, ACTIVE_ROW, label, app.eq_path))
            elif servers.is_server_configured(slug, env):
                rows.append(row(slug, READY_ROW, label, entry["eqpath"]))
            elif servers.is_known_server(slug, env):
                rows.append(row(slug, "[dim]  $label — available[/dim]", label))
            else:
                rows.append(row(slug, "○ $label  [dim]— not set up[/dim]", label))
        option_list.set_options(rows)
        slugs = [option.id for option in rows]
        if previous in slugs:
            option_list.highlighted = slugs.index(previous)
        else:
            # highlight the active server on first view
            option_list.highlighted = slugs.index(active) if active in slugs else 0

    def _refresh_row_buttons(self) -> None:
        """Enable Rename and Remove for the highlighted row."""
        env = self.app.current_env
        slug = self._highlighted_slug()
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

    def _refresh_buttons(self) -> None:
        self._refresh_row_buttons()
        # Keep the server and its folder fixed while setup runs.
        self.query("#server_list, #server_add, #server_select_eq_path, #server_eq_path_input").set(
            disabled=self.app.provision_running)
        # The panel is the active server's, whichever row is highlighted.
        context = servers.active_server_context(self.app.current_env)
        self.query_one("#active_server_panel").border_title = Content(
            f"Active server: {context.label}"
        )
        self._refresh_patcher_button(context)
        self._refresh_run_patcher_button()
        self._refresh_eqhost_button()
        self._refresh_laa_button(context)
        self._refresh_guide_button(context)

    def _refresh_patcher_button(self, context: servers.ServerContext) -> None:
        """Enable the patcher button only when the active server has a patcher and it isn't already installed or downloading."""
        button = self.query_one("#server_patcher", Button)
        label = context.label
        if patcher.has_download(context):
            downloading = self.app.patcher_install_running
            enabling = self.app.laa_enable_running
            installed = patcher.is_installed(context)
            button.disabled = installed or self.app.server_files_busy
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
        elif context.patcher_exe:
            # A patcher the user already has (from the client, or a friend): nothing to fetch.
            button.tooltip = Content(
                f"No download link for the {label} patcher: put {context.patcher_exe} "
                "in its EverQuest folder yourself."
            )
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
        if not shortcuts.openable_available(EQHOST_SHORTCUT):
            button.disabled = True
            button.tooltip = "No eqhost.txt in this server's EverQuest folder."
            return
        button.disabled = self.app.provision_running
        button.tooltip = Content(shortcuts.openable_tooltip(EQHOST_SHORTCUT))

    def _refresh_laa_button(self, context: servers.ServerContext) -> None:
        """Enable the 4GB button only when eqgame lacks the flag."""
        button = self.query_one("#server_laa", Button)
        info = laa.status(context.eqpath)
        button.disabled = self.app.server_files_busy or info.state is not laa.LaaState.OFF
        if self.app.laa_enable_running:
            button.tooltip = "Setting the 4GB flag on eqgame.exe..."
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
        # Alive during a provision: a web page is worth reading while the copy runs.
        button.disabled = not context.guide
        if context.guide:
            button.tooltip = Content(f"Open {context.label}'s setup guide in your browser.")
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

    @on(Input.Submitted, "#server_eq_path_input")
    def handle_eq_path_submitted(self, event: Input.Submitted) -> None:
        self.app.handle_input_update(event.input.id, event.input.value.strip())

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
        """Open the Add dialog. Given a row's slug, set up that server and switch to it."""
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


class AddServerScreen(DialogScreen[dict | None]):
    """Collect a server: an existing EverQuest folder, or a new one from a clean RoF2 copy."""

    CUSTOM = "__custom__"
    BROWSE = "browse"
    PROVISION = "provision"
    BINDINGS = [("escape", "dismiss", "Cancel")]

    def __init__(self, locked: str | None = None) -> None:
        super().__init__()
        # The unconfigured server whose row was selected, if any.
        self._locked = locked
        self._destination_touched = False

    def compose(self) -> ComposeResult:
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
        with VerticalGroup(classes="dialog_box"):
            yield Label("Add an emu server", classes="dialog_title")
            # can_focus=False, or the scroll container steals the dialog's opening focus.
            with VerticalScroll(id="server_dialog_body", can_focus=False):
                yield Select[str](options, id="add_known", allow_blank=False,
                                  value=options[0][1], disabled=bool(self._locked))
                yield Input(placeholder="Name (e.g. The Grind)", id="add_label", classes="custom_only")
                yield Input(placeholder="Short name: a-z 0-9 - _ (e.g. thegrind)", id="add_slug",
                            classes="custom_only")
                with RadioSet(id="add_mode"):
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
                                id="add_source")
                    yield Button("Browse", id="add_source_browse", variant="default")
                # _sync_mode names it: the same box is a destination or an existing folder.
                yield Label("", id="add_folder_label")
                with HorizontalGroup(id="add_folder_row"):
                    yield Input(placeholder="EverQuest folder for this server", id="add_folder")
                    yield Button("Browse", id="add_browse", variant="default")
                yield Input(placeholder="Patcher download link (optional, needs the file name)",
                            id="add_patcher_url", classes="custom_only")
                yield Input(placeholder="Patcher file name (optional, e.g. ThePatcher.exe)",
                            id="add_patcher_exe", classes="custom_only")
            # markup=False: these errors quote what the user typed, brackets and all.
            yield Label("", id="server_dialog_error", markup=False)
            with HorizontalGroup(id="server_dialog_buttons"):
                yield Button("Add", id="add_confirm", variant="primary")
                yield Button("Cancel", id="add_cancel", variant="default", action="screen.dismiss")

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
        provisioning = self._is_provision()
        self.query(".custom_only").set(display=self._is_custom())
        self.query(".provision_only").set(display=provisioning)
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


class RenameServerScreen(DialogScreen[str | None]):
    """Rename a custom server."""

    BINDINGS = [("escape", "dismiss", "Cancel")]

    def __init__(self, slug: str) -> None:
        super().__init__()
        self._slug = slug

    def compose(self) -> ComposeResult:
        with VerticalGroup(classes="dialog_box"):
            yield Label(f"Rename '{self._slug}'", classes="dialog_title", markup=False)
            yield Input(placeholder="New short name: a-z 0-9 - _", id="rename_slug")
            # markup=False: validate_server_slug quotes the raw slug the user typed.
            yield Label("", id="server_dialog_error", markup=False)
            with HorizontalGroup(id="server_dialog_buttons"):
                yield Button("Rename", id="rename_confirm", variant="primary")
                yield Button("Cancel", id="rename_cancel", variant="default", action="screen.dismiss")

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


class ConfirmDeleteServerScreen(DialogScreen[bool | None]):
    """Confirm a server reset or deletion."""

    BINDINGS = [("escape", "dismiss", "Cancel")]

    def __init__(self, label: str, *, known: bool, is_active: bool) -> None:
        super().__init__()
        self._label = label
        self._known = known
        self._is_active = is_active

    def compose(self) -> ComposeResult:
        if self._known:
            message = (
                f"Reset {self._label}? redfetch forgets your folder and map choices for it, "
                "and it goes back to the available list. Nothing on disk is deleted."
            )
        else:
            message = (
                f"Remove {self._label}? Its settings are removed from settings.local.toml. "
                "Nothing on disk is deleted."
            )
        if self._is_active:
            message += f"\n\nThis is your active server, so you'll switch to {config.BARE_SERVER_LABEL}."
        with VerticalGroup(classes="dialog_box"):
            yield Label(message, classes="dialog_title", markup=False)
            with HorizontalGroup(id="server_dialog_buttons"):
                yield Button("Reset" if self._known else "Remove", id="delete_confirm", variant="error",
                             action="screen.dismiss(True)")
                yield Button("Cancel", id="delete_cancel", variant="default", action="screen.dismiss")
