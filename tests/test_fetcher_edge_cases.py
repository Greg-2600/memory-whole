"""Deterministic offline edge-case tests for fetcher network handling.

Covers timeouts, HTTP error statuses, empty or malformed feed bodies,
redirect responses, and retry/backoff limits. Everything network-facing is
mocked: ``feedparser.parse`` never touches the network, ``time.sleep`` and
``time.monotonic`` are patched so no real time passes, and headlines are
stored only in an in-memory SQLite database.
"""

import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

import db
import fetcher


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


class FakeParsed:
    """Minimal stand-in for a feedparser result.

    Exposes only the attributes ``fetcher`` actually reads: ``entries``,
    ``bozo``, ``status``, and ``get("bozo_exception", ...)``.
    """

    def __init__(
        self,
        entries=None,
        bozo: bool = False,
        status: int | None = 200,
        bozo_exception: str | None = None,
    ) -> None:
        self.entries = list(entries or [])
        self.bozo = bozo
        self.status = status
        self.bozo_exception = bozo_exception

    def get(self, key: str, default=None):
        if key == "bozo_exception":
            return default if self.bozo_exception is None else self.bozo_exception
        return getattr(self, key, default)


def _make_entry(link: str = "https://example.com/story", title: str = "Story") -> dict:
    """A feed entry dict with a safe link and no publish date."""
    return {"link": link, "title": title}


def _config(**settings) -> dict:
    """A single-feed config with the given settings block."""
    return {
        "feeds": [{"name": "Edge Feed", "url": "https://example.com/feed.xml"}],
        "settings": settings,
    }


def _recent_published_parsed(days_ago: int = 1) -> tuple:
    """A published_parsed tuple `days_ago` days before today (UTC)."""
    d = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)
    return (d.year, d.month, d.day, d.hour, d.minute, d.second, 0, 0, 0)


class TestTimeouts(unittest.TestCase):
    """Timeout exceptions are retried, then recorded in feed health."""

    def test_timeout_raises_until_attempts_exhausted(self) -> None:
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.side_effect = TimeoutError("read timed out")
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn,
                _config(fetch_max_attempts=3, fetch_backoff_seconds=0.5),
            )
            stored = db.headline_count(conn)
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 3)
        self.assertEqual(sleep.call_args_list, [mock.call(0.5), mock.call(1.0)])
        self.assertFalse(health[0].ok)
        self.assertIn("read timed out", health[0].error)
        self.assertIsNone(health[0].status_code)
        self.assertEqual(stored, 0)

    def test_timeout_then_success_recovers(self) -> None:
        entry = {
            "link": "https://example.com/recovered",
            "title": "Recovered Story",
            "published_parsed": _recent_published_parsed(1),
        }
        good = FakeParsed(entries=[entry], status=200)

        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.side_effect = [TimeoutError("timed out"), good]
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=3, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 1)
        self.assertEqual(parse.call_count, 2)
        sleep.assert_not_called()
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].items_fetched, 1)

    def test_timeout_exception_propagates_from_parse_with_retries(self) -> None:
        """A raised timeout is re-raised after exhausting attempts, not bozo'd."""
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep"),
        ):
            parse.side_effect = TimeoutError("socket timeout")
            with self.assertRaises(TimeoutError):
                fetcher._parse_with_retries(
                    "https://example.com/feed.xml",
                    "UA",
                    max_attempts=1,
                    backoff_base=0,
                )
        self.assertEqual(parse.call_count, 1)


