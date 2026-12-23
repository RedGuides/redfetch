"""Widgets and helpers shared by more than one TUI tab."""
# standard
from collections.abc import Callable
from pathlib import Path

# third-party
from rich.cells import cell_len
from rich.text import Text
from textual_fspicker import FileOpen, Filters

# textual framework
from textual import on
from textual.app import App, ComposeResult, RenderResult
from textual.containers import HorizontalGroup, VerticalGroup
from textual.content import Content
from textual.events import Click
from textual.geometry import Size
from textual.reactive import reactive
from textual.visual import VisualType
from textual.widget import Widget
from textual.widgets import Button, Header, HelpPanel, Label, Link, Select, Static

# local
from redfetch import config
from redfetch import provision
from redfetch import servers
from redfetch import utils
from redfetch.tui_modals import FolderPicker, SourceTypeScreen


BUSY_MESSAGE = "redfetch is busy; try again when it finishes."
# Under this width, a tab's rows go by their short names.
SNUG = 48
# How much wider a compact Checkbox is than its label.
CHECKBOX_CELLS = 5


def level_words(app) -> str:
    """The account's level in words, or "" until the level or the name is known."""
    if app.is_level_2:
        return "Level 2 💛"
    if app.is_level_2 is False:
        return "Level 1 😞"
    return "couldn't verify your level" if app.username else ""


def item_text(item: Widget | None, *attrs: str) -> "VisualType | None":
    """What the item has under the first of attrs it sets, or else what the nearest widget around it has."""
    for node in item.ancestors_with_self if item else ():
        for attr in attrs:
            if text := getattr(node, attr, None):
                return text
    return None


class ItemHelpPanel(HelpPanel):
    """Textual's help panel, with the focused item's tooltip on top."""

    def compose(self) -> ComposeResult:
        yield Static(id="item_tooltip")
        yield from super().compose()

    def on_mount(self) -> None:
        # These change tooltips while their item keeps the focus.
        for attr in ("update_count", "is_updating", "current_env", "active_server"):
            self.watch(self.app, attr, self.refresh_help, init=False)

    def refresh_help(self) -> None:
        self.update_help(self.screen.focused)

    def update_help(self, focused_widget: Widget | None) -> None:
        super().update_help(focused_widget)
        if not self.app.app_focus or not self.screen.is_active:
            return
        tooltip = item_text(focused_widget, "tooltip")
        for box in self.query("#item_tooltip").results(Static):
            box.display = tooltip is not None
            box.update(tooltip or "")


class HintLine(Static):
    """One line about the focused item of the tab it's in: its `hint`, or else its tooltip."""

    def on_mount(self) -> None:
        self.watch(self.screen, "focused", self.describe)
        # These change a hint while its item keeps the focus. The tab catches up first.
        for attr in ("current_env", "active_server"):
            self.watch(self.app, attr, lambda: self.call_after_refresh(self.describe), init=False)

    def describe(self) -> None:
        """Describe whatever has the focus now."""
        if not self.is_attached:  # a tab that rebuilt itself has a new line
            return
        focused = self.screen.focused
        inside = focused is not None and self.parent in focused.ancestors
        self.update((inside and item_text(focused, "hint", "tooltip")) or "")


def first_fit[T: (str, Content)](wordings: tuple[T, ...], width: int) -> T:
    """The first of the wordings that fits in width, or else the last."""
    return next((wording for wording in wordings if cell_len(str(wording)) <= width), wordings[-1])


def path_tail(path: str, width: int) -> str:
    """The end of path that fits in width, from a folder's name where one does."""
    if cell_len(path) <= width:
        return path
    for start, character in enumerate(path):
        if character in "\\/" and cell_len(path[start:]) < width:
            return f"…{path[start:]}"
    while path and cell_len(path) >= width:
        path = path[1:]
    return f"…{path}"


class TextButton(Button):
    """A compact button no wider than its label, to read as a word in a line."""

    def __init__(self, label: str, **kwargs) -> None:
        super().__init__(label, compact=True, **kwargs)
        self.styles.line_pad = 0  # the stylesheet takes no zero here

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return super().get_content_width(container, viewport) - 2  # Button adds a cell either side


