"""The Account tab: who you're logged in as, and what that gets you."""
# textual framework
from textual.app import ComposeResult
from textual.containers import Center, ScrollableContainer
from textual.content import Content
from textual.widgets import Button, Label


class AccountTab(ScrollableContainer):
    """Content for the Account tab."""

    HELP = """
    Your pages on RedGuides.

    Some resources need level 2. If you just upgraded, click *Ding*.
    """

    def compose(self) -> ComposeResult:
        with Center():
            yield Label("Loading...", id="account_label")
        with Center():
            yield Button(
                "Ding for level 2 🆙",
                id="btn_ding",
                variant="primary",
                tooltip="Upgrade your RedGuides account to level 2.",
                action="app.ding_check",
            )
            yield Button(
                "Manage Watched Resources 👀",
                id="btn_watched",
                variant="default",
                classes="web_link",
                tooltip="Manage the resources you're watching.",
                action="app.link('https://www.redguides.com/community/watched/resources')",
            )
            yield Button(
                "Licensed Resources 🎫",
                id="btn_licensed",
                variant="default",
                classes="web_link",
                tooltip="Manage your purchased resources.",
                action="app.link('https://www.redguides.com/community/resources/market-place-user/licenses')",
            )
            yield Button(
                "Manage Account 🧾",
                id="btn_account",
                variant="default",
                classes="web_link",
                tooltip="Manage your RedGuides 'Level 2' subscription.",
                action="app.link('https://www.redguides.com/community/amember-sso/?to=member')",
            )
            yield Button(
                "RedGuides 🍻",
                id="btn_redguides",
                variant="default",
                classes="web_link",
                action="app.link('https://www.redguides.com/community')",
            )

    def on_mount(self) -> None:
        for attr in ("username", "is_level_2"):
            self.watch(self.app, attr, self._refresh_account_state, init=False)
        self._refresh_account_state()

    def _refresh_account_state(self) -> None:
        app = self.app
        self.query_one("#btn_ding", Button).display = app.is_level_2 is not True
        if not app.username:
            return  # keep "Loading..." until the username arrives
        if app.is_level_2 is True:
            text = "[italic][bold]$name, thank you for being level 2[/bold][/italic] 💛"
        elif app.is_level_2 is False:
            text = "Hey $name, you're level 1 😞 some resources won't be downloaded."
        else:
            text = "Hey $name, we couldn't verify your account level."
        self.query_one("#account_label", Label).update(Content.from_markup(text, name=app.username))
