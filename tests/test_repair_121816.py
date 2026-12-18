"""Edge-case regression tests for legacy source repair."""

import sqlite3
from pathlib import Path

import db
from repair import format_report, repair_legacy_sources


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


def test_empty_database_and_empty_markdown_are_safe_noops(conn, tmp_path) -> None:
    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_files_scanned == 0
    assert report.markdown_entries_scanned == 0
    assert report.rows_inspected == 0
    assert report.legacy_rows == 0
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.rows_skipped == 0
    assert report.unmatched_legacy_rows == 0
    assert report.ambiguous_markdown_links == 0
    output = format_report(report)
    assert "inspected 0 headline row(s)" in output
    assert "matched 0 legacy row(s)" in output
    assert "Markdown entries scanned: 0 across 0 file(s)" in output

    (tmp_path / "empty.md").write_text("", encoding="utf-8")
    report = repair_legacy_sources(conn, tmp_path)
    assert report.markdown_files_scanned == 1
    assert report.markdown_entries_scanned == 0
    assert report.rows_inspected == 0


def test_empty_database_still_scans_markdown_entries(conn, tmp_path) -> None:
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Unused Story

- Source: Outlet A
- Link: https://example.com/unused
""",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_files_scanned == 1
    assert report.markdown_entries_scanned == 1
    assert report.rows_inspected == 0
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.rows_skipped == 0


def test_malformed_markdown_records_are_ignored_without_crashing(
    conn, tmp_path
) -> None:
    urls = [
        "https://example.com/missing-source",
        "https://example.com/missing-link",
        "https://example.com/blank-fields",
        "https://example.com/bad-date",
        "https://example.com/valid",
    ]
    for url in urls:
        _seed_headline(conn, url, "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        "# Malformed digest\n\n"
        "## Missing source\n"
        "- Published: 2026-05-29 12:00:00 UTC\n"
        "- Link: https://example.com/missing-source\n\n"
        "## Missing link\n"
        "- Source: Outlet B\n\n"
        "## Blank fields\n"
        "- Published:\n"
        "- Source:   \n"
        "- Link:   \n\n"
        "## Bad date but usable metadata\n"
        "- Published: not-a-date\n"
        "- Source: Outlet C\n"
        "- Link: https://example.com/bad-date\n\n"
        "## Valid\n"
        "- Published: 2026-05-29 12:00:00 UTC\n"
        "- Source: Outlet D\n"
        "- Link: https://example.com/valid\n",
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 5
    assert report.rows_inspected == 5
    assert report.legacy_rows == 5
    assert report.rows_matched == 2
    assert report.rows_updated == 2
    assert report.unmatched_legacy_rows == 3
    assert report.ambiguous_markdown_links == 0
    assert _sources(conn) == {
        "https://example.com/bad-date": "Outlet C",
        "https://example.com/blank-fields": "Unknown",
        "https://example.com/missing-link": "Unknown",
        "https://example.com/missing-source": "Unknown",
        "https://example.com/valid": "Outlet D",
    }


def test_invalid_markdown_links_are_ignored(conn, tmp_path) -> None:
    invalid_links = [
        "javascript:alert(1)",
        "/relative/path",
        "https://example.com/has space",
    ]
    for link in invalid_links:
        _seed_headline(conn, link, "Unknown")
    sections = ["# Digest", ""]
    for index, link in enumerate(invalid_links):
        sections.extend(
            [
                f"## Invalid {index}",
                "",
                f"- Source: Outlet {index}",
                f"- Link: {link}",
                "",
            ]
        )
    _write_markdown(tmp_path / "daily-news-2026-05-29.md", "\n".join(sections))

    report = repair_legacy_sources(conn, tmp_path)

    assert report.markdown_entries_scanned == 3
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 3
    assert report.ambiguous_markdown_links == 0
    assert _sources(conn) == {link: "Unknown" for link in invalid_links}


def test_apply_is_idempotent_and_preserves_later_source_changes(conn, tmp_path) -> None:
    url = "https://example.com/unknown"
    _seed_headline(conn, url, "Unknown")
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Unknown Story

- Source: Outlet A
- Link: https://example.com/unknown
""",
    )

    first = repair_legacy_sources(conn, tmp_path)
    assert first.rows_matched == 1
    assert first.rows_updated == 1

    second = repair_legacy_sources(conn, tmp_path)
    assert second.rows_inspected == 1
    assert second.legacy_rows == 0
    assert second.rows_matched == 0
    assert second.rows_updated == 0
    assert second.unmatched_legacy_rows == 0
    assert _sources(conn) == {url: "Outlet A"}

    conn.execute("UPDATE headlines SET source = ? WHERE url = ?", ("Editor Fix", url))
    conn.commit()
    third = repair_legacy_sources(conn, tmp_path)
    assert third.rows_updated == 0
    assert _sources(conn) == {url: "Editor Fix"}


def test_malformed_null_source_row_is_repaired_and_idempotent(tmp_path) -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE headlines (id INTEGER PRIMARY KEY, url TEXT, source TEXT)"
    )
    conn.execute(
        "INSERT INTO headlines (url, source) VALUES (?, ?)",
        ("https://example.com/null-source", None),
    )
    conn.commit()
    _write_markdown(
        tmp_path / "daily-news-2026-05-29.md",
        """# Digest

## Null Source Story

- Source: Outlet A
- Link: https://example.com/null-source
""",
    )

    try:
        first = repair_legacy_sources(conn, tmp_path)
        assert first.legacy_rows == 1
        assert first.rows_matched == 1
        assert first.rows_updated == 1
        assert first.rows_skipped == 0
        assert _sources(conn) == {"https://example.com/null-source": "Outlet A"}

        second = repair_legacy_sources(conn, tmp_path)
        assert second.legacy_rows == 0
        assert second.rows_matched == 0
        assert second.rows_updated == 0
        assert _sources(conn) == {"https://example.com/null-source": "Outlet A"}
    finally:
        conn.close()
