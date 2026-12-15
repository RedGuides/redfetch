"""FolderPicker runs for real here: the fix depends on Textual's handler order."""
import asyncio

import pytest
from textual.app import App
from textual.widgets import Button, Input

from redfetch.tui_modals import FolderPicker


def _press_select(start, typed):
    """Type into the picker, press Select without Enter, and return what it picked."""
    picked = []

    async def drive():
        app = App()
        async with app.run_test() as pilot:
            app.push_screen(FolderPicker(location=start), callback=picked.append)
            await pilot.pause()
            app.screen.query_one(Input).value = typed
            app.screen.query_one("#select", Button).press()
            await pilot.pause()

    asyncio.run(drive())
    return picked


@pytest.mark.parametrize("absolute", [True, False])
def test_select_uses_the_typed_folder(tmp_path, absolute):
    wanted = tmp_path / "EQ"
    wanted.mkdir()
    assert _press_select(tmp_path, str(wanted) if absolute else "EQ") == [wanted.resolve()]


def test_select_keeps_the_picker_open_on_a_typo(tmp_path):
    assert _press_select(tmp_path, "no such folder") == []


def test_select_without_typing_picks_the_folder_shown(tmp_path):
    assert _press_select(tmp_path, "") == [tmp_path.resolve()]
