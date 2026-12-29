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

from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock, Mock

import pytest

from ian.application.members import MemberService
from ian.application.metrics import ApplicationMetrics
from ian.domain.members import Membership, Platform, User


NOW = datetime(2026, 7, 18, 12, tzinfo=timezone.utc)


def make_user(
    *,
    user_id: int = 10,
    verified: bool = True,
    tier: int = 2,
    subscribe: str | None = None,
    discord_acc_id: str | None = "discord-10",
    fb_acc_id: str | None = "fb-10",
    line_acc_id: str | None = "line-10",
    personal_prompt: str | None = None,
) -> User:
    memberships = []
    if tier >= 0:
        memberships = [
            Membership(
                id=user_id + 100,
                user=user_id,
                tier=tier,
                start_at=NOW - timedelta(days=1),
                end_at=None,
            )
        ]
    return User(
        id=user_id,
        name=f"User {user_id}",
        email=f"user{user_id}@example.test",
        emailVerified=verified,
        discord_acc_id=discord_acc_id,
        fb_acc_id=fb_acc_id,
        line_acc_id=line_acc_id,
        subscribe=subscribe,
        personal_prompt=personal_prompt,
        memberships=memberships,
    )


class FakeRepository:
    def __init__(self, users: list[User]):
        self.users = {user.id: user for user in users}
        self.updates: list[tuple[int, dict[str, str | None]]] = []

    async def find_user_by_id(self, user_id: int):
        return self.users.get(user_id)

    async def find_user_by_email(self, email: str):
        return next((user for user in self.users.values() if user.email == email), None)

    async def find_user_by_platform(self, platform: Platform, account_id: str):
        return next(
            (
                user
                for user in self.users.values()
                if getattr(user, platform.account_field) == account_id
            ),
            None,
        )

    async def list_users_with_memberships(self):
        return list(self.users.values())

    async def update_user(self, user_id: int, fields: dict[str, str | None]):
        self.updates.append((user_id, fields))
        user = self.users[user_id].model_copy(update=fields)
        self.users[user_id] = user
        return user


@pytest.mark.asyncio
async def test_member_tier_lookup_failure_is_fail_closed_and_observable(capsys):
    repository = Mock(
        find_user_by_platform=AsyncMock(side_effect=ConnectionError("private detail"))
    )
    sink = Mock()
    service = MemberService(repository, ApplicationMetrics(sink))

    tier = await service.get_member_tier("LINE", "private account", NOW)

    assert int(tier) == 0
    sink.increment.assert_called_once_with(
        "ian.member.operations",
        attributes={"operation": "lookup", "outcome": "degraded"},
    )
    entry = json.loads(capsys.readouterr().err)
    assert entry["event"] == "member_lookup_failed"
    assert entry["status"] == "degraded"
    assert entry["error_type"] == "ConnectionError"
    assert "private" not in json.dumps(entry)


@pytest.mark.asyncio
async def test_is_staff_uses_repository_user_roles():
    staff = make_user().model_copy(update={"roles": ["admin"]})
    service = MemberService(FakeRepository([staff]))

    assert await service.is_staff("Discord", "discord-10") is True
    assert await service.is_staff("Discord", "missing") is False


@pytest.mark.asyncio
async def test_bind_requires_verified_active_user():
    unverified = make_user(verified=False)
    expired = make_user(user_id=11, tier=0)
    repository = FakeRepository([unverified, expired])
    service = MemberService(repository)

    unverified_result = await service.bind_user_platform(
        unverified.email, "LINE", "new-line"
    )
    expired_result = await service.bind_user_platform(expired.email, "LINE", "new-line")

    assert not unverified_result.success
    assert "尚未完成驗證" in unverified_result.message
    assert not expired_result.success
    assert "無效或已過期" in expired_result.message
    assert repository.updates == []


@pytest.mark.asyncio
async def test_bind_prevents_rebinding_and_account_reuse():
    owner = make_user(line_acc_id="line-owner")
    other = make_user(user_id=11, line_acc_id="line-other")
    candidate = make_user(user_id=12, line_acc_id=None)
    repository = FakeRepository([owner, other, candidate])
    service = MemberService(repository)

    rebind = await service.bind_user_platform(owner.email, "LINE", "line-new")
    reused = await service.bind_user_platform(
        candidate.email,
        "LINE",
        "line-other",
    )

    assert not rebind.success
    assert "管理員" in rebind.message
    assert not reused.success


@pytest.mark.asyncio
async def test_bind_updates_unbound_platform_and_verifies_result():
    member = make_user(line_acc_id=None)
    repository = FakeRepository([member])
    service = MemberService(repository)

    result = await service.bind_user_platform(member.email, "LINE", "line-new")

    assert result.success
    assert repository.updates == [(member.id, {"line_acc_id": "line-new"})]


