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

from typing import Any, Dict

from langchain_core.callbacks import BaseCallbackHandler

from ian.infrastructure.agent.content import extract_tool_text
from ian.infrastructure.agent.logging import RequestSummary, add_log
from ian.utils.redaction import redact_user_content


class DiscordLogCallbackHandler(BaseCallbackHandler):
    """LangChain callback handler 用於追蹤工具呼叫"""

    def __init__(
        self,
        summary: RequestSummary | None = None,
        tool_results: list[str] | None = None,
    ):
        super().__init__()

        # A caller may share one list to accumulate results across attempts.
        self.tool_results = [] if tool_results is None else tool_results
        self.summary = summary

    def on_tool_start(
        self,
        serialized: Dict[str, Any],
        input_str: str,
        **kwargs: Any,
    ) -> None:
        """工具開始執行時"""
        tool_name = serialized.get("name", "unknown_tool")
        if self.summary is not None:
            self.summary.record_tool(tool_name)

        add_log(
            "TOOL_CALL",
            tool_name=tool_name,
            args=redact_user_content(input_str),
        )

    def on_tool_end(
        self,
        output: str,
        **kwargs: Any,
    ) -> None:
        """工具執行完成時"""
        tool_name = kwargs.get("name", "tool")
        add_log(
            "TOOL_RESULT",
            tool_name=tool_name,
            result=redact_user_content(str(output)),
        )

        self.tool_results.append(extract_tool_text(output))

    def on_tool_error(
        self,
        error: BaseException,
        **kwargs: Any,
    ) -> None:
        """工具執行錯誤時"""
        add_log("ERROR", error=type(error).__name__, context="Tool execution")
