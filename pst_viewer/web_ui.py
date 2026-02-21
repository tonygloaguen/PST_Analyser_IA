from __future__ import annotations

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
    """
    Prepare retrieval-specific text format for embedding models.
    """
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
_HEADER_LINE_RE = re.compile(
    r"^(from|de|sent|envoye|to|a|cc|subject|objet)\s*:",
    flags=re.I,
)
_SIGNATURE_LINE_RE = re.compile(
    r"^(best regards|kind regards|cordialement|merci|thanks|--+)$",
    flags=re.I,
)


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
            # Flush pending vectors (if any) and update progress in a short write transaction.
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
                # Fallback robuste: essaye item par item si le batch échoue.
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

        # Final flush + progress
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
        {
            "request": request,
            "data_dir": str(DATA_DIR),
            "ollama_ok": bool(s.get("reachable")),
        },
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


@app.post("/api/psts")
async def api_upload_pst(file: UploadFile = File(...)) -> Dict[str, Any]:
    if not file.filename.lower().endswith(".pst"):
        raise HTTPException(status_code=400, detail="Only .pst accepted")

    pst_id = uuid.uuid4().hex
    stored_name = f"{pst_id}_{file.filename}"
    stored_path = PST_DIR / stored_name

    with stored_path.open("wb") as f:
        content = await file.read()
        f.write(content)

    conn = db.connect()
    try:
        conn.execute(
            """
            INSERT INTO psts (id, filename, stored_path, status, error, message_count, indexed_at, last_progress, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pst_id, file.filename, str(stored_path), "UPLOADED", None, 0, None, None, db.now_iso()),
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

        if engine != "semantic":
            return _lexical_response()

        query_text = (q or "").strip()
        if not query_text:
            return _lexical_response(note="Recherche IA: requete vide, fallback lexical.")

        client = OllamaClient()
        model = client.embed_model
        t0 = time.perf_counter()
        try:
            q_inputs = [query_text, _retrieval_text(query_text, model, kind="query")]
            q_inputs = list(dict.fromkeys([x for x in q_inputs if x]))
            qvecs = [normalize(v) for v in client.embed_many(q_inputs) if isinstance(v, np.ndarray) and v.size > 0]
            if not qvecs:
                raise RuntimeError("query embedding unavailable")
            ollama_ms = int((time.perf_counter() - t0) * 1000)
        except Exception as e:
            return _lexical_response(note=f"Recherche IA indisponible ({e}), fallback lexical.")
        hint_tokens = _semantic_hint_tokens(query_text)

        where_sql, params = build_where(
            pst_id=pst_id,
            q="",
            sender=sender,
            to_=to_,
            subject=subject,
            folder=folder,
            mode=mode,
            include_body=use_body,
            col_prefix="m.",
        )

        total_filtered = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM messages m WHERE {where_sql}", params).fetchone()["c"] or 0
        )

        rows = conn.execute(
            f"""
            SELECT m.id, m.folder, m.subject, m.sender, m.to_, m.cc, m.sent_at, m.received_at, m.snippet,
                   e.vec, e.dim
            FROM messages m
            JOIN msg_embeddings e
              ON e.pst_id = m.pst_id
             AND e.msg_id = m.id
             AND e.model = ?
            WHERE {where_sql}
            ORDER BY m.id DESC
            """,
            (model, *params),
        ).fetchall()
        embedded_filtered = len(rows)

        scored: list[tuple[float, int, dict[str, Any]]] = []
        for r in rows:
            raw_vec = r["vec"]
            if not raw_vec:
                continue
            v = np.frombuffer(raw_vec, dtype=np.float32)
            dim = int(r["dim"] or 0)
            if dim > 0:
                if v.size < dim:
                    continue
                if v.size > dim:
                    v = v[:dim]
            v = normalize(v)
            compatibles = [qv for qv in qvecs if qv.size == v.size]
            if not compatibles:
                continue
            score_raw = max(float(np.dot(qv, v)) for qv in compatibles)
            haystack = _fold_ascii(
                " ".join(
                    [
                        str(r["subject"] or ""),
                        str(r["snippet"] or ""),
                        str(r["folder"] or ""),
                    ]
                )
            )
            token_hits = sum(1 for tok in hint_tokens if tok and tok in haystack)
            hit_ratio = (token_hits / len(hint_tokens)) if hint_tokens else 0.0
            lexical_bonus = min(0.12, 0.10 * hit_ratio) if hit_ratio > 0 else 0.0
            score = min(1.0, score_raw + lexical_bonus)
            item = {
                "id": r["id"],
                "folder": r["folder"],
                "subject": r["subject"],
                "sender": r["sender"],
                "to_": r["to_"],
                "cc": r["cc"],
                "sent_at": r["sent_at"],
                "received_at": r["received_at"],
                "snippet": r["snippet"],
                "score": score,
                "score_raw": score_raw,
            }
            scored.append((score, token_hits, item))

        partial_note = ""
        if total_filtered > 0 and embedded_filtered < total_filtered:
            pct = int(round((embedded_filtered / total_filtered) * 100))
            partial_note = f"index IA partiel {embedded_filtered}/{total_filtered} ({pct}%)"

        if not scored:
            emb_count = conn.execute(
                "SELECT COUNT(*) AS c FROM msg_embeddings WHERE pst_id=? AND model=?",
                (pst_id, model),
            ).fetchone()["c"]
            if int(emb_count or 0) <= 0:
                note = f"Recherche IA: aucun embedding pour '{model}', clique sur 'Indexer IA'. Fallback lexical."
            else:
                note = "Recherche IA: aucun resultat pertinent, fallback lexical."
            if partial_note:
                note = f"{note} ({partial_note})"
            return _lexical_response(note=note, ollama_ms=ollama_ms)

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        best_score = float(scored[0][0])
        cutoff = max(
            float(SEMANTIC_MIN_SCORE),
            float(SEMANTIC_SCORE_FLOOR),
            best_score - float(SEMANTIC_DYNAMIC_DELTA),
        )
        filtered = [x for x in scored if x[0] >= cutoff]
        if filtered:
            scored = filtered

        low_conf = False
        if best_score < float(SEMANTIC_LOW_CONF_BEST):
            low_conf = True
            near_cutoff = max(cutoff, best_score - 0.04)
            tightened = [
                x
                for x in scored
                if x[0] >= near_cutoff and (x[1] > 0 or x[0] >= float(SEMANTIC_LOW_CONF_BEST) - 0.02)
            ]
            if tightened:
                scored = tightened
            else:
                note = f"Recherche IA faible confiance (best={best_score:.3f}), fallback lexical."
                if partial_note:
                    note = f"{note} ({partial_note})"
                return _lexical_response(note=note, ollama_ms=ollama_ms)

        total = len(scored)
        items = [it for _, _, it in scored[offset : offset + limit]]
        note = f"model={model}, candidats={total}, best={best_score:.3f}, cutoff={cutoff:.3f}"
        if low_conf:
            note = f"{note}, low_conf=1"
        if partial_note:
            note = f"{note} - {partial_note}"
        return {
            "total": total,
            "items": items,
            "engine_used": "semantic",
            "note": note,
            "ollama_ms": ollama_ms,
        }
    finally:
        conn.close()


@app.get("/api/psts/{pst_id}/messages/{msg_id}")
def api_message_detail(pst_id: str, msg_id: int) -> Dict[str, Any]:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM messages WHERE pst_id=? AND id=?", (pst_id, msg_id)).fetchone()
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
            (pst_id, msg_id),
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
            (att_id,),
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


@app.get("/api/ai/status")
def api_ai_status() -> Dict[str, Any]:
    client = OllamaClient()
    return client.status()


@app.post("/api/ai/selftest")
def api_ai_selftest() -> Dict[str, Any]:
    client = OllamaClient()
    return client.selftest()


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
        running = False
        with _EMBED_LOCK:
            running = pst_id in _EMBED_RUNNING
        return {
            "pst_id": pst_id,
            "model": model,
            "total": total,
            "done": done,
            "total_messages": total,
            "embedded_messages": done,
            "running": running,
        }
    finally:
        conn.close()


@app.post("/api/psts/{pst_id}/embeddings/rebuild")
def api_embeddings_rebuild(pst_id: str, include_body: int = 0) -> Dict[str, Any]:
    client = OllamaClient()
    with _EMBED_LOCK:
        if pst_id in _EMBED_RUNNING:
            return {"ok": False, "detail": "already running"}
        _EMBED_RUNNING.add(pst_id)

    t = threading.Thread(
        target=_rebuild_embeddings_thread,
        args=(pst_id, client, bool(include_body)),
        daemon=True,
    )
    t.start()
    return {"ok": True, "detail": "started"}


@app.delete("/api/psts/{pst_id}")
def api_delete_pst(pst_id: str) -> Dict[str, Any]:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM psts WHERE id=?", (pst_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="PST not found")

        stored_path = Path(row["stored_path"])
        conn.execute("DELETE FROM msg_embeddings WHERE pst_id=?", (pst_id,))
        conn.execute("DELETE FROM messages WHERE pst_id=?", (pst_id,))
        conn.execute("DELETE FROM psts WHERE id=?", (pst_id,))
        conn.commit()

        if stored_path.exists():
            stored_path.unlink(missing_ok=True)
    finally:
        conn.close()

    return {"ok": True}


@app.post("/api/reset")
def api_reset() -> Dict[str, Any]:
    # wipe data dir (except keep the folder itself)
    if DATA_DIR.exists():
        for p in DATA_DIR.iterdir():
            if p.is_file():
                p.unlink(missing_ok=True)
            else:
                shutil.rmtree(p, ignore_errors=True)

    db.init()
    return {"ok": True}
