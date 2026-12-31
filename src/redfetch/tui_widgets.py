"""Shared TUI widgets and helpers."""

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
SNUG = 48  # Use short labels below this width.
CHECKBOX_CELLS = 5  # Compact checkbox width excluding the label.


def level_words(app) -> str:
    """Distinguish an unverified account from a level 1 account."""
    if app.is_level_2:
        return "Level 2 💛"
    if app.is_level_2 is False:
        return "Level 1 😞"
    return "couldn't verify your level" if app.username else ""


def item_text(item: Widget | None, *attrs: str) -> "VisualType | None":
    """Look up hints and tooltips on the widget, then its ancestors."""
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
        self.app.hints_changed_signal.subscribe(self, lambda _: self.show_tooltip())

    def refresh_help(self) -> None:
        self.update_help(self.screen.focused)

    def update_help(self, focused_widget: Widget | None) -> None:
        super().update_help(focused_widget)
        self.show_tooltip()

    def show_tooltip(self) -> None:
        if not self.app.app_focus or not self.screen.is_active:
            return
        tooltip = item_text(self.screen.focused, "tooltip")
        for box in self.query("#item_tooltip").results(Static):
            box.display = tooltip is not None
            box.update(tooltip or "")


class HintLine(Static):
    """Show the focused control's hint, falling back to its tooltip."""

    def on_mount(self) -> None:
        self.watch(self.screen, "focused", self.describe)
        self.app.hints_changed_signal.subscribe(self, lambda _: self.describe())

    def describe(self) -> None:
        focused = self.screen.focused
        inside = focused is not None and self.parent in focused.ancestors
        self.update((inside and item_text(focused, "hint", "tooltip")) or "")


def first_fit[T: (str, Content)](wordings: tuple[T, ...], width: int) -> T:
    """Return the first variant that fits the cell width, or the last as a fallback."""
    return next((wording for wording in wordings if cell_len(str(wording)) <= width), wordings[-1])


def path_tail(path: str, width: int) -> str:
    """Truncate from the left, preferably at a directory separator."""
    if cell_len(path) <= width:
        return path
    for start, character in enumerate(path):
        if character in "\\/" and cell_len(path[start:]) < width:
            return f"…{path[start:]}"
    while path and cell_len(path) >= width:
        path = path[1:]
    return f"…{path}"


class TextButton(Button):
    """Inline button without Textual's default padding."""

    def __init__(self, label: str, **kwargs) -> None:
        super().__init__(label, compact=True, **kwargs)
        self.styles.line_pad = 0  # TCSS doesn't accept zero here.

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return super().get_content_width(container, viewport) - 2  # Button adds a cell either side


class Notice(VerticalGroup):
    """Dismissible warning with a help link."""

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
    """Truncated path with the full path in a tooltip."""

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
    """Single-line status with shorter variants for narrow columns."""

    wordings: reactive[tuple[str, ...]] = reactive(("",))

    def render(self) -> RenderResult:
        return Content(first_fit(self.wordings, self.size.width))


