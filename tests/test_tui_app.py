"""The whole app, mounted for real on temporary settings with the network stubbed.

test_tui_routing.py and test_tui_provision.py drive single methods with stand-ins, so
they can't see what Textual does between the pieces: workers ending, dialogs covering
the tabs, markup in toasts. Each test pins something only the running app shows.
"""
import asyncio
import sys
from textwrap import dedent
from types import SimpleNamespace

import pytest
from textual.containers import ScrollableContainer
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Checkbox, HelpPanel, Input, KeyPanel, Label, Link, Log, Markdown, OptionList,
    ProgressBar, Select, Static, Switch, TabbedContent, TabPane,
)

from redfetch import config
from redfetch import detecteq
from redfetch import listener
from redfetch import post_update
from redfetch import tui
from redfetch import tui_modals
from redfetch import tui_servers
from redfetch.sync_types import SyncOutcome
from redfetch.tui_settings import LAUNCH_HELP

from conftest import (
    LIVE_HOST, TEST_HOST, _client_folder, _eq_folder, _install_settings, _plan_with,
)
from test_laa import _eq

SIZE = (130, 55)
REAL_STARTUP_STATUS = tui.Redfetch.load_startup_status
BLOCKED, SKIPPED, DOWNLOAD = ("block", "needs_level_2"), ("skip", "already_current"), ("download", "not_installed")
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
    monkeypatch.setattr(tui.Redfetch, "load_startup_status", lambda self: None)
    monkeypatch.setattr(tui.store, "initialize_db", lambda db_name: None)

    async def mq_is_up():
        return False

    async def headers():
        return {}

    async def no_offer(outcome):
        return post_update.PendingOffer(post_update.Decision.NONE, None, None)

    monkeypatch.setattr(tui.net, "is_mq_down", mq_is_up)
    monkeypatch.setattr(tui.auth, "get_api_headers", headers)
    monkeypatch.setattr(tui.post_update, "prepare", no_offer)

    app = tui.Redfetch()
    app.animation_level = "none"
    app.toasts = []
    notify = app.notify

    def record(message, **kwargs):
        app.toasts.append(str(message))
        notify(message, **kwargs)

    app.notify = record
    return app


def _drive(app, steps, size=SIZE, **kwargs):
    """Run the app headless and hand the test a pilot."""
    async def main():
        async with app.run_test(size=size, **kwargs) as pilot:
            await pilot.pause()
            await steps(pilot)

    asyncio.run(main())


async def _until(pilot, condition):
    """Wait until condition() holds; fail the test if it never does."""
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.02)
    pytest.fail("timed out waiting for the app")


# --- workers ------------------------------------------------------------------


def _expired_login(monkeypatch):
    async def refuse():
        raise RuntimeError("Your login expired.")
    monkeypatch.setattr(tui.auth, "get_api_headers", refuse)
    return "login expired"


def _port_in_use(monkeypatch):
    async def refuse(*args):
        raise OSError("port 7734 is already in use")
    monkeypatch.setattr(listener, "run_server_async", refuse)
    return "7734"


@pytest.mark.parametrize("failure", [_expired_login, _port_in_use])
def test_an_interface_that_cant_start_is_a_toast(app, monkeypatch, failure):
    """@work closes the app on an uncaught error, so Ctrl+R used to take it down."""
    reason = failure(monkeypatch)

    async def steps(pilot):
        await pilot.press("ctrl+r")
        await _until(pilot, lambda: not app.interface_running)
        assert app.is_running
        assert any(reason in toast for toast in app.toasts)

    _drive(app, steps)


def test_stopping_the_interface_says_it_stopped(app, monkeypatch):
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

    async def steps(pilot):
        await pilot.press("ctrl+r")
        await _until(pilot, serving.is_set)
        assert app.interface_running
        app.toasts.clear()

        await pilot.press("ctrl+r")  # the same key stops it
        await _until(pilot, lambda: not app.interface_running)
        assert app.toasts == ["RedGuides Interface stopped."]

    _drive(app, steps)


def test_starting_the_interface_twice_keeps_the_first(app, monkeypatch):
    """The command palette still finds Start while it runs. A second start used to cancel
    the running server, whose cleanup then marked the interface as stopped while the new
    one served."""
    started = []

    async def serve(*args):
        started.append(args)
        await asyncio.Event().wait()

    monkeypatch.setattr(listener, "run_server_async", serve)

    async def steps(pilot):
        app.action_start_interface()
        await _until(pilot, lambda: started)
        app.action_start_interface()
        await pilot.pause(0.1)
        assert len(started) == 1
        assert app.interface_running

    _drive(app, steps)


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


def test_quitting_while_the_interface_closes_exits_cleanly(app, monkeypatch):
    """Marking the interface as stopped refreshes the footer, which raised "No screens on
    stack" when the server outlived the screens."""
    busy, closed = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(listener, "run_server_async", _slow_to_stop(busy, closed))
    asyncio.run(_quit_during(app, app.action_start_interface, busy, closed))
    assert app.return_code == 0


def test_quitting_during_a_single_update_exits_cleanly(app, monkeypatch):
    """run_sync turns the cancel into an outcome, so the worker goes on to report it. It
    looked for its button after the screens were gone, and the app exited with a traceback."""
    busy, closed = asyncio.Event(), asyncio.Event()
    stopped = SyncOutcome(success=False, status="cancelled")
    monkeypatch.setattr(tui.Redfetch, "run_synchronization", _slow_to_stop(busy, closed, stopped))

    def start():
        app.query_one("#resource_id_input", Input).value = "123"
        app.handle_update_resource_id()

    asyncio.run(_quit_during(app, start, busy, closed))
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


