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

import threading

from ian.utils.logging import log_event

TIMEOUT_SECONDS = 900

sessions: dict[str, dict] = {}
sessions_lock = threading.Lock()


def clear_expired_sessions(now: float) -> None:
    """Clear all expired sessions. Caller must hold sessions_lock."""
    expired = [
        session_id
        for session_id, session in sessions.items()
        if now - session["last_interaction_time"] > TIMEOUT_SECONDS
    ]
    for session_id in expired:
        del sessions[session_id]
        log_event(
            "session_expired",
            "agent_sessions",
            status="cleared",
            session_id=session_id,
        )


def upsert_session(session_id: str, now: float) -> tuple[dict, bool]:
    """Create or refresh a session. Caller must hold sessions_lock."""
    was_created = session_id not in sessions
    session = sessions.setdefault(session_id, {"agent": None})
    session["last_interaction_time"] = now
    log_event(
        "session_created" if was_created else "session_updated",
        "agent_sessions",
        status="success",
        session_id=session_id,
    )
    return session, was_created


def set_session_agent(session_id: str, agent) -> None:
    """Set the LangGraph agent, which owns its memory. Caller must hold sessions_lock."""
    sessions[session_id]["agent"] = agent


def reset_session_agent(session_id: str) -> None:
    """Clear damaged agent state after an invocation failure. Caller must hold sessions_lock."""
    if session_id not in sessions:
        return

    sessions[session_id]["agent"] = None
    log_event(
        "session_reset",
        "agent_sessions",
        level="warning",
        status="success",
        session_id=session_id,
        reason="invalid_chat_history",
    )


async def clear_session(session_id: str) -> None:
    """手動清除指定 session（例如使用者執行 /clear）。"""
    with sessions_lock:
        found = sessions.pop(session_id, None) is not None

    log_event(
        "session_cleared" if found else "session_clear_skipped",
        "agent_sessions",
        status="success" if found else "not_found",
        session_id=session_id,
    )
