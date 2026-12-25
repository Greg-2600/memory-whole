"""Characterization tests for the extracted Markdown digest helpers."""

import datetime as dt
from pathlib import Path

import pytest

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


def test_markdown_for_feed_falls_back_for_malformed_content_values() -> None:
    """Non-dict or empty content values fall back to summary/description."""
    ignored_content = markdown_io.markdown_for_feed(
        "Feed",
        "https://example.com/rss",
        [
            {
                "title": "Raw Content",
                "content": ["not-a-dict"],
                "summary": "<p>Summary wins.</p>",
            }
        ],
    )
    assert "Summary wins." in ignored_content
    assert "not-a-dict" not in ignored_content

    empty_content = markdown_io.markdown_for_feed(
        "Feed",
        "https://example.com/rss",
        [
            {
                "title": "Empty Content",
                "content": [],
                "description": "<p>Description used.</p>",
            }
        ],
    )
    assert "Description used." in empty_content


def test_markdown_for_feed_uses_updated_parsed_for_undated_entries() -> None:
    """Entries without published_parsed fall back to updated_parsed."""
    entry = {
        "title": "Updated Story",
        "link": "https://example.com/updated",
        "description": "<p>Fresh text.</p>",
        "updated_parsed": dt.datetime(2026, 3, 1, 8, 15, 0).timetuple(),
    }

    output = markdown_io.markdown_for_feed("Feed", "https://example.com/rss", [entry])

    assert "- Published: 2026-03-01 08:15:00 UTC" in output
    assert "Fresh text." in output


def test_markdown_for_feed_round_trips_unicode_titles(tmp_path: Path) -> None:
    """Emoji, CJK and accented titles survive the full write/read cycle."""
    title = "Économie 🌍 — 日本語标题 — Ünïcödé"
    entry = {
        "title": title,
        "link": "https://example.com/ünicode",
        "summary": "<p>Résumé în unicode.</p>",
        "published_parsed": dt.datetime(2026, 6, 5, 8, 30, 0).timetuple(),
        "_feed_name": "Länsi-Uusi",
    }

    content = markdown_io.markdown_for_feed(
        "Ünïcödé Feed", "https://example.com/rss", [entry]
    )
    digest = tmp_path / "daily-news-2026-06-05.md"
    markdown_io.write_markdown(digest, content)

    assert title in digest.read_text(encoding="utf-8")
    assert markdown_io.load_entries_from_markdown(tmp_path) == [
        {
            "title": title,
            "summary": "Résumé în unicode.",
            "link": "https://example.com/ünicode",
            "_feed_name": "Länsi-Uusi",
            "published_parsed": (2026, 6, 5, 8, 30, 0, 0, 0, 0),
        }
    ]


def test_markdown_for_feed_renders_unknown_for_invalid_parsed_dates() -> None:
    """Out-of-range or non-timestamp values fall back to `Unknown`."""
    out_of_range = markdown_io.markdown_for_feed(
        "Feed",
        "https://example.com/rss",
        [{"title": "Bad Date", "published_parsed": (2026, 13, 45, 99, 99, 99)}],
    )
    assert "- Published: Unknown" in out_of_range

    wrong_type = markdown_io.markdown_for_feed(
        "Feed",
        "https://example.com/rss",
        [{"title": "Wrong Type", "published_parsed": "not-a-timestamp"}],
    )
    assert "- Published: Unknown" in wrong_type


def test_round_trip_drops_unsafe_links_and_missing_metadata(tmp_path: Path) -> None:
    """Unsafe links are stripped on write and missing metadata stays absent."""
    entries = [
        {
            "title": "Unsafe &amp; Malicious",
            "link": "javascript:alert(1)",
            "summary": "Dangerous link story.",
            "published_parsed": dt.datetime(2026, 4, 1, 9, 0, 0).timetuple(),
        },
        {
            "title": "Description Only",
            "description": "<p>No date, no link.</p>",
        },
    ]

    content = markdown_io.markdown_for_feed(
        "Daily RSS Digest - 2026-04-01", "multiple", entries
    )
    digest = tmp_path / "daily-news-2026-04-01.md"
    markdown_io.write_markdown(digest, content)

    assert "javascript:" not in digest.read_text(encoding="utf-8")
    assert markdown_io.load_entries_from_markdown(tmp_path) == [
        {
            "title": "Unsafe & Malicious",
            "summary": "Dangerous link story.",
            "_feed_name": "Daily RSS Digest - 2026-04-01",
            "published_parsed": (2026, 4, 1, 9, 0, 0, 0, 0, 0),
        },
        {
            "title": "Description Only",
            "summary": "No date, no link.",
            "_feed_name": "Daily RSS Digest - 2026-04-01",
        },
    ]


