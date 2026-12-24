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

import hashlib
import json
from unittest.mock import Mock

import pytest
from langchain_core.documents import Document

from ian.infrastructure.rag import bm25, documents as rag_documents, runtime as rag
from ian.infrastructure.rag import sources, vector_store
from ian.infrastructure.rag.ranking import merge_results


def test_simple_bm25_scores_matching_document_higher():
    index = bm25.SimpleBM25([["ai", "course"], ["member", "fee"]])

    scores = index.get_scores(["ai"])

    assert scores[0] > scores[1]


def test_load_jsonl_data_reads_valid_nonempty_lines(tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"type": "faq", "id": "faq-1"}\n\n'
        '{"type": "paragraph", "id": "paragraph-1"}\n',
        encoding="utf-8",
    )

    assert sources.load_jsonl_data(source) == [
        {"type": "faq", "id": "faq-1"},
        {"type": "paragraph", "id": "paragraph-1"},
    ]


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        pytest.param("missing.jsonl", None, id="missing-file"),
        pytest.param("malformed.jsonl", "not-json\n", id="malformed-content"),
    ],
)
def test_load_jsonl_data_returns_empty_for_unreadable_sources(
    tmp_path, filename, content
):
    source = tmp_path / filename
    if content is not None:
        source.write_text(content, encoding="utf-8")

    assert sources.load_jsonl_data(source) == []


def test_load_jsonl_data_keeps_records_before_a_malformed_line(tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text('{"id": "valid"}\nnot-json\n{"id": "later"}\n', encoding="utf-8")

    assert sources.load_jsonl_data(source) == [{"id": "valid"}]


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("# NTUAI\n\nWelcome", "# NTUAI\n\nWelcome", id="valid-file"),
        pytest.param(None, "", id="missing-file"),
    ],
)
def test_load_markdown_data_handles_valid_and_missing_files(
    tmp_path, content, expected
):
    source = tmp_path / "source.md"
    if content is not None:
        source.write_text(content, encoding="utf-8")

    assert sources.load_markdown_data(source) == expected


@pytest.mark.parametrize(
    ("item", "expected_type", "expected_parts"),
    [
        pytest.param(
            {
                "type": "faq",
                "id": "faq-1",
                "question": "How to join?",
                "answer": "Complete the form.",
                "tags": ["membership"],
            },
            "faq",
            ("問題：How to join?", "答案：Complete the form.", "關鍵字：keyword"),
            id="faq",
        ),
        pytest.param(
            {
                "type": "paragraph",
                "id": "paragraph-1",
                "path": "About / Mission",
                "text": "Learn and build together.",
            },
            "paragraph",
            ("分類：About / Mission", "內容：Learn and build together."),
            id="paragraph",
        ),
        pytest.param(
            {
                "type": "entity",
                "id": "entity-1",
                "entity_type": "contact",
                "name": "NTUAI",
                "emails": ["club@example.test"],
                "urls": ["https://example.test"],
            },
            "entity",
            (
                "實體類型：contact",
                "名稱：NTUAI",
                "club@example.test",
                "https://example.test",
            ),
            id="entity",
        ),
        pytest.param(
            {
                "type": "entity",
                "id": "membership-1",
                "entity_type": "membership_fee",
                "name": "社費政策",
                "plans": {
                    "動手實踐者": {
                        "amount": 3000,
                        "duration": "一個學期",
                        "benefits": ["技術課程"],
                    }
                },
                "refund_policy": "30 天內可退費",
                "payment": {"bank_account": "000123"},
            },
            "entity",
            (
                "社費方案：動手實踐者 $3000",
                "方案權益：技術課程",
                "退費政策：30 天內可退費",
                "繳費資訊：000123",
            ),
            id="membership-entity",
        ),
        pytest.param(
            {
                "type": "entity",
                "id": "schedule-1",
                "entity_type": "course_schedule",
                "name": "社課時間",
                "schedule": "星期四晚上 7 點到 9 點",
            },
            "entity",
            ("課程安排：星期四晚上 7 點到 9 點",),
            id="schedule-entity",
        ),
    ],
)
def test_create_enhanced_documents_maps_jsonl_types(
    monkeypatch, item, expected_type, expected_parts
):
    monkeypatch.setattr(rag_documents, "extract_keywords", lambda _text: ["keyword"])

    documents = rag_documents.create_enhanced_documents([item], "")

    assert len(documents) == 1
    assert documents[0].metadata["type"] == expected_type
    assert documents[0].metadata["id"] == item["id"]
    assert all(part in documents[0].page_content for part in expected_parts)


