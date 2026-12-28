#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

import os
from unittest.mock import ANY, MagicMock, mock_open, patch

import pypowsybl as pp
import pytest
from cachetools import TTLCache

from pypowsybl_mcp.tools.utils.io import IOTools, register_io_tools
from pypowsybl_mcp.utils.download_utils import download_links


class MockContext:
    def __init__(self, session_id="test-session"):
        self.session = MagicMock()
        self.session.session_id = session_id
        self.request_id = "test-request"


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


@pytest.fixture
def io_tools(pypowsybl_proxies):
    return IOTools(pypowsybl_proxies)


@pytest.fixture
def mock_ctx():
    return MockContext()


@pytest.mark.asyncio
async def test_load_network_from_file_success(io_tools, mock_ctx):
    with (
        patch("os.path.exists", return_value=True),
        patch("pypowsybl.network.load") as mock_load,
    ):
        mock_network = MagicMock()
        mock_network.get_buses.return_value = ["bus1", "bus2"]
        mock_load.return_value = mock_network

        result = await io_tools.load_network_from_file(
            path="test.xiidm", network_id="net1", set_as_current=True, ctx=mock_ctx
        )

        assert result["status"] == "success"
        assert "Successfully loaded network 'net1'" in result["message"]
        assert "2 buses" in result["message"]

        proxy = io_tools.get_proxy("test-session")
        assert proxy.networks["net1"] == mock_network
        assert proxy.current_network_id == "net1"
        assert proxy.current_network == mock_network


@pytest.mark.asyncio
async def test_load_network_from_file_not_found(io_tools, mock_ctx):
    with patch("os.path.exists", return_value=False):
        result = await io_tools.load_network_from_file(
            path="nonexistent.xiidm", network_id="net1", ctx=mock_ctx
        )
        assert result["status"] == "error"
        assert "Error: File not found" in result["message"]


@pytest.mark.asyncio
async def test_load_network_from_url_success(io_tools, mock_ctx):
    mock_response = MagicMock()
    mock_response.__enter__.return_value.read.return_value = b"fake-data"

    with (
        patch("urllib.request.urlopen", return_value=mock_response) as mock_urlopen,
        patch("builtins.open", mock_open()),
        patch("pypowsybl.network.load") as mock_load,
        patch("tempfile.mkdtemp", return_value="/tmp/fake-dir"),
        patch("os.path.isdir", return_value=True),
        patch("shutil.rmtree") as mock_rmtree,
    ):
        mock_network = MagicMock()
        mock_network.get_buses.return_value = ["bus1"]
        mock_load.return_value = mock_network

        result = await io_tools.load_network_from_url(
            url="http://example.com/test.xiidm", network_id="net_url", ctx=mock_ctx
        )

        assert result["status"] == "success"
        assert "Successfully loaded network 'net_url'" in result["message"]
        mock_load.assert_called_once()
        mock_urlopen.assert_called_once_with("http://example.com/test.xiidm")
        # Loaded from the downloaded file, named as in the URL, with no option
        assert mock_load.call_args.args == (
            os.path.join("/tmp/fake-dir", "test.xiidm"),
        )
        assert mock_load.call_args.kwargs == {
            "parameters": None,
            "post_processors": None,
            "report_node": ANY,
        }
        # The temp directory goes, with the file in it
        mock_rmtree.assert_called_once_with("/tmp/fake-dir")

        proxy = io_tools.get_proxy("test-session")
        assert proxy.networks["net_url"] == mock_network


@pytest.mark.asyncio
async def test_load_network_from_url_failure(io_tools, mock_ctx):
    with (
        patch("urllib.request.urlopen", side_effect=OSError("Download failed")),
        patch("tempfile.mkdtemp", return_value="/tmp/fake-dir"),
        patch("os.path.isdir", return_value=True),
        patch("shutil.rmtree") as mock_rmtree,
    ):
        result = await io_tools.load_network_from_url(
            url="http://example.com/test.xiidm", network_id="net_url", ctx=mock_ctx
        )
        assert result["status"] == "error"
        assert "Failed to load network from URL: Download failed" in result["message"]
        # The temp directory must still be cleaned up even though the download
        # itself failed (before, cleanup only ran on the success/load path).
        mock_rmtree.assert_called_once_with("/tmp/fake-dir")


