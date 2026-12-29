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

from pypowsybl_mcp.tools.network_tools import NetworkTools


class MockContext:
    def __init__(self, session_id="test-session"):
        self.session = MagicMock()
        self.session.session_id = session_id


@pytest.fixture
def pypowsybl_proxies():
    return TTLCache(maxsize=10, ttl=3600)


@pytest.fixture
def network_tools(pypowsybl_proxies):
    return NetworkTools(pypowsybl_proxies)


@pytest.fixture
def mock_ctx():
    return MockContext()


@pytest.fixture(autouse=True)
def _converged_loadflow():
    """The check/transit tools now solve an AC load flow on every call, so fake a
    converged solve by default — tests exercise the tool logic, not pypowsybl. A
    test that needs a failed or specific solve re-patches run_ac inside itself
    (the inner patch nests over this one)."""
    converged = MagicMock()
    converged.status.name = "CONVERGED"
    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac",
        return_value=[converged],
    ):
        yield


@pytest.mark.asyncio
async def test_create_ieee_network_success(network_tools, mock_ctx):
    with patch("pypowsybl.network.create_ieee14") as mock_create:
        mock_net = MagicMock()
        mock_create.return_value = mock_net
        mock_net.get_buses.return_value = ["bus1"] * 14

        result = await network_tools.create_ieee_network(
            network_type="IEEE14", network_id="net1", ctx=mock_ctx
        )

        assert "Successfully created IEEE14 network 'net1'" in result
        proxy = network_tools.get_proxy("test-session")
        assert proxy.networks["net1"] == mock_net


@pytest.mark.asyncio
async def test_switch_network_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    proxy.networks["net1"] = mock_net

    result = await network_tools.switch_network(network_id="net1", ctx=mock_ctx)

    assert "Switched to network 'net1'" in result
    assert proxy.current_network_id == "net1"


