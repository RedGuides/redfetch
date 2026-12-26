"""The Fetch tab."""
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
from redfetch import net
from redfetch import shortcuts
from redfetch import utils
from redfetch.tui_log import LogPanel
from redfetch.tui_shortcuts import ROOM, ShortcutRows
from redfetch.tui_widgets import CHECKBOX_CELLS, first_fit, level_words


EASY_UPDATE_HELP = f"""
To add more MacroQuest scripts, "watch" them [on RedGuides]({net.BASE_URL}/resources).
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
# Beside the card the shortcuts start four cells past it and two rows down.
PAST_CARD = (CARD_WIDTH + 4, 2)
# Layouts with the shortcuts beside the card: the columns they're in, and the room that takes.
# The first that fits wins, so a lower window has them in more columns.
BESIDE = {
    "full": (1, Size(150, 36)),  # with the log in a band under the card and shortcuts
    "columns": (1, ROOM[1] + PAST_CARD),
    "low": (2, ROOM[2] + PAST_CARD),
    "flat": (3, ROOM[3] + PAST_CARD),
}
# The height the shortcuts need under the card.
STACK_HEIGHT = 36
# The height the card needs to keep "Update just one".
SINGLE_HEIGHT = 16

VVMQ = shortcuts.find_runnable("vvmq")

# Pairs are (wide, narrow) wordings.
PATCH = ("Very Vanilla MQ is down for the patch 💔", "VV MQ is down for the patch 💔")
PATCH_DETAIL = Content.from_markup(
    f"Check [@click=app.link('{net.BASE_URL}')]redguides.com[/] for news."
)
SETUP_DETAIL = (
    Content.from_markup(
        "Wait for the server setup on [@click=app.show_tab('servers')]Servers[/] to finish."),
    Content.from_markup("Wait for it to finish on [@click=app.show_tab('servers')]Servers[/]."),
)
INTERFACE_DETAIL = (
    Content("Update from redguides.com, or stop it with Ctrl+R."),
    Content("Stop it with Ctrl+R to update here."),
)
NO_FOLDER_DETAIL = Content.from_markup(
    "It's in [@click=app.show_tab('settings')]Settings[/], under Folders."
)
FAILED_DETAIL = Content.from_markup("Check the [@click=app.focus_search]log[/] for details.")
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
    progress: float | None = None  # 0 to 1 while the button is a progress bar


def fetch_layout(room: Size) -> str:
    """Pick the Fetch layout that fits: one of BESIDE, or else "stack" or "card"."""
    for layout, (_, needs) in BESIDE.items():
        if room.width >= needs.width and room.height >= needs.height:
            return layout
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
    """The big button, which doubles as the progress bar during an update."""

    COMPONENT_CLASSES = {"update-button--fill"}
    HELP = EASY_UPDATE_HELP

    progress: reactive[float | None] = reactive(None)

    def watch_progress(self, progress: float | None) -> None:
        self.set_class(progress is not None, "-progress")

    def render_line(self, y: int) -> Strip:
        # CSS can't colour part of a widget, so paint the fill here.
        line = super().render_line(y)
        if not self.progress:
            return line
        fill = self.get_component_styles("update-button--fill").background
        ink = Style.from_color((fill + fill.get_contrast_text()).rich_color, fill.rich_color)
        tip = round(self.progress * self.size.width)
        filled = line.crop(0, tip)
        return Strip.join([
            Strip(Segment.apply_style(filled, post_style=ink), filled.cell_length), line.crop(tip)])


class FetchCard(VerticalGroup):
    """The card: what there is to update, the big button, and a few lines under it."""


class FetchTab(ScrollableContainer):
    """Content for the Fetch tab."""

    HELP = f"""
    Updates *Very Vanilla MQ*, anything you [watch on RedGuides]({utils.WATCHED_URL}), your licensed resources, and staff picks.

    For a single resource, enter its URL or ID.
    """

    _press = "update"

    def compose(self) -> ComposeResult:
        input_verb = "Enter" if detect_legacy_windows() else "Paste"
        with VerticalGroup(id="fetch_top"):
            with FetchCard():
                yield Digits("", id="fetch_digits")
                yield Label("", id="fetch_sentence")
                with HorizontalGroup(id="fetch_detail_row"):
                    yield Label("", id="fetch_detail")
                    yield Label("", id="fetch_percent")
                yield UpdateButton("", id="update_watched")  # _recompute fills it in
                with HorizontalGroup(id="fetch_options"):
                    auto_run = Checkbox(AUTO_RUN_LABEL, id="auto_run_vvmq", compact=True)
                    auto_run.HELP = AUTO_RUN_HELP
                    yield auto_run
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
            yield ShortcutRows()
        yield LogPanel(id="log_band")

    def on_mount(self) -> None:
        for attr in ("mq_down", "is_updating", "progress_total", "progress_done",
                     "progress_title", "interface_running", "download_folder",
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
        self._recompute()  # the wording depends on the width, and "Update just one" on the height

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
        # Tint away from the text color, or the text flips between black and white.
        away = button.styles.background.get_contrast_text().inverse
        button.styles.background_tint = away.with_alpha(glow)

    def _refresh_account(self) -> None:
        app = self.app
        level_1 = app.is_level_2 is False
        self.query_one("#btn_ding", Button).display = level_1
        if level_1:
            text = LEVEL_1
        elif not app.username:
            return  # keep what the startup check said
        else:
            text = Content.from_markup(
                "[italic]Hail, [bold]$name![/][/] · $level", name=app.username, level=level_words(app))
        self.query_one("#account_label", Label).update(text)

    def _can_start(self) -> bool:
        return sys.platform == "win32" and shortcuts.runnable_available(VVMQ)

    def _progress_state(self) -> CardState:
        app = self.app
        stop = dict(label="Stop 🛑", tooltip="Update in progress. Click to cancel.",
                    disabled=False, press="stop")
        if not app.progress_total:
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
        room = self.query_one(FetchCard).size.width or CARD_WIDTH
        if app.is_updating:
            if app._offer_active:
                # Too late to cancel.
                return CardState("Finishing update… 🏁", Content(""), "Stop", "Finishing the update.")
            return self._progress_state()
        if app.mq_down is None:
            return CardState("Checking MQ status… 📞", Content(""), "Update", "Checking MQ status.")
        if app.mq_down:
            return CardState(
                first_fit(PATCH, room), PATCH_DETAIL, "Update",
                "Very Vanilla MQ is down for patch day, check redguides.com for current status.",
                tone="-warning",
            )
        if app.provision_running:
            # Setup is cancelled from the Servers tab.
            return CardState(
                f"Setting up {app.provision_label}", first_fit(SETUP_DETAIL, room), "Update",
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
            client = config.ENVS[app.current_env]
            return CardState(f"update{s} ready for {client}", Content(""), count=str(count), **ready)
        if count == 0:
            tone = "-success" if app.watched_flash == "success" else ""
            if self._can_start():
                return CardState(
                    "Everything is up to date", Content(""), "Start Very Vanilla MQ 🍦",
                    shortcuts.runnable_tooltip(VVMQ), variant="success", disabled=False, tone=tone,
                    press="start",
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
        self.set_class(app.fetch_layout in BESIDE, "-columns")
        for layout in ("low", "flat", "full"):
            self.set_class(app.fetch_layout == layout, f"-{layout}")
        columns, _ = BESIDE.get(app.fetch_layout, (2, None))  # under the card they're in two
        self.query_one(ShortcutRows).in_columns(columns)
        state = self._card_state()
        self._press = state.press

        digits = self.query_one("#fetch_digits", Digits)
        digits.display = bool(state.count) and self.has_class("-roomy")
        digits.update(state.count)
        self.query_one(FetchCard).set_class(digits.display, "-count")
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
        room = self.query_one(FetchCard).size.width or CARD_WIDTH
        label = first_fit((AUTO_RUN_LABEL, AUTO_RUN_LABEL_NARROW), room - CHECKBOX_CELLS)
        if checkbox.label.plain != label:
            checkbox.label = label

        self.query_one("#fetch_single").display = self.size.height >= SINGLE_HEIGHT
        self.query_one("#resource_id_input", Input).disabled = (
            app.settings_busy or not app.download_folder
        )
        app.hints_changed_signal.publish(None)

    #
    # Event handlers for widgets on this tab
    #

    @on(Button.Pressed, "#update_watched")
    def handle_update_watched_pressed(self, event: Button.Pressed) -> None:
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
        self.app.handle_toggle_auto_run_vvmq(event.value)

    @on(Input.Submitted, "#resource_id_input")
    def handle_resource_id_submitted(self, event: Input.Submitted) -> None:
        self.app.handle_update_resource_id()