@pytest.mark.asyncio
async def test_load_network_from_url_https(io_tools, mock_ctx):
    mock_response = MagicMock()
    mock_response.__enter__.return_value.read.return_value = b"fake-data"

    with (
        patch("urllib.request.urlopen", return_value=mock_response) as mock_urlopen,
        patch("builtins.open", mock_open()),
        patch("pypowsybl.network.load") as mock_load,
        patch("tempfile.mkdtemp", return_value="/tmp/fake-dir"),
        patch("os.path.isdir", return_value=True),
        patch("shutil.rmtree"),
    ):
        mock_network = MagicMock()
        mock_network.get_buses.return_value = ["bus1"]
        mock_load.return_value = mock_network

        result = await io_tools.load_network_from_url(
            url="https://example.com/test.xiidm",
            network_id="net_url",
            ctx=mock_ctx,
        )

        assert result["status"] == "success"
        mock_urlopen.assert_called_once_with("https://example.com/test.xiidm")


async def _export(io_tools, mock_ctx, **arguments):
    """Export IEEE 14 for real; the answer, and the path of the file it links to."""
    io_tools.get_proxy("test-session").networks["net1"] = pp.network.create_ieee14()
    result = await io_tools.export_network(network_id="net1", ctx=mock_ctx, **arguments)
    if result["status"] != "success":
        return result, None
    token = result["message"].split("/")[-2]
    return result, download_links[token]["temp_path"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("format_type", "name"),
    [
        ("XIIDM", "net1.xiidm"),
        ("JIIDM", "net1.jiidm"),
        ("BIIDM", "net1.biidm"),
        ("MATPOWER", "net1.mat"),
        ("PSS/E", "net1.raw"),
        # one file per profile, served together
        ("CGMES", "net1.zip"),
    ],
)
async def test_an_exported_network_loads_back(io_tools, mock_ctx, format_type, name):
    result, path = await _export(io_tools, mock_ctx, format_type=format_type)

    assert result["message"].endswith(f"/{name}")
    assert len(pp.network.load(path).get_generators()) == 5


@pytest.mark.asyncio
async def test_an_export_leaves_no_file_behind(io_tools, mock_ctx, tmp_path):
    with patch("tempfile.tempdir", str(tmp_path)):
        _, path = await _export(io_tools, mock_ctx, format_type="CGMES")

    assert [str(p) for p in tmp_path.rglob("*") if p.is_file()] == [path]


@pytest.mark.asyncio
@pytest.mark.parametrize("format_type", ["XIIDM", "JIIDM"])
async def test_export_network_in_an_older_format_version(
    io_tools, mock_ctx, format_type
):
    """A reader refuses a file of a newer version than its own: pypowsybl 1.16
    reads up to 1.17."""
    _, latest = await _export(io_tools, mock_ctx, format_type=format_type)
    _, older = await _export(
        io_tools, mock_ctx, format_type=format_type, format_version="1.17"
    )

    def declares_1_17(path):
        with open(path, encoding="utf-8") as file:
            head = file.read(300)
        return "schema/iidm/1_17" in head or '"version" : "1.17"' in head

    assert declares_1_17(older)
    assert not declares_1_17(latest)
    assert len(pp.network.load(older).get_generators()) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("format_type", "format_version", "message"),
    [
        ("XIIDM", "9.9", "Value 9.9 of parameter iidm.export.xml.version"),
        # PowSyBl would ignore it without a word
        ("CGMES", "1.17", "format_version is for XIIDM, JIIDM and BIIDM"),
    ],
)
async def test_export_network_refuses_a_format_version(
    io_tools, mock_ctx, format_type, format_version, message
):
    result, _ = await _export(
        io_tools, mock_ctx, format_type=format_type, format_version=format_version
    )

    assert result["status"] == "error"
    assert message in result["message"]


@pytest.mark.asyncio
async def test_export_network_not_found(io_tools, mock_ctx):
    result = await io_tools.export_network(network_id="nonexistent", ctx=mock_ctx)
    assert result["status"] == "error"
    assert "Network 'nonexistent' not found" in result["message"]


@pytest.mark.asyncio
async def test_export_network_no_current(io_tools, mock_ctx):
    result = await io_tools.export_network(network_id=None, ctx=mock_ctx)
    assert result["status"] == "error"
    assert "No network specified and no current network selected" in result["message"]


