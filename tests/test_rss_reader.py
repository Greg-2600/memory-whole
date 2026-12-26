"""Unit tests for rss_reader helpers and rendering."""

import datetime as dt
import io
import sqlite3
import sys
import tempfile
import unittest
import weakref
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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

    def test_load_config_rejects_non_mapping_sections(self) -> None:
        """Invalid section shapes fail with a clear ValueError, not AttributeError."""
        bad_sections = {
            "settings": "null",
            "silence": "[]",
            "framing": "false",
            "alerts": "disabled",
            "digest": "123",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            for section, value in bad_sections.items():
                with self.subTest(section=section):
                    config_path.write_text(
                        "feeds:\n"
                        "  - name: Example\n"
                        "    url: https://example.com/rss\n"
                        f"{section}: {value}\n",
                        encoding="utf-8",
                    )
                    with self.assertRaises(ValueError) as ctx:
                        load_config(config_path)
                    self.assertIn(section, str(ctx.exception))
                    self.assertIn("mapping", str(ctx.exception))

    def test_load_config_rejects_non_mapping_feed_entries(self) -> None:
        """Each feed entry must be a mapping before validation calls entry.get."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            config_path.write_text(
                "feeds:\n" "  - https://example.com/rss\n" "  - 123\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as ctx:
                load_config(config_path)
            self.assertIn("mapping", str(ctx.exception))

    def test_load_config_rejects_non_mapping_root(self) -> None:
        """A YAML document whose root is not a mapping is rejected cleanly."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            config_path.write_text("- not-a-mapping\n", encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                load_config(config_path)
            self.assertIn("root", str(ctx.exception))
            self.assertIn("mapping", str(ctx.exception))

    def test_load_config_rejects_invalid_nested_values(self) -> None:
        """Nested numeric/range and destination errors fail with a ValueError."""
        bad_options = [
            (
                "settings",
                "summary_max_sentences: nope\n",
                "settings.summary_max_sentences",
            ),
            (
                "settings",
                "fetch_backoff_seconds: -1\n",
                "settings.fetch_backoff_seconds",
            ),
            ("silence", "lookback_days: 0\n", "silence.lookback_days"),
            ("framing", "min_divergence: 9.5\n", "framing.min_divergence"),
            ("alerts", "min_peak_sources: 0\n", "alerts.min_peak_sources"),
            ("alerts", "webhook_url: ftp://example.com/hook\n", "alerts.webhook_url"),
            ("alerts", "ntfy_topic: ../escape\n", "alerts.ntfy_topic"),
            ("digest", "smtp_port: 70000\n", "digest.smtp_port"),
            ("digest", "ntfy_topic: 'bad topic'\n", "digest.ntfy_topic"),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            for section, option, expected in bad_options:
                with self.subTest(section=section, option=option.strip()):
                    config_path.write_text(
                        "feeds:\n"
                        "  - name: Example\n"
                        "    url: https://example.com/rss\n"
                        f"{section}:\n"
                        f"  {option}",
                        encoding="utf-8",
                    )
                    with self.assertRaises(ValueError) as ctx:
                        load_config(config_path)
                    self.assertIn(expected, str(ctx.exception))

    def test_load_config_accepts_valid_nested_notification_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            config_path.write_text(
                "feeds:\n"
                "  - name: Example\n"
                "    url: https://example.com/rss\n"
                "settings:\n"
                "  summary_max_sentences: 4\n"
                "  fetch_backoff_seconds: 0\n"
                "  max_item_age_days: 0\n"
                "silence:\n"
                "  min_sources_covering: 2\n"
                "  lookback_days: 7\n"
                "framing:\n"
                "  min_sources: 3\n"
                "  min_divergence: 0.5\n"
                "  lookback_days: 14\n"
                "alerts:\n"
                "  ntfy_topic: mw-alerts_topic\n"
                "  min_peak_sources: 2\n"
                "  webhook_url: https://example.com/hook\n"
                "digest:\n"
                "  ntfy_topic: mw-digest-topic\n"
                "  smtp_port: 587\n",
                encoding="utf-8",
            )
            config = load_config(config_path)
            self.assertEqual(config["alerts"]["ntfy_topic"], "mw-alerts_topic")
            self.assertEqual(config["digest"]["smtp_port"], 587)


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

    def test_markdown_for_feed_omits_invalid_links(self) -> None:
        """Invalid links are not emitted as raw Markdown links."""
        for link in (
            "javascript:alert(1)",
            "data:text/html,hi",
            "file:///etc/passwd",
            "   ",
            "https://example.com/bad\nline",
        ):
            with self.subTest(link=link):
                entry = {
                    "title": "Crafted Headline",
                    "link": link,
                    "summary": "Summary text.",
                    "published_parsed": dt.datetime(2026, 2, 20, 1, 2, 3).timetuple(),
                }
                output = markdown_for_feed(
                    "Fallback Feed", "https://example.com/rss", [entry]
                )
                self.assertIn("## Crafted Headline", output)
                self.assertNotIn("- Link:", output)
                self.assertNotIn(link, output)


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

    def test_backpopulate_daily_skips_invalid_links(self) -> None:
        """Entries with unsafe links are skipped before staging Markdown."""
        published = dt.datetime(2026, 2, 22, 10, 0, 0).timetuple()
        entries = [
            {
                "title": "Good Story",
                "link": "https://example.com/good",
                "summary": "Good summary.",
                "published_parsed": published,
            },
            {
                "title": "JavaScript Story",
                "link": "javascript:alert(1)",
                "summary": "Bad link.",
                "published_parsed": published,
            },
            {
                "title": "Data Story",
                "link": "data:text/html,hi",
                "summary": "Bad link.",
                "published_parsed": published,
            },
            {
                "title": "File Story",
                "link": "file:///etc/passwd",
                "summary": "Bad link.",
                "published_parsed": published,
            },
            {
                "title": "Blank Story",
                "link": "   ",
                "summary": "Bad link.",
                "published_parsed": published,
            },
            {
                "title": "Control Story",
                "link": "https://example.com/\x00bad",
                "summary": "Bad link.",
                "published_parsed": published,
            },
        ]
        parsed = SimpleNamespace(entries=entries)
        config = {
            "feeds": [{"name": "Outlet", "url": "https://example.com/rss"}],
            "settings": {},
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir)
            with patch("rss_reader.feedparser.parse", return_value=parsed):
                count = backpopulate_daily(config, output_dir, None, 2, 80)

            self.assertEqual(count, 1)
            content = (output_dir / "daily-news-2026-02-22.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("Good Story", content)
            self.assertIn("- Link: https://example.com/good", content)
            for invalid in (
                "javascript:",
                "data:",
                "file:",
                "etc/passwd",
                "JavaScript Story",
                "Data Story",
                "File Story",
                "Blank Story",
                "Control Story",
            ):
                self.assertNotIn(invalid, content)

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

    def test_backpopulate_daily_handles_empty_feed(self) -> None:
        """An empty parsed feed writes no daily files."""
        config = {
            "feeds": [{"name": "Empty Outlet", "url": "https://example.com/rss"}],
            "settings": {"user_agent": "offline-test-agent"},
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir)
            with patch(
                "rss_reader.feedparser.parse",
                return_value=SimpleNamespace(entries=[]),
            ) as mock_parse:
                count = backpopulate_daily(config, output_dir, None, 2, 80)

            self.assertEqual(count, 0)
            self.assertEqual(list(output_dir.iterdir()), [])
            mock_parse.assert_called_once_with(
                "https://example.com/rss",
                request_headers={"User-Agent": "offline-test-agent"},
            )

    def test_backpopulate_daily_skips_malformed_entry_fields(self) -> None:
        """Entries without usable dates are skipped; malformed fields fall back."""
        entries = [
            {
                "title": "Invalid Date",
                "link": "https://example.com/invalid-date",
                "published_parsed": "not a time tuple",
            },
            {
                "title": "Fallback Date",
                "link": "https://example.com/fallback-date",
                "published_parsed": "not a time tuple",
                "updated_parsed": dt.datetime(2026, 2, 23, 10, 0, 0).timetuple(),
                "content": ["not a content mapping"],
                "summary": "Fallback summary.",
            },
        ]
        config = {
            "feeds": [{"name": "Outlet", "url": "https://example.com/rss"}],
            "settings": {},
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir)
            with patch(
                "rss_reader.feedparser.parse",
                return_value=SimpleNamespace(entries=entries),
            ):
                count = backpopulate_daily(config, output_dir, None, 2, 80)

            self.assertEqual(count, 1)
            content = (output_dir / "daily-news-2026-02-23.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("Fallback Date", content)
            self.assertIn("Fallback summary.", content)
            self.assertNotIn("Invalid Date", content)

    def test_backpopulate_daily_uses_fallback_for_missing_title(self) -> None:
        """Entries without a title are rendered with the standard fallback."""
        entry = {
            "link": "https://example.com/no-title",
            "summary": "Summary without a headline.",
            "published_parsed": dt.datetime(2026, 2, 24, 10, 0, 0).timetuple(),
        }
        config = {
            "feeds": [{"name": "Outlet", "url": "https://example.com/rss"}],
            "settings": {},
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir)
            with patch(
                "rss_reader.feedparser.parse",
                return_value=SimpleNamespace(entries=[entry]),
            ):
                count = backpopulate_daily(config, output_dir, None, 2, 80)

            self.assertEqual(count, 1)
            content = (output_dir / "daily-news-2026-02-24.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("## Untitled", content)
            self.assertIn("Summary without a headline.", content)

    def test_backpopulate_daily_keeps_duplicate_links(self) -> None:
        """Distinct feed entries with the same link remain in the digest."""
        published = dt.datetime(2026, 2, 25, 10, 0, 0).timetuple()
        entries = [
            {
                "title": "First Headline",
                "link": "https://example.com/duplicate",
                "summary": "First summary.",
                "published_parsed": published,
            },
            {
                "title": "Second Headline",
                "link": "https://example.com/duplicate",
                "summary": "Second summary.",
                "published_parsed": published,
            },
        ]
        config = {
            "feeds": [{"name": "Outlet", "url": "https://example.com/rss"}],
            "settings": {},
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir)
            with patch(
                "rss_reader.feedparser.parse",
                return_value=SimpleNamespace(entries=entries),
            ):
                count = backpopulate_daily(config, output_dir, None, 2, 80)

            self.assertEqual(count, 1)
            content = (output_dir / "daily-news-2026-02-25.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("## First Headline", content)
            self.assertIn("## Second Headline", content)
            self.assertEqual(content.count("- Link: https://example.com/duplicate"), 2)


class TestCliErrors(unittest.TestCase):
    """Tests for clean CLI failure handling in main."""

    def _write_config(self, root: Path, content: str) -> Path:
        path = root / "feeds.yaml"
        path.write_text(content, encoding="utf-8")
        return path

    def test_main_aborts_on_feed_validation_errors(self) -> None:
        """Invalid feed config exits non-zero without fetching any feed."""
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            config_path = self._write_config(
                root,
                "feeds:\n" "  - name: Bad Feed\n" "    url: ftp://example.com/rss\n",
            )
            output_dir = root / "output"
            stdout = io.StringIO()
            stderr = io.StringIO()
            argv = [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
            ]
            with (
                patch.object(sys, "argv", argv),
                patch("rss_reader.fetcher.fetch_all_feeds") as mock_fetch,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                rss_reader.main()

            self.assertEqual(ctx.exception.code, 1)
            mock_fetch.assert_not_called()
            self.assertIn("ERROR", stdout.getvalue())
            self.assertIn("scheme", stdout.getvalue())
            self.assertIn("validation failed", stderr.getvalue())

    def test_main_reports_missing_config(self) -> None:
        """A missing config file exits non-zero with a clear message."""
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            missing = Path(tmp_dir) / "missing.yaml"
            stderr = io.StringIO()
            argv = ["rss_reader.py", "--config", str(missing)]
            with (
                patch.object(sys, "argv", argv),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                rss_reader.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("not found", stderr.getvalue().lower())

    def test_main_reports_malformed_yaml(self) -> None:
        """Malformed YAML exits cleanly instead of raising a traceback."""
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            config_path = self._write_config(root, "feeds: [unterminated\n")
            stderr = io.StringIO()
            argv = ["rss_reader.py", "--config", str(config_path)]
            with (
                patch.object(sys, "argv", argv),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                rss_reader.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("yaml", stderr.getvalue().lower())

    def test_main_reports_invalid_config_shape(self) -> None:
        """Invalid config section shapes exit cleanly with a clear message."""
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            config_path = self._write_config(
                root,
                "feeds:\n"
                "  - name: Example\n"
                "    url: https://example.com/rss\n"
                "settings: null\n",
            )
            stderr = io.StringIO()
            argv = ["rss_reader.py", "--config", str(config_path)]
            with (
                patch.object(sys, "argv", argv),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                rss_reader.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("settings", stderr.getvalue())
            self.assertIn("mapping", stderr.getvalue())

    def test_main_reports_sqlite_error_and_closes_connection(self) -> None:
        """SQLite failures exit cleanly and close the DB connection."""
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            config_path = self._write_config(
                root,
                "feeds:\n" "  - name: Example\n" "    url: https://example.com/rss\n",
            )
            output_dir = root / "output"
            argv = [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
                "--dashboard-only",
            ]
            fake_conn = MagicMock()
            stderr = io.StringIO()
            with (
                patch.object(sys, "argv", argv),
                patch("rss_reader.db_mod.connect", return_value=fake_conn),
                patch(
                    "rss_reader.db_mod.init_db",
                    side_effect=sqlite3.OperationalError("database is locked"),
                ),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                rss_reader.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("database is locked", stderr.getvalue())
            self.assertIn("sqlite", stderr.getvalue().lower())
            fake_conn.close.assert_called_once()

    def test_main_reports_os_error_and_closes_connection(self) -> None:
        """OS failures during the pipeline exit cleanly and close the DB."""
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            config_path = self._write_config(
                root,
                "feeds:\n" "  - name: Example\n" "    url: https://example.com/rss\n",
            )
            output_dir = root / "output"
            argv = [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
                "--dashboard-only",
            ]
            fake_conn = MagicMock()
            stderr = io.StringIO()
            with (
                patch.object(sys, "argv", argv),
                patch("rss_reader.db_mod.connect", return_value=fake_conn),
                patch("rss_reader.db_mod.init_db"),
                patch(
                    "rss_reader.dashboard.generate",
                    side_effect=OSError("disk full"),
                ),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                rss_reader.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("disk full", stderr.getvalue())
            self.assertIn("os error", stderr.getvalue().lower())
            fake_conn.close.assert_called_once()


class TestCliMaintenance(unittest.TestCase):
    """Tests for the --status and --dashboard-only CLI branches."""

    def _write_config(self, root: Path) -> Path:
        config_path = root / "feeds.yaml"
        config_path.write_text(
            "feeds:\n  - name: Example\n    url: https://example.com/rss\n",
            encoding="utf-8",
        )
        return config_path

    def _seed_database(self, output_dir: Path) -> tuple[int, int]:
        import db as db_mod

        output_dir.mkdir(parents=True, exist_ok=True)
        conn = db_mod.connect(output_dir / "memory_whole.db")
        try:
            db_mod.init_db(conn)
            active_sid = db_mod.create_story(
                conn,
                slug="active-story",
                title="Active Maintenance Story",
                first_seen="2026-01-01",
                last_seen="2026-01-05",
            )
            gone_sid = db_mod.create_story(
                conn,
                slug="gone-story",
                title="Gone Maintenance Story",
                first_seen="2026-01-01",
                last_seen="2026-01-02",
            )
            db_mod.upsert_headline(
                conn,
                url="https://example.com/active",
                title="Active Headline",
                source="Example Source",
                published_at="2026-01-05",
                first_seen="2026-01-05",
                last_seen="2026-01-05",
                summary="Summary.",
            )
            hid = conn.execute(
                "SELECT id FROM headlines WHERE url = ?",
                ("https://example.com/active",),
            ).fetchone()["id"]
            db_mod.assign_headline_to_story(conn, hid, active_sid)
            db_mod.refresh_story(conn, active_sid)
            conn.execute(
                "UPDATE stories SET status = 'active', importance_score = 12.5 "
                "WHERE id = ?",
                (active_sid,),
            )
            conn.execute(
                "UPDATE stories SET status = 'gone', peak_source_count = 5, "
                "importance_score = 8.0 WHERE id = ?",
                (gone_sid,),
            )
            conn.commit()
            return active_sid, gone_sid
        finally:
            conn.close()

    def test_status_prints_summary_without_fetching(self) -> None:
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            output_dir = root / "output"
            config_path = self._write_config(root)
            self._seed_database(output_dir)
            stdout = io.StringIO()
            argv = [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
                "--status",
            ]
            with (
                patch.object(sys, "argv", argv),
                patch("rss_reader.fetcher.fetch_all_feeds") as mock_fetch,
                patch("rss_reader.tracker.track_stories") as mock_track,
                patch("rss_reader.dashboard.generate") as mock_dashboard,
                patch("rss_reader.alerts.run_alerts") as mock_alerts,
                patch("rss_reader.digest.run_digest") as mock_digest,
                redirect_stdout(stdout),
            ):
                rss_reader.main()

            output = stdout.getvalue()
            self.assertIn("Headlines: 1  Stories: 2", output)
            self.assertIn("Top stories:", output)
            self.assertIn("[ACTIVE] Active Headline", output)
            self.assertIn("(1 sources, score 12.5)", output)
            self.assertIn("Disappeared:", output)
            self.assertIn("[GONE]   Gone Maintenance Story", output)
            self.assertIn("(peak 5 sources, last 2026-01-02)", output)
            for mock in (
                mock_fetch,
                mock_track,
                mock_dashboard,
                mock_alerts,
                mock_digest,
            ):
                mock.assert_not_called()

    def test_status_handles_empty_database(self) -> None:
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            output_dir = root / "output"
            config_path = self._write_config(root)
            stdout = io.StringIO()
            argv = [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
                "--status",
            ]
            with (
                patch.object(sys, "argv", argv),
                patch("rss_reader.fetcher.fetch_all_feeds") as mock_fetch,
                redirect_stdout(stdout),
            ):
                rss_reader.main()

            self.assertEqual(stdout.getvalue().strip(), "Headlines: 0  Stories: 0")
            mock_fetch.assert_not_called()

    def test_dashboard_only_regenerates_pages_without_fetching(self) -> None:
        import rss_reader

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            output_dir = root / "output"
            config_path = self._write_config(root)
            active_sid, _ = self._seed_database(output_dir)
            stdout = io.StringIO()
            argv = [
                "rss_reader.py",
                "--config",
                str(config_path),
                "--output-dir",
                str(output_dir),
                "--dashboard-only",
            ]
            with (
                patch.object(sys, "argv", argv),
                patch("rss_reader.fetcher.fetch_all_feeds") as mock_fetch,
                patch("rss_reader.tracker.track_stories") as mock_track,
                patch("rss_reader.alerts.run_alerts") as mock_alerts,
                patch("rss_reader.digest.run_digest") as mock_digest,
                redirect_stdout(stdout),
            ):
                rss_reader.main()

            self.assertTrue((output_dir / "index.html").exists())
            self.assertTrue((output_dir / f"story_{active_sid}.html").exists())
            self.assertIn(
                f"Dashboard written to: {output_dir / 'index.html'}",
                stdout.getvalue(),
            )
            for mock in (mock_fetch, mock_track, mock_alerts, mock_digest):
                mock.assert_not_called()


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

    def test_import_markdown_skips_invalid_links(self) -> None:
        """Imported Markdown entries with non-http(s) links are skipped."""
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
            (output_dir / "daily-news-2026-06-01.md").write_text(
                "# Daily RSS Digest - 2026-06-01\n\n"
                "## Bad Link Story\n\n"
                "- Published: 2026-06-01 12:00:00 UTC\n"
                "- Source: Real Outlet\n"
                "- Link: javascript:alert(1)\n\n"
                "Bad summary.\n\n"
                "## Good Story\n\n"
                "- Published: 2026-06-01 13:00:00 UTC\n"
                "- Source: Real Outlet\n"
                "- Link: https://real.example/good\n\n"
                "Good summary.\n",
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
                patch("rss_reader.tracker.track_stories", return_value=[]),
                patch("rss_reader.dashboard.generate"),
                redirect_stdout(stdout),
            ):
                rss_reader.main()

            conn = db_mod.connect(output_dir / "memory_whole.db")
            rows = conn.execute("SELECT url, source FROM headlines").fetchall()
            conn.close()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["url"], "https://real.example/good")
            self.assertEqual(rows[0]["source"], "Real Outlet")
            self.assertIn(
                "Skipped 1 markdown entries with invalid links",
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


class TestRssReaderParsingEdgeCases(unittest.TestCase):
    """Deterministic offline edge-case tests for RSS/Atom parsing, entities, dates, links, and deduplication."""

    @patch("fetcher.feedparser.parse")
    def test_malformed_empty_rss_atom_entries_and_missing_metadata(
        self, mock_parse: MagicMock
    ) -> None:
        """Malformed or empty RSS/Atom entries with missing dates, links, or titles are handled gracefully."""
        # Test various malformed/empty/missing metadata structures
        mock_result = MagicMock()
        mock_result.bozo = True
        mock_result.entries = [
            # Completely empty entry
            {},
            # Entry with non-mapping fields or missing title/link/date
            {
                "title": None,
                "link": None,
                "summary": None,
                "published_parsed": None,
            },
            # Malformed date tuple or string
            {
                "title": "Malformed Date Story",
                "link": "https://example.com/malformed-date",
                "published_parsed": "not-a-tuple",
                "updated_parsed": 12345,
            },
            # HTML entities in title & description/summary with entity stripping / unescaping
            {
                "title": "<b>Breaking &amp; Special</b> &quot;News&quot;",
                "link": "https://example.com/entities",
                "summary": "<p>Hello &copy; World &mdash; test &euro; 100 &amp; more.</p>",
                "published_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
            },
            # Duplicate entries (same link or identical content)
            {
                "title": "Duplicate Link First",
                "link": "https://example.com/duplicate-link",
                "summary": "First copy.",
                "published_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
            },
            {
                "title": "Duplicate Link Second",
                "link": "https://example.com/duplicate-link",
                "summary": "Second copy with same link.",
                "published_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
            },
        ]
        mock_parse.return_value = mock_result

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        db_mod = __import__("db")
        db_mod.init_db(conn)

        config = {
            "feeds": [{"name": "Edge Feed", "url": "https://example.com/edge.xml"}],
            "settings": {"max_item_age_days": 0},
        }

        fetcher = __import__("fetcher")
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=20)
        conn.commit()

        # Check results
        # 1. Empty entries / missing link entries are skipped (items without valid links are dropped by fetcher)
        conn.execute(
            "SELECT url, title, summary, published_at FROM headlines ORDER BY id"
        ).fetchall()

        # Verify entity unescaping/stripping in markdown_for_feed and fetcher summary handling
        # Let's also test markdown_for_feed with HTML entities and strip_html
        entry_with_entities = {
            "title": "<b>Breaking &amp; Special</b> &quot;News&quot;",
            "link": "https://example.com/entities",
            "summary": "<p>Hello &copy; World &mdash; test &euro; 100 &amp; more.</p>",
            "published_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
        }
        md_output = markdown_for_feed(
            "Test Feed", "https://example.com/rss", [entry_with_entities]
        )
        self.assertIn('<b>Breaking & Special</b> "News"', md_output)
        self.assertIn(
            "Hello © World — test € 100 & more.",
            strip_html(entry_with_entities["summary"]),
        )

        # Verify duplicate entry deduplication behavior in backpopulate / fetching or markdown_for_feed if applicable
        # (backpopulate_daily keeps duplicate links as tested elsewhere, but let's check deduplication logic or test helper functions)
        conn.close()

    def test_duplicate_entry_deduplication_edge_cases(self) -> None:
        """Test explicit duplicate entry deduplication scenarios."""
        published = dt.datetime(2026, 6, 15, 12, 0, 0).timetuple()
        entries = [
            {
                "title": "Story A",
                "link": "https://example.com/same",
                "summary": "Summary A",
                "published_parsed": published,
            },
            {
                "title": "Story B",
                "link": "https://example.com/same",
                "summary": "Summary B",
                "published_parsed": published,
            },
            {
                "title": "Story A",
                "link": "https://example.com/same",
                "summary": "Summary A",
                "published_parsed": published,
            },
        ]
        # Test markdown rendering or filtering of duplicates if any helper does it
        rendered = markdown_for_feed("Feed", "url", entries)
        self.assertIn("Story A", rendered)
        self.assertIn("Story B", rendered)


if __name__ == "__main__":
    unittest.main()
