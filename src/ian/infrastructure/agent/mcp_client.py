#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Copyright (c) 2026 NTU AI Club
#
# This file is part of Ian, an open-source AI agent framework developed
# and maintained by NTU AI Club.
#
# Ian is licensed under the GNU General Public License, either version 3
# of the License, or (at your option) any later version.
#
# Ian is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Ian. If not, see <https://www.gnu.org/licenses/>.
#

"""Authenticated client for Ian's own MCP tools."""

from collections.abc import Awaitable, Callable

from langchain_core.messages import ToolMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langchain_mcp_adapters.sessions import Connection, StreamableHttpConnection
from langgraph.types import Command
from mcp.types import CallToolResult

from ian.config import MCP_AUTH_SECRET, MCP_SERVER_URL
from ian.infrastructure.mcp_auth import McpCallerAuth, require_caller
from ian.utils.logging import request_correlation_id, request_platform


mcp_config: dict[str, StreamableHttpConnection] = {
    "Retriever": {
        "url": MCP_SERVER_URL,
        "transport": "streamable_http",
    },
}


async def correlate_mcp_tool(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """Replace correlation headers with the current request's trusted values."""
    require_caller()
    trusted = {"X-Ian-Platform": request_platform.get()}
    if correlation_id := request_correlation_id.get():
        trusted["X-Correlation-ID"] = correlation_id

    overridden = {name.lower() for name in trusted}
    headers = {
        key: value
        for key, value in (request.headers or {}).items()
        if key.lower() not in overridden
    }
    return await handler(request.override(headers=headers | trusted))


def create_mcp_client() -> MultiServerMCPClient:
    auth = McpCallerAuth(MCP_AUTH_SECRET)
    connections: dict[str, Connection] = {
        name: {**connection, "auth": auth}
        for name, connection in mcp_config.items()
    }

    return MultiServerMCPClient(
        connections, tool_interceptors=[correlate_mcp_tool]
    )