class Setting(HorizontalGroup):
    """Settings row with a label, controls and optional description."""

    def __init__(
        self,
        name: str,
        *controls: Widget,
        short: str = "",
        about: str = "",
        tooltip: str = "",
        help: str = "",
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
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
        for name in self.query(".setting_name").results(Label):
            name.update(self._short if snug else self._title)

    def needs(self, reason: str) -> None:
        """Disable the row with a reason, or pass an empty string to re-enable it."""
        self.set_class(bool(reason), "-unavailable")
        for control in self._controls:
            control.disabled = bool(reason)
        self.query_one(".setting_about", Label).update(reason or self._about)


class Check(Setting):
    """Checklist row. A status of None hides the marker."""

    done: reactive[bool | None] = reactive(None, init=False)

    def compose(self) -> ComposeResult:
        yield Label(classes="check_mark")
        yield from super().compose()

    def watch_done(self, done: bool | None) -> None:
        self.query_one(".check_mark", Label).update({True: "✓", False: "!"}.get(done, ""))
        self.set_class(done is False, "-todo")


def folder_setting(name: str, key: str, *buttons: Button, row: type[Setting] = Setting, **described: str) -> Setting:
    change = Button("Change", id=f"select_{key}", compact=True)
    return row(name, FolderValue("Not set", id=key), *buttons, change, id=f"{key}_row", classes="-filling", **described)


def clean_source_filters() -> Filters:
    """Show supported archives first, with an option to see all files."""
    patterns = ", ".join(f"*{suffix}" for suffix in provision.SOURCE_ARCHIVES)
    return Filters(
        (f"RoF2 copy ({patterns})", lambda p: p.suffix.lower() in provision.SOURCE_ARCHIVES),
        ("All files", lambda _p: True),
    )


async def pick_clean_source(app: App, start: str) -> str | None:
    """Prompt for a RoF2 file or folder. Must run in a Textual worker."""
    kind = await app.push_screen_wait(SourceTypeScreen())
    if kind is None:
        return None
    location = utils.nearest_dir(start)
    picker = (
        FolderPicker(location=location)
        if kind == "folder"
        else FileOpen(location=location, filters=clean_source_filters())
    )
    path: Path | None = await app.push_screen_wait(picker)
    return str(path) if path else None


class ServerSelect(Select[str]):
    """The server dropdown: the bare setup plus the client's configured servers."""

    HELP = f"""
    Choose *{config.BARE_SERVER_LABEL}* to use one EverQuest folder without picking a specific server.

    For separate folders and maps, add each server on the *Servers* tab.
    """

    def __init__(self, options: list[tuple[str | Text, str]], value: str) -> None:
        super().__init__(
            options,
            id="server_select",
            value=value,
            prompt="Select server",
            allow_blank=False,
            compact=True,
            tooltip="The RoF2 server you play on.",
        )
        self.server_rows = options

    def sync(self) -> None:
        """Refresh the server list without firing a selection change."""
        show = servers.is_multi_server(self.app.current_env)
        self.set_class(not show, "-unused")  # Leave narrow-window visibility to TCSS.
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
    """The header's client buttons and server dropdown."""

    def on_click(self, event: Click) -> None:
        event.stop()  # Header toggles its height on a click


class ClientSwitch(HorizontalGroup):
    """A button for each client."""


class ClientHeader(Header):
    """Header with client and server controls."""

    def compose(self) -> ComposeResult:
        yield from super().compose()
        with HeaderControls():
            with ClientSwitch():
                yield Button(
                    config.ENVS["LIVE"],
                    name="LIVE",
                    compact=True,
                    tooltip="The game client you play. 'Live' is the normal retail client from everquest dot com.",
                )
                yield Button(
                    config.ENVS["TEST"],
                    name="TEST",
                    compact=True,
                    tooltip="The game client you play. 'Test' is for the test client, which gets early and buggy patches from everquest dot com.",
                )
                yield Button(
                    config.ENVS["EMU"],
                    name="EMU",
                    compact=True,
                    tooltip="RoF2 is the May 2013 Rain of Fear client. Not all emulator servers use it.",
                )
            server_rows, server_value = server_select_state(self.app)
            yield ServerSelect(server_rows, server_value)

    def on_mount(self) -> None:
        for attr in ("current_env", "active_server", "is_updating", "interface_running", "provision_running"):
            self.watch(self.app, attr, self._recompute, init=False)
        self._recompute()

    def _recompute(self) -> None:
        self.query("Button, Select").set(disabled=self.app.settings_busy)
        for button in self.query(Button):
            button.set_class(button.name == self.app.current_env, "-on")
        self.query_one(ServerSelect).sync()

    @on(Button.Pressed, "ClientSwitch Button")
    def handle_client_pressed(self, event: Button.Pressed) -> None:
        self.app.current_env = event.button.name  # the app's watcher does the switch

    @on(Select.Changed, "#server_select")
    def handle_server_changed(self, event: Select.Changed) -> None:
        self.app.handle_server_selected(event.value)
