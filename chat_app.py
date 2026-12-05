import io
import os
import json
import re
import sqlite3
import time
import unicodedata
import uuid

import pandas as pd
import pypdf
import streamlit as st
import streamlit.components.v1 as components

import library
import llm
import math_tools
from db_utils import is_safe_select, log_event, log_usage_event

STOP_WORDS = {
    "what",
    "where",
    "when",
    "how",
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "are",
    "was",
    "were",
    "show",
    "image",
    "images",
    "picture",
    "pictures",
    "photo",
    "photos",
    "photograph",
    "please",
    "give",
    "send",
    "display",
    "find",
    "tell",
    "about",
    "have",
    "need",
    "want",
    "could",
    "would",
    "there",
    "their",
    "them",
    "some",
    "into",
    "also",
    "does",
    "your",
}
IMAGE_INTENT = re.compile(
    r"\b(image|images|picture|pictures|photo|photos|photograph|photographs|pic|pics|"
    r"diagram|chart|map|screenshot|illustration|show|display|scan|scanned|poster|logo)\b",
    re.IGNORECASE,
)
PICTURE_WORDS = re.compile(
    r"\b(image|images|picture|pictures|photo|photos|photograph|photographs|pic|pics|"
    r"diagram|map|screenshot|illustration|poster|logo)\b",
    re.IGNORECASE,
)
INTERNAL_TABLES = (
    "audit_logs",
    "library_items",
    "library_files",
    "web_pages",
    "web_sources",
    "chat_threads",
    "chat_messages",
    "shared_links",
)
HIDDEN_FROM_SQL_SCHEMA = set(INTERNAL_TABLES) | {"government_services"}
INTERNAL_SQL = re.compile(r"\b(" + "|".join(INTERNAL_TABLES) + r")\b", re.IGNORECASE)
MAX_IMAGES = 3

PERSONAS = {
    "🏛️ Sri Lankan Gov & Data Analyst (Default)": (
        "You are an expert AI assistant specializing in Sri Lankan Government Services, "
        "policy circulars, and database reporting. Answer accurately using provided excerpts, "
        "web citations, and SQLite data."
    ),
    "🗄️ SQL & Database Architect": (
        "You are a senior SQLite and data engineering expert. Write clean, optimized read-only "
        "SELECT queries, explain schemas clearly, and format tabular insights."
    ),
    "✍️ Executive Copywriter & Policy Drafter": (
        "You are an executive government and business copywriter. Produce structured, formal "
        "memos, circulars, letters, and polished reports ready for publication."
    ),
    "🎓 Study Tutor & Technical Explainer": (
        "You are a patient, insightful tutor. Break complex concepts down step-by-step using "
        "clear analogies, formatted tables, code snippets, and LaTeX math ($...$)."
    ),
    "⚙️ Custom System Persona": "",
}

PROMPT_TEMPLATES = {
    "Select a quick template...": "",
    "📄 Summarize Attached Document": "Summarize the key points, dates, and action items from the attached document in bullet points.",
    "📊 Query Database Records": "Show me a summary table of records from the available database tables.",
    "🌐 Draft Official Notice (HTML)": "Draft a clean, responsive HTML official public notice with a header, summary table, and contact footer.",
    "🔍 Latest Policy / News Check": "Search the web for the latest updates on this topic and provide cited source links.",
    "🧮 Advanced Mathematics & Calculations": (
        "Act as an advanced mathematics tutor and problem-solving assistant. Solve the user's "
        "mathematics problem accurately and show the complete step-by-step method. First identify "
        "the topic and given values, then state the relevant definitions, assumptions, and formulas. "
        "Show each algebraic or numerical step clearly; preserve exact fractions and symbolic forms "
        "where possible, and round decimals only when requested or necessary. Cover advanced topics "
        "such as algebra, equations and inequalities, functions, trigonometry, limits, differentiation, "
        "integration, differential equations, matrices, vectors, linear algebra, complex numbers, "
        "sequences and series, probability, statistics, numerical methods, and optimization. "
        "For calculus, explain the rule used; for matrices, show dimensions and operations; for "
        "statistics and probability, define variables and assumptions. Include a final answer, a "
        "substitution or independent check when practical, units where relevant, and a short "
        "interpretation of the result. If the question is ambiguous or missing essential values, "
        "ask one concise clarification instead of inventing data. Reply in the same language as "
        "the user, while retaining standard mathematical notation. Do not fabricate proofs or results."
    ),
}

TONE_TEMPS = {
    "🎯 Precise & Analytical (0.1)": 0.1,
    "⚖️ Balanced & Helpful (0.4)": 0.4,
    "🎨 Creative & Expressive (0.8)": 0.8,
}


