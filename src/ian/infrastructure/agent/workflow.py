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

"""LangGraph execution of queued requests, including retries and recovery."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
import json
from queue import Queue
import time
from typing import Any

from langchain.agents import create_agent
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import MemorySaver

from ian.application.agent import AgentExecutionError
from ian.config import GOOGLE_API_KEY
from ian.domain.time import TZ_TPE
from ian.domain.urls import validate_urls_in_response
from ian.infrastructure.agent.callbacks import DiscordLogCallbackHandler
from ian.infrastructure.agent.content import extract_response_text, extract_tool_text
from ian.infrastructure.agent.logging import add_log, unwrap_exception
from ian.infrastructure.agent.mcp_client import create_mcp_client
from ian.infrastructure.agent.prompt import SYS_PROMPT
from ian.infrastructure.agent.requests import QueuedRequest
from ian.infrastructure.agent.sessions import (
    clear_expired_sessions,
    reset_session_agent,
    sessions_lock,
    set_session_agent,
    upsert_session,
)
from ian.infrastructure.mcp_auth import CallerIdentity, current_caller
from ian.utils.logging import (
    elapsed_ms,
    log_event,
    request_correlation_id,
    request_platform,
)
from ian.utils.redaction import hash_identifier, redact_user_content


# Both budgets include the initial attempt.
MAX_INVOKE_ATTEMPTS = 3
MAX_URL_ATTEMPTS = 2

_URL_RETRY_INSTRUCTION = "\n⚠️ 重要提醒：請勿自行編造或猜測任何網址連結。只使用工具回傳的連結或系統提示中已有的連結。如果沒有確切的連結，請告訴使用者你目前沒有該連結，建議他們聯繫幹部。"

# Cancellation and process-exit signals must never become a retry or a reply.
_CONTROL_SIGNALS = (asyncio.CancelledError, KeyboardInterrupt, SystemExit)


async def run_agentic_workflow(request_queue: Queue[QueuedRequest | None]) -> None:
    """Execute requests sequentially until the shutdown sentinel arrives."""
    executor = AgentExecutor()
    await executor.refresh_tools()

    while (request := await asyncio.to_thread(request_queue.get)) is not None:
        await executor.process(request)


class AgentExecutor:
    """Run requests against per-session agents that share one model and tool set."""

    def __init__(self) -> None:
        self._client = create_mcp_client()
        self._model = _build_model()
        self._tools: list[Any] = []

    async def refresh_tools(self) -> None:
        self._tools = await self._client.get_tools()

    async def process(self, request: QueuedRequest) -> None:
        """Resolve the request's future with a response or an execution error."""
        started_at = time.monotonic()
        with _request_context(request):
            try:
                current_caller.set(CallerIdentity(
                    platform=request.platform,
                    account_id=request.account_id,
                    user_name=request.user_name,
                ))
                response = await self._respond(request)
            except _CONTROL_SIGNALS:
                raise
            except BaseException as error:
                _fail_request(request, error, started_at)
                return

            # The caller may already have timed out or been cancelled.
            if not request.future.done():
                request.future.set_result(response)

            request.log(
                "agent_completed",
                status="success",
                duration_ms=elapsed_ms(started_at),
                account_id=request.account_id,
            )
            add_log(
                "AGENT_RESPONSE",
                user_name=hash_identifier(request.user_name),
                response=redact_user_content(response),
            )

    async def _respond(self, request: QueuedRequest) -> str:
        """Invoke the session agent, rebuilding it after each failed attempt."""
        add_log(
            "USER_MESSAGE",
            user_name=hash_identifier(request.user_name),
            user_role=str(request.user_role),
            message=redact_user_content(request.question),
            session_id=hash_identifier(request.session_id),
            platform=request.platform,
        )
        system_content = _build_system_content(request)
        agent = self._get_session_agent(request)

        attempt = 1
        while True:
            try:
                return await _generate_response(agent, request, system_content)
            except _CONTROL_SIGNALS:
                raise
            except BaseException as error:
                root_cause = unwrap_exception(error)
                _log_invoke_failure(request, root_cause, attempt)
                if attempt == MAX_INVOKE_ATTEMPTS:
                    raise

            attempt += 1
            _log_invoke_retry(request, root_cause, attempt)
            agent = await self._rebuild_session_agent(request)

    def _get_session_agent(self, request: QueuedRequest) -> Any:
        now = time.time()
        with sessions_lock:
            clear_expired_sessions(now)
            session, was_created = upsert_session(request.session_id, now)
            if was_created:
                add_log(
                    "SESSION",
                    action="Created",
                    user_name=hash_identifier(request.user_name),
                    session_id=hash_identifier(request.session_id),
                )

            if session["agent"] is None:
                set_session_agent(request.session_id, self._create_agent())
                request.log(
                    "operation_completed",
                    status="success",
                    operation="create_session_agent",
                )

            return session["agent"]

    async def _rebuild_session_agent(self, request: QueuedRequest) -> Any:
        """Refresh tools and discard possibly damaged conversation state."""
        try:
            await self.refresh_tools()
        except Exception as error:
            request.log(
                "operation_failed",
                level="warning",
                status="retrying",
                operation="refresh_mcp_tools",
                error=error,
            )
            self._client = create_mcp_client()
            await self.refresh_tools()

        agent = self._create_agent()
        with sessions_lock:
            set_session_agent(request.session_id, agent)

        return agent

    def _create_agent(self) -> Any:
        return create_agent(
            model=self._model,
            tools=self._tools,
            system_prompt=SYS_PROMPT,
            checkpointer=MemorySaver(),
        )


