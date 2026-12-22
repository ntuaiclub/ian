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

"""BM25 keyword index over tokenized documents."""

from collections import Counter
import math

import jieba
from langchain_core.documents import Document


def tokenize(text: str) -> list[str]:
    """Segment text, dropping whitespace and single-character tokens."""
    return [
        token
        for raw_token in jieba.cut(text)
        if len(token := raw_token.strip()) > 1
    ]


class SimpleBM25:
    def __init__(self, corpus: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.doc_len = [len(doc) for doc in corpus]
        self.avgdl = sum(self.doc_len) / len(corpus) if corpus else 0
        self.doc_freqs = [Counter(doc) for doc in corpus]

        docs_containing = Counter(word for doc in self.doc_freqs for word in doc)
        self.idf = {
            word: math.log(1 + (len(corpus) - count + 0.5) / (count + 0.5))
            for word, count in docs_containing.items()
        }

    def get_scores(self, query: list[str]) -> list[float]:
        return [
            sum(
                self._term_score(word, doc_freq[word], doc_len)
                for word in query
                if word in doc_freq
            )
            for doc_freq, doc_len in zip(self.doc_freqs, self.doc_len)
        ]

    def _term_score(self, word: str, frequency: int, doc_len: int) -> float:
        length_penalty = 1 - self.b + self.b * doc_len / self.avgdl
        return (
            self.idf[word]
            * (frequency * (self.k1 + 1))
            / (frequency + self.k1 * length_penalty)
        )


class BM25Index:
    def __init__(self, documents: list[Document]):
        self.documents = documents
        self._bm25 = SimpleBM25([tokenize(doc.page_content) for doc in documents])

    def search(self, query: str, top_k: int = 10) -> list[tuple[Document, float]]:
        tokens = tokenize(query)
        if not tokens:
            return []

        scored = zip(self.documents, self._bm25.get_scores(tokens))
        return sorted(scored, key=lambda item: item[1], reverse=True)[:top_k]