def test_a_finished_update_is_reported_under_a_dialog(app, monkeypatch):
    """The result used to be dropped: no toast, and the button kept advertising updates
    that were already in."""
    finish = _sync_returns(monkeypatch, UPDATED)

    async def steps(pilot):
        # What the app loaded at launch; without it the big button starts disabled.
        assert app.eq_path and app.download_folder
        assert not app.query_one("#update_watched", Button).disabled

        bar = app.query_one("#update_progress", ProgressBar)
        box = app.query_one("#resource_id_input", Input)
        assert (bar.display, box.display) == (False, True)
        app.update_count = 5
        app.handle_update_watched()
        app.push_screen(tui_modals.UninstallScreen())
        await _until(pilot, lambda: app.progress_visible)
        assert (bar.display, box.display) == (True, False)
        assert (bar.total, bar.progress) == (2, 1)
        finish.set()
        await _until(pilot, lambda: not app.is_updating)
        assert "All resources updated successfully." in app.toasts
        assert app.update_count == 0
        assert app.watched_flash == "success"
        assert (bar.display, box.display) == (False, True)

    _drive(app, steps)


def test_a_finished_single_update_is_reported_under_a_dialog(app, monkeypatch):
    finish = _sync_returns(monkeypatch, UPDATED)

    async def steps(pilot):
        box = app.query_one("#resource_id_input", Input)
        box.value = "123"
        app.handle_update_resource_id()
        app.push_screen(tui_modals.UninstallScreen())
        await pilot.pause()
        finish.set()
        await _until(pilot, lambda: not app.is_updating)
        assert "All resources updated successfully." in app.toasts
        assert app.query_one("#update_resource_id", Button).variant == "success"
        assert box.value == ""

    _drive(app, steps)


@pytest.mark.parametrize("status, flash, toast", [
    ("failed", "error", "Failed to update some resources."),
    ("busy", None, "Another update is already in progress; try again shortly."),
])
def test_an_update_that_didnt_happen_keeps_its_badge(app, monkeypatch, status, flash, toast):
    _sync_returns(monkeypatch, SyncOutcome(success=False, status=status)).set()

    async def steps(pilot):
        app.update_count = 5
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        assert toast in app.toasts
        assert (app.update_count, app.watched_flash) == (5, flash)

        # The red button is about this client's update, not the next one's.
        await pilot.press("ctrl+s")
        assert (app.update_count, app.watched_flash) == (None, None)

    _drive(app, steps)


@pytest.mark.parametrize("start", ["handle_update_watched", "handle_update_resource_id"])
def test_the_stop_button_stops_either_update(app, monkeypatch, start):
    """It offers "Stop Update" during both, but only ever stopped the watched one."""
    async def run(self, resource_ids=None):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return SyncOutcome(success=False, status="cancelled")

    monkeypatch.setattr(tui.Redfetch, "run_synchronization", run)

    async def steps(pilot):
        app.query_one("#resource_id_input", Input).value = "123"
        getattr(app, start)()
        await pilot.pause(0.1)
        app.toasts.clear()
        assert "Stop" in app.query_one("#update_watched", Button).label.plain
        await pilot.click("#update_watched")
        await _until(pilot, lambda: not app.is_updating)
        assert app.toasts == ["Update canceled."]
        assert app.watched_flash is None

    _drive(app, steps)


def test_the_interface_takes_over_the_update_buttons(app):
    """While it runs, updates start from redguides.com, and the Ctrl+R tooltip says the other
    buttons are disabled. One that was already running can still be stopped."""
    async def steps(pilot):
        big = app.query_one("#update_watched", Button)
        box = app.query_one("#resource_id_input", Input)
        single = app.query_one("#update_resource_id", Button)
        box.value = "123"
        await pilot.pause()
        assert not (big.disabled or box.disabled or single.disabled)

        app.interface_running = True
        assert big.disabled and box.disabled and single.disabled
        assert "redguides.com" in big.tooltip

        app.is_updating = True
        assert "Stop" in big.label.plain and not big.disabled
        app.is_updating = False

        app.interface_running = False
        assert not (big.disabled or box.disabled or single.disabled)

    _drive(app, steps)


def test_patch_day_stops_the_button_but_not_the_palette(app, monkeypatch):
    """The button protects people who don't know better. The palette warns, as the CLI does."""
    _sync_returns(monkeypatch, UPDATED).set()

    async def steps(pilot):
        app.mq_down = True
        await pilot.pause()
        assert app.query_one("#update_watched", Button).disabled
        app.handle_update_watched()  # what the palette runs
        await _until(pilot, lambda: not app.is_updating)
        assert any("down for a patch" in toast for toast in app.toasts)
        assert "All resources updated successfully." in app.toasts

    _drive(app, steps)


