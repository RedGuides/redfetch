"""App-driven modal screens."""
# standard
import asyncio
import os
from pathlib import Path

# third-party
from textual_fspicker import SelectDirectory
from textual_fspicker.parts import DirectoryNavigation

# textual framework
from textual import on
from textual.app import ComposeResult
from textual.containers import Center, Grid, VerticalGroup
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
        return await self.app.push_screen_wait(RunVVMQScreen(post_update.Decision.RESTART)) == "yes"

    async def ask_cold_start(self) -> post_update.ColdStartChoice:
        return await self.app.push_screen_wait(RunVVMQScreen(post_update.Decision.COLD_START))

    def auto_run_persisted(self, value: str) -> None:
        # config already written; the handler skips the no-op write and syncs the radio set
        self.app.handle_toggle_auto_run_vvmq(value)

    async def wait_for_eq_close(self) -> bool:
        return await self.app.push_screen_wait(CloseEQScreen())


class DialogScreen(ModalScreen[ScreenResultType]):
    """A modal with the look tui.tcss gives all our dialogs."""


class CloseEQScreen(DialogScreen[bool]):
    """Wait for the user to close EverQuest; dismisses True once it's gone, False on Cancel."""

    def compose(self) -> ComposeResult:
        yield Grid(
            Label(
                "Close EverQuest to finish restarting MacroQuest.\n"
                "This closes automatically once EverQuest has exited.",
                id="question",
            ),
            Center(Button("Cancel", variant="default", id="canceleq")),
            id="dialog",
        )

    def on_mount(self) -> None:
        self.set_interval(1.0, self._check_closed)

    async def _check_closed(self) -> None:
        # dismiss() closes whatever is on top, so only dismiss while this is.
        if not await asyncio.to_thread(processes.get_eqgame_process_pids):
            if self.is_current:
                self.dismiss(True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if self.is_current:
            self.dismiss(False)


class RunVVMQScreen(DialogScreen[post_update.ColdStartChoice]):
    """A modal screen to ask if the user wants to run (or restart) Very Vanilla MQ."""

    def __init__(self, decision=None):
        super().__init__()
        self._decision = decision

    def compose(self) -> ComposeResult:
        restart = self._decision is post_update.Decision.RESTART
        widgets = [
            Label("Restart Very Vanilla MQ?" if restart else "Run Very Vanilla MQ?", id="question"),
            Button("Yes", variant="primary", id="yesmq", action="screen.dismiss('yes')"),
            Button("No", variant="default", id="nomq", action="screen.dismiss('no')"),
        ]
        if not restart:
            # Always/Never persist AUTO_RUN_VVMQ, which governs cold starts only
            widgets.append(Center(
                Button("Always", variant="primary", id="alwaysmq", action="screen.dismiss('always')")))
            widgets.append(Center(
                Button("Never", variant="default", id="nevermq", action="screen.dismiss('never')")))
        yield Grid(*widgets, id="dialog", classes="two_row" if restart else "")


class MapsScreen(DialogScreen[str | None]):
    """Offer the map packs."""

    BINDINGS = [("escape", "dismiss", "No thanks")]

    def compose(self) -> ComposeResult:
        yield Grid(
            Label("Add maps to your EverQuest folder?", id="question"),
            *(
                Button(label, variant="primary", id=f"maps_{value}", action=f"screen.dismiss('{value}')")
                for label, value in config.MAPS_CHOICES
            ),
            Button("No thanks", variant="default", id="maps_none", action="screen.dismiss"),
            Center(Link("Watch a UI and it installs too.", url=utils.UI_CATEGORY_URL)),
            id="dialog",
            classes="maps",
        )


class SourceTypeScreen(DialogScreen[str | None]):
    """Ask which picker to open: "file" or "folder"."""

    BINDINGS = [("escape", "dismiss", "Cancel")]

    def compose(self) -> ComposeResult:
        yield Grid(
            Label(
                "Is your clean RoF2 copy a file (zip, iso)\n"
                "or a folder (DVD drive, folder)?",
                id="question",
            ),
            Button("File", variant="primary", id="source_file", action="screen.dismiss('file')"),
            Button("Folder", variant="primary", id="source_folder", action="screen.dismiss('folder')"),
            Center(Button("Cancel", variant="default", id="source_cancel", action="screen.dismiss")),
            id="dialog",
        )


class EQFolderScreen(DialogScreen[str | None]):
    """Pick an EverQuest folder."""

    BINDINGS = [("escape", "dismiss", "Cancel")]
    DECLINED = "declined"

    def __init__(self, question: str, candidates: list[detecteq.Candidate], *,
                 can_decline: bool = False) -> None:
        super().__init__()
        self._question = question
        self._candidates = candidates
        self._can_decline = can_decline

    def compose(self) -> ComposeResult:
        with VerticalGroup(classes="dialog_box"):
            yield Label(self._question, classes="dialog_title")
            yield OptionList(
                *(Option(Content.assemble(candidate.path, "\n", (f"  {candidate.source}", "dim")),
                         id=candidate.path)
                  for candidate in self._candidates),
                id="eq_folder_list",
            )
            with Center():
                if self._can_decline:
                    yield Button("None of these", id="eq_folder_none",
                                 action=f"screen.dismiss('{self.DECLINED}')")
                else:
                    yield Button("Cancel", id="eq_folder_cancel", action="screen.dismiss")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if self.is_current:  # a double-click sends two
            self.dismiss(event.option_id)


class FolderPicker(SelectDirectory):
    """Select also takes a typed path; fspicker only reads one on Enter."""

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


class UninstallScreen(DialogScreen[bool]):
    """A modal screen to confirm uninstallation."""

    def compose(self) -> ComposeResult:
        yield Grid(
            Label("I noticed you pressed the uninstall button.", id="uninstall_message"),
            Label("Was that on purpose?", id="confirm_uninstall"),
            Button("Yes, uninstall redfetch", variant="error", id="yes_uninstall",
                   action="screen.dismiss(True)"),
            Button("No, I often click things for no reason.", variant="default", id="no_uninstall",
                   action="screen.dismiss(False)"),
            id="uninstall_dialog",
        )
