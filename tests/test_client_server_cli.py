"""Tests for switching client environments and RoF2 servers."""

from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner
from conftest import TEST_HOST, _client_folder, _eq_folder, _install_settings, flat_output

from redfetch import config, detecteq, main, servers, utils
from redfetch.main import Env

runner = CliRunner()


@pytest.fixture
def cli_env(monkeypatch):
    """Provide fake settings and an ordered call log."""
    fake = SimpleNamespace(ENV="LIVE", active_server=None)
    fake.from_env = lambda env: SimpleNamespace(
        as_dict=lambda: {"env": env},
        # Env-scoped like the real thing: only a multi-server env can hold one.
        get=lambda key, default=None: (
            fake.active_server if key == "ACTIVE_SERVER" and env in config.MULTI_SERVER_ENVS else default
        ),
    )
    calls = []

    def fake_switch_environment(new_env):
        calls.append(("client", new_env))
        fake.ENV = new_env

    def fake_switch_to_generic(env):
        calls.append(("bare", env))
        fake.active_server = None
        return []

    def fake_switch_server(slug):
        calls.append(("server", slug))
        return []  # the real one always returns a notices list

    monkeypatch.setattr(config, "settings", fake)
    monkeypatch.setattr(config, "initialize_config", lambda: fake)
    monkeypatch.setattr(config, "switch_environment", fake_switch_environment)
    monkeypatch.setattr(servers, "switch_server", fake_switch_server)
    monkeypatch.setattr(servers, "switch_to_generic", fake_switch_to_generic)
    monkeypatch.setattr(
        servers,
        "add_server",
        lambda slug, **kwargs: calls.append(("add", slug, kwargs.get("eqpath"))),
    )
    monkeypatch.setattr(servers, "list_servers", lambda env="EMU": {})
    monkeypatch.setattr(servers, "is_server_configured", lambda slug, env="EMU": False)
    return fake, calls


def _set_known_server(monkeypatch, slug="thegrind", label="The Grind", configured=True):
    monkeypatch.setattr(servers, "list_servers", lambda env="EMU": {slug: {"label": label}})
    monkeypatch.setattr(servers, "is_server_configured", lambda s, env="EMU": configured)


# The client command and the deprecated client tokens


def test_client_command_switches_client(cli_env):
    fake, calls = cli_env
    main.client_command(env=Env.EMU)
    assert calls == [("client", "EMU")]
    assert fake.ENV == "EMU"


def test_client_command_leaves_active_server(cli_env):
    """The un-amended C5 contract: a client switch resumes the active server."""
    fake, calls = cli_env
    fake.ENV = "EMU"
    fake.active_server = "lazarus"

    main.client_command(env=Env.EMU)

    assert calls == [("client", "EMU")]
    assert fake.active_server == "lazarus"


def test_token_switches_client_case_insensitively(cli_env):
    fake, calls = cli_env
    main.server_command(server="emu")
    assert calls == [("client", "EMU")]
    assert fake.ENV == "EMU"


def test_token_via_server_command_leaves_active_server(cli_env):
    """Same un-amended contract through the deprecated 'server <token>' spelling."""
    fake, calls = cli_env
    fake.ENV = "EMU"
    fake.active_server = "lazarus"

    main.server_command(server="emu")

    assert calls == [("client", "EMU")]
    assert fake.active_server == "lazarus"


def test_token_via_server_command_does_not_nag(cli_env, capsys):
    """Tokens are cheap to handle, so no deprecation note."""
    main.server_command(server="emu")
    assert "redfetch client" not in capsys.readouterr().out


def test_legacy_switch_env_enum_still_accepted(cli_env):
    """An Env instance still routes as a client token (str-subclass robustness)."""
    _, calls = cli_env
    main.server_command(server=Env.TEST)
    assert calls == [("client", "TEST")]


def test_env_enum_pins_envs():
    """The CLI's client-token axis stays in lockstep with config.ENVS."""
    assert set(Env) == set(config.ENVS)


@pytest.mark.parametrize(
    "typed, token",
    [
        ("EMU", "EMU"),
        ("emu", "EMU"),
        ("RoF2", "EMU"),
        ("rof2", "EMU"),
        (" rof2 ", "EMU"),
        ("live", "LIVE"),
        ("Test", "TEST"),
    ],
)
def test_env_token_accepts_token_or_label_any_case(typed, token):
    assert config.env_token(typed) == token


