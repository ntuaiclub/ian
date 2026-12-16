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

from enum import Enum

import typer

from ian.gateways.local_chat import ChatIdentity

app = typer.Typer(help="NTUAI Agent service commands.")


class WebhookPlatform(str, Enum):
    all = "all"
    fb = "fb"
    line = "line"


def _configure_service_metrics(component: str) -> None:
    from ian.config import (
        OTEL_EXPORTER_OTLP_ENDPOINT,
        OTEL_METRIC_EXPORT_INTERVAL,
        OTEL_METRICS_EXPORTER,
        OTEL_SERVICE_NAME,
    )
    from ian.infrastructure.metrics import configure_metrics

    configure_metrics(
        f"{OTEL_SERVICE_NAME}-{component}",
        exporter=OTEL_METRICS_EXPORTER,
        endpoint=OTEL_EXPORTER_OTLP_ENDPOINT,
        export_interval_millis=OTEL_METRIC_EXPORT_INTERVAL,
    )


@app.command()
def mcp(
    host: str = typer.Option("0.0.0.0", "--host", help="HTTP server host."),
    port: int = typer.Option(5191, "--port", help="HTTP server port."),
) -> None:
    """Run the MCP server."""
    _configure_service_metrics("mcp")

    from ian.gateways.mcp_server import run_mcp_server

    run_mcp_server(host=host, port=port)


@app.command()
def webhook(
    platform: WebhookPlatform = typer.Option(
        WebhookPlatform.all,
        "--platform",
        help="Webhook routes to enable: all, fb, or line.",
    ),
) -> None:
    """Run the Facebook/LINE webhook server."""
    _configure_service_metrics("webhook")

    from ian.gateways.webhook_server import run_webhook_server

    run_webhook_server(platform=platform.value)


@app.command()
def reminder(
    daemon: bool = typer.Option(False, "--daemon", help="Run as daemon, trigger daily at 19:00 UTC+8."),
    dry: bool = typer.Option(False, "--dry", help="Dry run, no messages sent."),
    date: str | None = typer.Option(None, "--date", help="Check specific date (YYYY/MM/DD)."),
) -> None:
    """Run the daily event reminder."""
    _configure_service_metrics("reminder")

    from ian.entrypoints.reminder import daemon_loop, run_once

    if daemon:
        daemon_loop()
    else:
        run_once(target_date=date, dry=dry)


@app.command()
def discord() -> None:
    """Run the Discord bot."""
    _configure_service_metrics("discord")

    from ian.gateways.discord_bot import run_discord_bot

    run_discord_bot()


@app.command()
def chat(
    identity: ChatIdentity = typer.Option(ChatIdentity.visitor, "--identity", help="Test identity."),
    timeout: int = typer.Option(120, "--timeout", min=1, help="Request timeout in seconds."),
) -> None:
    """Chat locally using test platform identities (real tools and services)."""
    _configure_service_metrics("chat")

    from ian.gateways.local_chat import run_local_chat

    run_local_chat(identity=identity, timeout=timeout)


@app.command()
def serve(
    mcp_port: int = typer.Option(5191, "--mcp-port", help="MCP HTTP server port."),
    health_timeout: int = typer.Option(90, "--health-timeout", help="Seconds to wait for MCP health."),
) -> None:
    """Run the full Ian service stack."""
    from ian.entrypoints.supervisor import serve_all

    raise SystemExit(serve_all(mcp_port=mcp_port, health_timeout=health_timeout))


if __name__ == "__main__":
    app()
