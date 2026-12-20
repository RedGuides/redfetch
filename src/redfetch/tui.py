# standard
import asyncio
import os
import sys
import threading
import traceback
from pathlib import Path

# third-party
import httpx
from dynaconf import ValidationError

# textual framework
from textual import events, on, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import HorizontalGroup, VerticalGroup
from textual.widgets import (
    Footer, Button, ContentSwitcher, Input, Label, Link, Select, TabbedContent, TabPane,
)
from textual.reactive import reactive
from textual.worker import WorkerState, WorkerFailed, get_current_worker
from textual.screen import Screen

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
from redfetch import desktop_shortcut
from redfetch import laa
from redfetch.sync_types import ExecutionPlan, SyncEvent, SyncOutcome
from redfetch.runtime_errors import display_fatal_error
from redfetch.tui_fetch import Change, FetchTab, fetch_layout
from redfetch.tui_log import LogPanel, PrintCapturingLog
from redfetch.tui_modals import EQFolderScreen, MapsScreen, UninstallScreen, _TuiPostUpdate
from redfetch.tui_servers import BUSY_MESSAGE, ProvisionProgress, ServersTab, TextButton
from redfetch.tui_settings import SettingsTab, get_staff_pick_ids_for_env
from redfetch.tui_shortcuts import ShortcutsTab
from redfetch.tui_widgets import BARE_SETUP_ID, ClientHeader, ItemHelpPanel

# dev mode, from root dir: "hatch shell dev", then "textual run --dev .\src\redfetch\main.py"

# Window widths where the layout changes, named for the size each was drawn at.
MEDIUM, WIDE, HUGE = 64, 108, 160
# The narrowest window whose footer has room to list each key.
FOOTER_ROOM = {
    "start_interface": MEDIUM, "stop_interface": MEDIUM, "cycle_theme": MEDIUM, "focus_search": 100,
}


def _changes(execution_plan: ExecutionPlan) -> tuple[Change, ...]:
    """What Update will fetch and why, Very Vanilla MQ first."""
    vvmq_id = utils.get_current_vvmq_id()
    downloads = [a for a in execution_plan.actions.values() if a.action == "download"]
    downloads.sort(key=lambda action: action.resource_id != vvmq_id)
    return tuple(Change(action.title or action.resource_id, action.reason) for action in downloads)


def _startup_update_summary(execution_plan: ExecutionPlan) -> tuple[int, str]:
    """Badge count and startup line, counting every download so both match what Update fetches."""
    count = execution_plan.action_counts().get("download", 0)
    if not count:
        nothing = execution_plan.nothing_installed()
        return 0, sync.NOTHING_TO_UPDATE if nothing else "Watched resources are up to date."
    # "download" on a first run (nothing held yet); "update" once anything already installed is outdated
    verb = "update" if any(
        action.action == "download" and action.reason == "outdated"
        for action in execution_plan.actions.values()
    ) else "download"
    s = "" if count == 1 else "s"
    return count, f"{count} resource{s} will {verb} if you press the big button."


class AppTabs(TabbedContent):
    """The tabs, which tell the app what a tab has room for."""

    def on_resize(self) -> None:
        self.app.fetch_layout = fetch_layout(self.get_child_by_type(ContentSwitcher).size)


class TerminalNotice(VerticalGroup):
    """A banner for Win 10 users suggesting Windows Terminal."""

    def compose(self) -> ComposeResult:
        yield Label("redfetch looks better in Windows Terminal")
        with HorizontalGroup():
            yield Link("Show me how", url=utils.WINDOWS_TERMINAL_GUIDE_URL, id="terminal_link")
            yield TextButton("Dismiss", id="terminal_dismiss", tooltip="Hide this for good.")

    def on_mount(self) -> None:
        self.display = utils.terminal_offer_wanted()

    @on(Button.Pressed, "#terminal_dismiss")
    def handle_dismiss_pressed(self) -> None:
        utils.dismiss_terminal_offer()
        self.display = False


