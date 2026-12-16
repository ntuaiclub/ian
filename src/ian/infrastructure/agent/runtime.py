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
import time
from concurrent.futures import Future, InvalidStateError
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from queue import Empty, Queue
from uuid import uuid4

from langchain.agents import create_agent
from langchain_core.messages import ToolMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langchain_mcp_adapters.sessions import Connection, StreamableHttpConnection
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from mcp.types import CallToolResult

from ian.config import GOOGLE_API_KEY, MCP_AUTH_SECRET, MCP_SERVER_URL
from ian.application.agent import AgentExecutionError
from ian.application.metrics import normalize_source_platform
from ian.domain.injection import INJECTION_REJECTION_MSG, detect_prompt_injection
from ian.domain.members import User
from ian.domain.urls import validate_urls_in_response
from ian.infrastructure.agent.callbacks import (
    DiscordLogCallbackHandler,
    extract_text_from_output,
)
from ian.infrastructure.agent.logging import (
    RequestSummary,
    add_log,
    start_log_processor,
    unwrap_exception as _unwrap_exception,
)
from ian.infrastructure.agent.prompt import SYS_PROMPT
from ian.infrastructure.agent.sessions import (
    clear_session_if_timeout,
    get_session_agent_and_channel,
    reset_session_agent,
    sessions_lock,
    set_session_agent,
    upsert_session,
)
from ian.infrastructure.agent.usage import check_and_update_usage
from ian.infrastructure.mcp_auth import (
    CallerIdentity,
    McpCallerAuth,
    current_caller,
    require_caller,
)
from ian.utils.logging import (
    elapsed_ms,
    hash_identifier,
    log_event,
    redact_user_content,
    request_correlation_id,
    request_platform,
)


loop_agent = None
dispatcher_started = False
dispatcher_lock = threading.Lock()
dispatcher_future: Future | None = None
dispatcher_thread: threading.Thread | None = None
pending_requests: set[Future] = set()
pending_requests_lock = threading.RLock()

"""
MCP tools with single agent executor
"""
_QueuedRequest = tuple[
    str,  # session_id: conversation identifier
    str,  # user_name: caller's display name
    str,  # question: user message
    str | list[str],  # user_role: caller's role label(s)
    float,  # timestamp: request time as Unix seconds
    str,  # channel_id: originating channel identifier
    str,  # platform: caller's account platform
    str,  # account_id: caller's platform account identifier
    User | None,  # member: resolved member profile, if available
    RequestSummary | None,  # summary: request-scoped logging summary
    str,  # correlation_id: identifier linking request logs and tool calls
    str,  # source_platform: normalized source for logging and metrics
    Future,  # fut: delivers the response or execution error to the caller
]
request_queue: Queue[_QueuedRequest | None] = Queue()


