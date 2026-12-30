#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

from unittest.mock import patch

import pytest

from pypowsybl_mcp import utils


@pytest.mark.parametrize(
    "public_address, expected",
    [
        ("192.168.1.50", "http://192.168.1.50:8123/download"),
        ("192.168.1.50:80", "http://192.168.1.50:80/download"),
        ("http://192.168.1.50:80", "http://192.168.1.50:80/download"),
        ("https://grid.example", "https://grid.example/download"),
        (
            "https://grid.example/mcp-server/",
            "https://grid.example/mcp-server/download",
        ),
        # Regression: the port was always 9992, whatever MCP_PORT was.
        (None, "http://10.0.0.1:8123/download"),
        (" ", "http://10.0.0.1:8123/download"),
    ],
)
def test_download_base_url(public_address, expected):
    with patch.object(utils, "get_local_ip", return_value="10.0.0.1"):
        assert utils.download_base_url(public_address, 8123) == expected


def test_server_port(monkeypatch):
    monkeypatch.setenv("MCP_PORT", "8123")
    assert utils.server_port() == 8123
    monkeypatch.delenv("MCP_PORT")
    assert utils.server_port() == 9992
