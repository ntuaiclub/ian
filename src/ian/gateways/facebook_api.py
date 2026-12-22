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

"""Facebook Graph API calls used by the Messenger webhook."""

import asyncio
from typing import Any

import requests

from ian.config import PAGE_ACCESS_TOKEN
from ian.utils.logging import log_event


GRAPH_API_URL = "https://graph.facebook.com/v18.0"


def _post_message(payload: dict[str, Any], timeout: int) -> requests.Response:
    return requests.post(
        f"{GRAPH_API_URL}/me/messages?access_token={PAGE_ACCESS_TOKEN}",
        headers={"Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )


def _log_http_failure(response: requests.Response, **fields: Any) -> None:
    log_event(
        "external_send_failure",
        "facebook_webhook",
        level="warning",
        platform="Facebook",
        status="failure",
        http_status=response.status_code,
        **fields,
    )


def _log_request_error(error: requests.RequestException, **fields: Any) -> None:
    log_event(
        "external_send_failure",
        "facebook_webhook",
        level="error",
        platform="Facebook",
        status="error",
        error=error,
        **fields,
    )


async def send_typing_indicator(
    recipient_id: str, action: str = "typing_on", correlation_id: str | None = None,
) -> None:
    payload = {"recipient": {"id": recipient_id}, "sender_action": action}
    fields = {
        "correlation_id": correlation_id,
        "recipient_id": recipient_id,
        "operation": "typing_indicator",
    }
    try:
        response = await asyncio.to_thread(_post_message, payload, timeout=3)
    except requests.RequestException as error:
        _log_request_error(error, **fields)
        return

    if response.status_code != 200:
        _log_http_failure(response, **fields)


def get_fb_user_profile(sender_id: str) -> str | None:
    """Return the sender's full name, or None when the lookup fails."""
    fields = {"sender_id": sender_id, "operation": "get_user_profile"}
    try:
        response = requests.get(
            f"{GRAPH_API_URL}/{sender_id}",
            params={
                "fields": "first_name,last_name,profile_pic",
                "access_token": PAGE_ACCESS_TOKEN,
            },
            timeout=5,
        )
        if response.status_code != 200:
            _log_http_failure(response, **fields)
            return None

        profile = response.json()
    except requests.RequestException as error:
        _log_request_error(error, **fields)
        return None

    return f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()


def _deliver(
    payload: dict[str, Any],
    *,
    failure_fields: dict[str, Any],
    success_fields: dict[str, Any],
) -> bool:
    # Callers keep operation-specific log fields separate from the private payload.
    try:
        response = _post_message(payload, timeout=10)
    except requests.RequestException as error:
        _log_request_error(error, **failure_fields)
        return False

    if response.status_code != 200:
        _log_http_failure(response, **failure_fields)
        return False

    log_event(
        "reply_sent",
        "facebook_webhook",
        platform="Facebook",
        status="success",
        **success_fields,
    )
    return True


def send_message(
    recipient_id: str, text: str, correlation_id: str | None = None,
) -> bool:
    payload = {"recipient": {"id": recipient_id}, "message": {"text": text}}
    fields = {"correlation_id": correlation_id, "recipient_id": recipient_id}
    return _deliver(
        payload,
        failure_fields={**fields, "operation": "send_message"},
        success_fields=fields,
    )


def send_reaction(
    recipient_id: str, mid: str, emoji: str, correlation_id: str | None = None,
) -> bool:
    """Send a reaction emoji to a specific message via FB Graph API."""
    payload = {
        "recipient": {"id": recipient_id},
        "sender_action": "react",
        "payload": {
            "message_id": mid,
            "reaction": emoji,
        },
    }
    fields = {
        "correlation_id": correlation_id,
        "recipient_id": recipient_id,
        "message_id": mid,
    }
    return _deliver(
        payload,
        failure_fields={**fields, "operation": "send_reaction"},
        success_fields={**fields, "reply_type": "reaction"},
    )