def test_register_io_tools():
    mcp = MockMCP()
    proxies = TTLCache(maxsize=10, ttl=3600)
    register_io_tools(mcp, proxies)
    assert "load_network_from_url" in mcp.tools
    assert "load_network_from_file" in mcp.tools
    assert "export_network" in mcp.tools


@pytest.mark.asyncio
async def test_load_network_from_url_cleanup_error_is_logged(io_tools, mock_ctx):
    # The temp-file removal in the finally block can itself fail; that error
    # should be logged but must not abort the (otherwise successful) load.
    mock_response = MagicMock()
    mock_response.__enter__.return_value.read.return_value = b"fake-data"

    with (
        patch("urllib.request.urlopen", return_value=mock_response),
        patch("builtins.open", mock_open()),
        patch("pypowsybl.network.load") as mock_load,
        patch("tempfile.mkdtemp", return_value="/tmp/fake-dir"),
        patch("os.unlink", side_effect=OSError("permission denied")),
        patch("os.path.exists", return_value=True),
        patch("os.path.isdir", return_value=True),
        patch("os.rmdir", side_effect=OSError("directory not empty")),
    ):
        mock_network = MagicMock()
        mock_network.get_buses.return_value = ["bus1"]
        mock_load.return_value = mock_network

        result = await io_tools.load_network_from_url(
            url="http://example.com/test.xiidm", network_id="net_url", ctx=mock_ctx
        )

    # Cleanup failure is swallowed; the overall load still succeeds.
    assert result["status"] == "success"


@pytest.mark.asyncio
async def test_load_network_from_url_uses_unique_temp_dir(io_tools, mock_ctx):
    """Regression for bug #8: the download must land in a fresh directory from
    tempfile.mkdtemp(), not the shared system temp dir (tempfile.gettempdir()),
    so two concurrent downloads with the same URL basename can never collide.
    """
    mock_response = MagicMock()
    mock_response.__enter__.return_value.read.return_value = b"fake-data"

    fake_dir = os.path.join("tmp", "unique-abc123")

    with (
        patch("urllib.request.urlopen", return_value=mock_response),
        patch("builtins.open", mock_open()),
        patch("pypowsybl.network.load") as mock_load,
        patch("tempfile.mkdtemp", return_value=fake_dir) as mock_mkdtemp,
        patch("tempfile.gettempdir") as mock_gettempdir,
        patch("os.path.isdir", return_value=True),
        patch("shutil.rmtree") as mock_rmtree,
    ):
        mock_network = MagicMock()
        mock_network.get_buses.return_value = ["bus1"]
        mock_load.return_value = mock_network

        await io_tools.load_network_from_url(
            url="http://example.com/network.xiidm", network_id="net_url", ctx=mock_ctx
        )

        mock_mkdtemp.assert_called_once()
        mock_gettempdir.assert_not_called()
        # Build the expected path with os.path.join too, rather than a hardcoded
        # "/"-joined string: os.path.join uses "\" on Windows, so a literal
        # "fake_dir/network.xiidm" would mismatch the real call there.
        mock_load.assert_called_once_with(
            os.path.join(fake_dir, "network.xiidm"),
            parameters=None,
            post_processors=None,
            report_node=ANY,
        )
        mock_rmtree.assert_called_once_with(fake_dir)


@pytest.mark.asyncio
async def test_load_network_from_url_empty_basename_fallback(io_tools, mock_ctx):
    """Regression for bug #8: a URL whose path ends in "/" has an empty
    os.path.basename(), which used to be joined onto the temp dir as-is and
    crash with IsADirectoryError. It must now fall back to a generic filename.
    """
    mock_response = MagicMock()
    mock_response.__enter__.return_value.read.return_value = b"fake-data"

    fake_dir = os.path.join("tmp", "fake-dir")

    with (
        patch("urllib.request.urlopen", return_value=mock_response),
        patch("builtins.open", mock_open()),
        patch("pypowsybl.network.load") as mock_load,
        patch("tempfile.mkdtemp", return_value=fake_dir),
        patch("os.path.isdir", return_value=True),
        patch("shutil.rmtree"),
    ):
        mock_network = MagicMock()
        mock_network.get_buses.return_value = ["bus1"]
        mock_load.return_value = mock_network

        result = await io_tools.load_network_from_url(
            url="http://example.com/networks/", network_id="net_url", ctx=mock_ctx
        )

        assert result["status"] == "success"
        mock_load.assert_called_once_with(
            os.path.join(fake_dir, "downloaded_network"),
            parameters=None,
            post_processors=None,
            report_node=ANY,
        )


