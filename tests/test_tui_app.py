"""The whole app, mounted for real on temporary settings with the network stubbed.

test_tui_routing.py and test_tui_provision.py drive single methods with stand-ins, so
they can't see what Textual does between the pieces: workers ending, dialogs covering
the tabs, markup in toasts. Each test pins something only the running app shows.
How a screen looks is test_tui_snapshots.py's to say.

Fetch, Settings, Servers and the dialogs have files of their own (test_tui_fetch.py and
so on). The `app` fixture they all use is in conftest.py.
"""
import asyncio
import sys
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from rich.cells import cell_len
from textual.content import Content
from textual.events import Paste
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Checkbox, Footer, HelpPanel, Input, KeyPanel, Label, Link, Log, Markdown, OptionList,
    Select, Static, Tab, TabbedContent, TabPane, Tabs,
)

import preview
from redfetch import config
from redfetch import detecteq
from redfetch import listener
from redfetch import net
from redfetch import post_update
from redfetch import tui
from redfetch import tui_fetch
from redfetch import tui_modals
from redfetch import tui_widgets
from redfetch.sync_types import ExecutionResult, ExecutionResultItem, SyncOutcome
from redfetch.tui_settings import LAUNCH_HELP

from conftest import (
    BLOCKED, DOWNLOAD, SIZE, UPDATED, _card, _client_folder, _eq_folder, _hint, _plan_with, _press,
    _sync_returns, _tabs, _text, _until,
)

REAL_STARTUP_STATUS = tui.Redfetch.load_startup_status
REAL_MQ_STATUS = net.is_mq_down
REAL_API_HEADERS = tui.auth.get_api_headers


# --- workers ------------------------------------------------------------------


def _expired_login(monkeypatch):
    monkeypatch.setattr(tui.auth, "get_api_headers", AsyncMock(side_effect=RuntimeError("Your login expired.")))
    return "login expired"


def _port_in_use(monkeypatch):
    monkeypatch.setattr(
        listener, "run_server_async", AsyncMock(side_effect=OSError("port 7734 is already in use")))
    return "7734"


