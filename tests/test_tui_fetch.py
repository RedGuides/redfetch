"""The Fetch tab, on the real app. See test_tui_app.py."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from rich.cells import cell_len
from textual.color import Color
from textual.widgets import Button, Checkbox, Footer, Input, Select, Switch, TabbedContent

from redfetch import config
from redfetch import tui
from redfetch import tui_fetch

from conftest import SIZE, UPDATED, _card, _settle, _sync_returns, _tabs, _text, _until

NAMES = ("Very Vanilla MQ Live", "rgmercs", "Brewall's EverQuest Maps")


@pytest.mark.parametrize("size", [(40, 10), (64, 18), (80, 24), (115, 30)])
async def test_the_card_fits_its_window(app, size):
    """Every row shows whole, with nothing to scroll. The card is framed and opens with the name
    line. 64x18 is the size it was drawn for, and there's no row to spare there, or at 40x10,
    which says it in fewer words and has no room for the frame or the name line. The sentence
    with a count names the client the button is about to update."""
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.username = "A_Really_Quite_Long_Username"
        app.is_level_2 = True
        tiny = size == (40, 10)
        rows = ["#fetch_sentence", "#fetch_detail", "#update_watched", "#auto_run_vvmq"]
        if not tiny:
            rows.insert(0, "#account_label")
        for count in (3, 12):
            app.update_count = count
            await _settle(pilot)
            assert _card(app)[0] == f"{count} updates ready for RoF2"
            for row in rows:
                widget = app.query_one(row)
                assert app.screen.region.contains_region(widget.region), row
                assert widget.content_size.width >= widget.render().cell_length, row
            if not tiny:
                assert app.query_one(rows[0]).region.y < app.query_one("#fetch_sentence").region.y
        assert app.query_one("#fetch_scroll").max_scroll_y == 0
        assert app.query_one("#fetch_account").display is not tiny
        card = app.query_one("FetchCard")
        assert (card.outer_size != card.size) is not tiny  # the frame
        if tiny:
            assert app.query_one("#auto_run_vvmq", Checkbox).label.plain == "Start VV MQ when it's done"
        if size[1] <= 18:
            assert card.region.bottom == app.query_one(Footer).region.y


@pytest.mark.parametrize(
    "size, layout, tabs",
    [
        ((64, 18), "card", "Fetch|Log|Shortcuts|Servers|Settings"),
        ((64, 40), "stack", "Fetch|Log|Servers|Settings"),
        ((142, 13), "flat", "Fetch|Log|Servers|Settings"),
        ((118, 18), "low", "Fetch|Log|Servers|Settings"),
        ((200, 20), "low", "Fetch|Log|Servers|Settings"),
        ((94, 25), "columns", "Fetch|Log|Servers|Settings"),
        ((120, 30), "columns", "Fetch|Log|Servers|Settings"),
        ((160, 45), "full", "Fetch|Servers|Settings"),
        ((100, 58), "full", "Fetch|Servers|Settings"),
    ],
)
async def test_a_bigger_window_adds_to_fetch(app, size, layout, tabs):
    """The count drawn big, the box for one resource and the shortcuts, with nothing cut off
    and nothing to scroll. Under the card the shortcuts are in two columns. Beside it they are
    one, or two or three in a window too low for fewer, and the card and the shortcuts are in
    the middle as a pair. A tab has no purpose once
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
        rows = app.query_one("FetchTab ShortcutRows")
        assert rows.display is more
        fetch = app.query_one("#fetch_scroll")
        assert (fetch.max_scroll_x, fetch.max_scroll_y) == (0, 0)
        if not more:
            return

        sentence = app.query_one("#fetch_sentence").region
        assert sentence.y == app.query_one("#fetch_digits").region.bottom
        gap = 0 if size[1] < 18 or layout == "low" else 1  # a low window has no blank rows
        assert app.query_one("#update_watched").region.y == sentence.bottom + gap
        shortcuts = [button for button in rows.query(Button) if button.display]
        assert len(shortcuts) > 10
        for widget in (*rows.query("Label"), *shortcuts):
            if not widget.region:
                continue
            assert app.screen.region.contains_region(widget.region), widget
            text = widget.label if isinstance(widget, Button) else widget.render()
            assert widget.content_size.width >= text.cell_length, text
        card, column = app.query_one("FetchCard").region, rows.region
        room = app.query_one("#fetch_top").region
        if layout == "stack":
            assert (column.x, column.width) == (card.x, card.width) and column.y > card.bottom
        else:
            assert column.x > card.right
            assert abs((card.x - room.x) - (room.right - column.right)) <= 1
        assert rows.has_class("-stacked") is (layout in ("columns", "full"))
        assert rows.has_class("-spread") is (layout == "flat")


