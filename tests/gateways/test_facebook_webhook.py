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

from ian.gateways import facebook_webhook
from ian.application.agent import AgentResult


def test_cleanup_processed_messages_removes_only_expired_entries(monkeypatch):
    monkeypatch.setattr(
        facebook_webhook,
        "PROCESSED_MESSAGES",
        {"expired": 399.0, "boundary": 400.0, "recent": 999.0},
    )
    monkeypatch.setattr(facebook_webhook.time, "time", lambda: 1000.0)

    facebook_webhook.cleanup_processed_messages()

    assert facebook_webhook.PROCESSED_MESSAGES == {
        "boundary": 400.0,
        "recent": 999.0,
    }


@pytest.mark.parametrize(
    ("message", "processed_messages"),
    [
        pytest.param(
            {"mid": "duplicate", "text": "hello"},
            {"duplicate": 1.0},
            id="duplicate-mid",
        ),
        pytest.param(
            {"mid": "echo", "text": "hello", "is_echo": True},
            {},
            id="echo",
        ),
        pytest.param({"text": "hello"}, {}, id="missing-mid"),
    ],
)
def test_handle_facebook_messages_skips_nonprocessable_messages(
    monkeypatch, message, processed_messages
):
    expected_processed_messages = processed_messages.copy()
    monkeypatch.setattr(facebook_webhook, "PROCESSED_MESSAGES", processed_messages)
    monkeypatch.setattr(facebook_webhook, "cleanup_processed_messages", lambda: None)
    monkeypatch.setattr(
        facebook_webhook,
        "process_message_task",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("message should not be processed")
        ),
    )

    facebook_webhook.handle_facebook_messages(
        {"entry": [{"messaging": [{"sender": {"id": "sender-1"}, "message": message}]}]}
    )

    assert facebook_webhook.PROCESSED_MESSAGES == expected_processed_messages


def test_handle_facebook_messages_routes_new_message_to_background_task(
    monkeypatch, capsys
):
    processed = []

    async def fake_process(sender_id, text, mid, *, observation):
        processed.append((sender_id, text, mid))
        observation.finish("success")

    class ImmediateThread:
        def __init__(self, target, args):
            self.target = target
            self.args = args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(facebook_webhook, "PROCESSED_MESSAGES", {})
    monkeypatch.setattr(facebook_webhook, "cleanup_processed_messages", lambda: None)
    monkeypatch.setattr(facebook_webhook.time, "time", lambda: 123.0)
    monkeypatch.setattr(facebook_webhook, "process_message_task", fake_process)
    monkeypatch.setattr(facebook_webhook.threading, "Thread", ImmediateThread)

    facebook_webhook.handle_facebook_messages(
        {
            "entry": [
                {
                    "messaging": [
                        {
                            "sender": {"id": "sender-1"},
                            "message": {"mid": "mid-1", "text": "hello"},
                        }
                    ]
                }
            ]
        }
    )

    assert facebook_webhook.PROCESSED_MESSAGES == {"mid-1": 123.0}
    assert processed == [("sender-1", "hello", "mid-1")]
    entry = json.loads(capsys.readouterr().err)
    assert entry["event"] == "request_received"
    assert entry["correlation_id"].startswith("sha256:")
    assert "sender-1" not in json.dumps(entry)
    assert "mid-1" not in json.dumps(entry)
    assert "hello" not in json.dumps(entry)


@pytest.mark.parametrize(
    ("mid", "reaction_emoji", "expected_reactions"),
    [
        pytest.param("mid-1", "🙏", [("sender-1", "mid-1", "🙏")], id="reaction"),
        pytest.param("mid-1", None, [], id="no-reaction"),
        pytest.param(None, "🙏", [], id="missing-mid"),
    ],
)
def test_process_message_task_handles_no_response_reactions(
    monkeypatch, capsys, mid, reaction_emoji, expected_reactions
):
    typing_calls = []
    reactions = []
    metric_records = []

    async def fake_typing(recipient_id, action, _correlation_id=None):
        typing_calls.append((recipient_id, action))

    async def fake_agent(_request):
        return AgentResult(
            text="[NO_RESPONSE]",
            should_reply=False,
            reaction_emoji=reaction_emoji,
        )

    async def find_member(*_args):
        return None

    monkeypatch.setattr(facebook_webhook, "send_typing_indicator", fake_typing)
    monkeypatch.setattr(facebook_webhook, "get_fb_user_profile", lambda _id: "Alice")
    monkeypatch.setattr(
        facebook_webhook.member_service, "find_user_by_platform", find_member
    )
    monkeypatch.setattr(facebook_webhook.agent_service, "handle", fake_agent)
    monkeypatch.setattr(
        facebook_webhook,
        "send_reaction",
        lambda sender_id, message_id, emoji, _correlation_id=None: reactions.append(
            (sender_id, message_id, emoji)
        ) or True,
    )
    monkeypatch.setattr(
        facebook_webhook,
        "send_message",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("Facebook message should not be sent")
        ),
    )
    monkeypatch.setattr(
        facebook_webhook,
        "chat_history_service",
        SimpleNamespace(
            record=lambda **_kwargs: (_ for _ in ()).throw(
                AssertionError("no-response should not be persisted")
            )
        ),
    )
    monkeypatch.setattr(
        facebook_webhook.metrics_service,
        "record_gateway_message",
        lambda platform, outcome: metric_records.append((platform, outcome)),
    )

    asyncio.run(facebook_webhook.process_message_task("sender-1", "hello", mid=mid))

    assert typing_calls == [
        ("sender-1", "typing_on"),
        ("sender-1", "typing_off"),
    ]
    assert reactions == expected_reactions
    assert metric_records == [("facebook", "no_response")]
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [entry["event"] for entry in entries] == ["agent_invoked", "no_response"]
    assert "sender-1" not in json.dumps(entries)
    assert "hello" not in json.dumps(entries)


