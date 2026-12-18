import io
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import db
import rss_reader
from repair import (
    format_report,
    is_unattributed_source,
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


def _write_digest(path: Path, entries: list[tuple[str, str, str]]) -> None:
    lines = ["# Per-feed digest", "", "Source: multiple", ""]
    for title, source, link in entries:
        lines.extend(
            [
                f"## {title}",
                "",
                "- Published: 2026-05-29 12:00:00 UTC",
                f"- Source: {source}",
                f"- Link: {link}",
                "",
                "Summary.",
                "",
            ]
        )
    path.write_text("\n".join(lines), encoding="utf-8")


def test_is_unattributed_source_matches_placeholder_sources() -> None:
    assert is_unattributed_source("Unknown")
    assert is_unattributed_source("Unknown ")
    assert is_unattributed_source("")
    assert is_unattributed_source(None)
    assert is_unattributed_source("Daily RSS Digest - 2026-05-29")
    assert not is_unattributed_source("Real Outlet")


def test_dry_run_reports_matches_without_mutating(conn, tmp_path) -> None:
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _seed_headline(conn, "https://example.com/digest", "Daily RSS Digest - 2026-05-29")
    _seed_headline(conn, "https://example.com/real", "Real Outlet")
    _seed_headline(conn, "https://example.com/unmatched", "Unknown")
    _write_digest(
        tmp_path / "daily-news-2026-05-29.md",
        [
            ("Unknown Story", "Outlet A", "https://example.com/unknown"),
            ("Digest Story", "Outlet B", "https://example.com/digest"),
            ("Real Story", "Markdown Outlet", "https://example.com/real"),
            ("Unused Story", "Outlet C", "https://example.com/not-in-db"),
        ],
    )

    report = repair_legacy_sources(conn, tmp_path, dry_run=True)

    assert report.dry_run is True
    assert report.markdown_files_scanned == 1
    assert report.markdown_entries_scanned == 4
    assert report.rows_inspected == 4
    assert report.legacy_rows == 3
    assert report.rows_matched == 2
    assert report.rows_updated == 0
    assert report.rows_skipped == 2
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {
        "https://example.com/unknown": "Unknown",
        "https://example.com/digest": "Daily RSS Digest - 2026-05-29",
        "https://example.com/real": "Real Outlet",
        "https://example.com/unmatched": "Unknown",
    }
    output = format_report(report)
    assert "dry run" in output
    assert "inspected 4" in output
    assert "matched 2" in output
    assert "updated 0" in output


def test_repairs_unknown_and_digest_title_sources(conn, tmp_path) -> None:
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _seed_headline(conn, "https://example.com/digest", "Daily RSS Digest - 2026-05-29")
    _seed_headline(conn, "https://example.com/real", "Real Outlet")
    _seed_headline(conn, "https://example.com/unmatched", "Unknown")
    _write_digest(
        tmp_path / "daily-news-2026-05-29.md",
        [
            ("Unknown Story", "Outlet A", "https://example.com/unknown"),
            ("Digest Story", "Outlet B", "https://example.com/digest"),
            ("Real Story", "Markdown Outlet", "https://example.com/real"),
        ],
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.dry_run is False
    assert report.rows_inspected == 4
    assert report.legacy_rows == 3
    assert report.rows_matched == 2
    assert report.rows_updated == 2
    assert report.rows_skipped == 2
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {
        "https://example.com/unknown": "Outlet A",
        "https://example.com/digest": "Outlet B",
        "https://example.com/real": "Real Outlet",
        "https://example.com/unmatched": "Unknown",
    }


def test_rerun_is_idempotent(conn, tmp_path) -> None:
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _write_digest(
        tmp_path / "daily-news-2026-05-29.md",
        [("Unknown Story", "Outlet A", "https://example.com/unknown")],
    )

    first = repair_legacy_sources(conn, tmp_path)
    second = repair_legacy_sources(conn, tmp_path)

    assert first.rows_updated == 1
    assert second.rows_inspected == 1
    assert second.legacy_rows == 0
    assert second.rows_matched == 0
    assert second.rows_updated == 0
    assert second.unmatched_legacy_rows == 0
    assert _sources(conn) == {"https://example.com/unknown": "Outlet A"}


def test_missing_markdown_directory_is_a_safe_noop(conn, tmp_path) -> None:
    _seed_headline(conn, "https://example.com/unknown", "Unknown")

    report = repair_legacy_sources(conn, tmp_path / "missing")

    assert report.markdown_files_scanned == 0
    assert report.markdown_entries_scanned == 0
    assert report.rows_inspected == 1
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.rows_skipped == 1
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"https://example.com/unknown": "Unknown"}


def test_ignores_legacy_sources_in_markdown_files(conn, tmp_path) -> None:
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    _seed_headline(conn, "https://example.com/digest", "Unknown")
    _seed_headline(conn, "https://example.com/fixed", "Unknown")
    _write_digest(
        tmp_path / "daily-news-2026-05-29.md",
        [
            (
                "Still Legacy",
                "Daily RSS Digest - 2026-05-29",
                "https://example.com/unknown",
            ),
            ("Still Unknown", "Unknown", "https://example.com/digest"),
            ("Recovered", "Outlet C", "https://example.com/fixed"),
        ],
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.rows_matched == 1
    assert report.rows_updated == 1
    assert report.unmatched_legacy_rows == 2
    assert _sources(conn) == {
        "https://example.com/unknown": "Unknown",
        "https://example.com/digest": "Unknown",
        "https://example.com/fixed": "Outlet C",
    }


def test_conflicting_markdown_sources_are_skipped_as_ambiguous(conn, tmp_path) -> None:
    _seed_headline(conn, "https://example.com/conflict", "Unknown")
    _write_digest(
        tmp_path / "feed-a.md",
        [("Conflict Story", "Outlet A", "https://example.com/conflict")],
    )
    _write_digest(
        tmp_path / "feed-b.md",
        [("Conflict Story", "Outlet B", "https://example.com/conflict")],
    )

    report = repair_legacy_sources(conn, tmp_path)

    assert report.ambiguous_markdown_links == 1
    assert report.rows_matched == 0
    assert report.rows_updated == 0
    assert report.unmatched_legacy_rows == 1
    assert _sources(conn) == {"https://example.com/conflict": "Unknown"}


def test_cli_repair_sources_dry_run_then_apply(tmp_path) -> None:
    root = tmp_path
    output_dir = root / "output"
    output_dir.mkdir()
    config_path = root / "feeds.yaml"
    config_path.write_text(
        "feeds:\n  - name: Example\n    url: https://example.com/rss\n",
        encoding="utf-8",
    )
    conn = db.connect(output_dir / "memory_whole.db")
    db.init_db(conn)
    _seed_headline(conn, "https://example.com/unknown", "Unknown")
    conn.commit()
    conn.close()
    _write_digest(
        output_dir / "daily-news-2026-05-29.md",
        [("Unknown Story", "Outlet A", "https://example.com/unknown")],
    )

    base_argv = [
        "rss_reader.py",
        "--config",
        str(config_path),
        "--output-dir",
        str(output_dir),
        "--repair-sources",
    ]
    dry_stdout = io.StringIO()
    with (
        patch.object(sys, "argv", base_argv + ["--dry-run"]),
        redirect_stdout(dry_stdout),
    ):
        rss_reader.main()
    assert "dry run, no changes written" in dry_stdout.getvalue()
    assert "matched 1 legacy row(s)" in dry_stdout.getvalue()

    conn = db.connect(output_dir / "memory_whole.db")
    assert _sources(conn) == {"https://example.com/unknown": "Unknown"}
    conn.close()

    apply_stdout = io.StringIO()
    with (
        patch.object(sys, "argv", base_argv),
        redirect_stdout(apply_stdout),
    ):
        rss_reader.main()
    assert "Source repair (applied)" in apply_stdout.getvalue()
    assert "updated 1" in apply_stdout.getvalue()

    conn = db.connect(output_dir / "memory_whole.db")
    assert _sources(conn) == {"https://example.com/unknown": "Outlet A"}
    conn.close()
