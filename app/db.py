from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

from app.extractor import ExtractedDocument, extract_from_text
from app.models import ChunkOut, Citation, DocumentDetail, DocumentSummary, QAHistoryItem

_DB_LOCK = threading.Lock()
_INITIALIZED_DB: Optional[str] = None


def resolve_db_path() -> str:
    """Resolve writable SQLite path, falling back to /tmp/docpulse.db on serverless."""
    env_path = os.getenv("DOCPULSE_DB_PATH", "").strip()
    if env_path:
        return env_path

    # Vercel sets VERCEL=1 and mounts /var/task as read-only
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        return "/tmp/docpulse.db"

    local_path = Path("docpulse.db")
    if os.access(".", os.W_OK):
        return str(local_path)
    return "/tmp/docpulse.db"


DB_PATH = resolve_db_path()


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    global _INITIALIZED_DB
    if _INITIALIZED_DB == DB_PATH:
        return
    with _DB_LOCK:
        if _INITIALIZED_DB == DB_PATH:
            return
        with get_conn() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_ref TEXT NOT NULL,
                    word_count INTEGER NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL,
                    takeaways_json TEXT NOT NULL,
                    suggested_questions_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    page_or_section TEXT NOT NULL,
                    word_count INTEGER NOT NULL,
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_chunks_doc_idx
                    ON chunks(document_id, chunk_index);

                CREATE TABLE IF NOT EXISTS qa_history (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    citations_json TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    engine TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_qa_doc_created
                    ON qa_history(document_id, created_at);
                """
            )
            conn.commit()
            count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            if count == 0:
                _seed_demo_documents(conn)
        _INITIALIZED_DB = DB_PATH


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _insert_extracted_doc(
    conn: sqlite3.Connection,
    doc: ExtractedDocument,
    is_demo: bool = False,
    doc_id: Optional[str] = None,
) -> str:
    new_id = doc_id or f"doc_{uuid.uuid4().hex[:12]}"
    created_at = _utc_now()

    conn.execute(
        """
        INSERT INTO documents (
            id, title, source_type, source_ref, word_count, chunk_count,
            is_demo, summary, takeaways_json, suggested_questions_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_id,
            doc.title,
            doc.source_type,
            doc.source_ref,
            doc.word_count,
            len(doc.chunks),
            1 if is_demo else 0,
            doc.summary,
            json.dumps(doc.takeaways),
            json.dumps(doc.suggested_questions),
            created_at,
        ),
    )

    for ch in doc.chunks:
        chunk_id = f"chk_{new_id}_{ch.chunk_index}"
        conn.execute(
            """
            INSERT INTO chunks (id, document_id, chunk_index, content, page_or_section, word_count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (chunk_id, new_id, ch.chunk_index, ch.content, ch.page_or_section, ch.word_count),
        )

    return new_id


def save_document(doc: ExtractedDocument, is_demo: bool = False) -> DocumentDetail:
    with _DB_LOCK:
        with get_conn() as conn:
            doc_id = _insert_extracted_doc(conn, doc, is_demo=is_demo)
            conn.commit()
    detail = get_document(doc_id)
    assert detail is not None
    return detail


def list_documents() -> List[DocumentSummary]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, title, source_type, source_ref, word_count, chunk_count,
                   is_demo, summary, takeaways_json, suggested_questions_json, created_at
            FROM documents
            ORDER BY is_demo DESC, created_at DESC
            """
        ).fetchall()

    return [
        DocumentSummary(
            id=r["id"],
            title=r["title"],
            source_type=r["source_type"],
            source_ref=r["source_ref"],
            word_count=r["word_count"],
            chunk_count=r["chunk_count"],
            is_demo=bool(r["is_demo"]),
            summary=r["summary"],
            takeaways=json.loads(r["takeaways_json"]),
            suggested_questions=json.loads(r["suggested_questions_json"]),
            created_at=r["created_at"],
        )
        for r in rows
    ]


