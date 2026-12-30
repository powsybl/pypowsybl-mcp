#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
import json

import numpy as np
import pandas as pd
import pypowsybl as pp
from cachetools import TTLCache
from loguru import logger
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from pandas.api.types import is_bool_dtype, is_float_dtype, is_numeric_dtype

from pypowsybl_mcp.tools import NetworkNotFoundError, PyPowsyblTool
from pypowsybl_mcp.utils.artifact_utils import (
    artifact_response,
    dataframe_to_rows,
    json_scalar,
    normalize_return_options,
)
from pypowsybl_mcp.utils.element_data_filter import (
    LOADFLOW_DEPENDENT_FIELDS,
    LOADFLOW_STATE_COLUMNS,
    AssetScopeFilter,
    FilterError,
    apply_element_filter,
    attach_full_current_limits,
    attach_nominal_voltage,
    attach_substation_geotags,
    attach_substation_id,
    attach_tap_changer_data,
    attach_voltage_limits,
    collect_condition_fields,
    dimensioning_terminal,
    element_nominal_voltage,
    filter_elements_to_main_area,
    main_area_bus_ids,
    parse_main_component,
    unrated_loaded_sides,
)
from pypowsybl_mcp.utils.element_types import (
    ELEMENT_TYPE_TO_GETTER,
    element_type_enum,
    element_type_hint,
)
from pypowsybl_mcp.utils.extension_data import (
    EXTENSION_ATTACH_ALIASES,
    EXTENSION_TOKEN_PREFIX,
    attach_extension,
    is_extension_token,
    parse_extension_tokens,
)
from pypowsybl_mcp.utils.pagination import (
    DEFAULT_PAGINATION_LIMIT,
    MAX_PAGINATION_LIMIT,
    attach_pagination,
    paginate,
)
from pypowsybl_mcp.utils.regulation_columns import repeated_regulation_columns
from pypowsybl_mcp.utils.user_session_management import get_session_id

# Specification driving modify_network. Each element type maps to the network
# getter used to check existence, a label used in messages, the update method
# to call, and the parameters that may be modified. Each parameter maps to
# (update_kwarg, display_name, unit) where display_name/unit only affect the
# success message.
MODIFY_NETWORK_SPEC: dict[str, dict] = {
    "generator": {
        "getter": "get_generators",
        "label": "Generator",
        "updater": "update_generators",
        "parameters": {
            "target_p": ("target_p", "target_p", "MW"),
            "target_v": ("target_v", "target_v", "kV"),
        },
    },
    "load": {
        "getter": "get_loads",
        "label": "Load",
        "updater": "update_loads",
        "parameters": {
            "p0": ("p0", "p0", "MW"),
            "q0": ("q0", "q0", "MVAr"),
        },
    },
    "line": {
        "getter": "get_lines",
        "label": "Line",
        "updater": "update_lines",
        "parameters": {
            "r": ("r", "resistance", "Ω"),
            "x": ("x", "reactance", "Ω"),
        },
    },
    "hvdc_line": {
        "getter": "get_hvdc_lines",
        "label": "HVDC line",
        "updater": "update_hvdc_lines",
        "parameters": {
            "max_p": ("max_p", "max_p", "MW"),
            "target_p": ("target_p", "target_p", "MW"),
        },
    },
}

# The parameters above that a variant does not hold: changing one changes it in
# every variant of the network.
SHARED_PARAMETERS = {("line", "r"), ("line", "x"), ("hvdc_line", "max_p")}


# Enrichment tokens get_network_element_data accepts for its `attach` argument.
# current_limits -> permanent_limit1/2/3 + temporary_limit1/2/3; geotags ->
# country/regionCvg (via the substation hop); voltage_limits -> low/high_voltage_limit
# on bus rows. (surface-conventions §7)
_SUPPORTED_ATTACH_TOKENS = {"current_limits", "geotags", "voltage_limits"}

# Branch types the current-violation sweep iterates when the caller names no
# element_type: the tables with current-loading math (|i|/ampacity). Kept as one
# list so the default sweep and its docstring cannot drift apart — the single
# place a type must be named, because getters are called by type before any
# DataFrame (and thus the structural "i1" limit-join) exists. A swept type whose
# table lacks i1 simply yields no violations (loud/testable), never a silent NaN.
LOADING_BRANCH_TYPES = [
    "line",
    "two_windings_transformer",
    "three_windings_transformer",
]


# Variant-independent fields compare_variants may scope by (surface-conventions
# §5). A diff must never be scoped by per-variant state (p, v_mag, connected*) or
# a derived metric, which would select a different subset per variant and fake
# added/removed; those are rejected with a friendly error.
_COMPARE_SCOPE_ALLOWLIST = {
    "country",
    "country1",
    "country2",
    "regionCvg",
    "regionCvg1",
    "regionCvg2",
    "nominal_v",
    "substation_id",
    "voltage_level_id",
    "voltage_level1_id",
    "voltage_level2_id",
}
_GEOTAG_SCOPE_FIELDS = {
    "country",
    "country1",
    "country2",
    "regionCvg",
    "regionCvg1",
    "regionCvg2",
}
# Longest added/removed id list shown inline before it is truncated with a hint.
_COMPARE_ID_LIST_CAP = 200


def _attach_scope_columns(df, network, element_type, referenced):
    """Materialise the allowlisted scope columns a compare predicate references.

    voltage_level_id[1/2] are already real columns on the element frames; the
    rest are joined on demand so an unused join never runs.
    """
    if referenced & _GEOTAG_SCOPE_FIELDS:
        df = attach_substation_geotags(df, network, element_type)
    if "nominal_v" in referenced:
        df = attach_nominal_voltage(df, network, element_type)
    if "substation_id" in referenced:
        df = attach_substation_id(df, network, element_type)
    return df


def _is_true_numeric(series) -> bool:
    """Int/float column, but NOT bool.

    pandas counts a bool column as numeric, yet compare_variants treats a
    connection flag as structural state, not a measured quantity. Excluding bool
    here puts connected*/regulating in the "non_numeric" lens alongside the id
    columns, and leaves only the real int/float columns (tap positions, targets,
    flows) under "numeric" (where the atol/rtol tolerance applies).
    """
    return is_numeric_dtype(series) and not is_bool_dtype(series)


def register_network_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    tools = NetworkTools(pypowsybl_proxies)
    tools.register_tools_with_mcp(mcp)


