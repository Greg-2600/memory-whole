"""Unit tests for rss_reader helpers and rendering."""

import datetime as dt
import io
import sys
import tempfile
import unittest
import weakref
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rss_reader import (
    backpopulate_daily,
    load_config,
    markdown_for_feed,
)
from utils import (
    first_non_empty,
    item_datetime,
    slugify,
    strip_html,
    summarize_text,
)


class TestHelpers(unittest.TestCase):
    """Tests for helper utilities."""

    def test_slugify_basic(self) -> None:
        """Slugify converts strings to safe slugs."""
        self.assertEqual(slugify("  Reuters World  "), "reuters-world")
        self.assertEqual(slugify("***"), "item")

    def test_first_non_empty(self) -> None:
        """first_non_empty returns the first meaningful string."""
        self.assertEqual(first_non_empty(None, "", "  hi  ", "x"), "hi")
        self.assertEqual(first_non_empty(None, 123, "   "), "")

    def test_strip_html(self) -> None:
        """strip_html removes tags and unescapes entities."""
        self.assertEqual(strip_html("<p>Hello &amp; <b>world</b></p>"), "Hello & world")

    def test_summarize_text_sentence_and_word_limits(self) -> None:
        """summarize_text picks initial sentences and respects word limit."""
        text = (
            "First sentence. Second sentence! Third sentence? "
            "Fourth sentence should not appear."
        )
        summary = summarize_text(text, max_sentences=2, max_words=50)
        self.assertEqual(summary, "First sentence. Second sentence!")

        long_text = " ".join(["word"] * 120)
        long_summary = summarize_text(long_text, max_sentences=10, max_words=10)
        self.assertTrue(long_summary.endswith("..."))
        self.assertLessEqual(len(long_summary.split()), 10)

    def test_item_datetime_with_published_parsed(self) -> None:
        """item_datetime extracts a UTC datetime from parsed timetuple."""
        entry = {"published_parsed": dt.datetime(2026, 2, 20, 12, 30, 0).timetuple()}
        parsed = item_datetime(entry)
        self.assertIsNotNone(parsed)
        self.assertEqual(
            parsed, dt.datetime(2026, 2, 20, 12, 30, 0, tzinfo=dt.timezone.utc)
        )


class TestConfig(unittest.TestCase):
    """Tests for configuration loading and defaults."""

    def test_load_config_applies_defaults(self) -> None:
        """load_config should populate missing settings with defaults."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            config_path.write_text(
                """
feeds:
  - name: Example
    url: https://example.com/rss
""".strip() + "\n",
                encoding="utf-8",
            )

            config = load_config(config_path)
            settings = config["settings"]

            self.assertEqual(settings["output_dir"], "output")
            self.assertIsNone(settings["max_items_per_feed"])
            self.assertTrue(settings["merge_all_sources"])
            self.assertEqual(settings["merged_filename"], "daily-news-{date}.md")
            self.assertEqual(settings["daily_title"], "Daily RSS Digest - {date}")
            self.assertFalse(settings["write_individual_feeds"])
            self.assertTrue(settings["embeddings"])

    def test_load_config_reads_embeddings_switch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            config_path.write_text(
                """
feeds:
  - name: Example
    url: https://example.com/rss
settings:
  embeddings: false
""".strip() + "\n",
                encoding="utf-8",
            )
            config = load_config(config_path)
            self.assertFalse(config["settings"]["embeddings"])

    def test_load_config_requires_nonempty_feeds(self) -> None:
        """load_config raises when `feeds` is missing or empty."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            config_path.write_text("settings: {}\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                load_config(config_path)


