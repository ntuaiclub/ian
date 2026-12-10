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

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from mcp.types import CallToolResult

from ian.application.member_notifications import (
    EventNotFoundError,
    EventNotificationResult,
)
from ian.application.health import ReadinessCheck, ReadinessReport
from ian.application.notifications import DeliveryReport
from ian.application.rag import RagSearchResult
from ian.domain.events import Event
from ian.gateways import mcp_server
from ian.infrastructure.agent import runtime
from ian.utils.logging import request_correlation_id, request_platform


def _run(coro):
    return asyncio.run(coro)


def test_initialize_dependencies_delegates_to_rag_service(monkeypatch):
    calls = []
    monkeypatch.setattr(
        mcp_server.rag_service,
        "initialize",
        lambda: calls.append(True) or True,
    )

    mcp_server.initialize_dependencies()

    assert calls == [True]


def test_health_check_reports_liveness_without_readiness_probe(monkeypatch):
    monkeypatch.setattr(
        mcp_server.health_service,
        "readiness",
        lambda: (_ for _ in ()).throw(AssertionError("must not probe")),
    )

    response = _run(mcp_server.health_check(None))

    assert response.status_code == 200
    assert json.loads(bytes(response.body)) == {"status": "ok"}


@pytest.mark.parametrize(
    ("ready", "status_code"),
    [(True, 200), (False, 503)],
)
def test_readiness_check_uses_aggregate_status(monkeypatch, ready, status_code):
    report = ReadinessReport(
        (ReadinessCheck("rag", ready=ready, reason=None if ready else "failed"),)
    )

    async def readiness():
        return report

    monkeypatch.setattr(mcp_server.health_service, "readiness", readiness)

    response = _run(mcp_server.readiness_check(None))

    assert response.status_code == status_code
    assert json.loads(bytes(response.body))["status"] == (
        "ready" if ready else "not_ready"
    )


def test_mcp_configures_liveness_and_readiness_routes():
    mcp_server.configure_health_routes()

    assert [route.path for route in mcp_server.mcp._custom_starlette_routes] == [
        "/health",
        "/ready",
    ]


def test_mcp_asgi_app_serves_health_routes(monkeypatch):
    report = ReadinessReport((ReadinessCheck("rag", ready=False),))

    async def readiness_report():
        return report

    monkeypatch.setattr(mcp_server.health_service, "readiness", readiness_report)
    mcp_server.configure_health_routes()
    app = mcp_server.mcp.streamable_http_app()

    async def request_routes():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            return await client.get("/health"), await client.get("/ready")

    health_response, readiness_response = _run(request_routes())

    assert health_response.status_code == 200
    assert health_response.json() == {"status": "ok"}
    assert readiness_response.status_code == 503
    assert readiness_response.json()["status"] == "not_ready"


def test_mcp_http_calls_preserve_request_correlation_and_isolate_context(
    monkeypatch, capsys
):
    observed = []
    sources = {
        "request-one": "discord", "request-two": "line", "request-local": "local",
    }

    async def get_tier(*_args):
        observed.append((request_correlation_id.get(), request_platform.get()))
        await asyncio.sleep(0)
        return 0

    async def search(*_args):
        return []

    monkeypatch.setattr(mcp_server.member_service, "get_member_tier", get_tier)
    monkeypatch.setattr(mcp_server.event_service, "search_events", search)
    app = mcp_server.mcp.streamable_http_app()

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                async def call(correlation_id):
                    token = request_correlation_id.set(correlation_id)
                    platform_token = request_platform.set(sources[correlation_id])
                    try:
                        async def send(request):
                            assert request.headers["X-Existing"] == "preserved"
                            assert request.headers["X-Ian-Platform"] == sources[correlation_id]
                            assert sum(
                                key.lower() == "x-ian-platform" for key in request.headers
                            ) == 1
                            response = await client.post(
                                "/mcp",
                                headers={
                                    **(request.headers or {}),
                                    "Accept": "application/json, text/event-stream",
                                },
                                json={
                                    "jsonrpc": "2.0",
                                    "id": correlation_id,
                                    "method": "tools/call",
                                    "params": {
                                        "name": request.name,
                                        "arguments": request.args,
                                    },
                                },
                            )
                            assert response.status_code == 200
                            assert "未找到可查看的活動資訊。" in response.text
                            return CallToolResult(content=[])

                        await runtime._correlate_mcp_tool(
                            MCPToolCallRequest(
                                name="event_retriever", args={"platform": "Facebook"},
                                server_name="Retriever",
                                headers={
                                    "X-Existing": "preserved",
                                    "x-ian-platform": "facebook",
                                    "x-correlation-id": "untrusted-id",
                                },
                            ),
                            send,
                        )
                        assert request_correlation_id.get() == correlation_id
                        assert request_platform.get() == sources[correlation_id]
                    finally:
                        request_platform.reset(platform_token)
                        request_correlation_id.reset(token)

                await asyncio.gather(*(call(correlation_id) for correlation_id in sources))
        assert request_correlation_id.get() is None
        assert request_platform.get() == "unknown"

    _run(run())

    assert sorted(observed) == sorted(sources.items())
    entries = [
        json.loads(line) for line in capsys.readouterr().err.splitlines()
        if line.startswith("{")
    ]
    completed = [entry for entry in entries if entry["event"] == "tool_completed"]
    assert {entry["correlation_id"] for entry in completed} == {
        "request-one", "request-two", "request-local",
    }
    assert {
        entry["correlation_id"]: entry["platform"] for entry in completed
    } == sources


