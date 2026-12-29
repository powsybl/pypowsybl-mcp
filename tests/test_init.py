#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

import os
import subprocess
import sys
from unittest.mock import patch

import pytest

from pypowsybl_mcp import _FALSY_VALUES, _TRUTHY_VALUES, _parse_verify_ssl


@pytest.mark.parametrize(
    "raw",
    [
        "true",
        "yes",
        # Regression for bug #6: these conventional truthy spellings used to be
        # parsed as "disabled", silently leaving TLS verification off for an
        # operator who explicitly asked for it.
        "1",
        "on",
        "enabled",
        "y",
        "t",
        # Case and surrounding whitespace must not matter either.
        "TRUE",
        "Yes",
        "  1  ",
        "ON",
    ],
)
def test_truthy_values_enable_verification(raw):
    with patch("pypowsybl_mcp.logger.warning") as mock_warning:
        assert _parse_verify_ssl(raw) is True
        mock_warning.assert_not_called()


@pytest.mark.parametrize(
    "raw",
    ["false", "no", "0", "off", "disabled", "n", "f", "FALSE", "  off  "],
)
def test_falsy_values_disable_verification_without_warning(raw):
    # Disabling on purpose is a documented, legitimate choice (self-signed
    # certificates on internal hosts), so it must not be warned about here.
    with patch("pypowsybl_mcp.logger.warning") as mock_warning:
        assert _parse_verify_ssl(raw) is False
        mock_warning.assert_not_called()


def test_unset_disables_verification_without_warning():
    # Unset is the documented default (MCP_VERIFY_SSL=false in config/env.template).
    with patch("pypowsybl_mcp.logger.warning") as mock_warning:
        assert _parse_verify_ssl(None) is False
        mock_warning.assert_not_called()


@pytest.mark.parametrize("raw", ["ture", "enabl", "maybe", "", "  ", "2", "oui"])
def test_unrecognized_values_disable_verification_but_warn(raw):
    """Regression for bug #6: an unrecognized value is indistinguishable from a
    deliberate "false" unless we say so. It most likely means the operator meant
    to enable verification, so it must be reported explicitly rather than
    silently downgrading TLS.
    """
    with patch("pypowsybl_mcp.logger.warning") as mock_warning:
        assert _parse_verify_ssl(raw) is False

        mock_warning.assert_called_once()
        message = mock_warning.call_args[0][0]
        assert repr(raw) in message
        assert "not a recognized boolean value" in message
        assert "DISABLED" in message


def test_truthy_and_falsy_sets_do_not_overlap():
    assert not _TRUTHY_VALUES & _FALSY_VALUES


def test_dotenv_values_reach_the_download_links(tmp_path):
    # Regression: the logging setup once imported pypowsybl_mcp.utils before
    # .env was loaded, and that package reads the download link settings at
    # import time, so the .env values were ignored outside Docker.
    (tmp_path / ".env").write_text(
        "MCP_PUBLIC_ADDRESS=https://from-dotenv.example\n"
        "DOWNLOAD_LINK_EXPIRY_SECONDS=60\n"
    )
    # A fresh interpreter, so the package is imported (and .env loaded) anew;
    # it runs in tmp_path, so it reads the test .env, not the repository's.
    script = (
        "import pypowsybl_mcp.utils as utils\n"
        "print(utils.DOWNLOAD_BASE_URL, utils.DOWNLOAD_LINK_EXPIRY_SECONDS)\n"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("MCP_PUBLIC_ADDRESS", "DOWNLOAD_LINK_EXPIRY_SECONDS")
    }

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=True,
        cwd=tmp_path,
        env=env,
        text=True,
        timeout=120,
    )

    assert result.stdout.split() == ["https://from-dotenv.example/download", "60"]


def test_dotenv_is_read_from_the_current_directory(tmp_path):
    # Regression: .env was looked for from the package's own folder upward, so
    # a server installed from PyPI (in site-packages) never found the user's.
    # A script file, not "python -c": with -c, python-dotenv already used the
    # current directory, which hid the bug.
    project = tmp_path / "project"
    workdir = project / "subdir"  # .env is also found in a parent directory
    workdir.mkdir(parents=True)
    (project / ".env").write_text("MCP_PUBLIC_ADDRESS=https://from-cwd.example\n")
    script = tmp_path / "start.py"
    script.write_text(
        "import os\nimport pypowsybl_mcp\nprint(os.environ.get('MCP_PUBLIC_ADDRESS'))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "MCP_PUBLIC_ADDRESS"}

    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        check=True,
        cwd=workdir,
        env=env,
        text=True,
        timeout=120,
    )

    assert result.stdout.strip() == "https://from-cwd.example"


FRENCH = {"LC_ALL": "fr_FR.UTF-8", "LANG": "fr_FR.UTF-8", "LANGUAGE": "fr_FR:fr"}

CHECK_PARAMETERS = """
from pypowsybl_mcp.proxy import pp, report_messages
report_node = pp.report.ReportNode()
pp.loadflow.check_loadflow_parameters(
    pp.loadflow.Parameters(write_slack_bus=True),
    provider="DynaFlow",
    report_node=report_node,
)
print(report_messages(report_node))
"""


def test_powsybl_messages_are_in_english_on_a_french_machine():
    # The language is read once, when pypowsybl is loaded: a new process is needed.
    # Where the French locale is not installed, PowSyBl speaks English anyway.
    result = subprocess.run(
        [sys.executable, "-c", CHECK_PARAMETERS],
        env={**os.environ, **FRENCH},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )

    assert "'WriteSlackBus' is not supported by DynaFlow" in result.stdout
