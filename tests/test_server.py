#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

import re
import signal
import subprocess
import sys
import threading
import tomllib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from mcp.client import Client
from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.types import LIST_SKILLS, ListSkillsRequestParams
from mcp.server.mcpserver import MCPServer

import pypowsybl_mcp
from pypowsybl_mcp.server import register_tools


@pytest.fixture
def mcp():
    return MCPServer("TestServer")


def test_register_tools(mcp):
    with (
        patch("pypowsybl_mcp.server.register_io_tools") as mock_io,
        patch("pypowsybl_mcp.server.register_network_tools") as mock_network,
        patch("pypowsybl_mcp.server.register_extension_tools") as mock_extensions,
        patch("pypowsybl_mcp.server.register_visualization_tools") as mock_viz,
        patch("pypowsybl_mcp.server.register_loadflow_tools") as mock_lf,
        patch("pypowsybl_mcp.server.register_security_tools") as mock_sa,
        patch("pypowsybl_mcp.server.register_sensitivity_tools") as mock_sens,
        patch("pypowsybl_mcp.server.register_session_tools") as mock_session,
        patch("pypowsybl_mcp.server.register_code_tools") as mock_code,
        patch("pypowsybl_mcp.server.discover_and_load_plugins") as mock_plugins,
    ):
        register_tools(mcp)

        mock_io.assert_called_once()
        mock_network.assert_called_once()
        mock_extensions.assert_called_once()
        mock_viz.assert_called_once()
        mock_lf.assert_called_once()
        mock_sa.assert_called_once()
        mock_sens.assert_called_once()
        mock_session.assert_called_once()
        mock_code.assert_called_once()
        mock_plugins.assert_called_once()


@pytest.mark.asyncio
async def test_download_file_endpoint_handler():
    from pypowsybl_mcp.server import download_file_endpoint_handler

    mock_request = MagicMock()

    with patch("pypowsybl_mcp.server.download_file_endpoint") as mock_endpoint:
        mock_endpoint.return_value = MagicMock()
        await download_file_endpoint_handler(mock_request)
        mock_endpoint.assert_called_once_with(mock_request)


#: Upper bound of a tool description, whitespace collapsed (about 500 tokens).
#: A description says what the tool does, when to use it and its arguments;
#: procedures belong in the skills (pypowsybl_mcp/skills).
MAX_DESCRIPTION_CHARS = 2000


@pytest.mark.asyncio
async def test_tool_descriptions_stay_short():
    test_mcp = MCPServer("TestServer")
    register_tools(test_mcp)

    too_long = {}
    for tool in await test_mcp.list_tools():
        size = len(" ".join((tool.description or "").split()))
        if size > MAX_DESCRIPTION_CHARS:
            too_long[tool.name] = size
    assert not too_long, f"Move procedures to a skill: {too_long}"


def _all_skills():
    from pypowsybl_mcp.plugins.grid_extension.plugin import SKILL_DIR
    from pypowsybl_mcp.server import SKILLS_DIR

    return list(SkillCatalog(SKILLS_DIR, SKILL_DIR).skills.values())


def test_skills_follow_the_agent_skills_layout():
    """<name>/SKILL.md, as Claude and pydantic-ai read skills."""
    from pypowsybl_mcp.server import SKILLS_DIR

    # no skill left as a loose markdown file
    assert not list(SKILLS_DIR.glob("*.md"))
    skills = _all_skills()  # SkillCatalog checks the name against the directory
    assert len(skills) == 7
    for skill in skills:
        assert re.fullmatch(r"pypowsybl-[a-z0-9]+(-[a-z0-9]+)*", skill.name)
        assert len(skill.name) <= 64
        assert len(skill.description) <= 1024


def test_the_package_data_holds_every_skill_file():
    """The other tests read the source tree: a wheel only gets these patterns."""
    package = Path(pypowsybl_mcp.__file__).parent
    pyproject = tomllib.loads((package.parent / "pyproject.toml").read_text("utf-8"))
    patterns = pyproject["tool"]["setuptools"]["package-data"]["pypowsybl_mcp"]
    packaged = {path for pattern in patterns for path in package.glob(pattern)}

    skills = set(package.glob("**/skills/*/SKILL.md"))
    assert len(skills) == len(_all_skills())
    skill_files = {
        path for skill in skills for path in skill.parent.rglob("*") if path.is_file()
    }
    assert skill_files <= packaged


