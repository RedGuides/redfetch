"""Widgets and helpers shared by more than one TUI tab."""
# standard
from collections.abc import Callable
from pathlib import Path

# third-party
from rich.text import Text
from textual_fspicker import FileOpen, Filters

# textual framework
from textual import on
from textual.app import App, ComposeResult
from textual.color import Gradient
from textual.containers import HorizontalGroup
from textual.events import Click
from textual.visual import VisualType
from textual.widget import Widget
from textual.widgets import Header, HelpPanel, Select, Static

# local
from redfetch import config
from redfetch import provision
from redfetch import servers
from redfetch import utils
from redfetch.tui_modals import FolderPicker, SourceTypeScreen


# Red at the tip, fading back to gold
PROGRESS_GRADIENT = Gradient.from_colors("#ff4d4d", "#ff8a3d", "#ffd166")

RESOURCE_LINK = "[The redfetch resource](https://www.redguides.com/community/resources/redfetch.3177/)"


def with_help[W: Widget](help_text: str, widget: W) -> W:
    """Give one widget its own text in the help panel, instead of its tab's."""
    widget.HELP = help_text
    return widget


def item_text(item: Widget | None, *attrs: str) -> "VisualType | None":
    """What the item has under the first of attrs it sets, or else what the nearest widget around it has."""
    for node in item.ancestors_with_self if item else ():
        for attr in attrs:
            if isinstance(node, Widget) and (text := getattr(node, attr, None)):
                return text
    return None


class ItemHelpPanel(HelpPanel):
    """Textual's help panel, with the focused item's tooltip on top."""

    def compose(self) -> ComposeResult:
        yield Static(id="item_tooltip")
        yield from super().compose()

    def on_mount(self) -> None:
        # These change tooltips while their item keeps the focus.
        for attr in ("update_count", "current_env", "active_server"):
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
        # These change a hint while its item keeps the focus.
        for attr in ("current_env", "active_server"):
            self.watch(self.app, attr, self._describe_again, init=False)

    def _describe_again(self) -> None:
        # Once the tab has caught up, and of whatever has the focus by then.
        self.call_after_refresh(self._describe_focused)

    def _describe_focused(self) -> None:
        if self.is_attached:  # a tab that rebuilt itself has a new line
            self.describe(self.screen.focused)

    def describe(self, focused: Widget | None) -> None:
        inside = focused is not None and self.parent in focused.ancestors
        self.update((inside and item_text(focused, "hint", "tooltip")) or "")


def clean_source_filters() -> Filters:
    """Show supported archives first, with an option to see all files."""
    patterns = ", ".join(f"*{suffix}" for suffix in provision.SOURCE_ARCHIVES)
    return Filters(
        (f"RoF2 copy ({patterns})", lambda p: p.suffix.lower() in provision.SOURCE_ARCHIVES),
        ("All files", lambda _p: True),
    )


def pick_clean_source(app: App, start: str, picked: Callable[[str], None]) -> None:
    """Ask file or folder, open that picker near start, and pass the pick to picked."""
    def closed(path: Path | None) -> None:
        if path:
            picked(str(path))

    def chosen(kind: str | None) -> None:
        if kind is None:
            return
        location = utils.nearest_dir(start.strip())
        picker = (
            FolderPicker(location=location) if kind == "folder"
            else FileOpen(location=location, filters=clean_source_filters())
        )
        app.push_screen(picker, callback=closed)

    app.push_screen(SourceTypeScreen(), callback=chosen)


class ServerSelect(Select[str]):
    """The server dropdown: the bare setup plus the client's configured servers."""

    HELP = """
    Each server has its own EverQuest folder and maps choice.

    To add one to this list, use the *Servers* tab.
    """

    def __init__(self, options: list[tuple[str | Text, str]], value: str, widget_id: str) -> None:
        super().__init__(
            options,
            id=widget_id,
            value=value,
            prompt="Select server",
            allow_blank=False,
            compact=True,
            tooltip=(
                "The emu server you intend to play on."
            ),
        )
        self.server_rows = options

    def replace_options(self, options: list[tuple[str | Text, str]]) -> None:
        """Replace options; callers preserve selection and suppress ``Changed``."""
        self.server_rows = options
        self.set_options(options)


def build_client_rows() -> list[tuple[str, str]]:
    """Client dropdown rows, one per client env."""
    return [(label, env) for env, label in config.ENVS.items()]


def make_client_select(value: str, widget_id: str) -> Select[str]:
    """The client dropdown: Live / Test / RoF2. Its options never change."""
    return Select[str](
        build_client_rows(),
        id=widget_id,
        value=value,
        prompt="Select client",
        allow_blank=False,
        compact=True,
        tooltip=(
            "The game client you play. 'Live' is the normal retail client from everquest dot com."
        ),
    )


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


def sync_client_select(owner: Widget, select_id: str) -> None:
    """Point a client dropdown at the current client without emitting ``Changed``."""
    select = owner.query_one(f"#{select_id}", Select)
    with owner.prevent(Select.Changed):
        select.value = owner.app.current_env


def sync_server_select(owner: Widget, select_id: str) -> None:
    """Refresh a server dropdown without emitting ``Changed``."""
    app = owner.app
    select = owner.query_one(f"#{select_id}", ServerSelect)
    show = servers.is_multi_server(app.current_env)
    select.set_class(not show, "-unused")  # the stylesheet hides it, as it does in a narrow window
    if not show:
        return
    rows, value = server_select_state(app)
    with owner.prevent(Select.Changed):
        if select.server_rows != rows:
            select.replace_options(rows)
        select.value = value


class HeaderSelects(HorizontalGroup):
    """The header's dropdowns. A click that left them would toggle the header's height."""

    def on_click(self, event: Click) -> None:
        event.stop()


class ClientHeader(Header):
    """Textual's header, with the client and server dropdowns at its right end."""

    def compose(self) -> ComposeResult:
        yield from super().compose()
        with HeaderSelects(id="header_selects"):
            server_rows, server_value = server_select_state(self.app)
            yield ServerSelect(server_rows, server_value, "server_select")
            yield make_client_select(self.app.current_env, "client_select")

    def on_mount(self) -> None:
        for attr in ("current_env", "active_server", "is_updating", "interface_running",
                     "provision_running"):
            self.watch(self.app, attr, self._recompute, init=False)
        self._recompute()

    def _recompute(self) -> None:
        self.query(Select).set(disabled=self.app.settings_busy)
        sync_client_select(self, "client_select")
        sync_server_select(self, "server_select")

    @on(Select.Changed, "#client_select")
    def handle_client_changed(self, event: Select.Changed) -> None:
        self.app.handle_client_selected(event.value)

    @on(Select.Changed, "#server_select")
    def handle_server_changed(self, event: Select.Changed) -> None:
        self.app.handle_server_selected(event.value)
