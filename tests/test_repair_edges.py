"""Deterministic offline edge-case tests for repair.py.

Complements ``tests/test_repair.py``, ``tests/test_repair_121816.py``, and
``tests/test_repair_122017.py`` with cases for empty and partial records,
duplicate rows and links, malformed markdown sections, and dry-run/apply/rerun
idempotency sequences. All tests use ``tmp_path`` and in-memory SQLite only;
no network access is required.
"""

from pathlib import Path

import db
from repair import repair_legacy_sources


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


# ---------------------------------------------------------------------------
# Empty records
# ---------------------------------------------------------------------------


def test_header_only_markdown_counts_file_but_yields_no_entries(conn, tmp_path) -> None:
    """A file with a digest header but no ``##`` sections scans as zero entries."""
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _write_markdown(tmp_path / "daily-news-2026-05-29.md", "# Digest\n")

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_files_scanned == 1
    assert report.markdown_entries_scanned == 0
    assert report.rows_inspected == 1
    assert report.legacy_rows == 1
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"https://example.com/unknown": "Unknown"}


def test_title_only_markdown_entry_is_scanned_but_ignored(conn, tmp_path) -> None:
    """A section with just a heading and no metadata is counted but unusable."""
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Story With No Metadata
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_files_scanned == 1
    assert report.markdown_entries_scanned == 1
    assert report.rows_inspected == 1
    assert report.legacy_rows == 1
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"https://example.com/unknown": "Unknown"}


# ---------------------------------------------------------------------------
# Partial records
# ---------------------------------------------------------------------------


def test_empty_string_url_legacy_row_is_unmatched(conn, tmp_path) -> None:
    """A row stored with an empty-string url is legacy but can never match."""
    _seed_headline(conn, "", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Real Story

- Source: Outlet A
- Link: https://example.com/real
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 1
    assert report.rows_inspected == 1
    assert report.legacy_rows == 1
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"": "Unknown"}


def test_empty_string_source_row_is_legacy_and_gets_repaired(conn, tmp_path) -> None:
    """A row stored with an empty-string source counts as legacy and is fixed."""
    _seed_headline(conn, "https://example.com/empty-source", "")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Empty Source Story

- Source: Outlet A
- Link: https://example.com/empty-source
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.legacy_rows == 1
    assert report.rows_matched == 1
    assert report.rows_updated == 1
    assert report.unmatched_legacy_rows == 0
    assert _sources(conn) == {"https://example.com/empty-source": "Outlet A"}


def test_non_http_markdown_link_is_ignored(conn, tmp_path) -> None:
    """An ftp link is not a safe http(s) URL, so the entry is skipped."""
    _seed_headline(conn, "ftp://example.com/file", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Ftp Story

- Source: Outlet A
- Link: ftp://example.com/file
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 1
    assert report.ambiguous_markdown_links == 0
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"ftp://example.com/file": "Unknown"}


# ---------------------------------------------------------------------------
# Duplicate records
# ---------------------------------------------------------------------------


def test_duplicate_link_across_files_with_same_source_is_not_ambiguous(
    conn, tmp_path
) -> None:
    """The same link in two files with the same outlet still matches once."""
    _seed_headline(conn, "https://example.com/shared", "Unknown")
    entry = """## Shared Story

- Source: Outlet A
- Link: https://example.com/shared
"""
    _write_markdown(tmp_path / "feed-a.md", f"# Digest\n\n{entry}")
    _write_markdown(tmp_path / "feed-b.md", f"# Digest\n\n{entry}")

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_files_scanned == 2
    assert report.markdown_entries_scanned == 2
    assert report.ambiguous_markdown_links == 0
    assert report.rows_matched == 1
    assert report.rows_updated == 1
    assert _sources(conn) == {"https://example.com/shared": "Outlet A"}


