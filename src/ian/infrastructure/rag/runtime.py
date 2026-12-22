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

"""Process-wide hybrid search state: initialization and querying."""

import time

import jieba
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings

from ian.config import DATA_DIR
from ian.infrastructure.rag.bm25 import BM25Index
from ian.infrastructure.rag.documents import create_enhanced_documents
from ian.infrastructure.rag.ranking import merge_results
from ian.infrastructure.rag.sources import (
    compute_source_hash,
    load_jsonl_data,
    load_markdown_data,
)
from ian.infrastructure.rag.vector_store import (
    load_cached_store,
    move_store_to_gpu,
    save_store,
)
from ian.utils.logging import elapsed_ms, log_event


EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
JSONL_SOURCE = DATA_DIR / "ntuai_recompiled_index.jsonl"
MARKDOWN_SOURCE = DATA_DIR / "ntuai_zh_base.md"

vector_store: FAISS | None = None
bm25_index: BM25Index | None = None


def initialize_rag_system() -> bool:
    """Build both indexes, returning False on any logged failure."""
    global vector_store, bm25_index

    started_at = time.monotonic()
    log_event("job_started", "rag", status="started", job="rag_initialization")

    stage = "tokenizer"
    try:
        jieba.initialize()

        stage = "embedding_model"
        embeddings = HuggingFaceEmbeddings(model_name=EMBEDDING_MODEL)

        stage = "build_index"
        source_hash = compute_source_hash(JSONL_SOURCE, MARKDOWN_SOURCE)
        store = load_cached_store(source_hash, embeddings)
        source = "rebuilt" if store is None else "cache"
        documents = create_enhanced_documents(
            load_jsonl_data(JSONL_SOURCE), load_markdown_data(MARKDOWN_SOURCE)
        )

        if store is None:
            if not documents:
                log_event(
                    "job_failed",
                    "rag",
                    level="warning",
                    status="failure",
                    duration_ms=elapsed_ms(started_at),
                    job="rag_initialization",
                    stage="load_documents",
                    reason="no_documents",
                )
                return False

            store = FAISS.from_documents(documents, embeddings)
            save_store(store, source_hash)

        index = _build_bm25_index(documents)
        move_store_to_gpu(store)
    except Exception as error:
        log_event(
            "job_failed",
            "rag",
            level="error",
            status="error",
            duration_ms=elapsed_ms(started_at),
            job="rag_initialization",
            stage=stage,
            error=error,
        )
        return False

    vector_store, bm25_index = store, index
    log_event(
        "job_completed",
        "rag",
        status="success",
        duration_ms=elapsed_ms(started_at),
        job="rag_initialization",
        source=source,
        document_count=len(documents),
    )
    return True


def _build_bm25_index(documents: list[Document]) -> BM25Index:
    index = BM25Index(documents)
    log_event(
        "operation_completed",
        "rag",
        status="success",
        operation="build_bm25_index",
        document_count=len(documents),
    )
    return index


def is_initialized() -> bool:
    return vector_store is not None and bm25_index is not None


def hybrid_search(
    query: str, top_k: int = 5, alpha: float = 0.6
) -> list[tuple[Document, float, str]]:
    # Each method over-fetches so that merging still yields top_k results.
    candidates = top_k * 2
    return merge_results(
        bm25_index.search(query, candidates) if bm25_index else [],
        vector_store.similarity_search_with_score(query, k=candidates)
        if vector_store
        else [],
        top_k=top_k,
        alpha=alpha,
    )
