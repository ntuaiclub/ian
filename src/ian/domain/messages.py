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

def split_message_chunks(
    text: str,
    *,
    max_length: int = 2000,
    max_chunks: int | None = 5,
) -> list[str]:
    """Split text into platform-sized chunks, preserving paragraphs when possible."""
    if max_length <= 0:
        raise ValueError("max_length must be positive")
    if max_chunks is not None and max_chunks <= 0:
        return []

    chunks: list[str] = []
    current_chunk = ""

    for paragraph in text.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue

        if len(paragraph) > max_length:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            chunks.extend(_split_long_paragraph(paragraph, max_length))
        elif not current_chunk:
            current_chunk = paragraph
        elif len(current_chunk) + len(paragraph) + 2 <= max_length:
            current_chunk += "\n\n" + paragraph
        else:
            chunks.append(current_chunk.strip())
            current_chunk = paragraph

        if max_chunks is not None and len(chunks) >= max_chunks:
            return chunks[:max_chunks]

    if current_chunk:
        chunks.append(current_chunk.strip())

    chunks = [chunk for chunk in chunks if chunk.strip()]
    return chunks if max_chunks is None else chunks[:max_chunks]


def _split_long_paragraph(paragraph: str, max_length: int) -> list[str]:
    return [
        paragraph[start : start + max_length]
        for start in range(0, len(paragraph), max_length)
    ]
