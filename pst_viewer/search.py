from __future__ import annotations

import re
from typing import Any, List, Tuple


def split_tokens(q: str) -> List[str]:
    """
    Tokenize une recherche en conservant les phrases entre guillemets.
    Ex: 'error "base de données"' -> ['error', 'base de données']
    """
    q = (q or "").strip()
    if not q:
        return []
    tokens: List[str] = []
    # 1: quoted phrase, 2: bare token
    for m in re.finditer(r'"([^"]+)"|(\S+)', q):
        t = (m.group(1) or m.group(2) or "").strip()
        if t:
            tokens.append(t)
    return tokens


def build_where(
    pst_id: str,
    q: str = "",
    subject: str = "",
    sender: str = "",
    to_: str = "",
    folder: str = "",
    after: str = "",
    before: str = "",
    mode: str = "all",
    include_body: bool = False,
    col_prefix: str = "",
) -> Tuple[str, List[Any]]:
    """
    Génère (where_sql, params) pour SQLite.
    - Tous les champs sont AND entre eux.
    - Les tokens de `q` sont AND (mode=all) ou OR (mode=any).
    - Pour chaque token, on matche plusieurs colonnes via LIKE.

    Paramètre `col_prefix` (ex: "m.") pour préfixer les colonnes lors des JOINs.
    """
    prefix = (col_prefix or "").strip()

    def col(name: str) -> str:
        return f"{prefix}{name}" if prefix else name

    where = [f"{col('pst_id')} = ?"]
    params: List[Any] = [pst_id]

    def add_like(column: str, value: str):
        if value and value.strip():
            where.append(f"{col(column)} LIKE ? COLLATE NOCASE")
            params.append(f"%{value.strip()}%")

    add_like("subject", subject)
    add_like("sender", sender)
    add_like("to_", to_)
    add_like("folder", folder)

    date_expr = f"COALESCE(NULLIF({col('received_at')}, ''), NULLIF({col('sent_at')}, ''))"
    if after.strip():
        where.append(f"{date_expr} >= ?")
        params.append(after.strip())
    if before.strip():
        where.append(f"{date_expr} <= ?")
        params.append(before.strip())

    tokens = split_tokens(q)
    if tokens:
        token_clauses = []
        for tok in tokens:
            like = f"%{tok}%"
            fields = ["subject", "sender", "to_", "cc", "snippet", "folder"]
            if include_body:
                fields.append("body")
            or_clause = " OR ".join([f"{col(f)} LIKE ? COLLATE NOCASE" for f in fields])
            token_clauses.append(f"({or_clause})")
            params.extend([like] * len(fields))

        joiner = " OR " if (mode or "").lower() == "any" else " AND "
        where.append("(" + joiner.join(token_clauses) + ")")

    return " AND ".join(where), params
