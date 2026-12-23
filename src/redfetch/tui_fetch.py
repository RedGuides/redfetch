"""The Fetch tab: the card, then what joins it in a bigger window."""
# standard
import sys
from math import cos, pi
from typing import NamedTuple

# third-party
from rich.console import detect_legacy_windows
from rich.segment import Segment
from rich.style import Style

# textual framework
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.geometry import Size
from textual.reactive import reactive
from textual.strip import Strip
from textual.widgets import Button, Checkbox, Digits, Input, Label

# local
from redfetch import config
from redfetch import shortcuts
from redfetch import utils
from redfetch.tui_log import LogPanel
from redfetch.tui_shortcuts import ShortcutRows
from redfetch.tui_widgets import first_fit, with_help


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
AUTO_RUN_LABEL = "Start Very Vanilla MQ when it's done"
AUTO_RUN_LABEL_NARROW = "Start VV MQ when it's done"
CARD_WIDTH = 56  # $card in tui.tcss
# The room the shortcuts need to join the card: beside it in one column, or under it in two.
COLUMN_WIDTH, COLUMN_HEIGHT, STACK_HEIGHT = 30, 21, 36
# The height the card needs to keep "Update just one".
SINGLE_HEIGHT = 16
# The room the log needs for a band under the card and shortcuts.
FULL_WIDTH, FULL_HEIGHT = 150, 36

VVMQ = shortcuts.find_runnable("vvmq")

