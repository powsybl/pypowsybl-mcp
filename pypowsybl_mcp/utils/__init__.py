#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0
import os
import socket

from pypowsybl_mcp import DEFAULT_PORT


def get_local_ip():
    """Get the primary outbound IP (most reliable).
    This works even when multiple interfaces exist."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Doesn't need to be reachable
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    finally:
        s.close()
    return ip


def server_port() -> int:
    """The port the server listens on (MCP_PORT)."""
    return int(os.environ.get("MCP_PORT", DEFAULT_PORT))


def download_base_url(public_address: str | None, port: int) -> str:
    """The start of the download links.

    public_address is a URL, used as it is, or a host with or without its port;
    without it, the links use the local IP address.
    """
    address = (public_address or "").strip().rstrip("/")
    if "://" not in address:
        host = address or get_local_ip() or "localhost"
        address = f"http://{host}" if ":" in host else f"http://{host}:{port}"
    return f"{address}/download"


# Download link configuration
DOWNLOAD_BASE_URL = download_base_url(
    os.environ.get("MCP_PUBLIC_ADDRESS"), server_port()
)
DOWNLOAD_LINK_EXPIRY_SECONDS = int(
    os.environ.get("DOWNLOAD_LINK_EXPIRY_SECONDS", "3600")
)  # 1 hour
