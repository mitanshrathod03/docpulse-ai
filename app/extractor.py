from __future__ import annotations

import io
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import List, Tuple
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from app.security import MAX_UPLOAD_BYTES, sanitize_filename, validate_extension, validate_url_ssrf

MAX_URL_RESPONSE_BYTES = 2_500_000  # 2.5 MB
MAX_PDF_PAGES = 120
WORDS_PER_CHUNK = 160
CHUNK_OVERLAP_WORDS = 28


@dataclass
class ExtractedChunk:
    chunk_index: int
    content: str
    page_or_section: str
    word_count: int


@dataclass
class ExtractedDocument:
    title: str
    source_type: str
    source_ref: str
    word_count: int
    chunks: List[ExtractedChunk]
    summary: str
    takeaways: List[str]
    suggested_questions: List[str]


def _clean_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\x22'(\[])", text.strip())
    return [p.strip() for p in parts if p and len(p.strip()) > 1]


def chunk_sections(
    sections: List[Tuple[str, str]],
    words_per_chunk: int = WORDS_PER_CHUNK,
    overlap_words: int = CHUNK_OVERLAP_WORDS,
) -> List[ExtractedChunk]:
    """Split (section_label, text) pairs into overlapping semantic chunks."""
    chunks: List[ExtractedChunk] = []
    idx = 1

    for section_label, raw_text in sections:
        cleaned = _clean_whitespace(raw_text)
        if not cleaned:
            continue

        paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
        units: List[str] = []
        for para in paragraphs:
            if len(para.split()) <= words_per_chunk:
                units.append(para)
            else:
                units.extend(_split_sentences(para))

        current_words: List[str] = []
        for unit in units:
            unit_words = unit.split()
            if not unit_words:
                continue

            if len(current_words) + len(unit_words) > words_per_chunk and current_words:
                chunk_text = " ".join(current_words).strip()
                chunks.append(
                    ExtractedChunk(
                        chunk_index=idx,
                        content=chunk_text,
                        page_or_section=section_label,
                        word_count=len(current_words),
                    )
                )
                idx += 1
                overlap = current_words[-overlap_words:] if overlap_words > 0 else []
                current_words = list(overlap)

            current_words.extend(unit_words)

            # Handle an unusually long single sentence without punctuation
            while len(current_words) >= words_per_chunk + 60:
                slice_words = current_words[:words_per_chunk]
                chunks.append(
                    ExtractedChunk(
                        chunk_index=idx,
                        content=" ".join(slice_words).strip(),
                        page_or_section=section_label,
                        word_count=len(slice_words),
                    )
                )
                idx += 1
                step = max(1, words_per_chunk - overlap_words)
                current_words = current_words[step:]

        if current_words:
            chunk_text = " ".join(current_words).strip()
            if len(chunk_text) >= 15 or not chunks:
                chunks.append(
                    ExtractedChunk(
                        chunk_index=idx,
                        content=chunk_text,
                        page_or_section=section_label,
                        word_count=len(current_words),
                    )
                )
                idx += 1

    return chunks


_STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "if", "then", "else", "when", "at",
    "by", "for", "with", "about", "against", "between", "into", "through",
    "during", "before", "after", "above", "below", "to", "from", "up", "down",
    "in", "out", "on", "off", "over", "under", "again", "further", "once",
    "here", "there", "all", "any", "both", "each", "few", "more", "most",
    "other", "some", "such", "no", "nor", "not", "only", "own", "same", "so",
    "than", "too", "very", "can", "will", "just", "should", "now", "is", "are",
    "was", "were", "be", "been", "being", "have", "has", "had", "do", "does",
    "did", "of", "that", "this", "these", "those", "it", "its", "as", "we",
    "our", "they", "their", "you", "your", "which", "who", "what", "where",
    "why", "how", "also", "may", "might", "could", "would", "using", "used",
}


def _tokenize(text: str) -> List[str]:
    return [
        w for w in re.findall(r"[a-zA-Z0-9]{2,}", text.lower())
        if w not in _STOPWORDS
    ]


