"use strict";

const state = {
  documents: [],
  activeDoc: null,
  demoMode: false,
  busy: false,
};

const els = {
  themeToggle: document.getElementById("theme-toggle"),
  engineBadge: document.getElementById("engine-badge"),
  demoBadge: document.getElementById("demo-badge"),
  docCountPill: document.getElementById("doc-count-pill"),
  docList: document.getElementById("document-list"),
  readerEmpty: document.getElementById("reader-empty"),
  readerContent: document.getElementById("reader-content"),
  docSourceBadge: document.getElementById("doc-source-badge"),
  docStatsBadge: document.getElementById("doc-stats-badge"),
  docTitle: document.getElementById("doc-title"),
  docSourceRef: document.getElementById("doc-source-ref"),
  docSummary: document.getElementById("doc-summary"),
  docTakeaways: document.getElementById("doc-takeaways"),
  chunkFilter: document.getElementById("chunk-filter"),
  chunksContainer: document.getElementById("chunks-container"),
  starterQuestions: document.getElementById("starter-questions"),
  qaThread: document.getElementById("qa-thread"),
  askForm: document.getElementById("ask-form"),
  askInput: document.getElementById("ask-input"),
  btnAsk: document.getElementById("btn-ask"),
  btnExportMd: document.getElementById("btn-export-md"),
  btnDeleteDoc: document.getElementById("btn-delete-doc"),
  toastContainer: document.getElementById("toast-container"),
  formUrl: document.getElementById("form-url"),
  inputUrl: document.getElementById("input-url"),
  inputUrlTitle: document.getElementById("input-url-title"),
  btnIngestUrl: document.getElementById("btn-ingest-url"),
  formFile: document.getElementById("form-file"),
  inputFile: document.getElementById("input-file"),
  btnIngestFile: document.getElementById("btn-ingest-file"),
  formText: document.getElementById("form-text"),
  inputTextTitle: document.getElementById("input-text-title"),
  inputTextBody: document.getElementById("input-text-body"),
  btnIngestText: document.getElementById("btn-ingest-text"),
};

function showToast(message, isError = false) {
  const toast = document.createElement("div");
  toast.className = isError ? "toast toast-error" : "toast";
  toast.textContent = message;
  els.toastContainer.appendChild(toast);
  setTimeout(() => {
    toast.remove();
  }, 4200);
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("docpulse_theme", theme);
  els.themeToggle.textContent = theme === "dark" ? "Alabaster Mode" : "Obsidian Mode";
}

function initTheme() {
  const saved = localStorage.getItem("docpulse_theme");
  applyTheme(saved === "light" ? "light" : "dark");
  els.themeToggle.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
  });
}

function initTabs() {
  const tabBtns = document.querySelectorAll(".tab-btn");
  const forms = document.querySelectorAll(".ingest-form");
  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      tabBtns.forEach((b) => {
        const active = b.dataset.tab === target;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
      forms.forEach((f) => {
        f.classList.toggle("active", f.dataset.panel === target);
      });
    });
  });
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, options);
  const contentType = resp.headers.get("content-type") || "";
  let data = null;
  if (contentType.includes("application/json")) {
    data = await resp.json();
  } else {
    data = await resp.text();
  }
  if (!resp.ok) {
    const detail = (data && data.detail) ? data.detail : `HTTP ${resp.status}`;
    throw new Error(detail);
  }
  return data;
}

async function loadHealth() {
  try {
    const health = await apiFetch("/api/health");
    state.demoMode = Boolean(health.demo_mode);
    els.engineBadge.textContent = health.gemini_configured
      ? "Engine: Gemini 2.5 + BM25"
      : "Engine: BM25 Extractive";
    els.demoBadge.classList.toggle("hidden", !state.demoMode);
  } catch (err) {
    showToast(`Health check failed: ${err.message}`, true);
  }
}

