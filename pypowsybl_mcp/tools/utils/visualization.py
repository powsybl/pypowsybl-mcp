#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
from cachetools import TTLCache
from loguru import logger
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from pypowsybl import network as pn

from pypowsybl_mcp.tools import PyPowsyblTool
from pypowsybl_mcp.utils import DOWNLOAD_BASE_URL, DOWNLOAD_LINK_EXPIRY_SECONDS
from pypowsybl_mcp.utils.download_utils import generate_download_link
from pypowsybl_mcp.utils.user_session_management import get_session_id


def register_visualization_tools(mcp: MCPServer, pypowsybl_proxies: TTLCache):
    tools = VisualizationTools(pypowsybl_proxies)
    tools.register_tools_with_mcp(mcp)


class VisualizationTools(PyPowsyblTool):
    async def plot_substation_single_line_diagram(
        self,
        network_id: str | None = None,
        substation_id: str | None = None,
        ctx: Context = None,
    ) -> str:
        """
        Draw the single-line diagram of one substation (busbars, breakers and
        disconnectors with their state, feeders, transformers; flows once a load
        flow has run) and return a link to the SVG.

        Args:
            network_id (str, optional): Default: the current network.
            substation_id (str): Id of the substation (get_network_info lists them).

        Returns:
            str: The URL of the SVG image.
        """
        session_id = get_session_id(ctx)

        if network_id is None:
            network_id = self.get_proxy(session_id).current_network_id
        logger.debug(
            f"Generating single-line diagram for substation '{substation_id}' in network '{network_id}'"
        )

        if network_id is None:
            msg = "No network specified and no current network selected"
            logger.warning(msg)
            return msg

        if network_id not in self.get_proxy(session_id).networks:
            msg = f"Network '{network_id}' not found"
            logger.warning(msg)
            return msg

        if substation_id is None:
            msg = "Substation ID is required for a substation single-line diagram."
            logger.warning(msg)
            return msg

        try:
            params = pn.SldParameters(
                **self.get_proxy(session_id).visualization_config["sld"]
            )
            sld = (
                self.get_proxy(session_id)
                .networks[network_id]
                .get_single_line_diagram(substation_id, parameters=params)
            )
            svg_data = sld.svg.encode("utf-8")

            filename = f"substation_{substation_id}_diagram.svg"
            link_info = generate_download_link(
                filename=filename,
                file_data=svg_data,
                download_base_url=DOWNLOAD_BASE_URL,
                expiry_seconds=DOWNLOAD_LINK_EXPIRY_SECONDS,
            )

            logger.debug(
                f"Generated single-line diagram URL for substation '{substation_id}' in network '{network_id}': {link_info['download_url']}"
            )
            return link_info["download_url"]
        except Exception as e:  # noqa: BLE001
            msg = f"Error generating single-line diagram: {e}"
            logger.error(msg)
            return msg

    async def visualize_network(
        self, network_id: str | None = None, ctx: Context = None
    ) -> str:
        """
        Draw the network-area diagram of a whole network (voltage levels and the
        branches between them) and return a link to the SVG. On a large network it is
        dense: for one substation, use plot_substation_single_line_diagram.

        Args:
            network_id (str, optional): Default: the current network.

        Returns:
            str: The URL of the SVG image.
        """
        session_id = get_session_id(ctx)

        if network_id is None:
            network_id = self.get_proxy(session_id).current_network_id
        logger.debug(f"Generating visualization for network '{network_id}'")

        if network_id is None:
            msg = "No network specified and no current network selected"
            logger.warning(msg)
            return msg

        if network_id not in self.get_proxy(session_id).networks:
            msg = f"Network '{network_id}' not found"
            logger.warning(msg)
            return msg

        try:
            # Get SVG data as bytes
            image_data = self.get_proxy(session_id).create_network_visualization_bytes(
                network_id
            )

            filename = f"network_{network_id}_visualization.svg"
            link_info = generate_download_link(
                filename=filename,
                file_data=image_data,
                download_base_url=DOWNLOAD_BASE_URL,
                expiry_seconds=DOWNLOAD_LINK_EXPIRY_SECONDS,
            )

            logger.debug(
                f"Generated visualization URL for network '{network_id}': {link_info['download_url']}"
            )
            return link_info["download_url"]

        except Exception as e:  # noqa: BLE001
            msg = f"Failed to create visualization: {e}"
            logger.error(msg)
            return msg
