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

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from ian import cli


runner = CliRunner()


def _capture_metrics_configuration(monkeypatch):
    components = []
    monkeypatch.setattr(
        cli,
        "_configure_service_metrics",
        lambda component: components.append(component),
    )
    return components


def test_cli_lists_service_commands():
    result = runner.invoke(cli.app, ["--help"])

    assert result.exit_code == 0
    assert "mcp" in result.output
    assert "webhook" in result.output
    assert "reminder" in result.output
    assert "discord" in result.output
    assert "serve" in result.output
    assert "chat" in result.output


@pytest.mark.parametrize(
    ("args", "module_name", "entrypoint", "kwargs", "expected_components"),
    [
        pytest.param(
            ["chat", "--identity", "staff", "--timeout", "30"],
            "ian.gateways.local_chat",
            "run_local_chat",
            {"identity": cli.ChatIdentity.staff, "timeout": 30},
            ["chat"],
            id="chat",
        ),
        pytest.param(
            ["mcp", "--host", "127.0.0.1", "--port", "6000"],
            "ian.gateways.mcp_server",
            "run_mcp_server",
            {"host": "127.0.0.1", "port": 6000},
            ["mcp"],
            id="mcp",
        ),
        pytest.param(
            ["serve", "--mcp-port", "6001", "--health-timeout", "10"],
            "ian.entrypoints.supervisor",
            "serve_all",
            {"mcp_port": 6001, "health_timeout": 10},
            [],
            id="serve",
        ),
        pytest.param(
            ["webhook", "--platform", "line"],
            "ian.gateways.webhook_server",
            "run_webhook_server",
            {"platform": "line"},
            ["webhook"],
            id="webhook",
        ),
        pytest.param(
            ["discord"],
            "ian.gateways.discord_bot",
            "run_discord_bot",
            {},
            ["discord"],
            id="discord",
        ),
    ],
)
def test_service_command_delegates_options_and_configures_metrics(
    monkeypatch, args, module_name, entrypoint, kwargs, expected_components
):
    run = Mock(return_value=0)
    components = _capture_metrics_configuration(monkeypatch)
    monkeypatch.setitem(sys.modules, module_name, SimpleNamespace(**{entrypoint: run}))

    result = runner.invoke(cli.app, args)

    assert result.exit_code == 0
    run.assert_called_once_with(**kwargs)
    assert components == expected_components


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["chat", "--identity", "admin"], id="invalid-identity"),
        pytest.param(["chat", "--timeout", "0"], id="invalid-timeout"),
        pytest.param(["webhook", "--platform", "slack"], id="invalid-platform"),
    ],
)
def test_service_command_rejects_invalid_options(args):
    assert runner.invoke(cli.app, args).exit_code == 2


def test_configure_service_metrics_builds_component_resource_name(monkeypatch):
    calls = []
    monkeypatch.setattr("ian.config.OTEL_SERVICE_NAME", "ian-test")
    monkeypatch.setattr("ian.config.OTEL_METRICS_EXPORTER", "none")
    monkeypatch.setattr("ian.config.OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4317")
    monkeypatch.setattr("ian.config.OTEL_METRIC_EXPORT_INTERVAL", 1234)
    monkeypatch.setattr(
        "ian.infrastructure.metrics.configure_metrics",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    cli._configure_service_metrics("mcp")

    assert calls == [
        (
            ("ian-test-mcp",),
            {
                "exporter": "none",
                "endpoint": "http://collector:4317",
                "export_interval_millis": 1234,
            },
        )
    ]


def test_reminder_command_delegates_to_app(monkeypatch):
    calls = []
    metrics_components = _capture_metrics_configuration(monkeypatch)

    def fake_main(target_date=None, dry=False, daemon=False):
        calls.append({"target_date": target_date, "dry": dry, "daemon": daemon})

    monkeypatch.setitem(
        sys.modules,
        "ian.entrypoints.reminder",
        SimpleNamespace(
            run_once=fake_main,
            daemon_loop=lambda: fake_main(daemon=True),
        ),
    )

    result = runner.invoke(cli.app, ["reminder", "--dry", "--date", "2026/03/07"])

    assert result.exit_code == 0
    assert calls == [{"target_date": "2026/03/07", "dry": True, "daemon": False}]
    assert metrics_components == ["reminder"]


def test_reminder_daemon_command_delegates_to_daemon_loop(monkeypatch):
    calls = []
    metrics_components = _capture_metrics_configuration(monkeypatch)
    monkeypatch.setitem(
        sys.modules,
        "ian.entrypoints.reminder",
        SimpleNamespace(
            run_once=lambda **_kwargs: calls.append("once"),
            daemon_loop=lambda: calls.append("daemon"),
        ),
    )

    result = runner.invoke(cli.app, ["reminder", "--daemon"])

    assert result.exit_code == 0
    assert calls == ["daemon"]
    assert metrics_components == ["reminder"]
