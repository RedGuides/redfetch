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
from redfetch.tui_shortcuts import SHORTCUT_MIN_SIZES, ShortcutRows
from redfetch.tui_widgets import CHECKBOX_CELLS, first_fit, level_words


EASY_UPDATE_HELP = f"""
To add more MacroQuest scripts, "watch" them [on RedGuides]({net.BASE_URL}/resources).
"""
AUTO_RUN_HELP = """
If MQ is already running when Very Vanilla updates, redfetch always asks before restarting it.
"""

UPDATE_LABEL = "Easy Update Button 🍦"
UPDATE_LABEL_OFF = "Easy Update Button"  # While it can't be pressed.
UPDATE_TOOLTIP = (
    "Update all resources that you've watched, as well as those we've marked 'special' like Very Vanilla MQ and other staff picks. "
    "(Manage watched resources on the website, and opt-in or out of any 'special' resources in settings.local.toml)"
)
AUTO_RUN_LABEL = "Start Very Vanilla MQ when it's done"
AUTO_RUN_LABEL_NARROW = "Start VV MQ when it's done"
CARD_WIDTH = 56  # $card in tui.tcss
MARK_CELLS = 3  # The level's emoji and the space before it.
LEVEL_MARKS = {True: ("💛", "Level 2, thank you!"), False: ("😪", "Level 1")}  # by is_level_2
DING_CELLS = 10  # The Ding button and the space before it.
SHORTCUT_OFFSET = (CARD_WIDTH + 4, 2)  # Includes the margins on FetchTab.-columns.
# (shortcut columns, minimum tab size), in priority order.
SIDE_BY_SIDE_LAYOUTS = {
    "full": (1, Size(150, 36)),  # Includes the log below the card and shortcuts.
    "columns": (1, SHORTCUT_MIN_SIZES[1] + SHORTCUT_OFFSET),
    "low": (2, SHORTCUT_MIN_SIZES[2] + SHORTCUT_OFFSET),
    "flat": (3, SHORTCUT_MIN_SIZES[3] + SHORTCUT_OFFSET),
}
STACK_HEIGHT = 36  # Minimum height for shortcuts below the card.
TALL_FULL_SIZE = Size(92, 54)  # A very tall tab fits "full" at a narrower width.
SINGLE_HEIGHT = 16  # Minimum height for "Update just one".

VVMQ = shortcuts.find_runnable("vvmq")

# Text variants are ordered from widest to narrowest.
PATCH = ("Very Vanilla MQ is down for the patch 💔", "VV MQ is down for the patch 💔")
PATCH_DETAIL = Content.from_markup(f"Check [@click=app.link('{net.BASE_URL}')]redguides.com[/] for news.")
# The Fetch card and update notifications share these messages.
TROUBLE = {
    "no_connection": ("Can't reach RedGuides", "Check your connection."),
    "server_error": ("RedGuides is having trouble", "Try again in a few minutes."),
}
SETUP_DETAIL = (
    Content.from_markup("Wait for the server setup on [@click=app.show_tab('servers')]Servers[/] to finish."),
    Content.from_markup("Wait for it to finish on [@click=app.show_tab('servers')]Servers[/]."),
)
INTERFACE_DETAIL = (
    Content("Update from redguides.com, or stop it with Ctrl+R."),
    Content("Stop it with Ctrl+R to update here."),
)
NO_FOLDER_DETAIL = Content.from_markup("It's in [@click=app.show_tab('settings')]Settings[/], under Folders.")
FAILED_DETAIL = Content.from_markup("Check the [@click=app.focus_search]log[/] for details.")
NOTHING_DETAIL = (
    Content.from_markup(
        "Turn on maps in [@click=app.show_tab('settings')]Settings[/] or "
        f"[@click=app.link('{utils.UI_CATEGORY_URL}')]watch a UI[/] on RedGuides."
    ),
    Content.from_markup(
        "Turn on [@click=app.show_tab('settings')]maps[/], or "
        f"[@click=app.link('{utils.UI_CATEGORY_URL}')]watch a UI[/]."
    ),
)
# Level 1 sees this beside Ding, in place of a checkbox that has no MacroQuest to start.
PITCH = ("🍦 Very Vanilla MQ comes with level 2", "VV MQ comes with level 2")


