"""The whole app, mounted for real on temporary settings with the network stubbed.

test_tui_routing.py and test_tui_provision.py drive single methods with stand-ins, so
they can't see what Textual does between the pieces: workers ending, dialogs covering
the tabs, markup in toasts. Each test pins something only the running app shows.
How a screen looks is test_tui_snapshots.py's to say.
"""
import asyncio
import sys
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from rich.cells import cell_len
from textual.color import Color
from textual.content import Content
from textual_fspicker import FileOpen
from textual_fspicker.parts import DirectoryNavigation
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Checkbox, Digits, Footer, HelpPanel, Input, KeyPanel, Label, Link, Log, Markdown,
    OptionList, Select, Static, Switch, Tab, TabbedContent, TabPane, Tabs,
)

import preview
from redfetch import config
from redfetch import detecteq
from redfetch import listener
from redfetch import post_update
from redfetch import tui
from redfetch import tui_fetch
from redfetch import tui_modals
from redfetch import tui_server_setup
from redfetch import tui_servers
from redfetch import tui_widgets
from redfetch.sync_types import SyncOutcome
from redfetch.tui_settings import LAUNCH_HELP
from redfetch.tui_widgets import FolderValue, StatusValue

from conftest import TEST_HOST, _client_folder, _eq_folder, _install_settings, _plan_with
from test_laa import _eq

SIZE = (130, 55)
REAL_STARTUP_STATUS = tui.Redfetch.load_startup_status
BLOCKED, DOWNLOAD = ("block", "needs_level_2"), ("download", "not_installed")
UPDATED = SyncOutcome(success=True, execution_plan=_plan_with(DOWNLOAD))  # a run that installed something


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The real app on RoF2 with one custom server, and nothing that leaves this computer."""
    folder = _eq(tmp_path)
    _install_settings(
        tmp_path, monkeypatch, current_env="EMU",
        local_toml=(
            f"[DEFAULT]\nDOWNLOAD_FOLDER = '{tmp_path}'\n"
            f"[EMU]\nEQPATH = '{folder}'\n"
            f"[EMU.SERVERS.takp]\nlabel = 'PEQ [TAKP]'\nopt_in = true\neqpath = '{folder}'\n"
        ),
    )
    monkeypatch.setattr(config, "write_env_to_file", lambda env: None)
    monkeypatch.setattr(tui.utils, "dx9_notice_wanted", lambda: False)
    monkeypatch.setattr(tui.utils, "in_old_console", lambda: False)
    monkeypatch.setattr(tui.Redfetch, "load_startup_status", lambda self: None)
    for (module, name), fake in preview.fakes(step=0).items():
        monkeypatch.setattr(module, name, fake)

    app = tui.Redfetch()
    app.animation_level = "none"
    app.toasts = []
    notify = app.notify

    def record(message, **kwargs):
        app.toasts.append(str(message))
        notify(message, **kwargs)

    app.notify = record
    return app


async def _until(pilot, condition):
    """Wait until condition() holds; fail the test if it never does."""
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.02)
    pytest.fail("timed out waiting for the app")


def _text(app, widget):
    return str(app.query_one(widget).render())


def _card(app):
    """The Fetch card's sentence, muted line, percentage and button label."""
    button = app.query_one("#update_watched", Button)
    digits = app.query_one("#fetch_digits", Digits)
    sentence = _text(app, "#fetch_sentence")
    if digits.display:  # a window with room draws the count big, above the sentence
        sentence = f"{digits.value} {sentence}"
    return (sentence, _text(app, "#fetch_detail"), _text(app, "#fetch_percent"), button.label.plain)


NAMES = ("Very Vanilla MQ Live", "rgmercs", "Brewall's EverQuest Maps")


def _tabs(app):
    return "|".join(tab.label_text for tab in app.query(Tab) if not tab.has_class("-hidden"))


def _client(app, env):
    """The header's button for a client."""
    return next(button for button in app.query("#client_switch Button") if button.name == env)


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
    """The command palette still finds Start while it runs. A second start used to cancel
    the running server, whose cleanup then marked the interface as stopped while the new
    one served."""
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


def _sync_returns(monkeypatch, outcome):
    """Replace the sync; it finishes when the returned event is set."""
    finish = asyncio.Event()

    async def run(self, resource_ids=None):
        self._show_sync_progress(("total", 2, None))
        self._show_sync_progress(("done", "1", "downloaded"))
        await finish.wait()
        return outcome

    monkeypatch.setattr(tui.Redfetch, "run_synchronization", run)
    return finish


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
        assert _card(app) == ("Everything is up to date", "", "", "Update 🍦")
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

UI_PAGE = "https://www.redguides.com/community/resources/categories/user-interfaces.29/"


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
    matters. The line has to fit beside Ding, so it does without the name."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        app.is_level_2 = False
        app.username = "Bob"
        await pilot.pause()
        line = app.query_one("#account_label", Label)
        assert _text(app, "#account_label") == "Level 1 😞 Very Vanilla MQ needs level 2"
        assert line.content_size.width >= line.render().cell_length  # not cut off
        assert app.query_one("#btn_ding", Button).display

        app.is_level_2 = True
        await pilot.pause()
        assert _text(app, "#account_label") == "Hail, Bob! · Level 2 💛"
        assert not app.query_one("#btn_ding", Button).display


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
        assert _text(app, "#account_label") == str(tui_fetch.LEVEL_1)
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
        for level_2 in (None, True):  # the level 1 line has no name in it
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


async def test_a_change_mid_rebuild_waits_for_the_settings_tab(app, monkeypatch):
    """The tab rebuilds itself when a server comes or goes. A change that lands while its new
    rows are still going in, here the account's name, used to look for a row that wasn't there
    yet, and the app closed."""
    mount_all = tui.SettingsTab.mount_all

    def mount_then_change(self, widgets, **kwargs):
        mounting = mount_all(self, widgets, **kwargs)  # the real mount, under way
        app.username = "Bob"
        return mounting

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        monkeypatch.setattr(tui.SettingsTab, "mount_all", mount_then_change)
        app.switch_active_server("takp")
        tab = app.query_one(tui.SettingsTab)
        await _until(pilot, lambda: tab.query("#server_settings") and _text(app, "#settings_username") == "Bob")
        assert app.query_one("#eq_path", FolderValue).path == app.eq_path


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


@pytest.mark.parametrize("folder, reason", [("", "not set"), ("{file}/sub", "Failed to create")])
async def test_a_download_folder_that_wont_load_is_refused(app, tmp_path, folder, reason):
    """redfetch creates this folder on launch, and stops if it can't. Saving one that can't
    be made used to lock you out until you edited settings.local.toml by hand."""
    (tmp_path / "a file").write_text("")
    before = (tmp_path / "settings.local.toml").read_text(encoding="utf-8")
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.set_dl_path(folder.format(file=tmp_path / "a file"))
        assert any(reason in toast for toast in app.toasts)
        assert app.download_folder == str(tmp_path)
    assert (tmp_path / "settings.local.toml").read_text(encoding="utf-8") == before


async def test_a_new_folder_reaches_the_settings_tab(app, tmp_path):
    """The app saves the folder; the Settings tab picks it up by watching."""
    moved = _eq_folder(tmp_path, "moved")
    downloads = tmp_path / "downloads"
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.eq_path = ""
        await pilot.pause()
        assert app.query_one("#eq_maps").disabled  # maps go into the EverQuest folder
        app.set_eq_path(str(moved))
        app.set_dl_path(str(downloads))
        await pilot.pause()
        assert app.query_one("#eq_path", FolderValue).path == str(moved)
        assert app.query_one("#server_eq_path", FolderValue).path == str(moved)  # the Servers tab's copy
        assert app.query_one("#dl_path", FolderValue).path == str(downloads)
        assert str(downloads) in app.query_one("#vvmq_path", FolderValue).path
        assert app.query_one("#eq_maps").disabled is False


async def test_another_clients_folder_is_saved_with_a_warning(app, tmp_path):
    """eqhost.txt can be edited, so it isn't grounds for a refusal."""
    folder = _client_folder(tmp_path, "test server", TEST_HOST)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.set_eq_path(str(folder))
        assert app.eq_path == str(folder)
        assert "That looks like a Test folder, and you're on RoF2." in app.toasts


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


async def test_detect_says_what_to_do_when_it_finds_nothing(app):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.action_detect_eq_folder()
        await _until(pilot, lambda: app.toasts)
        assert app.toasts == ["No other EverQuest folder found. Start EverQuest, then press Detect again."]


async def test_the_panel_is_about_the_highlighted_server(app):
    """Moving along the list changes whose rows the panel has and what it offers: nothing more
    for the server you're on, a switch for one that's set up, the two ways to set up one that
    isn't. Change follows the server you're on, and Remove the one that's highlighted."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "servers"
        server_list = app.query_one("#server_list", OptionList)
        parts = ("server_switch", "server_choices", "server_eq_path_row", "select_server_eq_path",
                 "eqhost_row", "server_rename", "server_delete")

        async def highlight(slug):
            server_list.highlighted = server_list.get_option_index(slug)
            await pilot.pause()
            return _text(app, "#server_title"), _text(app, "#server_chip")

        assert await highlight(tui.BARE_SETUP_ID) == ("ANY EMU SERVER", " ● Playing here ")
        assert _shown(app, *parts) == ["server_eq_path_row", "select_server_eq_path", "eqhost_row"]
        assert _text(app, "#server_about") == "1 thing left to do."

        assert await highlight("takp") == ("PEQ [TAKP]", " 1 to do ")
        assert _shown(app, *parts) == ["server_switch", "server_eq_path_row", "server_rename", "server_delete"]
        assert app.query_one("#server_switch", Button).label.plain == "Switch to PEQ [TAKP]"
        assert app.query_one("#server_delete", Button).label.plain == "Remove"
        assert (app.query_one("#laa_row", tui_widgets.Check).done, _text(app, "#laa_row .check_mark")) == (False, "!")
        allow = app.query_one("#server_laa", Button)
        assert allow.region  # what's left to do can be done from here
        # A tooltip parses markup, where "[TAKP]" would read as a style and go missing.
        assert allow.tooltip.plain.startswith("Let PEQ [TAKP]'s eqgame.exe use up to 4GB")

        assert await highlight("lazarus") == ("PROJECT LAZARUS", " Not set up ")
        assert _shown(app, *parts) == ["server_choices"]
        assert _text(app, "#server_about") == "Set it up with its own EverQuest folder, maps and patcher."
        assert app.query_one("#guide_row").region and _status(app, "guide") == "lazaruseq.com"

        assert await highlight(tui_server_setup.CUSTOM_SERVER_ID) == ("NEW SERVER", " Not set up ")
        assert _shown(app, *parts, "guide_row") == ["server_choices"]
        assert _text(app, "#server_about") == (
            "Name it, then give it an EverQuest folder.")

        # Setup owns the list while it runs.
        app.provision_running = True
        for widget in ("#server_list", "#server_add"):
            assert app.query_one(widget).disabled, widget


async def _setup_of(pilot, app, slug):
    """Open the Servers tab with the highlight on a server that isn't set up, and return its set-up."""
    app.query_one(TabbedContent).active = "servers"
    servers = app.query_one("#server_list", OptionList)
    servers.highlighted = servers.get_option_index(slug)
    setup = app.query_one(tui_server_setup.ServerSetup)
    await _until(pilot, lambda: setup.slug == slug and setup.region)
    await pilot.pause()
    return setup


