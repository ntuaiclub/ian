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

"""Merging of keyword and semantic search results."""

from collections.abc import Sequence

from langchain_core.documents import Document


def _normalize_scores(
    results: Sequence[tuple[Document, float]],
) -> list[tuple[Document, float]]:
    """Scale scores to 0-1; identical scores all become 0.5."""
    if not results:
        return []

    scores = [score for _, score in results]
    low, high = min(scores), max(scores)
    if high == low:
        return [(doc, 0.5) for doc, _ in results]
    return [(doc, (score - low) / (high - low)) for doc, score in results]


def _document_key(doc: Document) -> str:
    return doc.metadata.get("id", str(hash(doc.page_content)))


def merge_results(
    bm25_results: Sequence[tuple[Document, float]],
    semantic_results: Sequence[tuple[Document, float]],
    *,
    top_k: int,
    alpha: float,
) -> list[tuple[Document, float, str]]:
    """Rank documents by weighted score, where alpha is the BM25 share.

    Semantic scores are distances, so lower is better.
    """
    bm25 = {
        _document_key(doc): (doc, score)
        for doc, score in _normalize_scores(bm25_results)
    }
    semantic = {
        _document_key(doc): (doc, 1 - distance)
        for doc, distance in _normalize_scores(semantic_results)
    }

    merged = []
    for key in bm25 | semantic:
        doc, bm25_score = bm25.get(key, (None, 0))
        semantic_doc, semantic_score = semantic.get(key, (None, 0))
        methods = [
            name
            for name, results in (("BM25", bm25), ("Semantic", semantic))
            if key in results
        ]
        merged.append((
            doc or semantic_doc,
            alpha * bm25_score + (1 - alpha) * semantic_score,
            "+".join(methods),
        ))

    merged.sort(key=lambda item: item[1], reverse=True)
    return merged[:top_k]
