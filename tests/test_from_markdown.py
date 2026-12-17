import datetime as dt
import tempfile
import unittest
from pathlib import Path

from rss_reader import (
    TfidfVectorizer,
    detect_important_clusters,
    load_entries_from_markdown,
    markdown_for_feed,
    write_calendar_html,
)


class TestMarkdownAttribution(unittest.TestCase):
    """Tests for loading outlet attribution from markdown digests."""

    def test_roundtrip_merged_entry_preserves_outlet(self) -> None:
        """A merged entry's configured outlet survives markdown round-trip."""
        entry = {
            "title": "Roundtrip Story",
            "link": "https://example.com/story",
            "summary": "Story summary.",
            "published_parsed": dt.datetime(2026, 2, 18, 12, 0, 0).timetuple(),
            "_feed_name": "Real Outlet",
        }
        content = markdown_for_feed(
            "Daily RSS Digest - 2026-02-18", "multiple", [entry]
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            out = Path(tmp_dir)
            (out / "daily-news-2026-02-18.md").write_text(content, encoding="utf-8")
            entries = load_entries_from_markdown(out)

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["_feed_name"], "Real Outlet")
        self.assertEqual(entries[0]["link"], "https://example.com/story")

    def test_load_entries_preserves_explicit_source(self) -> None:
        """Existing single-feed markdown sources continue to load unchanged."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            out = Path(tmp_dir)
            (out / "feed.md").write_text(
                """# Example Feed

## Existing Story

- Published: 2026-02-18 12:00:00 UTC
- Source: Example Source
- Link: https://example.com/existing

Existing summary.
""",
                encoding="utf-8",
            )
            entries = load_entries_from_markdown(out)

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["_feed_name"], "Example Source")
        self.assertEqual(entries[0]["title"], "Existing Story")


@unittest.skipIf(TfidfVectorizer is None, "scikit-learn not installed")
class TestFromMarkdown(unittest.TestCase):
    def test_aggregate_and_calendar(self, tmp_path: Path | None = None):
        if tmp_path is None:
            tmp_path = Path("./.tmp_markdown")
        out = tmp_path / "output"
        out.mkdir(parents=True, exist_ok=True)
        # create two daily markdown files with multiple stories
        d1 = out / "daily-news-2026-02-18.md"
        d1.write_text(
            """# Daily RSS Digest - 2026-02-18

## Big Fire in Downtown

- Published: 2026-02-18 12:00:00 UTC
- Source: Feed A
- Link: http://a.example/1

A large fire broke out in downtown area.

## Small Event

- Published: 2026-02-18 14:00:00 UTC
- Source: Feed D
- Link: http://d.example/4

A small event.
""",
            encoding="utf-8",
        )
        d2 = out / "daily-news-2026-02-19.md"
        d2.write_text(
            """# Daily RSS Digest - 2026-02-19

## Downtown blaze spreads

- Published: 2026-02-19 09:00:00 UTC
- Source: Feed B
- Link: http://b.example/2

Fire spreads through two blocks.

## Aftermath of downtown fire

- Published: 2026-02-19 10:00:00 UTC
- Source: Feed C
- Link: http://c.example/3

Fire contained; investigations continue.
""",
            encoding="utf-8",
        )

        entries = load_entries_from_markdown(out)
        self.assertTrue(len(entries) >= 4)

        clusters = detect_important_clusters(entries, min_cluster_size=2)
        self.assertTrue(len(clusters) >= 1)

        # write a full-range calendar into output
        write_calendar_html(clusters, out, title="Full Calendar", window_days=None)
        self.assertTrue((out / "calendar.html").exists())


if __name__ == "__main__":
    unittest.main()
