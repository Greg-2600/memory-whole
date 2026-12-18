"""Characterization tests for the extracted Markdown digest helpers."""

import datetime as dt
from pathlib import Path

import markdown_io
import rss_reader


def test_markdown_for_feed_round_trips_through_digest_files(tmp_path: Path) -> None:
    entry = {
        "title": "Markets &amp; Trade",
        "link": "https://example.com/story",
        "content": [{"value": "<p>Story summary.</p>"}],
        "published_parsed": dt.datetime(2026, 2, 18, 12, 30, 0).timetuple(),
        "_feed_name": "Real Outlet",
    }

    content = markdown_io.markdown_for_feed(
        "Daily RSS Digest - 2026-02-18", "multiple", [entry]
    )
    digest = tmp_path / "daily-news-2026-02-18.md"
    markdown_io.write_markdown(digest, content)

    entries = markdown_io.load_entries_from_markdown(tmp_path)

    assert content.startswith("# Daily RSS Digest - 2026-02-18\n")
    assert "Generated: " in content
    assert entries == [
        {
            "title": "Markets & Trade",
            "summary": "Story summary.",
            "link": "https://example.com/story",
            "_feed_name": "Real Outlet",
            "published_parsed": (2026, 2, 18, 12, 30, 0, 0, 0, 0),
        }
    ]


def test_markdown_for_feed_handles_empty_entries_and_metadata_fallbacks() -> None:
    empty = markdown_io.markdown_for_feed("Empty Feed", "https://example.com/rss", [])
    assert "# Empty Feed" in empty
    assert "No items found." in empty

    minimal = markdown_io.markdown_for_feed(
        "Fallback Feed",
        "https://example.com/rss",
        [{"summary": "<p>Only a summary.</p>"}],
    )
    assert "## Untitled" in minimal
    assert "- Published: Unknown" in minimal
    assert "- Source: Fallback Feed" in minimal
    assert "- Link:" not in minimal


def test_parse_markdown_section_ignores_malformed_and_missing_metadata() -> None:
    entry = markdown_io._parse_markdown_section(
        [
            "  Padded Title  ",
            "",
            "- Published: not-a-date",
            "- Source: Example Outlet",
            "- Link: https://example.com/a",
            "",
            "Line one.",
            "Line two.",
        ]
    )

    assert entry == {
        "title": "Padded Title",
        "summary": "Line one.\nLine two.",
        "link": "https://example.com/a",
        "_feed_name": "Example Outlet",
    }


def test_parse_markdown_section_defaults_empty_section_title() -> None:
    assert markdown_io._parse_markdown_section([]) == {
        "title": "Untitled",
        "summary": "",
    }


def test_write_markdown_creates_parents_and_normalizes_trailing_newline(
    tmp_path: Path,
) -> None:
    target = tmp_path / "nested" / "digest.md"

    markdown_io.write_markdown(target, "  # Digest\n\nBody  \n\n")

    assert target.read_text(encoding="utf-8") == "# Digest\n\nBody\n"


def test_iter_entries_handles_legacy_digest_title_and_multiple_sections(
    tmp_path: Path,
) -> None:
    (tmp_path / "daily-news-2026-05-29.md").write_text(
        """# Daily RSS Digest - 2026-05-29

## Legacy Story

- Published: 2026-05-29 12:00:00 UTC
- Source: Daily RSS Digest - 2026-05-29
- Link: https://legacy.example/1

Legacy summary.

## Second Story

- Source: Real Outlet
- Link: https://real.example/1

Second summary.
""",
        encoding="utf-8",
    )

    entries = markdown_io.load_entries_from_markdown(tmp_path)

    assert len(entries) == 2
    assert entries[0]["title"] == "Legacy Story"
    assert entries[0]["_feed_name"] == "Daily RSS Digest - 2026-05-29"
    assert entries[0]["published_parsed"] == (2026, 5, 29, 12, 0, 0, 0, 0, 0)
    assert entries[1] == {
        "title": "Second Story",
        "summary": "Second summary.",
        "link": "https://real.example/1",
        "_feed_name": "Real Outlet",
    }


def test_markdown_for_feed_legacy_digest_title_falls_back_to_source_title() -> None:
    digest_title = "Daily RSS Digest - 2026-05-29"
    entry = {
        "title": "Legacy Story",
        "link": "https://legacy.example/1",
        "summary": "Legacy summary.",
        "published_parsed": dt.datetime(2026, 5, 29, 12, 0, 0).timetuple(),
    }

    content = markdown_io.markdown_for_feed(digest_title, "multiple", [entry])

    assert f"- Source: {digest_title}" in content


def test_iter_entries_from_missing_and_empty_directories(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "notes.txt").write_text("# ignored", encoding="utf-8")

    assert list(markdown_io.iter_entries_from_markdown(missing)) == []
    assert markdown_io.load_entries_from_markdown(missing) == []
    assert list(markdown_io.iter_entries_from_markdown(empty)) == []
    assert markdown_io.load_entries_from_markdown(empty) == []