class Redfetch(App):
    """The main Redfetch application."""

    # Reactive state: neutral defaults here, real values from __init__ and the startup workers
    interface_running: reactive[bool] = reactive(False, bindings=True)
    is_updating: reactive[bool] = reactive(False)
    # An update's downloads, as the sync reports them; visible once it has a total
    progress_visible: reactive[bool] = reactive(False)
    progress_total: reactive[int] = reactive(0)
    progress_done: reactive[int] = reactive(0)
    progress_title: reactive[str] = reactive("")
    mq_down: reactive[bool | None] = reactive(None)
    download_folder: reactive[str] = reactive("")
    eq_path: reactive[str] = reactive("")
    current_env: reactive[str] = reactive("")
    # Active server slug on a multi-server env, else None. Setting it always refreshes the tabs.
    active_server: reactive[str | None] = reactive(None, always_update=True)
    # Who's logged in and at what level: set by background workers, shown on Fetch and Settings
    username: reactive[str] = reactive("")
    is_level_2: reactive[bool | None] = reactive(None)
    # Startup update check: None = unknown, int = resources to be fetched
    update_count: reactive[int | None] = reactive(None)
    # What an update will fetch, is fetching or just fetched, and how many more are up to date
    changes: reactive[tuple[Change, ...]] = reactive(())
    current_count: reactive[int] = reactive(0)
    # True when nothing is installed and nothing will be
    nothing_installed: reactive[bool] = reactive(False)
    # True while the startup check is counting
    counting: reactive[bool] = reactive(False)
    # How the last update went: "success" for a few seconds, "error" until the next one
    watched_flash: reactive[str | None] = reactive(None)
    # What Fetch has room for: "card", "stack", "columns" or "full"
    fetch_layout: reactive[str] = reactive("card", init=False)

    patcher_install_running: reactive[bool] = reactive(False)
    laa_enable_running: reactive[bool] = reactive(False)
    provision_running: reactive[bool] = reactive(False, bindings=True)
    provision_cancellable: reactive[bool] = reactive(False)
    provision_label = provision_slug = ""  # the server being set up, for Fetch and Servers to name
    _provision_cancel: threading.Event

    # True while the post-update prompts are up
    _offer_active: reactive[bool] = reactive(False)

    TITLE = "redfetch"
    CSS_PATH = "tui.tcss"
    # Drawn at 40, 64, 120 and 160 wide, and at 10, 18 and 40 tall.
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (MEDIUM, "-medium"), (WIDE, "-wide"), (HUGE, "-huge")]
    VERTICAL_BREAKPOINTS = [(0, "-tiny"), (18, "-short"), (40, "-tall")]

    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+s", "cycle_env", "Client"),
        Binding("ctrl+r", "start_interface", "RG.com Interface", tooltip="Download resources while you browse redguides.com"),
        Binding("ctrl+r", "stop_interface", "Stop Interface", tooltip="Other buttons are disabled until you stop the interface"),
        ("ctrl+f", "focus_search", "Search Log"),
        ("ctrl+t", "cycle_theme", "Theme"),
        # The same keys again, for a window whose footer has no room to list them.
        Binding("ctrl+r", "unlisted('start_interface')", show=False),
        Binding("ctrl+r", "unlisted('stop_interface')", show=False),
        Binding("ctrl+f", "unlisted('focus_search')", show=False),
        Binding("ctrl+t", "unlisted('cycle_theme')", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        # Set before compose: the tabs read these, and widgets with a CSS transition miss a later theme.
        self.set_reactive(Redfetch.current_env, config.settings.ENV)
        self._changing: dict[str, str] = {}  # the title of each resource an update has started
        self.load_env_state()
        self.theme = config.settings.get('THEME', 'textual-dark')

    def compose(self) -> ComposeResult:
        # The tabs come first, so the header's dropdowns are last in the focus order.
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
        yield TerminalNotice(id="terminal_notice")  # under the tabs, so the launch focus stays on them
        yield ClientHeader()
        yield Footer()

    def on_mount(self) -> None:
        env = self.current_env
        lines = [
            f"redfetch v{meta.get_current_version()} allows you to download resources from RedGuides, and more.",
            "It is not affiliated with or endorsed by EverQuest or its owners.",
            "Client: " + config.ENVS[env],
        ]
        if servers.is_multi_server(env):
            active = self.active_server
            lines.append(
                "Server: "
                + (servers.server_label(active, env) if active else config.BARE_SERVER_LABEL)
            )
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

    def _handle_exception(self, error: Exception) -> None:
        """Show pyapp users a MessageBox when Textual crashes fatally."""
        # Textual may raise WorkerFailed wrappers; show the underlying error when available.
        root_error = getattr(error, "error", error) if isinstance(error, WorkerFailed) else error

        # Avoid repeated dialogs if follow-on exceptions happen during shutdown.
        if not self._exit and not getattr(self, "_fatal_dialog_shown", False):
            self._fatal_dialog_shown = True
            display_fatal_error(root_error)

        super()._handle_exception(error)

    def get_system_commands(self, screen: Screen):
        """Add Redfetch-specific commands to the command palette."""
        yield from super().get_system_commands(screen)

        yield SystemCommand(
            "Update Watched",
            "Update all watched & special resources",
            self.handle_update_watched,
            discover=True,
        )
        yield SystemCommand(
            "Manage Watched Resources",
            "Manage the resources you're watching",
            lambda: self.action_link("https://www.redguides.com/community/watched/resources"),
            discover=True,
        )
        yield SystemCommand(
            "Manage Licensed Resources",
            "Manage your purchased resources",
            lambda: self.action_link("https://www.redguides.com/community/resources/market-place-user/licenses"),
            discover=True,
        )
        yield SystemCommand(
            "Manage Account",
            "Manage your RedGuides 'Level 2' subscription",
            lambda: self.action_link("https://www.redguides.com/community/amember-sso/?to=member"),
            discover=True,
        )
        yield SystemCommand(
            "Start RedGuides Interface",
            "Start the RedGuides.com interface",
            self.action_start_interface,
            discover=not self.interface_running,
        )
        yield SystemCommand(
            "Stop RedGuides Interface",
            "Stop the RedGuides.com interface",
            self.action_stop_interface,
            discover=self.interface_running,
        )
        if self.fetch_layout != "card":  # its box is on Fetch only where there's room
            yield SystemCommand(
                "Update Single Resource",
                "Update a single resource by its ID or URL",
                self.handle_update_resource_id,
                discover=False,
            )
        yield SystemCommand(
            "Copy Log",
            "Copy the entire log to your clipboard",
            self.action_copy_log,
            discover=False,
        )
        yield SystemCommand(
            "Clear Log",
            "Clear all text from the log",
            self.action_clear_log,
            discover=False,
        )
        yield SystemCommand(
            "Open RedGuides Website",
            "Open the RedGuides website",
            lambda: self.action_link("https://www.redguides.com/community"),
            discover=False,
        )
        yield SystemCommand(
            "Upgrade to Level 2",
            "Upgrade your RedGuides account to level 2",
            lambda: self.action_link("https://www.redguides.com/community/amember-sso/?to=signup"),
            discover=False,
        )

    #
    # Watchers
    #
    # Only current_env and theme are watched here; the tabs watch the rest.

    def watch_current_env(self, new: str) -> None:
        """Handle changes to the current environment."""
        # Update configuration for the new environment
        config.switch_environment(new)

        self.load_env_state()
        self.apply_servers_tab_visibility()

        # Apply theme for new environment
        self.theme = config.settings.from_env(new).get('THEME', 'textual-dark')

        self.check_mq_status_worker()
        self.notify(f"Client: {config.ENVS[new]}")

    def watch_theme(self, theme: str) -> None:
        """Save theme preference when it changes."""
        current_theme = config.settings.get('THEME', 'textual-dark')
        if theme != current_theme:
            try:
                config.update_setting(['THEME'], theme)
            except Exception as e:
                self.notify(f"Failed to save theme preference: {e}", severity="error", markup=False)

    def watch_fetch_layout(self, layout: str) -> None:
        """A tab has no purpose once Fetch shows its content."""
        tabbed = self.query_one(TabbedContent)
        for tab, on_fetch in (("shortcuts", layout != "card"), ("log", layout == "full")):
            if not on_fetch:
                tabbed.show_tab(tab)
                continue
            if tabbed.active == tab:
                tabbed.active = "fetch"
            tabbed.hide_tab(tab)

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        """Show the new tab's help, even while the tab bar has the focus."""
        event.tabbed_content.HELP = event.pane.children[0].HELP
        for panel in self.query(ItemHelpPanel):
            panel.refresh_help()

    _footer_listed: tuple[bool, ...] = ()

    def on_resize(self, event: events.Resize) -> None:
        """Give the footer the spacing, and the keys, that fit the new width."""
        width = event.size.width
        for footer in self.query(Footer):
            footer.compact = width < WIDE
        listed = tuple(width >= room for room in FOOTER_ROOM.values())
        if listed != self._footer_listed:
            self._footer_listed = listed
            self.refresh_bindings()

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
        """Switch to a tab by its id."""
        self.query_one(TabbedContent).active = tab

    def action_unlisted(self, action: str) -> None:
        """Run a key's action from a window too narrow for the footer to list it."""
        getattr(self, f"action_{action}")()

    def action_cycle_env(self) -> None:
        """Cycle to the next client; its active server resumes as-is."""
        if self.settings_busy:
            return

        order = tuple(config.ENVS)
        self.current_env = order[(order.index(self.current_env) + 1) % len(order)]

    def action_focus_search(self) -> None:
        """Focus the log search input, on Fetch where the log is there."""
        on_fetch = self.fetch_layout == "full"
        self.query_one(TabbedContent).active = "fetch" if on_fetch else "log"
        self.query_one("#log_band" if on_fetch else "#log_panel", LogPanel).focus_search()

    def action_cycle_theme(self) -> None:
        """Cycle to the next theme."""
        themes = list(self.available_themes)
        self.theme = themes[(themes.index(self.theme) + 1) % len(themes)]
        self.notify(f"Theme changed to: {self.theme}")

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Check if an action may run (dynamic actions)."""
        listed = action != "unlisted"
        if not listed:
            action = str(parameters[0])
        # Hide when running, and while a provision owns the app
        if action == "start_interface" and (self.interface_running or self.provision_running):
            return False
        if action == "stop_interface" and not self.interface_running:
            return False  # Hide when not running
        # In a narrower window the key's unlisted twin takes it.
        return not listed or self.size.width >= FOOTER_ROOM.get(action, 0)

    #
    # Input handling
    #

    def handle_input_update(self, input_id: str, input_value: str) -> None:
        if input_id == "dl_path_input":
            try:
                config.update_setting(['DOWNLOAD_FOLDER'], input_value, env=self.current_env)
                self.download_folder = input_value
                self.notify("Download folder updated")
                if detecteq.is_valid_eq_dir(input_value):
                    self.notify(
                        "Heads up: eqgame.exe is in this folder, which looks like your EverQuest directory. That's a bad place for downloads.",
                        severity="warning",
                    )
                self._notify_next_sync()
            except ValidationError as e:
                self.notify(f"Invalid Download Folder: {e}", severity="error", markup=False)
        elif input_id == "eq_path_input":
            folder = detecteq.resolve_eq_dir(input_value)
            if folder:
                try:
                    config.update_setting(['EQPATH'], folder, env=self.current_env)
                    self.eq_path = folder
                    self.notify("EverQuest folder updated")
                    other = detecteq.other_client(folder, self.current_env)
                    if other:
                        self.notify(
                            f"That looks like a {other} folder, and you're on {config.ENVS[self.current_env]}.",
                            severity="warning",
                        )
                    self._notify_next_sync()
                    self._offer_maps()
                except ValidationError as e:
                    self.notify(f"Invalid EverQuest Path: {e}", severity="error", markup=False)
            else:
                self.notify(
                    f"Invalid EverQuest folder: eqgame.exe not found. {detecteq.FIND_FOLDER_TIP}",
                    severity="error",
                )
        elif input_id == "clean_source_input":
            try:
                provision.set_clean_source(input_value)
            except provision.ProvisionError as exc:
                # A source redfetch can't read, or a folder that's already serving a server.
                self.notify(str(exc), severity="error", markup=False)
                return
            self.notify(
                "Clean RoF2 copy updated" if input_value else "Clean RoF2 copy cleared"
            )
        elif input_id == "vvmq_path_input":
            vvmq_id = utils.get_current_vvmq_id()
            if vvmq_id:
                try:
                    config.update_setting(['SPECIAL_RESOURCES', vvmq_id, 'custom_path'], input_value, env=self.current_env)
                    self.notify("Very Vanilla MQ folder updated" if input_value else "Very Vanilla MQ folder cleared")
                    if detecteq.is_valid_eq_dir(input_value):
                        self.notify(
                            "Heads up: eqgame.exe is in this folder, which looks like your EverQuest directory. MacroQuest shouldn't live inside EverQuest.",
                            severity="warning",
                        )
                    self._notify_next_sync()
                except ValidationError as e:
                    self.notify(f"Invalid VVMQ Path: {e}", severity="error", markup=False)

    @work(exit_on_error=False)  # not worth closing the app over
    async def _offer_eq_folder(self) -> None:
        """Ask once about EverQuest folders that startup found but wasn't sure of."""
        env = self.current_env
        candidates = await asyncio.to_thread(detecteq.search, env)
        if not candidates:
            return
        answer = await self.push_screen_wait(EQFolderScreen(
            f"Is one of these your {config.ENVS[env]} EverQuest folder?", candidates, can_decline=True,
        ))
        if answer == EQFolderScreen.DECLINED:
            detecteq.decline(env, candidates)
        elif answer:
            self.handle_input_update("eq_path_input", answer)

    def _offer_maps(self) -> None:
        """Offer maps to a level 1 member, once per client."""
        if self.is_level_2 is not False or self.is_updating or not utils.maps_offer_wanted():
            return
        self.push_screen(MapsScreen(), self._maps_offer_answered)

    def _maps_offer_answered(self, choice: str | None) -> None:
        utils.dismiss_maps_offer()
        if choice:
            self.update_eq_maps_settings(choice)
            self.load_env_state()  # the Settings tab follows
            self.load_startup_status()  # and the big button counts them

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
            self.handle_input_update("eq_path_input", folder)

    def update_selected_directory(self, selected_path: Path | None, input_id: str) -> None:
        if selected_path:
            self.notify(f"Directory selected: {selected_path}", markup=False)
            self.handle_input_update(input_id, str(selected_path))
        else:
            self.notify("No directory selected", severity="warning")

    def _notify_next_sync(self) -> None:
        if self.is_updating:
            return
        self.notify(f"Settings updated for {config.ENVS[self.current_env]}; changes will apply on next sync.")

    #
    # Toggle handlers
    #

    def handle_toggle_myseq(self, value: bool) -> None:
        myseq_id = utils.get_current_myseq_id()
        config.update_setting(['SPECIAL_RESOURCES', myseq_id, 'opt_in'], value, env=self.current_env)
        state = "enabled" if value else "disabled"
        self.notify(f"MySEQ for {config.ENVS[self.current_env]} is now {state}")

    def handle_toggle_staff_picks(self, value: bool) -> None:
        """Toggle opt-in status for staff picks."""
        env = self.current_env
        pack_ids = get_staff_pick_ids_for_env(env)
        if not pack_ids:
            self.notify(f"No Staff Picks configured for {config.ENVS[env]}", severity="warning")
            return

        current_specials = config.settings.from_env(env).SPECIAL_RESOURCES

        changed = False
        for rid in pack_ids:
            current_opt_in = current_specials[rid].get("opt_in", False)
            if current_opt_in != value:
                config.update_setting(['SPECIAL_RESOURCES', rid, 'opt_in'], value, env=env)
                changed = True

        if changed:
            state = "enabled" if value else "disabled"
            self.notify(f"Staff Picks for {config.ENVS[env]} are now {state}")

    def _auto_run_vvmq(self) -> str:
        return config.normalize_tristate(
            config.settings.from_env(self.current_env).get('AUTO_RUN_VVMQ'))

    def handle_toggle_auto_run_vvmq(self, value: str) -> None:
        if self._auto_run_vvmq() != value:
            config.update_setting(['AUTO_RUN_VVMQ'], value, env=self.current_env)
            will = "will" if value == "always" else "won't"
            self.notify(f"Very Vanilla MQ {will} start after updates.")

    def handle_toggle_post_update_launch(self, target: str, enabled: bool) -> None:
        targets = shortcuts.get_post_update_targets(self.current_env)
        if enabled and target not in targets:
            targets.append(target)
        elif not enabled and target in targets:
            targets.remove(target)
        else:
            return  # already in desired state

        config.update_setting(["POST_UPDATE_LAUNCH", "targets"], targets, env=self.current_env)
        # Drop the superseded legacy single-target key if it lingers in config.
        if config.settings.from_env(self.current_env).get("POST_UPDATE_LAUNCH", {}).get("target"):
            config.update_setting(["POST_UPDATE_LAUNCH", "target"], None, env=self.current_env)

        label = shortcuts.POST_UPDATE_LABELS[target]
        if not enabled:
            self.notify(f"Post-update launch of {label} disabled.")
        elif target == "custom":
            self.notify(
                "Custom post-update launch is defined in settings.local.toml (see the redfetch resource for details)"
            )
        else:
            self.notify(f"Post-update launch of {label} enabled.")

        if enabled and target == "myseq":
            if self._auto_run_vvmq() != "always":
                self.notify(
                    "RedGuides strongly recommends using MySEQ only with MQ. "
                    "Consider ticking \"Start Very Vanilla MQ when it's done\" on Fetch.",
                    severity="warning",
                )

    def handle_toggle_desktop_shortcut(self, value: bool) -> None:
        """Create or remove the Desktop shortcut; the switch only exists on Windows."""
        if value:
            shortcut_path = desktop_shortcut.create_shortcut()
            self.notify(f"Desktop shortcut created: {shortcut_path}", markup=False)
        else:
            desktop_shortcut.remove_shortcut()
            self.notify("Desktop shortcut removed.")
        # The switch already reflects the user's toggle; SettingsTab.on_show re-probes the fs.

    #
    # Settings updaters
    #

    def update_eq_maps_settings(self, selected_value) -> None:
        utils.set_eq_maps(selected_value)

        labels = {value: label for label, value in config.MAPS_CHOICES}
        if selected_value in labels:
            self.notify(f"Maps: {labels[selected_value]}")
        else:
            self.notify("EQ Maps settings cleared")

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
        """Read the current client's folders and server from settings; the tabs follow."""
        env = self.current_env
        settings_for_env = config.settings.from_env(env)
        self.eq_path = settings_for_env.EQPATH or ""
        self.download_folder = settings_for_env.DOWNLOAD_FOLDER or ""
        # These were about the last client or server.
        self.update_count = None
        self.changes = ()
        self.current_count = 0
        self.nothing_installed = False
        self.watched_flash = None
        active = servers.get_active_server(env) if servers.is_multi_server(env) else None
        # Last, so the tabs it refreshes see the rest.
        self.active_server = active

    def switch_active_server(self, slug: str) -> None:
        if slug == servers.get_active_server(self.current_env):
            # Ignore mount-time events for the already-active server.
            return
        if self.settings_busy:
            return
        try:
            notices = servers.switch_server(slug)
        except (servers.ServerSwitchError, ValueError) as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        for notice in notices:
            self.notify(notice, severity="warning", markup=False)
        self.load_env_state()
        label = servers.server_label(slug, self.current_env)
        self.notify(f"Server: {label}", markup=False)  # labels are free text

    def switch_to_bare_setup(self, env: str) -> None:
        """Leave the active server for the client's own setup."""
        if self.settings_busy:
            return
        try:
            notices = servers.switch_to_generic(env)
        except (servers.ServerSwitchError, ValueError) as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        for notice in notices:
            self.notify(notice, severity="warning", markup=False)
        self.load_env_state()
        self.notify(f"Server: {config.BARE_SERVER_LABEL}")

    def install_active_patcher(self) -> None:
        """Fetch the active server's own patcher."""
        if self.server_files_busy:
            return
        context = servers.active_server_context(self.current_env)
        if not patcher.has_download(context):
            return
        self.patcher_install_running = True
        self.notify(f"Downloading the {context.label} patcher...", markup=False)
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

    def enable_active_laa(self) -> bool:
        """Set the 4GB flag on the active server's eqgame.exe."""
        if self.server_files_busy:
            return False
        context = servers.active_server_context(self.current_env)
        if laa.status(context.eqpath).state is not laa.LaaState.OFF:
            return False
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
            self.notify(
                f"eqgame.exe can now use up to 4GB of memory. "
                f"The original is kept as {laa.BACKUP_NAME}."
            )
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
        self.provision_label = payload.get("label") or servers.server_label(payload["slug"], self.current_env)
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
                f'{exc} Add it with "Use an existing EverQuest folder".',
                severity="error", markup=False,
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
        self.notify("Cancelling...")

    def on_provision_progress(self, message: ProvisionProgress) -> None:
        if message.label == provision.FINISHING_LABEL:
            self.provision_cancellable = False
        self.query_one(ServersTab).show_provision_progress(message.label, message.fraction)

    def handle_client_selected(self, token: str) -> None:
        """Switch clients; the incoming client's active server resumes untouched."""
        self.current_env = token  # watch_current_env does the switch

    def handle_server_selected(self, value: str) -> None:
        """Switch to the server the user picked from the dropdown, or leave the current server if they picked the bare setup."""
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
            # Restore the dropdowns if the switch was blocked.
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
        """Turn a log button green for a moment, on each of the log's panels."""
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
        """Background worker to check MQ status."""
        mq_down = await net.is_mq_down()
        self.mq_down = mq_down

    def handle_update_watched(self) -> None:
        """Handle the update process for watched resources."""
        if self.updates_busy:
            return
        if self.mq_down:
            # Only the palette gets here on patch day; the button is disabled.
            self.notify("MQ appears to be down for a patch, so it's not likely to work.", severity="warning")
        self.notify("Updating watched resources...")
        self.is_updating = True
        self._update_watched_worker()

    @work(group="update_group")
    async def _update_watched_worker(self) -> None:
        print("Starting update of all watched & special resources, please wait...")
        waiting = self.changes
        try:
            outcome = await self.run_synchronization()
            # Decide and ask while is_updating still blocks client switches and a second update.
            pending = await post_update.prepare(outcome)
            self.progress_visible = False
            if outcome:
                plan = outcome.execution_plan
                waiting = tuple(
                    Change(title, "updated") for title, status in self.changes if status == "done")
                self.current_count = plan.action_counts()["skip"] if plan else 0
                self.nothing_installed = bool(plan and plan.nothing_installed())
                self.update_count = 0
            self.watched_flash = self._report_outcome(outcome)
            offering = pending.decision is not post_update.Decision.NONE
            # The checkbox on Fetch answers for a cold start; only a restart is a question.
            if pending.decision is post_update.Decision.COLD_START and self._auto_run_vvmq() != "always":
                offering = False
            if offering:
                self._offer_active = True
                await post_update.execute(pending, _TuiPostUpdate(self))
            if outcome or offering:
                self.set_timer(6, self._clear_watched_flash)
        finally:
            self.changes = waiting  # as they were, unless the update went through
            self.progress_visible = False
            self._offer_active = False
            self.is_updating = False
        if outcome:
            self._offer_maps()

    def cancel_update(self) -> None:
        if self.workers.cancel_group(self, "update_group"):
            self.notify("Update canceled.", severity="warning")

    def _show_sync_progress(self, event: SyncEvent) -> None:
        """Keep the update's progress in step with the sync."""
        match event:
            case ("total", int(total), _):
                self.progress_done, self.progress_title = 0, ""
                self.progress_total = total
                self._changing = {}
                self.changes = tuple(
                    Change(title, "waiting") for title, status in self.changes if status != "updated")
            case ("add_total", int(extra), _):
                # The navmesh phase names no files as it goes.
                self.progress_title = "Nav meshes"
                self.progress_total += extra
            case ("start", str(resource_id), title):
                self.progress_title = self._changing[resource_id] = title or resource_id
                self._move_change(self.progress_title, "waiting", "downloading")
            case ("done", str(resource_id), result):
                self.progress_done += 1
                if title := self._changing.get(resource_id):
                    self._move_change(
                        title, "downloading", "done" if result == "downloaded" else "failed")
        self.progress_visible = self.progress_total > 0

    def _move_change(self, title: str, was: str, status: str) -> None:
        """Give a change its new status; one the count didn't expect joins the end."""
        changes = list(self.changes)
        if Change(title, was) in changes:
            changes[changes.index(Change(title, was))] = Change(title, status)
        else:
            changes.append(Change(title, status))
        self.changes = tuple(changes)

    async def run_synchronization(self, resource_ids=None) -> SyncOutcome:
        try:
            db_name = store.db_name(self.current_env)
            await asyncio.to_thread(store.initialize_db, db_name)
            db_path = store.get_db_path(db_name)
            headers = await auth.get_api_headers()
            if resource_ids:
                reset_success = await asyncio.to_thread(
                    store.reset_download_dates_for_resources, db_name, resource_ids,
                    servers.active_server_slug(self.current_env),
                )
                if not reset_success:
                    return SyncOutcome(success=False)
            result = await sync.run_sync(
                db_path, headers,
                resource_ids=resource_ids,
                on_event=self._show_sync_progress,
            )
            return result
        except Exception:
            traceback.print_exc()
            return SyncOutcome(success=False)

    def _clear_watched_flash(self) -> None:
        """Drop the post-sync flash."""
        self.watched_flash = None

    def _report_outcome(self, outcome: SyncOutcome) -> str | None:
        """Toast how an update went, and return the variant for its button."""
        if outcome:
            nothing = outcome.execution_plan.nothing_installed()
            self.notify(sync.NOTHING_TO_UPDATE if nothing else "All resources updated successfully.")
            return "success"
        if outcome.status == "busy":
            self.notify("Another update is already in progress; try again shortly.", severity="warning")
        if outcome.status in ("busy", "cancelled"):
            return None
        print("Some resources failed to update.")
        self.notify("Failed to update some resources.", severity="error")
        return "error"

    def handle_update_resource_id(self) -> None:
        # The palette can run this while the input is disabled.
        if self.updates_busy:
            return

        input_value = self.query_one("#resource_id_input", Input).value.strip()
        if not input_value:
            self.notify("Please enter a Resource ID or URL", severity="error")
            return

        try:
            resource_id = utils.parse_resource_id(input_value)
        except ValueError as e:
            self.notify(str(e), severity="error", markup=False)
            return

        print("Downloading resource please wait...")
        self.notify(f"Updating Resource ID: {resource_id}")
        self.is_updating = True
        self._update_single_resource_worker(resource_id)

    @work(group="update_group")
    async def _update_single_resource_worker(self, resource_id: str) -> None:
        waiting, self.changes = self.changes, ()  # the list shows this one alone until it's done
        try:
            outcome = await self.run_synchronization([resource_id])
        finally:
            self.changes = waiting
            self.progress_visible = False
            self.is_updating = False
        if not self.is_running:  # quitting cancels the sync, and the input is gone
            return
        if self._report_outcome(outcome) != "error":
            self.query_one("#resource_id_input", Input).value = ""

    def action_reset_downloads(self) -> None:
        if self.updates_busy:
            return
        self.notify("Resetting all download dates...")
        self.is_updating = True
        self._reset_downloads_worker()

    @work
    async def _reset_downloads_worker(self) -> None:
        try:
            print("Resetting all download dates")
            db_name = store.db_name(self.current_env)
            db_path = store.get_db_path(db_name)
            await store.reset_download_dates_async(db_path)
            self.notify("All download dates have been reset successfully.")
        except Exception as e:
            print(f"Error in _reset_downloads_worker: {e}")
            self.notify("Failed to reset download dates.", severity="error")
        finally:
            self.is_updating = False

    def action_stop_interface(self) -> None:
        if self.workers.cancel_group(self, "interface_group"):
            self.notify("RedGuides Interface stopped.")

    def action_start_interface(self) -> None:
        if self.provision_running:
            # The command palette bypasses the disabled key binding.
            self.notify("Wait for the server setup to finish.", severity="warning")
            return
        if self.interface_running:
            return
        self.interface_running = True
        self.notify("Starting RedGuides Interface...")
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
            self.notify(f"Couldn't run the RedGuides Interface: {exc}", severity="error", markup=False)
        finally:
            if self.is_running:  # on quit, the screens can be gone before the server has closed
                self.interface_running = False

    @work
    async def load_startup_status(self):
        """Set the account level and what's waiting, print an update summary, then offer maps."""
        self.counting = True
        try:
            await self._load_startup_status()
        finally:
            if self.is_running:  # quitting cancels this, and the tabs are gone
                self.counting = False

    async def _load_startup_status(self) -> None:
        try:
            username = await auth.get_username()
        except RuntimeError:
            message = "Couldn't verify your RedGuides account right now."
            print(message)
            self.query_one("#account_label", Label).update(message)
            return

        try:
            headers = await auth.get_api_headers()
        except RuntimeError:
            # Token expired mid-session — unknown, not "level 1": keep identity, leave is_level_2.
            self.username = username
            return

        try:
            db_name = store.db_name(self.current_env)
            await asyncio.to_thread(store.initialize_db, db_name)
            prepared = await sync.prepare_sync(store.get_db_path(db_name), headers)
        except Exception:
            self.username = username
            print("Couldn't check for updates right now.")
            return

        # is_level_2 first so the username-triggered recompute sees the resolved level.
        self.is_level_2 = prepared.sync_info.is_level_2
        self.username = username

        plan = prepared.execution_plan
        count, summary = _startup_update_summary(plan)
        self.changes = _changes(plan)
        self.current_count = plan.action_counts()["skip"]
        self.nothing_installed = not count and plan.nothing_installed()
        self.update_count = count
        print(summary)
        self._offer_maps()

    def action_ding_check(self) -> None:
        """Check if user has upgraded to level 2 and update UI accordingly."""
        self.notify("Checking your level... 🎲")
        self._check_ding_level_worker()

    @work(exclusive=True, group="ding_check_group")
    async def _check_ding_level_worker(self) -> None:
        """Worker to check level 2 status and update UI or redirect."""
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
            # User is now level 2! Fetch and Settings react to this.
            self.is_level_2 = True
            self.notify("🎉 DING! Welcome to level 2!", severity="information")
            self.load_startup_status()  # the big button counts what just unlocked
        else:
            # Still level 1, send them to the signup page
            self.notify("You're still level 1. Opening upgrade page...", severity="warning")
            self.action_link("https://www.redguides.com/community/amember-sso/?to=signup")


def run_textual_ui():
    app = Redfetch()
    app.run()


if __name__ == "__main__":
    run_textual_ui()