def test_whitespace_duplicate_rows_both_repair_from_one_markdown_entry(
    conn, tmp_path
) -> None:
    """Two rows whose urls differ only by padding both match the same link."""
    bare = "https://example.com/dup"
    padded = f"  {bare}  "
    _seed_headline(conn, bare, "Unknown")
    _seed_headline(conn, padded, "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Dup Story

- Source: Outlet A
- Link: https://example.com/dup
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 1
    assert report.ambiguous_markdown_links == 0
    assert report.rows_inspected == 2
    assert report.legacy_rows == 2
    assert report.rows_matched == 2
    assert report.rows_updated == 2
    assert _sources(conn) == {bare: "Outlet A", padded: "Outlet A"}


# ---------------------------------------------------------------------------
# Malformed records
# ---------------------------------------------------------------------------


def test_metadata_before_first_heading_is_discarded(conn, tmp_path) -> None:
    """Preamble metadata lines are not part of any entry and never scanned."""
    _seed_headline(conn, "https://example.com/orphan", "Unknown")
    _seed_headline(conn, "https://example.com/real", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

- Source: Outlet A
- Link: https://example.com/orphan

## Real Story

- Source: Outlet B
- Link: https://example.com/real
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 1
    assert report.rows_matched == 1
    assert report.rows_updated == 1
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {
        "https://example.com/orphan": "Unknown",
        "https://example.com/real": "Outlet B",
    }


def test_subheading_and_unspaced_heading_lines_are_not_entries(conn, tmp_path) -> None:
    """Only lines starting with ``## `` open a section; lookalikes are skipped."""
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

### Sub Story

- Source: Outlet A
- Link: https://example.com/sub

##NoSpace Story

- Source: Outlet B
- Link: https://example.com/nospace
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_files_scanned == 1
    assert report.markdown_entries_scanned == 0
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"https://example.com/unknown": "Unknown"}


def test_whitespace_only_url_row_is_unmatched(conn, tmp_path) -> None:
    """A legacy row whose url is only whitespace strips to empty and stays."""
    _seed_headline(conn, "   ", "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Real Story

- Source: Outlet A
- Link: https://example.com/real
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.rows_inspected == 1
    assert report.legacy_rows == 1
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"   ": "Unknown"}


# ---------------------------------------------------------------------------
# Idempotent reruns
# ---------------------------------------------------------------------------


def test_mixed_batch_reruns_are_idempotent(conn, tmp_path) -> None:
    """Rerunning never rewrites repaired rows or disturbs unmatched ones."""
    _seed_headline(conn, "https://example.com/repairable", "Unknown")
    _seed_headline(conn, "https://example.com/orphan", "Unknown")
    _seed_headline(conn, "https://example.com/already-real", "Real Outlet")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Repairable Story

- Source: Outlet A
- Link: https://example.com/repairable

## Orphan Story

- Source: Outlet B
- Link: https://example.com/not-in-db
""",
    )

    first = repair_legacy_sources(conn, tmp_path)
    assert first.rows_inspected == 3
    assert first.legacy_rows == 2
    assert first.rows_matched == 1
    assert first.rows_updated == 1
    assert first.unmatched_legacy_rows == 1

    expected = {
        "https://example.com/already-real": "Real Outlet",
        "https://example.com/orphan": "Unknown",
        "https://example.com/repairable": "Outlet A",
    }
    assert _sources(conn) == expected

    second = repair_legacy_sources(conn, tmp_path)
    assert second.rows_inspected == 3
    assert second.legacy_rows == 1
    assert second.rows_matched == 0
    assert second.rows_updated == 0
    assert second.unmatched_legacy_rows == 1
    assert _sources(conn) == expected

    third = repair_legacy_sources(conn, tmp_path, dry_run=True)
    assert third.rows_inspected == 3
    assert third.legacy_rows == 1
    assert third.rows_updated == 0
    assert _sources(conn) == expected


def test_dry_run_then_apply_then_rerun_sequence_is_stable(conn, tmp_path) -> None:
    """A dry run writes nothing, the apply pass updates once, reruns are no-ops."""
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _seed_headline(conn, "https://example.com/digest", "Daily RSS Digest - 2026-05-29")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Unknown Story

- Source: Outlet A
- Link: https://example.com/unknown

## Digest Story

- Source: Outlet B
- Link: https://example.com/digest
""",
    )

    dry = repair_legacy_sources(conn, tmp_path, dry_run=True)
    assert dry.dry_run is True
    assert dry.rows_matched == 2
    assert dry.rows_updated == 0
    assert _sources(conn) == {
        "https://example.com/digest": "Daily RSS Digest - 2026-05-29",
        "https://example.com/unknown": "Unknown",
    }

    applied = repair_legacy_sources(conn, tmp_path)
    assert applied.rows_updated == 2
    repaired = {
        "https://example.com/digest": "Outlet B",
        "https://example.com/unknown": "Outlet A",
    }
    assert _sources(conn) == repaired

    for _ in range(2):
        rerun = repair_legacy_sources(conn, tmp_path)
        assert rerun.rows_inspected == 2
        assert rerun.legacy_rows == 0
        assert rerun.rows_matched == 0
        assert rerun.rows_updated == 0
        assert rerun.unmatched_legacy_rows == 0
        assert _sources(conn) == repaired