async def test_resizing_moves_things_without_rebuilding_them(app, monkeypatch):
    """Crossing a size hides and shows what's already there, so what was typed and an update
    under way survive it. Whoever was on the Shortcuts tab is taken to them on Fetch.

    The update is a real one, held part way while the window goes through each of the five
    sizes it was drawn at. At every one the card, the button's fill, both logs and the lock
    on Settings tell the same story, and what the sync reports in the smallest window
    is there in the next. Then it finishes as it would have."""
    hold = asyncio.Event()

    async def run(self, resource_ids=None):
        for event in (
            ("total", 3, None),
            ("start", "1", NAMES[0]),
            ("done", "1", "downloaded"),
            ("start", "2", NAMES[1]),
        ):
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

        async def resize(width, height, layout, done, named):
            await pilot.resize_terminal(width, height)
            await _until(pilot, lambda: app.size == (width, height) and app.fetch_layout == layout)
            await pilot.pause()
            assert tabs.active == "fetch"
            assert ("Shortcuts" in _tabs(app)) is (layout == "card")
            assert app.query_one("#resource_id_input") is box and box.value == "123"
            assert app.query_one("#update_watched") is button

            assert any(worker.group == "update_group" and worker.is_running for worker in app.workers)
            assert _card(app) == (f"Updating {done + 1} of 3", named, f"{100 * done // 3}%", "Stop 🛑")
            assert filled(button) == round(button.size.width * done / 3)
            assert all("needle" in log.lines for log in logs)
            assert bool(app.query_one("#log_band").region) is (layout == "full")
            assert app.query_one("#settings_locked").display
            assert _text(app, "#settings_locked") == "Locked while an update runs."

        second = (1, f"✓ {NAMES[0]}")
        await resize(120, 30, "columns", *second)
        await resize(40, 10, "card", *second)
        for event in (("done", "2", "downloaded"), ("start", "3", NAMES[2])):
            app._show_sync_progress(event)
        third = (2, f"Waiting on {NAMES[2]}")
        await resize(64, 40, "stack", *third)
        await resize(160, 45, "full", *third)
        await resize(64, 18, "card", *third)

        hold.set()
        await _until(pilot, lambda: not app.is_updating)
        await pilot.pause()
        assert _card(app)[0] == "Everything is up to date" and button.progress is None
        assert not app.query_one("#settings_locked").display and box.value == "123"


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
        assert not app.query_one("FetchTab ShortcutRows").display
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
        detail = _card(app)[1]
        assert detail == "Check the log for details."
        indent = (app.query_one("#fetch_detail").size.width - cell_len(detail)) // 2  # it's centred
        await pilot.click("#fetch_detail", offset=(indent + detail.index("log"), 0))
        await _until(pilot, lambda: app.focused is app.query_one(f"{log} #log_search"))
        assert app.query_one(TabbedContent).active == ("fetch" if log == "#log_band" else "log")