@pytest.mark.asyncio
async def test_subscription_rejects_multiple_platforms():
    member = make_user()
    repository = FakeRepository([member])
    service = MemberService(repository)

    result = await service.update_user_subscription(
        "Discord", "discord-10", "discord,line"
    )

    assert not result.success
    assert "僅能指定一個平台" in result.message
    assert repository.updates == []


@pytest.mark.asyncio
async def test_subscription_requires_selected_platform_to_be_bound():
    repository = FakeRepository([make_user(line_acc_id=None)])
    service = MemberService(repository)

    result = await service.update_user_subscription("Discord", "discord-10", "line")

    assert not result.success
    assert "尚未綁定 line 帳號" in result.message
    assert repository.updates == []


@pytest.mark.asyncio
async def test_subscription_normalizes_single_platform_and_clears_with_none():
    repository = FakeRepository([make_user()])
    service = MemberService(repository)

    update = await service.update_user_subscription("Discord", "discord-10", " LINE ")
    clear = await service.update_user_subscription("Discord", "discord-10", None)

    assert update.success
    assert clear.success
    assert repository.updates == [
        (10, {"subscribe": "line"}),
        (10, {"subscribe": None}),
    ]


@pytest.mark.asyncio
async def test_personal_prompt_is_trimmed_truncated_and_clearable():
    repository = FakeRepository([make_user()])
    service = MemberService(repository)

    update = await service.update_personal_prompt(
        "Discord", "discord-10", f"  {'x' * 101} "
    )
    clear = await service.update_personal_prompt("Discord", "discord-10", "  ")

    assert update.success
    assert clear.success
    assert repository.updates == [
        (10, {"personal_prompt": "x" * 100}),
        (10, {"personal_prompt": None}),
    ]


@pytest.mark.asyncio
async def test_reminder_recipients_use_each_users_single_platform():
    metrics = Mock()
    service = MemberService(
        FakeRepository(
            [
                make_user(subscribe="discord"),
                make_user(
                    user_id=11,
                    subscribe="fb",
                    discord_acc_id="discord-11",
                    fb_acc_id="fb-11",
                    line_acc_id="line-11",
                ),
                make_user(
                    user_id=12,
                    subscribe="line",
                    discord_acc_id="discord-12",
                    fb_acc_id="fb-12",
                    line_acc_id="line-12",
                ),
                make_user(user_id=13, tier=0, subscribe="discord"),
            ]
        ),
        metrics,
    )

    recipients = await service.list_reminder_recipients(NOW)

    assert [(item.platform, item.account_id) for item in recipients] == [
        (Platform.DISCORD, "discord-10"),
        (Platform.FB, "fb-11"),
        (Platform.LINE, "line-12"),
    ]
    metrics.record_member_operation.assert_called_once_with(
        "load",
        "success",
        loaded_count=3,
    )


@pytest.mark.asyncio
async def test_reminder_recipients_skip_and_report_unbound_subscription():
    metrics = Mock()
    operational_log = Mock(send_log=AsyncMock())
    service = MemberService(
        FakeRepository(
            [
                make_user(subscribe="line", line_acc_id=None),
                make_user(user_id=11, subscribe="discord"),
            ]
        ),
        metrics,
        operational_log=operational_log,
    )

    recipients = await service.list_reminder_recipients(NOW)

    assert [recipient.user_id for recipient in recipients] == [11]
    operational_log.send_log.assert_awaited_once()
    assert "使用者 10 " in operational_log.send_log.await_args.args[0]
    metrics.record_member_operation.assert_called_once_with(
        "load", "success", loaded_count=1
    )


NEWER_MEMBERSHIP = Membership(id=999, user=10, tier=3, start_at=NOW - timedelta(hours=1))


@pytest.mark.asyncio
async def test_overlapping_memberships_alert_once_per_user():
    user = make_user(tier=1)
    user.memberships.append(NEWER_MEMBERSHIP)
    operational_log = Mock(send_log=AsyncMock())
    service = MemberService(FakeRepository([user]), operational_log=operational_log)

    await service.find_user_by_platform(Platform.DISCORD, "discord-10")
    await service.find_user_by_email(user.email)

    operational_log.send_log.assert_awaited_once()
    assert "110, 999" in operational_log.send_log.await_args.args[0]


@pytest.mark.asyncio
async def test_overlapping_memberships_use_latest_and_do_not_block_reminders():
    overlapping = make_user(user_id=10, subscribe="discord")
    overlapping.memberships.append(NEWER_MEMBERSHIP)
    regular = make_user(user_id=11, subscribe="discord", discord_acc_id="discord-11")
    service = MemberService(FakeRepository([overlapping, regular]))

    recipients = await service.list_reminder_recipients(NOW)

    assert [(r.user_id, int(r.tier)) for r in recipients] == [(10, 3), (11, 2)]
