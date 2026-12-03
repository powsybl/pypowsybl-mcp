#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""Entry points of the grid extension plugin (see docs/plugins.md of the host).

``register_plugin_tools``
    The creation, removal and topology tools, after checking the creation profiles
    against the installed pypowsybl, and ``/admin/creation-coverage``, which
    reports that check. Unless ``MCP_CREATION_ONLINE_ENUM_CHECK`` is false, the
    accepted values are also compared with powsybl-core's enums, online, in the
    background.

``register_plugin_resources``
    The ``pypowsybl-grid-extension`` skill, published like the host's own skills
    (``skill://`` resources with a ``_manifest``, and a prompt).
"""

import os
from pathlib import Path

from cachetools import TTLCache
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

from pypowsybl_mcp.admin import refuse_unauthorized
from pypowsybl_mcp.plugins.grid_extension.creation import drift
from pypowsybl_mcp.plugins.grid_extension.creation_tools import register_creation_tools
from pypowsybl_mcp.plugins.grid_extension.removal_tools import register_removal_tools
from pypowsybl_mcp.plugins.grid_extension.topology_tools import register_topology_tools
from pypowsybl_mcp.utils.skills import register_skill

SKILL_DIR = Path(__file__).parent / "skills" / "pypowsybl-grid-extension"
SKILL_PATH = SKILL_DIR / "SKILL.md"


#: compares the accepted values with powsybl-core's enums online; on unless
#: set to false (an offline deployment only gets a warning when it fails)
ONLINE_ENUM_CHECK = "MCP_CREATION_ONLINE_ENUM_CHECK"


def _enabled(name: str, default: bool) -> bool:
    value = (os.getenv(name) or "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


def register_plugin_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache) -> None:
    # runs the startup check of the creation profiles
    register_creation_tools(mcp, pypowsybl_proxies)
    register_removal_tools(mcp, pypowsybl_proxies)
    register_topology_tools(mcp, pypowsybl_proxies)
    if _enabled(ONLINE_ENUM_CHECK, default=True):
        drift.start_upstream_enum_check()

    @mcp.custom_route("/admin/creation-coverage", methods=["GET"])
    async def creation_coverage(request: Request) -> JSONResponse:
        """How the creation profiles match the installed pypowsybl: the report
        of the check run when the creation tools were registered, or a fresh
        one, changing nothing, when they were not."""
        if (refusal := refuse_unauthorized(request)) is not None:
            return refusal
        return JSONResponse(drift.LAST_REPORT or drift.startup_check(apply=False))


def register_plugin_resources(mcp: MCPServer, pypowsybl_proxies: TTLCache) -> None:
    register_skill(mcp, SKILL_DIR)
