"""The set-up form in the Servers tab's panel, and its row for something you choose."""
# standard
from pathlib import Path

# textual framework
from textual import events, on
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


# The row that offers a server redfetch doesn't know.
CUSTOM_SERVER_ID = "__custom__"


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
    # What a short name, a new folder and the RoF2 copy start as, until typed over or chosen
    _worked_out = _default_destination = _saved_source = ""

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
        yield Check("", Label("", id="setup_error", markup=False), id="setup_error_row", classes="-status")
        with HorizontalGroup(id="server_choices"):
            yield Button("Use a folder I have", id="server_use_folder", variant="primary")
            yield Button("Make one from my RoF2 copy", id="server_make_folder", variant="primary")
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
            self._worked_out = self._default_destination = self._saved_source = ""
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
        line = self.query_one("#setup_error_row", Check)
        self._refused = row
        self.query_one("#setup_error", Label).update(message)
        line.display = bool(message)
        line.set_class(row is None, "-over")
        if row is None:
            self.move_child(line, before=self.query_one("#server_choices"))
        else:
            self.move_child(line, after=row)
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
            # Save the first copy they name, so the next server needs no choosing.
            if not provision.clean_source():
                try:
                    provision.set_clean_source(path)
                except provision.ProvisionError as exc:
                    self._refuse(str(exc), source)
            self._refresh()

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
