#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
import asyncio
import os
import shutil
import tempfile
import urllib.request
import zipfile
from io import BytesIO
from urllib.parse import urlparse

import pypowsybl as pp
from cachetools import TTLCache
from loguru import logger
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from pypowsybl_mcp.tools import PyPowsyblTool
from pypowsybl_mcp.tools.utils.import_options import (
    build_load_arguments,
    describe_import_options,
    explain_load_error,
    has_boundary_profile,
    import_extensions,
    import_format_of,
    load_warnings,
    resolve_boundary_set,
)
from pypowsybl_mcp.utils import DOWNLOAD_BASE_URL, DOWNLOAD_LINK_EXPIRY_SECONDS
from pypowsybl_mcp.utils.download_utils import generate_download_link
from pypowsybl_mcp.utils.user_session_management import get_session_id


def register_io_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    io_tools = IOTools(pypowsybl_proxies)
    io_tools.register_tools_with_mcp(mcp)


_ZIP_MAGIC = b"PK\x03\x04"
_MATLAB_MAGIC = b"MATLAB 5.0 MAT-file"

#: the export parameter of the XIIDM, JIIDM and BIIDM formats, "xml" for all three
_FORMAT_VERSION = "iidm.export.xml.version"


def _content_extension(data: bytes, boundary: bool) -> str | None:
    """The extension PowSyBl reads content like `data` from, if it can be told.

    A boundary set is a zip or XML; a network may also be JIIDM (JSON) or
    MATPOWER (MATLAB file). An XML document gets `.xml`, which both the XIIDM
    and CGMES importers read: each then checks the content itself.
    """
    if data[:4] == _ZIP_MAGIC:
        return "zip"
    head = data[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head[:1] == b"<":
        return "xml"
    if boundary:
        return None
    if head[:1] == b"{":
        return "jiidm"
    if data.startswith(_MATLAB_MAGIC):
        return "mat"
    return None


def _name_for_content(name: str, data: bytes, boundary: bool = False) -> str:
    """`name`, with the extension its content calls for when it lacks one.

    PowSyBl picks how to read a file from its extension, so a URL such as
    `.../download?id=42` would save a file it does not read. A name that
    already ends with an extension the importers read is kept (an XIIDM file
    stays `grid.xiidm`), except that a zip always ends with `.zip`.
    """
    extension = _content_extension(data, boundary)
    if extension is None:
        return name
    lower = name.lower()
    if extension == "zip":
        # PowSyBl reads grid.xiidm.zip, not a zip named grid.xiidm.
        return name if lower.endswith(".zip") else f"{name}.zip"
    readable = ("xml", "zip") if boundary else (*import_extensions(), "zip")
    suffix = lower.rsplit(".", 1)[1] if "." in lower else ""
    return name if suffix in readable else f"{name}.{extension}"


def _download_to_dir(
    url: str, dest_dir: str, fallback_name: str, boundary: bool = False
) -> str:
    """Download `url` into `dest_dir` and return the path of the saved file.

    The file is named as in the URL (the importer is chosen from that name),
    or `fallback_name`, plus the extension its content calls for if missing.
    """
    with urllib.request.urlopen(url) as response:
        data = response.read()
    name = _name_for_content(_file_name_of(url, fallback_name), data, boundary)
    dest_path = os.path.join(dest_dir, name)
    with open(dest_path, "wb") as tmp_file:
        tmp_file.write(data)
    return dest_path


def _read_file_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _saved_file(directory: str) -> tuple[str, bytes]:
    """The extension and the content of what `Network.save` wrote in `directory`.

    PowSyBl adds the extension of the format to the name it is given, and writes
    several files for some formats (CGMES, AMPL): those come back as one zip.
    """
    paths = [os.path.join(directory, name) for name in sorted(os.listdir(directory))]
    if len(paths) == 1:
        return os.path.splitext(paths[0])[1], _read_file_bytes(paths[0])
    content = BytesIO()
    with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in paths:
            archive.write(path, os.path.basename(path))
    return ".zip", content.getvalue()


def _file_name_of(url: str, fallback: str) -> str:
    """The file name a URL ends with, or `fallback` when its path has none."""
    return os.path.basename(urlparse(url).path) or fallback


def _remove_tree(path: str) -> None:
    """Remove a temporary directory, logging (not raising) what cannot be."""
    if not path or not os.path.isdir(path):
        return
    try:
        shutil.rmtree(path)
    except OSError as cleanup_err:
        logger.warning(f"Could not remove temp directory {path}: {cleanup_err}")


class Status:
    SUCCESS = "success"
    ERROR = "error"


class IOTools(PyPowsyblTool):
    async def load_network_from_url(
        self,
        url: str,
        network_id: str,
        set_as_current: bool = True,
        parameters: dict | None = None,
        post_processors: list[str] | None = None,
        boundary_set: str | None = None,
        boundary_url: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> dict:
        """
        Download a network file from a URL and load it into the session.

        Formats: XIIDM, UCTE, MATPOWER, PSS/E, CGMES and the others
        get_import_options lists, which also gives the options a format accepts. A
        URL without a file extension works: the content decides.

        Args:
            url (str): HTTP(S) URL of the file.
            network_id (str): Id to give the network.
            set_as_current (bool): Make it the current network. Default True.

            parameters (dict, optional): Importer parameters by full name, e.g.
                {"iidm.import.cgmes.naming-strategy": "cgmes"}. An unknown name is
                an error.
            post_processors (list[str], optional): e.g. "EntsoeCategory" (ENTSO-E
                category of the CGMES generating units, read back with the
                entsoe_category attach token), "geoJsonImporter".
            boundary_set (str, optional): Name of a CGMES boundary set the server
                provides.
            boundary_url (str, optional): URL of a CGMES boundary set: a .zip (a
                single .xml only for a CGMES 3 EQBD). Exclusive with boundary_set.
                Boundary files inside the CGMES archive are used instead of either.

        Returns:
            dict: status and message; on success, import_format, source_format, the
            options applied, and warnings for the options PowSyBl ignored.
        """
        logger.debug(f"Loading network from URL {url} as '{network_id}'")
        proxy = self.get_proxy(get_session_id(ctx))

        # A unique temporary directory, so concurrent downloads never collide
        # on the same file name; removed with everything in it once loaded.
        tmp_dir = tempfile.mkdtemp()
        try:
            boundary_location, boundary = await self._boundary_location(
                boundary_set, boundary_url, tmp_dir
            )
            load_args = build_load_arguments(
                parameters, post_processors, boundary_location, boundary
            )

            # Download and save the remote file (blocking I/O off the event loop),
            # named as in the URL since the importer is chosen from the name.
            tmp_path = await asyncio.to_thread(
                _download_to_dir, url, tmp_dir, "downloaded_network"
            )
            network, report = self._load(tmp_path, load_args)
            proxy.register_network(network_id, network, set_as_current)
            return self._loaded(network_id, network, url, load_args, tmp_path, report)

        except (pp.PyPowsyblError, OSError, ValueError) as e:
            message = explain_load_error(e, bool(boundary_set or boundary_url))
            logger.error(f"Failed to load network from URL: {message}")
            return {
                "status": Status.ERROR,
                "message": f"Failed to load network from URL: {message}",
            }
        finally:
            _remove_tree(tmp_dir)

    async def _boundary_location(
        self, boundary_set: str | None, boundary_url: str | None, tmp_dir: str
    ) -> tuple[str | None, str | None]:
        """The server path of the requested CGMES boundary set, and its label.

        A downloaded set gets its own directory: PowSyBl reads a boundary
        location that is a directory or an archive, not a lone XML file.
        """
        if boundary_set and boundary_url:
            raise ValueError("Pass boundary_set or boundary_url, not both")
        if boundary_set:
            return resolve_boundary_set(boundary_set), f"boundary_set '{boundary_set}'"
        if boundary_url:
            boundary_dir = os.path.join(tmp_dir, "boundary")
            os.makedirs(boundary_dir)
            # PowSyBl only reads the .zip and .xml files of the directory: a URL
            # with no such extension gets the one its content calls for.
            boundary_path = await asyncio.to_thread(
                _download_to_dir, boundary_url, boundary_dir, "boundary", True
            )
            file_name = os.path.basename(boundary_path)
            # PowSyBl would skip anything else without a word (an error or login
            # page, say), and the load fail on the boundary objects it lacks.
            if not await asyncio.to_thread(has_boundary_profile, boundary_path):
                raise ValueError(
                    f"boundary_url did not return a CGMES boundary set: the "
                    f"downloaded file ({file_name}) holds no boundary profile "
                    "(EQBD / TPBD). Check that the URL serves the boundary .zip "
                    "itself, not an error or login page."
                )
            return boundary_dir, f"boundary_url ({file_name})"
        return None, None

    @staticmethod
    def _load(path: str, load_args):
        """Load `path`, with the report telling which importer read it."""
        report = pp.report.ReportNode()
        network = pp.network.load(
            path,
            parameters=load_args.parameters or None,
            post_processors=load_args.post_processors or None,
            report_node=report,
        )
        return network, report

    @staticmethod
    def _loaded(
        network_id: str, network, source: str, load_args, path: str, report
    ) -> dict:
        """The answer of a successful load, with what PowSyBl ignored."""
        buses = network.get_buses()
        try:
            report_json = report.to_json()
        except (pp.PyPowsyblError, AttributeError) as e:
            logger.debug(f"Could not read the load report: {e}")
            report_json = None
        import_format = import_format_of(network, report_json)
        warnings, boundary_used = load_warnings(
            load_args,
            import_format,
            bool(load_args.boundary) and has_boundary_profile(path),
        )
        result = {
            "status": Status.SUCCESS,
            "message": f"Successfully loaded network '{network_id}' from {source} with {len(buses)} buses",
            "network_id": network_id,
            "source_format": network.source_format,
        }
        if import_format:
            result["import_format"] = import_format
        result.update(load_args.summary(boundary_used))
        if warnings:
            result["warnings"] = warnings
        return result

    async def load_network_from_file(
        self,
        path: str,
        network_id: str,
        set_as_current: bool = True,
        parameters: dict | None = None,
        post_processors: list[str] | None = None,
        boundary_set: str | None = None,
        boundary_url: str | None = None,
        ctx: Context = None,
    ) -> dict:
        """
        Load a network file from the server's file system into the session.

        Formats: XIIDM, UCTE, MATPOWER, PSS/E, CGMES and the others
        get_import_options lists, which also gives the options a format accepts.

        Args:
            path (str): Path of the file on the server.
            network_id (str): Id to give the network.
            set_as_current (bool): Make it the current network. Default True.

            parameters (dict, optional): Importer parameters by full name, e.g.
                {"iidm.import.cgmes.naming-strategy": "cgmes"}. An unknown name is
                an error.
            post_processors (list[str], optional): e.g. "EntsoeCategory" (ENTSO-E
                category of the CGMES generating units, read back with the
                entsoe_category attach token), "geoJsonImporter".
            boundary_set (str, optional): Name of a CGMES boundary set the server
                provides.
            boundary_url (str, optional): URL of a CGMES boundary set: a .zip (a
                single .xml only for a CGMES 3 EQBD). Exclusive with boundary_set.
                Boundary files inside the CGMES archive are used instead of either.

        Returns:
            dict: status and message; on success, import_format, source_format, the
            options applied, and warnings for the options PowSyBl ignored.
        """
        logger.debug(f"Loading network from file {path} as '{network_id}'")
        proxy = self.get_proxy(get_session_id(ctx))

        if not os.path.exists(path):
            return {
                "status": Status.ERROR,
                "message": f"Error: File not found at path: {path}",
            }

        tmp_dir = tempfile.mkdtemp()
        try:
            boundary_location, boundary = await self._boundary_location(
                boundary_set, boundary_url, tmp_dir
            )
            load_args = build_load_arguments(
                parameters, post_processors, boundary_location, boundary
            )
            network, report = self._load(path, load_args)
            proxy.register_network(network_id, network, set_as_current)
            return self._loaded(network_id, network, path, load_args, path, report)

        except (pp.PyPowsyblError, OSError, ValueError) as e:
            message = explain_load_error(e, bool(boundary_set or boundary_url))
            logger.error(f"Failed to load network from file: {message}")
            return {
                "status": Status.ERROR,
                "message": f"Failed to load network from file: {message}",
            }
        finally:
            _remove_tree(tmp_dir)

    async def get_import_options(self, format: str | None = None) -> dict:
        """List the options a network can be loaded with.

        Use it before load_network_from_url / load_network_from_file when the
        file needs more than a plain load: a CGMES boundary set, a post-processor
        such as EntsoeCategory (ENTSO-E category of the generating units whose
        CGMES type maps to one), or an importer parameter.

        Args:
            format (str, optional): An import format (e.g. "CGMES", "XIIDM",
                "UCTE"; case-insensitive) to also list that importer's
                parameters. None = only the format-independent lists.

        Returns:
            dict: status, plus
              - formats: the import formats this server reads;
              - file_extensions: the file extensions those formats are read from;
              - post_processors: {"cgmes": [...], "generic": [...]};
              - boundary_sets: names of the CGMES boundary sets the server
                provides, for the boundary_set argument (may be empty);
              - default_boundary_set: whether a CGMES load given no boundary set
                still finds one at PowSyBl's default location;
              - with a format, parameters: [{name, description, type, default,
                possible_values}] (the boundary location is not listed: it is
                set with boundary_set / boundary_url).
        """
        try:
            return {"status": Status.SUCCESS, **describe_import_options(format)}
        except (pp.PyPowsyblError, ValueError) as e:
            return {"status": Status.ERROR, "message": str(e)}

    async def export_network(
        self,
        network_id: str | None = None,
        file_name: str | None = None,
        format_type: str = "XIIDM",
        format_version: str | None = None,
        ctx: Context = None,  # MCPServer injects this
    ) -> dict:
        """
        Export a network to a file and return a download link.

        Args:
            network_id (str, optional): Default: the current network.
            file_name (str, optional): Name of the file. Default:
                "<network_id>.<extension of the format>". A format of several files
                (CGMES, AMPL) is a ".zip".
            format_type (str): "XIIDM" (default, keeps everything), "UCTE", "CGMES",
                or another format PowSyBl writes.
            format_version (str, optional): For XIIDM, JIIDM and BIIDM: the version of
                the format, e.g. "1.17" for a tool on pypowsybl 1.16, which cannot open
                a newer one. Default: the latest.

        Returns:
            dict: status and, on success, the download URL in message.
        """
        session_id = get_session_id(ctx)

        if network_id is None:
            network_id = self.get_proxy(session_id).current_network_id
        logger.debug(f"Exporting network '{network_id}' to {file_name}")

        if network_id is None:
            return {
                "status": Status.ERROR,
                "message": "No network specified and no current network selected",
            }

        if network_id not in self.get_proxy(session_id).networks:
            return {
                "status": Status.ERROR,
                "message": f"Network '{network_id}' not found",
            }

        try:
            network = self.get_proxy(session_id).networks[network_id]

            parameters = None
            if format_version is not None:
                known = pp.network.get_export_parameters(format_type).index
                if _FORMAT_VERSION not in known:
                    raise ValueError(
                        "format_version is for XIIDM, JIIDM and BIIDM, not "
                        f"{format_type}"
                    )
                parameters = {_FORMAT_VERSION: format_version}

            with tempfile.TemporaryDirectory() as tmp_dir:
                network.save(
                    os.path.join(tmp_dir, "network"),
                    format=format_type,
                    parameters=parameters,
                )

                # Read the file data (blocking I/O off the event loop)
                extension, file_data = await asyncio.to_thread(_saved_file, tmp_dir)

            if file_name is None:
                filename = f"{network_id}{extension}"
            else:
                filename = os.path.basename(file_name)
                if extension == ".zip" and not filename.lower().endswith(".zip"):
                    filename += ".zip"

            # Generate download link
            link_info = generate_download_link(
                filename=filename,
                file_data=file_data,
                download_base_url=DOWNLOAD_BASE_URL,
                expiry_seconds=DOWNLOAD_LINK_EXPIRY_SECONDS,
            )

            logger.info(
                f"Exported network '{network_id}' to download link: {link_info['download_url']}"
            )
            return {
                "status": Status.SUCCESS,
                "message": link_info["download_url"],
            }

        except (pp.PyPowsyblError, OSError, ValueError) as e:
            logger.error(f"Failed to export network: {e}")
            return {
                "status": Status.ERROR,
                "message": f"Failed to export network: {e!s}",
            }
