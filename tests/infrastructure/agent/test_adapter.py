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
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ian.application.agent import AgentExecutionError, AgentRequest, AgentService
from ian.infrastructure.agent import (
    langgraph,
    logging,
    mcp_client,
    runtime,
    sessions,
    workflow,
)
from ian.infrastructure.agent.requests import QueuedRequest
from ian.infrastructure.mcp_auth import current_caller
from ian.utils.logging import request_correlation_id, request_platform


class FakeDiscord:
    def send_channel_message(self, channel_id, message):
        raise AssertionError("adapter construction must not send Discord messages")


@pytest.mark.asyncio
@pytest.mark.parametrize("source_platform", [None, "local"])
async def test_langgraph_adapter_maps_request_to_runtime(monkeypatch, source_platform):
    calls = []
    queued = []
    monkeypatch.setattr(logging, "local_logging", False)
    monkeypatch.setattr(logging.log_queue, "put", queued.append)
    logging_module = SimpleNamespace(
        configure_discord_logging=lambda discord, channel: calls.append(
            ("configure", discord, channel)
        ),
        RequestSummary=logging.RequestSummary,
    )
    monkeypatch.setattr(
        langgraph,
        "_load_logging",
        lambda: logging_module,
    )

    async def chat(*args, **kwargs):
        calls.append(("chat", args, kwargs))
        return "agent response"

    runtime_module = SimpleNamespace(
        start_dispatcher=lambda: calls.append(("start",)),
        chat_with_agent=chat,
    )
    monkeypatch.setattr(langgraph, "_load_runtime", lambda: runtime_module)
    discord = FakeDiscord()
    adapter = langgraph.LangGraphAgentAdapter(discord, 123)
    request = AgentRequest(
        session_id="session-1",
        user_name="User",
        question="Question",
        user_role=["社員"],
        timestamp=456.0,
        channel_id="channel-1",
        platform="Discord",
        account_id="account-1",
        source_platform=source_platform,
    )

    assert calls == []

    result = await adapter.generate(request)

    assert result == "agent response"
    assert calls[0] == ("configure", discord, 123)
    assert calls[1] == ("start",)
    assert calls[2][1][:6] == (
        "session-1",
        "User",
        "Question",
        ["社員"],
        456.0,
        "channel-1",
    )
    assert calls[2][2] == {
        "platform": "Discord",
        "account_id": "account-1",
        "member": None,
        "summary": calls[2][2]["summary"],
        "correlation_id": request.correlation_id,
        "source_platform": source_platform or request.platform,
    }
    assert len(queued) == 1
    assert queued[0]["status"] == "completed"
    assert queued[0]["response_length"] == len("agent response")
    assert queued[0]["correlation_id"] == request.correlation_id


