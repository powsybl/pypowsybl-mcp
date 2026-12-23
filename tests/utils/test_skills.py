#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""Skill directories published through the MCP Skills extension, and as prompts."""

import base64
import hashlib

import pytest
from mcp.client import Client
from mcp.extensions.skills.types import LIST_SKILLS, ListSkillsRequestParams
from mcp.server.mcpserver import MCPServer

from pypowsybl_mcp.utils.skills import SkillLibrary

SKILL_MD = "---\nname: {name}\ndescription: Does {name} things. Use when testing.\n---\n\n# Body\n"


def _write_skill(root, name, extra=None):
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(SKILL_MD.format(name=name))
    for path, data in (extra or {}).items():
        target = skill_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return skill_dir


def _server():
    library = SkillLibrary()
    return library, MCPServer("TestServer", extensions=[library.extension])


async def _list_skills(client):
    return (await client.request(LIST_SKILLS, ListSkillsRequestParams())).skills


@pytest.fixture
def directory(tmp_path):
    _write_skill(
        tmp_path,
        "alpha",
        {
            "references/policy.md": "Café — non-ASCII text\r\nkept byte for byte\n".encode(),
            "assets/logo.bin": bytes(range(256)),
            ".hidden": b"left out",
        },
    )
    _write_skill(tmp_path, "beta")
    (tmp_path / "not-a-skill").mkdir()
    (tmp_path / "loose.md").write_text("not a skill either")
    return tmp_path


@pytest.mark.asyncio
async def test_every_file_is_served_as_the_listing_describes_it(directory):
    library, mcp = _server()
    assert library.publish(mcp, directory) == ["alpha", "beta"]

    async with Client(mcp, mode="legacy") as client:
        alpha, beta = await _list_skills(client)
        assert (alpha.name, beta.name) == ("alpha", "beta")
        assert alpha.description == "Does alpha things. Use when testing."

        prefix = "skill://alpha/"
        paths = {file.uri.removeprefix(prefix) for file in alpha.resources}
        assert paths == {"SKILL.md", "assets/logo.bin", "references/policy.md"}
        for file in alpha.resources:
            (content,) = (await client.read_resource(file.uri)).contents
            data = (
                base64.b64decode(content.blob)
                if hasattr(content, "blob")
                else content.text.encode("utf-8")
            )
            path = file.uri.removeprefix(prefix)
            assert data == (directory / "alpha" / path).read_bytes()
            assert file.size == len(data)
            assert file.digest == f"sha256:{hashlib.sha256(data).hexdigest()}"


@pytest.mark.asyncio
async def test_a_skill_added_while_clients_are_connected_is_listed(directory):
    library, mcp = _server()
    library.publish(mcp, directory / "alpha")

    async with Client(mcp, mode="legacy") as client:
        assert [skill.name for skill in await _list_skills(client)] == ["alpha"]
        library.publish(mcp, directory / "beta")
        assert [skill.name for skill in await _list_skills(client)] == ["alpha", "beta"]


@pytest.mark.asyncio
async def test_the_skill_is_also_a_prompt(directory):
    library, mcp = _server()
    library.publish(mcp, directory)

    for name in ("alpha", "beta"):
        prompt = await mcp.get_prompt(name)
        skill_md = (directory / name / "SKILL.md").read_text()
        assert prompt.messages[0].content.text == skill_md
    assert not any(prompt.arguments for prompt in await mcp.list_prompts())


@pytest.mark.asyncio
async def test_a_skill_under_a_folder_with_a_space_is_published(directory):
    """Its URI is percent-encoded, its path in the catalog is not."""
    library, mcp = _server()
    _write_skill(directory / "alpha" / "my examples", "nested")

    assert set(library.publish(mcp, directory)) == {"alpha", "beta", "nested"}

    prompt = await mcp.get_prompt("nested")
    assert prompt.messages[0].content.text == SKILL_MD.format(name="nested")


@pytest.mark.asyncio
async def test_an_invalid_or_duplicate_skill_publishes_nothing(
    directory, tmp_path_factory
):
    library, mcp = _server()
    library.publish(mcp, directory / "beta")
    other = _write_skill(tmp_path_factory.mktemp("invalid"), "gamma")
    (other / "SKILL.md").write_text(SKILL_MD.format(name="other"))

    with pytest.raises(ValueError, match="name must be 'gamma'"):
        library.publish(mcp, other)
    with pytest.raises(ValueError, match="more than one source"):
        library.publish(mcp, directory)  # beta again, with alpha

    assert [skill.name for skill in library.catalog.skills.values()] == ["beta"]
    assert [prompt.name for prompt in await mcp.list_prompts()] == ["beta"]