def _shown(within, *ids):
    """Which of these are on screen."""
    return [name for name in ids if within.query_one(f"#{name}").region]


async def _press(pilot, app, button):
    """Press a button of the Servers tab as a click does, which takes the focus there first.
    The mouse stays where it was, so nothing is drawn as pointed at."""
    button = app.query_one(button, Button)
    button.focus()
    await pilot.pause()
    button.press()
    await pilot.pause()


async def test_use_a_folder_i_have_is_the_folder_picker(app, tmp_path):
    """And nothing else. Cancel changes nothing. A folder without eqgame.exe leaves a line over
    the two buttons, which goes when either is pressed again. One with it sets the server up,
    and it's switched to."""
    plain = tmp_path / "Old stuff"
    plain.mkdir()
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "lazarus")
        error, use = setup.query_one("#setup_error", Label), setup.query_one("#server_use_folder", Button)
        use.press()
        await _until(pilot, lambda: isinstance(app.screen, tui_modals.FolderPicker))
        assert app.screen.query_one("Dialog").border_title == "Project Lazarus's EverQuest folder"
        app.screen.dismiss(None)  # Cancel
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        assert not error.region and not tui.servers.is_server_configured("lazarus", "EMU")

        use.press()
        await _until(pilot, lambda: isinstance(app.screen, tui_modals.FolderPicker))
        app.screen.dismiss(plain)
        await _until(pilot, lambda: error.region)
        assert str(error.render()) == f"No eqgame.exe in {plain}."
        assert error.region.bottom == setup.query_one("#server_choices").region.y - 1
        assert not tui.servers.is_server_configured("lazarus", "EMU")

        use.press()
        await _until(pilot, lambda: isinstance(app.screen, tui_modals.FolderPicker))
        assert not setup.query_one("#setup_error_row").display
        app.screen.dismiss(Path(app.eq_path))
        await _until(pilot, lambda: app.active_server == "lazarus")
        assert "Project Lazarus set up." in app.toasts
        assert app.query_one("#server_list", OptionList).highlighted_option.id == "lazarus"
        await _until(pilot, lambda: not setup.region)  # it's the server you're on now, with its rows


async def test_a_folder_is_made_from_rows_in_the_panel(app, tmp_path, monkeypatch, archive):
    """"Make one from my RoF2 copy" swaps the two buttons for the copy and the new folder, a
    sentence about what follows, then Create the folder and Back. Until there's a copy its row
    has the ! and the filled Choose, and Create waits."""
    monkeypatch.setattr(tui_server_setup, "pick_clean_source", AsyncMock(return_value=str(archive)))
    started = []
    monkeypatch.setattr(app, "provision_server",
                        lambda payload, switch_after=False: started.append((payload, switch_after)))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        parts = ("server_choices", "setup_source_row", "setup_destination_row", "setup_note",
                 "setup_confirm", "setup_name_row", "setup_slug_row", "setup_patcher_row")
        assert _shown(setup, *parts) == ["server_choices"]

        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.query_one("#setup_confirm").region)
        assert _shown(setup, *parts) == ["setup_source_row", "setup_destination_row", "setup_note", "setup_confirm"]
        assert _text(app, "#server_about") == "Make its EverQuest folder from your clean RoF2 copy."
        assert _text(app, "#server_chip") == " Not set up "
        create, back = setup.query_one("#setup_create", Button), setup.query_one("#setup_back", Button)
        choose = setup.query_one("#setup_source_change", Button)
        assert (_text(setup, "#setup_source_row .check_mark"), _text(setup, "#setup_source"), choose.label.plain) == (
            "!", "Not chosen", "Choose")
        assert _text(setup, "#setup_note") == tui_server_setup.ServerSetup.CLEAN
        assert create.disabled and app.focused is choose  # the first thing to do
        back.focus()
        await pilot.pause()
        assert choose.styles.background == app.query_one("#server_laa", Button).styles.background  # filled
        assert setup.query_one("#setup_destination", FolderValue).path == str(tmp_path / "EverQuest_ascendant")

        # The first copy named is remembered, for the next server.
        choose.press()
        await _until(pilot, lambda: not create.disabled)
        assert setup.query_one("#setup_source", FolderValue).path == tui.provision.clean_source() == str(archive)
        assert (_text(setup, "#setup_source_row .check_mark"), choose.label.plain) == ("", "Change")
        assert _text(setup, "#setup_note") == (
            "Then redfetch downloads Ascendant's patcher into it and lets eqgame.exe use 4GB of memory.")

        create.press()
        await _until(pilot, lambda: started)
        assert started == [({
            "slug": "ascendant", "label": "", "patcher_url": "", "patcher_exe": "",
            "source": str(archive), "destination": str(tmp_path / "EverQuest_ascendant")}, True)]


async def test_back_and_escape_put_the_two_buttons_back(app):
    """The footer says so while the rows are up, after the keys it always has."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        make = setup.query_one("#server_make_folder", Button)
        escape = lambda: app.screen.active_bindings.get("escape")
        assert escape() is None

        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.making and escape())
        assert (escape().binding.description, escape().binding.show) == ("Back", True)
        listed = [key for key, active in app.screen.active_bindings.items() if active.binding.show]
        assert listed[0] == "ctrl+q" and listed.index("escape") > listed.index("ctrl+t")
        await _press(pilot, app, "#setup_back")
        await _until(pilot, lambda: app.focused is make and setup.query_one("#server_choices").region)
        assert not setup.making and escape() is None

        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.making)
        await pilot.press("escape")
        await _until(pilot, lambda: not setup.making and app.focused is make)

        # Another tab has nothing to go back from.
        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.making and escape())
        app.query_one(TabbedContent).active = "fetch"
        await _until(pilot, lambda: escape() is None)
        await pilot.pause(0.1)  # the tab's own message lands before the app closes


async def test_a_narrow_footer_leaves_back_to_the_button(app):
    """64 wide has no room to list it. The key still works."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "servers"
        await pilot.pause()
        app.query_one("#server_add", Button).press()
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        setup.query_one("#server_make_folder", Button).press()
        await _until(pilot, lambda: setup.making)
        await _until(pilot, lambda: app.query("FooterKey"))
        assert "back" not in {key.action for key in app.query("FooterKey") if key.display}
        assert app.screen.active_bindings["escape"].binding.description == "Back"  # the help panel names it
        await pilot.press("escape")
        await _until(pilot, lambda: not setup.making)


async def test_the_new_folder_is_a_box_to_type_in(app, tmp_path):
    """It doesn't exist yet, so there's nothing to browse to. Change makes the row a box with
    the folder in it. What's typed is the folder, Enter closes the box, and Esc puts back what
    was there. A folder typed over no longer follows the server."""
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.making)
        row = setup.query_one("#setup_destination_row", tui_server_setup.Choice)
        box, change = row.query_one(Input), row.query_one(Button)
        shown, start = row.query_one(FolderValue), str(tmp_path / "EverQuest_ascendant")
        assert shown.region and change.region and not box.region

        await _press(pilot, app, "#setup_destination_change")
        await _until(pilot, lambda: app.focused is box and box.region)
        assert not shown.region and not change.region
        await _until(pilot, lambda: box.cursor_position == len(start))  # at its end, which is the part to change
        assert box.value == start
        await pilot.press("x", "y")
        assert row.value == start + "xy"
        await pilot.press("escape")
        await _until(pilot, lambda: app.focused is change)
        assert (row.value, shown.path, setup.making) == (start, start, True)  # Esc was for the box

        change.press()
        await _until(pilot, lambda: app.focused is box)
        box.value = r"E:\Games\EverQuest Ascendant"
        await pilot.press("enter")
        await _until(pilot, lambda: app.focused is change and shown.region)
        assert shown.path == r"E:\Games\EverQuest Ascendant"

        # Emptied, it's something left to choose.
        change.press()
        await _until(pilot, lambda: app.focused is box)
        box.value = ""
        await pilot.press("enter")
        await _until(pilot, lambda: change.label.plain == "Choose")
        assert _text(setup, "#setup_destination_row .check_mark") == "!"