@pytest.mark.asyncio
async def test_load_network_from_file_exception_handling(io_tools, mock_ctx):
    with (
        patch("os.path.exists", return_value=True),
        patch("pypowsybl.network.load", side_effect=pp.PyPowsyblError("bad format")),
    ):
        result = await io_tools.load_network_from_file(
            path="broken.xiidm", network_id="net1", ctx=mock_ctx
        )

    assert result["status"] == "error"
    assert "Failed to load network from file: bad format" in result["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("format_type", "file_name", "expected"),
    [
        # the directory is dropped
        ("XIIDM", "/some/dir/custom.xiidm", "custom.xiidm"),
        ("CGMES", "custom.zip", "custom.zip"),
        # several files are a zip, whatever the name asks for
        ("CGMES", "custom.xml", "custom.xml.zip"),
    ],
)
async def test_export_network_uses_provided_file_name(
    io_tools, mock_ctx, format_type, file_name, expected
):
    result, path = await _export(
        io_tools, mock_ctx, format_type=format_type, file_name=file_name
    )

    assert result["message"].endswith(f"/{expected}")
    assert os.path.basename(path) == expected


@pytest.mark.asyncio
async def test_export_network_exception_handling(io_tools, mock_ctx):
    mock_network = MagicMock()
    mock_network.save.side_effect = pp.PyPowsyblError("disk full")
    io_tools.get_proxy("test-session").networks["net1"] = mock_network

    result = await io_tools.export_network(network_id="net1", ctx=mock_ctx)

    assert result["status"] == "error"
    assert "Failed to export network: disk full" in result["message"]


@pytest.mark.asyncio
async def test_export_network_invalid_filename(io_tools, mock_ctx):
    """A network_id that sanitizes to an unsafe default filename (e.g. containing
    a space) must be reported as a normal error dict, not raise ValueError out of
    the tool (regression: only (PyPowsyblError, OSError) were caught here before).
    """
    proxy = io_tools.get_proxy("test-session")
    proxy.networks["ieee 14"] = pp.network.create_ieee14()

    result = await io_tools.export_network(network_id="ieee 14", ctx=mock_ctx)

    assert result["status"] == "error"
    assert "Failed to export network: Invalid or unsafe filename" in result["message"]


_MAT = b"MATLAB 5.0 MAT-file, Platform: GLNXA64"


@pytest.mark.parametrize(
    ("name", "data", "boundary", "expected"),
    [
        # A zip saved under an extensionless URL name gets .zip ...
        ("download", b"PK\x03\x04rest", False, "download.zip"),
        ("download", b"PK\x03\x04rest", True, "download.zip"),
        # ... once only, whatever the case, and even after another extension
        ("BD.ZIP", b"PK\x03\x04rest", True, "BD.ZIP"),
        ("grid.xiidm", b"PK\x03\x04rest", False, "grid.xiidm.zip"),
        # XML gets .xml, for a network (XIIDM or CGMES) and a boundary alike
        ("download", b"\xef\xbb\xbf  <?xml version", True, "download.xml"),
        ("download", b"<?xml version", False, "download.xml"),
        ("download.php", b"<iidm:network", False, "download.php.xml"),
        # JSON gets .jiidm, a MATLAB file .mat - for a network only
        ("download", b'{\n  "version" : "1.17"', False, "download.jiidm"),
        ("download", _MAT, False, "download.mat"),
        ("download", b'{"version"', True, "download"),
        ("download", _MAT, True, "download"),
        # A name the importers already read is kept
        ("EQBD.xml", b"<?xml version", True, "EQBD.xml"),
        ("grid.xiidm", b"<?xml version", False, "grid.xiidm"),
        ("grid.IIDM", b"<?xml version", False, "grid.IIDM"),
        ("grid.json", b'{"version"', False, "grid.json"),
        ("case14.mat", _MAT, False, "case14.mat"),
        # Content that cannot be told is left alone
        ("grid.uct", b"##C 2007.05.01", False, "grid.uct"),
        ("download", b"##C 2007.05.01", False, "download"),
        ("download", b"", False, "download"),
    ],
)
def test_downloaded_file_is_named_after_its_content(name, data, boundary, expected):
    from pypowsybl_mcp.tools.utils.io import _name_for_content

    assert _name_for_content(name, data, boundary) == expected