def test_the_skills_name_each_of_their_files():
    """A file is only read when SKILL.md names it, by its path in the skill."""
    package = Path(pypowsybl_mcp.__file__).parent
    for skill in package.glob("**/skills/*/SKILL.md"):
        files = {
            path.relative_to(skill.parent).as_posix()
            for path in skill.parent.rglob("*.md")
            if path != skill
        }
        named = {
            page: set(re.findall(r"`(references/[^`]+)`", page.read_text("utf-8")))
            for page in skill.parent.rglob("*.md")
        }
        assert named[skill] == files, skill.parent.name
        for page, names in named.items():
            assert names <= files, page


def test_the_server_instructions_name_every_skill():
    from pypowsybl_mcp.server import SERVER_INSTRUCTIONS, mcp

    for skill in _all_skills():
        assert skill.name in SERVER_INSTRUCTIONS
    assert mcp.instructions == SERVER_INSTRUCTIONS


@pytest.mark.asyncio
async def test_a_client_reads_every_skill_on_a_stateful_connection():
    """The plugin's skill included, although it is added after the server is created."""
    from pypowsybl_mcp.server import mcp as server

    async with Client(server, mode="legacy") as client:
        assert "io.modelcontextprotocol/skills" in client.server_capabilities.extensions
        listed = await client.request(LIST_SKILLS, ListSkillsRequestParams())
        assert {skill.name for skill in listed.skills} == {
            skill.name for skill in _all_skills()
        }

        # discoverable by a client without the extension
        by_uri = {str(r.uri): r for r in (await client.list_resources()).resources}
        for skill in listed.skills:
            assert by_uri[skill.uri].description == skill.description

        # The URIs of release 0.1.0, with the names of that time, are kept for one release
        assert {uri for uri in by_uri if uri.startswith("skills://")} == {
            "skills://skills/element-types",
            "skills://skills/grid-extension",
            "skills://skills/remote-resource",
        }
        for old_name in ("element-types", "grid-extension", "remote-resource"):
            legacy = f"skills://skills/{old_name}"
            current = f"skill://pypowsybl-{old_name}/SKILL.md"
            assert by_uri[legacy].description == by_uri[current].description
            (legacy_content,) = (await client.read_resource(legacy)).contents
            (current_content,) = (await client.read_resource(current)).contents
            assert legacy_content.text == current_content.text

        # Skills are also exposed as prompts (slash commands in Claude Code)
        prompts = {p.name: p for p in (await client.list_prompts()).prompts}
        assert {skill.name for skill in listed.skills} <= set(prompts)
        prompt = await client.get_prompt("pypowsybl-remote-resource")
        assert "get_online_resource" in prompt.messages[0].content.text


@pytest.mark.asyncio
async def test_read_temp_resource():
    from pypowsybl_mcp.proxy import PyPowsyblMCPServerProxy
    from pypowsybl_mcp.server import pypowsybl_proxies, read_temp_resource

    resource_id = "test-resource"
    content = "# Test Content"
    session_id = "test-session"

    mock_ctx = MagicMock()
    mock_ctx.session.session_id = session_id

    proxy = PyPowsyblMCPServerProxy()
    proxy.resources[resource_id] = content
    pypowsybl_proxies[session_id] = proxy

    with patch(
        "pypowsybl_mcp.utils.user_session_management.get_session_id"
    ) as mock_get_session_id:
        mock_get_session_id.return_value = session_id
        result = read_temp_resource(resource_id, mock_ctx)
        assert result == content

    # Test not found
    with pytest.raises(ValueError, match="not found"):
        read_temp_resource("non-existent", mock_ctx)


def test_read_temp_resource_session_reattached_by_string_id():
    """Regression (issue #7, bug #5): a session reattached by its id as text
    must resolve to the same proxy.

    An orchestrator re-pins a generated session id (as it appears in the server
    log) onto a connection via set_session_id, which takes a str. If the cache
    is keyed by a UUID object instead, the lookup misses and the stored
    resources are unreachable.
    """
    from pypowsybl_mcp.proxy import PyPowsyblMCPServerProxy
    from pypowsybl_mcp.server import pypowsybl_proxies, read_temp_resource
    from pypowsybl_mcp.utils.user_session_management import get_session_id

    resource_id = "pypowsybl-network-load"
    content = "# How to load a network"

    ctx = MagicMock()
    del ctx.session.session_id
    generated_id = get_session_id(ctx)

    proxy = PyPowsyblMCPServerProxy()
    proxy.resources[resource_id] = content
    pypowsybl_proxies[generated_id] = proxy

    # A later connection pins that same id, read back as text.
    reattached_ctx = MagicMock()
    reattached_ctx.session.session_id = str(generated_id)

    try:
        assert read_temp_resource(resource_id, reattached_ctx) == content
    finally:
        pypowsybl_proxies.pop(generated_id, None)
        pypowsybl_proxies.pop(str(generated_id), None)


