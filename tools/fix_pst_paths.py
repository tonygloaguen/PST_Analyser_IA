import os
import sqlite3
from pathlib import Path

def main():
    db = Path(os.environ["LOCALAPPDATA"]) / "pst_viewer" / "app.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row

    rows = conn.execute("SELECT id, stored_path FROM psts").fetchall()
    updated = 0

    for r in rows:
        pst_id = r["id"]
        sp = r["stored_path"] or ""
        p = Path(sp)

        if not sp:
            continue

        # Si c'est un dossier -> on ne touche pas automatiquement (trop risqué)
        if p.exists() and p.is_dir():
            print(f"[SKIP] {pst_id}: stored_path est un dossier: {p}")
            continue

        # Si c'est un fichier mais sans extension .pst
        if p.exists() and p.is_file() and p.suffix.lower() != ".pst":
            newp = p.with_suffix(".pst")
            k = 1
            while newp.exists():
                newp = p.with_name(p.name + f"_{k}").with_suffix(".pst")
                k += 1

            print(f"[RENAME] {p} -> {newp}")
            p.rename(newp)
            conn.execute("UPDATE psts SET stored_path=? WHERE id=?", (str(newp), pst_id))
            updated += 1

        # Si n'existe pas, rien à faire ici
        if not p.exists():
            print(f"[MISSING] {pst_id}: fichier introuvable: {p}")

    conn.commit()
    conn.close()
    print(f"OK: {updated} chemin(s) corrigé(s). DB={db}")

if __name__ == "__main__":
    main()