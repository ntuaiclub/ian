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

"""Queued agent requests and their correlated log events."""

from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any

from ian.domain.members import User
from ian.infrastructure.agent.logging import RequestSummary
from ian.utils.logging import log_event


@dataclass(frozen=True)
class QueuedRequest:
    session_id: str
    user_name: str
    question: str
    user_role: str | list[str]
    timestamp: float  # Unix seconds
    channel_id: str
    platform: str  # caller's account platform
    account_id: str
    member: User | None
    summary: RequestSummary | None
    correlation_id: str
    source_platform: str  # normalized source for logging and metrics
    future: Future = field(default_factory=Future)  # response or execution error

    def log(self, event: str, **fields: Any) -> None:
        """Emit a runtime event tagged with this request's identifiers."""
        log_event(
            event,
            "agent_runtime",
            platform=self.platform,
            correlation_id=self.correlation_id,
            session_id=self.session_id,
            **fields,
        )

    def record_retry(self) -> None:
        if self.summary is not None:
            self.summary.retries += 1
