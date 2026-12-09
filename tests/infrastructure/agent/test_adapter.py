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
from concurrent.futures import Future
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ian.application.agent import AgentRequest
from ian.infrastructure.agent import langgraph
from ian.infrastructure.agent import runtime


class FakeDiscord:
    def send_channel_message(self, channel_id, message):
        raise AssertionError("adapter construction must not send Discord messages")


@pytest.mark.asyncio
async def test_langgraph_adapter_maps_request_to_runtime(monkeypatch):
    calls = []
    logging = SimpleNamespace(
        configure_discord_logging=lambda discord, channel: calls.append(
            ("configure", discord, channel)
        )
    )
    monkeypatch.setattr(
        langgraph,
        "_load_logging",
        lambda: logging,
    )

    async def chat(*args, **kwargs):
        calls.append(("chat", args, kwargs))
        return "agent response"

    runtime_module = SimpleNamespace(
        start_dispatcher=lambda name, current_time: calls.append(
            ("start", name, current_time)
        ),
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
    )

    assert calls == []

    result = await adapter.generate(request)

    assert result == "agent response"
    assert calls[0] == ("configure", discord, 123)
    assert calls[1] == ("start", "User", {"timestamp": 456.0})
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
    }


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
        runtime.request_queue, "put", lambda request: request[-1].set_result("answer")
    )

    first = runtime.start_dispatcher("User", {"timestamp": 1})
    second = runtime.start_dispatcher("User", {"timestamp": 1})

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
    assert queued[0][-1].cancelled()
    assert not workflow.done()
    workflow.cancel()


@pytest.mark.parametrize("fail_startup", [False, True])
def test_local_dispatcher_shutdown_releases_queue_waiter_and_surfaces_startup_errors(
    monkeypatch, fail_startup
):
    async def workflow():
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
    monkeypatch.setattr(runtime, "run_agentic_workflow", workflow)
    monkeypatch.setattr(runtime, "check_and_update_usage", lambda _: True)
    monkeypatch.setattr(runtime, "add_log", lambda *args, **kwargs: None)

    loop = runtime.start_dispatcher("Test", {})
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