@pytest.mark.parametrize("source", [None, "private-platform"])
def test_direct_mcp_calls_use_unknown_source_without_trusting_tool_arguments(
    monkeypatch, capsys, source,
):
    observed = []
    metric_records = []

    async def get_tier(*_args):
        observed.append(request_platform.get())
        raise RuntimeError("private dependency failure")

    monkeypatch.setattr(mcp_server.member_service, "get_member_tier", get_tier)
    monkeypatch.setattr(
        mcp_server.metrics_service, "record_mcp_tool",
        lambda tool, outcome, duration, *, platform: metric_records.append(
            (tool, outcome, platform)
        ),
    )
    server = mcp_server.FastMCP(stateless_http=True)
    server.tool(name="event_retriever")(mcp_server.event_retriever)
    app = server.streamable_http_app()

    async def run():
        token = request_platform.set("line")
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://127.0.0.1:8000",
                ) as client:
                    headers = {"Accept": "application/json, text/event-stream"}
                    if source is not None:
                        headers["X-Ian-Platform"] = source
                    response = await client.post("/mcp", headers=headers, json={
                        "jsonrpc": "2.0", "id": "request", "method": "tools/call",
                        "params": {
                            "name": "event_retriever",
                            "arguments": {"platform": "Discord", "account_id": "account"},
                        },
                    })
                    assert response.status_code == 200
            assert request_platform.get() == "line"
        finally:
            request_platform.reset(token)

    _run(run())

    assert observed == ["unknown"]
    assert metric_records == [("event_retriever", "failure", "unknown")]
    output = capsys.readouterr().err
    assert ("invalid_source_platform" in output) == (source is not None)
    assert "private-platform" not in output


@pytest.mark.parametrize("failure", ["tool", "metrics"])
def test_mcp_source_context_is_restored_even_when_cleanup_fails(monkeypatch, failure):
    def record(*_args, **_kwargs):
        if failure == "metrics":
            raise RuntimeError("metrics failure")

    monkeypatch.setattr(mcp_server.metrics_service, "record_mcp_tool", record)

    @mcp_server._instrument_mcp_tool("event_retriever")
    async def tool():
        assert request_platform.get() == "unknown"
        if failure == "tool":
            raise RuntimeError("tool failure")

    async def run():
        platform_token = request_platform.set("local")
        correlation_token = request_correlation_id.set("parent-request")
        try:
            with pytest.raises(RuntimeError, match=f"{failure} failure"):
                await tool()
            assert request_platform.get() == "local"
            assert request_correlation_id.get() == "parent-request"
        finally:
            request_correlation_id.reset(correlation_token)
            request_platform.reset(platform_token)

    _run(run())


