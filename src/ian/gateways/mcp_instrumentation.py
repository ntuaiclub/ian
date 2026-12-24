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

"""Caller checks, outcome tracking, metrics, and logs around MCP tools."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import time
from typing import Literal, ParamSpec, TypeVar

from mcp.server.lowlevel.server import request_ctx

from ian.application.metrics import SOURCE_PLATFORMS
from ian.bootstrap import get_application
from ian.infrastructure.mcp_auth import CallerIdentityError, require_caller
from ian.utils.logging import log_event, request_correlation_id, request_platform


metrics_service = get_application().metrics

McpToolOutcome = Literal["success", "failure", "error", "rejected", "not_ready"]
_ToolParams = ParamSpec("_ToolParams")
_ToolResult = TypeVar("_ToolResult")
_Tool = Callable[_ToolParams, Awaitable[_ToolResult]]
_tool_outcome: ContextVar[McpToolOutcome] = ContextVar("mcp_tool_outcome")


def set_tool_outcome(outcome: McpToolOutcome) -> None:
    """Report a non-success outcome for a tool that still returns a message."""
    _tool_outcome.set(outcome)


def log_tool_failure(
    operation: str,
    error: Exception,
    *,
    platform: str | None = None,
    account_id: str | None = None,
) -> None:
    set_tool_outcome("failure")
    log_event(
        "operation_failed",
        "mcp_server",
        level="error",
        platform=platform,
        status="error",
        operation=operation,
        account_id=account_id,
        error=error,
    )


def instrument_mcp_tool(
    name: str,
) -> Callable[[_Tool[_ToolParams, _ToolResult]], _Tool[_ToolParams, _ToolResult]]:
    def decorator(
        function: _Tool[_ToolParams, _ToolResult],
    ) -> _Tool[_ToolParams, _ToolResult]:
        @wraps(function)
        async def wrapper(
            *args: _ToolParams.args,
            **kwargs: _ToolParams.kwargs,
        ) -> _ToolResult:
            correlation_id, claimed_platform = _request_metadata()
            valid_platform = claimed_platform in SOURCE_PLATFORMS
            platform = claimed_platform if valid_platform else "unknown"

            with _tool_context(correlation_id, platform):
                started_at = time.monotonic()
                try:
                    require_caller()
                    if not valid_platform:
                        log_event(
                            "request_metadata_rejected",
                            "mcp_server",
                            level="warning",
                            reason="invalid_source_platform",
                        )

                    return await function(*args, **kwargs)
                except CallerIdentityError:
                    set_tool_outcome("rejected")
                    log_event(
                        "request_rejected",
                        "mcp_server",
                        level="warning",
                        status="rejected",
                        operation=name,
                        reason="missing_caller_identity",
                    )
                    raise
                except Exception:
                    set_tool_outcome("error")
                    raise
                finally:
                    _record_completion(name, platform, started_at)

        return wrapper

    return decorator


def _request_metadata() -> tuple[str | None, str]:
    """Return the correlation ID and the unverified source platform."""
    context = request_ctx.get(None)
    request = context.request if context is not None else None
    if request is None:
        return None, "unknown"
    return (
        request.headers.get("X-Correlation-ID"),
        request.headers.get("X-Ian-Platform", "unknown"),
    )


@contextmanager
def _tool_context(correlation_id: str | None, platform: str) -> Iterator[None]:
    outcome_token = _tool_outcome.set("success")
    correlation_token = request_correlation_id.set(correlation_id)
    platform_token = request_platform.set(platform)
    try:
        yield
    finally:
        request_platform.reset(platform_token)
        request_correlation_id.reset(correlation_token)
        _tool_outcome.reset(outcome_token)


def _record_completion(name: str, platform: str, started_at: float) -> None:
    outcome = _tool_outcome.get()
    metrics_service.record_mcp_tool(
        name, outcome, time.monotonic() - started_at, platform=platform,
    )
    log_event(
        "tool_completed",
        "mcp_server",
        operation=name,
        status=outcome,
        platform=platform,
    )
