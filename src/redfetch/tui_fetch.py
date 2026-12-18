"""The Fetch tab: what's waiting, the big button, and who's signed in."""
# standard
import sys
from collections.abc import Sequence
from math import cos, pi
from typing import NamedTuple

# third-party
from rich.cells import cell_len
from rich.console import detect_legacy_windows

# textual framework
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.widgets import Button, Checkbox, Input, Label

# local
from redfetch import config
from redfetch import shortcuts
from redfetch import utils
from redfetch.tui_widgets import with_help


EASY_UPDATE_HELP = """
To add more MacroQuest scripts, "watch" them [on RedGuides](https://www.redguides.com/community/resources).
"""
AUTO_RUN_HELP = """
If MQ is already running when Very Vanilla updates, redfetch always asks before restarting it.
"""

UPDATE_LABEL = "Update 🍦"
UPDATE_TOOLTIP = (
    "Update all resources that you've watched, as well as those we've marked 'special' like Very Vanilla MQ and other staff picks. "
    "(Manage watched resources on the website, and opt-in or out of any 'special' resources in settings.local.toml)"
)
CARD_WIDTH = 56

VVMQ = shortcuts.find_runnable("vvmq")

PATCH_DETAIL = Content.from_markup(
    "Check [@click=app.link('https://www.redguides.com/community')]redguides.com[/] for news."
)
SETUP_DETAIL = Content.from_markup(
    "Wait for the server setup on [@click=app.show_tab('servers')]Servers[/] to finish."
)
NO_FOLDER_DETAIL = Content.from_markup(
    "It's in [@click=app.show_tab('settings')]Settings[/], under Folders."
)
FAILED_DETAIL = Content.from_markup("The [@click=app.show_tab('log')]Log[/] tab says which.")
NOTHING_DETAIL = Content.from_markup(
    "Turn on maps in [@click=app.show_tab('settings')]Settings[/], or "
    f"[@click=app.link('{utils.UI_CATEGORY_URL}')]watch a UI[/] on RedGuides."
)
LEVEL_1 = Content("Level 1 😞 Very Vanilla MQ needs level 2")


class CardState(NamedTuple):
    """What the card shows for the app's current state."""

    sentence: str
    detail: Content
    label: str
    tooltip: str
    variant: str = "default"
    disabled: bool = True
    tone: str = ""          # the sentence's class: "", "-warning" or "-error"
    press: str = "update"   # what the big button does: "update", "stop" or "start"
    percent: str = ""


def names_line(names: Sequence[str], width: int) -> str:
    """As many of the names as fit in width, then how many more there are."""
    for shown in range(len(names), 0, -1):
        rest = len(names) - shown
        if rest:
            line = f"{', '.join(names[:shown])} and {rest} more"
        elif shown > 1:
            line = f"{', '.join(names[:-1])} and {names[-1]}"
        else:
            line = names[0]
        if shown == 1 or cell_len(line) <= width:
            return line
    return ""


def also_starts_line(env: str) -> str:
    """Name what starts along with MacroQuest."""
    names = [
        "your custom command" if target == "custom" else shortcuts.POST_UPDATE_LABELS[target]
        for target in shortcuts.get_post_update_targets(env)
        if target in shortcuts.POST_UPDATE_LABELS
    ]
    if not names:
        return ""
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return f"Also starts {listed}."