class TestMarkdown(unittest.TestCase):
    """Tests for Markdown rendering of feeds and entries."""

    def test_markdown_for_feed_with_entries(self) -> None:
        """markdown_for_feed should render entries including summary and link."""
        entry = {
            "title": "Example Title",
            "link": "https://example.com/article",
            "summary": (
                "<p>Summary sentence one. Summary sentence two. "
                "Summary sentence three.</p>"
            ),
            "published_parsed": dt.datetime(2026, 2, 20, 1, 2, 3).timetuple(),
            "source": {"title": "Example Source"},
        }

        output = markdown_for_feed("My Feed", "https://example.com/rss", [entry])

        self.assertIn("# My Feed", output)
        self.assertIn("Source: https://example.com/rss", output)
        self.assertIn("## Example Title", output)
        self.assertIn("- Source: Example Source", output)
        self.assertIn("- Link: https://example.com/article", output)
        self.assertIn("Summary sentence one. Summary sentence two.", output)

    def test_markdown_for_feed_respects_summary_params(self) -> None:
        """Ensure markdown_for_feed respects explicit summary parameters."""
        long_summary = (
            "Sentence one. Sentence two. Sentence three. Sentence four. "
            "Sentence five. Sentence six. "
            "Sentence seven."
        )
        entry = {
            "title": "Long Summary",
            "link": "https://example.com/long",
            "summary": f"<p>{long_summary}</p>",
            "published_parsed": dt.datetime(2026, 2, 20, 2, 3, 4).timetuple(),
            "source": {"title": "Example Source"},
        }

        # Request up to 4 sentences in the markdown output
        output = markdown_for_feed(
            "Feed", "url", [entry], max_sentences=4, max_words=200
        )
        self.assertIn("Sentence one.", output)
        self.assertIn("Sentence four.", output)
        self.assertNotIn("Sentence seven.", output)

    def test_markdown_for_feed_empty_entries(self) -> None:
        """markdown_for_feed returns a friendly message when no items exist."""
        output = markdown_for_feed("Empty Feed", "https://example.com/rss", [])
        self.assertIn("No items found.", output)

    def test_markdown_for_feed_uses_entry_feed_name(self) -> None:
        """Merged entries should attribute each headline to its real outlet."""
        entry = {
            "title": "Merged Headline",
            "link": "https://example.com/merged",
            "summary": "Summary text.",
            "published_parsed": dt.datetime(2026, 2, 20, 1, 2, 3).timetuple(),
            "_feed_name": "Real Outlet",
            "source": {"title": "Wire Source"},
        }

        output = markdown_for_feed("Daily RSS Digest - 2026-02-20", "multiple", [entry])

        self.assertIn("- Source: Real Outlet", output)
        self.assertNotIn("- Source: Daily RSS Digest", output)

    def test_markdown_for_feed_falls_back_to_feed_name(self) -> None:
        """Entries without outlet metadata still use the supplied feed name."""
        entry = {
            "title": "Unattributed Headline",
            "link": "https://example.com/plain",
            "summary": "Summary text.",
            "published_parsed": dt.datetime(2026, 2, 20, 1, 2, 3).timetuple(),
        }

        output = markdown_for_feed("Fallback Feed", "https://example.com/rss", [entry])

        self.assertIn("- Source: Fallback Feed", output)


