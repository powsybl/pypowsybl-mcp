#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""Skill directories published as skill:// resources with a _manifest."""

import base64
import hashlib
import json

import pytest
from mcp.server.mcpserver import MCPServer

from pypowsybl_mcp.utils.skills import (
    load_skill,
    register_skill,
    register_skill_library,
    skill_dirs,
)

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


async def _read_bytes(mcp, uri):
    """The bytes a client gets back, as FastMCP's read_skill() decodes them."""
    (content,) = list(await mcp.read_resource(uri))
    if isinstance(content.content, str):
        return content.content.encode("utf-8")
    return content.content


@pytest.fixture
def library(tmp_path):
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


def test_skill_dirs_are_the_directories_holding_a_skill_md(library):
    assert [path.name for path in skill_dirs(library)] == ["alpha", "beta"]


def test_a_skill_lists_skill_md_first_and_skips_hidden_files(library):
    skill = load_skill(library / "alpha")

    assert skill.name == "alpha"
    assert skill.description == "Does alpha things. Use when testing."
    assert [file.path for file in skill.files] == [
        "SKILL.md",
        "assets/logo.bin",
        "references/policy.md",
    ]


def test_the_frontmatter_name_must_match_the_directory(tmp_path):
    skill_dir = _write_skill(tmp_path, "gamma")
    (skill_dir / "SKILL.md").write_text(SKILL_MD.format(name="other"))

    with pytest.raises(ValueError, match="'other' is not 'gamma'"):
        load_skill(skill_dir)


def test_a_skill_needs_a_description(tmp_path):
    skill_dir = _write_skill(tmp_path, "delta")
    (skill_dir / "SKILL.md").write_text("---\nname: delta\n---\n")

    with pytest.raises(ValueError, match="no description"):
        load_skill(skill_dir)


@pytest.mark.asyncio
async def test_every_file_is_served_as_the_manifest_describes_it(library):
    mcp = MCPServer("TestServer")
    assert register_skill_library(mcp, library) == ["alpha", "beta"]

    listed = {str(resource.uri): resource for resource in await mcp.list_resources()}
    assert listed["skill://alpha/SKILL.md"].description == (
        "Does alpha things. Use when testing."
    )
    assert listed["skill://alpha/SKILL.md"].mime_type == "text/markdown"
    assert listed["skill://alpha/_manifest"].mime_type == "application/json"

    manifest = json.loads(await _read_bytes(mcp, "skill://alpha/_manifest"))
    assert manifest["skill"] == "alpha"
    assert [entry["path"] for entry in manifest["files"]] == [
        "SKILL.md",
        "assets/logo.bin",
        "references/policy.md",
    ]
    for entry in manifest["files"]:
        data = await _read_bytes(mcp, f"skill://alpha/{entry['path']}")
        assert data == (library / "alpha" / entry["path"]).read_bytes()
        assert entry["size"] == len(data)
        assert entry["hash"] == f"sha256:{hashlib.sha256(data).hexdigest()}"


@pytest.mark.asyncio
async def test_a_binary_file_is_served_as_a_blob(library):
    mcp = MCPServer("TestServer")
    register_skill_library(mcp, library)

    (content,) = list(await mcp.read_resource("skill://alpha/assets/logo.bin"))
    assert content.mime_type == "application/octet-stream"
    assert content.content == bytes(range(256))
    # what a client receives over the wire
    assert base64.b64encode(content.content)


@pytest.mark.asyncio
async def test_the_skill_is_also_a_prompt(library):
    mcp = MCPServer("TestServer")
    register_skill(mcp, library / "beta")

    skill_md = (library / "beta" / "SKILL.md").read_text()
    prompt = await mcp.get_prompt("beta")
    assert prompt.messages[0].content.text == skill_md
    # a skill that never had an earlier URI does not get one
    uris = [str(resource.uri) for resource in await mcp.list_resources()]
    assert uris == ["skill://beta/SKILL.md", "skill://beta/_manifest"]
