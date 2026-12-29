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

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ian.domain.members import (
    MemberDataError,
    MemberTier,
    Platform,
    User,
    normalize_email,
    normalize_personal_prompt,
    normalize_subscribe,
)
from ian.application.metrics import ApplicationMetrics, NO_OP_METRICS
from ian.utils.logging import log_event


class MemberRepository(Protocol):
    async def find_user_by_id(self, user_id: int) -> User | None: ...

    async def find_user_by_email(self, email: str) -> User | None: ...

    async def find_user_by_platform(
        self,
        platform: Platform,
        account_id: str,
    ) -> User | None: ...

    async def list_users_with_memberships(self) -> list[User]: ...

    async def update_user(
        self,
        user_id: int,
        fields: dict[str, str | None],
    ) -> User: ...


@dataclass(frozen=True)
class OperationResult:
    success: bool
    message: str


@dataclass(frozen=True)
class ReminderRecipient:
    user_id: int
    platform: Platform
    account_id: str
    tier: MemberTier


class OperationalLog(Protocol):
    async def send_log(self, message: str) -> None: ...


class MemberService:
    def __init__(
        self,
        repository: MemberRepository,
        metrics: ApplicationMetrics = NO_OP_METRICS,
        operational_log: OperationalLog | None = None,
    ):
        self.repository = repository
        self.metrics = metrics
        self.operational_log = operational_log
        self._reported_overlaps: set[int] = set()

    async def _report_overlapping_memberships(
        self, user: User | None, now: datetime | None = None
    ) -> None:
        """Alert once per user per process; the latest-started membership is used."""
        if user is None or user.id in self._reported_overlaps:
            return

        active = [
            membership for membership in user.memberships if membership.is_active(now)
        ]
        if len(active) < 2:
            return

        self._reported_overlaps.add(user.id)
        selected = user.active_membership(now)
        assert selected is not None  # active has at least two entries
        membership_ids = ", ".join(str(membership.id) for membership in active)

        log_event(
            "membership_overlap_detected",
            "member_service",
            level="warning",
            status="degraded",
            user_id=user.id,
            active_count=len(active),
            membership_ids=membership_ids,
            selected_membership_id=selected.id,
        )

        if self.operational_log is not None:
            await self.operational_log.send_log(
                f"⚠️ 使用者 {user.id} 同時有 {len(active)} 筆有效會員資格"
                f"（{membership_ids}），目前採用最晚開始的 {selected.id}"
                "請到後台刪除其他筆"
            )

    async def find_user_by_platform(
        self,
        platform: str | Platform,
        account_id: str,
    ) -> User | None:
        parsed_platform = Platform.parse(platform)
        normalized_account_id = account_id.strip()
        if not normalized_account_id:
            return None

        user = await self.repository.find_user_by_platform(
            parsed_platform,
            normalized_account_id,
        )

        await self._report_overlapping_memberships(user)
        return user

    async def find_user_by_email(self, email: str) -> User | None:
        normalized = normalize_email(email)
        if not normalized or "@" not in normalized:
            return None

        user = await self.repository.find_user_by_email(normalized)

        await self._report_overlapping_memberships(user)
        return user

    async def get_member_tier(
        self,
        platform: str | Platform,
        account_id: str,
        now: datetime | None = None,
    ) -> MemberTier:
        try:
            user = await self.find_user_by_platform(platform, account_id)
            return user.effective_tier(now) if user else MemberTier.NON_MEMBER
        except Exception as error:
            self.metrics.record_member_operation("lookup", "degraded")
            log_event(
                "member_lookup_failed",
                "member_service",
                level="warning",
                platform=str(platform),
                status="degraded",
                account_id=account_id,
                operation="get_member_tier",
                error=error,
            )
            return MemberTier.NON_MEMBER

    async def is_staff(
        self,
        platform: str | Platform,
        account_id: str,
    ) -> bool:
        user = await self.find_user_by_platform(platform, account_id)
        return user.is_staff() if user else False

    async def bind_user_platform(
        self,
        email: str,
        platform: str | Platform,
        account_id: str,
    ) -> OperationResult:
        try:
            parsed_platform = Platform.parse(platform)
        except MemberDataError as error:
            return OperationResult(False, str(error))

        normalized_account_id = account_id.strip()
        if not normalized_account_id:
            return OperationResult(False, "無法取得您的帳號 ID")

        user = await self.find_user_by_email(email)
        if user is None:
            return OperationResult(False, "找不到此 Email 對應的社員資料。")
        if not user.emailVerified:
            return OperationResult(False, "此 Email 尚未完成驗證，無法綁定。")
        if user.effective_tier() == MemberTier.NON_MEMBER:
            return OperationResult(False, "此 Email 的社員身分無效或已過期，無法綁定。")

        field = parsed_platform.account_field
        existing = getattr(user, field)
        if existing == normalized_account_id:
            return OperationResult(
                True,
                f"您的帳號已經綁定為{user.member_role()}「{user.name}」，無需重複綁定。",
            )
        if existing:
            return OperationResult(
                False,
                "此 Email 的平台帳號已綁定；如需換綁，請聯繫管理員。",
            )

        account_owner = await self.repository.find_user_by_platform(
            parsed_platform,
            normalized_account_id,
        )
        if account_owner is not None and account_owner.id != user.id:
            return OperationResult(
                False,
                "此平台帳號已綁定其他身分；如需處理，請聯繫管理員。",
            )

        updated = await self.repository.update_user(
            user.id,
            {field: normalized_account_id},
        )
        if getattr(updated, field) != normalized_account_id:
            return OperationResult(False, "平台帳號更新後驗證失敗，請稍後再試。")

        return OperationResult(
            True,
            f"綁定成功！已將您的 {parsed_platform.value} 帳號綁定為{updated.member_role()}「{updated.name}」。",
        )

    async def update_user_subscription(
        self,
        platform: str | Platform,
        account_id: str,
        subscribe: str | None,
    ) -> OperationResult:
        user = await self.find_user_by_platform(platform, account_id)
        if user is None:
            return OperationResult(False, "找不到您的社員資料，請先綁定身分。")
        if user.effective_tier() == MemberTier.NON_MEMBER:
            return OperationResult(False, "您的社員身分無效或已過期，無法設定訂閱。")

        try:
            normalized = normalize_subscribe(subscribe)
        except MemberDataError as error:
            return OperationResult(False, str(error))

        if normalized is not None:
            subscribed_platform = Platform(normalized)
            if not getattr(user, subscribed_platform.account_field):
                return OperationResult(
                    False,
                    f"您尚未綁定 {subscribed_platform.value} 帳號，無法訂閱。",
                )

        updated = await self.repository.update_user(
            user.id,
            {"subscribe": normalized},
        )
        if updated.subscribe != normalized:
            return OperationResult(False, "訂閱更新後驗證失敗，請稍後再試。")

        if normalized is None:
            return OperationResult(True, "已取消所有通知訂閱。")
        return OperationResult(True, f"訂閱設定已更新：{normalized}")

    async def update_personal_prompt(
        self,
        platform: str | Platform,
        account_id: str,
        personal_prompt: str,
    ) -> OperationResult:
        user = await self.find_user_by_platform(platform, account_id)
        if user is None:
            return OperationResult(False, "找不到您的社員資料，無法更新個人備註。")

        normalized = normalize_personal_prompt(personal_prompt)
        stored_value = normalized or None
        updated = await self.repository.update_user(
            user.id,
            {"personal_prompt": stored_value},
        )
        if updated.personal_prompt != stored_value:
            return OperationResult(False, "個人備註更新後驗證失敗，請稍後再試。")

        return OperationResult(True, "已更新使用者個人備註。")

    async def _report_unbound_subscription(
        self, user: User, platform: Platform
    ) -> None:
        log_event(
            "unbound_subscription_skipped",
            "member_service",
            level="warning",
            status="degraded",
            user_id=user.id,
            platform=platform.value,
        )

        if self.operational_log is not None:
            await self.operational_log.send_log(
                f"⚠️ 使用者 {user.id} 訂閱了未綁定的平台 {platform.value}，"
                "已略過該使用者的提醒"
            )

    async def list_reminder_recipients(
        self,
        now: datetime | None = None,
    ) -> list[ReminderRecipient]:
        recipients: list[ReminderRecipient] = []
        try:
            for user in await self.repository.list_users_with_memberships():
                await self._report_overlapping_memberships(user, now)
                tier = user.effective_tier(now)
                if tier == MemberTier.NON_MEMBER:
                    continue

                subscribed_platform = user.subscribed_platform()
                if subscribed_platform is None:
                    continue

                account_id = getattr(user, subscribed_platform.account_field)
                if not account_id:
                    await self._report_unbound_subscription(user, subscribed_platform)
                    continue

                recipients.append(
                    ReminderRecipient(
                        user_id=user.id,
                        platform=subscribed_platform,
                        account_id=account_id,
                        tier=tier,
                    )
                )
        except Exception:
            self.metrics.record_member_operation("load", "failure")
            raise

        self.metrics.record_member_operation(
            "load",
            "success",
            loaded_count=len(recipients),
        )
        return recipients