def test_qa_retriever_reports_uninitialized_rag(monkeypatch):
    monkeypatch.setattr(mcp_server.rag_service, "is_initialized", lambda: False)

    result = _run(mcp_server.search_qa_chunks_by_semantics("社課時間"))

    assert result == "錯誤：RAG 系統未初始化，請檢查資料檔案是否存在"


def test_qa_retriever_formats_application_results(monkeypatch):
    monkeypatch.setattr(mcp_server.rag_service, "is_initialized", lambda: True)

    async def search(query, top_k):
        assert (query, top_k) == ("社課時間", 3)
        return [
            RagSearchResult(
                content="問題：社課時間？\n答案：星期四",
                score=0.8,
                methods="BM25+Semantic",
                source="faq",
                content_type="faq",
                tags=("社課", "時間"),
            )
        ]

    monkeypatch.setattr(mcp_server.rag_service, "search", search)

    result = _run(mcp_server.search_qa_chunks_by_semantics("社課時間", top_k=3))

    assert "相關度: 0.800" in result
    assert "搜尋方法: BM25+Semantic" in result
    assert "問題：社課時間？" in result
    assert "來源：faq" in result
    assert "類型：FAQ" in result
    assert "標籤：社課, 時間" in result


def test_mcp_exposes_supported_tool_set():
    tool_names = {tool.name for tool in _run(mcp_server.mcp.list_tools())}

    assert tool_names == {
        "event_retriever",
        "qa_retreviler",
        "notify_staff",
        "notify_members",
        "bind_email",
        "update_subscribe",
        "update_personal_prompt",
    }


@pytest.mark.parametrize(
    ("tool_name", "dependency_name", "args", "error_prefix"),
    [
        pytest.param(
            "bind_email",
            "bind_user_platform",
            ("member@example.test", "Discord", "account-1"),
            "⚠️ 綁定時發生錯誤",
            id="bind-email",
        ),
        pytest.param(
            "update_subscribe",
            "update_user_subscription",
            ("Discord", "account-1", "discord"),
            "⚠️ 更新訂閱設定時發生錯誤",
            id="update-subscribe",
        ),
        pytest.param(
            "update_personal_prompt",
            "update_personal_prompt",
            ("Discord", "account-1", "concise"),
            "⚠️ 更新個性備註時發生錯誤",
            id="update-personal-prompt",
        ),
    ],
)
def test_member_tool_wrappers_return_messages_and_handle_exceptions(
    monkeypatch, tool_name, dependency_name, args, error_prefix
):
    events = []
    metric_records = []
    monkeypatch.setattr(
        mcp_server,
        "log_event",
        lambda event, component, **fields: events.append(
            {"event": event, "component": component, **fields}
        ),
    )
    monkeypatch.setattr(
        mcp_server.metrics_service,
        "record_mcp_tool",
        lambda tool, outcome, duration, *, platform: metric_records.append((tool, outcome)),
    )
    tool = getattr(mcp_server, tool_name)

    async def success(*_args):
        return SimpleNamespace(message="service message", success=True)

    monkeypatch.setattr(mcp_server.member_service, dependency_name, success)
    assert _run(tool(*args)) == "service message"
    assert metric_records.pop() == (tool_name, "success")
    events.clear()

    async def fail(*_args):
        raise RuntimeError("service unavailable")

    monkeypatch.setattr(mcp_server.member_service, dependency_name, fail)
    assert _run(tool(*args)) == f"{error_prefix}：service unavailable"
    assert metric_records.pop() == (tool_name, "failure")
    assert events[:-1] == [
        {
            "event": "operation_failed",
            "component": "mcp_server",
            "level": "error",
            "platform": "Discord",
            "status": "error",
            "operation": tool_name,
            "account_id": "account-1",
            "error": events[0]["error"],
        }
    ]
    assert isinstance(events[0]["error"], RuntimeError)
    assert events[-1]["event"] == "tool_completed"
    assert events[-1]["status"] == "failure"


def test_notify_members_rejects_non_staff_before_loading_data(monkeypatch):
    async def reject(*_args, **_kwargs):
        raise mcp_server.StaffPermissionError

    monkeypatch.setattr(
        mcp_server.member_notification_service,
        "list_upcoming",
        reject,
    )

    result = _run(mcp_server.notify_members("Discord", "account-1"))

    assert "此功能僅限已驗證的幹部使用" in result


