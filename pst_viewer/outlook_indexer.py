from __future__ import annotations

import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pythoncom
import win32com.client  # pywin32

from . import db
from .config import DATA_DIR, STORE_BODY_MAX_CHARS

OUTLOOK_LOCK = threading.Lock()
OL_MAILITEM_CLASS = 43  # olMail

_ATTACH_ROOT = (DATA_DIR / "attachments").resolve()
_APP_PST_DIR = (DATA_DIR / "psts").resolve()


def _safe_str(x: Any) -> str:
    try:
        return ("" if x is None else str(x)).strip()
    except Exception:
        return ""


def _safe_dt_iso(dt: Any) -> str:
    if not dt:
        return ""
    try:
        if isinstance(dt, datetime):
            return dt.isoformat()
        return str(dt)
    except Exception:
        return ""


def _make_snippet(body: str, n: int = 240) -> str:
    body = body or ""
    body = re.sub(r"\s+", " ", body).strip()
    return body[:n]


def _sanitize_filename(name: str, fallback: str) -> str:
    raw = _safe_str(name) or fallback
    raw = raw.replace("\\", "_").replace("/", "_")
    raw = re.sub(r'[<>:"|?*]', "_", raw)  # chars interdits Windows
    raw = re.sub(r"\s+", " ", raw).strip()
    if not raw:
        raw = fallback

    if len(raw) > 180:
        base, dot, ext = raw.rpartition(".")
        if dot:
            base = base[:160]
            ext = ext[:16]
            raw = f"{base}.{ext}"
        else:
            raw = raw[:180]
    return raw


def _unique_path(dirpath: Path, filename: str) -> Path:
    p = dirpath / filename
    if not p.exists():
        return p
    stem = p.stem
    suf = p.suffix
    for k in range(1, 1000):
        cand = dirpath / f"{stem}_{k}{suf}"
        if not cand.exists():
            return cand
    return dirpath / f"{stem}_{uuid.uuid4().hex}{suf}"


def _get_prop(item, name: str, default=None):
    try:
        return getattr(item, name)
    except Exception:
        return default


def _save_attachments(conn, item, pst_id: str, msg_id: int) -> int:
    try:
        atts = item.Attachments
        count = int(getattr(atts, "Count", 0) or 0)
    except Exception:
        return 0

    if count <= 0:
        return 0

    msg_dir = (_ATTACH_ROOT / pst_id / str(msg_id)).resolve()
    msg_dir.mkdir(parents=True, exist_ok=True)

    saved = 0
    for i in range(1, count + 1):
        try:
            att = atts.Item(i)
            orig = _safe_str(getattr(att, "FileName", "")) or f"attachment_{i}"
            safe = _sanitize_filename(orig, f"attachment_{i}")
            path = _unique_path(msg_dir, safe)

            att.SaveAsFile(str(path))

            try:
                size = path.stat().st_size
            except Exception:
                size = 0

            conn.execute(
                "INSERT INTO attachments (pst_id, msg_id, filename, stored_path, size, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (pst_id, int(msg_id), orig, str(path), int(size), db.now_iso()),
            )
            saved += 1
        except Exception:
            continue

    return saved


def _get_outlook_namespace():
    # Outlook COM est plus stable en STA
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)

    # DispatchEx évite parfois des états bizarres si une instance Outlook existe déjà
    try:
        outlook = win32com.client.DispatchEx("Outlook.Application")
    except Exception:
        outlook = win32com.client.Dispatch("Outlook.Application")

    ns = outlook.GetNamespace("MAPI")
    try:
        ns.Logon("", "", False, False)  # sans UI
    except Exception:
        pass
    return outlook, ns


def _norm_path(p: str) -> str:
    try:
        return os.path.normcase(os.path.normpath(str(Path(p).resolve())))
    except Exception:
        return os.path.normcase(os.path.normpath(str(p)))


