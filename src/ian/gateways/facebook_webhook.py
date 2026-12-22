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
import threading
import time
from typing import Any
from uuid import uuid4

from ian.application.agent import AgentResult
from ian.application.gateway_request import GatewayRequest
from ian.bootstrap import get_application
from ian.domain.members import Platform
from ian.gateways.background import run_in_background
from ian.gateways.facebook_api import (
    get_fb_user_profile,
    send_message,
    send_reaction,
    send_typing_indicator,
)
from ian.utils.logging import elapsed_ms, log_event
from ian.utils.redaction import hash_identifier

PROCESSED_MESSAGES: dict[str, float] = {}
PROCESSED_MESSAGES_LOCK = threading.Lock()
CACHE_EXPIRATION_SECONDS = 600

application = get_application()
agent_service = application.agent
chat_history_service = application.chat_history
member_service = application.members
metrics_service = application.metrics


def cleanup_processed_messages() -> None:
    with PROCESSED_MESSAGES_LOCK:
        current_time = time.time()
        expired_mids = [
            mid
            for mid, timestamp in PROCESSED_MESSAGES.items()
            if current_time - timestamp > CACHE_EXPIRATION_SECONDS
        ]

        for mid in expired_mids:
            del PROCESSED_MESSAGES[mid]


def _claim_message(mid: str) -> bool:
    """Return whether this is the first delivery of a message."""
    with PROCESSED_MESSAGES_LOCK:
        if mid in PROCESSED_MESSAGES:
            return False

        PROCESSED_MESSAGES[mid] = time.time()
        return True


async def process_message_task(
    sender_id, user_message, mid=None, *, observation: GatewayRequest | None = None,
):
    observation = observation or GatewayRequest(metrics_service, "facebook")
    correlation_id = hash_identifier(mid) if mid else uuid4().hex
    started_at = time.monotonic()

    try:
        observation.stage = "identity"
        await send_typing_indicator(sender_id, "typing_on", correlation_id)

        member = await member_service.find_user_by_platform("FB", sender_id)
        user_name = (
            await asyncio.to_thread(get_fb_user_profile, sender_id)
            or (member.name if member else None)
            or "FB訪客"
        )
        log_event(
            "agent_invoked",
            "facebook_webhook",
            platform="Facebook",
            status="started",
            correlation_id=correlation_id,
            sender_id=sender_id,
            message_length=len(user_message),
        )
        observation.stage = "agent"
        try:
            agent_result = await agent_service.handle_message(
                session_id=sender_id,
                user_name=user_name,
                question=user_message,
                timestamp=time.time(),
                channel_id="NaN",
                platform="FB",
                account_id=sender_id,
                member=member,
                correlation_id=correlation_id,
            )
        finally:
            await send_typing_indicator(sender_id, "typing_off", correlation_id)

        observation.stage = "delivery"
        if not agent_result.should_reply:
            log_event(
                "no_response",
                "facebook_webhook",
                platform="Facebook",
                status="success",
                duration_ms=elapsed_ms(started_at),
                correlation_id=correlation_id,
                sender_id=sender_id,
                reason="agent_decision",
            )

        delivered = await _deliver_result(sender_id, mid, agent_result, correlation_id)
        if not delivered:
            observation.finish("error")
            return

        observation.finish(agent_result.outcome, failure_stage=agent_result.failure_stage)

        if agent_result.should_reply:
            await asyncio.to_thread(
                chat_history_service.record,
                platform=Platform.FB,
                sender_id=sender_id,
                user_name=user_name,
                user_message=user_message,
                bot_response=agent_result.text,
            )

    except Exception as e:
        observation.finish("error")
        log_event(
            "request_failed",
            "facebook_webhook",
            level="error",
            platform="Facebook",
            status="error",
            duration_ms=elapsed_ms(started_at),
            correlation_id=correlation_id,
            sender_id=sender_id,
            error=e,
        )

        await asyncio.to_thread(
            send_message,
            sender_id,
            "😰 Ian 目前有點忙碌，請稍後再試。\nIan is currently busy. Please try again later.",
            correlation_id,
        )
    finally:
        observation.finish("error")


async def _deliver_result(
    sender_id: str, mid: str | None, result: AgentResult, correlation_id: str,
) -> bool:
    """Send the reply or reaction; having nothing to send counts as delivered."""
    if result.should_reply:
        return await asyncio.to_thread(
            send_message, sender_id, result.text, correlation_id
        )
    if result.reaction_emoji and mid:
        return await asyncio.to_thread(
            send_reaction, sender_id, mid, result.reaction_emoji, correlation_id
        )
    return True


def handle_facebook_messages(data: dict[str, Any]) -> None:
    cleanup_processed_messages()

    for entry in data.get("entry", []):
        for messaging_event in entry.get("messaging", []):
            _handle_messaging_event(messaging_event)


def _handle_messaging_event(messaging_event: dict[str, Any]) -> None:
    """Process one new text message in the background; ignore other events."""
    message = messaging_event.get("message") or {}
    mid, user_message = message.get("mid"), message.get("text")
    if not mid or not user_message or message.get("is_echo"):
        return

    if not _claim_message(mid):
        GatewayRequest(metrics_service, "facebook").finish("ignored")
        log_event(
            "request_ignored",
            "facebook_webhook",
            platform="Facebook",
            status="duplicate",
            correlation_id=hash_identifier(mid),
            message_id=mid,
        )
        return

    sender_id = messaging_event["sender"]["id"]
    observation = GatewayRequest(metrics_service, "facebook")
    log_event(
        "request_received",
        "facebook_webhook",
        platform="Facebook",
        status="accepted",
        correlation_id=hash_identifier(mid),
        sender_id=sender_id,
        message_id=mid,
        message_length=len(user_message),
    )
    run_in_background(
        process_message_task(
            sender_id, user_message, mid=mid, observation=observation,
        ),
        observation,
    )