@pytest.mark.parametrize("history_outcome", [True, False])
@pytest.mark.parametrize("agent_error", [False, True])
def test_process_message_task_records_reply_without_changing_delivery(
    monkeypatch, history_outcome, agent_error
):
    typing_calls = []
    sent_messages = []
    history_calls = []

    async def fake_typing(recipient_id, action, _correlation_id=None):
        typing_calls.append((recipient_id, action))

    async def fake_agent(_request):
        return AgentResult(
            text="private answer", should_reply=True,
            reason="error" if agent_error else None,
        )

    async def find_member(*_args):
        return None

    def record_history(**kwargs):
        history_calls.append(kwargs)
        return history_outcome

    monkeypatch.setattr(facebook_webhook, "send_typing_indicator", fake_typing)
    monkeypatch.setattr(facebook_webhook, "get_fb_user_profile", lambda _id: "Alice")
    monkeypatch.setattr(
        facebook_webhook.member_service, "find_user_by_platform", find_member
    )
    monkeypatch.setattr(facebook_webhook.agent_service, "handle", fake_agent)
    monkeypatch.setattr(
        facebook_webhook,
        "send_message",
        lambda *args: sent_messages.append(args) or True,
    )
    monkeypatch.setattr(
        facebook_webhook,
        "chat_history_service",
        SimpleNamespace(record=record_history),
    )
    metrics = Mock()
    monkeypatch.setattr(facebook_webhook, "metrics_service", metrics)

    asyncio.run(
        facebook_webhook.process_message_task(
            "sender-1", "private question", mid="mid-1"
        )
    )

    assert typing_calls == [
        ("sender-1", "typing_on"),
        ("sender-1", "typing_off"),
    ]
    assert len(sent_messages) == 1
    assert sent_messages[0][:2] == ("sender-1", "private answer")
    assert history_calls == [
        {
            "platform": facebook_webhook.Platform.FB,
            "sender_id": "sender-1",
            "user_name": "Alice",
            "user_message": "private question",
            "bot_response": "private answer",
        }
    ]
    metrics.record_gateway_message.assert_called_once_with(
        "facebook", "error" if agent_error else "success"
    )


@pytest.mark.parametrize(
    ("result", "expected_event", "expected_status", "expected_level"),
    [
        pytest.param(200, "reply_sent", "success", "info", id="success"),
        pytest.param(204, "external_send_failure", "failure", "warning", id="no-content"),
        pytest.param(500, "external_send_failure", "failure", "warning", id="http-failure"),
        pytest.param("timeout", "external_send_failure", "error", "error", id="timeout"),
    ],
)
@pytest.mark.parametrize("reaction", [False, True], ids=["message", "reaction"])
def test_delivery_emits_correlated_redacted_result(
    monkeypatch, capsys, result, expected_event, expected_status, expected_level, reaction
):
    token = "private-access-token"
    monkeypatch.setattr(facebook_webhook, "PAGE_ACCESS_TOKEN", token)
    post = Mock(
        return_value=SimpleNamespace(status_code=result, text="private response body"),
        side_effect=(
            facebook_webhook.requests.exceptions.Timeout(f"private detail {token}")
            if result == "timeout" else None
        ),
    )
    monkeypatch.setattr(facebook_webhook.requests, "post", post)

    payload = {"recipient": {"id": "sender-1"}}
    if reaction:
        delivered = facebook_webhook.send_reaction(
            "sender-1", "mid-1", "🙏", correlation_id="sha256:correlation"
        )
        payload.update(
            sender_action="react",
            payload={"message_id": "mid-1", "reaction": "🙏"},
        )
    else:
        delivered = facebook_webhook.send_message(
            "sender-1", "private reply", correlation_id="sha256:correlation"
        )
        payload["message"] = {"text": "private reply"}

    post.assert_called_once_with(
        f"https://graph.facebook.com/v18.0/me/messages?access_token={token}",
        headers={"Content-Type": "application/json"},
        json=payload,
        timeout=10,
    )

    assert delivered is (result == 200)
    entry = json.loads(capsys.readouterr().err)
    assert entry["event"] == expected_event
    assert entry["status"] == expected_status
    assert entry["level"] == expected_level
    assert entry["correlation_id"] == "sha256:correlation"
    assert entry["recipient_id"] == facebook_webhook.hash_identifier("sender-1")
    assert entry.get("message_id") == (
        facebook_webhook.hash_identifier("mid-1") if reaction else None
    )
    operation = "send_reaction" if reaction else "send_message"
    assert entry.get("operation") == (operation if result != 200 else None)
    assert entry.get("reply_type") == ("reaction" if reaction and result == 200 else None)
    assert entry.get("error_type") == ("Timeout" if result == "timeout" else None)
    assert entry.get("http_status") == (result if result in (204, 500) else None)
    serialized = json.dumps(entry)
    assert "payload" not in entry
    assert "sender_action" not in entry
    for private_value in (
        "sender-1", "mid-1", "private reply", "private response body",
        "private detail", token,
    ):
        assert private_value not in serialized


