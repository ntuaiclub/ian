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

"""Dispatcher lifecycle and the queue-based entry point for agent requests."""

import asyncio
import threading
from concurrent.futures import Future, InvalidStateError
from queue import Empty, Queue
from uuid import uuid4

from ian.application.metrics import normalize_source_platform
from ian.domain.injection import INJECTION_REJECTION_MSG, detect_prompt_injection
from ian.domain.members import User
from ian.infrastructure.agent.logging import (
    RequestSummary,
    add_log,
    start_log_processor,
)
from ian.infrastructure.agent.requests import QueuedRequest
from ian.infrastructure.agent.usage import check_and_update_usage
from ian.infrastructure.agent.workflow import run_agentic_workflow
from ian.utils.logging import log_event


loop_agent: asyncio.AbstractEventLoop | None = None
dispatcher_started = False
dispatcher_lock = threading.Lock()
dispatcher_future: Future | None = None
dispatcher_thread: threading.Thread | None = None
pending_requests: set[Future] = set()
pending_requests_lock = threading.RLock()
request_queue: Queue[QueuedRequest | None] = Queue()

USAGE_LIMIT_MSG = "😌 已達今日使用上限，明天再來和我聊天吧！\nYou have reached the usage limit for today. Please come back and chat with me tomorrow!"


def _drain_request_queue() -> list[QueuedRequest | None]:
    drained = []
    while True:
        try:
            drained.append(request_queue.get_nowait())
        except Empty:
            return drained


def _dispatcher_error(workflow: Future) -> BaseException:
    if workflow.cancelled():
        return RuntimeError("Agent dispatcher was cancelled")
    return workflow.exception() or RuntimeError(
        "Agent dispatcher stopped before responding"
    )


def _on_dispatcher_done(workflow: Future) -> None:
    """Fail every outstanding request when the current dispatcher exits."""
    global dispatcher_started

    with pending_requests_lock:
        if workflow is not dispatcher_future:
            return

        dispatcher_started = False
        requests = tuple(pending_requests)
        pending_requests.clear()

        # Failed requests must never reach a replacement worker's tools.
        if None in _drain_request_queue():
            request_queue.put(None)

    error = _dispatcher_error(workflow)
    for request in requests:
        try:
            request.set_exception(error)
        except InvalidStateError:
            # Completion or caller cancellation can race with dispatcher shutdown.
            continue


def start_dispatcher() -> asyncio.AbstractEventLoop | None:
    """Start a worker, reusing the event-loop thread after a worker failure."""
    global dispatcher_started, dispatcher_future

    # 確保 log processor 已啟動
    start_log_processor()

    with dispatcher_lock, pending_requests_lock:
        if dispatcher_future is not None:
            if not dispatcher_future.done():
                return loop_agent
            # Its callback may still be waiting for this lock.
            _on_dispatcher_done(dispatcher_future)

        try:
            loop = _ensure_event_loop()
            dispatcher_future = asyncio.run_coroutine_threadsafe(
                run_agentic_workflow(request_queue), loop
            )

            # Registering on an already-completed Future invokes this inline.
            dispatcher_started = True
            dispatcher_future.add_done_callback(_on_dispatcher_done)
        except Exception as error:
            log_event(
                "job_failed",
                "agent_runtime",
                level="error",
                status="error",
                job="start_dispatcher",
                error=error,
            )
            raise

    log_event(
        "service_started",
        "agent_runtime",
        status="running",
        service="agent_dispatcher",
    )
    return loop


def _ensure_event_loop() -> asyncio.AbstractEventLoop:
    """Return the dispatcher's event loop. Caller must hold dispatcher_lock."""
    global loop_agent, dispatcher_thread

    if loop_agent is None:
        loop_agent = asyncio.new_event_loop()
        dispatcher_thread = threading.Thread(target=loop_agent.run_forever, daemon=True)
        dispatcher_thread.start()

    return loop_agent


async def _shutdown_dispatcher() -> None:
    tasks = asyncio.all_tasks() - {asyncio.current_task()}
    for task in tasks:
        task.cancel()

    await asyncio.gather(*tasks, return_exceptions=True)

    loop = asyncio.get_running_loop()
    await loop.shutdown_asyncgens()
    await loop.shutdown_default_executor()


def stop_dispatcher() -> None:
    """Stop the dispatcher owned by this process and cancel queued requests."""
    global loop_agent, dispatcher_started, dispatcher_future, dispatcher_thread

    with dispatcher_lock:
        if loop_agent is None:
            return

        # Release an executor thread waiting on the blocking queue before joining it.
        request_queue.put(None)
        try:
            asyncio.run_coroutine_threadsafe(
                _shutdown_dispatcher(), loop_agent
            ).result(timeout=10)
        finally:
            loop_agent.call_soon_threadsafe(loop_agent.stop)
            if dispatcher_thread is not None:
                dispatcher_thread.join(timeout=10)
                if dispatcher_thread.is_alive():
                    raise RuntimeError("Agent dispatcher did not stop")

            loop_agent.close()
            loop_agent = None
            dispatcher_started = False
            dispatcher_future = None
            dispatcher_thread = None

            for request in _drain_request_queue():
                if request is not None:
                    request.future.cancel()


async def chat_with_agent(
    session_id: str,
    user_name: str,
    question: str,
    user_role: str | list[str],
    timestamp: float,
    channel_id: str,
    platform: str = "Discord",
    account_id: str = "",
    member: User | None = None,
    summary: RequestSummary | None = None,
    correlation_id: str | None = None,
    source_platform: str | None = None,
) -> str:
    """公開非同步介面：檢查安全性與用量後，將請求放入佇列。"""
    request = QueuedRequest(
        session_id=session_id,
        user_name=member.name if member else user_name,
        question=question,
        user_role=user_role,
        timestamp=timestamp,
        channel_id=channel_id,
        platform=platform,
        account_id=account_id,
        member=member,
        summary=summary,
        correlation_id=correlation_id or uuid4().hex,
        source_platform=normalize_source_platform(source_platform or platform),
    )

    if detect_prompt_injection(question):
        if summary is not None:
            summary.outcome = "rejected"
        add_log(
            "ERROR", error="Prompt injection blocked", context=f"{platform} request"
        )
        request.log(
            "request_rejected",
            level="warning",
            status="blocked",
            account_id=account_id,
            reason="prompt_injection",
            message_length=len(question),
        )
        return INJECTION_REJECTION_MSG

    if not check_and_update_usage(session_id):
        if summary is not None:
            summary.outcome = "rate_limited"
        request.log(
            "no_response",
            status="rate_limited",
            account_id=account_id,
            reason="usage_limit",
        )
        return USAGE_LIMIT_MSG

    request.log(
        "agent_invoked",
        status="queued",
        account_id=account_id,
        message_length=len(question),
    )

    try:
        _enqueue(request)
        return await asyncio.wrap_future(request.future)
    finally:
        with pending_requests_lock:
            pending_requests.discard(request.future)


def _enqueue(request: QueuedRequest) -> None:
    with pending_requests_lock:
        if dispatcher_future is not None and dispatcher_future.done():
            dispatcher_future.result()
            raise RuntimeError("Agent dispatcher stopped before responding")

        pending_requests.add(request.future)
        request_queue.put(request)