@pytest.mark.asyncio
async def test_langgraph_adapter_delegates_clear_and_startup(monkeypatch):
    calls = []
    logging = SimpleNamespace(
        configure_discord_logging=lambda discord, channel: calls.append(
            ("configure", discord, channel)
        ),
        start_log_processor=lambda: calls.append(("start_logs",)),
        send_startup_notification=lambda: calls.append(("startup_notification",)),
    )
    monkeypatch.setattr(langgraph, "_load_logging", lambda: logging)

    async def clear(session_id):
        calls.append(("clear", session_id))

    monkeypatch.setattr(
        langgraph,
        "_load_sessions",
        lambda: SimpleNamespace(clear_session=clear),
    )
    discord = FakeDiscord()
    adapter = langgraph.LangGraphAgentAdapter(discord, 123)

    assert calls == []

    await adapter.clear("session-1")
    await adapter.startup()

    assert calls == [
        ("clear", "session-1"),
        ("configure", discord, 123),
        ("start_logs",),
        ("startup_notification",),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_agent_request_queues_one_summary_including_all_tool_retries(
    monkeypatch, fail
):
    class CallerCheckingQueue(Queue):
        def get(self, *args, **kwargs):
            assert current_caller.get() is None
            assert request_correlation_id.get() is None
            assert request_platform.get() == "unknown"
            return super().get(*args, **kwargs)

    queued = []
    monkeypatch.setattr(logging, "local_logging", False)
    monkeypatch.setattr(logging.log_queue, "put", queued.append)
    monkeypatch.setattr(runtime, "request_queue", CallerCheckingQueue())
    monkeypatch.setattr(mcp_client, "MCP_AUTH_SECRET", "test-only-mcp-secret-not-for-production-159")
    monkeypatch.setattr(runtime, "dispatcher_future", None)
    monkeypatch.setattr(runtime, "pending_requests", set())
    monkeypatch.setattr(runtime, "start_dispatcher", lambda *_args: None)
    monkeypatch.setattr(runtime, "check_and_update_usage", lambda _id: True)
    monkeypatch.setattr(runtime, "detect_prompt_injection", lambda _text: False)
    monkeypatch.setattr(sessions, "sessions", {
        "abandoned-session": {"last_interaction_time": 1.0},
    })
    monkeypatch.setattr(
        workflow,
        "ChatGoogleGenerativeAI",
        lambda **_kwargs: SimpleNamespace(with_fallbacks=lambda _models: object()),
    )

    async def get_tools():
        return []

    monkeypatch.setattr(
        mcp_client, "MultiServerMCPClient",
        lambda _config, **_kwargs: SimpleNamespace(get_tools=get_tools)
    )
    attempts = {}
    correlations = []

    async def invoke(_input, config):
        assert "abandoned-session" not in sessions.sessions
        session_id = config["configurable"]["thread_id"]
        caller = current_caller.get()
        assert caller is not None
        assert caller.platform == session_id
        assert caller.account_id == "private account"
        assert "private account" not in str(_input)
        attempts[session_id] = attempts.get(session_id, 0) + 1
        correlations.append((
            config["metadata"]["correlation_id"],
            request_correlation_id.get(),
            config["metadata"]["platform"],
            request_platform.get(),
            {"Discord": "discord", "FB": "facebook", "LINE": "line"}[session_id],
        ))
        callback = config["callbacks"][0]
        await asyncio.to_thread(
            callback.on_tool_start, {"name": "event_retriever"}, "private arguments"
        )
        if fail or attempts[session_id] == 1:
            raise ExceptionGroup("private error", [RuntimeError("private detail")])
        callback.on_tool_end("private tool result", name="event_retriever")
        return {"messages": [SimpleNamespace(content="answer" * 40)]}

    monkeypatch.setattr(
        workflow, "create_agent", lambda **_kwargs: SimpleNamespace(ainvoke=invoke)
    )
    adapter = langgraph.LangGraphAgentAdapter(None, 0)
    monkeypatch.setattr(adapter, "_configure_logging", lambda: logging)
    metrics = Mock()
    service = AgentService(adapter, metrics)
    worker = asyncio.create_task(workflow.run_agentic_workflow(runtime.request_queue))
    try:
        responses = await asyncio.wait_for(
            asyncio.gather(*(
                service.handle(AgentRequest(
                    session_id=platform,
                    user_name="private user",
                    question="private question",
                    user_role="visitor",
                    timestamp=1,
                    channel_id="private channel",
                    platform=platform,
                    account_id="private account",
                ))
                for platform in ("Discord", "FB", "LINE")
            )),
            timeout=5,
        )
    finally:
        runtime.request_queue.put(None)
        await asyncio.wait_for(worker, timeout=5)

    for response in responses:
        if fail:
            assert "Error occurred" in response.text
            assert response.should_reply
            assert response.reason == "error"
        else:
            assert response.text == "answer" * 40
    assert all(
        config_id == context_id and source == context_source == expected
        for config_id, context_id, source, context_source, expected in correlations
    )
    assert request_correlation_id.get() is None
    assert request_platform.get() == "unknown"
    assert current_caller.get() is None
    assert [call.args[0] for call in metrics.record_agent_call.call_args_list] == [
        "error" if fail else "success"
    ] * 3
    assert len(queued) == 3
    assert len({entry["correlation_id"] for entry in queued}) == 3
    for entry, platform in zip(queued, ("Discord", "FB", "LINE")):
        assert entry["platform"] == platform
        assert entry["status"] == ("error" if fail else "completed")
        assert entry["details"]["error_type"] == ("RuntimeError" if fail else None)
        assert entry["tool_calls"] == {"event_retriever": 3 if fail else 2}
        assert entry["retries"] == (2 if fail else 1)
        assert entry["response_length"] == len(responses[0].text)
        assert entry["duration_ms"] >= 0
        assert "private" not in str(entry)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_stage", ["success", "timestamp", "session_agent", "invoke", "cancel"],
)
async def test_runtime_isolates_request_context_across_completion_and_cancellation(
    monkeypatch, failure_stage
):
    class ContextCheckingQueue(Queue):
        def get(self, *args, **kwargs):
            assert current_caller.get() is None
            assert request_correlation_id.get() == "dispatcher"
            assert request_platform.get() == "unknown"
            return super().get(*args, **kwargs)

    monkeypatch.setattr(runtime, "request_queue", ContextCheckingQueue())
    monkeypatch.setattr(sessions, "sessions", {})
    monkeypatch.setattr(workflow, "add_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        workflow, "ChatGoogleGenerativeAI",
        lambda **_kwargs: SimpleNamespace(with_fallbacks=lambda _models: object()),
    )
    finished_contexts = []

    async def get_tools():
        return []

    async def run_workflow():
        try:
            await workflow.run_agentic_workflow(runtime.request_queue)
        finally:
            finished_contexts.append((
                current_caller.get(),
                request_correlation_id.get(),
                request_platform.get(),
            ))

    monkeypatch.setattr(
        workflow, "create_mcp_client",
        lambda: SimpleNamespace(get_tools=get_tools),
    )
    started = asyncio.Event()

    async def invoke(_input, config):
        caller = current_caller.get()
        assert caller is not None
        assert config["configurable"]["thread_id"] == "session"
        assert caller.account_id == config["metadata"]["correlation_id"]
        assert request_correlation_id.get() == caller.account_id
        assert request_platform.get() == "local"
        if caller.account_id == "first":
            if failure_stage == "invoke":
                raise RuntimeError("invocation failed")
            if failure_stage == "cancel":
                started.set()
                await asyncio.Event().wait()
        return {"messages": [SimpleNamespace(content="answer")]}

    creations = 0

    def create_agent(**_kwargs):
        nonlocal creations
        creations += 1
        if failure_stage == "session_agent" and creations == 1:
            raise RuntimeError("session creation failed")
        return SimpleNamespace(ainvoke=invoke)

    monkeypatch.setattr(workflow, "create_agent", create_agent)
    results = [Future(), Future()]
    summary = logging.RequestSummary(
        platform="Discord", correlation_id="first",
    )
    for account_id, result in zip(("first", "second"), results):
        runtime.request_queue.put(QueuedRequest(
            "session", "User", "question", "visitor",
            float("nan") if failure_stage == "timestamp" and account_id == "first" else 1,
            "channel", "Discord", account_id, None,
            summary if account_id == "first" else None,
            account_id, "local", result,
        ))
    runtime.request_queue.put(None)

    token = request_correlation_id.set("dispatcher")
    try:
        if failure_stage == "cancel":
            worker = asyncio.create_task(run_workflow())
            try:
                await asyncio.wait_for(started.wait(), timeout=1)
            finally:
                worker.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await worker
        else:
            await asyncio.wait_for(run_workflow(), timeout=1)
            if failure_stage == "success":
                assert results[0].result() == "answer"
                assert creations == 1
            else:
                with pytest.raises(AgentExecutionError) as error:
                    results[0].result()
                assert isinstance(
                    error.value.__cause__,
                    ValueError if failure_stage == "timestamp" else RuntimeError,
                )
                assert summary.outcome == "error"
            assert results[1].result() == "answer"
        assert finished_contexts == [(None, "dispatcher", "unknown")]
    finally:
        request_correlation_id.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["startup_error", "rejected", "rate_limited", "no_response", "cancelled"])
