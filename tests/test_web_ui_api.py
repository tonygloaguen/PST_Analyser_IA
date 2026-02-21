from __future__ import annotations

from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from pst_viewer import db
from pst_viewer import web_ui


def _setup_tmp_db(monkeypatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    pst_dir = data_dir / "psts"
    db_path = data_dir / "app.db"

    monkeypatch.setattr(db, "DATA_DIR", data_dir)
    monkeypatch.setattr(db, "PST_DIR", pst_dir)
    monkeypatch.setattr(db, "DB_PATH", db_path)

    db.init()
    return data_dir


def _seed_basic_rows() -> None:
    conn = db.connect()
    try:
        conn.execute(
            """
            INSERT INTO psts (id, filename, stored_path, status, error, message_count, indexed_at, last_progress, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("pst1", "sample.pst", "C:/tmp/sample.pst", "READY", None, 2, None, None, db.now_iso()),
        )
        conn.execute(
            """
            INSERT INTO messages
            (pst_id, id, folder, subject, sender, to_, cc, bcc, sent_at, received_at, snippet, body, headers, entry_id, store_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pst1",
                1,
                "Inbox",
                "Sujet A",
                "alice@example.org",
                "bob@example.org",
                "",
                "",
                "2026-02-19T10:00:00",
                "2026-02-19T10:01:00",
                "snippet a",
                "body a",
                "",
                "e1",
                "s1",
                db.now_iso(),
            ),
        )
        conn.execute(
            """
            INSERT INTO messages
            (pst_id, id, folder, subject, sender, to_, cc, bcc, sent_at, received_at, snippet, body, headers, entry_id, store_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pst1",
                2,
                "Inbox",
                "Sujet B",
                "charlie@example.org",
                "dora@example.org",
                "",
                "",
                "2026-02-18T09:00:00",
                "2026-02-18T09:01:00",
                "snippet b",
                "body b",
                "",
                "e2",
                "s1",
                db.now_iso(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_message_detail_and_attachments(monkeypatch, tmp_path: Path):
    data_dir = _setup_tmp_db(monkeypatch, tmp_path)
    _seed_basic_rows()

    att_file = data_dir / "attachments" / "pst1" / "1" / "hello.txt"
    att_file.parent.mkdir(parents=True, exist_ok=True)
    att_file.write_text("hello attachment", encoding="utf-8")

    conn = db.connect()
    try:
        conn.execute(
            """
            INSERT INTO attachments (pst_id, msg_id, filename, stored_path, size, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("pst1", 1, "hello.txt", str(att_file), att_file.stat().st_size, db.now_iso()),
        )
        conn.commit()
    finally:
        conn.close()

    client = TestClient(web_ui.app)

    r1 = client.get("/api/psts/pst1/messages/1")
    assert r1.status_code == 200
    d = r1.json()
    assert d["subject"] == "Sujet A"
    assert d["body"] == "body a"

    r2 = client.get("/api/psts/pst1/messages/1/attachments")
    assert r2.status_code == 200
    atts = r2.json()
    assert len(atts) == 1
    assert atts[0]["filename"] == "hello.txt"
    assert atts[0]["url"].startswith("/api/attachments/")

    r3 = client.get(atts[0]["url"])
    assert r3.status_code == 200
    assert r3.content == b"hello attachment"


def test_semantic_search_uses_embeddings(monkeypatch, tmp_path: Path):
    _setup_tmp_db(monkeypatch, tmp_path)
    _seed_basic_rows()

    class _DummyOllama:
        embed_model = "dummy-embed"

        def embed(self, text: str):
            return np.array([1.0, 0.0], dtype=np.float32)

        def embed_many(self, texts):
            return [self.embed(t) for t in texts]

    monkeypatch.setattr(web_ui, "OllamaClient", _DummyOllama)

    conn = db.connect()
    try:
        v1 = np.array([1.0, 0.0], dtype=np.float32).tobytes()
        v2 = np.array([0.0, 1.0], dtype=np.float32).tobytes()
        conn.execute(
            """
            INSERT INTO msg_embeddings (pst_id, msg_id, model, dim, vec, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("pst1", 1, "dummy-embed", 2, v1, db.now_iso()),
        )
        conn.execute(
            """
            INSERT INTO msg_embeddings (pst_id, msg_id, model, dim, vec, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("pst1", 2, "dummy-embed", 2, v2, db.now_iso()),
        )
        conn.commit()
    finally:
        conn.close()

    client = TestClient(web_ui.app)
    r = client.get("/api/psts/pst1/messages?engine=semantic&q=contrat&limit=10&offset=0")
    assert r.status_code == 200
    d = r.json()
    assert d["engine_used"] == "semantic"
    assert d["total"] >= 1
    assert d["items"][0]["id"] == 1
    if len(d["items"]) > 1:
        assert d["items"][0]["score"] >= d["items"][1]["score"]


def test_semantic_low_confidence_fallbacks_to_lexical(monkeypatch, tmp_path: Path):
    _setup_tmp_db(monkeypatch, tmp_path)
    _seed_basic_rows()

    class _DummyOllama:
        embed_model = "dummy-embed"

        def embed(self, text: str):
            return np.array([1.0, 0.0], dtype=np.float32)

        def embed_many(self, texts):
            return [self.embed(t) for t in texts]

    monkeypatch.setattr(web_ui, "OllamaClient", _DummyOllama)

    conn = db.connect()
    try:
        # Low-confidence cosine scores (< SEMANTIC_LOW_CONF_BEST) with no lexical overlap.
        v1 = np.array([0.48, np.sqrt(1.0 - (0.48 * 0.48))], dtype=np.float32).tobytes()
        v2 = np.array([0.47, np.sqrt(1.0 - (0.47 * 0.47))], dtype=np.float32).tobytes()
        conn.execute(
            """
            INSERT INTO msg_embeddings (pst_id, msg_id, model, dim, vec, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("pst1", 1, "dummy-embed", 2, v1, db.now_iso()),
        )
        conn.execute(
            """
            INSERT INTO msg_embeddings (pst_id, msg_id, model, dim, vec, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("pst1", 2, "dummy-embed", 2, v2, db.now_iso()),
        )
        conn.commit()
    finally:
        conn.close()

    client = TestClient(web_ui.app)
    r = client.get("/api/psts/pst1/messages?engine=semantic&q=burnout&limit=10&offset=0")
    assert r.status_code == 200
    d = r.json()
    assert d["engine_used"] == "lexical"
    assert d["total"] == 0
    assert "faible confiance" in (d.get("note") or "")
