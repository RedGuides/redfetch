"""The Settings tab, on the real app. See test_tui_app.py."""

from pathlib import Path

import pytest
from textual_fspicker import FileOpen
from textual_fspicker.parts import DirectoryNavigation
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Switch, TabbedContent

from redfetch import config
from redfetch import tui
from redfetch import tui_modals
from redfetch import tui_widgets
from redfetch.tui_widgets import FolderValue

from conftest import SIZE, TEST_HOST, _client_folder, _eq_folder, _hint, _press, _text, _until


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


async def test_a_settings_switch_saves_once(app):
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        for name, key in [
            ("auto_update", "AUTO_UPDATE"),
            ("navmesh", "NAVMESH_DOWNLOADS"),
            ("ui_downloads", "UI_DOWNLOADS"),
        ]:
            app.toasts.clear()
            switch = app.query_one(f"#{name}", Switch)
            wanted = not switch.value
            switch.value = wanted
            await pilot.pause()
            assert config.settings.from_env("EMU").get(key) is wanted
            assert len(app.toasts) == 1, app.toasts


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
        await _until(pilot, lambda: _hint(app, "settings") == "The EverQuest folder, the one with eqgame.exe.")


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
    can't hold it: RoF2's three need 41 cells, and the other clients' three need 34. "Custom" was cut
    to "Cust" at 40x10, where the scrollbar leaves them 32. At 64 wide the other clients'
    three fit beside the name."""
    async with app.run_test(size=(40, 40)) as pilot:
        await pilot.pause()
        tab = await _settings(pilot, app, 38)
        names = [str(row.query_one(".setting_name").render()) for row in tab.query("Setting.-filling")]
        assert names == ["EverQuest", "VV MQ", "Downloads", "RoF2 copy"]
        assert not any(button.region for button in tab.query("#detect_eq_path"))
        assert (tab.max_scroll_x, tab.max_scroll_y) == (0, 0)

        launch = tab.query_one("LaunchSetting")
        name = launch.query_one(".setting_name")

        def boxes():
            return [box.region for box in launch.query(Checkbox) if box.display]

        def rows():
            return sorted({box.y - name.region.y for box in boxes()})

        def labels():
            return [str(box.label) for box in launch.query(Checkbox) if box.display]

        assert labels() == ["EQBCS", "RoF2 patcher", "Custom"]
        assert (len({box.x for box in boxes()}), rows()) == (2, [1, 2])
        assert all(tab.region.contains_region(box) for box in boxes())

        app.current_env = "LIVE"
        await _until(pilot, lambda: (labels(), rows()) == (["EQBCS", "MySEQ", "Custom"], [1, 2]))
        assert all(tab.region.contains_region(box) for box in boxes())

        await pilot.resize_terminal(64, 40)
        await _until(pilot, lambda: rows() == [0] and boxes()[0].x > name.region.right)
        await _until(pilot, lambda: str(tab.query_one("#vvmq_path_row .setting_name").render()) == "Very Vanilla MQ")


async def test_settings_lock_while_redfetch_is_busy(app):
    """A banner says why, and stays put while the rows scroll under it."""
    lines = [
        ("is_updating", "Locked while an update runs."),
        ("interface_running", "Locked while the RedGuides interface runs."),
        ("provision_running", "Locked while a server is set up."),
    ]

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