async def test_agent_summary_covers_requests_without_successful_generation(
    monkeypatch, outcome
):
    queued = []
    monkeypatch.setattr(logging, "local_logging", False)
    monkeypatch.setattr(logging.log_queue, "put", queued.append)
    monkeypatch.setattr(runtime, "start_dispatcher", lambda *_args: None)
    monkeypatch.setattr(
        runtime, "detect_prompt_injection", lambda _text: outcome == "rejected"
    )
    monkeypatch.setattr(
        runtime, "check_and_update_usage", lambda _id: outcome != "rate_limited"
    )

    async def chat(*_args, **_kwargs):
        if outcome == "startup_error":
            raise ExceptionGroup("private error", [ConnectionError("private detail")])
        if outcome == "cancelled":
            raise asyncio.CancelledError
        return "[NO_RESPONSE]"

    if outcome not in ("rejected", "rate_limited"):
        monkeypatch.setattr(runtime, "chat_with_agent", chat)
    adapter = langgraph.LangGraphAgentAdapter(None, 0)
    monkeypatch.setattr(adapter, "_configure_logging", lambda: logging)
    request = AgentRequest("session", "private user", "private question", "visitor", 1, "local", "Discord", "account")

    if outcome == "startup_error":
        with pytest.raises(ExceptionGroup):
            await adapter.generate(request)
    elif outcome == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await adapter.generate(request)
    else:
        await adapter.generate(request)

    assert len(queued) == 1
    assert queued[0]["status"] == ("error" if outcome == "startup_error" else outcome)
    assert queued[0]["tool_calls"] == {}
    if outcome == "startup_error":
        assert queued[0]["details"]["error_type"] == "ConnectionError"
    assert "private" not in str(queued)


