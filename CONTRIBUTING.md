# Contributing

Thanks for contributing to `pst_viewer_ai`.

## Scope

This project is a local-first Windows application focused on:
- PST indexing via Outlook COM,
- fast lexical search,
- semantic search with local Ollama models,
- practical and robust UX for real PST workflows.

## Development Setup

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -r requirements.txt
```

Run tests:

```powershell
python -m pytest -q
```

Run app:

```powershell
.\scripts\02_run_dev.ps1
```

## Branch and PR Workflow

1. Create a branch from `main`.
2. Keep PRs focused and small.
3. Add or update tests for behavior changes.
4. Ensure `python -m pytest -q` passes.
5. Open a PR with clear context and validation steps.

## Coding Guidelines

- Keep compatibility with Windows as first-class requirement.
- Prefer simple, explicit code over framework-heavy abstractions.
- Do not silently swallow user-facing failures without status feedback.
- Keep data local-first; avoid adding mandatory cloud dependencies.
- Preserve backward compatibility for DB schema and API when possible.

## Commit Guidelines

Use clear commit messages describing intent and scope.

Recommended style:
- `feat: add semantic cutoff tuning`
- `fix: handle missing attachment file gracefully`
- `docs: update offline startup section`

## Tests and Validation

Before opening a PR:

- run `python -m pytest -q`
- run a quick manual smoke test:
  - upload PST
  - reindex
  - open message detail
  - test lexical + semantic search
  - check attachment download

## Reporting Bugs

Use the bug issue template and include:
- expected behavior
- actual behavior
- reproduction steps
- logs/screenshots if available
- environment (Windows version, Python version, Outlook, Ollama)

## Security

Do not post secrets or private email data in public issues.

If you suspect a security vulnerability, open a private security advisory on GitHub (if enabled) or contact the maintainers privately first.
