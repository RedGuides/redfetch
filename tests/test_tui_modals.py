"""The dialogs, on the real app. See test_tui_app.py."""

import pytest
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label

from redfetch import detecteq
from redfetch import tui_modals
from redfetch import tui_servers

from conftest import SIZE, _text, _until


def _delete_dialog():
    return tui_servers.ConfirmDeleteServerScreen("PEQ [TAKP]", known=False, is_active=False)


async def test_each_dialog_button_gives_its_answer(app):
    """The buttons name their answer in an action string, which nothing checks until
    it's pressed. Restart and uninstall had no Escape. The hint says what it answers, so it's
    never yes."""
    expected = [
        (tui_modals.RestartVVMQScreen, "#yesmq", True),
        (tui_modals.RestartVVMQScreen, "#nomq", False),
        (tui_modals.RestartVVMQScreen, "escape", False),
        (tui_modals.SourceTypeScreen, "#source_file", "file"),
        (tui_modals.SourceTypeScreen, "#source_folder", "folder"),
        (tui_modals.SourceTypeScreen, "#source_cancel", None),
        (tui_modals.SourceTypeScreen, "escape", None),
        (tui_modals.UninstallScreen, "#yes_uninstall", True),
        (tui_modals.UninstallScreen, "#no_uninstall", False),
        (tui_modals.UninstallScreen, "escape", False),
        (tui_modals.MapsScreen, "#maps_brewall", "brewall"),
        (tui_modals.MapsScreen, "#maps_good", "good"),
        (tui_modals.MapsScreen, "#maps_all", "all"),
        (tui_modals.MapsScreen, "#maps_none", None),
        (lambda: tui_servers.RenameServerScreen("takp"), "#rename_cancel", None),
        (_delete_dialog, "#delete_confirm", True),
        (_delete_dialog, "#delete_cancel", None),
    ]
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        for dialog, button, answer in expected:
            answers = []
            app.push_screen(dialog(), answers.append)
            await pilot.pause()
            if button == "escape":
                assert _text(app.screen, "#question_hint").startswith("Esc ")
                await pilot.press("escape")
            else:
                app.screen.query_one(button, Button).press()
            await _until(pilot, lambda: answers)
            assert answers == [answer], (dialog, button)
            assert not isinstance(app.screen, ModalScreen)


def _questions(monkeypatch):
    """Each question, as the app would ask it."""
    monkeypatch.setattr(tui_modals.processes, "get_eqgame_process_pids", lambda: [1])  # never closes
    folders = [
        detecteq.Candidate(
            r"C:\Users\Public\Daybreak Game Company\Installed Games\EverQuest", detecteq.INSTALLED, False
        ),
        detecteq.Candidate(r"D:\Games\EverQuest", detecteq.RUNNING, False),
    ]
    return [
        tui_modals.RestartVVMQScreen,
        tui_modals.CloseEQScreen,
        tui_modals.MapsScreen,
        tui_modals.SourceTypeScreen,
        tui_modals.UninstallScreen,
        lambda: tui_modals.EQFolderScreen("Is one of these your RoF2 EverQuest folder?", folders, can_decline=True),
        lambda: tui_servers.RenameServerScreen("takp"),
        lambda: tui_servers.ConfirmDeleteServerScreen("Project Lazarus", known=True, is_active=True),
        lambda: tui_servers.ConfirmDeleteServerScreen("PEQ [TAKP]", known=False, is_active=True),
    ]


@pytest.mark.parametrize(
    "size, panel",
    [
        ((40, 10), (0, 0, 40, 10)),
        ((64, 18), (0, 0, 64, 18)),
        ((120, 30), (28, 6, 64, 18)),
    ],
)
async def test_a_question_takes_a_small_window_whole(app, monkeypatch, size, panel):
    """And in a bigger one it's a panel that size in the middle, its hint along the bottom.
    There's nothing to scroll to, even at 40x10: the sentence wraps, and the buttons close up
    under it."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        for question in _questions(monkeypatch):
            app.push_screen(question())
            await pilot.pause()
            asked = app.screen.query_one("#question")
            hint = app.screen.query_one("#question_hint", Label)
            assert tuple(asked.region) == panel, app.screen
            assert app.screen.query_one("#question_body").max_scroll_y == 0, app.screen
            for button in app.screen.query(Button):
                assert app.screen.region.contains_region(button.region), button
            if size[1] < 18:  # its row goes to the question
                assert not hint.display
            else:
                assert hint.region.bottom == asked.region.bottom
            app.pop_screen()
            await pilot.pause()


async def test_waiting_for_everquest_to_close_has_no_escape(app, monkeypatch):
    """It isn't a question: it goes away when EverQuest does, or on Cancel."""
    running = [1]
    monkeypatch.setattr(tui_modals.processes, "get_eqgame_process_pids", lambda: running)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        answers = []
        app.push_screen(tui_modals.CloseEQScreen(), answers.append)
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, tui_modals.CloseEQScreen) and not answers
        running.clear()
        await _until(pilot, lambda: answers)
        assert answers == [True]


async def test_enter_and_the_button_both_confirm(app):
    """The box is left empty here, so confirming shows an error instead of closing."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.push_screen(tui_servers.RenameServerScreen("takp"))
        await pilot.pause()
        error = app.screen.query_one("#server_dialog_error", Label)
        app.screen.query_one("#rename_slug", Input).focus()
        await pilot.press("enter")
        await _until(pilot, lambda: str(error.render()))
        error.update("")
        app.screen.query_one("#rename_confirm", Button).press()
        await _until(pilot, lambda: str(error.render()))
