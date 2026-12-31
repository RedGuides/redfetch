"""Interactive first-run wizard(s)"""

# Standard
import os
import platform
import json
import tempfile
import time
from pathlib import Path

# Third-party
from platformdirs import user_config_dir
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt, Confirm, PromptBase
from rich.text import Text
from rich.box import ASCII2
from tomlkit import TOMLDocument

# Custom
from redfetch import detecteq
from redfetch import servers
from redfetch import utils
from redfetch.config import ENVS, _descend_tables, load_config, own_pyapp_exe, save_config

console = Console()

# client and config dir banner
BANNER_COOLDOWN = 12 * 3600


def _banner_due(config_dir):
    """True unless the banner was shown within the cooldown window."""
    marker = os.path.join(config_dir, ".banner_shown")
    try:
        return (time.time() - os.path.getmtime(marker)) > BANNER_COOLDOWN
    except OSError:
        return True


def _mark_banner_shown(config_dir):
    try:
        Path(config_dir, ".banner_shown").touch()
    except OSError:
        pass


# zork-like prompt
class CustomPrompt(PromptBase):
    prompt_suffix = " > "


class CustomConfirm(Confirm):
    validate_error_message = "[prompt.invalid]The wizards look at you with a blank stare."


def get_rg_utility_paths():
    """Returns relevant paths from RedGuides Desktop Utility if installed."""
    settings_path = r"C:\ProgramData\RedGuides\DesktopUtility\settings\settings.json"
    relevant_keys = [
        "MQNextInstallLocation",
        "MQNextTestInstallLocation",
        "EmuInstallLocation",
        "MySeqLiveInstallLocation",
        "MySeqTestInstallLocation",
    ]

    if not os.path.exists(settings_path):
        return {}

    try:
        with open(settings_path, "r", encoding="utf-8-sig") as f:
            settings = json.load(f)
            return {k: v for k, v in settings.items() if k in relevant_keys and v}  # Only return non-empty paths
    except Exception:
        return {}


def _shape_problem(path: str) -> str | None:
    """Says why a drive root or other bad path is being refused"""
    # An empty or relative answer would install redfetch to wherever it was launched from.
    if not os.path.isabs(path):
        return f"'{path}' is not a full path. Enter something like C:\\redfetch."

    if Path(path) == Path(path).parent:
        suggestion = os.path.join(path, "redfetch")
        return (
            f"'{path}' is the root of a drive, which can cause permission errors. Use a subfolder such as {suggestion}."
        )

    return None


def _write_problem(config_dir: str) -> str | None:
    """Says why redfetch can't save settings in a directory."""
    if not os.path.isdir(config_dir):
        return f"'{config_dir}' is not a directory."

    try:
        with tempfile.NamedTemporaryFile(dir=config_dir, prefix=".redfetch-write-test-"):
            pass
    except OSError as e:
        return f"redfetch can't create files in '{config_dir}' ({e.strerror or e})."

    return None


def _reject_directory(problem: str) -> None:
    """Explains why a directory was turned down, then waits before the picker runs again."""
    console.print(f"[bold red]{problem}[/bold red]")
    console.print("[yellow]*Sigh* We will restart the directory selection process now.[/yellow]")
    Prompt.ask("\nPress Enter to continue")


