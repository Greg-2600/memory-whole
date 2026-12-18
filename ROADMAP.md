# Memory Whole Roadmap — December 2026

This roadmap records the verified state of Memory Whole as of December 17, 2026 on current `origin/main` (`e2348f1`) and the highest-value, lowest-risk work ahead. Sizes mean: **S** = one small pull request, **M** = one focused pull request across a module and its tests, **L** = more than one pull request.

## Current state

**Project.** Memory Whole is a self-hosted news-intelligence tool. It fetches headlines from 27 RSS sources across the political spectrum, stores them in SQLite, clusters them into stories, tracks story rise/persistence/disappearance, detects silence gaps and framing divergence, and generates a static dashboard plus optional alerts and a daily digest.

**Modules.**

- `rss_reader.py` — CLI entry point and pipeline orchestration, plus legacy `--backpopulate`, `--import-markdown`, and markdown-based commands.
- `markdown_io.py` — Markdown digest formatting, writing, and parsing helpers, re-exported from `rss_reader.py` for compatibility.
- `legacy_ui.py` — legacy calendar and review UI generators, re-exported from `rss_reader.py` for compatibility.
- `fetcher.py` — RSS feed validation, fetching with retries, and stale-item quarantine.
- `db.py` — SQLite schema, headline/story queries, daily snapshots, and artifact-source filtering.
- `clustering.py` — hybrid lexical/semantic story clustering (RapidFuzz, TF-IDF, optional sentence-transformer embeddings, HDBSCAN/DBSCAN, opt-in Faiss).
- `tracker.py` — story lifecycle tracking and merge/split handling.
- `dashboard.py` — static HTML dashboard generation (7 tabs).
- `silence.py` — left/right silence-gap detection.
- `framing.py` — VADER-based sentiment divergence between sides.
- `alerts.py` — disappearance alerts via ntfy and webhook.
- `digest.py` — daily digest via ntfy, email, and text file.
- `repair.py` — legacy source attribution repair from Markdown digests.
- `utils.py` — shared helpers (feeds, colors, leans, slugs, summaries).
- `scripts/` — container, cron, and run helpers; `docs/algorithms.md` documents clustering and story state.

