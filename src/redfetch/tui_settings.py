"""The Settings tab: folders, what to download, what starts with MacroQuest, and the account links."""
# standard
import sys
from pathlib import Path

# third-party
from rich.cells import cell_len

# textual framework
from textual import events, on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.widgets import Button, Checkbox, Label, Link, Select, Switch

# local
from redfetch import config
from redfetch import desktop_shortcut
from redfetch import navmesh
from redfetch import provision
from redfetch import servers
from redfetch import shortcuts
from redfetch import utils
from redfetch.tui_modals import FolderPicker
from redfetch.tui_widgets import (
    RESOURCE_LINK, FolderValue, HintLine, Setting, folder_setting, pick_clean_source,
)


# Switches that only save a setting: id -> (setting, name in the toast).
SWITCH_SETTINGS = {
    "navmesh": ("NAVMESH_DOWNLOADS", "navmesh downloads"),
    "ui_downloads": ("UI_DOWNLOADS", "UI downloads"),
    "auto_update": ("AUTO_UPDATE", "Background updates"),
}

# Help for the items a tooltip can't cover, worded like the README.
VVMQ_HELP = """
Assign your MQ folder here, regardless of where you obtain it.
"""
CLEAN_SOURCE_HELP = """
redfetch can create a server's EverQuest folder from this, then set it up.

On the *Servers* tab, click *Add*.
"""
OVERWRITE_HELP = f"""
If there are specific files you don't want overwritten, you can protect them.

{RESOURCE_LINK} explains it, under *Overwrite protection*.
"""
STAFF_PICKS_HELP = """
Off stops all updates to these, even if you watch them.

If you opt out of just one, this shows as off, but the rest still update.
"""
LAUNCH_HELP = f"""
These start whenever redfetch starts MacroQuest.

*Custom* runs the `command` you set in `settings.local.toml`. {RESOURCE_LINK} has examples.
"""
RESET_HELP = """
Your next update will re-download everything for this client.
"""

# The width from which each row has a column for its description, and under which names are shortened.
DESCRIBED, SNUG = 100, 48
LAUNCH_NAME = "Start with it"
# What locks the settings, first match first, and the banner's line for each.
LOCKED = (
    ("provision_running", "Locked while a server is set up."),
    ("is_updating", "Locked while an update runs."),
    ("interface_running", "Locked while the RedGuides interface runs."),
)
COMMUNITY = "https://www.redguides.com/community"
ACCOUNT_LINKS = (
    ("btn_watched", "Watched 👀", f"{COMMUNITY}/watched/resources",
     "Manage the resources you're watching."),
    ("btn_licensed", "Licenses 🎫", f"{COMMUNITY}/resources/market-place-user/licenses",
     "Manage your purchased resources."),
    ("btn_account", "Membership 🧾", f"{COMMUNITY}/amember-sso/?to=member",
     "Manage your RedGuides 'Level 2' subscription."),
)


def get_staff_pick_ids_for_env(env: str) -> list[str]:
    """Return resource IDs marked as staff_pick in SPECIAL_RESOURCES for the given env."""
    specials = config.settings.from_env(env).SPECIAL_RESOURCES
    return [
        rid
        for rid, details in specials.items()
        if isinstance(details, dict) and details.get("staff_pick", False)
    ]


def staff_picks_enabled(env: str) -> bool:
    """True when every staff pick for the env is opted in; drives the bundle switch."""
    staff_ids = get_staff_pick_ids_for_env(env)
    specials = config.settings.from_env(env).SPECIAL_RESOURCES
    return bool(staff_ids) and all(specials.get(rid, {}).get("opt_in", False) for rid in staff_ids)


