#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

import json
from unittest.mock import MagicMock, patch

import pandas as pd
import pypowsybl as pp
import pytest
from cachetools import TTLCache

from pypowsybl_mcp.tools.security_tools import SecurityTools, register_security_tools


class MockContext:
    def __init__(self, session_id="test-session"):
        self.session = MagicMock()
        self.session.session_id = session_id


class MockMCP:
    def __init__(self):
        self.tools = {}

    def tool(self, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func

        return decorator


@pytest.fixture
def pypowsybl_proxies():
    return TTLCache(maxsize=10, ttl=3600)


def test_register_security_tools_excludes_private_helpers():
    mcp = MockMCP()
    proxies = TTLCache(maxsize=10, ttl=3600)
    register_security_tools(mcp, proxies)

    assert "run_security_analysis" in mcp.tools
    assert "create_contingencies_list" in mcp.tools

    # Private helpers must never be registered as MCP tools (a leading
    # underscore alone does not exclude a method — see docs/plugins.md).
    for helper in [
        "_parse_json_if_needed",
        "_status_name",
        "_limit_type_name",
        "_limit_violation_data",
        "_loading_and_excess",
        "_converter_station_voltages",
        "_element_nominal_voltage",
        "_build_contingencies_from_filter",
        "_resolve_contingencies",
        "_compute_ranked_contingencies",
        "_flatten_ranked_violations",
    ]:
        assert helper not in mcp.tools


@pytest.fixture
def sa_tools(pypowsybl_proxies):
    return SecurityTools(pypowsybl_proxies)


@pytest.fixture
def mock_ctx():
    return MockContext()


@pytest.mark.asyncio
async def test_run_security_analysis_success(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    # Ensure it's not the default MagicMock class to avoid spec issues if any
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    # We patch the object in the module where it's used
    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        # We need SecurityAnalysis() to return something that has run_ac()
        mock_sa = MagicMock()
        mock_security.SecurityAnalysis.return_value = mock_sa

        # We must also mock create_analysis() if it's used
        mock_security.create_analysis.return_value = mock_sa

        mock_results = MagicMock()
        mock_sa.run_ac.return_value = mock_results

        # Mock pre-contingency result
        # We use a regular dict or a class to avoid MagicMock serializability issues
        class Status:
            def __init__(self, name):
                self.name = name

        class PreResult:
            def __init__(self, status_name):
                self.status = Status(status_name)
                self.limit_violations = []

        mock_results.pre_contingency_result = PreResult("CONVERGED")

        # Mock post-contingency results
        mock_results.post_contingency_results = {}

        result = await sa_tools.run_security_analysis(
            network_id="net1",
            contingencies=[{"element_id": "l1", "contingency_id": "C1"}],
            ctx=mock_ctx,
        )

        try:
            data = json.loads(result)
            if not data["success"]:
                pytest.fail(f"Analysis failed: {data.get('error')}")
        except json.JSONDecodeError:
            pass

        assert '"success": true' in result
        assert data["mode"] == "summary"
        assert "top_violating_contingencies" in data
        mock_sa.add_single_element_contingency.assert_called_with("l1", "C1")
        mock_sa.run_ac.assert_called_once_with(mock_net)


@pytest.mark.asyncio
async def test_create_contingencies_list_success(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()

    # Mock lines for automatic contingency creation
    mock_net.get_lines.return_value = pd.DataFrame(index=["l1", "l2"])
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await sa_tools.create_contingencies_list(
        network_id="net1", element_type="line", ctx=mock_ctx
    )

    assert "l1" in result
    assert "l2" in result


@pytest.mark.asyncio
async def test_create_contingencies_list_pagination(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        index=[f"l{i}" for i in range(5)],
    )
    mock_net.get_voltage_levels.return_value = pd.DataFrame()
    proxy.networks["net1"] = mock_net
    result = await sa_tools.create_contingencies_list(
        network_id="net1",
        element_type="line",
        limit=2,
        cursor="1",
        ctx=mock_ctx,
    )
    data = json.loads(result)
    assert data["filtered_count"] == 5
    assert len(data["contingencies"]) == 2
    assert data["pagination"]["cursor"] == "1"


@pytest.mark.asyncio
async def test_run_security_analysis_auto_contingencies(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {
            "voltage_level1_id": ["VL1", "VL2"],
            "voltage_level2_id": ["VL2", "VL2"],
        },
        index=["l1", "l2"],
    )
    mock_net.get_voltage_levels.return_value = pd.DataFrame(
        {"nominal_v": [225.0, 63.0]}, index=["VL1", "VL2"]
    )
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        mock_sa = MagicMock()
        mock_security.create_analysis.return_value = mock_sa
        mock_results = MagicMock()
        mock_results.pre_contingency_result = MagicMock(
            status=MagicMock(name="CONVERGED"), limit_violations=[]
        )
        mock_results.pre_contingency_result.status.name = "CONVERGED"
        mock_results.post_contingency_results = {}
        mock_sa.run_ac.return_value = mock_results

        result = await sa_tools.run_security_analysis(
            network_id="net1",
            auto_contingencies={"element_type": "line", "min_nominal_voltage": 200.0},
            ctx=mock_ctx,
        )

    data = json.loads(result)
    assert data["success"] is True
    assert data["contingency_source"] == "auto"
    mock_sa.add_single_element_contingency.assert_called_once_with(
        "l1", "l1_contingency"
    )


@pytest.mark.asyncio
async def test_security_analysis_of_a_region(sa_tools, mock_ctx):
    network = pp.network.create_four_substations_node_breaker_network()
    network.add_elements_properties(id=["S1", "S4"], regionCvg=["TOULOUSE", "PARIS"])
    sa_tools.get_proxy("test-session").networks["net1"] = network

    listed = json.loads(
        await sa_tools.create_contingencies_list(
            network_id="net1", element_type="line", regionCvg="PARIS", ctx=mock_ctx
        )
    )
    data = json.loads(
        await sa_tools.run_security_analysis(
            network_id="net1",
            auto_contingencies={"element_type": "line", "regionCvg": "PARIS"},
            ctx=mock_ctx,
        )
    )

    assert [c["element_id"] for c in listed["contingencies"]] == ["LINE_S3S4"]
    assert data["success"] is True
    assert data["post_contingency"]["total_contingencies"] == 1
    assert data["contingency_filter"]["element_type"] == "line"
    assert data["contingency_filter"]["regionCvg"] == ["PARIS"]


@pytest.mark.asyncio
async def test_run_security_analysis_mutual_exclusion(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await sa_tools.run_security_analysis(
        network_id="net1",
        contingencies=[{"element_id": "l1", "contingency_id": "C1"}],
        auto_contingencies={"element_type": "line"},
        ctx=mock_ctx,
    )
    data = json.loads(result)
    assert data["success"] is False
    assert "mutually exclusive" in data["error"]


@pytest.mark.asyncio
async def test_run_security_analysis_detail_mode_is_limited(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        mock_sa = MagicMock()
        mock_security.create_analysis.return_value = mock_sa
        mock_results = MagicMock()
        mock_results.pre_contingency_result = MagicMock(
            status=MagicMock(name="CONVERGED"), limit_violations=[]
        )
        mock_results.pre_contingency_result.status.name = "CONVERGED"

        class Violation:
            subject_id = "line"
            limit = 100.0
            value = 120.0
            limit_type = MagicMock(name="CURRENT")
            limit_type.name = "CURRENT"

        class PostResult:
            def __init__(self):
                self.status = MagicMock(name="CONVERGED")
                self.status.name = "CONVERGED"
                self.limit_violations = [Violation()]

        mock_results.post_contingency_results = {
            "C1": PostResult(),
            "C2": PostResult(),
            "C3": PostResult(),
        }
        mock_sa.run_ac.return_value = mock_results

        result = await sa_tools.run_security_analysis(
            network_id="net1",
            contingencies=[
                {"element_id": "l1", "contingency_id": "C1"},
                {"element_id": "l2", "contingency_id": "C2"},
                {"element_id": "l3", "contingency_id": "C3"},
            ],
            mode="detail",
            detail_limit=2,
            ctx=mock_ctx,
        )

    data = json.loads(result)
    assert data["success"] is True
    assert data["mode"] == "detail"
    assert data["returned_details"] == 2
    assert len(data["contingencies_with_violations"]) == 2


def _make_violation(subject_id, limit, value, limit_type_name):
    violation = MagicMock()
    violation.subject_id = subject_id
    violation.limit = limit
    violation.value = value
    violation.limit_type = MagicMock()
    violation.limit_type.name = limit_type_name
    return violation


class _PostResult:
    def __init__(self, violations, status="CONVERGED"):
        self.status = MagicMock()
        self.status.name = status
        self.limit_violations = violations


@pytest.mark.asyncio
async def test_run_security_analysis_ranked_violations(sa_tools, mock_ctx):
    """ranked_violations is one flat table, most loaded first, percentages already filled in."""
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        mock_sa = MagicMock()
        mock_security.create_analysis.return_value = mock_sa
        mock_results = MagicMock()
        mock_results.pre_contingency_result = MagicMock(limit_violations=[])
        mock_results.pre_contingency_result.status.name = "CONVERGED"
        mock_results.post_contingency_results = {
            "C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")]),
            "C2": _PostResult(
                [
                    _make_violation("busB", 400.0, 420.0, "HIGH_VOLTAGE"),
                    _make_violation("lineC", 100.0, 130.0, "CURRENT"),
                ]
            ),
        }
        mock_sa.run_ac.return_value = mock_results

        result = await sa_tools.run_security_analysis(
            network_id="net1",
            contingencies=[{"element_id": "l1", "contingency_id": "C1"}],
            limit_type="CURRENT",
            top_violations=10,
            ctx=mock_ctx,
        )

    data = json.loads(result)
    assert data["success"] is True
    assert data["limit_type_filter"] == ["CURRENT"]
    # Only current violations are kept, most loaded first.
    ranked = data["ranked_violations"]
    assert [v["subject_id"] for v in ranked] == ["lineA", "lineC"]
    assert ranked[0]["loading_percent"] == pytest.approx(150.0)
    assert ranked[0]["excess_percent"] == pytest.approx(50.0)
    # The breakdown counts every type of violation, before we filter on current.
    assert data["post_contingency"]["violation_types_breakdown"] == {
        "CURRENT": 2,
        "HIGH_VOLTAGE": 1,
    }


async def _run_sa(sa_tools, mock_ctx, post_results, pre_violations=None, **kwargs):
    """Run run_security_analysis against mocked pre/post results, return the JSON."""
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        mock_sa = MagicMock()
        mock_security.create_analysis.return_value = mock_sa
        mock_results = MagicMock()
        mock_results.pre_contingency_result = MagicMock(
            limit_violations=pre_violations or []
        )
        mock_results.pre_contingency_result.status.name = "CONVERGED"
        mock_results.post_contingency_results = post_results
        mock_sa.run_ac.return_value = mock_results

        result = await sa_tools.run_security_analysis(
            network_id="net1",
            contingencies=[{"element_id": "l1", "contingency_id": "C1"}],
            ctx=mock_ctx,
            **kwargs,
        )
    return json.loads(result)


@pytest.mark.asyncio
async def test_run_security_analysis_threshold_filters_every_view(sa_tools, mock_ctx):
    # C1 has a 150% overload, C2 a 130% one. threshold=135 keeps only C1's
    # violation everywhere, not just in ranked_violations.
    post = {
        "C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")]),
        "C2": _PostResult([_make_violation("lineC", 100.0, 130.0, "CURRENT")]),
    }
    data = await _run_sa(
        sa_tools, mock_ctx, post, limit_type="CURRENT", threshold_percent=135
    )

    assert [v["subject_id"] for v in data["ranked_violations"]] == ["lineA"]
    # top_violating_contingencies and the counts drop C2 too (0 violations left).
    top = data["top_violating_contingencies"]
    assert [c["contingency_id"] for c in top] == ["C1"]
    assert top[0]["violation_count"] == 1
    assert data["post_contingency"]["total_violations"] == 1
    assert data["post_contingency"]["contingencies_with_violations"] == 1
    # ...but the breakdown stays the full census of the study.
    assert data["post_contingency"]["violation_types_breakdown"] == {"CURRENT": 2}
    assert data["post_contingency"]["all_violations_count"] == 2