async def test_create_says_no_under_the_row_its_about(app, monkeypatch, archive):
    """The reason is under the row, which gets the !. It goes when something is changed."""
    tui.provision.set_clean_source(str(archive))
    started = []
    monkeypatch.setattr(app, "provision_server", lambda payload, **kwargs: started.append(payload))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.making)
        row = setup.query_one("#setup_destination_row", tui_server_setup.Choice)
        error, create = setup.query_one("#setup_error", Label), setup.query_one("#setup_create", Button)
        assert app.focused is create  # with a copy remembered, it's ready as it stands
        row.value = app.eq_path
        create.press()
        await _until(pilot, lambda: error.region)
        assert str(error.render()) == (
            f"{app.eq_path} already has files in it. If it's an EverQuest folder, use it as it is instead.")
        assert error.region.y == row.region.bottom
        assert _text(setup, "#setup_destination_row .check_mark") == "!"
        assert not started

        # A server's own folder isn't a copy to make another from, with a copy remembered or not.
        setup.query_one("#setup_source_row", tui_server_setup.Choice).value = app.eq_path
        create.press()
        await _until(pilot, lambda: error.region.y == setup.query_one("#setup_source_row").region.bottom)
        assert "isn't a clean copy" in str(error.render())
        assert _text(setup, "#setup_source_row .check_mark") == "!"
        assert _text(setup, "#setup_destination_row .check_mark") == ""

        await _press(pilot, app, "#setup_back")
        await _until(pilot, lambda: not setup.making)
        assert not setup.query_one("#setup_error_row").display


async def test_moving_the_highlight_drops_a_half_filled_setup(app):
    """The list stays live while the rows are up, and another server's set-up starts from the
    two buttons. A refresh of the same server's panel leaves it as it is."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        setup.query_one("#server_make_folder", Button).press()
        await _until(pilot, lambda: setup.making)
        setup.query_one("#setup_destination_row", tui_server_setup.Choice).value = "E:/mine"
        app.query_one(tui.ServersTab)._recompute()
        await pilot.pause()
        assert setup.making and setup.query_one("#setup_destination_row", tui_server_setup.Choice).value == "E:/mine"

        await _setup_of(pilot, app, "eqmight")
        await _until(pilot, lambda: setup.query_one("#server_choices").region)
        assert not setup.making
        await _setup_of(pilot, app, "ascendant")
        assert not setup.making
        assert setup.query_one("#setup_destination_row", tui_server_setup.Choice).value.endswith("EverQuest_ascendant")


async def test_enter_on_a_server_that_isnt_set_up_goes_to_its_panel(app):
    """To the first thing to do there: a button, or the Name box of a custom server."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        servers = app.query_one("#server_list", OptionList)
        servers.focus()
        await pilot.press("enter")
        await _until(pilot, lambda: app.focused is setup.query_one("#server_use_folder"))

        await _setup_of(pilot, app, tui_server_setup.CUSTOM_SERVER_ID)
        servers.focus()
        await pilot.press("enter")
        await _until(pilot, lambda: app.focused is setup.query_one("#setup_name"))
        assert not isinstance(app.screen, ModalScreen)


async def test_a_custom_server_is_named_in_its_panel(app):
    """A Name box over the two buttons, which wait for a name. The title follows it, and the
    short name is worked out from it until it's typed over. A short name that's taken says so
    under its row."""
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, tui_server_setup.CUSTOM_SERVER_ID)
        parts = ("setup_name_row", "setup_slug_row", "setup_patcher_row", "setup_patcher_url_row",
                 "setup_patcher_exe_row", "server_choices", "setup_confirm")
        name, buttons = setup.query_one("#setup_name", Input), list(setup.query("#server_choices Button"))
        slug = setup.query_one("#setup_slug_row", tui_server_setup.Choice)
        error, line = setup.query_one("#setup_error", Label), setup.query_one("#setup_error_row")
        assert _shown(setup, *parts) == ["setup_name_row", "server_choices"]
        assert name.placeholder == "e.g. The Grind"
        assert all(button.disabled for button in buttons)

        name.focus()
        await pilot.press(*"The Grind")
        await _until(pilot, lambda: _text(app, "#server_title") == "THE GRIND" and slug.region)
        assert _shown(setup, *parts) == ["setup_name_row", "setup_slug_row", "setup_patcher_row", "server_choices"]
        assert (slug.value, _text(setup, "#setup_patcher_status")) == ("thegrind", "None")
        assert not any(button.disabled for button in buttons)

        # The app's own custom server has this one.
        name.value = "Takp"
        await _until(pilot, lambda: error.region)
        assert str(error.render()) == "Server name 'takp' is already in use on RoF2."
        assert error.region.y == slug.region.bottom
        assert _text(setup, "#setup_slug_row .check_mark") == "!"
        assert all(button.disabled for button in buttons)

        # Typed over, the short name stops following the name.
        slug.query_one(Button).press()
        await _until(pilot, lambda: app.focused is slug.query_one(Input))
        slug.query_one(Input).value = "takp2"
        await pilot.press("enter")
        await _until(pilot, lambda: not line.display and not buttons[0].disabled)
        name.value = "Takp Two"
        await _until(pilot, lambda: _text(app, "#server_title") == "TAKP TWO")
        assert slug.value == "takp2"

        # Nothing chosen is the row's own "Not chosen", with no line under it.
        name.value = "!!!"
        slug.value = ""
        await _until(pilot, lambda: all(button.disabled for button in buttons))
        assert (_text(setup, "#setup_slug"), slug.query_one(Button).label.plain) == ("Not chosen", "Choose")
        assert not line.display


async def test_a_custom_server_gets_its_patcher_and_a_folder(app):
    """Add opens the link and file-name boxes, which are checked when a button is pressed. The
    server is added and not switched to, so the highlight goes to its new row."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, tui_server_setup.CUSTOM_SERVER_ID)
        setup.query_one("#setup_name", Input).value = "The Grind"
        await _until(pilot, lambda: setup.query_one("#setup_patcher_row").region)
        await _press(pilot, app, "#setup_patcher_add")
        link, exe = setup.query_one("#setup_patcher_url", Input), setup.query_one("#setup_patcher_exe", Input)
        await _until(pilot, lambda: app.focused is link and link.region)
        assert _shown(setup, "setup_patcher_row", "setup_patcher_url_row", "setup_patcher_exe_row") == [
            "setup_patcher_url_row", "setup_patcher_exe_row"]
        link.value = "https://thegrind.example/patcher.zip"

        error, use = setup.query_one("#setup_error", Label), setup.query_one("#server_use_folder", Button)
        use.press()
        await _until(pilot, lambda: error.region)
        assert str(error.render()) == "Add the patcher's file name too, like ThePatcher.exe."
        assert error.region.y == setup.query_one("#setup_patcher_exe_row").region.bottom
        assert _text(setup, "#setup_patcher_exe_row .check_mark") == "!"
        assert not isinstance(app.screen, ModalScreen)

        exe.value = "GrindPatcher.exe"
        use.press()
        await _until(pilot, lambda: isinstance(app.screen, tui_modals.FolderPicker))
        assert app.screen.query_one("Dialog").border_title == "The Grind's EverQuest folder"
        app.screen.dismiss(Path(app.eq_path))
        servers = app.query_one("#server_list", OptionList)
        await _until(pilot, lambda: servers.highlighted_option.id == "thegrind")
        await pilot.pause()
        assert tui.servers.list_servers("EMU")["thegrind"] == {
            "label": "The Grind", "opt_in": True, "eqpath": app.eq_path,
            "patcher_url": "https://thegrind.example/patcher.zip", "patcher_exe": "GrindPatcher.exe"}
        assert app.active_server is None and "The Grind added." in app.toasts
        assert app.query_one("#server_switch", Button).label.plain == "Switch to The Grind"
        await _until(pilot, lambda: not setup.region)
        assert _text(app, "#server_title") == "THE GRIND"

        # The next custom server starts blank.
        await _setup_of(pilot, app, tui_server_setup.CUSTOM_SERVER_ID)
        assert _text(app, "#server_title") == "NEW SERVER"
        assert (setup.label, link.value, exe.value) == ("", "", "")
        assert not setup.has_class("-patcher") and not setup.has_class("-named")


async def test_a_custom_server_made_from_the_copy_has_its_rows_in_order(app):
    """The name and short name, the copy and the new folder, the patcher, then Create the
    folder. Its patcher rows stand in for the sentence about what follows."""
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, tui_server_setup.CUSTOM_SERVER_ID)
        setup.query_one("#setup_name", Input).value = "The Grind"
        await _until(pilot, lambda: not setup.query_one("#server_make_folder", Button).disabled)
        await _press(pilot, app, "#server_make_folder")

        def rows():
            return [row.id for row in setup.children if row.region]  # as they are down the panel

        await _until(pilot, lambda: "setup_confirm" in rows())
        assert rows() == ["setup_name_row", "setup_slug_row", "setup_source_row", "setup_destination_row",
                          "setup_patcher_row", "setup_confirm"]
        assert setup.query_one("#setup_destination", FolderValue).path.endswith("EverQuest_thegrind")
        assert _text(app, "#server_about") == "Name it, then give it an EverQuest folder."

        setup.query_one("#setup_patcher_add", Button).press()
        await _until(pilot, lambda: "setup_patcher_url_row" in rows())
        assert rows()[-3:] == ["setup_patcher_url_row", "setup_patcher_exe_row", "setup_confirm"]


def _to_add(*yours):
    """The servers the list offers to add: the ones redfetch knows that aren't yours, then a custom one."""
    known = sorted(slug for slug in tui.servers.list_servers("EMU") if slug not in yours)
    return [*known, tui_server_setup.CUSTOM_SERVER_ID]