class Notice(VerticalGroup):
    """A warning banner: a line, a link, and a Dismiss button that hides it for good."""

    def __init__(self, text: str, link: str, url: str, dismiss: Callable[[], None], id: str) -> None:
        super().__init__(id=id)
        self._text, self._link, self._url, self._dismiss = text, link, url, dismiss

    def compose(self) -> ComposeResult:
        yield Label(self._text)
        with HorizontalGroup():
            yield Link(self._link, url=self._url)
            yield TextButton("Dismiss", tooltip="Hide this for good.")

    @on(Button.Pressed)
    def handle_dismiss_pressed(self) -> None:
        self._dismiss()
        self.display = False


class FolderValue(Widget):
    """A path on one line, cut from the left so its end shows, or a few words where there's none."""

    path: reactive[str] = reactive("")

    def __init__(self, absent: str, id: str) -> None:
        super().__init__(id=id)
        self.absent = absent

    def watch_path(self, path: str) -> None:
        self.set_class(not path, "-absent")
        self.tooltip = Content(path) if path else None

    def render(self) -> RenderResult:
        return Content(path_tail(self.path, self.size.width) if self.path else self.absent)


class StatusValue(Widget):
    """A state on one line, in the first of its wordings to fit."""

    wordings: reactive[tuple[str, ...]] = reactive(("",))

    def render(self) -> RenderResult:
        return Content(first_fit(self.wordings, self.size.width))


class Setting(HorizontalGroup):
    """One line: a name, its controls and, where there's room, what they're for."""

    def __init__(self, name: str, *controls: Widget, short: str = "", about: str = "",
                 tooltip: str = "", help: str = "", id: str | None = None,
                 classes: str | None = None) -> None:
        super().__init__(id=id, classes=classes)
        self._title = name
        self._short = short or name
        self._controls = controls
        self._about = about
        self.hint = about
        self.tooltip = tooltip or None
        if help:
            self.HELP = help

    def compose(self) -> ComposeResult:
        yield Label(self._title, classes="setting_name")
        with HorizontalGroup(classes="setting_control"):
            yield from self._controls
        yield Label(self._about, classes="setting_about")

    def shorten(self, snug: bool) -> None:
        """Go by the short name where the tab is narrow."""
        for name in self.query(".setting_name").results(Label):
            name.update(self._short if snug else self._title)

    def needs(self, reason: str) -> None:
        """Dim the row and say what it's waiting on in place of what it's for; "" puts it back."""
        self.set_class(bool(reason), "-unavailable")
        for control in self._controls:
            control.disabled = bool(reason)
        self.query_one(".setting_about", Label).update(reason or self._about)


class Check(Setting):
    """A Setting on a checklist: ✓ before its name once it's done, ! while it's left to do."""

    done: reactive[bool | None] = reactive(None, init=False)

    def compose(self) -> ComposeResult:
        yield Label(classes="check_mark")
        yield from super().compose()

    def watch_done(self, done: bool | None) -> None:
        self.query_one(".check_mark", Label).update({True: "✓", False: "!"}.get(done, ""))
        self.set_class(done is False, "-todo")


def folder_setting(name: str, key: str, *buttons: Button, row: type[Setting] = Setting,
                   **described: str) -> Setting:
    """A row for a folder: its path, then Change."""
    change = Button("Change", id=f"select_{key}", compact=True)
    return row(name, FolderValue("Not set", id=key), *buttons, change,
               id=f"{key}_row", classes="-folder", **described)


def clean_source_filters() -> Filters:
    """Show supported archives first, with an option to see all files."""
    patterns = ", ".join(f"*{suffix}" for suffix in provision.SOURCE_ARCHIVES)
    return Filters(
        (f"RoF2 copy ({patterns})", lambda p: p.suffix.lower() in provision.SOURCE_ARCHIVES),
        ("All files", lambda _p: True),
    )


async def pick_clean_source(app: App, start: str) -> str | None:
    """Ask file or folder, open that picker near start, and return the pick. For a worker."""
    kind = await app.push_screen_wait(SourceTypeScreen())
    if kind is None:
        return None
    location = utils.nearest_dir(start)
    picker = (
        FolderPicker(location=location) if kind == "folder"
        else FileOpen(location=location, filters=clean_source_filters())
    )
    path: Path | None = await app.push_screen_wait(picker)
    return str(path) if path else None