def _same_path(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except Exception:
        return _norm_path(a) == _norm_path(b)


def _cleanup_orphan_app_stores(ns) -> int:
    """
    Supprime du profil Outlook les stores PST orphelins *app-managed* (sous DATA_DIR/psts)
    dont le fichier n'existe plus. Ça ne supprime pas des PST utilisateurs hors de ce répertoire.

    NOTE: si Outlook affiche déjà un popup avant de rendre la main, cette purge ne l'empêchera
    pas sur *ce premier run*, mais elle évite que ça revienne aux runs suivants.
    """
    base = str(_APP_PST_DIR).lower()
    removed = 0
    try:
        stores = ns.Stores
        for i in range(1, stores.Count + 1):
            st = stores.Item(i)
            try:
                fp = _safe_str(getattr(st, "FilePath", ""))
                if not fp:
                    continue

                fp_norm = _norm_path(fp).lower()
                if not fp_norm.startswith(base):
                    continue

                if not Path(fp).exists():
                    try:
                        ns.RemoveStore(st.GetRootFolder())
                        removed += 1
                    except Exception:
                        pass
            except Exception:
                continue
    except Exception:
        return removed

    return removed


def _ensure_store(ns, pst_path: str) -> str:
    pst_path = str(Path(pst_path).resolve())
    p = Path(pst_path)
    if (not p.exists()) or (not p.is_file()) or (p.suffix.lower() != ".pst"):
        raise RuntimeError(f"Chemin PST invalide: {pst_path}")

    # 1) Déjà attaché ?
    stores = ns.Stores
    for i in range(1, stores.Count + 1):
        st = stores.Item(i)
        try:
            fp = _safe_str(getattr(st, "FilePath", ""))
            if fp and _same_path(fp, pst_path):
                return _safe_str(st.StoreID)
        except Exception:
            continue

    # 2) Attache en Unicode (plus fiable)
    ns.AddStoreEx(pst_path, 3)  # 3 = olStoreUnicode

    # 3) Attends que le store apparaisse (COM parfois async)
    for _ in range(60):
        stores = ns.Stores
        for i in range(1, stores.Count + 1):
            st = stores.Item(i)
            try:
                fp = _safe_str(getattr(st, "FilePath", ""))
                if fp and _same_path(fp, pst_path):
                    return _safe_str(st.StoreID)
            except Exception:
                continue
        time.sleep(0.1)

    raise RuntimeError("Impossible d'attacher le PST via Outlook")


def _iter_folders(root_folder, root_name: str):
    stack = [(root_folder, root_name)]
    while stack:
        folder, path = stack.pop()
        yield folder, path
        try:
            subfolders = folder.Folders
            for i in range(1, subfolders.Count + 1):
                sf = subfolders.Item(i)
                stack.append((sf, f"{path}\\{_safe_str(sf.Name)}"))
        except Exception:
            continue


def _prepare_message_insert(conn) -> tuple[list[str], str, int | None]:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(messages);").fetchall()}
    if not cols:
        raise RuntimeError("Table messages introuvable")

    preferred = [
        "pst_id",
        "id",
        "folder",
        "subject",
        "sender",
        "to_",
        "cc",
        "bcc",
        "sent_at",
        "received_at",
        "date",
        "snippet",
        "body",
        "headers",
        "entry_id",
        "store_id",
        "created_at",
    ]
    insert_cols = [c for c in preferred if c in cols]
    if "pst_id" not in insert_cols:
        raise RuntimeError("Schéma invalide: colonne messages.pst_id absente")

    placeholders = ", ".join(["?"] * len(insert_cols))
    sql = f"INSERT INTO messages ({', '.join(insert_cols)}) VALUES ({placeholders})"

    next_id: int | None = None
    if "id" in insert_cols:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()
        next_id = int((row[0] if row else 0) or 0) + 1

    return insert_cols, sql, next_id


def index_pst(pst_id: str) -> None:
    conn = db.connect()
    try:
        pst = conn.execute("SELECT stored_path FROM psts WHERE id = ?", (pst_id,)).fetchone()
        if not pst:
            return

        pst_path = pst["stored_path"]
        if not pst_path or not Path(pst_path).exists():
            conn.execute("UPDATE psts SET status=?, error=? WHERE id=?", ("ERROR", "Fichier PST introuvable", pst_id))
            conn.commit()
            return

        conn.execute(
            "UPDATE psts SET status=?, error=NULL, message_count=0, last_progress=? WHERE id=?",
            ("INDEXING", "Démarrage…", pst_id),
        )
        conn.commit()

        with OUTLOOK_LOCK:
            outlook = None
            ns = None
            root = None
            try:
                outlook, ns = _get_outlook_namespace()

                # Purge des PST orphelins *app-managed* dans le profil Outlook
                # (utile pour faire disparaître le popup à partir du 2e run)
                _cleanup_orphan_app_stores(ns)

                store_id = _ensure_store(ns, pst_path)

                # Root folder du store attaché
                stores = ns.Stores
                root_name = ""
                for i in range(1, stores.Count + 1):
                    st = stores.Item(i)
                    try:
                        if _safe_str(st.StoreID) == store_id:
                            root = st.GetRootFolder()
                            root_name = _safe_str(st.DisplayName) or Path(pst_path).name
                            break
                    except Exception:
                        continue

                if root is None:
                    raise RuntimeError("Store Outlook introuvable après attachement")

                # Purge DB existante pour ce PST
                try:
                    conn.execute("DELETE FROM attachments WHERE pst_id=?", (pst_id,))
                except Exception:
                    pass
                conn.execute("DELETE FROM messages WHERE pst_id=?", (pst_id,))
                conn.commit()

                insert_cols, insert_sql, next_msg_id = _prepare_message_insert(conn)

                try:
                    shutil.rmtree((_ATTACH_ROOT / pst_id), ignore_errors=True)
                except Exception:
                    pass

                mail_seen = 0
                insert_ok = 0
                insert_err = 0
                first_err = None

                for folder, fpath in _iter_folders(root, root_name):
                    try:
                        items = folder.Items
                        try:
                            items.Sort("[ReceivedTime]", True)
                        except Exception:
                            pass
                        item = items.GetFirst()
                    except Exception:
                        continue

                    seen_in_folder = 0

                    while item:
                        try:
                            cls = int(_get_prop(item, "Class", -1) or -1)
                        except Exception:
                            cls = -1

                        if cls == OL_MAILITEM_CLASS:
                            mail_seen += 1
                            try:
                                entry_id = _safe_str(_get_prop(item, "EntryID", ""))
                                subject = _safe_str(_get_prop(item, "Subject", ""))

                                sender_name = _safe_str(_get_prop(item, "SenderName", ""))
                                sender_email = _safe_str(_get_prop(item, "SenderEmailAddress", ""))
                                sender = (
                                    f"{sender_name} <{sender_email}>"
                                    if sender_name and sender_email
                                    else (sender_name or sender_email)
                                )

                                to_ = _safe_str(_get_prop(item, "To", ""))
                                cc = _safe_str(_get_prop(item, "CC", ""))
                                bcc = _safe_str(_get_prop(item, "BCC", ""))

                                sent_iso = _safe_dt_iso(_get_prop(item, "SentOn", None))
                                received_iso = _safe_dt_iso(_get_prop(item, "ReceivedTime", None))
                                date_iso = received_iso or sent_iso

                                body_full = _safe_str(_get_prop(item, "Body", ""))
                                body = body_full[:STORE_BODY_MAX_CHARS] if (STORE_BODY_MAX_CHARS > 0 and len(body_full) > STORE_BODY_MAX_CHARS) else body_full
                                snippet = _make_snippet(body_full)

                                values = {
                                    "pst_id": pst_id,
                                    "folder": fpath,
                                    "subject": subject,
                                    "sender": sender,
                                    "to_": to_,
                                    "cc": cc,
                                    "bcc": bcc,
                                    "sent_at": sent_iso,
                                    "received_at": received_iso,
                                    "date": date_iso,
                                    "snippet": snippet,
                                    "body": body,
                                    "headers": "",
                                    "entry_id": entry_id,
                                    "store_id": store_id,
                                    "created_at": db.now_iso(),
                                }

                                msg_id = 0
                                if "id" in insert_cols and next_msg_id is not None:
                                    values["id"] = next_msg_id
                                    msg_id = next_msg_id
                                    next_msg_id += 1

                                cur = conn.execute(insert_sql, tuple(values.get(c) for c in insert_cols))
                                if msg_id <= 0:
                                    msg_id = int(getattr(cur, "lastrowid", 0) or 0)

                                if msg_id:
                                    try:
                                        _save_attachments(conn, item, pst_id, msg_id)
                                    except Exception:
                                        pass

                                insert_ok += 1
                                seen_in_folder += 1

                                if insert_ok % 500 == 0:
                                    conn.execute(
                                        "UPDATE psts SET message_count=?, last_progress=? WHERE id=?",
                                        (insert_ok, f"{insert_ok} mails… (dernier dossier: {fpath})", pst_id),
                                    )
                                    conn.commit()

                            except Exception as e:
                                insert_err += 1
                                if first_err is None:
                                    first_err = repr(e)

                        try:
                            item = items.GetNext()
                        except Exception:
                            break

                    if seen_in_folder:
                        conn.execute(
                            "UPDATE psts SET last_progress=? WHERE id=?",
                            (f"Dossier: {fpath} ({seen_in_folder} mails)", pst_id),
                        )
                        conn.commit()

                if insert_ok > 0:
                    final_status = "READY"
                    final_error = None
                elif mail_seen > 0:
                    final_status = "ERROR"
                    final_error = (
                        f"Mails détectés via Outlook ({mail_seen}) mais 0 inséré. "
                        f"Cause probable: schéma DB incompatible ou propriété Outlook bloquée. "
                        f"Ex: {first_err}"
                    )
                else:
                    final_status = "EMPTY"
                    final_error = "Aucun mail détecté (PST vide ou pas un PST de mails)."

                conn.execute(
                    "UPDATE psts SET status=?, error=?, message_count=?, last_progress=NULL WHERE id=?",
                    (final_status, final_error, insert_ok, pst_id),
                )
                conn.commit()

            except Exception as exc:
                conn.execute("UPDATE psts SET status=?, error=? WHERE id=?", ("ERROR", str(exc), pst_id))
                conn.commit()

            finally:
                # Détache systématiquement le store pour éviter de polluer le profil Outlook
                try:
                    if ns is not None and root is not None:
                        ns.RemoveStore(root)
                except Exception:
                    pass

    finally:
        conn.close()
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass