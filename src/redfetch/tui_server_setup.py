"""Server setup form."""

# standard
from pathlib import Path

# textual framework
from textual import events, on, work
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, VerticalGroup
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Input, Label

# local
from redfetch import detecteq
from redfetch import patcher
from redfetch import provision
from redfetch import servers
from redfetch.tui_modals import FolderPicker
from redfetch.tui_widgets import BUSY_MESSAGE, Check, FolderValue, StatusValue, pick_clean_source


CUSTOM_SERVER_ID = "__custom__"


class Choice(Check):
    """Setup field with a picker or inline editor.

    Enter accepts edits. Esc restores the previous value.
    """

    class Changed(Message):
        """The value was edited or reverted."""

    value: reactive[str] = reactive("", init=False)
    typing: reactive[bool] = reactive(False, toggle_class="-typing", init=False)
    _before = ""

    def __init__(self, name: str, key: str, *, typed: bool = False) -> None:
        box = (Input(compact=True, select_on_focus=False),) if typed else ()
        super().__init__(
            name,
            FolderValue("Not chosen", id=key),
            *box,
            Button("Choose", id=f"{key}_change", variant="warning", compact=True),
            id=f"{key}_row",
            classes="-filling",
        )

    def watch_value(self, value: str) -> None:
        self.query_one(FolderValue).path = value
        button = self.query_one(Button)
        button.label = "Change" if value else "Choose"
        button.variant = "default" if value else "warning"

    def watch_typing(self, typing: bool) -> None:
        box = self.query_one(Input)
        if typing:
            self._before = self.value
            with self.prevent(Input.Changed):
                box.value = self.value
            box.action_home()
            # Scrolling to the end requires the input's final width.
            self.call_after_refresh(box.action_end)
            box.focus()
        elif box.has_focus:
            self.query_one(Button).focus()  # Keep focus in this row when the input closes.

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape" and self.typing:
            event.stop()
            self.value = self._before
            self.typing = False
            self.post_message(self.Changed())

    @on(Button.Pressed)
    def _change(self, event: Button.Pressed) -> None:
        if self.query(Input):  # Let picker buttons bubble up to the form.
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


def short_name(name: str) -> str:
    """Generate a server slug from the display name."""
    return "".join(servers.SERVER_SLUG_RE.findall(name.lower()))


class ServerSetup(VerticalGroup):
    """Setup form for the highlighted server."""

    USE_FOLDER_LABEL = "Use existing folder"
    CLEAN = "A clean RoF2 copy is a zip, an iso, a DVD drive or a folder that no server has patched."

    class Changed(Message):
        """The server name or setup mode changed."""

    class Ready(Message):
        """An existing folder is ready to register with servers.add_server."""

        def __init__(self, payload: dict, *, switch_after: bool) -> None:
            super().__init__()
            self.payload, self.switch_after = payload, switch_after

    making: reactive[bool] = reactive(False, toggle_class="-making", init=False)

    slug = ""  # Server slug or CUSTOM_SERVER_ID
    _server = servers.ServerContext(label="", eqpath="")
    _invalid_row: Check | None = None
    _default_slug = _default_destination = _saved_source = ""

    def compose(self) -> ComposeResult:
        def box(key: str, placeholder: str) -> Input:
            return Input(placeholder=placeholder, id=key, compact=True, select_on_focus=False)

        yield Check("Name", box("setup_name", "e.g. The Grind"), id="setup_name_row", classes="-filling")
        yield Choice("Short name", "setup_slug", typed=True)
        yield Choice("RoF2 copy", "setup_source")
        yield Choice("New folder", "setup_destination", typed=True)
        yield Check(
            "Patcher",
            StatusValue(id="setup_patcher_status"),
            Button("Add", id="setup_patcher_add", compact=True),
            id="setup_patcher_row",
            classes="-status",
        )
        yield Check(
            "Patcher link",
            box("setup_patcher_url", "Download link (optional)"),
            short="Link",
            id="setup_patcher_url_row",
            classes="-filling",
        )
        yield Check(
            "Patcher file",
            box("setup_patcher_exe", "e.g. ThePatcher.exe"),
            short="File",
            id="setup_patcher_exe_row",
            classes="-filling",
        )
        # markup=False: errors quote paths and typed text.
        yield Check("", Label("", id="setup_error", markup=False), id="setup_error_row", classes="-status")
        with HorizontalGroup(id="server_choices"):
            yield Button(self.USE_FOLDER_LABEL, id="server_use_folder", variant="primary")
            yield Button("Create from RoF2 copy", id="server_make_folder", variant="primary")
        yield Label("", id="setup_note", markup=False)
        with HorizontalGroup(id="setup_confirm"):
            yield Button("Create the folder", id="setup_create", variant="primary")
            yield Button("Back", id="setup_back")

    def on_mount(self) -> None:
        self.query_one("#setup_patcher_status", StatusValue).wordings = ("None",)
        self.query_one("#setup_error_row").display = False

    @property
    def custom(self) -> bool:
        return self.slug == CUSTOM_SERVER_ID

    @property
    def label(self) -> str:
        """The name typed for a custom server."""
        return self.query_one("#setup_name", Input).value.strip()

    def offer(self, slug: str, context: servers.ServerContext) -> None:
        """Reset the form only when the selected server changes."""
        self._server = context
        if slug != self.slug:
            self.slug = slug
            self.making = False
            self.remove_class("-patcher")
            for row in self.query(Choice):
                row.value, row.typing = "", False
            for field in self.query("#setup_name, #setup_patcher_url, #setup_patcher_exe").results(Input):
                field.value = ""
            self._default_slug = self._default_destination = self._saved_source = ""
            self._clear_error()
        self._refresh()

    def take_focus(self) -> None:
        """Focus the next setup step."""
        if self.making:
            waiting = self.query_one("#setup_create", Button).disabled
            self.query_one("#setup_source_change" if waiting else "#setup_create").focus()
        elif self.custom:
            self.query_one("#setup_name").focus()
        else:
            self.query_one("#server_use_folder").focus()

    def _refresh(self) -> None:
        """Update defaults without overwriting manual edits."""
        name = self.label
        slug_row = self.query_one("#setup_slug_row", Choice)
        source = self.query_one("#setup_source_row", Choice)
        destination = self.query_one("#setup_destination_row", Choice)
        self.set_class(self.custom, "-custom")
        self.set_class(self.custom and bool(name), "-named")

        slug, problem = self.slug, ""
        if self.custom:
            default_slug = short_name(name)
            if slug_row.value == self._default_slug:
                slug_row.value = default_slug
            self._default_slug = default_slug
            slug = slug_row.value
            try:
                if slug:  # Empty fields already show "Not chosen".
                    servers.validate_server_slug(slug, must_be_new=True)
            except ValueError as exc:
                problem = str(exc)
        if problem:
            self._show_error(problem, slug_row)
        elif self._invalid_row is slug_row:
            self._clear_error()

        saved = provision.clean_source()
        if source.value == self._saved_source:
            source.value = saved
        self._saved_source = saved
        default = provision.default_destination(slug) if servers.SERVER_SLUG_RE.fullmatch(slug) else ""
        if destination.value == self._default_destination:
            destination.value = default
        self._default_destination = default

        ready = bool(slug) and not problem
        self.query("#server_choices Button").set(disabled=not ready)
        self.query_one("#setup_create", Button).disabled = not (ready and source.value)
        steps = "lets eqgame.exe use 4GB of memory."
        if patcher.has_download(self._server):
            steps = f"downloads {self._server.label}'s patcher into it and {steps}"
        self.query_one("#setup_note", Label).update(f"Then redfetch {steps}" if source.value else self.CLEAN)
        self._mark()

    def _mark(self) -> None:
        """Flag missing choices and validation errors."""
        for row in self.query(Check):
            row.done = False if row is self._invalid_row or (isinstance(row, Choice) and not row.value) else None

    def _clear_error(self) -> None:
        self._invalid_row = None
        self.query_one("#setup_error_row").display = False
        self._mark()

    def _show_error(self, message: str, row: Check | None = None) -> None:
        """Show field errors below the field and form errors above the buttons."""
        line = self.query_one("#setup_error_row", Check)
        self._invalid_row = row
        self.query_one("#setup_error", Label).update(message)
        line.display = True
        line.set_class(row is None, "-over")
        if row is None:
            self.move_child(line, before=self.query_one("#server_choices"))
        else:
            self.move_child(line, after=row)
        self._mark()

    def _details(self) -> dict | None:
        """Return server settings or None on validation failure."""
        if not self.custom:
            return {"slug": self.slug, "label": "", "patcher_url": "", "patcher_exe": ""}
        try:
            patcher_url, patcher_exe = servers.validate_patcher_pair(
                self.query_one("#setup_patcher_url", Input).value,
                self.query_one("#setup_patcher_exe", Input).value,
            )
        except ValueError as exc:
            self._show_error(str(exc), self.query_one("#setup_patcher_exe_row", Check))
            return None
        return {
            "slug": self.query_one("#setup_slug_row", Choice).value,
            "label": self.label,
            "patcher_url": patcher_url,
            "patcher_exe": patcher_exe,
        }

    def watch_making(self, making: bool) -> None:
        self._clear_error()
        self._refresh()
        if self.has_focus_within and making:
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
        self._clear_error()
        self._refresh()

    @on(Button.Pressed, "#setup_patcher_add")
    def handle_patcher_add_pressed(self, event: Button.Pressed) -> None:
        self.add_class("-patcher")
        self.query_one("#setup_patcher_url").focus()

    @on(Button.Pressed, "#setup_source_change")
    @work
    async def handle_source_pressed(self) -> None:
        source = self.query_one("#setup_source_row", Choice)
        path = await pick_clean_source(self.app, source.value)
        if not path:
            return
        self._clear_error()
        source.value = path
        # Remember the first RoF2 copy as the default.
        if not provision.clean_source():
            try:
                provision.set_clean_source(path)
            except provision.ProvisionError as exc:
                self._show_error(str(exc), source)
        self._refresh()

    @on(Button.Pressed, "#server_use_folder")
    def handle_use_folder_pressed(self, event: Button.Pressed) -> None:
        self._clear_error()
        details = self._details()
        if details is None:
            return
        name = details["label"] or self._server.label

        def picked(path: Path | None) -> None:
            if path is None:
                return
            if not detecteq.is_valid_eq_dir(str(path)):
                self._show_error(f"No eqgame.exe in {path}.")
                return
            self.post_message(self.Ready({**details, "eqpath": str(path)}, switch_after=not self.custom))

        self.app.push_screen(FolderPicker(location=Path.home(), title=f"{name}'s EverQuest folder"), callback=picked)

    @on(Button.Pressed, "#server_make_folder")
    def handle_make_folder_pressed(self, event: Button.Pressed) -> None:
        if self._details() is not None:
            self.making = True

    @on(Button.Pressed, "#setup_back")
    def handle_back_pressed(self, event: Button.Pressed) -> None:
        self.making = False

    @on(Button.Pressed, "#setup_create")
    def handle_create_pressed(self) -> None:
        self._clear_error()
        details = self._details()
        if details is None:
            return
        if self.app.server_files_busy:
            self._show_error(BUSY_MESSAGE)
            return
        source_row = self.query_one("#setup_source_row", Choice)
        destination_row = self.query_one("#setup_destination_row", Choice)
        source, destination = source_row.value, destination_row.value
        if not destination:
            self._show_error("Choose where to create the new EverQuest folder.", destination_row)
            return
        try:
            provision.check_source(source)
        except provision.ProvisionError as exc:
            self._show_error(str(exc), source_row)
            return
        try:
            provision.validate_destination(Path(destination), Path(source))
        except provision.ProvisionError as exc:
            self._show_error(str(exc), destination_row)
            return
        self.app.provision_server(
            {**details, "source": source, "destination": destination}, switch_after=not self.custom
        )