@pytest.mark.parametrize("typed", ["titanium", "", "lazarus", "emu (rof2)"])
def test_env_token_rejects_non_clients(typed):
    assert config.env_token(typed) is None


# The bare-setup token


def test_server_none_switches_to_bare_setup(cli_env, capsys):
    fake, calls = cli_env
    fake.ENV = "EMU"
    fake.active_server = "lazarus"

    main.server_command(server="none")

    assert calls == [("bare", "EMU")]
    assert fake.active_server is None
    assert "Server: Any RoF2 server" in capsys.readouterr().out


def test_server_none_noop_when_already_bare(cli_env):
    fake, calls = cli_env
    fake.ENV = "EMU"
    main.server_command(server="none")
    assert calls == []


def test_server_none_rejected_on_single_server_client(cli_env):
    _, calls = cli_env
    with pytest.raises(typer.BadParameter, match="redfetch client rof2"):
        main.server_command(server="none")
    assert calls == []


# RoF2 server slugs


def test_slug_dispatches_to_switch_server(cli_env, monkeypatch):
    fake, calls = cli_env
    fake.ENV = "EMU"
    _set_known_server(monkeypatch)
    main.server_command(server="thegrind")
    assert calls == [("server", "thegrind")]


def test_slug_from_live_switches_client_first(cli_env, monkeypatch):
    fake, calls = cli_env
    _set_known_server(monkeypatch)
    main.server_command(server="thegrind")
    assert calls == [("client", "EMU"), ("server", "thegrind")]
    assert fake.ENV == "EMU"


def test_unconfigured_known_slug_prompts_then_configures(cli_env, monkeypatch, tmp_path):
    fake, calls = cli_env
    fake.ENV = "EMU"
    _set_known_server(monkeypatch, slug="lazarus", label="Project Lazarus", configured=False)
    folder = _eq_folder(tmp_path)
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: str(folder))
    main.server_command(server="lazarus")
    assert calls == [("add", "lazarus", str(folder)), ("server", "lazarus")]


def test_folder_without_eqgame_at_prompt_rejected(cli_env, monkeypatch, tmp_path):
    fake, calls = cli_env
    fake.ENV = "EMU"
    _set_known_server(monkeypatch, slug="lazarus", configured=False)
    not_eq = tmp_path / "NotEverQuest"
    not_eq.mkdir()
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: str(not_eq))
    with pytest.raises(typer.BadParameter, match="eqgame.exe"):
        main.server_command(server="lazarus")
    # A refusal adds nothing and never switches.
    assert calls == []


def test_a_folder_inside_everquest_at_prompt_is_taken_as_everquest(cli_env, monkeypatch, tmp_path):
    fake, calls = cli_env
    fake.ENV = "EMU"
    _set_known_server(monkeypatch, slug="lazarus", configured=False)
    folder = _eq_folder(tmp_path)
    (folder / "uifiles").mkdir()
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: str(folder / "uifiles"))
    main.server_command(server="lazarus")
    assert calls[0] == ("add", "lazarus", str(folder))


def test_server_add_says_which_folder_it_used(cli_env, monkeypatch, tmp_path, capsys):
    """A folder near EverQuest is taken as EverQuest, so it can differ from the one you gave."""
    _fake, calls = cli_env
    monkeypatch.setattr(servers, "is_known_server", lambda slug, env: False)
    monkeypatch.setattr(servers, "env_for_slug", lambda slug: None)
    lazarus = _client_folder(tmp_path / "EQ Servers", "Lazarus", "login.example.net")
    main._server_add(
        "takp",
        eqpath=tmp_path / "EQ Servers",
        label=None,
        patcher_url=None,
        patcher_exe=None,
        guide=None,
        shortname=None,
    )
    assert calls == [("add", "takp", str(lazarus))]
    assert str(lazarus) in capsys.readouterr().out.replace("\n", "")


def test_another_clients_folder_at_prompt_warns_but_is_added(cli_env, monkeypatch, tmp_path, capsys):
    """eqhost.txt can be edited, so it isn't grounds for a refusal."""
    fake, calls = cli_env
    fake.ENV = "EMU"
    _set_known_server(monkeypatch, slug="lazarus", configured=False)
    folder = _client_folder(tmp_path, "EQ", TEST_HOST)
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: str(folder))
    main.server_command(server="lazarus")
    assert calls[0] == ("add", "lazarus", str(folder))
    assert "That looks like a Test folder, not a RoF2 one." in capsys.readouterr().out


# `redfetch update` asking about an EverQuest folder


@pytest.fixture
def unsure_folder(tmp_path, registry, monkeypatch):
    """Live has no folder, and the one on this PC has no readable host."""
    _install_settings(tmp_path, monkeypatch, env="LIVE")
    monkeypatch.setattr(main.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    folder = _client_folder(tmp_path, "EQ")
    registry.ran(folder)
    return folder


def _live_eqpath():
    return config.settings.from_env("LIVE").get("EQPATH")


def test_update_asks_about_an_unsure_folder_and_saves_it(unsure_folder, monkeypatch, capsys):
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: "1")
    main._ask_eq_folder()
    assert _live_eqpath() == str(unsure_folder)
    assert "Is one of these your Live EverQuest folder?" in capsys.readouterr().out


def test_update_asks_before_it_updates(monkeypatch):
    order = []
    monkeypatch.setattr(main, "initialize_db_only", lambda client=None: ("db", "path"))
    monkeypatch.setattr(main, "_ask_eq_folder", lambda: order.append("ask"))
    monkeypatch.setattr(main, "update_command_async", lambda **kwargs: None)
    monkeypatch.setattr(main.asyncio, "run", lambda coroutine: order.append("update"))
    main.update_command(force=False, client=None, headless=False, old_client_flag=None)
    assert order == ["ask", "update"]


def test_update_takes_a_no_for_good(unsure_folder, monkeypatch):
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: "2")
    main._ask_eq_folder()
    assert not _live_eqpath()
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: pytest.fail("asked again"))
    main._ask_eq_folder()


def test_ctrl_c_isnt_a_no(unsure_folder, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(main.Prompt, "ask", interrupted)
    main._ask_eq_folder()
    assert detecteq.search("LIVE") != []


def test_update_doesnt_ask_without_a_person(unsure_folder, monkeypatch):
    monkeypatch.setattr(main.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: pytest.fail("asked"))
    main._ask_eq_folder()


# `redfetch update` offering maps to level 1


@pytest.fixture
def level_checks(tmp_path, monkeypatch):
    """A level 1 member on Live at a real terminal, with an EverQuest folder and no maps.
    Returns the account lookups made."""
    _install_settings(tmp_path, monkeypatch, f"[LIVE]\nEQPATH = '{_eq_folder(tmp_path)}'\n", env="LIVE")
    monkeypatch.setattr(main.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    checks = []

    async def level_1(headers):
        checks.append(headers)
        return SimpleNamespace(is_level_2=False)

    monkeypatch.setattr(main.api, "get_sync_info", level_1)
    return checks


def _live_maps():
    specials = config.settings.from_env("LIVE").SPECIAL_RESOURCES
    return {name for name, resource_id in config.MAPS_MAP.items() if specials[resource_id].get("opt_in")}


@pytest.mark.parametrize(
    "answer, maps",
    [
        ("1", {"brewall"}),
        ("2", {"good"}),
        ("3", {"brewall", "good"}),
        ("4", set()),
    ],
)
async def test_update_offers_level_1_maps_once(level_checks, monkeypatch, capsys, answer, maps):
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: answer)
    await main._offer_maps({})
    assert _live_maps() == maps
    assert f"Watch a UI and it installs too: {utils.UI_CATEGORY_URL}" in capsys.readouterr().out.replace("\n", "")

    # The account is only looked up while there's still a question to ask.
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: pytest.fail("asked again"))
    await main._offer_maps({})
    assert len(level_checks) == 1


async def test_ctrl_c_at_the_maps_offer_isnt_an_answer(level_checks, monkeypatch):
    """As with the folder question. A real Ctrl+C here also stops the update, since the
    prompt runs inside the event loop, so nobody has said no to maps. The same goes for a
    script whose input is NUL: on Windows that passes for a terminal, then can't be read."""

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(main.Prompt, "ask", interrupted)
    await main._offer_maps({})
    assert utils.maps_offer_wanted()


async def test_level_2_isnt_offered_maps(level_checks, monkeypatch):
    async def level_2(headers):
        return SimpleNamespace(is_level_2=True)

    monkeypatch.setattr(main.api, "get_sync_info", level_2)
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: pytest.fail("asked"))
    await main._offer_maps({})
    assert utils.maps_offer_wanted()  # still unasked, should they lapse


@pytest.mark.parametrize("why_not", ["nobody there", "folder gone", "maps on"])
async def test_maps_arent_offered_when_they_dont_fit(level_checks, monkeypatch, tmp_path, why_not):
    if why_not == "nobody there":
        monkeypatch.setattr(main.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    elif why_not == "folder gone":  # still saved, as when its drive is unplugged
        config.update_setting(["EQPATH"], str(tmp_path / "unplugged"), env="LIVE")
    else:
        config.update_setting(["SPECIAL_RESOURCES", config.MAPS_MAP["brewall"], "opt_in"], True, env="LIVE")
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: pytest.fail("asked"))
    await main._offer_maps({})
    assert level_checks == []


async def test_update_offers_maps_first_and_drops_the_level_warning(level_checks, monkeypatch, capsys):
    """The warning said "some resources will not be downloadable" on every run. The plan
    summary's one line now says how many, and why."""
    order = []

    async def headers():
        return {}

    async def update(db_path, headers):
        order.append("update")

    monkeypatch.setattr(main, "sweep_stale_update_debris", lambda: None)
    monkeypatch.setattr(main.auth, "get_api_headers", headers)
    monkeypatch.setattr(main, "handle_download_watched_async", update)
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: order.append("maps") or "4")
    await main.update_command_async(db_name="db", db_path="path", force=False)
    assert order == ["maps", "update"]
    assert "level 2" not in capsys.readouterr().out


def test_blank_folder_at_prompt_rejected(cli_env, monkeypatch):
    fake, calls = cli_env
    fake.ENV = "EMU"
    _set_known_server(monkeypatch, slug="lazarus", configured=False)
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: "   ")
    with pytest.raises(typer.BadParameter, match="folder"):
        main.server_command(server="lazarus")
    assert calls == []


# Rejections


@pytest.mark.parametrize("value", ["The Grind", "grind!", "grind/zek", "grind.zek"])
def test_invalid_server_names_rejected(cli_env, value):
    _, calls = cli_env
    with pytest.raises(typer.BadParameter):
        main.server_command(server=value)
    assert calls == []


def test_unknown_slug_lists_servers_and_points_at_client(cli_env, monkeypatch):
    _, calls = cli_env
    _set_known_server(monkeypatch, slug="lazarus")
    with pytest.raises(typer.BadParameter) as exc_info:
        main.server_command(server="nope")
    message = str(exc_info.value)
    assert "none" in message and "lazarus" in message
    assert "redfetch client" in message and "RoF2" in message
    assert calls == []


def test_blocked_switch_exits_nonzero(cli_env, monkeypatch):
    """Writer guard failures become a normal CLI exit."""
    fake, _ = cli_env
    fake.ENV = "EMU"
    _set_known_server(monkeypatch)
    monkeypatch.setattr(
        servers,
        "switch_server",
        lambda slug: (_ for _ in ()).throw(servers.ServerSwitchError("no EverQuest folder yet")),
    )
    with pytest.raises(typer.Exit) as exc_info:
        main.server_command(server="thegrind")
    assert exc_info.value.exit_code == 1


# Typing a client by label (the CLI parser hook; config.env_token does the matching)


def _cli_calls(monkeypatch):
    """CliRunner harness: record what the parsed client resolved to instead of switching."""
    calls = []
    monkeypatch.setattr(config, "initialize_config", lambda: None)
    monkeypatch.setattr(main, "_switch_client", lambda token: calls.append(("client", token)))
    monkeypatch.setattr(
        main, "initialize_db_only", lambda client=None: (calls.append(("db", client)), ("db", "path"))[1]
    )
    monkeypatch.setattr(main.asyncio, "run", lambda coro: coro.close())
    return calls