class NetworkTools(PyPowsyblTool):
    async def create_ieee_network(
        self,
        network_type: str,
        network_id: str,
        set_as_current: bool = True,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Create an IEEE test network: "IEEE14", "IEEE30", "IEEE57", "IEEE118" or
        "IEEE300" (the number is its bus count).

        Args:
            network_type (str): One of the names above.
            network_id (str): Id to give the network, unique in the session.
            set_as_current (bool): Make it the current network. Default True.

        Returns:
            str: A confirmation with the bus count, or the error.
        """
        logger.debug(f"Creating IEEE {network_type} network '{network_id}'")
        proxy = self.get_proxy(get_session_id(ctx))

        try:
            network_creators = {
                "IEEE14": pp.network.create_ieee14,
                "IEEE30": pp.network.create_ieee30,
                "IEEE57": pp.network.create_ieee57,
                "IEEE118": pp.network.create_ieee118,
                "IEEE300": pp.network.create_ieee300,
            }

            if network_type not in network_creators:
                return f"Unsupported network type: {network_type}. Available types: {list(network_creators.keys())}"

            # Create the network
            network = network_creators[network_type]()
            proxy.register_network(network_id, network, set_as_current)

            buses = network.get_buses()
            return f"Successfully created {network_type} network '{network_id}' with {len(buses)} buses"

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to create network: {e}")
            return f"Failed to create network: {e!s}"

    async def switch_network(self, network_id: str, ctx: Context = None) -> str:
        """
        Make another loaded network the current one: the tools called without
        network_id then act on it.

        Args:
            network_id (str): Id of a loaded network (see list_networks).

        Returns:
            str: A confirmation with a summary of the network, or the error.
        """
        logger.debug(f"Switching to network '{network_id}'")
        proxy = self.get_proxy(get_session_id(ctx))

        try:
            if network_id not in proxy.networks:
                available = list(proxy.networks.keys())
                return (
                    f"Network '{network_id}' not found. Available networks: {available}"
                )

            proxy.current_network_id = network_id
            proxy.current_network = proxy.networks[network_id]

            summary = proxy._get_network_summary(network_id)
            return f"Switched to network '{network_id}' - {summary.get('buses', 0)} buses, {summary.get('generators', 0)} generators, {summary.get('loads', 0)} loads"

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to switch network: {e}")
            return f"Failed to switch network: {e!s}"

    async def list_networks(self, ctx: Context = None) -> str:
        """
        List the networks loaded in the session with their bus counts. The current
        network is marked (CURRENT), and a network with cached load-flow results
        [LF✓].
        """
        logger.debug("Listing loaded networks")
        proxy = self.get_proxy(get_session_id(ctx))

        try:
            if not proxy.networks:
                return "No networks loaded"

            result = "Loaded networks:\n"
            for network_id in proxy.networks:
                summary = proxy._get_network_summary(network_id)
                current_marker = (
                    " (CURRENT)" if network_id == proxy.current_network_id else ""
                )
                loadflow_marker = (
                    " [LF✓]" if summary.get("has_loadflow_results", False) else ""
                )

                result += f"  - {network_id}{current_marker}{loadflow_marker}: {summary.get('buses', '?')} buses\n"

            return result
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to list networks: {e}")
            return f"Failed to list networks: {e!s}"

    async def get_network_info(
        self, network_id: str | None = None, ctx: Context = None
    ) -> str:
        """
        Summarize a network: substation ids, counts of buses, generators, loads,
        lines and two-winding transformers, voltage levels, and whether load-flow
        results are cached. No computation.

        Args:
            network_id (str, optional): Default: the current network.

        Returns:
            str: JSON with substations, buses, generators, loads, lines,
            2_windings_transformers, voltage_levels and has_loadflow_results.
        """
        try:
            proxy, network_id, _ = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return str(e)

        logger.debug(f"Getting network info for network '{network_id}'")

        try:
            summary = proxy._get_network_summary(network_id)
            return json.dumps(summary, indent=2)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to get network info: {e}")
            return f"Failed to get network info: {e!s}"

    async def modify_network(
        self,
        element_type: str,
        element_id: str,
        parameter: str,
        value: float,
        network_id: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Change one setpoint or parameter of a generator, load, line or HVDC line, in
        the working variant. Clears the cached load-flow results. For a what-if,
        work in a cloned variant (see the pypowsybl-variants skill), except for a
        line's "r" and "x" and an HVDC line's "max_p": these change in every
        variant, so note the old value and set it back afterwards.

        Args:
            element_type (str): "generator", "load", "line" or "hvdc_line".
            element_id (str): Id of the element.
            parameter (str): By element type:
                generator: "target_p" (MW), "target_v" (kV);
                load: "p0" (MW), "q0" (MVAr);
                line: "r", "x" (ohm);
                hvdc_line: "max_p" (MW, the link's capacity: raise it rather than
                adding a parallel link), "target_p" (MW).
            value (float): New value, in the unit above. Ranges are not checked.
            network_id (str, optional): Default: the current network.

        Returns:
            str: A confirmation, or the error.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return str(e)

        logger.debug(f"Modifying network element parameter for network {network_id}")

        try:
            spec = MODIFY_NETWORK_SPEC.get(element_type)
            if spec is None:
                error = f"Unsupported element type '{element_type}'"
                logger.warning(error)
                return error

            elements = getattr(network, spec["getter"])()
            if element_id not in elements.index:
                error = (
                    f"{spec['label']} '{element_id}' not found "
                    f"in network '{network_id}'"
                )
                logger.warning(error)
                return error

            param_spec = spec["parameters"].get(parameter)
            if param_spec is None:
                error = f"Unsupported parameter '{parameter}' for {element_type}"
                logger.warning(error)
                return error

            shared = (element_type, parameter) in SHARED_PARAMETERS
            proxy.invalidate_loadflow(
                network_id, None if shared else network.get_working_variant_id()
            )
            update_kwarg, display_name, unit = param_spec
            getattr(network, spec["updater"])(
                id=[element_id], **{update_kwarg: [value]}
            )

            info = (
                f"Updated {element_type} '{element_id}' {display_name} "
                f"to {value} {unit} in network '{network_id}'"
            )
            logger.success(info)
            return info

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to modify network: {e}")
            return f"Failed to modify network: {e!s}"

    async def set_line_status(
        self,
        line_id: str,
        active: bool,
        network_id: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Connect or disconnect every end of a line or of a two- or three-winding
        transformer, in the working variant, to simulate an outage or a return to
        service. Clears the cached load-flow results. The branch stays in the
        network: this is not a removal.

        Works with or without switches in the network. For a full N-1, use
        run_security_analysis.

        Args:
            line_id (str): Id of the line or transformer.
            active (bool): True to connect, False to disconnect.
            network_id (str, optional): Default: the current network.

        Returns:
            str: A confirmation, or the error.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return str(e)

        logger.debug(
            f"Setting line '{line_id}' status to {active} in network {network_id}"
        )

        try:
            # Find the kind of branch, which also checks that it exists
            if line_id in network.get_lines().index:
                kind, update, ends = "Line", network.update_lines, 2
            elif line_id in network.get_2_windings_transformers().index:
                kind, update, ends = (
                    "Transformer",
                    network.update_2_windings_transformers,
                    2,
                )
            elif line_id in network.get_3_windings_transformers().index:
                kind, update, ends = (
                    "Transformer",
                    network.update_3_windings_transformers,
                    3,
                )
            else:
                error = (
                    f"Line or transformer '{line_id}' not found in network "
                    f"'{network_id}'"
                )
                logger.warning(error)
                return error

            # Clear loadflow results since network topology is changing
            proxy.invalidate_loadflow(network_id, network.get_working_variant_id())

            update(
                id=line_id,
                **{f"connected{end}": active for end in range(1, ends + 1)},
            )

            status_text = "activated" if active else "deactivated"
            info = f"{kind} '{line_id}' {status_text} in network '{network_id}'"
            logger.success(info)
            return info

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to set line status: {e}")
            return f"Failed to set line status: {e!s}"

    async def set_switch_status(
        self,
        switch_id: str,
        open: bool,
        network_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Open or close a switch (breaker, disconnector, load-break switch), in the
        working variant. Clears the cached load-flow results.

        Use it for substation maneuvers: open a coupler to split a substation into
        two nodes, move a feeder to another busbar, isolate equipment. To take a line
        or a transformer out of service, set_line_status is simpler.

        Args:
            switch_id (str): Id of the switch; get_network_element_data(
                element_type="switch") lists them with their state.
            open (bool): True to open, False to close.
            network_id (str, optional): Default: the current network.

        Returns:
            str: A confirmation, or the error.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return str(e)

        logger.debug(
            f"Setting switch '{switch_id}' open={open} in network {network_id}"
        )

        try:
            # Check that the switch exists before attempting to modify it.
            switches = network.get_switches()
            if switch_id not in switches.index:
                error = f"Switch '{switch_id}' not found in network '{network_id}'"
                logger.warning(error)
                return error

            # Topology changes: computed loadflow results are no longer valid.
            proxy.invalidate_loadflow(network_id, network.get_working_variant_id())
            network.update_switches(id=switch_id, open=open)

            status_text = "opened" if open else "closed"
            info = f"Switch '{switch_id}' {status_text} in network '{network_id}'"
            logger.success(info)
            return info

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to set switch status: {e}")
            return f"Failed to set switch status: {e!s}"

    async def set_tap_position(
        self,
        transformer_id: str,
        tap_position: int,
        tap_changer_type: str = "ratio",
        side: str | None = None,
        network_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Move the ratio or phase tap changer of a two- or three-winding transformer,
        in the working variant. Clears the cached load-flow results.

        get_network_element_data(element_type="two_windings_transformer" or
        "three_windings_transformer") gives tap_position, tap_min, tap_max and
        regulated_side.

        Args:
            transformer_id (str): Id of the transformer.
            tap_position (int): New position, within [tap_min, tap_max].
            tap_changer_type (str): "ratio" (default) or "phase".
            side (str, optional): Three-winding transformers only: the leg carrying
                the tap changer, "ONE", "TWO" or "THREE".
            network_id (str, optional): Default: the current network.

        Returns:
            str: A confirmation, or the error.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return str(e)

        logger.debug(
            f"Setting {tap_changer_type} tap position of '{transformer_id}' "
            f"to {tap_position} in network {network_id}"
        )

        kind = (tap_changer_type or "ratio").strip().lower()
        if kind not in ("ratio", "phase"):
            error = (
                f"Unsupported tap_changer_type '{tap_changer_type}'. "
                "Use 'ratio' or 'phase'."
            )
            logger.warning(error)
            return error

        try:
            if kind == "ratio":
                tap_changers = network.get_ratio_tap_changers()
                update = network.update_ratio_tap_changers
            else:
                tap_changers = network.get_phase_tap_changers()
                update = network.update_phase_tap_changers

            if transformer_id not in tap_changers.index:
                error = (
                    f"Transformer '{transformer_id}' has no {kind} tap changer "
                    f"in network '{network_id}'"
                )
                logger.warning(error)
                return error

            rows = tap_changers.loc[[transformer_id]]

            # Three-winding transformers expose one tap changer per leg, told
            # apart by the 'side' column, so a side is required to pick one.
            is_three_windings = (
                "side" in rows.columns
                and rows["side"].astype(str).str.len().gt(0).any()
            )
            if is_three_windings:
                if side is None:
                    error = (
                        f"Transformer '{transformer_id}' is a three-winding "
                        "transformer; 'side' (ONE, TWO or THREE) is required"
                    )
                    logger.warning(error)
                    return error
                side_normalized = str(side).strip().upper()
                row = rows[rows["side"] == side_normalized]
                if row.empty:
                    error = (
                        f"Transformer '{transformer_id}' has no {kind} tap "
                        f"changer on side '{side_normalized}'"
                    )
                    logger.warning(error)
                    return error
            else:
                row = rows

            low_tap = int(row["low_tap"].iloc[0])
            high_tap = int(row["high_tap"].iloc[0])
            if not low_tap <= tap_position <= high_tap:
                error = (
                    f"Tap position {tap_position} out of range "
                    f"[{low_tap}, {high_tap}] for transformer '{transformer_id}'"
                )
                logger.warning(error)
                return error

            # Changing the topology/state invalidates any cached loadflow.
            proxy.invalidate_loadflow(network_id, network.get_working_variant_id())

            if is_three_windings:
                # A three-winding tap changer is addressed by (id, side); pass a
                # matching indexed DataFrame because 'side' is not modifiable.
                update_df = pd.DataFrame(
                    {"tap": [int(tap_position)]},
                    index=pd.MultiIndex.from_tuples(
                        [(transformer_id, side_normalized)], names=["id", "side"]
                    ),
                )
                update(update_df)
                info = (
                    f"Updated {kind} tap position of transformer "
                    f"'{transformer_id}' side '{side_normalized}' to "
                    f"{tap_position} in network '{network_id}'"
                )
            else:
                update(id=transformer_id, tap=int(tap_position))
                info = (
                    f"Updated {kind} tap position of transformer "
                    f"'{transformer_id}' to {tap_position} in network "
                    f"'{network_id}'"
                )

            logger.success(info)
            return info

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to set tap position: {e}")
            return f"Failed to set tap position: {e!s}"

    async def remove_network(self, network_id: str, ctx: Context = None) -> str:
        """
        Remove a network from the session, with its cached results. The file it was
        loaded from is not touched. If it was the current network, another loaded
        network becomes current.

        Args:
            network_id (str): Id of the network.

        Returns:
            str: A confirmation listing the remaining networks, or the error.
        """
        proxy = self.get_proxy(get_session_id(ctx))

        logger.debug(f"Removing network '{network_id}'")
        if network_id not in proxy.networks:
            return f"Network '{network_id}' not found"

        try:
            del proxy.networks[network_id]

            proxy.invalidate_loadflow(network_id)

            if proxy.current_network_id == network_id:
                if proxy.networks:
                    new_current = next(iter(proxy.networks.keys()))
                    proxy.current_network_id = new_current
                    proxy.current_network = proxy.networks[new_current]
                else:
                    proxy.current_network_id = None
                    proxy.current_network = None

            remaining = list(proxy.networks.keys())
            return f"Removed network '{network_id}'. Remaining networks: {remaining}"

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to remove network: {e}")
            return f"Failed to remove network: {e!s}"

    async def clone_variant(
        self,
        variant_id: str,
        base_variant_id: str = "InitialState",
        network_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Copy a variant of a network under a new name, to change its state while
        keeping the original. Does not switch to the copy: call
        set_working_variant next, or edits still go to the current variant.

        A variant isolates setpoints, line and switch status, taps and load-flow
        results. Every variant shares the rest: equipment created or removed, a
        line's r and x, an HVDC line's max_p. See the pypowsybl-variants skill.

        Args:
            variant_id (str): Name of the new variant.
            base_variant_id (str): Variant to copy. Default "InitialState", even
                when another variant is the working one.
            network_id (str, optional): Default: the current network.

        Returns:
            str: A confirmation, or the error.
        """
        session_id = get_session_id(ctx)
        proxy = self.get_proxy(session_id)
        if network_id is None:
            network_id = proxy.current_network_id
        if network_id is None:
            return "No network currently loaded."

        try:
            network = proxy.networks[network_id]
            network.clone_variant(base_variant_id, variant_id)
            proxy.copy_outdated_flows(network_id, base_variant_id, variant_id)
            logger.info(
                f"Cloned variant '{variant_id}' from '{base_variant_id}' in network '{network_id}'"
            )
            return f"Variant '{variant_id}' created from '{base_variant_id}' in network '{network_id}'"
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to clone variant: {e}")
            return f"Failed to clone variant: {e!s}"

    async def set_working_variant(
        self,
        variant_id: str,
        network_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Choose the variant that edits, load flows and analyses work on. Clears the
        cached load-flow results: run run_loadflow again before reading flows or
        voltages.

        get_network_element_data and get_network_extension_data do not follow this
        choice: they read InitialState unless given variant_id.

        Args:
            variant_id (str): Id of an existing variant (see list_variants).
            network_id (str, optional): Default: the current network.

        Returns:
            str: A confirmation, or the error.
        """
        session_id = get_session_id(ctx)
        proxy = self.get_proxy(session_id)
        if network_id is None:
            network_id = proxy.current_network_id
        if network_id is None:
            return "No network currently loaded."

        try:
            network = proxy.networks[network_id]
            network.set_working_variant(variant_id)
            # Clear cached loadflow results when switching variants as they might not
            # apply. Nothing was edited: the flows of each variant are still its own.
            proxy.loadflow_results.pop(network_id, None)

            logger.info(f"Switched to variant '{variant_id}' in network '{network_id}'")
            return f"Switched to variant '{variant_id}' in network '{network_id}'"
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to set working variant: {e}")
            return f"Failed to set working variant: {e!s}"

    async def get_working_variant(
        self,
        network_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Get the ID of the current working variant of a network.

        Args:
            network_id (str, optional): ID of the network. If None, uses current network.

        Returns:
            str: The ID of the current working variant.
        """
        session_id = get_session_id(ctx)
        proxy = self.get_proxy(session_id)
        if network_id is None:
            network_id = proxy.current_network_id
        if network_id is None:
            return "No network currently loaded."

        try:
            network = proxy.networks[network_id]
            variant_id = network.get_working_variant_id()
            return variant_id
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to get working variant: {e}")
            return f"Failed to get working variant: {e!s}"

    async def list_variants(
        self,
        network_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        List all available variants for a network.

        Args:
            network_id (str, optional): ID of the network. If None, uses current network.

        Returns:
            str: JSON-formatted list of variant IDs.
        """
        session_id = get_session_id(ctx)
        proxy = self.get_proxy(session_id)
        if network_id is None:
            network_id = proxy.current_network_id
        if network_id is None:
            return "No network currently loaded."

        try:
            network = proxy.networks[network_id]
            variants = network.get_variant_ids()
            current = network.get_working_variant_id()
            result = [{"id": v, "is_working": v == current} for v in variants]
            return json.dumps(result, indent=2)
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to list variants: {e}")
            return f"Failed to list variants: {e!s}"

    async def remove_variant(
        self,
        variant_id: str,
        network_id: str | None = None,
        fallback_variant_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Remove a variant from a network.

        The 'InitialState' variant cannot be removed. If the working variant is removed,
        the network automatically switches back to 'InitialState'.

        Args:
            variant_id (str): ID of the variant to remove.
            network_id (str, optional): ID of the network. If None, uses current network.

        Returns:
            str: Success message or error message.
        """
        session_id = get_session_id(ctx)
        proxy = self.get_proxy(session_id)
        if network_id is None:
            network_id = proxy.current_network_id
        if network_id is None:
            return "No network currently loaded."

        if variant_id == "InitialState":
            return "The 'InitialState' variant cannot be removed."
        if fallback_variant_id is None:
            fallback_variant_id = "InitialState"

        try:
            network = proxy.networks[network_id]
            # Only fall back if we are removing the active variant; removing an
            # inactive variant must leave the working variant untouched.
            was_working = network.get_working_variant_id() == variant_id
            network.remove_variant(variant_id)
            if was_working:
                network.set_working_variant(fallback_variant_id)
                logger.info(
                    f"Removed variant '{variant_id}' from network '{network_id}'. Setting working variant to '{fallback_variant_id}'."
                )
                return f"Variant '{variant_id}' removed from network '{network_id}'. Setting working variant to '{fallback_variant_id}'."
            logger.info(
                f"Removed variant '{variant_id}' from network '{network_id}'. Working variant unchanged."
            )
            return f"Variant '{variant_id}' removed from network '{network_id}'."
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to remove variant: {e}")
            return f"Failed to remove variant: {e!s}"

    def _solve_ac_loadflow(self, proxy, network_id, network):
        """Solve an AC load flow on the current working variant with the session's
        parameters and provider; record provenance; return (meta, error|None).

        The check tools call this on every invocation rather than trusting a cached
        result. A load flow is deterministic, so re-solving an unchanged network
        never changes a correct answer — it only guarantees the flows reflect the
        current variant/topology and the session's engine, instead of a stale,
        failed, DC, or foreign-variant/provider solve left in proxy.loadflow_results.
        """
        variant = network.get_working_variant_id()
        results = pp.loadflow.run_ac(
            network, proxy.lf_params, provider=proxy.lf_provider
        )
        if not all(r.status.name == "CONVERGED" for r in results):
            # Report non-convergence; do not record — a recorded result always
            # means a usable, converged solve.
            return None, {
                "success": False,
                "network_id": network_id,
                "loadflow_executed": True,
                "loadflow_converged": False,
                "failed_components": [
                    {
                        "component_num": r.connected_component_num,
                        "status": r.status.name,
                    }
                    for r in results
                    if r.status.name != "CONVERGED"
                ],
                "error": "Load flow failed to converge",
            }
        meta = proxy.record_loadflow(
            network_id,
            converged=True,
            dc=False,
            provider=proxy.lf_provider,
            variant=variant,
            parameters=json.loads(proxy.lf_params.to_json()),
            components=len(results),
        )
        return {**meta, "executed": True}, None

    async def check_voltage_violations(
        self,
        network_id: str | None = None,
        min_voltage: float = 0.95,
        max_voltage: float = 1.05,
        unit: str = "pu",
        use_network_limits: bool = True,
        min_nominal_voltage: float | None = None,
        max_nominal_voltage: float | None = None,
        country: str | list[str] | None = None,
        regionCvg: str | list[str] | None = None,  # camelCase: IIDM property name
        return_as: str = "inline",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        List the buses whose voltage is outside their limits, after solving a fresh
        AC load flow with the session's provider and parameters on the working
        variant.

        A bus is compared with its voltage level's own low/high limits when there
        are some and use_network_limits is True (limit_source "network"), otherwise
        with min_voltage/max_voltage (limit_source "parameter").

        Args:
            network_id (str, optional): Default: the current network.
            min_voltage, max_voltage (float, optional): Fallback band, in `unit`.
                Default 0.95 and 1.05 p.u.
            unit (str): "pu" (default; scaled by each bus's nominal voltage) or
                "kv" (applied as is to every bus).
            use_network_limits (bool): Use the voltage levels' limits where they
                exist. Default True.
            min_nominal_voltage, max_nominal_voltage (float, optional): Keep the
                buses whose nominal voltage (kV) is within the band, inclusive.
            country, regionCvg (str | list[str], optional): Keep the buses in these
                substation countries (ISO codes) or RTE regions (regionCvg, absent on
                other networks). A list or a comma-separated string.
            return_as (str): "inline" (default) or "artifact_csv" / "artifact_json"
                (every violation in a file, with a link and a preview).
            limit, cursor: Pagination of the violations (inline only).

        Returns:
            str: JSON with loadflow (the solve used), parameter_limits,
            limit_sources, total_buses, evaluated_buses, violation_count and
            violations [{bus_id, bus_name, voltage_level_id, nominal_v, v_kv, v_pu,
            violation_type, limit_kv, limit_source, deviation_kv}].
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        logger.debug(f"Checking voltage violations for network '{network_id}'")

        unit = (unit or "pu").strip().lower()
        if unit not in ("pu", "kv"):
            return json.dumps(
                {
                    "success": False,
                    "error": f"Invalid unit '{unit}': expected 'pu' or 'kv'",
                },
                indent=2,
            )

        try:
            # Folded vocabulary: the format rides in return_as
            # (artifact_json/artifact_csv); pass None for the legacy second arg.
            return_mode, artifact_format = normalize_return_options(return_as, None)
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        try:
            # Always solve a fresh AC load flow with the session's parameters, so
            # the voltages checked reflect the current variant and engine — never a
            # stale, failed, DC, or foreign-provider result left in the cache.
            loadflow_meta, lf_error = self._solve_ac_loadflow(
                proxy, network_id, network
            )
            if lf_error:
                return json.dumps(lf_error, indent=2)

            # Get buses, enriched with the nominal voltage and the limits of their
            # voltage level, so every comparison happens in kV.
            buses = network.get_buses()
            vl_columns = ["nominal_v", "low_voltage_limit", "high_voltage_limit"]
            try:
                voltage_levels = network.get_voltage_levels()
            except (pp.PyPowsyblError, KeyError):
                voltage_levels = None
            if not isinstance(voltage_levels, pd.DataFrame):
                voltage_levels = pd.DataFrame(columns=vl_columns)
            else:
                voltage_levels = voltage_levels.copy()
            for column in vl_columns:
                if column not in voltage_levels.columns:
                    voltage_levels[column] = float("nan")

            if "voltage_level_id" in buses.columns:
                enriched = buses.join(voltage_levels[vl_columns], on="voltage_level_id")
            else:
                enriched = buses.copy()
                for column in vl_columns:
                    enriched[column] = float("nan")

            violations = []
            evaluated = 0
            limit_sources = {"network": 0, "parameter": 0}
            scope = AssetScopeFilter(
                network,
                min_nominal_voltage=min_nominal_voltage,
                max_nominal_voltage=max_nominal_voltage,
                country=country,
                regionCvg=regionCvg,
            )

            for bus_id, bus in enriched.iterrows():
                v_kv = float(bus.get("v_mag", float("nan")))
                nominal_v = float(bus.get("nominal_v", float("nan")))

                # Disconnected or islanded buses carry no solved voltage.
                if pd.isna(v_kv):
                    continue

                # Output scope filter (nominal-voltage band / country / regionCvg):
                # drop out-of-scope buses before they are evaluated, counted or paged.
                if scope.active and not scope.passes(
                    [bus.get("voltage_level_id")], nominal_v=nominal_v
                ):
                    continue

                low_kv = bus.get("low_voltage_limit", float("nan"))
                high_kv = bus.get("high_voltage_limit", float("nan"))
                has_network_limits = use_network_limits and not (
                    pd.isna(low_kv) and pd.isna(high_kv)
                )

                if has_network_limits:
                    limit_source = "network"
                    low_kv = float("-inf") if pd.isna(low_kv) else float(low_kv)
                    high_kv = float("inf") if pd.isna(high_kv) else float(high_kv)
                elif unit == "kv":
                    limit_source = "parameter"
                    low_kv, high_kv = float(min_voltage), float(max_voltage)
                else:
                    # Per-unit thresholds need a nominal voltage to become kV.
                    if pd.isna(nominal_v) or nominal_v <= 0:
                        continue
                    limit_source = "parameter"
                    low_kv = float(min_voltage) * nominal_v
                    high_kv = float(max_voltage) * nominal_v

                evaluated += 1
                limit_sources[limit_source] += 1

                if low_kv <= v_kv <= high_kv:
                    continue

                is_low = v_kv < low_kv
                breached = low_kv if is_low else high_kv
                bus_name = bus.get("name", "")
                voltage_level_id = bus.get("voltage_level_id", "")
                violations.append(
                    {
                        "bus_id": str(bus_id),
                        "bus_name": "" if pd.isna(bus_name) else bus_name,
                        "voltage_level_id": ""
                        if pd.isna(voltage_level_id)
                        else voltage_level_id,
                        "nominal_v": None
                        if pd.isna(nominal_v)
                        else round(nominal_v, 3),
                        "v_kv": round(v_kv, 3),
                        "v_pu": (
                            None
                            if pd.isna(nominal_v) or nominal_v <= 0
                            else round(v_kv / nominal_v, 4)
                        ),
                        "violation_type": "LOW_VOLTAGE" if is_low else "HIGH_VOLTAGE",
                        "limit_kv": round(breached, 3),
                        "limit_source": limit_source,
                        "deviation_kv": round(abs(v_kv - breached), 3),
                    }
                )

            summary = {
                "success": True,
                "network_id": network_id,
                "loadflow_executed": loadflow_meta["executed"],
                "loadflow": {
                    k: loadflow_meta[k]
                    for k in ("converged", "dc", "provider", "variant", "parameters")
                },
                "parameter_limits": {
                    "min": min_voltage,
                    "max": max_voltage,
                    "unit": unit,
                },
                "limit_sources": limit_sources,
                "total_buses": len(buses),
                "evaluated_buses": evaluated,
                "violation_count": len(violations),
            }

            if scope.active:
                summary["filters_applied"] = scope.describe()

            if return_mode == "artifact":
                result = artifact_response(
                    summary,
                    violations,
                    f"{network_id}_voltage_violations",
                    artifact_format,
                )
            else:
                try:
                    violations_out, pagination = paginate(
                        violations, limit=limit, cursor=cursor
                    )
                except ValueError as e:
                    return json.dumps({"success": False, "error": str(e)}, indent=2)

                result = attach_pagination(
                    {**summary, "violations": violations_out}, pagination
                )

            logger.info(
                f"Voltage check completed for network '{network_id}': {len(violations)} violations found"
            )
            return json.dumps(result, indent=2, default=str)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to check voltage violations: {e}")
            return json.dumps(
                {"success": False, "network_id": network_id, "error": str(e)}, indent=2
            )

    async def check_current_violations(
        self,
        network_id: str | None = None,
        element_type: str | None = None,
        threshold_percent: float = 100.0,
        limit_kind: str = "permanent",
        min_nominal_voltage: float | None = None,
        max_nominal_voltage: float | None = None,
        country: str | list[str] | None = None,
        regionCvg: str | list[str] | None = None,  # camelCase: IIDM property name
        main_component: str = "none",
        return_as: str = "inline",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        List the branches loaded above a threshold in the N state, worst first,
        after solving a fresh AC load flow with the session's provider and
        parameters on the working variant.

        Branches carrying a current on a terminal with no permanent limit cannot be
        checked: they are listed apart, in `unrated`, rather than passing silently.

        Args:
            network_id (str, optional): Default: the current network.
            element_type (str, optional): One branch type. Default: "line",
                "two_windings_transformer" and "three_windings_transformer".
            threshold_percent (float): Report the branches loaded strictly above
                this. Default 100.
            limit_kind (str): "permanent" (default) or "temporary" (the short-term
                limit, or the permanent one where there is none).
            min_nominal_voltage, max_nominal_voltage (float, optional): Keep the
                branches whose higher nominal voltage (kV) is within the band,
                inclusive.
            country, regionCvg (str | list[str], optional): Keep the branches with
                either end in these countries (ISO codes) or RTE regions. A list or
                a comma-separated string.
            main_component (str): "none" (default, every branch), "both",
                "connected" or "synchronous".
            return_as (str): "inline" (default) or "artifact_csv" / "artifact_json".
            limit, cursor: Pagination of the violations (inline only).

        Returns:
            str: JSON with total_elements, matched_count, violation_count,
            violations [{element_id, name, element_type, voltage_level1/2/3_id,
            nominal_v, i_a, limit_a, loading_percent, excess_percent,
            missing_sides, limit_kind}] (i_a and limit_a: the worst-loaded
            terminal), unrated_count and unrated. On non-convergence, success false
            with failed_components.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        kind = (limit_kind or "permanent").strip().lower()
        if kind not in ("permanent", "temporary"):
            return json.dumps(
                {
                    "success": False,
                    "error": f"Invalid limit_kind '{limit_kind}': expected "
                    "'permanent' or 'temporary'",
                },
                indent=2,
            )
        try:
            return_mode, artifact_format = normalize_return_options(return_as, None)
            parse_main_component(main_component)  # validate; delegated call reuses it
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        metric = (
            "loading_percent" if kind == "permanent" else "loading_percent_temporary"
        )

        try:
            # Always solve a fresh AC load flow with the session's parameters, so
            # the currents checked reflect the current variant and engine — never a
            # stale, failed, DC, or foreign-provider result left in the cache.
            loadflow_meta, lf_error = self._solve_ac_loadflow(
                proxy, network_id, network
            )
            if lf_error:
                return json.dumps(lf_error, indent=2)

            types = [element_type] if element_type else list(LOADING_BRANCH_TYPES)
            working_variant = network.get_working_variant_id()

            # Nominal voltage per voltage level — used to label every violation's
            # nominal_v. Band / country / regionCvg scoping is delegated to the
            # shared AssetScopeFilter, applied per row before sort and pagination.
            vl_nominal = {}
            try:
                vls = network.get_voltage_levels()
                if isinstance(vls, pd.DataFrame) and "nominal_v" in vls.columns:
                    vl_nominal = vls["nominal_v"].to_dict()
            except (pp.PyPowsyblError, ValueError, KeyError):
                vl_nominal = {}

            scope = AssetScopeFilter(
                network,
                min_nominal_voltage=min_nominal_voltage,
                max_nominal_voltage=max_nominal_voltage,
                country=country,
                regionCvg=regionCvg,
            )

            violations = []
            # Branches that carry a current on a terminal with no permanent rating:
            # the overload check cannot see that terminal, so it is reported here
            # as a coverage gap rather than silently skipped. One OR clause on the
            # same query surfaces them with no extra fetch.
            unrated = []
            total_elements = 0
            for element_t in types:
                cursor_t = None
                while True:
                    raw = await self.get_network_element_data(
                        network_id=network_id,
                        variant_id=working_variant,
                        element_type=element_t,
                        conditions={
                            "any": [
                                {
                                    "field": metric,
                                    "op": ">",
                                    "value": threshold_percent,
                                },
                                {"field": "unrated_sides", "op": ">", "value": 0},
                            ]
                        },
                        order_by=f"-{metric}",
                        attach=["current_limits"],
                        main_component=main_component,
                        limit=MAX_PAGINATION_LIMIT,
                        cursor=cursor_t,
                        ctx=ctx,
                    )
                    data = json.loads(raw)
                    if not data.get("success"):
                        return raw
                    # total_elements is the full table size, repeated on every
                    # page; count it once per type (on the first page).
                    if cursor_t is None:
                        total_elements += data.get("total_elements", 0)
                    for element_id, fields in data.get("elements", {}).items():
                        nominal_v = element_nominal_voltage(
                            element_t, fields, vl_nominal
                        )
                        # Output scope filter (band / country / regionCvg). Drops
                        # the branch from both `violations` and the `unrated`
                        # coverage list, before the sort/count/paginate below.
                        if scope.active and not scope.passes(
                            [
                                fields.get("voltage_level1_id"),
                                fields.get("voltage_level2_id"),
                                fields.get("voltage_level3_id"),
                            ],
                            nominal_v=nominal_v,
                        ):
                            continue
                        # Which energised terminals have no permanent rating (so
                        # their loading could not be computed). [] for a fully-rated
                        # branch — the common case.
                        missing_sides = unrated_loaded_sides(fields, element_t)
                        nominal_out = (
                            None if pd.isna(nominal_v) else round(float(nominal_v), 3)
                        )
                        name = fields.get("name") or ""
                        name = "" if pd.isna(name) else name
                        loading = fields.get(metric)
                        is_overload = (
                            loading is not None
                            and not pd.isna(loading)
                            and float(loading) > threshold_percent
                        )
                        if is_overload:
                            # i_a / limit_a describe the dimensioning terminal — the
                            # side whose |i| / limit drives loading_percent — so they
                            # match the reported loading on an asymmetric transformer.
                            i_a, limit_a = dimensioning_terminal(
                                fields, kind, element_t
                            )
                            violations.append(
                                {
                                    "element_id": element_id,
                                    "name": name,
                                    "element_type": element_t,
                                    "voltage_level1_id": fields.get(
                                        "voltage_level1_id"
                                    ),
                                    "voltage_level2_id": fields.get(
                                        "voltage_level2_id"
                                    ),
                                    # None off a 3WT; present so a three-winding
                                    # overload names its third leg (uniform schema).
                                    "voltage_level3_id": fields.get(
                                        "voltage_level3_id"
                                    ),
                                    "nominal_v": nominal_out,
                                    "i_a": None if i_a is None else round(i_a, 3),
                                    "limit_a": None
                                    if limit_a is None
                                    else round(limit_a, 3),
                                    "loading_percent": round(float(loading), 2),
                                    "excess_percent": round(float(loading) - 100.0, 2),
                                    # Non-empty when an overloaded asset ALSO has an
                                    # unrated energised terminal the check can't see.
                                    "missing_sides": missing_sides,
                                    "limit_kind": kind,
                                    "violation_type": "CURRENT",
                                }
                            )
                        elif missing_sides:
                            # Not overloaded on its rated terminals, but a terminal
                            # with no rating went unchecked — surface the gap.
                            unrated.append(
                                {
                                    "element_id": element_id,
                                    "name": name,
                                    "element_type": element_t,
                                    "voltage_level1_id": fields.get(
                                        "voltage_level1_id"
                                    ),
                                    "voltage_level2_id": fields.get(
                                        "voltage_level2_id"
                                    ),
                                    "voltage_level3_id": fields.get(
                                        "voltage_level3_id"
                                    ),
                                    "nominal_v": nominal_out,
                                    "missing_sides": missing_sides,
                                }
                            )
                    pagination = data.get("pagination")
                    if not pagination:
                        break
                    next_cursor = pagination.get("nextCursor")
                    if next_cursor is None or next_cursor == cursor_t:
                        break
                    cursor_t = next_cursor

            # Worst first, across every type (no caller sort — a safety report has
            # one sensible order).
            violations.sort(
                key=lambda v: (
                    v["loading_percent"]
                    if v["loading_percent"] is not None
                    else float("-inf")
                ),
                reverse=True,
            )
            # Coverage gaps have no loading to rank by; stable by id.
            unrated.sort(key=lambda u: u["element_id"])

            summary = {
                "success": True,
                "network_id": network_id,
                "loadflow_executed": loadflow_meta["executed"],
                "loadflow": {
                    k: loadflow_meta[k]
                    for k in ("converged", "dc", "provider", "variant", "parameters")
                },
                "element_types": types,
                "threshold_percent": threshold_percent,
                "limit_kind": kind,
                "total_elements": total_elements,
                "matched_count": len(violations),
                "violation_count": len(violations),
                # Branches the check could not fully evaluate (an energised terminal
                # with no permanent rating). Empty on well-rated networks.
                "unrated_count": len(unrated),
                "unrated": unrated,
            }

            if scope.active:
                summary["filters_applied"] = scope.describe()

            if return_mode == "artifact":
                result = artifact_response(
                    summary,
                    violations,
                    f"{network_id}_current_violations",
                    artifact_format,
                )
            else:
                try:
                    violations_out, pagination = paginate(
                        violations, limit=limit, cursor=cursor
                    )
                except ValueError as e:
                    return json.dumps({"success": False, "error": str(e)}, indent=2)
                result = attach_pagination(
                    {
                        **summary,
                        "returned_count": len(violations_out),
                        "violations": violations_out,
                    },
                    pagination,
                )
                if pagination and len(violations_out) < len(violations):
                    result["truncated"] = True
                    result["hint"] = (
                        "More violations than this page; use return_as='artifact_json' "
                        "for every match, or page with cursor."
                    )

            logger.info(
                f"Current check for '{network_id}': {len(violations)} violations found"
            )
            return json.dumps(result, indent=2, default=str)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to check current violations: {e}")
            return json.dumps(
                {"success": False, "network_id": network_id, "error": str(e)}, indent=2
            )

    @staticmethod
    def _loadflow_reliability_block(
        proxy, network_id, variant_id, conditions, order_by, elements_df
    ):
        """Flag outdated flows, or a filter that leans on load-flow values without a
        verified solve.

        get_network_element_data is a pure read — it never solves (that would clobber
        the named variant it reads and re-solve inside the check_current_violations
        loop). But a condition or order_by on a load-flow-dependent field
        (loading_percent, p_abs, i1, v_mag, ...) only means something once the variant
        carries a fresh, converged, AC, current-provider solve; otherwise the rows are
        all-NaN (so the filter silently returns nothing) or reflect a stale solve.

        Returns a block to merge into the response: a `loadflow` provenance echo plus,
        when the state cannot be verified fresh, a LOUD `warnings` entry and a
        `reliability` flag. A read that filters on none of them only gets the warning
        when the variant was edited since its last load flow and the table shows flows;
        otherwise an empty block, so its response is unchanged.
        """
        try:
            referenced = collect_condition_fields(conditions)
        except FilterError:
            referenced = set()
        order_text = str(order_by).strip() if order_by else ""
        if order_text and order_text.lower() not in (
            "asc",
            "desc",
            "ascending",
            "descending",
        ):
            referenced.add(order_text.lstrip("+-").strip())

        lf_referenced = sorted(referenced & LOADFLOW_DEPENDENT_FIELDS)
        # Certain "no flows present": every load-flow state column in the table is NaN.
        present_state = [c for c in LOADFLOW_STATE_COLUMNS if c in elements_df.columns]
        filled_state = [c for c in present_state if elements_df[c].notna().any()]
        no_flows = bool(present_state) and not filled_state
        outdated = proxy.has_outdated_flows(network_id, variant_id)
        if not lf_referenced:
            if not (outdated and filled_state):
                return {}  # no flows, or not known to be old: no echo, no warning
            return {
                "reliability": "STALE_LOADFLOW",
                "warnings": [
                    (
                        f"WARNING - STALE LOAD FLOW: variant '{variant_id}' was "
                        f"edited after its last load flow, so {', '.join(filled_state)} "
                        "are from before the edit. The other columns are current. "
                        "Call run_loadflow on this variant, then read again."
                    )
                ],
            }

        record = proxy.loadflow_results.get(network_id)
        fresh = bool(
            record
            and record.get("variant") == variant_id
            and record.get("converged")
            and not record.get("dc")
            and record.get("provider") == proxy.lf_provider
        )

        block = {
            "loadflow": record if record else None,
            "loadflow_dependent_fields": lf_referenced,
        }
        if fresh and not no_flows:
            return block  # verified solve backs the values; provenance only

        if no_flows:
            reason = (
                "no load flow has populated this variant (every flow/voltage column "
                "is empty)"
            )
        elif outdated:
            reason = "this variant was edited after its last load flow"
        elif record is None:
            reason = "no load flow has been solved for this network this session"
        else:
            reason = (
                "the last recorded solve does not match this query "
                f"(solved variant={record.get('variant')!r}, "
                f"converged={record.get('converged')}, dc={record.get('dc')}, "
                f"provider={record.get('provider')!r})"
            )
        block["reliability"] = "UNVERIFIED_LOADFLOW"
        block["warnings"] = [
            (
                "WARNING - UNVERIFIED LOAD FLOW: this query filters or sorts on "
                f"load-flow-dependent field(s) {lf_referenced} but {reason}. "
                "get_network_element_data does NOT solve a load flow, so these "
                "results may be EMPTY (unsolved rows are dropped) or STALE. Run a "
                "load flow on this variant first, or use check_current_violations / "
                "check_voltage_violations, which always solve before checking."
            )
        ]
        logger.warning(
            f"get_network_element_data on '{network_id}' (variant '{variant_id}') "
            f"filtered on load-flow-dependent {lf_referenced} with an unverified "
            f"load flow: {reason}"
        )
        return block

    async def get_network_element_data(
        self,
        network_id: str | None = None,
        variant_id="InitialState",
        element_type: str | None = None,
        conditions: list | dict | str | None = None,
        order_by: str | None = None,
        attach: list[str] | None = None,
        main_component: str = "both",
        get_only_ids: bool = False,
        return_as: str = "inline",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Read one element table of a variant, optionally filtered and sorted
        server-side. Reads InitialState unless given variant_id, and never solves
        a load flow: flows are those of the last one on that variant. `warnings`
        tells when the variant was edited since (STALE_LOADFLOW), or when a filter
        or sort on flows has no verified load flow (UNVERIFIED_LOADFLOW).

        Args:
            element_type (str): Singular pypowsybl ElementType, lowercased: "line",
                "generator", "bus", "two_windings_transformer" (the one meant by
                "transformer"), ... (see the pypowsybl-element-types skill).
            network_id (str, optional): Default: the current network.
            variant_id (str): Default "InitialState".
            conditions (list | dict | str, optional): Filter. A list is an AND;
                {"all": [...]} / {"any": [...]} nest AND / OR. Each leaf is
                {"field", "op", "value"}, or {"field", "op", "ref": other field}.
                field: a column, or loading_percent, loading_percent_temporary,
                p_abs, q_abs, unrated_sides. op: > >= < <= == != in not_in.
                None: the whole table.
            order_by (str, optional): "-field" descending, "field" ascending.
                Default with conditions: the first one's field, descending.
            attach (list[str], optional): Extra columns: "current_limits" (A),
                "geotags" (country, regionCvg), "voltage_limits" (buses, kV),
                "load_detail" (fixed/variable p0, q0), "entsoe_category"
                (generators), "extension:<name>" (<name>_<column>).
            main_component (str): "both" (default), "connected", "synchronous" or
                "none" (islands included).
            get_only_ids (bool): Return the ids only. Default False.
            return_as (str): "inline" (default) or "artifact_csv" / "artifact_json".
            limit, cursor: Pagination; a filtered or sorted read always paginates.

        Returns:
            str: JSON with the elements page (or the artifact); with conditions
            or order_by, also total_elements and matched_count. loading_percent is
            max(|i1|, |i2|) / permanent limit x 100 on branches, |p| / max_p on
            generators.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        logger.debug(f"Getting {element_type} data for network '{network_id}'")

        if element_type is None:
            msg = "Element type is required"
            logger.warning(msg)
            return json.dumps({"success": False, "error": msg}, indent=2)

        try:
            # artifact_format is folded into return_as now ({inline, artifact_json,
            # artifact_csv}); pass None for the legacy second argument.
            return_mode, artifact_format = normalize_return_options(return_as, None)
            main_connected_component, main_synchronous_component = parse_main_component(
                main_component
            )
            attach_tokens = set(attach or [])
            unknown_attach = {
                t
                for t in attach_tokens - _SUPPORTED_ATTACH_TOKENS
                if not is_extension_token(t)
            }
            if unknown_attach:
                supported = sorted(_SUPPORTED_ATTACH_TOKENS) + sorted(
                    EXTENSION_ATTACH_ALIASES
                )
                raise ValueError(
                    f"Unknown attach token(s): {', '.join(sorted(unknown_attach))}. "
                    f"Supported: {', '.join(supported)}, "
                    f"{EXTENSION_TOKEN_PREFIX}<extension name>"
                )
            extension_joins = (
                parse_extension_tokens(attach_tokens, element_type)
                if element_type is not None
                else []
            )
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        # This is a read tool, but reading a specific variant requires switching
        # the working variant (and again for the comparison path). The network is
        # shared/cached in the session, so we capture the caller's active variant
        # and restore it in the finally block to avoid leaking state.
        original_variant_id = network.get_working_variant_id()

        try:
            if variant_id not in network.get_variant_ids():
                msg = f"Variant '{variant_id}' not found in network '{network_id}'"
                logger.warning(msg)
                return json.dumps({"success": False, "error": msg}, indent=2)

            network.set_working_variant(variant_id)

            # Map element types to network methods
            element_methods = ELEMENT_TYPE_TO_GETTER

            if element_type not in element_methods:
                msg = (
                    f"Invalid element type '{element_type}'. "
                    f"{element_type_hint(element_type, element_methods)}"
                )
                logger.warning(msg)
                return json.dumps({"success": False, "error": msg}, indent=2)

            method_name = element_methods[element_type]
            if not hasattr(network, method_name):
                msg = f"Method '{method_name}' not available for this network"
                logger.warning(msg)
                return json.dumps({"success": False, "error": msg}, indent=2)

            method = getattr(network, method_name)

            # Optional restriction to the network's "main" area. Computed after
            # the working variant is set (component labels are variant-specific)
            # and after type validation (so invalid input returns before the
            # extra get_buses()). None when no restriction is requested.
            main_bus_ids = main_area_bus_ids(
                network,
                main_connected_component=main_connected_component,
                main_synchronous_component=main_synchronous_component,
            )

            # get_only_ids: return just the element IDs (the former
            # get_network_elements_ids tool), reflecting variant_id set above.
            # Uses the native get_elements_ids() enum fast path where available,
            # otherwise the getter's index. Skips enrichment, comparison and
            # filtering; the output shape matches the standalone tool exactly.
            if get_only_ids:
                fast_path_types = {
                    "generator",
                    "load",
                    "line",
                    "two_windings_transformer",
                }
                if element_type in fast_path_types:
                    element_ids = network.get_elements_ids(
                        element_type_enum(element_type),
                        main_connected_component=main_connected_component,
                        main_synchronous_component=main_synchronous_component,
                    )
                    logger.debug(
                        f"Retrieved {len(element_ids)} {element_type} IDs from "
                        f"network '{network_id}' using get_elements_ids()"
                    )
                else:
                    element_ids = filter_elements_to_main_area(
                        method(), network, element_type, main_bus_ids
                    ).index.tolist()
                    logger.debug(
                        f"Retrieved {len(element_ids)} {element_type} IDs from "
                        f"network '{network_id}' using {method_name}()"
                    )

                if return_mode == "artifact":
                    # Every ID, one row each: the full list is exactly what would
                    # flood the answer if it were inlined.
                    return json.dumps(
                        artifact_response(
                            {
                                "success": True,
                                "network_id": network_id,
                                "variant_id": variant_id,
                                "element_type": element_type,
                                "total_elements": len(element_ids),
                            },
                            [{"id": element_id} for element_id in element_ids],
                            f"{network_id}_{element_type}_ids",
                            artifact_format,
                        ),
                        indent=2,
                        default=str,
                    )

                try:
                    ids_page, pagination = paginate(
                        element_ids, limit=limit, cursor=cursor
                    )
                except ValueError as e:
                    return json.dumps({"success": False, "error": str(e)}, indent=2)

                if pagination is None:
                    return json.dumps(element_ids, indent=2)

                return json.dumps(
                    attach_pagination(
                        {
                            "network_id": network_id,
                            "element_type": element_type,
                            "element_ids": ids_page,
                        },
                        pagination,
                    ),
                    indent=2,
                )

            raw_elements = method()
            # A getter should return a DataFrame; guard so a getter that returns
            # something else (an empty table surfaced as None, or a test double)
            # degrades to an empty frame instead of corrupting the filter /
            # pagination path with a non-DataFrame.
            if not isinstance(raw_elements, pd.DataFrame):
                raw_elements = pd.DataFrame()
            elements_df = filter_elements_to_main_area(
                raw_elements, network, element_type, main_bus_ids
            )

            # get_lines() returns i1/i2 (current in A) but not Imax. Imax is in
            # get_loading_limits(). We materialise the full ampacity set
            # (permanent_limit1/2/3, temporary_limit1/2/3) so loading_percent and
            # loading_percent_temporary resolve, and a leaf can compare against a
            # per-row rating. Triggered structurally — any branch table carries an
            # i1 column (line, 2WT, 3WT, tie_line) — which mirrors _branch_terminals
            # and auto-covers every multi-terminal type without a hardcoded set. The
            # current_limits attach token forces the same join on a type that has no
            # i1 column (e.g. a single-terminal dangling_line); attach_full_current_limits
            # is a no-op when the limits table declares nothing for these ids.
            if "i1" in elements_df.columns or "current_limits" in attach_tokens:
                limits_df = None
                try:
                    limits_df = network.get_loading_limits()
                except (pp.PyPowsyblError, ValueError, KeyError) as e:
                    logger.debug(f"get_loading_limits failed: {e}")
                elements_df = attach_full_current_limits(elements_df, limits_df)

            # Transformer tables do not carry their tap-changer details. Join the
            # tap position, range and regulated side so the caller sees them in
            # one call (see set_tap_position() to change the position).
            if element_type in (
                "two_windings_transformer",
                "three_windings_transformer",
            ):
                ratio_df = None
                phase_df = None
                try:
                    ratio_df = network.get_ratio_tap_changers()
                except (pp.PyPowsyblError, ValueError, KeyError) as e:
                    logger.debug(f"get_ratio_tap_changers failed: {e}")
                try:
                    phase_df = network.get_phase_tap_changers()
                except (pp.PyPowsyblError, ValueError, KeyError) as e:
                    logger.debug(f"get_phase_tap_changers failed: {e}")
                elements_df = attach_tap_changer_data(
                    elements_df, ratio_df, phase_df, element_type
                )

            # Opt-in enrichments: geotags (country/regionCvg from the substation)
            # and voltage_limits (declared low/high limit on bus rows).
            if "geotags" in attach_tokens:
                elements_df = attach_substation_geotags(
                    elements_df, network, element_type
                )
            if "voltage_limits" in attach_tokens:
                elements_df = attach_voltage_limits(elements_df, network, element_type)
            # IIDM extensions (load_detail, entsoe_category, extension:<name>).
            for join in extension_joins:
                elements_df = attach_extension(elements_df, network, join)

            total_elements = len(elements_df)
            # Left out of the answer only: a filter or a sort can still use them.
            repeated = repeated_regulation_columns(elements_df, element_type)
            # Loud warning when this pure read shows flows that predate an edit, or
            # filters on some it cannot verify are a fresh converged AC solve.
            reliability = self._loadflow_reliability_block(
                proxy, network_id, variant_id, conditions, order_by, elements_df
            )
            logger.debug(
                f"Retrieved {total_elements} {element_type} from network '{network_id}'"
            )

            if conditions is not None or order_by:
                try:
                    filtered_df = apply_element_filter(
                        elements_df,
                        element_type=element_type,
                        conditions=conditions,
                        order_by=order_by,
                    ).drop(columns=repeated)
                except ValueError as e:
                    return json.dumps({"success": False, "error": str(e)}, indent=2)

                # Full number of matches, before we cut it into pages, so the
                # caller knows how many elements the filter found.
                matched_count = len(filtered_df)

                # The rows are already sorted, so a filter really means "give me
                # the most loaded ones". If no limit is asked for, we still stop at
                # the default page size: a wide filter such as loading_percent > 0
                # matches almost every line, and sending them all back would make a
                # far too big answer. You can always continue with cursor or ask
                # for a bigger limit.
                effective_limit = (
                    limit if limit is not None else DEFAULT_PAGINATION_LIMIT
                )

                summary = {
                    "success": True,
                    "network_id": network_id,
                    "variant_id": variant_id,
                    "element_type": element_type,
                    "conditions": conditions,
                    "order_by": order_by,
                    "total_elements": total_elements,
                    "matched_count": matched_count,
                    **reliability,
                }

                if return_mode == "artifact":
                    # Every match, not just the page: an artifact is asked for
                    # precisely when the whole table is wanted.
                    return json.dumps(
                        artifact_response(
                            summary,
                            dataframe_to_rows(filtered_df),
                            f"{network_id}_{element_type}_filtered",
                            artifact_format,
                        ),
                        indent=2,
                        default=str,
                    )

                try:
                    page_df, pagination = paginate(
                        filtered_df, limit=effective_limit, cursor=cursor
                    )
                except (ValueError, TypeError) as e:
                    return json.dumps({"success": False, "error": str(e)}, indent=2)

                payload = {
                    **summary,
                    "elements": json.loads(page_df.to_json(orient="index")),
                }
                payload = attach_pagination(payload, pagination)
                return json.dumps(payload, indent=2)

            elements_df = elements_df.drop(columns=repeated)
            if return_mode == "artifact":
                return json.dumps(
                    artifact_response(
                        {
                            "success": True,
                            "network_id": network_id,
                            "variant_id": variant_id,
                            "element_type": element_type,
                            "total_elements": total_elements,
                            **reliability,
                        },
                        dataframe_to_rows(elements_df),
                        f"{network_id}_{element_type}",
                        artifact_format,
                    ),
                    indent=2,
                    default=str,
                )

            try:
                page_df, pagination = paginate(elements_df, limit=limit, cursor=cursor)
            except ValueError as e:
                return json.dumps({"success": False, "error": str(e)}, indent=2)

            if pagination is None and not reliability:
                return page_df.to_json(orient="index", indent=2)

            payload = attach_pagination(
                {
                    "network_id": network_id,
                    "variant_id": variant_id,
                    "element_type": element_type,
                    **reliability,
                    "elements": json.loads(page_df.to_json(orient="index")),
                },
                pagination,
            )
            return json.dumps(payload, indent=2)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to get network element data: {e}")
            return json.dumps(
                {
                    "success": False,
                    "error": f"Failed to get network element data: {e!s}",
                },
                indent=2,
            )
        finally:
            # Restore the caller's working variant so a read never leaks the
            # variant switches done above into the shared/cached network.
            try:
                network.set_working_variant(original_variant_id)
            except (pp.PyPowsyblError, ValueError, KeyError) as e:
                logger.warning(
                    f"Could not restore working variant '{original_variant_id}': {e}"
                )

    async def get_outage_groups(
        self,
        element_ids: list[str],
        network_id: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Tell what goes out with an element when it trips, in the working variant: the
        equipment it cuts off from the main grid, and the load and generation lost.
        No load flow: for overloads and voltages, use run_security_analysis.

        Args:
            element_ids (list[str]): Lines, transformers, busbar sections, switches,
                generators, ... Each one is a separate outage.
            network_id (str, optional): Default: the current network.

        Returns:
            str: JSON with outages {element_id: {element_type, also_out {type: [ids]},
            load_mw, generation_mw}}. also_out leaves out the element itself. The MW
            are setpoints (p0, target_p), the element's own included. An element
            already disconnected loses nothing.
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        logger.debug(f"Getting outage groups for network '{network_id}'")

        try:
            groups = network.get_outage_groups(element_ids=element_ids)
            types = network.get_identifiables(attributes=["type"])["type"].str.lower()
            load = network.get_loads(attributes=["p0"])["p0"]
            generation = pd.concat(
                [
                    network.get_generators(attributes=["target_p"])["target_p"],
                    network.get_batteries(attributes=["target_p"])["target_p"],
                ]
            )

            outages = {}
            for element_id in dict.fromkeys(element_ids):
                group = groups[element_id]
                also_out: dict[str, list[str]] = {}
                for lost_id in sorted(set(group) - {element_id}):
                    also_out.setdefault(types[lost_id], []).append(lost_id)
                outages[element_id] = {
                    "element_type": types[element_id],
                    "also_out": also_out,
                    "load_mw": round(float(load[load.index.isin(group)].sum()), 2),
                    "generation_mw": round(
                        float(generation[generation.index.isin(group)].sum()), 2
                    ),
                }

            return json.dumps(
                {
                    "success": True,
                    "network_id": network_id,
                    "variant_id": network.get_working_variant_id(),
                    "outages": outages,
                },
                indent=2,
            )

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to get outage groups: {e}")
            return json.dumps({"success": False, "error": str(e)}, indent=2)

    async def compare_variants(
        self,
        network_id: str | None = None,
        element_type: str = "line",
        variant_a: str = "InitialState",
        variant_b: str | None = None,
        conditions: list | dict | str | None = None,
        columns: list[str] | None = None,
        column_types: str = "both",
        atol: float = 1e-6,
        rtol: float = 1e-4,
        return_as: str = "inline",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Diff one element table between two variants of a network: rows added,
        removed and changed, with the value in each.

        A variant holds state, not equipment, so an outage shows up in `changed`
        (connected1 true to false), not in `removed`. Solve both variants first to
        compare flows or voltages. See the pypowsybl-variants skill.

        Args:
            network_id (str, optional): Default: the current network.
            element_type (str): Table to diff ("line", "generator", "switch", ...).
                Default "line". "bus" is refused.
            variant_a (str): The reference. Default "InitialState".
            variant_b (str): The variant compared with it. Required.
            conditions (list | dict | str, optional): Scope, with the grammar of
                get_network_element_data, on fields that do not change between
                variants only: country[1/2], regionCvg[1/2], nominal_v,
                substation_id, voltage_level_id[1/2].
            columns (list[str], optional): Columns to diff. Overrides column_types.
            column_types (str): "both" (default), "numeric", or "non_numeric"
                (status, booleans and ids: no flow noise).
            atol, rtol (float): Tolerance of float columns, as numpy isclose.
                Default 1e-6 and 1e-4, above solver noise; 0 for an exact diff.
                Booleans and integers are always compared exactly.
            return_as (str): "inline" (default) or "artifact_csv" / "artifact_json"
                (one row per change: id, change_type, column, value_a, value_b).
            limit, cursor: Pagination of `changed`.

        Returns:
            str: JSON with counts {total, scoped, common, added, removed, changed},
            added, removed and changed [{id, changes: {column: {a, b}}}].
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        if element_type == "bus":
            return json.dumps(
                {
                    "success": False,
                    "error": "compare_variants cannot diff 'bus': the bus view is "
                    "topology-derived and its ids churn between variants. Diff a "
                    "stable equipment type instead.",
                },
                indent=2,
            )
        if variant_b is None:
            return json.dumps(
                {"success": False, "error": "variant_b is required."}, indent=2
            )

        try:
            return_mode, artifact_format = normalize_return_options(return_as, None)
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        if column_types not in ("both", "numeric", "non_numeric"):
            return json.dumps(
                {
                    "success": False,
                    "error": "column_types must be 'both', 'numeric' or 'non_numeric'",
                },
                indent=2,
            )
        try:
            atol, rtol = float(atol), float(rtol)
        except (TypeError, ValueError):
            return json.dumps(
                {"success": False, "error": "atol and rtol must be numbers"},
                indent=2,
            )
        if atol < 0 or rtol < 0:
            return json.dumps(
                {"success": False, "error": "atol and rtol must be >= 0"}, indent=2
            )

        element_methods = ELEMENT_TYPE_TO_GETTER
        if element_type not in element_methods:
            return json.dumps(
                {
                    "success": False,
                    "error": f"Invalid element type '{element_type}'. "
                    f"{element_type_hint(element_type, element_methods)}",
                },
                indent=2,
            )
        method_name = element_methods[element_type]
        if not hasattr(network, method_name):
            return json.dumps(
                {
                    "success": False,
                    "error": f"Method '{method_name}' not available for this network",
                },
                indent=2,
            )
        method = getattr(network, method_name)

        # Reject any scope field outside the variant-independent allowlist before
        # touching the network.
        try:
            referenced = collect_condition_fields(conditions)
        except FilterError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)
        illegal = referenced - _COMPARE_SCOPE_ALLOWLIST
        if illegal:
            return json.dumps(
                {
                    "success": False,
                    "error": "compare_variants scopes only by variant-independent "
                    f"fields ({', '.join(sorted(_COMPARE_SCOPE_ALLOWLIST))}); "
                    f"{', '.join(sorted(illegal))} is per-variant state and would "
                    "fake added/removed.",
                },
                indent=2,
            )

        original_variant_id = network.get_working_variant_id()
        try:
            existing = network.get_variant_ids()
            for vid in (variant_a, variant_b):
                if vid not in existing:
                    return json.dumps(
                        {
                            "success": False,
                            "error": f"Variant '{vid}' not found in network '{network_id}'",
                        },
                        indent=2,
                    )

            def scoped(vid):
                network.set_working_variant(vid)
                frame = method()
                frame = _attach_scope_columns(frame, network, element_type, referenced)
                if conditions is not None:
                    frame = apply_element_filter(
                        frame, element_type=element_type, conditions=conditions
                    )
                return frame

            network.set_working_variant(variant_a)
            base = method()
            total = len(base)
            # Diff only the element's OWN columns: scope columns attached for
            # `conditions` (country1, nominal_v, substation_id) are
            # variant-independent, so they never differ and would only widen the
            # comparison.
            base_cols = list(base.columns)
            df_a = scoped(variant_a)
            df_b = scoped(variant_b)

            added = list(df_b.index.difference(df_a.index))
            removed = list(df_a.index.difference(df_b.index))
            common = df_a.index.intersection(df_b.index)

            present = [c for c in base_cols if c in df_a.columns and c in df_b.columns]
            missing_columns: list[str] = []
            if columns:
                # An explicit list wins over column_types; flag unknown names
                # instead of dropping them silently.
                missing_columns = [c for c in columns if c not in present]
                diff_cols = [c for c in columns if c in present]
            else:
                # One change, one name: unless a variant needs the new ones too.
                repeated = set(
                    repeated_regulation_columns(df_a, element_type)
                ).intersection(repeated_regulation_columns(df_b, element_type))
                diff_cols = [c for c in present if c not in repeated]
                if column_types == "numeric":
                    diff_cols = [c for c in diff_cols if _is_true_numeric(df_a[c])]
                elif column_types == "non_numeric":
                    diff_cols = [c for c in diff_cols if not _is_true_numeric(df_a[c])]

            a_common = df_a.loc[common, diff_cols]
            b_common = df_b.loc[common, diff_cols]

            # Vectorised cell diff: differs, except both-NaN. For float columns, a
            # pair within atol/rtol counts as unchanged (load-flow numerical
            # noise); bool/int columns are always compared exactly. Only the True
            # cells are materialised, so the cost is O(changes), not O(rows x cols).
            ne = (a_common != b_common) & ~(a_common.isna() & b_common.isna())
            if atol or rtol:
                float_cols = [
                    c
                    for c in diff_cols
                    if is_float_dtype(a_common[c]) and is_float_dtype(b_common[c])
                ]
                if float_cols:
                    close = pd.DataFrame(
                        np.isclose(
                            a_common[float_cols].to_numpy(dtype=float),
                            b_common[float_cols].to_numpy(dtype=float),
                            rtol=rtol,
                            atol=atol,
                            equal_nan=True,
                        ),
                        index=a_common.index,
                        columns=float_cols,
                    )
                    ne[float_cols] &= ~close

            changed_by_id: dict = {}
            stacked = ne.stack()
            for element_id, col in stacked[stacked].index:
                # DataFrame.at yields numpy scalars; json_scalar coerces them to
                # native bool/int/float so json.dumps emits real types, not
                # "True" / "3" via default=str. Feeds the artifact rows too.
                changed_by_id.setdefault(element_id, {})[col] = {
                    "a": json_scalar(a_common.at[element_id, col]),
                    "b": json_scalar(b_common.at[element_id, col]),
                }
            changed = [
                {"id": element_id, "changes": changes}
                for element_id, changes in changed_by_id.items()
            ]

            counts = {
                "total": total,
                "scoped": len(df_a),
                "common": len(common),
                "added": len(added),
                "removed": len(removed),
                "changed": len(changed),
            }
            summary = {
                "success": True,
                "network_id": network_id,
                "element_type": element_type,
                "variant_a": variant_a,
                "variant_b": variant_b,
                "conditions": conditions,
                "counts": counts,
            }
            warnings = []
            # For an equipment type, a non-empty added/removed is an artifact of
            # filter divergence or a getter dropping rows, never a real change.
            if added or removed:
                warnings.append(
                    "Non-empty added/removed on an equipment type usually means a "
                    "getter dropped rows or the filter diverged, not a structural "
                    "change; equipment index sets should match across variants."
                )
            if missing_columns:
                warnings.append(
                    "requested columns not found and skipped: "
                    + ", ".join(missing_columns)
                )
            if warnings:
                summary["warning"] = " ".join(warnings)

            if return_mode == "artifact":
                rows = []
                for element_id in added:
                    rows.append(
                        {
                            "id": element_id,
                            "change_type": "added",
                            "column": None,
                            "value_a": None,
                            "value_b": None,
                        }
                    )
                for element_id in removed:
                    rows.append(
                        {
                            "id": element_id,
                            "change_type": "removed",
                            "column": None,
                            "value_a": None,
                            "value_b": None,
                        }
                    )
                for entry in changed:
                    for col, pair in entry["changes"].items():
                        rows.append(
                            {
                                "id": entry["id"],
                                "change_type": "changed",
                                "column": col,
                                "value_a": pair["a"],
                                "value_b": pair["b"],
                            }
                        )
                return json.dumps(
                    artifact_response(
                        summary,
                        rows,
                        f"{network_id}_{element_type}_variant_diff",
                        artifact_format,
                    ),
                    indent=2,
                    default=str,
                )

            added_page, added_truncated = (
                (added[:_COMPARE_ID_LIST_CAP], True)
                if len(added) > _COMPARE_ID_LIST_CAP
                else (added, False)
            )
            removed_page, removed_truncated = (
                (removed[:_COMPARE_ID_LIST_CAP], True)
                if len(removed) > _COMPARE_ID_LIST_CAP
                else (removed, False)
            )

            try:
                changed_page, pagination = paginate(changed, limit=limit, cursor=cursor)
            except (ValueError, TypeError) as e:
                return json.dumps({"success": False, "error": str(e)}, indent=2)

            payload = {
                **summary,
                "added": added_page,
                "removed": removed_page,
                "changed": changed_page,
            }
            if added_truncated or removed_truncated:
                payload["truncated"] = True
                payload["hint"] = (
                    "added/removed id lists were cut; use return_as='artifact_json' "
                    "for the full diff."
                )
            if pagination is not None:
                payload = attach_pagination(payload, pagination)
            return json.dumps(payload, indent=2, default=str)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to compare variants: {e}")
            return json.dumps(
                {"success": False, "network_id": network_id, "error": str(e)}, indent=2
            )
        finally:
            try:
                network.set_working_variant(original_variant_id)
            except (pp.PyPowsyblError, ValueError, KeyError) as e:
                logger.warning(
                    f"Could not restore working variant '{original_variant_id}': {e}"
                )

    async def get_top_active_power_transit_lines(
        self,
        network_id: str | None = None,
        k: int = 10,
        flow_side: str = "from",
        ctx: Context | None = None,
    ) -> str:
        """
        Returns the top K lines with the highest active power transit.

        Calculates the ranking based on the active power measured at the chosen side:
        - flow_side = "from" → p1 column (MW)
        - flow_side = "to"   → p2 column (MW)

        The sorting is performed on the absolute value |pX| to identify the highest
        transits, while returning the signed value for the chosen side.

        Args:
            network_id: Network identifier (default: current network).
            k: Number of elements to return (0 to 50).
            flow_side: Direction used for measurement ("from" => p1, "to" => p2).
            ctx: MCPServer context.

        Returns:
            str: JSON string containing a table with the following columns:
                 - id (line identifier)
                 - name (if available)
                 - from_bus_id, to_bus_id
                 - active_power_mw (signed value at the selected side)
                 - unit = "MW"
                 - flow_side (explicit description, e.g., "from (p1)")
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            logger.warning(str(e))
            return str(e)

        try:
            # Normalize and cap K
            if k is None:
                k = 10
            try:
                k = int(k)
            except (ValueError, TypeError):
                k = 10
            k = max(k, 0)
            if k > 50:
                logger.debug(f"Parameter k={k} above 50, capping to 50")
                k = 50

            # Map direction -> column
            side = (flow_side or "from").strip().lower()
            col_map = {"from": "p1", "to": "p2"}
            if side not in col_map:
                logger.debug(
                    f"Unsupported flow_side='{flow_side}', defaulting to 'from'"
                )
                side = "from"
            p_col = col_map[side]

            # Always solve a fresh AC load flow with the session's parameters so the
            # ranking reflects the current variant and engine, then read the lines.
            loadflow_meta, lf_error = self._solve_ac_loadflow(
                proxy, network_id, network
            )
            if lf_error:
                return json.dumps(lf_error, indent=2)
            lines = network.get_lines()

            if p_col not in lines.columns:
                msg = (
                    f"Active power column '{p_col}' not available on lines; "
                    "ensure a loadflow has been run."
                )
                logger.warning(msg)
                return msg

            # The column can exist and still hold nothing usable, for instance
            # when the loadflow above raised. Ranking on NaN would emit a bare
            # NaN literal, which is not valid JSON for a strict client.
            if not lines.empty and lines[p_col].isna().all():
                logger.warning(f"No usable '{p_col}' values for network '{network_id}'")
                return json.dumps(
                    {
                        "success": False,
                        "network_id": network_id,
                        "error": (
                            f"Active power column '{p_col}' contains no usable "
                            "values; ensure a converged loadflow has been run."
                        ),
                    },
                    indent=2,
                )

            # Calculate absolute value score for sorting, keep signed value
            lines = lines.copy()
            # Ensure name and bus columns are present
            name_col = "name" if "name" in lines.columns else None
            if name_col is None:
                # Harmonize for easy concat later
                lines["name"] = None
                name_col = "name"
            for c in ("bus1_id", "bus2_id"):
                if c not in lines.columns:
                    lines[c] = None

            lines["score_abs_mw"] = lines[p_col].abs()
            lines_sorted = lines.sort_values(by="score_abs_mw", ascending=False)
            if k == 0:
                top = lines_sorted.iloc[0:0]
            else:
                top = lines_sorted.head(k)

            flow_side_desc = f"{side} ({p_col})"
            result = {
                "loadflow": {
                    key: loadflow_meta[key]
                    for key in ("converged", "dc", "provider", "variant", "parameters")
                },
                "network_id": network_id,
                "k": int(k),
                "flow_side": flow_side_desc,
                "unit": "MW",
                "elements": [],
            }
            for lid, row in top.iterrows():
                result["elements"].append(
                    {
                        "id": lid,
                        "name": row.get(name_col, None),
                        "from_bus_id": row.get("bus1_id", None),
                        "to_bus_id": row.get("bus2_id", None),
                        "active_power_mw": float(row.get(p_col, 0.0))
                        if row.get(p_col) is not None
                        else 0.0,
                    }
                )

            return json.dumps(result, indent=2, default=str)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.error(f"Failed to compute top active power transit lines: {e}")
            return f"Failed to compute top active power transit lines: {e!s}"
