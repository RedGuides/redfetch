"""The Servers tab, on the real app. See test_tui_app.py."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from rich.cells import cell_len
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Link, OptionList, TabbedContent

from redfetch import tui
from redfetch import tui_modals
from redfetch import tui_server_setup
from redfetch import tui_widgets
from redfetch.tui_widgets import FolderValue, StatusValue

from conftest import SIZE, _hint, _press, _settle, _text, _until


async def test_the_panel_is_about_the_highlighted_server(app):
    """Moving along the list changes whose rows the panel has and what it offers: nothing more
    for the server you're on, a switch for one that's set up, the two ways to set up one that
    isn't. Change follows the server you're on, and Remove the one that's highlighted."""
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "servers"
        server_list = app.query_one("#server_list", OptionList)
        await _until(pilot, lambda: server_list.region)
        parts = (
            "server_switch",
            "server_choices",
            "server_eq_path_row",
            "select_server_eq_path",
            "eqhost_row",
            "server_rename",
            "server_delete",
        )

        async def highlight(slug):
            server_list.highlighted = server_list.get_option_index(slug)
            await _settle(pilot)
            return _text(app, "#server_title"), _text(app, "#server_chip")

        assert await highlight(tui.BARE_SETUP_ID) == ("ANY ROF2 SERVER", " ● Playing here ")
        assert _shown(app, *parts) == ["server_eq_path_row", "select_server_eq_path", "eqhost_row"]
        assert _text(app, "#server_about") == "1 thing left to do."

        assert await highlight("takp") == ("PEQ [TAKP]", " 1 to do ")
        assert not _text(app, "#server_about")
        assert not app.query_one("#server_about").region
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
        assert _text(app, "#server_about") == "Enter a server name and choose an EverQuest folder."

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


