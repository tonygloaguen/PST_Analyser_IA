import os
import sqlite3
from pathlib import Path

def main():
    db = Path(os.environ["LOCALAPPDATA"]) / "pst_viewer" / "app.db"
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row

    rows = con.execute("SELECT id, filename, stored_path FROM psts").fetchall()
    missing = []
    for r in rows:
        p = Path(r["stored_path"] or "")
        if not (p.exists() and p.is_file()):
            missing.append((r["id"], r["filename"], r["stored_path"]))

    if not missing:
        print("Aucun PST manquant.")
        return

    print("PST manquants (suppression DB):")
    for mid, fn, sp in missing:
        print(" -", mid, fn, sp)

    for mid, _, _ in missing:
        con.execute("DELETE FROM attachments WHERE pst_id=?", (mid,))
        con.execute("DELETE FROM messages WHERE pst_id=?", (mid,))
        con.execute("DELETE FROM psts WHERE id=?", (mid,))

    con.commit()
    con.close()
    print(f"OK: {len(missing)} entrées supprimées. DB={db}")

if __name__ == "__main__":
    main()