async def _correlate_mcp_tool(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    require_caller()
    correlation_id = request_correlation_id.get()
    headers = {
        key: value for key, value in (request.headers or {}).items()
        if key.lower() != "x-ian-platform"
        and (not correlation_id or key.lower() != "x-correlation-id")
    }
    headers["X-Ian-Platform"] = request_platform.get()
    if correlation_id:
        headers["X-Correlation-ID"] = correlation_id

    return await handler(request.override(headers=headers))


mcp_config: dict[str, StreamableHttpConnection] = {
    "Retriever": {
        "url": MCP_SERVER_URL,
        "transport": "streamable_http",
    },
}


def _create_mcp_client() -> MultiServerMCPClient:
    auth = McpCallerAuth(MCP_AUTH_SECRET)
    connections: dict[str, Connection] = {
        name: {**connection, "auth": auth}
        for name, connection in mcp_config.items()
    }

    return MultiServerMCPClient(
        connections, tool_interceptors=[_correlate_mcp_tool]
    )


async def run_agentic_workflow():
    """Main event loop: dequeue requests and invoke the LangGraph agent."""
    # Initialize the shared MCP client and report missing model credentials.
    client = _create_mcp_client()
    google_api_key = GOOGLE_API_KEY
    if not google_api_key:
        log_event(
            "job_failed",
            "agent_runtime",
            level="critical",
            status="error",
            job="agent_startup",
            reason="missing_google_api_key",
        )

    # Configure the primary model and its fallback for all session agents.
    primary_llm = ChatGoogleGenerativeAI(
        model="gemini-3.8-flash",
        google_api_key=google_api_key,
    )
    fallback_llm = ChatGoogleGenerativeAI(
        model="gemini-3.5-flash-lite",
        google_api_key=google_api_key,
    )
    llm = primary_llm.with_fallbacks([fallback_llm])

    # Discover the initial tool set before accepting queued requests.
    tools = await client.get_tools()

    async def process_request(queued_request: _QueuedRequest) -> None:
        """Execute one request, restoring context before the next dequeue."""
        nonlocal client, tools

        # Unpack the queued payload without changing its field order.
        (
            session_id,
            user_name,
            question,
            user_role,
            timestamp,
            channel_id,
            platform,
            account_id,
            member,
            summary,
            correlation_id,
            source_platform,
            fut,
        ) = queued_request

        # Scope timing, log metadata, and caller identity to this request.
        invocation_started_at = time.monotonic()
        correlation_token = request_correlation_id.set(correlation_id)
        platform_token = request_platform.set(source_platform)
        caller_token = current_caller.set(None)
        try:
            current_caller.set(CallerIdentity(
                platform=platform, account_id=account_id, user_name=user_name,
            ))

            # Record the incoming message with identifying content redacted.
            add_log(
                "USER_MESSAGE",
                user_name=hash_identifier(user_name),
                user_role=str(user_role),
                message=redact_user_content(question),
                session_id=hash_identifier(session_id),
                platform=platform,
            )

            # Convert the request timestamp to Taiwan time for the prompt.
            tz_taipei = timezone(timedelta(hours=8))
            dt_object = datetime.fromtimestamp(timestamp, tz=tz_taipei)
            nowdatetime = dt_object.strftime("%Y-%m-%d %H:%M:%S")
            nowday = dt_object.strftime("%A")

            # Expire stale sessions and refresh the current session metadata.
            current_timestamp = time.time()
            with sessions_lock:
                clear_session_if_timeout(
                    session_id, current_timestamp
                )

                session, was_created = upsert_session(
                    session_id,
                    user_name,
                    user_role,
                    channel_id,
                    current_timestamp,
                )
                if was_created:
                    add_log(
                        "SESSION",
                        action="Created",
                        user_name=hash_identifier(user_name),
                        session_id=hash_identifier(session_id),
                    )

                # Create a checkpointed agent only when the session has none.
                if session.get("agent") is None:
                    memory = MemorySaver()
                    agent = create_agent(
                        model=llm,
                        tools=tools,
                        system_prompt=SYS_PROMPT,
                        checkpointer=memory,
                    )
                    set_session_agent(session_id, agent, memory)
                    log_event(
                        "operation_completed",
                        "agent_runtime",
                        platform=platform,
                        status="success",
                        correlation_id=correlation_id,
                        session_id=session_id,
                        operation="create_session_agent",
                    )

            # Read shared state under the lock; keep model I/O outside it.
            with sessions_lock:
                agent_obj, channel_id = get_session_agent_and_channel(session_id)

            # Build the user message and request-specific system context.
            user_message = (
                f"[Name:{user_name} Role:{user_role}] Message: {question}"
            )

            member_note = (member.personal_prompt or "").strip() if member else ""
            subscribe_info = (member.subscribe or "").strip() if member else ""

            sys_content = f"Current time in Taiwan：{nowdatetime}, {nowday}。User name：{user_name}, User role：{user_role}, Channel ID: {channel_id}, Platform: {platform}"
            if member_note:
                sys_content += f"\nUser note：{member_note}"
            if subscribe_info:
                sys_content += f"\nUser subscribe：{subscribe_info}"

            # Track tool results and retries in the request summary.
            log_callback = DiscordLogCallbackHandler(summary)

            # Both retry budgets include the initial attempt.
            MAX_URL_RETRIES = 2
            MAX_INVOKE_RETRIES = 3

            agent_msg = None
            last_invoke_error = None

            # Retry failed invocations with refreshed tools and clean memory.
            for invoke_attempt in range(MAX_INVOKE_RETRIES):
                if invoke_attempt > 0:
                    if summary is not None:
                        summary.retries += 1

                    # Report the root cause of the preceding invocation failure.
                    root_cause = (
                        _unwrap_exception(last_invoke_error)
                        if last_invoke_error
                        else last_invoke_error
                    )
                    add_log(
                        "RETRY",
                        user_name=hash_identifier(user_name),
                        reason=f"Tool 執行錯誤，重試中 ({type(root_cause).__name__})",
                        attempt=invoke_attempt + 1,
                    )
                    log_event(
                        "agent_retry",
                        "agent_runtime",
                        level="warning",
                        platform=platform,
                        status="retrying",
                        correlation_id=correlation_id,
                        session_id=session_id,
                        reason="invoke_error",
                        attempt=invoke_attempt + 1,
                        error=root_cause,
                    )

                    # Replace the MCP client if refreshing its tools fails.
                    try:
                        tools = await client.get_tools()
                    except Exception as mcp_err:
                        log_event(
                            "operation_failed",
                            "agent_runtime",
                            level="warning",
                            platform=platform,
                            status="retrying",
                            correlation_id=correlation_id,
                            session_id=session_id,
                            operation="refresh_mcp_tools",
                            error=mcp_err,
                        )
                        client = _create_mcp_client()
                        tools = await client.get_tools()

                    # Discard damaged conversation state before invoking again.
                    memory = MemorySaver()
                    new_agent = create_agent(
                        model=llm,
                        tools=tools,
                        system_prompt=SYS_PROMPT,
                        checkpointer=memory,
                    )
                    with sessions_lock:
                        set_session_agent(session_id, new_agent, memory)

                    agent_obj = new_agent
                    log_callback = DiscordLogCallbackHandler(summary)

                # Retry responses only when URL validation rejects a URL.
                try:
                    for attempt in range(MAX_URL_RETRIES):
                        if attempt > 0:
                            if summary is not None:
                                summary.retries += 1

                            # Keep previously observed tool URLs across retries.
                            prev_results = log_callback.tool_results
                            log_callback = DiscordLogCallbackHandler(summary)
                            log_callback.tool_results = (
                                prev_results
                            )

                            # Record why the response needs another attempt.
                            add_log(
                                "RETRY",
                                user_name=hash_identifier(user_name),
                                reason="URL 驗證失敗，重試中",
                                attempt=attempt + 1,
                            )
                            log_event(
                                "agent_retry",
                                "agent_runtime",
                                level="warning",
                                platform=platform,
                                status="retrying",
                                correlation_id=correlation_id,
                                session_id=session_id,
                                reason="url_validation",
                                attempt=attempt + 1,
                            )

                        # Add a stricter URL instruction only on a URL retry.
                        invoke_sys_content = sys_content
                        if attempt > 0:
                            invoke_sys_content += "\n⚠️ 重要提醒：請勿自行編造或猜測任何網址連結。只使用工具回傳的連結或系統提示中已有的連結。如果沒有確切的連結，請告訴使用者你目前沒有該連結，建議他們聯繫幹部。"

                        # Invoke the session agent with request-scoped metadata.
                        agent_msg = await agent_obj.ainvoke(
                            {
                                "messages": [
                                    {"role": "user", "content": user_message},
                                    {
                                        "role": "system",
                                        "content": invoke_sys_content,
                                    },
                                ]
                            },
                            config={
                                "configurable": {"thread_id": session_id},
                                "callbacks": [log_callback],
                                "metadata": {
                                    "correlation_id": correlation_id,
                                    "platform": source_platform,
                                },
                            },
                        )

                        # Extract text from the final model message.
                        messages = agent_msg.get("messages", "⚠️ 回覆解析失敗")
                        raw_content = messages[
                            -1
                        ].content

                        # Normalize Gemini's list, dictionary, or plain-text output.
                        if isinstance(raw_content, list):
                            text_parts = []
                            for item in raw_content:
                                if isinstance(item, dict) and "text" in item:
                                    text_parts.append(item["text"])
                                elif isinstance(item, str):
                                    text_parts.append(item)

                            parsed_agent_response = "".join(text_parts)
                        elif (
                            isinstance(raw_content, dict) and "text" in raw_content
                        ):
                            parsed_agent_response = raw_content["text"]
                        else:
                            parsed_agent_response = str(raw_content)

                        # Include tool history: follow-up turns may reuse earlier URLs.
                        all_tool_texts = list(log_callback.tool_results)
                        for msg in messages:
                            if hasattr(msg, "type") and msg.type == "tool":
                                all_tool_texts.append(extract_text_from_output(msg))

                        # Replace URLs not supported by tool output or the prompt.
                        parsed_agent_response, urls_rejected = (
                            validate_urls_in_response(
                                parsed_agent_response,
                                all_tool_texts,
                                prompt_text=SYS_PROMPT,
                            )
                        )

                        if not urls_rejected:
                            break

                    # A completed invocation needs no further invocation retries.
                    break

                except BaseException as invoke_error:
                    # Propagate cancellation and process-exit signals unchanged.
                    if isinstance(invoke_error, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                        raise

                    # Retain and report the failure for the next retry attempt.
                    last_invoke_error = invoke_error
                    root_cause = _unwrap_exception(invoke_error)
                    add_log(
                        "ERROR",
                        error=type(root_cause).__name__,
                        context="Tool execution",
                    )
                    log_event(
                        "agent_retry",
                        "agent_runtime",
                        level="warning",
                        platform=platform,
                        status="failure",
                        correlation_id=correlation_id,
                        session_id=session_id,
                        reason="invoke_error",
                        attempt=invoke_attempt + 1,
                        error=root_cause,
                    )

                    # Let request-level error handling resolve exhausted retries.
                    if invoke_attempt >= MAX_INVOKE_RETRIES - 1:
                        raise

            # Deliver the response unless the caller has already finished.
            if not fut.done():
                fut.set_result(parsed_agent_response)

            # Record completion timing and a redacted response.
            log_event(
                "agent_completed",
                "agent_runtime",
                platform=platform,
                status="success",
                duration_ms=elapsed_ms(invocation_started_at),
                correlation_id=correlation_id,
                session_id=session_id,
                account_id=account_id,
            )

            add_log(
                "AGENT_RESPONSE",
                user_name=hash_identifier(user_name),
                response=redact_user_content(parsed_agent_response),
            )

        except BaseException as error_msg:
            # Never convert cancellation or process-exit signals into a reply.
            if isinstance(error_msg, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise

            # Unwrap exception groups so logs identify the underlying failure.
            root_cause = _unwrap_exception(error_msg)
            add_log(
                "ERROR",
                error=type(root_cause).__name__,
                context="LLM invoke",
            )
            log_event(
                "agent_failed",
                "agent_runtime",
                level="error",
                platform=platform,
                status="error",
                duration_ms=elapsed_ms(invocation_started_at),
                correlation_id=correlation_id,
                session_id=session_id,
                account_id=account_id,
                error=root_cause,
            )

            # Reset incomplete tool-call history so later requests can recover.
            if summary is not None:
                summary.fail(error_msg)

            with sessions_lock:
                reset_session_agent(session_id, user_name)

            # Deliver an explicit execution error while preserving its cause.
            if not fut.done():
                failure = AgentExecutionError(
                    "⚠️ 發生錯誤，請稍後再試。\nError occurred, please try again later."
                )
                failure.__cause__ = error_msg
                fut.set_exception(failure)

        finally:
            # Restore prior context on success, failure, and cancellation.
            current_caller.reset(caller_token)
            request_platform.reset(platform_token)
            request_correlation_id.reset(correlation_token)

    # Dispatch requests sequentially until the shutdown sentinel arrives.
    while True:
        queued_request = await asyncio.to_thread(request_queue.get)
        if queued_request is None:
            break

        await process_request(queued_request)


def _on_dispatcher_done(workflow: Future) -> None:
    global dispatcher_started

    if workflow.cancelled():
        error = RuntimeError("Agent dispatcher was cancelled")
    else:
        error = workflow.exception() or RuntimeError(
            "Agent dispatcher stopped before responding"
        )

    with pending_requests_lock:
        if workflow is not dispatcher_future:
            return

        dispatcher_started = False
        requests = tuple(pending_requests)
        pending_requests.clear()

        # Failed requests must never reach a replacement worker's tools.
        sentinel = False
        while True:
            try:
                queued_request = request_queue.get_nowait()
            except Empty:
                break

            if queued_request is None:
                sentinel = True

        if sentinel:
            request_queue.put(None)

    for request in requests:
        try:
            request.set_exception(error)
        except InvalidStateError:
            # Completion or caller cancellation can race with dispatcher shutdown.
            continue


def start_dispatcher(user_name: str, current_time):
    """Start a worker, reusing the event-loop thread after a worker failure."""
    global loop_agent, dispatcher_started, dispatcher_future, dispatcher_thread

    # 確保 log processor 已啟動
    start_log_processor()

    with dispatcher_lock, pending_requests_lock:
        if dispatcher_future is not None and not dispatcher_future.done():
            return loop_agent
        if dispatcher_future is not None:
            # Its callback may still be waiting for this lock.
            _on_dispatcher_done(dispatcher_future)

        try:
            if loop_agent is None:
                loop = asyncio.new_event_loop()
                loop_agent = loop
                t = threading.Thread(target=lambda: loop.run_forever(), daemon=True)
                t.start()
                dispatcher_thread = t

            dispatcher_future = asyncio.run_coroutine_threadsafe(
                run_agentic_workflow(), loop_agent
            )

            # Registering on an already-completed Future invokes this inline.
            dispatcher_started = True
            dispatcher_future.add_done_callback(_on_dispatcher_done)
            log_event(
                "service_started",
                "agent_runtime",
                status="running",
                service="agent_dispatcher",
            )
            return loop_agent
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


async def _shutdown_dispatcher() -> None:
    tasks = asyncio.all_tasks() - {asyncio.current_task()}
    for task in tasks:
        task.cancel()

    await asyncio.gather(*tasks, return_exceptions=True)

    loop = asyncio.get_running_loop()
    await loop.shutdown_asyncgens()
    await loop.shutdown_default_executor()


def stop_dispatcher() -> None:
    """Stop the dispatcher owned by a local chat process."""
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

            while True:
                try:
                    queued_request = request_queue.get_nowait()
                except Empty:
                    break

                if queued_request is not None and not queued_request[-1].done():
                    queued_request[-1].cancel()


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
):
    """公開非同步介面：檢查安全性與用量後，將請求放入佇列。"""
    correlation_id = correlation_id or uuid4().hex
    source_platform = normalize_source_platform(source_platform or platform)
    if member:
        user_name = member.name

    # Prompt injection guardrail — check before anything else
    if detect_prompt_injection(question):
        if summary is not None:
            summary.outcome = "rejected"
        add_log(
            "ERROR", error="Prompt injection blocked", context=f"{platform} request"
        )
        log_event(
            "request_rejected",
            "agent_runtime",
            level="warning",
            platform=platform,
            status="blocked",
            correlation_id=correlation_id,
            session_id=session_id,
            account_id=account_id,
            reason="prompt_injection",
            message_length=len(question),
        )
        return INJECTION_REJECTION_MSG

    # Check usage limit before processing
    if not check_and_update_usage(session_id):
        if summary is not None:
            summary.outcome = "rate_limited"
        log_event(
            "no_response",
            "agent_runtime",
            platform=platform,
            status="rate_limited",
            correlation_id=correlation_id,
            session_id=session_id,
            account_id=account_id,
            reason="usage_limit",
        )
        return "😌 已達今日使用上限，明天再來和我聊天吧！\nYou have reached the usage limit for today. Please come back and chat with me tomorrow!"

    fut = Future()
    log_event(
        "agent_invoked",
        "agent_runtime",
        platform=platform,
        status="queued",
        correlation_id=correlation_id,
        session_id=session_id,
        account_id=account_id,
        message_length=len(question),
    )

    try:
        with pending_requests_lock:
            if dispatcher_future is not None and dispatcher_future.done():
                dispatcher_future.result()
                raise RuntimeError("Agent dispatcher stopped before responding")

            pending_requests.add(fut)
            request_queue.put(
                (
                    session_id,
                    user_name,
                    question,
                    user_role,
                    timestamp,
                    channel_id,
                    platform,
                    account_id,
                    member,
                    summary,
                    correlation_id,
                    source_platform,
                    fut,
                )
            )

        return await asyncio.wrap_future(fut)
    finally:
        with pending_requests_lock:
            pending_requests.discard(fut)
