# Memory Whole Roadmap — December 2026

This roadmap records the verified state of Memory Whole as of December 16, 2026 and the highest-value, lowest-risk work ahead. Sizes mean: **S** = one small pull request, **M** = one focused pull request across a module and its tests, **L** = more than one pull request.

## Current state

**Project.** Memory Whole is a self-hosted news-intelligence tool. It fetches headlines from 27 RSS sources across the political spectrum, stores them in SQLite, clusters them into stories, tracks story rise/persistence/disappearance, detects silence gaps and framing divergence, and generates a static dashboard plus optional alerts and a daily digest.

**Modules.**

- `rss_reader.py` — CLI entry point and pipeline orchestration, plus legacy `--backpopulate`, `--import-markdown`, and markdown-based commands.
- `fetcher.py` — RSS feed validation, fetching with retries, and stale-item quarantine.
- `db.py` — SQLite schema, headline/story queries, daily snapshots, and artifact-source filtering.
- `clustering.py` — hybrid lexical/semantic story clustering (RapidFuzz, TF-IDF, optional sentence-transformer embeddings, HDBSCAN/DBSCAN, opt-in Faiss).
- `tracker.py` — story lifecycle tracking and merge/split handling.
- `dashboard.py` — static HTML dashboard generation (7 tabs).
- `silence.py` — left/right silence-gap detection.
- `framing.py` — VADER-based sentiment divergence between sides.
- `alerts.py` — disappearance alerts via ntfy and webhook.
- `digest.py` — daily digest via ntfy, email, and text file.
- `utils.py` — shared helpers (feeds, colors, leans, slugs, summaries).
- `scripts/` — container, cron, and run helpers; `docs/algorithms.md` documents clustering and story state.

**Feeds.** `feeds.yaml` contains 27 feeds, matching the README. The GitHub repository description and `pyproject.toml` description still say 36 sources.

**Tests and linters.** The suite has 159 pytest tests and passes locally; `ruff check .` and `black --check .` pass.

**CI.** `.github/workflows/ci.yml` defines a Python 3.11/3.12/3.13 matrix running black, ruff, and pytest, but the workflow has only `workflow_dispatch` since commit `a3f4b0f` ("Disable GitHub Actions CI automatic triggers"). Pull requests therefore receive no checks.

**Docker.** The Dockerfile is pinned to `python:3.13-slim` after Dependabot PR #6 bumped it to `python:3.15-slim` (which failed to build because `hdbscan 0.8.44` publishes wheels only up to cp314 and the image lacks `gcc`). The image is torch free by default (`WITH_EMBEDDINGS=0`): only `requirements.txt` is installed, no model is pre-downloaded, and `MW_USE_EMBEDDINGS=0` forces TF-IDF. Building with `--build-arg WITH_EMBEDDINGS=1` installs CPU-only PyTorch plus `requirements-embeddings.txt`, pre-downloads `sentence-transformers/all-MiniLM-L6-v2`, and sets `MW_USE_EMBEDDINGS=1`. The entrypoint serves `output/` with `python -m http.server` on port 4747, starts a cron job that runs the pipeline every 2 hours, and runs `--backpopulate` on first start when `output/` is empty.

**Runtime memory.** Importing `rss_reader` eagerly imported `sentence_transformers` (now lazy) and first-run `backpopulate_daily` retained every feed archive entry verbatim. With the lazy import and optional embeddings switch, a no-embedding pipeline run peaks around 190 MB; streaming per-entry compact summaries during backpopulation further cut the synthetic offline backpopulate peak from 63.78 to 16.64 MiB (`tracemalloc`, max RSS 201.30 → 152.46 MB). Batching nearest-neighbor queries during clustering also cut a synthetic 2,000-headline tracker run from 53.90 to 31.10 MiB (`tracemalloc`, max RSS 220.62 → 193.55 MB). Bounding TF-IDF clustering input to the first 600 characters per headline/summary and using float32 sparse features cut that same synthetic 2,000-headline × 300-word-summary tracker workload from 84.15 to 20.05 MiB (`tracemalloc`) and max RSS 375.12 → 191.09 MB (delta 233.34 → 49.53 MB). Streaming `--import-markdown` entry parsing cut a synthetic offline archive (20 files × 200 entries with ~3 KB summaries, 12.4 MB on disk) from 15.46 to 0.26 MiB (`tracemalloc`) and process max RSS delta from 17.88 to 0.12 MB. Releasing each feed's parsed archive before fetching the next feed cut a synthetic offline fetch workload (10 feeds × 400 entries with ~17 KB content each) from 18.86 to 9.70 MiB (`tracemalloc`) and max RSS from 155.88 to 146.48 MB; applying the same release during backpopulation cut that workload from 48.56 to 39.23 MiB (`tracemalloc`) and max RSS from 197.87 to 188.66 MB. Streaming legacy markdown detection (`--detect-important --from-markdown`) and dropping the duplicate unbounded document list in `detect_important_clusters` cut a synthetic offline archive (20 files × 200 entries with ~3 KB summaries, 12.4 MB on disk) from 44.63 to 22.31 MiB (`tracemalloc`) and max RSS from 205.81 to 176.27 MiB (delta 71.83 → 42.28 MB).

