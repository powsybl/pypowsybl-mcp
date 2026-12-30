#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""The regulation of a device is shown under one set of names, on real networks."""

import json
from unittest.mock import MagicMock

import pypowsybl as pp
import pytest
from cachetools import TTLCache

from pypowsybl_mcp.tools.network_tools import NetworkTools
from pypowsybl_mcp.utils.element_types import ELEMENT_TYPE_TO_GETTER
from pypowsybl_mcp.utils.regulation_columns import NEW_COLUMNS

# What the old names are, for the types that have a regulation under them.
OLD_COLUMNS = {
    "generator": {"target_v", "target_q", "voltage_regulator_on"},
    "vsc_converter_station": {"target_v", "target_q", "voltage_regulator_on"},
    "shunt_compensator": {"target_v", "voltage_regulation_on", "regulating_bus_id"},
    "static_var_compensator": {"target_v", "target_q", "regulating"},
    "battery": {"target_q"},
    "ratio_tap_changer": {"target_v", "regulating", "regulating_bus_id"},
}


@pytest.fixture
def ctx():
    context = MagicMock()
    context.session.session_id = "test-session"
    return context


@pytest.fixture
def network():
    network = pp.network.create_four_substations_node_breaker_network()
    network.create_batteries(
        id="BAT", voltage_level_id="S1VL2", node=100, min_p=-9, max_p=9, target_p=1,
        target_q=2,
    )  # fmt: skip
    return network


@pytest.fixture
def tools(network, ctx):
    tools = NetworkTools(TTLCache(maxsize=10, ttl=3600))
    tools.get_proxy("test-session").register_network("net", network, True)
    return tools


async def _table(tools, ctx, element_type, **kwargs):
    answer = json.loads(
        await tools.get_network_element_data(
            element_type=element_type, main_component="none", ctx=ctx, **kwargs
        )
    )
    return answer.get("elements", answer)


@pytest.mark.parametrize("element_type", NEW_COLUMNS)
def test_pypowsybl_still_has_both_sets_of_names(network, element_type):
    """Once pypowsybl drops the old names, the tools have to show the new ones."""
    columns = set(getattr(network, ELEMENT_TYPE_TO_GETTER[element_type])().columns)

    assert set(NEW_COLUMNS[element_type][0]) <= columns
    assert OLD_COLUMNS[element_type] <= columns


@pytest.mark.asyncio
@pytest.mark.parametrize("element_type", NEW_COLUMNS)
async def test_a_table_shows_the_old_names_only(tools, ctx, element_type):
    rows = await _table(tools, ctx, element_type)

    assert rows
    for row in rows.values():
        assert not set(NEW_COLUMNS[element_type][0]) & set(row)
        assert OLD_COLUMNS[element_type] <= set(row)


@pytest.mark.asyncio
async def test_the_setpoint_shown_is_the_one_applied_at_a_remote_bus(
    tools, ctx, network
):
    """`local_target_v` keeps another value there, which nothing uses."""
    network.update_generators(
        id="GH1", regulated_element_id="LD1", regulation_value=226.0
    )

    row = (await _table(tools, ctx, "generator"))["GH1"]

    assert (row["target_v"], row["regulated_element_id"]) == (226.0, "LD1")
    assert "local_target_v" not in row


@pytest.mark.asyncio
async def test_a_filter_can_use_a_name_left_out_of_the_answer(tools, ctx):
    rows = await _table(
        tools,
        ctx,
        "generator",
        conditions=[{"field": "regulating", "op": "==", "value": False}],
    )

    assert list(rows) == ["GTH1"]
    assert rows["GTH1"]["voltage_regulator_on"] is False
    assert "regulating" not in rows["GTH1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("element_type", "element_id", "regulation", "shown"),
    [
        pytest.param(
            "static_var_compensator",
            "SVC",
            {"slope": 0.01, "regulation_mode": "VOLTAGE_PER_REACTIVE_POWER"},
            {"slope": 0.01},
            id="the slope of an SVC",
        ),
        pytest.param(
            "battery",
            "BAT",
            {"regulation_mode": "VOLTAGE", "local_target_v": 400.0, "regulating": True},
            {"regulating": True, "local_target_v": 400.0},
            id="a battery that holds a voltage",
        ),
        pytest.param(
            "ratio_tap_changer",
            "TWT",
            {"regulation_mode": "REACTIVE_POWER", "regulation_value": 33.0},
            {"target_v": None, "regulation_value": 33.0},
            id="a tap changer that holds a reactive power",
        ),
    ],
)
async def test_a_regulation_the_old_names_cannot_describe_is_shown(
    tools, ctx, network, element_type, element_id, regulation, shown
):
    updater = ELEMENT_TYPE_TO_GETTER[element_type].replace("get_", "update_")
    getattr(network, updater)(id=element_id, **regulation)

    row = (await _table(tools, ctx, element_type))[element_id]

    assert shown.items() <= row.items()


async def _changes(tools, ctx, element_type, **kwargs):
    answer = json.loads(
        await tools.compare_variants(
            element_type=element_type, variant_b="v", ctx=ctx, **kwargs
        )
    )
    return {row["id"]: row["changes"] for row in answer["changed"]}


@pytest.fixture
def edited(tools, network):
    """Selects a copy of the network's initial variant, `v`, to edit."""
    network.clone_variant("InitialState", "v")
    network.set_working_variant("v")
    yield network
    network.set_working_variant("InitialState")


@pytest.mark.asyncio
async def test_a_changed_setpoint_is_one_change(tools, ctx, edited):
    await tools.modify_network("generator", "GH1", "target_v", 401.0, ctx=ctx)

    assert await _changes(tools, ctx, "generator") == {
        "GH1": {"target_v": {"a": 400.0, "b": 401.0}}
    }
    assert await _changes(tools, ctx, "generator", columns=["local_target_v"]) == {
        "GH1": {"local_target_v": {"a": 400.0, "b": 401.0}}
    }


@pytest.mark.asyncio
async def test_a_regulation_only_one_variant_has_is_a_change(tools, ctx, edited):
    edited.update_static_var_compensators(
        id="SVC", slope=0.01, regulation_mode="VOLTAGE_PER_REACTIVE_POWER"
    )

    changes = (await _changes(tools, ctx, "static_var_compensator"))["SVC"]

    assert changes["slope"] == {"a": None, "b": 0.01}