def test_dispatcher_starts_once_without_accumulating_callbacks_across_event_loops(monkeypatch):
    calls = []
    workflow = Future()
    register_callback = Mock(wraps=workflow.add_done_callback)
    monkeypatch.setattr(workflow, "add_done_callback", register_callback)

    class FakeLoop:
        def run_forever(self):
            calls.append("run_forever")

    class FakeThread:
        def __init__(self, *, target, daemon):
            calls.append(("thread", daemon))
            self.target = target

        def start(self):
            calls.append("thread_start")

    monkeypatch.setattr(runtime, "loop_agent", None)
    monkeypatch.setattr(runtime, "dispatcher_started", False)
    monkeypatch.setattr(runtime, "dispatcher_future", None)
    monkeypatch.setattr(runtime, "dispatcher_thread", None)
    monkeypatch.setattr(runtime, "pending_requests", set())
    monkeypatch.setattr(runtime, "start_log_processor", lambda: calls.append("logs"))
    monkeypatch.setattr(runtime.asyncio, "new_event_loop", FakeLoop)
    monkeypatch.setattr(runtime.threading, "Thread", FakeThread)
    def schedule(coroutine, loop):
        calls.append(("scheduled", loop))
        coroutine.close()
        return workflow

    monkeypatch.setattr(runtime.asyncio, "run_coroutine_threadsafe", schedule)
    monkeypatch.setattr(runtime, "check_and_update_usage", lambda _: True)
    monkeypatch.setattr(runtime, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        runtime.request_queue, "put", lambda request: request.future.set_result("answer")
    )

    first = runtime.start_dispatcher()
    second = runtime.start_dispatcher()

    assert first is second
    assert calls.count("thread_start") == 1
    assert (
        len(
            [
                call
                for call in calls
                if isinstance(call, tuple) and call[0] == "scheduled"
            ]
        )
        == 1
    )
    for _ in range(100):
        assert asyncio.run(
            runtime.chat_with_agent("test", "Test", "hello", "visitor", 1, "local")
        ) == "answer"
        assert not runtime.pending_requests

    register_callback.assert_called_once_with(runtime._on_dispatcher_done)
    assert not workflow.done()
    workflow.cancel()


