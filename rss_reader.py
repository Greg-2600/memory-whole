"""RSS reader / Memory Whole CLI.

Main entry point: fetches RSS feeds, stores headlines in a SQLite database,
clusters them into stories, tracks story lifecycles (active → fading → gone),
and generates an HTML dashboard.

Legacy sub-commands (--backpopulate, --detect-important, --from-markdown) are
still supported for backward compatibility.
"""

# pylint: disable=too-many-locals

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import sqlite3
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Iterable, NoReturn

# New pipeline modules
import feedparser
import yaml

import alerts
import dashboard
import db as db_mod
import digest
import fetcher
import tracker
from clustering import MAX_CLUSTERING_TEXT_CHARS
from clustering import cluster_entries as _cluster_entries

# Backward-compatible re-exports of the extracted legacy HTML UI helpers.
from legacy_ui import (  # noqa: F401
    write_calendar_html,
    write_review_ui,
)

# Backward-compatible re-exports of the extracted Markdown digest helpers.
from markdown_io import (  # noqa: F401  # pylint: disable=unused-import
    _compact_markdown_entry,
    _iter_markdown_file_entries,
    _parse_markdown_section,
    iter_entries_from_markdown,
    load_entries_from_markdown,
    markdown_for_feed,
    write_markdown,
    write_multi_source_md,
)
from utils import (
    DEFAULT_USER_AGENT,
    first_non_empty,
    is_safe_http_url,
    item_datetime,
    strip_html,
)

# Optional heavy deps for legacy clustering path
try:
    from sklearn.cluster import DBSCAN as _dbscan_cls
    from sklearn.decomposition import TruncatedSVD as _truncated_svd_cls
    from sklearn.feature_extraction.text import TfidfVectorizer as _tfidf_vectorizer_cls
except ImportError:  # pragma: no cover - optional import
    _tfidf_vectorizer_cls = None
    _truncated_svd_cls = None
    _dbscan_cls = None

# Backward-compatible exports used by legacy tests/callers.
# pylint: disable=invalid-name
TfidfVectorizer = _tfidf_vectorizer_cls
TruncatedSVD = _truncated_svd_cls
DBSCAN = _dbscan_cls
# pylint: enable=invalid-name