def get_document(doc_id: str) -> Optional[DocumentDetail]:
    with get_conn() as conn:
        doc_row = conn.execute(
            """
            SELECT id, title, source_type, source_ref, word_count, chunk_count,
                   is_demo, summary, takeaways_json, suggested_questions_json, created_at
            FROM documents WHERE id = ?
            """,
            (doc_id,),
        ).fetchone()
        if not doc_row:
            return None

        chunk_rows = conn.execute(
            """
            SELECT id, chunk_index, content, page_or_section, word_count
            FROM chunks WHERE document_id = ?
            ORDER BY chunk_index ASC
            """,
            (doc_id,),
        ).fetchall()

        qa_rows = conn.execute(
            """
            SELECT id, document_id, question, answer, citations_json, confidence, engine, created_at
            FROM qa_history WHERE document_id = ?
            ORDER BY created_at ASC
            """,
            (doc_id,),
        ).fetchall()

    chunks = [
        ChunkOut(
            id=c["id"],
            chunk_index=c["chunk_index"],
            content=c["content"],
            page_or_section=c["page_or_section"],
            word_count=c["word_count"],
        )
        for c in chunk_rows
    ]

    qa_history = [
        QAHistoryItem(
            id=q["id"],
            document_id=q["document_id"],
            question=q["question"],
            answer=q["answer"],
            citations=[Citation(**cit) for cit in json.loads(q["citations_json"])],
            confidence=q["confidence"],
            engine=q["engine"],
            created_at=q["created_at"],
        )
        for q in qa_rows
    ]

    return DocumentDetail(
        id=doc_row["id"],
        title=doc_row["title"],
        source_type=doc_row["source_type"],
        source_ref=doc_row["source_ref"],
        word_count=doc_row["word_count"],
        chunk_count=doc_row["chunk_count"],
        is_demo=bool(doc_row["is_demo"]),
        summary=doc_row["summary"],
        takeaways=json.loads(doc_row["takeaways_json"]),
        suggested_questions=json.loads(doc_row["suggested_questions_json"]),
        created_at=doc_row["created_at"],
        chunks=chunks,
        qa_history=qa_history,
    )


def save_qa_entry(
    document_id: str,
    question: str,
    answer: str,
    citations: List[Citation],
    confidence: float,
    engine: str,
) -> QAHistoryItem:
    qa_id = f"qa_{uuid.uuid4().hex[:12]}"
    created_at = _utc_now()
    citations_json = json.dumps([c.model_dump() for c in citations])

    with _DB_LOCK:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO qa_history (
                    id, document_id, question, answer, citations_json, confidence, engine, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (qa_id, document_id, question, answer, citations_json, confidence, engine, created_at),
            )
            conn.commit()

    return QAHistoryItem(
        id=qa_id,
        document_id=document_id,
        question=question,
        answer=answer,
        citations=citations,
        confidence=confidence,
        engine=engine,
        created_at=created_at,
    )


def delete_document(doc_id: str) -> bool:
    with _DB_LOCK:
        with get_conn() as conn:
            cur = conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            conn.commit()
            return cur.rowcount > 0


def count_documents() -> int:
    with get_conn() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])