@pytest.mark.asyncio
async def test_dispatcher_recovers_on_next_request_without_replaying_failed_requests(
    monkeypatch,
):
    discover = threading.Event()
    attempts = []
    invoked = []
    monkeypatch.setattr(runtime, "request_queue", Queue())
    monkeypatch.setattr(runtime, "loop_agent", None)
    monkeypatch.setattr(runtime, "dispatcher_started", False)
    monkeypatch.setattr(runtime, "dispatcher_future", None)
    monkeypatch.setattr(runtime, "dispatcher_thread", None)
    monkeypatch.setattr(runtime, "pending_requests", set())
    monkeypatch.setattr(sessions, "sessions", {})
    monkeypatch.setattr(runtime, "start_log_processor", lambda: None)
    monkeypatch.setattr(runtime, "check_and_update_usage", lambda _: True)
    monkeypatch.setattr(runtime, "detect_prompt_injection", lambda _: False)
    monkeypatch.setattr(workflow, "add_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime, "log_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        workflow, "ChatGoogleGenerativeAI",
        lambda **_kwargs: SimpleNamespace(with_fallbacks=lambda _models: object()),
    )

    async def get_tools():
        attempts.append("discover")
        if len(attempts) == 1:
            assert await asyncio.to_thread(discover.wait, 2)
            raise ConnectionError("MCP startup failed")
        return []

    async def invoke(messages, config):
        invoked.append(messages["messages"][0]["content"])
        return {"messages": [SimpleNamespace(content="answer")]}

    monkeypatch.setattr(
        workflow, "create_mcp_client", lambda: SimpleNamespace(get_tools=get_tools),
    )
    monkeypatch.setattr(
        workflow, "create_agent", lambda **_kwargs: SimpleNamespace(ainvoke=invoke),
    )
    adapter = langgraph.LangGraphAgentAdapter(None, 0)
    monkeypatch.setattr(
        adapter, "_configure_logging",
        lambda: SimpleNamespace(RequestSummary=lambda **_kwargs: SimpleNamespace(
            fail=lambda _: None, emit=lambda: None, outcome="completed",
        )),
    )

    def request(question):
        return AgentRequest(
            "test", "Test", question, "visitor", 1, "local", "Discord", "test",
        )

    first = asyncio.create_task(adapter.generate(request("failed first")))
    second = asyncio.create_task(adapter.generate(request("failed second")))
    loop = thread = None
    try:
        async def wait_for_queue():
            while runtime.request_queue.qsize() != 2:
                await asyncio.sleep(0)

        await asyncio.wait_for(wait_for_queue(), timeout=2)
        loop, thread = runtime.loop_agent, runtime.dispatcher_thread
        initial_workflow = runtime.dispatcher_future
        discover.set()
        errors = await asyncio.wait_for(
            asyncio.gather(first, second, return_exceptions=True), timeout=2,
        )
        assert all(isinstance(error, ConnectionError) for error in errors)
        assert all(str(error) == "MCP startup failed" for error in errors)
        assert not runtime.pending_requests
        assert runtime.request_queue.empty()
        assert invoked == []
        await asyncio.sleep(0.01)
        assert attempts == ["discover"]
        assert runtime.dispatcher_future is initial_workflow

        assert await asyncio.wait_for(
            adapter.generate(request("healthy next")), timeout=2,
        ) == "answer"
        assert runtime.loop_agent is loop
        assert runtime.dispatcher_thread is thread
        assert runtime.dispatcher_future is not initial_workflow
        assert invoked == ["[Name:Test Role:visitor] Message: healthy next"]
        assert attempts == ["discover", "discover"]
        executor_threads = tuple(loop._default_executor._threads)
    finally:
        discover.set()
        await asyncio.gather(first, second, return_exceptions=True)
        runtime.stop_dispatcher()

    assert loop.is_closed()
    assert not thread.is_alive()
    assert all(not worker.is_alive() for worker in executor_threads)


@pytest.mark.parametrize("delay_callback", [False, True])
def test_dispatcher_restart_serializes_starts_and_ignores_stale_callbacks(
    monkeypatch, delay_callback,
):
    failed, healthy = Future(), Future()
    failed.set_exception(ConnectionError("MCP startup failed"))
    callbacks = []
    if delay_callback:
        monkeypatch.setattr(failed, "add_done_callback", callbacks.append)
    scheduled = []
    real_schedule = asyncio.run_coroutine_threadsafe

    def schedule(coroutine, loop):
        coroutine.close()
        scheduled.append(loop)
        return failed if len(scheduled) == 1 else healthy

    monkeypatch.setattr(runtime, "request_queue", Queue())
    monkeypatch.setattr(runtime, "loop_agent", None)
    monkeypatch.setattr(runtime, "dispatcher_started", False)
    monkeypatch.setattr(runtime, "dispatcher_future", None)
    monkeypatch.setattr(runtime, "dispatcher_thread", None)
    monkeypatch.setattr(runtime, "pending_requests", set())
    monkeypatch.setattr(runtime, "start_log_processor", lambda: None)
    monkeypatch.setattr(runtime, "log_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime.asyncio, "run_coroutine_threadsafe", schedule)
    loop = runtime.start_dispatcher()
    thread = runtime.dispatcher_thread
    try:
        assert runtime.dispatcher_started is delay_callback
        with ThreadPoolExecutor(max_workers=8) as callers:
            starts = list(callers.map(
                lambda _: runtime.start_dispatcher(), range(16),
            ))
        assert all(start is loop for start in starts)
        assert runtime.dispatcher_thread is thread
        assert scheduled == [loop, loop]
        assert runtime.dispatcher_future is healthy
        assert runtime.dispatcher_started

        pending = Future()
        runtime.pending_requests.add(pending)
        runtime.request_queue.put(("new request", pending))
        if delay_callback:
            callbacks[0](failed)
        else:
            runtime._on_dispatcher_done(failed)
        assert not pending.done()
        assert runtime.request_queue.qsize() == 1
        assert runtime.dispatcher_started
        healthy.cancel()
        with pytest.raises(RuntimeError, match="cancelled"):
            pending.result()
        assert runtime.request_queue.empty()
    finally:
        monkeypatch.setattr(runtime.asyncio, "run_coroutine_threadsafe", real_schedule)
        runtime.stop_dispatcher()

    assert loop.is_closed()
    assert not thread.is_alive()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["error", "stopped", "cancelled"])
