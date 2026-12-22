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

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from typing import Any, TextIO

from ian.domain.time import TZ_TPE
from ian.utils.redaction import sanitize_log_fields


LOG_LEVELS = frozenset({"debug", "info", "warning", "error", "critical"})
request_correlation_id: ContextVar[str | None] = ContextVar(
    "request_correlation_id", default=None
)
request_platform: ContextVar[str] = ContextVar("request_platform", default="unknown")

_RESERVED_FIELDS = frozenset(
    {
        "timestamp",
        "level",
        "event",
        "component",
        "platform",
        "status",
        "duration_ms",
        "error_type",
        "correlation_id",
    }
)


def elapsed_ms(started_at: float) -> float:
    """Return elapsed monotonic time in milliseconds."""
    return (time.monotonic() - started_at) * 1000


class StructuredLogger:
    """Emit sanitized JSON Lines to stderr or another local text stream."""

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._stream = stream
        self._clock = clock or (lambda: datetime.now(TZ_TPE))
        self._lock = threading.Lock()

    def emit(
        self,
        event: str,
        component: str,
        *,
        level: str = "info",
        platform: str | None = None,
        status: str | None = None,
        duration_ms: float | int | None = None,
        error: BaseException | None = None,
        correlation_id: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        if level not in LOG_LEVELS:
            raise ValueError(f"Unsupported log level: {level}")
        if not event.strip() or not component.strip():
            raise ValueError("event and component are required")

        conflicting = _RESERVED_FIELDS.intersection(fields)
        if conflicting:
            names = ", ".join(sorted(conflicting))
            raise ValueError(f"Reserved log fields must use named parameters: {names}")

        timestamp = self._clock()
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=TZ_TPE)
        timestamp = timestamp.astimezone(TZ_TPE)

        entry: dict[str, Any] = {
            "timestamp": timestamp.isoformat(),
            "level": level,
            "event": event,
            "component": component,
        }
        optional = {
            "platform": platform,
            "status": status,
            "duration_ms": duration_ms,
            "error_type": type(error).__name__ if error is not None else None,
            "correlation_id": correlation_id,
        }
        entry.update({key: value for key, value in optional.items() if value is not None})
        entry.update(sanitize_log_fields(fields))

        payload = json.dumps(
            entry,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
            allow_nan=False,
        )
        stream = self._stream or sys.stderr
        with self._lock:
            stream.write(payload + "\n")
            stream.flush()

        return entry


_application_logger = StructuredLogger()


def log_event(event: str, component: str, **kwargs: Any) -> dict[str, Any]:
    """Emit an application event through the shared structured logger."""
    kwargs.setdefault("correlation_id", request_correlation_id.get())
    return _application_logger.emit(event, component, **kwargs)
