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


async def chat_loop(
    agent: AgentService,
    members: MemberService,
    identity: ChatIdentity,
    timeout: float,
) -> None:
    run_id = uuid4().hex

    def session_id() -> str:
        return f"local:{run_id}:{identity.value}"

    async def lookup(selected: ChatIdentity) -> User | None:
        try:
            return await asyncio.wait_for(resolve_identity(members, selected), timeout)
        except MemberDataError as error:
            raise LocalChatError("Test identity has invalid membership data.") from error

    await lookup(identity)
    await agent.startup()

    typer.echo("Local chat: /identity visitor|member|staff, /clear, /exit")
    typer.echo("WARNING: tools use configured services; writes and notifications are real.")

    try:
        while True:
            try:
                # asyncio's cancellation handler cannot interrupt blocking input().
                previous_handler = signal.signal(signal.SIGINT, signal.default_int_handler)
                try:
                    question = input(f"{identity.value} > ").strip()
                finally:
                    signal.signal(signal.SIGINT, previous_handler)
            except EOFError:
                typer.echo()
                return

            if not question:
                continue

            if question == "/exit":
                return

            if question == "/clear":
                await agent.clear(session_id())
                typer.echo("Conversation cleared; daily usage is unchanged.")
                continue

            if question.startswith("/identity"):
                parts = question.split()
                try:
                    if len(parts) != 2 or parts[0] != "/identity":
                        raise ValueError
                    selected = ChatIdentity(parts[1])
                except ValueError:
                    typer.echo("Use /identity visitor|member|staff.", err=True)
                    continue

                try:
                    await lookup(selected)
                except LocalChatError as error:
                    typer.echo(str(error), err=True)
                    continue

                await agent.clear(session_id())
                identity = selected
                typer.echo(f"Identity: {identity.value}. Conversation cleared.")
                continue

            if question.startswith("/"):
                typer.echo("Unknown command. Use /identity, /clear, or /exit.", err=True)
                continue

            user = await lookup(identity)
            result = await asyncio.wait_for(
                agent.handle(
                    AgentRequest(
                        session_id=session_id(),
                        user_name=user.name if user else "Local Visitor",
                        question=question,
                        user_role=user.member_role() if user else MemberTier.NON_MEMBER.label,
                        timestamp=time.time(),
                        channel_id="local-chat",
                        platform=Platform.DISCORD.value,
                        source_platform="local",
                        account_id=identity.account_id,
                        member=user,
                    )
                ),
                timeout,
            )

            if result.should_reply:
                typer.echo(f"Ian > {result.text}")
            else:
                typer.echo(f"Ian > {result.reaction_emoji or '[no response]'}")
    finally:
        await agent.clear(session_id())


def run_local_chat(identity: ChatIdentity, timeout: float) -> None:
    from ian.bootstrap import build_application

    try:
        application = build_application(local_chat=True)
        try:
            asyncio.run(chat_loop(application.agent, application.members, identity, timeout))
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