@pytest.mark.parametrize("prompt, button, answer", [
    ("ask_cold_start", "#alwaysmq", "always"),
    ("confirm_restart", "#yesmq", True),
])
def test_the_offer_holds_the_update_until_its_answered(app, monkeypatch, prompt, button, answer):
    """Switching clients mid-prompt would start the wrong client's MacroQuest."""
    _sync_returns(monkeypatch, UPDATED).set()
    pending = post_update.PendingOffer(post_update.Decision.COLD_START, set(), "D:/MQ")

    async def prepare(outcome):
        return pending

    answers = []

    async def execute(offer, surface):
        assert offer is pending
        answers.append(await getattr(surface, prompt)())

    monkeypatch.setattr(tui.post_update, "prepare", prepare)
    monkeypatch.setattr(tui.post_update, "execute", execute)

    async def steps(pilot):
        app.handle_update_watched()
        await _until(pilot, lambda: isinstance(app.screen, tui_modals.RunVVMQScreen))
        await pilot.pause()  # laid out, so the click lands
        assert app.is_updating and not app.progress_visible
        assert "Finishing update" in app.query_one("#update_watched", Button).label.plain
        await pilot.click(button)
        await _until(pilot, lambda: not app.is_updating)
        assert answers == [answer]
        assert not app._offer_active  # or the next update can't be stopped

    _drive(app, steps)


def test_ding_survives_a_failed_username_lookup(app, monkeypatch):
    """The level check was guarded, but not the lookup that follows reaching level 2."""
    async def level_2(headers):
        return SimpleNamespace(is_level_2=True)

    async def refuse():
        raise RuntimeError("Username not found.")

    monkeypatch.setattr(tui.api, "get_sync_info", level_2)
    monkeypatch.setattr(tui.auth, "get_username", refuse)

    async def steps(pilot):
        app.query_one("#btn_ding", Button).press()
        await _until(pilot, lambda: "Username not found." in app.toasts)
        assert app.is_running

    _drive(app, steps)


def test_the_account_tab_says_when_the_lookup_failed(app, monkeypatch):
    """It said "Loading..." for as long as redfetch was open."""
    async def refuse():
        raise RuntimeError("Username not found.")

    monkeypatch.setattr(tui.Redfetch, "load_startup_status", REAL_STARTUP_STATUS)
    monkeypatch.setattr(tui.auth, "get_username", refuse)

    async def steps(pilot):
        label = app.query_one("#account_label", Label)
        await _until(pilot, lambda: "Couldn't verify" in str(label.render()))

    _drive(app, steps)


def test_no_toast_names_a_worker(app, monkeypatch):
    """Cycling the client cancels the running MQ check, and "Worker check_mq_status_worker
    was cancelled." means nothing to a user."""
    async def slow():
        await asyncio.sleep(0.2)
        return False

    monkeypatch.setattr(tui.net, "is_mq_down", slow)

    async def steps(pilot):
        for _ in range(3):
            await pilot.press("ctrl+s")
        assert app.current_env == "EMU"
        await _until(pilot, lambda: app.mq_down is False)
        assert len(app.toasts) == 3  # one per client
        assert not [toast for toast in app.toasts if "worker" in toast.lower()]

    _drive(app, steps)


# --- level 1 ------------------------------------------------------------------

UI_PAGE = "https://www.redguides.com/community/resources/categories/user-interfaces.29/"


def _maps_on():
    specials = config.settings.from_env("EMU").SPECIAL_RESOURCES
    return [name for name, resource_id in config.MAPS_MAP.items() if specials[resource_id].get("opt_in")]


def _startup_finds(monkeypatch, *, level_2, gate=None):
    """Run the real startup check, as an account of this level with one download waiting
    per map pack that's on. Returns the checks made. With a gate, each check waits for it."""
    checks = []

    async def name():
        return "Bob"

    async def prepare(db_path, headers):
        checks.append(db_path)
        if gate:
            await gate.wait()
        return SimpleNamespace(
            sync_info=SimpleNamespace(is_level_2=level_2),
            execution_plan=_plan_with(*(DOWNLOAD for _ in _maps_on())),
        )

    monkeypatch.setattr(tui.Redfetch, "load_startup_status", REAL_STARTUP_STATUS)
    monkeypatch.setattr(tui.auth, "get_username", name)
    monkeypatch.setattr(tui.sync, "prepare_sync", prepare)
    return checks


async def _maps_offer(app, pilot):
    await _until(pilot, lambda: isinstance(app.screen, tui_modals.MapsScreen))
    await pilot.pause()  # laid out, so a click lands


async def _no_dialog_after_startup(app, pilot):
    await _until(pilot, lambda: app.username)
    await pilot.pause()
    assert not isinstance(app.screen, ModalScreen)


def test_level_1_is_told_what_it_gets(app):
    """The Account tab said "some resources won't be downloaded" without naming the one
    that matters."""
    async def steps(pilot):
        app.is_level_2 = False
        app.username = "Bob"
        await pilot.pause()
        fetch = str(app.query_one("#welcome_label", Label).render())
        account = str(app.query_one("#account_label", Label).render())
        assert fetch == "Hey Bob, you're level 1 😞"
        assert account == "Hey Bob, you're level 1. Very Vanilla MQ needs level 2."

    _drive(app, steps)


def test_level_1_is_offered_maps(app, monkeypatch):
    """Maps are something a level 1 member can install on day one, and they're off by
    default. Picking some recounts, so the big button shows there's now something to fetch."""
    checks = _startup_finds(monkeypatch, level_2=False)

    async def steps(pilot):
        await _maps_offer(app, pilot)
        assert (len(checks), app.update_count) == (1, 0)
        await pilot.click("#maps_all")
        await _until(pilot, lambda: app.update_count == 2)
        assert app.query_one("#eq_maps", Select).value == "all"  # the Settings tab follows
        await pilot.pause()
        assert not isinstance(app.screen, ModalScreen)  # the recount doesn't ask again

    _drive(app, steps)