def test_iter_entries_reads_markdown_files_in_sorted_order(tmp_path: Path) -> None:
    for day, title in (("2026-02-19", "Second"), ("2026-02-18", "First")):
        (tmp_path / f"daily-news-{day}.md").write_text(
            f"# Digest\n\n## {title}\n\nSummary.\n", encoding="utf-8"
        )

    titles = [
        entry["title"] for entry in markdown_io.iter_entries_from_markdown(tmp_path)
    ]

    assert titles == ["First", "Second"]


def test_compact_markdown_entry_uses_content_and_updated_date() -> None:
    compact = markdown_io._compact_markdown_entry(
        {
            "title": "Story",
            "link": "https://example.com/1",
            "content": [{"value": "<p>Content text.</p>"}],
            "summary": "Summary fallback.",
            "updated_parsed": dt.datetime(2026, 2, 21, 10, 0, 0).timetuple(),
        },
        "Outlet",
        max_sentences=2,
        max_words=80,
    )

    assert compact == {
        "title": "Story",
        "link": "https://example.com/1",
        "summary": "Content text.",
        "_feed_name": "Outlet",
        "published_parsed": dt.datetime(2026, 2, 21, 10, 0, 0).timetuple(),
    }


def test_write_multi_source_md_renders_clusters_and_empty_state(tmp_path: Path) -> None:
    markdown_io.write_multi_source_md([], tmp_path)
    assert (tmp_path / "multi_source_stories.md").read_text(encoding="utf-8") == (
        "# Multi-source stories\n\nNo clusters found.\n"
    )

    markdown_io.write_multi_source_md(
        [
            {
                "rep_title": "Story A",
                "score": 2.5,
                "mentions": 3,
                "sources": ["Outlet A", "Outlet B"],
                "start": "2026-02-18",
                "end": "2026-02-19",
                "persistence_days": 2,
                "velocity": 1.5,
                "items": [
                    {
                        "title": "Item A",
                        "link": "https://example.com/a",
                        "feed": "Outlet A",
                        "date": "2026-02-18",
                    }
                ],
            }
        ],
        tmp_path / "out",
    )
    rendered = (tmp_path / "out" / "multi_source_stories.md").read_text(
        encoding="utf-8"
    )
    assert "## Story A" in rendered
    assert "- Score: 2.500" in rendered
    assert "- Sources: Outlet A, Outlet B" in rendered
    assert "- [Item A](https://example.com/a) — Outlet A — 2026-02-18" in rendered


def test_write_multi_source_md_sanitizes_unsafe_links_and_escapes_labels(
    tmp_path: Path,
) -> None:
    markdown_io.write_multi_source_md(
        [
            {
                "rep_title": "Crafted Story",
                "score": 1.0,
                "mentions": 4,
                "sources": ["Outlet A"],
                "start": "2026-02-18",
                "end": "2026-02-18",
                "items": [
                    {
                        "title": "Safe [label] \\ story",
                        "link": "  https://example.com/safe(1)  ",
                        "feed": "Outlet A",
                        "date": "2026-02-18",
                    },
                    {
                        "title": "Click [here]",
                        "link": "javascript:alert(1)",
                        "feed": "Outlet B",
                        "date": "2026-02-18",
                    },
                    {
                        "title": "Data payload",
                        "link": "data:text/html,<script>alert(1)</script>",
                        "feed": "Outlet C",
                        "date": "2026-02-18",
                    },
                    {
                        "title": "",
                        "link": "JaVaScRiPt:alert(2)",
                        "feed": "Outlet D",
                        "date": "2026-02-18",
                    },
                ],
            }
        ],
        tmp_path,
    )

    rendered = (tmp_path / "multi_source_stories.md").read_text(encoding="utf-8")

    assert (
        "- [Safe \\[label\\] \\\\ story](https://example.com/safe(1)) "
        "— Outlet A — 2026-02-18"
    ) in rendered
    assert "- Click \\[here\\] — Outlet B — 2026-02-18" in rendered
    assert "- Data payload — Outlet C — 2026-02-18" in rendered
    assert "- Untitled — Outlet D — 2026-02-18" in rendered
    assert "javascript:" not in rendered.lower()
    assert "data:" not in rendered.lower()


def test_rss_reader_reexports_moved_markdown_symbols() -> None:
    for name in (
        "markdown_for_feed",
        "write_markdown",
        "write_multi_source_md",
        "iter_entries_from_markdown",
        "load_entries_from_markdown",
        "_compact_markdown_entry",
        "_parse_markdown_section",
        "_iter_markdown_file_entries",
    ):
        assert getattr(rss_reader, name) is getattr(markdown_io, name)