class FetchTab(ScrollableContainer):
    """Content for the Fetch tab."""

    HELP = """
    Updates *Very Vanilla MQ*, anything you [watch on RedGuides](https://www.redguides.com/community/watched/resources), your licensed resources, and staff picks.

    For a single resource, enter its URL or ID.
    """

    _press = "update"

    def compose(self) -> ComposeResult:
        input_verb = "Enter" if detect_legacy_windows() else "Paste"
        with VerticalGroup(id="fetch_card"):
            yield Label("", id="fetch_sentence")
            with HorizontalGroup(id="fetch_detail_row"):
                yield Label("", id="fetch_detail")
                yield Label("", id="fetch_percent")
            yield with_help(EASY_UPDATE_HELP, Button("", id="update_watched"))  # _recompute fills it in
            with HorizontalGroup(id="fetch_options"):
                yield with_help(AUTO_RUN_HELP, Checkbox(
                    "Start Very Vanilla MQ when it's done",
                    id="auto_run_vvmq",
                    compact=True,
                    tooltip="Start Very Vanilla MQ after an update.",
                ))
                yield Label("", id="also_starts")
                yield Button(
                    "Update anyway",
                    id="update_anyway",
                    compact=True,
                    tooltip="Run the update again, even though nothing is waiting.",
                )
            with HorizontalGroup(id="fetch_account"):
                yield Label("", id="account_label")
                yield Button(
                    "Ding 🆙",
                    id="btn_ding",
                    compact=True,
                    tooltip="Upgrade your RedGuides account to level 2.",
                    action="app.ding_check",
                )
            with HorizontalGroup(id="fetch_single"):
                yield Label("Update just one", id="fetch_single_label")
                yield Input(
                    placeholder=f"{input_verb} a resource URL or ID",
                    id="resource_id_input",
                    compact=True,
                    tooltip="Update a single resource by its ID or URL.",
                )

    def on_mount(self) -> None:
        for attr in ("mq_down", "is_updating", "progress_visible", "progress_total",
                     "progress_done", "progress_title", "interface_running", "download_folder",
                     "current_env", "active_server", "_offer_active", "update_count",
                     "update_names", "nothing_installed", "counting", "watched_flash",
                     "provision_running"):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("username", "is_level_2"):
            self.watch(self.app, attr, self._refresh_account, init=False)
        self.set_interval(1 / 10, self._pulse_update_button)
        self._recompute()
        self._refresh_account()

    def on_resize(self) -> None:
        self._recompute()  # the names that fit depend on the width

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

    def _refresh_account(self) -> None:
        app = self.app
        level_1 = app.is_level_2 is False
        self.query_one("#btn_ding", Button).display = level_1
        if level_1:
            text = LEVEL_1
        elif not app.username:
            return  # blank, or what the startup check said, until the name arrives
        elif app.is_level_2:
            text = Content.from_markup("$name · Level 2 💛", name=app.username)
        else:
            text = Content.from_markup("$name · couldn't verify your level", name=app.username)
        self.query_one("#account_label", Label).update(text)

    def _can_start(self) -> bool:
        return sys.platform == "win32" and shortcuts.runnable_available(VVMQ)

    def _progress_state(self) -> CardState:
        app = self.app
        stop = dict(label="Stop 🛑", tooltip="Update in progress. Click to cancel.",
                    disabled=False, press="stop")
        if not app.progress_visible:
            return CardState("Updating…", Content(""), **stop)
        total, done = app.progress_total, app.progress_done
        return CardState(
            f"Updating {min(done + 1, total)} of {total}",
            Content(app.progress_title),
            percent=f"{100 * done // total}%",
            **stop,
        )

    def _card_state(self) -> CardState:
        """Derive the card from app state."""
        app = self.app
        if app.mq_down is None:
            return CardState(
                "Checking MQ status… 📞", Content("One moment."), "Update",
                "Please wait while we check MQ status.",
            )
        if app.mq_down:
            return CardState(
                "Very Vanilla MQ is down for the patch 💔", PATCH_DETAIL, "Update",
                "Very Vanilla MQ is down for patch day, check redguides.com for current status.",
                tone="-warning",
            )
        if app.provision_running:
            # Not a cancel toggle: this button doesn't own the work that's running.
            return CardState(
                "Setting up a server", SETUP_DETAIL, "Update", "Wait for the server setup to finish.",
            )
        if app.is_updating:
            if app._offer_active:
                # The update is past its cancellable phase.
                return CardState(
                    "Finishing update… 🏁", Content("Waiting on a question."), "Stop",
                    "Waiting on the post-update prompts.",
                )
            return self._progress_state()
        if app.interface_running:
            return CardState(
                "The RedGuides interface is running",
                Content("Update from redguides.com, or stop it with ^r."), "Update",
                "Update from redguides.com, or stop the interface first.",
            )
        if not app.download_folder:
            return CardState(
                "Choose a download folder first", NO_FOLDER_DETAIL, "Update",
                "Choose a download folder in Settings first.",
            )

        ready = dict(label=UPDATE_LABEL, tooltip=UPDATE_TOOLTIP, variant="error", disabled=False)
        count = app.update_count
        if app.watched_flash == "error":
            return CardState("Some resources failed to update", FAILED_DETAIL, tone="-error", **ready)
        if app.nothing_installed:
            return CardState("Nothing to update yet", NOTHING_DETAIL, **ready)
        if count:
            s = "" if count == 1 else "s"
            width = self.query_one("#fetch_detail", Label).size.width or CARD_WIDTH
            ready["tooltip"] = f"{count} resource{s} ready to fetch. {UPDATE_TOOLTIP}"
            return CardState(
                f"{count} update{s} ready", Content(names_line(app.update_names, width)), **ready,
            )
        if count == 0:
            if self._can_start():
                return CardState(
                    "Everything is up to date", Content(""), "Start Very Vanilla MQ 🍦",
                    shortcuts.runnable_tooltip(VVMQ), "success", False, press="start",
                )
            ready["variant"] = "default"
            return CardState("Everything is up to date", Content(""), **ready)
        # None: this client hasn't been counted.
        sentence = "Checking for updates…" if app.counting else "Ready to update"
        return CardState(sentence, Content(""), **ready)

    def _recompute(self) -> None:
        """Apply current app state to widgets."""
        app = self.app
        state = self._card_state()
        self._press = state.press

        sentence = self.query_one("#fetch_sentence", Label)
        sentence.update(Content(state.sentence))
        sentence.set_classes(state.tone)
        self.query_one("#fetch_detail", Label).update(state.detail)
        self.query_one("#fetch_percent", Label).update(state.percent)

        button = self.query_one("#update_watched", Button)
        button.label = state.label
        button.tooltip = state.tooltip
        button.variant = state.variant
        button.disabled = state.disabled

        # Starting needs no "when it's done", so the row says what starts instead.
        starting = state.press == "start"
        checkbox = self.query_one("#auto_run_vvmq", Checkbox)
        checkbox.display = not starting
        also_starts = self.query_one("#also_starts", Label)
        also_starts.display = starting
        also_starts.update(Content(also_starts_line(app.current_env) if starting else ""))
        self.query_one("#update_anyway", Button).display = starting

        auto_run = config.normalize_tristate(
            config.settings.from_env(app.current_env).get("AUTO_RUN_VVMQ"))
        with self.prevent(Checkbox.Changed):
            checkbox.value = auto_run == "always"

        self.query_one("#resource_id_input", Input).disabled = (
            app.settings_busy or not app.download_folder
        )

    #
    # Event handlers for widgets on this tab
    #

    @on(Button.Pressed, "#update_watched")
    def handle_update_watched_pressed(self, event: Button.Pressed) -> None:
        """Update, stop or start, whichever the button offers."""
        if self._press == "stop":
            self.app.cancel_update()
        elif self._press == "start":
            self.app.run_target(VVMQ)
        else:
            self.app.handle_update_watched()

    @on(Button.Pressed, "#update_anyway")
    def handle_update_anyway_pressed(self, event: Button.Pressed) -> None:
        self.app.handle_update_watched()

    @on(Checkbox.Changed, "#auto_run_vvmq")
    def handle_auto_run_changed(self, event: Checkbox.Changed) -> None:
        self.app.handle_toggle_auto_run_vvmq("always" if event.value else "never")

    @on(Input.Submitted, "#resource_id_input")
    def handle_resource_id_submitted(self, event: Input.Submitted) -> None:
        self.app.handle_update_resource_id()