def test_empty_digest_round_trip_yields_no_entries(tmp_path: Path) -> None:
    """A digest without items round-trips into zero entries."""
    content = markdown_io.markdown_for_feed("Empty Feed", "https://example.com/rss", [])
    markdown_io.write_markdown(tmp_path / "daily-news-2026-04-02.md", content)

    assert markdown_io.load_entries_from_markdown(tmp_path) == []


def test_iter_entries_handles_empty_and_whitespace_only_files(tmp_path: Path) -> None:
    """Zero-byte and whitespace-only digests parse into no entries."""
    (tmp_path / "daily-news-2026-06-01.md").write_text("", encoding="utf-8")
    (tmp_path / "daily-news-2026-06-02.md").write_text(
        "\n\n   \n\t\n", encoding="utf-8"
    )

    assert markdown_io.load_entries_from_markdown(tmp_path) == []


def test_write_markdown_with_blank_content_writes_parsable_file(tmp_path: Path) -> None:
    """Blank content still round-trips to a file that yields no entries."""
    target = tmp_path / "daily-news-2026-06-03.md"

    markdown_io.write_markdown(target, "   \n  ")

    assert target.read_text(encoding="utf-8") == "\n"
    assert markdown_io.load_entries_from_markdown(tmp_path) == []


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


def test_parse_markdown_section_ignores_empty_metadata_and_bad_dates() -> None:
    """Empty metadata values and impossible calendar dates are dropped."""
    entry = markdown_io._parse_markdown_section(
        [
            "Title",
            "- Published: 2026-02-30 12:00:00 UTC",
            "- Source: ",
            "- Link:   ",
            "",
            "Body.",
        ]
    )

    assert entry == {"title": "Title", "summary": "Body."}


@pytest.mark.parametrize(
    "published_value",
    [
        "",  # Empty value after the label.
        "2026-02-18T12:00:00Z",  # ISO 8601 without spaces or UTC suffix.
        "2026-02-18 12:00:00",  # Missing UTC suffix.
        "2026-02-18 12:00:00 UTC extra",  # Trailing junk after the suffix.
        "18/02/2026",  # Day-first numeric format.
        "Feb 18 2026",  # Month-name format.
        "2026-13-45 99:99:99 UTC",  # Out-of-range components.
    ],
)
def test_parse_markdown_section_drops_malformed_published_values(
    published_value: str,
) -> None:
    """Only exact `YYYY-MM-DD HH:MM:SS UTC` values produce a parsed date."""
    entry = markdown_io._parse_markdown_section(
        [
            "Title",
            f"- Published: {published_value}",
            "",
            "Body.",
        ]
    )

    assert entry == {"title": "Title", "summary": "Body."}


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


def test_iter_entries_treats_file_path_as_missing(tmp_path: Path) -> None:
    """Passing a file instead of a directory is handled like a missing dir."""
    digest = tmp_path / "daily-news-2026-05-03.md"
    digest.write_text("## Real Story\n\nFound.\n", encoding="utf-8")

    assert list(markdown_io.iter_entries_from_markdown(digest)) == []
    assert markdown_io.load_entries_from_markdown(digest) == []


def test_iter_entries_reads_markdown_files_in_sorted_order(tmp_path: Path) -> None:
    for day, title in (("2026-02-19", "Second"), ("2026-02-18", "First")):
        (tmp_path / f"daily-news-{day}.md").write_text(
            f"# Digest\n\n## {title}\n\nSummary.\n", encoding="utf-8"
        )

    titles = [
        entry["title"] for entry in markdown_io.iter_entries_from_markdown(tmp_path)
    ]

    assert titles == ["First", "Second"]


