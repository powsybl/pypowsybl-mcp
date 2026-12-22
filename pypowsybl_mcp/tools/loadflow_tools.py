#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

import json

import pypowsybl as pp
from cachetools import TTLCache
from loguru import logger
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from pypowsybl_mcp.proxy import UnsupportedLoadflowParametersError
from pypowsybl_mcp.tools import NetworkNotFoundError, PyPowsyblTool
from pypowsybl_mcp.utils.user_session_management import get_session_id


def register_loadflow_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    tools = LoadflowTools(pypowsybl_proxies)
    tools.register_tools_with_mcp(mcp)


class LoadflowTools(PyPowsyblTool):
    async def get_loadflow_provider_info(
        self,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Get information about available load flow providers.

        Lists all load flow computation engines (providers) available in the current
        PyPowSyBl installation, along with the currently configured provider for this
        session and the system default provider.

        Each provider may support different algorithms and specific parameters.
        Use this tool to discover which providers are installed before choosing one
        with set_loadflow_provider.

        Args:
            ctx: MCPServer context (injected automatically).

        Returns:
            str: JSON formatted string containing:
                - success (bool): Whether the operation completed successfully
                - available_providers (list[str]): List of installed provider names
                - default_provider (str): The system-wide default provider
                - session_provider (str): The provider currently configured for this session
                    (empty string means using the system default)
                - providers_details (dict): For each provider, its specific parameters with
                    description, type, default value and possible values
                - error (str): Error message (if failed)
        """
        logger.debug("Getting loadflow provider information")
        session_id = get_session_id(ctx)

        try:
            available_providers = pp.loadflow.get_provider_names()
            default_provider = pp.loadflow.get_default_provider()
            session_provider = self.get_proxy(session_id).lf_provider

            # Get detailed parameters for each provider
            providers_details = {}
            for provider_name in available_providers:
                try:
                    params_df = pp.loadflow.get_provider_parameters(provider_name)
                    provider_params = {}
                    for param_name in params_df.columns:
                        provider_params[param_name] = {
                            "description": str(params_df.loc["description", param_name])
                            if "description" in params_df.index
                            else "",
                            "type": str(params_df.loc["type", param_name])
                            if "type" in params_df.index
                            else "",
                            "default": str(params_df.loc["default", param_name])
                            if "default" in params_df.index
                            else "",
                            "possible_values": str(
                                params_df.loc["possible_values", param_name]
                            )
                            if "possible_values" in params_df.index
                            else "",
                        }
                    providers_details[provider_name] = provider_params
                except (pp.PyPowsyblError, ValueError, KeyError) as e:
                    logger.warning(
                        f"Could not get parameters for provider '{provider_name}': {e}"
                    )
                    providers_details[provider_name] = {"error": str(e)}

            result = {
                "success": True,
                "available_providers": available_providers,
                "default_provider": default_provider,
                "session_provider": session_provider,
                "providers_details": providers_details,
            }

            logger.info(
                f"Loadflow provider info retrieved: {len(available_providers)} providers available"
            )
            return json.dumps(result, indent=2)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.exception(f"Failed to get loadflow provider info: {e}")
            return json.dumps({"success": False, "error": str(e)}, indent=2)

    async def set_loadflow_provider(
        self,
        provider: str,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Set the session's load-flow provider, used by the next run_loadflow and
        violation checks (not by the security and sensitivity analyses).

        The new provider checks the session's parameters first: if it rejects them,
        the provider does not change (success false, provider_messages); adjust them
        with update_loadflow_params, then retry. Confirm with
        get_loadflow_provider_info afterwards.

        Args:
            provider (str): A name from get_loadflow_provider_info, case-sensitive
                (e.g. "OpenLoadFlow", "DynaFlow"); "" for the system default.

        Returns:
            str: JSON with success, previous_provider, new_provider and
            provider_warnings (parameters it will ignore or replace); on failure,
            available_providers, provider_messages and error.
        """
        logger.debug(f"Setting loadflow provider to '{provider}'")
        session_id = get_session_id(ctx)

        try:
            # Allow empty string to reset to default
            if provider != "":
                available_providers = pp.loadflow.get_provider_names()
                if provider not in available_providers:
                    return json.dumps(
                        {
                            "success": False,
                            "error": f"Provider '{provider}' not found. Available providers: {available_providers}",
                            "available_providers": available_providers,
                        },
                        indent=2,
                    )

            proxy = self.get_proxy(session_id)
            previous_provider = proxy.lf_provider
            warnings = proxy.set_lf_provider(provider)

            result = {
                "success": True,
                "previous_provider": previous_provider,
                "new_provider": provider,
            }
            if warnings:
                result["provider_warnings"] = warnings

            logger.info(
                f"Loadflow provider changed from '{previous_provider}' to '{provider}'"
            )
            return json.dumps(result, indent=2)

        except UnsupportedLoadflowParametersError as e:
            logger.warning(f"{e}: {e.messages}")
            return json.dumps(
                {
                    "success": False,
                    "error": f"{e}; the session keeps provider '{previous_provider}'",
                    "provider": e.provider,
                    "provider_messages": e.messages,
                },
                indent=2,
            )
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.exception(f"Failed to set loadflow provider: {e}")
            return json.dumps({"success": False, "error": str(e)}, indent=2)

    async def get_loadflow_params(self, ctx: Context = None) -> str:
        """Get PyPowsybl loadflow configuration."""
        logger.debug("Getting PyPowsybl loadflow configuration")
        session_id = get_session_id(ctx)

        try:  # Added try-except block
            return self.get_proxy(session_id).lf_params.to_json()
        except Exception as e:
            logger.error(f"Failed to get config: {e}")
            raise  # Re-raise the exception to be handled by MCP if necessary

    async def restore_default_loadflow_param(
        self,
        ctx: Context = None,
    ) -> str:
        """
        Reset all the session's load-flow parameters, and its provider, to the
        server's configuration. To undo one change, use update_loadflow_params.
        """
        session_id = get_session_id(ctx)

        logger.info("Restoring load flow parameters to default")
        try:
            self.get_proxy(session_id).init_lf_params_from_config()
            return json.dumps(
                {
                    "success": True,
                    "message": "Load flow parameters reinitialized",
                    "current_params": json.loads(
                        self.get_proxy(session_id).lf_params.to_json()
                    ),
                },
                indent=2,
            )
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.exception(f"Failed to restore default load flow parameters: {e}")
            return json.dumps({"success": False, "error": str(e)}, indent=2)

    async def update_loadflow_params(
        self,
        voltage_init_mode: str | None = None,
        transformer_voltage_control_on: bool | None = None,
        use_reactive_limits: bool | None = None,
        phase_shifter_regulation_on: bool | None = None,
        twt_split_shunt_admittance: bool | None = None,
        shunt_compensator_voltage_control_on: bool | None = None,
        read_slack_bus: bool | None = None,
        write_slack_bus: bool | None = None,
        distributed_slack: bool | None = None,
        balance_type: str | None = None,
        dc_use_transformer_ratio: bool | None = None,
        countries_to_balance: list[str] | None = None,
        component_mode: str | None = None,
        connected_component_mode: str | None = None,
        dc_power_factor: float | None = None,
        hvdc_ac_emulation: bool | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Change the session's load-flow parameters, used by the next run_loadflow and
        violation checks. Only the arguments given change.

        The provider checks the new parameters first: if it rejects them, nothing
        changes (success false). Those it will ignore or replace come back in
        provider_warnings.

        Args:
            voltage_init_mode (str): "UNIFORM_VALUES", "PREVIOUS_VALUES" or
                "DC_VALUES".
            transformer_voltage_control_on (bool): Simulate transformer voltage
                control.
            use_reactive_limits (bool): Apply the generators' reactive limits.
            phase_shifter_regulation_on (bool): Simulate phase-shifter regulation.
            twt_split_shunt_admittance (bool): Split transformers' shunt admittance
                on both sides.
            shunt_compensator_voltage_control_on (bool): Simulate shunt voltage
                control.
            read_slack_bus, write_slack_bus (bool): Read the slack bus from the
                network, write the chosen one to it.
            distributed_slack (bool): Distribute the active power slack.
            balance_type (str): How: "PROPORTIONAL_TO_GENERATION_P_MAX",
                "PROPORTIONAL_TO_GENERATION_P",
                "PROPORTIONAL_TO_GENERATION_PARTICIPATION_FACTOR",
                "PROPORTIONAL_TO_GENERATION_REMAINING_MARGIN",
                "PROPORTIONAL_TO_LOAD" or "PROPORTIONAL_TO_CONFORM_LOAD".
            dc_use_transformer_ratio (bool): Use transformer ratios in DC.
            countries_to_balance (list[str]): Countries taking part in the slack
                distribution.
            component_mode (str): "MAIN_SYNCHRONOUS", "MAIN_CONNECTED" or
                "ALL_CONNECTED".
            connected_component_mode (str): Deprecated, use component_mode.
            dc_power_factor (float): Power factor turning current limits into MW in
                DC.
            hvdc_ac_emulation (bool): AC emulation of HVDC links.
        """
        session_id = get_session_id(ctx)
        logger.debug("Updating load flow parameters")

        try:
            params = {
                "voltage_init_mode": voltage_init_mode,
                "transformer_voltage_control_on": transformer_voltage_control_on,
                "use_reactive_limits": use_reactive_limits,
                "phase_shifter_regulation_on": phase_shifter_regulation_on,
                "twt_split_shunt_admittance": twt_split_shunt_admittance,
                "shunt_compensator_voltage_control_on": shunt_compensator_voltage_control_on,
                "read_slack_bus": read_slack_bus,
                "write_slack_bus": write_slack_bus,
                "distributed_slack": distributed_slack,
                "balance_type": balance_type,
                "dc_use_transformer_ratio": dc_use_transformer_ratio,
                "countries_to_balance": countries_to_balance,
                "component_mode": component_mode,
                "connected_component_mode": connected_component_mode,
                "dc_power_factor": dc_power_factor,
                "hvdc_ac_emulation": hvdc_ac_emulation,
            }
            filtered_params = {k: v for k, v in params.items() if v is not None}

            proxy = self.get_proxy(session_id)
            warnings = proxy.update_lf_params(**filtered_params)

            result = {
                "success": True,
                "message": "Load flow parameters updated",
                "current_params": json.loads(proxy.lf_params.to_json()),
            }
            if warnings:
                result["provider_warnings"] = warnings
            return json.dumps(result, indent=2)
        except UnsupportedLoadflowParametersError as e:
            logger.warning(f"{e}: {e.messages}")
            return json.dumps(
                {
                    "success": False,
                    "error": f"{e}; the previous parameters are kept",
                    "provider": e.provider,
                    "provider_messages": e.messages,
                },
                indent=2,
            )
        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.exception(f"Failed to update load flow parameters: {e}")
            return json.dumps({"success": False, "error": str(e)}, indent=2)

    async def run_loadflow(
        self,
        network_id: str | None = None,
        dc: bool = False,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Run a load flow on the working variant, with the session's provider and
        parameters, and keep the results for the other tools.

        The provider checks the parameters first: if it rejects them, nothing runs
        (success false, provider_messages). For the procedure (provider check,
        non-convergence, reading flows and violations), see the pypowsybl-loadflow
        skill.

        Args:
            network_id (str, optional): Default: the current network.
            dc (bool): DC load flow instead of AC. Default False.

        Returns:
            str: JSON with success, converged, dc, components, total_buses,
            sample_bus_voltages (only the first 10 buses: name, v_mag in kV,
            v_angle in degrees) and remaining_buses; failed_components
            [{component_num, status}] when it did not converge; provider_warnings
            for parameters the provider ignored or replaced. For every voltage or
            loading, use check_voltage_violations and check_current_violations.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        logger.debug(
            f"Running {'DC' if dc else 'AC'} load flow for network '{network_id}'"
        )

        try:
            # Get current LF config
            loadflow_params = proxy.lf_params

            # Use the session's active provider
            provider = proxy.lf_provider

            # Let the provider check the parameters for this kind of run
            try:
                warnings = proxy.check_lf_params(dc=dc)
            except UnsupportedLoadflowParametersError as e:
                logger.warning(f"{e}: {e.messages}")
                return json.dumps(
                    {
                        "success": False,
                        "network_id": network_id,
                        "dc": dc,
                        "error": f"{e}; the load flow was not run",
                        "provider": e.provider,
                        "provider_messages": e.messages,
                    },
                    indent=2,
                )

            # Run loadflow
            if dc:
                results = pp.loadflow.run_dc(
                    network, loadflow_params, provider=provider
                )
            else:
                results = pp.loadflow.run_ac(
                    network, loadflow_params, provider=provider
                )

            # Check if all components converged
            all_converged = all(result.status.name == "CONVERGED" for result in results)

            # Store results (same provenance shape the check tools record): the
            # variant solved and a frozen snapshot of the parameters used.
            proxy.record_loadflow(
                network_id,
                converged=all_converged,
                dc=dc,
                provider=provider,
                variant=network.get_working_variant_id(),
                parameters=json.loads(loadflow_params.to_json()),
                components=len(results),
            )

            # Get bus data
            buses = network.get_buses()

            # Prepare sample bus voltages
            sample_buses = []
            for i, (_, bus) in enumerate(buses.head(10).iterrows()):
                sample_buses.append(
                    {
                        "name": bus["name"],
                        "v_mag": round(float(bus["v_mag"]), 3),
                        "v_angle": round(float(bus["v_angle"]), 2),
                    }
                )

            if all_converged:
                result = {
                    "success": True,
                    "network_id": network_id,
                    "converged": True,
                    "dc": dc,
                    "components": len(results),
                    "total_buses": len(buses),
                    "sample_bus_voltages": sample_buses,
                    "remaining_buses": max(0, len(buses) - 10),
                }
                if warnings:
                    result["provider_warnings"] = warnings
                logger.info(f"Load flow completed for network '{network_id}'")
                return json.dumps(result, indent=2)
            else:
                # Show which components failed to converge
                failed_components = [
                    {
                        "component_num": result.connected_component_num,
                        "status": result.status.name,
                    }
                    for result in results
                    if result.status.name != "CONVERGED"
                ]

                result = {
                    "success": False,
                    "network_id": network_id,
                    "converged": False,
                    "dc": dc,
                    "components": len(results),
                    "failed_components": failed_components,
                }
                if warnings:
                    result["provider_warnings"] = warnings
                logger.error(f"Load flow failed for network '{network_id}'")
                return json.dumps(result, indent=2)

        except (pp.PyPowsyblError, ValueError, KeyError) as e:
            logger.exception(f"Failed to run load flow: {e}")
            return json.dumps(
                {"success": False, "network_id": network_id, "error": str(e)}, indent=2
            )