# Where a line has two wordings, the second is for a card too narrow for the first.
PATCH = ("Very Vanilla MQ is down for the patch 💔", "VV MQ is down for the patch 💔")
PATCH_DETAIL = Content.from_markup(
    "Check [@click=app.link('https://www.redguides.com/community')]redguides.com[/] for news."
)
SETUP_DETAIL = (
    Content.from_markup(
        "Wait for the server setup on [@click=app.show_tab('servers')]Servers[/] to finish."),
    Content.from_markup("Wait for it to finish on [@click=app.show_tab('servers')]Servers[/]."),
)
INTERFACE_DETAIL = (
    Content("Update from redguides.com, or stop it with ^r."),
    Content("Stop it with ^r to update here."),
)
NO_FOLDER_DETAIL = Content.from_markup(
    "It's in [@click=app.show_tab('settings')]Settings[/], under Folders."
)
FAILED_DETAIL = Content.from_markup("The [@click=app.focus_search]log[/] says which.")
NOTHING_DETAIL = (
    Content.from_markup(
        "Turn on maps in [@click=app.show_tab('settings')]Settings[/], or "
        f"[@click=app.link('{utils.UI_CATEGORY_URL}')]watch a UI[/] on RedGuides."),
    Content.from_markup(
        "Turn on [@click=app.show_tab('settings')]maps[/], or "
        f"[@click=app.link('{utils.UI_CATEGORY_URL}')]watch a UI[/]."),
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
    tone: str = ""          # the sentence's class: "", "-warning", "-error" or "-success"
    press: str = "update"   # what the big button does: "update", "stop" or "start"
    percent: str = ""
    count: str = ""         # the number the sentence starts with, drawn big where there's room
    progress: float | None = None  # how far an update is, from 0 to 1, while the button shows it


def fetch_layout(room: Size) -> str:
    """What Fetch shows in a room this size: the "card" alone, more in a "stack" or in "columns", or the "full" set."""
    if room.width >= FULL_WIDTH and room.height >= FULL_HEIGHT:
        return "full"
    if room.width >= CARD_WIDTH + COLUMN_WIDTH and room.height >= COLUMN_HEIGHT:
        return "columns"
    if room.width >= CARD_WIDTH and room.height >= STACK_HEIGHT:
        return "stack"
    return "card"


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


class UpdateButton(Button):
    """The big button. During an update it is the progress bar too, filling from the left."""

    COMPONENT_CLASSES = {"update-button--fill"}

    progress: reactive[float | None] = reactive(None)

    def watch_progress(self, progress: float | None) -> None:
        self.set_class(progress is not None, "-progress")

    def render_line(self, y: int) -> Strip:
        # Textual's styles colour a whole widget or none of it, so the fill is painted over the button's own lines.
        line = super().render_line(y)
        if not self.progress:
            return line
        fill = self.get_component_styles("update-button--fill").background
        ink = Style.from_color((fill + fill.get_contrast_text()).rich_color, fill.rich_color)
        tip = round(self.progress * self.size.width)
        filled = line.crop(0, tip)
        return Strip.join([
            Strip(Segment.apply_style(filled, post_style=ink), filled.cell_length), line.crop(tip)])


class FetchTab(ScrollableContainer):
    """Content for the Fetch tab."""

    HELP = """
    Updates *Very Vanilla MQ*, anything you [watch on RedGuides](https://www.redguides.com/community/watched/resources), your licensed resources, and staff picks.

    For a single resource, enter its URL or ID.
    """

    _press = "update"

    def compose(self) -> ComposeResult:
        input_verb = "Enter" if detect_legacy_windows() else "Paste"
        with VerticalGroup(id="fetch_top"):
            with VerticalGroup(id="fetch_card"):
                with VerticalGroup(id="fetch_headline"):
                    yield Digits("", id="fetch_digits")
                    yield Label("", id="fetch_sentence")
                with HorizontalGroup(id="fetch_detail_row"):
                    yield Label("", id="fetch_detail")
                    yield Label("", id="fetch_percent")
                yield with_help(EASY_UPDATE_HELP, UpdateButton("", id="update_watched"))  # _recompute fills it in
                with HorizontalGroup(id="fetch_options"):
                    yield with_help(AUTO_RUN_HELP, Checkbox(
                        AUTO_RUN_LABEL,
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
            with VerticalGroup(id="fetch_more"):
                yield ShortcutRows(id="fetch_shortcuts")
        yield LogPanel(id="log_band")

    def on_mount(self) -> None:
        for attr in ("mq_down", "is_updating", "progress_visible", "progress_total",
                     "progress_done", "progress_title", "interface_running", "download_folder",
                     "current_env", "active_server", "_offer_active", "update_count",
                     "nothing_installed", "counting", "watched_flash",
                     "provision_running", "fetch_layout"):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("username", "is_level_2"):
            self.watch(self.app, attr, self._refresh_account, init=False)
        self.set_interval(1 / 10, self._pulse_update_button)
        self._recompute()
        self._refresh_account()

    def on_resize(self) -> None:
        self._recompute()  # the names that fit depend on the width, and the box for one on the height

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
            text = Content.from_markup("[italic]Hail, [bold]$name![/][/] · Level 2 💛", name=app.username)
        else:
            text = Content.from_markup(
                "[italic]Hail, [bold]$name![/][/] · couldn't verify your level", name=app.username)
        self.query_one("#account_label", Label).update(text)

    def _can_start(self) -> bool:
        return sys.platform == "win32" and shortcuts.runnable_available(VVMQ)

    def _progress_state(self) -> CardState:
        app = self.app
        stop = dict(label="Stop 🛑", tooltip="Update in progress. Click to cancel.",
                    disabled=False, press="stop")
        if not app.progress_visible:
            return CardState("Updating…", Content(""), progress=0, **stop)
        total, done = app.progress_total, app.progress_done
        return CardState(
            f"Updating {min(done + 1, total)} of {total}",
            Content(app.progress_title),
            percent=f"{100 * done // total}%",
            progress=done / total,
            **stop,
        )

    def _card_state(self) -> CardState:
        """Derive the card from app state."""
        app = self.app
        room = self.query_one("#fetch_card").size.width or CARD_WIDTH
        if app.is_updating:
            if app._offer_active:
                # The update is past its cancellable phase.
                return CardState(
                    "Finishing update… 🏁", Content("Waiting on a question."), "Stop",
                    "Waiting on the post-update prompts.",
                )
            return self._progress_state()
        if app.mq_down is None:
            return CardState(
                "Checking MQ status… 📞", Content("One moment."), "Update",
                "Please wait while we check MQ status.",
            )
        if app.mq_down:
            return CardState(
                first_fit(PATCH, room), PATCH_DETAIL, "Update",
                "Very Vanilla MQ is down for patch day, check redguides.com for current status.",
                tone="-warning",
            )
        if app.provision_running:
            # Not a cancel toggle: this button doesn't own the work that's running.
            return CardState(
                f"Setting up {app.provision_label or 'a server'}", first_fit(SETUP_DETAIL, room), "Update",
                "Wait for the server setup to finish.",
            )
        if app.interface_running:
            return CardState(
                "The RedGuides interface is running", first_fit(INTERFACE_DETAIL, room), "Update",
                "Update from redguides.com, or stop the interface first.",
            )
        if not app.download_folder:
            return CardState(
                "Choose a download folder first", NO_FOLDER_DETAIL, "Update",
                "Choose a download folder in Settings first.",
            )

        ready = dict(label=UPDATE_LABEL, tooltip=UPDATE_TOOLTIP, variant="primary", disabled=False)
        count = app.update_count
        if app.watched_flash == "error":
            return CardState("Some resources failed to update", FAILED_DETAIL, tone="-error", **ready)
        if app.nothing_installed:
            return CardState("Nothing to update yet", first_fit(NOTHING_DETAIL, room), **ready)
        if count:
            s = "" if count == 1 else "s"
            ready["tooltip"] = f"{count} resource{s} ready to fetch. {UPDATE_TOOLTIP}"
            client = config.ENVS[app.current_env]
            return CardState(f"update{s} ready for {client}", Content(""), count=str(count), **ready)
        if count == 0:
            tone = "-success" if app.watched_flash == "success" else ""
            if self._can_start():
                return CardState(
                    "Everything is up to date", Content(""), "Start Very Vanilla MQ 🍦",
                    shortcuts.runnable_tooltip(VVMQ), "success", False, tone, press="start",
                )
            ready["variant"] = "default"
            return CardState("Everything is up to date", Content(""), tone=tone, **ready)
        # None: this client hasn't been counted.
        sentence = "Checking for updates…" if app.counting else "Ready to update"
        return CardState(sentence, Content(""), **ready)

    def _recompute(self) -> None:
        """Apply current app state to widgets."""
        app = self.app
        self.set_class(app.fetch_layout != "card", "-roomy")
        self.set_class(app.fetch_layout in ("columns", "full"), "-columns")
        self.set_class(app.fetch_layout == "full", "-full")
        state = self._card_state()
        self._press = state.press

        digits = self.query_one("#fetch_digits", Digits)
        digits.display = bool(state.count) and self.has_class("-roomy")
        digits.update(state.count)
        self.query_one("#fetch_card").set_class(digits.display, "-count")
        sentence = self.query_one("#fetch_sentence", Label)
        spelled = state.count and not digits.display
        sentence.update(Content(f"{state.count} {state.sentence}" if spelled else state.sentence))
        sentence.set_classes(state.tone)
        self.query_one("#fetch_detail", Label).update(state.detail)
        self.query_one("#fetch_percent", Label).update(state.percent)

        button = self.query_one("#update_watched", UpdateButton)
        button.label = state.label
        button.tooltip = state.tooltip
        button.variant = state.variant
        button.disabled = state.disabled
        button.progress = state.progress

        # Starting needs no "when it's done", so the row says what starts instead.
        starting = state.press == "start"
        checkbox = self.query_one("#auto_run_vvmq", Checkbox)
        checkbox.display = not starting
        also_starts = self.query_one("#also_starts", Label)
        also_starts.display = starting
        also_starts.update(Content(also_starts_line(app.current_env) if starting else ""))
        self.query_one("#update_anyway", Button).display = starting

        with self.prevent(Checkbox.Changed):
            checkbox.value = app.auto_run_vvmq() == "always"
        # Beside its label the box takes three cells, and a space either side of the label.
        room = self.query_one("#fetch_card").size.width or CARD_WIDTH
        label = first_fit((AUTO_RUN_LABEL, AUTO_RUN_LABEL_NARROW), room - 5)
        if checkbox.label.plain != label:
            checkbox.label = label

        self.query_one("#fetch_single").display = self.size.height >= SINGLE_HEIGHT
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