**Feeds and attribution.** `feeds.yaml` contains 27 feeds, matching the README and the updated `pyproject.toml` description. Merged digests now emit the real outlet from `_feed_name`, `--import-markdown` skips and reports legacy digest pseudo-sources, and `--repair-sources` recovers legacy rows from Markdown (`repair.py`, PR #27).

**Tests and linters.** The suite has 200 passing tests plus 2 subtests; `ruff check .` and `black --check .` pass on current `origin/main`. `README.md` still advertises 139 tests in its badge, tree, and Development section, and `AGENTS.md` repeats 139; `pyproject.toml` still carries unused `[tool.pylint.*]` sections even though `pylint` is not installed by `requirements-dev.txt`.

**CI.** `.github/workflows/ci.yml` defines a Python 3.11/3.12/3.13 matrix running black, ruff, and pytest, but the workflow has only `workflow_dispatch` since commit `a3f4b0f` ("Disable GitHub Actions CI automatic triggers"). Pull requests therefore receive no checks; PR #7 is open to add `pull_request`/`push` triggers and is a held owner decision.

**Docker.** The Dockerfile is pinned to `python:3.13-slim` after Dependabot PR #6 bumped it to `python:3.15-slim` (which failed to build because `hdbscan 0.8.44` publishes wheels only up to cp314 and the image lacks `gcc`). The image is torch free by default (`WITH_EMBEDDINGS=0`): only `requirements.txt` is installed, no model is pre-downloaded, and `MW_USE_EMBEDDINGS=0` forces TF-IDF. Building with `--build-arg WITH_EMBEDDINGS=1` installs torch from the CPU wheel index plus `requirements-embeddings.txt`, pre-downloads `sentence-transformers/all-MiniLM-L6-v2`, and sets `MW_USE_EMBEDDINGS=1`. The entrypoint serves `output/` with `python -m http.server` on port 4747, starts a cron job that runs the pipeline every 2 hours, and runs `--backpopulate` on first start when `output/` is empty.

**Runtime memory.** The memory-reduction queue is done. Post-change synthetic offline measurements include: first-run backpopulation `tracemalloc` 63.78 → 16.64 MiB, then 11.59 → 0.52 MiB after staging on disk; clustering nearest-neighbor batching 53.90 → 31.10 MiB, TF-IDF text bound/float32 84.15 → 20.05 MiB, and SQL-bounded summaries 16.29 → 13.54 MiB; markdown import streaming 15.46 → 0.26 MiB; per-feed release 18.86 → 9.70 MiB; legacy markdown detection 44.63 → 22.31 MiB; dashboard streaming 11.76 → 2.75 MiB, lightweight story headlines 49.35 → 0.12 MiB, and bounded framing samples 9.13 → 0.57 MiB. A no-embedding pipeline run peaks around 190 MB; lazy `sentence_transformers` import keeps `torch` out of non-embedding runs.

**Config and docs hygiene (verified gaps).** `feeds.yaml` is tracked in git even though `.gitignore` lists it, and contains real ntfy topics. `dashboard.generate` hardcodes framing thresholds instead of reading the `framing` config documented in README/`feeds.example.yaml` (setting `framing.enabled: false` still renders framing cards). `rss_reader.load_config`/`fetcher.validate_feeds` do not validate config section/entry shapes, and `rss_reader.main` continues after feed validation errors and lets YAML/SQLite errors escape as tracebacks. Feed-supplied links are escaped but not scheme-checked in generated HTML, and `legacy_ui.py` renders some feed data via `innerHTML`/raw script JSON.

## Held for owner (owner/operator decisions — not loop work)

These items touch held categories (CI/release workflows, Dockerfiles/infra, secrets/config defaults) and need owner approval rather than loop PRs:

- **Run CI on pull requests — S — PR #7 open.** `ci/enable-pr-ci-1216` adds `pull_request` and `push` triggers to `.github/workflows/ci.yml`; workflow changes are owner-held. Still open as PR #7; main remains `workflow_dispatch` only.
- **Untrack `feeds.yaml` and clear committed ntfy topics — S — still open.** `git ls-files feeds.yaml` confirms the file is tracked; it enables alerts/digest with real `ntfy_topic` values. Removing it from tracking and clearing topics (keeping `feeds.example.yaml` as the template with alerts/digest disabled) is a secrets/config-defaults owner decision.
- **Docker image follow-ups — M — owner.** The Dockerfile already installs CPU-only torch from the PyTorch CPU index when `WITH_EMBEDDINGS=1`, but verifying/iterating the image build and embedding warm-up remains owner infra work. A Docker build/healthcheck smoke check in CI (`tests/test_container_infra.py` covers static config only) also touches Dockerfiles/workflows and is owner-held.

## Done recently

- **December 17, 2026 — Formatting and metadata cleanup — done.** `black --check .` is clean on main; `pyproject.toml` and README describe 27 sources; README development commands use ruff rather than removed pylint/bandit commands. (Remaining README test counts/tree and dead `pyproject.toml` pylint config are queued in Next.)
- **December 17, 2026 — Docker build restored (#18, `e3645cb`) — done.** Pinned the Dockerfile base image back to `python:3.13-slim`, matching the CI test matrix; made the default image torch free (`WITH_EMBEDDINGS=0`) and moved `sentence-transformers` to `requirements-embeddings.txt` for the optional CPU-PyTorch build arg.
- **December 17, 2026 — Markdown source attribution — done.** `markdown_for_feed`/`backpopulate_daily` emit the real outlet from `_feed_name` (or the feed name) in merged digest entries, and `--import-markdown` reports and skips legacy digest-titled entries instead of silently importing them as `"Unknown"`; regression tests in `tests/test_rss_reader.py` and `tests/test_from_markdown.py`.
- **December 17, 2026 — Sentence embeddings optional and lazy — done.** Added `settings.embeddings` (default `true`) and `MW_USE_EMBEDDINGS` so deployments on a 1 GB VM can force TF-IDF; moved `sentence_transformers` import behind the embedding code path so importing `rss_reader`/`clustering` and TF-IDF fallback never load `torch`. Tests cover both switches and the import boundary.
- **December 17, 2026 — Optional embedding packaging and legacy repair (#26, #27) — done.** Moved `sentence-transformers` into the `embeddings` extra in `pyproject.toml` and added packaging consistency tests; added `repair.py` and `--repair-sources`/`--dry-run` to recover legacy `"Unknown"`/digest-title sources idempotently, with coverage in `tests/test_repair.py`.
- **December 17, 2026 — Memory reduction queue complete (#14–#25) — done.** Bounded first-run backpopulation (#14), batched/streamed nearest-neighbor queries (#15), bounded TF-IDF text with float32 sparse features (#16), streamed Markdown imports (#17), released parsed feeds between iterations (#19), streamed legacy Markdown detection with bounded summaries (#20), bounded recent-headline summaries in SQL (#21), streamed dashboard HTML generation (#22), staged backpopulation entries on disk (#23), streamed lightweight story headline metadata (#24), and bounded framing headline samples (#25). Measurements are summarized under Runtime memory.
- **December 17, 2026 — Module extractions (#28, #29) — done.** Extracted Markdown digest helpers into `markdown_io.py` (#28, `2e42cd6`) and legacy calendar/review UI into `legacy_ui.py` (#29, `e2348f1`), with backward-compatible re-exports and characterization tests (`tests/test_markdown_io.py`, `tests/test_legacy_ui.py`). Remaining module-splitting slices are tracked in Later.
- **November 2026 — Docker base bump (#6, `9eb6797`).** Dependabot moved the image from `python:3.11-slim` to `python:3.15-slim`, introducing the build failure later fixed by #18.
- **November 2026 — Alerts, digest, and attribution cleanup (`b0747ae`).** Enabled alerts/digest, scrubbed digest pseudo-sources from source-facing queries, and pre-baked embedding weights into the Docker image.
- **November 2026 — Stale pipeline fixes (`2ccb4b4`).** Removed `faiss-cpu` because its wheels can SIGILL on non-AVX2 CPUs, expanded to 27 verified feeds, added fetch retries, and quarantined stale items.
- **November 2026 — Test and dependency maintenance.** Fixed time-bombed and environment-dependent ranking/clustering tests (`3d240ae`), enabled Dependabot version and security updates (`be79fc6`), and bumped `actions/setup-python` (#4) and `actions/checkout` (#5).
- **June 2026 — Clustering and docs.** Tightened story clustering with persistence caps and fallback handling (`e8131be`, `f8d0df4`) and added `docs/algorithms.md` (`0a6174f`).
- **June 2026 — Pipeline and container fixes.** Disabled automatic CI triggers (`a3f4b0f`), removed the default per-feed item cap (`76a22dd`), tuned the multi-source dashboard and cron cadence (`f9f1384`), and merged container/feed/lint cleanups (#1–#3, including `8d9fbf3` and `cf9238a`).

## Next

Basics first, in priority order: correctness/input validation, reliability/error handling, test coverage, docs/packaging hygiene, then security basics. Nice-to-have features, new endpoints, UI cards, exports, and polish come only after these.

1. **Honor framing settings when generating the dashboard — S.** `dashboard.generate` hardcodes `analyze_framing(conn, min_sources=2, min_divergence=0.1, lookback_days=window_days)` instead of reading the `framing` block (`enabled`, `min_sources`, `min_divergence`, `lookback_days`) documented in `README.md` and `feeds.example.yaml`; verified offline that `config={"framing": {"enabled": False}}` still renders framing cards. Read the section with `framing.py` defaults (`3`, `0.25`, `14`), skip analysis/cards when disabled, and add tests in `tests/test_dashboard.py`.
2. **Validate config shapes and fail cleanly on CLI/database errors — M.** `rss_reader.load_config` only checks that `feeds` is a non-empty list: `settings: null` raises `AttributeError`, a non-mapping feed entry crashes `fetcher.validate_feeds` at `entry.get`, and `rss_reader.main` prints feed validation errors but still fetches invalid URLs; malformed YAML and SQLite/OS errors escape as tracebacks and `main` skips closing the connection on failure. Validate section/entry mappings, abort on validation errors, catch expected YAML/SQLite/OS errors with a clear non-zero exit, close the DB in `finally`, and cover these paths offline in `tests/test_rss_reader.py` and `tests/test_fetcher.py`.
3. **Add direct tests for snapshot maintenance and digest email — S.** `db.update_daily_snapshots` and `db.backfill_daily_snapshots` have no direct assertions in `tests/test_db.py` (only indirect calls), and `digest._send_email` plus SMTP success/failure/disabled-config paths are untested in `tests/test_digest.py`. Add deterministic offline tests for snapshot upserts/peaks/backfilled dates and mocked SMTP delivery/failure.
4. **Refresh stale docs and packaging hygiene — S.** `README.md` still advertises 139 tests in the badge, project tree, and Development section (suite is 200 passing plus 2 subtests) and omits `legacy_ui.py`, `test_legacy_ui.py`, and newer test files; `AGENTS.md` repeats 139; `pyproject.toml` still defines `[tool.pylint.*]` even though `pylint` is not in `requirements-dev.txt`. Update the counts/trees and remove the dead pylint config; verify with `pytest -q`, `black --check .`, and `ruff check .`.
5. **Sanitize feed-supplied links and legacy HTML output — M.** `dashboard._write_story_page` HTML-escapes but does not scheme-check `headlines.url` before writing `<a href>`, so a `javascript:` link from a feed stays clickable; `legacy_ui.write_review_ui` interpolates unescaped feed titles/links into `innerHTML`, and `legacy_ui.write_calendar_html` embeds `json.dumps(clusters)` inside `<script>` without escaping `</script>`. Allowlist `http`/`https` links, escape/serialize safely in both modules, and add offline crafted-feed tests in `tests/test_dashboard.py` and `tests/test_legacy_ui.py`.

## Later

1. **Break up the largest modules — L — in progress.** First slice extracted Markdown digest helpers into `markdown_io.py` (#28) and added `tests/test_markdown_io.py`; second slice extracted legacy calendar/review UI into `legacy_ui.py` (#29) with `tests/test_legacy_ui.py`; both keep backward-compatible re-exports in `rss_reader.py`. Remaining slices: further `rss_reader.py` extractions and `dashboard.py` (~1,560 lines), after the higher-priority Next correctness, coverage, hygiene, and security work lands.
