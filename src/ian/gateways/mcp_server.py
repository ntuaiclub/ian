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

"""MCP HTTP application: routes, authentication, and process startup."""

import warnings

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
import uvicorn

from ian.bootstrap import get_application
from ian.config import MCP_AUTH_SECRET
from ian.gateways.mcp_middleware import McpCallerMiddleware
from ian.gateways.mcp_tools import mcp
from ian.infrastructure.mcp_auth import validate_mcp_secret
from ian.utils.logging import log_event

warnings.filterwarnings("ignore", message="pkg_resources is deprecated")

application = get_application()
health_service = application.health
rag_service = application.rag


def configure_health_routes() -> None:
    async def health_check(_request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def readiness_check(_request) -> JSONResponse:
        report = await health_service.readiness()
        return JSONResponse(
            report.as_dict(),
            status_code=200 if report.ready else 503,
        )

    mcp._custom_starlette_routes = [
        Route("/health", health_check, methods=["GET"]),
        Route("/ready", readiness_check, methods=["GET"]),
    ]


def create_mcp_app() -> Starlette:
    validate_mcp_secret(MCP_AUTH_SECRET)
    configure_health_routes()

    app = mcp.streamable_http_app()
    app.add_middleware(McpCallerMiddleware, secret=MCP_AUTH_SECRET)
    return app


def run_mcp_server(
    host: str = "0.0.0.0",
    port: int = 5191,
) -> None:
    app = create_mcp_app()

    try:
        rag_service.initialize()
    except Exception as e:
        log_event(
            "operation_failed",
            "mcp_server",
            level="error",
            status="error",
            operation="initialize_data_sources",
            error=e,
        )

    log_event(
        "service_started",
        "mcp_server",
        status="running",
        service="mcp_server",
        transport="streamable_http",
        host=host,
        port=port,
    )

    uvicorn.run(app, host=host, port=port, log_level="info")
