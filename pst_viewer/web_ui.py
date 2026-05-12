from __future__ import annotations

import os
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db
from .config import (
    DATA_DIR,
    PST_DIR,
    EMBED_BATCH_SIZE,
    SEMANTIC_MIN_SCORE,
    SEMANTIC_SCORE_FLOOR,
    SEMANTIC_LOW_CONF_BEST,
    SEMANTIC_DYNAMIC_DELTA,
)
from .ollama_ai import OllamaClient, normalize
from .outlook_indexer import index_pst
from .search import build_where, split_tokens


# ---- embeddings background job (simple in-process thread) ----
_EMBED_LOCK = threading.Lock()
_EMBED_RUNNING: set[str] = set()


def _retry_locked(fn, attempts: int = 20, base_sleep: float = 0.2):
    """Retry helper for SQLite 'database is locked'."""
    for i in range(attempts):
        try:
            return fn()
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower():
                raise
            time.sleep(base_sleep * (i + 1))
    raise RuntimeError("SQLite reste verrouillée trop longtemps (database is locked).")


def _retrieval_text(text: str, model: str, kind: str) -> str:
    """Prepare retrieval-specific text format for embedding models."""
    raw = (text or "").strip()
    if not raw:
        return raw

    model_l = (model or "").strip().lower()
    if "nomic-embed-text" in model_l:
        prefix = "search_query: " if kind == "query" else "search_document: "
        low = raw.lower()
        if not low.startswith("search_query: ") and not low.startswith("search_document: "):
            return f"{prefix}{raw}"
    return raw


_REPLY_BREAK_RE = re.compile(
    r"(original message|message d'origine|forwarded message|debut du message transfere|on .+ wrote:)",
    flags=re.I,
)
_HEADER_LINE_RE = re.compile(r"^(from|de|sent|envoye|to|a|cc|subject|objet)\s*:", flags=re.I)
_SIGNATURE_LINE_RE = re.compile(r"^(best regards|kind regards|cordialement|merci|thanks|--+)$", flags=re.I)


def _fold_ascii(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text or "")
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return folded.lower()


def _clean_embed_text(text: str, max_chars: int = 2000) -> str:
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""

    out: list[str] = []
    kept = 0
    header_hits = 0

    for line in raw.split("\n"):
        line = line.strip()
        if not line:
            if out and out[-1] != "":
                out.append("")
            continue

        fold_line = _fold_ascii(line)
        if line.startswith(">"):
            continue
        if _REPLY_BREAK_RE.search(fold_line):
            break
        if _HEADER_LINE_RE.match(fold_line):
            header_hits += 1
            if header_hits >= 2:
                break
            continue
        if _SIGNATURE_LINE_RE.match(fold_line) and len(out) >= 6:
            break

        out.append(line)
        kept += len(line) + 1
        if kept >= max_chars:
            break

    cleaned = "\n".join(out).strip()
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned[:max_chars]


def _semantic_hint_tokens(query_text: str) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for tok in split_tokens(query_text):
        folded = _fold_ascii(tok).strip()
        if len(folded) < 3:
            continue
        if folded in seen:
            continue
        tokens.append(folded)
        seen.add(folded)

    folded_query = _fold_ascii(query_text).strip()
    if " " in folded_query and len(folded_query) >= 5 and folded_query not in seen:
        tokens.insert(0, folded_query)

    return tokens


def _embedding_doc_text(row: Any, include_body: bool = False, body_max: int = 2000) -> str:
    subject = _clean_embed_text(str(row["subject"] or ""), max_chars=240)
    folder = _clean_embed_text(str(row["folder"] or ""), max_chars=180)
    snippet = _clean_embed_text(str(row["snippet"] or ""), max_chars=500)
    body = _clean_embed_text(str(row["body"] or ""), max_chars=body_max) if include_body else ""
    if body and snippet and body.startswith(snippet):
        body = body[len(snippet) :].strip()

    parts = []
    if subject:
        parts.append(f"SUBJECT: {subject}")
    if folder:
        parts.append(f"FOLDER: {folder}")
    if snippet:
        parts.append(f"SNIPPET: {snippet}")
    if body:
        parts.append(f"BODY:\n{body}")

    return "\n".join(parts).strip()


