"""The Servers tab, a server's set-up in its panel, and the questions that rename and remove one."""
# standard
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

# textual framework
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Grid, HorizontalGroup, ScrollableContainer, VerticalGroup
from textual.content import Content
from textual.geometry import Size
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Input, Label, Link, OptionList, ProgressBar
from textual.widgets.option_list import Option

# local
from redfetch import detecteq
from redfetch import config
from redfetch import laa
from redfetch import patcher
from redfetch import provision
from redfetch import servers
from redfetch import shortcuts
from redfetch import utils
from redfetch.tui_modals import FolderPicker, QuestionScreen
from redfetch.tui_widgets import (
    BARE_SETUP_ID, FolderValue, HintLine, Setting, StatusValue, pick_clean_source,
)


class Look(NamedTuple):
    """How a server reads in one state: its line in the list, its chip there and on its panel, the chip's colours, and what Enter does."""

    line: str
    chip: str = ""
    panel_chip: str = "Not set up"
    colours: str = "$text-muted on $surface-lighten-1"
    hint: str = "Enter sets up the highlighted server."


# The names go in as variables, so their [brackets] stay text.
LOOKS = {
    "active": Look("[$text-success]●[/] $label", "playing", "● Playing here",
                   "$text-success on $success-muted", "This is the active server."),
    "ready": Look("○ $label", "$todo to do", "$todo to do",
                  "$text-warning on $warning-muted", "Enter switches to the highlighted server."),
    "unset": Look("○ $label", "not set up"),
    "setup": Look("○ $label", "setting up", "Setting up"),
    "available": Look("[$text-muted]＋[/] $label"),
    "custom": Look("[$text-muted]＋[/] $label"),
}
# The states with nothing on disk yet, whose panel offers the two ways to set one up.
NOT_SET_UP = ("unset", "available", "custom")

# The row that offers a server redfetch doesn't know.
CUSTOM_SERVER_ID = "__custom__"

# The tab's width from which the panel is beside the list, and under which names are shortened.
COLUMNS, SNUG = 106, 48

# The Servers tab surfaces the Shortcuts tab's eqhost.txt entry, rather than its own.
EQHOST_SHORTCUT = shortcuts.find_openable("eqhost")
PATCHER_SHORTCUT = shortcuts.find_runnable("patcher")
BUSY_MESSAGE = "redfetch is busy; try again when it finishes."


class ProvisionProgress(Message):
    """A step of a running provision. Posted from the copy thread and the worker alike."""

    def __init__(self, label: str, fraction: float | None) -> None:
        super().__init__()
        self.label = label
        self.fraction = fraction


class TextButton(Button):
    """A compact button no wider than its label, to read as a word in a line."""

    def __init__(self, label: str, **kwargs) -> None:
        super().__init__(label, compact=True, **kwargs)
        self.styles.line_pad = 0  # the stylesheet takes no zero here

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return super().get_content_width(container, viewport) - 2  # Button adds a cell either side


class Check(Setting):
    """A Setting on a checklist: ✓ before its name once it's done, ! while it's left to do."""

    done: reactive[bool | None] = reactive(None, init=False)

    def compose(self) -> ComposeResult:
        yield Label(classes="check_mark")
        yield from super().compose()

    def watch_done(self, done: bool | None) -> None:
        self.query_one(".check_mark", Label).update({True: "✓", False: "!"}.get(done, ""))
        self.set_class(done is False, "-todo")


class Choice(Check):
    """A Check for something you choose: what it is and Change, or "Not chosen" and Choose.

    One that's typed is a box after Change. What's in the box is the value, Enter closes it, and Esc puts the value back.
    """

    class Changed(Message):
        """The value was typed over."""

    value: reactive[str] = reactive("", init=False)
    typing: reactive[bool] = reactive(False, toggle_class="-typing", init=False)
    _before = ""  # the value Esc puts back

    def __init__(self, name: str, key: str, *, typed: bool = False) -> None:
        box = (Input(compact=True, select_on_focus=False),) if typed else ()
        super().__init__(
            name, FolderValue("Not chosen", id=key), *box,
            Button("Choose", id=f"{key}_change", compact=True),
            id=f"{key}_row", classes="-folder -unchosen",
        )

    def watch_value(self, value: str) -> None:
        self.query_one(FolderValue).path = value
        self.query_one(Button).label = "Change" if value else "Choose"
        self.set_class(not value, "-unchosen")

    def watch_typing(self, typing: bool) -> None:
        box = self.query_one(Input)
        if typing:
            self._before = self.value
            with self.prevent(Input.Changed):
                box.value = self.value
            box.action_home()
            self.call_after_refresh(box.action_end)  # once it has a width, so a long path shows its end
            box.focus()
        elif box.has_focus:
            self.query_one(Button).focus()  # the box takes the focus with it when it goes

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape" and self.typing:
            event.stop()
            self.value = self._before
            self.typing = False
            self.post_message(self.Changed())

    @on(Button.Pressed)
    def _change(self, event: Button.Pressed) -> None:
        if self.query(Input):  # with no box, Change is for whoever has a picker to open
            event.stop()
            self.typing = True

    @on(Input.Changed)
    def _typed(self, event: Input.Changed) -> None:
        event.stop()
        self.value = event.value.strip()
        self.post_message(self.Changed())

    @on(Input.Submitted)
    def _entered(self, event: Input.Submitted) -> None:
        event.stop()
        self.typing = False


class Checks(NamedTuple):
    """Whether a server's folder, patcher and 4GB memory are done (True), left to do (False) or neither (None)."""

    folder: bool
    patcher: bool | None
    memory: bool | None


def server_checks(context: servers.ServerContext) -> Checks:
    """Where the server's checklist stands, read from its folder."""
    has_patcher = bool(context.patcher_url or context.patcher_exe)
    return Checks(
        folder=bool(context.eqpath.strip()),
        patcher=patcher.is_installed(context) if has_patcher else None,
        memory={laa.LaaState.ON: True, laa.LaaState.OFF: False}.get(laa.status(context.eqpath).state),
    )