async def test_add_swaps_a_small_list_to_the_servers_to_add(app, archive):
    """Under its own column the list has no room for them, so Add swaps it to them, the heading
    says so, and the button swaps it back. So does a switch, which is to one of yours. The rows
    a folder is made from fit under it, with no sentence."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "servers"
        await pilot.pause()
        tab = app.query_one(tui.ServersTab)
        servers, add = tab.query_one("#server_list", OptionList), tab.query_one("#server_add", Button)
        yours, to_add = [tui.BARE_SETUP_ID, "takp"], _to_add("takp")
        assert [option.id for option in servers.options] == yours
        assert (_text(tab, ".servers_heading"), add.label.plain) == ("YOUR SERVERS", "\uff0b Add")

        add.press()
        await _until(pilot, lambda: _text(tab, ".servers_heading") == "ADD A SERVER")
        assert add.label.plain == "\u2039 Your servers"
        assert [option.id for option in servers.options] == to_add
        assert servers.highlighted_option.id == to_add[0] and app.focused is servers
        assert (_text(app, "#server_title"), _text(app, "#server_chip")) == (
            tui.servers.server_label(to_add[0], "EMU").upper(), " Not set up ")

        setup = tab.query_one(tui_server_setup.ServerSetup)
        tui.provision.set_clean_source(str(archive))
        setup.query_one("#server_make_folder", Button).press()
        await _until(pilot, lambda: setup.query_one("#setup_confirm").region)
        await pilot.pause()
        assert _shown(setup, "setup_source_row", "setup_destination_row", "setup_note", "setup_confirm") == [
            "setup_source_row", "setup_destination_row", "setup_confirm"]
        assert (tab.max_scroll_x, tab.max_scroll_y) == (0, 0)

        add.press()
        await _until(pilot, lambda: _text(tab, ".servers_heading") == "YOUR SERVERS")
        assert [option.id for option in servers.options] == yours and add.label.plain == "\uff0b Add"

        add.press()
        await _until(pilot, lambda: _text(tab, ".servers_heading") == "ADD A SERVER")
        app.switch_active_server("takp")  # as the header's dropdown does
        await _until(pilot, lambda: _text(tab, ".servers_heading") == "YOUR SERVERS")
        assert [option.id for option in servers.options] == yours and servers.highlighted_option.id == "takp"

        # A window with a column for the list has both groups in it, and no Add.
        add.press()
        await _until(pilot, lambda: servers.option_count == len(to_add))
        await pilot.resize_terminal(120, 30)
        await _until(pilot, lambda: servers.option_count == len(yours) + 1 + len(to_add))  # and a heading
        assert _text(tab, ".servers_heading") == "YOUR SERVERS" and not add.region


async def test_the_switch_button_switches_to_the_highlighted_server(app):
    """Where it lands, the highlight is on the server you're on, so the button has gone."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        server_list = app.query_one("#server_list", OptionList)
        server_list.highlighted = server_list.get_option_index("takp")
        await pilot.pause()
        app.query_one("#server_switch", Button).press()
        await _until(pilot, lambda: app.active_server == "takp")
        await pilot.pause()
        assert server_list.highlighted_option.id == "takp"
        assert _text(app, "#server_chip") == " ● Playing here "
        assert not app.query_one("#server_switch").region


async def test_renaming_a_server_keeps_the_panel_on_it(app):
    """One you aren't playing used to hand the panel to the one you are."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "servers"
        servers = app.query_one("#server_list", OptionList)
        servers.highlighted = servers.get_option_index("takp")
        await pilot.pause()
        await _press(pilot, app, "#server_rename")
        await _until(pilot, lambda: app.screen.query("#rename_confirm"))  # the dialog, with its buttons in
        app.screen.query_one("#rename_slug", Input).value = "takp2"
        app.screen.query_one("#rename_confirm", Button).press()
        await _until(pilot, lambda: "Server 'takp' renamed to 'takp2'." in app.toasts)
        await pilot.pause()
        assert servers.highlighted_option.id == "takp2"
        assert _text(app, "#server_title") == "PEQ [TAKP]"


async def test_shrinking_the_window_keeps_a_half_filled_setup(app):
    """Under the panel the list has your servers or the ones to add. A window dragged narrower
    went back to yours, and the form for a new one was emptied."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, tui_server_setup.CUSTOM_SERVER_ID)
        setup.query_one("#setup_name", Input).value = "The Grind"
        tab = app.query_one(tui.ServersTab)
        servers = tab.query_one("#server_list", OptionList)
        for size, stacked, heading in (((64, 30), True, "ADD A SERVER"), ((120, 30), False, "YOUR SERVERS")):
            await pilot.resize_terminal(*size)
            await _until(pilot, lambda: tab.has_class("-stacked") is stacked)
            await pilot.pause()
            assert servers.highlighted_option.id == tui_server_setup.CUSTOM_SERVER_ID
            assert (setup.label, _text(tab, ".servers_heading")) == ("The Grind", heading)


@pytest.mark.parametrize("size", [(120, 30), (64, 30)])
async def test_a_setup_that_fails_goes_back_to_its_form(app, monkeypatch, archive, size):
    """A custom server isn't in the list until it's made, so when its setup failed or was
    cancelled the highlight went to the server you're on, and what was typed went with it."""
    monkeypatch.setattr(tui.provision, "provision", AsyncMock(
        side_effect=tui.provision.ProvisionError("The copy has no eqgame.exe.")))

    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        tui.provision.set_clean_source(str(archive))
        app.query_one(TabbedContent).active = "servers"
        tab = app.query_one(tui.ServersTab)
        await pilot.pause()
        if tab.has_class("-stacked"):
            await _press(pilot, app, "#server_add")
        setup = await _setup_of(pilot, app, tui_server_setup.CUSTOM_SERVER_ID)
        setup.query_one("#setup_name", Input).value = "The Grind"
        await _until(pilot, lambda: not setup.query_one("#server_make_folder", Button).disabled)
        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.query_one("#setup_create").region)
        await _press(pilot, app, "#setup_create")
        await _until(pilot, lambda: "The copy has no eqgame.exe." in app.toasts)
        await pilot.pause()
        assert tab.query_one("#server_list", OptionList).highlighted_option.id == tui_server_setup.CUSTOM_SERVER_ID
        assert (setup.label, setup.making) == ("The Grind", True)
        assert setup.query_one("#setup_slug_row", tui_server_setup.Choice).value == "thegrind"
        assert setup.query_one("#setup_create").region


async def test_the_rof2_copy_is_the_same_on_servers_and_settings(app, tmp_path, monkeypatch, archive):
    """Each tab kept the copy it first showed after the other one changed it."""
    first, second = archive, tmp_path / "Other.zip"
    second.write_bytes(b"PK")
    monkeypatch.setattr(tui_server_setup, "pick_clean_source", AsyncMock(return_value=str(first)))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        tabs = app.query_one(TabbedContent)
        tabs.active = "settings"
        await pilot.pause()
        on_settings = app.query_one("#clean_source", FolderValue)
        assert on_settings.path == ""

        setup = await _setup_of(pilot, app, "ascendant")
        await _press(pilot, app, "#server_make_folder")
        on_servers = setup.query_one("#setup_source", FolderValue)
        await _press(pilot, app, "#setup_source_change")
        await _until(pilot, lambda: on_servers.path == str(first))
        tabs.active = "settings"
        await _until(pilot, lambda: on_settings.path == str(first))

        app.set_clean_source(str(second))
        tabs.active = "servers"
        await _until(pilot, lambda: on_servers.path == str(second))


async def test_changing_the_rof2_copy_asks_file_or_folder_then_opens_that_picker(app, archive):
    """Two dialogs in a row, each waited on by the worker that Change starts."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "settings"
        await pilot.pause()
        row = app.query_one("#clean_source", FolderValue)

        await _press(pilot, app, "#select_clean_source")
        await _until(pilot, lambda: app.screen.query("#source_file"))  # the question, once it's built
        app.screen.query_one("#source_file", Button).press()
        await _until(pilot, lambda: isinstance(app.screen, FileOpen))
        await pilot.pause()  # built too: closed while its filter dropdown mounts, the picker raises
        app.screen.dismiss(archive)
        await _until(pilot, lambda: row.path == str(archive))
        assert tui.provision.clean_source() == str(archive)

        # Escape at the question opens no picker and changes nothing.
        await _press(pilot, app, "#select_clean_source")
        await _until(pilot, lambda: app.screen.query("#source_file"))
        await pilot.press("escape")
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        assert row.path == tui.provision.clean_source() == str(archive)


# --- the old console ----------------------------------------------------------

LOOKS_BETTER = "redfetch looks better in Windows Terminal"
GUIDE = "https://www.redguides.com/community/threads/redfetch.92998/post-634938"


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


# --- looks --------------------------------------------------------------------


async def test_the_header_names_the_client_and_server(app):
    """A button for each client, the one in use filled in, and the server's dropdown beside
    them. They're on screen whichever tab is open, so the title needs no subtitle. A busy app
    locks them, as it does ^s."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        switch, server = app.query_one("#client_switch"), app.query_one("#server_select", Select)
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