class ServerSelect(Select[str]):
    """The server dropdown: the bare setup plus the client's configured servers."""

    HELP = """
    Each server has its own EverQuest folder and maps choice.

    To add one to this list, use the *Servers* tab.
    """

    def __init__(self, options: list[tuple[str | Text, str]], value: str) -> None:
        super().__init__(
            options,
            id="server_select",
            value=value,
            prompt="Select server",
            allow_blank=False,
            compact=True,
            tooltip="The emu server you intend to play on.",
        )
        self.server_rows = options

    def sync(self) -> None:
        """Show the current client's servers and the one in use, without emitting ``Changed``."""
        show = servers.is_multi_server(self.app.current_env)
        self.set_class(not show, "-unused")  # the stylesheet hides it, as it does in a narrow window
        if not show:
            return
        rows, value = server_select_state(self.app)
        with self.prevent(Select.Changed):
            if self.server_rows != rows:
                self.server_rows = rows
                self.set_options(rows)
            self.value = value


def configured_servers(env: str) -> list[tuple[str, str]]:
    """(slug, label) for each of the env's servers that's fully set up."""
    return [
        (slug, entry.get("label") or slug)
        for slug, entry in sorted(servers.list_servers(env).items())
        if servers.is_server_configured(slug, env)
    ]


# Server-row id for the bare setup
BARE_SETUP_ID = "#bare"


def build_server_rows(env: str) -> list[tuple[str | Text, str]]:
    """Server dropdown rows: the bare setup first, then configured servers."""
    return [
        (config.BARE_SERVER_LABEL, BARE_SETUP_ID),
        # Must use Text(): escape() only handles [a-z#/@] tags, Content() breaks type-to-search.
        *((Text(label), slug) for slug, label in configured_servers(env)),
    ]


def server_select_state(app) -> tuple[list[tuple[str | Text, str]], str]:
    """The server dropdown's rows and selection for the current client."""
    rows = build_server_rows(app.current_env)
    value = app.active_server or BARE_SETUP_ID
    if value not in {row_value for _, row_value in rows}:
        value = BARE_SETUP_ID
    return rows, value


class HeaderControls(HorizontalGroup):
    """The header's client buttons and server dropdown. A click that left them would toggle the header's height."""

    def on_click(self, event: Click) -> None:
        event.stop()


class ClientHeader(Header):
    """Textual's header, with a button for each client and the server dropdown in its middle."""

    def compose(self) -> ComposeResult:
        yield from super().compose()
        with HeaderControls(id="header_controls"):
            with HorizontalGroup(id="client_switch"):
                yield Button(
                    config.ENVS["LIVE"], name="LIVE", compact=True,
                    tooltip="The game client you play. 'Live' is the normal retail client from everquest dot com.",
                )
                yield Button(
                    config.ENVS["TEST"], name="TEST", compact=True,
                    tooltip="The game client you play. 'Test' is for the test client, which gets early and buggy patches from everquest dot com.",
                )
                yield Button(
                    config.ENVS["EMU"], name="EMU", compact=True,
                    tooltip="The game client you play. 'RoF2' is the popular Rain of Fear client from May, 2013.",
                )
            server_rows, server_value = server_select_state(self.app)
            yield ServerSelect(server_rows, server_value)

    def on_mount(self) -> None:
        for attr in ("current_env", "active_server", "is_updating", "interface_running",
                     "provision_running"):
            self.watch(self.app, attr, self._recompute, init=False)
        self._recompute()

    def _recompute(self) -> None:
        self.query("Button, Select").set(disabled=self.app.settings_busy)
        for button in self.query(Button):
            button.set_class(button.name == self.app.current_env, "-on")
        self.query_one(ServerSelect).sync()

    @on(Button.Pressed, "#client_switch Button")
    def handle_client_pressed(self, event: Button.Pressed) -> None:
        self.app.current_env = event.button.name  # the app's watcher does the switch

    @on(Select.Changed, "#server_select")
    def handle_server_changed(self, event: Select.Changed) -> None:
        self.app.handle_server_selected(event.value)