class TestBackpopulateDaily(unittest.TestCase):
    """Tests for merged daily markdown backpopulation."""

    def test_backpopulate_daily_writes_real_outlets(self) -> None:
        """Each merged digest entry should keep its configured feed name."""
        parsed_by_url = {
            "https://left.example/rss": SimpleNamespace(
                entries=[
                    {
                        "title": "Left Story",
                        "link": "https://left.example/1",
                        "summary": "Left summary.",
                        "published_parsed": dt.datetime(
                            2026, 2, 20, 10, 0, 0
                        ).timetuple(),
                    }
                ]
            ),
            "https://right.example/rss": SimpleNamespace(
                entries=[
                    {
                        "title": "Right Story",
                        "link": "https://right.example/1",
                        "summary": "Right summary.",
                        "published_parsed": dt.datetime(
                            2026, 2, 20, 11, 0, 0
                        ).timetuple(),
                    }
                ]
            ),
        }
        config = {
            "feeds": [
                {"name": "Left Outlet", "url": "https://left.example/rss"},
                {"name": "Right Outlet", "url": "https://right.example/rss"},
            ],
            "settings": {},
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir)
            with patch(
                "rss_reader.feedparser.parse",
                side_effect=lambda url, **_kwargs: parsed_by_url[url],
            ):
                count = backpopulate_daily(config, output_dir, None, 2, 80)

            self.assertEqual(count, 1)
            content = (output_dir / "daily-news-2026-02-20.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("# Daily RSS Digest - 2026-02-20", content)
            self.assertIn("- Source: Left Outlet", content)
            self.assertIn("- Source: Right Outlet", content)
            self.assertNotIn("- Source: Daily RSS Digest", content)

    def test_backpopulate_daily_keeps_bounded_compact_entries(self) -> None:
        """Large archive content is summarized per entry instead of retained."""
        long_content = "<p>" + " ".join(["payload"] * 500) + "</p>"
        parsed = SimpleNamespace(
            entries=[
                {
                    "title": "From content",
                    "link": "https://example.com/content",
                    "content": [{"value": long_content}],
                    "updated_parsed": dt.datetime(2026, 2, 21, 10, 0, 0).timetuple(),
                },
                {
                    "title": "No date",
                    "link": "https://example.com/undated",
                    "summary": "Skipped because it has no publish date.",
                },
                {
                    "title": "From summary",
                    "link": "https://example.com/summary",
                    "summary": " ".join(["fallback"] * 100),
                    "published_parsed": dt.datetime(2026, 2, 21, 9, 0, 0).timetuple(),
                },
            ]
        )
        config = {
            "feeds": [{"name": "Outlet", "url": "https://example.com/rss"}],
            "settings": {},
        }
        captured: dict[str, object] = {}

        def fake_markdown(title, source, items, max_sentences, max_words):
            captured["items"] = items
            return "# daily"

        with tempfile.TemporaryDirectory() as tmp_dir:
            with (
                patch("rss_reader.feedparser.parse", return_value=parsed),
                patch(
                    "rss_reader.markdown_for_feed",
                    side_effect=fake_markdown,
                ),
            ):
                count = backpopulate_daily(
                    config, Path(tmp_dir), None, max_sentences=2, max_words=2
                )

        self.assertEqual(count, 1)
        items = captured["items"]
        self.assertIsInstance(items, list)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "From content")
        self.assertEqual(items[0]["summary"], "payload payload...")
        self.assertEqual(items[1]["title"], "From summary")
        self.assertEqual(items[1]["summary"], "fallback fallback...")
        for item in items:
            self.assertNotIn("content", item)
            self.assertEqual(item["_feed_name"], "Outlet")
            self.assertIn("published_parsed", item)
            self.assertEqual(len(item["summary"].split()), 2)

    def test_backpopulate_releases_parsed_feed_before_next_fetch(self) -> None:
        refs: list[weakref.ReferenceType] = []
        alive_before_next: list[bool] = []
        parsed_date = dt.datetime(2026, 2, 20, 10, 0, 0).timetuple()

        class ParsedFeed:
            entries = [
                {
                    "title": "Story",
                    "link": "https://example.com/1",
                    "summary": "Summary.",
                    "published_parsed": parsed_date,
                }
            ]

        def fake_parse(url, **_kwargs):
            if refs:
                alive_before_next.append(refs[-1]() is not None)
            parsed = ParsedFeed()
            refs.append(weakref.ref(parsed))
            return parsed

        config = {
            "feeds": [
                {"name": f"Feed {i}", "url": f"https://example.com/rss{i}"}
                for i in range(3)
            ],
            "settings": {},
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch("rss_reader.feedparser.parse", side_effect=fake_parse):
                count = backpopulate_daily(config, Path(tmp_dir), None, 2, 80)

        self.assertEqual(count, 1)
        self.assertEqual(alive_before_next, [False, False])

    def test_backpopulate_daily_stages_and_sorts_entries_per_date(self) -> None:
        """Each date is rendered from only its own staged entries, newest first."""
        entries_by_url = {
            "https://first.example/rss": [
                {
                    "title": "Late Story",
                    "link": "https://first.example/late",
                    "summary": "Late summary.",
                    "published_parsed": dt.datetime(2026, 2, 20, 12, 0, 0).timetuple(),
                },
                {
                    "title": "Early Story",
                    "link": "https://first.example/early",
                    "summary": "Early summary.",
                    "published_parsed": dt.datetime(2026, 2, 20, 9, 0, 0).timetuple(),
                },
            ],
            "https://second.example/rss": [
                {
                    "title": "Middle Story",
                    "link": "https://second.example/middle",
                    "summary": "Middle summary.",
                    "published_parsed": dt.datetime(2026, 2, 20, 11, 0, 0).timetuple(),
                },
                {
                    "title": "Next Day Story",
                    "link": "https://second.example/next",
                    "summary": "Next day summary.",
                    "published_parsed": dt.datetime(2026, 2, 21, 8, 0, 0).timetuple(),
                },
            ],
        }
        config = {
            "feeds": [
                {"name": "First", "url": "https://first.example/rss"},
                {"name": "Second", "url": "https://second.example/rss"},
            ],
            "settings": {},
        }
        rendered: dict[str, list[str]] = {}

        def fake_markdown(title, source, items, max_sentences, max_words):
            day = title.rsplit(" ", 1)[-1]
            rendered[day] = [item["title"] for item in items]
            return "# daily"

        with tempfile.TemporaryDirectory() as tmp_dir:
            with (
                patch(
                    "rss_reader.feedparser.parse",
                    side_effect=lambda url, **_kwargs: SimpleNamespace(
                        entries=entries_by_url[url]
                    ),
                ),
                patch("rss_reader.markdown_for_feed", side_effect=fake_markdown),
            ):
                count = backpopulate_daily(
                    config, Path(tmp_dir), None, max_sentences=2, max_words=50
                )

        self.assertEqual(count, 2)
        self.assertEqual(
            rendered["2026-02-20"], ["Late Story", "Middle Story", "Early Story"]
        )
        self.assertEqual(rendered["2026-02-21"], ["Next Day Story"])


class TestImportMarkdown(unittest.TestCase):
    """Tests for --import-markdown source attribution behavior."""

    def test_import_markdown_skips_and_reports_legacy_digest_sources(self) -> None:
        """Legacy digest pseudo-sources are reported instead of becoming Unknown."""
        import db as db_mod
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            output_dir = root / "output"
            output_dir.mkdir()
            config_path = root / "feeds.yaml"
            config_path.write_text(
                "feeds:\n  - name: Example\n    url: https://example.com/rss\n",
                encoding="utf-8",
            )
            (output_dir / "daily-news-2026-05-29.md").write_text(
                "# Daily RSS Digest - 2026-05-29\n\n"
                "## Legacy Story\n\n"
                "- Published: 2026-05-29 12:00:00 UTC\n"
                "- Source: Daily RSS Digest - 2026-05-29\n"
                "- Link: https://legacy.example/1\n\n"
                "Legacy summary.\n",
                encoding="utf-8",
            )
            (output_dir / "daily-news-2026-05-30.md").write_text(
                "# Daily RSS Digest - 2026-05-30\n\n"
                "## Real Story\n\n"
                "- Published: 2026-05-30 12:00:00 UTC\n"
                "- Source: Real Outlet\n"
                "- Link: https://real.example/1\n\n"
                "Real summary.\n",
                encoding="utf-8",
            )

            stdout = io.StringIO()
            argv = [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
                "--import-markdown",
            ]
            with (
                patch.object(sys, "argv", argv),
                patch(
                    "rss_reader.load_entries_from_markdown",
                    side_effect=AssertionError(
                        "--import-markdown should stream entries lazily"
                    ),
                ),
                patch("rss_reader.tracker.track_stories", return_value=[]),
                patch("rss_reader.dashboard.generate"),
                redirect_stdout(stdout),
            ):
                rss_reader.main()

            conn = db_mod.connect(output_dir / "memory_whole.db")
            rows = conn.execute("SELECT url, source FROM headlines").fetchall()
            conn.close()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["url"], "https://real.example/1")
            self.assertEqual(rows[0]["source"], "Real Outlet")
            self.assertIn(
                "Skipped 1 legacy markdown entries with digest pseudo-sources",
                stdout.getvalue(),
            )