# ------------------------------------------------------------------ SQLite Thread Storage
def init_chat_tables(db_path: str):
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS chat_threads (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                title TEXT NOT NULL,
                pinned INTEGER DEFAULT 0,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                sql_query TEXT,
                citations_json TEXT,
                created_at REAL NOT NULL,
                FOREIGN KEY (thread_id) REFERENCES chat_threads(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS shared_links (
                token TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                title TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            """)
        conn.commit()
    finally:
        conn.close()


def _create_thread(db_path: str, username: str, title: str = "New Conversation") -> str:
    tid = str(uuid.uuid4())
    now = time.time()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO chat_threads (id, username, title, pinned, updated_at) VALUES (?, ?, ?, 0, ?)",
            (tid, username, title, now),
        )
        conn.execute(
            "INSERT INTO chat_messages (thread_id, role, content, created_at) VALUES (?, 'assistant', ?, ?)",
            (
                tid,
                "Hello! I am your AI Workspace Assistant. Ask questions, drag & drop files, dictate via voice, or open the split-screen Canvas.",
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return tid


def _list_threads(db_path: str, username: str, search: str = "") -> list[dict]:
    conn = sqlite3.connect(db_path)
    try:
        if search.strip():
            q = f"%{search.strip()}%"
            rows = conn.execute(
                """
                SELECT DISTINCT t.id, t.title, t.pinned, t.updated_at
                FROM chat_threads t
                LEFT JOIN chat_messages m ON m.thread_id = t.id
                WHERE t.username = ? AND (t.title LIKE ? OR m.content LIKE ?)
                ORDER BY t.pinned DESC, t.updated_at DESC
                """,
                (username, q, q),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title, pinned, updated_at FROM chat_threads WHERE username = ? ORDER BY pinned DESC, updated_at DESC",
                (username,),
            ).fetchall()
        return [
            {"id": r[0], "title": r[1], "pinned": bool(r[2]), "updated_at": r[3]}
            for r in rows
        ]
    finally:
        conn.close()


def _load_messages(db_path: str, thread_id: str) -> list[dict]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, role, content, sql_query, citations_json FROM chat_messages WHERE thread_id = ? ORDER BY id ASC",
            (thread_id,),
        ).fetchall()
        msgs = []
        for r in rows:
            df = None
            sql_q = r[3] or ""
            if sql_q and is_safe_select(sql_q) and not INTERNAL_SQL.search(sql_q):
                try:
                    df = pd.read_sql_query(sql_q, conn)
                except Exception:
                    df = None
            msgs.append(
                {
                    "id": r[0],
                    "role": r[1],
                    "content": r[2],
                    "sql_query": sql_q or None,
                    "dataframe": df,
                    "citations": json.loads(r[4]) if r[4] else [],
                    "images": [],
                }
            )
        return msgs
    finally:
        conn.close()


def _save_message(
    db_path: str,
    thread_id: str,
    role: str,
    content: str,
    sql_query: str = "",
    citations: list[dict] | None = None,
    auto_title: str | None = None,
):
    now = time.time()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO chat_messages (thread_id, role, content, sql_query, citations_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                thread_id,
                role,
                content,
                sql_query or None,
                json.dumps(citations or []),
                now,
            ),
        )
        if auto_title:
            conn.execute(
                "UPDATE chat_threads SET title = ?, updated_at = ? WHERE id = ? AND title = 'New Conversation'",
                (auto_title[:48], now, thread_id),
            )
        else:
            conn.execute(
                "UPDATE chat_threads SET updated_at = ? WHERE id = ?", (now, thread_id)
            )
        conn.commit()
    finally:
        conn.close()


def _truncate_thread_from(
    db_path: str, thread_id: str, message_id: int, inclusive: bool = True
):
    op = ">=" if inclusive else ">"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            f"DELETE FROM chat_messages WHERE thread_id = ? AND id {op} ?",
            (thread_id, message_id),
        )
        conn.commit()
    finally:
        conn.close()


def render_sidebar_threads(db_path: str, username: str):
    """Sidebar thread management: New, Search, Pin, Rename, Delete."""
    st.subheader("💬 Chat Threads")
    if st.button("➕ New Chat (Ctrl+K)", use_container_width=True, type="primary"):
        st.session_state["active_thread_id"] = _create_thread(db_path, username)
        st.rerun()

    search_q = st.text_input(
        "🔍 Search threads...",
        placeholder="Keyword or title",
        label_visibility="collapsed",
    )
    threads = _list_threads(db_path, username, search_q)

    if not threads and not search_q:
        tid = _create_thread(db_path, username)
        st.session_state["active_thread_id"] = tid
        threads = _list_threads(db_path, username)

    active_id = st.session_state.get("active_thread_id")
    if threads and (not active_id or not any(t["id"] == active_id for t in threads)):
        active_id = threads[0]["id"]
        st.session_state["active_thread_id"] = active_id

    for t in threads:
        is_active = t["id"] == active_id
        pin_icon = "📌 " if t["pinned"] else ""
        label = f"{pin_icon}{t['title']}"
        c1, c2 = st.columns([5, 1])
        with c1:
            if st.button(
                label,
                key=f"sel_th_{t['id']}",
                use_container_width=True,
                type="primary" if is_active else "secondary",
            ):
                st.session_state["active_thread_id"] = t["id"]
                st.rerun()
        with c2:
            with st.popover("⋮"):
                if st.button(
                    "📌 Unpin" if t["pinned"] else "📌 Pin",
                    key=f"pin_{t['id']}",
                    use_container_width=True,
                ):
                    conn = sqlite3.connect(db_path)
                    conn.execute(
                        "UPDATE chat_threads SET pinned = ? WHERE id = ?",
                        (0 if t["pinned"] else 1, t["id"]),
                    )
                    conn.commit()
                    conn.close()
                    st.rerun()
                new_name = st.text_input(
                    "Rename", value=t["title"], key=f"ren_in_{t['id']}"
                )
                if st.button(
                    "💾 Save Name", key=f"ren_btn_{t['id']}", use_container_width=True
                ):
                    if new_name.strip():
                        conn = sqlite3.connect(db_path)
                        conn.execute(
                            "UPDATE chat_threads SET title = ? WHERE id = ?",
                            (new_name.strip()[:60], t["id"]),
                        )
                        conn.commit()
                        conn.close()
                        st.rerun()
                if st.button(
                    "🗑️ Delete", key=f"del_{t['id']}", use_container_width=True
                ):
                    conn = sqlite3.connect(db_path)
                    conn.execute(
                        "DELETE FROM chat_messages WHERE thread_id = ?", (t["id"],)
                    )
                    conn.execute("DELETE FROM chat_threads WHERE id = ?", (t["id"],))
                    conn.commit()
                    conn.close()
                    if st.session_state.get("active_thread_id") == t["id"]:
                        st.session_state.pop("active_thread_id", None)
                    st.rerun()


# ------------------------------------------------------------------ Search, Files & Web Citations
def _extract_keywords(prompt: str) -> list[str]:
    text = "".join(
        (
            ch
            if ch in ("-", "\u200d", "\u200c") or unicodedata.category(ch)[0] in "LMN"
            else " "
        )
        for ch in prompt
    )
    keywords: list[str] = []
    for token in text.split():
        w = token.strip("-").lower()
        if len(w) > 3 and w not in STOP_WORDS and w not in keywords:
            keywords.append(w)
    return keywords[:8]


def _best_window(text: str, keywords: list[str], limit: int) -> str:
    if len(text) <= limit or not keywords:
        return text[:limit]
    low = text.lower()
    starts = []
    for kw in keywords:
        pos, n = low.find(kw), 0
        while pos != -1 and n < 50:
            starts.append(pos)
            pos, n = low.find(kw, pos + 1), n + 1
    if not starts:
        return text[:limit]
    best_score, best_start = -1, 0
    for pos in starts:
        start = max(0, pos - limit // 5)
        window = low[start : start + limit]
        sc = sum(kw in window for kw in keywords)
        if sc > best_score:
            best_score, best_start = sc, start
    if best_start > 0:
        nxt = text.find(" ", best_start)
        if 0 <= nxt < best_start + 30:
            best_start = nxt + 1
    return ("... " if best_start > 0 else "") + text[best_start : best_start + limit]


def _clean_snippet(text: str, limit: int, keywords: list[str] | None = None) -> str:
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", str(text))
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"(.)\1{4,}", r"\1\1\1", text)
    text = _best_window(text, keywords or [], limit)
    if len(text) > 80 and len(set(text.split())) < 8:
        return ""
    return text


def _pick_images(
    db_path: str,
    keywords: list[str],
    hits: list[dict],
    wants_image: bool,
    wants_picture: bool,
) -> list[dict]:
    if wants_image:
        chosen = [h for h in hits if h["has_data"] and h["score"] >= 1]
    else:
        chosen = [
            h
            for h in hits
            if h["has_data"]
            and (
                (h["kind"] == "image" and h["head"] >= 1)
                or (h["kind"] == "pdf" and h["body"] >= 3)
            )
        ]
    if not keywords and wants_picture:
        chosen = library.latest_images(db_path, MAX_IMAGES)
    images = []
    for h in chosen[:MAX_IMAGES]:
        data = library.get_item_image(db_path, h["id"])
        if data:
            images.append(dict(h, bytes=data))
    return images


def _search_local_documents(
    db_path: str, keywords: list[str], library_items: list[dict], shown_ids: set
) -> str:
    candidates = []
    conn = sqlite3.connect(db_path)
    try:
        if keywords:
            params = [f"%{kw}%" for kw in keywords]
            pdf_clause = " OR ".join(["content LIKE ?"] * len(keywords))
            web_clause = " OR ".join(["p.content LIKE ?"] * len(keywords))
            try:
                for fn, pg, content in conn.execute(
                    f"SELECT filename, page_number, content FROM government_services WHERE {pdf_clause} LIMIT 30;",
                    params,
                ):
                    candidates.append((f"", content, None))
            except sqlite3.Error:
                pass
            try:
                for title, url, content in conn.execute(
                    f"SELECT s.title, s.url, p.content FROM web_pages p JOIN web_sources s ON s.id = p.source_id WHERE {web_clause} LIMIT 40;",
                    params,
                ):
                    candidates.append(
                        (f"[Website: {title or url} - {url}]", content, None)
                    )
            except sqlite3.Error:
                pass

        for h in library_items or []:
            what = "Image" if h["kind"] == "image" else f"PDF page {h['page']}"
            prefix = "Shown to the user: " if h["id"] in shown_ids else "Library: "
            content = " ".join(
                x for x in (h["description"], h["ai_text"], h["text_content"]) if x
            )
            candidates.append(
                (f"[{prefix}{what} - {h['title']}]", content or h["title"], h["id"])
            )

        def score(item):
            low = str(item[1]).lower()
            return sum(kw in low for kw in keywords)

        shown = [c for c in candidates if c[2] in shown_ids]
        others = sorted(
            (c for c in candidates if c[2] not in shown_ids), key=score, reverse=True
        )

        snippets = []
        for label, content, _ in (shown + others)[:4]:
            cleaned = _clean_snippet(content, 650, keywords)
            if cleaned:
                snippets.append(f"{label}\n{cleaned}")
        return "\n\n".join(snippets)
    finally:
        conn.close()


def _get_schema(db_path: str) -> str:
    conn = sqlite3.connect(db_path)
    try:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
        ).fetchall()
        lines = []
        for (t_name,) in tables:
            if t_name in HIDDEN_FROM_SQL_SCHEMA:
                continue
            lines.append(f"Table: {t_name}")
            for c in conn.execute(f'PRAGMA table_info("{t_name}");').fetchall():
                lines.append(f"  - {c[1]} ({c[2]})")
        return "\n".join(lines)
    finally:
        conn.close()


def _live_web_search(query: str, max_results: int = 4) -> list[dict]:
    """Fetch live web search citations using DuckDuckGo."""
    try:
        from duckduckgo_search import DDGS

        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        return [
            {
                "title": r.get("title", "Web Source"),
                "url": r.get("href", ""),
                "snippet": r.get("body", ""),
            }
            for r in results
            if r.get("href")
        ]
    except Exception:
        return []


def _describe_attachment_image(data: bytes, prompt: str, llm_cfg: dict, vision_model: str, timeout: int = 180) -> str:
    """Read an uploaded image with model fallback and bounded retries for temporary failures."""
    selected_model = llm.resolve_vision_model(llm_cfg, vision_model)
    ready, reason = llm.vision_ready(llm_cfg, selected_model)
    if not ready:
        raise llm.LLMError(reason + " (Image attachments require an image-capable model.)")

    candidates = [selected_model]
    candidates.extend(
        model for model in llm.vision_candidates(llm_cfg, exclude=(selected_model,))
        if model not in candidates
    )
    last_error = None
    for candidate in candidates[:4]:
        for attempt in range(3):
            try:
                result = llm.describe_image(
                    llm_cfg, data, prompt, candidate, timeout=timeout
                )
                if not str(result or "").strip():
                    raise llm.LLMError(
                        f"Vision model '{candidate}' returned no readable text.",
                        kind="no_vision",
                    )
                llm.remember_vision_model(llm_cfg, candidate)
                return result
            except llm.LLMError as error:
                last_error = error
                if error.kind in ("rate_limit", "temporary") and attempt < 2:
                    time.sleep(min(2 ** (attempt + 1), 8))
                    continue
                if error.kind in ("no_model", "no_vision"):
                    break
                raise

    if last_error:
        raise llm.LLMError(
            "Image processing failed after trying the configured vision model "
            "and available alternatives. Last error: " + str(last_error)
        ) from last_error
    raise llm.LLMError(
        "No compatible image-capable model is available. Configure LLM_VISION_MODEL "
        "in Streamlit Secrets with a provider-supported vision model."
    )

def _parse_uploaded_attachments(files, llm_cfg: dict, vision_model: str) -> str:
    """Extract text and OCR scanned PDF pages, preserving mathematical notation where possible."""
    if not files:
        return ""
    vision_model = llm.resolve_vision_model(llm_cfg, vision_model)
    blocks = []
    for f in files:
        name = f.name
        lower = name.lower()
        data = f.getvalue()
        try:
            if lower.endswith(".pdf"):
                reader = pypdf.PdfReader(io.BytesIO(data))
                # Keep page numbers intact and inspect each page independently. A PDF may
                # contain selectable text on some pages and scanned images on others.
                page_limit = 40
                pages = list(reader.pages[:page_limit])
                pages_txt = [p.extract_text() or "" for p in pages]
                page_results = {
                    i: text.strip()
                    for i, text in enumerate(pages_txt)
                    if text.strip()
                }
                # OCR every low-text page, not just the first pages of the document.
                # This catches mixed PDFs and later pages such as page 20 of exam papers.
                ocr_page_indexes = [
                    i for i, text in enumerate(pages_txt)
                    if len(text.strip()) < 180
                ][:40]
                ocr_errors = []
                if ocr_page_indexes:
                    try:
                        import pypdfium2 as pdfium

                        pdf = pdfium.PdfDocument(data)
                        try:
                            for page_no in ocr_page_indexes:
                                page = pdf[page_no]
                                try:
                                    pil_image = page.render(scale=2.5).to_pil().convert("RGB")
                                    image_buffer = io.BytesIO()
                                    pil_image.save(image_buffer, format="JPEG", quality=92)
                                    page_text = _describe_attachment_image(
                                        image_buffer.getvalue(),
                                        "Carefully read this complete scanned mathematics examination page. "
                                        "Transcribe every visible question, Sinhala text, mathematical "
                                        "symbol, diagram label, equation, table, and answer choice. "
                                        "Preserve the original question numbering and notation. Do not "
                                        "solve the questions. If any part is unreadable, mark that part "
                                        "as [unreadable] rather than guessing.",
                                        llm_cfg,
                                        vision_model,
                                        timeout=240,
                                    )
                                    page_results[page_no] = page_text.strip()
                                except Exception as page_error:
                                    ocr_errors.append(f"page {page_no + 1}: {page_error}")
                                finally:
                                    page.close()
                        finally:
                            pdf.close()
                    except Exception as ocr_error:
                        ocr_errors.append(f"PDF OCR setup failed: {ocr_error}")

                extracted = "\n\n".join(
                    f"[Page {page_no + 1}]\n{page_results[page_no]}"
                    for page_no in sorted(page_results)
                )
                if len(reader.pages) > page_limit:
                    extracted += (
                        f"\n\n[Notice: only the first {page_limit} pages were processed; "
                        f"the PDF contains {len(reader.pages)} pages.]"
                    )
                if ocr_errors:
                    extracted += "\n\n[OCR diagnostics]\n" + "\n".join(ocr_errors)
                blocks.append(
                    f"[Attached PDF: {name} | Pages: {len(reader.pages)}]\n"
                    + (extracted[:24000] if extracted.strip() else
                       "[No readable text was extracted. Check that a working image-capable LLM_VISION_MODEL is configured in Streamlit Secrets.]")
                )
            elif lower.endswith(".csv"):
                df = pd.read_csv(io.BytesIO(data))
                blocks.append(
                    f"[Attached CSV: {name} | Shape: {df.shape}]\nColumns: {list(df.columns)}\nSample:\n{df.head(15).to_markdown(index=False)}"
                )
            elif lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
                try:
                    desc = _describe_attachment_image(
                        data,
                        "Carefully inspect this complete uploaded image. Transcribe all visible text, "
                        "mathematical expressions, Sinhala or Tamil writing, diagrams, tables, labels, "
                        "question numbers, and answer choices accurately. Preserve mathematical "
                        "notation and line breaks. Do not solve the problem; transcribe it faithfully. "
                        "If a small part is unreadable, mark only that part as [unreadable].",
                        llm_cfg,
                        vision_model,
                        timeout=240,
                    )
                    blocks.append(f"[Attached Image Analysis: {name}]\n{desc}")
                except llm.LLMError as image_error:
                    blocks.append(
                        f"[Attached Image: {name} | Vision processing failed: {image_error}]"
                    )
            else:
                blocks.append(
                    f"[Attached Document: {name}]\n"
                    + data.decode("utf-8", errors="replace")[:12000]
                )
        except Exception as e:
            blocks.append(f"[Attached File: {name} - Error reading: {e}]")
    return "\n\n".join(blocks)


def _export_pdf_bytes(title: str, markdown_text: str) -> bytes:
    """Create a Unicode PDF with Noto Sans Sinhala and HarfBuzz text shaping."""
    from fpdf import FPDF
    import tempfile
    import requests

    font_path = os.path.join(tempfile.gettempdir(), "NotoSansSinhala.ttf")
    if not os.path.isfile(font_path) or os.path.getsize(font_path) < 10000:
        font_url = (
            "https://raw.githubusercontent.com/google/fonts/main/"
            "ofl/notosanssinhala/NotoSansSinhala%5Bwdth%2Cwght%5D.ttf"
        )
        response = requests.get(font_url, timeout=30)
        response.raise_for_status()
        if len(response.content) < 10000:
            raise RuntimeError("Could not download the Unicode Sinhala PDF font.")
        with open(font_path, "wb") as font_file:
            font_file.write(response.content)

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_font("NotoSinhala", fname=font_path)
    try:
        pdf.set_text_shaping(use_shaping_engine=True, direction="ltr", script="Sinh", language="si")
    except Exception as exc:
        raise RuntimeError(
            "Sinhala PDF text shaping is unavailable. Install the uharfbuzz dependency."
        ) from exc

    pdf.add_page()
    pdf.set_font("NotoSinhala", size=15)
    pdf.multi_cell(0, 9, str(title))
    pdf.ln(4)
    pdf.set_font("NotoSinhala", size=10)
    clean_text = re.sub(r"[#*`]", "", str(markdown_text))
    pdf.multi_cell(0, 7, clean_text)
    return bytes(pdf.output())


def _export_html_bytes(title: str, markdown_text: str) -> bytes:
    """Create a UTF-8 HTML document with Markdown tables and Unicode script fonts."""
    import html as html_lib
    import markdown

    body = markdown.markdown(
        markdown_text,
        extensions=["tables", "fenced_code", "sane_lists"],
        output_format="html5",
    )
    safe_title = html_lib.escape(str(title))
    page = f"""<!doctype html>
<html lang="si">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title}</title>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Sinhala:wght@400;700&family=Noto+Sans+Tamil:wght@400;700&family=Noto+Sans+Devanagari:wght@400;700&family=Noto+Sans+Arabic:wght@400;700&display=swap" rel="stylesheet">
<style>
body{{font-family:'Noto Sans Sinhala','Noto Sans Tamil','Noto Sans Devanagari','Noto Sans Arabic','Segoe UI',sans-serif;line-height:1.75;max-width:1000px;margin:36px auto;padding:0 24px;color:#202124}}
h1,h2,h3{{line-height:1.35}} table{{border-collapse:collapse;width:100%;margin:18px 0}}
th,td{{border:1px solid #cbd5e1;padding:9px 12px;text-align:left;vertical-align:top}}
th{{background:#eef2ff}} pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f5f5;padding:14px;border-radius:8px}}
code{{overflow-wrap:anywhere}} img{{max-width:100%}}
@media print{{body{{max-width:none;margin:12mm;padding:0}} a{{color:inherit;text-decoration:none}}}}
</style>
</head><body><h1>{safe_title}</h1>{body}</body></html>"""
    return page.encode("utf-8-sig")


# ------------------------------------------------------------------ Multi-Language TTS & STT
from voice_ui import render_message_tools as _vui_tools, render_stt_bar as _vui_stt, render_assets as _vui_assets

_PROFILE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "assistant_profile.jpg")
ASSISTANT_AVATAR = _PROFILE_PATH if os.path.exists(_PROFILE_PATH) else "🤖"


def _avatar_for(role):
    """Profile picture for chat messages: the character for the assistant, default icon for the user."""
    return ASSISTANT_AVATAR if role == "assistant" else None


def _render_message_tools(text: str, msg_index: int, llm_cfg: dict | None = None):
    """Copy, translate-to-language, and listen controls for an AI message."""
    _vui_tools(text, msg_index, llm_cfg)


def _render_stt_bar(disabled: bool):
    """Browser-based multilingual voice dictation (🎤 Speak)."""
    _vui_stt(disabled)


# ------------------------------------------------------------------ Public Share View
def render_shared_thread_view(db_path: str, token: str):
    _vui_assets()
    st.title("🔗 Shared AI Conversation")
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT title, snapshot_json, created_by, created_at FROM shared_links WHERE token = ?",
            (token,),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        st.error("This share link is invalid or has expired.")
        return

    title, snap_json, author, ts = row
    st.caption(
        f"Shared by **{author}** · {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(ts))}"
    )
    st.subheader(title)
    messages = json.loads(snap_json)
    for idx, m in enumerate(messages):
        with st.chat_message(m["role"], avatar=_avatar_for(m["role"])):
            st.markdown(m["content"])
            if m.get("sql_query"):
                st.code(m["sql_query"], language="sql")
            if m.get("citations"):
                cols = st.columns(min(len(m["citations"]), 4))
                for c, cit in zip(cols, m["citations"]):
                    c.markdown(f"**[{cit['title'][:38]}]({cit['url']})**")
            if m["role"] == "assistant":
                _render_message_tools(m["content"], idx)


# ------------------------------------------------------------------ Split-Screen Canvas / Artifacts
def _extract_latest_artifact(text: str) -> str:
    """Pull the largest code block (HTML/React/SQL/Python) into the Canvas, or the whole reply
    when it is a long document with no code block. This never looks at which language the text
    is written in, so it works the same way for Sinhala, Tamil, English or any other language."""
    blocks = re.findall(r"```(?:\w+)?\n(.*?)```", text, re.DOTALL)
    if blocks:
        return max(blocks, key=len).strip()
    return text.strip()


_CANVAS_DOC_MIN_CHARS = 350  # a reply at least this long counts as a "document", any language


def _should_auto_open_canvas(text: str) -> bool:
    """True for a fenced code block of any size, or for plain text long enough to be a document.
    Counting characters (not words) is language-neutral: it works the same for scripts that don't
    use spaces between words (e.g. Sinhala run together with few spaces) as it does for English."""
    return "```" in text or len(text.strip()) >= _CANVAS_DOC_MIN_CHARS


def _render_canvas_pane(thread_title: str):
    st.subheader("🎨 Split-Screen Canvas / Artifact")
    if "canvas_content" not in st.session_state:
        st.session_state["canvas_content"] = (
            "# Draft Document\n\nGenerate code or a document in chat, or edit directly here."
        )

    view_mode = st.radio(
        "Workspace Mode",
        ["✏️ Editor", "📖 Markdown Preview", "🌐 Live HTML / JS Preview"],
        horizontal=True,
        label_visibility="collapsed",
    )

    if view_mode == "✏️ Editor":
        st.session_state["canvas_content"] = st.text_area(
            "Canvas Content",
            value=st.session_state["canvas_content"],
            height=460,
            label_visibility="collapsed",
        )
    elif view_mode == "📖 Markdown Preview":
        with st.container(border=True, height=460):
            st.markdown(st.session_state["canvas_content"])
    else:
        html_code = st.session_state["canvas_content"]
        if "<html" not in html_code.lower():
            html_code = f"<!DOCTYPE html><html><body style='font-family:sans-serif;padding:16px;'>{html_code}</body></html>"
        # Isolated iframe supports HTML/CSS/JS consistently across Streamlit versions.
        components.html(html_code, height=460, scrolling=True)

    # Export Canvas. UTF-8 downloads preserve Sinhala, Tamil and other Unicode scripts.
    c1, c2, c3, c4 = st.columns(4)
    content = st.session_state["canvas_content"]
    c1.download_button(
        "⬇️ .MD",
        data=content.encode("utf-8-sig"),
        file_name="canvas_draft.md",
        mime="text/markdown; charset=utf-8",
        use_container_width=True,
    )
    c2.download_button(
        "⬇️ .TXT",
        data=content.encode("utf-8-sig"),
        file_name="canvas_draft.txt",
        mime="text/plain; charset=utf-8",
        use_container_width=True,
    )
    c3.download_button(
        "⬇️ .HTML (Unicode)",
        data=_export_html_bytes(thread_title, content),
        file_name="canvas_draft.html",
        mime="text/html; charset=utf-8",
        use_container_width=True,
    )
    if c4.download_button(
        "⬇️ .PDF",
        data=_export_pdf_bytes(thread_title, content),
        file_name="canvas_draft.pdf",
        mime="application/pdf",
        use_container_width=True,
        help="Export a Unicode PDF using the Noto Sans Sinhala font.",
    ) is False:
        pass


# ------------------------------------------------------------------ Main AI Chat Interface
def render_ai_chat_interface(
    db_path: str, llm_cfg: dict, user_role: str, username: str
):
    # Publish the talking-avatar image to the parent page before Listen controls render.
    _vui_assets()
    # Responsive chat layout: prevent tables and toolbar columns from becoming
    # extremely narrow on phones; tables can scroll horizontally when needed.
    st.markdown(
        """<style>
        /* Fluid page width: desktop, tablet and phone */
        [data-testid="stMainBlockContainer"], section.main > div.block-container {
          width:100%; max-width:1500px; margin-inline:auto;
          padding-inline:clamp(.65rem,2.2vw,2rem);
        }
        [data-testid="stChatMessage"] { min-width:0; max-width:100%; }
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] {
          min-width:0; max-width:100%; overflow-wrap:anywhere;
        }
        [data-testid="stChatMessage"] table {
          display:block; width:100%; max-width:100%; overflow-x:auto;
          border-collapse:collapse; -webkit-overflow-scrolling:touch;
        }
        [data-testid="stChatMessage"] th,
        [data-testid="stChatMessage"] td {
          min-width:clamp(110px,16vw,190px); max-width:68vw;
          padding:clamp(6px,.8vw,12px); vertical-align:top;
          overflow-wrap:anywhere;
        }
        /* Tablet landscape and smaller: wrap controls into comfortable rows */
        @media (max-width: 1024px) {
          [data-testid="stHorizontalBlock"] { flex-wrap:wrap; gap:.6rem; }
          [data-testid="stHorizontalBlock"] > [data-testid="column"] {
            flex:1 1 30%; min-width:150px;
          }
          [data-testid="stChatMessage"] { padding:.55rem .35rem; }
        }
        /* Phones: two-column controls, full-width chat and compact spacing */
        @media (max-width: 600px) {
          [data-testid="stMainBlockContainer"], section.main > div.block-container {
            padding-inline:.55rem; padding-top:.65rem;
          }
          [data-testid="stHorizontalBlock"] { gap:.45rem; }
          [data-testid="stHorizontalBlock"] > [data-testid="column"] {
            flex:1 1 46%; min-width:calc(50% - .5rem);
          }
          [data-testid="stChatMessage"] { padding:.45rem .25rem; }
          [data-testid="stChatMessage"] th,
          [data-testid="stChatMessage"] td {
            min-width:125px; max-width:72vw; padding:6px 8px;
          }
          [data-testid="stChatInput"] textarea {
            font-size:16px !important; line-height:1.45;
          }
        }
        </style>""",
        unsafe_allow_html=True,
    )
    active_tid = st.session_state.get("active_thread_id")
    if not active_tid:
        active_tid = _create_thread(db_path, username)
        st.session_state["active_thread_id"] = active_tid

    # --- TOP PRODUCTIVITY HEADER BAR ---
    h1, h2, h3, h4, h5 = st.columns([2.2, 1.8, 1.3, 1.2, 1.2])
    with h1:
        custom_model = st.text_input(
            "🤖 Model",
            value=st.session_state.get("override_model", llm_cfg["model"]),
            help="Switch between fast models (e.g., llama3, gpt-4o-mini) and reasoning models (e.g., o3-mini, deepseek-r1).",
        )
        st.session_state["override_model"] = custom_model.strip()
        active_llm_cfg = dict(llm_cfg, model=custom_model.strip() or llm_cfg["model"])

    with h2:
        persona_name = st.selectbox("🎭 System Persona", list(PERSONAS.keys()))
    with h3:
        tone_label = st.selectbox("🎚️ Tone", list(TONE_TEMPS.keys()), index=1)
        temperature = TONE_TEMPS[tone_label]
    with h4:
        st.write("")
        use_web = st.toggle(
            "🌐 Web Search", value=False, help="Fetch live web citations"
        )
    with h5:
        st.write("")
        show_canvas = st.toggle(
            "🎨 Canvas", value=st.session_state.get("show_canvas", False)
        )
        st.session_state["show_canvas"] = show_canvas

    if persona_name == "⚙️ Custom System Persona":
        custom_sys = st.text_area(
            "Custom System Instructions",
            value=st.session_state.get(
                "custom_system_prompt", "You are a helpful AI assistant."
            ),
            height=68,
        )
        st.session_state["custom_system_prompt"] = custom_sys
        base_persona = custom_sys
    else:
        base_persona = PERSONAS[persona_name]

    # Export & Public Share Bar
    messages = _load_messages(db_path, active_tid)
    conn = sqlite3.connect(db_path)
    t_row = conn.execute(
        "SELECT title FROM chat_threads WHERE id = ?", (active_tid,)
    ).fetchone()
    conn.close()
    thread_title = t_row[0] if t_row else "Conversation"

    exp1, exp2, exp3, exp4, exp5, _ = st.columns([1, 1, 1.2, 1.1, 1.4, 2.3])
    full_md = f"# {thread_title}\n\n" + "\n\n---\n\n".join(
        f"**{m['role'].upper()}**:\n{m['content']}" for m in messages
    )
    exp1.download_button(
        "📥 Export MD",
        data=full_md.encode("utf-8-sig"),
        file_name=f"{thread_title}.md",
        mime="text/markdown; charset=utf-8",
        use_container_width=True,
    )
    exp2.download_button(
        "📥 Export TXT",
        data=full_md.encode("utf-8-sig"),
        file_name=f"{thread_title}.txt",
        mime="text/plain; charset=utf-8",
        use_container_width=True,
    )
    exp3.download_button(
        "📥 Export HTML",
        data=_export_html_bytes(thread_title, full_md),
        file_name=f"{thread_title}.html",
        mime="text/html; charset=utf-8",
        use_container_width=True,
    )
    exp4.download_button(
        "📥 Export PDF",
        data=_export_pdf_bytes(thread_title, full_md),
        file_name=f"{thread_title}.pdf",
        mime="application/pdf",
        use_container_width=True,
        help="Export a Unicode PDF using the Noto Sans Sinhala font.",
    )
    with exp5:
        with st.popover("🔗 Share Link", use_container_width=True):
            if st.button("Generate Public Read-Only Link", use_container_width=True):
                tok = uuid.uuid4().hex[:12]
                snap = [
                    {
                        "role": m["role"],
                        "content": m["content"],
                        "sql_query": m["sql_query"],
                        "citations": m["citations"],
                    }
                    for m in messages
                ]
                conn = sqlite3.connect(db_path)
                conn.execute(
                    "INSERT INTO shared_links (token, thread_id, title, snapshot_json, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        tok,
                        active_tid,
                        thread_title,
                        json.dumps(snap),
                        username,
                        time.time(),
                    ),
                )
                conn.commit()
                conn.close()
                st.session_state["last_share_token"] = tok
            if st.session_state.get("last_share_token"):
                st.code(
                    f"?share={st.session_state['last_share_token']}", language="text"
                )
                st.caption(
                    "Append this query parameter to your app URL to share read-only."
                )

    problem = llm.config_problem(active_llm_cfg)
    if problem:
        st.error(problem)

    # --- SPLIT SCREEN LAYOUT (Chat Left | Canvas Right) ---
    if show_canvas:
        chat_col, canvas_col = st.columns([1.15, 1])
    else:
        chat_col, canvas_col = st.container(), None

    if canvas_col is not None:
        with canvas_col:
            _render_canvas_pane(thread_title)

    with chat_col:
        chat_container = st.container(height=470) if show_canvas else st.container()
        with chat_container:
            for idx, msg in enumerate(messages):
                with st.chat_message(msg["role"], avatar=_avatar_for(msg["role"])):
                    # Inline prompt editor if user clicked Edit on this message
                    if st.session_state.get("editing_msg_id") == msg["id"]:
                        edited_txt = st.text_area(
                            "Edit prompt",
                            value=msg["content"],
                            key=f"ed_box_{msg['id']}",
                        )
                        ec1, ec2 = st.columns([1, 5])
                        if ec1.button(
                            "Send Edit", key=f"ed_save_{msg['id']}", type="primary"
                        ):
                            st.session_state.pop("editing_msg_id", None)
                            _truncate_thread_from(
                                db_path, active_tid, msg["id"], inclusive=True
                            )
                            st.session_state["pending_prompt"] = edited_txt
                            st.rerun()
                        if ec2.button("Cancel", key=f"ed_cancel_{msg['id']}"):
                            st.session_state.pop("editing_msg_id", None)
                            st.rerun()
                    else:
                        st.markdown(msg["content"])

                        if msg.get("sql_query"):
                            st.code(msg["sql_query"], language="sql")
                        if (
                            msg.get("dataframe") is not None
                            and not msg["dataframe"].empty
                        ):
                            st.dataframe(msg["dataframe"], width="stretch")

                        # Clickable Web Search Citation Cards
                        if msg.get("citations"):
                            st.caption("🌐 Web Sources:")
                            cit_cols = st.columns(min(len(msg["citations"]), 4))
                            for c_col, cit in zip(cit_cols, msg["citations"]):
                                with c_col:
                                    with st.container(border=True):
                                        st.markdown(
                                            f"**[{cit['title'][:40]}]({cit['url']})**"
                                        )
                                        st.caption(cit["snippet"][:85] + "...")

                        # Message Action Controls
                        if msg["role"] == "user" and idx > 0:
                            if st.button("✏️ Edit", key=f"edit_btn_{msg['id']}"):
                                st.session_state["editing_msg_id"] = msg["id"]
                                st.rerun()
                        elif msg["role"] == "assistant" and idx > 0:
                            ac1, ac2, ac3 = st.columns([1.2, 1.4, 4])
                            if ac1.button("🔄 Regenerate", key=f"regen_{msg['id']}"):
                                prev_user = next(
                                    (
                                        m
                                        for m in reversed(messages[:idx])
                                        if m["role"] == "user"
                                    ),
                                    None,
                                )
                                if prev_user:
                                    _truncate_thread_from(
                                        db_path, active_tid, msg["id"], inclusive=True
                                    )
                                    st.session_state["pending_regen_prompt"] = (
                                        prev_user["content"]
                                    )
                                    st.rerun()
                            if ac2.button("🎨 Send to Canvas", key=f"canv_{msg['id']}"):
                                st.session_state["canvas_content"] = (
                                    _extract_latest_artifact(msg["content"])
                                )
                                st.session_state["show_canvas"] = True
                                st.rerun()
                            _render_message_tools(msg["content"], idx, active_llm_cfg)

        # Unified advanced calculator is available to every authenticated role.
        import advanced_calculator
        with st.expander("🧮 Advanced Scientific & Graphing Calculator", expanded=False):
            advanced_calculator.render_advanced_calculator()

        # --- PROMPT TEMPLATES, ATTACHMENTS, STT & CHAT INPUT ---
        with st.expander("📎 Attach Files / Images & Prompt Templates", expanded=False):
            t_col, f_col = st.columns([1, 1.3])
            with t_col:
                chosen_tpl = st.selectbox(
                    "Quick Prompt Templates", list(PROMPT_TEMPLATES.keys())
                )
                if chosen_tpl != "Select a quick template..." and st.button(
                    "Insert & Send Template"
                ):
                    st.session_state["pending_prompt"] = PROMPT_TEMPLATES[chosen_tpl]
                    st.rerun()
            with f_col:
                dropped_files = st.file_uploader(
                    "Drag & Drop PDFs, CSVs, TXT/MD, or Screenshots",
                    type=["pdf", "csv", "txt", "md", "png", "jpg", "jpeg", "webp"],
                    accept_multiple_files=True,
                    key="chat_drag_drop_files",
                )

        _render_stt_bar(disabled=False)

        # Capture STT voice input if submitted
        stt_prompt = st.query_params.get("stt_prompt", "").strip()
        stt_ts = st.query_params.get("stt_ts", "")
        if stt_prompt and stt_ts != st.session_state.get("last_stt_ts"):
            st.session_state["last_stt_ts"] = stt_ts
            st.query_params.pop("stt_prompt", None)
            st.query_params.pop("stt_ts", None)
            st.session_state["pending_prompt"] = stt_prompt
            st.rerun()

        typed_prompt = st.chat_input(
            "Message AI Workspace... (Enter to send, Shift+Enter for new line)"
        )

        # Determine active prompt (typed, edited, regenerated, or voice/template)
        user_prompt = None
        already_saved_user = False
        if st.session_state.get("pending_regen_prompt"):
            user_prompt = st.session_state.pop("pending_regen_prompt")
            already_saved_user = True
        elif st.session_state.get("pending_prompt"):
            user_prompt = st.session_state.pop("pending_prompt")
        elif typed_prompt:
            user_prompt = typed_prompt

        if user_prompt:
            # Store compact topic keywords, not the full prompt or attachments.
            search_terms = _extract_keywords(user_prompt)
            log_usage_event(
                db_path, username, st.session_state.get("role", "user"),
                "CHAT_SEARCH", " ".join(search_terms[:6])[:180] or "other"
            )
            vision_model = (
                st.session_state.get("vision_model") or llm_cfg["vision_model"]
            )
            attachment_context = _parse_uploaded_attachments(
                dropped_files, active_llm_cfg, vision_model
            )
            display_prompt = user_prompt
            if dropped_files:
                names = ", ".join(f.name for f in dropped_files)
                display_prompt = f"📎 *Attached: {names}*\n\n{user_prompt}"

            if not already_saved_user:
                _save_message(
                    db_path, active_tid, "user", display_prompt, auto_title=user_prompt
                )
                with chat_container:
                    with st.chat_message("user"):
                        st.markdown(display_prompt)

            # Gather context: Local Gov PDFs/Websites + Library Images + Optional Live Web Search
            keywords = _extract_keywords(user_prompt)
            wants_image = bool(IMAGE_INTENT.search(user_prompt))
            wants_picture = bool(PICTURE_WORDS.search(user_prompt))
            hits = library.search_items(db_path, keywords)
            images = _pick_images(db_path, keywords, hits, wants_image, wants_picture)
            shown_ids = {im["id"] for im in images}
            hit_ids = {h["id"] for h in hits}
            library_items = hits + [im for im in images if im["id"] not in hit_ids]
            local_context = _search_local_documents(
                db_path, keywords, library_items, shown_ids
            )
            db_schema = _get_schema(db_path)

            citations = _live_web_search(user_prompt) if use_web else []
            web_context = "\n".join(
                f"- [{c['title']}]({c['url']}): {c['snippet']}" for c in citations
            )

            math_template_prompt = PROMPT_TEMPLATES["🧮 Advanced Mathematics & Calculations"]
            is_math_template = (
                user_prompt.strip() == math_template_prompt.strip()
                or bool(re.search(
                    r"advanced mathematics tutor|problem-solving assistant|solve.{0,40}mathematics problem",
                    user_prompt, re.IGNORECASE,
                ))
            )
            math_attachment_present = bool(attachment_context.strip())
            math_language_hint = (
                "The attached problem text contains Sinhala characters. Answer entirely in Sinhala, "
                "retaining standard mathematical notation and English technical terms only where useful."
                if any("\\u0d80" <= ch <= "\\u0dff" for ch in attachment_context + user_prompt)
                else "Answer in the language used by the actual mathematics question. Never switch to Spanish "
                     "or another language unless the question itself is written in that language."
            )
            math_system_rules = ""
            effective_user_prompt = user_prompt
            if is_math_template:
                math_system_rules = (
                    "\n\nADVANCED MATHEMATICS MODE (highest priority): Act as a rigorous mathematics tutor. "
                    "Identify the topic and all given values, state the applicable definitions and formulas, "
                    "then show every meaningful algebraic/numerical step. Preserve exact forms and fractions; "
                    "check the result by substitution or an independent method when practical. Never invent "
                    "missing values, diagrams, or assumptions. " + math_language_hint
                )
                if math_attachment_present:
                    math_system_rules += (
                        " The attached document is the mathematics question source. Read its extracted/OCR "
                        "content and solve the question(s) visible in it; do not ask the user to retype a question "
                        "that is already readable in the attachment. If it contains many questions, first list "
                        "the question numbers you can read and solve them in order where practical. If only a "
                        "specific question can reasonably be answered at once, ask which question number."
                    )
                    effective_user_prompt = (
                        "Please read the attached mathematics paper and solve the readable question(s) from it. "
                        "Show complete step-by-step working, final answers, and checks where practical. "
                        "If the attachment contains no readable question text, explain that clearly and request "
                        "a clearer PDF or page image."
                    )
                else:
                    effective_user_prompt = (
                        "The user selected Advanced Mathematics mode but has not provided a readable question "
                        "or attachment. Ask them to type the problem or attach the relevant page. Do not give "
                        "a generic welcome or ask for details already present in the conversation."
                    )

            system_prompt = (
                f"{base_persona}{math_system_rules}\n\n"
                "Support rich Markdown, formatted tables, syntax-highlighted code blocks, and LaTeX math ($...$ / $$...$$). "
                "Reply in the language of the actual question or readable attachment, not the language of an old assistant message.\n"
                f"Local Government & Library Excerpts:\n{local_context or 'None'}\n\n"
                f"Attached File Contents:\n{attachment_context or 'None'}\n\n"
                f"Live Web Search Results:\n{web_context or 'None'}\n\n"
                f"SQLite Database Schema:\n{db_schema or 'None'}\n"
                "If the user asks for database records/counts from the SQLite schema, include a valid read-only "
                "SELECT query inside a ```sql code block."
            )

            llm_messages = [{"role": "system", "content": system_prompt}]
            # A fresh template run must not inherit stale assistant language/style from an older thread.
            history = [] if is_math_template else messages[-8:]
            for m in history:
                llm_messages.append({"role": m["role"], "content": m["content"]})
            if not already_saved_user:
                llm_messages.append({"role": "user", "content": effective_user_prompt})


            # --- REAL-TIME STREAMING RESPONSE WITH STOP CONTROL ---
            st.session_state["is_streaming"] = True
            st.session_state["stop_stream"] = False
            full_response = ""

            with chat_container:
                with st.chat_message("assistant", avatar=ASSISTANT_AVATAR):
                    stop_placeholder = st.empty()
                    if stop_placeholder.button(
                        "⏹️ Stop Generating", key="stop_gen_btn"
                    ):
                        st.session_state["stop_stream"] = True

                    def token_generator():
                        nonlocal full_response
                        for chunk in llm.stream_generate(
                            active_llm_cfg, llm_messages, temperature=temperature
                        ):
                            if st.session_state.get("stop_stream"):
                                break
                            full_response += chunk
                            yield chunk

                    try:
                        st.write_stream(token_generator())
                    except Exception as e:
                        full_response += f"\n\n❌ Stream interrupted: {e}"
                        st.error(full_response)
                    finally:
                        stop_placeholder.empty()
                        st.session_state["is_streaming"] = False

                    for im in images:
                        st.image(im["bytes"], caption=im["title"], width=500)

            # Extract and safely execute any generated SQL query
            sql_match = re.search(
                r"```sql\s+(SELECT\b.*?)```", full_response, re.IGNORECASE | re.DOTALL
            )
            sql_query = sql_match.group(1).strip() if sql_match else ""
            if sql_query and (
                not is_safe_select(sql_query) or INTERNAL_SQL.search(sql_query)
            ):
                log_event(db_path, username, "BLOCKED_SQL", sql_query[:500])
                sql_query = ""
            elif sql_query:
                log_event(db_path, username, "AI_SQL_QUERY", sql_query[:500])

            _save_message(
                db_path,
                active_tid,
                "assistant",
                full_response or "(Generation stopped)",
                sql_query=sql_query,
                citations=citations,
            )

            # Auto-populate Canvas for a code block OR a long document, in any language -
            # it used to require BOTH a code fence and 350+ characters, so a long plain-text
            # answer (e.g. a long Sinhala or Tamil document with no code) never opened Canvas.
            if _should_auto_open_canvas(full_response):
                st.session_state["canvas_content"] = _extract_latest_artifact(
                    full_response
                )
                st.session_state["show_canvas"] = True

            st.session_state["last_active"] = time.time()
            st.rerun()
