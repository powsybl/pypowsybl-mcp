#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""Publish skill directories through the MCP Skills extension, and as prompts.

A skill is a directory in the Agent Skills layout (read by Claude and
pydantic-ai): ``<name>/SKILL.md``, with ``name`` and ``description``
frontmatter, plus optional files such as ``references/x.md``. The MCP SDK's
``Skills`` extension (SEP-2640, in beta) checks and serves them:

``skills/list``, ``skills/get``
    each skill's frontmatter, and the URI, size and SHA-256 digest of its files,
    so that a client knows whether its copy is current without downloading it;
``skill://<name>/<path>``
    each file of the skill, ``SKILL.md`` included, as a resource.

The files are read once, at startup, and served from memory, so the bytes a
client reads are always the bytes the digests describe. Each skill is also
published as an MCP prompt named after it (a slash command in Claude Code).
The skills of release 0.1.0 also keep their earlier ``skills://skills/<old name>``
URI for one release (``LEGACY_NAMES``), so that current clients keep working.
"""

from pathlib import Path
from typing import Any
from urllib.parse import unquote

from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.server import Skills
from mcp.extensions.skills.types import Skill
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.prompts import Prompt
from mcp.server.mcpserver.resources import TextResource

#: skills published by release 0.1.0 as skills://skills/<old name>, before they
#: were renamed; newer skills never had such a URI
LEGACY_NAMES = {
    "pypowsybl-element-types": "element-types",
    "pypowsybl-grid-extension": "grid-extension",
    "pypowsybl-remote-resource": "remote-resource",
}


class SkillLibrary:
    """The skills of a server, which plugins can add to once it is created.

    ``Skills(directory)`` takes its directories when the server is created,
    before the plugins are loaded: ``extension`` reads the catalog at each
    request instead.
    """

    def __init__(self) -> None:
        self.catalog = SkillCatalog()
        self.extension = Skills(get_catalog=self._get_catalog)

    async def _get_catalog(self, ctx: ServerRequestContext[Any, Any]) -> SkillCatalog:
        return self.catalog

    def publish(self, mcp: MCPServer, directory: Path) -> list[str]:
        """Publish a skill directory, or every skill of a directory; return their names.

        ``mcp`` must have been created with this library's ``extension``. Raises
        ValueError, publishing nothing, when a skill is invalid or already there.
        """
        added = SkillCatalog(directory)
        self.catalog = SkillCatalog(self.catalog, added)
        for uri, skill in added.skills.items():
            text = str(added.files[unquote(uri.removeprefix("skill://"))])
            _add_prompt_and_legacy_uri(mcp, skill, text)
        return [skill.name for skill in added.skills.values()]


def _add_prompt_and_legacy_uri(mcp: MCPServer, skill: Skill, text: str) -> None:
    """What the extension does not publish: the prompt, and the 0.1.0 URI."""
    mcp.add_prompt(
        Prompt.from_function(
            lambda: text, name=skill.name, description=skill.description
        )
    )
    # Earlier URI, kept for one release.
    if (legacy_name := LEGACY_NAMES.get(skill.name)) is not None:
        mcp.add_resource(
            TextResource(
                uri=f"skills://skills/{legacy_name}",
                name=legacy_name,
                description=skill.description,
                mime_type="text/markdown",
                text=text,
            )
        )


#: the library of this server (pypowsybl_mcp/server.py), for its plugins
SKILLS = SkillLibrary()