def generate_summary_and_takeaways(
    title: str, chunks: List[ExtractedChunk]
) -> Tuple[str, List[str], List[str]]:
    """Produce an executive summary, 5 key takeaways, and 3 starter questions."""
    all_sentences: List[Tuple[int, str]] = []
    for ch in chunks:
        for sent in _split_sentences(ch.content):
            words = sent.split()
            if 7 <= len(words) <= 55:
                all_sentences.append((ch.chunk_index, sent))

    if not all_sentences:
        fallback = chunks[0].content[:280] if chunks else "No readable text extracted."
        return (
            fallback,
            [fallback],
            [
                f"What is the main focus of {title}?",
                "What key metrics or findings are mentioned?",
                "What recommendations or conclusions are provided?",
            ],
        )

    doc_tokens = Counter()
    for _, sent in all_sentences:
        doc_tokens.update(_tokenize(sent))

    total_sents = len(all_sentences)
    scored: List[Tuple[float, int, str]] = []
    seen_norm = set()

    for pos, (chunk_idx, sent) in enumerate(all_sentences):
        norm = re.sub(r"\W+", "", sent.lower())[:60]
        if norm in seen_norm:
            continue
        seen_norm.add(norm)

        tokens = _tokenize(sent)
        if not tokens:
            continue
        tf_score = sum(doc_tokens[t] for t in set(tokens)) / (len(tokens) ** 0.65)
        position_bonus = 1.25 if pos < max(3, total_sents // 6) else 1.0
        number_bonus = 1.15 if re.search(r"\d+%|\$\d+|\d+\.\d+", sent) else 1.0
        score = tf_score * position_bonus * number_bonus
        scored.append((score, pos, sent))

    scored.sort(key=lambda item: item[0], reverse=True)

    # Top 3 sentences in original reading order for executive summary
    top_summary = sorted(scored[:3], key=lambda item: item[1])
    summary = " ".join(item[2] for item in top_summary)
    if len(summary) > 520:
        summary = summary[:517].rsplit(" ", 1)[0] + "..."

    # Up to 5 distinct takeaways
    takeaways: List[str] = []
    used_prefixes = set()
    for _, _, sent in scored:
        prefix = sent[:30].lower()
        if prefix in used_prefixes:
            continue
        used_prefixes.add(prefix)
        takeaways.append(sent if len(sent) <= 200 else sent[:197].rsplit(" ", 1)[0] + "...")
        if len(takeaways) == 5:
            break

    while len(takeaways) < min(5, len(all_sentences)):
        candidate = all_sentences[len(takeaways)][1]
        if candidate not in takeaways:
            takeaways.append(candidate)
        else:
            break

    # Extract top domain keywords for tailored starter questions
    top_terms = [term for term, _ in doc_tokens.most_common(6) if len(term) > 3]
    q1 = f"What are the primary findings and goals outlined in {title}?"
    q2 = (
        f"How does the document address {top_terms[0]} and {top_terms[1]}?"
        if len(top_terms) >= 2
        else "What specific evidence, metrics, or benchmarks are cited?"
    )
    q3 = (
        f"What risks, limitations, or recommendations relate to {top_terms[2]}?"
        if len(top_terms) >= 3
        else "What next steps or architectural decisions are recommended?"
    )

    return summary, takeaways, [q1, q2, q3]


async def extract_from_url(raw_url: str, custom_title: str | None = None) -> ExtractedDocument:
    """Fetch and extract readable content from a validated public HTTPS URL."""
    url, _pinned_ip = validate_url_ssrf(raw_url)

    headers = {
        "User-Agent": "DocPulseAI/1.0 (+https://docpulse.vercel.app; Research Citation Assistant)",
        "Accept": "text/html,text/plain,text/markdown;q=0.9,*/*;q=0.1",
    }

    async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
        async with client.stream("GET", url, headers=headers) as resp:
            if 300 <= resp.status_code < 400:
                raise ValueError(
                    "URL returned a redirect. For SSRF safety, please paste the final destination https:// URL directly."
                )
            if resp.status_code >= 400:
                raise ValueError(f"Remote server returned HTTP {resp.status_code}.")

            chunks_buf: List[bytes] = []
            total_bytes = 0
            async for chunk in resp.aiter_bytes(chunk_size=65_536):
                total_bytes += len(chunk)
                if total_bytes > MAX_URL_RESPONSE_BYTES:
                    chunks_buf.append(chunk[: MAX_URL_RESPONSE_BYTES - (total_bytes - len(chunk))])
                    break
                chunks_buf.append(chunk)

            content_bytes = b"".join(chunks_buf)
            content_type = resp.headers.get("content-type", "").lower()
            encoding = resp.encoding or "utf-8"

    if "application/pdf" in content_type:
        return extract_from_bytes(
            data=content_bytes,
            filename=sanitize_filename(urlparse(url).path.split("/")[-1] or "remote.pdf"),
            source_type="url",
            source_ref=url,
            custom_title=custom_title,
        )

    text_body = content_bytes.decode(encoding, errors="replace")

    if "text/plain" in content_type or "text/markdown" in content_type:
        title = custom_title or urlparse(url).netloc
        sections = [("Web Text", text_body)]
    else:
        soup = BeautifulSoup(text_body, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "aside", "noscript", "svg", "iframe"]):
            tag.decompose()

        page_title = (
            soup.title.string.strip()
            if soup.title and soup.title.string
            else urlparse(url).netloc
        )
        title = (custom_title or page_title)[:200]

        blocks: List[str] = []
        for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "blockquote", "pre"]):
            txt = el.get_text(" ", strip=True)
            if len(txt) >= 20 or el.name in ("h1", "h2", "h3"):
                blocks.append(txt)

        extracted_text = "\n\n".join(blocks) if blocks else soup.get_text("\n", strip=True)
        sections = [("Web Article", extracted_text)]

    chunks = chunk_sections(sections)
    if not chunks:
        raise ValueError("Could not extract readable text from the provided URL.")

    word_count = sum(c.word_count for c in chunks)
    summary, takeaways, questions = generate_summary_and_takeaways(title, chunks)

    return ExtractedDocument(
        title=title,
        source_type="url",
        source_ref=url,
        word_count=word_count,
        chunks=chunks,
        summary=summary,
        takeaways=takeaways,
        suggested_questions=questions,
    )


