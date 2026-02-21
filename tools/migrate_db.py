import os
import sqlite3
from pathlib import Path

NEEDED_COLS = {
    "bcc": "TEXT",
    "entry_id": "TEXT",
    "store_id": "TEXT",
    "sent_at": "TEXT",
    "received_at": "TEXT",
    "headers": "TEXT",
    "created_at": "TEXT",
}

def _db_has_messages_table(db_path: Path) -> bool:
    try:
        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages' LIMIT 1"
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except Exception:
        return False

def find_db_path() -> Path:
    candidates: list[Path] = []

    # 1) DATA_DIR par défaut (vu dans ton UI)
    localapp = os.environ.get("LOCALAPPDATA")
    if localapp:
        data_dir = Path(localapp) / "pst_viewer"
        if data_dir.exists():
            candidates += list(data_dir.glob("*.db"))
            candidates += list(data_dir.glob("*.sqlite*"))

    # 2) Quelques emplacements usuels dans le projet
    for d in (Path.cwd(), Path.cwd() / "data", Path.cwd() / "instance"):
        if d.exists():
            candidates += list(d.glob("*.db"))
            candidates += list(d.glob("*.sqlite*"))

    # 3) Si variable d’env fournie
    env_db = os.environ.get("PST_VIEWER_DB_PATH")
    if env_db:
        candidates.insert(0, Path(env_db))

    # Dédupe + garde existants
    uniq: list[Path] = []
    seen = set()
    for p in candidates:
        p = p.resolve()
        if p.exists() and str(p).lower() not in seen:
            seen.add(str(p).lower())
            uniq.append(p)

    # Choisit la DB qui contient la table messages
    for p in uniq:
        if _db_has_messages_table(p):
            return p

    raise SystemExit(
        "Impossible de trouver une DB SQLite contenant la table 'messages'. "
        "Option: set PST_VIEWER_DB_PATH=C:\\chemin\\vers\\ta.db"
    )

def main():
    db_path = find_db_path()
    print(f"DB trouvée: {db_path}")

    conn = sqlite3.connect(db_path)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(messages);").fetchall()}
        for col, typ in NEEDED_COLS.items():
            if col not in cols:
                print(f"Ajout colonne: messages.{col} ({typ})")
                conn.execute(f"ALTER TABLE messages ADD COLUMN {col} {typ};")

        cols = {row[1] for row in conn.execute("PRAGMA table_info(messages);").fetchall()}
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
                "UPDATE messages SET created_at=datetime('now') WHERE created_at IS NULL OR created_at=''"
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

        cols_after = [row[1] for row in conn.execute("PRAGMA table_info(messages);").fetchall()]
        print("OK. Colonnes messages:", cols_after)
    finally:
        conn.close()

if __name__ == "__main__":
    main()
