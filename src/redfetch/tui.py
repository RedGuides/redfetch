# standard
import asyncio
import os
import sys
import threading
import traceback
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path

# third-party
import httpx
from dynaconf import ValidationError

# textual framework
from textual import work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.command import Hit, Hits, Provider
from textual.content import Content
from textual.widgets import Footer, Button, ContentSwitcher, Input, Label, Select, TabbedContent, TabPane
from textual.reactive import reactive
from textual.worker import WorkerState, WorkerFailed, get_current_worker
from textual.screen import Screen
from textual.signal import Signal
from textual.widget import Widget

# local
from redfetch import detecteq
from redfetch import store
from redfetch import api
from redfetch import auth
from redfetch import config
from redfetch import net
from redfetch import patcher
from redfetch import post_update
from redfetch import provision
from redfetch import utils
from redfetch import meta
from redfetch import servers
from redfetch import sync
from redfetch import shortcuts
from redfetch import laa
from redfetch.sync_types import ExecutionPlan, SyncEvent, SyncOutcome
from redfetch.runtime_errors import display_fatal_error
from redfetch.tui_fetch import TROUBLE, FetchTab, can_update, fetch_layout
from redfetch.tui_log import LogPanel, PrintCapturingLog
from redfetch.tui_modals import EQFolderScreen, MapsScreen, UninstallScreen, _TuiPostUpdate
from redfetch.tui_server_setup import ServerSetup
from redfetch.tui_servers import ProvisionProgress, ServersTab
from redfetch.tui_settings import ACCOUNT_LINKS, SettingsTab
from redfetch.tui_shortcuts import ShortcutsTab
from redfetch.tui_widgets import BARE_SETUP_ID, BUSY_MESSAGE, ClientHeader, ItemHelpPanel, Notice, ServerSelect

# dev mode, from root dir: "hatch shell dev", then "textual run --dev .\src\redfetch\main.py"

MEDIUM, WIDE = 64, 108
FOOTER_MIN_WIDTHS = {
    "start_interface": MEDIUM,
    "stop_interface": MEDIUM,
    "cycle_theme": MEDIUM,
    "focus_search": 100,
    "back": 68,
}
MAX_LOGGED_NAMES = 10


def _startup_update_summary(execution_plan: ExecutionPlan) -> tuple[int, str]:
    """Return the pending download count and startup log summary."""
    downloads = [a for a in execution_plan.actions.values() if a.action == "download"]
    count = len(downloads)
    if not count:
        nothing = execution_plan.nothing_installed()
        return 0, sync.NOTHING_TO_UPDATE if nothing else "Watched resources are up to date."
    verb = "update" if any(action.reason == "outdated" for action in downloads) else "download"
    s = "" if count == 1 else "s"
    vvmq_id = utils.get_current_vvmq_id()
    downloads.sort(key=lambda action: action.resource_id != vvmq_id)  # Very Vanilla MQ first
    listed = [action.title or action.resource_id for action in downloads[:MAX_LOGGED_NAMES]]
    if count > MAX_LOGGED_NAMES:
        listed.append(f"and {count - MAX_LOGGED_NAMES} more")
    return count, "\n".join(
        [f"{count} resource{s} will {verb} if you press the big button:", *(f"  {name}" for name in listed)]
    )


class AppTabs(TabbedContent):
    def on_resize(self) -> None:
        self.app.fetch_layout = fetch_layout(self.get_child_by_type(ContentSwitcher).size)

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        """Update help even when focus stays on the tab bar."""
        self.HELP = event.pane.children[0].HELP
        for panel in self.screen.query(ItemHelpPanel):
            panel.refresh_help()
        if self.app.making_server_folder:
            self.app.refresh_bindings()  # Back is only for the Servers tab


class RoomyFooter(Footer):
    """Hide shortcuts in narrow windows without disabling their bindings."""

    def compose(self) -> ComposeResult:
        for key in super().compose():
            key.display = self._has_room(key)
            yield key

    def on_resize(self) -> None:
        self.compact = self.app.size.width < WIDE
        for key in self.query("FooterKey"):
            key.display = self._has_room(key)

    def _has_room(self, key: Widget) -> bool:
        return self.app.size.width >= FOOTER_MIN_WIDTHS.get(key.action, 0)


class RedfetchCommands(Provider):
    """Search the active client's shortcuts and servers, or paste a resource URL or ID."""

    async def search(self, query: str) -> Hits:
        app = self.app
        assert isinstance(app, Redfetch)
        if self.screen is not app.default_screen or app.updates_busy:
            return

        matcher = self.matcher(query)
        if can_update(app) and (query.isdigit() or "//" in query):
            try:
                resource_id = utils.parse_resource_id(query)
            except ValueError:
                return  # No hit for a partial URL or a discussion thread.
            # An ID is an exact match even when it also matches a title like "Upgrade to level 2".
            yield Hit(
                matcher.match(query),
                f"Update resource {resource_id}",
                partial(app.handle_update_resource_id, resource_id),
                help=f"Update just this resource for {config.ENVS[app.current_env]}",
            )

        if not app.settings_busy and servers.is_multi_server(app.current_env):
            select = app.query_one(ServerSelect)
            for label, slug in select.server_rows:
                title = f"Switch to {label}"
                if slug != select.value and (score := matcher.match(title)):
                    # Server names like PEQ [TAKP] are text, not markup.
                    yield Hit(
                        score,
                        Content(title),
                        partial(app.handle_server_selected, slug),
                        help="Change the active RoF2 server",
                    )

        requested_verb = query.partition(" ")[0].lower()
        for entry in (*shortcuts.RUNNABLES, *shortcuts.OPENABLES):
            verb = "Run" if isinstance(entry, shortcuts.Runnable) else "Open"
            if requested_verb in ("run", "open") and requested_verb != verb.lower():
                continue
            title = f"{verb} {entry.label.rpartition(' ')[0]}"
            if isinstance(entry, shortcuts.Openable) and entry.filename is None:
                title += " folder"
            names = (entry.key, *entry.aliases)
            score = max(matcher.match(title), *(matcher.match(f"{verb} {key}") for key in names))
            if not score:
                continue
            if isinstance(entry, shortcuts.Runnable):
                if (
                    sys.platform != "win32"
                    or not shortcuts.runnable_visible(entry)
                    or not shortcuts.runnable_available(entry)
                ):
                    continue
                callback = partial(app.run_target, entry)
            else:
                if not shortcuts.openable_available(entry):
                    continue
                callback = partial(app.open_target, entry)
            yield Hit(score, matcher.highlight(title), callback, help=entry.tooltip)