@pytest.mark.parametrize("size", [(40, 10), (64, 18), (80, 24), (115, 30)])
async def test_the_card_fits_its_window(app, size):
    """Every row shows whole, with nothing to scroll. 64x18 is the size it was drawn for, and
    there's no row to spare there, or at 40x10, which says it in fewer words and has no room
    for the name line. The sentence with a count names the client the button is about to update."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.username = "A_Really_Quite_Long_Username"
        app.is_level_2 = True
        tiny = size == (40, 10)
        rows = ["#fetch_sentence", "#fetch_detail", "#update_watched", "#auto_run_vvmq"]
        if not tiny:
            rows.append("#account_label")
        for count in (3, 12):
            app.update_count = count
            await pilot.pause()
            assert _card(app)[0] == f"{count} updates ready for RoF2"
            for row in rows:
                widget = app.query_one(row)
                assert app.screen.region.contains_region(widget.region), row
                assert widget.content_size.width >= widget.render().cell_length, row
        assert app.query_one("#fetch_scroll").max_scroll_y == 0
        assert app.query_one("#fetch_account").display is not tiny
        if tiny:
            assert app.query_one("#auto_run_vvmq", Checkbox).label.plain == "Start VV MQ when it's done"
        if size[1] <= 18:
            assert app.query_one(rows[-1]).region.bottom == app.query_one(Footer).region.y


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


@pytest.mark.parametrize("size, layout, tabs", [
    ((64, 18), "card", "Fetch|Log|Shortcuts|Servers|Settings"),
    ((64, 40), "stack", "Fetch|Log|Servers|Settings"),
    ((94, 25), "columns", "Fetch|Log|Servers|Settings"),
    ((120, 30), "columns", "Fetch|Log|Servers|Settings"),
    ((160, 45), "full", "Fetch|Servers|Settings"),
])
async def test_a_bigger_window_adds_to_fetch(app, size, layout, tabs):
    """The count drawn big, the box for one resource and the shortcuts, with nothing cut off
    and nothing to scroll. Under the card the shortcuts are in two columns. Beside it they are
    one, and the card and the column are in the middle as a pair. A tab has no purpose once
    Fetch shows its content. The box is there from a 20-row window, at any width, and the
    palette offers to update one resource only where it is."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.username = "Redbot"
        app.is_level_2 = True
        app.update_count = 3
        await pilot.pause()
        more = layout != "card"
        # The pause takes a process starved by a busy PC for an idle one, and ends before the
        # layout has settled.
        await _until(pilot, lambda: bool(app.query_one("#fetch_digits").region) is more)
        assert (app.fetch_layout, _tabs(app)) == (layout, tabs)
        assert _card(app)[0] == "3 updates ready for RoF2"
        assert app.query_one("#fetch_digits").display is more
        assert app.query_one("#fetch_single").display is (size[1] >= 20)  # by the height alone
        commands = [command.title for command in app.get_system_commands(app.screen)]
        assert ("Update one resource" in commands) is (size[1] >= 20)
        assert app.query_one("#fetch_more").display is more
        fetch = app.query_one("#fetch_scroll")
        assert (fetch.max_scroll_x, fetch.max_scroll_y) == (0, 0)
        if not more:
            return

        sentence = app.query_one("#fetch_sentence").region
        assert sentence.y == app.query_one("#fetch_digits").region.bottom
        assert app.query_one("#update_watched").region.y == sentence.bottom + 1
        shortcuts = [button for button in app.query("#fetch_shortcuts Button") if button.display]
        assert len(shortcuts) > 10
        for widget in (*app.query("#fetch_more Label"), *shortcuts):
            if not widget.region:
                continue
            assert app.screen.region.contains_region(widget.region), widget
            text = widget.label if isinstance(widget, Button) else widget.render()
            assert widget.content_size.width >= text.cell_length, text
        card, column = app.query_one("#fetch_card").region, app.query_one("#fetch_more").region
        rows = app.query_one("#fetch_shortcuts").region
        room = app.query_one("#fetch_top").region
        if layout == "stack":
            assert (column.x, column.width) == (card.x, card.width) and column.y > card.bottom
        else:
            assert column.x > card.right
            assert abs((card.x - room.x) - (room.right - column.right)) <= 1
        assert (rows.x, rows.y, rows.width) == (column.x, column.y, column.width)
        assert app.query_one("#fetch_shortcuts").has_class("-stacked") is (layout != "stack")


async def test_resizing_moves_things_without_rebuilding_them(app, monkeypatch):
    """Crossing a size hides and shows what's already there, so what was typed and an update
    under way survive it. Whoever was on the Shortcuts tab is taken to them on Fetch.

    The update is a real one, held part way while the window goes through each of the five
    sizes it was drawn at. At every one the card, the button's fill, both logs and the lock
    on Settings tell the same story, and what the sync reports in the smallest window
    is there in the next. Then it finishes as it would have."""
    hold = asyncio.Event()

    async def run(self, resource_ids=None):
        for event in (("total", 3, None), ("start", "1", NAMES[0]), ("done", "1", "downloaded"),
                      ("start", "2", NAMES[1])):
            self._show_sync_progress(event)
        print("needle")
        await hold.wait()
        return UPDATED

    monkeypatch.setattr(tui.Redfetch, "run_synchronization", run)

    def filled(button):
        """How many cells the fill has reached, which is the same on each of the button's rows."""
        reached = set()
        for y in range(button.size.height):
            row = _cells(button.render_line(y))
            reached.add(sum(style.bgcolor != row[-1][1].bgcolor for _, style in row))
        assert len(reached) == 1, reached
        return reached.pop()

    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tabs = app.query_one(TabbedContent)
        box, button = app.query_one("#resource_id_input", Input), app.query_one("#update_watched")
        logs = list(app.query(tui.PrintCapturingLog))
        app.update_count = 3
        tabs.active = "shortcuts"
        box.value = "123"
        app.handle_update_watched()
        await _until(pilot, lambda: app.progress_total)

        async def resize(width, height, layout, done, under_way):
            await pilot.resize_terminal(width, height)
            await _until(pilot, lambda: app.size == (width, height) and app.fetch_layout == layout)
            await pilot.pause()
            assert tabs.active == "fetch"
            assert ("Shortcuts" in _tabs(app)) is (layout == "card")
            assert app.query_one("#resource_id_input") is box and box.value == "123"
            assert app.query_one("#update_watched") is button

            assert any(worker.group == "update_group" and worker.is_running for worker in app.workers)
            assert _card(app) == (
                f"Updating {done + 1} of 3", under_way, f"{100 * done // 3}%", "Stop 🛑")
            assert filled(button) == round(button.size.width * done / 3)
            assert all("needle" in log.lines for log in logs)
            assert bool(app.query_one("#log_band").region) is (layout == "full")
            assert app.query_one("#settings_locked").display
            assert _text(app, "#settings_locked") == "Locked while an update runs."

        second = (1, NAMES[1])
        await resize(120, 30, "columns", *second)
        await resize(40, 10, "card", *second)
        for event in (("done", "2", "downloaded"), ("start", "3", NAMES[2])):
            app._show_sync_progress(event)
        third = (2, NAMES[2])
        await resize(64, 40, "stack", *third)
        await resize(160, 45, "full", *third)
        await resize(64, 18, "card", *third)

        hold.set()
        await _until(pilot, lambda: not app.is_updating)
        await pilot.pause()
        assert _card(app)[0] == "Everything is up to date" and button.progress is None
        assert not app.query_one("#settings_locked").display and box.value == "123"


async def test_resizing_keeps_a_server_setup_in_view(app):
    """The list dims and names the server being set up, among yours, and the panel is that
    server's: the step it's on, a bar and Cancel. They are the same widgets at every size,
    beside the list or under it, so a window dragged across a size mid-setup still says how far
    it is. Cancel works until the folder has landed."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 60)
        await _press(pilot, app, "#server_add")
        await _setup_of(pilot, app, "ascendant")  # the form a setup starts from
        app.provision_label, app.provision_slug = "Ascendant", "ascendant"
        app.provision_cancellable = app.provision_running = True
        tab.show_provision_progress("Installing the Ascendant patcher", 0.8)
        await pilot.pause()
        servers = tab.query_one("#server_list", OptionList)
        bar, cancel = tab.query_one("#provision_progress"), tab.query_one("#provision_cancel", Button)
        # The small list was on the servers to add. One being set up is among yours.
        assert [option.id for option in servers.options] == [tui.BARE_SETUP_ID, "ascendant", "lazarus", "takp"]
        assert servers.disabled and _text(tab, ".servers_heading") == "YOUR SERVERS"
        prompt = servers.highlighted_option.prompt.plain
        assert prompt.startswith("\u25cb Ascendant ") and prompt.endswith(" setting up ")
        assert not _shown(tab, "server_rows", "server_switch", "server_foot")
        for width, height in ((120, 30), (40, 10), (64, 40), (160, 45), (64, 18)):
            await pilot.resize_terminal(width, height)
            await _until(pilot, lambda: app.size == (width, height) and tab.size.width == width - (
                4 if width == 40 else 8))
            await pilot.pause()
            assert app.query_one(TabbedContent).active == "servers"
            assert tab.query_one("#provision_progress") is bar and bar.progress == 0.8
            assert tab.query_one("#provision_cancel") is cancel and not cancel.is_disabled
            assert _text(app, "#provision_status") == "Installing the Ascendant patcher"
            assert (_text(app, "#server_title"), _text(app, "#server_chip")) == ("ASCENDANT", " Setting up ")
            assert servers.highlighted_option.id == "ascendant"
            assert not tab.query_one("#server_rows").region
            assert tab.max_scroll_x == 0
            if height > 10:  # the smallest window scrolls down to it
                for part in (bar, cancel, tab.query_one("#provision_status")):
                    assert app.screen.region.contains_region(part.region), part

        # Past the move the setup finishes whatever happens, so there's nothing left to stop.
        app.provision_cancellable = False
        await pilot.pause()
        assert cancel.disabled

        # Nothing was made, so it's back on the form.
        app.provision_running = False
        await pilot.pause()
        assert tab.query_one("#server_choices").region and not tab.query_one("#server_provision").region
        assert (_text(app, "#server_title"), _text(tab, ".servers_heading")) == ("ASCENDANT", "ADD A SERVER")


async def test_the_help_panel_takes_the_room_back(app):
    """It's the room a tab has that counts, not the window: with the panel open beside the tabs,
    the shortcuts go back to their own. The box for one resource stays, since the card still has
    the height for it."""
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert (app.fetch_layout, "Shortcuts" in _tabs(app)) == ("columns", False)
        app.action_show_help_panel()
        await _until(pilot, lambda: app.fetch_layout == "card")
        await pilot.pause()
        assert "Shortcuts" in _tabs(app)
        assert not app.query_one("#fetch_more").display
        assert app.query_one("#fetch_single").region
        fetch = app.query_one("#fetch_scroll")
        assert (fetch.max_scroll_x, fetch.max_scroll_y) == (0, 0)


@pytest.mark.parametrize("size, log", [((120, 30), "#log_panel"), ((160, 45), "#log_band")])
async def test_the_failure_line_goes_to_the_log_thats_showing(app, size, log):
    """Where the log is under the card its tab is hidden, and the line still sent you there."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.watched_flash = "error"
        await pilot.pause()
        assert _card(app)[1] == "The log says which."
        await pilot.click("#fetch_detail", offset=(5, 0))  # on "log"
        await _until(pilot, lambda: app.focused is app.query_one(f"{log} #log_search"))
        assert app.query_one(TabbedContent).active == ("fetch" if log == "#log_band" else "log")