class TestHttpStatuses(unittest.TestCase):
    """HTTP error statuses surface via FeedHealth.status_code and error."""

    def test_http_404_records_status_and_error(self) -> None:
        not_found = FakeParsed(
            bozo=True,
            status=404,
            bozo_exception="HTTP Error 404: Not Found",
        )
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = not_found
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=1, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 1)
        sleep.assert_not_called()
        self.assertFalse(health[0].ok)
        self.assertEqual(health[0].status_code, 404)
        self.assertIn("404", health[0].error)

    def test_http_500_retries_all_attempts_then_reports(self) -> None:
        server_error = FakeParsed(
            bozo=True,
            status=500,
            bozo_exception="HTTP Error 500: Internal Server Error",
        )
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = server_error
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=3, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 3)
        sleep.assert_not_called()
        self.assertFalse(health[0].ok)
        self.assertEqual(health[0].status_code, 500)
        self.assertIn("500", health[0].error)

    def test_success_status_is_recorded_on_health(self) -> None:
        ok_feed = FakeParsed(entries=[_make_entry()], status=200)
        with mock.patch("fetcher.feedparser.parse") as parse:
            parse.return_value = ok_feed
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(conn, _config())
            conn.close()

        self.assertEqual(count, 1)
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].status_code, 200)

    def test_parsed_without_status_attribute_records_none(self) -> None:
        """Parses lacking a status (e.g. cached/local) still succeed."""
        bare = SimpleNamespace(entries=[_make_entry()], bozo=False)
        with mock.patch("fetcher.feedparser.parse") as parse:
            parse.return_value = bare
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(conn, _config())
            conn.close()

        self.assertEqual(count, 1)
        self.assertTrue(health[0].ok)
        self.assertIsNone(health[0].status_code)


class TestEmptyAndMalformedBodies(unittest.TestCase):
    """Empty, bozo, and malformed feed bodies are handled deterministically."""

    def test_empty_body_bozo_reports_generic_parse_error(self) -> None:
        empty = FakeParsed(bozo=True, status=200, bozo_exception=None)
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = empty
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=1, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 1)
        sleep.assert_not_called()
        self.assertFalse(health[0].ok)
        self.assertEqual(health[0].error, "Feed parse error")

    def test_malformed_body_retries_then_reports_bozo_exception(self) -> None:
        malformed = FakeParsed(
            bozo=True,
            status=200,
            bozo_exception="XML_PARSING_ERROR: not well-formed (invalid token)",
        )
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = malformed
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=2, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 2)
        sleep.assert_not_called()
        self.assertFalse(health[0].ok)
        self.assertIn("not well-formed", health[0].error)

    def test_bozo_exception_is_truncated_to_200_chars(self) -> None:
        huge = FakeParsed(bozo=True, bozo_exception="X" * 500)
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep"),
        ):
            parse.return_value = huge
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=1, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(len(health[0].error), 200)
        self.assertEqual(health[0].error, "X" * 200)

    def test_clean_empty_feed_is_not_retried(self) -> None:
        """A clean but empty response is returned as-is without retrying."""
        clean_empty = FakeParsed(entries=[], bozo=False, status=200)
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = clean_empty
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(conn, _config())
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 1)
        sleep.assert_not_called()
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].items_fetched, 0)

    def test_bozo_with_entries_is_stored_without_retry(self) -> None:
        """A bozo parse that still yields entries is accepted, not retried."""
        partial = FakeParsed(
            entries=[_make_entry()],
            bozo=True,
            bozo_exception="trailing junk after </rss>",
        )
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = partial
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(conn, _config())
            conn.close()

        self.assertEqual(count, 1)
        self.assertEqual(parse.call_count, 1)
        sleep.assert_not_called()
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].items_fetched, 1)


class TestRedirects(unittest.TestCase):
    """Redirect-style responses are retried until a final feed arrives."""

    def test_redirect_then_final_feed_is_stored(self) -> None:
        redirect = FakeParsed(bozo=True, status=301, entries=[])
        final = FakeParsed(entries=[_make_entry()], status=200)
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.side_effect = [redirect, final]
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=3, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 1)
        self.assertEqual(parse.call_count, 2)
        sleep.assert_not_called()
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].status_code, 200)

    def test_redirect_loop_exhausts_attempts(self) -> None:
        looping = FakeParsed(
            bozo=True, status=302, bozo_exception="redirect count exceeded"
        )
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep"),
        ):
            parse.return_value = looping
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=2, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 2)
        self.assertFalse(health[0].ok)
        self.assertEqual(health[0].status_code, 302)
        self.assertIn("redirect count exceeded", health[0].error)

    def test_clean_empty_redirect_response_counts_as_empty_feed(self) -> None:
        """A clean 301 with no entries is treated as an empty feed, not retried."""
        clean_redirect = FakeParsed(entries=[], bozo=False, status=301)
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = clean_redirect
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(conn, _config())
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, 1)
        sleep.assert_not_called()
        self.assertTrue(health[0].ok)
        self.assertEqual(health[0].status_code, 301)