class ServerRow(NamedTuple):
    """A server in the list: where it stands (a key of LOOKS), its folder, and how much is left to do there."""

    slug: str
    label: str
    state: str
    eqpath: str = ""
    todo: int = 0


def row_context(row: ServerRow, env: str) -> servers.ServerContext:
    """The row's server as the patcher and the 4GB change take one: its name, its folder, and what its entry adds."""
    if row.slug in servers.list_servers(env):
        return servers.server_context(row.slug, env, eqpath=row.eqpath)
    return servers.ServerContext(label=row.label, eqpath=row.eqpath)


def ready_row(slug: str, label: str, eqpath: str, env: str) -> ServerRow:
    """A row for a server that's set up and isn't the one you're on, counting what's left to do there."""
    row = ServerRow(slug, label, "ready", eqpath)
    # With no folder it's a setup nobody uses, not one with something left to do.
    return row._replace(todo=server_checks(row_context(row, env)).count(False) if eqpath else 0)


def server_rows(env: str, eq_path: str, setting_up: str = "",
                label: str = "") -> tuple[list[ServerRow], list[ServerRow]]:
    """The client's servers as the list groups them: yours, the bare setup first, then the ones to add.

    A server being set up is one of yours, under `label` until it has an entry of its own.
    """
    active = servers.get_active_server(env)
    bare = config.BARE_SERVER_LABEL
    if active is None:
        yours = [ServerRow(BARE_SETUP_ID, bare, "active", eq_path)]
    else:
        yours = [ready_row(BARE_SETUP_ID, bare, servers.generic_eqpath(env), env)]
    addable = []
    listed = servers.list_servers(env)
    for slug, entry in sorted(listed.items()):
        name = entry.get("label") or slug  # Tolerate hand-edited entries.
        if slug == active:
            # The active snapshot lags live settings until switch-away.
            yours.append(ServerRow(slug, name, "active", eq_path))
        elif servers.is_server_configured(slug, env):
            yours.append(ready_row(slug, name, entry["eqpath"], env))
        elif slug == setting_up:
            yours.append(ServerRow(slug, name, "setup"))
        elif servers.is_known_server(slug, env):
            addable.append(ServerRow(slug, name, "available"))
        else:
            yours.append(ServerRow(slug, name, "unset"))
    if setting_up and setting_up not in listed:
        yours.append(ServerRow(setting_up, label, "setup"))
    addable.append(ServerRow(CUSTOM_SERVER_ID, "Custom server…", "custom"))
    return yours, addable


def chip(row: ServerRow, *, panel: bool = False) -> Content:
    """Where the row's server stands, as a chip: "playing" or "1 to do" in the list, and in more words on its panel."""
    look = LOOKS[row.state]
    words = look.panel_chip if panel else look.chip
    if not words or (row.state == "ready" and not row.todo):
        return Content("")
    return Content.from_markup(f"[not bold {look.colours}] {words} [/]", todo=row.todo)


def row_prompt(row: ServerRow, width: int) -> Content:
    """The row's line for a list this wide: its name, cut where it's long, and its chip at the right end."""
    name = Content.from_markup(LOOKS[row.state].line, label=row.label)
    end = chip(row)
    room = max(0, width - 2 - end.cell_length)  # a cell either side
    if end:
        # And one between the name and the chip.
        return Content.assemble(name.truncate(max(0, room - 1), ellipsis=True, pad=True), " ", end)
    return name.truncate(room, ellipsis=True)


class ServerList(OptionList):
    """The servers, a line each: yours, then the ones to add under a heading of their own."""

    rows: dict[str, ServerRow] = {}

    def show(self, yours: list[ServerRow], addable: list[ServerRow], opening: str, *,
             stay: bool = True) -> None:
        """List the rows, highlighting `opening` unless the highlight can stay on the server it's on."""
        previous = self.highlighted_option.id if stay and self.highlighted_option else None
        self.rows = {row.slug: row for row in (*yours, *addable)}
        options = [self._option(row) for row in yours]
        if addable:
            # A disabled option is one the highlight steps over.
            options.append(Option("\nADD A SERVER", disabled=True))
            options.extend(self._option(row) for row in addable)
        self.set_options(options)
        keep = previous if previous in self.rows else opening
        self.highlighted = self.get_option_index(keep if keep in self.rows else yours[0].slug)

    def _option(self, row: ServerRow) -> Option:
        return Option(row_prompt(row, self.scrollable_content_region.width), id=row.slug)

    @property
    def highlighted_row(self) -> ServerRow | None:
        option = self.highlighted_option
        return self.rows.get(option.id) if option else None

    def _fit(self) -> None:
        for row in self.rows.values():
            self.replace_option_prompt(row.slug, row_prompt(row, self.scrollable_content_region.width))

    def on_resize(self) -> None:
        self._fit()

    def watch_show_vertical_scrollbar(self) -> None:
        self.call_after_refresh(self._fit)  # the bar takes a cell from each row


def short_name(name: str) -> str:
    """The short name a server's name gives, like "thegrind" for "The Grind"."""
    return "".join(servers.SERVER_SLUG_RE.findall(name.lower()))


