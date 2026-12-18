"""Buttons for the runnables and folders we know about: the Shortcuts tab, and the rows on Fetch."""
# textual framework
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, ItemGrid, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.widget import Widget
from textual.widgets import Button, Label

# local
from redfetch import shortcuts


# App state that changes what a shortcut can reach; active_server matters even when eq_path doesn't change.
WATCHED = ("is_updating", "download_folder", "eq_path", "current_env",
           "active_server", "provision_running", "patcher_install_running")


def refresh_shortcuts(owner: Widget) -> None:
    """Enable each of owner's shortcuts only when its target resolves on disk."""
    owner.disabled = owner.app.updates_busy
    for runnable in shortcuts.RUNNABLES:
        button = owner.query_one(f"#run_{runnable.key}", Button)
        button.tooltip = Content(shortcuts.runnable_tooltip(runnable))
        # Entries this client or server has no use for hide instead of erroring.
        button.display = shortcuts.runnable_visible(runnable)
        button.disabled = not shortcuts.runnable_available(runnable)
    for openable in shortcuts.OPENABLES:
        button = owner.query_one(f"#open_{openable.key}", Button)
        button.disabled = not shortcuts.openable_available(openable)
        button.tooltip = Content(shortcuts.openable_tooltip(openable))


class ShortcutsTab(ScrollableContainer):
    """Content for the Shortcuts tab."""

    HELP = """
    If a button is dimmed, redfetch can't find it yet.

    These work from the command line too, e.g. `redfetch run vvmq`
    """

    def compose(self) -> ComposeResult:
        with ItemGrid(id="executables_grid") as grid:
            grid.border_title = "Executables ⚡"
            for runnable in shortcuts.RUNNABLES:
                yield Button(
                    runnable.label,
                    id=f"run_{runnable.key}",
                    classes="executable",
                    tooltip=runnable.tooltip,
                )
        with ItemGrid(id="folders_grid") as grid:
            grid.border_title = "Folders 📁"
            for openable in shortcuts.OPENABLES:
                if openable.css == "folder":
                    yield Button(
                        openable.label,
                        id=f"open_{openable.key}",
                        classes="folder",
                        tooltip=openable.tooltip,
                    )
        with ItemGrid(id="files_grid") as grid:
            grid.border_title = "Files 📎"
            for openable in shortcuts.OPENABLES:
                if openable.css == "file":
                    yield Button(
                        openable.label,
                        id=f"open_{openable.key}",
                        classes="file",
                        tooltip=openable.tooltip,
                    )

    def on_mount(self) -> None:
        for attr in WATCHED:
            self.watch(self.app, attr, self._recompute, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # external installs/deletes fire no reactive; re-probe fs on show

    def _recompute(self) -> None:
        refresh_shortcuts(self)

    #
    # Event handlers for widgets on this tab
    #

    @on(Button.Pressed, ".executable")
    def handle_run_pressed(self, event: Button.Pressed) -> None:
        self.app.run_target(shortcuts.find_runnable(event.button.id.removeprefix("run_")))

    @on(Button.Pressed, ".folder, .file")
    def handle_open_pressed(self, event: Button.Pressed) -> None:
        self.app.open_target(shortcuts.find_openable(event.button.id.removeprefix("open_")))


class ShortcutRows(HorizontalGroup):
    """The same shortcuts as one-line rows under coloured headings, in two columns."""

    HELP = ShortcutsTab.HELP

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
        self._recompute()

    def _recompute(self) -> None:
        refresh_shortcuts(self)

    @on(Button.Pressed, ".executable")
    def handle_run_pressed(self, event: Button.Pressed) -> None:
        self.app.run_target(shortcuts.find_runnable(event.button.id.removeprefix("run_")))

    @on(Button.Pressed, ".folder, .file")
    def handle_open_pressed(self, event: Button.Pressed) -> None:
        self.app.open_target(shortcuts.find_openable(event.button.id.removeprefix("open_")))
