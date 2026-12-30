#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
import json
import os

import httpx2
import pypowsybl as pp
from bs4 import BeautifulSoup
from cachetools import TTLCache
from loguru import logger
from markdownify import markdownify as md
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from pypowsybl_mcp.tools import PyPowsyblTool
from pypowsybl_mcp.utils.user_session_management import get_session_id

DOCS_ROOT = "https://powsybl.readthedocs.io/projects/pypowsybl/en"
# The pages of the installed version: "latest" also documents what it lacks.
URL_BASE = f"{DOCS_ROOT}/v{pp.__version__}/reference"
# Only for a version without pages of its own, such as a development build.
LATEST_URL_BASE = f"{DOCS_ROOT}/latest/reference"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/58.0.3029.110 Safari/537.3"
}

# Upper bound on the markdown returned inline in a tool response. Returning a
# very large blob (tens of thousands of tokens) inline can freeze clients that
# render it eagerly. The full document is always kept in the cache and stays
# reachable through its resource URI, so truncation here never loses data.
MAX_INLINE_CONTENT_CHARS = 40000

# Some pypowsybl names are misleading: the verb does not describe what the
# method operates on, or the name reads as a module-level function when it is
# really a method on a class (e.g. Network.disconnect). An agent that trusts
# the name instead of the behavior will misuse the API. We prepend a short
# clarifying banner to the documentation of such methods, so the correction
# reaches the agent exactly when it is reading that method — a place it cannot
# skim past, unlike the tool docstring or the skill.
#
# Keyed by (class_object, method_name) exactly as passed to get_online_resource.
# Add an entry whenever a naming confusion is actually observed; there is no
# need to predict them all up front.
KNOWN_NAMING_PITFALLS = {
    ("network", "Network.disconnect"): (
        "Disconnects ONE network element (line, generator, load, ...) by "
        "opening the switches that isolate it, given the element id. It does "
        "NOT tear down or disconnect the Network object itself. This is a "
        "method on the Network class, not a module-level function."
    ),
    ("network", "Network.connect"): (
        "Reconnects ONE network element by closing the switches that isolate "
        "it, given the element id. It does NOT connect the Network object to "
        "anything. This is a method on the Network class, not a module-level "
        "function."
    ),
}


def _pitfall_banner(class_object: str, method_name: str) -> str:
    """Return a leading warning banner for a known misleading name, else ''."""
    note = KNOWN_NAMING_PITFALLS.get((class_object, method_name))
    if not note:
        return ""
    return f"> **Naming note (read before using):** {note}\n\n"


async def _fetch_page(client: httpx2.AsyncClient, page: str) -> tuple[str, str]:
    """The HTML of a reference page, and a banner when it is not the installed
    version's: a page missing from a documented version stays an error."""
    response = await client.get(f"{URL_BASE}/{page}", headers=HEADERS)
    banner = ""
    if response.status_code == 404:
        index = await client.get(f"{URL_BASE}/network.html", headers=HEADERS)
        if index.status_code == 404:
            response = await client.get(f"{LATEST_URL_BASE}/{page}", headers=HEADERS)
            banner = (
                f"> **Version note:** pypowsybl {pp.__version__} has no online "
                "documentation; this page describes the latest release.\n\n"
            )
    response.raise_for_status()
    return response.text, banner


def _truncate_for_inline(content: str, uri: str) -> str:
    """Cap inline markdown, pointing to the resource URI for the full content."""
    if len(content) <= MAX_INLINE_CONTENT_CHARS:
        return content
    dropped = len(content) - MAX_INLINE_CONTENT_CHARS
    return (
        content[:MAX_INLINE_CONTENT_CHARS]
        + f"\n\n[... truncated {dropped} characters. Read the full document from "
        + f"its resource URI '{uri}' (or narrow the request to a single method).]"
    )


def _extract_main_content(html: str) -> str:
    """Return only the main documentation region of a doc page.

    ReadTheDocs pages wrap the documentation in a large layout (navigation,
    sidebar, footer, search box); converting the whole page to markdown
    drowns the actual content in noise. Falls back to the full page when no
    main region is found.
    """
    soup = BeautifulSoup(html, "html.parser")
    main = (
        soup.find(attrs={"role": "main"}) or soup.find("main") or soup.find("article")
    )
    return str(main) if main else html


def _extract_method_index(html: str, class_object: str) -> str:
    """Return a compact markdown index of the methods listed on an overview page.

    A module overview page (e.g. ``network.html``) documents the whole API on a
    single page: dozens of ``autosummary`` tables holding hundreds of methods.
    Converting the whole page to markdown produces a ~70 KB / ~18k-token blob
    that overwhelms clients (empty tab, frozen session). Instead we keep only
    the method names, grouped by section, plus their one-line descriptions —
    enough for an agent to discover the API and then fetch a single method's
    full documentation with ``method_name``.

    Returns an empty string when the page has no ``autosummary`` table, so the
    caller can fall back to the full-page conversion.
    """
    soup = BeautifulSoup(html, "html.parser")
    main = (
        soup.find(attrs={"role": "main"}) or soup.find("main") or soup.find("article")
    )
    if main is None:
        return ""

    prefix = f"pypowsybl.{class_object}."
    lines = [f"# pypowsybl.{class_object} - method index", ""]
    found = False
    for el in main.descendants:
        name = getattr(el, "name", None)
        if name in ("h2", "h3"):
            heading = el.get_text().replace("¶", "").strip()
            if heading:
                lines.extend(["", f"## {heading}"])
        elif name == "table" and "autosummary" in (el.get("class") or []):
            for link in el.find_all("a", class_="reference internal"):
                title = link.get("title", "")
                if not title.startswith(prefix):
                    continue
                method = title[len(prefix) :]
                desc = ""
                cell = link.find_parent("td")
                if cell is not None:
                    sibling = cell.find_next_sibling("td")
                    if sibling is not None:
                        desc = " ".join(sibling.get_text().split())
                lines.append(f"- {method} - {desc}" if desc else f"- {method}")
                found = True

    return "\n".join(lines) if found else ""