class ServerSetup(VerticalGroup):
    """Setting up the highlighted server: a custom one's name and patcher, then a folder you have or one made from the RoF2 copy."""

    BROWSE, PROVISION = "browse", "provision"
    CLEAN = "A clean RoF2 copy is a zip, an iso, a DVD drive or a folder that no server has patched."

    class Changed(Message):
        """The server's name or the way it's being set up changed, which the panel's title and sentence follow."""

    class Ready(Message):
        """A set-up with all it needs, as add_server or the provision worker takes it, going by its "mode"."""

        def __init__(self, payload: dict, *, switch_after: bool) -> None:
            super().__init__()
            self.payload, self.switch_after = payload, switch_after

    making: reactive[bool] = reactive(False, toggle_class="-making", init=False)

    slug = ""  # the row this is about: a server's short name, or CUSTOM_SERVER_ID
    _server = servers.ServerContext(label="", eqpath="")
    _refused: Check | None = None  # the row the line in red is under
    _worked_out = _default_destination = ""  # what a short name and a new folder start as, until typed over

    def compose(self) -> ComposeResult:
        def box(key: str, placeholder: str) -> Input:
            return Input(placeholder=placeholder, id=key, compact=True, select_on_focus=False)

        yield Check("Name", box("setup_name", "e.g. The Grind"), id="setup_name_row", classes="-folder")
        yield Choice("Short name", "setup_slug", typed=True)
        yield Choice("RoF2 copy", "setup_source")
        yield Choice("New folder", "setup_destination", typed=True)
        yield Check(
            "Patcher", StatusValue(id="setup_patcher_status"),
            Button("Add", id="setup_patcher_add", compact=True),
            id="setup_patcher_row", classes="-status",
        )
        yield Check("Patcher link", box("setup_patcher_url", "Download link (optional)"),
                    short="Link", id="setup_patcher_url_row", classes="-folder")
        yield Check("Patcher file", box("setup_patcher_exe", "e.g. ThePatcher.exe"),
                    short="File", id="setup_patcher_exe_row", classes="-folder")
        # markup=False: what's refused quotes paths and what was typed. _refuse moves it under the row it's about.
        yield Label("", id="setup_error", markup=False)
        with HorizontalGroup(id="server_choices"):
            yield Button("Use a folder I have", id="server_use_folder", variant="primary")
            yield Button("Make one from my RoF2 copy", id="server_make_folder", variant="primary")
        yield Label("", id="setup_note", markup=False)
        with HorizontalGroup(id="setup_confirm"):
            yield Button("Create the folder", id="setup_create", variant="primary")
            yield Button("Back", id="setup_back")

    def on_mount(self) -> None:
        self.query_one("#setup_patcher_status", StatusValue).wordings = ("None",)
        self.query_one("#setup_error").display = False

    @property
    def custom(self) -> bool:
        return self.slug == CUSTOM_SERVER_ID

    @property
    def label(self) -> str:
        """The name typed for a custom server."""
        return self.query_one("#setup_name", Input).value.strip()

    def offer(self, slug: str, context: servers.ServerContext) -> None:
        """Be about this server's set-up. Another server's starts from the two buttons, with nothing filled in."""
        self._server = context
        if slug != self.slug:
            self.slug = slug
            self.making = False
            self.remove_class("-patcher")
            for row in self.query(Choice):
                row.value, row.typing = "", False
            for field in self.query("#setup_name, #setup_patcher_url, #setup_patcher_exe").results(Input):
                field.value = ""
            self._worked_out = self._default_destination = ""
            self._refuse()
        self._refresh()

    def take_focus(self) -> None:
        """Put the focus on the first thing to do here: Create or the copy it waits on, the Name box, or the first button."""
        if self.making:
            waiting = self.query_one("#setup_create", Button).disabled
            self.query_one("#setup_source_change" if waiting else "#setup_create").focus()
        elif self.custom:
            self.query_one("#setup_name").focus()
        else:
            self.query_one("#server_use_folder").focus()

    def _refresh(self) -> None:
        """Show the rows this server has, and let the buttons wait on what's missing."""
        name = self.label
        slug_row = self.query_one("#setup_slug_row", Choice)
        source = self.query_one("#setup_source_row", Choice)
        destination = self.query_one("#setup_destination_row", Choice)
        self.set_class(self.custom, "-custom")
        self.set_class(self.custom and bool(name), "-named")

        slug, problem = self.slug, ""
        if self.custom:
            worked_out = short_name(name)
            if slug_row.value == self._worked_out:
                slug_row.value = worked_out
            self._worked_out = worked_out
            slug = slug_row.value
            try:
                if slug:  # with none, the row's own "Not chosen" says so
                    servers.validate_server_slug(slug, must_be_new=True)
            except ValueError as exc:
                problem = str(exc)
        if problem:
            self._refuse(problem, slug_row)
        elif self._refused is slug_row:
            self._refuse()

        source.value = source.value or provision.clean_source()
        default = provision.default_destination(slug) if servers.SERVER_SLUG_RE.fullmatch(slug) else ""
        if destination.value == self._default_destination:
            destination.value = default
        self._default_destination = default

        ready = bool(slug) and not problem
        self.query("#server_choices Button").set(disabled=not ready)
        self.query_one("#setup_create", Button).disabled = not (ready and source.value)
        then = "lets eqgame.exe use 4GB of memory."
        if patcher.has_download(self._server):
            then = f"downloads {self._server.label}'s patcher into it and {then}"
        self.query_one("#setup_note", Label).update(f"Then redfetch {then}" if source.value else self.CLEAN)
        self._mark()

    def _mark(self) -> None:
        """Give the ! to a row with nothing chosen, and to the one that was refused."""
        for row in self.query(Check):
            row.done = False if row is self._refused or (isinstance(row, Choice) and not row.value) else None

    def _refuse(self, message: str = "", row: Check | None = None) -> None:
        """Say why not, under the row it's about or over the buttons. With nothing to say, the line goes."""
        error = self.query_one("#setup_error", Label)
        self._refused = row
        error.update(message)
        error.display = bool(message)
        error.set_class(row is not None, "-under")
        if row is None:
            self.move_child(error, before=self.query_one("#server_choices"))
        else:
            self.move_child(error, after=row)
        self._mark()

    def _details(self) -> dict | None:
        """The server's short name, name and patcher as a payload has them, or None once it has said what's wrong."""
        if not self.custom:
            return {"slug": self.slug, "label": "", "patcher_url": "", "patcher_exe": ""}
        slug_row = self.query_one("#setup_slug_row", Choice)
        try:
            servers.validate_server_slug(slug_row.value, must_be_new=True)
        except ValueError as exc:
            self._refuse(str(exc), slug_row)
            return None
        try:
            # The patcher gates are shared with `redfetch server add`.
            patcher_url, patcher_exe = servers.validate_patcher_pair(
                self.query_one("#setup_patcher_url", Input).value,
                self.query_one("#setup_patcher_exe", Input).value,
            )
        except ValueError as exc:
            self._refuse(str(exc), self.query_one("#setup_patcher_exe_row", Check))
            return None
        return {"slug": slug_row.value, "label": self.label,
                "patcher_url": patcher_url, "patcher_exe": patcher_exe}

    def watch_making(self, making: bool) -> None:
        self._refuse()
        self._refresh()
        if self.has_focus_within and making:  # the button that was pressed has gone
            self.take_focus()
        elif self.has_focus_within:
            self.query_one("#server_make_folder").focus()
        self.post_message(self.Changed())

    @on(Input.Changed, "#setup_name")
    def handle_name_changed(self, event: Input.Changed) -> None:
        self._refresh()
        self.post_message(self.Changed())

    @on(Input.Submitted)
    def handle_box_entered(self, event: Input.Submitted) -> None:
        self.screen.focus_next()

    @on(Choice.Changed)
    def handle_choice_changed(self, event: Choice.Changed) -> None:
        self._refuse()
        self._refresh()

    @on(Button.Pressed, "#setup_patcher_add")
    def handle_patcher_add_pressed(self, event: Button.Pressed) -> None:
        self.add_class("-patcher")
        self.query_one("#setup_patcher_url").focus()

    @on(Button.Pressed, "#setup_source_change")
    def handle_source_pressed(self, event: Button.Pressed) -> None:
        source = self.query_one("#setup_source_row", Choice)

        def picked(path: str) -> None:
            self._refuse()
            source.value = path
            self._refresh()
            # Save the first copy they name, so the next server needs no choosing.
            if not provision.clean_source():
                try:
                    provision.set_clean_source(path)
                except provision.ProvisionError as exc:
                    self._refuse(str(exc), source)

        pick_clean_source(self.app, source.value, picked)

    @on(Button.Pressed, "#server_use_folder")
    def handle_use_folder_pressed(self, event: Button.Pressed) -> None:
        self._refuse()
        details = self._details()
        if details is None:
            return
        name = details["label"] or self._server.label

        def picked(path: Path | None) -> None:
            if path is None:
                return
            if not detecteq.is_valid_eq_dir(str(path)):
                self._refuse(f"No eqgame.exe in {path}, so it isn't an EverQuest folder.")
                return
            self.post_message(self.Ready(
                {"mode": self.BROWSE, **details, "eqpath": str(path)}, switch_after=not self.custom))

        self.app.push_screen(
            FolderPicker(location=Path.home(), title=f"{name}'s EverQuest folder"), callback=picked)

    @on(Button.Pressed, "#server_make_folder")
    def handle_make_folder_pressed(self, event: Button.Pressed) -> None:
        self._refuse()
        if self._details() is not None:
            self.making = True

    @on(Button.Pressed, "#setup_back")
    def handle_back_pressed(self, event: Button.Pressed) -> None:
        self.making = False

    @on(Button.Pressed, "#setup_create")
    def handle_create_pressed(self, event: Button.Pressed | None = None) -> None:
        """Check the copy and the new folder, then hand them over to be made."""
        self._refuse()
        details = self._details()
        if details is None:
            return
        if self.app.server_files_busy:
            self._refuse(BUSY_MESSAGE)
            return
        source_row = self.query_one("#setup_source_row", Choice)
        destination_row = self.query_one("#setup_destination_row", Choice)
        source, destination = source_row.value, destination_row.value
        if not destination:
            self._refuse("Choose where to create the new EverQuest folder.", destination_row)
            return
        try:
            provision.check_source(source)
        except provision.ProvisionError as exc:
            self._refuse(str(exc), source_row)
            return
        try:
            provision.validate_destination(Path(destination), Path(source))
        except provision.ProvisionError as exc:
            self._refuse(str(exc), destination_row)
            return
        self.post_message(self.Ready(
            {"mode": self.PROVISION, **details, "source": source, "destination": destination},
            switch_after=not self.custom))


