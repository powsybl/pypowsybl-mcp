#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""The three MCP tools that create network elements.

They are deliberately thin: everything they do lives in
:mod:`pypowsybl_mcp.plugins.grid_extension.creation`, so that adding an element type is a profile entry
rather than a new tool. What belongs here is the MCP surface -- session and
network resolution, load-flow invalidation, and turning an engine result or a
rejection into the text the caller reads.
"""

import json

import pypowsybl as pp
from cachetools import TTLCache
from loguru import logger
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from pypowsybl_mcp.plugins.grid_extension.creation.context import (
    BatchRejected,
    CreationError,
    with_article,
)
from pypowsybl_mcp.plugins.grid_extension.creation.drift import startup_check
from pypowsybl_mcp.plugins.grid_extension.creation.engine import CreationEngine
from pypowsybl_mcp.tools import NetworkNotFoundError, PyPowsyblTool

#: Minimal attributes of the most-used element types, inlined in the tool
#: description so the common cases cost no round trip to
#: describe_element_creation(). Everything else is one call away.
CHEAT_SHEET = """
    substation:      id, [country, tso, name]
    voltage_level:   id, substation_id, nominal_v, [topology_kind, low_voltage_limit,
                     high_voltage_limit, aligned_buses_or_busbar_count, section_count]
                     -> reports the ids of the connection points it creates
    load:            id, bus_or_busbar_section_id, p0, [q0, type]
    generator:       id, bus_or_busbar_section_id, target_p, max_p,
                     [min_p, voltage_regulator_on, target_v, target_q, energy_source]
    line:            id, bus_or_busbar_section_id_1, bus_or_busbar_section_id_2, r, x,
                     [g1, b1, g2, b2]
    two_windings_transformer:
                     id, bus_or_busbar_section_id_1, bus_or_busbar_section_id_2, r, x,
                     [rated_u1, rated_u2, rated_s] -- both ends in the same substation
    loading_limits:
                     element_id, permanent_limit, [side, limit_type, temporary_limits]
