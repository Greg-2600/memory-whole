"""Repair legacy headline attribution from available Markdown digests.

Older versions of Memory Whole imported daily Markdown digests with either
``"Unknown"`` or the digest title (for example ``Daily RSS Digest - 2026-05-29``)
as every headline's source. When per-feed or corrected Markdown files are still
available, this module recovers the real outlet for those rows by matching the
headline URL (``Link:``) to a Markdown entry with a usable source.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import db
from utils import first_non_empty, is_safe_http_url

UNKNOWN_SOURCE = "Unknown"


@dataclass
class RepairReport:
    """Counts from one legacy source-repair pass."""

    dry_run: bool = False
    markdown_files_scanned: int = 0
    markdown_entries_scanned: int = 0
    rows_inspected: int = 0
    legacy_rows: int = 0
    rows_matched: int = 0
    rows_updated: int = 0
    rows_skipped: int = 0
    unmatched_legacy_rows: int = 0
    ambiguous_markdown_links: int = 0


def is_unattributed_source(source: str | None) -> bool:
    """Return True when *source* is a legacy placeholder rather than an outlet.

    Matches the same ``"Unknown"`` default and digest-title prefix filtering
    used by ``--import-markdown`` and the source-facing queries in ``db.py``.
    """
    text = (source or "").strip()
    return (
        not text or text == UNKNOWN_SOURCE or text.startswith(db.ARTIFACT_SOURCE_PREFIX)
    )


def collect_markdown_sources(
    output_dir: Path,
) -> tuple[dict[str, str], set[str], int, int]:
    """Build a URL -> source map from usable Markdown entries.

    Returns ``(sources, ambiguous_links, files_scanned, entries_scanned)``.
    Entries without a link or with a legacy/digest placeholder source are
    ignored, and links that map to conflicting real outlets are treated as
    ambiguous rather than guessed.
    """
    # Import lazily so rss_reader can call into this module without a cycle.
    from rss_reader import iter_entries_from_markdown

    files_scanned = sum(1 for _ in output_dir.glob("*.md"))
    sources: dict[str, str] = {}
    ambiguous: set[str] = set()
    entries_scanned = 0

    for entry in iter_entries_from_markdown(output_dir):
        entries_scanned += 1
        link = first_non_empty(entry.get("link"), "")
        source = first_non_empty(entry.get("_feed_name"), "")
        if not is_safe_http_url(link) or is_unattributed_source(source):
            continue
        if link in ambiguous:
            continue
        existing = sources.get(link)
        if existing is None:
            sources[link] = source
        elif existing != source:
            del sources[link]
            ambiguous.add(link)

    return sources, ambiguous, files_scanned, entries_scanned


def repair_legacy_sources(
    conn: sqlite3.Connection,
    output_dir: Path,
    *,
    dry_run: bool = False,
) -> RepairReport:
    """Repair ``Unknown``/digest-title headline sources from Markdown files.

    Only the ``source`` column of matching legacy rows is changed, and the
    update is guarded by the row's original source so reruns are idempotent.
    With ``dry_run=True`` no database writes are issued.
    """
    sources, ambiguous, files_scanned, entries_scanned = collect_markdown_sources(
        output_dir
    )
    report = RepairReport(
        dry_run=dry_run,
        markdown_files_scanned=files_scanned,
        markdown_entries_scanned=entries_scanned,
        ambiguous_markdown_links=len(ambiguous),
    )

    updates: list[tuple[str, int, str | None]] = []
    cursor = conn.execute("SELECT id, url, source FROM headlines")
    for row in cursor:
        report.rows_inspected += 1
        old_source = row["source"]
        if not is_unattributed_source(old_source):
            continue
        report.legacy_rows += 1
        url = (row["url"] or "").strip()
        if url in ambiguous:
            report.unmatched_legacy_rows += 1
            continue
        new_source = sources.get(url)
        if not new_source:
            report.unmatched_legacy_rows += 1
            continue
        report.rows_matched += 1
        updates.append((new_source, int(row["id"]), old_source))
    cursor.close()

    if not dry_run and updates:
        for new_source, headline_id, old_source in updates:
            cur = conn.execute(
                """UPDATE headlines SET source = ?
                   WHERE id = ? AND source IS ?""",
                (new_source, headline_id, old_source),
            )
            report.rows_updated += cur.rowcount
        conn.commit()

    report.rows_skipped = report.rows_inspected - report.rows_matched
    return report


def format_report(report: RepairReport) -> str:
    """Render a human-readable summary of a repair pass."""
    mode = "dry run, no changes written" if report.dry_run else "applied"
    lines = [
        f"Source repair ({mode}): inspected {report.rows_inspected} headline row(s), "
        f"matched {report.rows_matched} legacy row(s), "
        f"updated {report.rows_updated}, skipped {report.rows_skipped}"
    ]
    lines.append(
        f"  Legacy rows found: {report.legacy_rows}; "
        f"unmatched legacy rows: {report.unmatched_legacy_rows}; "
        f"ambiguous markdown links: {report.ambiguous_markdown_links}"
    )
    lines.append(
        f"  Markdown entries scanned: {report.markdown_entries_scanned} "
        f"across {report.markdown_files_scanned} file(s)"
    )
    return "\n".join(lines)
