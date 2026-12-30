#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
import json
from datetime import UTC, datetime
from typing import Any

import pandas as pd
import pypowsybl as pp
from cachetools import TTLCache
from loguru import logger
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from pypowsybl_mcp.tools import NetworkNotFoundError, PyPowsyblTool
from pypowsybl_mcp.utils.artifact_utils import (
    artifact_response,
    normalize_return_options,
)
from pypowsybl_mcp.utils.element_data_filter import (
    AssetScopeFilter,
    converter_station_nominal_voltages,
    converter_station_voltage_levels,
    element_nominal_voltage,
)
from pypowsybl_mcp.utils.element_types import (
    ELEMENT_TYPE_TO_GETTER,
    element_type_hint,
)
from pypowsybl_mcp.utils.pagination import (
    paginate,
)


def register_security_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    tools = SecurityTools(pypowsybl_proxies)
    # Private helpers (underscore-prefixed) are skipped automatically.
    tools.register_tools_with_mcp(mcp)


# Statuses of a contingency whose post-fault state is known: solved, or left
# unchanged by the contingency. Any other one means that it was not assessed.
ASSESSED_STATUSES = frozenset({"CONVERGED", "NO_IMPACT"})

# What auto_contingencies understands, element_type aside.
CONTINGENCY_FILTERS = (
    "min_nominal_voltage",
    "max_nominal_voltage",
    "country",
    "regionCvg",
)