async def test_changing_what_there_is_to_fetch_forgets_the_count(app, tmp_path, monkeypatch):
    """With maps just turned on, a folder changed or the download cache cleared, the card went
    on saying "Everything is up to date" and the big button started MacroQuest."""
    monkeypatch.setattr(tui.store, "reset_download_dates_async", AsyncMock())
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "settings"
        await pilot.pause()
        changes = [app.query_one(f"#{switch}", Switch).toggle
                   for switch in ("navmesh", "ui_downloads", "staff_picks")]
        changes.append(lambda: setattr(app.query_one("#eq_maps", Select), "value", "all"))
        changes.append(app.action_reset_downloads)
        changes.append(lambda: app.set_vvmq_path(str(tmp_path)))
        changes.append(lambda: app.set_vvmq_path(""))  # what Default does
        changes.append(lambda: app.set_dl_path(str(tmp_path / "EQ")))
        changes.append(lambda: app.set_eq_path(app.eq_path))
        changes.append(lambda: setattr(app, "current_env", "LIVE"))  # where MySEQ is
        changes.append(app.query_one("#myseq", Switch).toggle)
        for change in changes:
            app.update_count, app.nothing_installed = 0, True
            change()
            await _until(pilot, lambda: app.update_count is None and not app.is_updating)
            assert not app.nothing_installed, change
        assert _card(app)[0] == "Ready to update"

        # Background updates change when an update runs, not what it fetches.
        app.update_count = 0
        app.query_one("#auto_update", Switch).toggle()
        await pilot.pause()
        assert app.update_count == 0


@pytest.mark.skipif(sys.platform != "win32", reason="redfetch only starts MacroQuest on Windows")
async def test_up_to_date_offers_to_start_macroquest(app, monkeypatch):
    """With nothing waiting, the big button starts Very Vanilla MQ instead, and says what
    comes with it. Updating anyway is still one press away."""
    ran, updated = [], []
    monkeypatch.setattr(tui.Redfetch, "run_target", lambda self, runnable: ran.append(runnable.key))
    monkeypatch.setattr(tui.Redfetch, "handle_update_watched", lambda self: updated.append(True))
    config.update_setting(["POST_UPDATE_LAUNCH", "targets"], ["eqbcs", "myseq"], env="EMU")
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        big, anyway = app.query_one("#update_watched", Button), app.query_one("#update_anyway", Button)
        app.update_count = 0
        await pilot.pause()
        assert (big.label.plain, big.variant, anyway.display) == ("Update 🍦", "default", False)

        mq_folder = Path(tui.utils.get_vvmq_path())
        mq_folder.mkdir(parents=True)
        (mq_folder / "MacroQuest.exe").write_bytes(b"MZ")
        app.update_count = None
        app.update_count = 0
        await pilot.pause()
        assert (big.label.plain, big.variant) == ("Start Very Vanilla MQ 🍦", "success")
        assert _text(app, "#also_starts") == "Also starts EQBCS and MySEQ."
        assert anyway.display and not app.query_one("#auto_run_vvmq").display

        await pilot.click("#update_watched")
        await pilot.click("#update_anyway")
        await pilot.pause()
        assert (ran, updated) == (["vvmq"], [True])

        app.update_count = 2
        await pilot.pause()
        assert (big.label.plain, big.variant) == ("Update 🍦", "primary")
        assert app.query_one("#auto_run_vvmq").display and not anyway.display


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
        assert box.content == app.query_one("#post_update_launch").tooltip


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


@pytest.mark.parametrize("theme", ["textual-dark", "solarized-light", "dracula"])
async def test_the_glow_never_flips_the_buttons_text(app, theme):
    """Textual picks black or white text by the background, so lightening a blue button
    partway turned its white text black."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.animation_level = "full"
        app.theme = theme
        app.update_count = 3
        await pilot.pause()
        button = app.query_one("#update_watched", Button)
        tab = app.query_one(tui.FetchTab)
        texts, backgrounds = set(), set()
        for _ in range(50):
            tab._pulse_update_button()
            _, _, background, text = button.colors
            texts.add(text.brightness > 0.5)
            backgrounds.add(background)
        assert len(backgrounds) > 10
        assert len(texts) == 1

        # It's only for updates that are waiting, in a window you're looking at.
        for attr, value in (("app_focus", False), ("is_updating", True), ("update_count", 0)):
            before = getattr(app, attr)
            tab._pulse_update_button()
            assert button.styles.background_tint.a
            setattr(app, attr, value)
            tab._pulse_update_button()
            assert not button.styles.background_tint.a, attr
            setattr(app, attr, before)


def _cells(strip):
    """A rendered line as one (character, style) for each cell."""
    return [(char, segment.style) for segment in strip for char in segment.text
            for _ in range(cell_len(char))]


async def test_the_button_fills_as_the_update_goes(app, monkeypatch):
    """The big button is the progress bar. The fill takes all of its rows, bevel included, in
    one calm colour: the theme's primary, as the bar on Servers is. The label on it is in the
    colour Textual picks for text on that background."""
    finish = _sync_returns(monkeypatch, UPDATED)  # one of its two is done
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        button = app.query_one("#update_watched", Button)
        app.update_count = 5
        await pilot.pause()
        assert button.progress is None

        app.handle_update_watched()
        await _until(pilot, lambda: app.progress_total)
        await pilot.pause()
        assert button.progress == 0.5
        assert _card(app)[2:] == ("50%", "Stop 🛑")
        fill, half = Color.parse(app.theme_variables["primary"]), button.size.width // 2
        for y in range(button.size.height):
            row = _cells(button.render_line(y))
            ground = row[-1][1].bgcolor
            assert [style.bgcolor != ground for _, style in row] == [True] * half + [False] * (len(row) - half)
            # What the fill hasn't reached is the button as Textual draws it.
            assert row[half:] == _cells(Button.render_line(button, y))[half:]
            assert {style.bgcolor for _, style in row[:half]} == {fill.rich_color}
        label = _cells(button.render_line(button.size.height // 2))
        text = "".join(char for char, _ in label)
        assert text.split() == ["Stop", "🛑🛑"]  # two cells wide
        stop = slice(text.index("Stop"), text.index("Stop") + 4)
        assert stop.stop <= half  # on the fill
        ink = (fill + fill.get_contrast_text()).rich_color
        assert all(style.color == ink for _, style in label[stop])

        finish.set()
        await _until(pilot, lambda: not app.is_updating)
        await pilot.pause()
        assert button.progress is None


@pytest.mark.parametrize("label, named", [("", "PEQ [TAKP]"), ("Somewhere [New]", "Somewhere [New]")])
async def test_fetch_names_the_server_being_set_up(app, monkeypatch, label, named):
    """As drawn. The Add dialog sends no name for a server redfetch knows, so the list gives it."""
    ready = asyncio.Event()

    async def provision(slug, **kwargs):
        await ready.wait()
        return SimpleNamespace(notices=[])

    monkeypatch.setattr(tui.provision, "provision", provision)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.provision_server({
            "slug": "takp", "label": label, "source": "D:/rof2.zip", "destination": "D:/EQ",
            "patcher_url": "", "patcher_exe": ""})
        await _until(pilot, lambda: app.provision_running)
        await pilot.pause()
        assert _card(app)[:2] == (
            f"Setting up {named}", "Wait for the server setup on Servers to finish.")
        assert app.query_one("#update_watched", Button).disabled
        ready.set()
        await _until(pilot, lambda: not app.provision_running)


@pytest.mark.parametrize("size, patch, interface, nothing, setup", [
    ((40, 10), "VV MQ is down for the patch 💔", "Stop it with Ctrl+R to update here.",
     "Turn on maps, or watch a UI.", "Wait for it to finish on Servers."),
    ((64, 18), "Very Vanilla MQ is down for the patch 💔",
     "Update from redguides.com, or stop it with Ctrl+R.",
     "Turn on maps in Settings, or watch a UI on RedGuides.",
     "Wait for the server setup on Servers to finish."),
])
async def test_a_narrow_card_says_it_in_fewer_words(app, size, patch, interface, nothing, setup):
    """Four lines were drawn at 64 wide and are longer than the 36 cells the card has at 40.
    Cut short, two of them lost the link they end on."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        async def card(**state):
            for attr, value in state.items():
                setattr(app, attr, value)
            await pilot.pause()
            sentence, detail, *_ = _card(app)
            assert max(cell_len(sentence), cell_len(detail)) <= app.query_one("#fetch_card").size.width
            for attr in state:
                setattr(app, attr, False)
            return sentence, detail

        assert (await card(mq_down=True))[0] == patch
        assert (await card(interface_running=True))[1] == interface
        app.update_count = 0
        assert (await card(nothing_installed=True))[1] == nothing
        assert (await card(provision_running=True))[1] == setup


# --- dialogs ------------------------------------------------------------------


def _delete_dialog():
    return tui_servers.ConfirmDeleteServerScreen(
        "PEQ [TAKP]", known=False, is_active=False)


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
            r"C:\Users\Public\Daybreak Game Company\Installed Games\EverQuest", detecteq.INSTALLED, False),
        detecteq.Candidate(r"D:\Games\EverQuest", detecteq.RUNNING, False),
    ]
    return [
        tui_modals.RestartVVMQScreen, tui_modals.CloseEQScreen, tui_modals.MapsScreen,
        tui_modals.SourceTypeScreen, tui_modals.UninstallScreen,
        lambda: tui_modals.EQFolderScreen(
            "Is one of these your RoF2 EverQuest folder?", folders, can_decline=True),
        lambda: tui_servers.RenameServerScreen("takp"),
        lambda: tui_servers.ConfirmDeleteServerScreen("Project Lazarus", known=True, is_active=True),
        lambda: tui_servers.ConfirmDeleteServerScreen("PEQ [TAKP]", known=False, is_active=True),
    ]


@pytest.mark.parametrize("size, panel", [
    ((40, 10), (0, 0, 40, 10)), ((64, 18), (0, 0, 64, 18)), ((120, 30), (28, 6, 64, 18)),
])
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