class ServersTab(ScrollableContainer):
    """Manage a multi-server env's servers."""

    HELP = """
    Each server has its own EverQuest folder and maps choice.

    Highlight a server to see where it stands. Press Enter to switch to it, or to set it up.
    """

    _playing = ""  # the server the list last opened on
    _adding = False  # under the list's own column, whether it's the servers to add in place of yours

    def compose(self) -> ComposeResult:
        with VerticalGroup(id="dx9_notice"):
            yield Label("DirectX 9 wasn't detected, which EverQuest needs.")
            with HorizontalGroup():
                yield Link("Get it from Microsoft", url=utils.DX9_INSTALLER_URL, id="dx9_link")
                yield TextButton("Dismiss", id="dx9_dismiss", tooltip="Hide this warning for good.")
        with VerticalGroup(id="servers_body"):
            with VerticalGroup(id="server_browser"):
                with HorizontalGroup(id="server_actions"):
                    yield Label("YOUR SERVERS", classes="servers_heading")
                    yield Button("＋ Add", id="server_add", compact=True)
                yield ServerList(id="server_list")
            # About the highlighted server. _refresh_panel fills it in.
            with VerticalGroup(id="server_panel"):
                with HorizontalGroup(id="server_title_row"):
                    yield Label("", id="server_title")
                    yield Label("", id="server_chip")
                yield Label("", id="server_about")
                yield Button("", id="server_switch", variant="primary")
                yield ServerSetup(id="server_setup")
                with VerticalGroup(id="server_rows"):
                    yield Check(
                        "EverQuest folder", FolderValue("Not set", id="server_eq_path"),
                        Button("Change", id="select_server_eq_path", compact=True),
                        short="EverQuest", id="server_eq_path_row", classes="-folder",
                        about="This server's folder, the one with eqgame.exe.",
                        tooltip="This server's EverQuest directory, the one with eqgame.exe.",
                    )
                    get = Button("⇣ Get", id="server_patcher", compact=True)
                    get.hint = "Download this server's patcher into its folder."
                    run = Button("Run 🩹", id="server_run_patcher", compact=True)
                    run.hint = shortcuts.runnable_hint(PATCHER_SHORTCUT)
                    yield Check(
                        "Patcher", StatusValue(id="patcher_status"), get, run,
                        id="patcher_row", classes="-status",
                    )
                    allow = Button("Allow", id="server_laa", compact=True)
                    allow.hint = "Let eqgame.exe use up to 4GB of memory."
                    yield Check(
                        "4GB memory", StatusValue(id="laa_status"), allow,
                        id="laa_row", classes="-status",
                    )
                    yield Check(
                        "eqhost.txt", StatusValue(id="eqhost_status"),
                        Button("Open", id="server_eqhost", compact=True),
                        id="eqhost_row", classes="-status",
                    )
                    guide = Button("↗ Open", id="server_guide", compact=True)
                    guide.hint = "Open this server's setup guide in your browser."
                    yield Check(
                        "Setup guide", StatusValue(id="guide_status"), guide,
                        id="guide_row", classes="-status",
                    )
                with HorizontalGroup(id="server_foot"):
                    rename = Button(
                        "Rename", id="server_rename", compact=True,
                        tooltip="Give this server another short name.",
                    )
                    rename.hint = "Give a custom server another short name."
                    yield rename
                    remove = Button("Remove", id="server_delete", compact=True)
                    remove.hint = "Forget a server's settings. Nothing on disk is deleted."
                    yield remove
                # Only visible during a provision, which is the one action long enough to watch.
                with VerticalGroup(id="server_provision"):
                    with HorizontalGroup(id="server_provision_row"):
                        # markup=False: the labels quote server names and paths.
                        yield Label("", id="provision_status", markup=False)
                        yield ProgressBar(
                            total=1.0, show_percentage=False, show_eta=False,
                            id="provision_progress",
                        )
                        yield Button("Cancel", id="provision_cancel", compact=True)
                    yield Label(provision.STEPS_NOTE, id="provision_steps")
        yield HintLine()

    def on_mount(self) -> None:
        for attr in ("is_updating", "interface_running", "current_env", "active_server",
                     "eq_path", "provision_running", "provision_cancellable"):
            self.watch(self.app, attr, self._recompute, init=False)
        for attr in ("patcher_install_running", "laa_enable_running"):
            self.watch(self.app, attr, self._refresh_panel, init=False)
        self._recompute()

    def on_show(self) -> None:
        self._recompute()  # files may have changed on disk

    def on_resize(self, event: events.Resize) -> None:
        columns = event.size.width >= COLUMNS
        moved = columns == self.has_class("-stacked")
        self.set_class(not columns, "-stacked")
        self.set_class(event.size.width < SNUG, "-snug")
        for row in self.query(Setting):
            row.shorten(self.has_class("-snug"))
        # The list scrolls by itself, so it gets no more rows than the tab has beside the rest.
        fewest, rest = (5, 3) if columns else (3, 10)
        self.query_one(ServerList).styles.max_height = max(fewest, min(20, event.size.height - rest))
        if moved:
            self._adding = False
            self._recompute()  # with a column of its own, the list has the servers to add too

    def _recompute(self) -> None:
        app = self.app
        # Keep Cancel accessible during setup.
        self.disabled = app.is_updating or app.interface_running
        self.query_one("#dx9_notice").display = utils.dx9_notice_wanted()
        self.query_one("#provision_cancel", Button).disabled = not app.provision_cancellable
        if not servers.is_multi_server(app.current_env):
            return
        self._rebuild_list()
        self._refresh_panel()

    def show_provision_progress(self, label: str, fraction: float | None) -> None:
        """Report a step of the running provision."""
        self.query_one("#provision_status", Label).update(label)
        bar = self.query_one("#provision_progress", ProgressBar)
        if fraction is None:
            bar.update(total=None)  # indeterminate! No way to know size
        else:
            bar.update(total=1.0, progress=fraction)

    def _rebuild_list(self) -> None:
        app = self.app
        env = app.current_env
        setting_up = app.provision_slug if app.provision_running else ""
        playing = servers.get_active_server(env) or BARE_SETUP_ID
        # The highlight goes to the server you're on when that changes, and to one being set up.
        stay = not setting_up and playing == self._playing
        self._playing = playing
        self._adding = self._adding and stay  # either of those is one of yours
        yours, addable = server_rows(env, app.eq_path, setting_up, app.provision_label)
        if self._adding:
            yours, addable = addable, []
        elif self.has_class("-stacked"):
            addable = []
        # _recompute redraws the panel itself, for whichever row this lands on.
        with self.prevent(OptionList.OptionHighlighted):
            self.query_one(ServerList).show(yours, addable, setting_up or playing, stay=stay)

    def _refresh_panel(self) -> None:
        """Make the panel about the highlighted server: its name, where it stands, and the rows it has."""
        app = self.app
        env = app.current_env
        server_list = self.query_one(ServerList)
        row = server_list.highlighted_row
        if row is None:
            return
        # A setup keeps the list on the server it's for.
        self.query("#server_list, #server_add").set(disabled=app.provision_running)
        server_list.hint = LOOKS[row.state].hint
        self.query_one(".servers_heading", Label).update("ADD A SERVER" if self._adding else "YOUR SERVERS")
        add = self.query_one("#server_add", Button)
        add.label = "‹ Your servers" if self._adding else "＋ Add"
        add.tooltip = (
            "Back to the servers you've set up." if self._adding
            else "Set up a known emu server, or add your own."
        )
        context = row_context(row, env)
        playing, offered = row.state == "active", row.state in NOT_SET_UP
        panel = self.query_one("#server_panel")
        panel.set_class(playing, "-playing")
        panel.set_class(offered, "-offer")
        panel.set_class(app.provision_running, "-setup")
        setup = self.query_one(ServerSetup)
        setup.offer(row.slug, context)
        app.making_server_folder = offered and setup.making and not app.provision_running
        title = (setup.label or "New server") if setup.custom else context.label
        self.query_one("#server_title", Label).update(Content(title.upper()))
        self.query_one("#server_chip", Label).update(chip(row, panel=True))
        self.query_one("#server_switch", Button).label = Content(f"Switch to {context.label}")

        checks = server_checks(context)
        if setup.custom:
            about = "A server redfetch doesn't know. Name it, then give it an EverQuest folder."
        elif offered and setup.making:
            about = "Make its EverQuest folder from your clean RoF2 copy."
        elif offered:
            gets = "folder, maps and patcher" if checks.patcher is not None else "folder and maps"
            whose = "redfetch knows this server." if row.state == "available" else "A server redfetch doesn't know."
            about = f"{whose} Set it up and it gets its own EverQuest {gets}."
        else:
            left = checks.count(False)
            about = (
                "Ready to play." if not left
                else "One thing left before you play here." if left == 1
                else f"{left} things left before you play here."
            )
        self.query_one("#server_about", Label).update(about)

        # A server that isn't set up has no rows but its guide, and one with no patcher or no guide has no row for one.
        for name, done in zip(("server_eq_path", "patcher", "laa"), checks):
            self.query_one(f"#{name}_row", Check).done = done
        self.query("#server_eq_path_row, #laa_row").set(display=not offered)
        self.query_one("#patcher_row").display = not offered and checks.patcher is not None
        self.query_one("#guide_row").display = bool(context.guide)
        # Open follows the server you're on, like the Shortcuts tab's own.
        self.query_one("#eqhost_row").display = playing
        self.query_one("#server_eq_path", FolderValue).path = context.eqpath
        self._refresh_patcher_button(context)
        self._refresh_run_patcher_button()
        self._refresh_eqhost_button()
        self._refresh_laa_button(context)
        self._refresh_guide_button(context)
        # Change and Run follow it too, and a setup keeps its folder fixed.
        self.query_one("#select_server_eq_path", Button).disabled = not playing or app.provision_running
        if not playing:
            self.query_one("#server_run_patcher", Button).disabled = True
        # A row has a button only while there's something for it to do.
        for button in self.query("#server_rows Button").results(Button):
            button.display = not button.disabled

        # The bare setup has no entry to rename or remove, and a known server's name comes from redfetch.
        named = row.slug in servers.list_servers(env)
        known = named and servers.is_known_server(row.slug, env)
        rename, delete = self.query_one("#server_rename"), self.query_one("#server_delete", Button)
        rename.display = named and not known
        # A known server that isn't set up has nothing to reset.
        delete.display = named and not (known and offered)
        self.query_one("#server_foot").display = delete.display and not app.provision_running
        delete.label = "Reset this server" if known else "Remove"
        delete.set_class(not known, "-danger")
        delete.tooltip = (
            "Put this server back on the list of ones to add. The EverQuest folder is not deleted."
            if known else "Remove this server from settings. The EverQuest folder is not deleted."
        )
        self.query_one(HintLine).describe_focused()

    def _refresh_patcher_button(self, context: servers.ServerContext) -> None:
        """Enable the patcher button only when the server has a patcher and it isn't already installed or downloading."""
        button = self.query_one("#server_patcher", Button)
        status = self.query_one("#patcher_status", StatusValue)
        label = context.label
        installed = patcher.is_installed(context)
        if installed:
            status.wordings = (context.patcher_exe, "Installed")
        if patcher.has_download(context):
            # Another server's download is no news here.
            downloading = self.app.patcher_install_running and self.app.server_files_eqpath == context.eqpath
            enabling = self.app.laa_enable_running
            button.disabled = installed or self.app.server_files_busy
            if not installed:
                status.wordings = ("Downloading…",) if downloading else ("Not installed",)
            if enabling:
                button.tooltip = "Wait for the 4GB memory change to finish."
            elif downloading:
                button.tooltip = Content(f"Downloading the {label} patcher...")
            elif installed:
                button.tooltip = Content(f"The {label} patcher is already in its EverQuest folder.")
            else:
                button.tooltip = Content(f"Download the {label} patcher into its EverQuest folder.")
            return
        button.disabled = True
        if context.patcher_url:
            # Reachable only by hand-editing: a link with no file name to install or run.
            button.tooltip = "This server's patcher entry needs a patcher_exe file name in settings.local.toml."
            status.wordings = ("Needs a file name in settings.local.toml", "Needs a file name")
        elif context.patcher_exe:
            # A patcher the user already has (from the client, or a friend): nothing to fetch.
            button.tooltip = Content(
                f"No download link for the {label} patcher: put {context.patcher_exe} "
                "in its EverQuest folder yourself."
            )
            if not installed:
                status.wordings = (f"Put {context.patcher_exe} in its EverQuest folder", "Not found")
        else:
            button.tooltip = "This server has no patcher, according to my settings.local.toml"

    def _refresh_run_patcher_button(self) -> None:
        """Enable Run patcher once the patcher is on disk."""
        button = self.query_one("#server_run_patcher", Button)
        if not shortcuts.runnable_visible(PATCHER_SHORTCUT):
            button.disabled = True
            button.tooltip = "This server has no patcher, according to my settings.local.toml"
            return
        if not shortcuts.runnable_available(PATCHER_SHORTCUT):
            button.disabled = True
            button.tooltip = "Get the patcher first, then run it."
            return
        button.disabled = self.app.server_files_busy
        button.tooltip = Content(shortcuts.runnable_tooltip(PATCHER_SHORTCUT))

    def _refresh_eqhost_button(self) -> None:
        """Enable the eqhost.txt button when the file exists."""
        button = self.query_one("#server_eqhost", Button)
        status = self.query_one("#eqhost_status", StatusValue)
        if not shortcuts.openable_available(EQHOST_SHORTCUT):
            button.disabled = True
            button.tooltip = "No eqhost.txt in this server's EverQuest folder."
            status.wordings = ("Not in this EverQuest folder", "Not found")
            return
        button.disabled = self.app.provision_running
        button.tooltip = Content(shortcuts.openable_tooltip(EQHOST_SHORTCUT))
        status.wordings = ("Which login server EverQuest uses", "Login server")

    def _refresh_laa_button(self, context: servers.ServerContext) -> None:
        """Enable the 4GB button only when eqgame lacks the flag."""
        button = self.query_one("#server_laa", Button)
        status = self.query_one("#laa_status", StatusValue)
        info = laa.status(context.eqpath)
        button.disabled = self.app.server_files_busy or info.state is not laa.LaaState.OFF
        status.wordings = {
            laa.LaaState.HIDDEN: ("Needs an EverQuest folder", "No folder"),
            laa.LaaState.BLOCKED: (info.problem, "Can't be set"),
            laa.LaaState.ON: ("On: eqgame.exe can use up to 4GB", "On"),
            laa.LaaState.OFF: ("Off: eqgame.exe is limited to 2GB", "Off"),
        }[info.state]
        if self.app.laa_enable_running:
            button.tooltip = "Setting the 4GB flag on eqgame.exe..."
            if self.app.server_files_eqpath == context.eqpath:
                status.wordings = ("Turning it on…",)
        elif self.app.patcher_install_running:
            # The patcher zip might carry an exe that already has the flag.
            button.tooltip = "Wait for the patcher download to finish."
        elif info.state is laa.LaaState.HIDDEN:
            button.tooltip = "Pick this server's EverQuest folder first."
        elif info.state is laa.LaaState.BLOCKED:
            button.tooltip = Content(info.problem)
        elif info.state is laa.LaaState.ON:
            button.tooltip = "eqgame.exe can already use 4GB of memory."
        else:
            button.tooltip = Content(
                f"Let {context.label}'s eqgame.exe use up to 4GB of memory. "
                f"The original is kept as {laa.BACKUP_NAME}."
            )

    def _refresh_guide_button(self, context: servers.ServerContext) -> None:
        """Link the server's guide if in settings."""
        button = self.query_one("#server_guide", Button)
        button.disabled = not context.guide
        if context.guide:
            button.tooltip = Content(f"Open {context.label}'s setup guide in your browser.")
            site = (urlsplit(context.guide).hostname or "").removeprefix("www.")
            self.query_one("#guide_status", StatusValue).wordings = (site, "")
        else:
            button.tooltip = "This server has no guide, according to my settings.local.toml"

    def _shown(self) -> servers.ServerContext:
        """The server the panel is about."""
        return row_context(self.query_one(ServerList).highlighted_row, self.app.current_env)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._refresh_panel()

    @on(ServerSetup.Changed)
    def handle_setup_changed(self, event: ServerSetup.Changed) -> None:
        self._refresh_panel()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._switch(event.option_id)

    #
    # Actions
    #

    @on(Button.Pressed, "#dx9_dismiss")
    def handle_dx9_dismiss_pressed(self, event: Button.Pressed) -> None:
        utils.dismiss_dx9_notice()
        self.query_one("#dx9_notice").display = False

    @on(Button.Pressed, "#select_server_eq_path")
    def handle_change_folder_pressed(self, event: Button.Pressed) -> None:
        self.app.push_screen(
            FolderPicker(location=utils.nearest_dir(self.app.eq_path)),
            callback=lambda path: self.app.update_selected_directory(path, self.app.set_eq_path),
        )

    def _busy(self) -> bool:
        """Settings may have locked while a dialog was open."""
        if self.app.settings_busy:
            self.app.notify(BUSY_MESSAGE, severity="warning")
            return True
        return False

    @on(Button.Pressed, "#server_switch")
    def handle_switch_pressed(self, event: Button.Pressed) -> None:
        self._switch(self.query_one(ServerList).highlighted_row.slug)

    def _switch(self, slug: str) -> None:
        app = self.app
        env = app.current_env
        active = servers.get_active_server(env)
        if slug == BARE_SETUP_ID:
            if active is not None:
                app.switch_to_bare_setup(env)
            return
        if slug == active:
            return
        if not servers.is_server_configured(slug, env):
            self.query_one(ServerSetup).take_focus()
            return
        app.switch_active_server(slug)

    @on(Button.Pressed, "#server_add")
    def handle_add_pressed(self, event: Button.Pressed) -> None:
        """Swap the list between your servers and the ones to add."""
        self._adding = not self._adding
        self._rebuild_list()
        self._refresh_panel()
        self.query_one(ServerList).focus()

    def _highlight(self, slug: str) -> None:
        server_list = self.query_one(ServerList)
        server_list.highlighted = server_list.get_option_index(slug)

    @on(ServerSetup.Ready)
    def handle_setup_ready(self, event: ServerSetup.Ready) -> None:
        """Set the server up as asked: make its folder, or add the one picked. One of the list's own is switched to."""
        result, env = event.payload, self.app.current_env
        if result["mode"] == ServerSetup.PROVISION:
            self.app.provision_server(result, switch_after=event.switch_after)
            return
        if self._busy():
            return
        slug = result["slug"]
        try:
            servers.add_server(
                slug, env=env, eqpath=result["eqpath"], label=result["label"],
                patcher_url=result["patcher_url"], patcher_exe=result["patcher_exe"],
            )
        except ValueError as exc:
            self.app.notify(str(exc), severity="error", markup=False)
            return
        if event.switch_after:
            self.app.notify(f"{servers.server_label(slug, env)} set up.", markup=False)
        else:
            self.app.notify(f"Server '{slug}' added.")
        self._adding = False  # it's one of yours now
        self.app.load_env_state()
        if event.switch_after:
            self.app.switch_active_server(slug)
        else:
            self._highlight(slug)

    @on(Button.Pressed, "#server_patcher")
    def handle_patcher_pressed(self, event: Button.Pressed) -> None:
        self.app.install_patcher(self._shown())

    @on(Button.Pressed, "#server_run_patcher")
    def handle_run_patcher_pressed(self, event: Button.Pressed) -> None:
        self.app.run_target(PATCHER_SHORTCUT)

    @on(Button.Pressed, "#server_eqhost")
    def handle_eqhost_pressed(self, event: Button.Pressed) -> None:
        self.app.open_target(EQHOST_SHORTCUT)

    @on(Button.Pressed, "#server_laa")
    def handle_laa_pressed(self, event: Button.Pressed) -> None:
        if not self.app.enable_laa(self._shown()):
            # An external file change can invalidate the button without starting a worker.
            self._refresh_panel()

    @on(Button.Pressed, "#server_guide")
    def handle_guide_pressed(self, event: Button.Pressed) -> None:
        self.app.action_link(self._shown().guide)

    @on(Button.Pressed, "#provision_cancel")
    def handle_provision_cancel_pressed(self, event: Button.Pressed) -> None:
        self.app.cancel_provision()

    @on(Button.Pressed, "#server_rename")
    def handle_rename_pressed(self, event: Button.Pressed) -> None:
        env = self.app.current_env
        slug = self.query_one(ServerList).highlighted_row.slug

        def done(new_slug: str | None) -> None:
            if not new_slug or new_slug == slug or self._busy():
                return
            try:
                servers.rename_server(slug, new_slug, env=env)
            except ValueError as exc:
                self.app.notify(str(exc), severity="error", markup=False)
                return
            self.app.notify(f"Server '{slug}' renamed to '{new_slug}'.")
            self.app.load_env_state()

        self.app.push_screen(RenameServerScreen(slug), done)

    @on(Button.Pressed, "#server_delete")
    def handle_delete_pressed(self, event: Button.Pressed) -> None:
        env = self.app.current_env
        slug = self.query_one(ServerList).highlighted_row.slug
        label = servers.server_label(slug, env)
        known = servers.is_known_server(slug, env)
        is_active = servers.get_active_server(env) == slug
        def done(confirmed: bool | None) -> None:
            if not confirmed or self._busy():
                return
            try:
                servers.delete_server(slug, env=env)
            except ValueError as exc:
                self.app.notify(str(exc), severity="error", markup=False)
                return
            message = (
                f"{label} reset; it's back under Add a server."
                if known else f"{label} removed."
            )
            if is_active:
                message += f" Now on {config.BARE_SERVER_LABEL}."
            self.app.notify(message, markup=False)
            self.app.load_env_state()

        self.app.push_screen(
            ConfirmDeleteServerScreen(label, known=known, is_active=is_active), done,
        )


