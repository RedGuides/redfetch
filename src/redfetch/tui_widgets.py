"""Widgets and helpers shared by more than one TUI tab."""
# standard
from collections.abc import Callable
from pathlib import Path

# third-party
from rich.text import Text
from textual_fspicker import FileOpen, Filters

# textual framework
from textual.app import ComposeResult
from textual.color import Gradient
from textual.containers import ScrollableContainer
from textual.widget import Widget
from textual.widgets import HelpPanel, Input, RadioButton, RadioSet, Select, Static

# local
from redfetch import config
from redfetch import provision
from redfetch import servers
from redfetch import utils
from redfetch.tui_modals import FolderPicker, SourceTypeScreen


TRISTATE_VALUES = tuple(config.TRISTATE_LABELS)

# Red at the tip, fading back to gold
PROGRESS_GRADIENT = Gradient.from_colors("#ff4d4d", "#ff8a3d", "#ffd166")

RESOURCE_LINK = "[The redfetch resource](https://www.redguides.com/community/resources/redfetch.3177/)"


def with_help[W: Widget](help_text: str, widget: W) -> W:
    """Give one widget its own text in the help panel, instead of its tab's."""
    widget.HELP = help_text
    return widget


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
        nodes = focused_widget.ancestors_with_self if focused_widget else []
        tooltip = next((node.tooltip for node in nodes if isinstance(node, Widget) and node.tooltip), None)
        for box in self.query("#item_tooltip").results(Static):
            box.display = tooltip is not None
            box.update(tooltip or "")


def clean_source_filters() -> Filters:
    """Show supported archives first, with an option to see all files."""
    patterns = ", ".join(f"*{suffix}" for suffix in provision.SOURCE_ARCHIVES)
    return Filters(
        (f"RoF2 copy ({patterns})", lambda p: p.suffix.lower() in provision.SOURCE_ARCHIVES),
        ("All files", lambda _p: True),
    )


def pick_clean_source(field: Input, save: Callable[[str], None]) -> None:
    """Ask file or folder, fill the field with the pick, and pass it to save."""
    def picked(path: Path | None) -> None:
        if path:
            field.value = str(path)
            save(field.value)

    def chosen(kind: str | None) -> None:
        if kind is None:
            return
        start = utils.nearest_dir(field.value.strip())
        picker = (
            FolderPicker(location=start) if kind == "folder"
            else FileOpen(location=start, filters=clean_source_filters())
        )
        field.app.push_screen(picker, callback=picked)

    field.app.push_screen(SourceTypeScreen(), callback=chosen)


def tristate_index(value) -> int:
    """Return the radio index for a stored config value (defaults to Ask)."""
    return TRISTATE_VALUES.index(config.normalize_tristate(value))


def tristate_label(value) -> str:
    """Human-readable label for a stored config value."""
    return config.TRISTATE_LABELS[config.normalize_tristate(value)]


def make_tristate(widget_id: str, value) -> RadioSet:
    """Build a horizontal No/Ask/Yes radio set for ``value``."""
    selected = tristate_index(value)
    return RadioSet(
        *(
            RadioButton(label, value=(i == selected), compact=True)
            for i, label in enumerate(config.TRISTATE_LABELS.values())
        ),
        id=widget_id,
        compact=True,
    )


def set_tristate(radio_set: RadioSet, value) -> None:
    """Select the No/Ask/Yes button for ``value``. This saves it too, unless wrapped in prevent()."""
    list(radio_set.query(RadioButton))[tristate_index(value)].value = True


class ServerSelect(Select[str]):
    """The server dropdown: the bare setup plus the client's configured servers."""

    BORDER_TITLE = "Server"
    HELP = """
    Each server has its own EverQuest folder and maps choice.

    To add one to this list, use the *Servers* tab.
    """

    def __init__(self, options: list[tuple[str | Text, str]], value: str, widget_id: str) -> None:
        super().__init__(
            options,
            id=widget_id,
            classes="bordertitles",
            value=value,
            prompt="Select server",
            allow_blank=False,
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
    select = Select[str](
        build_client_rows(),
        id=widget_id,
        classes="bordertitles",
        value=value,
        prompt="Select client",
        allow_blank=False,
        tooltip=(
            "The game client you play. 'Live' is the normal retail client from everquest dot com."
        ),
    )
    select.border_title = "Client"
    return select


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


def sync_client_select(tab: ScrollableContainer, select_id: str) -> None:
    """Point a client dropdown at the current client without emitting ``Changed``."""
    select = tab.query_one(f"#{select_id}", Select)
    with tab.prevent(Select.Changed):
        select.value = tab.app.current_env


def sync_server_select(tab: ScrollableContainer, select_id: str) -> None:
    """Refresh a server dropdown without emitting ``Changed``."""
    app = tab.app
    select = tab.query_one(f"#{select_id}", ServerSelect)
    show = servers.is_multi_server(app.current_env)
    select.display = show
    if not show:
        return
    rows, value = server_select_state(app)
    with tab.prevent(Select.Changed):
        if select.server_rows != rows:
            select.replace_options(rows)
        select.value = value