class TestJsonExport(unittest.TestCase):
    """Tests for the JSON API export."""

    def test_write_json_export(self) -> None:
        import json
        import sqlite3

        import db as db_mod
        from rss_reader import _write_json_export

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        db_mod.init_db(conn)

        # Seed a headline and story
        db_mod.upsert_headline(
            conn,
            url="http://example.com/1",
            title="Test Story",
            source="Source A",
            published_at="2026-03-27",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
            summary="Test summary.",
        )
        sid = db_mod.create_story(
            conn,
            slug="test-story",
            title="Test Story",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        hid = conn.execute("SELECT id FROM headlines").fetchone()["id"]
        db_mod.assign_headline_to_story(conn, hid, sid)
        db_mod.refresh_story(conn, sid)
        db_mod.update_daily_snapshots(conn)
        conn.execute("UPDATE stories SET status = 'active' WHERE id = ?", (sid,))
        conn.commit()

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            _write_json_export(conn, outdir, {})

            api_file = outdir / "api.json"
            self.assertTrue(api_file.exists(), "api.json should be generated")

            data = json.loads(api_file.read_text(encoding="utf-8"))
            self.assertIn("generated_at", data)
            self.assertIn("top_stories", data)
            self.assertIn("disappeared_stories", data)
            self.assertEqual(data["headline_count"], 1)
            self.assertEqual(data["story_count"], 1)
            self.assertEqual(len(data["top_stories"]), 1)
            self.assertEqual(data["top_stories"][0]["title"], "Test Story")

        conn.close()


if __name__ == "__main__":
    unittest.main()