def _seed_demo_documents(conn: sqlite3.Connection) -> None:
    samples = [
        (
            "demo_arch_brief",
            "AI Engineering Architecture Brief: Low-Latency Hybrid RAG",
            "Architecture Brief",
            """1. Executive Overview & Latency Budgets
Production Retrieval-Augmented Generation (RAG) systems must balance answer faithfulness with strict latency budgets. Our reference architecture targets a p95 end-to-end retrieval latency under 180 milliseconds and a total Time-To-First-Token (TTFT) under 650 milliseconds. Rather than relying solely on heavy cross-encoder pipelines at request time, we combine a fast lexical BM25 index with lightweight semantic boundary chunking.

2. Semantic Boundary Chunking Strategy
Naive fixed-character splitting frequently severs clauses mid-sentence, degrading citation accuracy by 24% in internal evaluations. DocPulse partitions source documents at paragraph and sentence boundaries into 160-word windows with a 28-word overlap. Preserving page numbers and section headers alongside each chunk ensures every generated claim maps to a verifiable verbatim passage.

3. Deterministic Grounding & Fallback Resilience
External LLM APIs can experience rate limits, quota exhaustion, or regional outages. By pairing Gemini 2.5 Flash synthesis with a zero-dependency BM25 + extractive sentence-scoring fallback engine, the service guarantees 100% uptime for citation retrieval even when no external API key is provisioned. Every answer returns normalized confidence scores and exact [Chunk N] pointers so engineers can audit claims in one click.

4. Serverless Packaging Constraints
Deploying Python AI workloads on serverless platforms such as Vercel imposes a strict 500 MB uncompressed bundle ceiling and a 4.5 MB request payload limit. Avoiding multi-hundred-megabyte ML runtimes in favor of pure-Python retrieval keeps cold starts under 320 milliseconds and memory footprint below 140 MB.""",
        ),
        (
            "demo_sec_whitepaper",
            "SaaS API Security Whitepaper: Zero-Trust & SSRF Defense",
            "Security Whitepaper",
            """1. Threat Model for Document Ingestion Pipelines
Applications that fetch remote URLs or parse user-uploaded PDFs face elevated exposure to Server-Side Request Forgery (SSRF), parser resource exhaustion, and Stored Cross-Site Scripting (XSS). A defense-in-depth posture validates untrusted input at every trust boundary before data reaches storage or rendering layers.

2. SSRF & DNS Rebinding Controls
To prevent attackers from probing cloud metadata endpoints (169.254.169.254) or internal VPC services (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16), URL ingestion enforces strict HTTPS-only schemes, rejects embedded credentials, and resolves DNS prior to connection. Every resolved IPv4 and IPv6 address is verified to be globally routable, and HTTP redirects are disabled (follow_redirects=False) to block redirect-based bypasses.

3. Upload Limits & PDF Parser Hardening
Uploaded files are capped at 4 MB and restricted to .pdf, .txt, and .md extensions after filename sanitization. PDF extraction rejects encrypted payloads and enforces a 120-page ceiling to mitigate decompression bombs and CPU starvation attacks.

4. Browser Execution & Rate Limiting
All API responses attach strict Content-Security-Policy headers (default-src 'self'), X-Frame-Options: DENY, and X-Content-Type-Options: nosniff. On the client, untrusted document text is rendered exclusively via textContent and DOM element APIs—never innerHTML—eliminating DOM XSS vectors. A sliding-window per-IP rate limiter returns HTTP 429 with Retry-After headers to absorb burst abuse.""",
        ),
        (
            "demo_metrics_report",
            "Startup Product Metrics Report: Q4 PLG Funnel & Retention",
            "Q4 Metrics Report",
            """1. Acquisition & Activation Performance
In Q4, self-serve signups grew 34% quarter-over-quarter to 18,400 new workspaces, driven primarily by developer documentation embeds and shareable research briefs. Workspace activation—defined as ingesting at least two documents and running three cited queries within 48 hours—reached 42.8%, up 6.1 percentage points from Q3.

2. Time-to-Value & Engagement Depth
Median Time-to-Value (TTV) dropped from 9 minutes 20 seconds to 3 minutes 10 seconds after introducing pre-seeded interactive sample workspaces and 1-click starter questions. Power users who click inline citation badges average 4.7x higher 30-day retention compared to users who only read top-level summaries.

3. Revenue Efficiency & Net Dollar Retention
Net Dollar Retention (NDR) across Team and Enterprise cohorts reached 118% in Q4, supported by seat expansion in legal, compliance, and engineering research teams. Blended Customer Acquisition Cost (CAC) payback improved to 7.4 months, while gross margin stabilized at 81.5% due to hybrid lexical caching that cut redundant LLM token spend by 38%.

4. Q1 Strategic Priorities
Key Q1 initiatives focus on reducing onboarding drop-off on mobile viewports, adding Markdown brief exports for team knowledge bases, and expanding automated citation verification benchmarks.""",
        ),
    ]

    for doc_id, title, label, content in samples:
        extracted = extract_from_text(title=title, content=content, source_label=label)
        _insert_extracted_doc(conn, extracted, is_demo=True, doc_id=doc_id)
    conn.commit()
