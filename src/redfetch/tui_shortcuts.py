"""The shortcut buttons on the Shortcuts and Fetch tabs."""
# textual framework
from textual import events, on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.geometry import Size
from textual.widgets import Button, Label

# local
from redfetch import shortcuts
from redfetch.tui_widgets import HintLine


HELP = """
If a button is dimmed, redfetch can't find it yet.

These work from the command line too, e.g. `redfetch run vvmq`
"""

# App state that can change which shortcuts work
WATCHED = ("is_updating", "download_folder", "eq_path", "current_env",
           "active_server", "provision_running", "patcher_install_running")

# The room the shortcuts need in one, two and three columns. The widths add up the min-widths in tui.tcss.
ROOM = {1: Size(26, 19), 2: Size(50, 11), 3: Size(74, 7)}


def icon_first(label: str) -> Content:
    """A shortcut's label with its icon moved to the front, e.g. "🐲 EQGame 🩹" for "EQGame 🐲🩹"."""
    name, _, icons = label.rpartition(" ")
    return Content(f"{icons[0]} {name} {icons[1:]}".rstrip())


class ShortcutRows(HorizontalGroup):
    """The shortcut buttons, in as many columns as their tab asks for."""

    HELP = HELP

    def compose(self) -> ComposeResult:
        with VerticalGroup(classes="shortcut_column -run"):
            yield Label("RUN ⚡", classes="shortcut_heading -run")
            for runnable in shortcuts.RUNNABLES:
                yield Button(
                    icon_first(runnable.label),
                    id=f"run_{runnable.key}",
                    classes="executable",
                    variant="error",
                    compact=True,
                )
        with VerticalGroup(classes="shortcut_column -open"):
            for css, variant, heading in (
                ("folder", "warning", "OPEN A FOLDER 📁"), ("file", "primary", "OPEN A FILE 📎"),
            ):
                with VerticalGroup(classes=f"shortcut_group -{css}"):
                    yield Label(heading, classes=f"shortcut_heading -{css}")
                    for openable in shortcuts.OPENABLES:
                        if openable.css == css:
                            yield Button(
                                icon_first(openable.label),
                                id=f"open_{openable.key}",
                                classes=css,
                                variant=variant,
                                compact=True,
                            )

    def on_mount(self) -> None:
        for attr in WATCHED:
            self.watch(self.app, attr, self._recompute, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # files may have come or gone since

    def in_columns(self, columns: int) -> None:
        """Put the shortcuts in one, two or three columns."""
        self.set_class(columns == 1, "-stacked")
        self.set_class(columns == 3, "-spread")

    def _recompute(self) -> None:
        """Bring each shortcut up to date: its tooltip, and whether it's shown and enabled."""
        self.disabled = self.app.updates_busy
        for runnable in shortcuts.RUNNABLES:
            button = self.query_one(f"#run_{runnable.key}", Button)
            button.tooltip = Content(shortcuts.runnable_tooltip(runnable))
            button.hint = Content(runnable.tooltip)  # the exe's name doesn't fit the line
            button.display = shortcuts.runnable_visible(runnable)
            button.disabled = not shortcuts.runnable_available(runnable)
        for openable in shortcuts.OPENABLES:
            button = self.query_one(f"#open_{openable.key}", Button)
            button.disabled = not shortcuts.openable_available(openable)
            button.tooltip = Content(shortcuts.openable_tooltip(openable))
        self.app.hints_changed_signal.publish(None)

    @on(Button.Pressed, ".executable")
    def handle_run_pressed(self, event: Button.Pressed) -> None:
        self.app.run_target(shortcuts.find_runnable(event.button.id.removeprefix("run_")))

    @on(Button.Pressed, ".folder, .file")
    def handle_open_pressed(self, event: Button.Pressed) -> None:
        self.app.open_target(shortcuts.find_openable(event.button.id.removeprefix("open_")))


class ShortcutsTab(ScrollableContainer):
    """Content for the Shortcuts tab."""

    HELP = HELP

    def compose(self) -> ComposeResult:
        yield ShortcutRows()
        yield HintLine()

    def on_resize(self, event: events.Resize) -> None:
        hint = 0 if self.screen.has_class("-tiny") else 1  # a tiny window has no hint line
        room = event.size - (0, hint)
        fit = (columns for columns, needs in ROOM.items()
               if room.width >= needs.width and room.height >= needs.height)
        # As few columns as fit whole, or else one, which scrolls.
        self.query_one(ShortcutRows).in_columns(next(fit, 1))
