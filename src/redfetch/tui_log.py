"""The log: what redfetch printed, with search, copy and clear."""
# textual framework
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, Vertical
from textual.events import Print
from textual.geometry import Offset
from textual.selection import Selection
from textual.widgets import Button, Input, Label, Log


class PrintCapturingLog(Log):
    """Show print statements in the log widget."""

    def on_mount(self) -> None:
        self.begin_capture_print()
        self.anchor()  # stay at the end, even while hidden, until a search or the user scrolls away
        self.auto_scroll = False

    def on_print(self, event: Print) -> None:
        self.write(event.text)


class LogPanel(Vertical):
    """The log and its toolbar, on the Log tab and again on Fetch."""

    HELP = """
    What redfetch has done since it started.

    Press Enter in the search box to find the newest match, and again for the one before it.
    """

    BINDINGS = [
        ("n", "search_next"),
        ("N", "search_prev"),
    ]

    def compose(self) -> ComposeResult:
        with HorizontalGroup(id="log_toolbar"):
            yield Label("LOG", id="log_heading")
            yield Input(
                placeholder="Search log… 🔍",
                id="log_search",
                compact=True,
                tooltip="Search the log below.",
            )
            yield Button(
                "<-",
                id="log_search_prev",
                compact=True,
                tooltip="Previous log match (N).",
            )
            yield Button(
                "->",
                id="log_search_next",
                compact=True,
                tooltip="Next log match (n).",
            )
            yield Button(
                "Copy 📋",
                id="copy_log",
                compact=True,
                tooltip="Copy the entire log to your clipboard.",
                action="app.copy_log",
            )
            yield Button(
                "Clear 🧹",
                id="clear_log",
                compact=True,
                tooltip="Clear all text from the log view.",
                action="app.clear_log",
            )
        yield PrintCapturingLog(id="fetch_log")

    _search_row = -1  # the log line the last search landed on, or -1 before the first

    def focus_search(self) -> None:
        self.query_one("#log_search", Input).focus()

    @on(Input.Changed, "#log_search")
    def _restart_search(self) -> None:
        self._search_row = -1

    def _step_search(self, delta: int) -> None:
        """Highlight the next match above (1) or below (-1) the last one, wrapping around."""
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
            row = next((r for r in reversed(rows) if r < last), rows[-1])
        else:
            row = next((r for r in rows if r > last), rows[0])
        self._search_row = row

        log.scroll_to(y=row, animate=False, immediate=True)
        line_start = Offset(0, row)
        line_end = Offset(len(log.lines[row]), row)
        self.screen.selections = {log: Selection(line_start, line_end)}

    @on(Button.Pressed, "#log_search_next")
    @on(Input.Submitted, "#log_search")
    def action_search_next(self) -> None:
        self._step_search(1)

    @on(Button.Pressed, "#log_search_prev")
    def action_search_prev(self) -> None:
        self._step_search(-1)