async def test_every_button_action_exists(app):
    """A button whose action is misspelled does nothing when pressed, and says nothing."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        buttons = [button for button in app.query(Button) if button.action]
        assert buttons
        for button in buttons:
            target, name, _ = app._parse_action(button.action, button.parent)
            assert hasattr(target, f"action_{name}"), button.id


async def test_a_settings_switch_saves_once(app):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        for name, key in [("auto_update", "AUTO_UPDATE"), ("navmesh", "NAVMESH_DOWNLOADS"),
                          ("ui_downloads", "UI_DOWNLOADS")]:
            app.toasts.clear()
            switch = app.query_one(f"#{name}", Switch)
            wanted = not switch.value
            switch.value = wanted
            await pilot.pause()
            assert config.settings.from_env("EMU").get(key) is wanted
            assert len(app.toasts) == 1, app.toasts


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

        log.write_lines(["needle one", "hay"])
        step(tab.action_search_next)
        log.write_line("needle two")
        step(tab.action_search_next)
        step(tab.action_search_next)  # round to the top
        step(tab.action_search_prev)  # and back
        assert seen == ["needle one", "needle two", "needle one", "needle two"]


@pytest.mark.parametrize("size, home, tabs", [
    ((120, 30), "#log_panel", "Fetch|Log|Servers|Settings"),
    ((160, 45), "#log_band", "Fetch|Servers|Settings"),
])
async def test_the_log_is_on_screen_once(app, size, home, tabs):
    """Up to 120x30 the log has its tab. From 158x40 it's a band across Fetch instead, under
    everything else, and the tab is gone. Both panels take every line, so whichever one shows
    has the whole log, and ^f goes to that one."""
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


def _hint(app, tab):
    """The line over the footer, on the tabs that have one."""
    return _text(app, f"#{tab}_scroll HintLine")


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


# --- settings -----------------------------------------------------------------


async def _settings(pilot, app, right):
    """Open the Settings tab, and wait for its sections to end at this column. Where the tab
    scrolls, that takes the layout a second pass, which a pause alone doesn't always wait for."""
    app.query_one(TabbedContent).active = "settings"
    tab = app.query_one(tui.SettingsTab)
    await _until(pilot, lambda: tab.query_one("#folder_settings").region.right == right)
    await pilot.pause()
    return tab


async def test_settings_is_a_line_a_setting(app):
    """64x18: a heading for each group, then a row a setting. They scroll down and not
    sideways, and the last row over the footer is about the focused one."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tab = await _settings(pilot, app, 58)
        headings = [str(section.border_title) for section in tab.query(".settings_section")]
        assert headings == ["Folders", "Downloads", "Very Vanilla MQ", "redfetch", "Account"]
        assert tab.max_scroll_x == 0 and tab.max_scroll_y > 0

        assert _hint(app, "settings") == ""  # the tab bar has the focus
        tab.query_one("#navmesh", Switch).focus()
        await _until(pilot, lambda: _hint(app, "settings") == "Ready-made meshes for the Nav plugin")
        tab.query_one("#select_eq_path", Button).focus()
        await _until(
            pilot, lambda: _hint(app, "settings") == "The EverQuest folder, the one with eqgame.exe.")


async def test_change_opens_the_picker_where_the_folder_is(app, tmp_path):
    """There's no box to type a path in any more. The picker opens at the folder in use and
    takes a typed path; what it returns is saved and shown, and a folder that's refused
    leaves the row as it was. The picker can't empty a setting, so while Very Vanilla MQ has a
    folder that was picked, Default puts it back."""
    async def pick(pilot, change, typed):
        await pilot.click(change)
        await _until(pilot, lambda: isinstance(app.screen, tui_modals.FolderPicker))
        await pilot.pause()
        opened_at = app.screen.query_one(DirectoryNavigation).location
        app.screen.query_one(Input).value = str(typed)
        app.screen.query_one("#select", Button).press()
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        return opened_at

    async with app.run_test(size=(64, 40)) as pilot:
        await pilot.pause()
        tab = await _settings(pilot, app, 60)
        macroquest = tmp_path / "a folder with quite a long name" / "MacroQuest"
        macroquest.mkdir(parents=True)
        shown, default = tab.query_one("#vvmq_path", FolderValue), tab.query_one("#default_vvmq_path", Button)
        usual = shown.path
        assert not default.region

        opened_at = await pick(pilot, "#select_vvmq_path", macroquest)
        assert opened_at.samefile(tmp_path)  # its default folder isn't made yet, so the one above
        await _until(pilot, lambda: Path(shown.path) == macroquest.resolve())
        assert Path(tui.utils.get_vvmq_path()) == macroquest.resolve()
        assert "Very Vanilla MQ folder updated" in app.toasts
        cut = str(shown.render())
        assert cut.startswith("…") and cut.endswith("MacroQuest") and len(cut) <= shown.size.width
        assert shown.tooltip.plain == shown.path

        await _press(pilot, tab, "#default_vvmq_path")
        await _until(pilot, lambda: not default.region)
        assert shown.path == usual == tui.utils.get_vvmq_path()
        assert "Very Vanilla MQ folder back to the default" in app.toasts
        assert app.focused is tab.query_one("#select_vvmq_path")

        opened_at = await pick(pilot, "#select_eq_path", macroquest)  # no eqgame.exe in it
        assert opened_at.samefile(app.eq_path)
        await _until(pilot, lambda: any("eqgame.exe not found" in toast for toast in app.toasts))
        assert tab.query_one("#eq_path", FolderValue).path == app.eq_path == str(tmp_path / "EQ")


@pytest.mark.parametrize("width, described", [(107, False), (108, True), (120, True)])
async def test_a_wide_settings_tab_says_what_each_is_for(app, width, described):
    """From 108 wide each row has a third column for its description, and the line over the
    footer goes. It's the tab's own width that counts, so the help panel puts the line back."""
    async with app.run_test(size=(width, 40)) as pilot:
        await pilot.pause()
        app.username = "Redbot"
        app.is_level_2 = True
        tab = await _settings(pilot, app, width - 4)
        line = tab.query_one(tui_widgets.HintLine)
        about = tab.query_one("#navmesh_row .setting_about")
        assert bool(about.region) is described and bool(line.region) is not described
        assert (tab.max_scroll_x, tab.max_scroll_y) == (0, 0)
        if not described:
            return

        abouts = [label for label in tab.query(".setting_about") if label.region]
        assert len(abouts) > 6 and len({label.region.x for label in abouts}) == 1  # a column of them
        assert all(label.content_size.width >= label.render().cell_length for label in abouts)
        assert str(about.render()) == "Ready-made meshes for the Nav plugin"

        app.action_show_help_panel()
        await _until(pilot, lambda: line.region and not about.region)


async def test_a_narrow_settings_tab_shortens_and_stacks(app):
    """40 wide as drawn: shorter names in a narrower column, and no Detect, so a path keeps some
    room. What starts with MacroQuest goes under its name, and in two columns where a line
    can't hold it: RoF2 has four, and the other clients' three need 34 cells. "Custom" was cut
    to "Cust" at 40x10, where the scrollbar leaves them 32. At 64 wide the three fit beside
    the name."""
    async with app.run_test(size=(40, 40)) as pilot:
        await pilot.pause()
        tab = await _settings(pilot, app, 38)
        names = [str(row.query_one(".setting_name").render()) for row in tab.query("Setting.-folder")]
        assert names == ["EverQuest", "VV MQ", "Downloads", "RoF2 copy"]
        assert not any(button.region for button in tab.query("#detect_eq_path"))
        assert (tab.max_scroll_x, tab.max_scroll_y) == (0, 0)

        launch = tab.query_one("#post_update_launch")
        name = launch.query_one(".setting_name")

        def boxes():
            return [box.region for box in launch.query(Checkbox) if box.display]

        def rows():
            return sorted({box.y - name.region.y for box in boxes()})

        assert (len(boxes()), len({box.x for box in boxes()}), rows()) == (4, 2, [1, 2])
        assert all(tab.region.contains_region(box) for box in boxes())

        app.current_env = "LIVE"
        await _until(pilot, lambda: (len(boxes()), rows()) == (3, [1, 2]))
        assert all(tab.region.contains_region(box) for box in boxes())

        await pilot.resize_terminal(64, 40)
        await _until(pilot, lambda: rows() == [0] and boxes()[0].x > name.region.right)
        await _until(
            pilot, lambda: str(tab.query_one("#vvmq_path_row .setting_name").render()) == "Very Vanilla MQ")


async def test_settings_lock_while_redfetch_is_busy(app):
    """A banner says why, and stays put while the rows scroll under it."""
    lines = [("is_updating", "Locked while an update runs."),
             ("interface_running", "Locked while the RedGuides interface runs."),
             ("provision_running", "Locked while a server is set up.")]

    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tab = await _settings(pilot, app, 58)
        banner = tab.query_one("#settings_locked")
        sections = list(tab.query(".settings_section"))
        assert not banner.region
        for busy, line in lines:
            setattr(app, busy, True)
            await _until(pilot, lambda: banner.region)
            assert _text(app, "#settings_locked") == line
            assert [section.id for section in sections if not section.disabled] == ["account_settings"]
            assert not tab.query_one("#navmesh").focusable
            top = banner.region.y
            tab.scroll_end(animate=False)
            await _until(pilot, lambda: tab.scroll_y > 0)
            await pilot.pause()
            assert banner.region.y == top
            setattr(app, busy, False)
            await _until(pilot, lambda: not banner.region)
            assert not any(section.disabled for section in sections)


async def test_a_setting_that_cant_be_used_says_why(app, tmp_path):
    """A control that's switched off can't take the focus, so the line about the focused row
    never gets to explain it. The reason takes the control's place instead, or the
    description's where there's a column for that."""
    async with app.run_test(size=(64, 40)) as pilot:
        await pilot.pause()
        tab = await _settings(pilot, app, 60)
        maps, about = tab.query_one("#eq_maps"), tab.query_one("#maps_row .setting_about")
        assert maps.region and not about.region
        place = maps.region.x
        app.eq_path = ""
        await _until(pilot, lambda: about.region and not maps.region)
        assert maps.disabled
        assert (str(about.render()), about.region.x) == ("Needs an EverQuest folder", place)
        assert _text(app, "#myseq_row .setting_about") == "Not for this client"  # RoF2 has none

        await pilot.resize_terminal(120, 40)
        await _until(pilot, lambda: maps.region and about.region.x > maps.region.x)
        assert maps.disabled and str(about.render()) == "Needs an EverQuest folder"

        app.eq_path = str(tmp_path / "EQ")
        await _until(pilot, lambda: str(about.render()) == "Added to your EverQuest map")
        assert not maps.disabled


# --- servers ------------------------------------------------------------------


async def _servers(pilot, app, right, *, patcher=False):
    """Open the Servers tab on Project Lazarus, which has a patcher and a guide, in the folder
    the app started with. Yours are then the bare setup, Project Lazarus and PEQ [TAKP].
    The list is given its height once the tab knows its own, so this waits for the heading's
    row to end at the column it settles on."""
    folder = Path(app.eq_path)
    (folder / "eqhost.txt").write_text("[LoginServer]\nHost=login.example:5998\n")
    if patcher:
        (folder / "LazarusPatcherCLI.exe").write_bytes(b"MZ")
    tui.servers.add_server("lazarus", env="EMU", eqpath=str(folder))
    app.load_env_state()
    app.switch_active_server("lazarus")
    app.query_one(TabbedContent).active = "servers"
    tab = app.query_one(tui.ServersTab)
    await _until(pilot, lambda: tab.query_one("#server_actions").region.right == right)
    await pilot.pause()
    return tab


def _status(tab, row):
    return str(tab.query_one(f"#{row}_status", StatusValue).render())


def _marks(tab, *rows):
    return [_text(tab, f"#{row}_row .check_mark") for row in rows]


async def test_a_small_servers_tab_has_the_panel_under_the_list(app):
    """64x18: your servers with a chip each, then a panel about the highlighted one. Each of
    its rows is a mark, a name, where it stands in few words, and a button where there's
    something to do. Nothing scrolls, and the line over the footer says what Enter does to the
    highlighted server."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 60)
        servers = tab.query_one("#server_list", OptionList)
        assert [option.id for option in servers.options] == [tui.BARE_SETUP_ID, "lazarus", "takp"]
        assert servers.highlighted_option.id == "lazarus"
        playing = servers.get_option("lazarus").prompt.plain
        assert playing.startswith("\u25cf Project Lazarus ") and playing.endswith(" playing ")
        assert servers.get_option("takp").prompt.plain.endswith("  1 to do ")

        assert (_text(app, "#server_title"), _text(app, "#server_chip")) == (
            "PROJECT LAZARUS", " \u25cf Playing here ")
        assert not tab.query_one("#server_about").region and not tab.query_one("#server_switch").region
        names = ("server_eq_path", "patcher", "laa", "eqhost", "guide")
        assert _shown(tab, *(f"{row}_row" for row in names)) == [f"{row}_row" for row in names]
        assert _marks(tab, *names) == ["\u2713", "!", "!", "", ""]
        assert [_status(tab, row) for row in names[1:]] == ["Not installed", "Off", "Login server", "lazaruseq.com"]
        buttons = [button.id for button in tab.query("#server_rows Button") if button.region]
        assert buttons == ["select_server_eq_path", "server_patcher", "server_laa", "server_eqhost", "server_guide"]
        reset = tab.query_one("#server_delete", Button)
        assert reset.region and reset.label.plain == "Reset this server"
        assert not tab.query_one("#server_rename").region  # redfetch names the servers it knows
        assert (tab.max_scroll_x, tab.max_scroll_y) == (0, 0)

        # Moving along the list changes what Enter does, and what the panel is about.
        assert _hint(app, "servers") == ""  # the tab bar has the focus
        servers.focus()
        await pilot.pause()
        assert _hint(app, "servers") == "This is the active server."
        servers.highlighted = servers.get_option_index("takp")
        await _until(pilot, lambda: _hint(app, "servers") == "Enter switches to the highlighted server.")
        await pilot.pause()
        assert tab.query_one("#server_switch").region

        # A refresh mid-browse can't yank the highlight back to the active server.
        tab._recompute()
        assert servers.highlighted_option.id == "takp"


