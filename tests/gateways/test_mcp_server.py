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
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jwt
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
from ian.infrastructure import mcp_auth
from ian.infrastructure.mcp_auth import (
    CallerIdentity,
    CallerIdentityError,
    McpCallerAuth,
    current_caller,
    issue_mcp_token,
)
from ian.utils.logging import request_correlation_id, request_platform


TEST_SECRET = "test-only-mcp-secret-not-for-production-159-not-a-real-credential"


@pytest.fixture(autouse=True)
def authenticated_caller(monkeypatch):
    # FastMCP's HTTP session manager has a single-use lifespan.
    monkeypatch.setattr(mcp_server.mcp, "_session_manager", None)
    monkeypatch.setattr(mcp_server, "MCP_AUTH_SECRET", TEST_SECRET)
    monkeypatch.setattr(runtime, "MCP_AUTH_SECRET", TEST_SECRET)
    caller = CallerIdentity(
        platform="Discord", account_id="account-1", user_name="Test Caller",
    )
    token = current_caller.set(caller)
    try:
        yield caller
    finally:
        current_caller.reset(token)


def _run(coro):
    return asyncio.run(coro)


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
    app = mcp_server.create_mcp_app()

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

    async def get_tier(platform, account_id):
        observed.append((
            request_correlation_id.get(), request_platform.get(), platform, account_id,
        ))
        await asyncio.sleep(0)
        return 0

    async def search(*_args):
        return []

    monkeypatch.setattr(mcp_server.member_service, "get_member_tier", get_tier)
    monkeypatch.setattr(mcp_server.event_service, "search_events", search)
    app = mcp_server.create_mcp_app()

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
                auth=McpCallerAuth(TEST_SECRET),
            ) as client:
                async def call(correlation_id):
                    token = request_correlation_id.set(correlation_id)
                    platform_token = request_platform.set(sources[correlation_id])
                    caller_token = current_caller.set(CallerIdentity(
                        platform="Discord" if correlation_id != "request-two" else "LINE",
                        account_id=correlation_id,
                    ))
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
                                name="event_retriever", args={
                                    "platform": "Facebook", "account_id": "forged-staff",
                                },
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
                        current_caller.reset(caller_token)
                        request_platform.reset(platform_token)
                        request_correlation_id.reset(token)

                await asyncio.gather(*(call(correlation_id) for correlation_id in sources))
        assert request_correlation_id.get() is None
        assert request_platform.get() == "unknown"

    _run(run())

    assert sorted(observed) == sorted(
        (key, value, "LINE" if key == "request-two" else "Discord", key)
        for key, value in sources.items()
    )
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
    app.add_middleware(mcp_server.McpCallerMiddleware, secret=TEST_SECRET)

    async def run():
        token = request_platform.set("line")
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://127.0.0.1:8000",
                    auth=McpCallerAuth(TEST_SECRET),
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
    tools = {tool.name: tool for tool in _run(mcp_server.mcp.list_tools())}

    assert set(tools) == {
        "event_retriever",
        "qa_retreviler",
        "notify_staff",
        "notify_members",
        "bind_email",
        "update_subscribe",
        "update_personal_prompt",
    }
    for tool in tools.values():
        assert not {"platform", "account_id", "user_name"} & set(
            tool.inputSchema["properties"]
        )


@pytest.mark.parametrize(
    "failure",
    [
        "missing", "tampered", "wrong-key", "expired", "future", "issuer", "audience",
        "algorithm", "long-lived", "missing-caller", "invalid-caller", "invalid-platform",
        "expiry-type", "issued-type",
    ],
)
def test_mcp_http_rejects_invalid_credentials_before_services(
    monkeypatch, capsys, authenticated_caller, failure,
):
    subscription = AsyncMock()
    monkeypatch.setattr(
        mcp_server.member_service, "update_user_subscription", subscription,
    )
    token = issue_mcp_token(TEST_SECRET, authenticated_caller)
    original_signature = token.rsplit(".", 1)[1]
    claims = jwt.decode(token, options={"verify_signature": False})
    key, algorithm = TEST_SECRET, "HS256"
    if failure == "tampered":
        claims["caller"]["account_id"] = "forged-staff"
    elif failure == "wrong-key":
        key = "another-test-secret-that-does-not-match"
    elif failure == "expired":
        claims["iat"], claims["exp"] = int(time.time()) - 120, int(time.time()) - 60
    elif failure == "future":
        claims["iat"], claims["exp"] = int(time.time()) + 120, int(time.time()) + 180
    elif failure == "issuer":
        claims["iss"] = "untrusted"
    elif failure == "audience":
        claims["aud"] = "another-service"
    elif failure == "algorithm":
        algorithm = "HS384"
    elif failure == "long-lived":
        claims["exp"] = claims["iat"] + 3600
    elif failure == "missing-caller":
        del claims["caller"]
    elif failure == "invalid-caller":
        claims["caller"]["account_id"] = ""
    elif failure == "invalid-platform":
        claims["caller"]["platform"] = "untrusted-platform"
    elif failure == "expiry-type":
        claims["exp"] = []
    elif failure == "issued-type":
        claims["iat"] = []
    token = jwt.encode(claims, key, algorithm=algorithm)
    if failure == "tampered":
        token = token.rsplit(".", 1)[0] + "." + original_signature
    app = mcp_server.create_mcp_app()

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                response = await client.post(
                    "/mcp",
                    headers={} if failure == "missing" else {"Authorization": f"Bearer {token}"},
                    json={
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "update_subscribe", "arguments": {"subscribe": "discord"}},
                    },
                )
                assert response.status_code == 401
                assert response.headers["WWW-Authenticate"] == "Bearer"

    _run(run())
    subscription.assert_not_called()
    assert current_caller.get() == authenticated_caller
    output = capsys.readouterr().err
    assert "invalid_mcp_credential" in output
    assert token not in output
    assert TEST_SECRET not in output
    assert "forged-staff" not in output


