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
from uuid import uuid4

import requests

from ian.application.agent import AgentRequest
from ian.application.metrics import GatewayRequest
from ian.bootstrap import get_application
from ian.config import PAGE_ACCESS_TOKEN
from ian.domain.members import Platform
from ian.utils.logging import elapsed_ms, hash_identifier, log_event

PROCESSED_MESSAGES = {}
PROCESSED_MESSAGES_LOCK = threading.Lock()
CACHE_EXPIRATION_SECONDS = 600

application = get_application()
agent_service = application.agent
chat_history_service = application.chat_history
member_service = application.members
metrics_service = application.metrics


def cleanup_processed_messages():
    with PROCESSED_MESSAGES_LOCK:
        current_time = time.time()
        expired_mids = [
            mid
            for mid, timestamp in PROCESSED_MESSAGES.items()
            if current_time - timestamp > CACHE_EXPIRATION_SECONDS
        ]

        for mid in expired_mids:
            del PROCESSED_MESSAGES[mid]


async def send_typing_indicator(recipient_id, action="typing_on", correlation_id=None):
    url = (
        f"https://graph.facebook.com/v18.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    )
    data = {"recipient": {"id": recipient_id}, "sender_action": action}
    headers = {"Content-Type": "application/json"}
    try:
        response = await asyncio.to_thread(
            requests.post,
            url,
            headers=headers,
            json=data,
            timeout=3,
        )
        if response.status_code != 200:
            log_event(
                "external_send_failure",
                "facebook_webhook",
                level="warning",
                platform="Facebook",
                status="failure",
                correlation_id=correlation_id,
                recipient_id=recipient_id,
                operation="typing_indicator",
                http_status=response.status_code,
            )
    except requests.exceptions.RequestException as e:
        log_event(
            "external_send_failure",
            "facebook_webhook",
            level="error",
            platform="Facebook",
            status="error",
            correlation_id=correlation_id,
            recipient_id=recipient_id,
            operation="typing_indicator",
            error=e,
        )


def get_fb_user_profile(sender_id):
    url = f"https://graph.facebook.com/v18.0/{sender_id}"
    params = {
        "fields": "first_name,last_name,profile_pic",
        "access_token": PAGE_ACCESS_TOKEN,
    }
    try:
        response = requests.get(url, params=params, timeout=5)
        if response.status_code == 200:
            profile = response.json()
            full_name = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()
            return full_name
        else:
            log_event(
                "external_send_failure",
                "facebook_webhook",
                level="warning",
                platform="Facebook",
                status="failure",
                sender_id=sender_id,
                operation="get_user_profile",
                http_status=response.status_code,
            )
            return None
    except requests.exceptions.RequestException as e:
        log_event(
            "external_send_failure",
            "facebook_webhook",
            level="error",
            platform="Facebook",
            status="error",
            sender_id=sender_id,
            operation="get_user_profile",
            error=e,
        )
        return None


def send_message(recipient_id, text, correlation_id=None) -> bool:
    url = (
        f"https://graph.facebook.com/v18.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    )
    payload = {"recipient": {"id": recipient_id}, "message": {"text": text}}
    headers = {"Content-Type": "application/json"}
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=10)
        if response.status_code != 200:
            log_event(
                "external_send_failure",
                "facebook_webhook",
                level="warning",
                platform="Facebook",
                status="failure",
                correlation_id=correlation_id,
                recipient_id=recipient_id,
                operation="send_message",
                http_status=response.status_code,
            )
            return False
        else:
            log_event(
                "reply_sent",
                "facebook_webhook",
                platform="Facebook",
                status="success",
                correlation_id=correlation_id,
                recipient_id=recipient_id,
            )
            return True
    except requests.exceptions.RequestException as e:
        log_event(
            "external_send_failure",
            "facebook_webhook",
            level="error",
            platform="Facebook",
            status="error",
            correlation_id=correlation_id,
            recipient_id=recipient_id,
            operation="send_message",
            error=e,
        )
        return False


def send_reaction(recipient_id, mid, emoji, correlation_id=None) -> bool:
    """Send a reaction emoji to a specific message via FB Graph API."""
    url = (
        f"https://graph.facebook.com/v18.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    )
    payload = {
        "recipient": {"id": recipient_id},
        "sender_action": "react",
        "payload": {
            "message_id": mid,
            "reaction": emoji,
        },
    }
    headers = {"Content-Type": "application/json"}
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=10)
        if response.status_code != 200:
            log_event(
                "external_send_failure",
                "facebook_webhook",
                level="warning",
                platform="Facebook",
                status="failure",
                correlation_id=correlation_id,
                recipient_id=recipient_id,
                message_id=mid,
                operation="send_reaction",
                http_status=response.status_code,
            )
            return False
        else:
            log_event(
                "reply_sent",
                "facebook_webhook",
                platform="Facebook",
                status="success",
                correlation_id=correlation_id,
                recipient_id=recipient_id,
                message_id=mid,
                reply_type="reaction",
            )
            return True
    except requests.exceptions.RequestException as e:
        log_event(
            "external_send_failure",
            "facebook_webhook",
            level="error",
            platform="Facebook",
            status="error",
            correlation_id=correlation_id,
            recipient_id=recipient_id,
            message_id=mid,
            operation="send_reaction",
            error=e,
        )
        return False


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
        roles = member.member_role() if member else "非社員"
        account_id = sender_id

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
        agent_result = await agent_service.handle(
            AgentRequest(
                session_id=sender_id,
                user_name=user_name,
                question=user_message,
                user_role=roles,
                timestamp=time.time(),
                channel_id="NaN",
                platform="FB",
                account_id=account_id,
                member=member,
                correlation_id=correlation_id,
            )
        )

        await send_typing_indicator(sender_id, "typing_off", correlation_id)

        if agent_result.should_reply and not agent_result.text.strip():
            raise ValueError("Agent returned an empty reply")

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

            if agent_result.reaction_emoji and mid:
                delivered = await asyncio.to_thread(
                    send_reaction,
                    sender_id,
                    mid,
                    agent_result.reaction_emoji,
                    correlation_id,
                )
                if not delivered:
                    observation.finish("error")
                    return

            observation.finish(agent_result.outcome)
            return

        delivered = await asyncio.to_thread(
            send_message,
            sender_id,
            agent_result.text,
            correlation_id,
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


def handle_facebook_messages(data):
    cleanup_processed_messages()

    for entry in data.get("entry", []):
        for messaging_event in entry.get("messaging", []):
            message_obj = messaging_event.get("message")

            if (
                message_obj
                and message_obj.get("text")
                and not message_obj.get("is_echo")
            ):
                mid = message_obj.get("mid")
                if not mid:
                    continue

                with PROCESSED_MESSAGES_LOCK:
                    if mid in PROCESSED_MESSAGES:
                        GatewayRequest(metrics_service, "facebook").finish("ignored")
                        log_event(
                            "request_ignored",
                            "facebook_webhook",
                            platform="Facebook",
                            status="duplicate",
                            correlation_id=hash_identifier(mid),
                            message_id=mid,
                        )
                        continue

                    PROCESSED_MESSAGES[mid] = time.time()

                sender_id = messaging_event["sender"]["id"]
                user_message = message_obj["text"]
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

                coro = process_message_task(
                    sender_id, user_message, mid=mid, observation=observation,
                )
                try:
                    thread = threading.Thread(target=asyncio.run, args=(coro,))
                    thread.start()
                except BaseException:
                    coro.close()
                    observation.finish("error")
                    raise