class CardState(NamedTuple):
    """Fetch card content, styling and button action."""

    sentence: str
    detail: Content
    label: str
    tooltip: str
    variant: str = "default"
    disabled: bool = True
    tone: str = ""  # CSS class for the status line
    press: str = "update"  # "update", "stop", "start" or "retry"
    percent: str = ""
    count: str = ""  # Rendered as Digits when space permits
    progress: float | None = None  # 0 to 1, or None to hide the fill


def fetch_layout(room: Size) -> str:
    """Prefer shortcuts beside the card, then below it, then the card alone."""
    if room.width >= TALL_FULL_SIZE.width and room.height >= TALL_FULL_SIZE.height:
        return "full"
    for layout, (_, needs) in SIDE_BY_SIDE_LAYOUTS.items():
        if room.width >= needs.width and room.height >= needs.height:
            return layout
    if room.width >= CARD_WIDTH and room.height >= STACK_HEIGHT:
        return "stack"
    return "card"


def can_update(app) -> bool:
    """Whether an update can start now: nothing else is running and a download folder is set."""
    # Patch day only stops the big button.
    return not app.settings_busy and bool(app.download_folder)


def also_starts_line(env: str) -> str:
    """List programs configured to start with MacroQuest."""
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
    """Update button with a progress fill."""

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
        return Strip.join([Strip(Segment.apply_style(filled, post_style=ink), filled.cell_length), line.crop(tip)])


class FetchCard(VerticalGroup):
    """Update status and controls."""


