# DocPulse AI Architecture & Security Design

## System Overview

DocPulse AI is designed as a lightweight, serverless-ready Python FastAPI application with zero heavy ML runtime dependencies, keeping the uncompressed deployment bundle well below Vercel's 500 MB limit.

```mermaid
flowchart LR
    UI["3-Column Editorial Workbench\n(HTML5 / CSS3 / Vanilla JS)"] -->|HTTPS JSON / FormData| MW["SecurityHeadersMiddleware\nCSP + Rate Limiter (429)"]
    MW --> API["FastAPI Router (app/main.py)"]
    API --> EXT["Multi-Source Extractor\nSSRF Guard + pypdf + BS4"]
    API --> RAG["Hybrid Citation Engine\nGemini 2.5 Flash / BM25 Fallback"]
    EXT --> DB["SQLite Store\n(docpulse.db or /tmp/docpulse.db)"]
    RAG --> DB
```

## Trust Boundaries & Security Controls

1. **URL Ingestion (`app/security.py:validate_url_ssrf`)**:
   - Enforces `https://` scheme and standard port `443` only.
   - Blocks embedded credentials, `localhost`, `.local`, `.internal`, and metadata endpoints (`169.254.169.254`).
   - Resolves DNS prior to request and rejects any private, loopback, link-local, CGNAT (`100.64.0.0/10`), multicast, or reserved IPv4/IPv6 addresses.
   - Disables HTTP redirects (`follow_redirects=False`) to prevent redirect-based SSRF bypasses.

2. **File Ingestion (`app/extractor.py:extract_from_bytes`)**:
   - Caps uploads at 4 MB (`HTTP 413`) to stay within Vercel's 4.5 MB body limit.
   - Sanitizes filenames to prevent path traversal and restricts extensions to `.pdf`, `.txt`, `.md`.
   - Rejects encrypted PDFs and enforces a 120-page ceiling.

3. **Client Rendering (`static/app.js`)**:
   - Strict `Content-Security-Policy` (`default-src 'self'; script-src 'self'`).
   - Zero `innerHTML` or `outerHTML` usage; all untrusted content is rendered via `textContent` and `document.createElement`.