"""


def register_creation_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    # Before any request: a profile the installed pypowsybl no longer matches is
    # set aside here, and what changed since the profiles were checked is logged.
    startup_check()
    tools = CreationTools(pypowsybl_proxies)
    tools.register_tools_with_mcp(mcp)


class CreationTools(PyPowsyblTool):
    """Create elements of any type from one generic tool."""

    def __init__(self, pypowsybl_proxies: TTLCache, engine: CreationEngine = None):
        super().__init__(pypowsybl_proxies)
        self.engine = engine or CreationEngine()

    async def describe_element_creation(
        self,
        element_type: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        List the element types create_network_element can create, or describe one:
        its required and optional attributes (units, accepted values, defaults), the
        attributes the server sets itself, how it connects, and the rules checked
        before creation. Read from the installed pypowsybl.

        Args:
            element_type (str, optional): E.g. "load", "two_windings_transformer",
                "loading_limits". Default: every type with a one-line summary
                ("checked: schema only" marks the types without a profile).

        Returns:
            str: JSON. The list: element_types and usage. One type: summary,
            guidance, required, optional, set_automatically, connection /
            attaches_to, table_attribute, rules and created_by.
        """
        try:
            descriptor = self.engine.describe(element_type)
        except CreationError as error:
            message = f"Cannot describe that element type: {error!s}"
            logger.warning(message)
            return _reply(
                {
                    "success": False,
                    "element_type": element_type,
                    "errors": [_error(str(error), error.hint)],
                    "message": message,
                }
            )
        return _reply({"success": True, **descriptor})

    async def create_network_element(
        self,
        element_type: str,
        attributes: dict,
        network_id: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Create one element of any type: substation, voltage level, load, generator,
        line, transformer, limits, tap changer, ... Only when the user asked for new
        equipment: these are long-term study tools, never a fix for a constraint or
        a divergence. See the pypowsybl-grid-extension skill for the workflows.

        Args:
            element_type (str): The pypowsybl ElementType lowercased;
                describe_element_creation() lists them and describes each.
            attributes (dict): The element's attributes, its id included. Minimal
                sets of the most-used types ([optional]):
                {cheat_sheet}
                Injections and branches attach to a busbar section (node/breaker
                voltage level) or a configured bus of the bus/breaker view
                (bus/breaker voltage level), never to a bus-view bus ("VL1_0").
                Limits and tap changers name an existing element in element_id.
            network_id (str, optional): Default: the current network.

        Returns:
            str: JSON with success, created_ids, updated_ids, connection_points
            (ids later calls need, e.g. a new voltage level's busbar sections),
            notes, errors [{problem, hint}] (the hint says what the call needed)
            and message.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return _reply(_rejected(network_id, element_type, [_error(str(e))], str(e)))

        logger.debug(f"Creating {with_article(element_type)} in network {network_id}")

        methods = self._methods_of(element_type)
        try:
            result = self.engine.create(network, element_type, attributes or {})
        except CreationError as error:
            # Raised before anything reaches pypowsybl: the network, and the
            # results computed on it, are unchanged.
            message = f"Failed to create {with_article(element_type)}: {error!s}"
            logger.warning(message)
            return _reply(
                _rejected(
                    network_id,
                    element_type,
                    [_error(str(error), error.hint)],
                    message,
                    methods=methods,
                )
            )
        except (pp.PyPowsyblError, ValueError, KeyError) as error:
            # pypowsybl may have applied part of the call before refusing it.
            proxy.invalidate_loadflow(network_id)
            message = (
                f"Failed to create {with_article(element_type)}: {error!s}. "
                + PARTLY_APPLIED
            )
            logger.error(message)
            return _reply(
                _rejected(
                    network_id,
                    element_type,
                    [_error(str(error))],
                    message,
                    methods=methods,
                    loadflow_invalidated=True,
                )
            )

        proxy.invalidate_loadflow(network_id)
        logger.success(f"In network '{network_id}': {result.text}")
        return _reply(
            {
                "success": True,
                "network_id": network_id,
                "element_type": result.element_type,
                "methods": list(result.methods),
                "created_ids": [result.element_id]
                if result.status == "created"
                else [],
                "updated_ids": [result.element_id]
                if result.status == "updated"
                else [],
                "created_count": int(result.status == "created"),
                "connection_points": list(result.connection_points),
                "notes": list(result.notes),
                "errors": [],
                "message": result.message,
                "loadflow_invalidated": True,
            }
        )

    async def create_network_elements(
        self,
        items: list[dict],
        network_id: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Create several elements in one call, e.g. a whole site: substation, voltage
        levels, equipment, and the line connecting it. Items may come in any order:
        containers are created before their content, elements before their limits
        and tap changers. Only when the user asked for new equipment; see the
        pypowsybl-grid-extension skill.

        Every item is checked against its schema before anything is created, so such
        a mistake leaves the network untouched. A check that needs the network (an
        id already taken, a missing connection point) stops the batch at that item.

        Args:
            items (list[dict]): One per element: "element_type" plus the attributes
                create_network_element takes. An item can use the connection points
                a voltage level listed before it creates.
            network_id (str, optional): Default: the current network.

        Returns:
            str: JSON with success, created_ids, updated_ids, created_count,
            not_created_count, items [{item, element_type, id, status (created,
            updated, failed, not_attempted), message, connection_points, problem,
            hint}], stopped_at, errors and message.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return _reply(
                _batch_rejected(network_id, [_error(str(e))], str(e), len(items or []))
            )

        if not items:
            message = "No element to create: 'items' is empty"
            return _reply(_batch_rejected(network_id, [_error(message)], message, 0))

        logger.debug(f"Creating {len(items)} element(s) in network {network_id}")

        try:
            batch = self.engine.create_many(network, list(items))
        except BatchRejected as rejection:
            message = (
                f"Nothing was created: {len(rejection.errors)} item(s) rejected "
                "before anything was created"
            )
            logger.warning(f"{message}: {rejection!s}")
            return _reply(
                _batch_rejected(network_id, rejection.errors, message, len(items))
            )

        # A failed item may have been half applied, so it counts as a change.
        if batch.changed:
            proxy.invalidate_loadflow(network_id)
        applied = [
            item for item in batch.items if item["status"] in ("created", "updated")
        ]
        failed = [item for item in batch.items if item["status"] == "failed"]
        if batch.success:
            message = (
                f"Created {len(batch.created_ids)} element(s)"
                + (
                    f" and updated {len(batch.updated_ids)}"
                    if batch.updated_ids
                    else ""
                )
                + f" in network '{network_id}'. Run run_loadflow() to compute the "
                "new network state"
            )
            logger.success(message)
        else:
            stopped = failed[0]
            message = (
                f"Applied {len(applied)} of {len(items)} item(s); stopped at item "
                f"{stopped['item']} ({stopped['element_type']}): {stopped['problem']}. "
                "The items applied before it stay in the network"
                + (f". {PARTLY_APPLIED}" if batch.partly_applied else "")
            )
            logger.warning(message)
        return _reply(
            {
                "success": batch.success,
                "network_id": network_id,
                "created_ids": batch.created_ids,
                "updated_ids": batch.updated_ids,
                "created_count": len(batch.created_ids),
                "not_created_count": batch.not_created_count,
                "stopped_at": batch.stopped_at,
                "items": batch.items,
                "errors": [{key: item[key] for key in ERROR_KEYS} for item in failed],
                "message": message,
                "loadflow_invalidated": batch.changed,
            }
        )

    def _methods_of(self, element_type: str) -> list[str]:
        """The pypowsybl calls behind a type, or none when it is unknown."""
        try:
            return list(self.engine.profile_for(element_type).executor.calls)
        except CreationError:
            return []


ERROR_KEYS = ("item", "element_type", "id", "problem", "hint")


def _reply(payload: dict) -> str:
    return json.dumps(payload, indent=2, default=str)


def _error(problem: str, hint: dict | None = None) -> dict:
    return {"problem": problem, "hint": hint}


#: said when pypowsybl refused a call part-way: it does not undo what it applied
PARTLY_APPLIED = (
    "pypowsybl refused it part-way and may have kept part of it in the network: "
    "check with get_network_element_data() before going on"
)


def _rejected(
    network_id,
    element_type,
    errors: list[dict],
    message: str,
    methods: list[str] | None = None,
    loadflow_invalidated: bool = False,
) -> dict:
    """The reply to a single creation that created nothing."""
    return {
        "success": False,
        "network_id": network_id,
        "element_type": element_type,
        "methods": methods or [],
        "created_ids": [],
        "updated_ids": [],
        "created_count": 0,
        "connection_points": [],
        "notes": [],
        "errors": errors,
        "message": message,
        "loadflow_invalidated": loadflow_invalidated,
    }


def _batch_rejected(network_id, errors: list[dict], message: str, total: int) -> dict:
    """The reply to a batch that created nothing."""
    return {
        "success": False,
        "network_id": network_id,
        "created_ids": [],
        "updated_ids": [],
        "created_count": 0,
        "not_created_count": total,
        "stopped_at": None,
        "items": [],
        "errors": errors,
        "message": message,
        "loadflow_invalidated": False,
    }


# The cheat sheet is inlined into the tool description at import time: it is the
# part a model reads without having to call describe_element_creation() first.
CreationTools.create_network_element.__doc__ = (
    CreationTools.create_network_element.__doc__ or ""
).replace("{cheat_sheet}", CHEAT_SHEET)
