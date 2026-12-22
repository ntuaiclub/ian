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

import pytest

from ian.application.gateway_request import GatewayRequest
from ian.application.metrics import ApplicationMetrics


class RecordingSink:
    def __init__(self):
        self.records = []

    def increment(self, name, value=1, attributes=None):
        self.records.append(("increment", name, value, attributes))

    def adjust(self, name, value, attributes=None):
        self.records.append(("adjust", name, value, attributes))

    def observe(self, name, value, attributes=None):
        self.records.append(("observe", name, value, attributes))

    def set_value(self, name, value, attributes=None):
        self.records.append(("set_value", name, value, attributes))


@pytest.mark.parametrize("platform", ["discord", "line", "facebook", "local", "unknown"])
def test_application_metrics_records_bounded_tool_metrics(platform):
    sink = RecordingSink()
    metrics = ApplicationMetrics(sink)

    metrics.record_mcp_tool("event_retriever", "success", 0.25, platform=platform)

    assert sink.records == [
        (
            "increment",
            "ian.mcp.tool.calls",
            1,
            {"tool": "event_retriever", "outcome": "success", "platform": platform},
        ),
        (
            "observe",
            "ian.mcp.tool.duration",
            0.25,
            {"tool": "event_retriever", "outcome": "success", "platform": platform},
        ),
    ]


def test_application_metrics_records_rag_state_and_search_results():
    sink = RecordingSink()
    metrics = ApplicationMetrics(sink)

    metrics.record_rag_initialization("success")
    metrics.record_rag_search("success", 0.1, result_count=3)

    assert ("set_value", "ian.rag.initialized", 1, None) in sink.records
    assert (
        "observe",
        "ian.rag.search.results",
        3,
        {"outcome": "success"},
    ) in sink.records


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("record_gateway_message", ("private-user-id", "success")),
        ("record_agent_call", ("private-error-text", 0.1)),
        ("record_mcp_tool", ("dynamic-private-tool", "success", 0.1)),
    ],
)
def test_application_metrics_rejects_unbounded_dimensions(method, args):
    metrics = ApplicationMetrics(RecordingSink())

    with pytest.raises(ValueError, match="Unsupported metrics"):
        getattr(metrics, method)(*args)


def test_tool_metrics_reject_unbounded_source_platforms():
    sink = RecordingSink()
    with pytest.raises(ValueError, match="Unsupported metrics source platform"):
        ApplicationMetrics(sink).record_mcp_tool(
            "event_retriever", "success", 0.1, platform="private-user-id",
        )
    assert sink.records == []


def test_gateway_lifecycle_counts_once_and_balances_in_flight(monkeypatch):
    sink = RecordingSink()
    monkeypatch.setattr("ian.application.gateway_request.time.monotonic", lambda: 10)
    request = GatewayRequest(ApplicationMetrics(sink), "line")
    request.stage = "delivery"
    monkeypatch.setattr("ian.application.gateway_request.time.monotonic", lambda: 10.25)
    request.degraded("identity")
    request.finish("error")
    request.finish("error")

    adjustments = [record[2] for record in sink.records if record[0] == "adjust"]
    assert adjustments == [1, -1]
    assert (
        "observe", "ian.gateway.request.duration", 0.25,
        {"platform": "line", "outcome": "error"},
    ) in sink.records
    issues = [record[3] for record in sink.records if record[1] == "ian.gateway.issues"]
    assert issues == [
        {"platform": "line", "stage": "identity", "severity": "degraded"},
        {"platform": "line", "stage": "delivery", "severity": "error"},
    ]
    assert sum(
        record[2] for record in sink.records if record[1] == "ian.gateway.messages"
    ) == 1
