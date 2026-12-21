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
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ian.application.agent import AgentResult
from ian.domain.members import Platform
from ian.gateways import discord_bot


@pytest.mark.skipif(sys.platform == "win32", reason="Requires POSIX SIGINT handling")
def test_discord_exits_after_one_sigint_with_idle_dispatcher():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                """
                import asyncio
                import os
                import signal
                import threading
                from types import SimpleNamespace

                from ian.gateways import discord_bot
                from ian.infrastructure.agent import runtime

                waiting = threading.Event()

                def wait_for_request():
                    waiting.set()
                    return runtime.request_queue.get()

                async def workflow():
                    await asyncio.to_thread(wait_for_request)

                async def start(token, *, reconnect=True):
                    runtime.start_dispatcher("Test", {})
                    assert await asyncio.to_thread(waiting.wait, 5)
                    os.kill(os.getpid(), signal.SIGINT)
                    await asyncio.Event().wait()

                runtime.run_agentic_workflow = workflow
                runtime.start_log_processor = lambda: None
                discord_bot.DISCORD_BOT_TOKEN = "test-token"
                discord_bot.agent_service = SimpleNamespace(close=runtime.stop_dispatcher)
                discord_bot.bot.start = start
                discord_bot.run_discord_bot()
                assert runtime.loop_agent is None
                """
            ),
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("error", [None, RuntimeError("bot failed"), KeyboardInterrupt()])
def test_run_discord_bot_closes_agent_on_exit(monkeypatch, error):
    calls = []

    def run(token):
        assert token == "test-token"
        calls.append("run")
        if error is not None:
            raise error

    monkeypatch.setattr(discord_bot, "DISCORD_BOT_TOKEN", "test-token")
    monkeypatch.setattr(discord_bot.bot, "run", run)
    monkeypatch.setattr(
        discord_bot, "agent_service", SimpleNamespace(close=lambda: calls.append("close"))
    )

    if error is None:
        discord_bot.run_discord_bot()
    else:
        with pytest.raises(type(error)):
            discord_bot.run_discord_bot()

    assert calls == ["run", "close"]


def _interaction(sent_messages):
    async def defer():
        return None

    async def send(message):
        sent_messages.append(message)

    return SimpleNamespace(
        id="private-interaction",
        user=SimpleNamespace(
            id=123456,
            name="private-account-name",
            display_name="Private Display Name",
        ),
        channel_id="private-channel",
        response=SimpleNamespace(defer=defer),
        followup=SimpleNamespace(send=send),
    )


@pytest.mark.parametrize("history_outcome", [True, False])
def test_ask_records_successful_reply_without_changing_delivery(
    monkeypatch, capsys, history_outcome
):
    sent_messages = []
    history_calls = []
    metric_records = []

    async def find_member(*_args):
        return None

    async def handle_agent(_request):
        return AgentResult(text="private answer", should_reply=True)

    def record_history(**kwargs):
        history_calls.append(kwargs)
        return history_outcome

    monkeypatch.setattr(
        discord_bot,
        "member_service",
        SimpleNamespace(find_user_by_platform=find_member),
    )
    monkeypatch.setattr(
        discord_bot.agent_service,
        "handle",
        handle_agent,
    )
    monkeypatch.setattr(
        discord_bot,
        "chat_history_service",
        SimpleNamespace(record=record_history),
    )
    monkeypatch.setattr(
        discord_bot.metrics_service,
        "record_gateway_message",
        lambda platform, outcome: metric_records.append((platform, outcome)),
    )

    asyncio.run(
        discord_bot.ask.callback(
            _interaction(sent_messages),
            "private question",
        )
    )

    assert sent_messages == ["private answer"]
    assert metric_records == [("discord", "success")]
    assert history_calls == [
        {
            "platform": Platform.DISCORD,
            "sender_id": "123456",
            "user_name": "Private Display Name",
            "user_message": "private question",
            "bot_response": "private answer",
        }
    ]
    raw_logs = capsys.readouterr().err
    entries = [json.loads(line) for line in raw_logs.splitlines()]
    assert entries[-1]["event"] == "reply_sent"
    for private_value in (
        "private-interaction",
        "private-account-name",
        "Private Display Name",
        "private-channel",
        "private question",
        "private answer",
        "123456",
    ):
        assert private_value not in raw_logs


def test_ask_does_not_record_no_response(monkeypatch, capsys):
    sent_messages = []

    async def find_member(*_args):
        return None

    async def handle_agent(_request):
        return AgentResult(
            text="[NO_RESPONSE]🙏",
            should_reply=False,
            reaction_emoji="🙏",
        )

    monkeypatch.setattr(
        discord_bot,
        "member_service",
        SimpleNamespace(find_user_by_platform=find_member),
    )
    monkeypatch.setattr(
        discord_bot.agent_service,
        "handle",
        handle_agent,
    )
    monkeypatch.setattr(
        discord_bot,
        "chat_history_service",
        SimpleNamespace(
            record=lambda **_kwargs: (_ for _ in ()).throw(
                AssertionError("no-response should not be persisted")
            )
        ),
    )

    asyncio.run(
        discord_bot.ask.callback(
            _interaction(sent_messages),
            "private question",
        )
    )

    assert sent_messages == ["🙏"]
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert entries[-1]["event"] == "no_response"