async def test_use_existing_folder_opens_the_folder_picker(app, tmp_path):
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
    """Pressing "Create from RoF2 copy" swaps the two buttons for the copy and the new folder, a
    sentence about what follows, then Create the folder and Back. Until there's a copy its row
    has the ! and the filled Choose, and Create waits."""
    monkeypatch.setattr(tui_server_setup, "pick_clean_source", AsyncMock(return_value=str(archive)))
    started = []
    monkeypatch.setattr(
        app, "provision_server", lambda payload, switch_after=False: started.append((payload, switch_after))
    )

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        setup = await _setup_of(pilot, app, "ascendant")
        parts = (
            "server_choices",
            "setup_source_row",
            "setup_destination_row",
            "setup_note",
            "setup_confirm",
            "setup_name_row",
            "setup_slug_row",
            "setup_patcher_row",
        )
        assert _shown(setup, *parts) == ["server_choices"]

        await _press(pilot, app, "#server_make_folder")
        await _until(pilot, lambda: setup.query_one("#setup_confirm").region)
        assert _shown(setup, *parts) == ["setup_source_row", "setup_destination_row", "setup_note", "setup_confirm"]
        assert _text(app, "#server_about") == "Create a new EverQuest folder from your clean RoF2 copy."
        assert _text(app, "#server_chip") == " Not set up "
        create, back = setup.query_one("#setup_create", Button), setup.query_one("#setup_back", Button)
        choose = setup.query_one("#setup_source_change", Button)
        assert (_text(setup, "#setup_source_row .check_mark"), _text(setup, "#setup_source"), choose.label.plain) == (
            "!",
            "Not chosen",
            "Choose",
        )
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
            "Then redfetch downloads Ascendant's patcher into it and lets eqgame.exe use 4GB of memory."
        )

        create.press()
        await _until(pilot, lambda: started)
        assert started == [
            (
                {
                    "slug": "ascendant",
                    "label": "",
                    "patcher_url": "",
                    "patcher_exe": "",
                    "source": str(archive),
                    "destination": str(tmp_path / "EverQuest_ascendant"),
                },
                True,
            )
        ]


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
            f"{app.eq_path} already has files in it. If this is an existing EverQuest "
            "installation, add it without copying."
        )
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
        parts = (
            "setup_name_row",
            "setup_slug_row",
            "setup_patcher_row",
            "setup_patcher_url_row",
            "setup_patcher_exe_row",
            "server_choices",
            "setup_confirm",
        )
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
            "setup_patcher_url_row",
            "setup_patcher_exe_row",
        ]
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
            "label": "The Grind",
            "opt_in": True,
            "eqpath": app.eq_path,
            "patcher_url": "https://thegrind.example/patcher.zip",
            "patcher_exe": "GrindPatcher.exe",
        }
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
        assert rows() == [
            "setup_name_row",
            "setup_slug_row",
            "setup_source_row",
            "setup_destination_row",
            "setup_patcher_row",
            "setup_confirm",
        ]
        assert setup.query_one("#setup_destination", FolderValue).path.endswith("EverQuest_thegrind")
        assert _text(app, "#server_about") == "Enter a server name and choose an EverQuest folder."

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
            tui.servers.server_label(to_add[0], "EMU").upper(),
            " Not set up ",
        )

        setup = tab.query_one(tui_server_setup.ServerSetup)
        tui.provision.set_clean_source(str(archive))
        setup.query_one("#server_make_folder", Button).press()
        await _until(pilot, lambda: setup.query_one("#setup_confirm").region)
        await pilot.pause()
        assert _shown(setup, "setup_source_row", "setup_destination_row", "setup_note", "setup_confirm") == [
            "setup_source_row",
            "setup_destination_row",
            "setup_confirm",
        ]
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
    monkeypatch.setattr(
        tui.provision, "provision", AsyncMock(side_effect=tui.provision.ProvisionError("The copy has no eqgame.exe."))
    )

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
        assert not _shown(tab, "server_rows", "server_switch") and not tab.query_one("ServerFoot").region
        for width, height in ((120, 30), (40, 10), (64, 40), (160, 45), (64, 18)):
            await pilot.resize_terminal(width, height)
            await _until(
                pilot, lambda: app.size == (width, height) and tab.size.width == width - (4 if width == 40 else 8)
            )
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

        assert (_text(app, "#server_title"), _text(app, "#server_chip")) == ("PROJECT LAZARUS", " \u25cf Playing here ")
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
        tab = await _servers(pilot, app, 45, patcher=True)
        browser, panel = tab.query_one("#server_browser").region, tab.query_one("ServerPanel").region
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
            "LazarusPatcherCLI.exe",
            "Off: eqgame.exe is limited to 2GB",
            "Which login server EverQuest uses",
            "lazaruseq.com",
        ]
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
        assert _text(app, "#server_title") == "ANY ROF2 SERVER"
        shown = [row.id for row in tab.query("#server_rows Setting") if row.region]
        assert shown == ["server_eq_path_row", "laa_row", "eqhost_row"]


@pytest.mark.parametrize("width, beside", [(113, False), (114, True)])
async def test_the_panel_goes_beside_the_list_where_its_buttons_fit(app, width, beside):
    """At 114 columns the panel moves beside the list and both buttons fit without wrapping."""
    async with app.run_test(size=(width, 30)) as pilot:
        await pilot.pause()
        tab = await _servers(pilot, app, 45 if beside else width - 4)
        assert tab.has_class("-stacked") is not beside
        if beside:
            servers = tab.query_one("#server_list", OptionList)
            servers.highlighted = servers.get_option_index("ascendant")
            await _settle(pilot)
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
        tab = await _servers(pilot, app, 45)
        servers = tab.query_one("#server_list", OptionList)
        servers.highlighted = servers.get_option_index("takp")
        await pilot.pause()
        assert servers.get_option("takp").prompt.plain.endswith(" 1 to do ")
        await _press(pilot, app, "#server_laa")
        await _until(pilot, lambda: tab.query_one("#server_about").region)
        assert _text(app, "#server_about") == "Ready to play."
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