def test_closing_the_maps_offer_is_a_no_thanks(app, monkeypatch):
    """It's a one-time question, so Escape is an answer."""
    checks = _startup_finds(monkeypatch, level_2=False)

    async def steps(pilot):
        await _maps_offer(app, pilot)
        await pilot.press("escape")
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        assert len(checks) == 1  # nothing changed, so nothing to recount

        app.load_startup_status()  # as the next start would
        await _until(pilot, lambda: len(checks) == 2)
        await pilot.pause()
        assert not isinstance(app.screen, ModalScreen)

    _drive(app, steps)


def test_level_2_isnt_offered_maps(app, monkeypatch):
    _startup_finds(monkeypatch, level_2=True)

    async def steps(pilot):
        await _no_dialog_after_startup(app, pilot)

    _drive(app, steps)


def test_the_folder_question_comes_before_maps(app, monkeypatch, unsure_folders):
    """A new level 1 member sees: folder, then maps, then an update that installs something.
    The level arrives while the folder question is still up, and maps need a folder."""
    _startup_finds(monkeypatch, level_2=False)

    async def steps(pilot):
        await _folder_list(app, pilot)
        await _until(pilot, lambda: app.username)
        await pilot.pause()
        assert isinstance(app.screen, tui_modals.EQFolderScreen)
        await pilot.press("enter")
        await _maps_offer(app, pilot)
        assert app.eq_path == unsure_folders[0]

    _drive(app, steps)


def test_the_maps_offer_waits_for_an_update(app, monkeypatch):
    """The big button is the first thing on screen, and it works before the startup check
    lands. A dialog over a running update would be answered too late for that update, so
    the offer is made when the update is done. If it waited for the next start instead,
    someone who always opens redfetch and presses Update would never be asked."""
    finish = _sync_returns(monkeypatch, UPDATED)
    gate = asyncio.Event()
    _startup_finds(monkeypatch, level_2=False, gate=gate)

    async def steps(pilot):
        app.handle_update_watched()
        gate.set()
        await _no_dialog_after_startup(app, pilot)
        finish.set()
        await _maps_offer(app, pilot)

    _drive(app, steps)


def test_the_maps_offer_fits_a_small_window(app):
    """Each button keeps its three rows, with the link to the UI page below them."""
    async def steps(pilot):
        app.push_screen(tui_modals.MapsScreen())
        await pilot.pause()
        dialog = app.screen.query_one("#dialog")
        link = app.screen.query_one(Link)
        assert link.url == UI_PAGE
        assert [button.region.height for button in app.screen.query(Button)] == [3, 3, 3, 3]
        assert link.region.height == 1 and dialog.region.contains_region(link.region)
        assert app.screen.region.contains_region(dialog.region)

    _drive(app, steps, size=(62, 24))


def test_reaching_level_2_recounts_the_updates(app, monkeypatch):
    """What Ding just unlocked wasn't on the big button until the next start."""
    async def level_2(headers):
        return SimpleNamespace(is_level_2=True)

    counted_as = []
    monkeypatch.setattr(tui.api, "get_sync_info", level_2)
    monkeypatch.setattr(tui.Redfetch, "load_startup_status", lambda self: counted_as.append(self.is_level_2))

    async def steps(pilot):
        app.username = "Bob"
        app.query_one("#btn_ding", Button).press()
        await _until(pilot, lambda: len(counted_as) == 2)
        assert counted_as == [None, True]

    _drive(app, steps)


@pytest.mark.parametrize("decisions, line", [
    ((BLOCKED,), tui.sync.NOTHING_TO_UPDATE),
    ((BLOCKED, SKIPPED), "Watched resources are up to date."),
])
def test_startup_says_when_nothing_is_installed(decisions, line):
    """Someone with no maps and nothing watched was told their watched resources are up to
    date. A skip means something of theirs is installed, so that line still fits."""
    assert tui._startup_update_summary(_plan_with(*decisions)) == (0, line)


def test_an_update_of_nothing_says_what_to_do(app, monkeypatch):
    outcome = SyncOutcome(success=True, execution_plan=_plan_with(BLOCKED))
    _sync_returns(monkeypatch, outcome).set()

    async def steps(pilot):
        app.handle_update_watched()
        await _until(pilot, lambda: not app.is_updating)
        assert tui.sync.NOTHING_TO_UPDATE in app.toasts

    _drive(app, steps)


# --- themes, toasts and labels ------------------------------------------------


def test_the_theme_key_starts_from_the_current_theme():
    """It used to start from the top of the list, so on the default theme the first press
    did nothing."""
    for start, after in [("a", "b"), ("c", "a")]:
        app = SimpleNamespace(available_themes=dict.fromkeys("abc"), theme=start,
                              notify=lambda *a, **k: None)
        tui.Redfetch.action_cycle_theme(app)
        assert app.theme == after


def _shown_toasts(app):
    return [str(toast.render()) for toast in app.screen.query("Toast")]


def test_toasts_keep_brackets(app, tmp_path):
    """Toasts parse markup by default, which reads "[TAKP]" as a style tag and drops it. A
    "[/]" is worse: it closes a tag that isn't open, and the error took the app down."""
    folder = _eq_folder(tmp_path, "EQ [TAKP]")

    async def steps(pilot):
        app.update_selected_directory(folder, "eq_path_input")
        await _until(pilot, lambda: f"Directory selected: {folder}" in _shown_toasts(app))
        app.query_one("#log_search", Input).value = "[/]"
        app.query_one(tui.FetchTab).action_search_next()
        await _until(pilot, lambda: "'[/]' not found in log." in _shown_toasts(app))

    _drive(app, steps, notifications=True)


