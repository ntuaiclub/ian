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

"""LINE Messaging API calls used by the LINE webhook."""

import asyncio
from collections.abc import Callable

from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    MessagingApi,
    PushMessageRequest,
    ReplyMessageRequest,
    TextMessage,
)
import requests

from ian.application.gateway_request import GatewayRequest
from ian.config import LINE_CHANNEL_ACCESS_TOKEN
from ian.utils.logging import elapsed_ms, log_event


# Keep the legacy SDK's five-second connect/read timeouts and no retries.
_LINE_API_TIMEOUT = (5, 5)
_line_api_config = Configuration(access_token=LINE_CHANNEL_ACCESS_TOKEN)
# The SDK forwards this to urllib3, where False disables retries.
_line_api_config.retries = False  # pyright: ignore[reportAttributeAccessIssue]
line_bot_api = MessagingApi(ApiClient(_line_api_config))


def text_message(text: str) -> TextMessage:
    return TextMessage(text=text, quickReply=None, quoteToken=None)


def get_line_user_profile(user_id: str) -> str | None:
    """Return the user's display name, or None when the lookup fails."""
    try:
        profile = line_bot_api.get_profile(user_id, _request_timeout=_LINE_API_TIMEOUT)
        return profile.display_name
    except Exception as error:
        log_event(
            "external_send_failure",
            "line_webhook",
            level="error",
            platform="LINE",
            status="error",
            user_id=user_id,
            operation="get_user_profile",
            error=error,
        )
        return None


async def send_loading_indicator(chat_id: str, correlation_id: str) -> None:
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


def reply(reply_token: str, messages: list[TextMessage]) -> None:
    line_bot_api.reply_message(
        ReplyMessageRequest(
            replyToken=reply_token, messages=messages, notificationDisabled=False,
        ),
        _request_timeout=_LINE_API_TIMEOUT,
    )


def push(chat_id: str, messages: list[TextMessage]) -> None:
    line_bot_api.push_message(
        PushMessageRequest(
            to=chat_id,
            messages=messages,
            notificationDisabled=False,
            customAggregationUnits=None,
        ),
        _request_timeout=_LINE_API_TIMEOUT,
    )


async def reply_or_push(
    reply_token: str,
    chat_id: str,
    messages: list[TextMessage],
    *,
    user_id: str,
    correlation_id: str,
    started_at: float,
    observation: GatewayRequest,
) -> bool:
    """Reply with the one-time token, falling back to a push message."""

    async def attempt(
        operation: str, send: Callable[[str, list[TextMessage]], None], target: str,
    ) -> bool:
        try:
            await asyncio.to_thread(send, target, messages)
            return True
        except Exception as error:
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
                operation=operation,
                error=error,
            )
            return False

    replied = await attempt("reply_message", reply, reply_token)
    if not replied and not await attempt("push_message_fallback", push, chat_id):
        return False

    log_event(
        "reply_sent",
        "line_webhook",
        platform="LINE",
        status="success" if replied else "fallback_success",
        duration_ms=elapsed_ms(started_at),
        correlation_id=correlation_id,
        user_id=user_id,
        channel_id=chat_id,
        message_count=len(messages),
    )
    if not replied:
        observation.degraded("delivery")
    return True