async function loadDocuments(selectId = null) {
  const docs = await apiFetch("/api/documents");
  state.documents = docs;
  els.docCountPill.textContent = `${docs.length} ${docs.length === 1 ? "doc" : "docs"}`;
  renderDocumentList();

  const targetId = selectId || (state.activeDoc && state.activeDoc.id) || (docs[0] && docs[0].id);
  if (targetId && docs.some((d) => d.id === targetId)) {
    await selectDocument(targetId);
  } else if (docs.length > 0) {
    await selectDocument(docs[0].id);
  } else {
    state.activeDoc = null;
    els.readerContent.classList.add("hidden");
    els.readerEmpty.classList.remove("hidden");
  }
}

function renderDocumentList() {
  els.docList.replaceChildren();
  const activeId = state.activeDoc ? state.activeDoc.id : null;

  state.documents.forEach((doc) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `doc-item${doc.id === activeId ? " active" : ""}`;
    btn.setAttribute("role", "listitem");

    const titleEl = document.createElement("div");
    titleEl.className = "doc-item-title";
    titleEl.textContent = doc.title;

    const metaEl = document.createElement("div");
    metaEl.className = "doc-item-meta";

    const typeSpan = document.createElement("span");
    typeSpan.textContent = `${doc.source_type.toUpperCase()}${doc.is_demo ? " · SAMPLE" : ""}`;

    const wordsSpan = document.createElement("span");
    wordsSpan.textContent = `${doc.word_count}w · ${doc.chunk_count}c`;

    metaEl.append(typeSpan, wordsSpan);
    btn.append(titleEl, metaEl);
    btn.addEventListener("click", () => selectDocument(doc.id));
    els.docList.appendChild(btn);
  });
}

