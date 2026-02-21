# PST Viewer AI

Local Windows application to ingest `.pst` files, index emails through Outlook COM, and browse/search them from a FastAPI web UI.

It supports:
- lexical search (fast SQL filtering),
- semantic search with local Ollama embeddings,
- attachment extraction and download,
- strict offline runtime mode.

## Highlights

- Windows-native PST indexing through Outlook COM (`pywin32`)
- SQLite storage in `%LOCALAPPDATA%\\pst_viewer` by default
- Semantic retrieval pipeline with embedding index rebuild
- Visible embedding progress in UI (including partial-index warning)
- Offline-first startup script with model checks

## Architecture

- Backend: FastAPI (`pst_viewer/web_ui.py`)
- Storage: SQLite (`pst_viewer/db.py`)
- PST indexing: Outlook COM (`pst_viewer/outlook_indexer.py`)
- AI client: Ollama HTTP API (`pst_viewer/ollama_ai.py`)
- Frontend: server-rendered HTML + vanilla JS/CSS (`pst_viewer/templates`, `pst_viewer/static`)

## Requirements

### Required

- Windows 10/11
- Python 3.12+ (3.13 recommended)
- Microsoft Outlook Desktop installed and configured

### Optional (semantic search)

- Ollama installed locally
- Local models available (chat + embedding)

## Installation

From project root in PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -r requirements.txt
```

Quick check:

```powershell
python -c "import pythoncom; print('ok')"
```

## Recommended Run (offline-first)

Use:

```powershell
.\.venv\Scripts\Activate.ps1
.\scripts\02_run_dev.ps1
```

What `scripts/02_run_dev.ps1` does:

- starts/restarts Ollama if needed,
- enables strict offline mode by default (`OLLAMA_NO_CLOUD=1`),
- verifies local presence of required models,
- downloads missing models only when internet is available,
- throws a clear error when model is missing and internet is not available,
- starts FastAPI on `127.0.0.1:8000`.

Disable strict offline explicitly:

```powershell
.\scripts\02_run_dev.ps1 -StrictOffline:$false
```

Use explicit models:

```powershell
.\scripts\02_run_dev.ps1 -ChatModel qwen2.5:7b -EmbedModel nomic-embed-text
```

## Manual Run (without helper script)

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Then open:

- `http://127.0.0.1:8000`

## Usage

1. Upload a `.pst`
2. Trigger indexing (or reindex)
3. Open PST page and search
4. For semantic search, click `Indexer IA` to build embeddings first

Notes:

- While embeddings are building, semantic results can be partial (UI shows progress + warning).
- Attachments are extracted during indexing and available per message detail.

## Offline Behavior

- Lexical search: fully local/offline
- Semantic search: local/offline if models are already present
- If strict offline is enabled and a required model is missing:
  - with internet: model is pulled once,
  - without internet: startup fails with explicit error

## Environment Variables

Core:

- `PST_VIEWER_DATA_DIR` (default `%LOCALAPPDATA%\\pst_viewer`)
- `PST_VIEWER_STORE_BODY_MAX_CHARS` (default `50000`)

Ollama:

- `OLLAMA_BASE_URL` (default `http://127.0.0.1:11434`)
- `OLLAMA_MODEL` (default `qwen2.5:7b`)
- `OLLAMA_EMBED_MODEL` (default `nomic-embed-text`)
- `OLLAMA_MODELS` (optional custom model directory)

Search/embedding tuning:

- `PST_VIEWER_SEMANTIC_MIN_SCORE` (default `0.12`)
- `PST_VIEWER_EMBED_BATCH_SIZE` (default `24`)
- `PST_VIEWER_EMBED_WORKERS` (default `6`)

## API Overview

Main routes:

- `GET /` home page
- `GET /pst/{pst_id}` PST page
- `GET /api/psts`
- `POST /api/psts`
- `POST /api/psts/{pst_id}/reindex`
- `GET /api/psts/{pst_id}/messages`
- `GET /api/psts/{pst_id}/messages/{msg_id}`
- `GET /api/psts/{pst_id}/messages/{msg_id}/attachments`
- `GET /api/attachments/{att_id}`
- `POST /api/psts/{pst_id}/embeddings/rebuild`
- `GET /api/psts/{pst_id}/embeddings/status`
- `GET /api/ai/status`
- `POST /api/ai/selftest`

## Project Structure

```text
main.py
pst_viewer/
  config.py
  db.py
  ollama_ai.py
  outlook_indexer.py
  search.py
  web_ui.py
  static/
  templates/
scripts/
  00_check_ollama.ps1
  01_pull_models.ps1
  02_run_dev.ps1
tests/
```

## Testing

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest -q
```

## Troubleshooting

- `No module named pythoncom`:
  - ensure venv is active and `pywin32` is installed from `requirements.txt`
- UI opens but no emails indexed:
  - verify Outlook Desktop is installed and profile is usable
- Semantic search behaves like lexical:
  - confirm `engine=semantic` in UI and embeddings are built
- Attachment list empty:
  - message may not contain extractable file attachments

## Data and Privacy

- Email content, metadata, vectors, and extracted attachments are stored locally.
- In strict offline mode, cloud features in Ollama are disabled.
- Model download is the only network action, and only when model is missing.

## Contributing

PRs are welcome. Read `CONTRIBUTING.md` for workflow, quality checks, and contribution guidelines.

## License

This project is dual-licensed. You may choose either:

- Apache License 2.0 (`LICENSE-APACHE`)
- MIT License (`LICENSE-MIT`)
