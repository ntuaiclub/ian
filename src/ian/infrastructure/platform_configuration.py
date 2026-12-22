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

"""Summary of which messaging platforms are configured, without secrets."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PlatformConfiguration:
    facebook_configured: bool
    line_configured: bool
    discord_configured: bool
    discord_log_channel_configured: bool
    staff_notification_channel_configured: bool
    allowed_discord_channel_count: int
    allowed_line_group_count: int

    @classmethod
    def from_values(
        cls,
        *,
        page_access_token: str,
        facebook_verify_token: str,
        line_channel_access_token: str,
        line_channel_secret: str,
        discord_bot_token: str,
        discord_log_channel_id: str,
        staff_notification_channel_id: str,
        allowed_discord_channels: list[str],
        allowed_line_groups: list[str],
    ) -> "PlatformConfiguration":
        return cls(
            facebook_configured=bool(page_access_token and facebook_verify_token),
            line_configured=bool(
                line_channel_access_token and line_channel_secret
            ),
            discord_configured=bool(discord_bot_token),
            discord_log_channel_configured=bool(discord_log_channel_id),
            staff_notification_channel_configured=bool(
                staff_notification_channel_id
            ),
            allowed_discord_channel_count=len(allowed_discord_channels),
            allowed_line_group_count=len(allowed_line_groups),
        )

    def webhook_state(self, enabled_platforms: set[str]) -> dict[str, dict[str, bool]]:
        return {
            "Facebook": {
                "enabled": "Facebook" in enabled_platforms,
                "configured": self.facebook_configured,
            },
            "LINE": {
                "enabled": "LINE" in enabled_platforms,
                "configured": self.line_configured,
            },
        }


def build_platform_configuration() -> PlatformConfiguration:
    from ian.config import (
        ALLOWED_DISCORD_CHANNELS,
        DISCORD_BOT_TOKEN,
        DISCORD_LOG_CHANNEL_ID,
        FB_VERIFY_TOKEN,
        LINE_ALLOWED_GROUPS,
        LINE_CHANNEL_ACCESS_TOKEN,
        LINE_CHANNEL_SECRET,
        PAGE_ACCESS_TOKEN,
        STAFF_NOTIFICATION_CHANNEL_ID,
    )

    return PlatformConfiguration.from_values(
        page_access_token=PAGE_ACCESS_TOKEN,
        facebook_verify_token=FB_VERIFY_TOKEN,
        line_channel_access_token=LINE_CHANNEL_ACCESS_TOKEN,
        line_channel_secret=LINE_CHANNEL_SECRET,
        discord_bot_token=DISCORD_BOT_TOKEN,
        discord_log_channel_id=DISCORD_LOG_CHANNEL_ID,
        staff_notification_channel_id=STAFF_NOTIFICATION_CHANNEL_ID,
        allowed_discord_channels=ALLOWED_DISCORD_CHANNELS,
        allowed_line_groups=LINE_ALLOWED_GROUPS,
    )
