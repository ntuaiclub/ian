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

"""Conversion of knowledge-base records into searchable documents."""

import re
from collections import Counter
from collections.abc import Iterator
from typing import Any

import jieba.analyse
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter


_MAX_SECTION_LENGTH = 1000
_SECTION_SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=600,
    chunk_overlap=100,
    separators=["\n\n", "\n", "。", "！", "？"],
)


def create_enhanced_documents(
    jsonl_data: list[dict[str, Any]], md_content: str
) -> list[Document]:
    documents = [
        document
        for item in jsonl_data
        if (document := _record_document(item)) is not None
    ]
    documents.extend(_markdown_documents(md_content))
    return documents


def extract_keywords(text: str, top_k: int = 5) -> list[str]:
    try:
        return jieba.analyse.extract_tags(text, topK=top_k, withWeight=False)
    except Exception:
        word_freq = Counter(re.findall(r"[\u4e00-\u9fff]+", text))
        return [word for word, _ in word_freq.most_common(top_k) if len(word) > 1]


def _append_keywords(content: str, keywords: list[str]) -> str:
    return f"{content}\n關鍵字：{', '.join(keywords)}" if keywords else content


def _record_document(item: dict[str, Any]) -> Document | None:
    builders = {
        "faq": _faq_document,
        "paragraph": _paragraph_document,
        "entity": _entity_document,
    }
    builder = builders.get(item.get("type", ""))
    return builder(item) if builder else None


def _faq_document(item: dict[str, Any]) -> Document | None:
    question = item.get("question", "").strip()
    answer = item.get("answer", "").strip()
    if not question or not answer:
        return None

    keywords = extract_keywords(f"{question} {answer}")
    return Document(
        page_content=_append_keywords(f"問題：{question}\n答案：{answer}", keywords),
        metadata={
            "source": "faq",
            "id": item.get("id", ""),
            "type": "faq",
            "question": question,
            "answer": answer,
            "tags": item.get("tags", []),
            "keywords": keywords,
        },
    )


def _paragraph_document(item: dict[str, Any]) -> Document | None:
    text = item.get("text", "").strip()
    if not text:
        return None

    path = item.get("path", "未分類")
    keywords = extract_keywords(text)
    return Document(
        page_content=_append_keywords(f"分類：{path}\n內容：{text}", keywords),
        metadata={
            "source": "paragraph",
            "id": item.get("id", ""),
            "path": path,
            "type": "paragraph",
            "keywords": keywords,
        },
    )


def _entity_document(item: dict[str, Any]) -> Document:
    entity_type = item.get("entity_type", "")
    describers = {
        "membership_fee": _membership_fee_lines,
        "contact": _contact_lines,
        "course_schedule": _course_schedule_lines,
    }
    lines = [f"實體類型：{entity_type}", f"名稱：{item.get('name', '')}"]
    if describe := describers.get(entity_type):
        lines.extend(describe(item))

    content = "\n".join(lines)
    return Document(
        page_content=content,
        metadata={
            "source": "entity",
            "id": item.get("id", ""),
            "type": "entity",
            "entity_type": entity_type,
            "keywords": extract_keywords(content),
        },
    )


def _membership_fee_lines(item: dict[str, Any]) -> Iterator[str]:
    if plans := item.get("plans"):
        yield from _plan_lines(plans)
    else:
        yield from _legacy_fee_lines(item.get("fees", {}))

    for label, key in (
        ("退費政策", "refund_policy"),
        ("獎勵政策", "reward_policy"),
        ("備註", "notes"),
    ):
        if item.get(key):
            yield f"{label}：{item[key]}"

    if payment := item.get("payment"):
        yield "繳費資訊：" + "、".join(
            str(value) for value in payment.values() if value
        )

    # Common query terms that improve keyword recall.
    yield "繳費 報名 加入社團 收費 費用"


def _plan_lines(plans: dict[str, dict[str, Any]]) -> Iterator[str]:
    for name, plan in plans.items():
        yield (
            f"社費方案：{name} ${plan.get('amount', '')}，"
            f"期間：{plan.get('duration', '')}"
        )
        if benefits := plan.get("benefits"):
            yield f"方案權益：{'、'.join(benefits)}"


def _legacy_fee_lines(fees: dict[str, Any]) -> Iterator[str]:
    yield f"社費 學期費用 {fees.get('semester_fee', '')}元"
    yield f"社費 學年費用 {fees.get('year_fee', {}).get('amount', '')}元"
    yield f"社費 終身費用 {fees.get('lifetime_fee', '')}元"


def _contact_lines(item: dict[str, Any]) -> Iterator[str]:
    yield f"聯絡方式 email 信箱：{', '.join(item.get('emails', []))}"
    yield f"社群 連結 網站：{', '.join(item.get('urls', []))}"
    yield "聯繫 聯絡 contact 找到 聯繫方式"


def _course_schedule_lines(item: dict[str, Any]) -> Iterator[str]:
    if schedule := item.get("schedule"):
        yield f"課程安排：{schedule}"
    yield "社課時間 上課時間 星期四 週四 晚上 7點 9點"
    yield "時間 schedule 課程安排 什麼時候 幾點"


def _markdown_documents(md_content: str) -> Iterator[Document]:
    for index, raw_section in enumerate(re.split(r"\n(?=#{1,3}\s)", md_content)):
        section = raw_section.strip()
        if not section:
            continue

        title = re.sub(r"^#{1,3}\s*", "", section.split("\n", 1)[0]).strip()
        if len(raw_section) <= _MAX_SECTION_LENGTH:
            yield _markdown_document(section, title, str(index), "markdown_section")
            continue

        for chunk_index, chunk in enumerate(_SECTION_SPLITTER.split_text(raw_section)):
            if chunk.strip():
                yield _markdown_document(
                    chunk.strip(), title, f"{index}_{chunk_index}", "markdown_chunk"
                )


def _markdown_document(
    text: str, title: str, chunk_id: str, content_type: str
) -> Document:
    keywords = extract_keywords(text)
    return Document(
        page_content=_append_keywords(f"章節：{title}\n內容：{text}", keywords),
        metadata={
            "source": "markdown",
            "section_title": title,
            "chunk_id": chunk_id,
            "type": content_type,
            "keywords": keywords,
        },
    )