@pytest.mark.asyncio
async def test_run_security_analysis_reports_violations_above_threshold(
    sa_tools, mock_ctx
):
    # An explicit above-threshold count sits next to the full census.
    post = {
        "C1": _PostResult(
            [
                _make_violation("lineA", 100.0, 150.0, "CURRENT"),  # 150 > 120, kept
                _make_violation("lineB", 100.0, 110.0, "CURRENT"),  # 110 <= 120, out
            ]
        ),
    }
    data = await _run_sa(
        sa_tools, mock_ctx, post, limit_type="CURRENT", threshold_percent=120
    )

    pc = data["post_contingency"]
    assert pc["violations_above_threshold"] == 1
    assert pc["total_violations"] == 1
    assert pc["all_violations_count"] == 2  # full census unaffected


@pytest.mark.asyncio
async def test_run_security_analysis_no_above_threshold_field_without_threshold(
    sa_tools, mock_ctx
):
    post = {"C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")])}
    data = await _run_sa(sa_tools, mock_ctx, post, limit_type="CURRENT")

    assert "violations_above_threshold" not in data["post_contingency"]


@pytest.mark.asyncio
async def test_run_security_analysis_flags_ranked_truncation(sa_tools, mock_ctx):
    # Three overloads but top_violations=2: the ranked list is cut and says so.
    post = {
        "C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")]),
        "C2": _PostResult([_make_violation("lineB", 100.0, 140.0, "CURRENT")]),
        "C3": _PostResult([_make_violation("lineC", 100.0, 130.0, "CURRENT")]),
    }
    data = await _run_sa(
        sa_tools, mock_ctx, post, limit_type="CURRENT", top_violations=2
    )

    assert len(data["ranked_violations"]) == 2
    assert data["post_contingency"]["total_violations"] == 3
    assert data["ranked_violations_truncated"] is True
    assert "top 2 of 3" in data["hint"]