def setup_directories():
    """Asks where to keep settings, reprompting until success."""
    default_config_dir = user_config_dir("redfetch", "RedGuides")
    windows_public_dir = os.path.expandvars(r"%PUBLIC%\redfetch") if platform.system() == "Windows" else None

    options = []
    if windows_public_dir:
        options.append(f"1. Windows Public Directory ({windows_public_dir})")
        options.append(f"2. OS Config Directory ({default_config_dir})")
        options.append("3. Custom Directory")
        default_choice = "1"
    else:
        options.append(f"1. OS Config Directory ({default_config_dir})")
        options.append("2. Custom Directory")
        default_choice = "1"

    choice_text = "\n".join(options)

    while True:
        panel = Panel(Text(choice_text, style="cyan"), expand=False)
        console.print(panel)

        choice = Prompt.ask(
            "Enter your choice", choices=[str(i) for i in range(1, len(options) + 1)], default=default_choice
        )

        if (windows_public_dir and choice == "3") or (not windows_public_dir and choice == "2"):
            # User wants a custom directory
            custom_dir = os.path.expanduser(
                os.path.normpath(Prompt.ask("Enter the path to your custom directory").strip())
            )

            # Screened before the "create it?" offer, so we never make a folder we'd refuse.
            problem = _shape_problem(custom_dir)
            if problem:
                _reject_directory(problem)
                continue

            # Check if the directory exists first
            if not os.path.isdir(custom_dir):
                console.print(f"[yellow]Directory does not exist: {custom_dir}[/yellow]")
                create_dir = CustomConfirm.ask("Would you like to create this directory?")
                if create_dir:
                    try:
                        os.makedirs(custom_dir, exist_ok=True)
                        console.print(f"[green]Directory created: {custom_dir}[/green]")
                    except Exception as e:
                        _reject_directory(f"Error creating directory: {e}")
                        continue
                else:
                    _reject_directory("Directory creation canceled.")
                    continue

            # At this point, the directory should exist (either pre-existing or newly created).
            if detecteq.is_valid_eq_dir(custom_dir):
                console.print(
                    Panel(
                        Text.from_markup(
                            "[bold red blink]WHAT THE FUCK ARE YOU DOING?!?!![/bold red blink]\n"
                            "There's an EQGame.exe in this path!!\n"
                            "Please select a different folder, please, thank you in advance. :pray:",
                            justify="center",
                        ),
                        title="[bold underline red]Critical Warning[/bold underline red]",
                        border_style="bold red",
                        expand=False,
                    )
                )
                choice = CustomPrompt.ask(
                    "[o]k,  /  [f] you, I'm staying",
                    choices=["o", "f"],
                    default="o",
                )
                if choice == "o":
                    continue

            # Use the custom directory if it exists and is valid
            config_dir = custom_dir

        elif windows_public_dir and choice == "1":
            config_dir = windows_public_dir
        else:
            config_dir = default_config_dir

        os.makedirs(config_dir, exist_ok=True)

        # The built-in choices get probed too, in case %PUBLIC% has been locked down.
        problem = _write_problem(config_dir)
        if problem:
            _reject_directory(problem)
            continue

        return config_dir


def create_first_run_flag(default_config_dir, chosen_config_dir):
    os.makedirs(default_config_dir, exist_ok=True)
    first_run_flag = os.path.join(default_config_dir, "first_run_complete")
    with open(first_run_flag, "w", encoding="utf-8") as f:
        f.write(chosen_config_dir)


def is_first_run(default_config_dir):
    first_run_flag = os.path.join(default_config_dir, "first_run_complete")
    return not os.path.exists(first_run_flag)


def is_configured(default_config_dir: str | None = None) -> bool:
    """Can initialize_config() proceed without interactive prompts?"""
    default_config_dir = default_config_dir or user_config_dir("redfetch", "RedGuides")
    try:
        # Older flags may use the system encoding.
        with open(os.path.join(default_config_dir, "first_run_complete"), encoding="utf-8", errors="replace") as f:
            config_dir = f.read().strip()
    except OSError:
        return False
    return os.path.exists(os.path.join(config_dir, ".env"))


