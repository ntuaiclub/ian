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

import json

import pytest

from ian.infrastructure.rag import vector_store


class FakeStore:
    def __init__(self, error: Exception | None = None):
        self.error = error

    def save_local(self, folder: str) -> None:
        (vector_store.FAISS_INDEX_DIR / "index.faiss").write_text("new")
        if self.error:
            raise self.error


@pytest.fixture
def cache_dir(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    monkeypatch.setattr(vector_store, "FAISS_INDEX_DIR", cache / "faiss_index")
    monkeypatch.setattr(vector_store, "FAISS_HASH_FILE", cache / "hash.txt")
    return cache


def _load_with_stubbed_faiss(monkeypatch, source_hash):
    cached = object()
    monkeypatch.setattr(
        vector_store.FAISS, "load_local", lambda *args, **kwargs: cached
    )
    return vector_store.load_cached_store(source_hash, None) is cached


def test_save_store_makes_cache_loadable_for_its_sources_only(monkeypatch, cache_dir):
    vector_store.save_store(FakeStore(), "hash-a")

    assert _load_with_stubbed_faiss(monkeypatch, "hash-a")
    assert not _load_with_stubbed_faiss(monkeypatch, "hash-b")


def test_failed_save_invalidates_old_and_new_cache(monkeypatch, cache_dir, capsys):
    vector_store.save_store(FakeStore(), "hash-a")
    capsys.readouterr()

    vector_store.save_store(FakeStore(OSError("disk full")), "hash-b")

    entry = json.loads(capsys.readouterr().err)
    assert entry["event"] == "operation_failed"
    assert entry["operation"] == "save_faiss_cache"
    assert not _load_with_stubbed_faiss(monkeypatch, "hash-a")
    assert not _load_with_stubbed_faiss(monkeypatch, "hash-b")


def test_failed_hash_write_is_logged_and_leaves_cache_unused(
    monkeypatch, cache_dir, capsys
):
    # A directory in place of the hash file makes updating it fail.
    vector_store.FAISS_HASH_FILE.mkdir(parents=True)

    vector_store.save_store(FakeStore(), "hash-a")

    assert json.loads(capsys.readouterr().err)["event"] == "operation_failed"
    assert not _load_with_stubbed_faiss(monkeypatch, "hash-a")