@pytest.mark.asyncio
async def test_run_security_analysis_no_truncation_flag_under_cap(sa_tools, mock_ctx):
    post = {"C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")])}
    data = await _run_sa(
        sa_tools, mock_ctx, post, limit_type="CURRENT", top_violations=20
    )

    assert "ranked_violations_truncated" not in data
    assert "hint" not in data


@pytest.mark.asyncio
async def test_run_security_analysis_threshold_filters_detail_mode(sa_tools, mock_ctx):
    # Detail mode's contingencies_with_violations is filtered too: C2's only
    # violation is sub-threshold, so the whole contingency leaves the list.
    post = {
        "C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")]),
        "C2": _PostResult([_make_violation("lineC", 100.0, 130.0, "CURRENT")]),
    }
    data = await _run_sa(
        sa_tools,
        mock_ctx,
        post,
        limit_type="CURRENT",
        threshold_percent=135,
        mode="detail",
    )

    ids = [c["contingency_id"] for c in data["contingencies_with_violations"]]
    assert ids == ["C1"]
    assert data["returned_details"] == 1


@pytest.mark.asyncio
async def test_run_security_analysis_threshold_spares_voltage_violations(
    sa_tools, mock_ctx
):
    # With limit_type=None all types flow through, and the threshold is CURRENT
    # only: a LOW_VOLTAGE row (loading < 100) survives while a sub-threshold
    # CURRENT row is dropped.
    post = {
        "C1": _PostResult(
            [
                _make_violation("busLow", 0.95, 0.90, "LOW_VOLTAGE"),  # ~94.7%
                _make_violation("lineA", 100.0, 150.0, "CURRENT"),  # 150%
                _make_violation("lineB", 100.0, 110.0, "CURRENT"),  # 110%
            ]
        ),
    }
    data = await _run_sa(sa_tools, mock_ctx, post, threshold_percent=120)

    subjects = {v["subject_id"] for v in data["ranked_violations"]}
    assert "busLow" in subjects  # voltage kept despite loading < 100
    assert "lineA" in subjects  # CURRENT 150% kept
    assert "lineB" not in subjects  # CURRENT 110% dropped
    assert data["post_contingency"]["total_violations"] == 2


