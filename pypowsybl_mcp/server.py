#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
"""
PyPowsybl MCP Server

A Model Context Protocol server for interacting with PyPowsybl power system networks.
Provides tools for network management, analysis execution, and grid visualization.
Uses MCPServer for simplified server implementation.
"""

import argparse
import signal
import sys
import threading
from importlib.resources import files
from pathlib import Path

from loguru import logger
from mcp.server.mcpserver import Context, MCPServer
from starlette.requests import Request
from starlette.responses import Response

from pypowsybl_mcp.admin import register_admin_routes, server_version
from pypowsybl_mcp.logging_setup import setup_logging, std_log_level
from pypowsybl_mcp.plugins import (
    discover_and_load_plugins,
    discover_and_load_resource_plugins,
)
from pypowsybl_mcp.proxy import (
    LoadflowConfigError,
    PyPowsyblMCPServerProxy,
    validate_lf_config,
)
from pypowsybl_mcp.tools.extension_tools import register_extension_tools
from pypowsybl_mcp.tools.loadflow_tools import register_loadflow_tools
from pypowsybl_mcp.tools.network_tools import register_network_tools
from pypowsybl_mcp.tools.security_tools import register_security_tools
from pypowsybl_mcp.tools.sensitivity_tools import (
    register_sensitivity_tools,
)
from pypowsybl_mcp.tools.utils.code_export import register_code_tools
from pypowsybl_mcp.tools.utils.io import register_io_tools
from pypowsybl_mcp.tools.utils.resources import register_resource_tools
from pypowsybl_mcp.tools.utils.session import register_session_tools
from pypowsybl_mcp.tools.utils.visualization import register_visualization_tools
from pypowsybl_mcp.utils import server_port
from pypowsybl_mcp.utils.cachetools import ThreadSafeTTLCache
from pypowsybl_mcp.utils.download_utils import (
    download_file_endpoint,
)
from pypowsybl_mcp.utils.instrumentation import instrument_tool_calls
from pypowsybl_mcp.utils.session_registry import SESSIONS
from pypowsybl_mcp.utils.skills import SKILLS
from pypowsybl_mcp.utils.stateful_sessions import require_stateful_session

# Short rules that hold for every use of the server, sent to clients once at
# initialization. Facts about a single tool belong in its description, and
# procedures in the skills (pypowsybl_mcp/skills/<name>/SKILL.md).
SERVER_INSTRUCTIONS = """\
Power grid analysis with PyPowsybl. Use these tools to load, inspect, draw and \
export a network, run load flows, find overloads and voltage violations, run N-1 \
security and sensitivity analyses (PTDF, PSDF, DCDF), study what-ifs in variants, \
and modify, create or remove equipment.
Rules for every tool:
- Tools act on the session's current network (list_networks, switch_network) \
unless given network_id, and on its working variant. Networks live in memory: \
export_network saves them.
- Every edit (setpoints, line and switch status, taps, created or removed \
equipment) and set_working_variant clear the cached load flow: run run_loadflow \
again before reading flows or voltages.
- get_network_element_data and get_network_extension_data read InitialState \
unless given variant_id.
- Filter on the server (conditions, threshold_percent, limit_type) rather than \
paging through whole tables, and pass return_as="artifact_csv" for long results.
- Answer pypowsybl API questions from get_online_resource, not from memory.
- Procedures are in skills, published as resources (skill://<name>/SKILL.md) \
and prompts: pypowsybl-loadflow, pypowsybl-security-analysis, \
pypowsybl-sensitivity, pypowsybl-variants, pypowsybl-element-types, \
pypowsybl-remote-resource, and pypowsybl-grid-extension (creating and removing \
equipment) when its plugin is loaded.
"""

# instantiate an MCP server client
# Sessions hold state across tool calls, so stateless protocol versions are
# refused (see utils/stateful_sessions.py).
# The version is sent in the handshake: a client that caches the skills compares
# it to know whether its copy may be out of date.
mcp = MCPServer(
    "PyPowsybl MCP Server",
    version=server_version(),
    instructions=SERVER_INSTRUCTIONS,
    middleware=[require_stateful_session],
    extensions=[SKILLS.extension],
)

# Create pypowsybl proxy instances
MAX_NUMBER_OF_CLIENTS = 100
CLIENT_SESSION_TTL = 3600 * 24  # in secs, 1 day
# Thread-safe: tool calls run in worker threads while the admin API reads the
# same cache from the event loop.
pypowsybl_proxies: ThreadSafeTTLCache[str, PyPowsyblMCPServerProxy] = (
    ThreadSafeTTLCache(maxsize=MAX_NUMBER_OF_CLIENTS, ttl=CLIENT_SESSION_TTL)
)

# Resources
# Skills follow the Agent Skills layout read by Claude and pydantic-ai,
# skills/<name>/SKILL.md, and are published through the MCP Skills extension
# (see utils/skills.py). Plugins add theirs the same way.
SKILLS_DIR = Path(__file__).parent / "skills"