async function selectDocument(docId) {
  try {
    const detail = await apiFetch(`/api/documents/${encodeURIComponent(docId)}`);
    state.activeDoc = detail;
    renderDocumentList();
    renderDocumentDetail(detail);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderDocumentDetail(doc) {
  els.readerEmpty.classList.add("hidden");
  els.readerContent.classList.remove("hidden");

  els.docSourceBadge.textContent = `${doc.source_type.toUpperCase()}${doc.is_demo ? " · DEMO" : ""}`;
  els.docStatsBadge.textContent = `${doc.word_count} words · ${doc.chunk_count} chunks`;
  els.docTitle.textContent = doc.title;
  els.docSourceRef.textContent = `Source: ${doc.source_ref}`;
  els.docSummary.textContent = doc.summary;

  els.btnDeleteDoc.disabled = state.demoMode && doc.is_demo;
  els.btnDeleteDoc.title =
    state.demoMode && doc.is_demo
      ? "Sample documents are protected in DEMO_MODE"
      : "Delete this document";

  els.docTakeaways.replaceChildren();
  doc.takeaways.forEach((point) => {
    const li = document.createElement("li");
    li.textContent = point;
    els.docTakeaways.appendChild(li);
  });

  els.chunksContainer.replaceChildren();
  if (els.chunkFilter) {
    els.chunkFilter.value = "";
  }
  doc.chunks.forEach((chunk) => {
    const card = document.createElement("article");
    card.className = "chunk-card";
    card.id = `chunk-card-${chunk.chunk_index}`;
    card.dataset.search = `${chunk.page_or_section} ${chunk.content}`.toLowerCase();

    const header = document.createElement("div");
    header.className = "chunk-header";

    const badge = document.createElement("span");
    badge.className = "chunk-badge";
    badge.textContent = `Chunk ${chunk.chunk_index}`;

    const sec = document.createElement("span");
    sec.className = "chunk-section-label";
    sec.textContent = `${chunk.page_or_section} · ${chunk.word_count} words`;

    const body = document.createElement("p");
    body.className = "chunk-body";
    body.textContent = chunk.content;

    header.append(badge, sec);
    card.append(header, body);
    els.chunksContainer.appendChild(card);
  });

  renderStarterQuestions(doc.suggested_questions || []);
  renderQAThread(doc.qa_history || []);
}

function renderStarterQuestions(questions) {
  els.starterQuestions.replaceChildren();
  questions.forEach((q) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "starter-btn";
    btn.textContent = q;
    btn.addEventListener("click", () => {
      els.askInput.value = q;
      submitQuestion(q);
    });
    els.starterQuestions.appendChild(btn);
  });
}

function highlightChunk(chunkIndex) {
  document.querySelectorAll(".chunk-card.highlighted").forEach((el) => {
    el.classList.remove("highlighted");
  });
  const target = document.getElementById(`chunk-card-${chunkIndex}`);
  if (!target) return;
  target.classList.add("highlighted");
  target.scrollIntoView({ behavior: "smooth", block: "center" });
}

function appendCitationText(container, text) {
  const regex = /\[Chunk\s+(\d+)\]/g;
  let lastIdx = 0;
  let match;
  while ((match = regex.exec(text)) !== null) {
    if (match.index > lastIdx) {
      container.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
    }
    const chunkNum = Number(match[1]);
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "citation-pill";
    pill.textContent = `[Chunk ${chunkNum}]`;
    pill.title = `Jump to Chunk ${chunkNum}`;
    pill.addEventListener("click", () => highlightChunk(chunkNum));
    container.appendChild(pill);
    lastIdx = regex.lastIndex;
  }
  if (lastIdx < text.length) {
    container.appendChild(document.createTextNode(text.slice(lastIdx)));
  }
}

function renderQAThread(history) {
  els.qaThread.replaceChildren();
  if (!history.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "Ask a question below or click a suggested prompt to generate cited answers.";
    els.qaThread.appendChild(empty);
    return;
  }

  history.forEach((item) => {
    const card = document.createElement("div");
    card.className = "qa-card";

    const qEl = document.createElement("div");
    qEl.className = "qa-question";
    qEl.textContent = item.question;

    const aEl = document.createElement("div");
    aEl.className = "qa-answer";
    appendCitationText(aEl, item.answer);

    const snippetsEl = document.createElement("div");
    snippetsEl.className = "qa-snippets";
    (item.citations || []).slice(0, 3).forEach((cit) => {
      const sBtn = document.createElement("button");
      sBtn.type = "button";
      sBtn.className = "snippet-btn";
      sBtn.textContent = `[Chunk ${cit.chunk_index} · ${Math.round(cit.score * 100)}%] "${cit.snippet}"`;
      sBtn.addEventListener("click", () => highlightChunk(cit.chunk_index));
      snippetsEl.appendChild(sBtn);
    });

    const footer = document.createElement("div");
    footer.className = "qa-footer";

    const confPct = Math.round(item.confidence * 100);
    const meterWrap = document.createElement("div");
    meterWrap.className = "confidence-meter";

    const track = document.createElement("div");
    track.className = "confidence-track";
    const fill = document.createElement("div");
    fill.className = "confidence-fill";
    fill.style.width = `${confPct}%`;
    track.appendChild(fill);

    const meta = document.createElement("span");
    meta.textContent = `${confPct}% · ${item.engine}`;
    meterWrap.append(track, meta);

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn btn-ghost";
    copyBtn.textContent = "Copy";
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(`${item.question}\n\n${item.answer}`);
        showToast("Answer copied to clipboard.");
      } catch {
        showToast("Clipboard permission unavailable.", true);
      }
    });

    footer.append(meterWrap, copyBtn);
    card.append(qEl, aEl, snippetsEl, footer);
    els.qaThread.appendChild(card);
  });

  els.qaThread.scrollTop = els.qaThread.scrollHeight;
}

async function submitQuestion(questionText) {
  if (!state.activeDoc || state.busy) return;
  const trimmed = questionText.trim();
  if (trimmed.length < 3) {
    showToast("Please enter at least 3 characters.", true);
    return;
  }

  state.busy = true;
  els.btnAsk.disabled = true;
  els.btnAsk.textContent = "Retrieving...";

  const skeleton = document.createElement("div");
  skeleton.className = "skeleton-card";
  for (const w of ["75%", "95%", "60%"]) {
    const line = document.createElement("div");
    line.className = "skeleton-line";
    line.style.width = w;
    skeleton.appendChild(line);
  }
  els.qaThread.appendChild(skeleton);
  els.qaThread.scrollTop = els.qaThread.scrollHeight;

  try {
    const res = await apiFetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        document_id: state.activeDoc.id,
        question: trimmed,
      }),
    });
    state.activeDoc.qa_history.push(res);
    renderQAThread(state.activeDoc.qa_history);
    els.askInput.value = "";
  } catch (err) {
    skeleton.remove();
    showToast(err.message, true);
  } finally {
    state.busy = false;
    els.btnAsk.disabled = false;
    els.btnAsk.textContent = "Ask with Citations";
  }
}

