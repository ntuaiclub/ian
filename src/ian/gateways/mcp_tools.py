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

"""MCP tools exposed to the agent."""

from mcp.server.fastmcp import FastMCP

from ian.application.member_notifications import (
    EventNotFoundError,
    StaffPermissionError,
)
from ian.application.members import OperationResult
from ian.bootstrap import get_application
from ian.config import MCP_HOST, MCP_PORT, STAFF_NOTIFICATION_CHANNEL_ID
from ian.gateways.mcp_formatting import (
    format_event_choices,
    format_event_delivery,
    format_search_results,
    format_staff_notification,
)
from ian.gateways.mcp_instrumentation import (
    instrument_mcp_tool,
    log_tool_failure,
    set_tool_outcome,
)
from ian.infrastructure.mcp_auth import require_caller
from ian.utils.logging import log_event


mcp = FastMCP(host=MCP_HOST, port=MCP_PORT, stateless_http=True)

application = get_application()
event_service = application.events
member_service = application.members
member_notification_service = application.member_notifications
operational_notifier = application.operational_notifications
rag_service = application.rag


@mcp.tool(name="event_retriever")
@instrument_mcp_tool("event_retriever")
async def event_retriever(
    query: str = "",
) -> str:
    """Search published Events visible to the caller's membership tier."""
    caller = require_caller()
    platform, account_id = caller.platform, caller.account_id

    try:
        tier = await member_service.get_member_tier(platform, account_id)
        log_event(
            "tool_invoked",
            "mcp_server",
            platform=platform,
            status="started",
            operation="event_retriever",
            account_id=account_id,
            viewer_tier=int(tier),
            query_length=len(query),
        )

        events = await event_service.search_events(query, int(tier))
        if not events:
            return "未找到可查看的活動資訊。"
        return event_service.format_events(events, int(tier))
    except Exception as error:
        log_tool_failure("event_retriever", error, platform=platform, account_id=account_id)
        return "活動資料暫時無法取得，請稍後再試。"


@mcp.tool(name="qa_retreviler")
@instrument_mcp_tool("qa_retreviler")
async def search_qa_chunks_by_semantics(query: str, top_k: int = 5) -> str:
    """
    根據使用者的問題意圖，檢索與社團行政事務（如社費、參加資格、活動報名等）相關的 Q&A 條目，才呼叫此工具。
    Args:
        query: 使用者問題
        top_k: 返回最相關的結果數量（預設為5）
    """
    try:
        if not rag_service.is_initialized():
            set_tool_outcome("not_ready")
            return "錯誤：RAG 系統未初始化，請檢查資料檔案是否存在"

        results = await rag_service.search(query, top_k)

        return format_search_results(results) if results else "未找到相關資料"
    except Exception as e:
        set_tool_outcome("failure")
        return f"搜尋過程發生錯誤: {str(e)}"


def _operation_message(result: OperationResult) -> str:
    if not result.success:
        set_tool_outcome("rejected")
    return result.message


@mcp.tool(name="notify_staff")
@instrument_mcp_tool("notify_staff")
async def notify_staff(
    message: str,
    context: str = "",
) -> str:
    """
    當 agent 認為需要通知幹部時，使用此工具發送通知訊息到幹部 Discord 頻道。

    適用情況：
    - 使用者詢問合作或商業相關事宜
    - 使用者有投訴或反映問題
    - 使用者詢問的問題超出 AI 能力範圍，需要人工處理
    - 任何需要幹部關注或處理的情況

    Args:
        message: 要通知幹部的訊息內容（應包含摘要和重要資訊）
        context: 對話的相關上下文（選填）
    """
    caller = require_caller()

    try:
        notification = format_staff_notification(
            message,
            context,
            user_name=caller.user_name or caller.account_id,
            platform=caller.platform,
        )
        success = await operational_notifier.send_channel(
            STAFF_NOTIFICATION_CHANNEL_ID,
            notification,
        )

        if not success:
            set_tool_outcome("failure")
            return "⚠️ 通知發送失敗，請稍後再試或透過其他管道聯繫幹部。"

        return "✅ 已成功通知幹部，他們會盡快處理您的需求。"
    except Exception as e:
        log_tool_failure("notify_staff", e, platform=caller.platform)
        return f"⚠️ 通知發送時發生錯誤：{str(e)}"