@pytest.mark.parametrize("failure", [_expired_login, _port_in_use])
async def test_an_interface_that_cant_start_is_a_toast(app, monkeypatch, failure):
    """@work closes the app on an uncaught error, so Ctrl+R used to take it down."""
    reason = failure(monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+r")
        await _until(pilot, lambda: not app.interface_running)
        assert app.is_running
        assert any(reason in toast for toast in app.toasts)


async def test_stopping_the_interface_says_it_stopped(app, monkeypatch):
    """run_server_async swallows the cancel, so its worker ends as a success. That used to
    toast "RedGuides Interface is now running." when it had just stopped."""
    serving = asyncio.Event()

    async def serve(*args):
        serving.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass

    monkeypatch.setattr(listener, "run_server_async", serve)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+r")
        await _until(pilot, serving.is_set)
        assert app.interface_running
        app.toasts.clear()

        await pilot.press("ctrl+r")  # the same key stops it
        await _until(pilot, lambda: not app.interface_running)
        assert app.toasts == ["RedGuides interface stopped."]


async def test_starting_the_interface_twice_keeps_the_first(app, monkeypatch):
    """A second start used to cancel the running server, whose cleanup then marked the
    interface as stopped while the new one served."""
    started = []

    async def serve(*args):
        started.append(args)
        await asyncio.Event().wait()

    monkeypatch.setattr(listener, "run_server_async", serve)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.action_start_interface()
        await _until(pilot, lambda: started)
        app.action_start_interface()
        await pilot.pause(0.1)
        assert len(started) == 1
        assert app.interface_running


async def _quit_during(app, start, busy, closed):
    """Quit while a job runs, and let its cleanup outlast the screens."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        start()
        await _until(pilot, busy.is_set)
        await pilot.press("ctrl+q")
    await asyncio.wait_for(closed.wait(), 5)
    await asyncio.sleep(0.05)


def _slow_to_stop(busy, closed, result=None):
    """A job that swallows its cancel and takes half a second to clean up."""
    async def job(*args, **kwargs):
        busy.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0.5)
        closed.set()
        return result
    return job


async def test_quitting_while_the_interface_closes_exits_cleanly(app, monkeypatch):
    """Marking the interface as stopped refreshes the footer, which raised "No screens on
    stack" when the server outlived the screens."""
    busy, closed = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(listener, "run_server_async", _slow_to_stop(busy, closed))
    await _quit_during(app, app.action_start_interface, busy, closed)
    assert app.return_code == 0


async def test_quitting_during_a_single_update_exits_cleanly(app, monkeypatch):
    """run_sync turns the cancel into an outcome, so the worker goes on to report it. It
    looked for its button after the screens were gone, and the app exited with a traceback."""
    busy, closed = asyncio.Event(), asyncio.Event()
    stopped = SyncOutcome(success=False, status="cancelled")
    monkeypatch.setattr(tui.Redfetch, "run_synchronization", _slow_to_stop(busy, closed, stopped))

    def start():
        app.query_one("#resource_id_input", Input).value = "123"
        app.handle_update_resource_id()

    await _quit_during(app, start, busy, closed)
    assert app.return_code == 0


async def test_quitting_during_a_server_setup_exits_cleanly(app, monkeypatch, tmp_path):
    """Marking the setup as over refreshes the footer too, and raised the same "No screens on
    stack" when the copy outlived the screens."""
    busy, closed = asyncio.Event(), asyncio.Event()
    made = SimpleNamespace(notices=[])
    monkeypatch.setattr(tui.provision, "provision", _slow_to_stop(busy, closed, made))
    payload = {"slug": "takp", "label": "", "source": str(tmp_path), "destination": str(tmp_path / "new"),
               "patcher_url": "", "patcher_exe": ""}
    await _quit_during(app, lambda: app.provision_server(payload), busy, closed)
    assert app.return_code == 0


async def test_a_finished_update_is_reported_under_a_dialog(app, monkeypatch):
    """The result used to be dropped: no toast, and the button kept advertising updates
    that were already in."""
    finish = _sync_returns(monkeypatch, UPDATED)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        # What the app loaded at launch; without it the big button starts disabled.
        assert app.eq_path and app.download_folder
        assert not app.query_one("#update_watched", Button).disabled

        app.update_count = 5
        app.handle_update_watched()
        app.push_screen(tui_modals.UninstallScreen())
        await _until(pilot, lambda: app.progress_total)
        assert (app.progress_total, app.progress_done) == (2, 1)
        assert _card(app)[:3] == ("Updating 2 of 2", "", "50%")
        finish.set()
        await _until(pilot, lambda: not app.is_updating)
        assert "All resources updated successfully." in app.toasts
        assert app.update_count == 0
        assert app.watched_flash == "success"
        assert _card(app) == ("Everything is up to date", "", "", tui_fetch.UPDATE_LABEL)
        # Green is the button that starts MacroQuest, so the sentence over it takes the colour.
        sentence = app.query_one("#fetch_sentence", Label)
        assert sentence.has_class("-success")
        app._clear_watched_flash()  # what the timer runs
        assert _card(app)[0] == "Everything is up to date" and not sentence.classes


async def test_a_finished_single_update_is_reported_under_a_dialog(app, monkeypatch):
    finish = _sync_returns(monkeypatch, UPDATED)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        box = app.query_one("#resource_id_input", Input)
        box.value = "123"
        app.handle_update_resource_id()
        app.push_screen(tui_modals.UninstallScreen())
        await pilot.pause()
        finish.set()
        await _until(pilot, lambda: not app.is_updating)
        assert "All resources updated successfully." in app.toasts
        assert box.value == ""


@pytest.mark.parametrize("status, flash, toast", [
    ("failed", "error", "Failed to update some resources."),
    ("busy", None, "Another update is already in progress; try again shortly."),
])
async def test_an_update_that_didnt_happen_keeps_its_badge(app, monkeypatch, status, flash, toast):
    _sync_returns(monkeypatch, SyncOutcome(success=False, status=status)).set()
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.update_count = 5
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        assert toast in app.toasts
        assert (app.update_count, app.watched_flash) == (5, flash)
        # Red is the button that updates, so the sentence takes it, and keeps it until the next update.
        assert app.query_one("#fetch_sentence").has_class("-error") is (flash == "error")
        if flash == "error":
            assert _card(app)[0] == "Some resources failed to update"
        app._clear_watched_flash()  # a timer left over from an update that worked
        assert app.watched_flash == flash

        # The red button is about this client's update, not the next one's.
        await pilot.press("ctrl+s")
        assert (app.update_count, app.watched_flash) == (None, None)


@pytest.mark.parametrize("start", ["handle_update_watched", "handle_update_resource_id"])
async def test_the_stop_button_stops_either_update(app, monkeypatch, start):
    """It offers "Stop Update" during both, but only ever stopped the watched one."""
    async def run(self, resource_ids=None):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return SyncOutcome(success=False, status="cancelled")

    monkeypatch.setattr(tui.Redfetch, "run_synchronization", run)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one("#resource_id_input", Input).value = "123"
        getattr(app, start)()
        await pilot.pause(0.1)
        app.toasts.clear()
        assert "Stop" in app.query_one("#update_watched", Button).label.plain
        await pilot.click("#update_watched")
        await _until(pilot, lambda: not app.is_updating)
        assert app.toasts == ["Update canceled."]
        assert app.watched_flash is None


async def test_the_interface_takes_over_the_update_buttons(app):
    """While it runs, updates start from redguides.com, and the Ctrl+R tooltip says the other
    buttons are disabled. One that was already running can still be stopped."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        big = app.query_one("#update_watched", Button)
        box = app.query_one("#resource_id_input", Input)
        await pilot.pause()
        assert not (big.disabled or box.disabled)

        app.interface_running = True
        assert big.disabled and box.disabled
        assert "redguides.com" in big.tooltip
        assert _card(app)[0] == "The RedGuides interface is running"
        commands = {c.title for c in app.get_system_commands(app.screen)}
        assert "Stop RedGuides interface" in commands
        assert commands.isdisjoint({"Update", "Update one resource", "Check for updates",
                                    "Start RedGuides interface", "Switch to Live", "Detect EverQuest folder"})
        assert not [hit async for hit in tui.RedfetchCommands(app.screen).search("1974")]

        app.is_updating = True
        assert "Stop" in big.label.plain and not big.disabled
        app.is_updating = False

        app.interface_running = False
        assert not (big.disabled or box.disabled)


async def test_patch_day_stops_the_button_but_not_the_palette(app, monkeypatch):
    """The button protects people who don't know better. The palette warns, as the CLI does."""
    _sync_returns(monkeypatch, UPDATED).set()
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.mq_down = True
        await pilot.pause()
        assert app.query_one("#update_watched", Button).disabled
        app.handle_update_watched()  # what the palette runs
        await _until(pilot, lambda: not app.is_updating)
        assert any("down for a patch" in toast for toast in app.toasts)
        assert "All resources updated successfully." in app.toasts


async def test_patch_day_still_shows_an_update_and_its_stop(app, monkeypatch):
    """One started from the palette, or the box for one resource, ran behind "down for the
    patch" with no progress and nothing to stop it with."""
    finish = _sync_returns(monkeypatch, UPDATED)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.mq_down = True
        app.handle_update_watched()
        await _until(pilot, lambda: app.progress_total)
        assert _card(app) == ("Updating 2 of 2", "", "50%", "Stop 🛑")
        assert not app.query_one("#update_watched", Button).disabled
        finish.set()
        await _until(pilot, lambda: not app.is_updating)
        assert _card(app)[0].endswith("is down for the patch 💔")


def _offer(monkeypatch, decision):
    """Finish the update with this post-update decision pending; returns what got executed."""
    _sync_returns(monkeypatch, UPDATED).set()
    pending = post_update.PendingOffer(decision, set(), "D:/MQ")
    executed = []

    async def execute(offer, surface):
        assert offer is pending
        executed.append(await surface.confirm_restart() if decision is post_update.Decision.RESTART else offer)

    monkeypatch.setattr(tui.post_update, "prepare", AsyncMock(return_value=pending))
    monkeypatch.setattr(tui.post_update, "execute", execute)
    return executed


async def test_the_restart_question_holds_the_update_until_its_answered(app, monkeypatch):
    """Switching clients mid-prompt would restart the wrong client's MacroQuest."""
    answers = _offer(monkeypatch, post_update.Decision.RESTART)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.handle_update_watched()
        await _until(pilot, lambda: isinstance(app.screen, tui_modals.RestartVVMQScreen))
        await pilot.pause()  # laid out, so the click lands
        assert app.is_updating
        assert _card(app) == ("Finishing update… 🏁", "", "", "Stop")
        assert app.query_one("#update_watched", Button).disabled
        await pilot.click("#yesmq")
        await _until(pilot, lambda: not app.is_updating)
        assert answers == [True]
        assert not app._offer_active  # or the next update can't be stopped


@pytest.mark.parametrize("stored, ticked", [(None, False), ("never", False), ("always", True)])
async def test_the_checkbox_answers_for_the_popup(app, monkeypatch, stored, ticked):
    """Starting MacroQuest after an update used to be a popup. "Ask" has nobody to ask
    now, so it reads as unticked: nothing starts, and nothing is said."""
    if stored:
        config.update_setting(["AUTO_RUN_VVMQ"], stored, env="EMU")
    started = _offer(monkeypatch, post_update.Decision.COLD_START)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert app.query_one("#auto_run_vvmq", Checkbox).value is ticked
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        await pilot.pause()
        assert bool(started) is ticked
        assert not isinstance(app.screen, ModalScreen)
        assert app.toasts == ["Updating watched resources…", "All resources updated successfully."]


async def test_the_checkbox_saves_only_when_its_touched(app):
    """Unticked is how "ask" looks, so showing it mustn't turn "ask" into "never"."""
    def stored():
        return config.settings.from_env("EMU").get("AUTO_RUN_VVMQ")

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        box = app.query_one("#auto_run_vvmq", Checkbox)
        before = stored()
        assert config.normalize_tristate(before) == "ask" and not box.value
        for _ in range(3):  # round the clients and back
            await pilot.press("ctrl+s")
        assert stored() == before
        app.toasts.clear()

        await pilot.click("#auto_run_vvmq")
        await pilot.pause()
        assert (stored(), app.toasts) == ("always", ["Very Vanilla MQ will start after updates."])
        await pilot.click("#auto_run_vvmq")
        await pilot.pause()
        assert (stored(), app.toasts[1:]) == ("never", ["Very Vanilla MQ won't start after updates."])


async def test_ding_survives_a_failed_username_lookup(app, monkeypatch):
    """The level check was guarded, but not the lookup that follows reaching level 2."""
    monkeypatch.setattr(tui.api, "get_sync_info", AsyncMock(return_value=SimpleNamespace(is_level_2=True)))
    monkeypatch.setattr(tui.auth, "get_username", AsyncMock(side_effect=RuntimeError("Username not found.")))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _ding(app, pilot)
        await _until(pilot, lambda: "Username not found." in app.toasts)
        assert app.is_running


async def _ding(app, pilot):
    """Press Ding, which is only there for level 1."""
    button = app.query_one("#btn_ding", Button)
    assert not button.display
    app.is_level_2 = False
    await pilot.pause()
    button.press()


async def test_the_name_line_says_when_the_lookup_failed(app, monkeypatch):
    """It said "Loading..." for as long as redfetch was open."""
    monkeypatch.setattr(tui.Redfetch, "load_startup_status", REAL_STARTUP_STATUS)
    monkeypatch.setattr(tui.auth, "get_username", AsyncMock(side_effect=RuntimeError("Username not found.")))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        label = app.query_one("#account_label", Label)
        await _until(pilot, lambda: "Couldn't verify" in str(label.render()))


# --- level 1 ------------------------------------------------------------------

UI_PAGE = f"{net.BASE_URL}/resources/categories/user-interfaces.29/"


def _maps_on():
    specials = config.settings.from_env("EMU").SPECIAL_RESOURCES
    return [name for name, resource_id in config.MAPS_MAP.items() if specials[resource_id].get("opt_in")]


def _startup_finds(monkeypatch, *, level_2, gate=None):
    """Run the real startup check, as an account of this level with one download waiting
    per map pack that's on. Returns the checks made. With a gate, each check waits for it."""
    checks = []

    async def prepare(db_path, headers):
        checks.append(db_path)
        if gate:
            await gate.wait()
        return SimpleNamespace(
            sync_info=SimpleNamespace(is_level_2=level_2),
            execution_plan=_plan_with(*(DOWNLOAD for _ in _maps_on())),
        )

    monkeypatch.setattr(tui.Redfetch, "load_startup_status", REAL_STARTUP_STATUS)
    monkeypatch.setattr(tui.auth, "get_username", AsyncMock(return_value="Bob"))
    monkeypatch.setattr(tui.sync, "prepare_sync", prepare)
    return checks


async def _maps_offer(app, pilot):
    await _until(pilot, lambda: isinstance(app.screen, tui_modals.MapsScreen))
    await pilot.pause()  # laid out, so a click lands


async def _no_dialog_after_startup(app, pilot):
    await _until(pilot, lambda: app.username)
    await pilot.pause()
    assert not isinstance(app.screen, ModalScreen)


async def test_level_1_is_told_what_it_gets(app):
    """It used to say "some resources won't be downloaded" without naming the one that
    matters, and then "Level 1 😞" where the greeting goes. Level 1 gets a quieter greeting and
    a sleepy face, which says the level when hovered, as level 2's heart does. What level 2
    adds is beside Ding, under the button, in place of a checkbox that has no MacroQuest to
    start."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        assert _text(app, "#account_label") == "Who's this?"  # until the name is in
        app.is_level_2 = False
        app.username = "Bob"
        await pilot.pause()
        line = app.query_one("#account_label", Label)
        mark = app.query_one("#account_level", Label)
        pitch, ding = app.query_one("#level_pitch", Label), app.query_one("#btn_ding", Button)
        checkbox = app.query_one("#auto_run_vvmq")
        assert (_text(app, "#account_label"), _text(app, "#account_level")) == ("Hi Bob.", "😪")
        assert line.tooltip == mark.tooltip == "Level 1"  # anywhere on the greeting
        assert mark.region.x == line.region.right  # no gap for the mouse to fall in
        assert _text(app, "#level_pitch") == "🍦 Very Vanilla MQ comes with level 2"
        assert pitch.content_size.width >= pitch.render().cell_length  # not cut off
        assert ding.region.y == pitch.region.y > app.query_one("#update_watched").region.y
        assert not checkbox.display

        # Whoever has MacroQuest.exe can start it, so the checkbox is theirs to keep.
        mq_folder = Path(tui.utils.get_vvmq_path())
        mq_folder.mkdir(parents=True)
        (mq_folder / "MacroQuest.exe").write_bytes(b"MZ")
        app.update_count = 1
        await pilot.pause()
        assert checkbox.display and not pitch.display
        assert ding.region.y == checkbox.region.y and ding.region.x >= checkbox.region.right
        assert checkbox.content_size.width >= checkbox.render().cell_length

        app.is_level_2 = True
        await pilot.pause()
        assert _text(app, "#account_label") == "Hail, Bob!"  # Settings is where the level is spelled out
        assert _text(app, "#account_level") == "💛"
        assert line.tooltip == mark.tooltip == "Level 2, thank you!"
        assert mark.region.x == line.region.right
        assert not ding.display

        app.username = "B" * 50  # the longest a name can be
        await pilot.pause()
        assert app.query_one("FetchCard").region.contains_region(mark.region)


async def test_level_1_is_offered_maps(app, monkeypatch):
    """Maps are something a level 1 member can install on day one, and they're off by
    default. Picking some recounts, so the big button shows there's now something to fetch."""
    checks = _startup_finds(monkeypatch, level_2=False)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _maps_offer(app, pilot)
        assert (len(checks), app.update_count) == (1, 0)
        await pilot.click("#maps_all")
        await _until(pilot, lambda: app.update_count == 2)
        assert app.query_one("#eq_maps", Select).value == "all"  # the Settings tab follows
        await pilot.pause()
        assert not isinstance(app.screen, ModalScreen)  # the recount doesn't ask again


async def test_closing_the_maps_offer_is_a_no_thanks(app, monkeypatch):
    """It's a one-time question, so Escape is an answer."""
    checks = _startup_finds(monkeypatch, level_2=False)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _maps_offer(app, pilot)
        await pilot.press("escape")
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        assert len(checks) == 1  # nothing changed, so nothing to recount

        app.load_startup_status()  # as the next start would
        await _until(pilot, lambda: len(checks) == 2)
        await pilot.pause()
        assert not isinstance(app.screen, ModalScreen)


def _preview(monkeypatch, **kwargs):
    """The app as `hatch run dev:preview` runs it. The preview used to stand in for the
    app's own startup check and update, so it went stale with every change to them. Now it
    fakes only the network, and these tests break when the network calls it fakes change."""
    monkeypatch.setattr(tui.Redfetch, "load_startup_status", REAL_STARTUP_STATUS)
    for (module, name), fake in preview.fakes(step=0, **kwargs).items():
        monkeypatch.setattr(module, name, fake)


async def test_the_preview_counts_and_updates(app, monkeypatch):
    _preview(monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _until(pilot, lambda: app.update_count == len(preview.WAITING))
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        assert app.progress_done == len(preview.WAITING) + preview.NAVMESHES
        assert (app.watched_flash, app.update_count) == ("success", 0)


async def test_the_level_1_preview_dings(app, monkeypatch):
    """Reaching level 2 recounts, so what Ding just unlocked is on the big button."""
    _preview(monkeypatch, level_2=False)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _until(pilot, lambda: app.update_count == len(preview.WAITING) - 1)
        assert app.query_one("#btn_ding", Button).display
        app.action_ding_check()
        await _until(pilot, lambda: app.is_level_2 and app.update_count == len(preview.WAITING))


async def test_the_folder_question_comes_before_maps(app, monkeypatch, unsure_folders):
    """A new level 1 member sees: folder, then maps, then an update that installs something.
    The level arrives while the folder question is still up, and maps need a folder."""
    _startup_finds(monkeypatch, level_2=False)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _folder_list(app, pilot)
        await _until(pilot, lambda: app.username)
        await pilot.pause()
        assert isinstance(app.screen, tui_modals.EQFolderScreen)
        await pilot.press("enter")
        await _maps_offer(app, pilot)
        assert app.eq_path == unsure_folders[0]


async def test_the_maps_offer_waits_for_an_update(app, monkeypatch):
    """The big button is the first thing on screen, and it works before the startup check
    lands. A dialog over a running update would be answered too late for that update, so
    the offer is made when the update is done. If it waited for the next start instead,
    someone who always opens redfetch and presses Update would never be asked."""
    finish = _sync_returns(monkeypatch, UPDATED)
    gate = asyncio.Event()
    _startup_finds(monkeypatch, level_2=False, gate=gate)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.handle_update_watched()
        gate.set()
        await _no_dialog_after_startup(app, pilot)
        finish.set()
        await _maps_offer(app, pilot)


async def test_a_count_for_the_client_you_left_is_dropped(app, monkeypatch):
    """Switching client while "Checking for updates…" showed gave the new one the old one's
    count: "2 updates ready for Live"."""
    tui.utils.set_eq_maps("all")  # two to fetch on RoF2
    gate = asyncio.Event()
    checks = _startup_finds(monkeypatch, level_2=True, gate=gate)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _until(pilot, lambda: checks)
        await pilot.press("ctrl+s")
        assert app.current_env == "LIVE"
        gate.set()
        await _until(pilot, lambda: app.username and not app.counting)
        assert (app.is_level_2, app.update_count) == (True, None)  # the account is the same on both
        assert _card(app)[0] == "Ready to update"


@pytest.mark.parametrize("size", [(64, 18), (40, 10)])
async def test_the_maps_offer_fits_a_small_window(app, size):
    """The link to the UI page, the three packs and No thanks, each with its label whole."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.push_screen(tui_modals.MapsScreen())
        await pilot.pause()
        link = app.screen.query_one(Link)
        buttons = list(app.screen.query(Button))
        assert link.url == UI_PAGE and len(buttons) == 4
        assert all(button.content_size.width >= cell_len(button.label.plain) for button in buttons)
        assert all(app.screen.region.contains_region(widget.region) for widget in (link, *buttons))
        assert app.screen.focused is buttons[0]  # not the link, which comes first


async def test_an_update_of_nothing_says_what_to_do(app, monkeypatch):
    outcome = SyncOutcome(success=True, execution_plan=_plan_with(BLOCKED))
    _sync_returns(monkeypatch, outcome).set()
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        assert tui.sync.NOTHING_TO_UPDATE in app.toasts


@pytest.mark.parametrize("plan, toast", [
    (_plan_with(DOWNLOAD, BLOCKED), "Updated. Very Vanilla MQ needs level 2."),
    (_plan_with(BLOCKED), "Very Vanilla MQ needs level 2."),
])
async def test_an_update_that_left_very_vanilla_behind_says_so(app, monkeypatch, plan, toast):
    """A lapsed level 2 was told "All resources updated successfully." while their MacroQuest
    went on saying it was out of date."""
    outcome = SyncOutcome(success=True, execution_plan=plan, vvmq_needs_level_2=True)
    _sync_returns(monkeypatch, outcome).set()
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        assert app.toasts[-1] == toast


# --- command palette ----------------------------------------------------------


async def _choose_command(app, pilot, query, title):
    await pilot.press("ctrl+p")
    results = app.screen.query_one(OptionList)
    app.screen.query_one(Input).post_message(Paste(query))
    await _until(pilot, lambda: results.highlighted_option
                 and str(results.highlighted_option.prompt).splitlines()[0] == title)
    await pilot.press("enter")


@pytest.mark.parametrize("query, resource_id", [
    ("1974", "1974"),
    (" https://www.redguides.com/community/resources/redfetch.3177/ ", "3177"),
])
async def test_the_palette_updates_one_resource_without_the_fetch_box(app, monkeypatch, query, resource_id):
    sync = AsyncMock(return_value=UPDATED)
    monkeypatch.setattr(app, "run_synchronization", sync)
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        assert not app.query_one("#fetch_single").display
        box = app.query_one("#resource_id_input", Input)
        box.value = "unfinished"
        app.update_count = 5
        app.action_show_tab("settings")
        await _choose_command(app, pilot, query, f"Update resource {resource_id}")
        await _until(pilot, lambda: not app.is_updating and app.update_count is None)
        sync.assert_awaited_once_with([resource_id])
        assert box.value == "unfinished"


async def test_palette_shortcuts_match_the_cli_and_only_offer_whats_installed(app, monkeypatch):
    monkeypatch.setattr(tui, "sys", SimpleNamespace(platform="win32"))
    folder = tui.utils.get_vvmq_path()
    assert folder
    mq = Path(folder)
    (mq / "config").mkdir(parents=True)
    (mq / "MacroQuest.exe").touch()
    (mq / "config" / "MacroQuest.ini").touch()
    (Path(app.eq_path) / "LaunchPad.exe").touch()  # Not for RoF2.
    actions = []
    monkeypatch.setattr(app, "run_target", lambda target: actions.append(("run", target.key)))
    monkeypatch.setattr(app, "open_target", lambda target: actions.append(("open", target.key)))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        commands = tui.RedfetchCommands(app.screen)
        assert {hit.text async for hit in commands.search("mq")} == {
            "Run Very Vanilla MQ", "Open Very Vanilla MQ folder", "Open MacroQuest.ini",
        }
        assert {hit.text async for hit in commands.search("run")} == {"Run Very Vanilla MQ", "Run EQGame"}
        assert not actions
        await _choose_command(app, pilot, "run macroquest", "Run Very Vanilla MQ")
        await _choose_command(app, pilot, "open config", "Open settings.local.toml")
        assert actions == [("run", "vvmq"), ("open", "config")]


async def test_palette_switches_directly_to_a_client_or_configured_server(app):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _choose_command(app, pilot, "takp", "Switch to PEQ [TAKP]")
        assert app.active_server == "takp"
        await _choose_command(app, pilot, "any rof2", "Switch to Any RoF2 server")
        assert app.active_server is None
        await _choose_command(app, pilot, "test", "Switch to Test")
        assert app.current_env == "TEST"
        assert not [hit async for hit in tui.RedfetchCommands(app.screen).search("takp")]


async def test_palette_number_finds_the_resource_then_a_server(app, monkeypatch):
    """A number used to offer only the resource, so "9" never found E9 Profusion."""
    monkeypatch.setattr(tui_widgets, "configured_servers", lambda env: [("e9", "E9 Profusion")])
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        scores = {hit.text: hit.score async for hit in tui.RedfetchCommands(app.screen).search("9")}
        assert set(scores) == {"Update resource 9", "Switch to E9 Profusion"}
        assert scores["Update resource 9"] > scores["Switch to E9 Profusion"]


async def test_palette_recounts_without_downloading(app, monkeypatch):
    sync = AsyncMock()
    monkeypatch.setattr(app, "run_synchronization", sync)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        gate = asyncio.Event()
        checks = _startup_finds(monkeypatch, level_2=True, gate=gate)
        tui.utils.set_eq_maps("all")
        app.update_count = 0
        await _choose_command(app, pilot, "check", "Check for updates")
        await _until(pilot, lambda: checks)
        assert app.update_count is None
        assert "Check for updates" not in {c.title for c in app.get_system_commands(app.screen)}
        gate.set()
        await _until(pilot, lambda: not app.counting)
        assert app.update_count == 2

        _preview(monkeypatch, level_2=None)  # Offline: don't leave the old count on the card.
        await _choose_command(app, pilot, "check", "Check for updates")
        await _until(pilot, lambda: "Couldn't check for updates right now." in app.toasts)
        assert app.update_count is None
        sync.assert_not_awaited()


async def test_offline_startup_allows_retry(app, monkeypatch, no_connection, login_to_renew):
    _preview(monkeypatch)
    monkeypatch.setattr(net, "is_mq_down", REAL_MQ_STATUS)
    monkeypatch.setattr(tui.auth, "get_api_headers", REAL_API_HEADERS)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.trouble and app.mq_down is False and not app.counting)
        await pilot.pause()
        assert _card(app) == ("Can't reach RedGuides", "Check your connection.", "", "Try again 🔄")
        assert _text(app, "#account_label").endswith("couldn't verify your level")

        _preview(monkeypatch)  # the connection is back
        await _press(pilot, app, "#update_watched")
        await _until(pilot, lambda: app.update_count)
        assert not app.trouble
        assert _card(app)[0] == f"{len(preview.WAITING)} updates ready for RoF2"


async def test_recheck_keeps_update_disabled_until_mq_status_answers(app, monkeypatch):
    _preview(monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.update_count)
        patch_day = asyncio.Event()
        monkeypatch.setattr(net, "is_mq_down", patch_day.wait)  # Returns True once set.
        app.load_startup_status(refresh=True)
        await _until(pilot, lambda: app.update_count)
        await pilot.pause()
        assert _card(app)[0::3] == ("Checking MQ status… 📞", tui_fetch.UPDATE_LABEL_OFF)
        assert app.query_one("#update_watched", Button).disabled
        patch_day.set()
        await _until(pilot, lambda: app.mq_down)


async def test_token_refresh_503_at_startup_offers_retry(app, monkeypatch, login_to_renew, redguides_failing):
    _preview(monkeypatch)
    monkeypatch.setattr(tui.auth, "get_api_headers", REAL_API_HEADERS)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.trouble and app.mq_down is False and not app.counting)
        await pilot.pause()
        assert app.is_running
        assert _text(app, "#account_label").endswith("couldn't verify your level")
        assert _card(app) == (
            "RedGuides is having trouble", "Try again in a few minutes.", "", "Try again 🔄")


async def test_mq_status_failure_does_not_hide_available_updates(app, monkeypatch):
    _preview(monkeypatch)
    monkeypatch.setattr(net, "is_mq_down", AsyncMock(side_effect=httpx.ConnectError("timed out")))
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.mq_down is False and app.update_count)
        await pilot.pause()
        sentence, _, _, label = _card(app)
        assert (sentence, label) == (f"{len(preview.WAITING)} updates ready for RoF2", tui_fetch.UPDATE_LABEL)


LOST = SyncOutcome(
    success=False, status="no_connection", execution_plan=_plan_with(DOWNLOAD, DOWNLOAD),
    execution_result=ExecutionResult(items={
        "/1/": ExecutionResultItem(target_key="/1/", resource_id="1", outcome="downloaded", reason="outdated"),
        "/2/": ExecutionResultItem(target_key="/2/", resource_id="2", outcome="error", reason="outdated"),
    }),
)


@pytest.mark.parametrize("outcome, toast, sentence", [
    (LOST, "Lost connection to RedGuides. 1 of 2 updated.", "Can't reach RedGuides"),
    (SyncOutcome(success=False, status="no_connection"),
     "Can't reach RedGuides. Check your connection.", "Can't reach RedGuides"),
    (SyncOutcome(success=False, status="server_error"),
     "RedGuides is having trouble. Try again in a few minutes.", "RedGuides is having trouble"),
])
async def test_update_without_an_answer_offers_retry(app, monkeypatch, outcome, toast, sentence):
    _sync_returns(monkeypatch, outcome).set()
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.update_count = 5
        box = app.query_one("#resource_id_input", Input)
        box.value = "123"
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        assert toast in app.toasts
        assert (app.update_count, app.watched_flash) == (None, None)
        assert _card(app)[0::3] == (sentence, "Try again 🔄")

        app.handle_update_resource_id()
        await _until(pilot, lambda: not app.is_updating)
        assert box.value == "123"  # kept for the next try


@pytest.mark.parametrize("error, status", [
    (httpx.ConnectError("[Errno 11002] getaddrinfo failed"), "no_connection"),
    (httpx.HTTPStatusError("", request=None, response=httpx.Response(503)), "server_error"),
    (ValueError("anything else"), "failed"),
])
async def test_update_errors_become_outcomes(app, monkeypatch, error, status):
    monkeypatch.setattr(tui.sync, "run_sync", AsyncMock(side_effect=error))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert (await app.run_synchronization()).status == status


async def test_palette_can_cancel_an_update_but_not_start_a_second_one(app, monkeypatch):
    _sync_returns(monkeypatch, UPDATED)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        commands = tui.RedfetchCommands(app.screen)
        assert not [hit async for hit in commands.search("https://www.redguides.com/threads/test.123/")]
        assert [hit.text async for hit in commands.search("123")] == ["Update resource 123"]
        app.handle_update_watched()
        await _until(pilot, lambda: app.progress_total)
        assert not [hit async for hit in commands.search("123")]
        assert not [hit async for hit in commands.search("open")]
        await _choose_command(app, pilot, "cancel", "Cancel update")
        await _until(pilot, lambda: not app.is_updating)
        assert "Update canceled." in app.toasts
        assert "Cancel update" not in {c.title for c in app.get_system_commands(app.screen)}
        app.cancel_update()  # A result still listed when the update ended.
        assert "No update can be canceled right now." in app.toasts


# --- themes, toasts and labels ------------------------------------------------


def _shown_toasts(app):
    return [str(toast.render()) for toast in app.screen.query("Toast")]


async def test_toasts_keep_brackets(app):
    """Toasts parse markup by default, which reads "[TAKP]" as a style tag and drops it. A
    "[/]" is worse: it closes a tag that isn't open, and the error took the app down."""
    async with app.run_test(size=SIZE, notifications=True) as pilot:
        await pilot.pause()
        tab = app.query_one("#log_panel", tui.LogPanel)
        for term in ("[TAKP]", "[/]"):
            tab.query_one(Input).value = term
            tab.action_search_next()
            await _until(pilot, lambda: f"'{term}' not found in log." in _shown_toasts(app))


async def test_a_username_keeps_its_brackets(app):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.username = "Bob [TAKP]"
        for level_2 in (None, False, True):
            app.is_level_2 = level_2
            await pilot.pause()
            assert "Bob [TAKP]" in _text(app, "#account_label"), level_2
            assert _text(app, "#settings_username") == "Bob [TAKP]"


# --- the tabs -----------------------------------------------------------------


async def test_switching_clients_loads_the_new_one(app, tmp_path):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.switch_active_server("takp")
        app.download_folder = "left over"
        await pilot.press("ctrl+s")
        assert app.current_env == "LIVE"
        assert (app.eq_path, app.download_folder) == ("", str(tmp_path))
        assert app.active_server is None
        assert app.query_one(TabbedContent).get_tab("servers").display is False


async def test_a_server_switch_reaches_every_tab(app):
    """Both servers share a folder, so the active server is the only thing that changes."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.update_count = 5
        app.switch_active_server("takp")
        assert app.update_count is None  # it counted for the other server
        await pilot.pause()
        assert app.query_one("#server_select").value == "takp"
        assert (_text(app, "#server_title"), _text(app, "#server_chip")) == ("PEQ [TAKP]", " ● Playing here ")
        assert app.query_one("#server_settings").border_title == "PEQ [TAKP]"


async def test_a_refused_server_pick_goes_back(app, monkeypatch):
    """Nothing the tabs watch changes when a switch is refused, so the dropdown needs
    telling that it's still on the old server. The reason can quote a server's name."""
    reason = "PEQ [TAKP] isn't set up."

    def refuse(slug):
        raise tui.servers.ServerSwitchError(reason)

    monkeypatch.setattr(tui.servers, "switch_server", refuse)
    async with app.run_test(size=SIZE, notifications=True) as pilot:
        await pilot.pause()
        dropdown = app.query_one("#server_select")
        dropdown.value = "takp"
        await _until(pilot, lambda: reason in _shown_toasts(app))
        await _until(pilot, lambda: dropdown.value == tui.BARE_SETUP_ID)


def _client(app, env):
    """The header's button for a client."""
    return next(button for button in app.query("ClientSwitch Button") if button.name == env)


@pytest.mark.parametrize("size", [SIZE, (64, 18)])
async def test_the_header_takes_a_pick(app, size):
    """A server by keyboard, from a list that opens over the tabs and stays inside the window,
    and a client by a click on its button."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        servers = app.query_one("#server_select", Select)
        servers.focus()
        await pilot.press("enter")
        options = servers.query_one("SelectOverlay")
        await _until(pilot, lambda: options.region)
        assert app.screen.region.contains_region(options.region)
        await pilot.press("down", "enter")
        await _until(pilot, lambda: app.active_server == "takp")
        await pilot.pause()
        await pilot.click(_client(app, "LIVE"))
        await _until(pilot, lambda: app.current_env == "LIVE")
        assert _client(app, "LIVE").has_class("-on") and not _client(app, "EMU").has_class("-on")
        assert not app.query_one(tui.ClientHeader).has_class("-tall")  # which a click on a header does
        # Leaving RoF2 rebuilds Settings, which has to finish. Live has no row for a RoF2 copy.
        tab = app.query_one(tui.SettingsTab)
        await _until(pilot, lambda: [row.display for row in tab.query("#clean_source_row")] == [False])


async def test_the_tab_bar_has_the_focus_at_launch(app):
    """The header's buttons and dropdown sit above the tabs but come after them, so Tab reaches
    the content first."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert isinstance(app.focused, Tabs)
        await pilot.press("tab")
        assert app.focused.id == "fetch_scroll"


async def test_every_button_action_exists(app):
    """A button whose action is misspelled does nothing when pressed, and says nothing."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        buttons = [button for button in app.query(Button) if button.action]
        assert buttons
        for button in buttons:
            target, name, _ = app._parse_action(button.action, button.parent)
            assert hasattr(target, f"action_{name}"), button.id


# --- finding the EverQuest folder ----------------------------------------------


@pytest.fixture
def unsure_folders(app, tmp_path, registry):
    """RoF2 has no folder, and the two on this PC have no readable host. One has brackets."""
    config.update_setting(["EQPATH"], None, env="EMU")
    app.load_env_state()
    folders = [_client_folder(tmp_path, name) for name in ("one [TAKP]", "two")]
    registry.ran(*folders)
    return [str(folder) for folder in folders]


async def _folder_list(app, pilot):
    await _until(pilot, lambda: isinstance(app.screen, tui_modals.EQFolderScreen))
    await pilot.pause()
    return app.screen.query_one(OptionList)


async def test_startup_offers_the_folders_it_isnt_sure_of(app, unsure_folders):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        listed = await _folder_list(app, pilot)
        assert [str(option.prompt) for option in listed.options] == [
            f"{folder}\n  Windows run history" for folder in unsure_folders
        ]
        await pilot.press("down", "enter")
        await _until(pilot, lambda: app.eq_path == unsure_folders[1])
        assert "EverQuest folder updated" in app.toasts


@pytest.mark.parametrize("answer, offered_again", [("#eq_folder_none", False), ("escape", True)])
async def test_none_of_these_is_for_good_but_escape_isnt_an_answer(app, unsure_folders, answer, offered_again):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _folder_list(app, pilot)
        await (pilot.click(answer) if answer.startswith("#") else pilot.press(answer))
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        await pilot.pause()
        assert not app.eq_path
        assert bool(detecteq.search("EMU")) is offered_again


async def test_a_double_click_on_a_folder_picks_it_once(app, unsure_folders):
    """Both clicks can arrive before the first is handled. The second then closed the screen
    under the dialog, and the app went with it."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        listed = await _folder_list(app, pilot)
        for _ in range(2):
            listed.post_message(OptionList.OptionSelected(listed, listed.options[0], 0))
        await _until(pilot, lambda: app.eq_path == unsure_folders[0])
        await pilot.pause()
        assert app.is_running and not isinstance(app.screen, ModalScreen)


@pytest.mark.parametrize("size", [(130, 55), (80, 24), (62, 24), (40, 10)])
async def test_a_long_folder_list_keeps_its_button_on_screen(app, size):
    folders = [detecteq.Candidate(f"C:/Games/A folder name that takes up two lines {i}/EverQuest",
                                  detecteq.RUN_HISTORY, False) for i in range(12)]

    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.push_screen(tui_modals.EQFolderScreen("Which?", folders))
        await pilot.pause()
        assert app.screen.region.contains_region(app.screen.query_one("#eq_folder_cancel").region)


async def test_detect_replaces_a_wrong_folder(app, tmp_path, registry):
    """Nothing is offered at startup while the folder works, right or wrong."""
    right = _client_folder(tmp_path, "right", "login.example.net")
    registry.ran(right)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert not isinstance(app.screen, ModalScreen)
        app.action_detect_eq_folder()
        await _folder_list(app, pilot)
        await pilot.press("escape")
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        assert app.eq_path == str(tmp_path / "EQ")

        app.action_detect_eq_folder()
        await _folder_list(app, pilot)
        await pilot.press("enter")
        await _until(pilot, lambda: app.eq_path == str(right))


async def test_detect_says_what_to_do_when_it_finds_nothing(app, monkeypatch):
    monkeypatch.setattr(tui, "sys", SimpleNamespace(platform="win32"))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await _choose_command(app, pilot, "detect", "Detect EverQuest folder")
        await _until(pilot, lambda: app.toasts)
        assert app.toasts == ["No other EverQuest folder found. Start EverQuest, then press Detect again."]


# --- the old console ----------------------------------------------------------

LOOKS_BETTER = "redfetch looks better in Windows Terminal"
GUIDE = f"{net.BASE_URL}/threads/redfetch.92998/post-634938"


@pytest.fixture
def old_console(monkeypatch):
    """The downloaded redfetch.exe in the old console: the band shows there, and only there."""
    monkeypatch.setattr(tui.utils, "in_old_console", lambda: True)
    monkeypatch.setattr(config, "own_pyapp_exe", lambda: r"C:\Apps\redfetch.exe")


@pytest.mark.parametrize("size", [(120, 30), (64, 18), (40, 10)])
async def test_the_old_console_gets_a_band_above_the_footer(app, old_console, size):
    """A sentence, a link to the RedGuides post on getting Windows Terminal and making it the
    default, and Dismiss at the right end. In a narrow window the sentence has rows of its own.

    It was a question at first. A double-click on its answer went on to answer the maps
    offer that took its place, and maps are only offered once. A band can't be in the way
    of anything, and under the tabs it leaves the launch focus where it was.

    redfetch also reopened itself in Windows Terminal for a while, when it found one
    installed. The owner preferred not to change anyone's terminal, so the post covers
    both steps whether it's installed or not."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        notice, footer = app.query_one("#terminal_notice"), app.query_one(Footer)
        sentence = notice.query_one(Label)
        link, dismiss = notice.query_one(Link), notice.query_one(Button)
        assert notice.region.bottom == footer.region.y
        assert str(sentence.render()) == LOOKS_BETTER
        assert sentence.region.width * sentence.region.height >= cell_len(LOOKS_BETTER)  # not cut off
        assert (link.text, link.url) == ("Show me how", GUIDE)
        assert link.region.y == dismiss.region.y == notice.region.bottom - 1
        assert sentence.region.right <= link.region.x or sentence.region.bottom <= link.region.y
        assert link.region.right < dismiss.region.x
        assert dismiss.region.right == app.query_one(TabbedContent).content_region.right
        assert isinstance(app.focused, Tabs)


async def test_dismissing_the_band_is_for_good(app, old_console):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        notice, tabs = app.query_one("#terminal_notice"), app.query_one(TabbedContent)
        room = tabs.region.height
        notice.query_one(Button).press()
        await _until(pilot, lambda: not notice.region)
        assert tabs.region.height == room + 1  # the tabs have the row back
        assert not tui.utils.terminal_offer_wanted()  # what the next start asks


# --- the header, the footer and the help panel --------------------------------


async def test_the_header_names_the_client_and_server(app):
    """A button for each client, the one in use filled in, and the server's dropdown beside
    them. They're on screen whichever tab is open, so the title needs no subtitle. A busy app
    locks them, as it does ^s."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        switch, server = app.query_one("ClientSwitch"), app.query_one("#server_select", Select)
        buttons = list(switch.query(Button))

        def in_use():
            return [button.name for button in buttons if button.has_class("-on")]

        assert [(button.name, button.label.plain) for button in buttons] == list(config.ENVS.items())
        assert (in_use(), server.value) == (["EMU"], tui.BARE_SETUP_ID)
        app.switch_active_server("takp")
        await pilot.pause()
        assert server.value == "takp"
        header = app.query_one(tui.ClientHeader)
        assert all(header.region.contains_region(part.region) for part in (*buttons, server))
        assert len({button.tooltip for button in buttons}) == len(buttons)  # each describes its own client
        assert all(part.tooltip for part in (*buttons, server))

        app.is_updating = True
        await pilot.pause()
        assert all(part.disabled for part in (*buttons, server))
        await pilot.press("ctrl+s")
        assert in_use() == ["EMU"] and tui.BUSY_MESSAGE in app.toasts
        app.is_updating = False
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert in_use() == ["LIVE"] and not server.display
        assert not any(button.disabled for button in buttons)


@pytest.mark.parametrize("size, named", [
    ((40, 10), False), ((64, 18), False), ((107, 30), False), ((108, 30), True), ((209, 50), True),
])
async def test_the_header_keeps_to_the_middle(app, size, named):
    """The name, the clients and the server are one group in the middle of the window. Under
    108 wide the name goes, and under 64 the server's dropdown, as before, along with the
    blank that balances the icon: the clients are then in the middle of what's beside it."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        header = app.query_one(tui.ClientHeader)
        title, server = header.query_one("HeaderTitle"), header.query_one("#server_select")
        buttons = list(header.query(Button))
        assert (title.display, server.display) == (named, size[0] >= 64)
        group = [part.region for part in (title, *buttons, server) if part.display]
        assert all(left.right <= right.x for left, right in zip(group, group[1:]))
        if size[0] >= 64:
            assert abs(group[0].x + group[-1].right - size[0]) <= 1


@pytest.mark.parametrize("size", [(64, 18), (120, 40), (160, 45), (209, 50)])
async def test_the_tabs_start_where_the_page_does(app, size):
    """The strip under the tabs stops widening in a big window, and stays in the middle with
    the tabs at its left end. Settings stops there too, so its sections start under the first
    tab and a folder's Change stays at the end of its row."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        bar, first = app.query_one("Tabs #tabs-list-bar").region, app.query(Tab).first().region
        assert first.x == bar.x and abs(bar.x - (size[0] - bar.right)) <= 1
        app.query_one(TabbedContent).active = "settings"
        tab = app.query_one(tui.SettingsTab)
        sections = tab.query(".settings_section")
        await _until(pilot, lambda: {section.region.x for section in sections} == {bar.x})
        await pilot.pause()
        assert all(section.region.right <= bar.right for section in sections)
        row = tab.query_one("#eq_path_row")
        assert row.query_one("#select_eq_path").region.right == row.region.right
        assert tab.max_scroll_x == 0


@pytest.mark.parametrize("width, listed", [
    (40, "^q Quit|^s Client"),
    (64, "^q Quit|^s Client|^r RG.com interface|^t Theme"),
    (115, "^q Quit|^s Client|^r RG.com interface|^f Search log|^t Theme"),
])
async def test_the_footer_lists_the_keys_it_has_room_for(app, width, listed):
    """Quit leads, as in any Textual app, then Client. A key the footer drops still works."""
    async with app.run_test(size=(width, 18)) as pilot:
        await pilot.pause()
        footer = app.query_one(Footer)

        def keys():
            return [key for key in footer.query("FooterKey")
                    if key.display and not key.has_class("-command-palette")]

        # The footer redraws itself a moment after the window gets its size.
        await _until(pilot, lambda: "|".join(
            f"{key.key_display} {key.description}" for key in keys()) == listed)
        await pilot.pause()
        assert keys()[-1].region.right <= footer.query_one(".-command-palette").region.x
        assert footer.compact is (width < 108)

        await pilot.press("ctrl+f")
        await _until(pilot, lambda: app.focused is not None and app.focused.id == "log_search")
        assert app.query_one(TabbedContent).active == "log"
        before = app.theme
        await pilot.press("ctrl+t")
        await _until(pilot, lambda: app.theme != before)


async def _help_fits(pilot, app, owner):
    """Wait for the panel to show owner's help, then tell whether any of it is cut off."""
    expected = dedent(owner.HELP.rstrip())
    await _until(pilot, lambda: any(
        help.source == expected for help in app.query("#widget-help").results(Markdown)))
    help = app.query_one("#widget-help", Markdown)
    await help.update(expected)  # the panel itself doesn't wait for the text to mount
    await pilot.pause()
    await _until(pilot, lambda: help.children)  # a late tab change renders it again
    return help.children[-1].virtual_region.bottom <= help.content_size.height


@pytest.mark.parametrize("size", [(120, 30), (80, 24)])
async def test_the_help_panel_follows_the_tabs(app, size):
    """The tab bar has the focus at launch, and it sits above the tabs' own help. Textual
    cuts off help that needs more than half the window."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.action_show_help_panel()
        for pane in app.query(TabPane):
            app.query_one(TabbedContent).active = pane.id
            assert await _help_fits(pilot, app, pane.children[0]), pane.id
            assert app.query_one(HelpPanel).has_class("-show-help")


async def test_the_help_panel_shows_the_focused_items_tooltip(app):
    """Keyboard users can't hover. The tooltip can also change while its item keeps the focus."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.action_show_help_panel()
        await pilot.pause()
        box = app.query_one("#item_tooltip", Static)
        help = app.query_one("#widget-help", Markdown)
        assert not box.display  # the tab bar has none

        button = app.query_one("#update_watched", Button)
        button.focus()
        await pilot.pause()
        app.update_count = 3
        await pilot.pause()
        assert box.display and box.content == button.tooltip

        app.is_updating = True  # an update starting and ending changes it too
        await pilot.pause()
        assert box.content == button.tooltip == "Update in progress. Click to cancel."
        app.is_updating = False
        await pilot.pause()
        assert box.content == button.tooltip == tui_fetch.UPDATE_TOOLTIP

        app.query_one(TabbedContent).active = "settings"
        tab_help = dedent(app.query_one(tui.SettingsTab).HELP.rstrip())
        app.query_one("#select_dl_path", Button).focus()  # the tooltip is its row's
        await _until(pilot, lambda: help.source == tab_help)
        assert box.content == app.query_one("#dl_path_row").tooltip

        app.query_one("#launch_custom", Checkbox).focus()  # its row has the tooltip and the help
        await _until(pilot, lambda: help.source == LAUNCH_HELP.rstrip())
        assert box.content == app.query_one("LaunchSetting").tooltip


@pytest.mark.parametrize("size", [(120, 30), (80, 24)])
async def test_every_items_own_help_fits(app, size):
    """Next to its tooltip, and with some room left for the keys."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.update_count = 12
        app.action_show_help_panel()
        tabs = app.query_one(TabbedContent)
        for tab in (app.query_one(tui.FetchTab), app.query_one(tui.SettingsTab)):
            tabs.active = tab.parent.id
            await _until(pilot, lambda: tabs.HELP == tab.HELP)
            for item in tab.query("Button, Input, Select, Switch, RadioSet, Checkbox"):
                owner = next(node for node in item.ancestors_with_self if node.HELP)
                if owner is tab or not item.focusable:
                    continue
                item.focus()
                assert await _help_fits(pilot, app, owner), item.id
                assert app.query_one(KeyPanel).size.height >= 3, item.id


# --- the log ------------------------------------------------------------------


async def test_the_log_search_finds_lines_written_since(app):
    """Matches were only looked up when the search term changed."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        tab = app.query_one("#log_panel", tui.LogPanel)
        log = tab.query_one(Log)
        tab.query_one(Input).value = "Needle"
        seen = []

        def step(action):
            action()
            (selection,) = app.screen.selections.values()
            seen.append(log.lines[selection.start.y])

        log.write_lines(["needle one", "needle two", "hay"])
        step(tab.action_search_next)  # the newest first
        step(tab.action_search_next)
        log.write_line("needle three")
        step(tab.action_search_next)  # round to the end
        step(tab.action_search_prev)  # and back
        assert seen == ["needle two", "needle one", "needle three", "needle one"]


async def test_the_log_search_starts_at_the_end_and_stays_put(app):
    """The newest match is the one someone sent to the log is after, and the first search found
    the oldest. A new term carried on from the last one's match. And during an update the next
    line printed took the log back to its end, with the match out of sight."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "log"
        tab = app.query_one("#log_panel", tui.LogPanel)
        log, search = tab.query_one(Log), tab.query_one(Input)
        lines = ["hay one", "needle one", *(f"line {n}" for n in range(100)), "hay two", "needle two"]
        print("\n".join(lines))
        await _until(pilot, lambda: "needle two" in log.lines)
        await _until(pilot, lambda: log.region and log.scroll_y == log.max_scroll_y > 0)

        def found():
            (selection,) = app.screen.selections.values()
            return log.lines[selection.start.y]

        search.focus()
        await pilot.press(*"needle", "enter", "enter")
        assert found() == "needle one"
        row = log.scroll_y
        print("still updating")
        await _until(pilot, lambda: "still updating" in log.lines)
        await pilot.pause()
        assert log.scroll_y == row < log.max_scroll_y

        search.value = "hay"
        await pilot.press("enter")
        assert found() == "hay two"

        log.scroll_end(animate=False, immediate=True)  # back at the end, it follows again
        print("\n".join(f"more {n}" for n in range(50)))
        await _until(pilot, lambda: "more 49" in log.lines)
        await pilot.pause()
        assert log.scroll_y == log.max_scroll_y


@pytest.mark.parametrize("size, home, tabs", [
    ((120, 30), "#log_panel", "Fetch|Log|Servers|Settings"),
    ((160, 45), "#log_band", "Fetch|Servers|Settings"),
])
async def test_the_log_is_on_screen_once(app, size, home, tabs):
    """Up to 120x30 the log has its tab. From 158x40 it's a band across Fetch instead, under
    everything else, and the tab is gone, as it is in a narrower window from 100x58. Both panels
    take every line, so whichever one shows has the whole log, and ^f goes to that one."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        logs = list(app.query(tui.PrintCapturingLog))
        print("needle")
        await _until(pilot, lambda: all("needle" in log.lines for log in logs))
        assert len(logs) == 2 and logs[0].lines == logs[1].lines
        assert _tabs(app) == tabs

        await pilot.press("ctrl+f")
        panel = app.query_one(home, tui.LogPanel)
        await _until(pilot, lambda: app.focused is panel.query_one(Input))
        await pilot.pause()
        assert [bool(log.region) for log in logs] == [log in panel.query(Log) for log in logs]
        assert app.query_one(TabbedContent).active == ("fetch" if home == "#log_band" else "log")

        app.action_clear_log()
        assert [log.line_count for log in logs] == [0, 0]


async def test_a_small_window_keeps_the_log_search(app):
    """40x10: the search box and its two arrows over the log. Copy and Clear are still in the
    palette."""
    async with app.run_test(size=(40, 10)) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "log"
        await pilot.pause()
        panel = app.query_one("#log_panel", tui.LogPanel)
        shown = [part.id for part in panel.query("#log_toolbar > *") if part.display]
        assert shown == ["log_search", "log_search_prev", "log_search_next"]
        commands = [command.title for command in app.get_system_commands(app.screen)]
        assert {"Copy log", "Clear log"} <= set(commands)


async def test_the_log_opens_at_its_last_lines(app):
    """Nothing scrolls a log that's out of sight, so after an update its tab opened on the
    first lines. The band on Fetch would do the same the first time a window grew to show it."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tab, band = (app.query_one(f"{home} #fetch_log", Log) for home in ("#log_panel", "#log_band"))
        print("\n".join(f"line {n}" for n in range(100)))
        await _until(pilot, lambda: tab.line_count > 100 and band.line_count > 100)
        assert not tab.region

        app.query_one(TabbedContent).active = "log"
        await _until(pilot, lambda: tab.region and tab.scroll_y)
        await pilot.pause()
        assert tab.scroll_y == tab.max_scroll_y > 0

        await pilot.resize_terminal(160, 45)
        await _until(pilot, lambda: band.region and band.scroll_y)
        await pilot.pause()
        assert band.scroll_y == band.max_scroll_y > 0


async def test_growing_the_window_takes_the_log_tab_to_fetch(app):
    """Whoever is reading the Log tab when it goes lands on Fetch, where the log now is. A
    smaller window gives the tab back, with what was typed in its search box."""
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        tabs = app.query_one(TabbedContent)
        search = app.query_one("#log_panel #log_search", Input)
        tabs.active = "log"
        search.value = "needle"
        await pilot.resize_terminal(160, 45)
        await _until(pilot, lambda: app.fetch_layout == "full")
        await pilot.pause()
        assert (tabs.active, "Log" in _tabs(app)) == ("fetch", False)
        assert app.query_one("#log_band").region and not app.query_one("#log_panel").region

        await pilot.resize_terminal(120, 30)
        await _until(pilot, lambda: app.fetch_layout == "columns")
        await pilot.pause()
        assert "Log" in _tabs(app) and not app.query_one("#log_band").region
        assert app.query_one("#log_panel #log_search") is search and search.value == "needle"


def _clipboard(monkeypatch, open_clipboard=lambda: None):
    copied = []
    monkeypatch.setitem(sys.modules, "win32clipboard", SimpleNamespace(
        CF_UNICODETEXT=13,
        OpenClipboard=open_clipboard, CloseClipboard=lambda: None,
        SetClipboardText=lambda text, kind: copied.append(text),
    ))
    monkeypatch.setattr(sys, "platform", "win32")
    return copied


async def test_copy_log_only_claims_what_it_copied(app, monkeypatch):
    """Another program can hold the clipboard. That showed an error, then "Log contents
    copied to clipboard" and a green button."""
    def taken():
        raise RuntimeError("clipboard busy")

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        logs, buttons = app.query(tui.PrintCapturingLog), app.query("#copy_log")
        app.action_clear_log()
        print("one\ntwo")
        await _until(pilot, lambda: all(log.lines == ["one", "two", ""] for log in logs))
        app.toasts.clear()

        _clipboard(monkeypatch, open_clipboard=taken)
        app.action_copy_log()
        assert app.toasts == ["Failed to copy to clipboard: clipboard busy"]
        assert {button.variant for button in buttons} == {"default"}

        app.toasts.clear()
        copied = _clipboard(monkeypatch)
        app.action_copy_log()
        assert copied == ["one\ntwo\n"]
        assert app.clipboard == "one\ntwo\n"  # Textual's own copy, which Ctrl+C on selected text reads back
        assert app.toasts == ["Log contents copied to clipboard"]
        assert {button.variant for button in buttons} == {"success"}


# --- the shortcuts ------------------------------------------------------------


async def test_the_shortcuts_tab_lists_them_in_two_columns(app):
    """64x18: what to run and what to open, a row each, with nothing to scroll. A row is its
    icon, then its name. One redfetch can't find is switched off. The last row over the footer
    is about the focused one. It's the tooltip without the file's name, which doesn't fit
    beside it."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "shortcuts"
        await pilot.pause()
        tab = app.query_one(tui.ShortcutsTab)
        buttons = list(tab.query(Button))
        assert len(buttons) == len(tui.shortcuts.RUNNABLES) + len(tui.shortcuts.OPENABLES)
        assert (tab.max_scroll_x, tab.max_scroll_y) == (0, 0)
        labels = [button.label.plain for button in tab.query(".executable")]
        assert labels[0] == "🍦 Very Vanilla MQ" and "🐲 EQGame 🩹" in labels
        assert {button.disabled for button in buttons} == {True, False}
        assert _hint(app, "shortcuts") == ""  # the tab bar has the focus

        game = tab.query_one("#run_eqgame", Button)
        game.focus()
        await pilot.pause()
        assert _hint(app, "shortcuts") == "Run EverQuest *WITHOUT* updating. (aka PATCHME)."
        assert game.tooltip.plain == f"eqgame.exe - {_hint(app, "shortcuts")}"
        tab.query_one("#open_eq", Button).focus()
        await pilot.pause()
        assert _hint(app, "shortcuts") == "Open the EverQuest folder."
        dropdown = app.query_one("#server_select", Select)
        dropdown.focus()  # it has a tooltip too, but it isn't on this tab
        await pilot.pause()
        assert dropdown.tooltip and _hint(app, "shortcuts") == ""


async def test_a_hint_follows_what_its_shortcut_points_at(app):
    """eqhost.txt's says which login server it names, and that changes with the client or the
    server while the row keeps the focus."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        eqhost = Path(app.eq_path, "eqhost.txt")
        eqhost.write_text("[LoginServer]\nHost=login.example:5998\n")
        app.query_one(TabbedContent).active = "shortcuts"
        await pilot.pause()
        app.query_one("#shortcuts_scroll #open_eqhost", Button).focus()
        await pilot.pause()
        assert _hint(app, "shortcuts") == "Currently pointed at login.example:5998."

        eqhost.write_text("[LoginServer]\nHost=login.takp.example:6000\n")
        app.switch_active_server("takp")
        await _until(pilot, lambda: _hint(app, "shortcuts") == "Currently pointed at login.takp.example:6000.")


@pytest.mark.parametrize("size, columns, scrolls", [
    ((90, 30), 1, False), ((64, 18), 2, False), ((83, 15), 2, False), ((83, 14), 3, False),
    ((120, 14), 3, False), ((81, 14), 1, True), ((64, 12), 1, True), ((40, 10), 1, True),
])
async def test_the_shortcuts_tab_has_as_few_columns_as_fit(app, size, columns, scrolls):
    """As beside Fetch's card: one column where it fits whole, or else two, or else three. A
    window too small for any has the one column, and scrolls. No shortcut is cut off at the
    side, and the rows are in the middle of a window wider than they are."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "shortcuts"
        await pilot.pause()
        tab, rows = app.query_one(tui.ShortcutsTab), app.query_one("ShortcutsTab ShortcutRows")
        await _until(pilot, lambda: rows.region)
        assert (rows.has_class("-stacked"), rows.has_class("-spread")) == (columns == 1, columns == 3)
        assert (tab.max_scroll_x, tab.max_scroll_y > 0) == (0, scrolls)
        for button in rows.query(Button):
            if button.display:
                assert tab.region.x <= button.region.x and button.region.right <= tab.region.right, button
        if not scrolls:  # a scrollbar takes its cells from the right, and one column keeps two clear of it
            assert abs((rows.region.x - tab.region.x) - (tab.region.right - rows.region.right)) <= 2


async def test_a_small_window_stacks_the_shortcuts(app):
    """40x10: one column, what to open under what to run, and the rest a scroll down. There's
    no row to spare for the line about the focused one. A taller window has it, and the last
    shortcut scrolls clear of it."""
    async with app.run_test(size=(40, 10)) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "shortcuts"
        await pilot.pause()
        tab, footer = app.query_one(tui.ShortcutsTab), app.query_one(Footer)
        run, opens = (tab.query_one(f".shortcut_column.-{kind}") for kind in ("run", "open"))
        line, last = tab.query_one(tui_widgets.HintLine), tab.query_one("#open_eqhost", Button)
        assert opens.virtual_region.y >= run.virtual_region.bottom
        assert tab.max_scroll_x == 0 and tab.max_scroll_y > 0
        assert not line.display

        tab.scroll_end(animate=False)
        await pilot.pause()
        assert last.region.bottom == footer.region.y

        await pilot.resize_terminal(40, 18)
        await _until(pilot, lambda: line.region)
        tab.scroll_end(animate=False)
        await pilot.pause()
        assert last.region.bottom == line.region.y


# --- rules that depend on what's on this PC ------------------------------------------
#
# A snapshot shows one PC. These hold for any server's name and any folder's path.


@pytest.mark.parametrize("height", [10, 40])
async def test_nothing_scrolls_sideways_in_the_narrowest_window(app, height):
    """40 wide is the narrowest window redfetch was drawn for, and every tab fits across it."""
    async with app.run_test(size=(40, height)) as pilot:
        await pilot.pause()
        for tab in ("fetch", "shortcuts", "servers", "settings"):
            app.query_one(TabbedContent).active = tab
            await pilot.pause()
            assert app.query_one(f"#{tab}_scroll").max_scroll_x == 0, tab


def _hints(app, tab):
    """What the tab's line over the footer could say, as (item, cells): the hint or the tooltip of
    each thing on the tab that takes the focus."""
    found = []
    for item in app.query_one(f"#{tab}_scroll").query("Button, Input, Select, Switch, Checkbox, OptionList"):
        hint = tui_widgets.item_text(item, "hint", "tooltip") or ""
        found.append((item, (Content.from_markup(hint) if isinstance(hint, str) else hint).cell_length))
    return found


async def test_every_hint_fits_its_line(app):
    """The line has one row. At 64 wide, the size it was drawn at, nothing it says is cut off:
    every shortcut and setting has a hint that fits, switched off or not, and so does whatever
    the Servers tab shows for each server in its list."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tabs = app.query_one(TabbedContent)
        for tab in ("shortcuts", "settings"):
            tabs.active = tab
            line = app.query_one(f"#{tab}_scroll HintLine")
            await _until(pilot, lambda: line.region)
            for item, cells in _hints(app, tab):
                assert 0 < cells <= line.size.width, item

        tabs.active = "servers"
        line, servers = app.query_one("#servers_scroll HintLine"), app.query_one("#server_list", OptionList)
        await _until(pilot, lambda: line.region)
        for _ in range(2):  # yours, then the servers to add
            for option in servers.options:
                servers.highlighted = servers.get_option_index(option.id)
                await pilot.pause()
                for item, cells in _hints(app, "servers"):
                    assert cells <= line.size.width, (option.id, item)
            await _press(pilot, app, "#server_add")  # swaps the small list to the other group


@pytest.mark.parametrize("size", [(40, 30), (64, 18), (120, 30)])
async def test_a_long_name_or_path_cuts_no_button_off(app, tmp_path, size):
    """A server's name and a folder's path are as long as someone made them. What's beside a
    button gives way to it, so the button keeps its whole label and stays in the window. A name
    of 21 cells is the longest that "Switch to" has room for in the narrowest window."""
    deep = tmp_path / "A folder with quite a long name" / "And another one inside of it"
    deep.mkdir(parents=True)
    folder = _eq_folder(deep, "EverQuest Rain of Fear 2")
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        tui.servers.add_server("shards", env="EMU", eqpath=str(folder), label="Shards of Dalaya [EQ]")
        app.load_env_state()
        tabs, servers = app.query_one(TabbedContent), app.query_one("#server_list", OptionList)

        async def whole(tab):
            tabs.active = tab
            await pilot.pause()
            pane = app.query_one(f"#{tab}_scroll")
            assert pane.max_scroll_x == 0, tab
            for button in pane.query(Button):
                if button.region:
                    assert pane.region.x <= button.region.x and button.region.right <= pane.region.right, button
                    assert button.content_size.width >= cell_len(button.label.plain), button

        tabs.active = "servers"
        await pilot.pause()
        servers.highlighted = servers.get_option_index("shards")
        await whole("servers")  # with "Switch to Shards of Dalaya [EQ]"
        app.switch_active_server("shards")
        await pilot.pause()
        for tab in ("servers", "settings", "fetch"):
            await whole(tab)
