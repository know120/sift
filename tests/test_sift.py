"""Comprehensive tests for Sift extractors, database, hybrid search, cloud fallback, and API."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sift.db import Database
from sift.embeddings import EmbeddingEngine
from sift.extractors import chunk_text, extract_file, tokenize_identifier
from sift.platform_utils import browse_directory, list_roots
from sift.sample_data import create_sample_workspace
from sift.search import parse_natural_query, run_search
from sift.server import create_app


@pytest.fixture()
def sample_env(tmp_path: Path):
    workspace = create_sample_workspace(tmp_path / "workspace")
    db = Database(db_path=tmp_path / "test.db")
    emb = EmbeddingEngine(enabled=False)
    from sift.indexer import Indexer

    indexer = Indexer(db=db, embeddings=emb)
    folder = db.add_folder(str(workspace), label="Test Workspace")
    counts = indexer.index_folder_sync(int(folder["id"]))
    yield workspace, db, emb, indexer, folder, counts
    db.close()


def test_tokenize_and_chunk():
    assert tokenize_identifier("myProject/userAuth_Handler.py") == "my Project user Auth Handler py"
    long_text = "\n\n".join(f"Paragraph {i}: detailed architecture notes about search." for i in range(40))
    chunks = chunk_text(long_text, chunk_size=300, overlap=50)
    assert len(chunks) > 2
    assert all(len(c) > 0 for c in chunks)


def test_parse_natural_query_hints():
    parsed = parse_natural_query("find my acme invoice pdf from 2026")
    assert "acme" in parsed["tokens"]
    assert "invoice" in parsed["tokens"]
    assert "document" in parsed["inferred_buckets"]
    assert ".pdf" in parsed["inferred_exts"]
    assert parsed["inferred_year"] == 2026
    assert "receipt" in parsed["synonyms"]


def test_indexing_extracts_all_formats(sample_env):
    workspace, db, emb, indexer, folder, counts = sample_env
    assert counts["indexed"] >= 10
    stats = db.get_stats()
    assert stats["total_files"] >= 10
    assert stats["buckets"]["document"] >= 3  # pdf, docx, xlsx, pptx
    assert stats["buckets"]["text_code"] >= 4  # md, txt, py, sql, csv
    assert stats["buckets"]["image"] == 3      # 2 png screenshots + 1 jpg sunset

    # Incremental second pass skips unchanged files
    counts2 = indexer.index_folder_sync(int(folder["id"]))
    assert counts2["indexed"] == 0
    assert counts2["skipped"] == stats["total_files"]


def test_description_search_across_types(sample_env):
    _, db, emb, _, _, _ = sample_env

    # PDF invoice search
    res = run_search(db, emb, query="invoice pdf from acme with gst tax")
    assert res["total"] >= 1
    assert res["results"][0]["name"] == "invoice_acme_2026_03.pdf"

    # Python code search
    res = run_search(db, emb, query="python jwt token auth middleware")
    assert res["total"] >= 1
    assert res["results"][0]["name"] == "jwt_auth_middleware.py"

    # Image visual metadata search (blue + chart + screenshot)
    res = run_search(db, emb, query="blue revenue chart screenshot")
    assert res["total"] >= 1
    assert res["results"][0]["name"] == "revenue_chart_screenshot.png"

    # DOCX NDA search
    res = run_search(db, emb, query="vendor security nda agreement")
    assert res["total"] >= 1
    assert res["results"][0]["name"] == "vendor_security_nda.docx"

    # Synonym match ("bill" -> invoice)
    res = run_search(db, emb, query="northwind bill")
    assert any(r["name"] == "invoice_acme_2026_03.pdf" for r in res["results"])

    # Bucket filter
    res = run_search(db, emb, query="revenue", bucket="image")
    assert all(r["category"] == "image" for r in res["results"])


def test_deleted_file_cleanup(sample_env):
    workspace, db, emb, indexer, folder, _ = sample_env
    target = workspace / "notes" / "kyoto_spring_trip.txt"
    target.unlink()
    counts = indexer.index_folder_sync(int(folder["id"]))
    assert counts["removed"] == 1
    res = run_search(db, emb, query="kyoto bamboo grove")
    assert res["total"] == 0


def test_cloud_rerank_and_graceful_fallback(sample_env):
    _, db, emb, _, _, _ = sample_env
    db.update_settings({
        "search_mode": "hybrid_cloud",
        "cloud_provider": "gemini",
        "gemini_api_key": "fake-test-key",
    })

    # When cloud call fails, search seamlessly falls back to local hybrid with a note
    with patch("sift.search.expand_query_with_cloud", side_effect=RuntimeError("network offline")), \
         patch("sift.search.rerank_results_with_cloud", side_effect=RuntimeError("network offline")):
        res = run_search(db, emb, query="kyoto trip itinerary")
        assert res["total"] >= 1
        assert res["results"][0]["name"] == "kyoto_spring_trip.txt"
        assert res["cloud_used"] is False
        assert len(res["notes"]) >= 1

    # When cloud rerank succeeds, AI reason and Cloud AI tag are attached
    files = db.list_files_for_search()
    target_id = next(f["id"] for f in files if f["name"] == "billing_schema.sql")
    with patch("sift.search.expand_query_with_cloud", return_value={"keywords": ["invoices", "sql"], "category": ""}), \
         patch("sift.search.rerank_results_with_cloud", return_value=[{"id": target_id, "relevance": 96, "reason": "Defines SQL invoices table"}]):
        res = run_search(db, emb, query="database invoices")
        assert res["cloud_used"] is True
        assert res["results"][0]["id"] == target_id
        assert res["results"][0]["match_note"] == "Defines SQL invoices table"
        assert "Cloud AI" in res["results"][0]["reasons"]


def test_cross_platform_fs_browse(tmp_path: Path):
    (tmp_path / "sub_a").mkdir()
    (tmp_path / "sub_b").mkdir()
    roots = list_roots()
    assert len(roots) >= 1
    info = browse_directory(str(tmp_path))
    names = [d["name"] for d in info["directories"]]
    assert names == ["sub_a", "sub_b"]


def test_fastapi_endpoints_end_to_end(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SIFT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(db_path=tmp_path / "api.db", start_services=False)
    client = TestClient(app)

    # Home HTML serves cleanly
    r = client.get("/")
    assert r.status_code == 200
    assert "Sift" in r.text

    # Initial status
    st = client.get("/api/status").json()
    assert st["stats"]["total_files"] == 0

    # Load sample workspace via API
    r = client.post("/api/folders/sample")
    assert r.status_code == 200
    assert r.json()["counts"]["indexed"] >= 10

    # Search API
    sr = client.get("/api/search", params={"q": "blue revenue chart screenshot"})
    assert sr.status_code == 200
    data = sr.json()
    assert data["total"] >= 1
    hit = data["results"][0]
    assert hit["name"] == "revenue_chart_screenshot.png"

    # File preview & thumbnail endpoints
    det = client.get(f"/api/files/{hit['id']}")
    assert det.status_code == 200
    assert det.json()["metadata"]["width"] == 1280

    thumb = client.get(f"/api/files/{hit['id']}/thumbnail")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"].startswith("image/jpeg")

    # Settings API masks API keys
    put = client.put("/api/settings", json={"cloud_provider": "gemini", "gemini_api_key": "secret-123456"})
    assert put.status_code == 200
    masked = put.json()["settings"]["gemini_api_key"]
    assert masked == "••••3456"
    assert "secret-123456" not in masked

    # Sending masked placeholder back does not overwrite real key
    client.put("/api/settings", json={"gemini_api_key": masked})
    raw_settings = app.state.db.get_settings()
    assert raw_settings["gemini_api_key"] == "secret-123456"