@pytest.mark.parametrize("before_request", [False, True])
async def test_dispatcher_exit_fails_pending_and_subsequent_requests(
    monkeypatch, outcome, before_request
):
    workflow = Future()
    queued = []
    monkeypatch.setattr(runtime, "dispatcher_future", workflow)
    monkeypatch.setattr(runtime, "pending_requests", set())
    monkeypatch.setattr(runtime.request_queue, "put", queued.append)
    monkeypatch.setattr(runtime, "check_and_update_usage", lambda _: True)
    workflow.add_done_callback(runtime._on_dispatcher_done)

    def finish():
        if outcome == "error":
            workflow.set_exception(RuntimeError("startup failed"))
        elif outcome == "cancelled":
            workflow.cancel()
        else:
            workflow.set_result(None)

    if before_request:
        finish()
    request = asyncio.create_task(
        runtime.chat_with_agent("test", "Test", "hello", "visitor", 1, "local")
    )
    if not before_request:
        await asyncio.sleep(0)
        assert len(runtime.pending_requests) == 1
        finish()

    from concurrent.futures import CancelledError

    expected_error = (
        CancelledError if outcome == "cancelled" and before_request else RuntimeError
    )
    with pytest.raises(expected_error):
        await asyncio.wait_for(request, timeout=1)
    assert not runtime.pending_requests
    assert len(queued) == (0 if before_request else 1)


@pytest.mark.asyncio
async def test_request_timeout_cleans_up_without_cancelling_dispatcher(monkeypatch):
    workflow = Future()
    queued = []
    monkeypatch.setattr(runtime, "dispatcher_future", workflow)
    monkeypatch.setattr(runtime, "pending_requests", set())
    monkeypatch.setattr(runtime.request_queue, "put", queued.append)
    monkeypatch.setattr(runtime, "check_and_update_usage", lambda _: True)
    workflow.add_done_callback(runtime._on_dispatcher_done)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            runtime.chat_with_agent("test", "Test", "hello", "visitor", 1, "local"),
            timeout=0.01,
        )

    assert not runtime.pending_requests
    assert queued[0].future.cancelled()
    assert not workflow.done()
    workflow.cancel()


@pytest.mark.parametrize("fail_startup", [False, True])
def test_local_dispatcher_shutdown_releases_queue_waiter_and_surfaces_startup_errors(
    monkeypatch, fail_startup
):
    async def run_workflow(_queue):
        if fail_startup:
            raise RuntimeError("startup failed")
        await asyncio.to_thread(runtime.request_queue.get)
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "request_queue", Queue())
    monkeypatch.setattr(runtime, "loop_agent", None)
    monkeypatch.setattr(runtime, "dispatcher_started", False)
    monkeypatch.setattr(runtime, "dispatcher_future", None)
    monkeypatch.setattr(runtime, "dispatcher_thread", None)
    monkeypatch.setattr(runtime, "start_log_processor", lambda: None)
    monkeypatch.setattr(runtime, "run_agentic_workflow", run_workflow)
    monkeypatch.setattr(runtime, "check_and_update_usage", lambda _: True)
    monkeypatch.setattr(runtime, "add_log", lambda *args, **kwargs: None)

    loop = runtime.start_dispatcher()
    thread = runtime.dispatcher_thread
    try:
        if fail_startup:
            with pytest.raises(RuntimeError, match="startup failed"):
                asyncio.run(asyncio.wait_for(runtime.chat_with_agent(
                    "test", "Test", "hello", "visitor", 1, "local"
                ), timeout=2))
    finally:
        runtime.stop_dispatcher()

    assert loop.is_closed()
    assert not thread.is_alive()
    assert runtime.dispatcher_started is False
    assert runtime.request_queue.empty()