def test_a_username_keeps_its_brackets(app):
    async def steps(pilot):
        app.username = "Bob [TAKP]"
        for level_2 in (None, False, True):
            app.is_level_2 = level_2
            await pilot.pause()
            for label in ("#welcome_label", "#account_label"):
                assert "Bob [TAKP]" in str(app.query_one(label, Label).render()), (label, level_2)

    _drive(app, steps)


# --- the tabs -----------------------------------------------------------------


def test_switching_clients_loads_the_new_one(app, tmp_path):
    async def steps(pilot):
        app.switch_active_server("takp")
        app.download_folder = "left over"
        await pilot.press("ctrl+s")
        assert app.current_env == "LIVE"
        assert (app.eq_path, app.download_folder) == ("", str(tmp_path))
        assert app.active_server is None
        assert app.query_one(TabbedContent).get_tab("servers").display is False

    _drive(app, steps)


def test_a_server_switch_reaches_every_tab(app):
    """Both servers share a folder, so the active server is the only thing that changes."""
    async def steps(pilot):
        app.update_count = 5
        app.switch_active_server("takp")
        assert app.update_count is None  # it counted for the other server
        await pilot.pause()
        for dropdown in ("#server_select", "#server_select_fetch"):
            assert app.query_one(dropdown).value == "takp"
        assert "PEQ [TAKP]" in str(app.query_one("#active_server_panel").border_title)
        assert app.query_one("#server_settings_grid")

    _drive(app, steps)


def test_a_refused_server_pick_goes_back(app, monkeypatch):
    """Nothing the tabs watch changes when a switch is refused, so the dropdown needs
    telling that it's still on the old server. The reason can quote a server's name."""
    reason = "PEQ [TAKP] isn't set up."

    def refuse(slug):
        raise tui.servers.ServerSwitchError(reason)

    monkeypatch.setattr(tui.servers, "switch_server", refuse)

    async def steps(pilot):
        dropdown = app.query_one("#server_select_fetch")
        dropdown.value = "takp"
        await _until(pilot, lambda: reason in _shown_toasts(app))
        await _until(pilot, lambda: dropdown.value == tui.BARE_SETUP_ID)

    _drive(app, steps, notifications=True)


def test_switching_mid_rebuild_keeps_the_settings_tab(app, monkeypatch):
    """The tab rebuilds itself when a server comes or goes, and a slow computer gives you
    time to switch again before it's done. Each of these used to crash: the first asked for
    the label of no server at all, the second looked for a box that wasn't built."""
    mount_all = tui.SettingsTab.mount_all

    def slow_mount(self, widgets, **kwargs):
        widgets = list(widgets)

        async def later():
            await asyncio.sleep(0.1)
            await mount_all(self, widgets, **kwargs)
        return later()

    async def steps(pilot):
        monkeypatch.setattr(tui.SettingsTab, "mount_all", slow_mount)
        app.switch_active_server("takp")
        app.switch_to_bare_setup("EMU")
        await pilot.pause(0.05)  # the rebuild is under way, without a server
        app.switch_active_server("takp")
        tab = app.query_one(tui.SettingsTab)
        await _until(pilot, lambda: tab.query("#server_settings_grid #eq_maps") and not tab._rebuilding)
        assert app.query_one("#eq_path_input", Input).value == app.eq_path
        app.switch_to_bare_setup("EMU")
        await _until(pilot, lambda: tab.query("#inputs_grid #eq_path_input") and not tab._rebuilding)

    _drive(app, steps)


def test_a_rebuilt_dropdown_isnt_a_pick(app):
    """A dropdown announces its value when it mounts. On a slow computer, the Settings tab's
    rebuilt ones did that after you'd picked something else, and switched you back."""
    async def steps(pilot):
        app.query_one(TabbedContent).active = "settings"
        await pilot.pause()
        clients = app.query_one("#client_select", Select)
        clients.post_message(Select.Changed(clients, "LIVE"))
        servers = app.query_one("#server_select", Select)
        servers.post_message(Select.Changed(servers, "takp"))
        await pilot.pause()
        assert (app.current_env, app.active_server) == ("EMU", None)

        # A person's pick still counts, by keyboard or by mouse.
        servers.focus()
        await pilot.press("enter", "down", "enter")
        await _until(pilot, lambda: app.active_server == "takp")
        await pilot.pause()
        await pilot.click("#client_select SelectCurrent")
        options = app.query_one("#client_select SelectOverlay")
        await _until(pilot, lambda: options.region)
        await pilot.click(offset=options.region.offset + (4, 1))
        await _until(pilot, lambda: app.current_env == "LIVE")

    _drive(app, steps)


@pytest.mark.parametrize("folder, reason", [("", "not set"), ("{file}/sub", "Failed to create")])
def test_a_download_folder_that_wont_load_is_refused(app, tmp_path, folder, reason):
    """redfetch creates this folder on launch, and stops if it can't. Saving one that can't
    be made used to lock you out until you edited settings.local.toml by hand."""
    (tmp_path / "a file").write_text("")
    before = (tmp_path / "settings.local.toml").read_text(encoding="utf-8")

    async def steps(pilot):
        app.handle_input_update("dl_path_input", folder.format(file=tmp_path / "a file"))
        assert any(reason in toast for toast in app.toasts)
        assert app.download_folder == str(tmp_path)

    _drive(app, steps)
    assert (tmp_path / "settings.local.toml").read_text(encoding="utf-8") == before


