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

from types import SimpleNamespace

import pytest

from ian.infrastructure.notifications import discord as discord_transport


@pytest.mark.parametrize(
    ("method", "args", "path", "payload", "status_code", "response_body"),
    [
        pytest.param(
            "create_dm_channel", ("user-1",), "users/@me/channels",
            {"recipient_id": "user-1"}, 200, {"id": "dm-1"}, id="create-dm",
        ),
        pytest.param(
            "send_channel_message", ("channel-1", "hello"), "channels/channel-1/messages",
            {"content": "hello"}, 201, {"id": "message-1"}, id="send-message",
        ),
    ],
)
def test_discord_client_posts_payload_with_bot_headers(
    monkeypatch, method, args, path, payload, status_code, response_body
):
    calls = []
    expected_response = SimpleNamespace(
        status_code=status_code, json=lambda: response_body
    )

    def fake_post(url, headers, json, timeout):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return expected_response

    monkeypatch.setattr(discord_transport.requests, "post", fake_post)
    client = discord_transport.DiscordHttpClient("bot-token")

    response = getattr(client, method)(*args)

    assert response is expected_response
    assert response.status_code == status_code
    assert response.json() == response_body
    assert calls == [
        {
            "url": f"https://discord.com/api/v10/{path}",
            "headers": {
                "Authorization": "Bot bot-token",
                "Content-Type": "application/json",
            },
            "json": payload,
            "timeout": 10,
        }
    ]
