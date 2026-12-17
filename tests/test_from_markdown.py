import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rss_reader import (
    TfidfVectorizer,
    detect_important_clusters,
    iter_entries_from_markdown,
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


class TestMarkdownStreaming(unittest.TestCase):
    """Tests for lazily streaming markdown digest entries."""

    def test_iter_entries_yields_one_file_at_a_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            out = Path(tmp_dir)
            for day, title, source in (
                ("2026-02-18", "First Story", "Outlet A"),
                ("2026-02-19", "Second Story", "Outlet B"),
            ):
                (out / f"daily-news-{day}.md").write_text(
                    f"""# Daily RSS Digest - {day}

## {title}

- Published: {day} 12:00:00 UTC
- Source: {source}
- Link: https://example.com/{day}

Summary for {title}.
""",
                    encoding="utf-8",
                )

            opened: list[str] = []
            real_open = Path.open

            def tracking_open(path_self: Path, *args, **kwargs):
                opened.append(path_self.name)
                return real_open(path_self, *args, **kwargs)

            with patch.object(Path, "open", tracking_open):
                entries = iter_entries_from_markdown(out)
                first = next(entries)
                # Only the first file should have been read at this point.
                self.assertEqual(opened, ["daily-news-2026-02-18.md"])
                remaining = list(entries)

            self.assertEqual(first["title"], "First Story")
            self.assertEqual(first["_feed_name"], "Outlet A")
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["title"], "Second Story")
            self.assertEqual(remaining[0]["_feed_name"], "Outlet B")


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

    def test_detect_consumes_iterable_and_bounds_retained_summaries(self) -> None:
        entries = (
            {
                "title": f"Story {i} about downtown fire",
                "summary": " ".join(f"detail{j}" for j in range(1000)),
                "link": f"https://example.com/{i}",
                "_feed_name": f"Feed {i}",
                "published_parsed": (2026, 2, 18, 12, 0, 0, 0, 0, 0),
            }
            for i in range(2)
        )
        captured: list[dict] = []

        def fake_cluster(items, **kwargs):
            captured.extend(items)
            return [[0, 1]]

        with (
            patch.dict(os.environ, {"MW_USE_EMBEDDINGS": "0"}),
            patch("rss_reader._cluster_entries", side_effect=fake_cluster),
        ):
            clusters = detect_important_clusters(entries, min_cluster_size=2)

        self.assertEqual(len(captured), 2)
        self.assertTrue(all(len(item["summary"]) <= 600 for item in captured))
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]["mentions"], 2)

    def test_legacy_detect_from_markdown_streams_archive(self) -> None:
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            out = Path(tmp_dir)
            for day in ("18", "19"):
                (out / f"daily-news-2026-02-{day}.md").write_text(
                    f"""# Daily RSS Digest - 2026-02-{day}

## Big Fire in Downtown {day}

- Published: 2026-02-{day} 12:00:00 UTC
- Source: Feed A
- Link: https://example.com/{day}

A large fire broke out in downtown area.
""",
                    encoding="utf-8",
                )

            with (
                patch.dict(os.environ, {"MW_USE_EMBEDDINGS": "0"}),
                patch(
                    "rss_reader.load_entries_from_markdown",
                    side_effect=AssertionError(
                        "legacy detect should stream markdown entries"
                    ),
                ),
            ):
                rss_reader._legacy_detect_from_markdown(
                    {"daily_title": "Daily RSS Digest - {date}", "embeddings": False},
                    out,
                    SimpleNamespace(show_only_multi=False),
                )

            self.assertTrue((out / "calendar.html").exists())
            self.assertTrue((out / "multi_source_stories.md").exists())
            self.assertTrue((out / "review.json").exists())


if __name__ == "__main__":
    unittest.main()