@pytest.mark.asyncio
async def test_list_networks(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    net1 = MagicMock()
    net1.get_buses.return_value = []
    net2 = MagicMock()
    net2.get_buses.return_value = []
    proxy.networks["net1"] = net1
    proxy.networks["net2"] = net2
    proxy.current_network_id = "net1"

    result = await network_tools.list_networks(ctx=mock_ctx)

    assert "net1 (CURRENT)" in result
    assert "net2" in result


@pytest.mark.asyncio
async def test_get_network_info_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_buses.return_value = ["b1", "b2"]
    mock_net.get_lines.return_value = ["l1"]
    mock_net.get_substations.return_value = []
    mock_net.get_generators.return_value = []
    mock_net.get_loads.return_value = []
    mock_net.get_2_term_transformers.return_value = []
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_info(network_id="net1", ctx=mock_ctx)

    assert '"network_id": "net1"' in result
    assert '"buses": 2' in result
    assert '"lines": 1' in result


@pytest.mark.asyncio
async def test_modify_network_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    # Mocking update_loads as an example that is supported
    mock_net.get_loads.return_value = MagicMock()
    # Mocking that the element exists in the dataframe
    mock_net.get_loads.return_value.index = ["l1"]

    result = await network_tools.modify_network(
        element_type="load", element_id="l1", parameter="p0", value=100.0, ctx=mock_ctx
    )

    assert "Updated load 'l1' p0 to 100.0" in result
    mock_net.update_loads.assert_called_once()


@pytest.mark.asyncio
async def test_set_line_status_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = MagicMock()
    # Mocking that the line exists in the dataframe
    mock_net.get_lines.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.set_line_status(
        line_id="l1", active=False, ctx=mock_ctx
    )

    assert "Line 'l1' deactivated in network 'net1'" in result
    mock_net.update_lines.assert_called_once()


@pytest.mark.asyncio
async def test_set_switch_status_open(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_switches.return_value = MagicMock()
    mock_net.get_switches.return_value.index = ["sw1"]
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.set_switch_status(
        switch_id="sw1", open=True, ctx=mock_ctx
    )

    assert "Switch 'sw1' opened in network 'net1'" in result
    mock_net.update_switches.assert_called_once_with(id="sw1", open=True)


@pytest.mark.asyncio
async def test_set_switch_status_close(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_switches.return_value = MagicMock()
    mock_net.get_switches.return_value.index = ["sw1"]
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.set_switch_status(
        switch_id="sw1", open=False, ctx=mock_ctx
    )

    assert "Switch 'sw1' closed in network 'net1'" in result


@pytest.mark.asyncio
async def test_set_switch_status_switch_not_found(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_switches.return_value = MagicMock()
    # The requested switch is not in the network
    mock_net.get_switches.return_value.index = ["sw1"]
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.set_switch_status(
        switch_id="sw_inconnu", open=True, ctx=mock_ctx
    )

    assert "not found" in result
    mock_net.update_switches.assert_not_called()


@pytest.mark.asyncio
async def test_set_switch_status_no_network(network_tools, mock_ctx):
    # No current network and no network_id provided
    result = await network_tools.set_switch_status(
        switch_id="sw1", open=True, ctx=mock_ctx
    )

    assert "No network" in result


@pytest.mark.asyncio
async def test_remove_network_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()

    result = await network_tools.remove_network(network_id="net1", ctx=mock_ctx)

    assert "Removed network 'net1'" in result
    assert "net1" not in proxy.networks


@pytest.mark.asyncio
async def test_variant_management(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    # Clone variant
    result = await network_tools.clone_variant(variant_id="v1", ctx=mock_ctx)
    assert "Variant 'v1' created" in result
    mock_net.clone_variant.assert_called_with("InitialState", "v1")

    # Set working variant
    result = await network_tools.set_working_variant(variant_id="v1", ctx=mock_ctx)
    assert "Switched to variant 'v1'" in result
    mock_net.set_working_variant.assert_called_with("v1")

    # Get working variant
    mock_net.get_working_variant_id.return_value = "v1"
    result = await network_tools.get_working_variant(ctx=mock_ctx)
    assert result == "v1"

    # List variants
    mock_net.get_variant_ids.return_value = ["v1", "InitialState"]
    mock_net.get_working_variant_id.return_value = "v1"
    result = await network_tools.list_variants(ctx=mock_ctx)
    assert '"id": "v1"' in result
    assert '"is_working": true' in result

    # Remove variant
    result = await network_tools.remove_variant(variant_id="v1", ctx=mock_ctx)
    assert "Variant 'v1' removed from network 'net1'" in result
    mock_net.remove_variant.assert_called_with("v1")


def _mock_network_with_buses(v_mag, nominal_v=400.0, low=None, high=None):
    """Bus voltages are in kV, as pypowsybl returns them."""
    count = len(v_mag)
    mock_net = MagicMock()
    mock_net.get_working_variant_id.return_value = "InitialState"
    mock_net.get_buses.return_value = pd.DataFrame(
        {
            "v_mag": v_mag,
            "name": [f"b{i}" for i in range(1, count + 1)],
            "voltage_level_id": ["VL1"] * count,
        },
        index=[f"b{i}" for i in range(1, count + 1)],
    )
    mock_net.get_voltage_levels.return_value = pd.DataFrame(
        {
            "nominal_v": [nominal_v],
            "low_voltage_limit": [low if low is not None else float("nan")],
            "high_voltage_limit": [high if high is not None else float("nan")],
        },
        index=["VL1"],
    )
    return mock_net


def _voltage_geo_network():
    """Three over-voltage buses for the geo/band output-filter tests:
    B1, B3 on VL1 (S1 -> FR, region PARIS, 400 kV) and B2 on VL2 (S2 -> ES,
    225 kV). No network voltage limits, so the default p.u. bounds apply and all
    three breach HIGH_VOLTAGE."""
    net = MagicMock()
    net.get_working_variant_id.return_value = "InitialState"
    net.get_buses.return_value = pd.DataFrame(
        {
            "v_mag": [440.0, 250.0, 445.0],
            "name": ["b1", "b2", "b3"],
            "voltage_level_id": ["VL1", "VL2", "VL1"],
        },
        index=["B1", "B2", "B3"],
    )
    net.get_voltage_levels.return_value = pd.DataFrame(
        {
            "substation_id": ["S1", "S2"],
            "nominal_v": [400.0, 225.0],
            "low_voltage_limit": [float("nan"), float("nan")],
            "high_voltage_limit": [float("nan"), float("nan")],
        },
        index=["VL1", "VL2"],
    )
    net.get_substations.return_value = pd.DataFrame(
        {"country": ["FR", "ES"], "regionCvg": ["PARIS", "ES"]},
        index=["S1", "S2"],
    )
    return net


@pytest.mark.asyncio
async def test_check_voltage_violations_country_filter(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = _voltage_geo_network()

    data = json.loads(
        await network_tools.check_voltage_violations(
            network_id="net1", country="FR", ctx=mock_ctx
        )
    )
    assert {v["bus_id"] for v in data["violations"]} == {"B1", "B3"}
    assert data["violation_count"] == 2
    assert data["evaluated_buses"] == 2  # out-of-scope buses are not evaluated
    assert data["total_buses"] == 3  # census stays full
    assert data["filters_applied"]["country"] == ["FR"]
    assert data["filters_applied"]["side_match"] == "any"


@pytest.mark.asyncio
async def test_check_voltage_violations_region_and_band_filters(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = _voltage_geo_network()

    region = json.loads(
        await network_tools.check_voltage_violations(
            network_id="net1", regionCvg="ES", ctx=mock_ctx
        )
    )
    assert {v["bus_id"] for v in region["violations"]} == {"B2"}

    band = json.loads(
        await network_tools.check_voltage_violations(
            network_id="net1", min_nominal_voltage=300, ctx=mock_ctx
        )
    )
    assert {v["bus_id"] for v in band["violations"]} == {"B1", "B3"}


@pytest.mark.asyncio
async def test_check_voltage_violations_no_filter_unchanged(network_tools, mock_ctx):
    """Without a filter the response has no filters_applied block (shape kept)."""
    proxy = network_tools.get_proxy("test-session")
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = _voltage_geo_network()

    data = json.loads(
        await network_tools.check_voltage_violations(network_id="net1", ctx=mock_ctx)
    )
    assert data["violation_count"] == 3
    assert "filters_applied" not in data


@pytest.mark.asyncio
async def test_check_voltage_violations_filter_then_paginate(network_tools, mock_ctx):
    """The ordering invariant: filter runs before count and pagination, so
    pagination.total is the filtered count (2), not the census (3)."""
    proxy = network_tools.get_proxy("test-session")
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = _voltage_geo_network()

    data = json.loads(
        await network_tools.check_voltage_violations(
            network_id="net1", country="FR", limit=1, ctx=mock_ctx
        )
    )
    assert data["pagination"]["total"] == 2  # filtered, not the 3-bus census
    assert data["pagination"]["returned"] == 1
    assert data["pagination"]["nextCursor"] == "1"
    assert len(data["violations"]) == 1


@pytest.mark.asyncio
async def test_check_voltage_violations_success(network_tools, mock_ctx):
    """Default p.u. bounds are converted to kV with the bus nominal voltage."""
    proxy = network_tools.get_proxy("test-session")
    # 400 kV = 1.00 p.u. (ok), 440 kV = 1.10 p.u. (too high)
    mock_net = _mock_network_with_buses([400.0, 440.0])
    # Mocking that loadflow has already run (so it doesn't try to run it)
    proxy.loadflow_results["net1"] = {"converged": True}

    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.check_voltage_violations(
        network_id="net1", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is True
    assert data["violation_count"] == 1
    violation = data["violations"][0]
    assert violation["bus_name"] == "b2"
    assert violation["violation_type"] == "HIGH_VOLTAGE"
    assert violation["v_kv"] == 440.0
    assert violation["v_pu"] == 1.1
    assert violation["limit_kv"] == 420.0
    assert violation["limit_source"] == "parameter"


@pytest.mark.asyncio
async def test_check_voltage_violations_uses_network_limits(network_tools, mock_ctx):
    """Limits carried by the voltage level take precedence over the p.u. bounds."""
    proxy = network_tools.get_proxy("test-session")
    # 1.03 p.u. would pass the default bounds but breaches the 405 kV network limit.
    mock_net = _mock_network_with_buses([412.0], low=380.0, high=405.0)
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = mock_net

    result = await network_tools.check_voltage_violations(
        network_id="net1", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["violation_count"] == 1
    assert data["violations"][0]["limit_kv"] == 405.0
    assert data["violations"][0]["limit_source"] == "network"
    assert data["limit_sources"] == {"network": 1, "parameter": 0}


@pytest.mark.asyncio
async def test_check_voltage_violations_ignores_network_limits_on_request(
    network_tools, mock_ctx
):
    """use_network_limits=False falls back to the p.u. bounds."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = _mock_network_with_buses([412.0], low=380.0, high=405.0)
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = mock_net

    result = await network_tools.check_voltage_violations(
        network_id="net1", use_network_limits=False, ctx=mock_ctx
    )

    data = json.loads(result)
    # 412 kV is 1.03 p.u., inside the default 0.95-1.05 band
    assert data["violation_count"] == 0
    assert data["limit_sources"] == {"network": 0, "parameter": 1}


@pytest.mark.asyncio
async def test_check_voltage_violations_kv_unit(network_tools, mock_ctx):
    """Bounds given in kV are applied as such."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = _mock_network_with_buses([412.0])
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = mock_net

    result = await network_tools.check_voltage_violations(
        network_id="net1", min_voltage=380.0, max_voltage=405.0, unit="kv", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["violation_count"] == 1
    assert data["violations"][0]["limit_kv"] == 405.0
    assert data["parameter_limits"]["unit"] == "kv"


@pytest.mark.asyncio
async def test_check_voltage_violations_rejects_bad_unit(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _mock_network_with_buses([400.0])
    proxy.loadflow_results["net1"] = {"converged": True}

    result = await network_tools.check_voltage_violations(
        network_id="net1", unit="volts", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "volts" in data["error"]


@pytest.mark.asyncio
async def test_check_voltage_violations_skips_islanded_buses(network_tools, mock_ctx):
    """Buses with no solved voltage are reported as not evaluated, not as violations."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = _mock_network_with_buses([400.0, float("nan")])
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = mock_net

    result = await network_tools.check_voltage_violations(
        network_id="net1", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["total_buses"] == 2
    assert data["evaluated_buses"] == 1
    assert data["violation_count"] == 0


@pytest.mark.asyncio
async def test_get_network_element_data_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    # Mock generators dataframe
    mock_net.get_generators.return_value = pd.DataFrame(
        {"p": [100.0], "q": [20.0]}, index=["g1"]
    )
    # Ensure InitialState variant exists in mock
    mock_net.get_variant_ids.return_value = ["InitialState"]

    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="generator", ctx=mock_ctx
    )

    assert "g1" in result
    assert "100.0" in result


@pytest.mark.asyncio
async def test_get_only_ids_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    # Ensure InitialState variant exists in mock
    mock_net.get_variant_ids.return_value = ["InitialState"]
    # Mock get_elements_ids to return a list of IDs
    mock_net.get_elements_ids.return_value = ["l1", "l2"]

    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="load", get_only_ids=True, ctx=mock_ctx
    )

    assert "l1" in result
    assert "l2" in result


@pytest.mark.asyncio
async def test_get_voltage_level_data_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    # Mock voltage levels dataframe
    mock_net.get_voltage_levels.return_value = pd.DataFrame(
        {"nominal_v": [400.0, 225.0]}, index=["VL1", "VL2"]
    )
    # Ensure InitialState variant exists in mock
    mock_net.get_variant_ids.return_value = ["InitialState"]

    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    # Test get_network_element_data for voltage_levels
    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="voltage_level", ctx=mock_ctx
    )
    assert "VL1" in result
    assert "400.0" in result
    assert "VL2" in result

    # Test get_only_ids for voltage_levels (getter-index fallback path)
    result_ids = await network_tools.get_network_element_data(
        network_id="net1", element_type="voltage_level", get_only_ids=True, ctx=mock_ctx
    )
    assert "VL1" in result_ids
    assert "VL2" in result_ids


@pytest.mark.asyncio
async def test_get_network_element_data_pagination(network_tools, mock_ctx):
    """Page 3 (cursor=2) returns GEN_2 and GEN_3 with correct pagination."""
    GENERATOR_COUNT = 5
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame(
        {"p": [float(i) for i in range(GENERATOR_COUNT)]},
        index=[f"GEN_{i}" for i in range(GENERATOR_COUNT)],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_working_variant_id.return_value = "InitialState"
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="generator",
        limit=2,
        cursor="2",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert list(data["elements"].keys()) == ["GEN_2", "GEN_3"]
    assert data["elements"]["GEN_2"]["p"] == 2.0
    assert data["elements"]["GEN_3"]["p"] == 3.0
    assert data["element_type"] == "generator"
    assert data["pagination"] == {
        "limit": 2,
        "cursor": "2",
        "total": GENERATOR_COUNT,
        "returned": 2,
        "nextCursor": "4",
    }
    mock_net.set_working_variant.assert_called_with("InitialState")


@pytest.mark.asyncio
async def test_get_only_ids_pagination_last_page(network_tools, mock_ctx):
    """Last page: single remaining ID, nextCursor is None."""

    LINE_COUNT = 3
    PAGE_LIMIT = 2
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_elements_ids.return_value = [
        f"LINE_{i}" for i in range(1, LINE_COUNT + 1)
    ]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        get_only_ids=True,
        limit=PAGE_LIMIT,
        cursor="2",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["element_ids"] == [f"LINE_{LINE_COUNT}"]
    assert data["element_type"] == "line"
    assert data["pagination"] == {
        "limit": PAGE_LIMIT,
        "cursor": "2",
        "total": LINE_COUNT,
        "returned": 1,
        "nextCursor": None,
    }


@pytest.mark.asyncio
async def test_check_voltage_violations_pagination(network_tools, mock_ctx):
    """violation_count is global total; violations holds current page only."""
    BUS_COUNT = 4
    PAGE_LIMIT = 2
    V_MIN = 0.95
    V_MAX = 1.05
    NOMINAL_V = 400.0
    # kV values equivalent to 0.90, 0.92, 1.08 and 1.10 p.u. on a 400 kV level
    V_MAG = [360.0, 368.0, 432.0, 440.0]

    proxy = network_tools.get_proxy("test-session")
    mock_net = _mock_network_with_buses(V_MAG, nominal_v=NOMINAL_V)
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = mock_net

    result = await network_tools.check_voltage_violations(
        network_id="net1", limit=PAGE_LIMIT, cursor="0", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is True
    assert data["parameter_limits"] == {"min": V_MIN, "max": V_MAX, "unit": "pu"}
    assert data["violation_count"] == BUS_COUNT
    low_limit_kv = V_MIN * NOMINAL_V
    assert data["violations"] == [
        {
            "bus_id": "b1",
            "bus_name": "b1",
            "voltage_level_id": "VL1",
            "nominal_v": NOMINAL_V,
            "v_kv": V_MAG[0],
            "v_pu": round(V_MAG[0] / NOMINAL_V, 4),
            "violation_type": "LOW_VOLTAGE",
            "limit_kv": low_limit_kv,
            "limit_source": "parameter",
            "deviation_kv": round(low_limit_kv - V_MAG[0], 3),
        },
        {
            "bus_id": "b2",
            "bus_name": "b2",
            "voltage_level_id": "VL1",
            "nominal_v": NOMINAL_V,
            "v_kv": V_MAG[1],
            "v_pu": round(V_MAG[1] / NOMINAL_V, 4),
            "violation_type": "LOW_VOLTAGE",
            "limit_kv": low_limit_kv,
            "limit_source": "parameter",
            "deviation_kv": round(low_limit_kv - V_MAG[1], 3),
        },
    ]
    assert data["pagination"] == {
        "limit": PAGE_LIMIT,
        "cursor": "0",
        "total": BUS_COUNT,
        "returned": 2,
        "nextCursor": "2",
    }


@pytest.mark.asyncio
async def test_get_network_element_data_filter_full_dataset(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    # 8 generators loaded at 10% and 2 generators loaded above 90%.
    p = [10.0] * 8 + [95.0, 96.0]
    mock_net.get_generators.return_value = pd.DataFrame(
        {"p": p, "max_p": [100.0] * 10},
        index=[f"g{i}" for i in range(10)],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="generator",
        conditions=[{"field": "loading_percent", "op": ">", "value": 90}],
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is True
    assert data["total_elements"] == 10
    assert data["matched_count"] == 2
    assert set(data["elements"].keys()) == {"g8", "g9"}


@pytest.mark.asyncio
async def test_get_network_element_data_warns_on_unverified_loadflow_filter(
    network_tools, mock_ctx
):
    """Filtering on a load-flow-dependent field with no solve recorded -> LOUD warning."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame(
        {"p": [95.0, 10.0], "max_p": [100.0, 100.0]}, index=["g0", "g1"]
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net  # no load flow solved this session

    data = json.loads(
        await network_tools.get_network_element_data(
            network_id="net1",
            element_type="generator",
            conditions=[{"field": "loading_percent", "op": ">", "value": 90}],
            ctx=mock_ctx,
        )
    )
    assert data["reliability"] == "UNVERIFIED_LOADFLOW"
    assert data["loadflow"] is None
    assert data["loadflow_dependent_fields"] == ["loading_percent"]
    assert data["warnings"]
    assert "UNVERIFIED LOAD FLOW" in data["warnings"][0]
    # the filter itself still works
    assert set(data["elements"].keys()) == {"g0"}


@pytest.mark.asyncio
async def test_get_network_element_data_static_filter_has_no_warning(
    network_tools, mock_ctx
):
    """A purely static filter (max_p) is unaffected: no echo, no warning."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame(
        {"p": [95.0, 10.0], "max_p": [100.0, 40.0]}, index=["g0", "g1"]
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    data = json.loads(
        await network_tools.get_network_element_data(
            network_id="net1",
            element_type="generator",
            conditions=[{"field": "max_p", "op": ">", "value": 50}],
            ctx=mock_ctx,
        )
    )
    assert "warnings" not in data
    assert "reliability" not in data
    assert "loadflow" not in data
    assert set(data["elements"].keys()) == {"g0"}


@pytest.mark.asyncio
async def test_get_network_element_data_fresh_solve_echoes_provenance(
    network_tools, mock_ctx
):
    """A fresh converged AC solve for this variant -> provenance echo, no warning."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame(
        {"p": [95.0, 10.0], "max_p": [100.0, 100.0]}, index=["g0", "g1"]
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net
    proxy.record_loadflow(
        "net1",
        converged=True,
        dc=False,
        provider=proxy.lf_provider,
        variant="InitialState",
        parameters={},
        components=1,
    )

    data = json.loads(
        await network_tools.get_network_element_data(
            network_id="net1",
            element_type="generator",
            conditions=[{"field": "loading_percent", "op": ">", "value": 90}],
            ctx=mock_ctx,
        )
    )
    assert "warnings" not in data
    assert "reliability" not in data
    assert data["loadflow"]["variant"] == "InitialState"
    assert data["loadflow"]["converged"] is True
    assert data["loadflow_dependent_fields"] == ["loading_percent"]


@pytest.mark.asyncio
async def test_get_network_element_data_warns_when_state_all_nan(
    network_tools, mock_ctx
):
    """Even with a recorded solve, all-NaN flow columns prove no flows -> warning."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {
            "i1": [float("nan"), float("nan")],
            "i2": [float("nan"), float("nan")],
            "permanent_limit1": [100.0, 100.0],
        },
        index=["l0", "l1"],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net
    proxy.record_loadflow(
        "net1",
        converged=True,
        dc=False,
        provider=proxy.lf_provider,
        variant="InitialState",
        parameters={},
        components=1,
    )

    data = json.loads(
        await network_tools.get_network_element_data(
            network_id="net1",
            element_type="line",
            conditions=[{"field": "loading_percent", "op": ">", "value": 0}],
            ctx=mock_ctx,
        )
    )
    assert data["reliability"] == "UNVERIFIED_LOADFLOW"
    assert "every flow/voltage column is empty" in data["warnings"][0]
    assert data["matched_count"] == 0  # all-NaN loadings dropped by the filter


@pytest.mark.asyncio
async def test_get_network_element_data_filter_sorted(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {
            "i1": [150.0, 50.0, 200.0, 10.0, 180.0],
            "i2": [-150.0, -50.0, -200.0, -10.0, -180.0],
            "permanent_limit1": [100.0] * 5,
        },
        index=[f"l{i}" for i in range(5)],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent", "op": ">", "value": 100}],
        order_by="-loading_percent",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["matched_count"] == 3
    # Most loaded line first because we asked for a descending sort.
    assert list(data["elements"].keys()) == ["l2", "l4", "l0"]
    assert data["elements"]["l2"]["loading_percent"] == pytest.approx(200.0)


@pytest.mark.asyncio
async def test_get_network_element_data_sorts_without_conditions(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"i1": [150.0, float("nan"), 200.0, 10.0], "permanent_limit1": [100.0] * 4},
        index=[f"l{i}" for i in range(4)],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    async def read(order_by):
        return json.loads(
            await network_tools.get_network_element_data(
                network_id="net1",
                element_type="line",
                order_by=order_by,
                limit=2,
                ctx=mock_ctx,
            )
        )

    data = await read("-loading_percent")
    # The whole table is sorted before it is cut into pages; no row is dropped.
    assert list(data["elements"]) == ["l2", "l0"]
    assert data["matched_count"] == data["total_elements"] == 4
    assert data["reliability"] == "UNVERIFIED_LOADFLOW"

    # A direction alone, or a blank, has no field to apply to.
    for order_by in ("desc", "-", " "):
        data = await read(order_by)
        assert data["success"] is False
        assert "order_by" in data["error"]


@pytest.mark.asyncio
async def test_get_network_element_data_filter_respects_limit(network_tools, mock_ctx):
    """With a limit, filter mode returns only that page, not every matching line."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {
            "i1": [150.0, 50.0, 200.0, 10.0, 180.0],
            "i2": [-150.0, -50.0, -200.0, -10.0, -180.0],
            "permanent_limit1": [100.0] * 5,
        },
        index=[f"l{i}" for i in range(5)],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent", "op": ">", "value": 0}],
        order_by="-loading_percent",
        limit=2,
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is True
    # All 5 lines match the filter, but only the 2 most loaded are returned.
    assert data["matched_count"] == 5
    assert list(data["elements"].keys()) == ["l2", "l4"]
    assert data["pagination"]["total"] == 5
    assert data["pagination"]["returned"] == 2
    assert data["pagination"]["nextCursor"] == "2"


@pytest.mark.asyncio
async def test_get_network_element_data_filter_caps_without_limit(
    network_tools, mock_ctx
):
    """Without a limit, a wide filter returns one default page, not every line.

    This is the "show the most loaded lines" case: when no limit is given, we
    fall back to the default page size instead of returning everything.
    """
    from pypowsybl_mcp.utils.pagination import DEFAULT_PAGINATION_LIMIT

    n = DEFAULT_PAGINATION_LIMIT + 50
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {
            "i1": [float(i + 1) for i in range(n)],
            "i2": [-float(i + 1) for i in range(n)],
            "permanent_limit1": [1.0] * n,
        },
        index=[f"l{i}" for i in range(n)],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent", "op": ">", "value": 0}],
        order_by="-loading_percent",
        # No limit on purpose.
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is True
    # All rows match, but only one default-sized page is returned.
    assert data["matched_count"] == n
    assert len(data["elements"]) == DEFAULT_PAGINATION_LIMIT
    assert data["pagination"]["total"] == n
    assert data["pagination"]["returned"] == DEFAULT_PAGINATION_LIMIT


@pytest.mark.asyncio
async def test_get_network_element_data_filter_pagination_cursor(
    network_tools, mock_ctx
):
    """Second page of a filtered result continues where the first left off."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {
            "i1": [150.0, 50.0, 200.0, 10.0, 180.0],
            "i2": [-150.0, -50.0, -200.0, -10.0, -180.0],
            "permanent_limit1": [100.0] * 5,
        },
        index=[f"l{i}" for i in range(5)],
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent", "op": ">", "value": 0}],
        order_by="-loading_percent",
        limit=2,
        cursor="2",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["matched_count"] == 5
    assert list(data["elements"].keys()) == ["l0", "l1"]
    assert data["pagination"]["cursor"] == "2"


@pytest.mark.asyncio
async def test_get_network_element_data_filter_errors(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame({"p": [1.0]}, index=["g0"])
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="generator",
        conditions=[{"field": "loading_percent", "op": "???", "value": 1}],
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "op" in data["error"]


@pytest.mark.asyncio
async def test_filter_lines_loading_from_loading_limits(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    # get_lines() has flows but no Imax column (real pypowsybl behavior).
    mock_net.get_lines.return_value = pd.DataFrame(
        {"i1": [100.0, 50.0], "i2": [-100.0, -50.0]},
        index=["l1", "l2"],
    )
    mock_net.get_loading_limits.return_value = pd.DataFrame(
        {
            "element_id": ["l1", "l2"],
            "side": ["ONE", "ONE"],
            "type": ["CURRENT", "CURRENT"],
            "acceptable_duration": [-1, -1],
            "value": [100.0, 200.0],
        }
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent", "op": ">", "value": 90}],
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is True
    assert data["matched_count"] == 1
    assert list(data["elements"].keys()) == ["l1"]
    assert data["elements"]["l1"]["loading_percent"] == pytest.approx(100.0)


@pytest.mark.asyncio
async def test_get_network_element_data_filter_temporary_limit(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_loading_limits.return_value = pd.DataFrame(
        {
            "element_id": ["l1", "l1"],
            "side": ["ONE", "ONE"],
            "type": ["CURRENT", "CURRENT"],
            "acceptable_duration": [-1, 600],
            "value": [100.0, 200.0],
        }
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    # N — état normal : 110 A sur une limite permanente de 100 A -> 110 %.
    mock_net.get_lines.return_value = pd.DataFrame(
        {"i1": [110.0], "i2": [-110.0]},
        index=["l1"],
    )
    result_perm = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent", "op": ">", "value": 100}],
        ctx=mock_ctx,
    )
    data_perm = json.loads(result_perm)
    assert data_perm["matched_count"] == 1
    assert data_perm["elements"]["l1"]["loading_percent"] == pytest.approx(110.0)

    # N-1 — post-contingence : les flux augmentent (180 A) mais la limite
    # temporaire (200 A) est plus haute -> 90 %, donc pas surchargé à 100 %.
    mock_net.get_lines.return_value = pd.DataFrame(
        {"i1": [180.0], "i2": [-180.0]},
        index=["l1"],
    )
    result_temp = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent_temporary", "op": ">", "value": 100}],
        ctx=mock_ctx,
    )
    data = json.loads(result_temp)
    assert data["matched_count"] == 0


@pytest.mark.asyncio
async def test_get_network_element_data_filter_temporary_limit_still_overloaded(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"i1": [220.0], "i2": [-220.0]},
        index=["l1"],
    )
    mock_net.get_loading_limits.return_value = pd.DataFrame(
        {
            "element_id": ["l1", "l1"],
            "side": ["ONE", "ONE"],
            "type": ["CURRENT", "CURRENT"],
            "acceptable_duration": [-1, 600],
            "value": [100.0, 200.0],
        }
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    # 220 A / limite temporaire 200 A = 110 % -> toujours surchargé en N-1.
    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="line",
        conditions=[{"field": "loading_percent_temporary", "op": ">", "value": 100}],
        ctx=mock_ctx,
    )
    data = json.loads(result)
    assert data["matched_count"] == 1
    assert data["elements"]["l1"]["loading_percent_temporary"] == pytest.approx(110.0)


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_success(network_tools, mock_ctx):
    """Top k lines sorted by descending |p1|."""
    TOP_K = 2
    P1_MW = {"L_LOW": 85.0, "L_HIGH": 210.0}
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {
            "p1": [P1_MW["L_LOW"], P1_MW["L_HIGH"]],
            "p2": [-P1_MW["L_LOW"], -P1_MW["L_HIGH"]],
            "name": ["tie_line", "interconnector"],
            "bus1_id": ["B1", "B3"],
            "bus2_id": ["B2", "B4"],
        },
        index=["L_LOW", "L_HIGH"],
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", k=TOP_K, ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["k"] == TOP_K
    assert data["flow_side"] == "from (p1)"
    assert [line["id"] for line in data["elements"]] == ["L_HIGH", "L_LOW"]
    assert data["elements"][0]["active_power_mw"] == P1_MW["L_HIGH"]
    assert data["elements"][0]["name"] == "interconnector"
    assert data["elements"][1]["active_power_mw"] == P1_MW["L_LOW"]


@pytest.mark.asyncio
async def test_get_network_element_data_2wt_tap_changer(network_tools, mock_ctx):
    """Two-winding transformer data exposes ratio/phase tap-changer details."""
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_four_substations_node_breaker_network()
    proxy.current_network_id = "net1"

    # TWT sits in this network's S1 area, which is a separate synchronous
    # component (reached only through HVDC), so the default
    # main_synchronous_component filter would exclude it. This test is about
    # tap-changer enrichment, not area filtering, so opt out of that filter.
    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="two_windings_transformer",
        main_component="connected",
        ctx=mock_ctx,
    )
    data = json.loads(result)

    twt = data["TWT"]
    assert twt["ratio_tap_position"] == 1
    assert twt["ratio_tap_min"] == 0
    assert twt["ratio_tap_max"] == 2
    assert "ratio_regulated_side" in twt
    assert twt["phase_tap_min"] == 0
    assert twt["phase_tap_max"] == 32


@pytest.mark.asyncio
async def test_get_network_element_data_3wt_tap_changer(network_tools, mock_ctx):
    """Three-winding transformer data exposes per-leg tap-changer range."""
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_micro_grid_be_network()
    proxy.current_network_id = "net1"

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="three_windings_transformer", ctx=mock_ctx
    )
    data = json.loads(result)

    twt = data["84ed55f4-61f5-4d9d-8755-bba7b877a246"]
    # The tap changer sits on leg TWO of this transformer.
    assert twt["ratio_tap_position2"] == 17
    assert twt["ratio_tap_min2"] == 1
    assert twt["ratio_tap_max2"] == 33


@pytest.mark.asyncio
async def test_get_network_element_data_main_area_filter(network_tools, mock_ctx):
    """The main_*_component flags restrict elements to the main area.

    four_substations has an S1 area on a separate synchronous component (index 1),
    joined to the main synchronous component (0) only through HVDC. Its 3 generators
    live there: GH1/GH2/GH3 in S1, GTH1/GTH2 in the main synchronous area.
    """
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_four_substations_node_breaker_network()
    proxy.current_network_id = "net1"

    async def gen_ids(**kwargs):
        result = await network_tools.get_network_element_data(
            network_id="net1",
            element_type="generator",
            get_only_ids=True,
            ctx=mock_ctx,
            **kwargs,
        )
        return set(json.loads(result))

    # Default (both True): only generators in the main synchronous component.
    main_only = await gen_ids()
    # "none": every generator, islanded areas included.
    everything = await gen_ids(main_component="none")

    assert everything == {"GH1", "GH2", "GH3", "GTH1", "GTH2"}
    assert main_only == {"GTH1", "GTH2"}
    assert main_only < everything


@pytest.mark.asyncio
async def test_get_network_element_data_main_area_filter_hvdc(network_tools, mock_ctx):
    """HVDC lines are area-filtered via their converter stations (two-hop)."""
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_four_substations_node_breaker_network()
    proxy.current_network_id = "net1"

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="hvdc_line",
        main_component="connected",
        ctx=mock_ctx,
    )
    data = json.loads(result)
    # Both HVDC links have a converter station on the main connected component.
    assert set(data.keys()) == {"HVDC1", "HVDC2"}


@pytest.mark.asyncio
async def test_get_network_element_data_geotags_attach_and_filter(
    network_tools, mock_ctx
):
    """attach=['geotags'] materialises country, which a condition can filter on."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_working_variant_id.return_value = "InitialState"
    mock_net.get_loads.return_value = pd.DataFrame(
        {"p0": [1.0, 2.0], "voltage_level_id": ["VL1", "VL2"]},
        index=["LOAD_FR", "LOAD_ES"],
    )
    mock_net.get_substations.return_value = pd.DataFrame(
        {"country": ["FR", "ES"]}, index=["S1", "S2"]
    )
    mock_net.get_voltage_levels.return_value = pd.DataFrame(
        {"substation_id": ["S1", "S2"]}, index=["VL1", "VL2"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="load",
        attach=["geotags"],
        conditions=[{"field": "country", "op": "==", "value": "FR"}],
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is True
    assert list(data["elements"].keys()) == ["LOAD_FR"]
    assert data["elements"]["LOAD_FR"]["country"] == "FR"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "element_type, in_toulouse, in_paris",
    [
        ("substation", ["S1"], "S3"),
        ("voltage_level", ["S1VL1", "S1VL2"], "S3VL1"),
    ],
)
async def test_get_network_element_data_filters_on_the_region_of_the_substation(
    network_tools, mock_ctx, element_type, in_toulouse, in_paris
):
    """regionCvg is a property of the substations: absent from the default columns
    of the substations and of their voltage levels, which must not read as a
    network without regions."""
    import pypowsybl as pp

    network = pp.network.create_four_substations_node_breaker_network()
    network.add_elements_properties(id=["S1", "S3"], regionCvg=["TOULOUSE", "PARIS"])
    network_tools.get_proxy("test-session").networks["net1"] = network

    async def read(**kwargs):
        return json.loads(
            await network_tools.get_network_element_data(
                network_id="net1",
                element_type=element_type,
                attach=["geotags"],
                ctx=mock_ctx,
                **kwargs,
            )
        )

    data = await read(
        conditions=[{"field": "regionCvg", "op": "==", "value": "TOULOUSE"}]
    )
    assert data["success"] is True
    assert sorted(data["elements"]) == in_toulouse
    assert data["elements"][in_toulouse[0]]["regionCvg"] == "TOULOUSE"
    everything = await read(limit=10)
    assert everything["elements"][in_paris]["regionCvg"] == "PARIS"


@pytest.mark.asyncio
async def test_get_network_element_data_filters_tie_lines_on_their_geotags(
    network_tools, mock_ctx
):
    import pypowsybl as pp

    network = pp.network.create_eurostag_tutorial_example1_with_tie_lines_and_areas()
    network.update_substations(id="P2", country="BE")
    network.add_elements_properties(id=["P1", "P2"], regionCvg=["LILLE", "BE"])
    network_tools.get_proxy("test-session").networks["net1"] = network

    async def read(field, value):
        return json.loads(
            await network_tools.get_network_element_data(
                network_id="net1",
                element_type="tie_line",
                attach=["geotags"],
                conditions=[{"field": field, "op": "==", "value": value}],
                ctx=mock_ctx,
            )
        )

    data = await read("country2", "BE")
    assert data["success"] is True
    assert sorted(data["elements"]) == ["NHV1_NHV2_1", "NHV1_NHV2_2"]
    assert data["elements"]["NHV1_NHV2_1"]["country1"] == "FR"
    assert data["elements"]["NHV1_NHV2_1"]["regionCvg1"] == "LILLE"
    assert (await read("regionCvg1", "BE"))["matched_count"] == 0


@pytest.mark.asyncio
async def test_set_tap_position_ratio_success(network_tools, mock_ctx):
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_four_substations_node_breaker_network()
    proxy.current_network_id = "net1"
    # Pre-populate cached loadflow results to exercise the invalidation branch.
    proxy.loadflow_results["net1"] = {"converged": True}

    result = await network_tools.set_tap_position(
        transformer_id="TWT", tap_position=2, ctx=mock_ctx
    )

    assert "Updated ratio tap position of transformer 'TWT' to 2" in result
    assert proxy.networks["net1"].get_ratio_tap_changers().loc["TWT", "tap"] == 2
    assert "net1" not in proxy.loadflow_results


@pytest.mark.asyncio
async def test_set_tap_position_out_of_range(network_tools, mock_ctx):
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_four_substations_node_breaker_network()
    proxy.current_network_id = "net1"

    result = await network_tools.set_tap_position(
        transformer_id="TWT", tap_position=99, ctx=mock_ctx
    )

    assert "out of range" in result


@pytest.mark.asyncio
async def test_set_tap_position_phase_success(network_tools, mock_ctx):
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_four_substations_node_breaker_network()
    proxy.current_network_id = "net1"

    result = await network_tools.set_tap_position(
        transformer_id="TWT",
        tap_position=20,
        tap_changer_type="phase",
        ctx=mock_ctx,
    )

    assert "Updated phase tap position of transformer 'TWT' to 20" in result
    assert proxy.networks["net1"].get_phase_tap_changers().loc["TWT", "tap"] == 20


@pytest.mark.asyncio
async def test_set_tap_position_no_tap_changer(network_tools, mock_ctx):
    import pypowsybl as pp

    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_ieee14()
    proxy.current_network_id = "net1"

    result = await network_tools.set_tap_position(
        transformer_id="T4-7-1", tap_position=1, ctx=mock_ctx
    )

    assert "no ratio tap changer" in result


@pytest.mark.asyncio
async def test_set_tap_position_3wt_requires_side(network_tools, mock_ctx):
    import pypowsybl as pp

    tid = "84ed55f4-61f5-4d9d-8755-bba7b877a246"
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_micro_grid_be_network()
    proxy.current_network_id = "net1"

    # Without a side, a three-winding transformer cannot be addressed.
    result = await network_tools.set_tap_position(
        transformer_id=tid, tap_position=20, ctx=mock_ctx
    )
    assert "three-winding" in result

    # With the correct side, the update succeeds.
    result = await network_tools.set_tap_position(
        transformer_id=tid, tap_position=20, side="TWO", ctx=mock_ctx
    )
    assert "Updated ratio tap position" in result
    assert proxy.networks["net1"].get_ratio_tap_changers().loc[tid, "tap"] == 20


# ---------------------------------------------------------------------------
# Additional tests to raise coverage of network_tools.py (error/edge branches)
# ---------------------------------------------------------------------------


class MockMCP:
    """Minimal MCPServer stand-in, mirroring the pattern used in test_sensitivity_tools.py."""

    def __init__(self):
        self.tools = {}

    def tool(self, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func

        return decorator


def test_register_network_tools():
    from pypowsybl_mcp.tools.network_tools import register_network_tools

    mcp = MockMCP()
    proxies = TTLCache(maxsize=10, ttl=3600)
    register_network_tools(mcp, proxies)

    assert "create_ieee_network" in mcp.tools
    assert "get_network_info" in mcp.tools
    assert "modify_network" in mcp.tools
    assert "get_top_active_power_transit_lines" in mcp.tools


# ---------------------------------------------------------------------------
# create_ieee_network
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_ieee_network_unsupported_type(network_tools, mock_ctx):
    result = await network_tools.create_ieee_network(
        network_type="IEEE9999", network_id="net1", ctx=mock_ctx
    )

    assert "Unsupported network type" in result


@pytest.mark.asyncio
async def test_create_ieee_network_exception(network_tools, mock_ctx):
    with patch("pypowsybl.network.create_ieee14") as mock_create:
        mock_create.side_effect = pp.PyPowsyblError("boom")

        result = await network_tools.create_ieee_network(
            network_type="IEEE14", network_id="net1", ctx=mock_ctx
        )

    assert "Failed to create network: boom" in result


# ---------------------------------------------------------------------------
# switch_network
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_switch_network_not_found(network_tools, mock_ctx):
    result = await network_tools.switch_network(network_id="missing", ctx=mock_ctx)

    assert "not found" in result
    assert "Available networks" in result


@pytest.mark.asyncio
async def test_switch_network_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy._get_network_summary = MagicMock(
        side_effect=pp.PyPowsyblError("summary boom")
    )

    result = await network_tools.switch_network(network_id="net1", ctx=mock_ctx)

    assert "Failed to switch network: summary boom" in result


# ---------------------------------------------------------------------------
# list_networks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_networks_empty(network_tools, mock_ctx):
    result = await network_tools.list_networks(ctx=mock_ctx)

    assert result == "No networks loaded"


@pytest.mark.asyncio
async def test_list_networks_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy._get_network_summary = MagicMock(side_effect=pp.PyPowsyblError("boom"))

    result = await network_tools.list_networks(ctx=mock_ctx)

    assert "Failed to list networks: boom" in result


# ---------------------------------------------------------------------------
# get_network_info
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_network_info_uses_current_network(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_buses.return_value = []
    mock_net.get_lines.return_value = []
    mock_net.get_substations.return_value = []
    mock_net.get_generators.return_value = pd.DataFrame({"target_p": []})
    mock_net.get_loads.return_value = pd.DataFrame({"p0": []})
    mock_net.get_2_windings_transformers.return_value = []
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.get_network_info(ctx=mock_ctx)

    assert '"network_id": "net1"' in result


@pytest.mark.asyncio
async def test_get_network_info_no_network_selected(network_tools, mock_ctx):
    result = await network_tools.get_network_info(ctx=mock_ctx)

    assert "No network specified and no current network selected" in result


@pytest.mark.asyncio
async def test_get_network_info_not_found(network_tools, mock_ctx):
    result = await network_tools.get_network_info(network_id="missing", ctx=mock_ctx)

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_get_network_info_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy._get_network_summary = MagicMock(
        side_effect=pp.PyPowsyblError("summary boom")
    )

    result = await network_tools.get_network_info(network_id="net1", ctx=mock_ctx)

    assert "Failed to get network info: summary boom" in result


# ---------------------------------------------------------------------------
# modify_network
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_modify_network_no_network_selected(network_tools, mock_ctx):
    result = await network_tools.modify_network(
        element_type="load", element_id="l1", parameter="p0", value=1.0, ctx=mock_ctx
    )

    assert "No network specified and no current network selected" in result


@pytest.mark.asyncio
async def test_modify_network_network_not_found(network_tools, mock_ctx):
    result = await network_tools.modify_network(
        element_type="load",
        element_id="l1",
        parameter="p0",
        value=1.0,
        network_id="missing",
        ctx=mock_ctx,
    )

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_modify_network_generator_not_found(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value.index = ["g1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="generator",
        element_id="missing",
        parameter="target_p",
        value=10.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Generator 'missing' not found in network 'net1'" in result


@pytest.mark.asyncio
async def test_modify_network_generator_target_p_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value.index = ["g1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="generator",
        element_id="g1",
        parameter="target_p",
        value=150.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Updated generator 'g1' target_p to 150.0 MW in network 'net1'" in result
    mock_net.update_generators.assert_called_once_with(id=["g1"], target_p=[150.0])


@pytest.mark.asyncio
async def test_modify_network_hvdc_line_max_p_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_hvdc_lines.return_value.index = ["HVDC1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="hvdc_line",
        element_id="HVDC1",
        parameter="max_p",
        value=600.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Updated hvdc_line 'HVDC1' max_p to 600.0 MW in network 'net1'" in result
    mock_net.update_hvdc_lines.assert_called_once_with(id=["HVDC1"], max_p=[600.0])


@pytest.mark.asyncio
async def test_modify_network_generator_target_v_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value.index = ["g1"]
    proxy.networks["net1"] = mock_net
    # Pre-populate cached loadflow results to exercise the invalidation branch.
    proxy.loadflow_results["net1"] = {"converged": True}

    result = await network_tools.modify_network(
        element_type="generator",
        element_id="g1",
        parameter="target_v",
        value=404.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    # pypowsybl takes a generator's target voltage in kV
    assert "Updated generator 'g1' target_v to 404.0 kV" in result
    mock_net.update_generators.assert_called_once_with(id=["g1"], target_v=[404.0])
    assert "net1" not in proxy.loadflow_results


@pytest.mark.asyncio
async def test_modify_network_generator_unsupported_parameter(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value.index = ["g1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="generator",
        element_id="g1",
        parameter="unknown_param",
        value=1.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Unsupported parameter 'unknown_param' for generator" in result


@pytest.mark.asyncio
async def test_modify_network_load_not_found(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_loads.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="load",
        element_id="missing",
        parameter="p0",
        value=1.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Load 'missing' not found in network 'net1'" in result


@pytest.mark.asyncio
async def test_modify_network_load_q0_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_loads.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="load",
        element_id="l1",
        parameter="q0",
        value=5.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Updated load 'l1' q0 to 5.0 MVAr" in result
    mock_net.update_loads.assert_called_once_with(id=["l1"], q0=[5.0])


@pytest.mark.asyncio
async def test_modify_network_load_unsupported_parameter(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_loads.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="load",
        element_id="l1",
        parameter="unknown",
        value=1.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Unsupported parameter 'unknown' for load" in result


@pytest.mark.asyncio
async def test_modify_network_line_not_found(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="line",
        element_id="missing",
        parameter="r",
        value=1.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Line 'missing' not found in network 'net1'" in result


@pytest.mark.asyncio
async def test_modify_network_line_r_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="line",
        element_id="l1",
        parameter="r",
        value=0.5,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Updated line 'l1' resistance to 0.5" in result
    mock_net.update_lines.assert_called_once_with(id=["l1"], r=[0.5])


@pytest.mark.asyncio
async def test_modify_network_line_x_success(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="line",
        element_id="l1",
        parameter="x",
        value=0.15,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Updated line 'l1' reactance to 0.15" in result
    mock_net.update_lines.assert_called_once_with(id=["l1"], x=[0.15])


@pytest.mark.asyncio
async def test_modify_network_line_unsupported_parameter(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="line",
        element_id="l1",
        parameter="unknown",
        value=1.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Unsupported parameter 'unknown' for line" in result


@pytest.mark.asyncio
async def test_modify_network_unsupported_element_type(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()

    result = await network_tools.modify_network(
        element_type="transformer",
        element_id="t1",
        parameter="r",
        value=1.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Unsupported element type 'transformer'" in result


@pytest.mark.asyncio
async def test_modify_network_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value.index = ["g1"]
    mock_net.update_generators.side_effect = pp.PyPowsyblError("update boom")
    proxy.networks["net1"] = mock_net

    result = await network_tools.modify_network(
        element_type="generator",
        element_id="g1",
        parameter="target_p",
        value=1.0,
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Failed to modify network: update boom" in result


# ---------------------------------------------------------------------------
# set_line_status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_line_status_no_network(network_tools, mock_ctx):
    result = await network_tools.set_line_status(
        line_id="l1", active=True, ctx=mock_ctx
    )

    assert "No network specified and no current network selected" in result


@pytest.mark.asyncio
async def test_set_line_status_network_not_found(network_tools, mock_ctx):
    result = await network_tools.set_line_status(
        line_id="l1", active=True, network_id="missing", ctx=mock_ctx
    )

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_set_line_status_line_not_found(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.set_line_status(
        line_id="missing", active=True, network_id="net1", ctx=mock_ctx
    )

    assert "Line or transformer 'missing' not found in network 'net1'" in result


@pytest.mark.asyncio
async def test_set_line_status_clears_loadflow_results(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value.index = ["l1"]
    proxy.networks["net1"] = mock_net
    proxy.loadflow_results["net1"] = {"converged": True}

    result = await network_tools.set_line_status(
        line_id="l1", active=True, network_id="net1", ctx=mock_ctx
    )

    assert "Line 'l1' activated in network 'net1'" in result
    assert "net1" not in proxy.loadflow_results


@pytest.mark.asyncio
async def test_set_line_status_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value.index = ["l1"]
    mock_net.update_lines.side_effect = pp.PyPowsyblError("update boom")
    proxy.networks["net1"] = mock_net

    result = await network_tools.set_line_status(
        line_id="l1", active=True, network_id="net1", ctx=mock_ctx
    )

    assert "Failed to set line status: update boom" in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("create_network", "transformer_id", "ends"),
    [
        # no switch at all, breakers on both sides, three windings
        (pp.network.create_ieee14, "T4-7-1", 2),
        (pp.network.create_four_substations_node_breaker_network, "TWT", 2),
        (
            pp.network.create_micro_grid_be_network,
            "84ed55f4-61f5-4d9d-8755-bba7b877a246",
            3,
        ),
    ],
)
async def test_set_line_status_takes_a_transformer_out_and_back(
    network_tools, mock_ctx, create_network, transformer_id, ends
):
    network = create_network()
    network_tools.get_proxy("test-session").networks["net1"] = network
    network.clone_variant("InitialState", "outage")

    def connected():
        table = (
            network.get_2_windings_transformers()
            if ends == 2
            else network.get_3_windings_transformers()
        )
        row = table.loc[transformer_id]
        return [bool(row[f"connected{end}"]) for end in range(1, ends + 1)]

    async def set_status(active):
        return await network_tools.set_line_status(
            line_id=transformer_id, active=active, network_id="net1", ctx=mock_ctx
        )

    network.set_working_variant("outage")
    assert await set_status(False) == (
        f"Transformer '{transformer_id}' deactivated in network 'net1'"
    )
    assert connected() == [False] * ends

    # The outage belongs to its variant only.
    network.set_working_variant("InitialState")
    assert connected() == [True] * ends

    network.set_working_variant("outage")
    assert await set_status(True) == (
        f"Transformer '{transformer_id}' activated in network 'net1'"
    )
    assert connected() == [True] * ends


# ---------------------------------------------------------------------------
# set_switch_status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_switch_status_network_not_found(network_tools, mock_ctx):
    result = await network_tools.set_switch_status(
        switch_id="sw1", open=True, network_id="missing", ctx=mock_ctx
    )

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_set_switch_status_clears_loadflow_results(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_switches.return_value.index = ["sw1"]
    proxy.networks["net1"] = mock_net
    proxy.loadflow_results["net1"] = {"converged": True}

    result = await network_tools.set_switch_status(
        switch_id="sw1", open=True, network_id="net1", ctx=mock_ctx
    )

    assert "Switch 'sw1' opened in network 'net1'" in result
    assert "net1" not in proxy.loadflow_results


@pytest.mark.asyncio
async def test_set_switch_status_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_switches.return_value.index = ["sw1"]
    mock_net.update_switches.side_effect = pp.PyPowsyblError("update boom")
    proxy.networks["net1"] = mock_net

    result = await network_tools.set_switch_status(
        switch_id="sw1", open=True, network_id="net1", ctx=mock_ctx
    )

    assert "Failed to set switch status: update boom" in result


# ---------------------------------------------------------------------------
# set_tap_position
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_tap_position_no_network(network_tools, mock_ctx):
    result = await network_tools.set_tap_position(
        transformer_id="TWT", tap_position=1, ctx=mock_ctx
    )

    assert "No network specified and no current network selected" in result


@pytest.mark.asyncio
async def test_set_tap_position_network_not_found(network_tools, mock_ctx):
    result = await network_tools.set_tap_position(
        transformer_id="TWT", tap_position=1, network_id="missing", ctx=mock_ctx
    )

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_set_tap_position_unsupported_tap_changer_type(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()

    result = await network_tools.set_tap_position(
        transformer_id="TWT",
        tap_position=1,
        tap_changer_type="banana",
        network_id="net1",
        ctx=mock_ctx,
    )

    assert "Unsupported tap_changer_type 'banana'" in result


@pytest.mark.asyncio
async def test_set_tap_position_3wt_wrong_side(network_tools, mock_ctx):
    import pypowsybl as pp

    tid = "84ed55f4-61f5-4d9d-8755-bba7b877a246"
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = pp.network.create_micro_grid_be_network()
    proxy.current_network_id = "net1"

    result = await network_tools.set_tap_position(
        transformer_id=tid, tap_position=20, side="THREE", ctx=mock_ctx
    )

    assert "has no ratio tap changer on side 'THREE'" in result


@pytest.mark.asyncio
async def test_set_tap_position_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_ratio_tap_changers.side_effect = pp.PyPowsyblError("tap boom")
    proxy.networks["net1"] = mock_net

    result = await network_tools.set_tap_position(
        transformer_id="TWT", tap_position=1, network_id="net1", ctx=mock_ctx
    )

    assert "Failed to set tap position: tap boom" in result


# ---------------------------------------------------------------------------
# remove_network
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_remove_network_not_found(network_tools, mock_ctx):
    result = await network_tools.remove_network(network_id="missing", ctx=mock_ctx)

    assert result == "Network 'missing' not found"


@pytest.mark.asyncio
async def test_remove_network_switches_to_remaining(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net1 = MagicMock()
    mock_net2 = MagicMock()
    proxy.networks["net1"] = mock_net1
    proxy.networks["net2"] = mock_net2
    proxy.current_network_id = "net1"
    proxy.current_network = mock_net1
    proxy.loadflow_results["net1"] = {"converged": True}

    result = await network_tools.remove_network(network_id="net1", ctx=mock_ctx)

    assert "Removed network 'net1'" in result
    assert proxy.current_network_id == "net2"
    assert proxy.current_network == mock_net2
    assert "net1" not in proxy.loadflow_results


@pytest.mark.asyncio
async def test_remove_network_clears_current_when_last(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net1 = MagicMock()
    proxy.networks["net1"] = mock_net1
    proxy.current_network_id = "net1"
    proxy.current_network = mock_net1

    result = await network_tools.remove_network(network_id="net1", ctx=mock_ctx)

    assert "Removed network 'net1'" in result
    assert proxy.current_network_id is None
    assert proxy.current_network is None


@pytest.mark.asyncio
async def test_remove_network_exception(network_tools, mock_ctx):
    class RaisingDict(dict):
        def __delitem__(self, key):
            raise pp.PyPowsyblError("delete boom")

    proxy = network_tools.get_proxy("test-session")
    proxy.networks = RaisingDict({"net1": MagicMock()})

    result = await network_tools.remove_network(network_id="net1", ctx=mock_ctx)

    assert "Failed to remove network: delete boom" in result


# ---------------------------------------------------------------------------
# clone_variant / set_working_variant / get_working_variant / list_variants /
# remove_variant: no-current-network and exception branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_clone_variant_no_network(network_tools, mock_ctx):
    result = await network_tools.clone_variant(variant_id="v1", ctx=mock_ctx)

    assert result == "No network currently loaded."


@pytest.mark.asyncio
async def test_clone_variant_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.clone_variant.side_effect = pp.PyPowsyblError("clone boom")
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.clone_variant(variant_id="v1", ctx=mock_ctx)

    assert "Failed to clone variant: clone boom" in result


@pytest.mark.asyncio
async def test_set_working_variant_no_network(network_tools, mock_ctx):
    result = await network_tools.set_working_variant(variant_id="v1", ctx=mock_ctx)

    assert result == "No network currently loaded."


@pytest.mark.asyncio
async def test_set_working_variant_clears_loadflow_results(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"
    proxy.loadflow_results["net1"] = {"converged": True}

    result = await network_tools.set_working_variant(variant_id="v1", ctx=mock_ctx)

    assert "Switched to variant 'v1'" in result
    assert "net1" not in proxy.loadflow_results


@pytest.mark.asyncio
async def test_set_working_variant_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.set_working_variant.side_effect = pp.PyPowsyblError("switch boom")
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.set_working_variant(variant_id="v1", ctx=mock_ctx)

    assert "Failed to set working variant: switch boom" in result


@pytest.mark.asyncio
async def test_get_working_variant_no_network(network_tools, mock_ctx):
    result = await network_tools.get_working_variant(ctx=mock_ctx)

    assert result == "No network currently loaded."


@pytest.mark.asyncio
async def test_get_working_variant_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_working_variant_id.side_effect = pp.PyPowsyblError("get boom")
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.get_working_variant(ctx=mock_ctx)

    assert "Failed to get working variant: get boom" in result


@pytest.mark.asyncio
async def test_list_variants_no_network(network_tools, mock_ctx):
    result = await network_tools.list_variants(ctx=mock_ctx)

    assert result == "No network currently loaded."


@pytest.mark.asyncio
async def test_list_variants_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.side_effect = pp.PyPowsyblError("list boom")
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.list_variants(ctx=mock_ctx)

    assert "Failed to list variants: list boom" in result


@pytest.mark.asyncio
async def test_remove_variant_no_network(network_tools, mock_ctx):
    result = await network_tools.remove_variant(variant_id="v1", ctx=mock_ctx)

    assert result == "No network currently loaded."


@pytest.mark.asyncio
async def test_remove_variant_initial_state_rejected(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()
    proxy.current_network_id = "net1"

    result = await network_tools.remove_variant(variant_id="InitialState", ctx=mock_ctx)

    assert result == "The 'InitialState' variant cannot be removed."


@pytest.mark.asyncio
async def test_remove_variant_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.remove_variant.side_effect = pp.PyPowsyblError("remove boom")
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.remove_variant(variant_id="v1", ctx=mock_ctx)

    assert "Failed to remove variant: remove boom" in result


# ---------------------------------------------------------------------------
# check_voltage_violations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_check_voltage_violations_uses_current_network(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_buses.return_value = pd.DataFrame(
        {"v_mag": [1.0], "name": ["b1"]}, index=["b1"]
    )
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.check_voltage_violations(ctx=mock_ctx)

    data = json.loads(result)
    assert data["success"] is True
    assert data["network_id"] == "net1"


@pytest.mark.asyncio
async def test_check_voltage_violations_no_network_selected(network_tools, mock_ctx):
    result = await network_tools.check_voltage_violations(ctx=mock_ctx)

    data = json.loads(result)
    assert data["success"] is False
    assert "No network specified" in data["error"]


@pytest.mark.asyncio
async def test_check_voltage_violations_network_not_found(network_tools, mock_ctx):
    result = await network_tools.check_voltage_violations(
        network_id="missing", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "Network 'missing' not found" in data["error"]


@pytest.mark.asyncio
async def test_check_voltage_violations_runs_loadflow_when_missing(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_buses.return_value = pd.DataFrame(
        {"v_mag": [1.0], "name": ["b1"]}, index=["b1"]
    )
    proxy.networks["net1"] = mock_net

    mock_res = MagicMock()
    mock_res.status.name = "CONVERGED"
    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac", return_value=[mock_res]
    ) as mock_run:
        result = await network_tools.check_voltage_violations(
            network_id="net1", ctx=mock_ctx
        )

    # Now solved with the session's parameters/provider, not library defaults.
    mock_run.assert_called_once_with(
        mock_net, proxy.lf_params, provider=proxy.lf_provider
    )
    data = json.loads(result)
    assert data["success"] is True
    assert data["loadflow_executed"] is True
    assert "net1" in proxy.loadflow_results


@pytest.mark.asyncio
async def test_check_voltage_violations_loadflow_not_converged(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_buses.return_value = pd.DataFrame(
        {"v_mag": [1.0], "name": ["b1"]}, index=["b1"]
    )
    proxy.networks["net1"] = mock_net

    mock_res = MagicMock()
    mock_res.status.name = "FAILED"
    mock_res.connected_component_num = 0
    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac", return_value=[mock_res]
    ):
        result = await network_tools.check_voltage_violations(
            network_id="net1", ctx=mock_ctx
        )

    data = json.loads(result)
    assert data["success"] is False
    assert data["loadflow_converged"] is False
    assert data["failed_components"] == [{"component_num": 0, "status": "FAILED"}]
    assert "net1" not in proxy.loadflow_results


@pytest.mark.asyncio
async def test_check_voltage_violations_invalid_cursor(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_buses.return_value = pd.DataFrame(
        {"v_mag": [1.0], "name": ["b1"]}, index=["b1"]
    )
    proxy.loadflow_results["net1"] = {"converged": True}
    proxy.networks["net1"] = mock_net

    result = await network_tools.check_voltage_violations(
        network_id="net1", limit=10, cursor="not-a-number", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "Invalid cursor" in data["error"]


@pytest.mark.asyncio
async def test_check_voltage_violations_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    proxy.networks["net1"] = mock_net

    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac",
        side_effect=pp.PyPowsyblError("lf boom"),
    ):
        result = await network_tools.check_voltage_violations(
            network_id="net1", ctx=mock_ctx
        )

    data = json.loads(result)
    assert data["success"] is False
    assert data["network_id"] == "net1"
    assert "lf boom" in data["error"]


# ---------------------------------------------------------------------------
# get_network_element_data: not-found / validation branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_network_element_data_uses_current_network(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame({"p": [1.0]}, index=["g1"])
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.get_network_element_data(
        element_type="generator", ctx=mock_ctx
    )

    assert "g1" in result


@pytest.mark.asyncio
async def test_get_network_element_data_no_network_selected(network_tools, mock_ctx):
    result = await network_tools.get_network_element_data(
        element_type="generator", ctx=mock_ctx
    )

    assert "No network specified and no current network selected" in result


@pytest.mark.asyncio
async def test_get_network_element_data_network_not_found(network_tools, mock_ctx):
    result = await network_tools.get_network_element_data(
        network_id="missing", element_type="generator", ctx=mock_ctx
    )

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_get_network_element_data_element_type_required(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()

    result = await network_tools.get_network_element_data(
        network_id="net1", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is False
    assert data["error"] == "Element type is required"


@pytest.mark.asyncio
async def test_get_network_element_data_variant_not_found(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        variant_id="Bogus",
        element_type="generator",
        ctx=mock_ctx,
    )

    assert "Variant 'Bogus' not found in network 'net1'" in result


@pytest.mark.asyncio
async def test_get_network_element_data_invalid_element_type(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="not_a_type", ctx=mock_ctx
    )

    assert "Invalid element type 'not_a_type'" in result


@pytest.mark.asyncio
async def test_get_network_element_data_method_not_available(network_tools, mock_ctx):
    mock_net = MagicMock(
        spec=["get_variant_ids", "set_working_variant", "get_working_variant_id"]
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_working_variant_id.return_value = "InitialState"
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="static_var_compensator", ctx=mock_ctx
    )

    assert "not available for this network" in result


@pytest.mark.asyncio
async def test_get_network_element_data_loading_limits_failure_is_tolerated(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"i1": [10.0], "i2": [-10.0]}, index=["l1"]
    )
    mock_net.get_loading_limits.side_effect = pp.PyPowsyblError("limits boom")
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="line", ctx=mock_ctx
    )

    assert "l1" in result


@pytest.mark.asyncio
async def test_get_network_element_data_tap_changer_failures_are_tolerated(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_2_windings_transformers.return_value = pd.DataFrame(
        {"r": [1.0]}, index=["t1"]
    )
    mock_net.get_ratio_tap_changers.side_effect = pp.PyPowsyblError("ratio boom")
    mock_net.get_phase_tap_changers.side_effect = pp.PyPowsyblError("phase boom")
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="two_windings_transformer", ctx=mock_ctx
    )

    assert "t1" in result


def _variant_aware_network(getter_name, frames_by_variant):
    """A MagicMock network whose getter returns a frame per working variant."""
    net = MagicMock()
    net.get_variant_ids.return_value = list(frames_by_variant)
    state = {"current": next(iter(frames_by_variant))}
    net.get_working_variant_id.side_effect = lambda: state["current"]
    net.set_working_variant.side_effect = lambda v: state.update(current=v)
    getattr(net, getter_name).side_effect = lambda: frames_by_variant[state["current"]]
    return net, state


@pytest.mark.asyncio
async def test_compare_variants_variant_not_found(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_working_variant_id.return_value = "InitialState"
    mock_net.get_generators.return_value = pd.DataFrame({"p": [1.0]}, index=["g1"])
    proxy.networks["net1"] = mock_net

    result = await network_tools.compare_variants(
        network_id="net1",
        element_type="generator",
        variant_b="missing_variant",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "Variant 'missing_variant' not found" in data["error"]


@pytest.mark.asyncio
async def test_compare_variants_detects_a_changed_cell(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net, _ = _variant_aware_network(
        "get_generators",
        {
            "InitialState": pd.DataFrame({"target_p": [100.0]}, index=["g1"]),
            "v2": pd.DataFrame({"target_p": [150.0]}, index=["g1"]),
        },
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.compare_variants(
        network_id="net1",
        element_type="generator",
        variant_a="InitialState",
        variant_b="v2",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is True
    assert data["counts"] == {
        "total": 1,
        "scoped": 1,
        "common": 1,
        "added": 0,
        "removed": 0,
        "changed": 1,
    }
    assert data["changed"] == [
        {"id": "g1", "changes": {"target_p": {"a": 100.0, "b": 150.0}}}
    ]
    # the working variant is restored after the call
    mock_net.set_working_variant.assert_called_with("InitialState")


@pytest.mark.asyncio
async def test_compare_variants_keeps_bool_and_int_types(network_tools, mock_ctx):
    # DataFrame.at yields numpy scalars; the diff must emit real JSON bool/int,
    # not "False" / "3" via json.dumps(default=str).
    proxy = network_tools.get_proxy("test-session")
    mock_net, _ = _variant_aware_network(
        "get_generators",
        {
            "InitialState": pd.DataFrame(
                {"connected": [True], "tap": [3]}, index=["g1"]
            ),
            "v2": pd.DataFrame({"connected": [False], "tap": [5]}, index=["g1"]),
        },
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.compare_variants(
        network_id="net1",
        element_type="generator",
        variant_a="InitialState",
        variant_b="v2",
        ctx=mock_ctx,
    )

    changes = json.loads(result)["changed"][0]["changes"]
    # Real JSON booleans, not the strings "True" / "False".
    assert changes["connected"]["a"] is True
    assert changes["connected"]["b"] is False
    # Real JSON ints, not "3" / "5". bool is a subclass of int in Python, so the
    # not-bool guard keeps the check honest.
    a_tap = changes["tap"]["a"]
    assert isinstance(a_tap, int) and not isinstance(a_tap, bool)
    assert changes["tap"]["a"] == 3
    assert changes["tap"]["b"] == 5


@pytest.mark.asyncio
async def test_compare_variants_tolerance_suppresses_float_noise(
    network_tools, mock_ctx
):
    # p1 moves by solver noise (1e-9); connected flips and tap moves for real.
    proxy = network_tools.get_proxy("test-session")
    mock_net, _ = _variant_aware_network(
        "get_generators",
        {
            "InitialState": pd.DataFrame(
                {"connected": [True], "tap": [3], "p1": [100.0]}, index=["g1"]
            ),
            "v2": pd.DataFrame(
                {"connected": [False], "tap": [5], "p1": [100.0 + 1e-9]}, index=["g1"]
            ),
        },
    )
    proxy.networks["net1"] = mock_net

    async def run(**kw):
        return json.loads(
            await network_tools.compare_variants(
                network_id="net1",
                element_type="generator",
                variant_a="InitialState",
                variant_b="v2",
                ctx=mock_ctx,
                **kw,
            )
        )

    # Opting out of the tolerance (rtol=0) shows the float noise as a change.
    exact = await run(rtol=0.0, atol=0.0)
    assert set(exact["changed"][0]["changes"]) == {"connected", "tap", "p1"}

    # The default (rtol=1e-4) suppresses the load-flow noise, while the real
    # bool/int changes stay (the tolerance only touches float columns).
    default = await run()
    assert set(default["changed"][0]["changes"]) == {"connected", "tap"}


@pytest.mark.asyncio
async def test_compare_variants_column_types_dtype_lens(network_tools, mock_ctx):
    # connected (bool), tap (int), p1 (float), name (object); all change.
    proxy = network_tools.get_proxy("test-session")
    mock_net, _ = _variant_aware_network(
        "get_generators",
        {
            "InitialState": pd.DataFrame(
                {"connected": [True], "tap": [3], "p1": [100.0], "name": ["x"]},
                index=["g1"],
            ),
            "v2": pd.DataFrame(
                {"connected": [False], "tap": [5], "p1": [150.0], "name": ["y"]},
                index=["g1"],
            ),
        },
    )
    proxy.networks["net1"] = mock_net

    async def changed_cols(**kw):
        data = json.loads(
            await network_tools.compare_variants(
                network_id="net1",
                element_type="generator",
                variant_a="InitialState",
                variant_b="v2",
                ctx=mock_ctx,
                **kw,
            )
        )
        return set(data["changed"][0]["changes"])

    assert await changed_cols() == {"connected", "tap", "p1", "name"}  # default both
    # numeric = int/float only (tap, p1); bool is NOT numeric here.
    assert await changed_cols(column_types="numeric") == {"tap", "p1"}
    # non_numeric = bool + object (connected, name).
    assert await changed_cols(column_types="non_numeric") == {"connected", "name"}


@pytest.mark.asyncio
async def test_compare_variants_both_nan_is_not_a_change(network_tools, mock_ctx):
    # q1 is NaN in both variants (not a change); p1 goes value -> NaN (a change).
    proxy = network_tools.get_proxy("test-session")
    mock_net, _ = _variant_aware_network(
        "get_generators",
        {
            "InitialState": pd.DataFrame(
                {"p1": [5.0], "q1": [float("nan")]}, index=["g1"]
            ),
            "v2": pd.DataFrame(
                {"p1": [float("nan")], "q1": [float("nan")]}, index=["g1"]
            ),
        },
    )
    proxy.networks["net1"] = mock_net

    data = json.loads(
        await network_tools.compare_variants(
            network_id="net1",
            element_type="generator",
            variant_a="InitialState",
            variant_b="v2",
            ctx=mock_ctx,
        )
    )

    changes = data["changed"][0]["changes"]
    assert set(changes) == {"p1"}  # q1 both-NaN is not reported
    assert changes["p1"]["a"] == 5.0
    assert changes["p1"]["b"] is None  # NaN -> null, not a NaN token


@pytest.mark.asyncio
async def test_compare_variants_warns_on_unknown_requested_column(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net, _ = _variant_aware_network(
        "get_generators",
        {
            "InitialState": pd.DataFrame({"connected": [True]}, index=["g1"]),
            "v2": pd.DataFrame({"connected": [False]}, index=["g1"]),
        },
    )
    proxy.networks["net1"] = mock_net

    data = json.loads(
        await network_tools.compare_variants(
            network_id="net1",
            element_type="generator",
            variant_a="InitialState",
            variant_b="v2",
            columns=["connected", "ghost"],
            ctx=mock_ctx,
        )
    )

    # The real column is still diffed; the unknown one is reported, not dropped silently.
    assert set(data["changed"][0]["changes"]) == {"connected"}
    assert "ghost" in data["warning"]


@pytest.mark.asyncio
async def test_compare_variants_rejects_bad_column_types_and_tolerance(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState", "v2"]
    proxy.networks["net1"] = mock_net

    bad_type = json.loads(
        await network_tools.compare_variants(
            network_id="net1",
            element_type="generator",
            variant_b="v2",
            column_types="weird",
            ctx=mock_ctx,
        )
    )
    assert bad_type["success"] is False
    assert "column_types" in bad_type["error"]

    bad_atol = json.loads(
        await network_tools.compare_variants(
            network_id="net1",
            element_type="generator",
            variant_b="v2",
            atol=-1.0,
            ctx=mock_ctx,
        )
    )
    assert bad_atol["success"] is False
    assert ">= 0" in bad_atol["error"]


@pytest.mark.asyncio
async def test_compare_variants_requires_variant_b(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.compare_variants(
        network_id="net1", element_type="generator", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "variant_b is required" in data["error"]


@pytest.mark.asyncio
async def test_compare_variants_rejects_bus(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState", "v2"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.compare_variants(
        network_id="net1", element_type="bus", variant_b="v2", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "cannot diff 'bus'" in data["error"]


@pytest.mark.asyncio
async def test_compare_variants_rejects_state_scope_field(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState", "v2"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.compare_variants(
        network_id="net1",
        element_type="line",
        variant_b="v2",
        conditions=[{"field": "p1", "op": ">", "value": 0}],
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "variant-independent" in data["error"]
    assert "p1" in data["error"]


@pytest.mark.asyncio
async def test_compare_variants_rejects_too_deep_conditions(network_tools, mock_ctx):
    """A pathologically nested predicate is a friendly error, not a RecursionError."""
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState", "v2"]
    proxy.networks["net1"] = mock_net

    node = {"field": "nominal_v", "op": ">", "value": 0}
    for _ in range(2000):
        node = {"all": [node]}

    result = await network_tools.compare_variants(
        network_id="net1",
        element_type="line",
        variant_b="v2",
        conditions=node,
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "nested too deep" in data["error"]


@pytest.mark.asyncio
async def test_compare_variants_outage_is_changed_not_removed(network_tools, mock_ctx):
    """Disconnecting an element in B shows in `changed`, never as `removed`."""
    proxy = network_tools.get_proxy("test-session")
    mock_net, _ = _variant_aware_network(
        "get_lines",
        {
            "InitialState": pd.DataFrame(
                {
                    "connected2": [True, True],
                    "voltage_level1_id": ["VL1", "VL2"],
                    "voltage_level2_id": ["VL1", "VL2"],
                },
                index=["L1", "L2"],
            ),
            "outage": pd.DataFrame(
                {
                    "connected2": [True, False],
                    "voltage_level1_id": ["VL1", "VL2"],
                    "voltage_level2_id": ["VL1", "VL2"],
                },
                index=["L1", "L2"],
            ),
        },
    )
    mock_net.get_loading_limits.return_value = pd.DataFrame()
    mock_net.get_voltage_levels.return_value = pd.DataFrame(
        {"substation_id": ["S1", "S2"], "nominal_v": [400.0, 225.0]},
        index=["VL1", "VL2"],
    )
    mock_net.get_substations.return_value = pd.DataFrame(
        {"country": ["FR", "FR"]}, index=["S1", "S2"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.compare_variants(
        network_id="net1",
        element_type="line",
        variant_a="InitialState",
        variant_b="outage",
        conditions=[{"field": "country1", "op": "==", "value": "FR"}],
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is True
    assert data["counts"]["removed"] == 0
    assert data["counts"]["added"] == 0
    assert [c["id"] for c in data["changed"]] == ["L2"]


@pytest.mark.asyncio
async def test_get_network_element_data_filter_pagination_invalid_cursor(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame(
        {"p": [10.0, 95.0], "max_p": [100.0, 100.0]}, index=["g0", "g1"]
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="generator",
        conditions=[{"field": "loading_percent", "op": ">", "value": 0}],
        cursor="bogus-cursor",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "Invalid cursor" in data["error"]


@pytest.mark.asyncio
async def test_get_network_element_data_list_pagination_invalid_cursor(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_generators.return_value = pd.DataFrame({"p": [1.0]}, index=["g1"])
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="generator",
        cursor="bogus-cursor",
        limit=1,
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "Invalid cursor" in data["error"]


@pytest.mark.asyncio
async def test_get_network_element_data_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_generators.side_effect = pp.PyPowsyblError("data boom")
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="generator", ctx=mock_ctx
    )

    assert "Failed to get network element data: data boom" in result


# ---------------------------------------------------------------------------
# get_network_element_data(get_only_ids=True): not-found / validation branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_only_ids_uses_current_network(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_elements_ids.return_value = ["g1"]
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.get_network_element_data(
        element_type="generator", get_only_ids=True, ctx=mock_ctx
    )

    assert "g1" in result


@pytest.mark.asyncio
async def test_get_only_ids_no_network_selected(network_tools, mock_ctx):
    result = await network_tools.get_network_element_data(
        element_type="generator", get_only_ids=True, ctx=mock_ctx
    )

    assert "No network specified and no current network selected" in result


@pytest.mark.asyncio
async def test_get_only_ids_network_not_found(network_tools, mock_ctx):
    result = await network_tools.get_network_element_data(
        network_id="missing", element_type="generator", get_only_ids=True, ctx=mock_ctx
    )

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_get_only_ids_element_type_required(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = MagicMock()

    result = await network_tools.get_network_element_data(
        network_id="net1", get_only_ids=True, ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["success"] is False
    assert data["error"] == "Element type is required"


@pytest.mark.asyncio
async def test_get_only_ids_method_not_available(network_tools, mock_ctx):
    # Has the variant API but not the element getter, so validation passes and
    # the missing-getter branch is reached.
    mock_net = MagicMock(
        spec=["get_variant_ids", "set_working_variant", "get_working_variant_id"]
    )
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_working_variant_id.return_value = "InitialState"
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="switch", get_only_ids=True, ctx=mock_ctx
    )

    assert "not available for this network" in result


@pytest.mark.asyncio
async def test_get_only_ids_invalid_element_type(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="not_a_type", get_only_ids=True, ctx=mock_ctx
    )

    assert "Invalid element type 'not_a_type'" in result


@pytest.mark.asyncio
async def test_get_only_ids_invalid_cursor(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_elements_ids.return_value = ["g1", "g2"]
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1",
        element_type="generator",
        get_only_ids=True,
        limit=1,
        cursor="bogus-cursor",
        ctx=mock_ctx,
    )

    data = json.loads(result)
    assert data["success"] is False
    assert "Invalid cursor" in data["error"]


@pytest.mark.asyncio
async def test_get_only_ids_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_variant_ids.return_value = ["InitialState"]
    mock_net.get_elements_ids.side_effect = pp.PyPowsyblError("ids boom")
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_network_element_data(
        network_id="net1", element_type="generator", get_only_ids=True, ctx=mock_ctx
    )

    assert "Failed to get network element data: ids boom" in result


# ---------------------------------------------------------------------------
# get_top_active_power_transit_lines
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_uses_current_network(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [10.0], "p2": [-10.0], "name": ["l1"]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net
    proxy.current_network_id = "net1"

    result = await network_tools.get_top_active_power_transit_lines(ctx=mock_ctx)

    data = json.loads(result)
    assert data["network_id"] == "net1"


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_no_network_selected(
    network_tools, mock_ctx
):
    result = await network_tools.get_top_active_power_transit_lines(ctx=mock_ctx)

    assert "No network specified and no current network selected" in result


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_network_not_found(
    network_tools, mock_ctx
):
    result = await network_tools.get_top_active_power_transit_lines(
        network_id="missing", ctx=mock_ctx
    )

    assert "Network 'missing' not found" in result


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_k_none_defaults_to_10(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [10.0], "p2": [-10.0]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", k=None, ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["k"] == 10


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_k_non_numeric_defaults_to_10(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [10.0], "p2": [-10.0]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", k="not-a-number", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["k"] == 10


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_negative_k_clamped_to_zero(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [10.0], "p2": [-10.0]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", k=-5, ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["k"] == 0
    assert data["elements"] == []


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_k_capped_at_50(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    n = 60
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [float(i) for i in range(n)], "p2": [-float(i) for i in range(n)]},
        index=[f"l{i}" for i in range(n)],
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", k=1000, ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["k"] == 50
    assert len(data["elements"]) == 50


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_unsupported_flow_side(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [10.0], "p2": [-10.0]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", flow_side="sideways", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["flow_side"] == "from (p1)"


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_solves_with_session_params(
    network_tools, mock_ctx
):
    # The tool now solves a fresh AC load flow on every call, with the session's
    # parameters/provider, then reads the lines once.
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_working_variant_id.return_value = "InitialState"
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [42.0], "p2": [-42.0]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net

    mock_res = MagicMock()
    mock_res.status.name = "CONVERGED"
    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac", return_value=[mock_res]
    ) as mock_run:
        result = await network_tools.get_top_active_power_transit_lines(
            network_id="net1", ctx=mock_ctx
        )

    mock_run.assert_called_once_with(
        mock_net, proxy.lf_params, provider=proxy.lf_provider
    )
    data = json.loads(result)
    assert data["elements"][0]["active_power_mw"] == 42.0


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_reports_loadflow_error(
    network_tools, mock_ctx
):
    # A load flow that errors is now reported, not tolerated.
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_working_variant_id.return_value = "InitialState"
    mock_net.get_lines.return_value = pd.DataFrame({"other": [1.0]}, index=["l1"])
    proxy.networks["net1"] = mock_net

    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac",
        side_effect=pp.PyPowsyblError("lf boom"),
    ):
        result = await network_tools.get_top_active_power_transit_lines(
            network_id="net1", ctx=mock_ctx
        )

    assert "Failed to compute top active power transit lines" in result
    assert "lf boom" in result


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_loadflow_not_converged(
    network_tools, mock_ctx
):
    """Regression (issue #7, bug #12): a non-converged loadflow must be reported.

    run_ac returns normally when it fails to converge, leaving p1/p2 as NaN, so
    the ranking was previously computed and returned on meaningless scores.
    """
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame({"other": [1.0]}, index=["l1"])
    proxy.networks["net1"] = mock_net

    mock_res = MagicMock()
    mock_res.status.name = "MAX_ITERATION_REACHED"
    mock_res.connected_component_num = 0
    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac", return_value=[mock_res]
    ):
        result = await network_tools.get_top_active_power_transit_lines(
            network_id="net1", ctx=mock_ctx
        )

    data = json.loads(result)
    assert data["success"] is False
    assert data["loadflow_converged"] is False
    assert data["failed_components"] == [
        {"component_num": 0, "status": "MAX_ITERATION_REACHED"}
    ]
    assert "elements" not in data


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_partial_convergence_is_failure(
    network_tools, mock_ctx
):
    """Regression (issue #7, bug #12): one non-converged component is enough.

    A network split across several connected components can converge on some
    and not others; only the failing ones are named.
    """
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame({"other": [1.0]}, index=["l1"])
    proxy.networks["net1"] = mock_net

    converged = MagicMock()
    converged.status.name = "CONVERGED"
    converged.connected_component_num = 0
    diverged = MagicMock()
    diverged.status.name = "SOLVER_FAILED"
    diverged.connected_component_num = 1

    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac",
        return_value=[converged, diverged],
    ):
        result = await network_tools.get_top_active_power_transit_lines(
            network_id="net1", ctx=mock_ctx
        )

    data = json.loads(result)
    assert data["success"] is False
    assert data["failed_components"] == [
        {"component_num": 1, "status": "SOLVER_FAILED"}
    ]


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_converged_produces_ranking(
    network_tools, mock_ctx
):
    """A genuinely converged loadflow must still produce the ranking.

    The existing "runs loadflow when missing" test mocks run_ac with a bare
    MagicMock, which iterates empty and so passes the convergence check
    vacuously; this pins the happy path with a real CONVERGED status.
    """
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_working_variant_id.return_value = "InitialState"
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [42.0], "p2": [-42.0]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net

    mock_res = MagicMock()
    mock_res.status.name = "CONVERGED"
    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac", return_value=[mock_res]
    ):
        result = await network_tools.get_top_active_power_transit_lines(
            network_id="net1", ctx=mock_ctx
        )

    data = json.loads(result)
    assert data["elements"][0]["active_power_mw"] == 42.0


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_all_nan_scores_rejected(
    network_tools, mock_ctx
):
    """Regression (issue #7, bug #12): an all-NaN column is not a ranking.

    The column can be present and still hold nothing usable, for instance when
    run_ac raised. Ranking on NaN emitted a bare NaN literal, which a strict
    JSON client cannot parse.
    """
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_working_variant_id.return_value = "InitialState"
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [float("nan"), float("nan")], "p2": [float("nan"), float("nan")]},
        index=["l1", "l2"],
    )
    proxy.networks["net1"] = mock_net

    # The solve converges (autouse fake), but p1 is all-NaN -> not a ranking.
    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", ctx=mock_ctx
    )

    assert "NaN" not in result
    data = json.loads(result)
    assert data["success"] is False
    assert "no usable" in data["error"]


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_missing_name_and_bus_columns(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    # No 'name', 'bus1_id', 'bus2_id' columns present.
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [10.0], "p2": [-10.0]}, index=["l1"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["elements"][0]["name"] is None
    assert data["elements"][0]["from_bus_id"] is None
    assert data["elements"][0]["to_bus_id"] is None


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_k_zero_returns_no_elements(
    network_tools, mock_ctx
):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.return_value = pd.DataFrame(
        {"p1": [10.0, 20.0], "p2": [-10.0, -20.0]}, index=["l1", "l2"]
    )
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", k=0, ctx=mock_ctx
    )

    data = json.loads(result)
    assert data["elements"] == []


@pytest.mark.asyncio
async def test_get_top_active_power_transit_lines_exception(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    mock_net = MagicMock()
    mock_net.get_lines.side_effect = pp.PyPowsyblError("lines boom")
    proxy.networks["net1"] = mock_net

    result = await network_tools.get_top_active_power_transit_lines(
        network_id="net1", ctx=mock_ctx
    )

    assert "Failed to compute top active power transit lines: lines boom" in result


# --- check_current_violations ----------------------------------------------


def _current_network():
    """A network with one overloaded line (150%), one healthy (50%), one
    overloaded 2WT (150%), and one healthy 3WT (25%), on voltage levels
    VL1=400 kV, VL2=225 kV and VL3=90 kV."""
    net = MagicMock()
    net.get_variant_ids.return_value = ["InitialState"]
    net.get_working_variant_id.return_value = "InitialState"
    net.get_lines.return_value = pd.DataFrame(
        {
            "i1": [150.0, 50.0],
            "i2": [-150.0, -50.0],
            # L1 is an interconnector VL1(S1, FR/PARIS) x VL2(S2, ES): its higher
            # side is still 400 kV, so band tests are unchanged, but it lets the
            # geo tests exercise ANY-side matching.
            "voltage_level1_id": ["VL1", "VL2"],
            "voltage_level2_id": ["VL2", "VL2"],
        },
        index=["L1", "L2"],
    )
    net.get_2_windings_transformers.return_value = pd.DataFrame(
        {
            "i1": [300.0],
            "i2": [-300.0],
            "voltage_level1_id": ["VL1"],
            "voltage_level2_id": ["VL1"],
        },
        index=["T1"],
    )
    # A healthy 3WT (25%): swept by default, but never a violation — proves the
    # sweep handles a real three-winding table without crashing or false-flagging.
    net.get_3_windings_transformers.return_value = pd.DataFrame(
        {
            "i1": [100.0],
            "i2": [100.0],
            "i3": [100.0],
            "voltage_level1_id": ["VL1"],
            "voltage_level2_id": ["VL2"],
            "voltage_level3_id": ["VL3"],
            "rated_u1": [400.0],
            "rated_u2": [225.0],
            "rated_u3": [90.0],
        },
        index=["T3"],
    )
    net.get_loading_limits.return_value = pd.DataFrame(
        {
            "element_id": ["L1", "L2", "T1", "T3", "T3", "T3"],
            "side": ["ONE", "ONE", "ONE", "ONE", "TWO", "THREE"],
            "type": ["CURRENT"] * 6,
            "acceptable_duration": [-1] * 6,
            "value": [100.0, 100.0, 200.0, 400.0, 400.0, 400.0],
        }
    )
    net.get_voltage_levels.return_value = pd.DataFrame(
        {"substation_id": ["S1", "S2", "S2"], "nominal_v": [400.0, 225.0, 90.0]},
        index=["VL1", "VL2", "VL3"],
    )
    # S1 -> FR (region PARIS), S2 -> ES. Only consulted when a geo filter is set.
    net.get_substations.return_value = pd.DataFrame(
        {"country": ["FR", "ES"], "regionCvg": ["PARIS", "ES"]},
        index=["S1", "S2"],
    )
    return net


@pytest.mark.asyncio
async def test_check_current_violations_sweeps_line_and_2wt(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}  # skip the auto load flow

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", threshold_percent=100, ctx=mock_ctx
        )
    )

    assert data["success"] is True
    assert data["loadflow_executed"] is True  # always solves now
    assert data["element_types"] == [
        "line",
        "two_windings_transformer",
        "three_windings_transformer",
    ]
    ids = {(v["element_id"], v["element_type"]) for v in data["violations"]}
    assert ("L1", "line") in ids
    assert ("T1", "two_windings_transformer") in ids
    assert ("L2", "line") not in ids  # only 50% loaded
    assert ("T3", "three_windings_transformer") not in ids  # 3WT only 25% loaded
    # worst-first, with excess over 100%
    worst = data["violations"][0]
    assert worst["loading_percent"] == 150.0
    assert worst["excess_percent"] == 50.0
    assert worst["violation_type"] == "CURRENT"
    # nominal_v is populated without a band, and i_a / limit_a match the loading.
    assert worst["nominal_v"] == 400.0
    assert worst["i_a"] / worst["limit_a"] * 100 == pytest.approx(
        worst["loading_percent"]
    )


@pytest.mark.asyncio
async def test_check_current_violations_single_type_and_band(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    # Narrow to lines only.
    line_only = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", element_type="line", threshold_percent=100, ctx=mock_ctx
        )
    )
    assert [v["element_id"] for v in line_only["violations"]] == ["L1"]
    assert line_only["element_types"] == ["line"]

    # Band keeps only the 400 kV branches.
    band = json.loads(
        await network_tools.check_current_violations(
            network_id="net1",
            min_nominal_voltage=300,
            threshold_percent=100,
            ctx=mock_ctx,
        )
    )
    assert {v["element_id"] for v in band["violations"]} == {"L1", "T1"}


@pytest.mark.asyncio
async def test_check_current_violations_country_any_side(network_tools, mock_ctx):
    """ANY-side country matching: the interconnector L1 (FR x ES) is kept for both
    FR and ES; the FR-only transformer T1 only for FR."""
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    fr = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", country="FR", ctx=mock_ctx
        )
    )
    assert {v["element_id"] for v in fr["violations"]} == {"L1", "T1"}
    assert fr["filters_applied"]["country"] == ["FR"]

    es = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", country="ES", ctx=mock_ctx
        )
    )
    assert {v["element_id"] for v in es["violations"]} == {"L1"}


@pytest.mark.asyncio
async def test_check_current_violations_region_filter(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", regionCvg="ES", ctx=mock_ctx
        )
    )
    assert {v["element_id"] for v in data["violations"]} == {"L1"}
    assert data["filters_applied"]["regionCvg"] == ["ES"]


@pytest.mark.asyncio
async def test_check_current_violations_no_filter_has_no_echo(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(network_id="net1", ctx=mock_ctx)
    )
    assert "filters_applied" not in data
    # census unaffected by the (absent) filter
    assert {v["element_id"] for v in data["violations"]} == {"L1", "T1"}


@pytest.mark.asyncio
async def test_check_current_violations_auto_runs_loadflow(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()  # no cached load flow

    class _Status:
        name = "CONVERGED"

    class _Result:
        status = _Status()
        connected_component_num = 0

    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac",
        return_value=[_Result()],
    ):
        data = json.loads(
            await network_tools.check_current_violations(
                network_id="net1", threshold_percent=100, ctx=mock_ctx
            )
        )

    assert data["loadflow_executed"] is True
    assert data["violation_count"] == 2


@pytest.mark.asyncio
async def test_check_current_violations_always_solves_ignoring_stale_cache(
    network_tools, mock_ctx
):
    # Regression for the reported bug: a failed / DC / foreign-variant cache entry
    # must NOT be trusted. The tool re-solves (with the session's params/provider)
    # on every call and echoes the fresh solve's provenance.
    proxy = network_tools.get_proxy("test-session")
    mock_net = _current_network()
    proxy.networks["net1"] = mock_net
    proxy.loadflow_results["net1"] = {
        "converged": False,
        "dc": True,
        "variant": "ghost",
        "provider": "stale",
    }

    mock_res = MagicMock()
    mock_res.status.name = "CONVERGED"
    with patch(
        "pypowsybl_mcp.tools.network_tools.pp.loadflow.run_ac", return_value=[mock_res]
    ) as mock_run:
        data = json.loads(
            await network_tools.check_current_violations(
                network_id="net1", threshold_percent=100, ctx=mock_ctx
            )
        )

    # Re-solved despite the cache entry, with the session's params/provider.
    mock_run.assert_called_once_with(
        mock_net, proxy.lf_params, provider=proxy.lf_provider
    )
    assert data["success"] is True
    assert data["loadflow_executed"] is True
    # Provenance reflects the fresh AC solve, not the stale DC record.
    assert data["loadflow"]["converged"] is True
    assert data["loadflow"]["dc"] is False
    assert data["loadflow"]["variant"] == "InitialState"
    assert data["loadflow"]["provider"] == proxy.lf_provider
    assert isinstance(data["loadflow"]["parameters"], dict)
    ids = {v["element_id"] for v in data["violations"]}
    assert "L1" in ids and "T1" in ids


@pytest.mark.asyncio
async def test_check_current_violations_rejects_bad_limit_kind(network_tools, mock_ctx):
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", limit_kind="bogus", ctx=mock_ctx
        )
    )
    assert data["success"] is False
    assert "limit_kind" in data["error"]


@pytest.mark.asyncio
async def test_check_current_violations_invalid_element_type(network_tools, mock_ctx):
    # The delegated get_network_element_data now envelopes its element-type error,
    # so the friendly message reaches the caller instead of a json.loads crash.
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", element_type="transfarmer", ctx=mock_ctx
        )
    )
    assert data["success"] is False
    assert "Invalid element type 'transfarmer'" in data["error"]


def _three_winding_network():
    """A network of two overloaded 3-winding transformers and no lines/2WTs.

    T3W_HV: legs 400/225/90 kV, worst leg 3 at 350/300 = 116.67%.
    T3W_LV: legs all 90 kV, worst leg at 200/100 = 200%.
    Voltage levels VL1=400, VL2=225, VL3=90 kV.
    """
    net = MagicMock()
    net.get_variant_ids.return_value = ["InitialState"]
    net.get_working_variant_id.return_value = "InitialState"
    net.get_lines.return_value = pd.DataFrame(
        columns=["i1", "i2", "voltage_level1_id", "voltage_level2_id"]
    )
    net.get_2_windings_transformers.return_value = pd.DataFrame(
        columns=["i1", "i2", "voltage_level1_id", "voltage_level2_id"]
    )
    net.get_3_windings_transformers.return_value = pd.DataFrame(
        {
            "i1": [100.0, 200.0],
            "i2": [150.0, 200.0],
            "i3": [350.0, 200.0],
            "voltage_level1_id": ["VL1", "VL3"],
            "voltage_level2_id": ["VL2", "VL3"],
            "voltage_level3_id": ["VL3", "VL3"],
            "rated_u1": [400.0, 90.0],
            "rated_u2": [225.0, 90.0],
            "rated_u3": [90.0, 90.0],
        },
        index=["T3W_HV", "T3W_LV"],
    )
    net.get_loading_limits.return_value = pd.DataFrame(
        {
            "element_id": [
                "T3W_HV",
                "T3W_HV",
                "T3W_HV",
                "T3W_LV",
                "T3W_LV",
                "T3W_LV",
            ],
            "side": ["ONE", "TWO", "THREE", "ONE", "TWO", "THREE"],
            "type": ["CURRENT"] * 6,
            "acceptable_duration": [-1] * 6,
            "value": [400.0, 400.0, 300.0, 100.0, 100.0, 100.0],
        }
    )
    net.get_voltage_levels.return_value = pd.DataFrame(
        {"substation_id": ["S1", "S2", "S2"], "nominal_v": [400.0, 225.0, 90.0]},
        index=["VL1", "VL2", "VL3"],
    )
    return net


@pytest.mark.asyncio
async def test_check_current_violations_includes_three_windings_transformer(
    network_tools, mock_ctx
):
    # End-to-end proof of the whole 3WT path: the structural limits-join attaches
    # permanent_limit3, the sweep includes 3WT, loading/dimensioning read leg 3,
    # and nominal_v resolves to the HV leg.
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _three_winding_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", threshold_percent=100, ctx=mock_ctx
        )
    )

    assert data["success"] is True
    assert "three_windings_transformer" in data["element_types"]
    by_id = {v["element_id"]: v for v in data["violations"]}
    assert set(by_id) == {"T3W_HV", "T3W_LV"}

    hv = by_id["T3W_HV"]
    assert hv["element_type"] == "three_windings_transformer"
    assert hv["loading_percent"] == pytest.approx(116.67, abs=0.01)
    assert hv["i_a"] == pytest.approx(350.0)  # worst winding is leg 3
    assert hv["limit_a"] == pytest.approx(300.0)
    assert hv["nominal_v"] == 400.0  # highest leg, not the 90 kV tertiary
    assert hv["voltage_level3_id"] == "VL3"
    assert hv["i_a"] / hv["limit_a"] * 100 == pytest.approx(
        hv["loading_percent"], abs=0.01
    )

    # Worst-first across the whole report: the 200% 3WT leads.
    assert data["violations"][0]["element_id"] == "T3W_LV"


@pytest.mark.asyncio
async def test_check_current_violations_three_winding_single_type(
    network_tools, mock_ctx
):
    # The gate/join work when 3WT is named explicitly, independent of the sweep.
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _three_winding_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1",
            element_type="three_windings_transformer",
            threshold_percent=100,
            ctx=mock_ctx,
        )
    )

    assert data["element_types"] == ["three_windings_transformer"]
    assert {v["element_id"] for v in data["violations"]} == {"T3W_HV", "T3W_LV"}


@pytest.mark.asyncio
async def test_check_current_violations_three_winding_band_uses_highest_leg(
    network_tools, mock_ctx
):
    # Regression guard for the silent-drop bug: a nominal-voltage band must resolve
    # the 3WT's highest leg. min_nominal_voltage=300 keeps T3W_HV (400 kV leg) and
    # excludes T3W_LV (90 kV). Without the three-leg nominal resolution both would
    # read NaN and vanish from the band entirely.
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _three_winding_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1",
            min_nominal_voltage=300,
            threshold_percent=100,
            ctx=mock_ctx,
        )
    )

    assert {v["element_id"] for v in data["violations"]} == {"T3W_HV"}


def _coverage_gap_network():
    """A network exercising the unrated-terminal coverage report.

    L_OVER: line at 250% (a plain violation, fully rated).
    L_NOLIM: line carrying current with NO rating on either side -> unrated [1,2].
    T3W_GAP: 3WT rated on legs 1&2, leg 3 carries current but is unrated and the
        rated legs are healthy -> unrated [3], not a violation.
    T3W_OVER_GAP: 3WT overloaded on rated leg 1 (200%) AND unrated on leg 3 -> a
        violation that also carries missing_sides=[3].
    """
    net = MagicMock()
    net.get_variant_ids.return_value = ["InitialState"]
    net.get_working_variant_id.return_value = "InitialState"
    net.get_lines.return_value = pd.DataFrame(
        {
            "i1": [500.0, 100.0],
            "i2": [-500.0, -100.0],
            "voltage_level1_id": ["VL1", "VL2"],
            "voltage_level2_id": ["VL1", "VL2"],
        },
        index=["L_OVER", "L_NOLIM"],
    )
    net.get_2_windings_transformers.return_value = pd.DataFrame(
        columns=["i1", "i2", "voltage_level1_id", "voltage_level2_id"]
    )
    net.get_3_windings_transformers.return_value = pd.DataFrame(
        {
            "i1": [100.0, 800.0],
            "i2": [100.0, 100.0],
            "i3": [350.0, 350.0],
            "voltage_level1_id": ["VL1", "VL1"],
            "voltage_level2_id": ["VL2", "VL2"],
            "voltage_level3_id": ["VL3", "VL3"],
            "rated_u1": [400.0, 400.0],
            "rated_u2": [225.0, 225.0],
            "rated_u3": [90.0, 90.0],
        },
        index=["T3W_GAP", "T3W_OVER_GAP"],
    )
    net.get_loading_limits.return_value = pd.DataFrame(
        {
            "element_id": [
                "L_OVER",
                "T3W_GAP",
                "T3W_GAP",
                "T3W_OVER_GAP",
                "T3W_OVER_GAP",
            ],
            "side": ["ONE", "ONE", "TWO", "ONE", "TWO"],
            "type": ["CURRENT"] * 5,
            "acceptable_duration": [-1] * 5,
            "value": [200.0, 400.0, 400.0, 400.0, 400.0],
        }
    )
    net.get_voltage_levels.return_value = pd.DataFrame(
        {"substation_id": ["S1", "S2", "S2"], "nominal_v": [400.0, 225.0, 90.0]},
        index=["VL1", "VL2", "VL3"],
    )
    return net


@pytest.mark.asyncio
async def test_check_current_violations_reports_unrated_terminals(
    network_tools, mock_ctx
):
    # The coverage report: a current on a terminal with no permanent rating is
    # surfaced (unrated) instead of silently skipped, for lines and 3WT legs alike.
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _coverage_gap_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", threshold_percent=100, ctx=mock_ctx
        )
    )

    # Overloads (unchanged behaviour) — worst first.
    assert [v["element_id"] for v in data["violations"]] == ["L_OVER", "T3W_OVER_GAP"]
    by_viol = {v["element_id"]: v for v in data["violations"]}
    assert by_viol["L_OVER"]["missing_sides"] == []  # line borrows, fully covered
    # An overloaded branch that ALSO has an unchecked leg carries it inline.
    assert by_viol["T3W_OVER_GAP"]["missing_sides"] == [3]
    assert by_viol["T3W_OVER_GAP"]["i_a"] == pytest.approx(800.0)  # rated leg 1

    # Coverage gaps: not overloaded on rated terminals, but a terminal went
    # unchecked for lack of a rating.
    assert data["unrated_count"] == 2
    by_gap = {u["element_id"]: u for u in data["unrated"]}
    assert set(by_gap) == {"L_NOLIM", "T3W_GAP"}
    assert sorted(by_gap["L_NOLIM"]["missing_sides"]) == [1, 2]
    assert by_gap["T3W_GAP"]["missing_sides"] == [3]
    assert by_gap["T3W_GAP"]["element_type"] == "three_windings_transformer"
    assert by_gap["T3W_GAP"]["voltage_level3_id"] == "VL3"
    assert by_gap["T3W_GAP"]["nominal_v"] == 400.0  # highest leg


@pytest.mark.asyncio
async def test_check_current_violations_no_unrated_on_fully_rated_network(
    network_tools, mock_ctx
):
    # The common case: a fully-rated network reports an empty coverage section.
    proxy = network_tools.get_proxy("test-session")
    proxy.networks["net1"] = _current_network()
    proxy.loadflow_results["net1"] = {"converged": True}

    data = json.loads(
        await network_tools.check_current_violations(
            network_id="net1", threshold_percent=100, ctx=mock_ctx
        )
    )

    assert data["unrated_count"] == 0
    assert data["unrated"] == []
    # Existing violations carry the additive, empty missing_sides field.
    assert all(v["missing_sides"] == [] for v in data["violations"])
