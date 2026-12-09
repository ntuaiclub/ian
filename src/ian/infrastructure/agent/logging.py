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

import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from queue import Queue
from uuid import uuid4

from ian.infrastructure.notifications.discord import DiscordHttpClient
from ian.utils.logging import elapsed_ms, log_event

LOG_CHANNEL_ID = 0
discord: DiscordHttpClient | None = None
log_queue: Queue = Queue()
log_processor_started = False
local_logging = False


def unwrap_exception(exc: BaseException) -> BaseException:
    if isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        return unwrap_exception(exc.exceptions[0])
    return exc


@dataclass
class RequestSummary:
    platform: str
    request_id: str = field(default_factory=lambda: uuid4().hex)
    started_at: float = field(default_factory=time.monotonic)
    outcome: str = "completed"
    response_length: int = 0
    retries: int = 0
    error_type: str | None = None
    tool_calls: Counter[str] = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_tool(self, name: str) -> None:
        with self._lock:
            self.tool_calls[name] += 1

    def fail(self, error: BaseException) -> None:
        self.outcome = "error"
        self.error_type = type(unwrap_exception(error)).__name__

    def emit(self) -> None:
        with self._lock:
            tool_calls = dict(self.tool_calls)
        add_log(
            "REQUEST_SUMMARY",
            platform=self.platform,
            request_id=self.request_id,
            outcome=self.outcome,
            duration_ms=elapsed_ms(self.started_at),
            tool_calls=tool_calls,
            retries=self.retries,
            response_length=self.response_length,
            error_type=self.error_type,
        )


def configure_discord_logging(
    client: DiscordHttpClient,
    channel_id: int,
) -> None:
    global discord, LOG_CHANNEL_ID, local_logging
    discord = client
    LOG_CHANNEL_ID = channel_id
    local_logging = False


def configure_local_logging() -> None:
    global local_logging
    local_logging = True


def _discord_client() -> DiscordHttpClient:
    if discord is None:
        raise RuntimeError("Discord agent logging is not configured")
    return discord


def start_log_processor():
    """啟動 log 處理器背景線程（只需呼叫一次）"""
    global log_processor_started
    if local_logging or log_processor_started:
        return
    log_processor_started = True
    thread = threading.Thread(target=_process_log_queue_sync, daemon=True)
    thread.start()
    log_event(
        "service_started",
        "agent_logging",
        status="running",
        service="discord_log_processor",
        channel_id=LOG_CHANNEL_ID,
    )


def send_startup_notification():
    """發送系統啟動通知到 Discord log channel"""
    if local_logging:
        return
    try:
        tz_taipei = timezone(timedelta(hours=8))
        timestamp = datetime.now(tz_taipei).strftime("%Y-%m-%d %H:%M:%S")

        message = (
            "```\n"
            "===================================================\n"
            f"  SYSTEM STARTUP  |  {timestamp}\n"
            "===================================================\n"
            "  Status: ONLINE\n"
            "  Service: NTUAI Chatbot Agent\n"
            "  Platforms: Discord / Facebook / LINE\n"
            "===================================================\n"
            "```"
        )

        response = _discord_client().send_channel_message(LOG_CHANNEL_ID, message)
        if response.status_code != 200:
            log_event(
                "external_send_failure",
                "agent_logging",
                level="warning",
                platform="Discord",
                status="failure",
                channel_id=LOG_CHANNEL_ID,
                operation="send_startup_notification",
                http_status=response.status_code,
            )
        else:
            log_event(
                "reply_sent",
                "agent_logging",
                platform="Discord",
                status="success",
                channel_id=LOG_CHANNEL_ID,
                operation="send_startup_notification",
            )
    except Exception as e:
        log_event(
            "external_send_failure",
            "agent_logging",
            level="error",
            platform="Discord",
            status="error",
            channel_id=LOG_CHANNEL_ID,
            operation="send_startup_notification",
            error=e,
        )


def _process_log_queue_sync():
    """同步背景處理 log 佇列"""
    while True:
        try:
            if not log_queue.empty():
                log_entry = log_queue.get_nowait()
                _send_log_to_discord_sync(log_entry)
            time.sleep(0.5)
        except Exception as e:
            log_event(
                "job_failed",
                "agent_logging",
                level="error",
                status="error",
                job="process_log_queue",
                error=e,
            )


def _send_log_to_discord_sync(log_entry: dict):
    """透過 HTTP API 發送 log 到 Discord channel"""
    try:
        message = format_log_message(log_entry)
        if len(message) > 1900:
            message = message[:1900] + "...(truncated)"

        response = _discord_client().send_channel_message(LOG_CHANNEL_ID, message)
        if response.status_code != 200:
            log_event(
                "external_send_failure",
                "agent_logging",
                level="warning",
                platform="Discord",
                status="failure",
                channel_id=LOG_CHANNEL_ID,
                operation="send_agent_log",
                http_status=response.status_code,
            )
    except Exception as e:
        log_event(
            "external_send_failure",
            "agent_logging",
            level="error",
            platform="Discord",
            status="error",
            channel_id=LOG_CHANNEL_ID,
            operation="send_agent_log",
            error=e,
        )


def format_log_message(log_entry: dict) -> str:
    """Format the single completion summary sent to the Discord log channel."""
    tools = ", ".join(
        f"{name} x{count}" for name, count in sorted(log_entry["tool_calls"].items())
    ) or "none"
    error = log_entry["error_type"]
    error_line = f"Error    : {error}\n" if error else ""
    return (
        "```\n"
        f"[{log_entry['timestamp']}] REQUEST_SUMMARY\n"
        f"Platform : {log_entry['platform']}\n"
        f"Request  : {log_entry['request_id']}\n"
        f"Status   : {log_entry['outcome']}\n"
        f"Duration : {log_entry['duration_ms'] / 1000:.2f}s\n"
        f"Tools    : {tools}\n"
        f"Retries  : {log_entry['retries']}\n"
        f"Generated: {log_entry['response_length']} chars\n"
        f"{error_line}"
        "```"
    )


def add_log(log_type: str, **kwargs):
    """Keep step events local and queue only request summaries for Discord."""
    if local_logging or log_type != "REQUEST_SUMMARY":
        log_event(
            "agent_log",
            "agent_logging",
            status="local",
            log_type=log_type,
            tool_name=kwargs.get("tool_name"),
            details={
                key: value
                for key, value in kwargs.items()
                if key not in {"args", "result"}
            },
        )
        return
    tz_taipei = timezone(timedelta(hours=8))
    timestamp = datetime.now(tz_taipei).strftime("%H:%M:%S")
    log_entry = {"type": log_type, "timestamp": timestamp, **kwargs}
    log_queue.put(log_entry)