def _positive_int(value: str) -> int:
    """Argparse type helper: require a positive integer (e.g. ``--limit``)."""
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a positive integer")
    return parsed


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Memory Whole — track news headlines over time.",
    )
    parser.add_argument(
        "--config",
        default="feeds.yaml",
        help="Path to YAML config file (default: feeds.yaml)",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Override output directory from config",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=None,
        help="Override max items per feed from config",
    )

    # --- New pipeline flags ---
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="Fetch feeds into the database but skip tracking and dashboard",
    )
    parser.add_argument(
        "--dashboard-only",
        action="store_true",
        help="Regenerate dashboard from existing database (no fetch)",
    )
    parser.add_argument(
        "--import-markdown",
        action="store_true",
        help="Import existing Markdown digest files into the database",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print a summary of story statuses and exit",
    )
    parser.add_argument(
        "--repair-sources",
        action="store_true",
        help=(
            "Repair legacy Unknown/digest-title headline sources from available "
            "Markdown digest files"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview --repair-sources changes without modifying the database",
    )
    parser.add_argument(
        "--export-csv",
        nargs="?",
        const="",
        metavar="PATH",
        help=(
            "Export all stories to a CSV file and exit without fetching or "
            "writing (default path: <output-dir>/stories.csv)"
        ),
    )
    parser.add_argument(
        "--export-json",
        nargs="?",
        const="",
        metavar="PATH",
        help=(
            "Export all stories to a JSON file and exit without fetching or "
            "writing (default path: <output-dir>/stories.json)"
        ),
    )
    parser.add_argument(
        "--story",
        default=None,
        metavar="ID_OR_SLUG",
        help=(
            "Print one stored story and its headlines "
            "(read-only; no fetch, no tracking) and exit"
        ),
    )
    parser.add_argument(
        "--search",
        default=None,
        metavar="QUERY",
        help=(
            "Search stored stories and headlines in the database "
            "(read-only; no fetch, no tracking) and exit"
        ),
    )
    parser.add_argument(
        "--limit",
        type=_positive_int,
        default=20,
        metavar="N",
        help="Maximum results per section for --search (default: 20)",
    )

    # --- Legacy flags (still work, print deprecation notice) ---
    parser.add_argument(
        "--summary-sentences",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--summary-words",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--backpopulate",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--detect-important",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--from-markdown",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--show-only-multi",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args()


def load_config(path: Path) -> dict[str, Any]:
    """Load configuration from YAML and apply defaults.

    Raises FileNotFoundError when the path does not exist and ValueError when
    the YAML root or a config section has the wrong shape, nested option values
    or notification destinations are invalid, or when the `feeds` list is
    missing, empty, or contains a non-mapping entry.
    """
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with path.open("r", encoding="utf-8") as file:
        loaded = yaml.safe_load(file)

    data = {} if loaded is None else loaded
    if not isinstance(data, Mapping):
        raise ValueError(f"Config root must be a mapping (got {type(data).__name__})")
    if not isinstance(data, dict):
        data = dict(data)

    validation_errors = fetcher.config_errors(data)
    if validation_errors:
        raise ValueError("; ".join(validation_errors))

    if "feeds" not in data or not isinstance(data["feeds"], list) or not data["feeds"]:
        raise ValueError("Config must contain a non-empty 'feeds' list")

    for i, entry in enumerate(data["feeds"]):
        if not isinstance(entry, Mapping):
            raise ValueError(
                f"Feed entry {i} must be a mapping (got {type(entry).__name__})"
            )

    data.setdefault("settings", {})
    data["settings"].setdefault("output_dir", "output")
    data["settings"].setdefault("max_items_per_feed", None)
    data["settings"].setdefault("merge_all_sources", True)
    data["settings"].setdefault("merged_filename", "daily-news-{date}.md")
    data["settings"].setdefault("daily_title", "Daily RSS Digest - {date}")
    data["settings"].setdefault("write_individual_feeds", False)
    data["settings"].setdefault("summary_max_sentences", 6)
    data["settings"].setdefault("summary_max_words", 300)
    data["settings"].setdefault("embeddings", True)
    # Allow feeds to be fetched with a configurable User-Agent (helps bypass simple bot blocks)
    data["settings"].setdefault("user_agent", DEFAULT_USER_AGENT)
    return data


def backpopulate_daily(
    config: dict[str, Any],
    output_dir: Path,
    max_items: int | None,
    max_sentences: int,
    max_words: int,
) -> int:
    """Backpopulate one merged daily markdown file per publish date.

    Returns the number of daily files written.
    """
    with tempfile.TemporaryDirectory(prefix="memory-whole-backpopulate-") as tmp_dir:
        staging = sqlite3.connect(str(Path(tmp_dir) / "entries.sqlite3"))
        try:
            staging.execute("PRAGMA journal_mode=OFF")
            staging.execute("PRAGMA synchronous=OFF")
            staging.execute("""CREATE TABLE entries (
                       seq       INTEGER PRIMARY KEY AUTOINCREMENT,
                       day       TEXT NOT NULL,
                       published TEXT NOT NULL,
                       payload   TEXT NOT NULL
                   )""")

            for feed_cfg in config["feeds"]:
                name = str(feed_cfg.get("name", "Unnamed Feed"))
                url = str(feed_cfg.get("url", "")).strip()
                if not url:
                    continue

                # Use configured User-Agent to improve chance of successful fetch
                ua = config.get("settings", {}).get("user_agent")
                if ua:
                    parsed = feedparser.parse(url, request_headers={"User-Agent": ua})
                else:
                    parsed = feedparser.parse(url)
                item = None
                for item in parsed.entries[:max_items]:
                    if not is_safe_http_url(item.get("link")):
                        continue
                    dt_item = item_datetime(item)
                    if dt_item is None:
                        continue
                    dt_utc = dt_item.astimezone(dt.timezone.utc)
                    day = dt_utc.strftime("%Y-%m-%d")
                    compact = _compact_markdown_entry(
                        item, name, max_sentences, max_words
                    )
                    staging.execute(
                        """INSERT INTO entries (day, published, payload)
                           VALUES (?, ?, ?)""",
                        (day, dt_utc.isoformat(), json.dumps(compact)),
                    )
                # Drop the parsed archive before fetching the next feed so two
                # large feed payloads are not retained in memory at once.
                parsed = None
                item = None

            staging.commit()
            days = [
                row[0]
                for row in staging.execute(
                    "SELECT day FROM entries GROUP BY day ORDER BY MIN(seq)"
                )
            ]
            for day in days:
                items = [
                    json.loads(row[0])
                    for row in staging.execute(
                        """SELECT payload FROM entries
                           WHERE day = ?
                           ORDER BY published DESC, seq ASC""",
                        (day,),
                    )
                ]
                title = str(
                    config.get("settings", {}).get(
                        "daily_title", "Daily RSS Digest - {date}"
                    )
                ).format(date=day)
                content = markdown_for_feed(
                    title,
                    "multiple",
                    items,
                    max_sentences=max_sentences,
                    max_words=max_words,
                )
                filename = str(
                    config.get("settings", {}).get(
                        "merged_filename", "daily-news-{date}.md"
                    )
                ).format(date=day)
                write_markdown(output_dir / filename, content)

            return len(days)
        finally:
            staging.close()


def detect_important_clusters(
    entries: Iterable[dict[str, Any]],
    min_cluster_size: int = 2,
    use_embeddings: Any | None = None,
) -> list[dict[str, Any]]:
    """Cluster similar items across sources and produce scored story groups.

    Accepts any iterable so callers can stream large markdown archives. Each
    entry is reduced to the bounded fields clustering and scoring need while
    iterating, so full article bodies are not retained across the archive.
    Uses TF-IDF + optional SVD for dimensionality reduction and DBSCAN to
    cluster similar documents. Returned cluster dicts contain a
    representative title, score, start/end dates and member items.
    """
    meta: list[dict[str, Any]] = []
    compact_entries: list[dict[str, Any]] = []
    has_text = False

    for e in entries:
        title = first_non_empty(e.get("title", ""))
        content_value = ""
        if isinstance(e.get("content"), list) and e.get("content"):
            first_content = e["content"][0]
            if isinstance(first_content, dict):
                content_value = first_non_empty(first_content.get("value"), "")
        raw_text = first_non_empty(
            content_value, e.get("summary"), e.get("description"), ""
        )
        if title.strip() or raw_text.strip():
            has_text = True
        dt_item = item_datetime(e)
        day = dt_item.date() if dt_item else None
        feed = e.get("_feed_name") or e.get("_feed_url") or ""
        link = first_non_empty(e.get("link", ""))
        meta.append(
            {
                "date": day,
                "feed": feed,
                "link": link,
                "title": title,
            }
        )
        # Strip and bound the body now; clustering bounds the combined
        # title + body to the same character budget, so this preserves the
        # exact clustering text without keeping full summaries in memory.
        bounded_summary = strip_html(raw_text)[:MAX_CLUSTERING_TEXT_CHARS]
        compact_entries.append(
            {
                "title": title,
                "summary": bounded_summary,
                "_feed_name": feed,
                "link": link,
            }
        )

    if not meta or not has_text:
        return []
    if _tfidf_vectorizer_cls is None or _dbscan_cls is None:
        raise RuntimeError(
            "scikit-learn is required for detect-important (install scikit-learn, numpy)"
        )

    groups = _cluster_entries(
        compact_entries,
        min_cluster_size=min_cluster_size,
        use_embeddings=use_embeddings,
    )

    results: list[dict[str, Any]] = []
    for lbl, idxs in enumerate(groups):
        sources = set()
        mentions = len(idxs)
        dates = [meta[i]["date"] for i in idxs if meta[i]["date"] is not None]
        start = min(dates) if dates else None
        end = max(dates) if dates else None
        for i in idxs:
            sources.add(meta[i]["feed"])

        # Score: prioritize cross-source signals, scale with mention count,
        # and factor in temporal persistence & velocity so stories that are
        # reported across multiple days or gain mentions rapidly score higher.
        source_count = len(sources)
        persistence_days = (end - start).days + 1 if (start and end) else 1
        velocity = (
            mentions / persistence_days if persistence_days > 0 else float(mentions)
        )
        base = float(source_count) * (1.0 + math.log1p(mentions))
        persistence_factor = 1.0 + (persistence_days / 7.0)
        # Cap velocity influence to avoid noisy spikes dominating
        velocity_factor = 1.0 + min(3.0, velocity) / 3.0
        score = base * persistence_factor * velocity_factor

        # Pick a representative title (longest non-empty title)
        rep_idx = max(idxs, key=lambda i: len((meta[i].get("title") or "")))
        rep_title = meta[rep_idx].get("title") or "Multiple reports"

        items = []
        for i in idxs:
            item_date = meta[i].get("date")
            items.append(
                {
                    "title": meta[i].get("title"),
                    "link": meta[i].get("link"),
                    "feed": meta[i].get("feed"),
                    "date": item_date.isoformat() if item_date else None,
                }
            )

        results.append(
            {
                "label": lbl,
                "score": score,
                "persistence_days": (end - start).days + 1 if (start and end) else 1,
                "velocity": (
                    mentions / ((end - start).days + 1)
                    if (start and end and (end - start).days >= 0)
                    else float(mentions)
                ),
                "start": start,
                "end": end,
                "rep_title": rep_title,
                "mentions": mentions,
                "sources": list(sources),
                "items": items,
            }
        )

    results.sort(key=lambda r: r["score"], reverse=True)
    return results


def _fail(message: str) -> NoReturn:
    """Print an error message to stderr and exit non-zero."""
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(1)


def _run_story(db_path: Path, identifier: str) -> None:
    """Print a stored story and its headlines without modifying the database."""
    if not db_path.is_file():
        _fail(f"database not found: {db_path} (run the pipeline first)")

    conn = db_mod.connect_readonly(db_path)
    try:
        if identifier.isdecimal():
            story = conn.execute(
                "SELECT * FROM stories WHERE id = ?", (int(identifier),)
            ).fetchone()
        else:
            story = conn.execute(
                "SELECT * FROM stories WHERE slug = ?", (identifier,)
            ).fetchone()
        if story is None:
            _fail(f"no story found for: {identifier}")

        sources = db_mod.get_story_source_names(conn, story["id"])
        headlines = list(db_mod.iter_story_headlines(conn, story["id"]))
    finally:
        conn.close()

    print(f"Title: {story['representative_title']}")
    print(f"Slug: {story['slug']}")
    print(f"ID: {story['id']}")
    print(f"Status: {story['status']}")
    print(f"First seen: {story['first_seen']}")
    print(f"Last seen: {story['last_seen']}")
    print(f"Peak date: {story['peak_date'] or '—'}")
    print(f"Peak source count: {story['peak_source_count']}")
    print(f"Importance score: {float(story['importance_score']):.2f}")
    print(f"Source count: {len(sources)}")
    print(f"Sources: {', '.join(sources) if sources else '(none)'}")
    print("\nHeadlines:")
    for headline in headlines:
        published = headline["published_at"] or headline["first_seen"]
        day = str(published)[:10]
        line = f"{day}  {headline['source']}  {headline['title']}"
        if is_safe_http_url(headline["url"]):
            line += f"  {headline['url']}"
        print(line)


def _run_search(db_path: Path, query: str, limit: int) -> None:
    """Print stories and headlines matching *query* from the stored database.

    Read-only: the database file must already exist and is never created,
    migrated, or modified by this lookup.
    """
    if not db_path.is_file():
        _fail(f"database not found: {db_path} (run the pipeline first)")

    conn = db_mod.connect_readonly(db_path)
    try:
        stories = db_mod.search_stories(conn, query, limit)
        headlines = db_mod.search_headlines(conn, query, limit)
    finally:
        conn.close()

    if not stories and not headlines:
        print(f"No matches for: {query}")
        return

    if stories:
        print("\nStories:")
        for s in stories:
            print(
                f"  [{s['status'].upper():6s}] {s['representative_title']}  "
                f"({s['source_count']} sources, {s['first_seen']} .. "
                f"{s['last_seen']}, {s['slug']})"
            )
    if headlines:
        print("\nHeadlines:")
        for h in headlines:
            print(f"  {h['day']}  {h['source']}  {h['title']}")


def main() -> None:  # pylint: disable=too-many-locals
    """Entry point: parse args, load config, run pipeline."""
    args = parse_args()
    conn: sqlite3.Connection | None = None
    try:
        config_path = Path(args.config)
        config = load_config(config_path)

        settings = config["settings"]
        output_dir = Path(args.output_dir or settings["output_dir"])
        db_path = output_dir / "memory_whole.db"

        # --story: read-only lookup in stored data; never fetches or writes
        if getattr(args, "story", None) is not None:
            _run_story(db_path, str(args.story))
            return

        # --search: read-only lookup in stored data; never fetches or writes
        if getattr(args, "search", None) is not None:
            _run_search(db_path, str(args.search), int(getattr(args, "limit", 20)))
            return

        output_dir.mkdir(parents=True, exist_ok=True)
        raw_max_items = (
            args.max_items
            if args.max_items is not None
            else settings.get("max_items_per_feed")
        )
        max_items = None
        if raw_max_items is not None:
            max_items = int(raw_max_items)
            if max_items <= 0:
                max_items = None

        # --export-csv: read-only export of all stories (no fetch, no DB writes)
        if args.export_csv is not None:
            export_path = (
                Path(args.export_csv) if args.export_csv else output_dir / "stories.csv"
            )
            _export_stories_csv(db_path, export_path)
            return

        # --export-json: read-only export of all stories (no fetch, no DB writes)
        if getattr(args, "export_json", None) is not None:
            export_path = (
                Path(args.export_json)
                if args.export_json
                else output_dir / "stories.json"
            )
            _export_stories_json(db_path, export_path)
            return

        # ------------------------------------------------------------------
        # Legacy code paths (backward compat)
        # ------------------------------------------------------------------
        if getattr(args, "backpopulate", False):
            summary_max_sentences = (
                args.summary_sentences
                if getattr(args, "summary_sentences", None) is not None
                else int(settings.get("summary_max_sentences", 6))
            )
            summary_max_words = (
                args.summary_words
                if getattr(args, "summary_words", None) is not None
                else int(settings.get("summary_max_words", 300))
            )
            count = backpopulate_daily(
                config,
                output_dir,
                max_items,
                summary_max_sentences,
                summary_max_words,
            )
            print(f"Backpopulated {count} daily file(s) in {output_dir.resolve()}")
            return

        if getattr(args, "detect_important", False) and getattr(
            args, "from_markdown", False
        ):
            # Legacy calendar generation from markdown — run old path
            _legacy_detect_from_markdown(settings, output_dir, args)
            return

        # ------------------------------------------------------------------
        # New pipeline
        # ------------------------------------------------------------------
        conn = db_mod.connect(db_path)
        db_mod.init_db(conn)

        # --import-markdown: load existing .md digests into the database
        if getattr(args, "import_markdown", False):
            today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
            imported = 0
            skipped_legacy = 0
            skipped_invalid_links = 0
            for e in iter_entries_from_markdown(output_dir):
                link = first_non_empty(e.get("link"), "")
                if not is_safe_http_url(link):
                    skipped_invalid_links += 1
                    continue
                title = first_non_empty(e.get("title"), "Untitled")
                source = first_non_empty(e.get("_feed_name"), "Unknown")
                if source.startswith(db_mod.ARTIFACT_SOURCE_PREFIX):
                    # Legacy merged digests wrote the digest title as every
                    # item's source, so the real outlet cannot be recovered.
                    # Report and skip these instead of importing "Unknown".
                    skipped_legacy += 1
                    continue
                pub_dt = item_datetime(e)
                published_at = pub_dt.strftime("%Y-%m-%d") if pub_dt else None
                first_seen = published_at or today
                summary = first_non_empty(e.get("summary"), "")
                db_mod.upsert_headline(
                    conn,
                    url=link,
                    title=title,
                    source=source,
                    published_at=published_at,
                    first_seen=first_seen,
                    last_seen=first_seen,
                    summary=summary,
                )
                imported += 1
            conn.commit()
            print(f"Imported {imported} headlines from markdown into {db_path}")
            if skipped_legacy:
                print(
                    f"Skipped {skipped_legacy} legacy markdown entries with digest "
                    "pseudo-sources (real outlet unavailable)"
                )
            if skipped_invalid_links:
                print(
                    f"Skipped {skipped_invalid_links} markdown entries "
                    "with invalid links"
                )
            # Track after import — use wide window to capture all historical data
            story_events = tracker.track_stories(
                conn, cluster_days=365, use_embeddings=settings.get("embeddings")
            )
            if story_events:
                print(f"  {len(story_events)} story merge/split event(s) detected")
            # Backfill snapshots from historical headline dates (not just today)
            snap_count = db_mod.backfill_daily_snapshots(conn)
            print(f"  Backfilled {snap_count} daily snapshot rows")
            dashboard.generate(conn, output_dir, config=config)
            print(f"Dashboard written to: {output_dir / 'index.html'}")
            return

        # --repair-sources: recover legacy attribution from Markdown digests
        if getattr(args, "repair_sources", False):
            import repair

            report = repair.repair_legacy_sources(
                conn,
                output_dir,
                dry_run=getattr(args, "dry_run", False),
            )
            print(repair.format_report(report))
            return

        # --status: print summary
        if getattr(args, "status", False):
            total_h = db_mod.headline_count(conn)
            total_s = db_mod.story_count(conn)
            top = db_mod.get_top_stories(conn, limit=10)
            disappeared = db_mod.get_disappeared_stories(conn)
            print(f"Headlines: {total_h}  Stories: {total_s}")
            if top:
                print("\nTop stories:")
                for s in top:
                    print(
                        f"  [{s['status'].upper():6s}] {s['representative_title'][:60]}  "
                        f"({s['source_count']} sources, score {s['importance_score']:.1f})"
                    )
            if disappeared:
                print("\nDisappeared:")
                for s in disappeared:
                    print(
                        f"  [GONE]   {s['representative_title'][:60]}  "
                        f"(peak {s['peak_source_count']} sources, last {s['last_seen']})"
                    )
            return

        # --dashboard-only: regenerate without fetching
        if getattr(args, "dashboard_only", False):
            dashboard.generate(conn, output_dir, config=config)
            print(f"Dashboard written to: {output_dir / 'index.html'}")
            return

        # Default: fetch → track → dashboard → alerts → digest
        feed_health: list[fetcher.FeedHealth] = []
        if not getattr(args, "fetch_only", False):
            # Validate feeds before fetching
            validation = fetcher.validate_feeds(config)
            errors = [v for v in validation if not v.ok]
            warnings = [v for v in validation if v.warnings]
            if errors:
                print(f"Feed validation: {len(errors)} error(s)")
                for v in errors:
                    for err in v.errors:
                        print(f"  ERROR  {v.name}: {err}")
            if warnings:
                for v in warnings:
                    for w in v.warnings:
                        print(f"  WARN   {v.name}: {w}")
            if errors:
                details = "; ".join(
                    f"{v.name}: {err}" for v in errors for err in v.errors
                )
                _fail(
                    f"feed validation failed with {len(errors)} error(s) "
                    f"({details}); aborting"
                )

            first_run = db_mod.headline_count(conn) == 0
            print("Fetching feeds...")
            count, feed_health = fetcher.fetch_all_feeds(
                conn, config, max_items=max_items
            )
            print(f"  {count} headlines processed")

            # Report feed health
            failed = [fh for fh in feed_health if not fh.ok]
            if failed:
                print(f"  {len(failed)}/{len(feed_health)} feeds failed:")
                for fh in failed:
                    print(f"    ✗ {fh.name}: {fh.error}")
            staled = [(fh.name, fh.stale_items) for fh in feed_health if fh.stale_items]
            if staled:
                total_stale = sum(n for _, n in staled)
                print(f"  {total_stale} stale item(s) quarantined:")
                for feed_name, n in staled:
                    print(
                        f"    ⊘ {feed_name}: {n} item(s) older than max_item_age_days"
                    )

            if first_run:
                print("First run detected — backpopulating historical data...")
                bp_count = backpopulate_daily(
                    config,
                    output_dir,
                    max_items,
                    int(settings.get("summary_max_sentences", 6)),
                    int(settings.get("summary_max_words", 300)),
                )
                print(f"  Backpopulated {bp_count} daily file(s)")

        if not getattr(args, "fetch_only", False):
            print("Tracking stories...")
            story_events = tracker.track_stories(
                conn, use_embeddings=settings.get("embeddings")
            )
            print(f"  {db_mod.story_count(conn)} stories in database")
            if story_events:
                print(f"  {len(story_events)} story merge/split event(s):")
                for ev in story_events:
                    if ev.event_type == "merge":
                        print(
                            f'    ⊕ Merged {len(ev.absorbed_ids)} stories into "{ev.survivor_title[:50]}"'
                        )
                    else:
                        print(f'    ⊖ Split from "{ev.survivor_title[:50]}"')

            print("Generating dashboard...")
            dashboard.generate(conn, output_dir, config=config, feed_health=feed_health)
            print(f"Dashboard written to: {output_dir / 'index.html'}")

            # Write JSON export alongside dashboard
            _write_json_export(conn, output_dir)

            # Disappearance alerts
            alert_count = alerts.run_alerts(conn, config)
            if alert_count:
                print(f"  {alert_count} disappearance alert(s) sent")

            # Daily digest
            if digest.run_digest(conn, config, output_dir=str(output_dir)):
                print("  Digest generated")
        else:
            print("Fetch complete (--fetch-only, skipping tracking/dashboard)")
    except yaml.YAMLError as exc:
        _fail(f"Invalid YAML configuration: {exc}")
    except sqlite3.Error as exc:
        _fail(f"SQLite error: {exc}")
    except OSError as exc:
        _fail(f"OS error: {exc}")
    except ValueError as exc:
        _fail(f"Configuration error: {exc}")
    finally:
        if conn is not None:
            conn.close()


_CSV_EXPORT_COLUMNS = [
    "id",
    "slug",
    "representative_title",
    "status",
    "first_seen",
    "last_seen",
    "peak_date",
    "peak_source_count",
    "importance_score",
    "source_count",
    "mention_count",
]


def _export_stories_csv(db_path: Path, csv_path: Path) -> int:
    """Write all stories to a CSV file for spreadsheets and external tools.

    Read-only: never fetches feeds or modifies the database. Exits with code 1
    when the database file does not exist. Returns the number of stories
    exported, ordered by importance_score descending.
    """
    if not db_path.exists():
        _fail(
            f"No database found at {db_path}; run the pipeline first "
            "(e.g. `python rss_reader.py --dashboard-only`) before --export-csv"
        )

    conn = db_mod.connect(db_path)
    try:
        stories = db_mod.get_all_stories(conn)
    finally:
        conn.close()

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=_CSV_EXPORT_COLUMNS)
        writer.writeheader()
        for story in stories:
            writer.writerow({col: story[col] for col in _CSV_EXPORT_COLUMNS})

    print(f"Exported {len(stories)} stories to {csv_path}")
    return len(stories)


def _export_stories_json(db_path: Path, json_path: Path) -> int:
    """Write all stories to a UTF-8 JSON file without modifying the database."""
    if not db_path.exists():
        _fail(
            f"No database found at {db_path}; run the pipeline first "
            "(e.g. `python rss_reader.py --dashboard-only`) before --export-json"
        )

    conn = db_mod.connect(db_path)
    try:
        stories = db_mod.get_all_stories(conn)
    finally:
        conn.close()

    json_path.parent.mkdir(parents=True, exist_ok=True)
    with json_path.open("w", encoding="utf-8") as file:
        json.dump(
            [{col: story[col] for col in _CSV_EXPORT_COLUMNS} for story in stories],
            file,
            ensure_ascii=False,
            indent=2,
        )
        file.write("\n")

    print(f"Exported {len(stories)} stories to {json_path}")
    return len(stories)


def _write_json_export(
    conn: Any, output_dir: Path, config: dict[str, Any] | None = None
) -> None:
    """Write JSON files for external consumption (API-like export)."""
    del config  # compatibility arg retained for legacy callers/tests
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    top = db_mod.get_top_stories(conn, limit=50)
    disappeared = db_mod.get_disappeared_stories(conn)

    stories_out = []
    for s in top:
        sources = db_mod.get_story_source_names(conn, s["id"])
        stories_out.append(
            {
                "id": s["id"],
                "title": s["representative_title"],
                "status": s["status"],
                "importance_score": round(float(s["importance_score"]), 2),
                "source_count": s["source_count"],
                "mention_count": s["mention_count"],
                "peak_source_count": s["peak_source_count"],
                "first_seen": s["first_seen"],
                "last_seen": s["last_seen"],
                "sources": sources,
            }
        )

    disappeared_out = []
    for s in disappeared:
        disappeared_out.append(
            {
                "id": s["id"],
                "title": s["representative_title"],
                "peak_source_count": s["peak_source_count"],
                "first_seen": s["first_seen"],
                "last_seen": s["last_seen"],
            }
        )

    export = {
        "generated_at": today,
        "headline_count": db_mod.headline_count(conn),
        "story_count": db_mod.story_count(conn),
        "top_stories": stories_out,
        "disappeared_stories": disappeared_out,
    }

    (output_dir / "api.json").write_text(
        json.dumps(export, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def _legacy_detect_from_markdown(
    settings: dict[str, Any],
    output_dir: Path,
    args: argparse.Namespace,
) -> None:
    """Legacy code path: --detect-important --from-markdown."""
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    daily_title_template = str(settings.get("daily_title", "Daily RSS Digest - {date}"))
    daily_title = daily_title_template.format(date=today)

    detection_entries = iter_entries_from_markdown(output_dir)
    clusters = detect_important_clusters(
        detection_entries, use_embeddings=settings.get("embeddings")
    )
    if getattr(args, "show_only_multi", False):
        clusters = [c for c in clusters if len(c.get("sources", [])) > 1]

    cal_out_dir = output_dir
    write_calendar_html(clusters, cal_out_dir, title=daily_title)
    write_multi_source_md(clusters, cal_out_dir)
    write_review_ui(clusters, cal_out_dir)
    print(f"Calendar written to: {cal_out_dir / 'calendar.html'}")
    print(f"Markdown files generated in: {output_dir.resolve()}")


if __name__ == "__main__":
    main()