def test_iter_entries_keeps_triple_hash_lines_in_body(tmp_path: Path) -> None:
    """Only `## ` headings split sections; `###` stays part of the summary."""
    (tmp_path / "digest.md").write_text(
        "## Story\n\n### Sub heading\n\nBody.\n", encoding="utf-8"
    )

    assert markdown_io.load_entries_from_markdown(tmp_path) == [
        {"title": "Story", "summary": "### Sub heading\n\nBody."}
    ]


def test_iter_entries_handles_missing_header_and_empty_titles(
    tmp_path: Path,
) -> None:
    """Files may start directly with a section; blank headings keep empty titles."""
    (tmp_path / "no-header.md").write_text(
        "## Direct Story\n\nBody.\n", encoding="utf-8"
    )
    (tmp_path / "empty-heading.md").write_text(
        "## \n\nOrphan body.\n", encoding="utf-8"
    )

    entries = markdown_io.load_entries_from_markdown(tmp_path)

    assert entries == [
        {"title": "", "summary": "Orphan body."},
        {"title": "Direct Story", "summary": "Body."},
    ]


def test_iter_entries_ignores_yaml_frontmatter_and_spaceless_headings(
    tmp_path: Path,
) -> None:
    """`---` delimiters and `##` without a space are not section markers."""
    (tmp_path / "yaml-frontmatter.md").write_text(
        "---\ntitle: Ignored\nsource: Example\n---\n\nJust prose.\n",
        encoding="utf-8",
    )
    (tmp_path / "spaceless-heading.md").write_text(
        "##NoSpace\n\nBody.\n", encoding="utf-8"
    )

    assert markdown_io.load_entries_from_markdown(tmp_path) == []


def test_iter_entries_parses_unicode_titles_and_sources(tmp_path: Path) -> None:
    """Non-ASCII titles and source names survive parsing untouched."""
    (tmp_path / "daily-news-2026-06-04.md").write_text(
        "## Économie 🌍 — 日本語标题\n\n"
        "- Published: 2026-06-04 08:30:00 UTC\n"
        "- Source: Länsi-Uusi\n"
        "- Link: https://example.com/ünicode\n\n"
        "Résumé în unicode.\n",
        encoding="utf-8",
    )

    entries = markdown_io.load_entries_from_markdown(tmp_path)

    assert entries == [
        {
            "title": "Économie 🌍 — 日本語标题",
            "summary": "Résumé în unicode.",
            "link": "https://example.com/ünicode",
            "_feed_name": "Länsi-Uusi",
            "published_parsed": (2026, 6, 4, 8, 30, 0, 0, 0, 0),
        }
    ]


def test_iter_entries_keeps_only_valid_dates_among_malformed(tmp_path: Path) -> None:
    """Sections with unparseable dates simply omit `published_parsed`."""
    (tmp_path / "daily-news-2026-06-06.md").write_text(
        "## Valid Date\n\n"
        "- Published: 2026-06-06 10:00:00 UTC\n\n"
        "Body.\n\n"
        "## ISO Date\n\n"
        "- Published: 2026-06-06T10:00:00Z\n\n"
        "Body.\n\n"
        "## Missing Zone\n\n"
        "- Published: 2026-06-06 10:00:00\n\n"
        "Body.\n\n"
        "## No Date\n\n"
        "Body.\n",
        encoding="utf-8",
    )

    entries = markdown_io.load_entries_from_markdown(tmp_path)

    assert entries == [
        {
            "title": "Valid Date",
            "summary": "Body.",
            "published_parsed": (2026, 6, 6, 10, 0, 0, 0, 0, 0),
        },
        {"title": "ISO Date", "summary": "Body."},
        {"title": "Missing Zone", "summary": "Body."},
        {"title": "No Date", "summary": "Body."},
    ]