async def test_a_wide_servers_tab_has_the_panel_beside_the_list(app):
    """120x30: the list in a column of its own, with the servers to add under a heading, and
    the panel beside it. There the rows say where they stand in more words, and the panel says
    what's left to do."""
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 46, patcher=True)
        browser, panel = tab.query_one("#server_browser").region, tab.query_one("#server_panel").region
        assert panel.x >= browser.right and panel.y == browser.y
        servers, to_add = tab.query_one("#server_list", OptionList), _to_add("lazarus", "takp")
        assert [option.id for option in servers.options] == [tui.BARE_SETUP_ID, "lazarus", "takp", None, *to_add]
        assert servers.options[3].disabled and servers.options[3].prompt == "\nADD A SERVER"
        assert servers.max_scroll_y == 0  # all of them
        playing = servers.get_option("lazarus").prompt.plain
        assert playing.startswith("\u25cf Project Lazarus ") and playing.endswith(" playing ")
        assert not tab.query_one("#server_add").region and not tab.query_one(tui_widgets.HintLine).region

        assert _text(app, "#server_about") == "1 thing left to do."
        names = ("server_eq_path", "patcher", "laa", "eqhost", "guide")
        assert _marks(tab, *names) == ["\u2713", "\u2713", "!", "", ""]
        assert [_status(tab, row) for row in names[1:]] == [
            "LazarusPatcherCLI.exe", "Off: eqgame.exe is limited to 2GB",
            "Which login server EverQuest uses", "lazaruseq.com"]
        shown = [button.id for button in tab.query("#server_rows Button") if button.region]
        assert shown == ["select_server_eq_path", "server_run_patcher", "server_laa", "server_eqhost", "server_guide"]

        # Down from the last of yours steps over the heading, onto the first to add.
        servers.focus()
        await pilot.press("down", "down")
        assert servers.highlighted_option.id == to_add[0]
        assert _shown(tab, "server_switch", "server_choices") == ["server_choices"]
        await pilot.press("up")
        assert servers.highlighted_option.id == "takp"
        assert _shown(tab, "server_switch", "server_choices") == ["server_switch"]

        # The bare setup has no patcher and no guide, so it has no rows for them.
        app.switch_to_bare_setup("EMU")
        await pilot.pause()
        assert servers.highlighted_option.id == tui.BARE_SETUP_ID
        assert _text(app, "#server_title") == "ANY EMU SERVER"
        shown = [row.id for row in tab.query("#server_rows Setting") if row.region]
        assert shown == ["server_eq_path_row", "laa_row", "eqhost_row"]


@pytest.mark.parametrize("width, beside", [(113, False), (114, True)])
async def test_the_panel_goes_beside_the_list_where_its_buttons_fit(app, width, beside):
    """From 114 wide. A cell narrower and "Make one from my RoF2 copy" would wrap in its half
    of the panel, so until then the panel stays under the list."""
    async with app.run_test(size=(width, 30)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 46 if beside else width - 4)
        assert tab.has_class("-stacked") is not beside
        if beside:
            servers = tab.query_one("#server_list", OptionList)
            servers.highlighted = servers.get_option_index("ascendant")
            await pilot.pause()
            make = tab.query_one("#server_make_folder", Button)
            assert make.region.height == 3 and make.region.width >= cell_len(make.label.plain) + 2


async def test_a_small_window_keeps_the_server_list(app):
    """40x10: the heading with Add, your servers, and the top of the panel. The rest of it is a
    scroll away, under shorter names."""
    async with app.run_test(size=(40, 10)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 35)
        assert _shown(tab, "server_add", "server_list", "server_title") == ["server_add", "server_list", "server_title"]
        servers = tab.query_one("#server_list", OptionList)
        assert servers.get_option("takp").prompt.plain.startswith("\u25cb PEQ [TAKP] ")
        assert tab.max_scroll_x == 0 and tab.max_scroll_y > 0
        names = [str(name.render()) for name in tab.query("#server_rows .setting_name")]
        assert names[:3] == ["EverQuest", "Patcher", "4GB memory"]


async def test_a_custom_server_being_set_up_has_the_panel_too(app):
    """It isn't in the list until its setup is done, so the panel goes by what the app is setting up."""
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 60)
        app.provision_label, app.provision_slug = "Somewhere [New]", "somewhere"
        app.provision_cancellable = app.provision_running = True
        await pilot.pause()
        assert (_text(app, "#server_title"), _text(app, "#server_chip")) == ("SOMEWHERE [NEW]", " Setting up ")
        assert tab.query_one("#provision_cancel").region and not tab.query_one("#server_rows").region
        servers = tab.query_one("#server_list", OptionList)
        assert servers.highlighted_option.id == "somewhere"
        assert servers.highlighted_option.prompt.plain.startswith("\u25cb Somewhere [New] ")


async def test_a_finished_4gb_change_reaches_the_list(app):
    """The panel said "Ready to play." while the list still had the server at "1 to do"."""
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 46)
        servers = tab.query_one("#server_list", OptionList)
        servers.highlighted = servers.get_option_index("takp")
        await pilot.pause()
        assert servers.get_option("takp").prompt.plain.endswith(" 1 to do ")
        await _press(pilot, app, "#server_laa")
        await _until(pilot, lambda: _text(app, "#server_about") == "Ready to play.")
        assert "to do" not in servers.get_option("takp").prompt.plain
        assert servers.highlighted_option.id == "takp"


async def test_the_directx_notice_can_be_dismissed(app, monkeypatch):
    """A band over the list, with the link to Microsoft and Dismiss on its second line."""
    monkeypatch.setattr(tui.utils, "dx9_notice_wanted", lambda: True)
    dismissed = []
    monkeypatch.setattr(tui.utils, "dismiss_dx9_notice", lambda: dismissed.append(True))
    async with app.run_test(size=(64, 18)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 59)  # three more rows than 64x18 holds, so a scrollbar
        notice, link = tab.query_one("#dx9_notice").region, tab.query_one("#dx9_notice Link", Link)
        dismiss = tab.query_one("#dx9_notice Button", Button)
        assert link.url == tui.utils.DX9_INSTALLER_URL
        assert link.region.y == dismiss.region.y == notice.bottom - 1
        dismiss.press()
        await _until(pilot, lambda: not tab.query_one("#dx9_notice").region)
        assert dismissed == [True]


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