def test_a_new_folder_reaches_the_settings_tab(app, tmp_path):
    """The app saves the folder; the Settings tab picks it up by watching."""
    moved = _eq_folder(tmp_path, "moved")
    downloads = tmp_path / "downloads"

    async def steps(pilot):
        app.eq_path = ""
        await pilot.pause()
        assert app.query_one("#eq_maps").disabled  # maps go into the EverQuest folder
        app.handle_input_update("server_eq_path_input", str(moved))
        app.handle_input_update("dl_path_input", str(downloads))
        await pilot.pause()
        assert app.query_one("#eq_path_input", Input).value == str(moved)
        assert app.query_one("#dl_path_input", Input).value == str(downloads)
        assert str(downloads) in app.query_one("#vvmq_path_input", Input).value
        assert app.query_one("#eq_maps").disabled is False

    _drive(app, steps)


def test_another_clients_folder_is_saved_with_a_warning(app, tmp_path):
    """eqhost.txt can be edited, so it isn't grounds for a refusal."""
    folder = _client_folder(tmp_path, "test server", TEST_HOST)

    async def steps(pilot):
        app.handle_input_update("eq_path_input", str(folder))
        assert app.eq_path == str(folder)
        assert "That looks like a Test folder, and you're on RoF2." in app.toasts

    _drive(app, steps)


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


def test_startup_offers_the_folders_it_isnt_sure_of(app, unsure_folders):
    async def steps(pilot):
        listed = await _folder_list(app, pilot)
        assert [str(option.prompt) for option in listed.options] == [
            f"{folder}\n  Windows run history" for folder in unsure_folders
        ]
        await pilot.press("down", "enter")
        await _until(pilot, lambda: app.eq_path == unsure_folders[1])
        assert "EverQuest folder updated" in app.toasts

    _drive(app, steps)


@pytest.mark.parametrize("answer, offered_again", [("#eq_folder_none", False), ("escape", True)])
def test_none_of_these_is_for_good_but_escape_isnt_an_answer(app, unsure_folders, answer, offered_again):
    async def steps(pilot):
        await _folder_list(app, pilot)
        await (pilot.click(answer) if answer.startswith("#") else pilot.press(answer))
        await _until(pilot, lambda: not isinstance(app.screen, ModalScreen))
        await pilot.pause()
        assert not app.eq_path
        assert bool(detecteq.search("EMU")) is offered_again

    _drive(app, steps)


def test_a_double_click_on_a_folder_picks_it_once(app, unsure_folders):
    """Both clicks can arrive before the first is handled. The second then closed the screen
    under the dialog, and the app went with it."""
    async def steps(pilot):
        listed = await _folder_list(app, pilot)
        for _ in range(2):
            listed.post_message(OptionList.OptionSelected(listed, listed.options[0], 0))
        await _until(pilot, lambda: app.eq_path == unsure_folders[0])
        await pilot.pause()
        assert app.is_running and not isinstance(app.screen, ModalScreen)

    _drive(app, steps)


@pytest.mark.parametrize("size", [(130, 55), (80, 24), (62, 24)])
def test_a_long_folder_list_keeps_its_button_on_screen(app, size):
    folders = [detecteq.Candidate(f"C:/Games/A folder name that takes up two lines {i}/EverQuest",
                                  detecteq.RUN_HISTORY, False) for i in range(12)]

    async def steps(pilot):
        app.push_screen(tui_modals.EQFolderScreen("Which?", folders))
        await pilot.pause()
        assert app.screen.region.contains_region(app.screen.query_one("#eq_folder_cancel").region)

    _drive(app, steps, size=size)


def test_detect_replaces_a_wrong_folder(app, tmp_path, registry):
    """Nothing is offered at startup while the folder works, right or wrong."""
    right = _client_folder(tmp_path, "right", "login.example.net")
    registry.ran(right)

    async def steps(pilot):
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

    _drive(app, steps)


def test_detect_says_what_to_do_when_it_finds_nothing(app):
    async def steps(pilot):
        app.action_detect_eq_folder()
        await _until(pilot, lambda: app.toasts)
        assert app.toasts == ["No other EverQuest folder found. Start EverQuest, then press Detect again."]

    _drive(app, steps)


@pytest.mark.skipif(sys.platform != "win32", reason="the search reads Windows' own records")
def test_the_detect_button_detects(app):
    async def steps(pilot):
        app.query_one(TabbedContent).active = "settings"
        await pilot.pause()
        await pilot.click("#detect_eq_path")
        await _until(pilot, lambda: any("press Detect again" in toast for toast in app.toasts))

    _drive(app, steps)


def test_moving_through_the_server_list_only_updates_the_row_buttons(app, monkeypatch):
    """The tools belong to the active server, whichever row is highlighted."""
    reads = []
    real = tui.laa.status

    async def steps(pilot):
        server_list = app.query_one("#server_list", OptionList)
        monkeypatch.setattr(tui.laa, "status", lambda path: reads.append(path) or real(path))
        server_list.highlighted = server_list.get_option_index("takp")
        await pilot.pause()
        assert app.query_one("#server_rename", Button).disabled is False
        server_list.highlighted = 0
        await pilot.pause()
        assert app.query_one("#server_rename", Button).disabled is True
        assert reads == []

        # Setup owns the list and the folder while it runs.
        app.provision_running = True
        for widget in ("#server_list", "#server_add", "#server_select_eq_path", "#server_eq_path_input"):
            assert app.query_one(widget).disabled, widget

    _drive(app, steps)


