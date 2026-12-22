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
from datetime import datetime

from ian.domain.time import TZ_TPE
from ian.utils.logging import log_event

DAILY_LIMIT = 10

usage_tracker = {}
usage_lock = threading.Lock()


def check_and_update_usage(user_id: str) -> bool:
    today = datetime.now(TZ_TPE).strftime("%Y-%m-%d")

    with usage_lock:
        usage = usage_tracker.get(user_id)
        if usage is None or usage["date"] != today:
            usage = usage_tracker[user_id] = {"date": today, "count": 0}

        allowed = usage["count"] < DAILY_LIMIT
        if allowed:
            usage["count"] += 1
        count = usage["count"]

    log_event(
        "usage_updated" if allowed else "usage_limit_reached",
        "agent_usage",
        level="info" if allowed else "warning",
        status="allowed" if allowed else "rate_limited",
        user_id=user_id,
        usage_count=count,
        usage_limit=DAILY_LIMIT,
    )
    return allowed