**Source attribution.** Merged daily markdown files write entries as `- Source: Daily RSS Digest - DATE`, because `markdown_for_feed` falls back to the digest title passed as `feed_name` instead of each item's `_feed_name`. `load_entries_from_markdown` reads that line into `_feed_name`, and `--import-markdown` converts `Daily RSS Digest` pseudo-sources to `"Unknown"` rather than recovering the outlet. Source-facing queries in `db.py` exclude digest-titled legacy rows, so the real publisher is lost for those headlines.

**Config and docs hygiene.** `feeds.yaml` is tracked in git even though `.gitignore` lists it; it enables alerts and digest with configured ntfy topics. The README development section lists `pylint` and `bandit`, which are not in `requirements-dev.txt`.

## Done recently

- **November 2026 — Docker base bump (#6, `9eb6797`).** Dependabot moved the image from `python:3.11-slim` to `python:3.15-slim`, introducing the current build failure.
- **November 2026 — Alerts, digest, and attribution cleanup (`b0747ae`).** Enabled alerts/digest, scrubbed digest pseudo-sources from source-facing queries, and pre-baked embedding weights into the Docker image.
- **November 2026 — Stale pipeline fixes (`2ccb4b4`).** Removed `faiss-cpu` because its wheels can SIGILL on non-AVX2 CPUs, expanded to 27 verified feeds, added fetch retries, and quarantined stale items.
- **November 2026 — Test and dependency maintenance.** Fixed time-bombed and environment-dependent ranking/clustering tests (`3d240ae`), enabled Dependabot version and security updates (`be79fc6`), and bumped `actions/setup-python` (#4) and `actions/checkout` (#5).
- **June 2026 — Clustering and docs.** Tightened story clustering with persistence caps and fallback handling (`e8131be`, `f8d0df4`) and added `docs/algorithms.md` (`0a6174f`).
- **June 2026 — Pipeline and container fixes.** Disabled automatic CI triggers (`a3f4b0f`), removed the default per-feed item cap (`76a22dd`), tuned the multi-source dashboard and cron cadence (`f9f1384`), and merged container/feed/lint cleanups (#1–#3, including `8d9fbf3` and `cf9238a`).

## Now

1. **Restore the Docker build — S — done.** Pinned the Dockerfile base image back to `python:3.13-slim`, matching the CI test matrix; made the default image torch free (`WITH_EMBEDDINGS=0`) and moved `sentence-transformers` to `requirements-embeddings.txt` for the optional CPU-PyTorch build arg.
2. **Run CI on pull requests — S.** Add `pull_request` (and `push` for `main`) triggers to `.github/workflows/ci.yml` so black, ruff, and pytest gate every change.
3. **Make black clean — S.** Run `black` on the five unformatted files (`fetcher.py`, `dashboard.py`, and three test files). Formatting only; no behavior change.
4. **Untrack `feeds.yaml` — S.** Remove it from git tracking with `git rm --cached` so the local config stays ignored, and clear the committed ntfy topics; keep `feeds.example.yaml` as the tracked template (alerts/digest disabled, empty topics).
5. **Fix markdown source attribution — M — done.** `markdown_for_feed`/`backpopulate_daily` now emit the real outlet from `_feed_name` (or the feed name) in merged digest entries, and `--import-markdown` reports and skips legacy digest-titled entries instead of silently importing them as `"Unknown"`. Added regression tests in `tests/test_rss_reader.py` and `tests/test_from_markdown.py`.
6. **Make sentence embeddings optional — S — done.** Added `settings.embeddings` (default `true`) and `MW_USE_EMBEDDINGS` (docs/example config updated) so deployments on a 1 GB VM can force the TF-IDF clustering path. When off, clustering never imports `sentence_transformers` or `torch`; added subprocess tests covering both the config flag and environment switch.

## Next

1. **Lazy-load `sentence_transformers` — M — done.** Moved the import in `clustering.py` behind the code path that actually uses embeddings, so importing `rss_reader` and non-embedding fallback runs avoid loading `torch` (measured peak around 1.1–1.2 GB RSS versus around 190 MB blocked). Added tests that importing `rss_reader`/`clustering` does not load `sentence_transformers` or `torch`, and that clustering falls back to TF-IDF without the package.
2. **Use CPU-only PyTorch in the image — M.** Adjust requirement/install constraints so Docker installs the CPU `torch` wheel instead of CUDA `nvidia-*` and `triton` libraries, cutting the image far below 6.4 GB; verify the build and embedding model warm-up still work.
3. **Add a Docker build check to CI — M.** After the base-image fix, add a container build and healthcheck smoke test so the image build cannot regress silently, plus tests covering entrypoint first-run/backpopulate behavior.
4. **Align docs, metadata, and dev tooling — S — done.** Updated `pyproject.toml` description and README development commands from 36 sources to 27 sources and removed unused `pylint` and `bandit` commands from development docs to match ruff-based linting.
5. **Bound first-run backpopulation memory — S — done.** `backpopulate_daily` now streams entries feed by feed into per-date buckets as compact records with pre-bounded summaries instead of keeping every full feedparser entry in an `all_entries` list. On a synthetic offline archive (10 feeds × 400 entries with ~17 KB summaries), `tracemalloc` peak fell from 63.78 to 16.64 MiB and process max RSS from 201.30 to 152.46 MB (delta 68.12 → 19.50 MB). Added regression coverage in `tests/test_rss_reader.py`.
6. **Batch and stream nearest-neighbor queries — S — done.** `clustering._nearest_neighbor_pairs` now queries the sklearn cosine index in chunks of 256 rows and yields candidate pairs lazily instead of materializing full query distance buffers and a pair list. On a synthetic offline tracker run (2,000 headlines × 300-word summaries, embeddings disabled), `tracemalloc` peak fell from 53.90 to 31.10 MiB, RSS delta from 82.68 to 54.95 MB, and process max RSS from 220.62 to 193.55 MB while producing the same 91 stories. Added chunking, laziness, and cross-chunk regression tests in `tests/test_clustering.py`.
7. **Bound TF-IDF clustering text and sparse matrix memory — S — done.** `clustering` now bounds each headline/summary text to 600 characters before TF-IDF vectorization and stores sparse features as `float32`. On the synthetic offline tracker workload (2,000 headlines × 300-word summaries, embeddings disabled), `tracemalloc` peak fell from 84.15 to 20.05 MiB and max RSS from 375.12 to 191.09 MB (delta 233.34 → 49.53 MB). Added bounded-text and float32 vectorization tests in `tests/test_clustering.py`.
8. **Stream markdown imports — S — done.** `rss_reader` now provides `iter_entries_from_markdown` to yield digest entries one file and section at a time, and `--import-markdown` upserts lazily instead of retaining every parsed entry in a list. On the synthetic offline archive (20 files × 200 entries with ~3 KB summaries, 12.4 MB on disk), `tracemalloc` peak fell from 15.46 to 0.26 MiB and process max RSS delta fell from 17.88 to 0.12 MB. Added streaming/laziness coverage in `tests/test_from_markdown.py` and updated the import regression in `tests/test_rss_reader.py`.
9. **Release parsed feeds between fetch and backpopulate iterations — S — done.** `fetcher.fetch_all_feeds` and `rss_reader.backpopulate_daily` now clear the parsed feed and last entry at the end of each feed iteration, so the previous archive is not kept alive while the next feed is downloaded. On a synthetic offline workload (10 feeds × 400 entries with ~17 KB content each), fetch `tracemalloc` peak fell from 18.86 to 9.70 MiB (max RSS 155.88 → 146.48 MB) and backpopulation fell from 48.56 to 39.23 MiB (max RSS 197.87 → 188.66 MB). Added weak-reference regression tests in `tests/test_fetcher.py` and `tests/test_rss_reader.py`.
10. **Stream legacy markdown detection and bound retained summaries — S — done.** `detect_important_clusters` now accepts any iterable, keeps only bounded per-entry summaries and metadata while scanning, and no longer builds a duplicate unbounded `docs` list; `_legacy_detect_from_markdown` now streams archive entries with `iter_entries_from_markdown` instead of loading every full summary via `load_entries_from_markdown`. On a synthetic offline archive (20 files × 200 entries with ~3 KB summaries, 12.4 MB on disk), `tracemalloc` peak fell from 44.63 to 22.31 MiB and process max RSS fell from 205.81 to 176.27 MiB (delta 71.83 → 42.28 MB). Added streaming and bounded-summary regression tests in `tests/test_from_markdown.py`.

## Later

1. **Split optional embedding dependencies — M.** Put `sentence-transformers` (and the embedding stack) in an optional extra so core installs stay lightweight and the fallback path is the default deployment footprint.
2. **Recover legacy attributed data — M.** Provide a documented path to re-import or repair historical headlines currently stored with `"Unknown"` or filtered digest-title sources where per-feed markdown is still available.
3. **Break up the largest modules — L.** Refactor `rss_reader.py` (1322 lines) and `dashboard.py` (1563 lines) into smaller modules with characterization tests, after the higher-priority correctness and CI work lands.
