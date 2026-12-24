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

"""Text rendering of MCP tool results for the agent and staff."""

from collections.abc import Sequence
from datetime import datetime

from ian.application.member_notifications import EventNotificationResult
from ian.application.rag import RagSearchResult
from ian.domain.events import Event
from ian.domain.time import TZ_TPE


_CONTEXT_PREVIEW_LENGTH = 500


def format_search_results(results: Sequence[RagSearchResult]) -> str:
    return "\n\n".join(
        _format_search_result(rank, result) for rank, result in enumerate(results, 1)
    )


def _format_search_result(rank: int, result: RagSearchResult) -> str:
    lines = [
        f"=== 結果 {rank} (相關度: {result.score:.3f}, 搜尋方法: {result.methods}) ===",
        f"內容：{result.content}",
        f"來源：{result.source}",
        *_content_type_lines(result),
    ]
    return "\n".join(lines) + "\n"


def _content_type_lines(result: RagSearchResult) -> list[str]:
    if result.content_type == "faq":
        tags = [f"標籤：{', '.join(result.tags)}"] if result.tags else []
        return ["類型：FAQ", *tags]
    if result.content_type == "entity":
        return [f"類型：實體資料 ({result.entity_type or 'unknown'})"]
    if result.content_type == "paragraph":
        return ["類型：段落", f"路徑：{result.path or 'unknown'}"]
    if result.section_title:
        return ["類型：文檔章節", f"章節：{result.section_title}"]
    return []


def format_staff_notification(
    message: str, context: str, *, user_name: str, platform: str,
) -> str:
    timestamp = datetime.now(TZ_TPE).strftime("%Y-%m-%d %H:%M:%S")
    notification = (
        f"📢 **幹部通知** `{timestamp}`\n"
        f"👤 使用者：`{user_name}` ({platform})\n"
        f"📝 **通知內容**：\n{message}\n"
    )
    if not context:
        return notification

    preview = context[:_CONTEXT_PREVIEW_LENGTH]
    if len(context) > _CONTEXT_PREVIEW_LENGTH:
        preview += "..."
    return f"{notification}\n💬 **相關上下文**：\n{preview}"


def format_event_delivery(result: EventNotificationResult) -> str:
    delivery = result.delivery
    return (
        f"通知已發送完成！\n\n"
        f"活動: {result.event.title} (ID: {result.event.id})\n"
        f"通知對象: {delivery.total_members} 位符合活動資格的有效社員\n"
        f"Discord: {delivery.discord_ok} 成功, {delivery.discord_fail} 失敗\n"
        f"Facebook: {delivery.fb_ok} 成功, {delivery.fb_fail} 失敗\n"
        f"LINE: {delivery.line_ok} 成功, {delivery.line_fail} 失敗"
    )


def format_event_choices(events: Sequence[Event]) -> str:
    if not events:
        return "目前沒有即將舉辦的活動。"

    return "\n\n".join([
        "以下是即將舉辦的活動，請選擇要通知社員的活動：\n",
        *(_format_event_choice(event) for event in events),
        "\n請提供活動 ID 來通知社員。",
    ])


def _format_event_choice(event: Event) -> str:
    local_start = event.startDate.astimezone(TZ_TPE)
    choice = f"ID {event.id}: {event.title}\n日期: {local_start:%Y-%m-%d %H:%M}"
    return f"{choice}\n地點: {event.location}" if event.location else choice
