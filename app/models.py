from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel, Field


class IngestURLRequest(BaseModel):
    url: str = Field(..., min_length=10, max_length=2048)
    title: Optional[str] = Field(default=None, max_length=200)


class IngestTextRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    content: str = Field(..., min_length=30, max_length=250_000)
    source_label: Optional[str] = Field(default="Manual Note", max_length=100)


class AskRequest(BaseModel):
    document_id: str = Field(..., min_length=3, max_length=80)
    question: str = Field(..., min_length=3, max_length=1000)


class ChunkOut(BaseModel):
    id: str
    chunk_index: int
    content: str
    page_or_section: str
    word_count: int


class Citation(BaseModel):
    chunk_index: int
    chunk_id: str
    score: float
    snippet: str
    page_or_section: str


class QAHistoryItem(BaseModel):
    id: str
    document_id: str
    question: str
    answer: str
    citations: List[Citation]
    confidence: float
    engine: str
    created_at: str


class DocumentSummary(BaseModel):
    id: str
    title: str
    source_type: str
    source_ref: str
    word_count: int
    chunk_count: int
    is_demo: bool
    summary: str
    takeaways: List[str]
    suggested_questions: List[str]
    created_at: str


class DocumentDetail(DocumentSummary):
    chunks: List[ChunkOut]
    qa_history: List[QAHistoryItem]


class AskResponse(BaseModel):
    id: str
    document_id: str
    question: str
    answer: str
    citations: List[Citation]
    confidence: float
    engine: str
    created_at: str


class HealthResponse(BaseModel):
    status: str
    demo_mode: bool
    gemini_configured: bool
    db_path: str
    document_count: int
