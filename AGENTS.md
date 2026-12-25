# AGENTS.md — Guide for AI Coding Agents

Memory Whole is a self-hosted news intelligence tool. It fetches RSS/Atom
headlines from sources across the political spectrum, stores them in SQLite,
clusters them into stories, and generates a static HTML dashboard plus silence,
framing, alert, and digest outputs.

## Repository layout

| Path | Purpose |
|---|---|
| `rss_reader.py` | CLI entry point (`python rss_reader.py`) and pipeline orchestration |
| `markdown_io.py` | Markdown digest formatting, writing, and parsing helpers (re-exported from `rss_reader.py`) |
| `legacy_ui.py` | Legacy HTML calendar and review UI generators (re-exported from `rss_reader.py`) |
| `repair.py` | Legacy source attribution repair from Markdown digests |
| `fetcher.py` | Feed config validation, RSS/Atom fetching with retries, SQLite upserts |
| `db.py` | SQLite schema, queries, story state, daily snapshots |
| `tracker.py` | Story tracking and lifecycle (`active` / `fading` / `gone`) |
| `clustering.py` | Headline clustering (HDBSCAN/DBSCAN, embeddings/TF-IDF) |
| `dashboard.py` | Static 7-tab HTML dashboard, story pages, `api.json` |
| `silence.py` | Detects stories covered by one political side but not the other |
| `framing.py` | Sentiment divergence between left and right coverage |
| `alerts.py` | Disappearance notifications via ntfy and optional webhook |
| `digest.py` | Daily digest via ntfy, SMTP email, and local file |
| `utils.py` | Shared helpers (slugify, leans, colors, favicons) |
| `feeds.example.yaml` | Template feed configuration |
| `feeds.yaml` | Active feed configuration (tracked in git, see gotchas) |
| `scripts/` | Docker/cron/serve helper scripts |
| `tests/` | Pytest suite (`test_*.py`) |
| `docs/` | Algorithm notes (`docs/algorithms.md`) and assets |

Generated artifacts go to `output/` (gitignored).

## Setup, tests, lint and format (offline)

Use an existing virtual environment or create one, then install dependencies:

```bash
python -m pip install -r requirements-dev.txt
```

Test and lint commands (also available through the `Makefile`):

```bash
python -m pytest tests/ -v   # or: make test
python -m pytest -q          # quick local run
python -m ruff check .       # or: make lint (also runs black --check)
python -m black --check .    # format check
python -m black .            # or: make format
```

`requirements-dev.txt` installs runtime requirements plus `black`, `ruff`, and
`pytest`. Tests, lint and format checks must work fully offline — do not add
tests that require live network access or downloads.

## Code style and conventions

- Format with **black**, line length **88** (`[tool.black]` in `pyproject.toml`).
- Lint with **ruff** using `select = ["E", "F", "I", "W"]` and
  `extend-ignore = ["E203", "E501"]`, line length 88.
- Keep imports sorted (isort profile `black`, line length 88).
- Follow the existing style: standard-library/third-party/local imports grouped,
  type hints on new or modified functions, `pathlib.Path` for paths, and YAML
  config keys read with sensible defaults.
- Keep changes focused and consistent with surrounding code.

## Testing expectations

- All tests must be **offline and deterministic**: no live feed fetches, no SMTP
  or webhook calls, no external downloads. Use `tmp_path` / in-memory SQLite
  (see `tests/conftest.py`) and monkeypatch network-facing functions.
- Avoid time-sensitive assertions; use fixed dates or freezes where relevant.
- Add or update tests for every behaviour change, including fallback paths and
  CLI/config edge cases.
- Run the full suite before committing; the current suite has 470 passing tests
  plus 169 subtests.

## Documentation conventions

- Update `README.md` when user-facing CLI flags, configuration, outputs or setup
  steps change; keep module and project-structure tables accurate.
- Update `docs/algorithms.md` when clustering, scoring or lifecycle logic changes.
- Use fenced code blocks with language tags and keep lines readable.
- Document defaults honestly and match `feeds.example.yaml` / code.

## Lessons and gotchas

- `feeds.yaml` is tracked in git even though `.gitignore` lists it. Do not remove
  it from tracking or assume it is user-local.
- The GitHub description/pyproject mention "36 sources", but `feeds.yaml` and the
  README list **27**; treat 27 as the current count.
- `Dockerfile` is pinned to `python:3.13-slim` (matching CI) because `hdbscan`
  lacks cp315 wheels. Embeddings are off by default (`MW_USE_EMBEDDINGS=0`,
  torch-free image); build with `--build-arg WITH_EMBEDDINGS=1` to install CPU
  PyTorch plus `requirements-embeddings.txt` and warm the model cache.
  `sentence-transformers` lives in `requirements-embeddings.txt`, not
  `requirements.txt`.
- CI in `.github/workflows/ci.yml` currently runs only on `workflow_dispatch`;
  do not assume every push is tested.
- `faiss` is deliberately not imported unless `MW_USE_FAISS=1` (truthy values),
  because faiss wheels can SIGILL on CPUs without AVX2.
- Clustering degrades gracefully: HDBSCAN falls back to DBSCAN, and
  sentence-transformers embeddings fall back to TF-IDF when optional packages
  are unavailable. Preserve these fallbacks.
- `feeds.yaml` contains real ntfy topic names. Never add real webhook URLs, SMTP
  passwords, tokens, or other secrets to tracked files.
- `black --check .` may flag pre-existing formatting drift in untouched files;
  do not reformat unrelated modules as part of a focused change.
- First run against an empty database automatically backpopulates from feed
  archives, so smoke tests should use a temporary output directory or DB.

## Do not change without owner approval

- CI workflows (`.github/workflows/`)
- `Dockerfile` and `docker-compose.yml`
- Deploy and helper scripts in `scripts/`
- Feed configuration defaults for alerts and digest in `feeds.yaml`
- Licenses
- Major dependency upgrades