async def test_changing_what_there_is_to_fetch_forgets_the_count(app, tmp_path, monkeypatch):
    """With maps just turned on, a folder changed or the download cache cleared, the card went
    on saying "Everything is up to date" and the big button started MacroQuest."""
    monkeypatch.setattr(tui.store, "reset_download_dates_async", AsyncMock())
    monkeypatch.setattr(tui.Redfetch, "run_synchronization", AsyncMock(return_value=UPDATED))

    def update_one():
        app.query_one("#resource_id_input", Input).value = "123"
        app.handle_update_resource_id()

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "settings"
        await pilot.pause()
        changes = [app.query_one(f"#{switch}", Switch).toggle for switch in ("navmesh", "ui_downloads", "staff_picks")]
        changes.append(lambda: setattr(app.query_one("#eq_maps", Select), "value", "all"))
        changes.append(app.action_reset_downloads)
        changes.append(update_one)  # it may have been one of those waiting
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
        assert (big.label.plain, big.variant, anyway.display) == (tui_fetch.UPDATE_LABEL, "default", False)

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
        assert (big.label.plain, big.variant) == (tui_fetch.UPDATE_LABEL, "primary")
        assert app.query_one("#auto_run_vvmq").display and not anyway.display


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
    return [(char, segment.style) for segment in strip for char in segment.text for _ in range(cell_len(char))]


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


async def test_the_card_names_each_download_as_it_finishes(app):
    """Six download at once, and a seventh starts when the first of them finishes. The line
    under the count ticks off the one that just finished, or crosses off one that failed.
    With one left, it says which one the update is waiting on. Nav meshes have no names."""

    def after(*events):
        for event in events:
            app._show_sync_progress(event)
        return _card(app)[:2]

    def start(number):
        return ("start", number, f"Resource {number}")

    def done(number):
        return ("done", number, "downloaded")

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.is_updating = True
        assert after(("total", 7, None), *map(start, "123456")) == ("Updating 1 of 7", "")
        assert after(done("3"), start("7")) == ("Updating 2 of 7", "✓ Resource 3")
        assert after(done("2")) == ("Updating 3 of 7", "✓ Resource 2")
        assert after(("done", "5", "error")) == ("Updating 4 of 7", "✗ Resource 5")
        assert after(done("7")) == ("Updating 5 of 7", "✓ Resource 7")
        assert after(done("4")) == ("Updating 6 of 7", "✓ Resource 4")
        assert after(done("6")) == ("Updating 7 of 7", "Waiting on Resource 1")
        assert after(done("1")) == ("Updating 7 of 7", "✓ Resource 1")
        assert after(("add_total", 2, None), done("qeynos.navmesh")) == ("Updating 9 of 9", "Nav meshes")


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
        app.provision_server(
            {
                "slug": "takp",
                "label": label,
                "source": "D:/rof2.zip",
                "destination": "D:/EQ",
                "patcher_url": "",
                "patcher_exe": "",
            }
        )
        await _until(pilot, lambda: app.provision_running)
        await pilot.pause()
        assert _card(app)[:2] == (f"Setting up {named}", "Wait for the server setup on Servers to finish.")
        assert app.query_one("#update_watched", Button).disabled
        ready.set()
        await _until(pilot, lambda: not app.provision_running)


@pytest.mark.parametrize(
    "size, patch, interface, nothing, setup",
    [
        (
            (40, 10),
            "VV MQ is down for the patch 💔",
            "Stop it with Ctrl+R to update here.",
            "Turn on maps, or watch a UI.",
            "Wait for it to finish on Servers.",
        ),
        (
            (64, 18),
            "Very Vanilla MQ is down for the patch 💔",
            "Update from redguides.com, or stop it with Ctrl+R.",
            "Turn on maps in Settings or watch a UI on RedGuides.",
            "Wait for the server setup on Servers to finish.",
        ),
    ],
)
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
            assert max(cell_len(sentence), cell_len(detail)) <= app.query_one("FetchCard").size.width
            for attr in state:
                setattr(app, attr, False)
            return sentence, detail

        assert (await card(mq_down=True))[0] == patch
        assert await card(trouble="no_connection") == ("Can't reach RedGuides", "Check your connection.")
        assert await card(trouble="server_error") == ("RedGuides is having trouble", "Try again in a few minutes.")
        assert (await card(interface_running=True))[1] == interface
        app.update_count = 0
        assert (await card(nothing_installed=True))[1] == nothing
        assert (await card(provision_running=True))[1] == setup
