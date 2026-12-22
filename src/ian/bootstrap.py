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

from dataclasses import dataclass

from ian.application.agent import AgentPort, AgentService
from ian.application.chat_history import ChatHistoryService, ChatHistoryWriter
from ian.application.events import EventService
from ian.application.health import HealthService
from ian.application.member_notifications import MemberNotificationService
from ian.application.members import MemberService
from ian.application.metrics import ApplicationMetrics
from ian.application.notifications import NotificationSender, OperationalNotifier
from ian.application.rag import RagSearchPort, RagService
from ian.application.reminders import DailyReminderService
from ian.infrastructure.rag.adapter import HybridRagAdapter
from ian.infrastructure.payload_mcp.client import (
    McpToolCaller,
    StreamableHttpMcpToolCaller,
)
from ian.infrastructure.payload_mcp.event_repository import (
    PayloadMcpEventRepository,
)
from ian.infrastructure.payload_mcp.member_repository import (
    PayloadMcpMemberRepository,
)
from ian.infrastructure.notifications.adapters import (
    DiscordOperationalNotifier,
    PlatformNotificationSender,
)
from ian.infrastructure.notifications.discord import DiscordHttpClient
from ian.infrastructure.agent.langgraph import LangGraphAgentAdapter
from ian.infrastructure.chat_history import JsonlChatHistoryWriter
from ian.infrastructure.health import (
    PayloadMcpReadinessProbe,
    PlatformReadinessProbe,
    RagReadinessProbe,
)
from ian.infrastructure.metrics import build_application_metrics
from ian.infrastructure.platform_configuration import build_platform_configuration


@dataclass(frozen=True)
class ApplicationServices:
    agent: AgentService
    chat_history: ChatHistoryService
    events: EventService
    health: HealthService
    members: MemberService
    metrics: ApplicationMetrics
    reminders: DailyReminderService
    member_notifications: MemberNotificationService
    operational_notifications: OperationalNotifier
    rag: RagService


_default_application: ApplicationServices | None = None


def build_application(
    caller: McpToolCaller | None = None,
    notification_sender: NotificationSender | None = None,
    operational_notifier: OperationalNotifier | None = None,
    agent_adapter: AgentPort | None = None,
    rag_adapter: RagSearchPort | None = None,
    chat_history_writer: ChatHistoryWriter | None = None,
    metrics: ApplicationMetrics | None = None,
    *,
    local_chat: bool = False,
) -> ApplicationServices:
    """Compose services without network I/O; explicit adapters override defaults.

    local_chat disables Agent Discord logging, not tool writes or notifications.
    """
    from ian import config

    if metrics is None:
        metrics = build_application_metrics()
    if caller is None:
        caller = StreamableHttpMcpToolCaller(
            config.NTUAI_MCP_URL,
            config.NTUAI_MCP_API_KEY,
            config.NTUAI_MCP_TIMEOUT_SECONDS,
        )

    if rag_adapter is None:
        rag_adapter = HybridRagAdapter()
    if chat_history_writer is None:
        chat_history_writer = JsonlChatHistoryWriter(config.CHAT_HISTORY_FILE)
    if agent_adapter is None and local_chat:
        agent_adapter = LangGraphAgentAdapter(None, 0)

    if (
        notification_sender is None
        or operational_notifier is None
        or agent_adapter is None
    ):
        discord = DiscordHttpClient(config.DISCORD_BOT_TOKEN)
        if notification_sender is None:
            notification_sender = PlatformNotificationSender(
                discord,
                page_access_token=config.PAGE_ACCESS_TOKEN,
                line_channel_access_token=config.LINE_CHANNEL_ACCESS_TOKEN,
            )
        if operational_notifier is None:
            operational_notifier = DiscordOperationalNotifier(
                discord,
                bot_token=config.DISCORD_BOT_TOKEN,
                log_channel_id=config.DISCORD_LOG_CHANNEL_ID,
            )
        if agent_adapter is None:
            agent_adapter = LangGraphAgentAdapter(discord, config.DISCORD_LOG_CHANNEL_ID_INT)

    members = MemberService(PayloadMcpMemberRepository(caller), metrics)
    events = EventService(PayloadMcpEventRepository(caller))
    rag = RagService(rag_adapter, metrics)

    return ApplicationServices(
        agent=AgentService(agent_adapter, metrics),
        chat_history=ChatHistoryService(chat_history_writer),
        events=events,
        health=HealthService(
            (
                PayloadMcpReadinessProbe(caller, metrics=metrics),
                RagReadinessProbe(rag, metrics),
                PlatformReadinessProbe(build_platform_configuration(), metrics),
            )
        ),
        members=members,
        metrics=metrics,
        reminders=DailyReminderService(events, members, notification_sender, metrics),
        member_notifications=MemberNotificationService(events, members, notification_sender),
        operational_notifications=operational_notifier,
        rag=rag,
    )


def get_application() -> ApplicationServices:
    """Return the process-wide default application graph, built on first use."""
    global _default_application
    if _default_application is None:
        _default_application = build_application()
    return _default_application