@pytest.mark.asyncio
async def test_run_security_analysis_threshold_below_100_keeps_all_overloads(
    sa_tools, mock_ctx
):
    # The SA only reports elements already over their limit, so everything it
    # reports is above 100%: a threshold below 100 is a no-op, it cannot surface
    # near-limit branches.
    post = {
        "C1": _PostResult(
            [
                _make_violation("lineA", 100.0, 105.0, "CURRENT"),
                _make_violation("lineB", 100.0, 130.0, "CURRENT"),
            ]
        ),
    }
    data = await _run_sa(
        sa_tools, mock_ctx, post, limit_type="CURRENT", threshold_percent=90
    )

    assert {v["subject_id"] for v in data["ranked_violations"]} == {"lineA", "lineB"}
    assert data["post_contingency"]["total_violations"] == 2


@pytest.mark.asyncio
async def test_run_security_analysis_rejects_negative_threshold(sa_tools, mock_ctx):
    data = await _run_sa(sa_tools, mock_ctx, {}, threshold_percent=-5)

    assert data["success"] is False
    assert ">= 0" in data["error"]


# --- run_security_analysis: input validation / edge cases ---


@pytest.mark.asyncio
async def test_run_security_analysis_no_network_selected(sa_tools, mock_ctx):
    result = await sa_tools.run_security_analysis(network_id=None, ctx=mock_ctx)
    data = json.loads(result)
    assert data["success"] is False
    assert "no current network" in data["error"].lower()


