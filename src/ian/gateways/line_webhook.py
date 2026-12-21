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

import requests
from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    MessagingApi,
    PushMessageRequest,
    ReplyMessageRequest,
    TextMessage,
)
from linebot.v3.webhook import WebhookHandler
from linebot.v3.webhooks.models import MessageEvent, TextMessageContent

from ian.application.metrics import GatewayRequest
from ian.bootstrap import get_application
from ian.config import (
    LINE_ALLOWED_GROUPS,
    LINE_CHANNEL_ACCESS_TOKEN,
    LINE_CHANNEL_SECRET,
)
from ian.domain.members import Platform
from ian.domain.messages import split_message_chunks
from ian.utils.logging import elapsed_ms, hash_identifier, log_event

# Keep the legacy SDK's five-second connect/read timeouts and no retries.
_LINE_API_TIMEOUT = (5, 5)
_line_api_config = Configuration(access_token=LINE_CHANNEL_ACCESS_TOKEN)
# The SDK forwards this to urllib3, where False disables retries.
_line_api_config.retries = False  # pyright: ignore[reportAttributeAccessIssue]
line_bot_api = MessagingApi(ApiClient(_line_api_config))
line_handler = WebhookHandler(LINE_CHANNEL_SECRET)

application = get_application()
agent_service = application.agent
chat_history_service = application.chat_history
member_service = application.members
metrics_service = application.metrics


def get_line_user_profile(user_id):
    try:
        profile = line_bot_api.get_profile(user_id, _request_timeout=_LINE_API_TIMEOUT)
        return profile.display_name
    except Exception as e:
        log_event(
            "external_send_failure",
            "line_webhook",
            level="error",
            platform="LINE",
            status="error",
            user_id=user_id,
            operation="get_user_profile",
            error=e,
        )
        return None


async def _send_loading_indicator(chat_id: str, correlation_id: str) -> None:
    try:
        await asyncio.to_thread(
            requests.post,
            "https://api.line.me/v2/bot/chat/loading/start",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
            },
            json={"chatId": chat_id, "loadingSeconds": 20},
            timeout=3,
        )
    except Exception as error:
        log_event(
            "external_send_failure",
            "line_webhook",
            level="error",
            platform="LINE",
            status="error",
            correlation_id=correlation_id,
            channel_id=chat_id,
            operation="loading_indicator",
            error=error,
        )


async def _reply_or_push_message(
    reply_token: str,
    chat_id: str,
    messages: list[TextMessage],
    *,
    user_id: str,
    started_at: float,
    observation: GatewayRequest,
) -> bool:
    correlation_id = hash_identifier(reply_token)
    delivery_status = "success"

    try:
        await asyncio.to_thread(
            line_bot_api.reply_message,
            ReplyMessageRequest(
                replyToken=reply_token, messages=messages, notificationDisabled=False,
            ),
            _request_timeout=_LINE_API_TIMEOUT,
        )
    except Exception as reply_error:
        log_event(
            "external_send_failure",
            "line_webhook",
            level="error",
            platform="LINE",
            status="error",
            duration_ms=elapsed_ms(started_at),
            correlation_id=correlation_id,
            user_id=user_id,
            channel_id=chat_id,
            operation="reply_message",
            error=reply_error,
        )

        try:
            await asyncio.to_thread(
                line_bot_api.push_message,
                PushMessageRequest(
                    to=chat_id,
                    messages=messages,
                    notificationDisabled=False,
                    customAggregationUnits=None,
                ),
                _request_timeout=_LINE_API_TIMEOUT,
            )
        except Exception as push_error:
            log_event(
                "external_send_failure",
                "line_webhook",
                level="error",
                platform="LINE",
                status="error",
                duration_ms=elapsed_ms(started_at),
                correlation_id=correlation_id,
                user_id=user_id,
                channel_id=chat_id,
                operation="push_message_fallback",
                error=push_error,
            )
            return False
        delivery_status = "fallback_success"

    log_event(
        "reply_sent",
        "line_webhook",
        platform="LINE",
        status=delivery_status,
        duration_ms=elapsed_ms(started_at),
        correlation_id=correlation_id,
        user_id=user_id,
        channel_id=chat_id,
        message_count=len(messages),
    )
    if delivery_status == "fallback_success":
        observation.degraded("delivery")
    return True


@line_handler.add(MessageEvent, message=TextMessageContent)
def handle_line_message(event):
    # Get user's info
    user_text = event.message.text
    user_id = event.source.user_id

    if hasattr(event.source, "group_id"):
        chat_id = event.source.group_id
        source_type = "group"
    elif hasattr(event.source, "room_id"):
        chat_id = event.source.room_id
        source_type = "room"
    else:
        chat_id = user_id
        source_type = "1on1"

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

    actual_question = user_text.strip()

    if not actual_question:
        observation = GatewayRequest(metrics_service, "line")
        observation.stage = "delivery"
        try:
            line_bot_api.reply_message(
                ReplyMessageRequest(
                    replyToken=event.reply_token,
                    messages=[
                        TextMessage(
                            text="請輸入您的問題！", quickReply=None, quoteToken=None,
                        )
                    ],
                    notificationDisabled=False,
                ),
                _request_timeout=_LINE_API_TIMEOUT,
            )
            observation.finish("rejected")
        finally:
            observation.finish("error")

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
        message_length=len(actual_question),
    )

    coro = process_line_message_task(
        event.reply_token, user_id, actual_question, chat_id, source_type,
        observation=observation,
    )
    try:
        thread = threading.Thread(target=asyncio.run, args=(coro,))
        thread.start()
    except BaseException:
        coro.close()
        observation.finish("error")
        raise


async def process_line_message_task(
    reply_token, user_id, user_message, chat_id, source_type="group",
    *, observation: GatewayRequest | None = None,
):
    """Resolve the sender, invoke the agent, deliver the reply, and record history."""
    observation = observation or GatewayRequest(metrics_service, "line")
    correlation_id = hash_identifier(reply_token)
    started_at = time.monotonic()

    try:
        observation.stage = "identity"
        await _send_loading_indicator(chat_id, correlation_id)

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
            TextMessage(text=chunk, quickReply=None, quoteToken=None)
            for chunk in split_message_chunks(agent_result.text)
            if chunk.strip()
        ]

        observation.stage = "delivery"
        delivered = await _reply_or_push_message(
            reply_token,
            chat_id,
            line_messages,
            user_id=user_id,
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
