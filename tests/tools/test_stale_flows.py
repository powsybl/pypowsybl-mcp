#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""get_network_element_data says when the flows it returns predate an edit.

On real networks: what matters is which variants an edit really leaves with old
flows, and a load flow only replaces those of the variant it runs on.
"""

import json
from unittest.mock import MagicMock

import pypowsybl as pp
import pytest
import pytest_asyncio
from cachetools import TTLCache

from pypowsybl_mcp.tools.loadflow_tools import LoadflowTools
from pypowsybl_mcp.tools.network_tools import NetworkTools

pytestmark = pytest.mark.asyncio

SESSION = "test-session"
LINE, LOAD = "L1-2-1", "B2-L"


class Study:
    """The tools of one session, on a solved IEEE 14 network."""

    def __init__(self):
        proxies = TTLCache(maxsize=10, ttl=3600)
        self.network = NetworkTools(proxies)
        self.loadflow = LoadflowTools(proxies)
        self.ctx = MagicMock()
        self.ctx.session.session_id = SESSION
        self.proxy = self.network.get_proxy(SESSION)

    async def solve(self, **arguments):
        answer = await self.loadflow.run_loadflow(ctx=self.ctx, **arguments)
        assert json.loads(answer)["converged"]

    async def switch(self, variant):
        await self.network.set_working_variant(variant, ctx=self.ctx)

    async def clone(self, variant, **arguments):
        await self.network.clone_variant(variant, ctx=self.ctx, **arguments)

    async def modify(self, element_type, element_id, parameter, value):
        return await self.network.modify_network(
            element_type, element_id, parameter, value, ctx=self.ctx
        )

    async def read(self, element_type="line", **arguments):
        return json.loads(
            await self.network.get_network_element_data(
                element_type=element_type, ctx=self.ctx, **arguments
            )
        )

    async def is_stale(self, variant="InitialState"):
        data = await self.read(variant_id=variant)
        return data.get("reliability") == "STALE_LOADFLOW"


@pytest_asyncio.fixture
async def study():
    study = Study()
    study.proxy.register_network("net1", pp.network.create_ieee14())
    await study.solve()
    return study


async def test_a_plain_read_after_an_edit_says_the_flows_are_old(study):
    before = await study.read()

    await study.modify("load", LOAD, "p0", 100.0)
    data = await study.read()

    assert data["reliability"] == "STALE_LOADFLOW"
    (warning,) = data["warnings"]
    assert "i1, i2, p1, p2, q1, q2" in warning
    assert "run_loadflow" in warning
    assert data["elements"] == before


async def test_a_load_flow_clears_the_warning(study):
    plain = await study.read()
    await study.modify("load", LOAD, "p0", 100.0)

    await study.solve()
    data = await study.read()

    # the same form as before the edit: the table, by id
    assert data.keys() == plain.keys()
    assert data[LINE]["p1"] != plain[LINE]["p1"]


async def test_a_load_flow_that_fails_keeps_the_warning(study):
    await study.modify("load", LOAD, "p0", 1e6)

    answer = await study.loadflow.run_loadflow(ctx=study.ctx)

    assert not json.loads(answer)["converged"]
    assert await study.is_stale()


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 2},
        {"conditions": [{"field": "r", "op": ">", "value": 0}]},
        {"order_by": "x"},
        {"return_as": "artifact_csv"},
        {
            "return_as": "artifact_json",
            "conditions": [{"field": "r", "op": ">", "value": 0}],
        },
    ],
)
async def test_every_form_of_the_answer_carries_the_warning(study, arguments):
    assert "warnings" not in await study.read(**arguments)

    await study.modify("load", LOAD, "p0", 100.0)

    data = await study.read(**arguments)
    assert data["reliability"] == "STALE_LOADFLOW"
    assert data["warnings"]


async def test_a_filter_on_flows_says_why_they_are_unverified(study):
    await study.modify("load", LOAD, "p0", 100.0)

    data = await study.read(conditions=[{"field": "p1", "op": ">", "value": 0}])

    assert data["reliability"] == "UNVERIFIED_LOADFLOW"
    (warning,) = data["warnings"]
    assert "edited after its last load flow" in warning


@pytest.mark.parametrize("element_type", ["voltage_level", "switch"])
async def test_a_table_without_flows_has_no_warning(study, element_type):
    before = await study.read(element_type)
    await study.modify("load", LOAD, "p0", 100.0)

    assert await study.read(element_type) == before


async def test_a_network_never_solved_has_no_old_flows():
    study = Study()
    study.proxy.register_network("net1", pp.network.create_ieee14())
    await study.modify("load", LOAD, "p0", 100.0)

    assert not await study.is_stale()


async def test_switching_variants_does_not_make_flows_old(study):
    await study.clone("v")
    await study.switch("v")

    assert not await study.is_stale("InitialState")
    assert not await study.is_stale("v")


async def test_an_edit_of_the_state_only_concerns_its_variant(study):
    await study.clone("v")
    await study.switch("v")
    await study.modify("load", LOAD, "p0", 100.0)

    assert await study.is_stale("v")
    assert not await study.is_stale("InitialState")


async def test_an_edit_of_a_line_impedance_concerns_every_variant(study):
    await study.clone("v")
    await study.switch("v")
    await study.modify("line", LINE, "x", 30.0)
    await study.solve()

    assert not await study.is_stale("v")
    assert await study.is_stale("InitialState")


async def test_a_structural_change_concerns_every_variant(study):
    await study.clone("v")

    # what the creation, removal and topology tools call
    study.proxy.invalidate_loadflow("net1")

    assert await study.is_stale("v")
    assert await study.is_stale("InitialState")


async def test_a_clone_is_as_old_as_its_original(study):
    await study.clone("solved")
    await study.modify("load", LOAD, "p0", 100.0)
    await study.clone("edited")
    await study.clone("edited_again", base_variant_id="solved")

    assert await study.is_stale("edited")
    assert not await study.is_stale("edited_again")


async def test_a_variant_name_used_again_starts_afresh(study):
    await study.clone("v")
    await study.switch("v")
    await study.modify("load", LOAD, "p0", 100.0)
    await study.network.remove_variant("v", ctx=study.ctx)

    await study.clone("v")

    assert not await study.is_stale("v")


async def test_a_line_status_makes_flows_old(study):
    await study.network.set_line_status(LINE, False, ctx=study.ctx)

    assert await study.is_stale()


async def test_a_transformer_status_makes_flows_old(study):
    await study.network.set_line_status("T4-7-1", False, ctx=study.ctx)

    assert await study.is_stale()


async def test_a_tap_position_makes_flows_old():
    study = Study()
    study.proxy.register_network(
        "net1", pp.network.create_eurostag_tutorial_example1_network()
    )
    await study.solve()
    assert not await study.is_stale()

    await study.network.set_tap_position("NHV2_NLOAD", 0, ctx=study.ctx)

    assert await study.is_stale()


async def test_a_switch_makes_flows_old():
    study = Study()
    study.proxy.register_network(
        "net1", pp.network.create_four_substations_node_breaker_network()
    )
    await study.solve()
    assert not await study.is_stale()

    await study.network.set_switch_status("S1VL2_COUPLER", True, ctx=study.ctx)

    assert await study.is_stale()
    # a busbar section has its voltage in v and angle, an injection its current in i
    for element_type, columns in [("busbar_section", "v, angle"), ("load", "i, p, q")]:
        (warning,) = (await study.read(element_type))["warnings"]
        assert columns in warning


async def test_a_refused_edit_leaves_the_flows_valid(study):
    refusals = [
        await study.modify("load", "unknown", "p0", 1.0),
        await study.modify("load", LOAD, "unknown", 1.0),
        await study.modify("unknown", LOAD, "p0", 1.0),
        await study.network.set_line_status("unknown", False, ctx=study.ctx),
        await study.network.set_switch_status("unknown", True, ctx=study.ctx),
    ]

    assert all("not found" in r or "Unsupported" in r for r in refusals)
    assert not await study.is_stale()
    assert "net1" in study.proxy.loadflow_results


async def test_a_network_loaded_under_the_same_id_starts_afresh(study):
    await study.modify("load", LOAD, "p0", 100.0)
    network = pp.network.create_ieee14()
    pp.loadflow.run_ac(network)

    study.proxy.register_network("net1", network)

    assert not await study.is_stale()


async def test_a_duplicated_session_knows_its_flows_are_old(study):
    await study.modify("load", LOAD, "p0", 100.0)

    copy = study.proxy.copy()

    assert copy.outdated_flows["net1"] == {"InitialState"}
    copy.record_loadflow(
        "net1",
        converged=True,
        dc=False,
        provider="",
        variant="InitialState",
        parameters={},
        components=1,
    )
    assert await study.is_stale()