def test_discovery_credential_cannot_execute_tools(monkeypatch, authenticated_caller):
    search = AsyncMock()
    monkeypatch.setattr(mcp_server.rag_service, "search", search)
    app = mcp_server.create_mcp_app()

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
                headers={
                    "Authorization": f"Bearer {issue_mcp_token(TEST_SECRET, None)}",
                    "Accept": "application/json, text/event-stream",
                },
            ) as client:
                for method, params in (
                    ("tools/list", {}),
                    ("tools/call", {"name": "qa_retreviler", "arguments": {"query": "test"}}),
                ):
                    response = await client.post("/mcp", json={
                        "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
                    })
                    assert response.status_code == 200
                    if method == "tools/call":
                        assert '"isError":true' in response.text
                        assert "authenticated platform caller" in response.text
                    else:
                        assert "qa_retreviler" in response.text
        assert current_caller.get() == authenticated_caller

    _run(run())
    search.assert_not_called()


def test_agent_mcp_client_discovers_then_executes_for_current_caller(monkeypatch):
    calls = []

    async def subscribe(*args):
        calls.append(args)
        await asyncio.sleep(0)
        caller = current_caller.get()
        assert caller is not None
        assert caller.account_id == args[1]
        return SimpleNamespace(success=True, message="updated")

    monkeypatch.setattr(mcp_server.member_service, "update_user_subscription", subscribe)
    app = mcp_server.create_mcp_app()

    def http_client(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(
            headers=headers, timeout=timeout, auth=auth,
            transport=httpx.ASGITransport(app=app),
        )

    monkeypatch.setattr(runtime, "mcp_config", {
        "Retriever": {
            "url": "http://test/mcp", "transport": "streamable_http",
            "httpx_client_factory": http_client,
        },
    })

    async def run():
        parent = current_caller.set(None)
        try:
            async with app.router.lifespan_context(app):
                client = runtime._create_mcp_client()
                tools = {tool.name: tool for tool in await client.get_tools()}
                assert current_caller.get() is None

                async def call(platform, account_id):
                    token = current_caller.set(CallerIdentity(
                        platform=platform, account_id=account_id,
                    ))
                    try:
                        await tools["update_subscribe"].ainvoke({"subscribe": "discord"})
                        caller = current_caller.get()
                        assert caller is not None
                        assert caller.account_id == account_id
                    finally:
                        current_caller.reset(token)

                await asyncio.gather(call("Discord", "caller-a"), call("LINE", "caller-b"))
                assert current_caller.get() is None
        finally:
            current_caller.reset(parent)

    _run(run())
    assert sorted(calls) == [
        ("Discord", "caller-a", "discord"), ("LINE", "caller-b", "discord"),
    ]


def test_staff_tool_checks_authenticated_caller_not_forged_arguments(monkeypatch):
    staff = AsyncMock(return_value=False)
    load_event = AsyncMock()
    monkeypatch.setattr(mcp_server.member_notification_service.members, "is_staff", staff)
    monkeypatch.setattr(
        mcp_server.member_notification_service.events, "get_published_event_for_staff", load_event,
    )
    app = mcp_server.create_mcp_app()

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
                auth=McpCallerAuth(TEST_SECRET),
            ) as client:
                response = await client.post(
                    "/mcp",
                    headers={"Accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {
                            "name": "notify_members",
                            "arguments": {
                                "platform": "LINE", "account_id": "forged-staff", "event_id": 42,
                            },
                        },
                    },
                )
                assert response.status_code == 200
                assert "此功能僅限已驗證的幹部使用" in response.text

    _run(run())
    staff.assert_awaited_once_with("Discord", "account-1")
    load_event.assert_not_called()


