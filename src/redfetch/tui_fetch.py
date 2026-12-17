"""The Fetch tab: the update button, the single-resource input, and the log."""
# standard
from math import cos, pi
from typing import NamedTuple

# third-party
from rich.console import detect_legacy_windows

# textual framework
from textual import on
from textual.app import ComposeResult
from textual.containers import Center, Grid, Right, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.events import Print
from textual.geometry import Offset
from textual.selection import Selection
from textual.widgets import Button, Input, Label, Log, ProgressBar, Select

# local
from redfetch.tui_widgets import (
    PROGRESS_GRADIENT, ServerSelect, make_client_select, server_select_state, sync_client_select,
    sync_server_select, with_help,
)


EASY_UPDATE_HELP = """
To add more MacroQuest scripts, "watch" them [on RedGuides](https://www.redguides.com/community/resources).
"""


class WatchedButtonState(NamedTuple):
    label: str
    tooltip: str
    variant: str | None  # None keeps the button's current variant
    disabled: bool


class FetchTab(ScrollableContainer):
    """Content for the Fetch tab."""

    HELP = """
    Updates *Very Vanilla MQ*, anything you [watch on RedGuides](https://www.redguides.com/community/watched/resources), your licensed resources, and staff picks.

    For a single resource, enter its URL or ID.
    """

    # Limit n/N to the Fetch tab.
    BINDINGS = [
        ("n", "search_next"),
        ("N", "search_prev"),
    ]

    def compose(self) -> ComposeResult:
        # Determine input verb based on terminal
        input_verb = "Enter" if detect_legacy_windows() else "Paste"

        with Grid(id="fetch_layout"):
            with Grid(id="fetch_grid"):
                yield make_client_select(self.app.current_env, "client_select_fetch")
                with VerticalGroup():
                    with Center(id="center_welcome"):
                        yield Label("Who's this?", id="welcome_label")
                    with Center(id="center_watched"):
                        yield with_help(EASY_UPDATE_HELP, Button("", id="update_watched"))  # _recompute fills it in
                # Right-hand grid cell even when the server dropdown is hidden
                with Right():
                    server_rows, server_value = server_select_state(self.app)
                    yield ServerSelect(server_rows, server_value, "server_select_fetch")
                yield Button(
                    "Update Single Resource",
                    id="update_resource_id",
                    variant="default",
                    disabled=True,
                    tooltip="Update a single resource by its ID or URL.",
                )
                yield Input(
                    placeholder=f"{input_verb} resource URL or ID",
                    id="resource_id_input",
                    tooltip="Update a single resource by its ID or URL.",
                )
                yield ProgressBar(
                    total=None, show_eta=True, id="update_progress", gradient=PROGRESS_GRADIENT,
                )
            with Grid(id="fetch_log_container"):
                # Toolbar row with log actions
                with Grid(id="log_toolbar"):
                    yield Input(
                        placeholder="Search log... 🔍",
                        id="log_search",
                        tooltip="Search the log below.",
                    )
                    yield Button(
                        "<-",
                        id="log_search_prev",
                        variant="default",
                        tooltip="Previous log match (N)",
                    )
                    yield Button(
                        "->",
                        id="log_search_next",
                        variant="default",
                        tooltip="Next log match (n)",
                    )
                    yield Button(
                        "Copy Log 📋",
                        id="copy_log",
                        variant="default",
                        tooltip="Copy the entire log to your clipboard.",
                        action="app.copy_log",
                    )
                    yield Button(
                        "Clear Log 🧹",
                        id="clear_log",
                        variant="default",
                        tooltip="Clear all text from the log view.",
                        action="app.clear_log",
                    )
                # Log widget that captures print statements
                yield PrintCapturingLog(id="fetch_log")

    #
    # Log search helpers
    #

    _search_row = -1  # the log line the last search landed on

    def _step_search(self, delta: int) -> None:
        """Highlight the next match below (1) or above (-1) the last one, wrapping around."""
        term = self.query_one("#log_search", Input).value
        if not term:
            self.app.notify("Enter a search term first.")
            return
        log = self.query_one("#fetch_log", Log)
        rows = [i for i, line in enumerate(log.lines) if term.lower() in line.lower()]
        if not rows:
            self.app.notify(f"'{term}' not found in log.", markup=False)
            return
        last = self._search_row
        if delta > 0:
            row = next((r for r in rows if r > last), rows[0])
        else:
            row = next((r for r in reversed(rows) if r < last), rows[-1])
        self._search_row = row

        log.scroll_to(y=row, animate=False, immediate=True)
        line_start = Offset(0, row)
        line_end = Offset(len(log.lines[row]), row)
        self.screen.selections = {log: Selection(line_start, line_end)}

    def action_search_next(self) -> None:
        self._step_search(1)

    def action_search_prev(self) -> None:
        self._step_search(-1)

    def on_mount(self) -> None:
        for attr in ("mq_down", "is_updating", "progress_visible", "interface_running",
                     "download_folder", "current_env", "active_server", "_offer_active",
                     "update_count", "watched_flash", "provision_running"):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("username", "is_level_2"):
            self.watch(self.app, attr, self._refresh_welcome, init=False)
        self.set_interval(1 / 10, self._pulse_update_button)
        self._recompute()
        self._refresh_welcome()

    _glow_step = 0

    def _pulse_update_button(self) -> None:
        """Glow slowly while updates wait. A CSS transition would redraw far more often."""
        app = self.app
        button = self.query_one("#update_watched", Button)
        waiting = app.update_count and not app.is_updating and not button.disabled
        if not waiting or not app.app_focus or app.animation_level == "none":
            self._glow_step = 0
            button.styles.background_tint = None
            return
        self._glow_step += 1
        glow = (1 - cos(2 * pi * self._glow_step / 50)) / 8  # up to 25%, every 5 seconds
        # Toward the text's color, the text would flip between black and white.
        away = button.styles.background.get_contrast_text().inverse
        button.styles.background_tint = away.with_alpha(glow)

    def _refresh_welcome(self) -> None:
        app = self.app
        if not app.username:
            return  # keep the compose default until identity resolves
        if app.is_level_2 is True:
            greeting = "[italic]Hail, [bold]$name![/bold][/italic]"
        elif app.is_level_2 is False:
            greeting = "Hey $name, you're level 1 😞"
        else:
            greeting = "Hey [bold]$name[/bold]!"
        self.query_one("#welcome_label", Label).update(Content.from_markup(greeting, name=app.username))

    def _watched_button_state(self) -> WatchedButtonState:
        """Derive button state."""
        app = self.app
        if app.mq_down is None:
            return WatchedButtonState(
                "Checking MQ status...📞",
                "Please wait while we check MQ status.",
                variant=None,
                disabled=True,
            )
        if app.mq_down:
            return WatchedButtonState(
                "MQ Down: Patch Day 💔",
                "Very Vanilla MQ is down for patch day, check redguides.com for current status.",
                variant="default",
                disabled=True,
            )
        label = "Easy Update Button 🍦"
        if app.provision_running:
            # Not a cancel toggle: this button doesn't own the work that's running.
            return WatchedButtonState(
                label,
                "Wait for the server setup to finish.",
                variant="default",
                disabled=True,
            )
        if app.is_updating:
            if app._offer_active:
                # The update is past its cancellable phase.
                return WatchedButtonState(
                    "Finishing update... 🏁",
                    "Waiting on the post-update prompts.",
                    variant=None,
                    disabled=True,
                )
            return WatchedButtonState(
                "Stop Update 🛑", "Update in progress. Click to cancel.", variant=None, disabled=False
            )
        if app.interface_running:
            return WatchedButtonState(
                label,
                "Update from redguides.com, or stop the interface first.",
                variant="default",
                disabled=True,
            )
        base_tooltip = (
            "Update all resources that you've watched, as well as those we've marked 'special' like Very Vanilla MQ and other staff picks. "
            "(Manage watched resources on the website, and opt-in or out of any 'special' resources in settings.local.toml)"
        )
        count = app.update_count
        if count:
            s = "" if count == 1 else "s"
            label = f"{label} ({count})"
            tooltip = f"{count} resource{s} ready to fetch. {base_tooltip}"
            resting_variant = "primary"
        else:  # 0 is current; None is unchecked.
            tooltip = base_tooltip
            resting_variant = "default" if count == 0 else "primary"
        # Transient sync feedback overrides the resting variant.
        variant = app.watched_flash or resting_variant
        return WatchedButtonState(label, tooltip, variant, disabled=not bool(app.download_folder))

    def _recompute(self) -> None:
        """Apply current app state to widgets."""
        app = self.app
        busy = app.settings_busy
        download_folder = app.download_folder

        update_watched_button = self.query_one("#update_watched", Button)
        label, tooltip, variant, disabled = self._watched_button_state()
        update_watched_button.label = label
        update_watched_button.tooltip = tooltip
        if variant is not None:
            update_watched_button.variant = variant
        update_watched_button.disabled = disabled
        update_watched_button.refresh(layout=True)  # a new label alone doesn't resize a button

        # Progress bar and resource-id input are a pair: bar shown ⇒ input hidden.
        resource_input = self.query_one("#resource_id_input", Input)
        self.query_one("#update_progress", ProgressBar).display = app.progress_visible
        resource_input.display = not app.progress_visible

        # Resource ID input and button
        resource_input.disabled = busy
        self.query_one("#update_resource_id", Button).disabled = (
            busy or not bool(download_folder) or not bool(resource_input.value)
        )

        self.query("#client_select_fetch, #server_select_fetch").set(disabled=busy)
        sync_client_select(self, "client_select_fetch")
        sync_server_select(self, "server_select_fetch")

    #
    # Event handlers for widgets on this tab
    #

    @on(Button.Pressed, "#update_watched")
    def handle_update_watched_pressed(self, event: Button.Pressed) -> None:
        """Handle presses of the 'update_watched' button."""
        if not self.app.is_updating:
            event.button.variant = "primary"
            self.app.handle_update_watched()
        else:
            self.app.cancel_update()

    @on(Button.Pressed, "#update_resource_id")
    def handle_update_resource_id_pressed(self, event: Button.Pressed) -> None:
        """Handle presses of the 'update_resource_id' button."""
        event.button.variant = "default"
        self.app.handle_update_resource_id()

    @on(Button.Pressed, "#log_search_next")
    def handle_log_search_next_pressed(self, event: Button.Pressed) -> None:
        self._step_search(1)

    @on(Button.Pressed, "#log_search_prev")
    def handle_log_search_prev_pressed(self, event: Button.Pressed) -> None:
        self._step_search(-1)

    @on(Input.Submitted, "#resource_id_input")
    def handle_resource_id_submitted(self, event: Input.Submitted) -> None:
        self.app.handle_update_resource_id()

    @on(Input.Submitted, "#log_search")
    def handle_log_search_submitted(self, event: Input.Submitted) -> None:
        self._step_search(1)

    @on(Input.Changed, "#resource_id_input")
    def handle_resource_id_changed(self, event: Input.Changed) -> None:
        self._recompute()

    @on(Select.Changed, "#client_select_fetch")
    def handle_client_select_fetch_changed(self, event: Select.Changed) -> None:
        self.app.handle_client_selected(event.value)

    @on(Select.Changed, "#server_select_fetch")
    def handle_server_select_fetch_changed(self, event: Select.Changed) -> None:
        self.app.handle_server_selected(event.value)


# display print statements in the log widget
class PrintCapturingLog(Log):
    def on_mount(self) -> None:
        self.begin_capture_print()

    def on_print(self, event: Print) -> None:
        self.write(event.text)
