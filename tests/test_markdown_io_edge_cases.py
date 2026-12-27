"""Deterministic offline pytest tests for markdown_io.py edge cases (issue #106).

Covers:
- Empty and whitespace-only documents
- Missing or malformed front matter
- Unicode and punctuation-heavy titles
- Duplicate headings
- Round-trip stability

Mock all network, clock, and filesystem side effects (or use tmp_path). Fully offline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import markdown_io


def test_empty_and_whitespace_only_documents(tmp_path: Path) -> None:
    """Empty and whitespace-only documents yield zero entries without error."""
    empty_file = tmp_path / "empty.md"
    empty_file.write_text("", encoding="utf-8")

    whitespace_file = tmp_path / "whitespace.md"
    whitespace_file.write_text("   \n\t\n  \n", encoding="utf-8")

    mixed_file = tmp_path / "mixed.md"
    mixed_file.write_text("\n\n   \n", encoding="utf-8")

    entries = markdown_io.load_entries_from_markdown(tmp_path)
    assert entries == []

    # Also test iterator directly
    assert list(markdown_io.iter_entries_from_markdown(tmp_path)) == []


def test_missing_or_malformed_front_matter(tmp_path: Path) -> None:
    """Missing or malformed front matter metadata or headers are handled gracefully."""
    digest = tmp_path / "malformed_front.md"
    digest.write_text(
        """Some random preamble text before any heading.

- Published: not-a-date
- Source:
- Link: javascript:alert(1)

## Valid Section
- Published: 2026-06-15 12:00:00 UTC
- Source: Custom Feed
- Link: https://example.com/valid

Summary of valid section.

## Another Section
- Published: bad-date
- Source: Another Feed

Summary without valid link or date.
""",
        encoding="utf-8",
    )

    entries = markdown_io.load_entries_from_markdown(tmp_path)
    assert len(entries) == 2
    assert entries[0] == {
        "title": "Valid Section",
        "summary": "Summary of valid section.",
        "link": "https://example.com/valid",
        "_feed_name": "Custom Feed",
        "published_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
    }
    assert entries[1] == {
        "title": "Another Section",
        "summary": "Summary without valid link or date.",
        "_feed_name": "Another Feed",
    }


def test_unicode_and_punctuation_heavy_titles(tmp_path: Path) -> None:
    """Unicode, emoji, CJK, and heavy punctuation titles round-trip stably."""
    title = "🚨 Breaking: Économie 🌍 & Trade — 日本語标题 [100%] (Update)..."
    summary = "Résumé în unicode with emojis 🚀 and quotes."
    link = "https://example.com/ünicode-path?q=test#hash"
    feed_name = "Länsi-Uusi Outlet"

    entry = {
        "title": title,
        "link": link,
        "content": [{"value": f"<p>{summary}</p>"}],
        "published_parsed": (2026, 8, 20, 14, 45, 30, 0, 0, 0),
        "_feed_name": feed_name,
    }

    content = markdown_io.markdown_for_feed(
        "Unicode Feed", "https://example.com/rss", [entry]
    )
    digest = tmp_path / "unicode-digest.md"
    markdown_io.write_markdown(digest, content)

    loaded = markdown_io.load_entries_from_markdown(tmp_path)
    assert len(loaded) == 1
    assert loaded[0] == {
        "title": title,
        "summary": summary,
        "link": link,
        "_feed_name": feed_name,
        "published_parsed": (2026, 8, 20, 14, 45, 30, 0, 0, 0),
    }


def test_duplicate_headings(tmp_path: Path) -> None:
    """Duplicate heading titles within or across files are parsed correctly as distinct sections."""
    digest = tmp_path / "duplicates.md"
    digest.write_text(
        """# Daily Digest

## Breaking News
- Published: 2026-07-01 08:00:00 UTC
- Source: Feed A
- Link: https://example.com/1

First story about breaking news.

## Breaking News
- Published: 2026-07-01 09:00:00 UTC
- Source: Feed B
- Link: https://example.com/2

Second story with identical heading title.

## Untitled Section
- Published: 2026-07-01 10:00:00 UTC
- Source: Feed C

Extra section.
""",
        encoding="utf-8",
    )

    entries = markdown_io.load_entries_from_markdown(tmp_path)
    assert len(entries) == 3
    assert entries[0]["title"] == "Breaking News"
    assert entries[0]["link"] == "https://example.com/1"
    assert entries[0]["_feed_name"] == "Feed A"
    assert entries[0]["summary"] == "First story about breaking news."

    assert entries[1]["title"] == "Breaking News"
    assert entries[1]["link"] == "https://example.com/2"
    assert entries[1]["_feed_name"] == "Feed B"
    assert entries[1]["summary"] == "Second story with identical heading title."

    assert entries[2]["title"] == "Untitled Section"
    assert entries[2]["_feed_name"] == "Feed C"
    assert entries[2]["summary"] == "Extra section."


def test_round_trip_stability(tmp_path: Path) -> None:
    """Full render-write-load-render round trip preserves structural stability."""
    entry = {
        "title": "Markets Surge on Tech Earnings",
        "link": "https://example.com/markets",
        "content": [
            {
                "value": "<p>Global markets rallied strongly today on robust tech earnings. Investors cheered the results.</p>"
            }
        ],
        "published_parsed": (2026, 9, 10, 15, 30, 0, 0, 0, 0),
        "_feed_name": "Financial Times",
    }

    feed_name = "Daily RSS Digest - 2026-09-10"
    feed_url = "multiple"

    # Round 1
    content1 = markdown_io.markdown_for_feed(feed_name, feed_url, [entry])
    digest1 = tmp_path / "digest-round1.md"
    markdown_io.write_markdown(digest1, content1)

    loaded1 = markdown_io.load_entries_from_markdown(tmp_path)

    # Round 2: render again from loaded entries into a new file or directory
    tmp_path_round2 = tmp_path / "round2"
    tmp_path_round2.mkdir()
    content2 = markdown_io.markdown_for_feed(feed_name, feed_url, loaded1)
    digest2 = tmp_path_round2 / "digest-round2.md"
    markdown_io.write_markdown(digest2, content2)

    loaded2 = markdown_io.load_entries_from_markdown(tmp_path_round2)

    assert loaded1 == loaded2
    assert len(loaded2) == 1
    assert loaded2[0]["title"] == entry["title"]
    assert (
        loaded2[0]["summary"]
        == "Global markets rallied strongly today on robust tech earnings. Investors cheered the results."
    )
    assert loaded2[0]["link"] == entry["link"]
    assert loaded2[0]["_feed_name"] == entry["_feed_name"]
    assert loaded2[0]["published_parsed"] == (2026, 9, 10, 15, 30, 0, 0, 0, 0)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