def register_resource_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    tools = ResourceTools(pypowsybl_proxies)
    tools.register_tools_with_mcp(mcp)


class ResourceTools(PyPowsyblTool):
    async def get_online_resource(
        self,
        class_object: str,
        method_name: str = "",
        ctx: Context = None,
    ) -> str:
        """
        Fetch a page of the installed pypowsybl's API documentation, as markdown.

        Call it for any pypowsybl API question (a method's name, signature,
        parameters, accepted values, behavior) and before writing pypowsybl code: do
        not answer from prior knowledge, which may be outdated. Names can mislead
        (Network.disconnect opens the switches of one element): trust the fetched
        page, and read its "Naming note" banner first. See the pypowsybl-remote-resource skill.

        Args:
            class_object (str): The module: "network", "loadflow", "rao",
                "security", "sensitivity", "flowdecomposition", "dynamic",
                "shortcircuit" or "voltage_initializer".
            method_name (str, optional): A module function ("create_empty") or a
                class method ("Network.disconnect"). Empty: the module's index of
                methods, to find the one to fetch next.

        Returns:
            str: JSON {"success", "uri", "content": markdown}. A very large page is
            truncated in content; the full one is at uri. read_resource returns a
            page fetched once again, without a download.
        """

        if class_object not in [
            "network",
            "loadflow",
            "rao",
            "security",
            "sensitivity",
            "flowdecomposition",
            "dynamic",
            "shortcircuit",
            "voltage_initializer",
        ]:
            msg = f"Class object '{class_object}' not found"
            logger.warning(msg)
            return json.dumps(
                {"success": False, "error": msg},
                indent=2,
            )

        if method_name:
            page = f"api/pypowsybl.{class_object}.{method_name}.html"
        else:
            page = f"{class_object}.html"

        try:
            session_id = get_session_id(ctx)
            proxy = self.get_proxy(session_id)

            async with httpx2.AsyncClient(
                proxy=os.getenv("https_proxy") or os.getenv("HTTPS_PROXY") or None,
                follow_redirects=True,
            ) as client:
                html_content, version_note = await _fetch_page(client, page)

            if method_name:
                content = _pitfall_banner(class_object, method_name) + md(
                    _extract_main_content(html_content)
                )
                resource_id = f"{class_object}-{method_name}"
                message = "Resource fetched successfully"
            else:
                # Overview pages document the whole API on one page; returning
                # the full conversion (~18k tokens of nested tables) freezes
                # clients. Return a compact method index instead and let the
                # agent fetch a single method's full docs with method_name.
                content = _extract_method_index(html_content, class_object)
                if not content:
                    content = md(_extract_main_content(html_content))
                resource_id = class_object
                message = (
                    f"Method index for '{class_object}' fetched successfully. "
                    "Call get_online_resource again with one of these method "
                    "names to get its full documentation."
                )

            content = version_note + content
            uri = proxy.save_markdown_resource(content, resource_id)

            logger.info(f"Resource fetched successfully: {uri}")
            return json.dumps(
                {
                    "success": True,
                    "message": message,
                    "uri": uri,
                    "content": _truncate_for_inline(content, uri),
                },
                indent=2,
            )
        except Exception as e:  # noqa: BLE001
            return json.dumps(
                {"success": False, "error": f"Error fetching resource: {e}"}, indent=2
            )

    async def read_resource(
        self,
        resource_id: str,
        ctx: Context = None,
    ) -> str:
        """
        Return a pypowsybl documentation page already fetched this session with
        get_online_resource, from the server's cache, without a download. For a page
        never fetched it only misses: call get_online_resource instead.

        Args:
            resource_id (str): "network", "network-create_empty", or the URI
                "resources://temp/network-create_empty".

        Returns:
            str: JSON {"success": true, "uri", "content"}, or {"success": false,
            "error"} when the page is absent or expired.
        """
        resource_id = resource_id.strip().removeprefix("resources://temp/")

        session_id = get_session_id(ctx)
        proxy = self.get_proxy(session_id)

        content = proxy.resources.get(resource_id)
        if content is None:
            msg = (
                f"Resource '{resource_id}' not found or has expired; "
                "fetch it with get_online_resource."
            )
            return json.dumps({"success": False, "error": msg}, indent=2)

        uri = f"resources://temp/{resource_id}"
        return json.dumps(
            {
                "success": True,
                "uri": uri,
                "content": _truncate_for_inline(content, uri),
            },
            indent=2,
        )
