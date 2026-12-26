"""App-driven modal screens."""
# standard
import asyncio
import os
import time
from pathlib import Path

# third-party
from textual_fspicker import SelectDirectory
from textual_fspicker.parts import DirectoryNavigation

# textual framework
from textual import on
from textual.app import ComposeResult
from textual.await_complete import AwaitComplete
from textual.containers import Grid, HorizontalGroup, Vertical
from textual.content import Content
from textual.screen import ModalScreen, ScreenResultType
from textual.widgets import Button, Input, Label, Link, OptionList
from textual.widgets.option_list import Option

# local
from redfetch import config
from redfetch import detecteq
from redfetch import post_update
from redfetch import processes
from redfetch import utils


class _TuiPostUpdate:
    """TUI adapter for post_update.execute: modals + notify. Runs inside a worker."""

    def __init__(self, app) -> None:
        self.app = app

    def notify(self, message: str, *, error: bool = False) -> None:
        print(message)  # PrintCapturingLog echoes it in the terminal widget
        self.app.notify(message, severity="error" if error else "information", markup=False)

    async def confirm_restart(self) -> bool:
        return await self.app.push_screen_wait(RestartVVMQScreen())

    async def ask_cold_start(self) -> post_update.ColdStartChoice:
        return "no"  # Fetch handles cold starts via the checkbox.

    async def wait_for_eq_close(self) -> bool:
        return await self.app.push_screen_wait(CloseEQScreen())


class Answers(Grid):
    """Button grid for question dialogs."""


class QuestionScreen(ModalScreen[ScreenResultType]):
    """Dialog with a scrollable body and a fixed keyboard hint."""

    AUTO_FOCUS = "Answers Button"  # Skip links in the question text.
    HINT = ""
    DOUBLE_CLICK_GUARD_SECONDS = 0.5

    def compose(self) -> ComposeResult:
        with Vertical(id="question"):
            with Vertical(id="question_body"):
                yield from self.compose_question()
            yield Label(self.HINT, id="question_hint")

    def on_mount(self) -> None:
        self._dismiss_after = time.monotonic() + self.DOUBLE_CLICK_GUARD_SECONDS

    def dismiss(self, result: ScreenResultType | None = None) -> AwaitComplete:
        """Ignore the second click if a double-click opened the dialog."""
        if time.monotonic() < self._dismiss_after:
            return AwaitComplete.nothing()
        return super().dismiss(result)

    def compose_question(self) -> ComposeResult:
        """Override to supply the dialog body and buttons."""
        yield from ()


