"""Additional offline coverage for repair.py edge paths.

Complements ``tests/test_repair.py`` and ``tests/test_repair_121816.py`` with
cases for NULL/padded rows, duplicate markdown entries, non-markdown files,
the guarded-UPDATE race path, report rendering, and error propagation.
"""

import io
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

import db
import rss_reader
from repair import (
    collect_markdown_sources,
    format_report,
    repair_legacy_sources,
)


def _seed_headline(conn, url: str, source: str) -> None:
    db.upsert_headline(
        conn,
        url=url,
        title=f"Headline for {url}",
        source=source,
        published_at="2026-05-29",
        first_seen="2026-05-29",
        last_seen="2026-05-29",
    )


def _sources(conn) -> dict[str, str]:
    return {
        row["url"]: row["source"]
        for row in conn.execute("SELECT url, source FROM headlines ORDER BY url")
    }


def _write_markdown(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")


def test_null_url_legacy_row_is_unmatched_without_crashing(tmp_path) -> None:
    """A legacy row with a NULL url is counted but never matched."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE headlines (id INTEGER PRIMARY KEY, url TEXT, source TEXT)"
    )
    conn.execute("INSERT INTO headlines (url, source) VALUES (NULL, ?)", ("Unknown",))
    conn.commit()
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Story

- Source: Outlet A
- Link: https://example.com/real
""",
    )

    try:
        report = repair_legacy_sources(conn, tmp_path)

        assert report.rows_inspected == 1
        assert report.legacy_rows == 1
        assert report.rows_matched == 0
        assert report.rows_updated == 0
        assert report.unmatched_legacy_rows == 1
        rows = conn.execute("SELECT url, source FROM headlines").fetchall()
        assert [(row["url"], row["source"]) for row in rows] == [(None, "Unknown")]
    finally:
        conn.close()


