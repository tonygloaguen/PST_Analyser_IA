from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR, PST_DIR, DB_PATH


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    # timeout + check_same_thread=False: jobs longs (embeddings) + thread worker
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row

    # Local single-user perf
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-262144;")  # ~256MB cache
    conn.execute("PRAGMA busy_timeout=30000;")  # 30s
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table});").fetchall()
        return {str(r[1]) for r in rows}
    except Exception:
        return set()


def _add_column_if_missing(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    cols = _table_columns(conn, table)
    if cols and col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl};")


def _migrate_messages_schema(conn: sqlite3.Connection) -> None:
    # Keep compatibility with older DB variants used by previous app versions.
    if not _table_columns(conn, "messages"):
        return

    for col, ddl in (
        ("id", "INTEGER"),
        ("folder", "TEXT"),
        ("subject", "TEXT"),
        ("sender", "TEXT"),
        ("to_", "TEXT"),
        ("cc", "TEXT"),
        ("bcc", "TEXT"),
        ("snippet", "TEXT"),
        ("body", "TEXT"),
        ("entry_id", "TEXT"),
        ("store_id", "TEXT"),
        ("sent_at", "TEXT"),
        ("received_at", "TEXT"),
        ("headers", "TEXT"),
        ("created_at", "TEXT"),
    ):
        _add_column_if_missing(conn, "messages", col, ddl)

    cols = _table_columns(conn, "messages")
    if "id" in cols:
        conn.execute("UPDATE messages SET id=rowid WHERE id IS NULL")

    if "date" in cols and "received_at" in cols:
        conn.execute(
            """
            UPDATE messages
            SET received_at = COALESCE(NULLIF(received_at, ''), date)
            WHERE date IS NOT NULL AND date <> ''
            """
        )

    if "date" in cols and "sent_at" in cols:
        conn.execute(
            """
            UPDATE messages
            SET sent_at = COALESCE(NULLIF(sent_at, ''), date)
            WHERE date IS NOT NULL AND date <> ''
            """
        )

    if "created_at" in cols:
        conn.execute(
            "UPDATE messages SET created_at=? WHERE created_at IS NULL OR created_at=''",
            (now_iso(),),
        )


def init() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PST_DIR.mkdir(parents=True, exist_ok=True)

    conn = connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS psts (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT,
                message_count INTEGER NOT NULL DEFAULT 0,
                indexed_at TEXT,
                last_progress TEXT,
                created_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                pst_id TEXT NOT NULL,
                id INTEGER NOT NULL,
                folder TEXT,
                subject TEXT,
                sender TEXT,
                to_ TEXT,
                cc TEXT,
                bcc TEXT,
                sent_at TEXT,
                received_at TEXT,
                snippet TEXT,
                body TEXT,
                headers TEXT,
                entry_id TEXT,
                store_id TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (pst_id, id)
            )
            """
        )

        _migrate_messages_schema(conn)

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_pst_sent ON messages (pst_id, sent_at)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_pst_folder ON messages (pst_id, folder)
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS msg_embeddings (
                pst_id TEXT NOT NULL,
                msg_id INTEGER NOT NULL,
                model TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vec BLOB NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (pst_id, msg_id, model)
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_msg_embeddings_pst_model ON msg_embeddings (pst_id, model)
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pst_id TEXT NOT NULL,
                msg_id INTEGER NOT NULL,
                filename TEXT,
                stored_path TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_attachments_pst_msg ON attachments (pst_id, msg_id)
            """
        )

        conn.commit()
    finally:
        conn.close()