class FetchTab(ScrollableContainer):
    """Content for the Fetch tab."""

    HELP = f"""
    Updates *Very Vanilla MQ*, anything you [watch on RedGuides]({utils.WATCHED_URL}), your licensed resources, and staff picks.

    *Ctrl+P*: paste a resource URL or ID.
    """

    _press = "update"

    def compose(self) -> ComposeResult:
        input_verb = "Enter" if detect_legacy_windows() else "Paste"
        with VerticalGroup(id="fetch_top"):
            with FetchCard():
                with HorizontalGroup(id="fetch_account"):
                    yield Label("Who's this?", id="account_label")
                    yield Label("", id="account_level")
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
                    yield Label("", id="level_pitch")
                    yield Button(
                        "Update anyway",
                        id="update_anyway",
                        compact=True,
                        tooltip="Run the update again, even though nothing is waiting.",
                    )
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
        for attr in (
            "mq_down",
            "trouble",
            "is_updating",
            "progress_total",
            "progress_done",
            "progress_title",
            "interface_running",
            "download_folder",
            "current_env",
            "active_server",
            "_offer_active",
            "update_count",
            "nothing_installed",
            "counting",
            "watched_flash",
            "provision_running",
            "fetch_layout",
            "is_level_2",
        ):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("username", "is_level_2"):
            self.watch(self.app, attr, self._refresh_account, init=False)
        self.set_interval(1 / 10, self._pulse_update_button)
        self._recompute()
        self._refresh_account()

    def on_resize(self) -> None:
        self._recompute()
        self._refresh_account()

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
        # Settings states the level. Here it's an emoji after the name, and the greeting's tooltip.
        emoji, level = LEVEL_MARKS.get(app.is_level_2, ("", ""))
        mark = self.query_one("#account_level", Label)
        mark.display = bool(emoji and app.username)
        mark.update(emoji)
        label = self.query_one("#account_label", Label)
        label.tooltip = mark.tooltip = level or None
        # Cut a long name short before it pushes the emoji out.
        room = self.query_one(FetchCard).size.width or CARD_WIDTH
        label.styles.max_width = room - MARK_CELLS if mark.display else room
        if not app.username:
            return  # keep what the startup check said
        if app.is_level_2 is False:
            greeting = "[$foreground italic]Hi [$text-accent bold]$name.[/][/]"
        else:
            greeting = "[$foreground italic]Hail, [$text-accent bold]$name![/][/]"
        unverified = app.is_level_2 is None
        label.update(
            Content.from_markup(
                f"{greeting} · $level" if unverified else greeting, name=app.username, level=level_words(app)
            )
        )

    def _can_start(self) -> bool:
        return sys.platform == "win32" and shortcuts.runnable_available(VVMQ)

    def _progress_state(self) -> CardState:
        app = self.app
        stop = dict(label="Stop 🛑", tooltip="Update in progress. Click to cancel.", disabled=False, press="stop")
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
            return CardState("Checking MQ status… 📞", Content(""), UPDATE_LABEL_OFF, "Checking MQ status.")
        if app.mq_down:
            return CardState(
                first_fit(PATCH, room),
                PATCH_DETAIL,
                UPDATE_LABEL_OFF,
                "Very Vanilla MQ is down for patch day, check redguides.com for current status.",
                tone="-warning",
            )
        if app.provision_running:
            # Setup is cancelled from the Servers tab.
            return CardState(
                f"Setting up {app.provision_label}",
                first_fit(SETUP_DETAIL, room),
                UPDATE_LABEL_OFF,
                "Wait for the server setup to finish.",
            )
        if app.interface_running:
            return CardState(
                "The RedGuides interface is running",
                first_fit(INTERFACE_DETAIL, room),
                UPDATE_LABEL_OFF,
                "Update from redguides.com, or stop the interface first.",
            )
        if not app.download_folder:
            return CardState(
                "Choose a download folder first",
                NO_FOLDER_DETAIL,
                UPDATE_LABEL_OFF,
                "Choose a download folder in Settings first.",
            )
        if app.trouble and app.update_count is None and not app.counting:
            sentence, detail = TROUBLE[app.trouble]
            return CardState(
                sentence,
                Content(detail),
                "Try again 🔄",
                "Check MQ status and look for updates without downloading them.",
                variant="primary",
                disabled=False,
                tone="-warning",
                press="retry",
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
                    "Everything is up to date",
                    Content(""),
                    "Start Very Vanilla MQ 🍦",
                    shortcuts.runnable_tooltip(VVMQ),
                    variant="success",
                    disabled=False,
                    tone=tone,
                    press="start",
                )
            ready["variant"] = "default"
            return CardState("Everything is up to date", Content(""), tone=tone, **ready)
        sentence = "Checking for updates…" if app.counting else "Ready to update"
        return CardState(sentence, Content(""), **ready)

    def _recompute(self) -> None:
        """Apply current app state to widgets."""
        app = self.app
        self.set_class(app.fetch_layout != "card", "-roomy")
        self.set_class(app.fetch_layout in SIDE_BY_SIDE_LAYOUTS, "-columns")
        for layout in ("low", "flat", "full"):
            self.set_class(app.fetch_layout == layout, f"-{layout}")
        columns, _ = SIDE_BY_SIDE_LAYOUTS.get(app.fetch_layout, (2, None))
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
        self.query_one("#fetch_detail_row").set_class(bool(state.percent), "-percent")

        button = self.query_one("#update_watched", UpdateButton)
        button.label = state.label
        button.tooltip = state.tooltip
        button.variant = state.variant
        button.disabled = state.disabled
        button.progress = state.progress

        starting = state.press == "start"
        level_1 = app.is_level_2 is False
        # Whoever has MacroQuest.exe can start it, whatever their level.
        pitching = level_1 and not shortcuts.runnable_available(VVMQ)
        checkbox = self.query_one("#auto_run_vvmq", Checkbox)
        checkbox.display = not starting and not pitching
        also_starts = self.query_one("#also_starts", Label)
        also_starts.display = starting
        also_starts.update(Content(also_starts_line(app.current_env) if starting else ""))
        self.query_one("#update_anyway", Button).display = starting
        self.query_one("#btn_ding", Button).display = level_1

        with self.prevent(Checkbox.Changed):
            checkbox.value = app.auto_run_vvmq() == "always"
        room = (self.query_one(FetchCard).size.width or CARD_WIDTH) - (DING_CELLS if level_1 else 0)
        pitch = self.query_one("#level_pitch", Label)
        pitch.display = pitching
        pitch.update(first_fit(PITCH, room))
        label = first_fit((AUTO_RUN_LABEL, AUTO_RUN_LABEL_NARROW), room - CHECKBOX_CELLS)
        if checkbox.label.plain != label:
            checkbox.label = label

        self.query_one("#fetch_single").display = self.size.height >= SINGLE_HEIGHT
        self.query_one("#resource_id_input", Input).disabled = not can_update(app)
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
        elif self._press == "retry":
            self.app.load_startup_status(refresh=True)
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