class SecurityTools(PyPowsyblTool):
    @staticmethod
    def _parse_json_if_needed(value: Any, field_name: str):
        """Accept native Python values or JSON strings from MCP clients.

        LLM-driven clients may send tool arguments either as already parsed
        objects or as JSON strings. Keeping this conversion in one place makes
        the public tools tolerant without duplicating JSON parsing logic.
        """
        if not isinstance(value, str):
            return value
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON for {field_name}: {exc}") from exc

    @staticmethod
    def _status_name(result) -> str:
        """Return a plain text status from a pypowsybl result object."""
        status = getattr(result, "status", None)
        if status is None:
            return "UNKNOWN"
        return status.name if hasattr(status, "name") else str(status)

    @staticmethod
    def _limit_type_name(violation) -> str:
        """Return a plain text limit type from a pypowsybl violation object."""
        limit_type = getattr(violation, "limit_type", None)
        if hasattr(limit_type, "name"):
            return limit_type.name
        return str(limit_type) if limit_type is not None else "UNKNOWN"

    @staticmethod
    def _violation_key(violation) -> tuple:
        """What a violation is about: the element, its side (each has its own
        current) and the kind of limit. Tells whether it was already there in N."""
        side = getattr(violation, "side", None)
        return (
            getattr(violation, "subject_id", None),
            getattr(side, "name", side),
            SecurityTools._limit_type_name(violation),
        )

    @staticmethod
    def _limit_violation_data(violation) -> dict:
        """Format one limit violation in the JSON shape returned by this tool."""
        return {
            "subject_id": getattr(violation, "subject_id", None),
            "limit_type": SecurityTools._limit_type_name(violation),
            "limit": round(float(getattr(violation, "limit", 0.0)), 2),
            "value": round(float(getattr(violation, "value", 0.0)), 2),
        }

    @staticmethod
    def _loading_and_excess(
        value: float, limit: float
    ) -> tuple[float | None, float | None]:
        """Turn a current and its limit into a loading and an overload, in percent.

        A line carrying 130 % of its limit is 30 % over. When the limit is 0 or a
        dummy "no limit" value (pypowsybl stores it as a huge number), the ratio
        would be meaningless, so we return None instead of a wrong number.
        """
        try:
            limit_f = float(limit)
            value_f = float(value)
        except (TypeError, ValueError):
            return None, None
        if limit_f == 0.0 or abs(limit_f) > 1e12:
            return None, None
        loading = value_f / limit_f * 100.0
        return round(loading, 2), round(loading - 100.0, 2)

    @staticmethod
    def _converter_station_voltages(network, voltage_by_level: dict) -> dict:
        """Converter station id -> its voltage level's nominal voltage.

        Thin wrapper over the shared resolver; contingency building keeps the
        legacy 0-for-unresolvable semantics via _element_nominal_voltage below.
        """
        return converter_station_nominal_voltages(network, voltage_by_level)

    @staticmethod
    def _element_nominal_voltage(
        element_type: str,
        element_row,
        voltage_by_level: dict,
        voltage_by_converter_station: dict | None = None,
    ) -> float:
        """Classifying voltage for an element (higher side), 0 when unresolvable.

        Delegates to the shared resolver (which returns NaN when unresolvable)
        and coerces NaN -> 0 so the contingency band filter keeps treating an
        unresolvable element as 0 kV, as before.
        """
        value = element_nominal_voltage(
            element_type, element_row, voltage_by_level, voltage_by_converter_station
        )
        return 0.0 if pd.isna(value) else value

    @staticmethod
    def _voltage_levels_of(element_row, level_by_station: dict) -> list:
        """Voltage levels an element is connected to, an HVDC line through its
        converter stations."""
        levels = [
            element_row.get(key)
            for key in ("voltage_level_id", "voltage_level1_id", "voltage_level2_id")
        ]
        levels += [
            level_by_station.get(element_row.get(key))
            for key in ("converter_station1_id", "converter_station2_id")
        ]
        return [level for level in levels if level is not None]

    @staticmethod
    def _build_contingencies_from_filter(
        network,
        element_type: str,
        min_nominal_voltage: float | None = None,
        max_nominal_voltage: float | None = None,
        country: str | list[str] | None = None,
        regionCvg: str | list[str] | None = None,  # the IIDM property name
    ) -> dict:
        """Build N-1 single-element contingencies from topology filters.

        This is shared by create_contingencies_list and run_security_analysis
        so both tools apply the same element-type and voltage-filter rules.
        An element is kept when its nominal voltage lies within the requested
        band: min_nominal_voltage <= nominal_v <= max_nominal_voltage, each
        bound applied only when provided (both inclusive), and when one of its
        sides is in the requested countries and regions, as in the violation
        checks (AssetScopeFilter).
        """
        # Only these element types make sense as N-1 contingencies. The getter
        # names come from the canonical map so they cannot drift from the rest
        # of the code base.
        supported_types = {
            key: ELEMENT_TYPE_TO_GETTER[key]
            for key in (
                "line",
                "generator",
                "two_windings_transformer",
                "hvdc_line",
            )
        }

        if element_type not in supported_types:
            raise ValueError(
                f"Unsupported element type '{element_type}'. "
                f"{element_type_hint(element_type, supported_types)}"
            )

        method_name = supported_types[element_type]
        elements_df = getattr(network, method_name)()
        total_elements = len(elements_df)

        voltage_levels_df = network.get_voltage_levels()
        vl_nominal_v = {}
        if "nominal_v" in voltage_levels_df.columns:
            for vl_id, row in voltage_levels_df.iterrows():
                vl_nominal_v[vl_id] = row["nominal_v"]

        voltage_by_converter_station = (
            SecurityTools._converter_station_voltages(network, vl_nominal_v)
            if element_type == "hvdc_line"
            else {}
        )

        geo_scope = AssetScopeFilter(network, country=country, regionCvg=regionCvg)
        level_by_station = (
            converter_station_voltage_levels(network)
            if geo_scope.active and element_type == "hvdc_line"
            else {}
        )

        filtered_element_ids = []
        for element_id, row in elements_df.iterrows():
            nominal_v = SecurityTools._element_nominal_voltage(
                element_type=element_type,
                element_row=row,
                voltage_by_level=vl_nominal_v,
                voltage_by_converter_station=voltage_by_converter_station,
            )

            if min_nominal_voltage is not None and nominal_v < min_nominal_voltage:
                continue
            if max_nominal_voltage is not None and nominal_v > max_nominal_voltage:
                continue
            if geo_scope.active and not geo_scope.passes(
                SecurityTools._voltage_levels_of(row, level_by_station)
            ):
                continue
            filtered_element_ids.append(element_id)

        contingencies = [
            {"element_id": eid, "contingency_id": f"{eid}_contingency"}
            for eid in filtered_element_ids
        ]
        filters_applied = {
            "min_nominal_voltage": min_nominal_voltage,
            "max_nominal_voltage": max_nominal_voltage,
        }
        if geo_scope.active:
            filters_applied = {
                **geo_scope.describe(),
                **filters_applied,
            }
        return {
            "element_type": element_type,
            "filters_applied": filters_applied,
            "total_elements": total_elements,
            "filtered_count": len(contingencies),
            "contingencies": contingencies,
        }

    def _resolve_contingencies(
        self,
        network,
        contingencies: list[dict] | str | None = None,
        auto_contingencies: dict | str | None = None,
    ) -> tuple[list[dict], dict | None]:
        """Choose the contingency source and return the list to run, with the filter
        it was built from (None for an explicit list).

        The caller can either provide an explicit list or ask the tool to build
        one from filters. Mixing both would be ambiguous, so it is rejected, and so
        is an unknown filter: ignored, the analysis would cover more than asked.
        """
        contingencies = self._parse_json_if_needed(contingencies, "contingencies")
        auto_contingencies = self._parse_json_if_needed(
            auto_contingencies, "auto_contingencies"
        )

        if contingencies is not None and auto_contingencies is not None:
            raise ValueError(
                "Parameters 'contingencies' and 'auto_contingencies' are mutually exclusive"
            )
        if contingencies is None and auto_contingencies is None:
            raise ValueError(
                "Provide either 'contingencies' or 'auto_contingencies' before running the security analysis"
            )

        if contingencies is not None:
            if not isinstance(contingencies, list):
                raise ValueError("Parameter 'contingencies' must be a list")
            return contingencies, None

        if not isinstance(auto_contingencies, dict):
            # ValueError kept for consistency with the other input-validation
            # errors raised in this method (tested contract).
            raise ValueError(  # noqa: TRY004
                "Parameter 'auto_contingencies' must be an object"
            )

        unknown = set(auto_contingencies) - {"element_type", *CONTINGENCY_FILTERS}
        if unknown:
            raise ValueError(
                f"Unknown filter in 'auto_contingencies': {', '.join(sorted(unknown))}. "
                f"Use element_type, {', '.join(CONTINGENCY_FILTERS)}"
            )

        filter_result = self._build_contingencies_from_filter(
            network=network,
            element_type=auto_contingencies.get("element_type", "line"),
            **{key: auto_contingencies.get(key) for key in CONTINGENCY_FILTERS},
        )
        return filter_result["contingencies"], {
            "element_type": filter_result["element_type"],
            **filter_result["filters_applied"],
        }

    @staticmethod
    def _violation_passes(
        limit_type: str,
        loading_percent: float | None,
        limit_type_filter: set[str] | None,
        threshold_percent: float | None,
    ) -> bool:
        """Whether a violation survives the active filters.

        Shared by the pre- and post-contingency loops so the whole response obeys
        one lens. ``limit_type_filter`` keeps only the requested kinds (e.g.
        {"CURRENT"}). ``threshold_percent`` is a thermal-overload filter: it
        narrows CURRENT rows only — voltage violations have no "% over" in this
        sense and always pass it — and a CURRENT row whose loading is not
        computable (infinite limit) is dropped once a threshold is in force.
        """
        if limit_type_filter is not None and limit_type not in limit_type_filter:
            return False
        if threshold_percent is not None and limit_type == "CURRENT":
            return loading_percent is not None and loading_percent > threshold_percent
        return True

    @staticmethod
    def _compute_ranked_contingencies(
        post_contingency_results,
        limit_type_filter: set[str] | None = None,
        threshold_percent: float | None = None,
        n_state_values: dict[tuple, float] | None = None,
    ) -> tuple[list[dict], int]:
        """Sort the contingencies, worst first, and add a loading to each violation.

        The contingency that creates the most problems comes first, then the one
        with the most problems. A violation already there in the N state
        (n_state_values, see _n_state_values) is not created by the contingency, yet
        the engine reports it again when it gets worse (a current: by more than 10 %,
        its default threshold). Every violation gets its loading and its overload in
        percent, so nobody has to compute them again. Violations that do not pass the active filters (limit_type_filter,
        threshold_percent — see _violation_passes) are dropped here, so every
        downstream view (ranked_violations, the detail list, the top-contingency
        counts and total_violations) stays consistent with the filter.
        """
        ranked_contingencies = []
        total_violations = 0
        n_state_values = n_state_values or {}

        for contingency_id, contingency_result in post_contingency_results.items():
            contingency_violations = []
            limit_violations = getattr(contingency_result, "limit_violations", [])
            status_name = SecurityTools._status_name(contingency_result)

            for violation in limit_violations:
                limit_type = SecurityTools._limit_type_name(violation)
                violation_data = SecurityTools._limit_violation_data(violation)
                loading_percent, excess_percent = SecurityTools._loading_and_excess(
                    violation_data["value"], violation_data["limit"]
                )
                violation_data["loading_percent"] = loading_percent
                violation_data["excess_percent"] = excess_percent
                n_value = n_state_values.get(SecurityTools._violation_key(violation))
                violation_data["new"] = n_value is None
                violation_data["n_value"] = n_value
                if not SecurityTools._violation_passes(
                    limit_type, loading_percent, limit_type_filter, threshold_percent
                ):
                    continue
                contingency_violations.append(violation_data)

            total_violations += len(contingency_violations)

            ranked_contingencies.append(
                {
                    "contingency_id": contingency_id,
                    "status": status_name,
                    "violations": contingency_violations,
                    "violation_count": len(contingency_violations),
                    "new_violation_count": sum(
                        violation["new"] for violation in contingency_violations
                    ),
                }
            )

        ranked_contingencies.sort(
            key=lambda item: (item["new_violation_count"], item["violation_count"]),
            reverse=True,
        )
        return ranked_contingencies, total_violations

    @staticmethod
    def _n_state_values(violations) -> dict[tuple, float]:
        """Value of each violation of the N state, by _violation_key: the worst one
        when several share it (the buses of a voltage level)."""
        values: dict[tuple, float] = {}
        for violation in violations:
            key = SecurityTools._violation_key(violation)
            data = SecurityTools._limit_violation_data(violation)
            worst = min if data["limit_type"] == "LOW_VOLTAGE" else max
            values[key] = worst(values.get(key, data["value"]), data["value"])
        return values

    @staticmethod
    def _not_analyzed(contingencies: list[dict], results) -> list[str]:
        """Contingencies the engine gave no result for, or that it was not given."""
        names = (
            contingency.get("contingency_id") or contingency.get("element_id")
            for contingency in contingencies
        )
        return [str(name) for name in names if name not in results]

    @staticmethod
    def _severity(violation: dict) -> float:
        """How bad a violation is: 100 at its limit, more the further past it.

        A low voltage gets worse as its loading (value / limit) goes down, so it is
        mirrored around 100. Without a real loading (infinite limit): the lowest.
        """
        loading = violation["loading_percent"]
        if loading is None:
            return float("-inf")
        if violation.get("limit_type") == "LOW_VOLTAGE":
            return 200.0 - loading
        return loading

    @staticmethod
    def _flatten_ranked_violations(
        ranked_contingencies: list[dict],
        top_violations: int | None,
    ) -> list[dict]:
        """Gather every violation into one flat list, worst first (see _severity).

        Each row remembers the contingency it comes from, so the list reads like
        a simple table. Rows without a real loading (infinite limit) go to the
        end. We keep at most top_violations rows, or all of them when it is None
        - which is what an artifact wants, since nothing is truncated there. The
        rows are already narrowed by the active filters (limit_type_filter,
        threshold_percent) in _compute_ranked_contingencies, so this is a pure
        flatten-and-sort.
        """
        flat = []
        for item in ranked_contingencies:
            for violation in item["violations"]:
                flat.append(
                    {
                        "contingency_id": item["contingency_id"],
                        "status": item["status"],
                        **violation,
                    }
                )

        flat.sort(key=SecurityTools._severity, reverse=True)
        return flat if top_violations is None else flat[:top_violations]

    async def run_security_analysis(
        self,
        network_id: str | None = None,
        contingencies: list[dict] | str | None = None,
        auto_contingencies: dict | str | None = None,
        mode: str = "summary",
        top_k: int = 10,
        detail_limit: int = 25,
        limit_type: str | None = None,
        top_violations: int = 20,
        threshold_percent: float | None = None,
        return_as: str = "inline",
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        Run an AC N-1 security analysis: the N state, then each single-element
        contingency, and report the limit violations. Uses pypowsybl's default
        provider and parameters, not the session's. For the procedure, see the
        pypowsybl-security-analysis skill.

        Args:
            network_id (str, optional): Default: the current network.
            contingencies (list[dict] | str, optional): Named contingencies
                [{"element_id", "contingency_id"}], or that list as JSON.
            auto_contingencies (dict | str, optional): Instead, a filter:
                {"element_type": "line" | "generator" | "two_windings_transformer"
                | "hvdc_line", "min_nominal_voltage", "max_nominal_voltage",
                "country", "regionCvg"}, as in create_contingencies_list.
            mode (str): "summary" (default) or "detail" (adds
                contingencies_with_violations, at most detail_limit, default 25).
            top_k (int): Size of top_violating_contingencies,
                not_converged_contingencies and not_analyzed_contingencies.
                Default 10.
            limit_type (str, optional): Kinds to keep, comma-separated:
                "CURRENT", "HIGH_VOLTAGE", "LOW_VOLTAGE". Default: all.
            top_violations (int): Rows of ranked_violations. Default 20.
            threshold_percent (float, optional): Keep current violations loaded
                above it. All are already above 100 %, so use 100 or more.
            return_as (str): "inline" (default), or "artifact_csv" /
                "artifact_json": every violation in a file, with a link.
            limit, cursor: Pagination of contingencies_with_violations.

        Returns:
            str: JSON with pre_contingency (N status, violations),
            post_contingency (total_contingencies, contingencies_with_violations,
            total_violations, the same two counts for new violations, not_converged,
            not_analyzed), not_converged_contingencies (violations unknown, not
            secure), not_analyzed_contingencies (ids, reason), ranked_violations
            (furthest past their limit first; "new": false if already past it in N,
            at n_value), and top_violating_contingencies (most new violations first)
            or contingencies_with_violations.
        """
        try:
            proxy, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        logger.debug(f"Running security analysis for network '{network_id}'")

        if mode not in {"summary", "detail"}:
            return json.dumps(
                {
                    "success": False,
                    "error": "Parameter 'mode' must be 'summary' or 'detail'",
                },
                indent=2,
            )

        if top_k is None or top_k < 1:
            return json.dumps(
                {"success": False, "error": "Parameter 'top_k' must be >= 1"}, indent=2
            )
        if detail_limit is None or detail_limit < 1:
            return json.dumps(
                {
                    "success": False,
                    "error": "Parameter 'detail_limit' must be >= 1",
                },
                indent=2,
            )
        if top_violations is None or top_violations < 1:
            return json.dumps(
                {
                    "success": False,
                    "error": "Parameter 'top_violations' must be >= 1",
                },
                indent=2,
            )
        if threshold_percent is not None:
            try:
                threshold_percent = float(threshold_percent)
            except (TypeError, ValueError):
                threshold_percent = -1.0
            if threshold_percent < 0:
                return json.dumps(
                    {
                        "success": False,
                        "error": "Parameter 'threshold_percent' must be a number >= 0",
                    },
                    indent=2,
                )

        try:
            # Folded vocabulary: the format rides in return_as
            # (artifact_json/artifact_csv); pass None for the legacy second arg.
            return_mode, artifact_format = normalize_return_options(return_as, None)
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        limit_type_filter = None
        if limit_type is not None:
            limit_type_filter = {
                part.strip().upper()
                for part in str(limit_type).split(",")
                if part.strip()
            } or None

        try:
            contingencies, contingency_filter = self._resolve_contingencies(
                network=network,
                contingencies=contingencies,
                auto_contingencies=auto_contingencies,
            )

            # Run security analysis with default parameters
            analysis = pp.security.create_analysis()

            # Add contingencies if provided
            if contingencies:
                for contingency in contingencies:
                    element_id = contingency.get("element_id")
                    contingency_id = contingency.get("contingency_id")
                    if element_id and contingency_id:
                        analysis.add_single_element_contingency(
                            element_id, contingency_id
                        )

            results = analysis.run_ac(network)
            # Store results
            proxy.security_results = getattr(proxy, "security_results", {})
            proxy.security_results[network_id] = {
                "timestamp": datetime.now(UTC).isoformat(),
            }

            # Process pre-contingency results
            pre_contingency_result = results.pre_contingency_result
            pre_contingency_violations = []
            # Before the filters: a violation of N that they hide is still not new.
            n_state_values = {}

            if hasattr(pre_contingency_result, "limit_violations"):
                violations = pre_contingency_result.limit_violations
                n_state_values = self._n_state_values(violations)
                for violation in violations:
                    limit_type = self._limit_type_name(violation)
                    violation_data = self._limit_violation_data(violation)
                    loading_percent, excess_percent = self._loading_and_excess(
                        violation_data["value"], violation_data["limit"]
                    )
                    violation_data["loading_percent"] = loading_percent
                    violation_data["excess_percent"] = excess_percent
                    # Same filters as the post-contingency views, so the whole
                    # response obeys one lens (limit_type + threshold).
                    if not self._violation_passes(
                        limit_type,
                        loading_percent,
                        limit_type_filter,
                        threshold_percent,
                    ):
                        continue
                    pre_contingency_violations.append(violation_data)

            pre_contingency_data = {
                "status": pre_contingency_result.status.name,
                "violations": pre_contingency_violations,
            }

            # Process post-contingency results
            post_contingency_results = results.post_contingency_results

            # Count each type of violation before filtering, so we can tell
            # overloads apart from voltage problems.
            violation_types_breakdown: dict[str, int] = {}
            for contingency_result in post_contingency_results.values():
                for violation in getattr(contingency_result, "limit_violations", []):
                    lt = self._limit_type_name(violation)
                    violation_types_breakdown[lt] = (
                        violation_types_breakdown.get(lt, 0) + 1
                    )
            all_violations_count = sum(violation_types_breakdown.values())

            ranked_contingencies, total_violations = self._compute_ranked_contingencies(
                post_contingency_results,
                limit_type_filter,
                threshold_percent,
                n_state_values,
            )
            contingencies_with_violations_list = [
                item for item in ranked_contingencies if item["violation_count"] > 0
            ]

            post_contingency_data = {
                "total_contingencies": len(post_contingency_results),
                "contingencies_with_violations": len(
                    contingencies_with_violations_list
                ),
                "total_violations": total_violations,
                "contingencies_with_new_violations": sum(
                    item["new_violation_count"] > 0 for item in ranked_contingencies
                ),
                "new_violations": sum(
                    item["new_violation_count"] for item in ranked_contingencies
                ),
                "all_violations_count": all_violations_count,
                "violation_types_breakdown": violation_types_breakdown,
            }
            # A contingency without a solution has no violation to report, so the
            # views below never show it: name it apart, whatever the filters, or
            # it would read as a secure one.
            not_converged = [
                {"contingency_id": item["contingency_id"], "status": item["status"]}
                for item in ranked_contingencies
                if item["status"] not in ASSESSED_STATUSES
            ]
            post_contingency_data["not_converged"] = len(not_converged)
            # Left out by the engine without a word: say it, or total_contingencies
            # reads as the whole set that was asked for.
            not_analyzed = self._not_analyzed(contingencies, post_contingency_results)
            post_contingency_data["not_analyzed"] = len(not_analyzed)
            if threshold_percent is not None:
                # Spell out the above-threshold count: total_violations is already
                # filtered to it, but all_violations_count sits right beside it, so
                # name it explicitly to remove any ambiguity.
                post_contingency_data["violations_above_threshold"] = total_violations

            result = {
                "success": True,
                "network_id": network_id,
                "mode": mode,
                "contingency_source": "manual"
                if contingency_filter is None
                else "auto",
                **(
                    {}
                    if contingency_filter is None
                    else {"contingency_filter": contingency_filter}
                ),
                "limit_type_filter": sorted(limit_type_filter)
                if limit_type_filter
                else None,
                "pre_contingency": pre_contingency_data,
                "post_contingency": post_contingency_data,
                "top_k": top_k,
                "threshold_percent": threshold_percent,
            }

            if not_analyzed:
                reason = "Out of the analysis, so neither secure nor not: "
                if pre_contingency_data["status"] in ASSESSED_STATUSES:
                    reason += (
                        "the element is not connected to the main grid, or its "
                        "contingency was given without a contingency_id or an "
                        "element_id."
                    )
                else:
                    reason += (
                        "the N state has no load-flow solution "
                        f"({pre_contingency_data['status']})."
                    )
                if len(not_analyzed) > top_k:
                    reason += f" Only {top_k} are listed; raise top_k for the others."
                result["not_analyzed_contingencies"] = {
                    "ids": not_analyzed[:top_k],
                    "reason": reason,
                }

            if not_converged:
                result["not_converged_contingencies"] = not_converged[:top_k]
                result["warning"] = (
                    f"{len(not_converged)} of {len(post_contingency_results)} "
                    "contingencies have no load-flow solution, so their violations "
                    "are unknown, not zero. Do not report them as secure: this can "
                    "be a voltage collapse."
                )
                if len(not_converged) > top_k:
                    result["warning"] += (
                        f" Only {top_k} are listed; raise top_k for the others."
                    )

            if return_mode == "artifact":
                # The whole table goes to the file: every violation of every
                # contingency, one row each, with no cap and no pagination. The
                # ranked list kept for the inline answer would be a subset.
                all_violations = self._flatten_ranked_violations(
                    contingencies_with_violations_list, None
                )
                result["top_violating_contingencies"] = [
                    {
                        "contingency_id": item["contingency_id"],
                        "status": item["status"],
                        "violation_count": item["violation_count"],
                        "new_violation_count": item["new_violation_count"],
                    }
                    for item in contingencies_with_violations_list[:top_k]
                ]
                logger.info(
                    f"Security analysis completed for network '{network_id}' "
                    f"({len(all_violations)} violations, returned as an artifact)"
                )
                return json.dumps(
                    artifact_response(
                        result,
                        all_violations,
                        f"{network_id}_security_analysis",
                        artifact_format,
                    ),
                    indent=2,
                    default=str,
                )

            result["top_violations"] = top_violations
            result["ranked_violations"] = self._flatten_ranked_violations(
                contingencies_with_violations_list, top_violations
            )
            # total_violations is the full flattened count, so this is an exact
            # truncation test — say when the top_violations cap cut the list.
            if total_violations > top_violations:
                result["ranked_violations_truncated"] = True
                result["hint"] = (
                    f"Showing the top {top_violations} of {total_violations} "
                    "violations in ranked_violations; raise top_violations or use "
                    "return_as='artifact_json' for the full list."
                )

            if mode == "summary":
                # Keep only the most relevant contingencies to avoid huge payloads.
                result["top_violating_contingencies"] = [
                    {
                        "contingency_id": item["contingency_id"],
                        "status": item["status"],
                        "violation_count": item["violation_count"],
                        "new_violation_count": item["new_violation_count"],
                    }
                    for item in contingencies_with_violations_list[:top_k]
                ]
            else:
                limited_details = contingencies_with_violations_list[:detail_limit]
                result["detail_limit"] = detail_limit
                result["returned_details"] = len(limited_details)
                result["contingencies_with_violations"] = [
                    {
                        "contingency_id": item["contingency_id"],
                        "status": item["status"],
                        "new_violation_count": item["new_violation_count"],
                        "violations": item["violations"],
                    }
                    for item in limited_details
                ]

            try:
                result = paginate(
                    result,
                    limit=limit,
                    cursor=cursor,
                    field="contingencies_with_violations",
                )
            except (ValueError, TypeError) as e:
                return json.dumps({"success": False, "error": str(e)}, indent=2)

            logger.info(f"Security analysis completed for network '{network_id}'")
            return json.dumps(result, indent=2)

        except Exception as e:  # noqa: BLE001
            logger.exception(f"Failed to run security analysis: {e}")
            return json.dumps(
                {"success": False, "network_id": network_id, "error": str(e)}, indent=2
            )

    async def create_contingencies_list(
        self,
        network_id: str | None = None,
        element_type: str = "line",
        min_nominal_voltage: float | None = None,
        max_nominal_voltage: float | None = None,
        country: str | list[str] | None = None,
        regionCvg: str | list[str] | None = None,
        limit: int | None = None,
        cursor: str | int | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> str:
        """
        List single-element contingencies for run_security_analysis, filtered by
        element type, nominal voltage, country and region.

        Use it to preview or count a contingency set. To analyze it, pass the same
        filter to run_security_analysis(auto_contingencies=...) rather than copying a
        long list.

        Args:
            network_id (str, optional): Default: the current network.
            element_type (str): "line" (default), "generator",
                "two_windings_transformer" or "hvdc_line".
            min_nominal_voltage, max_nominal_voltage (float, optional): Keep the
                elements whose nominal voltage (kV) is within the bounds, both
                inclusive. A line or transformer uses the higher of its two voltage
                levels, an HVDC line the AC side of its converter stations, a
                generator its own voltage level.
            country, regionCvg (str | list[str], optional): Keep the elements with a
                side in these substation countries (ISO codes) or RTE regions
                (absent on other networks). A list or a comma-separated string.
            limit, cursor: Pagination of the contingencies.

        Returns:
            str: JSON with element_type, filters_applied, total_elements,
            filtered_count and contingencies [{element_id, contingency_id}]
            (contingency_id is "<element_id>_contingency"), ready for the
            contingencies argument of run_security_analysis.
        """
        try:
            _, network_id, network = self.resolve_network(ctx, network_id)
        except NetworkNotFoundError as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2)

        logger.debug(f"Creating contingencies list for network '{network_id}'")

        try:
            filter_result = self._build_contingencies_from_filter(
                network=network,
                element_type=element_type,
                min_nominal_voltage=min_nominal_voltage,
                max_nominal_voltage=max_nominal_voltage,
                country=country,
                regionCvg=regionCvg,
            )

            result = {
                "success": True,
                "network_id": network_id,
                "element_type": filter_result["element_type"],
                "filters_applied": filter_result["filters_applied"],
                "total_elements": filter_result["total_elements"],
                "filtered_count": filter_result["filtered_count"],
                "contingencies": filter_result["contingencies"],
            }

            try:
                result = paginate(
                    result, limit=limit, cursor=cursor, field="contingencies"
                )
            except (ValueError, TypeError) as e:
                return json.dumps({"success": False, "error": str(e)}, indent=2)

            logger.info(
                f"Created {filter_result['filtered_count']} contingencies for {element_type} in network '{network_id}'"
            )
            return json.dumps(result, indent=2)

        except ValueError as e:
            return json.dumps(
                {"success": False, "network_id": network_id, "error": str(e)}, indent=2
            )
        except Exception as e:  # noqa: BLE001
            logger.exception(f"Failed to create contingencies list: {e}")
            return json.dumps(
                {"success": False, "network_id": network_id, "error": str(e)}, indent=2
            )
