#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""get_outage_groups on real networks."""

import json
from unittest.mock import MagicMock

import pypowsybl as pp
import pytest
from cachetools import TTLCache

from pypowsybl_mcp.tools.network_tools import NetworkTools


@pytest.fixture
def ctx():
    context = MagicMock()
    context.session.session_id = "test-session"
    return context


@pytest.fixture
def tools():
    tools = NetworkTools(TTLCache(maxsize=10, ttl=3600))
    proxy = tools.get_proxy("test-session")
    substations = pp.network.create_four_substations_node_breaker_network()
    proxy.register_network("substations", substations, True)
    proxy.register_network("ieee14", pp.network.create_ieee14(), False)
    return tools


@pytest.fixture
def ieee14(tools):
    return tools.get_proxy("test-session").networks["ieee14"]


async def _outages(tools, ctx, element_ids, network_id=None):
    answer = json.loads(
        await tools.get_outage_groups(element_ids, network_id=network_id, ctx=ctx)
    )
    assert answer["success"] is True, answer
    return answer["outages"]


@pytest.mark.asyncio
async def test_a_line_takes_out_what_it_alone_supplies(tools, ctx):
    assert await _outages(tools, ctx, ["LINE_S3S4"]) == {
        "LINE_S3S4": {
            "element_type": "line",
            "also_out": {"load": ["LD6"], "static_var_compensator": ["SVC"]},
            "load_mw": 240.0,
            "generation_mw": 0.0,
        }
    }


@pytest.mark.asyncio
async def test_the_element_itself_counts_in_the_mw_only(tools, ctx):
    outages = await _outages(tools, ctx, ["LD1", "GTH1"])

    assert outages["LD1"]["also_out"] == outages["GTH1"]["also_out"] == {}
    assert (outages["LD1"]["load_mw"], outages["GTH1"]["generation_mw"]) == (80, 100)


@pytest.mark.asyncio
async def test_a_battery_counts_as_generation(tools, ctx, ieee14):
    ieee14.create_batteries(
        id="BAT", voltage_level_id="VL8", bus_id="B8", min_p=-9, max_p=9, target_p=5,
        target_q=0,
    )  # fmt: skip
    before = ieee14.get_generators().target_p["B8-G"]

    outage = (await _outages(tools, ctx, ["L7-8-1"], "ieee14"))["L7-8-1"]

    assert outage["also_out"] == {"battery": ["BAT"], "generator": ["B8-G"]}
    assert outage["generation_mw"] == before + 5


@pytest.mark.asyncio
async def test_the_outage_is_that_of_the_working_variant(tools, ctx, ieee14):
    """Bus 3 hangs on two lines: the second takes it out once the first is open."""
    assert (await _outages(tools, ctx, ["L3-4-1"], "ieee14"))["L3-4-1"][
        "also_out"
    ] == {}

    ieee14.clone_variant("InitialState", "maintenance")
    ieee14.set_working_variant("maintenance")
    await tools.set_line_status("L2-3-1", False, network_id="ieee14", ctx=ctx)
    outages = await _outages(tools, ctx, ["L3-4-1", "L2-3-1"], "ieee14")

    assert outages["L3-4-1"]["also_out"] == {"generator": ["B3-G"], "load": ["B3-L"]}
    assert outages["L3-4-1"]["load_mw"] == 94.2
    # already out: it takes nothing more
    assert outages["L2-3-1"]["also_out"] == {}


@pytest.mark.asyncio
async def test_a_load_already_disconnected_is_not_lost(tools, ctx):
    network = tools.get_proxy("test-session").networks["substations"]
    network.update_loads(id="LD1", connected=False)

    outage = (await _outages(tools, ctx, ["TWT"]))["TWT"]

    assert (outage["also_out"], outage["load_mw"]) == ({}, 0)


@pytest.mark.asyncio
async def test_the_groups_are_those_of_the_security_analysis(tools, ctx, ieee14):
    branches = list(ieee14.get_branches().index)
    analysis = pp.security.create_analysis()
    analysis.add_single_element_contingencies(branches)
    results = analysis.run_ac(ieee14).post_contingency_results

    outages = await _outages(tools, ctx, branches, "ieee14")

    for branch in branches:
        lost = {i for ids in outages[branch]["also_out"].values() for i in ids}
        assert lost == set(results[branch].disconnected_elements) - {branch}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("element_ids", "network_id", "error"),
    [
        (["LINE_S3S4", "NOPE"], None, "Equipment 'NOPE' not found"),
        (["S1"], None, "Equipment 'S1' is not supported for outage groups"),
        (["LINE_S3S4"], "other", "Network 'other' not found"),
    ],
)
async def test_an_unknown_name_is_an_error(tools, ctx, element_ids, network_id, error):
    answer = json.loads(
        await tools.get_outage_groups(element_ids, network_id=network_id, ctx=ctx)
    )

    assert answer == {"success": False, "error": error}