def _rebuild_embeddings_thread(pst_id: str, client: OllamaClient, include_body: bool = False) -> None:
    model = client.embed_model

    # Use separate connections for reading and writing to reduce lock contention.
    conn_r = db.connect()
    conn_w = db.connect()
    try:
        total_msgs = conn_r.execute(
            "SELECT COUNT(*) AS c FROM messages WHERE pst_id=?",
            (pst_id,),
        ).fetchone()["c"]

        def _purge_and_init():
            conn_w.execute("DELETE FROM msg_embeddings WHERE pst_id=? AND model=?", (pst_id, model))
            conn_w.execute(
                "UPDATE psts SET last_progress=? WHERE id=?",
                (f"EMBEDDINGS 0/{total_msgs} ({model})", pst_id),
            )
            conn_w.commit()

        _retry_locked(_purge_and_init)

        cur = conn_r.execute(
            "SELECT id, folder, subject, sender, to_, cc, snippet, body FROM messages WHERE pst_id=? ORDER BY id ASC",
            (pst_id,),
        )

        processed = 0
        pending: list[tuple[str, int, str, int, bytes, str]] = []
        embed_batch_size = max(4, min(int(EMBED_BATCH_SIZE or 24), 128))
        write_every = 100

        def _flush_progress():
            def _do():
                if pending:
                    conn_w.executemany(
                        """
                        INSERT OR REPLACE INTO msg_embeddings (pst_id, msg_id, model, dim, vec, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        pending,
                    )
                    pending.clear()
                conn_w.execute(
                    "UPDATE psts SET last_progress=? WHERE id=?",
                    (f"EMBEDDINGS {processed}/{total_msgs} ({model})", pst_id),
                )
                conn_w.commit()

            _retry_locked(_do)

        def _process_embed_batch(rows_batch: list[Any]) -> None:
            nonlocal processed
            if not rows_batch:
                return

            texts = [
                _retrieval_text(_embedding_doc_text(r, include_body=include_body), model, kind="document")
                for r in rows_batch
            ]
            vectors: list[np.ndarray | None]
            try:
                vectors = client.embed_many(texts)
            except Exception:
                vectors = []
                for txt in texts:
                    try:
                        vectors.append(client.embed(txt))
                    except Exception:
                        vectors.append(None)

            for row_i, vec in zip(rows_batch, vectors):
                msg_id = int(row_i["id"])
                if isinstance(vec, np.ndarray) and vec.size > 0:
                    v = vec.astype(np.float32)
                    pending.append((pst_id, msg_id, model, int(v.size), v.tobytes(), db.now_iso()))
                processed += 1
                if processed % write_every == 0:
                    _flush_progress()

        batch_rows: list[Any] = []
        for row in cur:
            batch_rows.append(row)
            if len(batch_rows) >= embed_batch_size:
                _process_embed_batch(batch_rows)
                batch_rows = []

        if batch_rows:
            _process_embed_batch(batch_rows)

        if pending or processed % write_every != 0:
            _flush_progress()

        def _done():
            conn_w.execute(
                "UPDATE psts SET last_progress=? WHERE id=?",
                (f"EMBEDDINGS DONE {processed}/{total_msgs} ({model})", pst_id),
            )
            conn_w.commit()

        _retry_locked(_done)

    finally:
        conn_r.close()
        conn_w.close()
        with _EMBED_LOCK:
            _EMBED_RUNNING.discard(pst_id)


# ---- app ----
app = FastAPI(title="pst_viewer_ai")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


@app.on_event("startup")
def _startup() -> None:
    db.init()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PST_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    client = OllamaClient()
    s = client.status()
    return templates.TemplateResponse(
        "index.html",
        {"request": request, "data_dir": str(DATA_DIR), "ollama_ok": bool(s.get("reachable"))},
    )


@app.get("/pst/{pst_id}", response_class=HTMLResponse)
def pst_page(request: Request, pst_id: str) -> HTMLResponse:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM psts WHERE id=?", (pst_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="PST not found")

        client = OllamaClient()
        s = client.status()

        return templates.TemplateResponse(
            "pst.html",
            {
                "request": request,
                "pst": dict(row),
                "pst_id": pst_id,
                "data_dir": str(DATA_DIR),
                "ollama_ok": bool(s.get("reachable")),
            },
        )
    finally:
        conn.close()


@app.get("/api/psts")
def api_psts() -> Dict[str, Any]:
    conn = db.connect()
    try:
        rows = conn.execute("SELECT * FROM psts ORDER BY created_at DESC").fetchall()
        return {"psts": [dict(r) for r in rows]}
    finally:
        conn.close()


def _safe_pst_filename(name: str) -> str:
    base = Path(name or "upload.pst").name
    base = re.sub(r'[<>:"/\\|?*]', "_", base).strip()
    if not base.lower().endswith(".pst"):
        base += ".pst"
    return base or "upload.pst"


@app.post("/api/psts")
async def api_upload_pst(file: UploadFile = File(...)) -> Dict[str, Any]:
    fname = (file.filename or "").strip()
    if not fname.lower().endswith(".pst"):
        raise HTTPException(status_code=400, detail="Only .pst accepted")

    # Ne jamais dépendre du startup (ex: /api/reset supprime des dossiers)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PST_DIR.mkdir(parents=True, exist_ok=True)

    pst_id = uuid.uuid4().hex
    safe_name = _safe_pst_filename(fname)
    stored_name = f"{pst_id}_{safe_name}"
    stored_path = (PST_DIR / stored_name).resolve()

    # Streaming + écriture atomique (PST multi-Go OK)
    tmp_path = stored_path.with_suffix(stored_path.suffix + ".uploading")

    try:
        with tmp_path.open("wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)  # 1 MiB
                if not chunk:
                    break
                f.write(chunk)
        os.replace(tmp_path, stored_path)
    finally:
        try:
            await file.close()
        except Exception:
            pass
        try:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        except Exception:
            pass

    conn = db.connect()
    try:
        conn.execute(
            """
            INSERT INTO psts (id, filename, stored_path, status, error, message_count, indexed_at, last_progress, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pst_id, safe_name, str(stored_path), "UPLOADED", None, 0, None, None, db.now_iso()),
        )
        conn.commit()
    finally:
        conn.close()

    return {"id": pst_id}


