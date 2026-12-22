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
import time
from typing import Any

from linebot.v3.webhook import WebhookHandler
from linebot.v3.webhooks.models import MessageEvent, TextMessageContent

from ian.application.gateway_request import GatewayRequest
from ian.bootstrap import get_application
from ian.config import LINE_ALLOWED_GROUPS, LINE_CHANNEL_SECRET
from ian.domain.members import Platform
from ian.domain.messages import split_message_chunks
from ian.gateways.background import run_in_background
from ian.gateways.line_api import (
    get_line_user_profile,
    reply,
    reply_or_push,
    send_loading_indicator,
    text_message,
)
from ian.utils.logging import elapsed_ms, log_event
from ian.utils.redaction import hash_identifier

line_handler = WebhookHandler(LINE_CHANNEL_SECRET)

application = get_application()
agent_service = application.agent
chat_history_service = application.chat_history
member_service = application.members
metrics_service = application.metrics


@line_handler.add(MessageEvent, message=TextMessageContent)
def handle_line_message(event: Any) -> None:
    user_id = event.source.user_id
    chat_id, source_type = _resolve_chat(event.source)

    if source_type != "1on1" and chat_id not in LINE_ALLOWED_GROUPS:
        GatewayRequest(metrics_service, "line").finish("ignored")
        log_event(
            "request_ignored",
            "line_webhook",
            platform="LINE",
            status="unauthorized",
            correlation_id=hash_identifier(event.reply_token),
            user_id=user_id,
            channel_id=chat_id,
        )
        return

    question = event.message.text.strip()
    if not question:
        _reply_to_blank_message(event.reply_token)
        return

    observation = GatewayRequest(metrics_service, "line")
    log_event(
        "request_received",
        "line_webhook",
        platform="LINE",
        status="accepted",
        correlation_id=hash_identifier(event.reply_token),
        user_id=user_id,
        channel_id=chat_id,
        source_type=source_type,
        message_length=len(question),
    )

    run_in_background(
        process_line_message_task(
            event.reply_token, user_id, question, chat_id,
            observation=observation,
        ),
        observation,
    )


def _resolve_chat(source: Any) -> tuple[str, str]:
    """Return the chat ID to reply in and its source type."""
    if hasattr(source, "group_id"):
        return source.group_id, "group"
    if hasattr(source, "room_id"):
        return source.room_id, "room"
    return source.user_id, "1on1"


def _reply_to_blank_message(reply_token: str) -> None:
    observation = GatewayRequest(metrics_service, "line")
    observation.stage = "delivery"
    try:
        reply(reply_token, [text_message("請輸入您的問題！")])
        observation.finish("rejected")
    finally:
        observation.finish("error")


async def process_line_message_task(
    reply_token, user_id, user_message, chat_id,
    *, observation: GatewayRequest | None = None,
):
    """Resolve the sender, invoke the agent, deliver the reply, and record history."""
    observation = observation or GatewayRequest(metrics_service, "line")
    correlation_id = hash_identifier(reply_token)
    started_at = time.monotonic()

    try:
        observation.stage = "identity"
        await send_loading_indicator(chat_id, correlation_id)

        member = await member_service.find_user_by_platform("LINE", user_id)
        user_name = (
            await asyncio.to_thread(get_line_user_profile, user_id)
            or (member.name if member else None)
            or f"LINE_{user_id[:8]}"
        )
        log_event(
            "agent_invoked",
            "line_webhook",
            platform="LINE",
            status="started",
            correlation_id=correlation_id,
            user_id=user_id,
            channel_id=chat_id,
            message_length=len(user_message),
        )
        observation.stage = "agent"
        agent_result = await agent_service.handle_message(
            session_id=user_id,
            user_name=user_name,
            question=user_message,
            timestamp=time.time(),
            channel_id=str(chat_id),
            platform="LINE",
            account_id=user_id,
            member=member,
            correlation_id=correlation_id,
        )

        if not agent_result.should_reply or agent_result.reason == "usage_limit":
            observation.finish(agent_result.outcome)
            log_event(
                "no_response",
                "line_webhook",
                platform="LINE",
                status="success" if not agent_result.should_reply else "rate_limited",
                duration_ms=elapsed_ms(started_at),
                correlation_id=correlation_id,
                user_id=user_id,
                reason="agent_decision" if not agent_result.should_reply else "usage_limit",
            )
            return

        line_messages = [
            text_message(chunk)
            for chunk in split_message_chunks(agent_result.text)
            if chunk.strip()
        ]

        observation.stage = "delivery"
        delivered = await reply_or_push(
            reply_token,
            chat_id,
            line_messages,
            user_id=user_id,
            correlation_id=correlation_id,
            started_at=started_at,
            observation=observation,
        )
        if not delivered:
            observation.finish("error")
            return

        observation.finish(
            agent_result.outcome,
            failure_stage="agent" if agent_result.reason == "error" else None,
        )

        await asyncio.to_thread(
            chat_history_service.record,
            platform=Platform.LINE,
            sender_id=user_id,
            user_name=user_name,
            user_message=user_message,
            bot_response=agent_result.text,
        )

    except Exception as e:
        observation.finish("error")
        log_event(
            "request_failed",
            "line_webhook",
            level="error",
            platform="LINE",
            status="error",
            duration_ms=elapsed_ms(started_at),
            correlation_id=correlation_id,
            user_id=user_id,
            channel_id=chat_id,
            error=e,
        )
    finally:
        observation.finish("error")
