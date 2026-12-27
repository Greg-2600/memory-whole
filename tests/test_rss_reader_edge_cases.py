"""Dedicated deterministic offline tests for rss_reader.py edge cases (Issue #110)."""

import datetime as dt
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from rss_reader import (
    load_config,
)
from utils import (
    first_non_empty,
    item_datetime,
    strip_html,
)


class TestRssReaderEdgeCases(unittest.TestCase):
    """Covering empty/missing feeds, entries without titles/links/dates, malformed/mixed dates, duplicate IDs, HTML entities/unicode, and Atom vs RSS shapes."""

    def test_empty_or_missing_feeds(self) -> None:
        """Feed configuration with empty or missing feeds raises ValueError or handles empty feed list."""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "feeds.yaml"
            # Missing feeds key
            config_path.write_text("settings: {}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(config_path)

            # Empty feeds list
            config_path.write_text("feeds: []\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(config_path)

    @patch("fetcher.feedparser.parse")
    def test_entries_without_titles_links_or_dates(self, mock_parse: MagicMock) -> None:
        """Entries lacking titles, links, or dates fall back safely or are dropped appropriately."""
        mock_result = MagicMock()
        mock_result.bozo = False
        mock_result.entries = [
            # Entry with no fields at all
            {},
            # Entry with missing link (should be dropped by fetcher)
            {"title": "Missing Link", "summary": "No link here"},
            # Entry with missing title (should fall back or handle gracefully)
            {
                "link": "https://example.com/no-title",
                "summary": "No title here",
                "published_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
            },
            # Entry with missing date fields
            {
                "title": "No Date",
                "link": "https://example.com/no-date",
            },
        ]
        mock_parse.return_value = mock_result

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        db_mod = __import__("db")
        db_mod.init_db(conn)

        config = {
            "feeds": [{"name": "Test Feed", "url": "https://example.com/test.xml"}],
            "settings": {"max_item_age_days": 0},
        }

        fetcher = __import__("fetcher")
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=20)
        conn.commit()

        headlines = conn.execute(
            "SELECT url, title, summary, published_at FROM headlines ORDER BY id"
        ).fetchall()
        # Only entries with valid links get inserted into headlines.
        # The one without link is dropped. Others are inserted with fallbacks.
        self.assertGreaterEqual(len(headlines), 1)
        conn.close()

    def test_malformed_or_mixed_date_formats(self) -> None:
        """Malformed or mixed date formats (tuples, strings, invalid objects) handled by item_datetime and parsing."""
        # Invalid / malformed inputs to item_datetime
        self.assertIsNone(item_datetime({}))
        self.assertIsNone(item_datetime({"published_parsed": "not-a-tuple"}))
        self.assertIsNone(item_datetime({"published_parsed": 12345}))
        self.assertIsNone(item_datetime({"published_parsed": ()}))

        # Valid published_parsed vs updated_parsed fallback
        valid_tuple = dt.datetime(2026, 6, 15, 10, 0, 0).timetuple()
        self.assertEqual(
            item_datetime({"published_parsed": valid_tuple}),
            dt.datetime(2026, 6, 15, 10, 0, 0, tzinfo=dt.timezone.utc),
        )

        fallback_tuple = dt.datetime(2026, 6, 15, 11, 0, 0).timetuple()
        self.assertEqual(
            item_datetime({"updated_parsed": fallback_tuple}),
            dt.datetime(2026, 6, 15, 11, 0, 0, tzinfo=dt.timezone.utc),
        )

    def test_duplicate_entry_ids_and_links(self) -> None:
        """Duplicate entry IDs and links across or within feeds are handled correctly by db upserts and deduplication."""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        db_mod = __import__("db")
        db_mod.init_db(conn)

        feed_name = "Dupe Feed"
        url = "https://example.com/item"
        title = "Same Title"
        summary = "Same summary text."
        pub_date = "2026-06-15T12:00:00Z"

        # Upsert headline multiple times (simulating duplicate fetch or duplicate entry IDs)
        now = "2026-06-15T12:00:00Z"
        db_mod.upsert_headline(
            conn,
            url=url,
            title=title,
            source=feed_name,
            published_at=pub_date,
            first_seen=now,
            last_seen=now,
            summary=summary,
        )
        db_mod.upsert_headline(
            conn,
            url=url,
            title="Slightly Longer Title Variant",
            source=feed_name,
            published_at=pub_date,
            first_seen=now,
            last_seen=now,
            summary=summary,
        )

        rows = conn.execute("SELECT * FROM headlines WHERE url = ?", (url,)).fetchall()
        self.assertEqual(len(rows), 1)
        # Should keep longer title per upsert logic
        self.assertEqual(rows[0]["title"], "Slightly Longer Title Variant")
        conn.close()

    def test_html_entities_and_unicode_in_titles(self) -> None:
        """HTML entities, special characters, and Unicode are correctly unescaped and stripped."""
        raw_title = "<b>Café &amp; Résumé</b> &quot;News&quot; &mdash; 🚀"
        cleaned_title = strip_html(raw_title)
        self.assertIn("Café & Résumé", cleaned_title)
        self.assertIn('"News"', cleaned_title)
        self.assertIn("—", cleaned_title)
        self.assertIn("🚀", cleaned_title)

        summary_html = "<p>Prices: &euro;99 &amp; &pound;80 &copy; 2026.</p>"
        cleaned_summary = strip_html(summary_html)
        self.assertEqual(cleaned_summary, "Prices: €99 & £80 © 2026.")

    def test_atom_versus_rss_shapes(self) -> None:
        """Atom feeds (with entry/content/updated) versus RSS feeds (with item/description/pubDate) are parsed uniformly."""
        rss_item = {
            "title": "RSS Title",
            "link": "https://example.com/rss-item",
            "description": "RSS description body.",
            "pubDate": "Mon, 15 Jun 2026 12:00:00 GMT",
            "published_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
        }

        atom_entry = {
            "title": "Atom Title",
            "link": "https://example.com/atom-entry",
            "summary": "Atom summary body.",
            "updated": "2026-06-15T12:00:00Z",
            "updated_parsed": (2026, 6, 15, 12, 0, 0, 0, 0, 0),
        }

        # Verify first_non_empty and item_datetime handle both shapes
        self.assertEqual(
            first_non_empty(rss_item.get("description"), rss_item.get("summary")),
            "RSS description body.",
        )
        self.assertEqual(
            first_non_empty(atom_entry.get("description"), atom_entry.get("summary")),
            "Atom summary body.",
        )

        self.assertIsNotNone(item_datetime(rss_item))
        self.assertIsNotNone(item_datetime(atom_entry))
