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

"""Pseudonymization and redaction policy for sensitive log fields."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any


REDACTED = "[REDACTED]"
Identifier = str | int | None

_IDENTIFIER_FIELDS = frozenset(
    {
        "account_id",
        "channel_id",
        "interaction_id",
        "message_id",
        "recipient_id",
        "reply_token",
        "sender_id",
        "session_id",
        "user_id",
    }
)
_CONTENT_FIELDS = frozenset(
    {
        "bot_response",
        "content",
        "input",
        "message",
        "message_content",
        "prompt",
        "query",
        "raw_content",
        "request_body",
        "response",
        "text",
        "user_message",
    }
)


def hash_identifier(identifier: Identifier) -> str:
    """Return a stable pseudonym for an identifier used in log correlation."""
    if identifier is None:
        return ""

    text = str(identifier).strip()
    if not text:
        return ""

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


def hash_email(email: str | None) -> str:
    """Return a stable, case-insensitive pseudonym for an email address."""
    if email is None:
        return ""
    return hash_identifier(str(email).strip().lower())


def redact_token(token: str | None) -> str:
    """Remove a token or secret while preserving whether a value was present."""
    if token is None:
        return ""
    return REDACTED if str(token).strip() else ""


def redact_user_content(content: str | None) -> str:
    """Remove raw user content and retain only its character count."""
    if content is None:
        return ""

    text = str(content)
    return f"[REDACTED content_length={len(text)}]" if text else ""


def _redaction_kind(field_name: str) -> str | None:
    normalized = field_name.lower()
    if (
        "token" in normalized
        or "secret" in normalized
        or normalized.endswith("api_key")
        or normalized == "authorization"
    ):
        return "token"
    if normalized == "email" or normalized.endswith("_email"):
        return "email"
    if normalized in _IDENTIFIER_FIELDS or normalized.endswith("_account_id"):
        return "identifier"
    if normalized in _CONTENT_FIELDS or normalized.endswith("_content"):
        return "content"
    return None


def _as_identifier(value: Any) -> Identifier:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return str(value)


def _as_text(value: Any) -> str | None:
    return None if value is None else str(value)


def _sanitize_value(field_name: str, value: Any) -> Any:
    kind = _redaction_kind(field_name)
    if kind == "token":
        return redact_token(_as_text(value))
    if kind == "email":
        return hash_email(_as_text(value))
    if kind == "identifier":
        return hash_identifier(_as_identifier(value))
    if kind == "content":
        return redact_user_content(_as_text(value))

    if isinstance(value, Mapping):
        return {str(key): _sanitize_value(str(key), item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_sanitize_value(field_name, item) for item in value]
    return value


def sanitize_log_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Apply the default sensitive-field policy to structured log fields."""
    return {str(key): _sanitize_value(str(key), value) for key, value in fields.items()}