# --- looks --------------------------------------------------------------------


def test_the_header_names_the_client_and_server(app):
    """Shortcuts and Account have no dropdowns to tell you."""
    async def steps(pilot):
        assert app.sub_title == "RoF2"
        app.switch_active_server("takp")
        assert app.sub_title == "RoF2 · PEQ [TAKP]"
        app.current_env = "LIVE"
        await pilot.pause()
        assert app.sub_title == "Live"

    _drive(app, steps)


@pytest.mark.parametrize("size", [(80, 24), (80, 50)], ids=["short", "tall"])
def test_the_update_count_fits_a_narrow_window(app, size):
    """At 80 columns "(3)" used to be cut off, and the Server dropdown must stay on screen.
    A tall window's button is bigger. The level 1 greeting is longer than the column, and
    was cut off too."""
    async def steps(pilot):
        app.username = "A_Really_Quite_Long_Username"
        app.is_level_2 = False
        button = app.query_one("#update_watched", Button)
        grid = app.query_one("#fetch_grid")
        for count in (3, 12):
            app.update_count = count
            await pilot.pause()
            assert button.content_size.width >= button.render().cell_length + 2  # and its line-pad
            assert button.region.right <= button.parent.region.right
            assert app.query_one("#server_select_fetch").region.right <= grid.region.right
        greeting = app.query_one("#welcome_label")
        assert greeting.parent.region.contains_region(greeting.region)  # wrapped, not cut off

    _drive(app, steps, size=size)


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
def test_the_help_panel_follows_the_tabs(app, size):
    """The tab bar has the focus at launch, and it sits above the tabs' own help. Textual
    cuts off help that needs more than half the window."""
    async def steps(pilot):
        app.action_show_help_panel()
        for pane in app.query(TabPane):
            app.query_one(TabbedContent).active = pane.id
            assert await _help_fits(pilot, app, pane.query_one(ScrollableContainer)), pane.id
            assert app.query_one(HelpPanel).has_class("-show-help")

    _drive(app, steps, size=size)


def test_the_help_panel_shows_the_focused_items_tooltip(app):
    """Keyboard users can't hover. The tooltip can also change while its item keeps the focus."""
    async def steps(pilot):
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
        assert box.display and "3 resources ready" in box.content
        assert box.content == button.tooltip

        app.query_one(TabbedContent).active = "settings"
        tab_help = dedent(app.query_one(tui.SettingsTab).HELP.rstrip())
        app.query_one("#auto_update", Switch).focus()
        await _until(pilot, lambda: help.source == tab_help)
        assert box.content == app.query_one("#auto_update").tooltip

        app.query_one("#launch_custom", Checkbox).focus()  # its row has the tooltip and the help
        await _until(pilot, lambda: help.source == LAUNCH_HELP.rstrip())
        assert box.content == app.query_one("#post_update_launch").tooltip

    _drive(app, steps)


@pytest.mark.parametrize("size", [(120, 30), (80, 24)])
def test_every_items_own_help_fits(app, size):
    """Next to its tooltip, and with some room left for the keys."""
    async def steps(pilot):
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

    _drive(app, steps, size=size)


@pytest.mark.parametrize("theme", ["textual-dark", "solarized-light", "dracula"])
def test_the_glow_never_flips_the_buttons_text(app, theme):
    """Textual picks black or white text by the background, so lightening a blue button
    partway turned its white text black."""
    async def steps(pilot):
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

    _drive(app, steps)


# --- dialogs ------------------------------------------------------------------


def _delete_dialog():
    return tui_servers.ConfirmDeleteServerScreen(
        "PEQ [TAKP]", known=False, is_active=False)


def test_each_dialog_button_gives_its_answer(app):
    """The buttons name their answer in an action string, which nothing checks until
    it's pressed."""
    def ask(decision):
        return lambda: tui_modals.RunVVMQScreen(decision)

    expected = [
        (ask(post_update.Decision.COLD_START), "#yesmq", "yes"),
        (ask(post_update.Decision.COLD_START), "#nomq", "no"),
        (ask(post_update.Decision.COLD_START), "#alwaysmq", "always"),
        (ask(post_update.Decision.COLD_START), "#nevermq", "never"),
        (ask(post_update.Decision.RESTART), "#yesmq", "yes"),
        (ask(post_update.Decision.RESTART), "#nomq", "no"),
        (tui_modals.SourceTypeScreen, "#source_file", "file"),
        (tui_modals.SourceTypeScreen, "#source_folder", "folder"),
        (tui_modals.SourceTypeScreen, "#source_cancel", None),
        (tui_modals.UninstallScreen, "#yes_uninstall", True),
        (tui_modals.UninstallScreen, "#no_uninstall", False),
        (tui_modals.MapsScreen, "#maps_brewall", "brewall"),
        (tui_modals.MapsScreen, "#maps_good", "good"),
        (tui_modals.MapsScreen, "#maps_all", "all"),
        (tui_modals.MapsScreen, "#maps_none", None),
        (lambda: tui_servers.RenameServerScreen("takp"), "#rename_cancel", None),
        (tui_servers.AddServerScreen, "#add_cancel", None),
        (_delete_dialog, "#delete_confirm", True),
        (_delete_dialog, "#delete_cancel", None),
    ]

    async def steps(pilot):
        for dialog, button, answer in expected:
            answers = []
            app.push_screen(dialog(), answers.append)
            await pilot.pause()
            app.screen.query_one(button, Button).press()
            await _until(pilot, lambda: answers)
            assert answers == [answer], button
            assert not isinstance(app.screen, ModalScreen)

    _drive(app, steps)