def test_whitespace_padded_url_is_stripped_for_matching(conn, tmp_path) -> None:
    """A stored url with surrounding whitespace still matches the markdown."""
    padded = "  https://example.com/padded  "
    _seed_headline(conn, padded, "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Padded Story

- Source: Outlet A
- Link: https://example.com/padded
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.rows_matched == 1
    assert report.rows_updated == 1
    # Only the source column changes; the stored url is left untouched.
    assert _sources(conn) == {padded: "Outlet A"}


def test_whitespace_padded_legacy_source_is_repaired(conn, tmp_path) -> None:
    """A padded ``"  Unknown  "`` source is detected and replaced via the guard."""
    _seed_headline(conn, "https://example.com/padded-source", "  Unknown  ")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Padded Source Story

- Source: Outlet A
- Link: https://example.com/padded-source
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.legacy_rows == 1
    assert report.rows_matched == 1
    assert report.rows_updated == 1
    assert _sources(conn) == {"https://example.com/padded-source": "Outlet A"}


def test_duplicate_entries_with_same_source_are_not_ambiguous(conn, tmp_path) -> None:
    """Repeating the same link with the same outlet is not treated as a conflict."""
    _seed_headline(conn, "https://example.com/twice", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Story One

- Source: Outlet A
- Link: https://example.com/twice

## Story Two

- Source: Outlet A
- Link: https://example.com/twice
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 2
    assert report.ambiguous_markdown_links == 0
    assert report.rows_matched == 1
    assert report.rows_updated == 1
    assert _sources(conn) == {"https://example.com/twice": "Outlet A"}


def test_entry_after_conflict_does_not_rescue_ambiguous_link(conn, tmp_path) -> None:
    """Once a link is ambiguous, later agreeing entries do not un-ambiguate it."""
    _seed_headline(conn, "https://example.com/thrice", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## First Take

- Source: Outlet A
- Link: https://example.com/thrice

## Second Take

- Source: Outlet B
- Link: https://example.com/thrice

## Third Take

- Source: Outlet A
- Link: https://example.com/thrice
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 3
    assert report.ambiguous_markdown_links == 1
    assert report.rows_matched == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"https://example.com/thrice": "Unknown"}


def test_collect_markdown_sources_returns_map_counts_and_ambiguity(tmp_path) -> None:
    """Direct call returns the URL map, ambiguous set, and scan counts."""
    _write_markdown(
        tmp_path / "feed-a.md",
        """# Digest

## Usable

- Source: Outlet A
- Link: https://example.com/usable

## Placeholder

- Source: Daily RSS Digest - 2026-05-29
- Link: https://example.com/placeholder
""",
    )
    _write_markdown(
        tmp_path / "feed-b.md",
        """# Digest

## Conflict One

- Source: Outlet B
- Link: https://example.com/conflict

## Conflict Two

- Source: Outlet C
- Link: https://example.com/conflict
""",
    )

    sources, ambiguous, files_scanned, entries_scanned = collect_markdown_sources(
        tmp_path
    )

    assert sources == {"https://example.com/usable": "Outlet A"}
    assert ambiguous == {"https://example.com/conflict"}
    assert files_scanned == 2
    assert entries_scanned == 4


def test_non_markdown_files_are_ignored(conn, tmp_path) -> None:
    """Files that are not ``*.md`` are neither scanned nor counted."""
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    (tmp_path / "notes.txt").write_text(
        "## Text Story\n\n- Source: Outlet A\n- Link: https://example.com/unknown\n",
        encoding="utf-8",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_files_scanned == 0
    assert report.markdown_entries_scanned == 0
    assert report.rows_inspected == 1
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"https://example.com/unknown": "Unknown"}


class _ConcurrentEditConnection:
    """Connection wrapper that rewrites one row before repair's first UPDATE.

    Simulates another writer fixing the row between the SELECT scan and the
    guarded UPDATE so the ``source IS ?`` guard is exercised.
    """

    def __init__(self, conn: sqlite3.Connection, url: str) -> None:
        self._conn = conn
        self._url = url
        self._raced = False

    def execute(self, sql: str, params: tuple = ()):
        if sql.lstrip().upper().startswith("UPDATE") and not self._raced:
            self._raced = True
            self._conn.execute(
                "UPDATE headlines SET source = ? WHERE url = ?",
                ("Concurrent Fix", self._url),
            )
            self._conn.commit()
        return self._conn.execute(sql, params)

    def commit(self) -> None:
        self._conn.commit()


def test_guarded_update_leaves_concurrent_edit_intact(conn, tmp_path) -> None:
    """The ``source IS ?`` guard blocks a stale update when the row changed."""
    url = "https://example.com/unknown"
    _seed_headline(conn, url, "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Story

- Source: Outlet A
- Link: https://example.com/unknown
""",
    )

    report = repair_legacy_sources(_ConcurrentEditConnection(conn, url), tmp_path)

    assert report.rows_matched == 1
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 0
    assert _sources(conn) == {url: "Concurrent Fix"}


def test_format_report_applied_mode_renders_full_counts(conn, tmp_path) -> None:
    """Applied-mode output renders every count line with non-zero values."""
    _seed_headline(conn, "https://example.com/ok", "Unknown")
    _seed_headline(conn, "https://example.com/conflict", "Unknown")
    _write_markdown(
        tmp_path / "feed-a.md",
        """# Digest

## Ok Story

- Source: Outlet A
- Link: https://example.com/ok
""",
    )
    _write_markdown(
        tmp_path / "feed-b.md",
        """# Digest

## Conflict One

- Source: Outlet B
- Link: https://example.com/conflict

## Conflict Two

- Source: Outlet C
- Link: https://example.com/conflict
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    output = format_report(report)
    assert (
        "Source repair (applied): inspected 2 headline row(s), "
        "matched 1 legacy row(s), updated 1, skipped 1" in output
    )
    assert (
        "  Legacy rows found: 2; unmatched legacy rows: 1; "
        "ambiguous markdown links: 1" in output
    )
    assert "  Markdown entries scanned: 3 across 2 file(s)" in output


def test_repair_without_headlines_table_raises_operational_error(tmp_path) -> None:
    """A database without the headlines schema raises instead of failing silently."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        with pytest.raises(sqlite3.OperationalError):
            repair_legacy_sources(conn, tmp_path)
    finally:
        conn.close()


def test_cli_repair_sources_on_empty_database_reports_zero(tmp_path) -> None:
    """``--repair-sources`` on a fresh database creates the DB and reports zeroes."""
    root = tmp_path
    output_dir = root / "output"
    output_dir.mkdir()
    config_path = root / "feeds.yaml"
    config_path.write_text(
        "feeds:\n  - name: Example\n    url: https://example.com/rss\n",
        encoding="utf-8",
    )

    stdout = io.StringIO()
    with (
        patch.object(
            sys,
            "argv",
            [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
                "--repair-sources",
            ],
        ),
        redirect_stdout(stdout),
    ):
        rss_reader.main()

    output = stdout.getvalue()
    assert "Source repair (applied)" in output
    assert "inspected 0 headline row(s)" in output
    assert (output_dir / "memory_whole.db").exists()
