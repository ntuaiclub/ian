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
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from typer.testing import CliRunner

from ian.application.agent import AgentService
from ian.application.members import MemberService
from ian.domain.members import Membership, Platform, User
from ian.gateways import local_chat


class AgentStub:
    def __init__(self):
        self.requests = []
        self.cleared = []
        self.response = "answer"
        self.blocked = False
        self.closed = 0

    async def generate(self, request):
        self.requests.append(request)
        if self.blocked:
            await asyncio.Event().wait()
        return self.response

    async def clear(self, session_id):
        self.cleared.append(session_id)

    async def startup(self):
        pass

    def close(self):
        self.closed += 1


def _users():
    now = datetime.now(timezone.utc)
    return {
        "ian-test-member": User(
            id=1,
            name="Test Member",
            email="member@example.invalid",
            emailVerified=True,
            discord_acc_id="ian-test-member",
            personal_prompt="Use short answers",
            memberships=[
                Membership(
                    id=1,
                    user=1,
                    tier=1,
                    start_at=now - timedelta(days=1),
                    end_at=now + timedelta(days=1),
                )
            ],
        ),
        "ian-test-staff": User(
            id=2,
            name="Test Staff",
            email="staff@example.invalid",
            emailVerified=True,
            role=["check-in-staff"],
            discord_acc_id="ian-test-staff",
        ),
    }


def _members(users):
    members = Mock(spec=MemberService)
    members.find_user_by_platform = AsyncMock(
        side_effect=lambda platform, account_id: users.get(account_id)
    )
    return members


def _input(monkeypatch, commands):
    commands = iter(commands)
    monkeypatch.setattr("builtins.input", lambda prompt: next(commands))


@pytest.mark.asyncio
async def test_chat_switches_real_identities_without_sharing_memory_or_resetting_usage(monkeypatch):
    users = _users()
    members = _members(users)
    adapter = AgentStub()
    _input(
        monkeypatch,
        ["first", "/clear", "second", "/identity staff", "third",
         "/identity member", "fourth", "/exit"],
    )

    await local_chat.LocalChat(
        AgentService(adapter), members, local_chat.ChatIdentity.member, 1
    ).run()

    first, second, third, fourth = adapter.requests
    assert first.account_id == "ian-test-member"
    assert first.member is users["ian-test-member"]
    assert first.user_name == users["ian-test-member"].name
    assert first.user_role == users["ian-test-member"].member_role()
    assert first.platform == "discord"
    assert all(request.source_platform == "local" for request in adapter.requests)
    assert third.account_id == "ian-test-staff"
    assert third.member is users["ian-test-staff"]
    assert third.user_role == users["ian-test-staff"].member_role()
    assert first.session_id == second.session_id == fourth.session_id
    assert third.session_id != first.session_id
    assert adapter.cleared == [
        first.session_id, first.session_id, third.session_id, fourth.session_id,
    ]
    assert all(
        call.args[0] == Platform.DISCORD
        for call in members.find_user_by_platform.call_args_list
    )


@pytest.mark.asyncio
async def test_invalid_switch_keeps_visitor_and_no_response_semantics(monkeypatch, capsys):
    members = _members({})
    adapter = AgentStub()
    adapter.response = "[NO_RESPONSE:🙏]"
    _input(monkeypatch, ["/identity unknown", "/identity staff", "hello", "/exit"])

    await local_chat.LocalChat(
        AgentService(adapter), members, local_chat.ChatIdentity.visitor, 1
    ).run()

    assert adapter.requests[0].account_id == "ian-test-visitor"
    assert adapter.requests[0].member is None
    captured = capsys.readouterr()
    assert "Use /identity" in captured.err
    assert "was not found" in captured.err
    assert "Ian > 🙏" in captured.out
    assert "[NO_RESPONSE" not in captured.out


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", list(local_chat.ChatIdentity))
async def test_resolve_identity_rejects_mismatched_data(identity):
    users = _users()
    if identity is local_chat.ChatIdentity.visitor:
        users[identity.account_id] = users["ian-test-member"]
    elif identity is local_chat.ChatIdentity.member:
        users[identity.account_id] = users["ian-test-member"].model_copy(
            update={"memberships": []}
        )
    else:
        users[identity.account_id] = users["ian-test-staff"].model_copy(
            update={"roles": []}
        )

    with pytest.raises(local_chat.LocalChatError):
        await local_chat.resolve_identity(_members(users), identity)


@pytest.mark.asyncio
async def test_chat_refreshes_member_data_before_each_message(monkeypatch):
    users = _users()
    members = _members(users)
    adapter = AgentStub()
    calls = iter(["hello", "updated", "/exit"])

    def read(_prompt):
        command = next(calls)
        if command == "updated":
            users["ian-test-member"] = users["ian-test-member"].model_copy(
                update={"personal_prompt": "Updated note"}
            )
        return command

    monkeypatch.setattr("builtins.input", read)
    await local_chat.LocalChat(
        AgentService(adapter), members, local_chat.ChatIdentity.member, 1
    ).run()

    assert adapter.requests[0].member.personal_prompt == "Use short answers"
    assert adapter.requests[1].member.personal_prompt == "Updated note"


@pytest.mark.asyncio
@pytest.mark.parametrize("end_signal", [EOFError, KeyboardInterrupt])
async def test_chat_clears_session_on_terminal_exit(monkeypatch, end_signal):
    adapter = AgentStub()

    def read(_prompt):
        raise end_signal

    monkeypatch.setattr("builtins.input", read)
    if end_signal is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            await local_chat.LocalChat(
                AgentService(adapter), _members({}), local_chat.ChatIdentity.visitor, 1
            ).run()
    else:
        await local_chat.LocalChat(
            AgentService(adapter), _members({}), local_chat.ChatIdentity.visitor, 1
        ).run()
    assert len(adapter.cleared) == 1


@pytest.mark.parametrize("failure", [None, "timeout", "lookup"])
def test_chat_closes_agent_on_normal_exit_and_errors(monkeypatch, failure):
    adapter = AgentStub()
    adapter.blocked = failure == "timeout"
    members = _members({})
    if failure == "lookup":
        members.find_user_by_platform.side_effect = RuntimeError("private remote details")

    def application(*, local_chat):
        assert local_chat is True
        return SimpleNamespace(agent=AgentService(adapter), members=members)

    monkeypatch.setattr("ian.bootstrap.build_application", application)
    _input(monkeypatch, ["hello", "/exit"])
    app = local_chat.typer.Typer()

    @app.command()
    def chat():
        local_chat.run_local_chat(local_chat.ChatIdentity.visitor, 0.01)

    result = CliRunner().invoke(app, [])

    assert result.exit_code == (0 if failure is None else 1)
    assert adapter.closed == 1
    if failure is not None:
        assert ("timed out" if failure == "timeout" else "Chat failed") in result.output
    assert "private remote details" not in result.output