@pytest.mark.asyncio
async def test_run_security_analysis_uses_current_network_id(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        mock_sa = MagicMock()
        mock_security.create_analysis.return_value = mock_sa
        mock_results = MagicMock()
        mock_results.pre_contingency_result = MagicMock(limit_violations=[])
        mock_results.pre_contingency_result.status.name = "CONVERGED"
        mock_results.post_contingency_results = {}
        mock_sa.run_ac.return_value = mock_results

        result = await sa_tools.run_security_analysis(
            network_id=None,
            contingencies=[{"element_id": "l1", "contingency_id": "C1"}],
            ctx=mock_ctx,
        )

    data = json.loads(result)
    assert data["success"] is True
    assert data["network_id"] == "net1"


@pytest.mark.asyncio
async def test_run_security_analysis_network_not_found(sa_tools, mock_ctx):
    result = await sa_tools.run_security_analysis(network_id="missing", ctx=mock_ctx)
    data = json.loads(result)
    assert data["success"] is False
    assert "missing" in data["error"]


@pytest.mark.asyncio
async def test_run_security_analysis_invalid_mode(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy.current_network_id = "net1"

    result = await sa_tools.run_security_analysis(
        network_id="net1", mode="bogus", ctx=mock_ctx
    )
    data = json.loads(result)
    assert data["success"] is False
    assert "mode" in data["error"].lower()


@pytest.mark.asyncio
async def test_run_security_analysis_invalid_top_k(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy.current_network_id = "net1"

    result = await sa_tools.run_security_analysis(
        network_id="net1", top_k=0, ctx=mock_ctx
    )
    data = json.loads(result)
    assert data["success"] is False
    assert "top_k" in data["error"]


@pytest.mark.asyncio
async def test_run_security_analysis_invalid_detail_limit(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy.current_network_id = "net1"

    result = await sa_tools.run_security_analysis(
        network_id="net1", detail_limit=0, ctx=mock_ctx
    )
    data = json.loads(result)
    assert data["success"] is False
    assert "detail_limit" in data["error"]


@pytest.mark.asyncio
async def test_run_security_analysis_invalid_top_violations(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy.current_network_id = "net1"

    result = await sa_tools.run_security_analysis(
        network_id="net1", top_violations=0, ctx=mock_ctx
    )
    data = json.loads(result)
    assert data["success"] is False
    assert "top_violations" in data["error"]


@pytest.mark.asyncio
async def test_run_security_analysis_pre_contingency_violations(sa_tools, mock_ctx):
    """Pre-contingency violations must be included with loading/excess percent."""
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        mock_sa = MagicMock()
        mock_security.create_analysis.return_value = mock_sa
        mock_results = MagicMock()
        mock_results.pre_contingency_result = MagicMock(
            limit_violations=[_make_violation("lineX", 100.0, 140.0, "CURRENT")]
        )
        mock_results.pre_contingency_result.status.name = "CONVERGED"
        mock_results.post_contingency_results = {}
        mock_sa.run_ac.return_value = mock_results

        result = await sa_tools.run_security_analysis(
            network_id="net1",
            contingencies=[{"element_id": "l1", "contingency_id": "C1"}],
            ctx=mock_ctx,
        )

    data = json.loads(result)
    assert data["success"] is True
    pre_violations = data["pre_contingency"]["violations"]
    assert len(pre_violations) == 1
    assert pre_violations[0]["subject_id"] == "lineX"
    assert pre_violations[0]["loading_percent"] == pytest.approx(140.0)
    assert pre_violations[0]["excess_percent"] == pytest.approx(40.0)


@pytest.mark.asyncio
async def test_run_security_analysis_pagination_invalid_cursor(sa_tools, mock_ctx):
    """An invalid cursor bubbles up as a controlled JSON error, not an exception."""
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net._handle = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    with patch("pypowsybl_mcp.tools.security_tools.pp.security") as mock_security:
        mock_sa = MagicMock()
        mock_security.create_analysis.return_value = mock_sa
        mock_results = MagicMock()
        mock_results.pre_contingency_result = MagicMock(limit_violations=[])
        mock_results.pre_contingency_result.status.name = "CONVERGED"
        mock_results.post_contingency_results = {
            "C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")]),
        }
        mock_sa.run_ac.return_value = mock_results

        result = await sa_tools.run_security_analysis(
            network_id="net1",
            contingencies=[{"element_id": "l1", "contingency_id": "C1"}],
            mode="detail",
            limit=1,
            cursor="not-a-number",
            ctx=mock_ctx,
        )

    data = json.loads(result)
    assert data["success"] is False
    assert "cursor" in data["error"].lower()


# --- create_contingencies_list: input validation / edge cases ---


@pytest.mark.asyncio
async def test_create_contingencies_list_no_network_selected(sa_tools, mock_ctx):
    result = await sa_tools.create_contingencies_list(network_id=None, ctx=mock_ctx)
    data = json.loads(result)
    assert data["success"] is False
    assert "no current network" in data["error"].lower()


@pytest.mark.asyncio
async def test_create_contingencies_list_network_not_found(sa_tools, mock_ctx):
    result = await sa_tools.create_contingencies_list(
        network_id="missing", ctx=mock_ctx
    )
    data = json.loads(result)
    assert data["success"] is False
    assert "missing" in data["error"]


@pytest.mark.asyncio
async def test_create_contingencies_list_unsupported_type(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy.current_network_id = "net1"

    result = await sa_tools.create_contingencies_list(
        network_id="net1", element_type="not_a_real_type", ctx=mock_ctx
    )
    data = json.loads(result)
    assert data["success"] is False
    assert data["network_id"] == "net1"
    assert "Unsupported element type" in data["error"]


@pytest.mark.asyncio
async def test_create_contingencies_list_generic_exception(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.side_effect = RuntimeError("network access failed")
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await sa_tools.create_contingencies_list(
        network_id="net1", element_type="line", ctx=mock_ctx
    )
    data = json.loads(result)
    assert data["success"] is False
    assert data["network_id"] == "net1"
    assert "network access failed" in data["error"]


@pytest.mark.asyncio
async def test_create_contingencies_list_pagination_invalid_cursor(sa_tools, mock_ctx):
    proxy = sa_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(index=["l1", "l2"])
    mock_net.get_voltage_levels.return_value = pd.DataFrame()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await sa_tools.create_contingencies_list(
        network_id="net1",
        element_type="line",
        limit=1,
        cursor="not-a-number",
        ctx=mock_ctx,
    )
    data = json.loads(result)
    assert data["success"] is False
    assert "cursor" in data["error"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["summary", "detail"])
@pytest.mark.parametrize("status", ["MAX_ITERATION_REACHED", "SOLVER_FAILED", "FAILED"])
async def test_run_security_analysis_reports_contingencies_without_a_solution(
    sa_tools, mock_ctx, mode, status
):
    """No solution means no violation: it must not read as a secure contingency."""
    data = await _run_sa(
        sa_tools,
        mock_ctx,
        {
            "C1": _PostResult([_make_violation("lineA", 100.0, 150.0, "CURRENT")]),
            "C2": _PostResult([], status=status),
        },
        mode=mode,
        # The filters are about violations: they must not hide the contingency.
        limit_type="CURRENT",
        threshold_percent=120,
    )

    assert data["post_contingency"]["not_converged"] == 1
    assert data["not_converged_contingencies"] == [
        {"contingency_id": "C2", "status": status}
    ]
    assert data["warning"].startswith("1 of 2 contingencies have no load-flow solution")
    assert data["post_contingency"]["contingencies_with_violations"] == 1


@pytest.mark.asyncio
async def test_run_security_analysis_reports_no_missing_solution_when_all_are_assessed(
    sa_tools, mock_ctx
):
    data = await _run_sa(
        sa_tools,
        mock_ctx,
        {"C1": _PostResult([]), "C2": _PostResult([], status="NO_IMPACT")},
    )

    assert data["post_contingency"]["not_converged"] == 0
    assert "not_converged_contingencies" not in data
    assert "warning" not in data


@pytest.mark.asyncio
async def test_run_security_analysis_says_when_the_list_without_a_solution_is_cut(
    sa_tools, mock_ctx
):
    post_results = {
        f"C{i}": _PostResult([], status="MAX_ITERATION_REACHED") for i in range(5)
    }

    data = await _run_sa(sa_tools, mock_ctx, post_results, top_k=2)

    assert data["post_contingency"]["not_converged"] == 5
    assert len(data["not_converged_contingencies"]) == 2
    assert "raise top_k" in data["warning"]


@pytest.mark.asyncio
async def test_run_security_analysis_reports_a_real_post_fault_divergence(
    sa_tools, mock_ctx
):
    """With the real solver: a load that only one of the two lines cannot carry."""
    network = pp.network.create_eurostag_tutorial_example1_network()
    network.update_loads(id="LOAD", p0=1100.0)
    proxy = sa_tools.get_proxy("test-session")
    proxy.networks["net1"] = network
    proxy.current_network_id = "net1"

    data = json.loads(
        await sa_tools.run_security_analysis(
            contingencies=[{"element_id": "NHV1_NHV2_1", "contingency_id": "C1"}],
            ctx=mock_ctx,
        )
    )

    assert data["pre_contingency"]["status"] == "CONVERGED"
    assert data["post_contingency"]["total_violations"] == 0
    assert data["post_contingency"]["not_converged"] == 1
    assert data["not_converged_contingencies"][0]["contingency_id"] == "C1"


def _network_with_a_low_voltage_in_n():
    """VLLOAD is under its limit in N, and lower still without one of the two lines,
    whose loss overloads the other one and puts VLHV1 under its limit of 400 kV."""
    network = pp.network.create_eurostag_tutorial_example1_network()
    network.update_voltage_levels(id="VLLOAD", low_voltage_limit=150)
    return network


async def _analyze(sa_tools, mock_ctx, network, contingencies, **kwargs):
    sa_tools.get_proxy("test-session").networks["net1"] = network
    data = json.loads(
        await sa_tools.run_security_analysis(
            network_id="net1", contingencies=contingencies, ctx=mock_ctx, **kwargs
        )
    )
    assert data["success"] is True, data
    return data


@pytest.mark.asyncio
async def test_security_analysis_tells_new_violations_from_those_of_n(
    sa_tools, mock_ctx
):
    data = await _analyze(
        sa_tools,
        mock_ctx,
        _network_with_a_low_voltage_in_n(),
        [{"element_id": "NHV1_NHV2_1", "contingency_id": "C1"}],
    )

    in_n = data["pre_contingency"]["violations"]
    assert [(v["subject_id"], v["limit_type"]) for v in in_n] == [
        ("VLLOAD", "LOW_VOLTAGE")
    ]
    rows = data["ranked_violations"]
    old = [row for row in rows if not row["new"]]
    new = [row for row in rows if row["new"]]
    assert [row["subject_id"] for row in old] == ["VLLOAD"]
    assert old[0]["n_value"] == in_n[0]["value"] > old[0]["value"]
    assert {row["subject_id"] for row in new} == {"NHV1_NHV2_2", "VLHV1"}
    assert {row["n_value"] for row in new} == {None}
    post = data["post_contingency"]
    assert post["new_violations"] == len(new)
    assert post["contingencies_with_new_violations"] == 1
    assert data["top_violating_contingencies"][0]["new_violation_count"] == len(new)


@pytest.mark.asyncio
async def test_a_contingency_that_only_keeps_the_violations_of_n_causes_none(
    sa_tools, mock_ctx
):
    network = _network_with_a_low_voltage_in_n()
    network.update_voltage_levels(id="VLHV1", low_voltage_limit=300)
    data = await _analyze(
        sa_tools,
        mock_ctx,
        network,
        [{"element_id": "NHV1_NHV2_1", "contingency_id": "C1"}],
        limit_type="LOW_VOLTAGE",
    )

    post = data["post_contingency"]
    assert post["contingencies_with_violations"] == 1
    assert post["contingencies_with_new_violations"] == 0
    assert post["new_violations"] == 0


def test_contingencies_that_create_violations_are_ranked_first():
    def violation(subject_id, value):
        return MagicMock(
            subject_id=subject_id,
            side="ONE",
            limit_type="CURRENT",
            limit=100.0,
            value=value,
        )

    ranked, _ = SecurityTools._compute_ranked_contingencies(
        {
            "MOSTLY_N": MagicMock(
                limit_violations=[violation("A", 150.0), violation("B", 140.0)]
            ),
            "CREATES_ONE": MagicMock(limit_violations=[violation("C", 101.0)]),
        },
        n_state_values={
            ("A", "ONE", "CURRENT"): 120.0,
            ("B", "ONE", "CURRENT"): 130.0,
        },
    )

    assert [(r["contingency_id"], r["new_violation_count"]) for r in ranked] == [
        ("CREATES_ONE", 1),
        ("MOSTLY_N", 0),
    ]


def _set_current_limits(network, element_id, limit1, limit2):
    network.create_loading_limits(
        pd.DataFrame(
            {
                "element_id": [element_id] * 2,
                "side": ["ONE", "TWO"],
                "name": ["permanent_limit"] * 2,
                "type": ["CURRENT"] * 2,
                "value": [limit1, limit2],
                "acceptable_duration": [-1] * 2,
                "group_name": ["DEFAULT"] * 2,
            }
        ).set_index("element_id")
    )


@pytest.mark.asyncio
async def test_an_overload_of_n_on_the_other_side_does_not_hide_a_new_one(
    sa_tools, mock_ctx
):
    network = pp.network.create_eurostag_tutorial_example1_network()
    pp.loadflow.run_ac(network)
    transformer = network.get_2_windings_transformers().loc["NHV2_NLOAD"]
    # Side TWO is over its limit in N, side ONE passes its own after the fault only.
    _set_current_limits(
        network, "NHV2_NLOAD", transformer.i1 * 1.01, transformer.i2 * 0.9
    )
    network.update_2_windings_transformers(
        id="NHV2_NLOAD",
        selected_limits_group_1="DEFAULT",
        selected_limits_group_2="DEFAULT",
    )

    data = await _analyze(
        sa_tools,
        mock_ctx,
        network,
        [{"element_id": "NHV1_NHV2_1", "contingency_id": "C1"}],
        limit_type="CURRENT",
        mode="detail",
    )

    assert [v["subject_id"] for v in data["pre_contingency"]["violations"]] == [
        "NHV2_NLOAD"
    ]
    side_one = [
        row
        for row in data["ranked_violations"]
        if row["subject_id"] == "NHV2_NLOAD"
        and row["limit"] == pytest.approx(transformer.i1 * 1.01, abs=0.01)
    ]
    assert [(row["new"], row["n_value"]) for row in side_one] == [(True, None)]
    detail = data["contingencies_with_violations"][0]
    assert detail["new_violation_count"] == sum(v["new"] for v in detail["violations"])


@pytest.mark.asyncio
async def test_no_contingency_is_analyzed_without_a_solution_in_n(sa_tools, mock_ctx):
    network = pp.network.create_eurostag_tutorial_example1_network()
    network.update_loads(id="LOAD", p0=5000)

    data = await _analyze(
        sa_tools,
        mock_ctx,
        network,
        [
            {"element_id": "NHV1_NHV2_1", "contingency_id": "C1"},
            {"element_id": "NHV1_NHV2_2", "contingency_id": "C2"},
        ],
        top_k=1,
    )

    assert data["pre_contingency"]["status"] != "CONVERGED"
    assert data["post_contingency"]["not_analyzed"] == 2
    left_out = data["not_analyzed_contingencies"]
    assert left_out["ids"] == ["C1"]
    assert "N state has no load-flow solution" in left_out["reason"]
    assert "main grid" not in left_out["reason"]
    assert "Only 1 are listed" in left_out["reason"]


@pytest.mark.asyncio
async def test_a_violation_of_n_hidden_by_the_threshold_is_not_new(sa_tools, mock_ctx):
    network = pp.network.create_eurostag_tutorial_example1_network()
    # Enough for the lines to be slightly over their limit in N, far under 120 %.
    network.update_loads(id="LOAD", p0=640)
    contingencies = [{"element_id": "NHV1_NHV2_1", "contingency_id": "C1"}]
    unfiltered = await _analyze(sa_tools, mock_ctx, network, contingencies)
    assert "CURRENT" in {
        v["limit_type"] for v in unfiltered["pre_contingency"]["violations"]
    }

    data = await _analyze(
        sa_tools,
        mock_ctx,
        network,
        contingencies,
        limit_type="CURRENT",
        threshold_percent=120,
    )

    assert data["pre_contingency"]["violations"] == []
    assert data["ranked_violations"]
    assert not any(row["new"] for row in data["ranked_violations"])


@pytest.mark.asyncio
async def test_security_analysis_counts_the_contingencies_left_out(sa_tools, mock_ctx):
    network = pp.network.create_ieee14()
    off, on, unnamed = network.get_lines().index[:3]
    network.update_lines(id=off, connected1=False, connected2=False)

    data = await _analyze(
        sa_tools,
        mock_ctx,
        network,
        [
            {"element_id": off, "contingency_id": "off"},
            {"element_id": on, "contingency_id": "on"},
            {"element_id": unnamed},
        ],
    )

    assert data["post_contingency"]["total_contingencies"] == 1
    assert data["post_contingency"]["not_analyzed"] == 2
    assert data["not_analyzed_contingencies"]["ids"] == ["off", unnamed]
    assert "main grid" in data["not_analyzed_contingencies"]["reason"]

    data = await _analyze(
        sa_tools, mock_ctx, network, [{"element_id": on, "contingency_id": "on"}]
    )
    assert data["post_contingency"]["not_analyzed"] == 0
    assert "not_analyzed_contingencies" not in data