@app.post("/api/psts/upload")
async def api_upload_pst_compat(file: UploadFile = File(...)) -> Dict[str, Any]:
    # compat ancienne UI qui POST sur /api/psts/upload
    return await api_upload_pst(file)


@app.post("/api/psts/{pst_id}/reindex")
def api_reindex_pst(pst_id: str, background_tasks: BackgroundTasks) -> Dict[str, Any]:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM psts WHERE id=?", (pst_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="PST not found")

        p = Path(row["stored_path"] or "")
        if not (p.exists() and p.is_file()):
            conn.execute(
                "UPDATE psts SET status=?, error=?, last_progress=? WHERE id=?",
                ("ERROR", f"PST introuvable: {p}", "PST introuvable", pst_id),
            )
            conn.commit()
            return {"ok": False}

        conn.execute("UPDATE psts SET status=?, error=?, last_progress=? WHERE id=?", ("INDEXING", None, "INDEXING", pst_id))
        conn.execute("DELETE FROM messages WHERE pst_id=?", (pst_id,))
        conn.execute("DELETE FROM msg_embeddings WHERE pst_id=?", (pst_id,))
        conn.commit()
    finally:
        conn.close()

    background_tasks.add_task(index_pst, pst_id)
    return {"ok": True}


@app.get("/api/psts/{pst_id}/messages")
def api_messages(
    pst_id: str,
    limit: int = 50,
    offset: int = 0,
    q: Optional[str] = None,
    sender: Optional[str] = None,
    to_: Optional[str] = None,
    subject: Optional[str] = None,
    folder: Optional[str] = None,
    mode: str = "all",
    include_body: int = 0,
    engine: str = "lexical",
) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    use_body = bool(include_body)
    engine = (engine or "lexical").strip().lower()

    conn = db.connect()
    try:
        def _lexical_response(note: Optional[str] = None, ollama_ms: Optional[int] = None) -> Dict[str, Any]:
            where_sql, params = build_where(
                pst_id=pst_id,
                q=q,
                sender=sender,
                to_=to_,
                subject=subject,
                folder=folder,
                mode=mode,
                include_body=use_body,
                col_prefix="m.",
            )
            total = conn.execute(f"SELECT COUNT(*) AS c FROM messages m WHERE {where_sql}", params).fetchone()["c"]
            rows = conn.execute(
                f"""
                SELECT m.id, m.folder, m.subject, m.sender, m.to_, m.cc, m.sent_at, m.received_at, m.snippet
                FROM messages m
                WHERE {where_sql}
                ORDER BY m.id DESC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
            return {
                "total": total,
                "items": [dict(r) for r in rows],
                "engine_used": "lexical",
                "note": note,
                "ollama_ms": ollama_ms,
            }

        # Pour l'instant, si semantic demande mais embeddings non cables, fallback lexical.
        if engine != "semantic":
            return _lexical_response()

        # Si le pipeline semantic complet n'est pas actif ici, fallback lexical.
        return _lexical_response(note="Recherche IA non active sur ce build (fallback lexical).")
    finally:
        conn.close()


@app.get("/api/psts/{pst_id}/messages/{msg_id}")
def api_message_detail(pst_id: str, msg_id: int) -> Dict[str, Any]:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT * FROM messages WHERE pst_id=? AND id=?",
            (pst_id, int(msg_id)),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Message not found")
        d = dict(row)
        d["body"] = str(d.get("body") or "")
        d["headers"] = str(d.get("headers") or "")
        return d
    finally:
        conn.close()


@app.get("/api/psts/{pst_id}/messages/{msg_id}/attachments")
def api_message_attachments(pst_id: str, msg_id: int) -> list[Dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            """
            SELECT id, filename, stored_path, size
            FROM attachments
            WHERE pst_id=? AND msg_id=?
            ORDER BY id ASC
            """,
            (pst_id, int(msg_id)),
        ).fetchall()

        out: list[Dict[str, Any]] = []
        for r in rows:
            stored = Path(r["stored_path"] or "")
            fname = (r["filename"] or "").strip() or stored.name or f"attachment_{r['id']}"
            out.append(
                {
                    "id": int(r["id"]),
                    "filename": fname,
                    "size": int(r["size"] or 0),
                    "url": f"/api/attachments/{int(r['id'])}",
                }
            )
        return out
    finally:
        conn.close()


@app.get("/api/attachments/{att_id}")
def api_attachment_download(att_id: int):
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, filename, stored_path FROM attachments WHERE id=?",
            (int(att_id),),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Attachment not found")

    p = Path(row["stored_path"] or "")
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="Attachment file missing")

    dl_name = (row["filename"] or "").strip() or p.name
    return FileResponse(path=str(p), filename=dl_name, media_type="application/octet-stream")


@app.get("/api/psts/{pst_id}/embeddings/status")
def api_embeddings_status(pst_id: str) -> Dict[str, Any]:
    client = OllamaClient()
    model = client.embed_model
    conn = db.connect()
    try:
        total = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE pst_id=?", (pst_id,)).fetchone()["c"]
        done = conn.execute(
            "SELECT COUNT(*) AS c FROM msg_embeddings WHERE pst_id=? AND model=?",
            (pst_id, model),
        ).fetchone()["c"]
        return {
            "pst_id": pst_id,
            "model": model,
            "total": total,
            "done": done,
            "total_messages": total,
            "embedded_messages": done,
            "running": False,
        }
    finally:
        conn.close()


# --- Le reste de tes endpoints est inchangé (messages, attachments, IA, embeddings, delete) ---


@app.post("/api/reset")
def api_reset() -> Dict[str, Any]:
    # wipe data dir (except keep the folder itself)
    if DATA_DIR.exists():
        for p in DATA_DIR.iterdir():
            if p.is_file():
                p.unlink(missing_ok=True)
            else:
                shutil.rmtree(p, ignore_errors=True)

    # IMPORTANT: recréer les dossiers attendus
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PST_DIR.mkdir(parents=True, exist_ok=True)

    db.init()
    return {"ok": True}

@app.get("/api/ai/status")
def api_ai_status() -> Dict[str, Any]:
    client = OllamaClient()
    return client.status()

@app.post("/api/ai/selftest")
def api_ai_selftest() -> Dict[str, Any]:
    client = OllamaClient()
    return client.selftest()
