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
from enum import Enum
import signal
import time
from uuid import uuid4

import typer

from ian.application.agent import AgentRequest, AgentService
from ian.application.members import MemberService
from ian.domain.members import MemberDataError, MemberTier, Platform, User
from ian.utils.logging import log_event


class ChatIdentity(str, Enum):
    visitor = "visitor"
    member = "member"
    staff = "staff"

    @property
    def account_id(self) -> str:
        return f"ian-test-{self.value}"


class LocalChatError(RuntimeError):
    pass


async def resolve_identity(members: MemberService, identity: ChatIdentity) -> User | None:
    user = await members.find_user_by_platform(Platform.DISCORD, identity.account_id)
    if identity is ChatIdentity.visitor:
        if user is not None:
            raise LocalChatError("Visitor test account must not be bound to a User.")
    elif user is None:
        raise LocalChatError(f"Test identity '{identity.value}' was not found.")
    elif identity is ChatIdentity.member:
        if user.effective_tier() == MemberTier.NON_MEMBER or user.is_staff():
            raise LocalChatError("Member test account needs an active membership and no staff role.")
    elif not user.is_staff():
        raise LocalChatError("Staff test account needs check-in-staff or admin role.")

    return user


def _read_question(identity: ChatIdentity) -> str | None:
    """Return the trimmed input, or None at end of input."""
    # asyncio's cancellation handler cannot interrupt blocking input().
    previous_handler = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        return input(f"{identity.value} > ").strip()
    except EOFError:
        typer.echo()
        return None
    finally:
        signal.signal(signal.SIGINT, previous_handler)


def _parse_identity_command(command: str) -> ChatIdentity | None:
    match command.split():
        case ["/identity", name] if name in {identity.value for identity in ChatIdentity}:
            return ChatIdentity(name)
        case _:
            return None


class LocalChat:
    """One terminal conversation using a switchable test identity."""

    def __init__(
        self,
        agent: AgentService,
        members: MemberService,
        identity: ChatIdentity,
        timeout: float,
    ):
        self.agent = agent
        self.members = members
        self.identity = identity
        self.timeout = timeout
        self._run_id = uuid4().hex

    @property
    def _session_id(self) -> str:
        return f"local:{self._run_id}:{self.identity.value}"

    async def run(self) -> None:
        await self._lookup(self.identity)
        await self.agent.startup()

        typer.echo("Local chat: /identity visitor|member|staff, /clear, /exit")
        typer.echo("WARNING: tools use configured services; writes and notifications are real.")

        try:
            while (question := _read_question(self.identity)) not in (None, "/exit"):
                await self._handle_input(question)
        finally:
            await self.agent.clear(self._session_id)

    async def _handle_input(self, question: str) -> None:
        if not question:
            return
        if question == "/clear":
            await self.agent.clear(self._session_id)
            typer.echo("Conversation cleared; daily usage is unchanged.")
        elif question.startswith("/identity"):
            await self._switch_identity(question)
        elif question.startswith("/"):
            typer.echo("Unknown command. Use /identity, /clear, or /exit.", err=True)
        else:
            await self._ask(question)

    async def _lookup(self, identity: ChatIdentity) -> User | None:
        try:
            return await asyncio.wait_for(
                resolve_identity(self.members, identity), self.timeout
            )
        except MemberDataError as error:
            raise LocalChatError("Test identity has invalid membership data.") from error

    async def _switch_identity(self, command: str) -> None:
        selected = _parse_identity_command(command)
        if selected is None:
            typer.echo("Use /identity visitor|member|staff.", err=True)
            return

        try:
            await self._lookup(selected)
        except LocalChatError as error:
            typer.echo(str(error), err=True)
            return

        await self.agent.clear(self._session_id)
        self.identity = selected
        typer.echo(f"Identity: {selected.value}. Conversation cleared.")

    async def _ask(self, question: str) -> None:
        user = await self._lookup(self.identity)
        request = AgentRequest(
            session_id=self._session_id,
            user_name=user.name if user else "Local Visitor",
            question=question,
            user_role=user.member_role() if user else MemberTier.NON_MEMBER.label,
            timestamp=time.time(),
            channel_id="local-chat",
            platform=Platform.DISCORD.value,
            source_platform="local",
            account_id=self.identity.account_id,
            member=user,
        )
        result = await asyncio.wait_for(self.agent.handle(request), self.timeout)

        if result.should_reply:
            typer.echo(f"Ian > {result.text}")
        else:
            typer.echo(f"Ian > {result.reaction_emoji or '[no response]'}")


def run_local_chat(identity: ChatIdentity, timeout: float) -> None:
    from ian.bootstrap import build_application

    try:
        application = build_application(local_chat=True)
        try:
            asyncio.run(
                LocalChat(application.agent, application.members, identity, timeout).run()
            )
        finally:
            application.agent.close()
    except KeyboardInterrupt:
        typer.echo("\nChat ended.")
    except Exception as error:
        log_event(
            "chat_failed",
            "local_chat",
            level="error",
            status="error",
            error=error,
        )

        if isinstance(error, LocalChatError):
            message = str(error)
        elif isinstance(error, TimeoutError):
            message = "Chat timed out. Check MCP/LLM availability or increase --timeout."
        else:
            message = f"Chat failed ({type(error).__name__}). Check MCP configuration and credentials."
        typer.echo(message, err=True)
        raise typer.Exit(1) from error
