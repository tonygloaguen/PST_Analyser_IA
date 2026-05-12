from __future__ import annotations

import os

import uvicorn

from pst_viewer.web_ui import app


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


if __name__ == "__main__":
    host = os.getenv("PST_VIEWER_HOST", "127.0.0.1")
    port = int(os.getenv("PST_VIEWER_PORT", "8000"))
    reload = _env_bool("PST_VIEWER_RELOAD", default=False)
    uvicorn.run("main:app", host=host, port=port, reload=reload)