@pytest.fixture
def bad_lf_config(tmp_path, monkeypatch):
    path = tmp_path / "LF_default_parameters.toml"
    path.write_text('voltage_init_mode = "NOPE"\n')
    monkeypatch.setattr("pypowsybl_mcp.proxy.LF_DEFAULT_PARAMETERS_PATH", path)
    return path


def test_main_refuses_to_start_with_an_invalid_lf_config(bad_lf_config):
    from pypowsybl_mcp.server import main

    with (
        patch("pypowsybl_mcp.server.logger") as mock_logger,
        patch("pypowsybl_mcp.server.setup_logging"),
        patch("pypowsybl_mcp.server.register_tools") as mock_register,
        patch("pypowsybl_mcp.server.mcp") as mock_mcp,
        pytest.raises(SystemExit) as exc_info,
    ):
        main()

    assert exc_info.value.code == 1
    message = mock_logger.critical.call_args.args[0]
    assert str(bad_lf_config) in message
    assert "voltage_init_mode" in message
    mock_register.assert_not_called()
    mock_mcp.run.assert_not_called()


def test_main_runs_the_server_with_a_valid_lf_config(monkeypatch):
    from pypowsybl_mcp.server import main

    monkeypatch.setenv("MCP_PORT", "8123")

    with (
        patch("pypowsybl_mcp.server.setup_logging") as mock_setup_logging,
        patch("pypowsybl_mcp.server.std_log_level", return_value="DEBUG"),
        patch("pypowsybl_mcp.server.register_tools") as mock_register,
        patch("pypowsybl_mcp.server.mcp") as mock_mcp,
    ):
        main()

    mock_setup_logging.assert_called_once_with()
    # Handed to uvicorn by the MCP SDK.
    assert mock_mcp.settings.log_level == "DEBUG"
    mock_register.assert_called_once_with(mock_mcp)
    mock_mcp.run.assert_called_once_with(
        transport="streamable-http", host="0.0.0.0", port=8123
    )


def test_main_exits_through_python_on_sigterm_while_running():
    from pypowsybl_mcp.server import _exit_on_sigterm, main

    previous = signal.getsignal(signal.SIGTERM)
    handlers_during_run = []

    with (
        patch("pypowsybl_mcp.server.setup_logging"),
        patch("pypowsybl_mcp.server.register_tools"),
        patch("pypowsybl_mcp.server.mcp") as mock_mcp,
    ):
        mock_mcp.run.side_effect = lambda **kwargs: handlers_during_run.append(
            signal.getsignal(signal.SIGTERM)
        )
        main()

    assert handlers_during_run == [_exit_on_sigterm]
    assert signal.getsignal(signal.SIGTERM) == previous
    with pytest.raises(SystemExit) as exc_info:
        _exit_on_sigterm(signal.SIGTERM, None)
    assert exc_info.value.code == 128 + signal.SIGTERM


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM cannot be caught")
def test_logs_queued_when_sigterm_arrives_reach_the_file(tmp_path):
    # uvicorn raises SIGTERM again once shut down; this stands in for it. The
    # messages logged just before are still queued for the log file.
    log_dir = tmp_path / "logs"
    # The subprocess runs in tmp_path, so it reads this .env. LOG_LEVEL and
    # LOG_FORMAT too: it inherits the developer's .env, loaded into os.environ
    # when pytest imported the package.
    (tmp_path / ".env").write_text(
        f"LOG_DIR={log_dir}\nLOG_LEVEL=INFO\nLOG_FORMAT=text\n"
    )
    script = (
        "import runpy, signal\n"
        "from loguru import logger\n"
        "from mcp.server.mcpserver import MCPServer\n"
        "def run(self, **kwargs):\n"
        "    for i in range(2000):\n"
        "        logger.info(f'message {i}')\n"
        "    signal.raise_signal(signal.SIGTERM)\n"
        "MCPServer.run = run\n"
        "runpy.run_module('pypowsybl_mcp.server', run_name='__main__')\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=False,
        cwd=tmp_path,
        text=True,
        timeout=120,
    )

    assert result.returncode == 128 + signal.SIGTERM, result.stderr
    assert "message 1999" in (log_dir / "pypowsybl_mcp.log").read_text(encoding="utf-8")


