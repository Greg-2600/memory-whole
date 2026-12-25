"""Unit tests for the fetcher module."""

import datetime as dt
import sqlite3
import unittest
import weakref
from unittest.mock import MagicMock, patch

import db
import fetcher


def _recent_published_parsed(days_ago: int = 3) -> tuple:
    """A published_parsed tuple `days_ago` days before today (UTC)."""
    d = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)
    return (d.year, d.month, d.day, d.hour, d.minute, d.second, 0, 0, 0)


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


class TestFetchAllFeeds(unittest.TestCase):
    """Tests for fetcher.fetch_all_feeds with mocked network."""

    @patch("fetcher.feedparser.parse")
    def test_fetches_and_upserts(self, mock_parse: MagicMock) -> None:
        mock_entry = MagicMock()
        mock_entry.get = lambda key, default=None: {
            "title": "Test Article",
            "link": "http://example.com/article",
            "summary": "A test summary.",
            "content": None,
            "description": "A test description.",
            "published_parsed": _recent_published_parsed(3),
        }.get(key, default)

        mock_result = MagicMock()
        mock_result.entries = [mock_entry]
        mock_parse.return_value = mock_result

        conn = _make_conn()
        config = {
            "feeds": [
                {"name": "Test Feed", "url": "http://example.com/rss"},
            ],
            "settings": {
                "summary_max_sentences": 3,
                "summary_max_words": 50,
            },
        }

        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        conn.commit()

        self.assertEqual(count, 1)
        self.assertEqual(len(health), 1)
        self.assertTrue(health[0].ok)
        self.assertEqual(db.headline_count(conn), 1)
        row = conn.execute("SELECT title, source FROM headlines").fetchone()
        self.assertEqual(row["title"], "Test Article")
        self.assertEqual(row["source"], "Test Feed")
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_skips_entries_without_link(self, mock_parse: MagicMock) -> None:
        mock_entry = MagicMock()
        mock_entry.get = lambda key, default=None: {
            "title": "No Link",
            "link": "",
            "summary": "Missing link.",
        }.get(key, default)

        mock_result = MagicMock()
        mock_result.entries = [mock_entry]
        mock_parse.return_value = mock_result

        conn = _make_conn()
        config = {
            "feeds": [{"name": "Feed", "url": "http://example.com/rss"}],
            "settings": {},
        }

        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        conn.commit()
        self.assertEqual(count, 0)
        self.assertEqual(db.headline_count(conn), 0)
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_skips_items_with_invalid_links(self, mock_parse: MagicMock) -> None:
        """Entries with non-http(s), control, or blank links are never stored."""
        published = _recent_published_parsed(1)
        entries = []
        for title, link in [
            ("Valid Story", "https://example.com/valid"),
            ("JavaScript Link", "javascript:alert(1)"),
            ("Data Link", "data:text/html,<h1>hi</h1>"),
            ("File Link", "file:///etc/passwd"),
            ("FTP Link", "ftp://example.com/file"),
            ("Blank Link", "   "),
            ("Control Link", "https://example.com/\x00bad"),
        ]:
            entry = MagicMock()
            entry.get = lambda key, default=None, title=title, link=link: {
                "title": title,
                "link": link,
                "summary": "A test summary.",
                "content": None,
                "description": "A test description.",
                "published_parsed": published,
            }.get(key, default)
            entries.append(entry)

        mock_result = MagicMock()
        mock_result.entries = entries
        mock_result.bozo = False
        mock_parse.return_value = mock_result

        conn = _make_conn()
        config = {
            "feeds": [{"name": "Mixed Feed", "url": "http://example.com/rss"}],
            "settings": {},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        conn.commit()

        self.assertEqual(count, 1)
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].invalid_link_items, 6)
        rows = conn.execute("SELECT url, title FROM headlines").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], "https://example.com/valid")
        self.assertEqual(rows[0]["title"], "Valid Story")
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_skips_feeds_without_url(self, mock_parse: MagicMock) -> None:
        conn = _make_conn()
        config = {
            "feeds": [{"name": "Bad Feed"}],
            "settings": {},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        self.assertEqual(count, 0)
        mock_parse.assert_not_called()
        conn.close()

    def test_empty_config(self) -> None:
        conn = _make_conn()
        count, health = fetcher.fetch_all_feeds(conn, {}, max_items=10)
        self.assertEqual(count, 0)
        self.assertEqual(health, [])
        conn.close()

    @patch("fetcher.time.sleep")
    @patch("fetcher.feedparser.parse")
    def test_feed_health_records_failure(
        self, mock_parse: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_parse.side_effect = Exception("Connection refused")
        conn = _make_conn()
        config = {
            "feeds": [{"name": "Bad Feed", "url": "http://example.com/rss"}],
            "settings": {},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        self.assertEqual(count, 0)
        self.assertEqual(len(health), 1)
        self.assertFalse(health[0].ok)
        self.assertIn("Connection refused", health[0].error)
        conn.close()

    @patch("fetcher.time.sleep")
    @patch("fetcher.feedparser.parse")
    def test_retries_transient_failure(
        self, mock_parse: MagicMock, mock_sleep: MagicMock
    ) -> None:
        """A transport exception on first attempt is retried, then succeeds."""
        mock_entry = MagicMock()
        mock_entry.get = lambda key, default=None: {
            "title": "Retried Article",
            "link": "http://example.com/retried",
            "summary": "summary",
            "published_parsed": _recent_published_parsed(1),
        }.get(key, default)

        mock_result = MagicMock()
        mock_result.entries = [mock_entry]
        mock_result.bozo = False
        mock_parse.side_effect = [Exception("boom"), mock_result]

        conn = _make_conn()
        config = {
            "feeds": [{"name": "Flaky", "url": "http://example.com/rss"}],
            "settings": {},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        self.assertEqual(count, 1)
        self.assertTrue(health[0].ok)
        self.assertEqual(mock_parse.call_count, 2)
        conn.close()

    @patch("fetcher.time.sleep")
    @patch("fetcher.feedparser.parse")
    def test_gives_up_after_max_attempts(
        self, mock_parse: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_parse.side_effect = Exception("down")
        conn = _make_conn()
        config = {
            "feeds": [{"name": "Down", "url": "http://example.com/rss"}],
            "settings": {"fetch_max_attempts": 2, "fetch_backoff_seconds": 0},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        self.assertEqual(count, 0)
        self.assertFalse(health[0].ok)
        self.assertEqual(mock_parse.call_count, 2)
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_quarantines_stale_items(self, mock_parse: MagicMock) -> None:
        """Items dated far in the past are skipped, not stored as fresh."""
        old_entry = MagicMock()
        old_entry.get = lambda key, default=None: {
            "title": "Ancient News",
            "link": "http://example.com/ancient",
            "summary": "very old",
            "published_parsed": (2023, 4, 5, 12, 0, 0, 0, 0, 0),
        }.get(key, default)
        fresh_entry = MagicMock()
        fresh_entry.get = lambda key, default=None: {
            "title": "Fresh News",
            "link": "http://example.com/fresh",
            "summary": "new",
            "published_parsed": _recent_published_parsed(1),
        }.get(key, default)

        mock_result = MagicMock()
        mock_result.entries = [old_entry, fresh_entry]
        mock_result.bozo = False
        mock_parse.return_value = mock_result

        conn = _make_conn()
        config = {
            "feeds": [{"name": "Mixed", "url": "http://example.com/rss"}],
            "settings": {},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        conn.commit()
        self.assertEqual(count, 1)
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].stale_items, 1)
        titles = [r["title"] for r in conn.execute("SELECT title FROM headlines")]
        self.assertEqual(titles, ["Fresh News"])
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_stale_guard_disabled_when_zero(self, mock_parse: MagicMock) -> None:
        """max_item_age_days=0 disables quarantining (e.g. for backfills)."""
        mock_entry = MagicMock()
        mock_entry.get = lambda key, default=None: {
            "title": "Ancient News",
            "link": "http://example.com/ancient",
            "summary": "very old",
            "published_parsed": (2023, 4, 5, 12, 0, 0, 0, 0, 0),
        }.get(key, default)

        mock_result = MagicMock()
        mock_result.entries = [mock_entry]
        mock_result.bozo = False
        mock_parse.return_value = mock_result

        conn = _make_conn()
        config = {
            "feeds": [{"name": "Old", "url": "http://example.com/rss"}],
            "settings": {"max_item_age_days": 0},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        self.assertEqual(count, 1)
        self.assertEqual(health[0].stale_items, 0)
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_releases_parsed_feed_before_fetching_next(
        self, mock_parse: MagicMock
    ) -> None:
        refs: list[weakref.ReferenceType] = []
        alive_before_next: list[bool] = []

        class ParsedFeed:
            bozo = False
            status = 200
            entries: list = []

            def get(self, key, default=None):
                return getattr(self, key, default)

        def fake_parse(url, **_kwargs):
            if refs:
                alive_before_next.append(refs[-1]() is not None)
            parsed = ParsedFeed()
            refs.append(weakref.ref(parsed))
            return parsed

        mock_parse.side_effect = fake_parse
        conn = _make_conn()
        config = {
            "feeds": [
                {"name": f"Feed {i}", "url": f"http://example.com/rss{i}"}
                for i in range(3)
            ],
            "settings": {},
        }

        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(len(health), 3)
        self.assertEqual(alive_before_next, [False, False])

    @patch("fetcher.feedparser.parse")
    def test_feed_health_records_timing(self, mock_parse: MagicMock) -> None:
        mock_result = MagicMock()
        mock_result.entries = []
        mock_result.bozo = False
        mock_parse.return_value = mock_result
        conn = _make_conn()
        config = {
            "feeds": [{"name": "Feed", "url": "http://example.com/rss"}],
            "settings": {},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)
        self.assertEqual(len(health), 1)
        self.assertTrue(health[0].ok)
        self.assertGreaterEqual(health[0].fetch_time_ms, 0)
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_retries_empty_bozo_response_then_accepts_clean_empty_feed(
        self, mock_parse: MagicMock
    ) -> None:
        bozo_result = MagicMock()
        bozo_result.bozo = True
        bozo_result.entries = []
        bozo_result.get.return_value = "Malformed XML"

        clean_result = MagicMock()
        clean_result.bozo = False
        clean_result.entries = []
        mock_parse.side_effect = [bozo_result, clean_result]

        conn = _make_conn()
        config = {
            "feeds": [{"name": "Empty Feed", "url": "http://example.com/rss"}],
            "settings": {"fetch_max_attempts": 2, "fetch_backoff_seconds": 0},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)

        self.assertEqual(count, 0)
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].items_fetched, 0)
        self.assertEqual(mock_parse.call_count, 2)
        conn.close()

    @patch("fetcher.feedparser.parse")
    def test_entries_with_missing_and_malformed_optional_fields(
        self, mock_parse: MagicMock
    ) -> None:
        mock_result = MagicMock()
        mock_result.entries = [
            {"link": "https://example.com/no-metadata"},
            {
                "link": "https://example.com/summary-fallback",
                "title": "Summary fallback",
                "content": ["not a mapping"],
                "summary": "Fallback summary.",
            },
        ]
        mock_result.bozo = False
        mock_parse.return_value = mock_result

        conn = _make_conn()
        config = {
            "feeds": [{"name": "Partial Feed", "url": "http://example.com/rss"}],
            "settings": {},
        }
        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)

        self.assertEqual(count, 2)
        self.assertTrue(health[0].ok)
        rows = conn.execute(
            "SELECT url, title, published_at, summary FROM headlines ORDER BY url"
        ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            (rows[0]["title"], rows[0]["published_at"], rows[0]["summary"]),
            ("Untitled", None, ""),
        )
        self.assertEqual(rows[1]["title"], "Summary fallback")
        self.assertEqual(rows[1]["summary"], "Fallback summary.")
        conn.close()

    @patch("fetcher.time.sleep")
    @patch("fetcher.feedparser.parse")
    def test_timeout_records_failed_health_after_retries(
        self, mock_parse: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_parse.side_effect = TimeoutError("request timed out")
        conn = _make_conn()
        config = {
            "feeds": [{"name": "Slow Feed", "url": "http://example.com/rss"}],
            "settings": {"fetch_max_attempts": 2, "fetch_backoff_seconds": 1},
        }

        count, health = fetcher.fetch_all_feeds(conn, config, max_items=10)

        self.assertEqual(count, 0)
        self.assertEqual(len(health), 1)
        self.assertFalse(health[0].ok)
        self.assertIn("request timed out", health[0].error)
        self.assertEqual(mock_parse.call_count, 2)
        mock_sleep.assert_called_once_with(1)
        self.assertEqual(db.headline_count(conn), 0)
        conn.close()


class TestValidateFeeds(unittest.TestCase):
    """Tests for feed configuration validation."""

    def test_valid_feed_passes(self) -> None:
        config = {
            "feeds": [
                {
                    "name": "CNN",
                    "url": "https://rss.cnn.com/rss.xml",
                    "lean": "center-left",
                },
            ]
        }
        results = fetcher.validate_feeds(config)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok)
        self.assertEqual(results[0].warnings, [])

    def test_missing_name_is_error(self) -> None:
        config = {"feeds": [{"url": "https://example.com/rss"}]}
        results = fetcher.validate_feeds(config)
        self.assertFalse(results[0].ok)
        self.assertTrue(any("name" in e.lower() for e in results[0].errors))

    def test_missing_url_is_error(self) -> None:
        config = {"feeds": [{"name": "Feed"}]}
        results = fetcher.validate_feeds(config)
        self.assertFalse(results[0].ok)
        self.assertTrue(any("url" in e.lower() for e in results[0].errors))

    def test_bad_url_scheme_is_error(self) -> None:
        config = {"feeds": [{"name": "Feed", "url": "ftp://example.com/rss"}]}
        results = fetcher.validate_feeds(config)
        self.assertFalse(results[0].ok)
        self.assertTrue(any("scheme" in e.lower() for e in results[0].errors))

    def test_invalid_lean_is_warning(self) -> None:
        config = {
            "feeds": [
                {"name": "Feed", "url": "https://example.com/rss", "lean": "purple"},
            ]
        }
        results = fetcher.validate_feeds(config)
        self.assertTrue(results[0].ok)  # warning, not error
        self.assertTrue(len(results[0].warnings) > 0)

    def test_duplicate_name_is_warning(self) -> None:
        config = {
            "feeds": [
                {"name": "Feed", "url": "https://a.com/rss"},
                {"name": "Feed", "url": "https://b.com/rss"},
            ]
        }
        results = fetcher.validate_feeds(config)
        # Second feed should have the duplicate warning
        self.assertTrue(any("Duplicate" in w for w in results[1].warnings))

    def test_empty_feeds_returns_empty(self) -> None:
        results = fetcher.validate_feeds({})
        self.assertEqual(results, [])

    def test_non_mapping_feed_entry_is_error(self) -> None:
        """A non-mapping feed entry is reported instead of crashing at .get."""
        for entry in ("https://example.com/rss", None, 123, ["name", "url"]):
            with self.subTest(entry=entry):
                results = fetcher.validate_feeds({"feeds": [entry]})
                self.assertEqual(len(results), 1)
                self.assertFalse(results[0].ok)
                self.assertTrue(any("mapping" in e.lower() for e in results[0].errors))

    def test_non_mapping_config_sections_are_errors(self) -> None:
        """Null/list/scalar top-level sections fail validation cleanly."""
        invalid_values = (None, [], "disabled", 123)
        for section in ("settings", "silence", "framing", "alerts", "digest"):
            for value in invalid_values:
                with self.subTest(section=section, value=value):
                    config = {
                        "feeds": [
                            {"name": "Feed", "url": "https://example.com/rss"},
                        ],
                        section: value,
                    }
                    results = fetcher.validate_feeds(config)
                    errors = [e for r in results for e in r.errors]
                    self.assertTrue(
                        any(section in e and "mapping" in e for e in errors),
                        errors,
                    )

    def test_non_list_feeds_is_error(self) -> None:
        """A non-list feeds value is reported instead of crashing enumerate."""
        for feeds in (None, "https://example.com/rss", {"name": "Feed"}):
            with self.subTest(feeds=feeds):
                results = fetcher.validate_feeds({"feeds": feeds})
                self.assertEqual(len(results), 1)
                self.assertFalse(results[0].ok)
                self.assertTrue(any("list" in e.lower() for e in results[0].errors))

    def test_non_mapping_entry_does_not_mask_other_feeds(self) -> None:
        """A bad entry does not prevent validating following valid entries."""
        config = {
            "feeds": [
                "bad-entry",
                {"name": "Good", "url": "https://example.com/rss"},
            ]
        }
        results = fetcher.validate_feeds(config)
        self.assertEqual(len(results), 2)
        self.assertFalse(results[0].ok)
        self.assertTrue(results[1].ok)
        self.assertEqual(results[1].name, "Good")

    def test_nested_numeric_options_reject_bad_types_and_ranges(self) -> None:
        """Nested numeric options are checked instead of coerced at runtime."""
        cases = [
            ("settings", "max_items_per_feed", 0),
            ("settings", "max_items_per_feed", "10"),
            ("settings", "summary_max_sentences", 0),
            ("settings", "summary_max_sentences", "six"),
            ("settings", "summary_max_sentences", 2.5),
            ("settings", "summary_max_sentences", True),
            ("settings", "summary_max_words", 0),
            ("settings", "fetch_max_attempts", 0),
            ("settings", "fetch_backoff_seconds", -0.1),
            ("settings", "fetch_backoff_seconds", "fast"),
            ("settings", "fetch_backoff_seconds", True),
            ("settings", "max_item_age_days", -1),
            ("settings", "max_item_age_days", "90"),
            ("silence", "min_sources_covering", 0),
            ("silence", "lookback_days", 0),
            ("framing", "min_sources", 0),
            ("framing", "lookback_days", 0),
            ("framing", "min_divergence", -0.01),
            ("framing", "min_divergence", 2.01),
            ("framing", "min_divergence", "high"),
            ("alerts", "min_peak_sources", 0),
            ("digest", "smtp_port", 0),
            ("digest", "smtp_port", 65536),
            ("digest", "smtp_port", "587"),
            ("digest", "smtp_port", True),
        ]
        for section, key, value in cases:
            with self.subTest(section=section, key=key, value=value):
                config = {
                    "feeds": [
                        {"name": "Feed", "url": "https://example.com/rss"},
                    ],
                    section: {key: value},
                }
                results = fetcher.validate_feeds(config)
                errors = [e for r in results for e in r.errors]
                self.assertTrue(
                    any(f"{section}.{key}" in e for e in errors),
                    errors,
                )

    def test_nested_numeric_option_boundaries_are_accepted(self) -> None:
        config = {
            "feeds": [{"name": "Feed", "url": "https://example.com/rss"}],
            "settings": {
                "max_items_per_feed": None,
                "summary_max_sentences": 1,
                "summary_max_words": 1,
                "fetch_max_attempts": 1,
                "fetch_backoff_seconds": 0,
                "max_item_age_days": 0,
            },
            "silence": {"min_sources_covering": 1, "lookback_days": 1},
            "framing": {"min_sources": 1, "min_divergence": 2.0, "lookback_days": 1},
            "alerts": {"min_peak_sources": 1},
            "digest": {"smtp_port": 65535},
        }
        results = fetcher.validate_feeds(config)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok)

    def test_notification_destinations_are_validated(self) -> None:
        bad_topics = [
            "../secret",
            "foo/bar",
            "https://evil.example/topic",
            "bad topic",
            "bad\ntopic",
            "topic\x00",
            "topic?priority=high",
            123,
        ]
        for topic in bad_topics:
            for section in ("alerts", "digest"):
                with self.subTest(section=section, topic=topic):
                    config = {
                        "feeds": [
                            {"name": "Feed", "url": "https://example.com/rss"},
                        ],
                        section: {"ntfy_topic": topic},
                    }
                    results = fetcher.validate_feeds(config)
                    errors = [e for r in results for e in r.errors]
                    self.assertTrue(
                        any(f"{section}.ntfy_topic" in e for e in errors), errors
                    )

        bad_urls = [
            "ftp://example.com/hook",
            "javascript:alert(1)",
            "https://example.com/hook\r\nX-Test: 1",
            "not-a-url",
            123,
        ]
        for url in bad_urls:
            with self.subTest(webhook_url=url):
                config = {
                    "feeds": [
                        {"name": "Feed", "url": "https://example.com/rss"},
                    ],
                    "alerts": {"webhook_url": url},
                }
                results = fetcher.validate_feeds(config)
                errors = [e for r in results for e in r.errors]
                self.assertTrue(any("alerts.webhook_url" in e for e in errors), errors)

    def test_valid_notification_destinations_are_accepted(self) -> None:
        config = {
            "feeds": [{"name": "Feed", "url": "https://example.com/rss"}],
            "alerts": {
                "ntfy_topic": "mw-alerts_26951b89",
                "webhook_url": "https://example.com/hook",
            },
            "digest": {
                "ntfy_topic": "mw-digest.b678dce8",
                "smtp_port": 1,
            },
        }
        results = fetcher.validate_feeds(config)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok)

    def test_empty_notification_destinations_are_allowed(self) -> None:
        config = {
            "feeds": [{"name": "Feed", "url": "https://example.com/rss"}],
            "alerts": {"ntfy_topic": "", "webhook_url": ""},
            "digest": {"ntfy_topic": ""},
        }
        results = fetcher.validate_feeds(config)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok)

    def test_smtp_fields_are_validated(self) -> None:
        bad_smtp = [
            ("smtp_host", "smtp.example.com\r\nX-Test: 1"),
            ("smtp_host", "smtp\x00.example.com"),
            ("smtp_host", "smtp example.com"),
            ("smtp_host", "https://smtp.example.com"),
            ("smtp_host", "smtp..example.com"),
            ("smtp_host", 587),
            ("smtp_user", "user\nname"),
            ("smtp_user", "user name"),
            ("smtp_user", ["user"]),
            ("smtp_from", "not-an-email"),
            ("smtp_from", "from@example.com\r\nBcc: evil@example.com"),
            ("smtp_from", "from@"),
            ("smtp_from", "from@localhost"),
            ("smtp_from", "from @example.com"),
            ("smtp_from", None),
            ("smtp_to", "to@example"),
            ("smtp_to", "@example.com"),
            ("smtp_to", "to..user@example.com"),
        ]
        for key, value in bad_smtp:
            with self.subTest(key=key, value=value):
                config = {
                    "feeds": [
                        {"name": "Feed", "url": "https://example.com/rss"},
                    ],
                    "digest": {key: value},
                }
                results = fetcher.validate_feeds(config)
                errors = [e for r in results for e in r.errors]
                self.assertTrue(any(f"digest.{key}" in e for e in errors), errors)

    def test_smtp_validation_never_echoes_smtp_pass(self) -> None:
        secret = "super-secret-smtp-password"
        config = {
            "feeds": [{"name": "Feed", "url": "https://example.com/rss"}],
            "digest": {
                "smtp_pass": secret,
                "smtp_from": "bad-address",
            },
        }
        results = fetcher.validate_feeds(config)
        errors = [e for r in results for e in r.errors]
        self.assertTrue(any("digest.smtp_from" in e for e in errors), errors)
        self.assertTrue(all(secret not in e for e in errors), errors)

    def test_valid_and_empty_smtp_fields_are_accepted(self) -> None:
        config = {
            "feeds": [{"name": "Feed", "url": "https://example.com/rss"}],
            "digest": {
                "smtp_host": "smtp.example.com",
                "smtp_user": "user+tag@example.com",
                "smtp_pass": "secret",
                "smtp_from": "from@example.com",
                "smtp_to": "to.user@sub.example.com",
            },
        }
        results = fetcher.validate_feeds(config)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok, results[0].errors)

        config["digest"].update(
            {
                "smtp_host": "",
                "smtp_user": "",
                "smtp_from": "",
                "smtp_to": "",
            }
        )
        results = fetcher.validate_feeds(config)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok, results[0].errors)


if __name__ == "__main__":
    unittest.main()
