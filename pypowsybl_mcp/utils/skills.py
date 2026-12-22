#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""Publish skill directories as MCP resources and prompts.

A skill is a directory in the Agent Skills layout (read by Claude and
pydantic-ai): ``<name>/SKILL.md``, with ``name`` and ``description``
frontmatter, plus optional files such as ``references/x.md``. Each skill is
served, following the convention FastMCP clients read
(``list_skill_resources()``, ``read_skill()``), as:

``skill://<name>/SKILL.md``
    the skill, its description copied into the resource description;
``skill://<name>/_manifest``
    JSON ``{"skill": name, "files": [{"path", "size", "hash"}]}``, the hash
    being ``sha256:<hex>`` of the file's bytes;
``skill://<name>/<path>``
    each other file of the skill.

The files are read once, at startup, and served from memory, so the bytes a
client reads are always the bytes the manifest hashed. Each skill is also
published as an MCP prompt named after it (a slash command in Claude Code).
The skills of release 0.1.0 also keep their earlier ``skills://skills/<old name>``
URI for one release (``LEGACY_NAMES``), so that current clients keep working.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.prompts import Prompt
from mcp.server.mcpserver.resources import BinaryResource, TextResource

SKILL_FILE = "SKILL.md"
MANIFEST = "_manifest"

#: skills published by release 0.1.0 as skills://skills/<old name>, before they
#: were renamed; newer skills never had such a URI
LEGACY_NAMES = {
    "pypowsybl-element-types": "element-types",
    "pypowsybl-grid-extension": "grid-extension",
    "pypowsybl-remote-resource": "remote-resource",
}

#: media types of the files a skill usually holds; anything else is binary
_TEXT_TYPES = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".json": "application/json",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".csv": "text/csv",
}


@dataclass(frozen=True)
class SkillFile:
    """One file of a skill: its path inside the skill directory and its bytes."""

    path: str
    data: bytes

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def hash(self) -> str:
        return f"sha256:{hashlib.sha256(self.data).hexdigest()}"


@dataclass(frozen=True)
class Skill:
    """A skill as it is served: its name, description and files."""

    name: str
    description: str
    files: tuple[SkillFile, ...]

    @property
    def skill_md(self) -> SkillFile:
        return next(file for file in self.files if file.path == SKILL_FILE)

    @property
    def uri_prefix(self) -> str:
        return f"skill://{self.name}/"

    def uri(self, path: str) -> str:
        return self.uri_prefix + quote(path, safe="/")

    def manifest(self) -> dict:
        return {
            "skill": self.name,
            "files": [
                {"path": file.path, "size": file.size, "hash": file.hash}
                for file in self.files
            ],
        }


def skill_dirs(root: Path) -> list[Path]:
    """The skill directories under root (those holding a SKILL.md), by name."""
    return sorted(path.parent for path in root.glob(f"*/{SKILL_FILE}"))


def frontmatter_field(text: str, field: str) -> str | None:
    """A one-line field of a SKILL.md's YAML frontmatter, None when absent."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith(f"{field}:"):
            return line.removeprefix(f"{field}:").strip()
    return None


def load_skill(skill_dir: Path) -> Skill:
    """Read a skill directory: every file, SKILL.md first, then by path.

    Hidden files and ``__pycache__`` are left out. The name is the directory's,
    which the frontmatter must repeat, as the Agent Skills format requires.
    """
    root = skill_dir.resolve()
    name = skill_dir.name
    files = []
    for path in sorted(skill_dir.rglob("*")):
        relative = path.relative_to(skill_dir)
        if not path.is_file() or any(
            part.startswith(".") or part == "__pycache__" for part in relative.parts
        ):
            continue
        if not path.resolve().is_relative_to(root):
            continue  # a link leading out of the skill
        files.append(SkillFile(relative.as_posix(), path.read_bytes()))
    files.sort(key=lambda file: (file.path != SKILL_FILE, file.path))
    if not files or files[0].path != SKILL_FILE:
        raise ValueError(f"Skill directory {skill_dir} has no {SKILL_FILE}")

    text = files[0].data.decode("utf-8")
    declared = frontmatter_field(text, "name")
    if declared != name:
        raise ValueError(
            f"Skill {skill_dir}: frontmatter name {declared!r} is not {name!r}"
        )
    description = frontmatter_field(text, "description")
    if not description:
        raise ValueError(f"Skill {skill_dir}: no description in its frontmatter")
    return Skill(name, description, tuple(files))


def _resource(uri: str, name: str, description: str, file: SkillFile):
    """A resource serving the file's bytes as they are."""
    mime_type = _TEXT_TYPES.get(Path(file.path).suffix.lower())
    if mime_type is not None:
        try:
            text = file.data.decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            return TextResource(
                uri=uri,
                name=name,
                description=description,
                mime_type=mime_type,
                text=text,
            )
    return BinaryResource(
        uri=uri,
        name=name,
        description=description,
        mime_type="application/octet-stream",
        data=file.data,
    )


def register_skill(mcp: MCPServer, skill_dir: Path) -> Skill:
    """Publish one skill as resources and as a prompt (see the module docstring)."""
    skill = load_skill(skill_dir)
    skill_md = skill.skill_md

    mcp.add_resource(
        _resource(
            skill.uri(SKILL_FILE),
            f"{skill.name}/{SKILL_FILE}",
            skill.description,
            skill_md,
        )
    )
    mcp.add_resource(
        TextResource(
            uri=skill.uri_prefix + MANIFEST,
            name=f"{skill.name}/{MANIFEST}",
            description=f"File listing for {skill.name}",
            mime_type="application/json",
            text=json.dumps(skill.manifest(), indent=2),
        )
    )
    for file in skill.files:
        if file.path != SKILL_FILE:
            mcp.add_resource(
                _resource(
                    skill.uri(file.path),
                    f"{skill.name}/{file.path}",
                    f"File from {skill.name} skill",
                    file,
                )
            )

    # Earlier URI, kept for one release.
    if (legacy_name := LEGACY_NAMES.get(skill.name)) is not None:
        mcp.add_resource(
            _resource(
                f"skills://skills/{legacy_name}",
                legacy_name,
                skill.description,
                skill_md,
            )
        )
    text = skill_md.data.decode("utf-8")
    mcp.add_prompt(
        Prompt.from_function(
            lambda: text, name=skill.name, description=skill.description
        )
    )
    return skill


def register_skill_library(mcp: MCPServer, root: Path) -> list[str]:
    """Publish every skill directory under root; return their names."""
    return [register_skill(mcp, skill_dir).name for skill_dir in skill_dirs(root)]