def _read_env_file(env_file_path: str) -> str | None:
    """Read REDFETCH_ENV from an env file."""
    try:
        with open(env_file_path, "r", encoding="utf-8") as env_file:
            for line in env_file:
                line = line.strip()
                if line.startswith("REDFETCH_ENV="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def _show_env_banner(config_dir: str) -> None:
    """Show the active environment and configuration overrides."""
    # The config-specific value takes precedence over the process environment.
    env_from_file = _read_env_file(os.path.join(config_dir, ".env"))
    effective_env = env_from_file or os.environ.get("REDFETCH_ENV") or "LIVE"

    notice_lines: list[str] = [
        # Hand-edited tokens surface verbatim for support.
        f"[bold yellow]Client: [cyan]{ENVS.get(effective_env, effective_env)}[/cyan][/bold yellow]",
        f"Configuration directory: {config_dir}",
    ]

    base_url_override = os.environ.get("REDFETCH_BASE_URL")
    if base_url_override:
        notice_lines.append(f"[bold red]REDFETCH_BASE_URL:[/bold red] {base_url_override}")

    # API key authentication takes precedence over OAuth credentials.
    if os.environ.get("REDGUIDES_API_KEY"):
        notice_lines.append("[bold yellow]Auth:[/bold yellow] API key via REDGUIDES_API_KEY")
        if os.environ.get("REDGUIDES_USER_ID"):
            notice_lines.append("[bold yellow]Auth:[/bold yellow] REDGUIDES_USER_ID set")
    else:
        if os.environ.get("REDFETCH_OAUTH_CLIENT_ID"):
            notice_lines.append("[bold yellow]OAuth:[/bold yellow] Client ID set (REDFETCH_OAUTH_CLIENT_ID)")
        if os.environ.get("REDFETCH_OAUTH_CLIENT_SECRET"):
            notice_lines.append("[bold yellow]OAuth:[/bold yellow] Client secret set (REDFETCH_OAUTH_CLIENT_SECRET)")
        oauth_redirect_override = os.environ.get("REDFETCH_OAUTH_REDIRECT_URI")
        if oauth_redirect_override:
            notice_lines.append(f"[bold yellow]OAuth redirect:[/bold yellow] {oauth_redirect_override}")

    pypi_url_override = os.environ.get("REDFETCH_PYPI_URL")
    if pypi_url_override:
        notice_lines.append(f"[bold yellow]REDFETCH_PYPI_URL:[/bold yellow] {pypi_url_override}")

    # Explicit overrides bypass the normal banner cooldown.
    has_env_overrides = len(notice_lines) > 2
    if has_env_overrides or _banner_due(config_dir):
        console.print(Panel("\n".join(notice_lines), expand=False))
        _mark_banner_shown(config_dir)


def _greet_wizards() -> None:
    """Run the wizard greeting, exiting if the user declines."""
    castle_gate = (
        "[red]/ \\               / \\\n[/]"
        "[red]/   \\             /   \\\n[/]"
        "[red]([bright_black]_____[/])           ([bright_black]_____[/])\n[/]"
        "[bright_black]|   |  _   _   _  |   |[/]\n"
        "[bright_black]| O |_| |_| |_| |[/][bright_black]_| O |[/]\n"
        "[bright_black]|-  |[/]          [white]_[/]  [bright_black]| [white]-[/] |[/]\n"
        "[bright_black]|   |   - [red]_^_[/]     |   |[/]\n"
        "[bright_black]|  [white]_[/]|    [red]//[white]|[/]\\\\  [/]- |   |[/]\n"
        "[bright_black]|   |[/]   [red]///[white]|[/]\\\\\\  [/] [bright_black]|  [green])[/]|[/]\n"
        "[bright_black]|-  |_[/][red]  |||[white]|[/]|||[/]   [bright_black]|  [green]([/]|[/]\n"
        "[green])[/][bright_black]   |[/]   [red]|||[white]|[/]|||[/]   [bright_black]|- [green])[/]|[/]\n"
        "[green]([/][bright_black]___|___[/][red]|||[white]|[/]|||[/][bright_black]___|__[green]([/]|[/]\n"
        " [yellow](      ([/]\n"
        "   [yellow]\\      \\\n[/]"
        "     [yellow])      )[/]\n"
        "     [yellow]|      |[/]\n"
        "     [yellow](      ([/]\n"
        "       [yellow]\\      \\\n[/]"
    )

    greeting_panel = Panel.fit(
        Text.from_markup(
            f"{castle_gate}\n"
            "[bright_black]Six wizards, unnaturally identical in their red robes, meet you at the gate. They /wave and /say in chorus:[/]\n"
            '[bold cyan][italic]"Hail, and well met, wayfarer. Art thou [/italic][bright_white]\\[ready][/bright_white][italic] to cleave thy soul manifold, and become thyself a great company?"[/italic][/bold cyan]',
            justify="center",
        ),
        style="white on black",
        border_style="dim bright_red",
        box=ASCII2,
    )
    console.print(greeting_panel)
    # Get user response to the wizard
    response = CustomPrompt.ask().lower()

    while any(word in response for word in ["what", "huh", "idk"]) or response == "":
        console.print(
            '\nThe wizards seem annoyed and speak plainly, [italic][bold cyan]"We\'re talking about multiboxing EQ. Wanna do that?"[/italic][/bold cyan]'
        )
        response = CustomPrompt.ask().lower()

    if any(word in response for word in ["ready", "yes", "sure", "yup", "aye", "ok", "okay"]) or response == "y":
        console.print("\nThe wizards /nod and beckon you to enter.")
        console.print(
            '\n[bold cyan][italic]"Where shall we lay the hall of settings? Thou may wish to tinker with its keys in days yet to come."\n[italic][/bold cyan]'
        )
    elif any(word in response for word in ["no", "nope", "nah", "nay"]) or response == "n":
        console.print('\n[bold red]The wizards point to the sky with their longest finger ... "BEGONE!"[/bold red]')
        Prompt.ask("\nPress Enter to continue")
        raise SystemExit(1)
    elif any(
        phrase in response for phrase in ["xyzzy", "plugh", "hello sailor", "mailbox", "east", "leave house", "grue"]
    ):
        console.print(
            "\nAs you utter the ancient words, the wizards eyes widen."
            '\n[bold cyan][italic]"Ah, a fellow traveler of twisty passages!"[/italic][/bold cyan]'
        )
        console.print(
            "\nWith a grand, unified, sweeping gesture, the wizards reveal a hidden passage into the castle."
            '\n[bold cyan][italic]"Step forth, brave soul, and enter many lives, each fraught with peril and wonder alike."[/italic][/bold cyan]'
            '\nThey look at your empty hands and add, [bold cyan][italic]"You\'ll need this."[/italic][/bold cyan]'
            "\nA brass lantern is summoned into your possession."
        )
        console.print('\n[bold cyan][italic]"Where shall we record your preferences?"[/italic][/bold cyan]')
    else:
        console.print(
            '\n[bold red]The wizards shake their heads sadly, "Your riddle eludes us. Perhaps you should go east."[/bold red]'
        )
        Prompt.ask("\nPress Enter to continue")
        raise SystemExit(1)


def pick_option(question: str, options: list[str], none_label: str) -> int | None:
    """Ask with a numbered list; None when the user picks none_label, the last one."""
    console.print(f"\n{question}")
    for number, option in enumerate((*options, none_label), start=1):
        console.print(f"  {number}. {escape(option)}", highlight=False)
    numbers = [str(number) for number in range(1, len(options) + 2)]
    choice = int(Prompt.ask("Enter your choice", choices=numbers)) - 1
    return choice if choice < len(options) else None


def describe_folder(candidate: detecteq.Candidate) -> str:
    return f"{candidate.path}   ({candidate.source})"


def _find_eq_folders(doc: TOMLDocument) -> bool:
    """Set the EverQuest folders we're sure of and ask about the rest; True when doc changed."""
    tables = {env: _descend_tables(doc, [env]) for env in ENVS}

    def search(env: str) -> list[detecteq.Candidate]:
        mq_folder = servers._walk_get(tables[env], ("SPECIAL_RESOURCES", utils.get_current_vvmq_id(env), "custom_path"))
        return detecteq.search_for(env, tables, mq_folder)

    found = {}
    for env in ENVS:
        match = detecteq.settled(search(env))
        if match:
            tables[env]["EQPATH"] = match.path
            found[env] = match
    unsettled = {env: candidates for env in ENVS if (candidates := search(env))}
    if not found and not unsettled:
        return False

    console.print('\n[bold cyan][italic]"Behold, an elder realm forged before Napster\'s rise[/italic]":[/bold cyan]')
    if found:
        console.print("\n[yellow]EverQuest folders found:[/yellow]")
        for env in ENVS:
            if env in found:
                console.print(f"  {ENVS[env]:<6} {escape(describe_folder(found[env]))}", highlight=False)
    _ask_eq_folders(tables, unsettled)
    console.print("\n[cyan]You can change these in Settings.[/cyan]")
    return True


def _ask_eq_folders(tables: dict, unsettled: dict[str, list[detecteq.Candidate]]) -> None:
    """Ask which of a client's folders to use, and which client an unknown folder is for."""

    def decline(env: str, candidates: list[detecteq.Candidate]) -> None:
        tables[env][detecteq.DECLINED_KEY] = [
            *(tables[env].get(detecteq.DECLINED_KEY) or []),
            *(c.path for c in candidates),
        ]

    unknown: dict[detecteq.Candidate, list[str]] = {}
    for env, candidates in unsettled.items():
        if not candidates[0].sure:
            for candidate in candidates:
                unknown.setdefault(candidate, []).append(env)
            continue
        choice = pick_option(
            f"[yellow]Which is your {ENVS[env]} EverQuest folder?[/yellow]",
            [describe_folder(candidate) for candidate in candidates],
            "Skip",
        )
        if choice is None:
            decline(env, candidates)
        else:
            tables[env]["EQPATH"] = candidates[choice].path

    answered = set()
    for candidate, envs in unknown.items():
        envs = [env for env in envs if env not in answered]
        if not envs:
            continue
        choice = pick_option(
            f"[yellow]Which client is this folder for?[/yellow]\n[cyan]{escape(describe_folder(candidate))}[/cyan]",
            [ENVS[env] for env in envs],
            "Skip",
        )
        if choice is None:
            for env in envs:
                decline(env, [candidate])
        else:
            tables[envs[choice]]["EQPATH"] = candidate.path
            answered.add(envs[choice])


def first_run_setup():
    default_config_dir = user_config_dir("redfetch", "RedGuides")

    # CI cannot complete the interactive setup.
    if os.environ.get("CI") == "true":
        config_dir = default_config_dir
        os.makedirs(config_dir, exist_ok=True)
        create_first_run_flag(default_config_dir, config_dir)
        return config_dir

    # Load existing settings early
    settings_file = os.path.join(default_config_dir, "settings.local.toml")
    doc = load_config(settings_file)

    if not is_first_run(default_config_dir):
        with open(os.path.join(default_config_dir, "first_run_complete"), "r", encoding="utf-8", errors="replace") as f:
            config_dir = f.read().strip()

        problem = _shape_problem(config_dir)
        if problem:
            console.print(f"[bold red]Your saved configuration directory can't be used:[/bold red] {problem}")
            console.print("[yellow]Rerunning setup so you can pick another one.[/yellow]")
        elif os.path.exists(os.path.join(config_dir, ".env")):
            _show_env_banner(config_dir)
            return config_dir
        else:
            console.print("[bold red]The .env file was not found. Rerunning setup.[/bold red]")

    _greet_wizards()

    config_dir = setup_directories()
    create_first_run_flag(default_config_dir, config_dir)
    console.print(Panel(f"[bold green]Configuration directory: {config_dir}[/bold green]", expand=False))

    settings_file = os.path.join(config_dir, "settings.local.toml")
    doc = load_config(settings_file)

    # Handle RedGuides Utility paths
    utility_paths = get_rg_utility_paths()
    if utility_paths:
        console.print(
            '\n[bold cyan][italic]"Lo, we have unearthed eld halls of the RedGuides Launcher. Wilt thou make use of this trove?"[/italic][/bold cyan]'
        )

        # Map utility paths to their corresponding TOML sections and resource IDs
        path_mappings = {
            "MQNextInstallLocation": ("LIVE.SPECIAL_RESOURCES.1974", "Very Vanilla MQ Live"),
            "MQNextTestInstallLocation": ("TEST.SPECIAL_RESOURCES.2218", "Very Vanilla MQ Test"),
            "EmuInstallLocation": ("EMU.SPECIAL_RESOURCES.60", "Very Vanilla MQ RoF2"),
            "MySeqLiveInstallLocation": ("LIVE.SPECIAL_RESOURCES.151", "MySEQ Live"),
            "MySeqTestInstallLocation": ("TEST.SPECIAL_RESOURCES.164", "MySEQ Test"),
        }

        settings_updated = False
        for path_type, path in utility_paths.items():
            if path_type not in path_mappings:
                continue

            table_path_str, friendly_name = path_mappings[path_type]

            # Retrieve or create the current section in the TOML document
            current_section = _descend_tables(doc, table_path_str.split("."))

            # Set opt_in = true since we detected an existing directory
            if not current_section.get("opt_in", False):
                current_section["opt_in"] = True
                settings_updated = True

            # Retrieve existing path from settings
            existing_path = current_section.get("custom_path", None)

            if existing_path:
                if existing_path == path:
                    console.print(
                        f"\n[green]{friendly_name} path is already set to the detected path:[/green] [yellow]{path}[/yellow]"
                    )
                    continue  # Skip to the next path
                else:
                    console.print(
                        f"\n[cyan]Existing {friendly_name} path found in your settings:[/cyan] [yellow]{existing_path}[/yellow]"
                    )
                    console.print(f"[yellow]{friendly_name} detected at:[/yellow]\n[cyan]{path}[/cyan]")
                    prompt_msg = f"Do you want to overwrite the existing {friendly_name} path with the detected one?"
            else:
                console.print(f"\n[yellow]{friendly_name} detected at:[/yellow]\n[cyan]{path}[/cyan]")
                prompt_msg = f"Use this as your {friendly_name} path?"

            if CustomConfirm.ask(prompt_msg):
                current_section["custom_path"] = path
                settings_updated = True
                console.print(Panel(f"[bold green]{friendly_name}: {path}[/bold green]", expand=False))
            else:
                console.print(f"[cyan]No changes made to {friendly_name} path.[/cyan]")

        if settings_updated:
            save_config(settings_file, doc)

    # AutoLogin may know the correct EQ folder, so check there first
    try:
        if _find_eq_folders(doc):
            save_config(settings_file, doc)
    except Exception as e:
        console.print(f"[bold red]Error handling EverQuest folders: {escape(str(e))}[/bold red]")

    # Windows-only: optional Desktop shortcut (ask last)
    if platform.system() == "Windows":
        from redfetch import desktop_shortcut

        # Default "yes" for standalone exe users, "no" for pipx/terminal users.
        default_choice = own_pyapp_exe() is not None

        console.print('\n[bold cyan][italic]"Shall we set a signe upon thy fair anime wallpaper?"[/italic][/bold cyan]')
        wants_shortcut = CustomConfirm.ask(
            "Create Desktop shortcut?",
            default=default_choice,
        )

        if wants_shortcut:
            shortcut_path = desktop_shortcut.create_shortcut()
            console.print(f"[green]Desktop shortcut created:[/green] {shortcut_path}")

    return config_dir


if __name__ == "__main__":
    first_run_setup()
