from __future__ import annotations

import math
import os
import re
from collections import Counter
from typing import Dict, List, Tuple

import httpx

from app.extractor import _split_sentences, _tokenize
from app.models import ChunkOut, Citation


def _stem(word: str) -> str:
    if len(word) <= 4:
        return word
    for suffix in ("ings", "ing", "tion", "ment", "ness", "ies", "ied", "es", "ed", "ly", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _bm25_rank_chunks(
    question: str,
    chunks: List[ChunkOut],
    top_k: int = 4,
) -> List[Tuple[ChunkOut, float, str]]:
    """Rank chunks with BM25 + light stemming + phrase boost and extract the best verbatim snippet."""
    raw_q_tokens = _tokenize(question)
    q_tokens = [_stem(t) for t in raw_q_tokens]
    if not q_tokens or not chunks:
        return [
            (ch, 0.35, ch.content[:220])
            for ch in chunks[: min(2, len(chunks))]
        ]

    doc_freq: Dict[str, int] = Counter()
    chunk_tokens_list: List[List[str]] = []
    for ch in chunks:
        toks = [_stem(t) for t in _tokenize(ch.content)]
        chunk_tokens_list.append(toks)
        for t in set(toks):
            doc_freq[t] += 1

    num_docs = len(chunks)
    avg_len = sum(len(t) for t in chunk_tokens_list) / max(1, num_docs)
    k1 = 1.4
    b = 0.75

    q_lower = question.lower()
    scored: List[Tuple[ChunkOut, float, str]] = []

    for ch, toks in zip(chunks, chunk_tokens_list):
        if not toks:
            continue
        tf_map = Counter(toks)
        doc_len = len(toks)
        bm25 = 0.0
        for qt in q_tokens:
            if qt not in tf_map:
                continue
            df = doc_freq[qt]
            idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
            tf = tf_map[qt]
            denom = tf + k1 * (1.0 - b + b * (doc_len / max(1.0, avg_len)))
            bm25 += idf * ((tf * (k1 + 1.0)) / denom)

        # Boost if exact multi-word phrase from question appears
        ch_lower = ch.content.lower()
        phrase_bonus = 0.0
        for i in range(len(q_tokens) - 1):
            bigram = f"{q_tokens[i]} {q_tokens[i + 1]}"
            if bigram in ch_lower:
                phrase_bonus += 0.45

        total_score = bm25 + phrase_bonus
        if total_score > 0:
            snippet = _best_snippet(ch.content, q_tokens, q_lower)
            scored.append((ch, total_score, snippet))

    if not scored:
        # Graceful fallback to top chunks if query terms are completely out-of-vocabulary
        return [
            (ch, 0.22, _best_snippet(ch.content, q_tokens, q_lower))
            for ch in chunks[: min(2, len(chunks))]
        ]

    scored.sort(key=lambda item: item[1], reverse=True)
    max_score = scored[0][1] or 1.0

    normalized: List[Tuple[ChunkOut, float, str]] = []
    for ch, raw_score, snippet in scored[:top_k]:
        norm = min(0.99, max(0.25, round(raw_score / (max_score * 1.05), 2)))
        normalized.append((ch, norm, snippet))
    return normalized


def _best_snippet(content: str, q_tokens: List[str], q_lower: str) -> str:
    sentences = _split_sentences(content)
    if not sentences:
        return content[:220]

    best_sent = sentences[0]
    best_overlap = -1.0
    q_set = set(q_tokens)

    for sent in sentences:
        s_tokens = {_stem(t) for t in _tokenize(sent)}
        overlap = float(len(q_set & s_tokens))
        if any(w in sent.lower() for w in q_tokens):
            overlap += 0.3
        if re.search(r"\d+%|\$\d+|\d+", sent) and any(
            k in q_lower for k in ("how much", "how many", "percent", "metric", "latency", "cost", "rate")
        ):
            overlap += 0.5
        if overlap > best_overlap:
            best_overlap = overlap
            best_sent = sent

    return best_sent if len(best_sent) <= 240 else best_sent[:237].rsplit(" ", 1)[0] + "..."


def _extractive_answer(
    question: str,
    ranked: List[Tuple[ChunkOut, float, str]],
) -> Tuple[str, float]:
    """Synthesize a structured cited answer deterministically from top ranked chunks."""
    if not ranked:
        return (
            "I could not find relevant passages in this document to answer that question.",
            0.15,
        )

    lines: List[str] = []
    lead_chunk, lead_score, lead_snippet = ranked[0]
    lines.append(f"{lead_snippet} [Chunk {lead_chunk.chunk_index}]")

    supporting_points: List[str] = []
    for ch, _score, snippet in ranked[1:4]:
        if snippet and snippet != lead_snippet:
            supporting_points.append(f"- {snippet} [Chunk {ch.chunk_index}]")

    if supporting_points:
        lines.append("\nSupporting evidence:")
        lines.extend(supporting_points)

    avg_conf = round(sum(item[1] for item in ranked[:3]) / min(3, len(ranked)), 2)
    return "\n".join(lines), avg_conf


async def _gemini_answer(
    api_key: str,
    doc_title: str,
    question: str,
    ranked: List[Tuple[ChunkOut, float, str]],
) -> str | None:
    """Call Google Gemini REST API using httpx when GOOGLE_API_KEY is configured."""
    context_blocks = "\n\n".join(
        f"[Chunk {ch.chunk_index} | {ch.page_or_section}]\n{ch.content}"
        for ch, _, _ in ranked
    )
    prompt = (
        f"You are DocPulse AI, a precise research citation assistant.\n"
        f"Document Title: {doc_title}\n\n"
        f"Context Chunks:\n{context_blocks}\n\n"
        f"Question: {question}\n\n"
        f"Instructions:\n"
        f"1. Answer concisely and accurately using ONLY the provided chunks.\n"
        f"2. Cite every factual claim inline using exact tags like [Chunk 1] or [Chunk 2].\n"
        f"3. If the context does not contain the answer, state that clearly.\n"
    )

    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash-preview-04-17:generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 450},
    }

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                endpoint,
                params={"key": api_key},
                json=payload,
            )
        if resp.status_code != 200:
            return None
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts).strip()
        return text or None
    except Exception:
        return None


async def answer_question(
    doc_title: str,
    question: str,
    chunks: List[ChunkOut],
) -> Tuple[str, List[Citation], float, str]:
    """Hybrid RAG: uses Gemini if GOOGLE_API_KEY is set, else deterministic BM25 citation engine."""
    ranked = _bm25_rank_chunks(question, chunks, top_k=4)
    citations = [
        Citation(
            chunk_index=ch.chunk_index,
            chunk_id=ch.id,
            score=score,
            snippet=snippet,
            page_or_section=ch.page_or_section,
        )
        for ch, score, snippet in ranked
    ]

    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if api_key:
        gemini_text = await _gemini_answer(api_key, doc_title, question, ranked)
        if gemini_text:
            conf = round(sum(c.score for c in citations[:3]) / max(1, min(3, len(citations))), 2)
            return gemini_text, citations, conf, "gemini-2.5-flash"

    answer_text, confidence = _extractive_answer(question, ranked)
    return answer_text, citations, confidence, "bm25-extractive"