class RenameServerScreen(QuestionScreen[str | None]):
    """Rename a custom server."""

    AUTO_FOCUS = "Input"
    BINDINGS = [("escape", "dismiss", "Cancel")]
    HINT = "Esc Cancel"

    def __init__(self, slug: str) -> None:
        super().__init__()
        self._slug = slug

    def compose_question(self) -> ComposeResult:
        yield Label(f"Rename '{self._slug}'", id="question_title", markup=False)
        yield Input(placeholder="New short name: a-z 0-9 - _", id="rename_slug", compact=True)
        # markup=False: validate_server_slug quotes the raw slug the user typed.
        yield Label("", id="server_dialog_error", markup=False)
        with Grid(id="answers", classes="-pair"):
            yield Button("Rename", id="rename_confirm", variant="primary")
            yield Button("Cancel", id="rename_cancel", action="screen.dismiss")

    @on(Button.Pressed, "#rename_confirm")
    @on(Input.Submitted)
    def _confirm(self) -> None:
        new_slug = self.query_one("#rename_slug", Input).value.strip()
        try:
            servers.validate_server_slug(new_slug, must_be_new=True)
        except ValueError as exc:
            self.query_one("#server_dialog_error", Label).update(str(exc))
            return
        self.dismiss(new_slug)


class ConfirmDeleteServerScreen(QuestionScreen[bool | None]):
    """Confirm a server reset or deletion."""

    BINDINGS = [("escape", "dismiss", "Cancel")]
    HINT = "Esc Cancel"

    def __init__(self, label: str, *, known: bool, is_active: bool) -> None:
        super().__init__()
        self._label = label
        self._known = known
        self._is_active = is_active

    def compose_question(self) -> ComposeResult:
        if self._known:
            verb = "Reset"
            about = (
                "redfetch forgets your folder and map choices for it, and it goes back under "
                "Add a server. Nothing on disk is deleted."
            )
        else:
            verb = "Remove"
            about = "Its settings are removed from settings.local.toml. Nothing on disk is deleted."
        yield Label(f"{verb} {self._label}?", id="question_title", markup=False)
        yield Label(about, id="question_about")
        if self._is_active:
            yield Label(
                f"This is your active server, so you'll switch to {config.BARE_SERVER_LABEL}.",
                id="question_note",
            )
        with Grid(id="answers", classes="-pair"):
            yield Button(verb, id="delete_confirm", variant="error", action="screen.dismiss(True)")
            yield Button("Cancel", id="delete_cancel", action="screen.dismiss")