def test_create_enhanced_documents_maps_markdown_sections(monkeypatch):
    monkeypatch.setattr(rag_documents, "extract_keywords", lambda _text: ["keyword"])

    documents = rag_documents.create_enhanced_documents(
        [], "# Introduction\nWelcome\n## Events\nWeekly talks"
    )

    assert [document.metadata["section_title"] for document in documents] == [
        "Introduction",
        "Events",
    ]
    assert all(
        document.metadata["type"] == "markdown_section" for document in documents
    )
    assert "內容：## Events\nWeekly talks" in documents[1].page_content


def _document(document_id: str, content: str) -> Document:
    return Document(page_content=content, metadata={"id": document_id})


def test_build_bm25_index_and_search_rank_matching_documents(monkeypatch):
    source_documents = [
        _document("course", "ai course workshop"),
        _document("membership", "member fee payment"),
        _document("community", "club community"),
    ]
    monkeypatch.setattr(bm25.jieba, "cut", lambda text: text.split())

    results = bm25.BM25Index(source_documents).search("member fee", top_k=2)

    assert results[0][0].metadata["id"] == "membership"
    assert results[0][1] > results[1][1]
    assert len(results) == 2


@pytest.mark.parametrize("query", ["", "a"])
def test_bm25_search_returns_empty_without_searchable_query(monkeypatch, query):
    monkeypatch.setattr(bm25.jieba, "cut", lambda text: text.split())

    assert bm25.BM25Index([_document("course", "course")]).search(query) == []


def test_tokenize_drops_whitespace_and_single_characters(monkeypatch):
    monkeypatch.setattr(bm25.jieba, "cut", lambda _text: ["社費", " ", "a", " ai "])

    assert bm25.tokenize("unused") == ["社費", "ai"]


def test_merge_results_combines_and_ranks_bm25_and_semantic_results():
    bm25_first = _document("bm25-first", "keyword match")
    semantic_first = _document("semantic-first", "meaning match")
    shared = _document("shared", "both match")

    results = merge_results(
        [(bm25_first, 10.0), (shared, 5.0), (semantic_first, 0.0)],
        [(semantic_first, 0.0), (shared, 0.5), (bm25_first, 1.0)],
        top_k=2,
        alpha=0.25,
    )

    assert [document.metadata["id"] for document, _score, _methods in results] == [
        "semantic-first",
        "shared",
    ]
    assert all(methods == "BM25+Semantic" for _document, _score, methods in results)
    assert results[0][1] > results[1][1]


def test_merge_results_labels_documents_found_by_one_method():
    keyword, semantic = _document("keyword", "keyword"), _document("semantic", "semantic")

    results = merge_results([(keyword, 3.0)], [(semantic, 0.2)], top_k=5, alpha=0.6)

    assert results == [(keyword, 0.3, "BM25"), (semantic, 0.2, "Semantic")]


def test_hybrid_search_returns_empty_before_initialization(monkeypatch):
    monkeypatch.setattr(rag, "vector_store", None)
    monkeypatch.setattr(rag, "bm25_index", None)

    assert rag.is_initialized() is False
    assert rag.hybrid_search("query") == []


