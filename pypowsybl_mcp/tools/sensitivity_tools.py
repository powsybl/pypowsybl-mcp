#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
import json
from typing import Any

import pypowsybl as pp
from cachetools import TTLCache
from loguru import logger
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from pypowsybl_mcp.tools import NetworkNotFoundError, PyPowsyblTool
from pypowsybl_mcp.utils.pagination import attach_pagination, paginate


def register_sensitivity_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    tools = SensitivityTools(pypowsybl_proxies)
    # Private helpers (underscore-prefixed) are skipped automatically.
    tools.register_tools_with_mcp(mcp)


class SensitivityTools(PyPowsyblTool):
    def _handle_sensitivity_result(
        self,
        result,
        matrix_id: str = "m",
        limit: int | None = None,
        cursor: str | int | None = None,
    ) -> str:
        """Format sensitivity matrices (markdown or paginated JSON)."""
        try:
            sensitivity_matrix = result.get_sensitivity_matrix(matrix_id)
            reference_matrix = result.get_reference_matrix(matrix_id)

            if limit is None:
                output = []
                output.append("### Sensitivity Analysis Results")
                output.append(f"Matrix ID: {matrix_id}")
                output.append("\n#### Reference Matrix (Initial Values)")
                output.append(reference_matrix.to_markdown())
                output.append("\n#### Sensitivity Matrix")
                output.append(sensitivity_matrix.to_markdown())
                return "\n".join(output)

            ref_page, pagination = paginate(
                reference_matrix, limit=limit, cursor=cursor
            )
            sens_page, _ = paginate(sensitivity_matrix, limit=limit, cursor=cursor)
            payload = attach_pagination(
                {
                    "matrix_id": matrix_id,
                    "reference_matrix": json.loads(ref_page.to_json(orient="split")),
                    "sensitivity_matrix": json.loads(sens_page.to_json(orient="split")),
                },
                pagination,
            )
            return json.dumps(payload, indent=2)
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)
        except (pp.PyPowsyblError, KeyError, OSError, RuntimeError) as e:
            logger.error(f"Error formatting sensitivity results: {e}")
            return f"Error formatting sensitivity results: {e!s}"

    async def run_dc_sensitivity_analysis(
        self,
        branches_ids: list[str],
        variables_ids: list[str],
        network_id: str | None = None,
        matrix_id: str = "m",
        distributed_slack: bool = False,
        zones: list[dict[str, Any]] | None = None,
        contingencies: list[str] | None = None,
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Compute DC sensitivities of branch active power flows to injections (MW of
        flow per MW), in the N state. Uses pypowsybl's default load-flow parameters. To choose between the sensitivity tools, find the ids
        and read the matrices, see the pypowsybl-sensitivity skill.

        Args:
            branches_ids (list[str]): Branches whose flow is monitored.
            variables_ids (list[str]): Generator or load ids, or zone ids.
            network_id (str, optional): Default: the current network.
            matrix_id (str): Name of the matrix. Default "m".
            distributed_slack (bool): Distribute the slack. Default False.
            zones (list[dict], optional): Zones to use as variables: {"id",
                "type": "country" | "empty", "country", "key_type":
                "GENERATOR_TARGET_P" | "GENERATOR_MAX_P" | "LOAD_P0",
                "injections": [ids]}.
            contingencies (list[str], optional): Element ids. Simulated, but their
                results are not returned: the matrices are those of the N state.
            limit, cursor: Paginated JSON. Without limit: markdown.

        Returns:
            The reference matrix (base flows, MW) and the sensitivity matrix (one
            row per variable, one column per branch).
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return f"Error: {e}."

        try:
            analysis = pp.sensitivity.create_dc_analysis()

            # Handle zones
            if zones:
                pp_zones = []
                for zone_def in zones:
                    z_type = zone_def.get("type", "empty")
                    z_id = zone_def.get("id")
                    if z_type == "country":
                        country = zone_def.get("country")
                        key_type_str = zone_def.get("key_type", "GENERATOR_TARGET_P")
                        key_type = getattr(pp.sensitivity.ZoneKeyType, key_type_str)
                        z = pp.sensitivity.create_country_zone(
                            network, country, key_type
                        )
                    elif z_type == "empty":
                        z = pp.sensitivity.create_empty_zone(z_id)
                    else:
                        continue

                    # Add extra injections if specified
                    for inj_id in zone_def.get("injections", []):
                        z.add_injection(inj_id)

                    pp_zones.append(z)
                analysis.set_zones(pp_zones)

            # Handle contingencies
            if contingencies:
                for cont_id in contingencies:
                    analysis.add_single_element_contingency(cont_id)

            # Add factor matrix
            # Variables can be special types or specific element IDs
            analysis.add_branch_flow_factor_matrix(
                branches_ids=branches_ids,
                variables_ids=variables_ids,
                matrix_id=matrix_id,
            )

            params = pp.loadflow.Parameters(distributed_slack=distributed_slack)
            result = analysis.run(network, params)

            return self._handle_sensitivity_result(
                result, matrix_id, limit=limit, cursor=cursor
            )

        except (pp.PyPowsyblError, ValueError, KeyError, OSError, RuntimeError) as e:
            logger.error(f"DC Sensitivity Analysis failed: {e}")
            return f"DC Sensitivity Analysis failed: {e!s}"

    async def run_ac_sensitivity_analysis(
        self,
        network_id: str | None = None,
        branch_flow_factors: dict[str, Any] | None = None,
        bus_voltage_factors: dict[str, Any] | None = None,
        matrix_id: str = "m",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Compute AC sensitivities: branch active power flows to injections, and bus
        voltages to the target voltage of regulating equipment. Slower than DC; use
        it for voltage levers. Uses pypowsybl's default load-flow parameters. See
        the pypowsybl-sensitivity skill.

        Args:
            network_id (str, optional): Default: the current network.
            branch_flow_factors (dict, optional): {"branches_ids": [...],
                "variables_ids": [...]}.
            bus_voltage_factors (dict, optional): {"bus_ids": [...],
                "target_voltage_ids": [...]}.
            matrix_id (str): Name of the matrix. Default "m".
            limit, cursor: Paginated JSON. Without limit: markdown.
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return f"Error: {e}."

        try:
            analysis = pp.sensitivity.create_ac_analysis()

            if branch_flow_factors:
                analysis.add_branch_flow_factor_matrix(
                    branches_ids=branch_flow_factors["branches_ids"],
                    variables_ids=branch_flow_factors["variables_ids"],
                    matrix_id=matrix_id,
                )

            if bus_voltage_factors:
                analysis.add_bus_voltage_factor_matrix(
                    bus_ids=bus_voltage_factors["bus_ids"],
                    target_voltage_ids=bus_voltage_factors["target_voltage_ids"],
                    matrix_id=matrix_id,
                )

            result = analysis.run(network)
            return self._handle_sensitivity_result(
                result, matrix_id, limit=limit, cursor=cursor
            )

        except (pp.PyPowsyblError, ValueError, KeyError, OSError, RuntimeError) as e:
            logger.error(f"AC Sensitivity Analysis failed: {e}")
            return f"AC Sensitivity Analysis failed: {e!s}"

    async def run_psdf_analysis(
        self,
        branches_ids: list[str],
        phase_shifter_ids: list[str],
        network_id: str | None = None,
        matrix_id: str = "psdf",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Compute PSDF: sensitivities of branch active power flows to phase-shifter
        angles (MW per degree), to find which phase shifter relieves a branch. See
        the pypowsybl-sensitivity skill.

        Args:
            branches_ids (list[str]): Branches whose flow is monitored.
            phase_shifter_ids (list[str]): Ids of the transformers carrying a phase
                tap changer; get_network_element_data(element_type=
                "phase_tap_changer", get_only_ids=True) lists exactly those.
            network_id (str, optional): Default: the current network.
            matrix_id (str): Name of the matrix. Default "psdf".
            limit, cursor: Paginated JSON. Without limit: markdown.
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return f"Error: {e}."

        try:
            analysis = pp.sensitivity.create_dc_analysis()
            analysis.add_branch_flow_factor_matrix(
                branches_ids=branches_ids,
                variables_ids=phase_shifter_ids,
                matrix_id=matrix_id,
            )
            result = analysis.run(network)
            return self._handle_sensitivity_result(
                result, matrix_id, limit=limit, cursor=cursor
            )
        except (pp.PyPowsyblError, ValueError, KeyError, OSError, RuntimeError) as e:
            logger.error(f"PSDF Analysis failed: {e}")
            return f"PSDF Analysis failed: {e!s}"

    async def run_dcdf_analysis(
        self,
        branches_ids: list[str],
        hvdc_line_ids: list[str],
        network_id: str | None = None,
        matrix_id: str = "dcdf",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Compute DCDF: sensitivities of branch active power flows to HVDC setpoints
        (MW per MW), to see how HVDC links redistribute AC flows. See the
        pypowsybl-sensitivity skill.

        Args:
            branches_ids (list[str]): Branches whose flow is monitored.
            hvdc_line_ids (list[str]): HVDC lines whose setpoint varies.
            network_id (str, optional): Default: the current network.
            matrix_id (str): Name of the matrix. Default "dcdf".
            limit, cursor: Paginated JSON. Without limit: markdown.
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return f"Error: {e}."

        try:
            analysis = pp.sensitivity.create_dc_analysis()
            analysis.add_branch_flow_factor_matrix(
                branches_ids=branches_ids,
                variables_ids=hvdc_line_ids,
                matrix_id=matrix_id,
            )
            result = analysis.run(network)
            return self._handle_sensitivity_result(
                result, matrix_id, limit=limit, cursor=cursor
            )
        except (pp.PyPowsyblError, ValueError, KeyError, OSError, RuntimeError) as e:
            logger.error(f"DCDF Analysis failed: {e}")
            return f"DCDF Analysis failed: {e!s}"

    async def run_ptdf_analysis(
        self,
        branches_ids: list[str],
        source_zone: str | dict[str, Any],
        target_zone: str | dict[str, Any],
        network_id: str | None = None,
        matrix_id: str = "ptdf",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Compute PTDF: sensitivities of branch active power flows to a transfer from
        a source zone to a target zone (MW per MW), e.g. for cross-border capacity.
        DC, without distributed slack. See the pypowsybl-sensitivity skill.

        Args:
            branches_ids (list[str]): Branches whose flow is monitored.
            source_zone, target_zone (dict | str): {"id", "type": "country",
                "country": ISO code, "key_type": "GENERATOR_TARGET_P" (default) |
                "GENERATOR_MAX_P" | "LOAD_P0"}. A bare string makes an empty zone,
                with no injection.
            network_id (str, optional): Default: the current network.
            matrix_id (str): Name of the matrix. Default "ptdf".
            limit, cursor: Paginated JSON. Without limit: markdown.
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return f"Error: {e}."

        def resolve_zone(zone_def, network):
            if isinstance(zone_def, str):
                return pp.sensitivity.create_empty_zone(zone_def), zone_def
            z_type = zone_def.get("type", "empty")
            z_id = zone_def.get("id")
            if z_type == "country":
                country = zone_def.get("country")
                key_type_str = zone_def.get("key_type", "GENERATOR_TARGET_P")
                key_type = getattr(pp.sensitivity.ZoneKeyType, key_type_str)
                return pp.sensitivity.create_country_zone(
                    network, country, key_type
                ), z_id
            return pp.sensitivity.create_empty_zone(z_id), z_id

        try:
            analysis = pp.sensitivity.create_dc_analysis()
            s_z, s_id = resolve_zone(source_zone, network)
            t_z, t_id = resolve_zone(target_zone, network)

            analysis.set_zones([s_z, t_z])
            # PTDF is (Source -> Target)
            analysis.add_branch_flow_factor_matrix(
                branches_ids=branches_ids,
                variables_ids=[(s_id, t_id)],
                matrix_id=matrix_id,
            )

            params = pp.loadflow.Parameters(distributed_slack=False)
            result = analysis.run(network, params)
            return self._handle_sensitivity_result(
                result, matrix_id, limit=limit, cursor=cursor
            )
        except (pp.PyPowsyblError, ValueError, KeyError, OSError, RuntimeError) as e:
            logger.error(f"PTDF Analysis failed: {e}")
            return f"PTDF Analysis failed: {e!s}"

    async def run_custom_sensitivity_analysis(
        self,
        functions_ids: list[str],
        variables_ids: list[str],
        sensitivity_function_type: str,
        sensitivity_variable_type: str = "AUTO_DETECT",
        network_id: str | None = None,
        matrix_id: str = "custom",
        ac: bool = False,
        contingencies: list[str] | None = None,
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Compute sensitivities for any pair of pypowsybl function and variable types,
        e.g. a branch's reactive flow to a generator's target voltage. Fetch the
        accepted values with get_online_resource(class_object="sensitivity") rather
        than guessing. See the pypowsybl-sensitivity skill.

        Args:
            functions_ids (list[str]): Elements whose output is measured.
            variables_ids (list[str]): Elements whose input varies.
            sensitivity_function_type (str): A SensitivityFunctionType, e.g.
                "BRANCH_ACTIVE_POWER_2", "BUS_VOLTAGE_MAGNITUDE",
                "BRANCH_REACTIVE_POWER_1".
            sensitivity_variable_type (str): A SensitivityVariableType, e.g.
                "INJECTION_ACTIVE_POWER", "INJECTION_REACTIVE_POWER". Default
                "AUTO_DETECT".
            network_id (str, optional): Default: the current network.
            matrix_id (str): Name of the matrix. Default "custom".
            ac (bool): AC if True, DC if False (default).
            contingencies (list[str], optional): Element ids. Simulated, but their
                results are not returned: the matrices are those of the N state.
            limit, cursor: Paginated JSON. Without limit: markdown.
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return f"Error: {e}."

        try:
            if ac:
                analysis = pp.sensitivity.create_ac_analysis()
            else:
                analysis = pp.sensitivity.create_dc_analysis()

            f_type = getattr(
                pp.sensitivity.SensitivityFunctionType, sensitivity_function_type
            )
            v_type = getattr(
                pp.sensitivity.SensitivityVariableType, sensitivity_variable_type
            )

            if contingencies:
                for cont_id in contingencies:
                    analysis.add_single_element_contingency(cont_id)
                contingency_context_type = pp.sensitivity.ContingencyContextType.ALL
            else:
                contingency_context_type = pp.sensitivity.ContingencyContextType.NONE

            analysis.add_factor_matrix(
                functions_ids=functions_ids,
                variables_ids=variables_ids,
                contingencies_ids=[],
                contingency_context_type=contingency_context_type,
                matrix_id=matrix_id,
                sensitivity_function_type=f_type,
                sensitivity_variable_type=v_type,
            )

            result = analysis.run(network)
            return self._handle_sensitivity_result(
                result, matrix_id, limit=limit, cursor=cursor
            )
        except (pp.PyPowsyblError, ValueError, KeyError, OSError, RuntimeError) as e:
            logger.error(f"Custom Sensitivity Analysis failed: {e}")
            return f"Custom Sensitivity Analysis failed: {e!s}"