class Redfetch(App):
    """The main Redfetch application."""

    # Reactive state: neutral defaults here, real values from __init__ and the startup workers
    interface_running: reactive[bool] = reactive(False, bindings=True)
    is_updating: reactive[bool] = reactive(False)
    progress_total: reactive[int] = reactive(0)
    progress_done: reactive[int] = reactive(0)
    progress_title: reactive[str] = reactive("")
    mq_down: reactive[bool | None] = reactive(None)
    trouble: reactive[str] = reactive("")  # Connection or server error from the last check or update.
    download_folder: reactive[str] = reactive("")
    eq_path: reactive[str] = reactive("")
    current_env: reactive[str] = reactive("")
    # Active server slug on a multi-server env, else None. Setting it always refreshes the tabs.
    active_server: reactive[str | None] = reactive(None, always_update=True)
    username: reactive[str] = reactive("")
    is_level_2: reactive[bool | None] = reactive(None)
    # None means the download count is unknown, not zero.
    update_count: reactive[int | None] = reactive(None)
    nothing_installed: reactive[bool] = reactive(False)
    counting: reactive[bool] = reactive(False)
    watched_flash: reactive[str | None] = reactive(None)
    fetch_layout: reactive[str] = reactive("card", init=False)

    patcher_install_running: reactive[bool] = reactive(False)
    laa_enable_running: reactive[bool] = reactive(False)
    provision_running: reactive[bool] = reactive(False, bindings=True)
    provision_cancellable: reactive[bool] = reactive(False)
    provision_label = provision_slug = ""
    making_server_folder: reactive[bool] = reactive(False, bindings=True)
    server_files_eqpath = ""  # Target of the current patcher install or 4GB change
    _provision_cancel: threading.Event

    # True while the post-update prompts are up
    _offer_active: reactive[bool] = reactive(False)

    TITLE = "redfetch"
    CSS_PATH = "tui.tcss"
    COMMANDS = App.COMMANDS | {RedfetchCommands}
    UPDATE_GROUP = "update_group"
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (MEDIUM, "-medium"), (WIDE, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-tiny"), (18, "-short"), (40, "-tall")]

    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+s", "cycle_env", "Client"),
        Binding(
            "ctrl+r",
            "start_interface",
            "RG.com interface",
            tooltip="Download resources while you browse redguides.com.",
        ),
        Binding(
            "ctrl+r",
            "stop_interface",
            "Stop interface",
            tooltip="Other buttons are disabled until you stop the interface.",
        ),
        ("ctrl+f", "focus_search", "Search log"),
        ("ctrl+t", "cycle_theme", "Theme"),
        ("escape", "back", "Back"),
    ]

    def __init__(self) -> None:
        super().__init__()
        # Hints and tooltips can change without a focus event.
        self.hints_changed_signal = Signal[None](self, "hints-changed")
        # Titles of the downloads under way, by resource ID.
        self._downloading: dict[str, str] = {}
        # Set before compose: the tabs read these, and widgets with a CSS transition miss a later theme.
        self.set_reactive(Redfetch.current_env, config.settings.ENV)
        self.load_env_state()
        self.theme = config.settings.THEME

    def compose(self) -> ComposeResult:
        # Compose tabs before the notice and header so they get initial focus.
        with AppTabs():
            with TabPane("Fetch", id="fetch"):
                yield FetchTab(id="fetch_scroll")

            with TabPane("Log", id="log"):
                yield LogPanel(id="log_panel")

            with TabPane("Shortcuts", id="shortcuts"):
                yield ShortcutsTab(id="shortcuts_scroll")

            with TabPane("Servers", id="servers"):
                yield ServersTab(id="servers_scroll")

            with TabPane("Settings", id="settings"):
                yield SettingsTab(id="settings_scroll")
        yield Notice(
            "redfetch looks better in Windows Terminal",
            "Show me how",
            utils.WINDOWS_TERMINAL_GUIDE_URL,
            utils.dismiss_terminal_offer,
            id="terminal_notice",
        )
        yield ClientHeader()
        yield RoomyFooter()

    def on_mount(self) -> None:
        self.query_one("#terminal_notice").display = utils.terminal_offer_wanted()
        env = self.current_env
        lines = [
            f"redfetch v{meta.get_current_version()} allows you to download resources from RedGuides, and more.",
            "It is not affiliated with or endorsed by EverQuest or its owners.",
            "Client: " + config.ENVS[env],
        ]
        if servers.is_multi_server(env):
            active = self.active_server
            lines.append("Server: " + (servers.server_label(active, env) if active else config.BARE_SERVER_LABEL))
        for log in self.query(PrintCapturingLog):
            log.write("".join(f"{line}\n" for line in lines))

        self.apply_servers_tab_visibility()
        self.load_startup_status()
        self.check_mq_status_worker()
        self._offer_eq_folder()

    @property
    def updates_busy(self) -> bool:
        return self.is_updating or self.provision_running

    @property
    def settings_busy(self) -> bool:
        return self.updates_busy or self.interface_running

    @property
    def server_files_busy(self) -> bool:
        # The patcher and the 4GB change can both replace eqgame.exe.
        return self.settings_busy or self.patcher_install_running or self.laa_enable_running

    @property
    def can_cancel_update(self) -> bool:
        # Clearing the cache also sets is_updating, but isn't a cancellable download.
        return (
            self.is_updating
            and not self._offer_active
            and any(w.group == self.UPDATE_GROUP and w.is_running and not w.is_cancelled for w in self.workers)
        )

    def _handle_exception(self, error: Exception) -> None:
        """Show pyapp users a MessageBox when Textual crashes fatally."""
        # Textual may raise WorkerFailed wrappers; show the underlying error when available.
        root_error = getattr(error, "error", error) if isinstance(error, WorkerFailed) else error

        # Avoid repeated dialogs if follow-on exceptions happen during shutdown.
        if not self._exit and not getattr(self, "_fatal_dialog_shown", False):
            self._fatal_dialog_shown = True
            display_fatal_error(root_error)

        super()._handle_exception(error)

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        """Add Redfetch-specific commands to the command palette."""
        yield from super().get_system_commands(screen)
        if screen is not self.default_screen:
            return

        if self.can_cancel_update:
            yield SystemCommand("Cancel update", "Stop the current update", self.cancel_update)
        if can_update(self):
            yield SystemCommand("Update", "Update all watched & special resources", self.handle_update_watched)
            if not self.counting:
                yield SystemCommand(
                    "Check for updates",
                    "Refresh the update count without downloading",
                    partial(self.load_startup_status, refresh=True),
                )
            if self.query_one("#fetch_single").display:
                yield SystemCommand(
                    "Update one resource",
                    "Update the ID or URL entered on Fetch",
                    self.handle_update_resource_id,
                    discover=False,
                )
        if not self.settings_busy:
            for env, label in config.ENVS.items():
                if env != self.current_env:
                    yield SystemCommand(
                        f"Switch to {label}",
                        "Change the game client",
                        partial(self.switch_client, env),
                        discover=False,
                    )
            if sys.platform == "win32":
                yield SystemCommand(
                    "Detect EverQuest folder",
                    "Find EverQuest on this PC",
                    self.action_detect_eq_folder,
                    discover=False,
                )
        if self.interface_running:
            yield SystemCommand(
                "Stop RedGuides interface",
                "Stop downloading from redguides.com",
                self.action_stop_interface,
            )
        elif not self.provision_running:
            yield SystemCommand(
                "Start RedGuides interface",
                "Download resources while you browse redguides.com",
                self.action_start_interface,
            )
        for _, _, name, url, about in ACCOUNT_LINKS:
            yield SystemCommand(name, about.rstrip("."), partial(self.action_link, url), discover=True)
        yield SystemCommand(
            "Copy log",
            "Copy the entire log to your clipboard",
            self.action_copy_log,
            discover=False,
        )
        yield SystemCommand(
            "Clear log",
            "Clear all text from the log",
            self.action_clear_log,
            discover=False,
        )
        yield SystemCommand(
            "Open RedGuides",
            "Open the RedGuides website",
            partial(self.action_link, net.BASE_URL),
            discover=False,
        )
        if not self.is_level_2:
            yield SystemCommand(
                "Upgrade to level 2",
                "Upgrade your RedGuides account to level 2",
                partial(self.action_link, utils.SIGNUP_URL),
                discover=False,
            )

    #
    # Watchers
    #

    def watch_current_env(self, new: str) -> None:
        """Load the new client's settings, server and theme."""
        config.switch_environment(new)

        self.load_env_state()
        self.apply_servers_tab_visibility()

        self.theme = config.settings.from_env(new).THEME

        self.check_mq_status_worker()
        self.notify(f"Client: {config.ENVS[new]}")

    def watch_theme(self, theme: str) -> None:
        """Save theme preference when it changes."""
        if theme != config.settings.THEME:
            try:
                config.update_setting(["THEME"], theme)
            except Exception as e:
                self.notify(f"Failed to save theme preference: {e}", severity="error", markup=False)

    def watch_fetch_layout(self, layout: str) -> None:
        """Hide the Log and Shortcuts tabs while Fetch shows their content."""
        tabbed = self.query_one(TabbedContent)
        for tab, on_fetch in (("shortcuts", layout != "card"), ("log", layout == "full")):
            if not on_fetch:
                tabbed.show_tab(tab)
                continue
            if tabbed.active == tab:
                tabbed.active = "fetch"
            tabbed.hide_tab(tab)

    #
    # Action handlers
    #

    def action_show_help_panel(self) -> None:
        """Show our help panel instead of Textual's."""
        if not self.screen.query(ItemHelpPanel):
            self.screen.mount(ItemHelpPanel())

    def action_link(self, href: str) -> None:
        """Open a URL in the default browser."""
        self.open_url(href)

    def action_show_tab(self, tab: str) -> None:
        self.query_one(TabbedContent).active = tab

    def action_cycle_env(self) -> None:
        """Cycle to the next client; its active server resumes as-is."""
        order = tuple(config.ENVS)
        self.switch_client(order[(order.index(self.current_env) + 1) % len(order)])

    def switch_client(self, env: str) -> None:
        if self.settings_busy:
            self.notify(BUSY_MESSAGE, severity="warning")
            return
        self.current_env = env

    def action_focus_search(self) -> None:
        """Focus the search box on Fetch or the Log tab."""
        on_fetch = self.fetch_layout == "full"
        self.query_one(TabbedContent).active = "fetch" if on_fetch else "log"
        self.query_one("#log_band" if on_fetch else "#log_panel", LogPanel).focus_search()

    def action_back(self) -> None:
        """Return to the server folder options."""
        self.query_one(ServerSetup).making = False

    def action_cycle_theme(self) -> None:
        """Cycle to the next theme."""
        themes = list(self.available_themes)
        self.theme = themes[(themes.index(self.theme) + 1) % len(themes)]
        self.notify(f"Theme changed to: {self.theme}")

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "start_interface" and (self.interface_running or self.provision_running):
            return False
        if action == "stop_interface" and not self.interface_running:
            return False
        if action == "back" and not (self.making_server_folder and self.query_one(TabbedContent).active == "servers"):
            return False
        return True

    def refresh_bindings(self) -> None:
        # Workers can finish after the last screen closes.
        if self.is_running:
            super().refresh_bindings()

    #
    # Folders
    #

    def set_dl_path(self, path: str) -> None:
        try:
            config.update_setting(["DOWNLOAD_FOLDER"], path, env=self.current_env)
        except ValidationError as e:
            self.notify(f"Invalid download folder: {e}", severity="error", markup=False)
            return
        self.download_folder = path
        self.forget_update_count()
        self.notify("Download folder updated")
        if detecteq.is_valid_eq_dir(path):
            self.notify(
                "Heads up: eqgame.exe is in this folder, so it looks like your EverQuest folder. That's a bad place for downloads.",
                severity="warning",
            )
        self._notify_next_sync()

    def set_eq_path(self, path: str) -> None:
        """Save the EverQuest folder, if eqgame.exe is in it."""
        folder = detecteq.resolve_eq_dir(path)
        if not folder:
            self.notify(
                f"Invalid EverQuest folder: eqgame.exe not found. {detecteq.FIND_FOLDER_TIP}",
                severity="error",
            )
            return
        try:
            config.update_setting(["EQPATH"], folder, env=self.current_env)
        except ValidationError as e:
            self.notify(f"Invalid EverQuest folder: {e}", severity="error", markup=False)
            return
        self.eq_path = folder
        self.forget_update_count()
        self.notify("EverQuest folder updated")
        other = detecteq.other_client(folder, self.current_env)
        if other:
            self.notify(
                f"That looks like a {other} folder, and you're on {config.ENVS[self.current_env]}.",
                severity="warning",
            )
        self._notify_next_sync()
        self._offer_maps()

    def set_clean_source(self, path: str) -> None:
        try:
            provision.set_clean_source(path)
        except provision.ProvisionError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        self.notify("RoF2 copy updated")

    def set_vvmq_path(self, path: str) -> None:
        """Set the Very Vanilla MQ folder. An empty path restores the default."""
        vvmq_id = utils.get_current_vvmq_id()
        try:
            config.update_setting(["SPECIAL_RESOURCES", vvmq_id, "custom_path"], path, env=self.current_env)
        except ValidationError as e:
            self.notify(f"Invalid Very Vanilla MQ folder: {e}", severity="error", markup=False)
            return
        self.forget_update_count()
        self.notify("Very Vanilla MQ folder updated" if path else "Very Vanilla MQ folder back to the default")
        if detecteq.is_valid_eq_dir(path):
            self.notify(
                "Heads up: eqgame.exe is in this folder, so it looks like your EverQuest folder. MacroQuest shouldn't live inside EverQuest.",
                severity="warning",
            )
        self._notify_next_sync()

    @work(exit_on_error=False)  # not worth closing the app over
    async def _offer_eq_folder(self) -> None:
        """Ask once about EverQuest folders that startup found but wasn't sure of."""
        env = self.current_env
        candidates = await asyncio.to_thread(detecteq.search, env)
        if not candidates:
            return
        answer = await self.push_screen_wait(
            EQFolderScreen(
                f"Is one of these your {config.ENVS[env]} EverQuest folder?",
                candidates,
                can_decline=True,
            )
        )
        if answer == EQFolderScreen.DECLINED:
            detecteq.decline(env, candidates)
        elif answer:
            self.set_eq_path(answer)

    def _offer_maps(self) -> None:
        """Offer maps to a level 1 member, once per client."""
        if self.is_level_2 is not False or self.is_updating or not utils.maps_offer_wanted():
            return
        self.push_screen(MapsScreen(), self._maps_offer_answered)

    def _maps_offer_answered(self, choice: str | None) -> None:
        utils.dismiss_maps_offer()
        if choice:
            self.update_eq_maps_settings(choice)
            self.load_env_state()
            self.load_startup_status()  # Include the selected maps in the download count.

    @work(exclusive=True, group="detect_eq_group")
    async def action_detect_eq_folder(self) -> None:
        """List the EverQuest folders on this PC, to set or replace the one in use."""
        env = self.current_env
        candidates = await asyncio.to_thread(detecteq.detect, env)
        if not candidates:
            found = "No other EverQuest folder found." if self.eq_path else "EverQuest wasn't found."
            self.notify(f"{found} Start EverQuest, then press Detect again.", severity="warning")
            return
        folder = await self.push_screen_wait(
            EQFolderScreen(f"Which is your {config.ENVS[env]} EverQuest folder?", candidates)
        )
        if folder:
            self.set_eq_path(folder)

    def update_selected_directory(self, selected_path: Path | None, setter: Callable[[str], None]) -> None:
        if selected_path:
            setter(str(selected_path))

    def _notify_next_sync(self) -> None:
        if self.is_updating:
            return
        self.notify(f"This takes effect on {config.ENVS[self.current_env]}'s next update.")

    #
    # Settings updaters
    #

    def auto_run_vvmq(self) -> str:
        """Whether Very Vanilla MQ starts after an update: "ask", "always" or "never"."""
        return config.normalize_tristate(config.settings.from_env(self.current_env).get("AUTO_RUN_VVMQ"))

    def handle_toggle_auto_run_vvmq(self, start: bool) -> None:
        config.update_setting(["AUTO_RUN_VVMQ"], "always" if start else "never", env=self.current_env)
        will = "will" if start else "won't"
        self.notify(f"Very Vanilla MQ {will} start after updates.")

    def update_eq_maps_settings(self, selected_value) -> None:
        utils.set_eq_maps(selected_value)
        self.forget_update_count()

        labels = {value: label for label, value in config.MAPS_CHOICES}
        if selected_value in labels:
            self.notify(f"Maps: {labels[selected_value]}")
        else:
            self.notify("Maps: none")

    def get_current_eq_maps_value(self) -> str:
        if not self.eq_path:
            return Select.NULL
        return utils.get_eq_maps_status() or Select.NULL

    #
    # Server handling (emu multipath)
    #

    def apply_servers_tab_visibility(self) -> None:
        """Show the Servers tab only for multi-server clients."""
        tabbed = self.query_one(TabbedContent)
        if servers.is_multi_server(self.current_env):
            tabbed.show_tab("servers")
        else:
            tabbed.hide_tab("servers")

    def load_env_state(self) -> None:
        """Load the current client's folders and active server."""
        env = self.current_env
        settings_for_env = config.settings.from_env(env)
        self.eq_path = settings_for_env.EQPATH or ""
        self.download_folder = settings_for_env.DOWNLOAD_FOLDER or ""
        self.forget_update_count()
        self.watched_flash = None
        active = servers.get_active_server(env) if servers.is_multi_server(env) else None
        # Set this last: its watchers refresh the tabs.
        self.active_server = active

    def forget_update_count(self) -> None:
        """Invalidate the download count after a client, server or settings change."""
        self.update_count = None
        self.nothing_installed = False

    def switch_active_server(self, slug: str) -> None:
        if slug == servers.get_active_server(self.current_env):
            # Ignore mount-time events for the already-active server.
            return
        self._switch_server(partial(servers.switch_server, slug), slug)

    def switch_to_bare_setup(self, env: str) -> None:
        """Leave the active server for the client's own setup."""
        self._switch_server(partial(servers.switch_to_generic, env), None)

    def _switch_server(self, switch: Callable[[], list[str]], slug: str | None) -> None:
        if self.settings_busy:
            return
        try:
            notices = switch()
        except ValueError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        for notice in notices:
            self.notify(notice, severity="warning", markup=False)
        self.load_env_state()
        label = servers.server_label(slug, self.current_env) if slug else config.BARE_SERVER_LABEL
        self.notify(f"Server: {label}", markup=False)  # labels are free text

    def install_patcher(self, context: servers.ServerContext) -> None:
        """Fetch a server's own patcher into its EverQuest folder."""
        if self.server_files_busy:
            return
        self.server_files_eqpath = context.eqpath
        self.patcher_install_running = True
        self.notify(f"Downloading the {context.label} patcher…", markup=False)
        self._install_patcher_worker(context)

    @work
    async def _install_patcher_worker(self, context: servers.ServerContext) -> None:
        try:
            await patcher.install(context)
        except patcher.PatcherError as exc:
            # The message interpolates a free-text server label.
            self.notify(str(exc), severity="error", markup=False)
        except Exception as exc:
            print(f"Error in _install_patcher_worker: {exc}")
            self.notify("Couldn't download the patcher.", severity="error")
        else:
            self.notify(
                f"The {context.label} patcher is installed in its EverQuest folder.",
                markup=False,
            )
        finally:
            self.patcher_install_running = False

    def enable_laa(self, context: servers.ServerContext) -> bool:
        """Set the 4GB flag on a server's eqgame.exe."""
        if self.server_files_busy:
            return False
        if laa.status(context.eqpath).state is not laa.LaaState.OFF:
            return False
        self.server_files_eqpath = context.eqpath
        self.laa_enable_running = True
        self._enable_laa_worker(context)
        return True

    @work
    async def _enable_laa_worker(self, context: servers.ServerContext) -> None:
        try:
            await asyncio.to_thread(laa.enable, context.eqpath)
        except laa.LaaError as exc:
            # markup=False: the error text may contain a folder path with [brackets].
            self.notify(str(exc), severity="error", markup=False)
        except Exception as exc:
            print(f"Error in _enable_laa_worker: {exc}")
            self.notify("Couldn't update eqgame.exe.", severity="error")
        else:
            self.notify(f"eqgame.exe can now use up to 4GB of memory. The original is kept as {laa.BACKUP_NAME}.")
        finally:
            self.laa_enable_running = False

    def provision_server(self, payload: dict, *, switch_after: bool = False) -> None:
        """Create a server's EverQuest folder from the clean RoF2 copy, then set it up."""
        if self.server_files_busy:
            self.notify(BUSY_MESSAGE, severity="warning")
            return
        self._provision_cancel = threading.Event()
        self.provision_cancellable = True
        self.provision_slug = payload["slug"]
        self.provision_label = payload["label"] or servers.server_label(payload["slug"], self.current_env)
        self.provision_running = True
        self._provision_worker(payload, env=self.current_env, switch_after=switch_after)

    @work
    async def _provision_worker(self, payload: dict, *, env: str, switch_after: bool) -> None:
        worker = get_current_worker()
        stop = self._provision_cancel
        slug = payload["slug"]

        def report(label: str, fraction: float | None) -> None:
            self.post_message(ProvisionProgress(label, fraction))

        try:
            result = await provision.provision(
                slug,
                env=env,
                source=payload["source"],
                destination=payload["destination"],
                label=payload["label"],
                patcher_url=payload["patcher_url"],
                patcher_exe=payload["patcher_exe"],
                progress=report,
                # Quitting cancels every worker; the copy thread has to hear about it too.
                cancelled=lambda: stop.is_set() or worker.is_cancelled,
            )
        except provision.ProvisionCancelled as exc:
            self.notify(str(exc), severity="warning", markup=False)
            return
        except provision.ProvisionError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        except ValueError as exc:
            self.notify(
                f"{payload['destination']} was created, but adding the server failed: "
                f'{exc} Add it with "{ServerSetup.USE_FOLDER_LABEL}".',
                severity="error",
                markup=False,
            )
            return
        else:
            for notice in result.notices:
                self.notify(notice, severity="warning", markup=False)
            self.notify(f"{servers.server_label(slug, env)} is ready to play.", markup=False)
        finally:
            self.provision_running = False
            self.provision_cancellable = False
            self.load_env_state()
        # After the finally: switching is refused while provision_running is set.
        if switch_after:
            self.switch_active_server(slug)

    def cancel_provision(self) -> None:
        """Stop the copy. Nothing is left behind."""
        if not self.provision_cancellable:
            self.notify("Too late to cancel — finishing setup.", severity="warning")
            return
        self._provision_cancel.set()
        self.notify("Canceling…")

    def on_provision_progress(self, message: ProvisionProgress) -> None:
        if message.label == provision.FINISHING_LABEL:
            self.provision_cancellable = False
        self.query_one(ServersTab).show_provision_progress(message.label, message.fraction)

    def handle_server_selected(self, value: str) -> None:
        """Apply the server dropdown selection."""
        env = self.current_env
        if value == BARE_SETUP_ID:
            active = servers.get_active_server(env)
            if active is not None and servers.is_server_configured(active, env):
                self.switch_to_bare_setup(env)
                if servers.get_active_server(env):
                    # Blocked: put the dropdown back on the server we're still on.
                    self.load_env_state()
            return
        self.switch_active_server(value)
        if self.active_server != value:
            # Restore the dropdown if the switch was blocked.
            self.load_env_state()

    #
    # File/folder operations
    #

    def copy_to_clipboard(self, text: str) -> bool:
        """Textual copies with OSC 52, which the legacy Windows console ignores."""
        super().copy_to_clipboard(text)
        if sys.platform != "win32":
            return True
        import win32clipboard  # pywin32; Windows-only

        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
        except Exception as e:
            self.notify(f"Failed to copy to clipboard: {e}", severity="error", markup=False)
            return False
        return True

    def action_copy_log(self) -> None:
        if not self.copy_to_clipboard("\n".join(self.query(PrintCapturingLog).first().lines)):
            return
        self.notify("Log contents copied to clipboard")
        self._flash_log_buttons("#copy_log")

    def action_clear_log(self) -> None:
        for log in self.query(PrintCapturingLog):
            log.clear()
        self.default_screen.clear_selection()
        self.notify("Log cleared")
        self._flash_log_buttons("#clear_log")

    def _flash_log_buttons(self, selector: str) -> None:
        """Show brief success feedback on both log panels."""

        def show(variant: str) -> None:
            for button in self.query(selector).results(Button):
                button.variant = variant

        show("success")
        self.set_timer(3, lambda: show("default"))

    STARTUP_GROUP = "startup_group"

    def run_target(self, runnable) -> None:
        """Launch a shortcuts runnable, notifying on success/failure."""
        if runnable.startup:
            # Cancelling a to_thread worker does not stop its thread.
            if any(
                w.group == self.STARTUP_GROUP and w.state in (WorkerState.PENDING, WorkerState.RUNNING)
                for w in self.workers
            ):
                self.notify(f"{runnable.label} is already starting.")
                return
            self._startup_worker(runnable)
            return
        try:
            shortcuts.run(runnable)
            # Free-text exe names (e.g. custom servers) may contain [brackets]; skip markup.
            self.notify(f"{shortcuts.runnable_executable(runnable)} started successfully.", markup=False)
        except Exception as exc:
            # Use the label, not the executable: a failed resolve has no exe to name.
            message = f"Failed to start {runnable.label}: {exc}"
            print(message)
            self.notify(message, severity="error", markup=False)

    @work(group=STARTUP_GROUP)
    async def _startup_worker(self, runnable) -> None:
        try:
            result = await asyncio.to_thread(runnable.startup)
        except Exception as exc:
            message = f"Failed to start {runnable.label}: {exc}"
            print(message)
            self.notify(message, severity="error", markup=False)
            return
        for message, is_error in result.messages:
            print(message)
            self.notify(message, severity="error" if is_error else "information", markup=False)

    def open_target(self, openable) -> None:
        """Open a shortcuts folder/file. Folders open visibly; files get a toast."""
        try:
            detail = shortcuts.open_target(openable)
        except Exception as exc:
            self.notify(f"Couldn't open {openable.label}: {exc}", severity="error", markup=False)
            return
        if openable.filename is not None:
            self.notify(f"{openable.filename} opened{(' ' + detail) if detail else ''}.", markup=False)

    def action_uninstall(self) -> None:
        def handle_uninstall_response(confirmed: bool | None) -> None:
            if confirmed:
                try:
                    with self.suspend():
                        meta.uninstall()
                except SystemExit:
                    print("bye bye!")
                    self.exit()
            else:
                username = self.username or "You"
                self.notify(f"{username} enjoys clicking things for no reason.", markup=False)

        self.push_screen(UninstallScreen(), handle_uninstall_response)

    #
    # Background work
    #

    @work(exclusive=True, group="mq_status_group")
    async def check_mq_status_worker(self):
        try:
            self.mq_down = await net.is_mq_down()
        except httpx.HTTPError as exc:
            print(f"Couldn't check MQ status: {str(exc) or type(exc).__name__}")
            self.mq_down = False

    def handle_update_watched(self) -> None:
        if not can_update(self):
            return
        if self.mq_down:
            # Only the palette gets here on patch day; the button is disabled.
            self.notify("MQ appears to be down for a patch, so it's not likely to work.", severity="warning")
        self.notify("Updating watched resources…")
        self.is_updating = True
        self._update_watched_worker()

    @work(group=UPDATE_GROUP)
    async def _update_watched_worker(self) -> None:
        print("Starting update of all watched & special resources, please wait...")
        try:
            outcome = await self.run_synchronization()
            # Decide and ask while is_updating still blocks client switches and a second update.
            pending = await post_update.prepare(outcome)
            if outcome:
                self.nothing_installed = outcome.execution_plan.nothing_installed()
                self.update_count = 0
            self.watched_flash = self._report_outcome(outcome)
            offering = pending.decision is not post_update.Decision.NONE
            # The checkbox on Fetch decides whether MQ starts, so only ask about restarts.
            if pending.decision is post_update.Decision.COLD_START and self.auto_run_vvmq() != "always":
                offering = False
            if offering:
                self._offer_active = True
                await post_update.execute(pending, _TuiPostUpdate(self))
            if outcome:
                self.set_timer(6, self._clear_watched_flash)
        finally:
            self.progress_total = 0
            self._offer_active = False
            self.is_updating = False
        if outcome:
            self._offer_maps()

    def cancel_update(self) -> None:
        if not self.can_cancel_update:
            self.notify("No update can be canceled right now.", severity="warning")
            return
        self.workers.cancel_group(self, self.UPDATE_GROUP)
        self.notify("Update canceled.", severity="warning")

    def _show_sync_progress(self, event: SyncEvent) -> None:
        match event:
            case ("total", int(total), _):
                self._downloading.clear()
                self.progress_done, self.progress_title = 0, ""
                self.progress_total = total
            case ("add_total", int(extra), _):
                # Navmesh downloads don't report individual filenames.
                self.progress_title = "Nav meshes"
                self.progress_total += extra
            case ("start", str(resource_id), title):
                self._downloading[resource_id] = title or resource_id
            case ("done", str(resource_id), outcome):
                self.progress_done += 1
                # name the one that just finished.
                if title := self._downloading.pop(resource_id, None):
                    self.progress_title = f"{'✓' if outcome == 'downloaded' else '✗'} {title}"
        if self._downloading and self.progress_total - self.progress_done == 1:
            self.progress_title = f"Waiting on {next(iter(self._downloading.values()))}"

    async def run_synchronization(self, resource_ids=None) -> SyncOutcome:
        try:
            db_name = store.db_name(self.current_env)
            await asyncio.to_thread(store.initialize_db, db_name)
            db_path = store.get_db_path(db_name)
            headers = await auth.get_api_headers()
            if resource_ids:
                reset_success = await asyncio.to_thread(
                    store.reset_download_dates_for_resources,
                    db_name,
                    resource_ids,
                    servers.active_server_slug(self.current_env),
                )
                if not reset_success:
                    return SyncOutcome(success=False)
            result = await sync.run_sync(
                db_path,
                headers,
                resource_ids=resource_ids,
                on_event=self._show_sync_progress,
            )
            return result
        except Exception as exc:
            status = net.trouble(exc)
            if status:
                print(f"Update failed: {str(exc) or type(exc).__name__}")
            else:
                traceback.print_exc()
            return SyncOutcome(success=False, status=status)

    def _clear_watched_flash(self) -> None:
        """Clear the success indicator. Errors persist until the next update."""
        if self.watched_flash == "success":
            self.watched_flash = None

    def _report_outcome(self, outcome: SyncOutcome) -> str | None:
        """Notify the user and return the status for the Fetch card."""
        if outcome:
            self.trouble = ""
            nothing = outcome.execution_plan.nothing_installed()
            if outcome.vvmq_needs_level_2:
                # Don't say everything updated when their MacroQuest didn't.
                message = "Very Vanilla MQ needs level 2."
                self.notify(message if nothing else f"Updated. {message}")
            else:
                self.notify(sync.NOTHING_TO_UPDATE if nothing else "All resources updated successfully.")
            return "success"
        if outcome.status == "busy":
            self.notify("Another update is already in progress; try again shortly.", severity="warning")
        if outcome.status in ("busy", "cancelled"):
            return None
        if outcome.status in TROUBLE:
            sentence, detail = TROUBLE[outcome.status]
            message = f"{sentence}. {detail}"
            if outcome.execution_plan:
                total = outcome.execution_plan.action_counts()["download"]
                done = sum(item.outcome == "downloaded" for item in outcome.execution_result.items.values())
                message = f"Lost connection to RedGuides. {done} of {total} updated."
            self.notify(message, severity="error")
            self.trouble = outcome.status
            self.forget_update_count()  # The old count may include completed downloads.
            return None
        print("Some resources failed to update.")
        self.notify("Failed to update some resources.", severity="error")
        return "error"

    def handle_update_resource_id(self, resource_id: str | None = None) -> None:
        if not can_update(self):
            return

        box = None
        if resource_id is None:
            box = self.query_one("#resource_id_input", Input)
            input_value = box.value.strip()
            if not input_value:
                self.notify("Enter a resource URL or ID first.", severity="error")
                return
            try:
                resource_id = utils.parse_resource_id(input_value)
            except ValueError as e:
                self.notify(str(e), severity="error", markup=False)
                return

        print("Downloading resource please wait...")
        self.notify(f"Updating resource {resource_id}…")
        self.is_updating = True
        self._update_single_resource_worker(resource_id, box)

    @work(group=UPDATE_GROUP)
    async def _update_single_resource_worker(self, resource_id: str, box: Input | None) -> None:
        try:
            outcome = await self.run_synchronization([resource_id])
        finally:
            self.progress_total = 0
            self.is_updating = False
        if not self.is_running:  # The input may already be unmounted.
            return
        self._report_outcome(outcome)
        if box is not None and outcome.status in ("ok", "busy", "cancelled"):
            box.value = ""
        if outcome:
            self.forget_update_count()  # This resource may have been counted at startup.

    def action_reset_downloads(self) -> None:
        if self.updates_busy:
            return
        self.is_updating = True
        self._reset_downloads_worker()

    @work
    async def _reset_downloads_worker(self) -> None:
        try:
            print("Clearing the download cache")
            db_name = store.db_name(self.current_env)
            db_path = store.get_db_path(db_name)
            await store.reset_download_dates_async(db_path)
            self.forget_update_count()
            self.notify("Download cache cleared.")
        except Exception as e:
            print(f"Error in _reset_downloads_worker: {e}")
            self.notify("Couldn't clear the download cache.", severity="error")
        finally:
            self.is_updating = False

    def action_stop_interface(self) -> None:
        if self.workers.cancel_group(self, "interface_group"):
            self.notify("RedGuides interface stopped.")

    def action_start_interface(self) -> None:
        if self.interface_running or self.provision_running:
            return
        self.interface_running = True
        self.notify("Starting RedGuides interface…")
        self._redguides_interface_worker()

    @work(group="interface_group")
    async def _redguides_interface_worker(self) -> None:
        from redfetch.listener import run_server_async

        try:
            db_name = store.db_name(self.current_env)
            await asyncio.to_thread(store.initialize_db, db_name)
            headers = await auth.get_api_headers()
            await run_server_async(db_name, headers, config.CATEGORY_MAP)
        except Exception as exc:
            # Such as an expired login, or another program on the port.
            traceback.print_exc()
            self.notify(f"Couldn't run the RedGuides interface: {exc}", severity="error", markup=False)
        finally:
            self.interface_running = False

    @work
    async def load_startup_status(self, *, refresh: bool = False) -> None:
        """Check the account and count pending downloads."""
        if refresh:
            if self.counting:
                self.notify("Already checking for updates.")
                return
            self.forget_update_count()
            self.watched_flash = None
            self.notify("Checking for updates…")
            self.mq_down = None  # Keep Update disabled until the MQ status check finishes.
            self.check_mq_status_worker()
        client = self.current_env, self.active_server
        self.counting = True
        try:
            await self._load_startup_status()
        finally:
            self.counting = False
        if refresh and client == (self.current_env, self.active_server):
            count = self.update_count
            if count is None:
                self.notify("Couldn't check for updates right now.", severity="error")
            elif count:
                s = "" if count == 1 else "s"
                self.notify(f"{count} update{s} ready for {config.ENVS[self.current_env]}.")
            else:
                self.notify(sync.NOTHING_TO_UPDATE if self.nothing_installed else "Everything is up to date.")

    async def _load_startup_status(self) -> None:
        try:
            username = await auth.get_username()
        except (RuntimeError, httpx.HTTPError) as exc:
            self.trouble = net.trouble(exc) or ""
            message = "Couldn't verify your RedGuides account right now."
            print(message)
            self.query_one("#account_label", Label).update(message)
            return

        try:
            headers = await auth.get_api_headers()
        except (RuntimeError, httpx.HTTPError) as exc:
            # Don't assume level 1 if the lookup failed.
            self.username = username
            self.trouble = net.trouble(exc) or ""
            return

        counted = (self.current_env, self.active_server)
        try:
            db_name = store.db_name(self.current_env)
            await asyncio.to_thread(store.initialize_db, db_name)
            prepared = await sync.prepare_sync(store.get_db_path(db_name), headers)
        except Exception as exc:
            self.username = username
            self.trouble = net.trouble(exc) or ""
            print("Couldn't check for updates right now.")
            return

        self.trouble = ""
        # is_level_2 first so the username-triggered recompute sees the resolved level.
        self.is_level_2 = prepared.sync_info.is_level_2
        self.username = username
        # Discard the count if the client or server changed during the check.
        if counted == (self.current_env, self.active_server):
            plan = prepared.execution_plan
            count, summary = _startup_update_summary(plan)
            self.nothing_installed = plan.nothing_installed()
            self.update_count = count
            print(summary)
        self._offer_maps()

    def action_ding_check(self) -> None:
        """Check if user has upgraded to level 2 and update UI accordingly."""
        self.notify("Checking your level… 🎲")
        self._check_ding_level_worker()

    @work(exclusive=True, group="ding_check_group")
    async def _check_ding_level_worker(self) -> None:
        # Dev-only crash injection to verify pyapp crash dialog behavior.
        if os.environ.get("REDFETCH_CRASH_TEST") == "ding":
            raise RuntimeError("Intentional crash test from _check_ding_level_worker.")

        try:
            headers = await auth.get_api_headers()
            sync_info = await api.get_sync_info(headers)
            if sync_info.is_level_2:
                self.username = self.username or await auth.get_username()
        except RuntimeError as exc:
            # Auth is unrecoverable this session (e.g. token refresh failed).
            self.notify(str(exc), severity="error", timeout=10, markup=False)
            return
        except (httpx.HTTPStatusError, httpx.RequestError):
            self.notify(
                "Couldn't check your account level right now.",
                severity="error",
                timeout=10,
            )
            return

        if sync_info.is_level_2:
            self.is_level_2 = True
            self.notify("🎉 DING! Welcome to level 2!", severity="information")
            self.load_startup_status()  # Include newly unlocked resources.
        else:
            self.notify("You're still level 1. Opening the upgrade page…", severity="warning")
            self.action_link(utils.SIGNUP_URL)


def run_textual_ui():
    app = Redfetch()
    app.run()


if __name__ == "__main__":
    run_textual_ui()