@pytest.mark.parametrize(
    ("jsonl_content", "markdown_content"),
    [
        pytest.param(b"jsonl", b"markdown", id="both-files"),
        pytest.param(b"jsonl", None, id="missing-markdown"),
        pytest.param(None, b"markdown", id="missing-jsonl"),
        pytest.param(None, None, id="both-missing"),
    ],
)
def test_compute_source_hash_uses_existing_files_only(
    tmp_path, jsonl_content, markdown_content
):
    jsonl_path = tmp_path / "source.jsonl"
    markdown_path = tmp_path / "source.md"
    if jsonl_content is not None:
        jsonl_path.write_bytes(jsonl_content)
    if markdown_content is not None:
        markdown_path.write_bytes(markdown_content)

    result = sources.compute_source_hash(jsonl_path, markdown_path)

    expected_content = (jsonl_content or b"") + (markdown_content or b"")
    assert result == hashlib.md5(expected_content).hexdigest()


def _stub_rag_initialization(monkeypatch, tmp_path, documents):
    """Stub models and FAISS while keeping the real cache-selection flow."""
    monkeypatch.setattr(rag, "vector_store", None)
    monkeypatch.setattr(rag, "bm25_index", None)
    monkeypatch.setattr(rag, "JSONL_SOURCE", tmp_path / "source.jsonl")
    monkeypatch.setattr(rag, "MARKDOWN_SOURCE", tmp_path / "source.md")
    monkeypatch.setattr(rag, "load_jsonl_data", lambda _path: [])
    monkeypatch.setattr(rag, "load_markdown_data", lambda _path: "")
    monkeypatch.setattr(rag, "create_enhanced_documents", lambda *_args: documents)
    monkeypatch.setattr(rag, "move_store_to_gpu", lambda _store: None)
    monkeypatch.setattr(rag.jieba, "initialize", lambda: None)
    monkeypatch.setattr(rag, "HuggingFaceEmbeddings", lambda **_kwargs: object())
    monkeypatch.setattr(vector_store, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(vector_store, "FAISS_INDEX_DIR", tmp_path / "faiss_index")
    monkeypatch.setattr(vector_store, "FAISS_HASH_FILE", tmp_path / "hash.txt")

    built = Mock()
    monkeypatch.setattr(vector_store.FAISS, "load_local", Mock(return_value=built))
    monkeypatch.setattr(vector_store.FAISS, "from_documents", Mock(return_value=built))
    return built


def test_initialize_rag_system_rebuilds_then_reuses_cache(monkeypatch, tmp_path, capsys):
    store = _stub_rag_initialization(
        monkeypatch, tmp_path, [_document("cached", "cached document")]
    )

    for expected_source in ("rebuilt", "cache"):
        assert rag.initialize_rag_system() is True
        assert rag.is_initialized()
        assert rag.vector_store is store

        entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
        assert entries[0]["event"] == "job_started"
        assert entries[-1]["event"] == "job_completed"
        assert entries[-1]["source"] == expected_source
        assert entries[-1]["document_count"] == 1

    store.save_local.assert_called_once()
    vector_store.FAISS.from_documents.assert_called_once()


def test_initialize_rag_system_fails_without_documents(monkeypatch, tmp_path, capsys):
    _stub_rag_initialization(monkeypatch, tmp_path, [])

    assert rag.initialize_rag_system() is False
    assert not rag.is_initialized()

    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert entries[-1]["event"] == "job_failed"
    assert entries[-1]["reason"] == "no_documents"


@pytest.mark.parametrize("stage", ["tokenizer", "embedding_model"])
def test_initialize_rag_system_logs_initialization_failure_without_private_data(
    monkeypatch, capsys, stage
):
    tokenizer = Mock(
        side_effect=RuntimeError("private tokenizer detail") if stage == "tokenizer" else None
    )
    embeddings = Mock(side_effect=RuntimeError("private model detail"))
    monkeypatch.setattr(rag.jieba, "initialize", tokenizer)
    monkeypatch.setattr(rag, "HuggingFaceEmbeddings", embeddings)

    assert rag.initialize_rag_system() is False

    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert entries[-1]["event"] == "job_failed"
    assert entries[-1]["stage"] == stage
    assert entries[-1]["error_type"] == "RuntimeError"
    assert "private" not in json.dumps(entries)
    if stage == "tokenizer":
        embeddings.assert_not_called()
