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
from unittest.mock import Mock

import pytest

from ian.infrastructure.agent import callbacks, logging, sessions, usage


def test_local_agent_logging_never_starts_discord_delivery(monkeypatch, capsys):
    monkeypatch.setattr(logging, "local_logging", False)
    monkeypatch.setattr(logging, "log_processor_started", False)
    calls = []
    monkeypatch.setattr(logging.log_queue, "put", calls.append)
    monkeypatch.setattr(
        logging,
        "_discord_client",
        lambda: (_ for _ in ()).throw(AssertionError("Discord must not be used")),
    )

    logging.configure_local_logging()
    logging.start_log_processor()
    logging.send_startup_notification()
    logging.add_log("TOOL_CALL", tool_name="event_retriever", args="private arguments")

    assert logging.log_processor_started is False
    assert calls == []
    output = capsys.readouterr().err
    assert "event_retriever" in output
    assert "private arguments" not in output


def test_agent_callbacks_redact_tool_payloads_and_error_messages(monkeypatch):
    recorded = []
    monkeypatch.setattr(
        callbacks,
        "add_log",
        lambda log_type, **fields: recorded.append({"type": log_type, **fields}),
    )
    handler = callbacks.DiscordLogCallbackHandler()

    handler.on_tool_start({"name": "lookup"}, "private tool arguments")
    handler.on_tool_end("private tool result", name="lookup")
    handler.on_tool_error(RuntimeError("private error detail"))

    assert recorded == [
        {
            "type": "TOOL_CALL",
            "tool_name": "lookup",
            "args": "[REDACTED content_length=22]",
        },
        {
            "type": "TOOL_RESULT",
            "tool_name": "lookup",
            "result": "[REDACTED content_length=19]",
        },
        {
            "type": "ERROR",
            "error": "RuntimeError",
            "context": "Tool execution",
        },
    ]
    assert handler.tool_results == ["private tool result"]


def test_only_request_summary_is_queued_for_discord(monkeypatch, capsys):
    queued = []
    discord = Mock()
    discord.send_channel_message.return_value.status_code = 200
    monkeypatch.setattr(logging, "local_logging", False)
    monkeypatch.setattr(logging.log_queue, "put", queued.append)
    monkeypatch.setattr(logging, "discord", discord)

    logging.add_log("USER_MESSAGE", message="private question")
    logging.add_log("SESSION", action="Created")
    logging.add_log("TOOL_CALL", tool_name="lookup", args="private arguments")
    logging.add_log("TOOL_RESULT", tool_name="lookup", result="private result")
    logging.add_log("ERROR", error="RuntimeError", context="Tool execution")
    logging.add_log("AGENT_RESPONSE", response="private response")
    summary = logging.RequestSummary(
        platform="Discord",
        correlation_id="request-1",
        outcome="completed",
        retries=1,
        response_length=236,
        error_type=None,
        started_at=10,
    )
    summary.record_tool("lookup")
    monkeypatch.setattr(logging.time, "monotonic", lambda: 11.2)
    summary.emit()

    assert len(queued) == 1
    logging._send_log_to_discord_sync(queued[0])
    discord.send_channel_message.assert_called_once()
    channel_id, message = discord.send_channel_message.call_args.args
    assert channel_id == logging.LOG_CHANNEL_ID
    assert "REQUEST_SUMMARY" in message
    assert "request-1" in message
    assert "lookup x1" in message
    assert "236 chars" in message
    assert "1.20s" in message
    assert "sent" not in message
    output = capsys.readouterr().err
    entries = [json.loads(line) for line in output.splitlines()]
    assert entries[-1] == queued[0]
    assert entries[-1]["event"] == "request_summary"
    assert entries[-1]["correlation_id"] == "request-1"
    assert "request_id" not in entries[-1]
    for private in ("private question", "private arguments", "private result", "private response"):
        assert private not in message
        assert private not in output