SKILLS.publish(mcp, SKILLS_DIR)
discover_and_load_resource_plugins(mcp, pypowsybl_proxies)


@mcp.resource("resources://temp/{resource_id}", mime_type="text/markdown")
def read_temp_resource(resource_id: str, ctx: Context) -> str:
    """Serve a temporary markdown resource stored in the TTL cache."""
    from pypowsybl_mcp.utils.user_session_management import get_session_id

    session_id = get_session_id(ctx)
    proxy = pypowsybl_proxies.get(session_id)
    if proxy is None:
        raise ValueError(f"Session '{session_id}' not found.")

    content = proxy.resources.get(resource_id)
    if content is None:
        raise ValueError(f"Markdown resource '{resource_id}' not found or has expired.")
    return content


# Tools
def register_tools(mcp: MCPServer):
    """Register all available tools with the MCP server."""
    register_io_tools(mcp, pypowsybl_proxies)
    register_network_tools(mcp, pypowsybl_proxies)
    register_extension_tools(mcp, pypowsybl_proxies)
    register_visualization_tools(mcp, pypowsybl_proxies)
    register_loadflow_tools(mcp, pypowsybl_proxies)
    register_security_tools(mcp, pypowsybl_proxies)
    register_sensitivity_tools(mcp, pypowsybl_proxies)
    register_session_tools(mcp, pypowsybl_proxies)
    register_code_tools(mcp, pypowsybl_proxies)
    register_resource_tools(mcp, pypowsybl_proxies)
    discover_and_load_plugins(mcp, pypowsybl_proxies)


# HTTP endpoint to serve download links
@mcp.custom_route("/download/{token}/{filename}", methods=["GET"])
async def download_file_endpoint_handler(request: Request) -> Response:
    """HTTP endpoint to download files using temporary tokens."""
    return await download_file_endpoint(request)


# Read-only monitoring API (/admin/health, /admin/sessions) and the per-session
# call accounting it reports. Registered at import time, like the routes above:
# both have to exist before `mcp.run()` builds the HTTP app.
register_admin_routes(mcp, pypowsybl_proxies)
instrument_tool_calls(mcp, SESSIONS)


def _exit_on_sigterm(signum, frame):
    """Exit through Python on SIGTERM, as SIGINT does with KeyboardInterrupt.

    uvicorn handles SIGTERM (what `docker stop` sends) and, once shut down,
    raises it again for the handler it found. The default one kills the
    process at once: the `finally` of main() would not run, and the last
    messages queued for the log file would be lost.
    """
    raise SystemExit(128 + signum)


def main():
    """Check the configuration, register the tools and run the server."""
    setup_logging()
    logger.info(f"Starting pypowsybl-mcp {server_version()}")
    # The MCP SDK hands its level to uvicorn, which sets it on its own loggers
    # when the server runs, overriding the root level set by setup_logging.
    mcp.settings.log_level = std_log_level()
    # Signal handlers can only be set from the main thread.
    on_main_thread = threading.current_thread() is threading.main_thread()
    if on_main_thread:
        previous_sigterm_handler = signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        # Sessions read the default load flow configuration on their first
        # tool call; refuse to start rather than let every session fail then.
        try:
            validate_lf_config()
        except LoadflowConfigError as e:
            logger.critical(f"Invalid load flow configuration: {e}")
            raise SystemExit(1) from e
        register_tools(mcp)
        mcp.run(
            transport="streamable-http",
            host="0.0.0.0",
            port=server_port(),
        )
    finally:
        if on_main_thread:
            # A second SIGTERM (e.g. resent by an orchestrator) must not
            # interrupt the flush below.
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        # Write the messages still queued for the log files (enqueue=True).
        logger.complete()
        if on_main_thread:
            # None: the previous handler was not set from Python.
            signal.signal(
                signal.SIGTERM,
                previous_sigterm_handler
                if previous_sigterm_handler is not None
                else signal.SIG_DFL,
            )


def env_template() -> str:
    """Return the commented .env template shipped with the package."""
    return (
        files("pypowsybl_mcp")
        .joinpath("config", "env.template")
        .read_text(encoding="utf-8")
    )


def cli(argv: list[str] | None = None):
    """Entry point of the ``pypowsybl-mcp`` command."""
    parser = argparse.ArgumentParser(
        prog="pypowsybl-mcp",
        description="Run the PyPowsybl MCP server. Its settings are read from a "
        ".env file in the current directory (or a parent one) and from the "
        "environment.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {server_version()}",
    )
    parser.add_argument(
        "--env-template",
        action="store_true",
        help="print a commented .env template and exit, "
        "e.g. pypowsybl-mcp --env-template > .env",
    )
    args = parser.parse_args(argv)
    if args.env_template:
        sys.stdout.write(env_template())
        return
    main()


if __name__ == "__main__":
    cli()