class CloseEQScreen(QuestionScreen[bool]):
    """Return True when EverQuest exits, False on Cancel."""

    def compose_question(self) -> ComposeResult:
        yield Label("Close EverQuest to finish restarting Very Vanilla MQ", id="question_title")
        yield Label("This window closes when EverQuest exits.", id="question_about")
        with Answers():
            yield Button("Cancel", id="canceleq")

    def on_mount(self) -> None:
        self.set_interval(1.0, self._check_closed)

    async def _check_closed(self) -> None:
        if not await asyncio.to_thread(processes.get_eqgame_process_pids):
            # Another screen may have opened during the process check.
            if self.is_current:
                self.dismiss(True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if self.is_current:
            self.dismiss(False)


class RestartVVMQScreen(QuestionScreen[bool]):
    """Ask whether to restart a running Very Vanilla MQ."""

    BINDINGS = [("escape", "dismiss(False)", "Not now")]
    HINT = "Esc Not now"

    def compose_question(self) -> ComposeResult:
        yield Label("Very Vanilla MQ was updated", id="question_title")
        yield Label("It's running. Restart it now?", id="question_about")
        with Answers(classes="-pair"):
            yield Button("Restart", variant="primary", id="yesmq", action="screen.dismiss(True)")
            yield Button("Not now", id="nomq", action="screen.dismiss(False)")


class MapsScreen(QuestionScreen[str | None]):
    """Offer the map packs."""

    BINDINGS = [("escape", "dismiss", "No thanks")]
    HINT = "Esc No thanks"

    def compose_question(self) -> ComposeResult:
        yield Label("Add maps to your EverQuest folder?", id="question_title")
        with HorizontalGroup(id="question_about"):
            yield Link("Watch a UI", url=utils.UI_CATEGORY_URL)
            yield Label(" and it installs too.")
        with Answers(classes="-trio"):
            for label, value in config.MAPS_CHOICES:
                yield Button(label, variant="primary", id=f"maps_{value}",
                             action=f"screen.dismiss('{value}')")
            yield Button("No thanks", id="maps_none", classes="-across", action="screen.dismiss")


class SourceTypeScreen(QuestionScreen[str | None]):
    """Ask which picker to open: "file" or "folder"."""

    BINDINGS = [("escape", "dismiss", "Cancel")]
    HINT = "Esc Cancel"

    def compose_question(self) -> ComposeResult:
        yield Label("Is your clean RoF2 copy a file or a folder?", id="question_title")
        yield Label("A file is a zip or an iso. A folder can be a DVD drive.", id="question_about")
        with Answers(classes="-pair"):
            yield Button("File", variant="primary", id="source_file", action="screen.dismiss('file')")
            yield Button("Folder", variant="primary", id="source_folder",
                         action="screen.dismiss('folder')")
            yield Button("Cancel", id="source_cancel", classes="-across", action="screen.dismiss")


class EQFolderScreen(QuestionScreen[str | None]):
    """Pick an EverQuest folder."""

    AUTO_FOCUS = "OptionList"
    BINDINGS = [("escape", "dismiss", "Cancel")]
    HINT = "Enter picks the highlighted folder"
    DECLINED = "declined"

    def __init__(self, question: str, candidates: list[detecteq.Candidate], *,
                 can_decline: bool = False) -> None:
        super().__init__()
        self._question = question
        self._candidates = candidates
        self._can_decline = can_decline

    def compose_question(self) -> ComposeResult:
        yield Label(self._question, id="question_title")
        yield OptionList(
            *(Option(Content.assemble(candidate.path, "\n", (f"  {candidate.source}", "dim")),
                     id=candidate.path)
              for candidate in self._candidates),
            compact=True,
        )
        with Answers():
            if self._can_decline:
                yield Button("None of these", id="eq_folder_none",
                             action=f"screen.dismiss('{self.DECLINED}')")
            else:
                yield Button("Cancel", id="eq_folder_cancel", action="screen.dismiss")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if self.is_current:  # a double-click sends two
            self.dismiss(event.option_id)


class FolderPicker(SelectDirectory):
    """A folder picker whose Select button also takes a typed path."""

    @on(Button.Pressed, "#select")
    def _select_typed_path(self, event: Button.Pressed) -> None:
        typed = self.query_one(Input).value.strip()
        if not typed:
            return  # fspicker's own handler picks the folder shown
        event.stop()
        event.prevent_default()
        shown = self.query_one(DirectoryNavigation).location
        folder = os.path.join(shown, os.path.expanduser(typed))
        if os.path.isdir(folder):
            self.dismiss(Path(folder).resolve())
        else:
            self.notify(self.ERROR_A_DIRECTORY_MUST_EXIST, severity="error")


class UninstallScreen(QuestionScreen[bool]):
    """Confirm uninstalling redfetch."""

    BINDINGS = [("escape", "dismiss(False)", "No")]
    HINT = "Esc No"

    def compose_question(self) -> ComposeResult:
        yield Label("I noticed you pressed the uninstall button.", id="question_title", classes="-error")
        yield Label("Was that on purpose?", id="question_about")
        with Answers():
            yield Button("Yes, uninstall redfetch", variant="error", id="yes_uninstall",
                         action="screen.dismiss(True)")
            yield Button("No, I often click things for no reason.", id="no_uninstall",
                         action="screen.dismiss(False)")
