from __future__ import annotations

import os
from pathlib import Path


def pick_data_dir(app_name: str = "pst_viewer") -> Path:
    """
    Choisit un répertoire de données local (par défaut LOCALAPPDATA) pour éviter
    OneDrive/verrous/droits. Override possible via env PST_VIEWER_DATA_DIR.
    """
    env = os.getenv("PST_VIEWER_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()

    local = os.getenv("LOCALAPPDATA")
    if local:
        return (Path(local) / app_name).resolve()

    # Fallback: dossier du projet (moins robuste)
    return (Path(__file__).resolve().parent.parent / "data").resolve()


DATA_DIR = pick_data_dir("pst_viewer")
PST_DIR = (DATA_DIR / "psts").resolve()
DB_PATH = (DATA_DIR / "app.db").resolve()

STORE_BODY_MAX_CHARS = int(os.getenv("PST_VIEWER_STORE_BODY_MAX_CHARS", "50000"))

# Ollama (optionnel)
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
OLLAMA_CHAT_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")

# Perf / jobs
EMBED_MAX_WORKERS = int(os.getenv("PST_VIEWER_EMBED_WORKERS", "6"))
SEMANTIC_MIN_SCORE = float(os.getenv("PST_VIEWER_SEMANTIC_MIN_SCORE", "0.12"))
EMBED_BATCH_SIZE = int(os.getenv("PST_VIEWER_EMBED_BATCH_SIZE", "24"))
SEMANTIC_SCORE_FLOOR = float(os.getenv("PST_VIEWER_SEMANTIC_SCORE_FLOOR", "0.40"))
SEMANTIC_LOW_CONF_BEST = float(os.getenv("PST_VIEWER_SEMANTIC_LOW_CONF_BEST", "0.55"))
SEMANTIC_DYNAMIC_DELTA = float(os.getenv("PST_VIEWER_SEMANTIC_DYNAMIC_DELTA", "0.10"))