@pytest.mark.parametrize("typed", ["emu", "EMU", "rof2", "RoF2"])
def test_client_command_accepts_token_or_label(monkeypatch, typed):
    calls = _cli_calls(monkeypatch)
    result = runner.invoke(main.app, ["client", typed])
    assert result.exit_code == 0, result.output
    assert calls == [("client", "EMU")]


def test_server_command_accepts_client_label(monkeypatch):
    """`redfetch server rof2` switches the client the same way `server emu` does."""
    calls = _cli_calls(monkeypatch)
    result = runner.invoke(main.app, ["server", "rof2"])
    assert result.exit_code == 0, result.output
    assert calls == [("client", "EMU")]


@pytest.mark.parametrize("typed", ["rof2", "EMU"])
def test_per_run_override_accepts_token_or_label(monkeypatch, typed):
    calls = _cli_calls(monkeypatch)
    result = runner.invoke(main.app, ["update", "--client", typed])
    assert result.exit_code == 0, result.output
    assert calls == [("db", Env.EMU)]


def test_legacy_switch_env_accepts_label(monkeypatch):
    calls = _cli_calls(monkeypatch)
    result = runner.invoke(main.app, ["--switch-env", "rof2"])
    assert result.exit_code == 0, result.output
    assert calls == [("client", "EMU")]


@pytest.mark.parametrize("argv", [["client", "titanium"], ["update", "--client", "titanium"]])
def test_unknown_client_is_a_usage_error_listing_choices(monkeypatch, argv):
    calls = _cli_calls(monkeypatch)
    result = runner.invoke(main.app, argv)
    assert result.exit_code == 2
    out = flat_output(result)
    assert "'titanium' is not a client" in out
    assert "LIVE, TEST, or RoF2" in out  # plain: typer's error box doesn't render markup
    assert calls == []


@pytest.mark.parametrize("command", ["client", "update"])
def test_help_lists_clients_with_labels(command):
    result = runner.invoke(main.app, [command, "--help"])
    assert result.exit_code == 0
    assert "TEST, or RoF2" in flat_output(result)


# Per-run override flags


def test_old_client_flags_are_hidden_wherever_client_is():
    """Every command with --client still accepts --server and -s, hidden from help."""
    commands = typer.main.get_command(main.app).commands
    with_client = [c for c in commands.values() if any("--client" in p.opts for p in c.params)]
    assert with_client
    for command in with_client:
        legacy = [p for p in command.params if p.hidden and {"--server", "-s"} <= set(p.opts)]
        assert len(legacy) == 1, f"{command.name} lacks a hidden --server/-s"


@pytest.mark.parametrize("flag", ["--server", "-s"])
def test_old_client_flags_work_with_a_warning(monkeypatch, flag):
    """The old flags still pick the client, and the warning stays off stdout."""
    calls = _cli_calls(monkeypatch)
    result = runner.invoke(main.app, ["update", flag, "rof2"])
    assert result.exit_code == 0, result.output
    assert calls == [("db", Env.EMU)]
    assert "are deprecated" in result.stderr
    assert "are deprecated" not in result.stdout


# `redfetch download`


def test_download_refuses_a_bad_id_before_logging_in(monkeypatch):
    """The login can open a browser, which a typo shouldn't cause."""
    calls = _cli_calls(monkeypatch)
    result = runner.invoke(main.app, ["download", "https://example.com/x.123"])
    assert result.exit_code == 2
    assert "Neither a redguides.com URL nor a valid resource id" in flat_output(result)
    assert calls == []


@pytest.mark.parametrize("typed", ["151", " 151 ", "https://www.redguides.com/community/resources/redfetch.151/"])
def test_download_takes_an_id_or_a_url(monkeypatch, typed):
    monkeypatch.setattr(main, "initialize_db_only", lambda client=None: ("db", "path"))
    synced = []

    async def fake_headers():
        return {}

    async def fake_sync(db_path, headers, resource_ids):
        synced.append(resource_ids)

    monkeypatch.setattr(main.auth, "get_api_headers", fake_headers)
    monkeypatch.setattr(main.sync, "run_sync", fake_sync)
    result = runner.invoke(main.app, ["download", typed])
    assert result.exit_code == 0, result.output
    assert synced == [["151"]]
