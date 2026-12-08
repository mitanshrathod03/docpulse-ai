from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app import db
from app.extractor import extract_from_bytes, extract_from_text, extract_from_url
from app.models import (
    AskRequest,
    AskResponse,
    DocumentDetail,
    DocumentSummary,
    HealthResponse,
    IngestTextRequest,
    IngestURLRequest,
)
from app.rag_engine import answer_question
from app.security import MAX_UPLOAD_BYTES, SSRFError, SecurityHeadersMiddleware, is_demo_mode

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="DocPulse AI",
    description="AI Website, PDF & Research Citation Assistant",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(SecurityHeadersMiddleware)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found.")
    return FileResponse(str(index_path))


@app.get("/api/health", response_model=HealthResponse)
async def health_check():
    db.init_db()
    return HealthResponse(
        status="ok",
        demo_mode=is_demo_mode(),
        gemini_configured=bool(os.getenv("GOOGLE_API_KEY", "").strip()),
        db_path=db.DB_PATH,
        document_count=db.count_documents(),
    )


@app.get("/api/documents", response_model=list[DocumentSummary])
async def list_documents():
    db.init_db()
    return db.list_documents()


@app.get("/api/documents/{doc_id}", response_model=DocumentDetail)
async def get_document(doc_id: str):
    db.init_db()
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    return doc


@app.post("/api/ingest/url", response_model=DocumentDetail, status_code=201)
async def ingest_url(payload: IngestURLRequest):
    db.init_db()
    try:
        extracted = await extract_from_url(payload.url, custom_title=payload.title)
    except SSRFError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Failed to fetch or parse URL: {exc}",
        ) from exc

    return db.save_document(extracted, is_demo=False)


@app.post("/api/ingest/file", response_model=DocumentDetail, status_code=201)
async def ingest_file(request: Request, file: UploadFile = File(...)):
    db.init_db()
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_UPLOAD_BYTES + 65_536:
                raise HTTPException(
                    status_code=413,
                    detail="Upload exceeds the 4 MB maximum request limit.",
                )
        except ValueError:
            pass

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail="File exceeds the 4 MB maximum upload limit.",
        )

    try:
        extracted = extract_from_bytes(
            data=data,
            filename=file.filename or "upload.txt",
            source_type="file",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return db.save_document(extracted, is_demo=False)


@app.post("/api/ingest/text", response_model=DocumentDetail, status_code=201)
async def ingest_text(payload: IngestTextRequest):
    db.init_db()
    try:
        extracted = extract_from_text(
            title=payload.title,
            content=payload.content,
            source_label=payload.source_label or "Manual Note",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return db.save_document(extracted, is_demo=False)


@app.post("/api/ask", response_model=AskResponse)
async def ask_document(payload: AskRequest):
    db.init_db()
    doc = db.get_document(payload.document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    answer_text, citations, confidence, engine = await answer_question(
        doc_title=doc.title,
        question=payload.question.strip(),
        chunks=doc.chunks,
    )

    qa_item = db.save_qa_entry(
        document_id=doc.id,
        question=payload.question.strip(),
        answer=answer_text,
        citations=citations,
        confidence=confidence,
        engine=engine,
    )
    return AskResponse(**qa_item.model_dump())


@app.delete("/api/documents/{doc_id}")
async def remove_document(doc_id: str):
    db.init_db()
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    if is_demo_mode() and doc.is_demo:
        raise HTTPException(
            status_code=403,
            detail="Pre-seeded sample documents are protected in DEMO_MODE.",
        )

    deleted = db.delete_document(doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Document not found.")
    return {"deleted": True, "id": doc_id}


@app.get("/api/documents/{doc_id}/export")
async def export_document(doc_id: str, format: str = "markdown"):
    db.init_db()
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    if format.lower() == "json":
        return doc

    lines = [
        f"# {doc.title}",
        "",
        f"- **Source Type:** `{doc.source_type}`",
        f"- **Reference:** {doc.source_ref}",
        f"- **Word Count:** {doc.word_count} words ({doc.chunk_count} indexed chunks)",
        "",
        "## Executive Summary",
        doc.summary,
        "",
        "## Key Takeaways",
    ]
    for item in doc.takeaways:
        lines.append(f"- {item}")

    if doc.qa_history:
        lines.extend(["", "## Cited Q&A Research Log"])
        for qa in doc.qa_history:
            lines.extend([
                "",
                f"### Q: {qa.question}",
                f"**Confidence:** {int(qa.confidence * 100)}% | **Engine:** `{qa.engine}`",
                "",
                qa.answer,
            ])

    lines.extend(["", "## Indexed Source Passages"])
    for ch in doc.chunks:
        lines.extend([
            "",
            f"### [Chunk {ch.chunk_index}] — {ch.page_or_section}",
            ch.content,
        ])

    md_content = "\n".join(lines)
    safe_slug = "".join(c if c.isalnum() or c in "-_" else "-" for c in doc.title.lower()).strip("-") or "brief"
    return PlainTextResponse(
        content=md_content,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_slug[:60]}-brief.md"'
        },
    )