class SettingsTab(ScrollableContainer):
    """Content for the Settings tab."""

    HELP = f"""
    Saved per client.

    For more, open `settings.local.toml` from *Shortcuts*. {RESOURCE_LINK} explains it.
    """

    server_scoped = False  # whether the layout on screen has a section for the active server
    _rebuilding = False

    def _eq_folder(self) -> Setting:
        buttons = []
        if sys.platform == "win32":
            detect = Button(
                "Detect",
                id="detect_eq_path",
                compact=True,
                action="app.detect_eq_folder",
                tooltip="Look for EverQuest on this PC. If yours isn't listed, start EQ and try again.",
            )
            detect.hint = "Look for EverQuest on this PC."
            buttons.append(detect)
        return folder_setting(
            "EverQuest", "eq_path", *buttons,
            tooltip="The EverQuest directory, the one with eqgame.exe.",
        )

    def _maps(self) -> Setting:
        return Setting(
            "Maps",
            Select(
                config.MAPS_CHOICES,
                id="eq_maps",
                prompt="Select maps",
                allow_blank=True,
                value=self.app.get_current_eq_maps_value(),
                compact=True,
            ),
            id="maps_row",
            about="Added to your EverQuest map",
            tooltip=(
                "Requires an EverQuest folder. Adds maps to your "
                "normal EverQuest map, using Brewall and Good's folders."
            ),
        )

    def compose(self) -> ComposeResult:
        env = self.app.current_env
        env_settings = config.settings.from_env(env)
        launching = set(shortcuts.get_post_update_targets(env))
        # EQPATH and maps are per server (servers.SERVER_SLOT_PATHS), so they get the server's own section.
        server_scoped = self.server_scoped = self.app.active_server is not None

        yield Label("", id="settings_locked")
        if server_scoped:
            with VerticalGroup(id="server_settings", classes="settings_section"):
                yield self._eq_folder()
                yield self._maps()
        with VerticalGroup(id="folder_settings", classes="settings_section") as section:
            section.border_title = "Folders"
            if not server_scoped:
                yield self._eq_folder()
            yield folder_setting(
                "Very Vanilla MQ", "vvmq_path",
                Button(
                    "Default", id="default_vvmq_path", compact=True,
                    tooltip="Go back to the default folder. Nothing is moved or deleted.",
                ),
                short="VV MQ",
                absent="Not found for this client",
                about="Your MacroQuest folder.",
                tooltip=(
                    "The default should be fine, but if you already have a MQ "
                    "install you can select that here."
                ),
                help=VVMQ_HELP,
            )
            yield folder_setting(
                "Downloads", "dl_path",
                about="Holds Very Vanilla MQ, MySEQ and other software",
                tooltip=(
                    "The base download folder, which by default will contain "
                    "versions of VV MQ, MySEQ, and other software."
                ),
            )
            yield folder_setting(
                "RoF2 source", "clean_source",
                short="RoF2 copy",
                about="Your untouched copy of EverQuest RoF2",
                tooltip="Your untouched copy of EverQuest RoF2. Can be a zip, an ISO, a folder, or DVD drive. ",
                help=CLEAN_SOURCE_HELP,
            )
        with VerticalGroup(id="download_settings", classes="settings_section") as section:
            section.border_title = "Downloads"
            if not server_scoped:
                yield self._maps()
            yield Setting(
                "Nav meshes",
                Switch(id="navmesh", value=navmesh.is_navmesh_enabled()),
                id="navmesh_row",
                about="Ready-made meshes for the Nav plugin",
                tooltip="Download pre-made navigation meshes for the Nav plugin (h/t mqmesh.com). ",
                help=OVERWRITE_HELP,
            )
            yield Setting(
                "EverQuest UIs",
                Switch(id="ui_downloads", value=env_settings.get("UI_DOWNLOADS")),
                about="Installs the UI skins you watch",
                tooltip="Install the UI skins you watch into your EverQuest folder's uifiles.",
                help=OVERWRITE_HELP,
            )
            myseq_id = utils.get_current_myseq_id()
            yield Setting(
                "MySEQ",
                Switch(
                    id="myseq",
                    value=env_settings.SPECIAL_RESOURCES.get(myseq_id, {}).get("opt_in", False),
                ),
                id="myseq_row",
                about="A real-time map viewer",
                tooltip=(
                    "Adds MySEQ to your 'special resources', with maps and offsets "
                    "for your selected client."
                ),
            )
            yield Setting(
                "Staff picks",
                Switch(id="staff_picks", value=staff_picks_enabled(env)),
                about="Scripts RedGuides staff recommend",
                tooltip="A collection of scripts for this client that RedGuides staff recommends.",
                help=STAFF_PICKS_HELP,
            )
        with VerticalGroup(id="vvmq_settings", classes="settings_section") as section:
            section.border_title = "Very Vanilla MQ"
            yield Setting(
                LAUNCH_NAME,
                *(
                    Checkbox(label, value=(value in launching), id=f"launch_{value}", compact=True)
                    for value, label in shortcuts.POST_UPDATE_LABELS.items()
                ),
                id="post_update_launch",
                tooltip="Launch extra programs after an update completes.",
                help=LAUNCH_HELP,
            )
            yield Setting(
                "Background updates",
                Switch(id="auto_update", value=utils.is_auto_update_enabled()),
                about="Update quietly each time Very Vanilla MQ starts",
                tooltip="Run an update silently when MacroQuest is launched.",
            )
        with VerticalGroup(id="redfetch_settings", classes="settings_section") as section:
            section.border_title = "redfetch"
            if sys.platform == "win32":
                yield Setting(
                    "Desktop shortcut",
                    Switch(id="desktop_shortcut", value=desktop_shortcut.get_shortcut_path().exists()),
                    about="A shortcut to redfetch on your Desktop",
                    tooltip="Create or remove a Desktop shortcut to run redfetch.",
                )
            yield Setting(
                "Download cache",
                Button("Clear", id="reset_downloads", compact=True, action="app.reset_downloads"),
                about="Clearing it re-downloads everything next update",
                tooltip=(
                    "This clears a record of what has been downloaded. "
                    "(it doesn't delete any actual downloads.)"
                ),
                help=RESET_HELP,
            )
            yield Setting(
                "Uninstall",
                Button("Uninstall", id="uninstall", compact=True, action="app.uninstall"),
                about="Removes redfetch and walks you through cleanup",
                tooltip="Uninstall redfetch and guide through manual cleanup.",
            )
        with VerticalGroup(id="account_settings", classes="settings_section") as section:
            section.border_title = "Account"
            with VerticalGroup(id="account_rows"):
                with HorizontalGroup(id="account_who"):
                    yield Label("", id="settings_username", classes="setting_name")
                    yield Label("", id="settings_level")
                with HorizontalGroup(id="account_links"):
                    for link_id, text, url, tooltip in ACCOUNT_LINKS:
                        yield Link(text, url=url, tooltip=tooltip, id=link_id)
        yield HintLine()

    def on_mount(self) -> None:
        for attr in ("current_env", "active_server", "download_folder", "eq_path",
                     "is_updating", "interface_running", "provision_running",
                     "username", "is_level_2"):
            self.watch(self.app, attr, self._recompute, init=False)
        self.watch(self, "show_vertical_scrollbar", self._clear_scrollbar)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # the RoF2 copy may have been chosen on Servers
        self._refresh_desktop_shortcut()  # and the shortcut deleted from the Desktop

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width >= DESCRIBED, "-described")
        self.set_class(event.size.width < SNUG, "-snug")
        self._fit()

    def _clear_scrollbar(self, scrolling: bool) -> None:
        self.set_class(scrolling, "-scrolling")  # the rows end short of the bar

    def _fit(self) -> None:
        """Shorten the names, and stack what starts with MacroQuest, where a row has no room."""
        for row in self.query(Setting):
            row.shorten(self.has_class("-snug"))
        # What a row can count on, whether or not the tab is scrolling, inside its section's sides.
        room = self.size.width - self.styles.scrollbar_size_vertical - 3
        boxes = [box for box in self.query("#post_update_launch Checkbox") if box.display]
        wanted = sum(cell_len(box.label.plain) + 4 for box in boxes) + 2 * (len(boxes) - 1)
        beside = self.has_class("-described") or cell_len(LAUNCH_NAME) + 2 + wanted <= room
        for row in self.query("#post_update_launch"):
            row.set_class(not beside, "-stacked")
            row.set_class(wanted > room, "-wrapped")

    def _recompute(self) -> None:
        """Derive every Settings widget from app state + per-env config."""
        app = self.app

        if self._rebuilding:
            return

        server_scoped = app.active_server is not None
        if server_scoped != self.server_scoped:
            self._rebuilding = True  # until it runs, these are the old layout's widgets
            self.refresh(recompose=True)
            return

        env = app.current_env
        env_settings = config.settings.from_env(env)

        # The account's links work whatever else is going on.
        locked = next((line for busy, line in LOCKED if getattr(app, busy)), "")
        banner = self.query_one("#settings_locked", Label)
        banner.display = bool(locked)
        banner.update(locked)
        self.query(".settings_section").exclude("#account_settings").set(disabled=bool(locked))

        if server_scoped:
            self.query_one("#server_settings").border_title = Content(
                servers.server_label(app.active_server, env))

        self.query_one("#eq_path", FolderValue).path = env_settings.EQPATH or ""
        self.query_one("#vvmq_path", FolderValue).path = utils.get_vvmq_path() or ""
        vvmq = env_settings.SPECIAL_RESOURCES[utils.get_current_vvmq_id()]
        self.query_one("#vvmq_path_row").set_class(bool(vvmq.get("custom_path")), "-custom")
        self.query_one("#dl_path", FolderValue).path = (
            utils.get_current_download_folder() if app.download_folder else ""
        )
        self.query_one("#clean_source", FolderValue).path = provision.clean_source()
        self.query_one("#select_vvmq_path", Button).disabled = not app.download_folder

        # Only emu servers are made from a clean copy, and only they have patchers.
        multi_server = servers.is_multi_server(env)
        self.query_one("#clean_source_row").display = multi_server
        self.query_one("#launch_patcher", Checkbox).display = multi_server

        myseq_id = utils.get_current_myseq_id()
        self.query_one("#maps_row", Setting).needs("" if app.eq_path else "Needs an EverQuest folder")
        self.query_one("#navmesh_row", Setting).needs(
            "" if utils.get_vvmq_path() else "Needs a Very Vanilla MQ folder")
        self.query_one("#myseq_row", Setting).needs("" if myseq_id else "Not for this client")

        # Keep the per-env launch toggles from writing back during app sync.
        launching = set(shortcuts.get_post_update_targets(env))
        with self.prevent(Checkbox.Changed):
            for value in shortcuts.POST_UPDATE_LABELS:
                self.query_one(f"#launch_{value}", Checkbox).value = value in launching

        # Setting a switch's value here saves it. prevent() keeps this a display-only refresh.
        with self.prevent(Switch.Changed):
            self.query_one("#navmesh", Switch).value = navmesh.is_navmesh_enabled()
            self.query_one("#ui_downloads", Switch).value = env_settings.get("UI_DOWNLOADS")
            self.query_one("#auto_update", Switch).value = utils.is_auto_update_enabled()
            self.query_one("#staff_picks", Switch).value = staff_picks_enabled(env)
            self.query_one("#myseq", Switch).value = bool(
                myseq_id and env_settings.SPECIAL_RESOURCES[myseq_id]["opt_in"])

        with self.prevent(Select.Changed):
            self.query_one("#eq_maps", Select).value = app.get_current_eq_maps_value()

        level = {True: "Level 2 💛", False: "Level 1 😞"}.get(app.is_level_2, "")
        if app.username and not level:
            level = "couldn't verify your level"
        self.query_one("#settings_username", Label).update(Content(app.username))
        self.query_one("#settings_level", Label).update(level)
        self.query_one("#account_who").display = bool(app.username or level)

        self._fit()

    async def recompose(self) -> None:
        # Watchers can fire mid-teardown, after the children are gone.
        try:
            await super().recompose()
        finally:
            self._rebuilding = False
        if self.children:
            self._recompute()

    def _refresh_desktop_shortcut(self) -> None:
        """Sync the Desktop-shortcut switch to the filesystem (win32; no reactive source)."""
        if sys.platform != "win32":
            return
        try:
            shortcut_switch = self.query_one("#desktop_shortcut", Switch)
        except Exception:
            return
        exists = desktop_shortcut.get_shortcut_path().exists()
        if shortcut_switch.value != exists:
            with self.prevent(Switch.Changed):
                shortcut_switch.value = exists

    #
    # Event handlers for widgets on this tab
    #

    @on(Button.Pressed, "#select_eq_path, #select_dl_path, #select_vvmq_path")
    def handle_change_folder_pressed(self, event: Button.Pressed) -> None:
        key = event.button.id.removeprefix("select_")
        start = utils.nearest_dir(self.query_one(f"#{key}", FolderValue).path)

        def picked(path: Path | None) -> None:
            self.app.update_selected_directory(path, getattr(self.app, f"set_{key}"))
            self._recompute()  # no app state follows where Very Vanilla MQ lives

        self.app.push_screen(FolderPicker(location=start), callback=picked)

    @on(Button.Pressed, "#default_vvmq_path")
    def handle_default_pressed(self, event: Button.Pressed) -> None:
        self.app.set_vvmq_path("")
        self._recompute()
        self.query_one("#select_vvmq_path").focus()  # Default goes, and would take the focus with it

    @on(Button.Pressed, "#select_clean_source")
    def handle_change_source_pressed(self, event: Button.Pressed) -> None:
        def picked(path: str) -> None:
            self.app.set_clean_source(path)
            self._recompute()

        pick_clean_source(self.app, provision.clean_source(), picked)

    @on(Switch.Changed, "#myseq")
    def handle_myseq_changed(self, event: Switch.Changed) -> None:
        env = self.app.current_env
        myseq_id = utils.get_current_myseq_id()
        config.update_setting(['SPECIAL_RESOURCES', myseq_id, 'opt_in'], event.value, env=env)
        self.app.forget_update_count()
        state = "enabled" if event.value else "disabled"
        self.app.notify(f"MySEQ for {config.ENVS[env]} is now {state}")

    @on(Switch.Changed, "#staff_picks")
    def handle_staff_picks_changed(self, event: Switch.Changed) -> None:
        """Opt every staff pick for this client in or out."""
        env = self.app.current_env
        pack_ids = get_staff_pick_ids_for_env(env)
        if not pack_ids:
            self.app.notify(f"No Staff Picks configured for {config.ENVS[env]}", severity="warning")
            return

        current_specials = config.settings.from_env(env).SPECIAL_RESOURCES

        changed = False
        for rid in pack_ids:
            current_opt_in = current_specials[rid].get("opt_in", False)
            if current_opt_in != event.value:
                config.update_setting(['SPECIAL_RESOURCES', rid, 'opt_in'], event.value, env=env)
                changed = True

        if changed:
            self.app.forget_update_count()
            state = "enabled" if event.value else "disabled"
            self.app.notify(f"Staff Picks for {config.ENVS[env]} are now {state}")

    @on(Switch.Changed, "#navmesh, #ui_downloads, #auto_update")
    def handle_setting_switch_changed(self, event: Switch.Changed) -> None:
        setting, name = SWITCH_SETTINGS[event.switch.id]
        env = self.app.current_env
        config.update_setting([setting], event.value, env=env)
        if setting != "AUTO_UPDATE":  # which changes when updates run, not what there is to fetch
            self.app.forget_update_count()
        state = "enabled" if event.value else "disabled"
        self.app.notify(f"{name} for {config.ENVS[env]} are now {state}")

    @on(Switch.Changed, "#desktop_shortcut")
    def handle_desktop_shortcut_changed(self, event: Switch.Changed) -> None:
        """Create or remove the Desktop shortcut; the switch only exists on Windows."""
        if event.value:
            shortcut_path = desktop_shortcut.create_shortcut()
            self.app.notify(f"Desktop shortcut created: {shortcut_path}", markup=False)
        else:
            desktop_shortcut.remove_shortcut()
            self.app.notify("Desktop shortcut removed.")
        # The switch already reflects the user's toggle; on_show re-probes the fs.

    @on(Select.Changed, "#eq_maps")
    def handle_eq_maps_changed(self, event: Select.Changed) -> None:
        if event.value != self.app.get_current_eq_maps_value():
            self.app.update_eq_maps_settings(event.value)

    @on(Checkbox.Changed, "#post_update_launch Checkbox")
    def handle_launch_toggle_changed(self, event: Checkbox.Changed) -> None:
        app, env = self.app, self.app.current_env
        target, enabled = event.checkbox.id.removeprefix("launch_"), event.value
        targets = shortcuts.get_post_update_targets(env)
        if enabled and target not in targets:
            targets.append(target)
        elif not enabled and target in targets:
            targets.remove(target)
        else:
            return  # already in desired state

        config.update_setting(["POST_UPDATE_LAUNCH", "targets"], targets, env=env)
        # Drop the superseded legacy single-target key if it lingers in config.
        if config.settings.from_env(env).get("POST_UPDATE_LAUNCH", {}).get("target"):
            config.update_setting(["POST_UPDATE_LAUNCH", "target"], None, env=env)

        label = shortcuts.POST_UPDATE_LABELS[target]
        if not enabled:
            app.notify(f"Post-update launch of {label} disabled.")
        elif target == "custom":
            app.notify(
                "Custom post-update launch is defined in settings.local.toml (see the redfetch resource for details)"
            )
        else:
            app.notify(f"Post-update launch of {label} enabled.")

        if enabled and target == "myseq":
            if app.auto_run_vvmq() != "always":
                app.notify(
                    "RedGuides strongly recommends using MySEQ only with MQ. "
                    "Consider ticking \"Start Very Vanilla MQ when it's done\" on Fetch.",
                    severity="warning",
                )