def test_ask_falls_back_to_non_member_when_member_lookup_fails(monkeypatch, capsys):
    sent_messages = []
    captured_requests = []

    async def find_member(*_args):
        raise RuntimeError("member service unavailable")

    async def handle_agent(request):
        captured_requests.append(request)
        return AgentResult(text="private answer", should_reply=True)

    monkeypatch.setattr(
        discord_bot,
        "member_service",
        SimpleNamespace(find_user_by_platform=find_member),
    )
    monkeypatch.setattr(
        discord_bot.agent_service,
        "handle",
        handle_agent,
    )
    monkeypatch.setattr(
        discord_bot,
        "chat_history_service",
        SimpleNamespace(record=lambda **_kwargs: True),
    )

    asyncio.run(
        discord_bot.ask.callback(
            _interaction(sent_messages),
            "private question",
        )
    )

    assert sent_messages == ["private answer"]
    assert captured_requests[0].user_role == ["非社員"]
    events = [json.loads(line)["event"] for line in capsys.readouterr().err.splitlines()]
    assert "member_lookup_failed" in events
    assert "reply_sent" in events


@pytest.mark.parametrize(
    ("reason", "outcome"),
    [("usage_limit", "rate_limited"), ("rejected", "rejected")],
)
def test_ask_counts_policy_replies_separately_from_answers(monkeypatch, reason, outcome):
    metrics = Mock()
    monkeypatch.setattr(discord_bot, "metrics_service", metrics)
    monkeypatch.setattr(
        discord_bot, "member_service",
        Mock(find_user_by_platform=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(
        discord_bot.agent_service, "handle",
        AsyncMock(return_value=AgentResult(
            text="policy reply", should_reply=True, reason=reason,
        )),
    )
    monkeypatch.setattr(discord_bot, "chat_history_service", Mock())
    sent = []

    asyncio.run(discord_bot.ask.callback(_interaction(sent), "question"))

    assert sent == ["policy reply"]
    metrics.record_gateway_message.assert_called_once_with("discord", outcome)
    metrics.record_gateway_issue.assert_not_called()


def test_ask_cancellation_finishes_the_request_once(monkeypatch):
    metrics = Mock()
    monkeypatch.setattr(discord_bot, "metrics_service", metrics)
    monkeypatch.setattr(
        discord_bot, "member_service",
        Mock(find_user_by_platform=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(
        discord_bot.agent_service, "handle",
        AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(discord_bot.ask.callback(_interaction([]), "question"))

    metrics.start_gateway_request.assert_called_once_with("discord")
    metrics.record_gateway_message.assert_called_once_with("discord", "error")
    metrics.finish_gateway_request.assert_called_once()
    metrics.record_gateway_issue.assert_called_once_with("discord", "agent", "error")


def test_faq_uses_shared_entry_without_recording_history(monkeypatch):
    interaction = _interaction([])
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    monkeypatch.setattr(
        discord_bot, "member_service",
        Mock(find_user_by_platform=AsyncMock(return_value=None)),
    )
    handle = AsyncMock(return_value=AgentResult(text="answer", should_reply=True))
    monkeypatch.setattr(discord_bot.agent_service, "handle", handle)
    history = Mock()
    monkeypatch.setattr(discord_bot, "chat_history_service", history)
    asyncio.run(discord_bot._answer_question(interaction, "question", source="faq"))

    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    interaction.followup.send.assert_awaited_once_with("answer")
    history.record.assert_not_called()


@pytest.mark.parametrize("answer_length", [2001, 10001])
def test_ask_sends_long_answers_in_order(monkeypatch, answer_length):
    sent_messages = []
    history_calls = []

    async def find_member(*_args):
        return None

    async def handle_agent(_request):
        return AgentResult(text="x" * answer_length, should_reply=True)

    def record_history(**kwargs):
        history_calls.append(kwargs)
        return True

    monkeypatch.setattr(
        discord_bot,
        "member_service",
        SimpleNamespace(find_user_by_platform=find_member),
    )
    monkeypatch.setattr(discord_bot.agent_service, "handle", handle_agent)
    monkeypatch.setattr(
        discord_bot,
        "chat_history_service",
        SimpleNamespace(record=record_history),
    )

    asyncio.run(discord_bot.ask.callback(_interaction(sent_messages), "question"))

    assert sent_messages
    assert all(len(chunk) <= 2000 for chunk in sent_messages)
    assert "".join(sent_messages) == "x" * answer_length
    assert len(history_calls) == 1
    assert history_calls[0]["bot_response"] == "x" * answer_length


def test_ask_does_not_record_history_when_a_later_chunk_fails(monkeypatch):
    sent_messages = []
    attempted_lengths = []
    history_calls = []

    async def find_member(*_args):
        return None

    async def handle_agent(_request):
        return AgentResult(text="x" * 6001, should_reply=True)

    async def send(message):
        attempted_lengths.append(len(message))
        if len(message) > 2000:
            raise RuntimeError("Discord rejected an oversized message")
        if message == "⚠️ Error.":
            sent_messages.append(message)
            return
        sent_messages.append(message)
        if len(sent_messages) == 3:
            raise RuntimeError("third chunk failed")

    def record_history(**kwargs):
        history_calls.append(kwargs)

    interaction = _interaction([])
    interaction.followup.send = send
    interaction.response.is_done = lambda: True

    monkeypatch.setattr(
        discord_bot,
        "member_service",
        SimpleNamespace(find_user_by_platform=find_member),
    )
    monkeypatch.setattr(discord_bot.agent_service, "handle", handle_agent)
    monkeypatch.setattr(
        discord_bot,
        "chat_history_service",
        SimpleNamespace(record=record_history),
    )

    asyncio.run(discord_bot.ask.callback(interaction, "question"))

    assert attempted_lengths == [2000, 2000, 2000, 9]
    assert history_calls == []