def test_running_the_module_checks_the_lf_config(tmp_path):
    # Runs the module as `python -m pypowsybl_mcp.server` does, to cover the
    # __main__ block itself, with the configuration path redirected to a bad
    # file. MCPServer.run exits at once with code 0, so a missing check fails
    # the test instead of starting a server that never returns.
    path = tmp_path / "LF_default_parameters.toml"
    path.write_text('voltage_init_mode = "NOPE"\n')
    script = (
        "import runpy, sys\n"
        "from pathlib import Path\n"
        "from mcp.server.mcpserver import MCPServer\n"
        "import pypowsybl_mcp.proxy as proxy\n"
        "MCPServer.run = lambda self, **kwargs: sys.exit(0)\n"
        # Taken out of the arguments, which the module's command line refuses.
        "proxy.LF_DEFAULT_PARAMETERS_PATH = Path(sys.argv.pop(1))\n"
        # Keep the run out of the LOG_DIR set in a developer's .env.
        "import pypowsybl_mcp.logging_setup as logging_setup\n"
        "logging_setup.setup_logging = lambda: None\n"
        "runpy.run_module('pypowsybl_mcp.server', run_name='__main__')\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )

    assert result.returncode == 1
    assert "Invalid load flow configuration" in result.stderr
    assert str(path) in result.stderr


def test_a_second_sigterm_does_not_interrupt_the_final_flush():
    from pypowsybl_mcp.server import main

    handlers_during_flush = []

    with (
        patch("pypowsybl_mcp.server.setup_logging"),
        patch("pypowsybl_mcp.server.register_tools"),
        patch("pypowsybl_mcp.server.mcp"),
        patch("pypowsybl_mcp.server.logger") as mock_logger,
    ):
        mock_logger.complete.side_effect = lambda: handlers_during_flush.append(
            signal.getsignal(signal.SIGTERM)
        )
        main()

    assert handlers_during_flush == [signal.SIG_IGN]


def test_main_runs_outside_the_main_thread():
    from pypowsybl_mcp.server import main

    previous = signal.getsignal(signal.SIGTERM)
    errors = []

    def run():
        try:
            main()
        except Exception as e:  # noqa: BLE001 - reported by the assertion
            errors.append(e)

    with (
        patch("pypowsybl_mcp.server.setup_logging"),
        patch("pypowsybl_mcp.server.register_tools"),
        patch("pypowsybl_mcp.server.mcp") as mock_mcp,
    ):
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(timeout=60)

    assert errors == []
    mock_mcp.run.assert_called_once()
    assert signal.getsignal(signal.SIGTERM) == previous


def test_cli_env_template_prints_the_packaged_template(capsys):
    from pypowsybl_mcp.server import cli

    with patch("pypowsybl_mcp.server.main") as mock_main:
        cli(["--env-template"])

    mock_main.assert_not_called()
    template = Path(pypowsybl_mcp.__file__).parent / "config" / "env.template"
    assert capsys.readouterr().out == template.read_text(encoding="utf-8")


def test_cli_version_prints_the_server_version(capsys):
    from pypowsybl_mcp.admin import server_version
    from pypowsybl_mcp.server import cli

    with (
        patch("pypowsybl_mcp.server.main") as mock_main,
        pytest.raises(SystemExit) as exc,
    ):
        cli(["--version"])

    assert exc.value.code == 0
    mock_main.assert_not_called()
    assert capsys.readouterr().out == f"pypowsybl-mcp {server_version()}\n"


def test_cli_without_options_runs_the_server():
    from pypowsybl_mcp.server import cli

    with patch("pypowsybl_mcp.server.main") as mock_main:
        cli([])

    mock_main.assert_called_once_with()


@pytest.mark.asyncio
async def test_the_handshake_announces_the_server_version():
    # Clients that cache the skills compare it with the version they cached.
    from pypowsybl_mcp.admin import server_version
    from pypowsybl_mcp.server import mcp as server

    async with Client(server, mode="legacy") as client:
        assert client.server_info.version == server_version() != ""