@mcp.tool(name="bind_email")
@instrument_mcp_tool("bind_email")
async def bind_email(email: str) -> str:
    """
    透過 Email 綁定社員身分。使用者提供 Email 後，系統會比對社員資料庫，
    若找到匹配的社員，就將該平台的帳號 ID 綁定到該社員帳號上。
    綁定成功後，使用者在該平台上就會被識別為社員。

    注意：
    - Email 的 @ 前面部分不區分大小寫
    - 如果使用者提供的 Email 找不到對應社員，可能是當初申請時使用了其他 Email，請建議使用者聯繫幹部協助查詢

    Args:
        email: 使用者提供的 Email 地址（通常是 Gmail）
    """
    caller = require_caller()
    platform, account_id = caller.platform, caller.account_id

    try:
        if "@" not in email:
            set_tool_outcome("rejected")
            return "請提供有效的 Email 地址（例如：yourname@gmail.com）"

        result = await member_service.bind_user_platform(email, platform, account_id)
        return _operation_message(result)
    except Exception as e:
        log_tool_failure(
            "bind_email",
            e,
            platform=platform,
            account_id=account_id,
        )
        return f"⚠️ 綁定時發生錯誤：{str(e)}"


@mcp.tool(name="update_subscribe")
@instrument_mcp_tool("update_subscribe")
async def update_subscribe(
    subscribe: str | None = None,
) -> str:
    """
    更新社員的課程通知訂閱設定。社員可以選擇在哪些平台接收每日課程提醒通知。
    系統每天 19:00 會自動通知隔日課程給訂閱者。

    注意：
    - 僅能選擇 discord、fb、line 其中一個平台
    - 使用者必須已綁定該平台帳號才能訂閱該平台的通知
    - 傳入 null 表示取消所有訂閱

    Args:
        subscribe: 單一平台（discord、fb、line），null 表示取消訂閱
    """
    caller = require_caller()
    platform, account_id = caller.platform, caller.account_id

    try:
        result = await member_service.update_user_subscription(
            platform, account_id, subscribe
        )
        return _operation_message(result)
    except Exception as e:
        log_tool_failure(
            "update_subscribe",
            e,
            platform=platform,
            account_id=account_id,
        )
        return f"⚠️ 更新訂閱設定時發生錯誤：{str(e)}"


@mcp.tool(name="update_personal_prompt")
@instrument_mcp_tool("update_personal_prompt")
async def update_personal_prompt(
    personal_prompt: str,
) -> str:
    """
    記錄使用者的溝通風格、興趣領域或互動偏好。這些資訊會在未來的對話中幫助 Agent 調整回應方式。

    注意：
    - 最長 100 字，超過會自動截斷
    - 應整合既有記錄，而非單純覆蓋
    - 不需要每次對話都更新，有新的觀察才更新
    - 只記錄個性與偏好（如溝通風格、興趣領域），不記錄操作事件（如綁定、訂閱）或系統已有的資訊（如姓名、角色）

    Args:
        personal_prompt: 使用者溝通風格、興趣與偏好的簡短描述（最多 100 字）
    """
    caller = require_caller()
    platform, account_id = caller.platform, caller.account_id

    try:
        result = await member_service.update_personal_prompt(
            platform, account_id, personal_prompt
        )
        return _operation_message(result)
    except Exception as e:
        log_tool_failure(
            "update_personal_prompt",
            e,
            platform=platform,
            account_id=account_id,
        )
        return f"⚠️ 更新個性備註時發生錯誤：{str(e)}"


@mcp.tool(name="notify_members")
@instrument_mcp_tool("notify_members")
async def notify_members(
    event_id: int | None = None,
    note: str = "",
) -> str:
    """
    幹部專用工具：依有效社員的 subscribe 設定發送 Discord、Facebook、LINE 活動通知。

    權限限制：系統會依已驗證的呼叫者身分從 ntuai.dev Users 查詢可信的
    admin／check-in-staff role，不採信模型傳入的身分或角色文字。

    使用流程：
    1. 若未提供 event_id，工具會回傳即將舉辦的 3 場活動資訊供選擇
    2. 幹部可選擇一場活動（提供 event_id），系統自動帶入完整活動資訊發送通知
    3. note 為選填備註，會附加在訊息最後

    Args:
        event_id: 要通知的活動 ID，留空則列出即將舉辦的活動
        note: 幹部附註訊息（選填），活動通知時附加在訊息最後
    """
    caller = require_caller()
    platform, account_id = caller.platform, caller.account_id

    try:
        if event_id is not None:
            result = await member_notification_service.notify_event(
                platform,
                account_id,
                event_id,
                note,
            )

            if result.delivery.failed_count:
                set_tool_outcome("failure")

            return format_event_delivery(result)

        upcoming = await member_notification_service.list_upcoming(
            platform,
            account_id,
            limit=3,
        )
        return format_event_choices(upcoming)
    except StaffPermissionError:
        set_tool_outcome("rejected")
        return "此功能僅限已驗證的幹部使用。如果您是幹部但尚未綁定帳號，請先透過 Email 綁定身分。"
    except EventNotFoundError:
        set_tool_outcome("rejected")
        return f"找不到 ID 為 {event_id} 的活動。"
    except Exception as error:
        log_tool_failure(
            "notify_members",
            error,
            platform=platform,
            account_id=account_id,
        )
        return "社員通知服務暫時無法使用，請稍後再試。"
