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

"""Text extraction from LangChain message content."""

from typing import Any


def _text_parts(content: list[Any]) -> list[str]:
    parts = []
    for item in content:
        if isinstance(item, dict) and "text" in item:
            parts.append(item["text"])
        elif isinstance(item, str):
            parts.append(item)

    return parts


def extract_response_text(content: Any) -> str:
    """Normalize Gemini's list, dictionary, or plain-text output."""
    if isinstance(content, list):
        return "".join(_text_parts(content))
    if isinstance(content, dict) and "text" in content:
        return content["text"]
    return str(content)


def extract_tool_text(output: Any) -> str:
    """從 tool output（通常是 ToolMessage）提取純文字內容。

    避免對 ToolMessage 使用 str()，因為 Pydantic repr 會把 newline
    escape 成 literal \\n，導致 URL regex 提取出帶有垃圾尾巴的 URL。
    """
    content = getattr(output, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text_parts(content))
    return str(output)