def test_iter_entries_skips_sectionless_files_and_subdirectories(
    tmp_path: Path,
) -> None:
    """Front matter alone yields nothing and nested directories are not scanned."""
    (tmp_path / "front-matter-only.md").write_text(
        """# Daily RSS Digest - 2026-05-01

Source: https://example.com/rss

Generated: 2026-05-01 00:00:00 UTC
""",
        encoding="utf-8",
    )
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "daily-news-2026-04-30.md").write_text(
        "## Nested Story\n\nShould not be scanned.\n", encoding="utf-8"
    )
    (tmp_path / "daily-news-2026-05-02.md").write_text(
        "## Real Story\n\nFound.\n", encoding="utf-8"
    )

    assert markdown_io.load_entries_from_markdown(tmp_path) == [
        {"title": "Real Story", "summary": "Found."}
    ]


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


def test_compact_markdown_entry_falls_back_for_malformed_content() -> None:
    """Non-dict content, unsafe links and missing dates degrade gracefully."""
    compact = markdown_io._compact_markdown_entry(
        {
            "title": "Story",
            "link": "javascript:alert(1)",
            "content": ["not-a-dict"],
            "description": "<p>Description text.</p>",
        },
        "Outlet",
        max_sentences=2,
        max_words=80,
    )

    assert compact == {
        "title": "Story",
        "link": "",
        "summary": "Description text.",
        "_feed_name": "Outlet",
    }


def test_compact_markdown_entry_prefers_published_over_updated() -> None:
    """published_parsed wins over updated_parsed; empty content falls back."""
    published = dt.datetime(2026, 2, 20, 1, 2, 3).timetuple()
    compact = markdown_io._compact_markdown_entry(
        {
            "title": "Story",
            "link": "https://example.com/1",
            "content": [],
            "summary": "<p>Summary text.</p>",
            "published_parsed": published,
            "updated_parsed": dt.datetime(2026, 2, 21, 10, 0, 0).timetuple(),
        },
        "Outlet",
        max_sentences=2,
        max_words=80,
    )

    assert compact == {
        "title": "Story",
        "link": "https://example.com/1",
        "summary": "Summary text.",
        "_feed_name": "Outlet",
        "published_parsed": published,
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


def test_write_multi_source_md_defaults_sorting_and_link_only_items(
    tmp_path: Path,
) -> None:
    """Clusters sort by score and missing metrics fall back to defaults."""
    markdown_io.write_multi_source_md(
        [
            {"rep_title": "Low", "score": 0.5, "items": []},
            {
                "rep_title": "High",
                "score": 1.5,
                "items": [
                    {
                        "link": "https://example.com/x",
                        "feed": "Outlet A",
                        "date": "2026-02-18",
                    }
                ],
            },
            {},
        ],
        tmp_path,
    )

    rendered = (tmp_path / "multi_source_stories.md").read_text(encoding="utf-8")

    assert rendered.index("## High") < rendered.index("## Low")
    assert rendered.index("## Low") < rendered.index("## Story")
    assert "- Score: 1.500" in rendered
    assert "- Score: 0.500" in rendered
    assert "- Score: 0.000" in rendered
    assert "- Mentions: 0" in rendered
    assert "- Sources: \n" in rendered
    assert "- Persistence_days: 1" in rendered
    assert "- Velocity: 0.000" in rendered
    # Items without a title fall back to the link text.
    assert (
        "- [https://example.com/x](https://example.com/x) — Outlet A — 2026-02-18"
        in rendered
    )


def test_write_multi_source_md_preserves_unicode_titles(tmp_path: Path) -> None:
    """Unicode cluster and item titles are written as-is, escapes included."""
    markdown_io.write_multi_source_md(
        [
            {
                "rep_title": "Économie 🌍 — 日本語标题",
                "score": 1.0,
                "items": [
                    {
                        "title": "Ünïcödé [bracket] \\ item",
                        "link": "https://example.com/ünicode",
                        "feed": "Länsi-Uusi",
                        "date": "2026-06-07",
                    }
                ],
            }
        ],
        tmp_path,
    )

    rendered = (tmp_path / "multi_source_stories.md").read_text(encoding="utf-8")

    assert "## Économie 🌍 — 日本語标题" in rendered
    assert (
        "- [Ünïcödé \\[bracket\\] \\\\ item](https://example.com/ünicode) "
        "— Länsi-Uusi — 2026-06-07"
    ) in rendered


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
