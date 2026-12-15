## Agent skills

### Issue tracker

Issues and specs are tracked in GitHub Issues, using the `gh` CLI. Read one with `gh issue view <n> --json title,body,labels,comments --jq '{title, body, labels: [.labels[].name], comments: [.comments[].body]}'`. Everything else: `docs/agents/issue-tracker.md`.

### Triage labels

Default canonical labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Checks

The check: `uvx ruff@0.17.7 check .`, `uv run --with mypy==1.13.0 --with markdown==3.7 --with pytest==9.2.0 mypy .` and `uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests`. CI (`.github/workflows/ci.yml`) runs the pytest command; adding `ruff check` and `mypy .` to it is pending the owner (workflow files can't be pushed by the factory). While iterating, run one test file: `uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests/<file>.py`.

### Coding standards

Python code follows `CODING_STANDARDS.md`; lint and type settings live in `pyproject.toml` (dev-only: the scripts stay runnable as uv scripts).
