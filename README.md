# DocPulse AI — Website, PDF & Research Citation Assistant

DocPulse AI is a full-stack Python & FastAPI research workbench that ingests public HTTPS articles, PDFs, Markdown/text files, and raw research notes—automatically producing executive summaries, key takeaways, overlapping semantic chunks, and grounded Q&A answers with clickable `[Chunk N]` verbatim citations.

Designed with a **Deep Botanical Forest & Warm Parchment / Brass Editorial Research Desk** aesthetic and built for zero-config reliability on **Vercel Serverless** (`<150 MB` bundle, SQLite `/tmp` fallback, deterministic BM25 + extractive fallback when `GOOGLE_API_KEY` is unset).

## Architecture

```
+-----------------------+      HTTPS / JSON       +-------------------------+
|  3-Column Editorial   | <---------------------> |  FastAPI + Security     |
|  Workbench UI         |                         |  Headers + Rate Limiter |
|  (HTML/CSS/VanillaJS) |                         +-----------+-------------+
+-----------------------+                                     |
                                         +--------------------+--------------------+
                                         |                                         |
                                         v                                         v
                         +-------------------------------+         +-------------------------------+
                         |  Multi-Source Extractor       |         |  Hybrid Citation RAG Engine   |
                         |  - SSRF-safe HTTPS (httpx+BS4)|         |  - Gemini 2.5 Flash (optional)|
                         |  - PDF/TXT/MD (pypdf, <=4MB)  |         |  - BM25 + Sentence Scoring    |
                         |  - Semantic Boundary Chunking |         |    (zero-config fallback)     |
                         +---------------+---------------+         +---------------+---------------+
                                         |                                         |
                                         +--------------------+--------------------+
                                                              |
                                                              v
                                               +-----------------------------+
                                               |  SQLite Persistence         |
                                               |  (docpulse.db / /tmp fallback)|
                                               +-----------------------------+
```

## Key Features

- **Multi-Source Ingestion**: Paste any public `https://` URL, upload `.pdf` / `.txt` / `.md` files (up to 4 MB), or paste raw research notes.
- **Instant Executive Briefs**: Generates an executive summary, 5 key bullet takeaways, and 3 tailored starter questions on ingestion.
- **Clickable `[Chunk N]` Citations**: Every Q&A response includes normalized confidence scores, verbatim evidence snippets, and inline `[Chunk N]` pills that smooth-scroll and illuminate the exact source passage.
- **Hybrid RAG Engine**: Uses Google Gemini 2.5 Flash via REST when `GOOGLE_API_KEY` is configured, and seamlessly falls back to a deterministic BM25 + extractive sentence-scoring engine when no key is set.
- **Security-First Design**: Strict CSP (`default-src 'self'`), `X-Frame-Options: DENY`, SSRF DNS-resolution & private-IP blocking (`follow_redirects=False`), sliding-window per-IP rate limiting (`HTTP 429`), filename sanitization, XSS-safe DOM rendering (`textContent` only), and `DEMO_MODE=true` protection for sample documents.
- **Markdown Brief Export**: 1-click export of the executive summary, takeaways, cited Q&A log, and indexed passages as a `.md` research brief.

## Local Development

```bash
python -m venv .venv
# Windows:
.\.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Open `http://127.0.0.1:8000` in your browser.

### Running Tests

```bash
pytest -v
```

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `GOOGLE_API_KEY` | *(unset)* | Optional Gemini API key; falls back to BM25 extractive engine if unset |
| `DEMO_MODE` | `false` | Set `true` in public deployments to protect pre-seeded sample documents |
| `DOCPULSE_DB_PATH` | `docpulse.db` (or `/tmp/docpulse.db` on Vercel) | Override SQLite database path |

## Deploying to Vercel

1. Push this repository to GitHub.
2. Import the repository in Vercel (`vercel.json` routes all traffic to `app/main.py`).
3. Set `DEMO_MODE=true` (and optionally `GOOGLE_API_KEY`) in Vercel Project Environment Variables.
4. Deploy.
