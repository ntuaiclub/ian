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

"""On-disk cache and GPU placement for the FAISS vector store."""

from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import Embeddings

from ian.config import CACHE_DIR
from ian.utils.logging import log_event


FAISS_INDEX_DIR = CACHE_DIR / "faiss_index"
FAISS_HASH_FILE = CACHE_DIR / "faiss_source_hash.txt"


def _log_failure(operation: str, error: Exception) -> None:
    log_event(
        "operation_failed",
        "rag",
        level="warning",
        status="failure",
        operation=operation,
        error=error,
    )


def _read_saved_hash() -> str:
    try:
        return FAISS_HASH_FILE.read_text().strip()
    except (OSError, UnicodeError):
        return ""


def load_cached_store(source_hash: str, embeddings: Embeddings) -> FAISS | None:
    """Return the cached store if it matches the current sources."""
    if source_hash != _read_saved_hash() or not FAISS_INDEX_DIR.exists():
        return None

    try:
        store = FAISS.load_local(
            str(FAISS_INDEX_DIR),
            embeddings,
            allow_dangerous_deserialization=True,
        )
    except Exception as error:
        _log_failure("load_faiss_cache", error)
        return None

    log_event(
        "operation_completed",
        "rag",
        status="success",
        operation="load_faiss_cache",
    )
    return store


def save_store(store: FAISS, source_hash: str) -> None:
    """Cache the store; the hash is present only while the index is complete."""
    try:
        FAISS_INDEX_DIR.mkdir(parents=True, exist_ok=True)
        FAISS_HASH_FILE.unlink(missing_ok=True)
        store.save_local(str(FAISS_INDEX_DIR))
        FAISS_HASH_FILE.write_text(source_hash)
    except Exception as error:
        _log_failure("save_faiss_cache", error)
        return

    log_event(
        "operation_completed",
        "rag",
        status="success",
        operation="save_faiss_cache",
    )


def move_store_to_gpu(store: FAISS) -> None:
    """Move the index to the first GPU, staying on CPU when none is usable."""
    try:
        import faiss

        gpu_count = faiss.get_num_gpus()
        if gpu_count > 0:
            store.index = faiss.index_cpu_to_gpu(
                faiss.StandardGpuResources(), 0, store.index
            )

        log_event(
            "operation_completed",
            "rag",
            status="success" if gpu_count > 0 else "cpu_fallback",
            operation="move_faiss_to_gpu",
            gpu_count=gpu_count,
        )
    except Exception as error:
        _log_failure("move_faiss_to_gpu", error)