@pytest.mark.parametrize("failure", [500, "connection"])
@pytest.mark.parametrize("reaction", [False, True])
def test_failed_delivery_never_counts_success_or_records_history(
    monkeypatch, failure, reaction
):
    def post(*_args, **_kwargs):
        if failure == "connection":
            raise facebook_webhook.requests.exceptions.ConnectionError("private detail")
        return SimpleNamespace(status_code=failure)

    monkeypatch.setattr(facebook_webhook.requests, "post", post)
    monkeypatch.setattr(facebook_webhook, "send_typing_indicator", AsyncMock())
    monkeypatch.setattr(facebook_webhook, "get_fb_user_profile", lambda _id: "User")
    monkeypatch.setattr(
        facebook_webhook.member_service, "find_user_by_platform", AsyncMock(return_value=None)
    )
    agent = AsyncMock(return_value=AgentResult(
        text="answer", should_reply=not reaction,
        reaction_emoji="🙏" if reaction else None,
    ))
    monkeypatch.setattr(facebook_webhook.agent_service, "handle", agent)
    metrics = Mock()
    history = Mock()
    monkeypatch.setattr(facebook_webhook, "metrics_service", metrics)
    monkeypatch.setattr(facebook_webhook, "chat_history_service", history)

    asyncio.run(facebook_webhook.process_message_task("sender", "question", mid="mid"))

    metrics.record_gateway_message.assert_called_once_with("facebook", "error")
    history.record.assert_not_called()
    assert agent.call_args.args[0].correlation_id == facebook_webhook.hash_identifier("mid")


@pytest.mark.parametrize(
    ("reason", "outcome"),
    [("usage_limit", "rate_limited"), ("rejected", "rejected")],
)
def test_policy_replies_are_not_counted_as_answers(monkeypatch, reason, outcome):
    monkeypatch.setattr(
        facebook_webhook.requests, "post",
        lambda *_args, **_kwargs: SimpleNamespace(status_code=200),
    )
    monkeypatch.setattr(facebook_webhook, "send_typing_indicator", AsyncMock())
    monkeypatch.setattr(facebook_webhook, "get_fb_user_profile", lambda _: "User")
    monkeypatch.setattr(
        facebook_webhook, "member_service",
        Mock(find_user_by_platform=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(
        facebook_webhook.agent_service, "handle",
        AsyncMock(return_value=AgentResult(
            text="policy reply", should_reply=True, reason=reason,
        )),
    )
    monkeypatch.setattr(facebook_webhook, "chat_history_service", Mock())
    metrics = Mock()
    monkeypatch.setattr(facebook_webhook, "metrics_service", metrics)

    asyncio.run(facebook_webhook.process_message_task("sender", "question", mid="mid"))

    metrics.record_gateway_message.assert_called_once_with("facebook", outcome)
    metrics.record_gateway_issue.assert_not_called()


def test_facebook_empty_reply_turns_typing_off_without_recording_history(monkeypatch):
    monkeypatch.setattr(
        facebook_webhook.member_service, "find_user_by_platform",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(facebook_webhook, "get_fb_user_profile", lambda _: "User")
    typing = AsyncMock()
    monkeypatch.setattr(facebook_webhook, "send_typing_indicator", typing)
    send = Mock(return_value=True)
    monkeypatch.setattr(facebook_webhook, "send_message", send)
    monkeypatch.setattr(
        facebook_webhook.agent_service, "handle",
        AsyncMock(return_value=AgentResult(text=" \n", should_reply=True)),
    )
    history = Mock()
    metrics = Mock()
    monkeypatch.setattr(facebook_webhook, "chat_history_service", history)
    monkeypatch.setattr(facebook_webhook, "metrics_service", metrics)

    asyncio.run(facebook_webhook.process_message_task("sender-1", "question", mid="mid-1"))

    assert [call.args[1] for call in typing.await_args_list] == ["typing_on", "typing_off"]
    send.assert_called_once()
    assert "Ian is currently busy" in send.call_args.args[1]
    history.record.assert_not_called()
    metrics.record_gateway_message.assert_called_once_with("facebook", "error")
    metrics.record_gateway_issue.assert_called_once_with("facebook", "agent", "error")