class TestRetryBackoffLimits(unittest.TestCase):
    """Attempt caps and linear backoff are honored and clamped safely."""

    def test_default_attempt_limit_is_three_with_linear_backoff(self) -> None:
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.side_effect = OSError("connection reset by peer")
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(conn, _config())
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(parse.call_count, fetcher.DEFAULT_FETCH_MAX_ATTEMPTS)
        self.assertEqual(
            sleep.call_args_list,
            [
                mock.call(fetcher.DEFAULT_FETCH_BACKOFF_SECONDS),
                mock.call(fetcher.DEFAULT_FETCH_BACKOFF_SECONDS * 2),
            ],
        )
        self.assertFalse(health[0].ok)

    def test_zero_backoff_skips_sleep_entirely(self) -> None:
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.side_effect = OSError("down")
            conn = _make_conn()
            fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=3, fetch_backoff_seconds=0)
            )
            conn.close()

        self.assertEqual(parse.call_count, 3)
        sleep.assert_not_called()

    def test_single_attempt_setting_disables_retry(self) -> None:
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.side_effect = OSError("down")
            conn = _make_conn()
            fetcher.fetch_all_feeds(
                conn, _config(fetch_max_attempts=1, fetch_backoff_seconds=5)
            )
            conn.close()

        self.assertEqual(parse.call_count, 1)
        sleep.assert_not_called()

    def test_invalid_attempt_and_backoff_settings_are_clamped(self) -> None:
        cases = [
            ({"fetch_max_attempts": 0}, 1, 0),
            ({"fetch_max_attempts": -5}, 1, 0),
            ({"fetch_backoff_seconds": -1.0, "fetch_max_attempts": 2}, 2, 0),
        ]
        for settings, expected_attempts, expected_sleeps in cases:
            with self.subTest(settings=settings):
                with (
                    mock.patch("fetcher.feedparser.parse") as parse,
                    mock.patch("fetcher.time.sleep") as sleep,
                ):
                    parse.side_effect = OSError("down")
                    conn = _make_conn()
                    fetcher.fetch_all_feeds(conn, _config(**settings))
                    conn.close()

                self.assertEqual(parse.call_count, expected_attempts)
                self.assertEqual(sleep.call_count, expected_sleeps)

    def test_parse_with_retries_raises_last_exception_when_all_fail(self) -> None:
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep"),
        ):
            parse.side_effect = [OSError("first"), ValueError("second")]
            with self.assertRaises(ValueError):
                fetcher._parse_with_retries(
                    "https://example.com/feed.xml",
                    "UA",
                    max_attempts=2,
                    backoff_base=0,
                )
        self.assertEqual(parse.call_count, 2)

    def test_parse_with_retries_returns_bozo_result_with_entries_immediately(
        self,
    ) -> None:
        partial = FakeParsed(entries=[_make_entry()], bozo=True)
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.sleep") as sleep,
        ):
            parse.return_value = partial
            result = fetcher._parse_with_retries(
                "https://example.com/feed.xml",
                "UA",
                max_attempts=3,
                backoff_base=1.0,
            )
        self.assertIs(result, partial)
        self.assertEqual(parse.call_count, 1)
        sleep.assert_not_called()

    def test_configured_user_agent_is_sent_as_request_header(self) -> None:
        clean_empty = FakeParsed(entries=[], bozo=False)
        with mock.patch("fetcher.feedparser.parse") as parse:
            parse.return_value = clean_empty
            conn = _make_conn()
            fetcher.fetch_all_feeds(conn, _config(user_agent="MemoryWhole-Test/1.0"))
            conn.close()

        parse.assert_called_once_with(
            "https://example.com/feed.xml",
            request_headers={"User-Agent": "MemoryWhole-Test/1.0"},
        )


class TestClock(unittest.TestCase):
    """Fetch timing uses the monotonic clock and is deterministic when mocked."""

    def test_fetch_time_ms_is_derived_from_monotonic_clock(self) -> None:
        clean_empty = FakeParsed(entries=[], bozo=False)
        with (
            mock.patch("fetcher.feedparser.parse") as parse,
            mock.patch("fetcher.time.monotonic", side_effect=[100.0, 101.25]),
        ):
            parse.return_value = clean_empty
            conn = _make_conn()
            count, health = fetcher.fetch_all_feeds(conn, _config())
            conn.close()

        self.assertEqual(count, 0)
        self.assertEqual(health[0].fetch_time_ms, 1250)


if __name__ == "__main__":
    unittest.main()