def _build_model() -> Any:
    if not GOOGLE_API_KEY:
        log_event(
            "job_failed",
            "agent_runtime",
            level="critical",
            status="error",
            job="agent_startup",
            reason="missing_google_api_key",
        )

    primary = ChatGoogleGenerativeAI(
        model="gemini-3.8-flash", google_api_key=GOOGLE_API_KEY,
    )
    fallback = ChatGoogleGenerativeAI(
        model="gemini-3.5-flash-lite", google_api_key=GOOGLE_API_KEY,
    )
    return primary.with_fallbacks([fallback])


@contextmanager
def _request_context(request: QueuedRequest) -> Iterator[None]:
    """Scope log metadata and caller identity to one request."""
    correlation_token = request_correlation_id.set(request.correlation_id)
    platform_token = request_platform.set(request.source_platform)
    caller_token = current_caller.set(None)
    try:
        yield
    finally:
        current_caller.reset(caller_token)
        request_platform.reset(platform_token)
        request_correlation_id.reset(correlation_token)


def _build_system_content(request: QueuedRequest) -> str:
    now = datetime.fromtimestamp(request.timestamp, tz=TZ_TPE)
    content = (
        f"Current time in Taiwan：{now:%Y-%m-%d %H:%M:%S}, {now:%A}。"
        f"User name：{request.user_name}, User role：{request.user_role}, "
        f"Channel ID: {request.channel_id}, Platform: {request.platform}"
    )

    member = request.member
    if member is None:
        return content
    if personality := " ".join((member.personal_prompt or "").split()):
        # Members control this text: a JSON string stays on one line and escapes quotes.
        content += f"\nUser personality：{json.dumps(personality, ensure_ascii=False)}"
    if member.subscribe:
        content += f"\nUser subscribe：{member.subscribe}"
    return content


async def _generate_response(
    agent: Any, request: QueuedRequest, system_content: str,
) -> str:
    """Generate a reply, retrying once if it contains unsupported URLs."""
    # Keep previously observed tool URLs across attempts.
    tool_results: list[str] = []
    response = ""

    for attempt in range(1, MAX_URL_ATTEMPTS + 1):
        if attempt > 1:
            _log_url_retry(request, attempt)
            system_content += _URL_RETRY_INSTRUCTION

        messages = await _invoke_agent(agent, request, system_content, tool_results)

        # Include tool history: follow-up turns may reuse earlier URLs.
        history = [
            extract_tool_text(message)
            for message in messages
            if getattr(message, "type", None) == "tool"
        ]
        response, urls_rejected = validate_urls_in_response(
            extract_response_text(messages[-1].content),
            tool_results + history,
            prompt_text=SYS_PROMPT,
        )
        if not urls_rejected:
            break

    return response


async def _invoke_agent(
    agent: Any,
    request: QueuedRequest,
    system_content: str,
    tool_results: list[str],
) -> list[Any]:
    user_content = (
        f"[Name:{request.user_name} Role:{request.user_role}] "
        f"Message: {request.question}"
    )
    result = await agent.ainvoke(
        {
            "messages": [
                {"role": "user", "content": user_content},
                {"role": "system", "content": system_content},
            ]
        },
        config={
            "configurable": {"thread_id": request.session_id},
            "callbacks": [DiscordLogCallbackHandler(request.summary, tool_results)],
            "metadata": {
                "correlation_id": request.correlation_id,
                "platform": request.source_platform,
            },
        },
    )
    return result["messages"]


def _log_invoke_failure(
    request: QueuedRequest, root_cause: BaseException, attempt: int,
) -> None:
    add_log("ERROR", error=type(root_cause).__name__, context="Tool execution")
    request.log(
        "agent_retry",
        level="warning",
        status="failure",
        reason="invoke_error",
        attempt=attempt,
        error=root_cause,
    )


def _log_invoke_retry(
    request: QueuedRequest, root_cause: BaseException, attempt: int,
) -> None:
    request.record_retry()
    add_log(
        "RETRY",
        user_name=hash_identifier(request.user_name),
        reason=f"Tool 執行錯誤，重試中 ({type(root_cause).__name__})",
        attempt=attempt,
    )
    request.log(
        "agent_retry",
        level="warning",
        status="retrying",
        reason="invoke_error",
        attempt=attempt,
        error=root_cause,
    )


def _log_url_retry(request: QueuedRequest, attempt: int) -> None:
    request.record_retry()
    add_log(
        "RETRY",
        user_name=hash_identifier(request.user_name),
        reason="URL 驗證失敗，重試中",
        attempt=attempt,
    )
    request.log(
        "agent_retry",
        level="warning",
        status="retrying",
        reason="url_validation",
        attempt=attempt,
    )


def _fail_request(
    request: QueuedRequest, error: BaseException, started_at: float,
) -> None:
    root_cause = unwrap_exception(error)
    add_log("ERROR", error=type(root_cause).__name__, context="LLM invoke")
    request.log(
        "agent_failed",
        level="error",
        status="error",
        duration_ms=elapsed_ms(started_at),
        account_id=request.account_id,
        error=root_cause,
    )
    if request.summary is not None:
        request.summary.fail(error)

    # Reset incomplete tool-call history so later requests can recover.
    with sessions_lock:
        reset_session_agent(request.session_id)

    if not request.future.done():
        failure = AgentExecutionError(
            "⚠️ 發生錯誤，請稍後再試。\nError occurred, please try again later."
        )
        failure.__cause__ = error
        request.future.set_exception(failure)
