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

from dataclasses import dataclass, field
import time
from typing import Protocol
from uuid import uuid4

from ian.application.metrics import ApplicationMetrics, NO_OP_METRICS
from ian.domain.members import MemberTier, Platform, User
from ian.domain.injection import INJECTION_REJECTION_MSG
from ian.domain.urls import parse_no_response


@dataclass(frozen=True)
class AgentRequest:
    session_id: str
    user_name: str
    question: str
    user_role: str | list[str]
    timestamp: float
    channel_id: str
    platform: str
    account_id: str
    member: User | None = None
    correlation_id: str = field(default_factory=lambda: uuid4().hex)
    source_platform: str | None = None


class AgentExecutionError(Exception):
    """Generation failed; the message is safe to show to the user."""


@dataclass(frozen=True)
class AgentResult:
    text: str
    should_reply: bool
    reaction_emoji: str | None = None
    reason: str | None = None

    @property
    def outcome(self) -> str:
        if self.reason == "error":
            return "error"
        if self.reason == "usage_limit":
            return "rate_limited"
        if self.reason == "rejected":
            return "rejected"
        return "success" if self.should_reply else "no_response"

    @property
    def failure_stage(self) -> str | None:
        """Attribute a delivered error reply to generation, not delivery."""
        return "agent" if self.reason == "error" else None


class AgentPort(Protocol):
    async def generate(self, request: AgentRequest) -> str: ...

    async def clear(self, session_id: str) -> None: ...

    async def startup(self) -> None: ...

    def close(self) -> None: ...


class AgentService:
    def __init__(
        self,
        adapter: AgentPort,
        metrics: ApplicationMetrics = NO_OP_METRICS,
    ):
        self.adapter = adapter
        self.metrics = metrics

    async def handle_message(
        self,
        *,
        session_id: str,
        user_name: str,
        question: str,
        timestamp: float,
        channel_id: str,
        platform: str,
        account_id: str,
        member: User | None,
        correlation_id: str,
    ) -> AgentResult:
        """Build a platform request and reject empty replies before delivery."""
        role = member.member_role() if member else MemberTier.NON_MEMBER.label
        # Preserve the role representation already used in each platform's prompt.
        user_role = [role] if Platform.parse(platform) is Platform.DISCORD else role
        result = await self.handle(
            AgentRequest(
                session_id=session_id,
                user_name=user_name,
                question=question,
                user_role=user_role,
                timestamp=timestamp,
                channel_id=channel_id,
                platform=platform,
                account_id=account_id,
                member=member,
                correlation_id=correlation_id,
            )
        )
        if result.should_reply and not result.text.strip():
            raise ValueError("Agent returned an empty reply")
        return result

    async def handle(self, request: AgentRequest) -> AgentResult:
        started_at = time.monotonic()
        outcome = "error"

        try:
            result = await self._generate(request)
            outcome = result.outcome
            return result
        finally:
            self.metrics.record_agent_call(
                outcome,
                time.monotonic() - started_at,
            )

    async def _generate(self, request: AgentRequest) -> AgentResult:
        try:
            response = await self.adapter.generate(request)
        except AgentExecutionError as error:
            return AgentResult(text=str(error), should_reply=True, reason="error")

        reason = None
        if response == INJECTION_REJECTION_MSG:
            reason = "rejected"
        elif "已達今日使用上限" in response:
            reason = "usage_limit"

        is_no_response, reaction_emoji = parse_no_response(response)
        return AgentResult(
            text=response,
            should_reply=not is_no_response,
            reaction_emoji=reaction_emoji,
            reason=reason,
        )

    async def clear(self, session_id: str) -> None:
        await self.adapter.clear(session_id)

    async def startup(self) -> None:
        await self.adapter.startup()

    def close(self) -> None:
        self.adapter.close()