def extract_from_bytes(
    data: bytes,
    filename: str,
    source_type: str = "file",
    source_ref: str | None = None,
    custom_title: str | None = None,
) -> ExtractedDocument:
    """Extract text and chunks from uploaded PDF, TXT, or MD bytes."""
    if len(data) == 0:
        raise ValueError("Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("File exceeds the 4 MB maximum upload limit.")

    safe_name = sanitize_filename(filename)
    ext = validate_extension(safe_name)
    sections: List[Tuple[str, str]] = []

    if ext == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(data))
        except Exception as exc:
            raise ValueError("Malformed or unreadable PDF file.") from exc

        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported. Please upload an unlocked PDF.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ValueError(f"PDF exceeds the {MAX_PDF_PAGES}-page safety limit.")

        for page_num, page in enumerate(reader.pages, start=1):
            try:
                page_text = page.extract_text() or ""
            except Exception:
                page_text = ""
            if page_text.strip():
                sections.append((f"Page {page_num}", page_text))
    else:
        decoded = data.decode("utf-8", errors="replace")
        if decoded.strip():
            sections.append(("Document", decoded))

    chunks = chunk_sections(sections)
    if not chunks:
        raise ValueError("No readable text could be extracted from this file.")

    title = (custom_title or safe_name.rsplit(".", 1)[0].replace("_", " ").replace("-", " ").title())[:200]
    word_count = sum(c.word_count for c in chunks)
    summary, takeaways, questions = generate_summary_and_takeaways(title, chunks)

    return ExtractedDocument(
        title=title,
        source_type=source_type,
        source_ref=source_ref or safe_name,
        word_count=word_count,
        chunks=chunks,
        summary=summary,
        takeaways=takeaways,
        suggested_questions=questions,
    )


def extract_from_text(
    title: str,
    content: str,
    source_label: str = "Manual Note",
) -> ExtractedDocument:
    """Extract chunks and summary from pasted raw text or research notes."""
    cleaned = _clean_whitespace(content)
    if len(cleaned) < 30:
        raise ValueError("Please provide at least 30 characters of text to index.")

    chunks = chunk_sections([(source_label or "Manual Note", cleaned)])
    if not chunks:
        raise ValueError("No indexable content found in the provided text.")

    word_count = sum(c.word_count for c in chunks)
    summary, takeaways, questions = generate_summary_and_takeaways(title.strip(), chunks)

    return ExtractedDocument(
        title=title.strip()[:200],
        source_type="text",
        source_ref=source_label or "Manual Note",
        word_count=word_count,
        chunks=chunks,
        summary=summary,
        takeaways=takeaways,
        suggested_questions=questions,
    )