@pytest.mark.parametrize("dialog, box, button", [
    (tui_servers.AddServerScreen, "#add_folder", "#add_confirm"),
    (lambda: tui_servers.RenameServerScreen("takp"), "#rename_slug", "#rename_confirm"),
], ids=["add", "rename"])
def test_enter_and_the_button_both_confirm(app, dialog, box, button):
    """Both are left empty here, so confirming shows an error instead of closing."""
    async def steps(pilot):
        app.push_screen(dialog())
        await pilot.pause()
        error = app.screen.query_one("#server_dialog_error", Label)
        app.screen.query_one(box, Input).focus()
        await pilot.press("enter")
        await _until(pilot, lambda: str(error.render()))
        error.update("")
        app.screen.query_one(button, Button).press()
        await _until(pilot, lambda: str(error.render()))

    _drive(app, steps)


def test_the_add_dialog_shows_only_the_boxes_it_needs(app):
    """Custom servers add four boxes; a clean copy swaps the folder's Browse for a source."""
    custom = {"#add_label", "#add_slug", "#add_patcher_url", "#add_patcher_exe"}
    copying = {"#add_source_label", "#add_source_row", "#add_provision_steps"}

    async def steps(pilot):
        dialog = tui_servers.AddServerScreen()
        app.push_screen(dialog)
        await pilot.pause()

        def shown():
            optional = custom | copying | {"#add_browse"}
            return {i for i in optional if dialog.query_one(i).display}

        assert shown() == {"#add_browse"}
        dialog.query_one("#add_known").value = dialog.CUSTOM
        await pilot.pause()
        assert shown() == custom | {"#add_browse"}
        dialog.query_one("#add_mode_provision").value = True
        await pilot.pause()
        assert shown() == custom | copying

    _drive(app, steps)


def test_every_button_action_exists(app):
    """A button whose action is misspelled does nothing when pressed, and says nothing."""
    async def steps(pilot):
        buttons = [button for button in app.query(Button) if button.action]
        assert buttons
        for button in buttons:
            target, name, _ = app._parse_action(button.action, button.parent)
            assert hasattr(target, f"action_{name}"), button.id

    _drive(app, steps)


def test_account_links_open_in_the_browser(app, monkeypatch):
    import webbrowser
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda address, *a, **k: opened.append(address))
    community = "https://www.redguides.com/community"
    links = {
        "#btn_watched": f"{community}/watched/resources",
        "#btn_licensed": f"{community}/resources/market-place-user/licenses",
        "#btn_account": f"{community}/amember-sso/?to=member",
        "#btn_redguides": community,
    }

    async def steps(pilot):
        for button, url in links.items():
            app.query_one(button, Button).press()
            await _until(pilot, lambda: opened)
            assert opened.pop() == url

    _drive(app, steps)


def test_a_settings_switch_saves_once(app):
    async def steps(pilot):
        for name, key in [("auto_update", "AUTO_UPDATE"), ("navmesh", "NAVMESH_DOWNLOADS"),
                          ("ui_downloads", "UI_DOWNLOADS")]:
            app.toasts.clear()
            switch = app.query_one(f"#{name}", Switch)
            wanted = not switch.value
            switch.value = wanted
            await pilot.pause()
            assert config.settings.from_env("EMU").get(key) is wanted
            assert len(app.toasts) == 1, app.toasts

    _drive(app, steps)


def test_the_log_search_finds_lines_written_since(app):
    """Matches were only looked up when the search term changed."""
    async def steps(pilot):
        log = app.query_one("#fetch_log", Log)
        tab = app.query_one(tui.FetchTab)
        app.query_one("#log_search", Input).value = "Needle"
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

    _drive(app, steps)


def _clipboard(monkeypatch, open_clipboard=lambda: None):
    copied = []
    monkeypatch.setitem(sys.modules, "win32clipboard", SimpleNamespace(
        CF_UNICODETEXT=13,
        OpenClipboard=open_clipboard, CloseClipboard=lambda: None,
        SetClipboardText=lambda text, kind: copied.append(text),
    ))
    monkeypatch.setattr(sys, "platform", "win32")
    return copied


def test_copy_log_only_claims_what_it_copied(app, monkeypatch):
    """Another program can hold the clipboard. That showed an error, then "Log contents
    copied to clipboard" and a green button."""
    def taken():
        raise RuntimeError("clipboard busy")

    button = SimpleNamespace(variant="default")
    log = SimpleNamespace(lines=["one", "two"])
    app.query_one = lambda selector, _type=None: log if selector == "#fetch_log" else button
    app.set_timer = lambda *args: None

    _clipboard(monkeypatch, open_clipboard=taken)
    app.action_copy_log()
    assert app.toasts == ["Failed to copy to clipboard: clipboard busy"]
    assert button.variant == "default"

    app.toasts.clear()
    copied = _clipboard(monkeypatch)
    app.action_copy_log()
    assert copied == ["one\ntwo"]
    assert app.toasts == ["Log contents copied to clipboard"]
    assert button.variant == "success"


def test_copied_text_reaches_the_windows_clipboard(app, monkeypatch):
    """Ctrl+C on selected text goes through the same method as the Copy Log button. Textual
    copies with OSC 52, which the old Windows console ignores."""
    copied = _clipboard(monkeypatch)

    app.copy_to_clipboard("some log")

    assert copied == ["some log"]
    assert app.clipboard == "some log"
