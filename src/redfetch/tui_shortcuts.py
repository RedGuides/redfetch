"""Rows for the runnables and folders we know about: the Shortcuts tab, and again on Fetch."""
# textual framework
from textual import events, on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.widget import Widget
from textual.widgets import Button, Label

# local
from redfetch import shortcuts
from redfetch.tui_widgets import HintLine


HELP = """
If a button is dimmed, redfetch can't find it yet.

These work from the command line too, e.g. `redfetch run vvmq`
"""

# App state that changes what a shortcut can reach; active_server matters even when eq_path doesn't change.
WATCHED = ("is_updating", "download_folder", "eq_path", "current_env",
           "active_server", "provision_running", "patcher_install_running")

# The room two columns need side by side; in less, one goes under the other.
TWO_COLUMNS = 46


def marked(label: str, available: bool) -> Content:
    """A shortcut's label, with a › in front when there's something to run or open, e.g. "› MySEQ"."""
    return Content(f"{'›' if available else ' '} {label}")


def refresh_shortcuts(owner: Widget) -> None:
    """Enable each of owner's shortcuts only when its target resolves on disk."""
    owner.disabled = owner.app.updates_busy
    for runnable in shortcuts.RUNNABLES:
        button = owner.query_one(f"#run_{runnable.key}", Button)
        button.tooltip = Content(shortcuts.runnable_tooltip(runnable))
        button.hint = Content(shortcuts.runnable_hint(runnable))
        # Entries this client or server has no use for hide instead of erroring.
        button.display = shortcuts.runnable_visible(runnable)
        button.disabled = not shortcuts.runnable_available(runnable)
        button.label = marked(runnable.label, not button.disabled)
    for openable in shortcuts.OPENABLES:
        button = owner.query_one(f"#open_{openable.key}", Button)
        button.disabled = not shortcuts.openable_available(openable)
        button.label = marked(openable.label, not button.disabled)
        button.tooltip = Content(shortcuts.openable_tooltip(openable))


class ShortcutRows(HorizontalGroup):
    """The shortcuts as one-line rows under coloured headings, in two columns where they fit."""

    HELP = HELP

    def compose(self) -> ComposeResult:
        with VerticalGroup(classes="shortcut_column -run"):
            yield Label("RUN ⚡", classes="shortcut_heading -run")
            for runnable in shortcuts.RUNNABLES:
                yield Button(
                    runnable.label,
                    id=f"run_{runnable.key}",
                    classes="executable",
                    compact=True,
                    tooltip=runnable.tooltip,
                )
        with VerticalGroup(classes="shortcut_column -open"):
            for css, heading in (("folder", "OPEN A FOLDER 📁"), ("file", "OPEN A FILE 📎")):
                yield Label(heading, classes=f"shortcut_heading -{css}")
                for openable in shortcuts.OPENABLES:
                    if openable.css == css:
                        yield Button(
                            openable.label,
                            id=f"open_{openable.key}",
                            classes=css,
                            compact=True,
                            tooltip=openable.tooltip,
                        )

    def on_mount(self) -> None:
        for attr in WATCHED:
            self.watch(self.app, attr, self._recompute, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # external installs/deletes fire no reactive; re-probe fs on show

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width < TWO_COLUMNS, "-stacked")

    def _recompute(self) -> None:
        refresh_shortcuts(self)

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
        yield ShortcutRows(id="shortcut_rows")
        yield HintLine()
