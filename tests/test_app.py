from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Point DB to a clean temp file before importing app
_TMP_DIR = tempfile.mkdtemp(prefix="docpulse_test_")
os.environ["DOCPULSE_DB_PATH"] = str(Path(_TMP_DIR) / "test_docpulse.db")
os.environ["DEMO_MODE"] = "false"

from app import db  # noqa: E402
from app.main import app  # noqa: E402
from app.security import MAX_UPLOAD_BYTES, RateLimiter, general_limiter, sanitize_filename, write_limiter  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    general_limiter.reset()
    write_limiter.reset()
    db.init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_health_and_security_headers(client: TestClient):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["document_count"] >= 3

    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]


def test_seeded_demo_documents_present(client: TestClient):
    resp = client.get("/api/documents")
    assert resp.status_code == 200
    docs = resp.json()
    assert len(docs) >= 3
    titles = [d["title"] for d in docs]
    assert any("Hybrid RAG" in t for t in titles)
    assert any("Security Whitepaper" in t for t in titles)
    assert any("Product Metrics" in t for t in titles)


def test_ingest_text_and_ask_citations(client: TestClient):
    payload = {
        "title": "Distributed Caching Study",
        "source_label": "Engineering Note",
        "content": (
            "Redis cluster partitioning reduces p99 tail latency from 48ms to 6.2ms under peak load. "
            "Write-through caching ensures strong consistency between the primary PostgreSQL store and edge nodes. "
            "However, cache stampedes during cold starts are mitigated using probabilistic early expiration."
        ),
    }
    resp = client.post("/api/ingest/text", json=payload)
    assert resp.status_code == 201
    doc = resp.json()
    assert doc["title"] == "Distributed Caching Study"
    assert doc["chunk_count"] >= 1
    assert len(doc["takeaways"]) >= 1

    ask_resp = client.post(
        "/api/ask",
        json={"document_id": doc["id"], "question": "How are cache stampedes mitigated?"},
    )
    assert ask_resp.status_code == 200
    qa = ask_resp.json()
    assert "[Chunk 1]" in qa["answer"]
    assert len(qa["citations"]) >= 1
    assert qa["confidence"] > 0


def test_ingest_txt_and_markdown_export(client: TestClient):
    content = (
        b"# Observability Playbook\n\n"
        b"OpenTelemetry traces correlate gateway latency with downstream SQLite lock contention. "
        b"Structured JSON logs include trace_id and request_duration_ms for every API call."
    )
    resp = client.post(
        "/api/ingest/file",
        files={"file": ("playbook.md", content, "text/markdown")},
    )
    assert resp.status_code == 201
    doc = resp.json()

    export_resp = client.get(f"/api/documents/{doc['id']}/export?format=markdown")
    assert export_resp.status_code == 200
    assert "text/markdown" in export_resp.headers["content-type"]
    assert "# Playbook" in export_resp.text
    assert "## Executive Summary" in export_resp.text


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/article",
        "https://localhost/admin",
        "https://127.0.0.1/secret",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/internal",
        "https://192.168.1.50/router",
        "https://172.16.0.10/db",
        "https://user:pass@example.com/private",
        "https://example.com:8443/custom-port",
    ],
)
def test_ssrf_blocks_dangerous_urls(client: TestClient, bad_url: str):
    resp = client.post("/api/ingest/url", json={"url": bad_url})
    assert resp.status_code == 400


def test_upload_rejects_oversized_and_bad_extensions(client: TestClient):
    bad_ext = client.post(
        "/api/ingest/file",
        files={"file": ("payload.exe", b"MZ\x90\x00", "application/octet-stream")},
    )
    assert bad_ext.status_code == 422

    oversized = client.post(
        "/api/ingest/file",
        files={"file": ("huge.txt", b"a" * (MAX_UPLOAD_BYTES + 10), "text/plain")},
    )
    assert oversized.status_code == 413


def test_malformed_pdf_returns_422(client: TestClient):
    resp = client.post(
        "/api/ingest/file",
        files={"file": ("broken.pdf", b"%PDF-1.4\nnot-a-valid-pdf-body", "application/pdf")},
    )
    assert resp.status_code == 422


def test_filename_sanitization_prevents_path_traversal():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("..\\..\\secret<script>.pdf") == "secret_script_.pdf"
    assert sanitize_filename(".hidden") == "hidden"


def test_xss_payload_stored_and_returned_safely(client: TestClient):
    xss_text = "<script>alert('xss')</script> Zero trust architecture blocks inline script execution in browsers."
    resp = client.post(
        "/api/ingest/text",
        json={"title": "<img src=x onerror=alert(1)>", "content": xss_text},
    )
    assert resp.status_code == 201
    doc = resp.json()
    # API returns raw JSON data; frontend renders strictly with textContent (verified in static/app.js)
    assert doc["title"] == "<img src=x onerror=alert(1)>"
    app_js = Path("static/app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in app_js
    assert "outerHTML" not in app_js


def test_demo_mode_protects_sample_documents(client: TestClient, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    del_resp = client.delete("/api/documents/demo_arch_brief")
    assert del_resp.status_code == 403
    assert "DEMO_MODE" in del_resp.json()["detail"]


def test_delete_user_document_works(client: TestClient):
    create = client.post(
        "/api/ingest/text",
        json={
            "title": "Temporary Research Note",
            "content": "This temporary note tests document creation and deletion lifecycle in SQLite.",
        },
    )
    assert create.status_code == 201
    doc_id = create.json()["id"]

    delete = client.delete(f"/api/documents/{doc_id}")
    assert delete.status_code == 200
    assert delete.json()["deleted"] is True

    get_deleted = client.get(f"/api/documents/{doc_id}")
    assert get_deleted.status_code == 404


def test_rate_limiter_enforces_429():
    limiter = RateLimiter(max_requests=3, window_seconds=60)
    assert limiter.check("1.2.3.4")[0] is True
    assert limiter.check("1.2.3.4")[0] is True
    assert limiter.check("1.2.3.4")[0] is True
    allowed, retry_after = limiter.check("1.2.3.4")
    assert allowed is False
    assert retry_after >= 1