def _event(event_id=42, *, tier=0):
    return Event.model_validate(
        {
            "id": event_id,
            "title": "Agent Evaluation",
            "startDate": "2026-08-01T19:00:00+08:00",
            "endDate": "2026-08-01T21:00:00+08:00",
            "location": "新生",
            "minimumTier": tier,
            "slug": "agent-evaluation",
            "_status": "published",
        }
    )


def test_notify_members_sends_custom_notification(monkeypatch):
    delivery = DeliveryReport(total_members=2, discord_ok=1, discord_fail=1)
    logs = []
    metric_records = []

    async def notify_custom(platform, account_id, message):
        assert (platform, account_id) == ("Discord", "account-1")
        assert message == "  Custom alert  "
        return delivery

    monkeypatch.setattr(
        mcp_server.member_notification_service,
        "notify_custom",
        notify_custom,
    )

    async def send_channel(channel, message):
        logs.append((channel, message))
        return True

    monkeypatch.setattr(
        mcp_server.operational_notifier,
        "send_channel",
        send_channel,
    )
    monkeypatch.setattr(
        mcp_server.metrics_service,
        "record_mcp_tool",
        lambda tool, outcome, duration, *, platform: metric_records.append((tool, outcome)),
    )

    result = _run(
        mcp_server.notify_members(
            "Discord",
            "account-1",
            custom_message="  Custom alert  ",
        )
    )

    assert "通知對象: 2" in result
    assert "Discord: 1 成功, 1 失敗" in result
    assert len(logs) == 1
    assert metric_records == [("notify_members", "failure")]


def test_notify_members_reports_missing_event_without_sending(monkeypatch):
    async def notify_event(*_args, **_kwargs):
        raise EventNotFoundError(42)

    monkeypatch.setattr(
        mcp_server.member_notification_service,
        "notify_event",
        notify_event,
    )

    result = _run(mcp_server.notify_members("Discord", "account-1", event_id=42))

    assert result == "找不到 ID 為 42 的活動。"


def test_notify_members_sends_formatted_event_notification(monkeypatch):
    selected_event = _event(tier=2)
    delivery = DeliveryReport(total_members=1, discord_ok=1)

    async def notify_event(platform, account_id, event_id, note):
        assert (platform, account_id, event_id, note) == (
            "Discord",
            "account-1",
            42,
            " reminder ",
        )
        return EventNotificationResult(selected_event, delivery)

    monkeypatch.setattr(
        mcp_server.member_notification_service,
        "notify_event",
        notify_event,
    )

    result = _run(
        mcp_server.notify_members(
            "Discord",
            "account-1",
            event_id=42,
            note=" reminder ",
        )
    )

    assert "活動: Agent Evaluation (ID: 42)" in result
    assert "Discord: 1 成功, 0 失敗" in result


def test_notify_members_lists_upcoming_events_with_ids(monkeypatch):
    async def list_upcoming(*_args, **_kwargs):
        return [_event()]

    monkeypatch.setattr(
        mcp_server.member_notification_service,
        "list_upcoming",
        list_upcoming,
    )

    result = _run(mcp_server.notify_members("Discord", "account-1"))

    assert "ID 42: Agent Evaluation" in result
    assert "日期: 2026-08-01 19:00" in result
    assert "地點: 新生" in result


def test_mcp_runner_starts_streamable_http_server(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(mcp_server, "initialize_dependencies", lambda: None)
    monkeypatch.setattr(
        mcp_server.mcp,
        "streamable_http_app",
        lambda: "starlette-app",
    )
    import uvicorn

    monkeypatch.setattr(
        uvicorn,
        "run",
        lambda app, **kwargs: calls.append((app, kwargs)),
    )

    mcp_server.run_mcp_server(host="127.0.0.1", port=6000)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert calls == [
        (
            "starlette-app",
            {"host": "127.0.0.1", "port": 6000, "log_level": "info"},
        )
    ]
    entry = json.loads(captured.err)
    assert entry["event"] == "service_started"
    assert entry["component"] == "mcp_server"
    assert entry["transport"] == "streamable_http"