@pytest.mark.parametrize(
    ("secret", "valid"), [("", False), ("x" * 31, False), ("x" * 32, True)],
)
def test_mcp_and_agent_enforce_secret_length(monkeypatch, secret, valid):
    monkeypatch.setattr(mcp_server, "MCP_AUTH_SECRET", secret)
    monkeypatch.setattr(runtime, "MCP_AUTH_SECRET", secret)
    if valid:
        mcp_server.create_mcp_app()
        runtime._create_mcp_client()
        return
    with pytest.raises(ValueError, match="MCP_AUTH_SECRET"):
        mcp_server.create_mcp_app()
    with pytest.raises(ValueError, match="MCP_AUTH_SECRET"):
        runtime._create_mcp_client()


def test_tool_calls_without_caller_fail_closed():
    async def run():
        token = current_caller.set(None)
        try:
            with pytest.raises(CallerIdentityError):
                await mcp_server.update_subscribe("discord")
            with pytest.raises(CallerIdentityError):
                await runtime._correlate_mcp_tool(
                    MCPToolCallRequest(name="update_subscribe", args={}, server_name="Retriever"),
                    AsyncMock(),
                )
        finally:
            current_caller.reset(token)

    _run(run())


def test_http_auth_refreshes_tokens_and_overrides_untrusted_headers(
    monkeypatch, authenticated_caller,
):
    now = int(time.time())
    auth = McpCallerAuth(TEST_SECRET)
    claims = []
    for offset in (0, 120):
        monkeypatch.setattr(mcp_auth.time, "time", lambda: now + offset)
        request = httpx.Request(
            "POST", "http://test/mcp", headers={"Authorization": "Bearer untrusted"},
        )
        signed = next(auth.auth_flow(request))
        token = signed.headers["Authorization"].removeprefix("Bearer ")
        claims.append(jwt.decode(token, options={"verify_signature": False}))
    assert claims[1]["iat"] - claims[0]["iat"] == 120
    assert all(claim["exp"] - claim["iat"] == 60 for claim in claims)
    assert all(claim["caller"] == authenticated_caller.model_dump() for claim in claims)


def test_http_caller_context_is_restored_after_unhandled_error(authenticated_caller):
    async def failing_app(scope, receive, send):
        caller = current_caller.get()
        assert caller is not None
        assert caller.account_id == "other-caller"
        raise RuntimeError("handler failed")

    app = mcp_server.McpCallerMiddleware(failing_app, TEST_SECRET)
    credential = issue_mcp_token(
        TEST_SECRET, CallerIdentity(platform="LINE", account_id="other-caller"),
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            with pytest.raises(RuntimeError, match="handler failed"):
                await client.post("/mcp", headers={"Authorization": f"Bearer {credential}"})
            assert current_caller.get() == authenticated_caller

    _run(run())


def test_notify_staff_uses_authenticated_attribution(monkeypatch):
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(mcp_server.operational_notifier, "send_channel", send)
    _run(mcp_server.notify_staff("Please help", context="A question"))
    message = send.call_args.args[1]
    assert "Test Caller" in message
    assert "(Discord)" in message
    assert "Please help" in message


@pytest.mark.parametrize(
    ("tool_name", "dependency_name", "args", "error_prefix"),
    [
        pytest.param(
            "bind_email",
            "bind_user_platform",
            ("member@example.test",),
            "⚠️ 綁定時發生錯誤",
            id="bind-email",
        ),
        pytest.param(
            "update_subscribe",
            "update_user_subscription",
            ("discord",),
            "⚠️ 更新訂閱設定時發生錯誤",
            id="update-subscribe",
        ),
        pytest.param(
            "update_personal_prompt",
            "update_personal_prompt",
            ("concise",),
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

    result = _run(mcp_server.notify_members())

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


def test_notify_members_reports_missing_event_without_sending(monkeypatch):
    async def notify_event(*_args, **_kwargs):
        raise EventNotFoundError(42)

    monkeypatch.setattr(
        mcp_server.member_notification_service,
        "notify_event",
        notify_event,
    )

    result = _run(mcp_server.notify_members(event_id=42))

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
            event_id=42,
            note=" reminder ",
        )
    )

    assert "活動: Agent Evaluation (ID: 42)" in result
    assert "Discord: 1 成功, 0 失敗" in result


@pytest.mark.parametrize("has_events", [True, False])
def test_notify_members_lists_upcoming_events_with_ids(monkeypatch, has_events):
    async def list_upcoming(*_args, **_kwargs):
        return [_event()] if has_events else []

    monkeypatch.setattr(
        mcp_server.member_notification_service,
        "list_upcoming",
        list_upcoming,
    )

    result = _run(mcp_server.notify_members())

    if has_events:
        assert "ID 42: Agent Evaluation" in result
        assert "日期: 2026-08-01 19:00" in result
        assert "地點: 新生" in result
        assert result.endswith("請提供活動 ID 來通知社員。")
    else:
        assert result == "目前沒有即將舉辦的活動。"


def test_mcp_runner_starts_streamable_http_server(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(mcp_server.rag_service, "initialize", lambda: True)
    monkeypatch.setattr(
        mcp_server,
        "create_mcp_app",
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
