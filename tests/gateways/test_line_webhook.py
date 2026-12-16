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
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ian.gateways import line_webhook
from ian.application.agent import AgentResult
from ian.domain.members import User


def _event(text, *, group_id=None):
    source = SimpleNamespace(user_id="user-1")
    if group_id is not None:
        source.group_id = group_id
    return SimpleNamespace(
        message=SimpleNamespace(text=text),
        source=source,
        reply_token="reply-token",
    )


def test_handle_line_message_skips_non_whitelisted_group(monkeypatch, capsys):
    metric_records = []
    monkeypatch.setattr(line_webhook, "LINE_ALLOWED_GROUPS", ["allowed-group"])
    monkeypatch.setattr(
        line_webhook.line_bot_api,
        "reply_message",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("LINE API should not be called")
        ),
    )
    monkeypatch.setattr(
        line_webhook.requests,
        "post",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("loading API should not be called")
        ),
    )
    monkeypatch.setattr(
        line_webhook.threading,
        "Thread",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("background task should not start")
        ),
    )
    monkeypatch.setattr(
        line_webhook.metrics_service,
        "record_gateway_message",
        lambda platform, outcome: metric_records.append((platform, outcome)),
    )

    assert line_webhook.handle_line_message(_event("hello", group_id="blocked")) is None
    entry = json.loads(capsys.readouterr().err)
    assert entry["event"] == "request_ignored"
    assert entry["status"] == "unauthorized"
    assert metric_records == [("line", "ignored")]
    assert "blocked" not in json.dumps(entry)
    assert "user-1" not in json.dumps(entry)


@pytest.mark.parametrize("text", ["", "   "])
def test_handle_line_message_replies_to_empty_message(monkeypatch, text):
    replies = []
    monkeypatch.setattr(
        line_webhook.line_bot_api,
        "reply_message",
        lambda token, message: replies.append((token, message.text)),
    )
    monkeypatch.setattr(
        line_webhook.requests,
        "post",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("loading API should not be called")
        ),
    )

    line_webhook.handle_line_message(_event(text))

    assert replies == [("reply-token", "請輸入您的問題！")]


def test_handle_line_message_defers_loading_api_to_background_task(monkeypatch):
    captured = []

    class FakeThread:
        def __init__(self, *, target, args):
            captured.append((target, args))

        def start(self):
            coroutine = captured[0][1][0]
            coroutine.close()

    monkeypatch.setattr(
        line_webhook.requests,
        "post",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("callback must not call loading API")
        ),
    )
    monkeypatch.setattr(line_webhook.threading, "Thread", FakeThread)

    line_webhook.handle_line_message(_event("hello"))

    assert len(captured) == 1


def _stub_line_task(monkeypatch, agent_result, *, history_outcome=True):
    replies = []
    history = []

    monkeypatch.setattr(line_webhook.requests, "post", lambda *_args, **_kwargs: None)

    async def fake_agent(_request):
        return agent_result

    async def find_member(*_args):
        return None

    monkeypatch.setattr(line_webhook, "get_line_user_profile", lambda _id: "Alice")
    monkeypatch.setattr(
        line_webhook.member_service, "find_user_by_platform", find_member
    )
    monkeypatch.setattr(line_webhook.agent_service, "handle", fake_agent)
    monkeypatch.setattr(
        line_webhook.line_bot_api,
        "reply_message",
        lambda token, messages: replies.append((token, messages)),
    )
    monkeypatch.setattr(
        line_webhook.line_bot_api,
        "push_message",
        lambda chat_id, messages: replies.append((f"push:{chat_id}", messages)),
    )
    monkeypatch.setattr(
        line_webhook,
        "chat_history_service",
        SimpleNamespace(
            record=lambda **kwargs: history.append(kwargs) or history_outcome,
        ),
    )
    return replies, history


def test_process_line_message_task_continues_when_loading_indicator_fails(
    monkeypatch, capsys,
):
    replies, history = _stub_line_task(
        monkeypatch, AgentResult(text="answer", should_reply=True),
    )

    def fail_loading(*_args, **_kwargs):
        raise line_webhook.requests.exceptions.RequestException("private loading detail")

    monkeypatch.setattr(line_webhook.requests, "post", fail_loading)

    asyncio.run(
        line_webhook.process_line_message_task(
            "reply-token", "user-1", "hello", "chat-1", "1on1",
        )
    )

    assert len(replies) == 1
    assert len(history) == 1
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [entry["event"] for entry in entries] == [
        "external_send_failure", "agent_invoked", "reply_sent",
    ]
    assert entries[0]["operation"] == "loading_indicator"
    assert "private loading detail" not in json.dumps(entries)


@pytest.mark.parametrize(
    "agent_result",
    [
        pytest.param(
            AgentResult(text="[NO_RESPONSE]", should_reply=False),
            id="agent-no-response",
        ),
        pytest.param(
            AgentResult(
                text="已達今日使用上限",
                should_reply=True,
                reason="usage_limit",
            ),
            id="usage-limit",
        ),
    ],
)
def test_process_line_message_task_skips_no_reply_results(
    monkeypatch, capsys, agent_result
):
    replies, history = _stub_line_task(monkeypatch, agent_result)
    outcomes = []
    monkeypatch.setattr(
        line_webhook.metrics_service, "record_gateway_message",
        lambda platform, outcome: outcomes.append((platform, outcome)),
    )

    asyncio.run(
        line_webhook.process_line_message_task(
            "reply-token", "user-1", "hello", "chat-1", "1on1"
        )
    )

    assert replies == []
    assert history == []
    assert outcomes == [("line", agent_result.outcome)]
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [entry["event"] for entry in entries] == ["agent_invoked", "no_response"]
    assert "user-1" not in json.dumps(entries)
    assert "hello" not in json.dumps(entries)


@pytest.mark.parametrize("history_outcome", [True, False])
def test_process_line_message_task_replies_with_chunks_despite_history_failure(
    monkeypatch, capsys, history_outcome
):
    response = "x" * 2001
    replies, history = _stub_line_task(
        monkeypatch,
        AgentResult(text=response, should_reply=True),
        history_outcome=history_outcome,
    )

    asyncio.run(
        line_webhook.process_line_message_task(
            "reply-token", "user-1", "hello", "chat-1", "1on1"
        )
    )

    assert len(replies) == 1
    token, messages = replies[0]
    assert token == "reply-token"
    assert [message.text for message in messages] == ["x" * 2000, "x"]
    assert history == [
        {
            "platform": line_webhook.Platform.LINE,
            "sender_id": "user-1",
            "user_name": "Alice",
            "user_message": "hello",
            "bot_response": response,
        }
    ]
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [entry["event"] for entry in entries] == ["agent_invoked", "reply_sent"]
    assert entries[-1]["message_count"] == 2
    assert "user-1" not in json.dumps(entries)
    assert "hello" not in json.dumps(entries)


def test_line_forwards_distinct_request_ids_for_the_same_session(monkeypatch):
    _stub_line_task(monkeypatch, AgentResult(text="answer", should_reply=True))
    requests = []

    async def handle(request):
        requests.append(request)
        return AgentResult(text="answer", should_reply=True)

    monkeypatch.setattr(line_webhook.agent_service, "handle", handle)
    for token in ("token-one", "token-two"):
        asyncio.run(line_webhook.process_line_message_task(
            token, "user-1", "question", "chat-1", "1on1"
        ))

    assert requests[0].session_id == requests[1].session_id
    assert [request.correlation_id for request in requests] == [
        line_webhook.hash_identifier("token-one"),
        line_webhook.hash_identifier("token-two"),
    ]


def test_process_line_message_task_falls_back_to_push_message(
    monkeypatch, capsys
):
    replies, history = _stub_line_task(
        monkeypatch,
        AgentResult(text="private agent reply", should_reply=True),
    )
    issues = []
    monkeypatch.setattr(
        line_webhook.metrics_service,
        "record_gateway_issue",
        lambda platform, stage, outcome: issues.append((platform, stage, outcome)),
    )
    monkeypatch.setattr(
        line_webhook.line_bot_api,
        "reply_message",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("private LINE detail")),
    )

    asyncio.run(
        line_webhook.process_line_message_task(
            "reply-token", "user-1", "private question", "chat-1", "1on1"
        )
    )

    assert replies[0][0] == "push:chat-1"
    assert history == [
        {
            "platform": line_webhook.Platform.LINE,
            "sender_id": "user-1",
            "user_name": "Alice",
            "user_message": "private question",
            "bot_response": "private agent reply",
        }
    ]
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert entries[-2]["event"] == "external_send_failure"
    assert entries[-2]["error_type"] == "RuntimeError"
    assert entries[-1]["event"] == "reply_sent"
    assert entries[-1]["status"] == "fallback_success"
    assert issues == [("line", "delivery", "degraded")]
    for sensitive in (
        "reply-token",
        "user-1",
        "chat-1",
        "private question",
        "private agent reply",
        "private LINE detail",
    ):
        assert sensitive not in json.dumps(entries)


def test_process_line_message_task_logs_push_fallback_failure_without_private_data(
    monkeypatch, capsys
):
    _replies, history = _stub_line_task(
        monkeypatch,
        AgentResult(text="private agent reply", should_reply=True),
    )
    outcomes = []
    monkeypatch.setattr(
        line_webhook.metrics_service,
        "record_gateway_message",
        lambda platform, outcome: outcomes.append((platform, outcome)),
    )
    monkeypatch.setattr(
        line_webhook.line_bot_api,
        "reply_message",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("private reply detail")),
    )
    monkeypatch.setattr(
        line_webhook.line_bot_api,
        "push_message",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("private push detail")),
    )

    asyncio.run(
        line_webhook.process_line_message_task(
            "reply-token", "user-1", "private question", "chat-1", "1on1"
        )
    )

    assert history == []
    assert outcomes == [("line", "error")]
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert entries[-1]["event"] == "external_send_failure"
    assert entries[-1]["operation"] == "push_message_fallback"
    assert entries[-1]["error_type"] == "RuntimeError"
    for sensitive in (
        "reply-token",
        "user-1",
        "chat-1",
        "private question",
        "private agent reply",
        "private reply detail",
        "private push detail",
    ):
        assert sensitive not in json.dumps(entries)


@pytest.mark.parametrize("has_member", [False, True])
def test_line_preserves_name_fallback_and_request_fields(monkeypatch, has_member):
    _stub_line_task(monkeypatch, AgentResult(text="answer", should_reply=True))
    member = User(
        id=1, name="Member Name", email="member@example.test", emailVerified=True,
    ) if has_member else None
    monkeypatch.setattr(
        line_webhook.member_service, "find_user_by_platform",
        AsyncMock(return_value=member),
    )
    monkeypatch.setattr(line_webhook, "get_line_user_profile", lambda _: None)
    monkeypatch.setattr(line_webhook.time, "time", lambda: 123.0)
    handle = AsyncMock(return_value=AgentResult(text="answer", should_reply=True))
    monkeypatch.setattr(line_webhook.agent_service, "handle", handle)

    asyncio.run(line_webhook.process_line_message_task(
        "reply-token", "user-1", "question", "chat-1", "1on1",
    ))

    request = handle.call_args.args[0]
    assert request.user_name == ("Member Name" if has_member else "LINE_user-1")
    assert request.member is member
    assert request.session_id == request.account_id == "user-1"
    assert request.channel_id == "chat-1"
    assert request.timestamp == 123.0
    assert request.correlation_id == line_webhook.hash_identifier("reply-token")


def test_line_empty_reply_is_an_agent_error_without_delivery_or_history(monkeypatch):
    replies, history = _stub_line_task(
        monkeypatch, AgentResult(text=" \n", should_reply=True),
    )
    metrics = Mock()
    monkeypatch.setattr(line_webhook, "metrics_service", metrics)

    asyncio.run(line_webhook.process_line_message_task(
        "reply-token", "user-1", "question", "chat-1", "1on1",
    ))

    assert replies == []
    assert history == []
    metrics.record_gateway_message.assert_called_once_with("line", "error")
    metrics.record_gateway_issue.assert_called_once_with("line", "agent", "error")