@pytest.mark.parametrize("local", [False, True])
def test_request_summary_retains_counts_across_callbacks_without_payloads(
    monkeypatch, local, capsys
):
    queued = []
    monkeypatch.setattr(logging, "local_logging", local)
    monkeypatch.setattr(logging.log_queue, "put", queued.append)
    summary = logging.RequestSummary(platform="LINE")

    first = callbacks.DiscordLogCallbackHandler(summary)
    first.on_tool_start({"name": "lookup"}, "private arguments")
    first.on_tool_end("private result", name="lookup")
    second = callbacks.DiscordLogCallbackHandler(summary)
    second.on_tool_start({"name": "lookup"}, "other private arguments")

    summary.response_length = 236
    summary.emit()

    assert summary.tool_calls == {"lookup": 2}
    entries = [
        json.loads(line) for line in capsys.readouterr().err.splitlines()
    ]
    assert entries[-1]["event"] == "request_summary"
    assert entries[-1]["correlation_id"] == summary.correlation_id
    assert len(queued) == (0 if local else 1)
    if not local:
        assert queued[0]["tool_calls"] == {"lookup": 2}
        assert queued[0]["response_length"] == 236
        assert "private" not in json.dumps(queued[0])


@pytest.mark.parametrize("failure", ["http", "exception"])
def test_summary_delivery_failure_preserves_correlation(monkeypatch, capsys, failure):
    queued = []
    discord = Mock()
    if failure == "http":
        discord.send_channel_message.return_value.status_code = 503
    else:
        discord.send_channel_message.side_effect = RuntimeError("private error detail")
    monkeypatch.setattr(logging, "local_logging", False)
    monkeypatch.setattr(logging.log_queue, "put", queued.append)
    monkeypatch.setattr(logging, "discord", discord)

    logging.RequestSummary(platform="LINE", correlation_id="request-1").emit()
    logging._send_log_to_discord_sync(queued[0])

    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [entry["event"] for entry in entries] == [
        "request_summary", "external_send_failure",
    ]
    assert all(entry["correlation_id"] == "request-1" for entry in entries)
    assert entries[0]["status"] == "completed"
    assert entries[1]["operation"] == "send_agent_log"
    assert "private" not in json.dumps(entries)


def test_usage_logs_counts_without_exposing_user_id(monkeypatch, capsys):
    monkeypatch.setattr(usage, "usage_tracker", {})
    monkeypatch.setattr(usage, "DAILY_LIMIT", 2)

    assert usage.check_and_update_usage("private-user-id") is True
    assert usage.check_and_update_usage("private-user-id") is True
    assert usage.check_and_update_usage("private-user-id") is False

    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [entry["event"] for entry in entries] == [
        "usage_updated",
        "usage_updated",
        "usage_limit_reached",
    ]
    assert [entry["usage_count"] for entry in entries] == [1, 2, 2]
    assert "private-user-id" not in json.dumps(entries)


def test_session_cleanup_preserves_live_state_without_exposing_identity(monkeypatch, capsys):
    live = {"last_interaction_time": 2.0, "agent": object(), "memory": object()}
    monkeypatch.setattr(sessions, "sessions", {
        "private-expired-id": {"last_interaction_time": 0.0},
        "live": live,
    })

    with sessions.sessions_lock:
        _session, created = sessions.upsert_session(
            "private-session-id",
            "Private Name",
            "member",
            "private-channel-id",
            1.0,
        )
        sessions.clear_expired_sessions(2.0 + sessions.TIMEOUT_SECONDS)
    asyncio.run(sessions.clear_session("private-session-id"))

    assert created is True
    assert sessions.sessions == {"live": live}
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [entry["event"] for entry in entries] == [
        "session_created",
        "session_expired",
        "session_expired",
        "session_clear_skipped",
    ]
    serialized = json.dumps(entries)
    for sensitive in (
        "private-expired-id", "private-session-id", "Private Name", "private-channel-id",
    ):
        assert sensitive not in serialized