function initActions() {
  els.askForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitQuestion(els.askInput.value);
  });

  els.askInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitQuestion(els.askInput.value);
    }
  });

  els.formUrl.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.btnIngestUrl.disabled = true;
    els.btnIngestUrl.textContent = "Fetching...";
    try {
      const doc = await apiFetch("/api/ingest/url", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: els.inputUrl.value.trim(),
          title: els.inputUrlTitle.value.trim() || null,
        }),
      });
      els.formUrl.reset();
      showToast(`Indexed "${doc.title}"`);
      await loadDocuments(doc.id);
    } catch (err) {
      showToast(err.message, true);
    } finally {
      els.btnIngestUrl.disabled = false;
      els.btnIngestUrl.textContent = "Fetch & Index URL";
    }
  });

  els.formFile.addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = els.inputFile.files && els.inputFile.files[0];
    if (!file) {
      showToast("Please select a .pdf, .txt, or .md file.", true);
      return;
    }
    if (file.size > 4 * 1024 * 1024) {
      showToast("File exceeds the 4 MB maximum upload limit.", true);
      return;
    }
    els.btnIngestFile.disabled = true;
    els.btnIngestFile.textContent = "Indexing...";
    try {
      const formData = new FormData();
      formData.append("file", file);
      const doc = await apiFetch("/api/ingest/file", {
        method: "POST",
        body: formData,
      });
      els.formFile.reset();
      showToast(`Indexed "${doc.title}"`);
      await loadDocuments(doc.id);
    } catch (err) {
      showToast(err.message, true);
    } finally {
      els.btnIngestFile.disabled = false;
      els.btnIngestFile.textContent = "Upload & Index File";
    }
  });

  els.formText.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.btnIngestText.disabled = true;
    els.btnIngestText.textContent = "Indexing...";
    try {
      const doc = await apiFetch("/api/ingest/text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: els.inputTextTitle.value.trim(),
          content: els.inputTextBody.value.trim(),
          source_label: "Manual Note",
        }),
      });
      els.formText.reset();
      showToast(`Indexed "${doc.title}"`);
      await loadDocuments(doc.id);
    } catch (err) {
      showToast(err.message, true);
    } finally {
      els.btnIngestText.disabled = false;
      els.btnIngestText.textContent = "Index Notes";
    }
  });

  els.btnExportMd.addEventListener("click", () => {
    if (!state.activeDoc) return;
    window.location.href = `/api/documents/${encodeURIComponent(state.activeDoc.id)}/export?format=markdown`;
  });

  els.btnDeleteDoc.addEventListener("click", async () => {
    if (!state.activeDoc) return;
    const docId = state.activeDoc.id;
    try {
      await apiFetch(`/api/documents/${encodeURIComponent(docId)}`, {
        method: "DELETE",
      });
      showToast("Document removed.");
      state.activeDoc = null;
      await loadDocuments();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  if (els.chunkFilter) {
    els.chunkFilter.addEventListener("input", () => {
      const q = els.chunkFilter.value.trim().toLowerCase();
      document.querySelectorAll(".chunk-card").forEach((card) => {
        const match = !q || (card.dataset.search || "").includes(q);
        card.classList.toggle("hidden", !match);
      });
    });
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      document.querySelectorAll(".chunk-card.highlighted").forEach((el) => {
        el.classList.remove("highlighted");
      });
    } else if (
      e.key === "/" &&
      document.activeElement &&
      !["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)
    ) {
      e.preventDefault();
      els.askInput.focus();
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  initTheme();
  initTabs();
  initActions();
  await loadHealth();
  await loadDocuments();
});
